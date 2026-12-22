"""New reconstruction regressions; fixtures, not claims of live upstream access."""
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from threading import Event
from time import time
from unittest.mock import patch
from .. import core
from ..sources import gutenberg,oapen,standard_ebooks,loc,open_library,internet_archive,gallica,resolve_formats
from ..search import search_many
from ..catalogs import search_catalogue

CSV=b'Text#,Type,Issued,Title,Language,Authors,Subjects,LoCC,Bookshelves\n1342,Text,1998-06-01,Pride and Prejudice,en,"Austen, Jane",Fiction,PR,Classics\n42,Sound,2000-01-01,Pride and Prejudice,en,Austen,Fiction,PR,Classics\n7,Text,2000-01-01,World History,en,Author,History,D,History\n'
RDF=b'''<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:pgterms="http://www.gutenberg.org/2009/pgterms/"><pgterms:ebook rdf:about="ebooks/1342"><dcterms:rights>Public domain in the USA.</dcterms:rights><dcterms:hasFormat><pgterms:file rdf:about="https://www.gutenberg.org/ebooks/1342.epub3.images"><dcterms:format><rdf:Description><rdf:value>application/epub+zip</rdf:value></rdf:Description></dcterms:format></pgterms:file></dcterms:hasFormat></pgterms:ebook></rdf:RDF>'''
MARC=b'''<collection xmlns="http://www.loc.gov/MARC21/slim"><record><controlfield tag="001">123</controlfield><datafield tag="245"><subfield code="a">History in Europe</subfield></datafield><datafield tag="100"><subfield code="a">Example Author</subfield></datafield><datafield tag="540"><subfield code="a">CC BY 4.0</subfield></datafield><datafield tag="856"><subfield code="u">https://library.oapen.org/handle/20.500.12657/123</subfield><subfield code="z">OAPEN Library: description of the publication</subfield></datafield><datafield tag="856"><subfield code="u">https://library.oapen.org/bitstream/handle/20.500.12657/123/book.pdf</subfield><subfield code="z">OAPEN Library: download the publication</subfield></datafield></record></collection>'''

class Response:
    def __init__(self,body=b"",data=None,url="",headers=None):
        self.content=body;self.data=data;self.url=url;self.headers=headers or {}
    def json(self):return self.data
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def iter_content(self,**kw):
        for offset in range(0,len(self.content),1024):
            yield self.content[offset:offset+1024]

class Client:
    def __init__(self,*responses,cache=None,include=True):
        self.responses=iter(responses);self.calls=[];self.notes=[];self.warnings=[]
        self.cancel=Event();self.cache_dir=cache;self.include_unavailable=include
    def get(self,url,params=None,**kw):
        self.calls.append((url,params,kw))
        response=next(self.responses)
        if isinstance(response,Exception):raise response
        if not response.url:response.url=url
        return response
    def remaining(self):
        core.check_cancel(self.cancel)
        return 100
    def warn(self,s):self.warnings.append(s)
    def note(self,s):self.notes.append(s)

def epub_bytes():
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as z:
        z.writestr("mimetype","application/epub+zip")
        z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("book.opf","<package/>")
    return out.getvalue()

class Reconstruction(unittest.TestCase):
    def test_gutenberg_cold_warm_and_actual_rdf_rights(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=Client(Response(CSV),cache=tmp)
            books=gutenberg.search(client,"Jane Austen",5)
            self.assertEqual([b.external_id for b in books],["1342"])
            self.assertEqual(client.calls[0][0],gutenberg.CATALOG)
            self.assertTrue(books[0].metadata["format_lookup_pending"])
            warm=Client(cache=tmp)
            self.assertEqual(gutenberg.search(warm,"pride",5)[0].title,"Pride and Prejudice")
            self.assertEqual(warm.calls,[])
            item=resolve_formats(Client(Response(RDF)),books[0])
            self.assertEqual(item.formats["epub"],"https://www.gutenberg.org/ebooks/1342.epub3.images")
            unknown=resolve_formats(Client(Response(RDF.replace(b"Public domain in the USA.",b"Copyrighted."))),gutenberg.search(warm,"pride",5)[0])
            self.assertEqual(core.availability(unknown),"metadata")
            self.assertFalse(unknown.formats)

    def test_refresh_failure_keeps_valid_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            gutenberg.search(Client(Response(CSV),cache=tmp),"history",5)
            path=Path(tmp)/"gutenberg-v1.sqlite"
            os.utime(path,(time()-9999999,)*2)
            original=path.read_bytes()
            client=Client(Response(b"<html>denied</html>"),cache=tmp)
            self.assertEqual(gutenberg.search(client,"history",5)[0].title,"World History")
            self.assertEqual(path.read_bytes(),original)
            self.assertIn("previous local snapshot",client.warnings[0])
            self.assertEqual(list(Path(tmp).iterdir()),[path])

    def test_cold_bad_export_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(core.SourceError,"Unexpected Gutenberg CSV header"):
                gutenberg.search(Client(Response(b"error"),cache=tmp),"history",5)
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_catalogue_cancel_cleans_partial_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=Client(cache=tmp)
            class StopResponse(Response):
                def iter_content(self,**kw):
                    yield CSV[:50]
                    client.cancel.set()
                    yield CSV[50:]
            client.responses=iter([StopResponse()])
            with self.assertRaises(core.Cancelled):
                gutenberg.search(client,"pride",5)
            self.assertFalse(list(Path(tmp).iterdir()))

    def test_oapen_marc_explicit_fulltext_and_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            client=Client(Response(MARC),cache=tmp)
            records=oapen.search(client,"history",5)
            self.assertEqual(records[0].external_id,"20.500.12657/123")
            self.assertEqual(records[0].formats["pdf"],"https://library.oapen.org/bitstream/handle/20.500.12657/123/book.pdf")
            self.assertEqual(client.calls[0][0],oapen.CATALOG)
            self.assertEqual(oapen.search(Client(cache=tmp),"Europe",5)[0].title,"History in Europe")

    def test_oapen_handle_not_promoted_into_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            xml=MARC.replace(b'https://library.oapen.org/bitstream/handle/20.500.12657/123/book.pdf',b'https://library.oapen.org/handle/20.500.12657/123')
            self.assertFalse(oapen.search(Client(Response(xml),cache=tmp),"history",5)[0].formats)

    def test_standard_ebooks_public_refresh_then_binary(self):
        url="https://standardebooks.org/ebooks/jane-austen/pride-and-prejudice/downloads/jane-austen_pride-and-prejudice.epub"
        page=b'<html><title>Your Download Has Started!</title><meta http-equiv="refresh" content="0; url=?source=download"></html>'
        book=core.BookRecord("standard_ebooks","1","Pride and Prejudice",formats={"epub":url})
        payload=epub_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            client=Client(Response(page,headers={"Content-Type":"text/html"}),Response(payload))
            path,_=core.download_book(client,book,tmp,("epub",))
            self.assertEqual(path.read_bytes(),payload)
            self.assertEqual([c[0] for c in client.calls],[url,url+"?source=download"])
            self.assertFalse(list(Path(tmp).rglob("*.part")))
    def test_standard_ebooks_no_cross_origin_or_challenge(self):
        url="https://standardebooks.org/ebooks/a/b/downloads/a_b.epub"
        for html in (b'<title>Your Download Has Started!</title><meta http-equiv="refresh" content="0; url=https://elsewhere.example/a.epub">',
                     b'<html>Sign in</html><meta http-equiv="refresh" content="0; url=?source=download">'):
            with self.assertRaises(core.SourceError):
                standard_ebooks.public_download_target(url,html)
    def test_invalid_zip_not_accepted_as_epub(self):
        payload=io.BytesIO()
        with zipfile.ZipFile(payload,"w") as z:z.writestr("other.txt","not book")
        with tempfile.TemporaryDirectory() as tmp:
            b=core.BookRecord("gutenberg","1","Bad",formats={"epub":"https://www.gutenberg.org/x.epub"})
            with self.assertRaises(ValueError):core.download_book(Client(Response(payload.getvalue())),b,tmp,("epub",))
            self.assertFalse(list(Path(tmp).rglob("*.epub")))
            self.assertFalse(list(Path(tmp).rglob("*.part")))

    def test_open_library_public_edition_and_restricted_file(self):
        doc={"key":"/works/OL1W","title":"Pride","ebook_access":"public","ia":["loan","free"],
             "editions":{"docs":[{"ebook_access":"public","ia":["free"]}]}}
        book=open_library.search(Client(Response(data={"docs":[doc]}),include=False),"pride",5)[0]
        self.assertEqual(book.metadata["ia"],["free","loan"])
        self.assertIn("ebook_access",book.metadata)
        item=resolve_formats(Client(Response(data={"metadata":{},"files":[{"name":"private.pdf","private":True},{"name":"book.epub"}]})),book)
        self.assertEqual(item.formats,{"epub":"https://archive.org/download/free/book.epub"})
        self.assertEqual(item.metadata["archive_identifier"],"free")
        loan=open_library.search(Client(Response(data={"docs":[dict(doc,ebook_access="borrowable",editions={})]})),"pride",5)[0]
        self.assertEqual(core.availability(loan),"borrow")
        self.assertFalse(core.download_candidate(loan))

    def test_open_library_work_level_public_not_used_as_edition_rights(self):
        doc={"key":"/works/OL1W","title":"Pride","ebook_access":"public","ia":["maybe"]}
        b=open_library.search(Client(Response(data={"docs":[doc]})),"pride",5)[0]
        item=resolve_formats(Client(Response(data={"metadata":{},"files":[{"name":"file.pdf"}]})),b)
        self.assertFalse(item.formats)

    def test_loc_explicit_public_pdf_and_restricted(self):
        b=loc.search(Client(Response(data={"results":[{"id":"https://www.loc.gov/item/123/","title":"Book"}]})),"book",5)[0]
        self.assertTrue(b.metadata["format_lookup_pending"])
        data={"item":{"rights_advisory":"No known restrictions"},"resources":[{"pdf":"https://tile.loc.gov/storage-services/book.pdf"}]}
        self.assertEqual(resolve_formats(Client(Response(data=data)),b).formats,{"pdf":"https://tile.loc.gov/storage-services/book.pdf"})
        b.metadata["format_lookup_pending"]=True
        self.assertFalse(resolve_formats(Client(Response(data={**data,"access_restricted":True})),b).formats)

    def test_archive_filters_known_bad_and_focused_query(self):
        docs=[{"identifier":"loan","title":"bad","access-restricted-item":True},
              {"identifier":"good","title":"book","rights":"NOT_IN_COPYRIGHT"}]
        client=Client(Response(data={"response":{"docs":docs}}),Response(data={"metadata":{"rights":"NOT_IN_COPYRIGHT"},"files":[{"name":"book.pdf"}]}),include=False)
        result=internet_archive.search(client,"book",5)
        self.assertEqual([b.external_id for b in result],["good"])
        self.assertTrue(result[0].formats)
        self.assertIn('title:"book"',client.calls[0][1]["q"])

    def test_search_default_hides_known_metadata_not_pending(self):
        def fixture(*args):
            return [core.BookRecord("open_library","1","Catalogue"),
                    core.BookRecord("open_library","2","Pending",metadata={"format_lookup_pending":True})]
        from ..sources import ADAPTERS
        with patch.dict(ADAPTERS,{"open_library":fixture}):
            result=list(search_many("q",["open_library"],5,Event(),include_unavailable=False))[0]
        self.assertEqual([b.external_id for b in result.books],["2"])
        self.assertEqual(result.omitted,1)

if __name__=="__main__":unittest.main(verbosity=2)
