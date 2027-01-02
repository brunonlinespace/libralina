"""P0 regression replays. Synthetic publication bytes; minimal live metadata facts."""
import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from threading import Event
from unittest.mock import patch
from xml.sax.saxutils import escape
from .. import core, identity
from ..sources import internet_archive as ia, open_library as ol, open_textbook_library as otl
from .test_reconstruction import Client, Response
from .test_academic_sources import textbook, page

PD="https://creativecommons.org/publicdomain/mark/1.0/"
def item(title,authors,files,**kw):
    return {"metadata":{"title":title,"creator":authors,"rights":PD,"mediatype":"texts",**kw},"files":files}
def file(name,fmt="Text PDF",source="original",**kw):
    return dict(name=name,format=fmt,source=source,**kw)
def epub(title="Elementary Algebra",author="John Redden", extra="",opfs=None):
    out=io.BytesIO()
    opfs=opfs or [f'<package xmlns:dc="{identity.DC[1:-1]}"><metadata><dc:title>{escape(title)}</dc:title><dc:creator>{escape(author)}</dc:creator>{extra}</metadata></package>']
    roots="".join(f'<rootfile full-path="book{i}.opf"/>' for i in range(len(opfs)))
    with zipfile.ZipFile(out,"w") as z:
        z.writestr("mimetype","application/epub+zip")
        z.writestr("META-INF/container.xml",f"<container><rootfiles>{roots}</rootfiles></container>")
        for i,opf in enumerate(opfs):z.writestr(f"book{i}.opf",opf)
    return out.getvalue()
def pdf(title="original"):
    # Tiny original one-page synthetic PDF; no harvested publications.
    objects=[b"<< /Type /Catalog /Pages 2 0 R >>",b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
             b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] /Resources << >> >>",
             ("<< /Title ("+title+") >>").encode()]
    b=bytearray(b"%PDF-1.4\n");offsets=[0]
    for i,o in enumerate(objects,1):
        offsets.append(len(b));b.extend(f"{i} 0 obj\n".encode()+o+b"\nendobj\n")
    x=len(b);b.extend(b"xref\n0 5\n0000000000 65535 f \n")
    for n in offsets[1:]:b.extend(f"{n:010d} 00000 n \n".encode())
    b.extend(f"trailer\n<< /Size 5 /Root 1 0 R /Info 4 0 R >>\nstartxref\n{x}\n%%EOF\n".encode())
    return bytes(b)
def otl_book(title="Elementary Algebra",author="John Redden",urls=None):
    rows=[{"type":"eBook","url":url,"price":{"cents":0}} for url in (urls or ["https://example.org/book.epub"])]
    r=textbook(formats=rows)
    first,last=author.split(" ",1)
    r.update(title=title,contributors=[{"contribution":"Author","first_name":first,"last_name":last}])
    return otl.search(Client(page([r])),"algebra",3)[0]
def linked(title,authors,ids):
    return core.BookRecord("open_library","/works/OL1W",title,authors,
          metadata={"ia":ids,"public_ia":ids,"format_lookup_pending":True})

class IdentityTests(unittest.TestCase):
    def test_audio_cover_replay_no_publication(self):
        b=linked("Pride and Prejudice",["Jane Austen"],["pride_prejudice_krs_librivox"])
        m=item("Pride and Prejudice (version 3)","Jane Austen",[file("pride_and_prejudice3.pdf")],mediatype="audio",collection=["librivoxaudio","audio_bookspoetry"])
        b=ol.resolve(Client(Response(data=m)),b)
        self.assertFalse(b.formats);self.assertIn("Ancillary file",b.metadata["availability_reason"])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);c=Client()
            self.assertIsNone(core.download_book(c,b,root,("pdf",)))
            self.assertFalse(c.calls);self.assertFalse(list(root.rglob("*.pdf")))
            with core.CatalogDB(root/"db.sqlite") as db:
                db.upsert_book(b,None,None);db.record_attempts(b)
                self.assertIsNone(db.rows()[0]["local_path"])
                self.assertEqual(db.rows()[0]["latest_acquisition_attempt"]["state"],"ancillary")
            self.assertIsNotNone(core.download_book(Client(),b,root,("pdf",),True))
    def test_legacy_catalogue_data_replay_no_manuscript(self):
        b=core.BookRecord("internet_archive","BeineckeMS611_47","Beinecke MS 611, Vita et fabulae.",["Aesop."])
        m=item(b.title,"Aesop.",[file("BeineckeMS611_47.pdf"),file("BeineckeMS611_47_djvu.txt","DjVuTXT","derivative",original="BeineckeMS611_47_djvu.xml")],
               collection=["ds-legacy-data","folkscanomy_historical_texts"],scanner="Internet Archive Python library 2.0.3")
        ia.resolve(Client(Response(data=m)),b)
        self.assertFalse(b.formats);self.assertIn("Legacy union-catalogue",b.metadata["availability_reason"])
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(core.download_book(Client(),b,tmp,("pdf",)))
            self.assertFalse(list(Path(tmp).rglob("*.pdf")))
    def test_otl_wrong_epub_replay_and_no_file(self):
        b=otl_book(urls=["https://example.org/ElementaryLinearAlgebra_v2.epub"])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(identity.IdentityRejected,"Elementary Linear Algebra.*Kuttler"):
                core.download_book(Client(Response(epub("Elementary Linear Algebra","Kuttler"))),b,tmp,("epub",))
            self.assertEqual(b.metadata["acquisition_attempts"][0]["state"],"mismatch")
            self.assertFalse(list(Path(tmp).rglob("*.epub")))
            self.assertFalse(list(Path(tmp).rglob("*.part")))
    def test_real_role_positive_controls(self):
        title="Fables choisies, mises en vers par Mr. de la Fontaine et par lui revûës, corrigées et augmentées de nouveau"
        b=core.BookRecord("internet_archive","FablesChoisiesMisesEnVers1696",title,["Jean de La Fontaine, 1621-1695"])
        m=item(title,b.authors,[file("cover.pdf",role="CD insert"),file("Fables_choisies.pdf","Image Container PDF"),
                  file("Fables_text.pdf","Additional Text PDF","derivative",original="Fables_djvu.xml")])
        ia.resolve(Client(Response(data=m)),b)
        self.assertTrue(b.formats["pdf"].endswith("Fables_choisies.pdf"))
        with tempfile.TemporaryDirectory() as tmp:
            p,d=core.download_book(Client(Response(pdf())),b,tmp,("pdf",))
            self.assertEqual(b.metadata["acquisition_saved"]["state"],"source_attested")
            self.assertEqual(d,hashlib.sha256(p.read_bytes()).hexdigest())
        b=linked("Alice's Adventures in Wonderland",["Lewis Carroll"],["alicesadventures00carr_9"])
        m=item("Alice's adventures in Wonderland","Carroll, Lewis, 1832-1898",
            [file("alicesadventures00carr_9.epub","EPUB","derivative",original="book_hocr.html"),
             file("alicesadventures00carr_9_lcp.epub","LCP Encrypted EPUB","derivative")],
            scanningcenter="capitolhill",scanner="scribe10.capitolhill.archive.org",rights="")
        ol.resolve(Client(Response(data=m)),b)
        with tempfile.TemporaryDirectory() as tmp:
            p,d=core.download_book(Client(Response(epub("Alice's adventures in Wonderland","Carroll, Lewis"))),b,tmp,("epub",))
            self.assertEqual(b.metadata["acquisition_saved"]["state"],"matched")
    def test_same_format_alternative_and_no_silent_pdf(self):
        b=otl_book(urls=["https://example.org/wrong.epub","https://example.org/right.epub","https://example.org/book.pdf"])
        with tempfile.TemporaryDirectory() as tmp:
            c=Client(Response(epub("Elementary Linear Algebra","Kuttler")),Response(epub()))
            p,d=core.download_book(c,b,tmp,("epub",))
            self.assertEqual(len(c.calls),2)
            self.assertEqual(len(list(Path(tmp).rglob("*.epub"))),1)
            self.assertEqual([a["state"] for a in b.metadata["acquisition_attempts"]],["mismatch","matched"])
            c=Client(Response(epub("Elementary Linear Algebra","Kuttler")),Response(epub("Different","Other")))
            with self.assertRaises(identity.IdentityRejected):core.download_book(c,b,tmp,("epub",))
            self.assertEqual(len(c.calls),2)
    def test_short_pdf_source_attestation_not_page_count(self):
        b=otl_book("College Algebra","Carl Stitz",["https://example.org/college.pdf"])
        with tempfile.TemporaryDirectory() as tmp:
            path,d=core.download_book(Client(Response(pdf("College Algebra"))),b,tmp,("pdf",))
            self.assertEqual(b.metadata["acquisition_saved"]["state"],"source_attested")
    def test_missing_pdf_provenance_no_auto_save(self):
        b=core.BookRecord("internet_archive","id","A book",formats={"pdf":"https://archive.org/download/id/book.pdf"})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(identity.IdentityRejected,"inconclusive"):
                core.download_book(Client(Response(pdf())),b,tmp,("pdf",))
            self.assertFalse(list(Path(tmp).rglob("*.pdf")))
    def test_linked_editions_continue_after_ancillary(self):
        b=linked("Pride",["Jane Austen"],["audio","book"])
        c=Client(Response(data=item("Pride","Jane Austen",[file("a.pdf")],mediatype="audio")),
                 Response(data=item("Pride","Jane Austen",[file("b.pdf","Image Container PDF")])))
        ol.resolve(c,b)
        self.assertEqual(len(c.calls),2)
        self.assertEqual(b.metadata["archive_identifier"],"book")
        self.assertTrue(b.formats["pdf"].endswith("/book/b.pdf"))
    def test_denial_never_fallback(self):
        b=otl_book(urls=["https://example.org/1.epub","https://example.org/2.epub"])
        with tempfile.TemporaryDirectory() as tmp:
            c=Client(core.SourceError("HTTP 403"),Response(epub()))
            with self.assertRaises(core.SourceError):core.download_book(c,b,tmp,("epub",))
            self.assertEqual(len(c.calls),1)
    def test_oversized_and_unsafe_opf(self):
        b=otl_book()
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (epub(opfs=["<package>"+("x"*identity.MAX_XML)+"</package>"]),
                        epub(opfs=['<!DOCTYPE package [<!ENTITY x "test">]><package>&x;</package>']),
                        epub(opfs=["<not-package/>"])):
                with self.subTest(n=len(bad)):
                    with self.assertRaises(identity.IdentityRejected):core.download_book(Client(Response(bad)),b,tmp,("epub",))
            self.assertFalse(list(Path(tmp).rglob("*.part")))
    def test_conflicting_multiple_rootfiles(self):
        b=otl_book()
        n=identity.DC[1:-1]
        data=epub(opfs=[f'<package xmlns:dc="{n}"><metadata><dc:title>Elementary Algebra</dc:title><dc:creator>John Redden</dc:creator></metadata></package>',
                        f'<package xmlns:dc="{n}"><metadata><dc:title>Elementary Linear Algebra</dc:title><dc:creator>Kuttler</dc:creator></metadata></package>'])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(identity.IdentityRejected):core.download_book(Client(Response(data)),b,tmp,("epub",))
    def test_author_order_subtitle_qualifier(self):
        b=core.BookRecord("open_textbook_library","1","An Introduction to Algebra: A Text",["José Silva"])
        self.assertEqual(identity.compare(b,["An introduction to algebra"],["Silva, Jose"]),"matched")
        self.assertFalse(identity.title_match("Algebra Volume 1","Algebra Volume 2"))
        self.assertFalse(identity.title_match("Elementary Algebra","Elementary Linear Algebra"))
    def test_legacy_review_reacquire_and_persistence(self):
        b=otl_book();wrong=epub("Elementary Linear Algebra","Kuttler")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);old=root/"old.epub";old.write_bytes(wrong)
            with core.CatalogDB(root/"db.sqlite") as db:
                db.upsert_book(b,old,hashlib.sha256(wrong).hexdigest())
                self.assertFalse(db.exists_source_id(b.source,b.external_id))
                self.assertFalse(db.exists_duplicate(b.canonical_key))
                self.assertEqual(db.rows()[0]["identity_status"],"Legacy — unverified")
                db.review_existing(b)
                self.assertEqual(db.rows()[0]["identity_status"],"Identity mismatch")
                self.assertFalse(db.unexported_books())
                good,d=core.download_book(Client(Response(epub())),b,root,("epub",))
                db.upsert_book(b,good,d)
                self.assertEqual(old.read_bytes(),wrong)
                db.upsert_book(otl_book(),None,None)
                self.assertTrue(db.exists_duplicate(b.canonical_key))
                self.assertTrue(db.exists_source_id(b.source,b.external_id,"epub"))
                self.assertEqual(len(db.conn.execute("SELECT * FROM acquisition_evidence").fetchall()),2)
                with self.assertRaises(identity.IdentityRejected):
                    core.download_book(Client(Response(wrong)),b,root,("epub",))
                db.record_attempts(b)
                self.assertEqual(db.rows()[0]["local_path"],str(good))
                self.assertEqual(db.rows()[0]["latest_acquisition_attempt"]["state"],"mismatch")
            with core.CatalogDB(root/"db.sqlite") as db:
                self.assertEqual(db.rows()[0]["identity_status"],"Identity matched")
                good.write_bytes(b"changed")
                self.assertFalse(db.exists_duplicate(b.canonical_key))
                self.assertFalse(db.unexported_books())
    def test_legacy_pdf_preserved_on_failed_reacquisition(self):
        b=otl_book(urls=["https://example.org/book.pdf"])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);old=root/"legacy.pdf";old.write_bytes(pdf("Cover"))
            with core.CatalogDB(root/"db.sqlite") as db:
                db.upsert_book(b,old,hashlib.sha256(old.read_bytes()).hexdigest())
                db.review_existing(b)
                self.assertFalse(db.exists_source_id(b.source,b.external_id))
                with self.assertRaises(core.SourceError):
                    core.download_book(Client(core.SourceError("HTTP 403")),b,root,("pdf",))
                self.assertEqual(db.rows()[0]["local_path"],str(old))
    def test_unsafe_response_rejected_and_cancel(self):
        b=otl_book()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(core.SourceError,"Unsafe"):
                core.download_book(Client(Response(epub(),url="http://127.0.0.1/evil.epub")),b,tmp,("epub",))
            c=Client(Response(epub()));c.cancel.set()
            with self.assertRaises(core.Cancelled):core.download_book(c,b,tmp,("epub",))
            self.assertFalse(list(Path(tmp).rglob("*.epub")))
    def test_legacy_provenance_survives_catalogue_refresh(self):
        b=linked("Pride and Prejudice",["Jane Austen"],["pride_prejudice_krs_librivox"])
        b.metadata["archive_identifier"]="pride_prejudice_krs_librivox"
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);old=root/"old.pdf";old.write_bytes(pdf("CD Cover"))
            digest=hashlib.sha256(old.read_bytes()).hexdigest()
            with core.CatalogDB(root/"db.sqlite") as db:
                db.upsert_book(b,old,digest)
                fresh=linked(b.title,b.authors,["pride_prejudice_krs_librivox"])
                db.upsert_book(fresh,None,None)
                self.assertEqual(db.rows()[0]["identity_evidence"]["legacy_archive_identifier"],"pride_prejudice_krs_librivox")
                self.assertEqual(db.unexported_books()[0][1],str(old))
                ol.resolve(Client(Response(data=item(b.title,b.authors,[file("cover.pdf")],mediatype="audio"))),fresh)
                db.upsert_book(fresh,None,None);db.review_existing(fresh)
                self.assertEqual(db.rows()[0]["identity_status"],"Identity inconclusive")
                self.assertFalse(db.unexported_books())
                self.assertEqual(db.rows()[0]["sha256"],digest)
    def test_redirect_refused_before_following(self):
        import requests
        from ..sources.open_access import allowed_url
        response=requests.Response();response.status_code=302
        response.url="https://example.org/ebook.epub"
        response.headers["Location"]="http://127.0.0.1/private"
        # No network; exercise actual redirect loop and ensure no second request.
        with core.PoliteClient(min_delay=0,budget=2) as c:
            with patch.object(c.session,"get",return_value=response) as request,patch.object(response,"close"):
                with self.assertRaisesRegex(core.SourceError,"no follow-up"):
                    c.get(response.url,stream=True,redirect_check=allowed_url)
                self.assertEqual(request.call_count,1)
    def test_candidate_bound(self):
        b=otl_book(urls=[f"https://example.org/{i}.epub" for i in range(7)])
        with tempfile.TemporaryDirectory() as tmp:
            c=Client(*[Response(epub("Wrong","Other")) for _ in range(7)])
            with self.assertRaises(identity.IdentityRejected):core.download_book(c,b,tmp,("epub",))
            self.assertEqual(len(c.calls),3)
            self.assertFalse(list(Path(tmp).rglob("*.part")))

    def test_cli_reports_mismatch_and_keeps_metadata(self):
        from .. import cli
        from ..search import SourceResult
        b=otl_book()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli,"search_many",return_value=iter([SourceResult(b.source,books=[b])])), \
                 patch.object(cli,"PoliteClient") as client:
                client.return_value.__enter__.return_value=Client(Response(epub("Elementary Linear Algebra","Kuttler")))
                self.assertEqual(cli.main(["algebra","--download","--formats","epub","--library-dir",tmp]),1)
            with core.CatalogDB(Path(tmp)/"catalog.sqlite") as db:
                self.assertIsNone(db.rows()[0]["local_path"])
                self.assertEqual(db.rows()[0]["latest_acquisition_attempt"]["state"],"mismatch")

if __name__=="__main__":unittest.main()
