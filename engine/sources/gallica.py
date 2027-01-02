from __future__ import annotations

import xml.etree.ElementTree as ET
import re
import unicodedata
from urllib.parse import urlsplit

from ..core import BookRecord, PoliteClient, openly_licensed, SourceError

NS={"srw":"http://www.loc.gov/zing/srw/","dc":"http://purl.org/dc/elements/1.1/"}


def _values(rec,key):
    return [el.text.strip() for el in rec.findall(".//dc:"+key,NS) if el.text and el.text.strip()]


def _fold(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD",value.casefold())
                            if not unicodedata.combining(c)).split())


def _document_role(title,types,relations):
    """Positive monograph metadata, not a filename/ARK-prefix heuristic."""
    t=_fold(title)
    kinds={_fold(k) for k in types}
    if not t or t in ("untitled","sans titre","[sans titre]","[untitled]"):
        return "unclear"
    if kinds & {"image","image fixe","still image","illustration","photographie","photograph",
                "carte","map","sound","son","video","moving image","objet","object"}:
        return "non-book"
    if kinds & {"chapter","chapitre","article","part","partie","fragment","extract","extrait"} or \
        re.match(r"^(?:chapitre|chapter)\s+(?:[ivxlcdm]+|\d+)\b",t) or any(
        re.match(r"^(?:is part of|part of|fait partie de|extrait de|chapitre de)\s*:",_fold(r)) for r in relations):
        return "part"
    if kinds & {"periodical","periodique","serial","publication en serie","newspaper","journal"}:
        return "non-book"
    if kinds & {"monographie imprimee","printed monograph","monograph","monographie","book","livre"}:
        return "book"
    # A generic text or manuscript alone is not proof of a whole volume.
    return "unclear"


def search(client: PoliteClient, query: str, limit: int = 10) -> list[BookRecord]:
    escaped = query.replace("\\", "\\\\").replace('"', '\\"')
    xml_bytes = client.get(
        "https://openapi.bnf.fr/recherche/sru/gallica/1.0.0/sru",
        params={"version":"1.2","operation":"searchRetrieve",
                "query":f'gallica all "{escaped}"',"maximumRecords":limit},
    ).content
    root = ET.fromstring(xml_bytes)
    diag=root.find(".//{http://www.loc.gov/zing/srw/diagnostic/}diagnostic")
    if diag is not None:
        raise SourceError("Gallica SRU diagnostic: " + " ".join(x.strip() for x in diag.itertext() if x.strip()))
    if not root.tag.endswith("searchRetrieveResponse") and not root.findall(".//srw:recordData", NS):
        raise SourceError("Unexpected Gallica SRU response; no search response envelope.")
    records=[]
    for rec in root.findall(".//srw:recordData",NS):
        ark="";ark_id=""
        for value in _values(rec,"identifier"):
            p=urlsplit(value)
            if p.scheme in ("http","https") and p.netloc=="gallica.bnf.fr" and re.fullmatch(r"/ark:/12148/[A-Za-z0-9]+",p.path):
                ark="https://gallica.bnf.fr"+p.path;ark_id=p.path.rsplit("/",1)[-1];break
        title=next(iter(_values(rec,"title")),"Untitled")
        creator=next(iter(_values(rec,"creator")),"")
        date=next(iter(_values(rec,"date")),"")[:4]
        rights="; ".join(_values(rec,"rights"))
        types=_values(rec,"type")
        relations=_values(rec,"relation")
        role=_document_role(title,types,relations)
        formats={}
        if role!="book":
            reason={"part":"Gallica identifies a chapter or part, not a complete book.",
                    "non-book":"Gallica identifies a non-book document.",
                    "unclear":"Gallica does not establish a complete book/volume from document metadata."}[role]
        elif not openly_licensed(rights):
            reason="Gallica did not establish open rights for this document."
        elif not re.fullmatch(r"b(?:tv1b|pt6k)[a-zA-Z0-9]+",ark_id):
            reason="Gallica did not supply a supported digitised identifier for the existing PDF/OCR routes."
        else:
            formats["pdf"]=f"https://gallica.bnf.fr/ark:/12148/{ark_id}.pdf"
            formats["txt"]=f"https://openapi.bnf.fr/texte/brut/gallica/1.0.0/ark:/12148/{ark_id}.texteBrut"
            reason="PDF and OCR text are independent, unverified provider routes. OCR is a text representation."
        records.append(BookRecord(source="gallica",external_id=ark_id or title,title=title,
            authors=[creator] if creator else [],language=next(iter(_values(rec,"language")),""),year=date,
            license_info=rights or "BnF Gallica — rights not confirmed; metadata only",formats=formats,
            metadata={"ark":ark,"source_url":ark,"document_role":role,"document_types":types,
                      "unverified_formats":bool(formats),"availability_reason":reason}))
    return records[:limit]
