"""Bounded publication identity assessment for Libralina's three affected sources.

No network or GUI dependency. Source attribution is not embedded verification.
PDF identity depends on provider/file-role evidence, not a home-grown PDF parser.
"""
from pathlib import PurePosixPath
import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit
from xml.etree.ElementTree import fromstring, ParseError
import zipfile

AFFECTED = frozenset(("internet_archive", "open_library", "open_textbook_library"))
ACCEPTED = frozenset(("matched", "source_attested"))
LABELS = {"matched":"Identity matched", "source_attested":"Source-attested",
          "inconclusive":"Identity inconclusive", "mismatch":"Identity mismatch",
          "ancillary":"Ancillary file", "legacy":"Legacy — unverified",
          "changed":"File changed — unverified", "failed":"Acquisition failed"}
MAX_CANDIDATES = 3
MAX_XML = 256 * 1024
MAX_ROOTFILES = 8
MAX_ENTRIES = 30000
DC = "{http://purl.org/dc/elements/1.1/}"

class IdentityRejected(ValueError):
    def __init__(self, assessment):
        self.assessment = assessment
        super().__init__(format_assessment(assessment))

def values(value):
    return [str(x).strip()[:1024] for x in (value if isinstance(value,(list,tuple)) else [value])
            if isinstance(x,str) and x.strip()][:32]

def norm(value):
    folded = unicodedata.normalize("NFKD", value.casefold())
    return " ".join(re.findall(r"[^\W_]+", "".join(c for c in folded if not unicodedata.combining(c))))

def title_match(a, b):
    if not norm(a) or not norm(b):
        return False
    if norm(a) == norm(b):
        return True
    # Subtitles separated by a genuine bibliographic delimiter, not arbitrary
    # token containment (e.g. Elementary Algebra != Elementary Linear Algebra).
    def base(s):
        return norm(re.split(r"\s*[:：]\s*|\s+[–—]\s+", s, maxsplit=1)[0])
    # Do not strip a volume/part/edition qualifier when both specify one.
    def qualifiers(s):
        return re.findall(r"\b(?:vol(?:ume)?|part|book|edition)\s+([0-9]+|[ivxlcdm]+)\b",norm(s))
    qa,qb=qualifiers(a),qualifiers(b)
    if qa and qb and qa!=qb:
        return False
    return bool(base(a) and base(a)==base(b))

def author_match(a,b):
    def parts(s):
        return [x for x in norm(s).split() if not x.isdecimal()]
    aa,bb=parts(a),parts(b)
    if not aa or not bb:
        return False
    if sorted(aa)==sorted(bb):
        return True
    # Permuted author order and initials; surname alone is not a strong
    # contradiction or strong match unless the longer name actually includes it.
    if len(aa)==1 or len(bb)==1:
        return (aa[0] in bb if len(aa)==1 else bb[0] in aa)
    if len(aa)!=len(bb):
        return False
    return any(x==y and len(x)>1 for x in aa for y in bb) and all(
        any(x==y or (len(x)==1 and y.startswith(x)) or (len(y)==1 and x.startswith(y))
            for y in bb) for x in aa)

def compare(book, titles, authors):
    expected=[book.title]+values(book.metadata.get("alternate_titles"))
    titles,authors=values(titles),values(authors)
    t=any(title_match(a,b) for a in expected for b in titles)
    a=any(author_match(x,y) for x in values(book.authors) for y in authors)
    if titles and not t and authors and book.authors and not a:
        return "mismatch"
    if not titles and a:return "partial"
    if t and (a or not authors or not book.authors):
        return "matched" if a or not book.authors else "title_only"
    # A different title or author alone may be a variant/contributor, but
    # it is not a positive identity assessment.
    return "inconclusive"

def safe_url(value):
    try:
        p=urlsplit(value)
        if not p.hostname or p.username or p.password:
            return ""
        # Strip URL matrix parameters, including ;jsessionid, as well as
        # query/fragment values. Diagnostics and persisted evidence never need
        # a provider's session token to identify the responding public path.
        path=re.sub(r"(?i)(?:;|%3b)[^/]*","",p.path)
        return urlunsplit((p.scheme,p.netloc,path,"",""))[:2048]
    except (ValueError,TypeError):
        return ""

def assessment(book, state, reason, candidate=None, observed=None, final_url=""):
    c=candidate or {}
    return {"state":state, "reason":str(reason)[:2048], "source":book.source,
            "external_id":book.external_id, "expected_title":book.title,
            "expected_authors":values(book.authors), "expected_identifiers":values(book.metadata.get("isbn")),
            "source_record":safe_url(book.metadata.get("source_url","")),
            "licence":str(c.get("rights",book.license_info))[:1024],
            "archive_identifier":c.get("archive_identifier",""), "format":c.get("format",""),
            "role":c.get("role",""), "file_name":c.get("file_name",""),
            "item_title":c.get("item_title",""), "item_authors":c.get("item_authors",[]),
            "requested_url":safe_url(c.get("url","")), "response_url":safe_url(final_url),
            "observed":observed or {}}

def format_assessment(a):
    label=LABELS.get(a.get("state"),a.get("state","Identity"))
    observed=a.get("observed") or {}
    extra=""
    if observed.get("titles") or observed.get("authors"):
        extra=f" Expected {a.get('expected_title','')} / {', '.join(a.get('expected_authors',[]))}; observed {', '.join(observed.get('titles',[]))} / {', '.join(observed.get('authors',[]))}."
    return f"{label}: {a.get('reason','')}.{extra}"+(" Open the source record or select another offered format." if a.get("state") not in ACCEPTED else "")

def _xml(z,path):
    info=z.getinfo(path)
    if info.file_size>MAX_XML or info.flag_bits&1:
        raise ValueError("EPUB identity XML exceeds limit or is encrypted")
    data=z.read(info)
    # Reject DTD/entity declarations even for UTF-16/32 encodings. No external
    # documents, entities, archive extraction or evaluation of publication code.
    check=data.replace(b"\x00",b"").upper()
    if b"<!DOCTYPE" in check or b"<!ENTITY" in check:
        raise ValueError("EPUB identity XML contains forbidden declarations")
    return fromstring(data)

def epub_metadata(path):
    """Metadata from each bounded, actual package rootfile, not arbitrary ZIP entries."""
    with zipfile.ZipFile(path) as z:
        if len(z.infolist())>MAX_ENTRIES:
            raise ValueError("EPUB contains too many entries for identity inspection")
        # Duplicate package paths make the attribution ambiguous.
        mime=z.getinfo("mimetype")
        if mime.file_size!=20 or z.read(mime)!=b"application/epub+zip":
            raise ValueError("ZIP is not an EPUB publication")
        if z.namelist().count("META-INF/container.xml")!=1:
            raise ValueError("Ambiguous EPUB container")
        root=_xml(z,"META-INF/container.xml")
        names=[n.get("full-path","") for n in root.iter() if n.tag.rsplit("}",1)[-1]=="rootfile"]
        if not names or len(names)>MAX_ROOTFILES:
            raise ValueError("EPUB rootfile count outside identity limits")
        results=[]
        for name in names:
            p=PurePosixPath(name)
            if not name or p.is_absolute() or ".." in p.parts or "\\" in name or z.namelist().count(name)!=1:
                raise ValueError("EPUB has an ambiguous package path")
            package=_xml(z,name)
            if package.tag.rsplit("}",1)[-1]!="package":
                raise ValueError("EPUB rootfile is not a package document")
            metadata=next((n for n in package if n.tag.rsplit("}",1)[-1]=="metadata"),None)
            items=list(metadata) if metadata is not None else []
            results.append({"titles":values([n.text for n in items if n.tag==DC+"title"]),
                            "authors":values([n.text for n in items if n.tag==DC+"creator"]),
                            "identifiers":values([n.text for n in items if n.tag==DC+"identifier"])})
        return results

def assess(book, candidate, path, final_url="", cancel=None):
    """Use source attestation or embedded metadata; explicit conflict never passes."""
    def verdict(state,reason,observed=None):
        return assessment(book,state,reason,candidate,observed,final_url)
    if candidate.get("role")=="ancillary":
        return verdict("ancillary","Provider identifies a non-primary publication")
    if candidate.get("item_relation")=="mismatch":
        return verdict("mismatch","Linked item does not match selected publication",
                       {"titles":values(candidate.get("item_title")),"authors":values(candidate.get("item_authors"))})
    if candidate.get("format") in ("epub","kepub"):
        try:
            roots=epub_metadata(path)
        except (ValueError,KeyError,ParseError,RuntimeError,zipfile.BadZipFile,NotImplementedError) as e:
            return verdict("inconclusive",f"Cannot safely inspect EPUB package metadata: {e}")
        states=[]
        observed={"titles":[],"authors":[],"identifiers":[]}
        for data in roots:
            if cancel is not None and cancel.is_set():
                from .core import check_cancel
                check_cancel(cancel)
            for key in observed: observed[key]+=data[key]
            state=compare(book,data["titles"],data["authors"])
            archive_id=candidate.get("archive_identifier")
            for ident in data["identifiers"]:
                # Only an explicit archive item URI is a comparable edition ID.
                m=re.fullmatch(r"https?://archive\.org/details/([A-Za-z0-9_.-]+)",ident.strip(),re.I)
                if archive_id and m and m.group(1)!=archive_id:
                    return verdict("mismatch","Embedded Archive edition identifier conflicts with selected edition",observed)
            states.append(state)
        if "mismatch" in states:
            return verdict("mismatch","Embedded EPUB title and creators conflict with selected publication",observed)
        if any(state=="inconclusive" and (data["titles"] or data["authors"])
               for state,data in zip(states,roots)):
            return verdict("inconclusive","Embedded EPUB metadata does not establish selected publication",observed)
        if all(state=="matched" for state in states) and candidate.get("role") in ("primary","candidate"):
            return verdict("matched","EPUB package metadata supports the selected publication",observed)
        if candidate.get("role")=="primary" and candidate.get("attested"):
            return verdict("source_attested","Primary publication attested by source; embedded metadata incomplete",observed)
        return verdict("inconclusive","No sufficiently attributable publication identity",observed)
    if candidate.get("role")=="primary" and candidate.get("attested"):
        return verdict("source_attested","Primary publication attested by source; embedded identity not inspected")
    return verdict("inconclusive","Provider evidence does not establish a primary publication")

def candidate_list(book, preferred):
    """Only the initially selected native format, never a silent format change."""
    choice=next(((ext,book.formats[ext]) for ext in preferred if book.formats.get(ext)),None)
    if not choice:return []
    ext,url=choice
    seen=set()
    candidates=[]
    for c in book.metadata.get("identity_candidates",[]):
        if c.get("format")==ext and c.get("url") and c["url"] not in seen:
            seen.add(c["url"]);candidates.append(c)
    # A legacy or manually constructed record with only a URL has no source attestation.
    if not candidates:
        candidates=[{"format":ext,"url":url,"role":"candidate","attested":False}]
    return candidates[:MAX_CANDIDATES]
