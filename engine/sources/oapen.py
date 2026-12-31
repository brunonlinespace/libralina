"""OAPEN's official MARCXML full-text book export (not historical REST search)."""
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from ..catalogs import search_catalogue
from ..core import BookRecord, SourceError

CATALOG="https://memo.oapen.org/file/oapen/OAPENLibrary_MARCXML_books.xml"
MARC="{http://www.loc.gov/MARC21/slim}"

def records(path):
    # Incremental XML parsing: release each record from the root immediately.
    context=ET.iterparse(path,events=("start","end"))
    first,root=next(context)
    if root.tag!=MARC+"collection":
        raise SourceError("Expected the official OAPEN MARCXML collection.")
    for event,rec in context:
        if event!="end" or rec.tag!=MARC+"record":
            continue
        def fields(*tags):
            return [f for f in rec.findall(MARC+"datafield") if f.get("tag") in tags]
        def values(tags,codes):
            return [s.text.strip() for f in fields(*tags) for s in f.findall(MARC+"subfield")
                    if s.get("code") in codes and s.text and s.text.strip()]
        title=" ".join(values(("245",),("a","b"))).strip(" /:")
        authors=values(("100","700"),("a",))
        rights="; ".join(values(("540",),("a","u")))
        links={}; source_url=""; unidentified=[]
        for field in fields("856"):
            group={s.get("code"):s.text.strip() for s in field.findall(MARC+"subfield") if s.text}
            url=group.get("u","")
            p=urlsplit(url)
            if p.scheme not in ("https","http") or p.hostname not in ("library.oapen.org","www.oapen.org","oapen.org") or p.username or p.password:
                continue
            if p.scheme=="http":
                url=url.replace("http://","https://",1)
            label=" ".join(group.get(c,"") for c in ("3","y","z")).casefold()
            mime=group.get("q","").casefold()
            if "/handle/" in p.path and "/bitstream/" not in p.path:
                source_url=url
                continue
            # A curated full-text export contains explicit download links; never
            # transform a catalogue/handle URL into an invented bitstream.
            if "download" not in label and "full text" not in label and "/bitstream/" not in p.path:
                continue
            ext="epub" if p.path.lower().endswith(".epub") or "epub" in mime else "pdf" if p.path.lower().endswith(".pdf") or "pdf" in mime else ""
            if ext:
                links.setdefault(ext,url)
            else:
                unidentified.append(url)
        ident=source_url.rsplit("/handle/",1)[-1] if source_url else rec.findtext(MARC+"controlfield[@tag='001']","")
        restricted=any(mark in rights.casefold() for mark in ("access restricted","restricted access","embargo","not available"))
        if title and ident:
            metadata={"source_url":source_url,"format_lookup_pending":False}
            if unidentified and not restricted and not links:
                metadata.update({"untyped_download_links":unidentified,"format_lookup_pending":True})
            if restricted:
                links={}
                metadata.update({"availability":"restricted","availability_reason":"OAPEN export marks the record as restricted."})
            book=BookRecord("oapen",ident,title,authors,
                language="; ".join(values(("041",),("a",))),year=(" ".join(values(("264","260"),("c",))))[:4],
                license_info=rights or "OAPEN — full-text book export; consult title licence",
                formats=links,metadata=metadata)
            yield book," ".join(values(("650","653"),("a","x")))
        root.remove(rec)

def search(client,query,limit=10):
    return search_catalogue(client,"oapen",CATALOG,records,query,limit,86400)

def resolve(client,book):
    # The export sometimes labels an untyped URI as a full-text download.
    # Inspect the actual response headers without storing the response body.
    for url in book.metadata.get("untyped_download_links",[])[:3]:
        with client.get(url,stream=True) as response:
            mime=response.headers.get("Content-Type","").lower()
            disposition=response.headers.get("Content-Disposition","").lower()
            ext="pdf" if "application/pdf" in mime or ".pdf" in disposition else "epub" if "application/epub+zip" in mime or ".epub" in disposition else ""
            if ext:
                book.formats.setdefault(ext,url)
                break
    book.metadata["format_lookup_pending"]=False
    if not book.formats:
        book.metadata.update(availability="metadata",availability_reason="OAPEN full-text export did not identify a supported file; open its source record.")
    return book
