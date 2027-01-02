"""Focused fixtures for the two 0.0.9 adapters; no public network."""
import csv
import hashlib
import io
import zipfile
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from ..core import BookRecord, Cancelled, SourceError, download_book, download_candidate, CatalogDB
from ..search import NAMES, search_many, MAX_PARALLEL
from ..sources import ADAPTERS, resolve_formats
from ..sources import doab, open_textbook_library as otl
from ..sources.open_access import allowed_url, open_rights


class Response:
    def __init__(self, data=None, body=b"", url="https://example.org/file", headers=None):
        self.data, self.body, self.url, self.headers = data, body, url, headers or {}
    def json(self): return self.data
    def iter_content(self, **kw): yield self.body
    def __enter__(self): return self
    def __exit__(self, *_): pass


class Client:
    def __init__(self, *responses, cache_dir=None, include=True):
        self.responses = iter(responses)
        self.cancel = Event()
        self.cache_dir = cache_dir
        self.include_unavailable = include
        self.calls, self.warnings = [], []
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = next(self.responses)
        if isinstance(item, Exception):
            raise item
        return item
    def remaining(self):
        if self.cancel.is_set(): raise Cancelled()
        return 60
    def warn(self, note): self.warnings.append(note)
    def note(self, note): pass


FIELDS = sorted(doab.REQUIRED | {"dc.contributor.author", "dc.subject.other", "dc.language",
    "dc.date.issued", "BITSTREAM_ISBN", "oapen.identifier.doi", "oapen.relation.isPartOfBook"})

def doab_row(**overrides):
    row = dict.fromkeys(FIELDS, "")
    row.update({"id": "id1", "dc.title": "Open Algebra", "dc.type": "book",
                "dc.identifier.uri": "https://directory.doabooks.org/handle/20.500.12854/1",
                "dc.contributor.author": "Author, A;Writer, B", "dc.subject.other": "Algebra;Mathematics",
                "dc.language": "eng", "dc.date.issued": "2024-01-01",
                "BITSTREAM_Download_URL": "https://example.org/book.pdf",
                "BITSTREAM_License": "https://creativecommons.org/licenses/by/4.0/",
                "BITSTREAM_ISBN": "9781234567890", "oapen.identifier.doi": "10.1234/example"})
    row.update(overrides)
    return row

def make_csv(path, *rows):
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer=csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

def textbook(ident=1, licence="Attribution", formats=None):
    if formats is None:
        formats=[{"type":"PDF","url":"https://example.org/book.pdf","price":{"cents":0}}]
    return {"id":ident,"title":"Open Algebra","copyright_year":2024,"license":licence,
        "contributors":[{"contribution":"Author","first_name":"A","last_name":"Author"}],
        "subjects":[{"name":"Mathematics"}],"publishers":[{"name":"Open Press"}],
        "language":"eng","isbn13":"9781234567890","formats":formats,
        "url":"https://open.umn.edu/opentextbooks/textbooks/open-algebra"}

def page(items, total=1):
    return Response({"data":items,"links":{"total_pages":total}})


class AcademicSources(unittest.TestCase):
    def test_registry_eight_active_sources(self):
        self.assertEqual(len(ADAPTERS), 8)
        self.assertEqual(set(ADAPTERS), set(NAMES))
        self.assertEqual(MAX_PARALLEL, 4)
        self.assertEqual(ADAPTERS["doab"], doab.search)
        self.assertEqual(ADAPTERS["open_textbook_library"], otl.search)

    def test_doab_title_subject_rights_and_chapter_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"catalog.csv"
            make_csv(p, doab_row(), doab_row(**{"id":"chapter","dc.type":"chapter"}),
                doab_row(**{"id":"restricted","BITSTREAM_License":"all rights reserved"}),
                doab_row(**{"id":"missing","BITSTREAM_License":""}))
            records=list(doab.records(p))
            self.assertEqual(len(records),3)
            book, subjects=records[0]
            self.assertEqual(book.authors,["Author, A","Writer, B"])
            self.assertIn("Mathematics",subjects)
            self.assertEqual(book.year,"2024")
            self.assertEqual(book.metadata["doi"],"10.1234/example")
            self.assertTrue(download_candidate(book))
            self.assertTrue(all(not download_candidate(b) for b,_ in records[1:]))

    def test_doab_cache_search_and_offline_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); p=root/"raw.csv"
            make_csv(p,doab_row())
            c=Client(Response(body=p.read_bytes()), cache_dir=root/"index")
            books=doab.search(c,"mathematics",5)
            self.assertEqual(len(books),1)
            self.assertEqual(c.calls[0][0],doab.CATALOG)
            offline=Client(cache_dir=root/"index")
            self.assertEqual(doab.search(offline,"Open Algebra",1)[0].external_id,"id1")
            self.assertFalse(offline.calls)

    def test_doab_malformed_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"bad.csv";p.write_text("unrelated,schema\na,b\n")
            with self.assertRaises(SourceError):list(doab.records(p))

    def test_doab_multiple_explicit_links_and_licence(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"catalog.csv"
            make_csv(p, doab_row(**{"BITSTREAM_Download_URL":"https://example.org/book.pdf;https://example.org/book.epub"}))
            b,_=next(doab.records(p))
            self.assertEqual(set(b.formats),{"pdf","epub"})

    def test_otl_url_and_price_filter(self):
        f=[{"type":"PDF","url":"https://example.org/paid.pdf","price":{"cents":499}},
           {"type":"Online","url":"https://example.org/reader","price":{"cents":0}},
           {"type":"eBook","url":"https://example.org/free.epub","price":{"cents":0}},
           {"type":"PDF","url":"https://example.org/unknown.pdf"}]
        c=Client(page([textbook(formats=f)]))
        b=otl.search(c,"algebra",5)[0]
        self.assertEqual(b.formats,{"epub":"https://example.org/free.epub"})
        self.assertEqual(c.calls[0],(otl.API,{"params":{"q":"algebra","page":1}}))
        self.assertEqual(b.authors,["A Author"])
        self.assertEqual(b.metadata["subjects"],["Mathematics"])

    def test_otl_pagination_and_retain_metadata(self):
        c=Client(page([textbook(1,"Unknown"),textbook(2)],2),
                 page([textbook(2),textbook(3)],2),include=False)
        ids=[b.external_id for b in otl.search(c,"algebra",4)]
        self.assertEqual(ids,["2","3"])
        self.assertEqual(c.calls[-1][1]["params"]["page"],2)
        b=otl.search(Client(page([textbook(1,"All rights reserved")])),"algebra",5)[0]
        self.assertFalse(download_candidate(b))

    def test_otl_partial_diagnostic(self):
        c=Client(page([textbook()],2),SourceError("HTTP 429"))
        self.assertEqual(len(otl.search(c,"x",3)),1)
        self.assertIn("429",c.warnings[0])
        with self.assertRaisesRegex(SourceError,"403"):
            otl.search(Client(SourceError("HTTP 403")),"x",3)

    def test_otl_unclear_url_resolves_only_native(self):
        f=[{"type":"PDF","url":"https://example.org/reader","price":{"cents":0}}]
        b=otl.search(Client(page([textbook(formats=f)])),"x",3)[0]
        self.assertTrue(b.metadata["format_lookup_pending"])
        b=resolve_formats(Client(Response(body=b"<html>viewer</html>")),b)
        self.assertFalse(download_candidate(b))
        b=otl.search(Client(page([textbook(formats=f)])),"x",3)[0]
        b=resolve_formats(Client(Response(body=b"%PDF-1.4 fixture")),b)
        self.assertEqual(b.formats,{"pdf":"https://example.org/reader"})
        self.assertFalse(b.metadata["format_lookup_pending"])

    def test_validated_file_and_hash_existing_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            b=otl.search(Client(page([textbook()])),"algebra",1)[0]
            data=b"%PDF-1.4 fixture"
            target,digest=download_book(Client(Response(body=data)),b,Path(tmp),("pdf",))
            self.assertEqual(target.read_bytes(),data)
            self.assertEqual(digest,hashlib.sha256(data).hexdigest())
            with CatalogDB(Path(tmp)/"db.sqlite") as db:
                db.upsert_book(b,target,digest)
                self.assertTrue(db.exists_duplicate(b.canonical_key))
            with self.assertRaises(ValueError):
                download_book(Client(Response(body=b"<html>viewer</html>")),b,Path(tmp),("pdf",))
            self.assertFalse(list(Path(tmp).rglob("*.part")))

    def test_epub_validation_and_cross_source_duplicate_policy(self):
        fmt=[{"type":"eBook","url":"https://example.org/book.epub","price":{"cents":0}}]
        book=otl.search(Client(page([textbook(formats=fmt)])),"algebra",1)[0]
        output=io.BytesIO()
        with zipfile.ZipFile(output,"w") as archive:
            archive.writestr("mimetype","application/epub+zip")
            archive.writestr("META-INF/container.xml",
                             '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
            archive.writestr("book.opf","<package/>")
        with tempfile.TemporaryDirectory() as tmp:
            path,digest=download_book(Client(Response(body=output.getvalue())),book,Path(tmp),("epub",))
            self.assertEqual(path.read_bytes(),output.getvalue())
            with CatalogDB(Path(tmp)/"db.sqlite") as db:
                db.upsert_book(book,path,digest)
                alternate=BookRecord("doab","other-id",book.title,book.authors)
                self.assertTrue(db.exists_duplicate(alternate.canonical_key))
                self.assertFalse(db.exists_source_id(alternate.source,alternate.external_id))
            with self.assertRaises(ValueError):
                download_book(Client(Response(body=b"PK\x03\x04bad")),book,Path(tmp),("epub",))
            self.assertFalse(list(Path(tmp).rglob("*.part")))

    def test_doab_selected_untyped_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"records.csv"
            make_csv(p,doab_row(**{"BITSTREAM_Download_URL":"https://example.org/get"}))
            b,_=next(doab.records(p))
            self.assertTrue(b.metadata["format_lookup_pending"])
            b=resolve_formats(Client(Response(body=b"%PDF-1.5 fixture")),b)
            self.assertEqual(b.formats,{"pdf":"https://example.org/get"})

    def test_restrict_urls_and_licences(self):
        for url in ("http://example.org/a.pdf","https://127.0.0.1/a.pdf","https://localhost/a.pdf",
                    "https://user:password@example.org/a.pdf"):
            self.assertFalse(allowed_url(url))
        self.assertTrue(open_rights("Attribution-NoDerivs"))
        self.assertFalse(open_rights("not open access"))
        self.assertFalse(open_rights("all rights reserved"))

    def test_cancellation_and_malformed_api(self):
        c=Client()
        c.cancel.set()
        with self.assertRaises(Cancelled):otl.search(c,"x",1)
        with self.assertRaises(SourceError):otl.search(Client(Response({"wrong":[]})),"x",1)


if __name__=="__main__":
    unittest.main(verbosity=2)
