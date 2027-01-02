"""Official Project Gutenberg machine-readable CSV and per-ebook RDF."""
import csv
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from ..catalogs import search_catalogue
from ..core import BookRecord, SourceError

CATALOG = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv"
NS={"pg":"http://www.gutenberg.org/2009/pgterms/","dc":"http://purl.org/dc/terms/","rdf":"http://www.w3.org/1999/02/22-rdf-syntax-ns#","dc11":"http://purl.org/dc/elements/1.1/"}
ABOUT="{"+NS["rdf"]+"}about"

def records(path):
    with path.open("r",encoding="utf-8-sig",newline="") as stream:
        reader=csv.DictReader(stream, strict=True)
        if not {"Text#","Type","Title","Authors","Language"}.issubset(reader.fieldnames or []):
            raise SourceError("Unexpected Gutenberg CSV header; expected official pg_catalog.csv.")
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise SourceError("Gutenberg CSV contains a malformed record.")
            ident=(row.get("Text#") or "").strip()
            title=(row.get("Title") or "").strip()
            if not ident.isdecimal() or not title or (row.get("Type") or "").casefold()!="text":
                continue
            authors=[a.strip() for a in (row.get("Authors") or "").split(";") if a.strip()]
            yield BookRecord("gutenberg",ident,title,authors,
                language=(row.get("Language") or "").split(";")[0].strip(),
                license_info="Project Gutenberg — rights and formats verified on selected item",
                metadata={"format_lookup_pending":True,"source_url":"https://www.gutenberg.org/ebooks/"+ident,
                    "gutenberg_release_date":row.get("Issued","")})," ".join((row.get("Subjects") or "",row.get("Bookshelves") or ""))

def search(client, query, limit=10):
    return search_catalogue(client,"gutenberg",CATALOG,records,query,limit,7*86400)

def resolve(client, book):
    ident=str(book.external_id)
    if not re.fullmatch(r"[0-9]+",ident):
        raise SourceError("Invalid Project Gutenberg ID. Search the catalogue again.")
    response=client.get(f"https://www.gutenberg.org/cache/epub/{ident}/pg{ident}.rdf")
    root=ET.fromstring(response.content)
    ebook=root.find(".//pg:ebook",NS)
    if ebook is None or ebook.get(ABOUT,"").rstrip("/").split("/")[-1]!=ident:
        raise SourceError("Gutenberg RDF did not identify the requested ebook.")
    rights="; ".join(t.strip() for e in ebook.findall("dc:rights",NS) for t in e.itertext() if t.strip())
    book.license_info=rights or "Project Gutenberg — rights not confirmed"
    book.metadata["format_lookup_pending"]=False
    book.formats={}
    if "public domain in the usa" not in rights.casefold():
        book.metadata["availability"]="metadata"
        book.metadata["availability_reason"]="Project Gutenberg did not identify this edition as public domain in the USA."
        return book
    ranked={}
    for file in ebook.findall("dc:hasFormat/pg:file",NS):
        url=file.get(ABOUT,"")
        p=urlsplit(url)
        if p.scheme not in ("https","http") or p.hostname not in ("www.gutenberg.org","gutenberg.org") or p.username or p.password:
            continue
        # The official RDF may use HTTP links; upgrade the provider's own links to HTTPS.
        url=url.replace("http://","https://",1) if p.scheme=="http" else url
        if p.path.lower().endswith((".zip",".rdf",".jpg",".png",".gif")):
            continue
        mime=" ".join(t.strip() for e in file.findall("dc:format",NS) for t in e.itertext() if t.strip()).lower()
        ext="epub" if "application/epub+zip" in mime else "txt" if "text/plain" in mime else "html" if "text/html" in mime else "pdf" if "application/pdf" in mime else ""
        if not ext:
            continue
        score=3 if "epub3" in p.path or "images-3.epub" in p.path else 2 if "images" in p.path and "noimages" not in p.path else 1
        if ext not in ranked or score>ranked[ext][0]:
            ranked[ext]=(score,url)
    book.formats={ext:item[1] for ext,item in ranked.items()}
    if not book.formats:
        book.metadata["availability"]="metadata"
        book.metadata["availability_reason"]="Official RDF did not publish a matching supported file."
    return book
