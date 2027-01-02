"""Open Library discovery linked to explicitly public Internet Archive files."""
from __future__ import annotations
import re
from ..core import BookRecord, PoliteClient, require_list, Cancelled, SourceError
from . import internet_archive
from ..identity import MAX_CANDIDATES, format_assessment, assessment

def search(client: PoliteClient, query: str, limit: int = 10) -> list[BookRecord]:
    public_only=not getattr(client,"include_unavailable",True)
    q=f"({query}) AND ebook_access:public" if public_only else query
    data=client.get("https://openlibrary.org/search.json",
        params={"q":q,"limit":limit,"fields":"key,title,author_name,language,first_publish_year,ia,ebook_access,public_scan_b,has_fulltext,editions,editions.ia,editions.ebook_access"}).json()
    records=[]
    for doc in require_list(data,"docs")[:limit]:
        key=str(doc.get("key") or "")
        state=doc.get("ebook_access","")
        ia=doc.get("ia",[])
        ids=[i for i in ia if isinstance(i,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}",i)] if isinstance(ia,list) else []
        public_ids=[]
        editions=doc.get("editions") or {}
        for edition in editions.get("docs",[]) if isinstance(editions,dict) else []:
            if isinstance(edition,dict) and edition.get("ebook_access")=="public":
                public_ids.extend(i for i in (edition.get("ia") or []) if isinstance(i,str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}",i))
        ids=list(dict.fromkeys(public_ids+ids))
        public=(state=="public" or bool(public_ids) or (not state and doc.get("public_scan_b") is True))
        pending=public and bool(ids)
        metadata={"key":key,"ia":ids,"public_ia":public_ids,"format_lookup_pending":pending,"ebook_access":state,
            "source_url":"https://openlibrary.org"+key if key.startswith(("/works/","/books/")) else ""}
        if not pending:
            metadata.update(availability="borrow" if state=="borrowable" else "restricted" if state=="printdisabled" else "metadata",
                            availability_reason="Open Library identifies this as a lending-only or non-public edition." if state in ("borrowable","printdisabled") else
                            "Open Library supplied no public digital edition with an Archive identifier.")
        langs=doc.get("language") or []
        records.append(BookRecord("open_library",key or doc.get("title","unknown"),doc.get("title","Untitled"),
             doc.get("author_name") or [],language=langs[0] if langs else "",year=str(doc.get("first_publish_year","")),
             license_info="Open Library — public edition; file access and rights checked on download" if pending else "Open Library — catalogue/loan record",
             metadata=metadata))
    return records

def resolve(client,book):
    # Only actual linked public editions; no guesses or work-level grant.
    candidates=[]
    rejected=[]
    for ident in book.metadata.get("ia",[])[:3]:
        linked=BookRecord("internet_archive",ident,book.title,book.authors,
                          metadata={"format_lookup_pending":True,"source_url":book.metadata.get("source_url","")})
        try:
            linked=internet_archive.resolve(client,linked,public_scan=ident in book.metadata.get("public_ia",[]))
        except Cancelled:
            raise
        except SourceError as exc:
            if candidates:
                client.warn(f"Further linked edition lookup stopped: {exc}");break
            raise
        rejected.extend(linked.metadata.get("identity_rejections",[]))
        for c in linked.metadata.get("identity_candidates",[]):
            if c["item_relation"]=="mismatch":continue
            candidates.append(c)
    # Prefer attributable primary candidates, then record ordering. Preserve
    # same-format alternatives from the bounded linked edition set.
    candidates.sort(key=lambda c:(not c["attested"]))
    kept=[];formats={}
    for c in candidates:
        if sum(x["format"]==c["format"] for x in kept)>=MAX_CANDIDATES:continue
        if any(x["url"]==c["url"] for x in kept):continue
        kept.append(c);formats.setdefault(c["format"],c["url"])
    book.formats=formats
    book.metadata.update(format_lookup_pending=False,identity_candidates=kept,
                         identity_rejections=[dict(r,source=book.source,external_id=book.external_id) for r in rejected[:MAX_CANDIDATES]])
    book.metadata.pop("availability",None)
    if kept:
        book.license_info=kept[0]["rights"]
        book.metadata["archive_identifier"]=kept[0]["archive_identifier"]
        if any(not c["attested"] for c in kept):book.metadata["unverified_formats"]=True
        return book
    book.metadata.update(availability="metadata",
                         availability_reason=format_assessment(rejected[0]) if rejected else
                         "No unrestricted primary publication in the checked Open Library editions.")
    return book
