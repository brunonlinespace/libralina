"""Repository retirement, catalogue integrity, storage and writer coordination."""
import json, os, sqlite3, subprocess, sys, tempfile, time, unittest
from dataclasses import asdict
from contextlib import closing
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from .. import catalogs as c, core, search as search_module
from ..search import NAMES, run_source, source_display_name
from ..sources import ADAPTERS, resolve_formats, gutenberg, doab
from .test_reconstruction import Client, Response, CSV
from .test_academic_sources import doab_row, make_csv

class Consolidation(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.path=self.root/'gutenberg-v1.sqlite'
    def client(self,*r,**kw):return Client(*r,cache=self.root,**kw)
    def search(self,client,query='history'):return gutenberg.search(client,query,10)
    def seed(self,raw=CSV):
        self.search(self.client(Response(raw)))
        os.utime(self.path,(time.time()-900000,)*2)
        return self.path.read_bytes(),self.path.stat().st_mtime
    def assert_old(self,prior):
        self.assertEqual((self.path.read_bytes(),self.path.stat().st_mtime),prior)
        self.assertFalse(list(self.root.glob('*.download')))
        self.assertFalse(list(self.root.glob('*.tmp*')))
    def test_retired_no_search_or_resolution_or_file(self):
        self.assertEqual(list(NAMES),list(ADAPTERS))
        self.assertEqual(len(NAMES),8)
        for source,label in core.RETIRED_SOURCE_NAMES.items():
            with self.subTest(source=source),patch.object(search_module,'PoliteClient') as factory:
                self.assertEqual(source_display_name(source),label)
                r=run_source(source,'book',5,Event(),10,False,self.root,print)
                self.assertIn('retired repository',r.error);self.assertEqual(r.requests,0);factory.assert_not_called()
                b=core.BookRecord(source,'1','Historic',formats={'pdf':'https://example.org/a.pdf'})
                client=self.client()
                self.assertFalse(core.download_candidate(b))
                for action in (lambda:resolve_formats(client,b),lambda:core.download_book(client,b,self.root,('pdf',))):
                    with self.assertRaisesRegex(core.SourceError,'retired repository'):action()
                self.assertFalse(client.calls)
    def test_old_v1_warm_and_stale_replacement(self):
        b=core.BookRecord('gutenberg','7','World History',metadata={'format_lookup_pending':True})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE books (id TEXT PRIMARY KEY,title TEXT,author TEXT,words TEXT,candidate INTEGER,payload TEXT)')
            db.execute('INSERT INTO books VALUES (?,?,?,?,?,?)',('7','world history','','world history',1,json.dumps(asdict(b))))
        client=self.client()
        self.assertEqual(self.search(client)[0],b);self.assertFalse(client.calls)
        orig=self.path.read_bytes();os.utime(self.path,(time.time()-900000,)*2)
        self.assertEqual(self.search(self.client(Response(CSV)))[0].external_id,'7')
        self.assertNotEqual(self.path.read_bytes(),orig)
        self.assertTrue(c._inspect(self.path,'gutenberg',True))
    def test_stale_malformed_truncated_false_length_empty_and_cap(self):
        for body,headers,cap in ((b'bad',{},1024),(CSV[:-12],{'Content-Length':str(len(CSV))},1024),(CSV,{'Content-Length':'10'},1024),(b'',{},1024),(CSV,{},50),(CSV,{'Content-Length':str(len(CSV))},50)):
            with self.subTest(headers=headers,cap=cap,body=body[:8]):
                c._recent_failures.clear();prior=self.seed() if not self.path.exists() else (self.path.read_bytes(),self.path.stat().st_mtime)
                with patch.dict(c.RAW_LIMITS,{'gutenberg':cap}):
                    # New snapshot metadata > temporary cap is not corruption; use cap only for transfer.
                    with patch.object(c,'_inspect',wraps=c._inspect) as inspect:
                        if cap==50:
                            # Test cold byte limits independently, without invalidating fixture metadata.
                            other=self.root/'cold';other.mkdir(exist_ok=True)
                            with self.assertRaises(core.SourceError):gutenberg.search(Client(Response(body,headers=headers),cache=other),'history')
                        else:
                            cl=self.client(Response(body,headers=headers));self.assertEqual(self.search(cl)[0].external_id,'7');self.assertTrue(cl.warnings)
                self.assert_old(prior)
    def test_stale_low_disk_publication_record_and_count(self):
        prior=self.seed()
        for ctx in (patch.object(c.shutil,'disk_usage',return_value=type('Disk',(),{'free':0})()),patch.object(c.os,'replace',side_effect=OSError('write failure')),patch.object(c,'MAX_RECORDS',3),patch.dict(c.STAGE_LIMITS,{'gutenberg':100})):
            c._recent_failures.clear()
            # MAX_RECORDS=3 permits the prior 2 rows, but not incoming four unique.
            raw=CSV+b'8,Text,2000-01-01,Third,en,A,History,D,History\n9,Text,2000-01-01,Fourth,en,A,History,D,History\n'
            with ctx:
                cl=self.client(Response(raw));self.assertEqual(self.search(cl)[0].external_id,'7');self.assertTrue(cl.warnings)
            self.assert_old(prior)
    def test_unique_count_collapse(self):
        raw=CSV.splitlines()[0]+b'\n'+b''.join(f'{k},Text,2000-01-01,History {k},en,A,History,D,History\n'.encode() for k in range(100,230))
        prior=self.seed(raw)
        cl=self.client(Response(CSV));self.assertTrue(self.search(cl));self.assertIn('collapsed',cl.warnings[0]);self.assert_old(prior)
    def test_corrupt_selected_payload_rebuilt_once(self):
        self.search(self.client(Response(CSV)))
        with closing(sqlite3.connect(self.path)) as db, db:db.execute("UPDATE books SET payload='bad' WHERE id='7'")
        cl=self.client(Response(CSV));self.assertEqual(self.search(cl)[0].external_id,'7');self.assertEqual(len(cl.calls),1)
    def test_cold_bad_schema_rebuild_and_cold_failure(self):
        self.path.write_bytes(b'not a database')
        cl=self.client(Response(b'bad'))
        with self.assertRaises(core.SourceError):self.search(cl)
        self.assertEqual(self.path.read_bytes(),b'not a database')
        self.assertTrue(self.search(self.client(Response(CSV))))
    def test_cancel_indexing_preserves_prior(self):
        prior=self.seed();cl=self.client(Response(CSV))
        def parser(path):
            for book,subjects in gutenberg.records(path):
                yield book,subjects
                cl.cancel.set()
        with self.assertRaises(core.Cancelled):c.search_catalogue(cl,'gutenberg',gutenberg.CATALOG,parser,'history',10,604800)
        self.assert_old(prior)
    def test_stale_writer_and_cold_wait_and_crash(self):
        prior=self.seed();cl=self.client()
        with c._writer(self.path,cl,True) as got:
            self.assertTrue(got)
            stale=self.client();self.assertTrue(self.search(stale));self.assertFalse(stale.calls);self.assertTrue(stale.warnings)
            with c._writer(self.root/'doab-v1.sqlite',cl,False) as other:self.assertTrue(other)
        self.assert_old(prior)
        c._recent_failures.clear();self.path.unlink()
        with c._writer(self.path,cl,True):
            with patch.object(c,'LOCK_WAIT',.12):
                with self.assertRaisesRegex(core.SourceError,'in progress'):self.search(self.client())
        foreign=self.root/'foreign.download';foreign.write_bytes(b'keep')
        script='from pathlib import Path;from libralina.engine.catalogs import _writer;from libralina.engine.qa.test_reconstruction import Client;import os,sys\nwith _writer(Path(sys.argv[1]),Client(),True) as acquired:\n assert acquired;os._exit(0)'
        subprocess.run([sys.executable,'-c',script,str(self.path)],check=True)
        self.assertTrue(self.search(self.client(Response(CSV))))
        self.assertEqual(foreign.read_bytes(),b'keep')
    def test_two_cold_callers_one_download(self):
        count=[];entered=Event();resume=Event();results=[];errors=[]
        class Slow(Response):
            def iter_content(self,**kw):
                count.append(1);entered.set();resume.wait(3);yield CSV
        def query(cl):
            try:results.append(self.search(cl))
            except Exception as e:errors.append(e)
        a=Thread(target=query,args=(self.client(Slow()),));b=Thread(target=query,args=(self.client(),))
        a.start();self.assertTrue(entered.wait(2));b.start();time.sleep(.1);resume.set();a.join(5);b.join(5)
        self.assertFalse(errors);self.assertEqual(len(results),2);self.assertEqual(len(count),1)
    def test_doab_oapen_declared_file_and_candidate_filter(self):
        csv=self.root/'source.csv';url='https://library.oapen.org/bitstream/handle/123/book.pdf'
        make_csv(csv,doab_row(**{'BITSTREAM_Download_URL':url}),doab_row(**{'id':'closed','BITSTREAM_License':'all rights reserved'}))
        client=self.client(Response(csv.read_bytes()))
        books=doab.search(client,'algebra',10)
        self.assertEqual(len(books),2);self.assertEqual(len(client.calls),1);self.assertEqual(client.calls[0][0],doab.CATALOG)
        candidate=doab.search(self.client(include=False),'algebra',10)
        self.assertEqual(len(candidate),1);self.assertEqual(candidate[0].formats['pdf'],url)
        failure=self.client(core.ProviderHTTPError(500,url,'Provider server error'))
        with self.assertRaises(core.ProviderHTTPError):core.download_book(failure,candidate[0],self.root,('pdf',))
        self.assertEqual(len(failure.calls),1)
