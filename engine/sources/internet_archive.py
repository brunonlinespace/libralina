"""Focused book discovery and bounded rights-aware Archive file resolution."""
import re
from urllib.parse import quote
from ..core import BookRecord, PoliteClient, openly_licensed, require_list, require_mapping, Cancelled, diagnostic, download_candidate, check_cancel, stop_provider_lookup
from ..identity import compare, values, norm, assessment, format_assessment, MAX_CANDIDATES

MAX_EAGER=2
MAX_PUBLIC_EAGER=4

def _flag(value):
    if isinstance(value,list):
        return any(_flag(v) for v in value)
    return str(value).strip().lower() not in ("","none","false","0","no","[]")

def _positive_rights(rights):
    return openly_licensed(rights)

def _negative_rights(rights):
    v=str(rights).casefold().replace("not in copyright","no copyright").replace("not_in_copyright","no copyright")
    return any(s in v for s in ("all rights reserved","in copyright","restricted","not public domain","rights reserved","not open access","permission required","embargo","loan only","lending only"))

def resolve(client,book,public_scan=False):
    ident=str(book.external_id)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}",ident):
        raise ValueError("Invalid Internet Archive identifier.")
    meta=client.get(f"https://archive.org/metadata/{quote(ident,safe='')}").json()
    if not isinstance(meta,dict) or not isinstance(meta.get("metadata"),dict) or not isinstance(meta.get("files"),list):
        raise ValueError("Internet Archive returned incomplete item metadata; access cannot be verified.")
    info=meta["metadata"]
    doc=book.metadata.get("doc",{})
    rights_values=[v for v in (info.get("licenseurl"),info.get("rights"),doc.get("licenseurl"),doc.get("rights")) if v]
    rights=next((v for v in rights_values if _negative_rights(v)),rights_values[0] if rights_values else "")
    restricted=any(_flag(v) for v in (meta.get("is_dark"),info.get("access-restricted-item"),info.get("is_dark"),
                                    info.get("lending_identifier"),info.get("loans__status__status"),doc.get("access-restricted-item"),
                                    doc.get("is_dark"),doc.get("lending_identifier"),doc.get("loans__status__status")))
    # Explicitly public Open Library searches can refer to several scans;
    # only accept actually public files without a contradictory rights statement.
    allowed=not restricted and not any(_negative_rights(v) for v in rights_values) and (
        any(_positive_rights(v) for v in rights_values) or public_scan)
    if allowed and not _positive_rights(rights):
        rights=next((v for v in rights_values if _positive_rights(v)),rights)
    formats={}
    candidates=[]
    rejected=[]
    titles=values(info.get("title"))
    creators=values(info.get("creator"))
    relation=compare(book,titles,creators)
    media=str(info.get("mediatype") or "").casefold()
    collections=set(values(info.get("collection")))
    # DS Legacy Data identifies copies of legacy union-catalogue data, not
    # proof of manuscript scans. Confirmed via the collection's own metadata.
    # A documented primary file must establish itself independently.
    catalogue_data="ds-legacy-data" in collections
    scan_context=bool(info.get("scanningcenter") or
                      str(info.get("scanner","")).casefold().startswith("scribe"))
    def reject(state,reason,c=None):
        context={"archive_identifier":ident,"item_title":"; ".join(titles),"item_authors":creators,
                 "rights":str(rights)}
        context.update(c or {})
        rejected.append(assessment(book,state,reason,context,
                                   {"titles":titles,"authors":creators} if state=="mismatch" else None))
    if allowed and media and media!="texts":
        reject("ancillary",f"Archive item media type {media} is not a text publication")
    elif allowed and relation=="mismatch":
        reject("mismatch","Archive item title and creators conflict with selected publication",
               {"item_title":"; ".join(titles),"item_authors":creators})
    elif allowed:
        for file in meta["files"]:
            if not isinstance(file,dict) or _flag(file.get("private","")):
                continue
            name=file.get("name") or ""
            if not isinstance(name,str) or not name or any(p in ("",".","..") for p in name.split("/")):
                continue
            low=name.lower()
            ext="epub" if low.endswith(".epub") else "pdf" if low.endswith(".pdf") else "txt" if low.endswith("_djvu.txt") else ""
            if not ext:continue
            fmt=str(file.get("format") or "").strip().casefold()
            file_role=norm(" ".join(values(file.get("title"))+values(file.get("description"))+values(file.get("role"))))
            explicit_ancillary=any(re.search(r"\b"+term+r"\b",file_role)
                                   for term in ("cover","cd insert","preview","search results","catalogue record","index","supplement"))
            # Filename indicators support explicit roles, not arbitrary substring
            # rejection (e.g. a book about covers). LCP is unsupported encryption.
            auxiliary_name=bool(re.search(r"(?:^|[_ .-])(?:cd[_ .-]?(?:cover|insert)|cover[_ .-]?art|sample|preview)(?:[_ .-]|$)",low))
            c={"format":ext,"url":f"https://archive.org/download/{quote(ident,safe='')}/{quote(name,safe='/')}",
               "archive_identifier":ident,"file_name":name,"file_format":fmt,"file_source":file.get("source",""),
               "item_title":"; ".join(titles),"item_authors":creators,"item_relation":relation,
               "rights":str(rights),"role":"candidate","attested":False}
            if explicit_ancillary or "encrypted" in fmt or low.endswith("_lcp.epub"):
                reject("ancillary","Archive file is marked as accessory, preview or encrypted",c);continue
            # A primary scan container or a text derivative with actual scanning
            # provenance is stronger than an original arbitrary 'Text PDF'.
            # Genuine born-digital publications can also have explicit ISBN/DOI.
            primary_scan=(fmt=="image container pdf" or
                          (scan_context and fmt in ("text pdf","additional text pdf","pdf","epub","djvutxt")))
            publication_id=bool(info.get("isbn") or info.get("doi"))
            linked_derivative=bool(file.get("original")) and fmt in ("epub","djvutxt","additional text pdf","text pdf")
            if catalogue_data and not primary_scan:
                reject("inconclusive","Legacy union-catalogue data; primary manuscript file not established",c);continue
            # A matching native EPUB can establish identity from its package.
            # PDF/TXT need stronger provenance than the extension alone.
            if media=="texts" and relation in ("matched","title_only") and (
                primary_scan or (publication_id and fmt in ("text pdf","image container pdf","pdf","epub","djvutxt"))
                or (linked_derivative and scan_context)) and not auxiliary_name:
                c.update(role="primary",attested=True)
            candidates.append(c)
        # Explicit original scan/container before generic format derivatives.
        def rank(c):
            return (c["format"],not c["attested"],c["file_format"]!="image container pdf",
                    c["file_source"]!="original",c["file_name"].casefold())
        candidates.sort(key=rank)
        # OCR legitimately derived from an independently established scan in
        # the same text item. A generic catalogue PDF cannot confer this status.
        if any(c["attested"] and c["format"]=="pdf" for c in candidates):
            for c in candidates:
                if c["format"]=="txt" and c["file_format"]=="djvutxt":
                    c.update(role="primary",attested=True)
        # Keep potential EPUB and ambiguous records discoverable with the
        # unverified label. The acquisition gate will refuse unsupported identity.
        kept=[]
        for c in candidates:
            if sum(x["format"]==c["format"] for x in kept)>=MAX_CANDIDATES:continue
            formats.setdefault(c["format"],c["url"]);kept.append(c)
        candidates=kept
    book.formats=formats
    book.license_info=str(rights or ("Public Open Library edition; check title rights for reuse" if public_scan and allowed else "Archive item — rights not confirmed"))
    for c in candidates:c["rights"]=book.license_info
    book.metadata.update(format_lookup_pending=False,identity_candidates=candidates,identity_rejections=rejected[:MAX_CANDIDATES])
    book.metadata.pop("availability",None)
    book.metadata.pop("unverified_formats",None)
    if formats and any(not c["attested"] for c in candidates):
        book.metadata["unverified_formats"]=True
    if not formats:
        book.metadata.update(availability="restricted" if restricted else "metadata",
            availability_reason="Archive identifies this as restricted or lending-only." if restricted else
            "No openly licensed, non-private supported file was published for this Archive item." if not allowed else
            format_assessment(rejected[0]) if rejected else "No primary EPUB, PDF or OCR text file was established for this Archive item.")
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
    positives=[]
    unknown=[]
    excluded=0
    seen=set()
    for doc in docs:
        check_cancel(getattr(client,"cancel",None))
        ident=doc.get("identifier")
        if not ident or str(ident) in seen:continue
        seen.add(str(ident))
        creator=doc.get("creator",[])
        authors=creator if isinstance(creator,list) else [str(creator)] if creator else []
        title=doc.get("title") or ident
        if isinstance(title,list): title=title[0] if title else ident
        restricted=any(_flag(doc.get(k)) for k in ("access-restricted-item","is_dark","lending_identifier","loans__status__status"))
        rights_values=[v for v in (doc.get("licenseurl"),doc.get("rights")) if v]
        denied=restricted or any(_negative_rights(v) for v in rights_values)
        positive=not denied and any(_positive_rights(v) for v in rights_values)
        rights=next((v for v in rights_values if _negative_rights(v)),next((v for v in rights_values if _positive_rights(v)),rights_values[0] if rights_values else ""))
        if not include and denied:
            excluded+=1;continue
        metadata={"doc":doc,"source_url":f"https://archive.org/details/{quote(str(ident),safe='')}",
                  "format_lookup_pending":not denied}
        if denied:
            metadata.update(availability="restricted" if restricted else "metadata",
                            availability_reason="Archive marks this item as restricted." if restricted else "Archive summary contains an explicit negative rights statement.")
        book=BookRecord("internet_archive",ident,title,authors,year=str(doc.get("date",""))[:4],
             license_info=str(rights or "Archive access to be checked"),metadata=metadata)
        records.append(book)
        if not denied:
            (positives if positive else unknown).append(book)
        if include and len(records)>=limit:break

    if include:
        for book in [b for b in records if b.metadata["format_lookup_pending"]][:MAX_EAGER]:
            try:resolve(client,book)
            except Cancelled:raise
            except Exception as exc:
                client.warn(f"{book.title}: format lookup deferred — {diagnostic(exc)}")
                break
        return records

    # Share four existing-budget eager slots between known-open and unknown
    # summaries. Relevance order is preserved in the returned records. At least
    # two unknown checks when both groups are available; spare slots can be
    # used by either group. Never fetch publication files during search.
    scheduled=positives[:2]+unknown[:2]
    if len(scheduled)<MAX_PUBLIC_EAGER:
        scheduled+=(positives[2:]+unknown[2:])[:MAX_PUBLIC_EAGER-len(scheduled)]
    proven=set()
    checked_unknown=0
    unknown_ids={id(b) for b in unknown}
    for book in scheduled:
        try:
            check_cancel(getattr(client,"cancel",None))
            resolve(client,book)
            if id(book) in unknown_ids:
                checked_unknown+=1
                # Since the summary was unknown, allowed candidates now require
                # an actual positive item licence; ambiguous non-EPUB roles do
                # not qualify as primary publications.
                if (_positive_rights(book.license_info) and download_candidate(book) and
                    any(c.get("attested") or c["format"] in ("epub","kepub")
                        for c in book.metadata.get("identity_candidates",[]))):
                    proven.add(id(book))
        except Cancelled:raise
        except Exception as exc:
            client.warn(f"{book.title}: format lookup deferred — {diagnostic(exc)}")
            if stop_provider_lookup(exc):break
            # Other isolated provider/record errors are still bounded by cap.
    positive_ids={id(b) for b in positives}
    eligible=[b for b in records if (id(b) in proven or
              (id(b) in positive_ids and download_candidate(b)))]
    withheld=checked_unknown-len(proven)
    deferred=len(unknown)-checked_unknown
    if excluded or unknown:
        getattr(client,"note",lambda _:None)(
            f"Archive rights lookup: {checked_unknown} unknown-summary item(s) assessed, {len(proven)} qualified, "
            f"{withheld} withheld, {deferred} deferred; {excluded} explicit negative/restricted summary record(s) excluded. "
            "Include catalogue-only records to review withheld/unchecked records.")
    return eligible[:limit]
