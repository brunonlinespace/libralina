from __future__ import annotations

import xml.etree.ElementTree as ET
import re

from ..core import BookRecord, PoliteClient, openly_licensed, SourceError


def search(client: PoliteClient, query: str, limit: int = 10) -> list[BookRecord]:
    # Gallica SRU API returns MODS/Dublin Core records with ARK identifiers.
    escaped = query.replace("\\", "\\\\").replace('"', '\\"')
    xml_bytes = client.get(
        "https://openapi.bnf.fr/recherche/sru/gallica/1.0.0/sru",
        params={
            "version": "1.2",
            "operation": "searchRetrieve",
            "query": f'gallica all "{escaped}"',
            "maximumRecords": limit,
        },
    ).content
    root = ET.fromstring(xml_bytes)
    ns = {
        "srw": "http://www.loc.gov/zing/srw/",
        "dc": "http://purl.org/dc/elements/1.1/",
    }
    diag=root.find(".//{http://www.loc.gov/zing/srw/diagnostic/}diagnostic")
    if diag is not None:
        raise SourceError("Gallica SRU diagnostic: " + " ".join(x.strip() for x in diag.itertext() if x.strip()))
    if not root.tag.endswith("searchRetrieveResponse") and not root.findall(".//srw:recordData", ns):
        raise SourceError("Unexpected Gallica SRU response; no search response envelope.")
    records: list[BookRecord] = []
    for rec in root.findall(".//srw:recordData", ns):
        ark = next((el.text.strip() for el in rec.findall(".//dc:identifier",ns) if el.text and el.text.strip().startswith(("https://gallica.bnf.fr/ark:/12148/","http://gallica.bnf.fr/ark:/12148/"))),"")
        ark_id = ark.rsplit("/", 1)[-1] if ark else ""
        title = (rec.findtext(".//dc:title", default="Untitled", namespaces=ns) or "Untitled").strip()
        creator = (rec.findtext(".//dc:creator", default="", namespaces=ns) or "").strip()
        date = (rec.findtext(".//dc:date", default="", namespaces=ns) or "")[:4]
        formats: dict[str, str] = {}
        rights = "; ".join(el.text.strip() for el in rec.findall(".//dc:rights",ns) if el.text)
        if openly_licensed(rights) and re.fullmatch(r"b(?:tv1b|pt6k)[a-zA-Z0-9]+",ark_id):
            formats["pdf"] = f"https://gallica.bnf.fr/ark:/12148/{ark_id}.pdf"
            # Published official full-document OCR endpoint (deprecated but
            # still documented). Separate from the original PDF; not an access bypass.
            formats["txt"] = f"https://openapi.bnf.fr/texte/brut/gallica/1.0.0/ark:/12148/{ark_id}.texteBrut"
        records.append(
            BookRecord(
                source="gallica",
                external_id=ark_id or title,
                title=title,
                authors=[creator] if creator else [],
                language=(rec.findtext(".//dc:language",default="",namespaces=ns) or ""),
                year=date,
                license_info=rights or "BnF Gallica — rights not confirmed; metadata only",
                formats=formats,
                metadata={"ark": ark,"source_url":ark, "unverified_formats":bool(formats), "availability_reason":"Gallica did not supply adequate rights information or a supported digitised identifier."},
            )
        )
    return records[:limit]