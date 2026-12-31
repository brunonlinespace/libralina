"""Focused book discovery and bounded rights-aware Archive file resolution."""
import re
from urllib.parse import quote
from ..core import BookRecord, PoliteClient, openly_licensed, require_list, require_mapping, Cancelled, diagnostic

MAX_EAGER=2

def _flag(value):
    if isinstance(value,list):
        return any(_flag(v) for v in value)
    return str(value).strip().lower() not in ("","none","false","0","no","[]")

def _positive_rights(rights):
    return openly_licensed(rights)

def _negative_rights(rights):
    v=str(rights).casefold().replace("not in copyright","no copyright").replace("not_in_copyright","no copyright")
    return any(s in v for s in ("all rights reserved","in copyright","restricted","not public domain","rights reserved"))

def resolve(client,book,public_scan=False):
    ident=str(book.external_id)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}",ident):
        raise ValueError("Invalid Internet Archive identifier.")
    meta=client.get(f"https://archive.org/metadata/{quote(ident,safe='')}").json()
    if not isinstance(meta,dict) or not isinstance(meta.get("metadata"),dict) or not isinstance(meta.get("files"),list):
        raise ValueError("Internet Archive returned incomplete item metadata; access cannot be verified.")
    info=meta["metadata"]
    doc=book.metadata.get("doc",{})
    rights=info.get("licenseurl") or info.get("rights") or doc.get("licenseurl") or doc.get("rights") or ""
    restricted=any(_flag(v) for v in (meta.get("is_dark"),info.get("access-restricted-item"),info.get("is_dark"),
                                    info.get("lending_identifier"),info.get("loans__status__status"),doc.get("access-restricted-item")))
    # Explicitly public Open Library searches can refer to several scans;
    # only accept actually public files without a contradictory rights statement.
    allowed=not restricted and not _negative_rights(rights) and (_positive_rights(rights) or public_scan)
    formats={}
    for file in meta["files"] if allowed else []:
        if not isinstance(file,dict) or _flag(file.get("private","")):
            continue
        name=file.get("name") or ""
        if not isinstance(name,str) or any(p in ("",".","..") for p in name.split("/")):
            continue
        low=name.lower()
        url=f"https://archive.org/download/{quote(ident,safe='')}/{quote(name,safe='/')}"
        if low.endswith(".epub"):
            formats.setdefault("epub",url)
        elif low.endswith(".pdf"):
            formats.setdefault("pdf",url)
        elif low.endswith("_djvu.txt"):
            formats.setdefault("txt",url)
    book.formats=formats
    book.license_info=str(rights or ("Public Open Library edition; check title rights for reuse" if public_scan and allowed else "Archive item — rights not confirmed"))
    book.metadata["format_lookup_pending"]=False
    book.metadata.pop("availability",None)
    if not formats:
        book.metadata.update(availability="restricted" if restricted else "metadata",
            availability_reason="Archive identifies this as restricted or lending-only." if restricted else
            "No openly licensed, non-private supported file was published for this Archive item." if not allowed else
            "No EPUB, PDF or OCR text file was published for this Archive item.")
    return book

def search(client: PoliteClient,query: str,limit: int=10):
    include=getattr(client,"include_unavailable",True)
    # Search bibliographic fields, not arbitrary text in spammy descriptions.
    tokens=re.findall(r"[^\W_]+",query,flags=re.UNICODE)
    if not tokens:
        return []
    q=" AND ".join(f'(title:"{token}" OR creator:"{token}" OR subject:"{token}")' for token in tokens)+" AND mediatype:texts"
    if not include:
        q+=" AND -access-restricted-item:true"
    data=client.get("https://archive.org/advancedsearch.php",params={"q":q,
        "fl[]":["identifier","title","creator","date","licenseurl","rights","access-restricted-item"],
        "output":"json","rows":min(100,limit if include else limit*3),"page":1}).json()
    docs=require_list(require_mapping(data,"response"),"docs")
    records=[]
    excluded=0
    for doc in docs:
        ident=doc.get("identifier")
        if not ident: continue
        creator=doc.get("creator",[])
        authors=creator if isinstance(creator,list) else [str(creator)] if creator else []
        title=doc.get("title") or ident
        if isinstance(title,list): title=title[0] if title else ident
        restricted=_flag(doc.get("access-restricted-item"))
        rights=doc.get("licenseurl") or doc.get("rights") or ""
        # Unknown rights records can be reviewed with catalogue mode; do
        # not present them as probable downloads by default.
        if not include and (restricted or not _positive_rights(rights) or _negative_rights(rights)):
            excluded+=1
            continue
        metadata={"doc":doc,"source_url":f"https://archive.org/details/{quote(str(ident),safe='')}",
                  "format_lookup_pending":not restricted and not _negative_rights(rights)}
        if restricted:
            metadata.update(availability="restricted",availability_reason="Archive marks this item as restricted.")
        records.append(BookRecord("internet_archive",ident,title,authors,year=str(doc.get("date",""))[:4],
             license_info=str(rights or "Archive access to be checked"),metadata=metadata))
        if len(records)>=limit: break
    if excluded:
        getattr(client,"note",lambda _:None)(f"{excluded} inspected catalogue records do not explicitly identify open rights. Include catalogue-only records to review them.")
    for book in [b for b in records if b.metadata["format_lookup_pending"]][:MAX_EAGER]:
        try:
            resolve(client,book)
        except Cancelled:
            raise
        except Exception as exc:
            client.warn(f"{book.title}: format lookup deferred — {diagnostic(exc)}")
            break
    return records
