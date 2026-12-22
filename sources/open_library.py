"""Open Library discovery linked to explicitly public Internet Archive files."""
from __future__ import annotations
import re
from ..core import BookRecord, PoliteClient, require_list, Cancelled, SourceError
from . import internet_archive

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
    # Try a bounded set of the actual Archive editions referenced by Open Library.
    # Public availability of a work is not a grant to access a restricted edition.
    for ident in book.metadata.get("ia",[])[:3]:
        linked=BookRecord("internet_archive",ident,book.title,book.authors,metadata={"format_lookup_pending":True})
        linked=internet_archive.resolve(client,linked,public_scan=ident in book.metadata.get("public_ia",[]))
        if linked.formats:
            book.formats=linked.formats
            book.license_info=linked.license_info
            book.metadata.update(archive_identifier=ident,format_lookup_pending=False)
            book.metadata.pop("availability",None)
            return book
    book.metadata.update(format_lookup_pending=False,availability="metadata",
                         availability_reason="No unrestricted, publicly offered supported file in the checked Open Library editions.")
    return book
