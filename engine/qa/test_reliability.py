"""P1 regressions; minimal captured provider metadata and generated fixture bytes."""
import io
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from threading import Event
from unittest.mock import patch
import requests
from .. import core,cli
from ..search import run_source,SourceResult
from ..sources import internet_archive as ia, gallica,resolve_formats
from .test_reconstruction import Client,Response,epub_bytes
from .test_identity import otl_book,epub,pdf,item,file,PD
from .test_search import FixtureClient,FixtureResponse

def status_response(status,url,location=None,body=b"",headers=None):
    resp=requests.Response();resp.status_code=status;resp.url=url
    resp.headers.update(headers or {})
    if location:resp.headers["Location"]=location
    resp._content=body;resp._content_consumed=True
    return resp

def book(source,url,fmt="pdf",ident="selected"):
    return core.BookRecord(source,ident,"Selected title",["Author"],formats={fmt:url})

def sru(rows):
    root=ET.Element("{http://www.loc.gov/zing/srw/}searchRetrieveResponse")
    for row in rows:
        rec=ET.SubElement(root,"{http://www.loc.gov/zing/srw/}recordData")
        for key,values in row.items():
            for v in values:ET.SubElement(rec,"{http://purl.org/dc/elements/1.1/}"+key).text=v
    return ET.tostring(root)

def gal_record(id,title,types,rights=("domaine public","public domain"),relations=()):
    return dict(identifier=["https://gallica.bnf.fr/ark:/12148/"+id],title=[title],type=types,rights=rights,relation=relations)
def ia_docs(*docs):
    return Response(data={"response":{"docs":list(docs)}})
def ia_record(ident,rights=None,**kw):
    d={"identifier":ident,"title":"Book "+ident,"creator":"Author",**kw}
    if rights is not None:d["rights"]=rights
    return d
def ia_item(ident,rights=PD,**kw):
    return Response(data={
        "metadata":{"title":"Book "+ident,"creator":"Author","mediatype":"texts","rights":rights,**kw},
        "files":[file(ident+".pdf","Image Container PDF")]})

class Reliability(unittest.TestCase):




    def test_gallica_types_captured_controls(self):
        rows=[
          gal_record("btv1b8626511g","Chapitre XXII. Addition à Candide.",["manuscript","manuscrit"]),
          gal_record("btv1b53301307n","Candide : maquette de costume",["image fixe","image","still image"]),
          gal_record("bpt6k19104927","Candide",["text","monographie imprimée","printed monograph"]),
          gal_record("bpt6k710208","Petites réflexions",["text","monographie imprimée"],relations=["Notice d'ensemble : http://catalogue.bnf.fr/ark:/12148/cb123"]),
          gal_record("bpt6k5","Untitled",["monographie imprimée"]),
          gal_record("bpt6k6","Old volume",["text"]),
          gal_record("bpt6k7","Book",["book"],rights=["all rights reserved","public domain"]),
          gal_record("bpt6k8","Part",["book"],relations=["Part of: anthology"]),
          gal_record("bd6t53940276","Romans de Voltaire. Tome 2",["text","monographie imprimée"]),
        ]
        c=Client(Response(sru(rows)))
        records=gallica.search(c,"Candide",len(rows))
        self.assertEqual([b.external_id for b in records if core.download_candidate(b)],["bpt6k19104927","bpt6k710208"])
        self.assertEqual([records[i].metadata["document_role"] for i in range(6)],["part","non-book","book","book","unclear","unclear"])
        self.assertEqual(set(records[2].formats),{"pdf","txt"})
        self.assertIn("OCR",records[2].metadata["availability_reason"])
        self.assertIn("supported digitised identifier",records[-1].metadata["availability_reason"])

    def test_gallica_explicit_pdf_denied_then_txt(self):
        b=gallica.search(Client(Response(sru([gal_record("bpt6k19104927","Candide",["printed monograph"])]))),"Candide")[0]
        with tempfile.TemporaryDirectory() as tmp:
            c=Client(core.ProviderHTTPError(403,core.safe_endpoint(b.formats["pdf"]),"Access denied"))
            with self.assertRaisesRegex(core.ProviderHTTPError,r"File acquisition \(PDF\).*HTTP 403"):
                core.download_book(c,b,tmp,("pdf",))
            self.assertEqual(len(c.calls),1);self.assertFalse(list(Path(tmp).rglob("*.pdf")))
            path,_=core.download_book(Client(Response("Candide — OCR sample".encode())),b,tmp,("txt",))
            self.assertEqual(path.suffix,".txt");self.assertEqual(set(b.formats),{"pdf","txt"})


    def test_actual_final_host_attribution_and_redaction(self):
        declared="https://publisher.example/download/book.pdf?secret=ORIGINAL"
        final="https://library.oapen.org/bitstream/record/book.pdf;jsessionid=SESSION?token=FINAL#fragment"
        for status in (404,410,429,500,503):
            with self.subTest(status=status),core.PoliteClient(min_delay=0,budget=2) as c:
                r=status_response(status,final)
                with patch.object(c.session,"get",return_value=r),patch.object(r,"close"):
                    with self.assertRaises(core.ProviderHTTPError) as err:
                        c.get(declared,stream=True)
                self.assertEqual(err.exception.status_code,status)
                self.assertEqual(err.exception.endpoint,"https://library.oapen.org/bitstream/record/book.pdf")
                self.assertNotIn("ORIGINAL",str(err.exception));self.assertNotIn("FINAL",str(err.exception));self.assertNotIn("SESSION",str(err.exception))
                self.assertNotIn("SESSION",core.identity.safe_url(final))
        # Reset test-only shared rate cooldown to avoid interfering with other cases.
        core.PoliteClient._blocked_until.pop("library.oapen.org",None)

    def test_active_guarded_redirect_request_accounting_and_refusal(self):
        from ..sources.open_access import allowed_url
        url="https://publisher.example/book.pdf"
        target="https://cdn.example/book.pdf"
        with core.PoliteClient(budget=5) as c:
            first=status_response(302,url,target)
            final=status_response(200,target,body=pdf())
            with patch.object(c.session,"get",side_effect=[first,final]) as get,patch.object(first,"close"),patch.object(final,"close"):
                reply=c.get(url,stream=True,redirect_check=allowed_url)
                self.assertEqual(reply.status_code,200)
                self.assertEqual(c.requests,2);self.assertEqual(get.call_count,2)
        with core.PoliteClient(budget=5) as c:
            first=status_response(302,url,"http://127.0.0.1/private.pdf")
            with patch.object(c.session,"get",return_value=first) as get,patch.object(first,"close"):
                with self.assertRaisesRegex(core.SourceError,"no follow-up"):
                    c.get(url,stream=True,redirect_check=allowed_url)
                self.assertEqual(get.call_count,1)

    def test_linked_acquisition_context_and_prior_association(self):
        for source,status,host in (("doab",500,"library.oapen.org"),("doab",503,"library.oapen.org")):
            with self.subTest(source=source),tempfile.TemporaryDirectory() as tmp:
                b=book(source,"https://publisher.example/book.pdf?token=SECRET")
                good,d=core.download_book(Client(Response(pdf())),b,tmp,("pdf",))
                original=good.read_bytes()
                c=Client(core.ProviderHTTPError(status,"https://"+host+"/book.pdf","Provider server error"))
                with self.assertRaises(core.ProviderHTTPError) as err:
                    core.download_book(c,b,tmp,("pdf",))
                self.assertIn(source,str(err.exception));self.assertIn("PDF",str(err.exception))
                self.assertIn(host,str(err.exception));self.assertNotIn("SECRET",str(err.exception))
                self.assertEqual(good.read_bytes(),original)
                self.assertEqual(len(list(Path(tmp).rglob("*.pdf"))),1)

    def test_otl_stale_declared_link_and_success_separate_record_cli(self):
        bad=otl_book(urls=["https://publisher.example/book.pdf"]);bad.external_id="stale"
        good=otl_book("College Algebra","Carl Stitz",["https://publisher.example/college.pdf"]);good.external_id="good"
        failure=core.ProviderHTTPError(404,"https://publisher.example/book.pdf","Missing or stale link")
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cli,"search_many",return_value=iter([SourceResult(bad.source,books=[bad,good])])),patch.object(cli,"PoliteClient") as factory:
                factory.return_value.__enter__.return_value=Client(failure,Response(pdf()))
                self.assertEqual(cli.main(["algebra","--download","--formats","pdf","--library-dir",tmp]),1)
            with core.CatalogDB(Path(tmp)/"catalog.sqlite") as db:
                rows={row["external_id"]:row for row in db.rows()}
                self.assertIsNone(rows["stale"]["local_path"])
                self.assertEqual(rows["good"]["identity_status"],"Source-attested")

    def test_untype_denial_not_worked_around(self):
        b=otl_book(urls=["https://publisher.example/first","https://publisher.example/second"])
        c=Client(core.ProviderHTTPError(403,"https://publisher.example/first","Access denied"))
        with self.assertRaisesRegex(core.ProviderHTTPError,"Format resolution.*Declared file resolution.*HTTP 403"):
            resolve_formats(c,b)
        self.assertEqual(len(c.calls),1)

    def test_ia_four_eager_unknown_admission_and_order(self):
        docs=[ia_record("u1"),ia_record("p1",PD),ia_record("u2"),ia_record("p2",PD),
              ia_record("u3"),ia_record("loan",PD,**{"access-restricted-item":True}),
              ia_record("negative","all rights reserved",licenseurl=PD),ia_record("p3",PD)]
        # Schedule p1, p2, u1, u2; u2 actual rights unknown.
        c=Client(ia_docs(*docs),ia_item("p1"),ia_item("p2"),ia_item("u1"),ia_item("u2",""),include=False)
        res=ia.search(c,"book",10)
        self.assertEqual([b.external_id for b in res],["u1","p1","p2","p3"])
        self.assertEqual(len(c.calls),5)
        self.assertTrue(res[-1].metadata["format_lookup_pending"])
        self.assertIn("1 qualified",c.notes[0])
        self.assertIn("1 deferred",c.notes[0])

    def test_ia_unknown_negative_private_ambiguous_never_promoted(self):
        docs=[ia_record(x) for x in ("bad","private","ambiguous","contradiction")]
        amb=Response(data={"metadata":{"title":"Book ambiguous","creator":"Author","mediatype":"texts","rights":PD},"files":[file("ambiguous.pdf")]})
        c=Client(ia_docs(*docs),ia_item("bad","all rights reserved"),ia_item("private",PD,**{"access-restricted-item":True}),amb,
                 ia_item("contradiction","all rights reserved",licenseurl=PD),include=False)
        self.assertEqual(ia.search(c,"book",10),[])
        self.assertEqual(len(c.calls),5)

    def test_ia_actual_licence_cannot_override_summary_negative(self):
        b=core.BookRecord("internet_archive","b","Book b",["Author"],metadata={"doc":{"rights":"all rights reserved","licenseurl":PD}})
        ia.resolve(Client(ia_item("b")),b)
        self.assertFalse(b.formats)

    def test_ia_stop_on_denial_budget_and_cancel(self):
        docs=[ia_record("p1",PD),ia_record("p2",PD)]+[ia_record("u"+str(i)) for i in range(3)]
        for error in (core.ProviderHTTPError(429,"https://archive.org/metadata/p2","Rate limit"),core.SearchDeadline("budget exhausted")):
            c=Client(ia_docs(*docs),ia_item("p1"),error,include=False)
            res=ia.search(c,"book",5)
            self.assertEqual([b.external_id for b in res],["p1","p2"])
            self.assertEqual(len(c.calls),3)
        c=Client(ia_docs(*docs),core.Cancelled("stopped"),include=False)
        with self.assertRaises(core.Cancelled):ia.search(c,"book",5)
        self.assertEqual(len(c.calls),2)
