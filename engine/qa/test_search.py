"""Transport and source regressions using a real local HTTP server; no public network."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread, Lock
from unittest.mock import patch
from time import sleep, monotonic
import json
import unittest
from .. import core
from ..search import search_many
from ..sources import ADAPTERS, resolve_formats
from ..sources import internet_archive, standard_ebooks, openstax, gallica, oapen, open_library, loc

class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        path=self.path
        if path=="/slow":
            self.server.slow_started.set()
            sleep(.65)
        code=429 if path=="/rate" else 403 if path=="/blocked" else 200
        body=b"<html>Challenge</html>" if path=="/html" else b"x"*512 if path=="/large" else b'{"results":[]}'
        try:
            self.send_response(code)
            if code==429:self.send_header("Retry-After","45")
            self.send_header("Content-Length",str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):
            pass

class Transport(unittest.TestCase):
    def setUp(self):
        self.server=ThreadingHTTPServer(("127.0.0.1",0),LocalHandler)
        self.server.slow_started=Event()
        self.thread=Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f"http://127.0.0.1:{self.server.server_port}"
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()

    def test_slow_source_does_not_block_fast_source(self):
        def slow(client,q,limit):
            client.get(self.base+"/slow")
            return []
        def fast(client,q,limit):
            self.assertTrue(self.server.slow_started.wait(.4))
            client.get(self.base+"/fast")
            return [core.BookRecord("open_library","one","Fast")]
        with patch.dict(ADAPTERS,{"gutenberg":slow,"open_library":fast}),patch.object(core,"SEARCH_READ",.25):
            results=list(search_many("book",["gutenberg","open_library"],5,Event(),budget=1))
        self.assertEqual([r.source for r in results],["open_library","gutenberg"])
        self.assertEqual(len(results[0].books),1)
        self.assertIn("timed out",results[1].error.lower())
        self.assertTrue(results[1].endpoint.endswith("/slow"))
        self.assertEqual(results[1].requests,1)

    def test_http_diagnostics_no_retry(self):
        with core.PoliteClient(min_delay=0,budget=2) as c:
            with self.assertRaisesRegex(core.SourceError,"HTTP 429.*Retry-After: 45"):
                c.get(self.base+"/rate")
            with self.assertRaisesRegex(core.SourceError,"HTTP 403.*authentication"):
                c.get(self.base+"/blocked")
            self.assertEqual(c.requests,2)
            with self.assertRaisesRegex(core.SourceError,"Expected JSON"):
                c.get(self.base+"/html").json()
            with patch.object(core,"MAX_SEARCH_BYTES",128):
                with self.assertRaisesRegex(core.SourceError,"metadata limit"):
                    c.get(self.base+"/large")

    def test_cancel_and_limit_no_queued_sources(self):
        gate=Event();cancel=Event();lock=Lock();active=[0];peak=[0];calls=[]
        def fixture(client,q,limit):
            with lock:
                active[0]+=1;peak[0]=max(peak[0],active[0]);calls.append(1)
                if len(calls)>=4:gate.set()
            client.cancel.wait(2)
            with lock: active[0]-=1
            core.check_cancel(client.cancel)
            return []
        errors=[]
        def run():
            try:list(search_many("x",list(ADAPTERS),5,cancel))
            except Exception as exc:errors.append(exc)
        with patch.dict(ADAPTERS,{key:fixture for key in ADAPTERS}):
            th=Thread(target=run);th.start()
            self.assertTrue(gate.wait(1));cancel.set();th.join(2)
        self.assertFalse(th.is_alive())
        self.assertEqual(peak[0],4)
        self.assertEqual(len(calls),4)
        self.assertIsInstance(errors[0],core.Cancelled)

    def test_budget_never_starts_after_expiry(self):
        with core.PoliteClient(budget=.01) as client:
            sleep(.03)
            with self.assertRaises(core.SearchDeadline):client.get(self.base+"/fast")
            self.assertEqual(client.requests,0)

    def test_diagnostic_does_not_write_catalogue(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from ..cli import main
        from ..search import SourceResult
        with TemporaryDirectory() as directory:
            folder=Path(directory)/"not-created"
            from .. import cli
            with patch.object(cli,"search_many",return_value=iter([SourceResult("gutenberg")])):
                self.assertEqual(main(["--diagnose","history","--library-dir",str(folder)]),0)
            self.assertFalse(folder.exists())

    def test_valid_empty_vs_bad_schema(self):
        self.assertEqual(core.require_list({"results":[]},"results"),[])
        with self.assertRaises(core.SourceError):core.require_list({"error":"server changed"},"results")

class FixtureResponse:
    def __init__(self,value=None,content=b""): self.value=value;self.content=content
    def json(self):return self.value

class FixtureClient:
    def __init__(self,*responses): self.responses=iter(responses);self.calls=[];self.warnings=[]
    def get(self,url,params=None,**kw):
        self.calls.append((url,params))
        value=next(self.responses)
        if isinstance(value,Exception):raise value
        return value
    def warn(self,s):self.warnings.append(s)

class Adapters(unittest.TestCase):
    def test_archive_keeps_all_hits_if_metadata_times_out(self):
        docs=[{"identifier":f"id{i}","title":f"Book {i}"} for i in range(10)]
        client=FixtureClient(FixtureResponse({"response":{"docs":docs}}),core.SearchDeadline("slow"))
        records=internet_archive.search(client,"book",10)
        self.assertEqual(len(records),10)
        self.assertEqual(len(client.calls),2)
        self.assertTrue(all(b.metadata["format_lookup_pending"] for b in records))
        self.assertIn("deferred",client.warnings[0])
        meta={"metadata":{"licenseurl":"https://creativecommons.org/licenses/by/4.0/"},"files":[{"name":"a.pdf"}]}
        resolved=resolve_formats(FixtureClient(FixtureResponse(meta)),records[0])
        self.assertTrue(resolved.formats["pdf"].endswith("a.pdf"))
        self.assertFalse(resolved.metadata["format_lookup_pending"])

    def test_archive_eager_lookup_capped(self):
        docs=[{"identifier":f"b{i}","title":f"Book {i}"} for i in range(10)]
        meta=FixtureResponse({"metadata":{"licenseurl":"https://creativecommons.org/licenses/by/4.0/"},"files":[{"name":"x.epub"}]})
        client=FixtureClient(FixtureResponse({"response":{"docs":docs}}),meta,meta,meta)
        books=internet_archive.search(client,"test",10)
        self.assertEqual(len(client.calls),3)
        self.assertEqual(len(books),10)
        self.assertEqual(sum(bool(b.formats) for b in books),2)

    def test_public_standard_catalogue_and_selected_file(self):
        client=FixtureClient(FixtureResponse(content=b'<html><a href="/ebooks/author/title">Title</a><a href="https://other.example/ebooks/author/title">Fake</a></html>'))
        books=standard_ebooks.search(client,"title",5)
        self.assertEqual(len(books),1)
        self.assertEqual(client.calls[0][0],"https://standardebooks.org/ebooks")
        self.assertEqual(client.calls[0][1]["query"],"title")
        self.assertTrue(books[0].metadata["format_lookup_pending"])
        detail=FixtureResponse(content=b'<a href="/ebooks/author/title/downloads/book.epub">Get book</a><a href="https://other.example/fake.pdf">Fake</a>')
        book=resolve_formats(FixtureClient(detail),books[0])
        self.assertEqual(set(book.formats),{"epub"})
        self.assertFalse(book.metadata["format_lookup_pending"])
        with self.assertRaises(core.SourceError):
            standard_ebooks.search(FixtureClient(FixtureResponse(content=b"<html>Challenge</html>")),"x")

    def test_gallica_new_gateway_diagnostic(self):
        xml=b'<srw:searchRetrieveResponse xmlns:srw="http://www.loc.gov/zing/srw/" xmlns:d="http://www.loc.gov/zing/srw/diagnostic/"><srw:diagnostics><d:diagnostic><d:message>Bad query</d:message></d:diagnostic></srw:diagnostics></srw:searchRetrieveResponse>'
        client=FixtureClient(FixtureResponse(content=xml))
        with self.assertRaisesRegex(core.SourceError,"Bad query"):gallica.search(client,"x")
        self.assertTrue(client.calls[0][0].startswith("https://openapi.bnf.fr/"))

    def test_openstax_index_not_reader_shell(self):
        client=FixtureClient(FixtureResponse({"books":[
            {"id":1,"title":"Physics","book_state":"live","slug":"books/physics",
             "pdf_url":"https://assets.openstax.org/book.pdf"},
            {"id":2,"title":"Physics Reader","book_state":"live","webview_rex_link":"https://openstax.org/books/physics/pages/1"}]}))
        books=openstax.search(client,"physics",5)
        self.assertEqual(len(books),2)
        self.assertEqual(books[0].formats["pdf"],"https://assets.openstax.org/book.pdf")
        self.assertFalse(books[1].formats)
        self.assertEqual(client.calls[0][0],openstax.CATALOG)

    def test_smaller_open_library_and_loc_requests(self):
        c=FixtureClient(FixtureResponse({"docs":[]}))
        open_library.search(c,"books");self.assertIn("fields",c.calls[0][1])
        c=FixtureClient(FixtureResponse({"results":[]}))
        loc.search(c,"books");self.assertEqual(c.calls[0][1]["at"],"results,pagination")

if __name__=="__main__":unittest.main(verbosity=2)
