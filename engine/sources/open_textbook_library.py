"""Open Textbook Library: documented public paginated JSON search (q/page)."""
from ..core import BookRecord, SourceError, check_cancel, stop_provider_lookup
from .open_access import attach_links, open_rights, allowed_url, explicit_format, resolve_pending
from ..identity import MAX_CANDIDATES

API = "https://open.umn.edu/opentextbooks/textbooks.json"
MAX_PAGES = 8


def _authors(record):
    contributors = record.get("contributors") or []
    result = []
    for c in contributors:
        if not isinstance(c, dict) or str(c.get("contribution", "")).casefold() not in ("author", "editor"):
            continue
        name = " ".join(str(c.get(k) or "").strip() for k in ("first_name", "middle_name", "last_name")).strip()
        name = " ".join(name.split())
        if name and name not in result:
            result.append(name)
    return result


def _book(record):
    if not isinstance(record, dict):
        raise SourceError("Open Textbook Library returned a malformed textbook record.")
    ident = record.get("id")
    title = record.get("title")
    if not isinstance(ident, int) or isinstance(ident, bool) or not isinstance(title, str) or not title.strip():
        raise SourceError("Open Textbook Library textbook record is missing its ID/title.")
    licence = record.get("license") or ""
    subjects = [s.get("name") for s in record.get("subjects", []) if isinstance(s, dict) and isinstance(s.get("name"), str)]
    publishers = [s.get("name") for s in record.get("publishers", []) if isinstance(s, dict) and isinstance(s.get("name"), str)]
    book = BookRecord("open_textbook_library", str(ident), title.strip(), _authors(record),
        language=str(record.get("language") or ""), year=str(record.get("copyright_year") or ""),
        license_info=str(licence or "Open Textbook Library — licence not stated"),
        metadata={"source_url": allowed_url(record.get("url")), "isbn": [str(record[k]) for k in ("isbn10", "isbn13") if record.get(k)],
            "publisher": "; ".join(publishers), "subjects": subjects, "format_lookup_pending": False})
    if not open_rights(licence):
        book.metadata.update(availability="metadata", availability_reason=
                             "Open Textbook Library did not identify a supported open licence.")
        return book
    candidates = []
    for item in record.get("formats") or []:
        if not isinstance(item, dict):
            continue
        price = item.get("price")
        if not isinstance(price, dict) or type(price.get("cents")) is not int or price["cents"] != 0:
            continue
        kind = str(item.get("type", "")).strip().casefold()
        if kind == "pdf":
            expected = "pdf"
        elif kind == "epub":
            expected = "epub"
        elif kind in ("ebook", "e-book"):
            expected = ""
        else:
            continue
        candidates.append((item.get("url"), expected))
    book=attach_links(book,candidates)
    # Preserve all explicitly declared same-format alternatives (bounded).
    # The shared DOAB link selection and resolver remain unchanged.
    book.metadata["identity_candidates"]=[]
    for url,expected in candidates:
        url=allowed_url(url)
        ext=explicit_format(url) if url else ""
        if ext and (not expected or ext==expected):
            _candidate(book,url,ext)
    return book

def _candidate(book,url,ext):
    records=book.metadata.setdefault("identity_candidates",[])
    if any(c["url"]==url for c in records) or sum(c["format"]==ext for c in records)>=MAX_CANDIDATES:
        return
    records.append({"format":ext,"url":url,"role":"primary","attested":True,
                    "item_title":book.title,"item_authors":book.authors,
                    "rights":book.license_info})


def search(client, query, limit=10):
    books, seen = [], set()
    last_page = 1
    for page in range(1, MAX_PAGES + 1):
        check_cancel(client.cancel)
        try:
            data = client.get(API, params={"q": query, "page": page}).json()
        except SourceError as exc:
            if not books:
                raise
            client.warn(f"Open Textbook Library partial results — {exc}")
            return books
        if not isinstance(data, dict) or not isinstance(data.get("data"), list) or not isinstance(data.get("links"), dict):
            raise SourceError("Open Textbook Library returned an unexpected search response.")
        pages = data["links"].get("total_pages")
        if type(pages) is not int or pages < 0:
            raise SourceError("Open Textbook Library returned invalid pagination.")
        last_page = pages
        records = data["data"]
        if not records:
            break
        for record in records:
            check_cancel(client.cancel)
            book = _book(record)
            if book.external_id in seen:
                continue
            seen.add(book.external_id)
            if getattr(client, "include_unavailable", True) or book.formats or book.metadata.get("format_lookup_pending"):
                books.append(book)
            if len(books) >= limit:
                return books
        if page >= last_page:
            break
    if last_page > MAX_PAGES and len(books) < limit:
        client.warn("Open Textbook Library search reached its eight-page safety limit; narrow the query for more results.")
    return books


def resolve(client, book):
    # Preserve native formats from each eligible declared untyped link, instead
    # of allowing setdefault to discard same-format alternatives.
    from ..core import Cancelled
    errors=[]
    for url,expected in book.metadata.get("pending_file_links",[])[:MAX_CANDIDATES]:
        check_cancel(client.cancel)
        pending=BookRecord(book.source,book.external_id,book.title,book.authors,
                           metadata={"pending_file_links":[(url,expected)]})
        try:
            pending=resolve_pending(client,pending)
        except Cancelled:
            raise
        except SourceError as exc:
            errors.append(exc)
            # Denial / rate limit / deadline must not be worked around.
            if stop_provider_lookup(exc):break
            continue
        for ext,link in pending.formats.items():
            _candidate(book,link,ext)
            book.formats.setdefault(ext,link)
    if errors and not book.formats:raise errors[0]
    for exc in errors:client.warn(str(exc))
    book.metadata["format_lookup_pending"]=False
    if not book.formats:
        book.metadata.update(availability="metadata",availability_reason="Published links did not return a native PDF or EPUB; open the source record.")
    return book
