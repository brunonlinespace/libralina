from __future__ import annotations

import hashlib
import os
import tempfile
import shutil
from threading import Event, Lock
from urllib.parse import urlsplit, urljoin
from dataclasses import asdict
import json
import re
import zipfile
from itertools import chain
from email.utils import parsedate_to_datetime
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import requests
from xml.etree.ElementTree import ParseError, fromstring
from . import identity

USER_AGENT = "Libralina/0.0.7 (+https://github.com/brunonlinespace/libralina)"
DEFAULT_TIMEOUT = 45
SEARCH_BUDGET = 75.0
LOOKUP_BUDGET = 60.0
SEARCH_CONNECT = 10.0
SEARCH_READ = 25.0
MAX_SEARCH_BYTES = 8 * 1024 * 1024
FORMAT_PRIORITY = ("epub", "pdf", "azw3", "txt", "html", "kepub")


@dataclass
class BookRecord:
    source: str
    external_id: str
    title: str
    authors: list[str] = field(default_factory=list)
    language: str = ""
    year: str = ""
    license_info: str = ""
    formats: dict[str, str] = field(default_factory=dict)  # ext -> url
    metadata: dict = field(default_factory=dict)

    @property
    def canonical_key(self) -> str:
        norm_title = re.sub(r"\W+", " ", self.title.lower()).strip()
        norm_author = re.sub(r"\W+", " ", (self.authors[0] if self.authors else "").lower()).strip()
        return hashlib.sha256(f"{norm_title}|{norm_author}".encode("utf-8")).hexdigest()[:16]


class Cancelled(Exception):
    pass


def check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled("Operation stopped.")


class SourceError(RuntimeError):
    """Actionable provider failure rather than a misleading empty result."""


class SearchDeadline(SourceError):
    pass


class ProviderHTTPError(SourceError):
    """Actual response status and sanitized final endpoint (not the catalogue)."""
    def __init__(self, status, endpoint, detail):
        self.status_code = status
        self.endpoint = endpoint
        super().__init__(f"HTTP {status} at {endpoint}. {detail}")


# Compatibility labels only; these IDs are not active repositories.
RETIRED_SOURCE_NAMES = {"standard_ebooks":"Standard Ebooks","loc":"Library of Congress","oapen":"OAPEN"}


def require_active_source(source):
    if source in RETIRED_SOURCE_NAMES:
        raise SourceError(f"{RETIRED_SOURCE_NAMES[source]} is a retired repository in Libralina; its existing library records remain available.")


def safe_endpoint(value):
    """Public diagnostic path only; strip userinfo, query and session parameters."""
    try:
        parsed=urlsplit(value)
        if parsed.scheme not in ("https","http") or not parsed.hostname:
            return "(unknown endpoint)"
        return identity.safe_url(value) or "(unknown endpoint)"
    except (ValueError,TypeError):
        return "(unknown endpoint)"


def failure_context(exc,book,stage,fmt=None,url=None):
    """Attach selected record and stage, preserving exception type and status."""
    record_id=str(book.external_id)
    if record_id.startswith(("http://","https://")):record_id=safe_endpoint(record_id)
    context=f"{book.source} / {record_id} — {stage}"
    if fmt:context+=f" ({fmt.upper()})"
    if url:context+=f" — declared link {safe_endpoint(url)}"
    exc.args=(f"{context}: {diagnostic(exc)}",)
    prior=book.metadata.get("provider_failure",{})
    book.metadata["provider_failure"]={
        "stage":stage,"format":fmt or prior.get("format",""),
        "status_code":getattr(exc,"status_code",None),
        "endpoint":getattr(exc,"endpoint",None) or (safe_endpoint(url) if url else prior.get("endpoint","")),
        "reason":str(exc)}
    return exc


def stop_provider_lookup(exc):
    """A budget, access or rate denial cannot be worked around by more probes."""
    return isinstance(exc,SearchDeadline) or (
        isinstance(exc,ProviderHTTPError) and exc.status_code in (401,403,429)) or any(
        token in str(exc) for token in ("HTTP 401","HTTP 403","HTTP 429","budget exhausted","request limit","requested a pause"))



@dataclass
class SearchResponse:
    content: bytes
    url: str
    headers: dict

    def json(self):
        try:
            return json.loads(self.content)
        except (ValueError, UnicodeError) as exc:
            raise SourceError("Expected JSON, but the provider returned another response (possibly HTML or a challenge page).") from exc

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")


def require_list(data, field=None):
    value = data.get(field) if field and isinstance(data, dict) else data
    if not isinstance(value, list):
        raise SourceError(f"Unexpected provider response: missing or invalid {field or 'result list'}; endpoint may have changed.")
    return value


def require_mapping(data, field):
    if not isinstance(data, dict) or not isinstance(data.get(field), dict):
        raise SourceError(f"Unexpected provider response: missing {field}; endpoint may have changed.")
    return data[field]


def diagnostic(exc):
    if isinstance(exc, (requests.Timeout, SearchDeadline)):
        return f"Timed out — {exc}. Try this repository individually later."
    if isinstance(exc, requests.ConnectionError):
        return "Connection failed — check DNS, proxy, TLS or provider availability."
    if isinstance(exc, requests.RequestException):
        return f"HTTP request failed ({type(exc).__name__}). Retry later."
    if isinstance(exc, SourceError):
        return str(exc)
    if isinstance(exc, ParseError):
        return f"Provider returned an invalid XML response: {exc}. It may be a changed API or challenge page."
    return f"{type(exc).__name__}: {exc}"


class PoliteClient:
    """One session per worker/source, separate short metadata and file timeouts."""
    _pacing_lock = Lock()
    _next_by_host = {}
    _blocked_until = {}

    def __init__(self, min_delay: float = 0.6, cancel=None, *, budget=None, warn=None, note=None,
                 max_requests=8, cache_dir=None, include_unavailable=True) -> None:
        self.cancel = cancel or Event()
        self.min_delay = min_delay
        self.deadline = time.monotonic() + budget if budget is not None else None
        self.warn = warn or (lambda _message: None)
        self.note = note or (lambda _message: None)
        self.cache_dir = cache_dir
        self.include_unavailable = include_unavailable
        self.max_requests = max_requests
        self.requests = 0
        self.last_endpoint = ""
        self._last_by_host = {}
        self.session = requests.Session()
        self.session.max_redirects = 5
        self.session.headers.update({"User-Agent": USER_AGENT})

    def remaining(self):
        check_cancel(self.cancel)
        remaining = self.deadline - time.monotonic() if self.deadline is not None else float("inf")
        if remaining <= 0:
            raise SearchDeadline("repository search budget exhausted")
        return remaining

    def _reserve_request(self,url,stream):
        remaining = self.remaining()
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Repository supplied an invalid HTTP(S) URL.")
        host = parsed.hostname
        # Shared per-provider pacing within this process.
        provider_intervals = {"www.loc.gov":3.1,"loc.gov":3.1,"openapi.bnf.fr":6.1,
                              "gallica.bnf.fr":15.1,"openlibrary.org":1.1,
                              "archive.org":1.0,"www.gutenberg.org":1.1,
                              "standardebooks.org":1.0,
                              "memo.doabooks.org":1.0,"open.umn.edu":1.0}
        interval = max(self.min_delay, provider_intervals.get(host, 0))
        with self._pacing_lock:
            now = time.monotonic()
            blocked = self._blocked_until.get(host, 0)-now
            if blocked>0:
                raise SourceError(f"{host} requested a pause. Retry in about {int(blocked)+1} seconds.")
            if host in provider_intervals:
                start = max(now,self._next_by_host.get(host,0))
                delay = start-now
                if delay >= remaining:
                    raise SearchDeadline("no time left for another provider request")
                self._next_by_host[host]=start+interval
            else:
                delay=max(0,interval-(now-self._last_by_host.get(host,0)))
                if delay>=remaining:
                    raise SearchDeadline("no time left for another request")
        self.cancel.wait(delay)
        remaining=self.remaining()
        if self.deadline is not None and self.requests >= self.max_requests:
            raise SearchDeadline("repository request limit reached")
        self.requests += 1
        self.last_endpoint = safe_endpoint(url)
        self._last_by_host[host] = time.monotonic()
        timeout = (min(SEARCH_CONNECT, remaining), min(DEFAULT_TIMEOUT if stream else SEARCH_READ, remaining))
        return timeout

    def get(self, url: str, params: dict | None = None, stream: bool = False, redirect_check=None):
        if redirect_check is not None and not redirect_check(url):
            raise SourceError("Unsafe or unsupported publication URL; no request made.")
        timeout=self._reserve_request(url,stream)
        try:
            headers=None if stream else {"Accept": "application/json, application/xml, text/html;q=0.8, */*;q=0.5"}
            response = self.session.get(url, params=params, timeout=timeout, stream=True,
                                        headers=headers, allow_redirects=redirect_check is None)
            if redirect_check is not None:
                for hop in range(6):
                    if not response.is_redirect:break
                    target=urljoin(response.url,response.headers.get("Location",""))
                    response.close()
                    if hop==5 or not redirect_check(target):
                        raise SourceError("Unsafe or unsupported publication redirect; no follow-up made.")
                    timeout=self._reserve_request(target,stream)
                    response=self.session.get(target,timeout=timeout,stream=True,headers=headers,allow_redirects=False)
        except requests.ConnectTimeout as exc:
            check_cancel(self.cancel)
            raise SourceError(f"Connection timed out at {self.last_endpoint}. Provider unreachable; retry later.") from exc
        except requests.Timeout as exc:
            check_cancel(self.cancel)
            raise SourceError(f"Response timed out at {self.last_endpoint}. Provider did not respond within the read interval; retry later.") from exc
        except requests.RequestException as exc:
            check_cancel(self.cancel)
            raise SourceError(f"Connection or HTTP request failed at {self.last_endpoint} ({type(exc).__name__}); retry later.") from exc
        try:
            # requests may follow ordinary public redirects. Attribute the
            # actual response status to the final endpoint, never the catalogue.
            final=getattr(response,"url",None) or url
            self.last_endpoint=safe_endpoint(final)
            host=urlsplit(final).hostname or urlsplit(url).hostname
            self.remaining()
            status = response.status_code
            if status >= 400:
                detail = ""
                if status == 429:
                    retry=response.headers.get("Retry-After")
                    try:
                        seconds=float(retry)
                        if not (0 <= seconds < float("inf")):raise ValueError("invalid Retry-After")
                    except (TypeError,ValueError):
                        try:
                            seconds=parsedate_to_datetime(retry).timestamp()-time.time()
                        except (TypeError,ValueError,OverflowError):
                            seconds=60
                    # Preserve process-wide pause for paced public providers.
                    # Sanitize the server header: never echo arbitrary content.
                    if host in ("www.loc.gov","loc.gov","openapi.bnf.fr","gallica.bnf.fr","openlibrary.org",
                                "archive.org","www.gutenberg.org","standardebooks.org","memo.doabooks.org","open.umn.edu"):
                        with self._pacing_lock:
                            self._blocked_until[host]=time.monotonic()+max(1,seconds)
                    retry_label=str(int(max(1,seconds))) if retry else ""
                    detail += " Provider rate limit. " + (f"Retry-After: {retry_label} seconds." if retry_label else "Wait at least one minute before retrying.")
                elif status in (401, 403):
                    detail += " Access denied or authentication required; no bypass attempted."
                    if host=="gallica.bnf.fr":
                        detail += " Gallica refused this file request. You may open the source record or explicitly select another offered format."
                    elif host in ("library.oapen.org","memo.oapen.org"):
                        detail += " OAPEN refused this published link; open the source record or retry later."
                elif status in (404, 410):
                    detail += " Missing or stale link; the provider may have moved it. Open the source record."
                elif status >= 500:
                    detail += " Provider server error; retry later."
                raise ProviderHTTPError(status,self.last_endpoint,detail.strip())
            if stream:
                return response
            chunks = []
            size = 0
            for chunk in response.iter_content(chunk_size=8192):
                self.remaining()
                size += len(chunk)
                if size > MAX_SEARCH_BYTES:
                    raise SourceError("Provider response exceeds the 8 MiB metadata limit; narrow your search.")
                chunks.append(chunk)
            self.remaining()
            return SearchResponse(b"".join(chunks), response.url, dict(response.headers))
        except requests.RequestException as exc:
            check_cancel(self.cancel)
            raise SourceError(f"Transfer interrupted at {self.last_endpoint} ({type(exc).__name__}). Retry later.") from exc
        finally:
            if not stream or 'status' not in locals() or status >= 400 or self.cancel.is_set():
                response.close()

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class CatalogDB:
    def __init__(self, db_path: Path) -> None:
        self.conn = sqlite3.connect(db_path, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS books (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                canonical_key TEXT NOT NULL,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                language TEXT,
                year TEXT,
                license_info TEXT,
                local_path TEXT,
                sha256 TEXT,
                exported_calibre INTEGER DEFAULT 0,
                raw_json TEXT,
                metadata_path TEXT,
                metadata_sha256 TEXT,
                UNIQUE(source, external_id)
            )
            """
        )
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(books)")}
        for column in ("metadata_path", "metadata_sha256"):
            if column not in columns:
                self.conn.execute(f"ALTER TABLE books ADD COLUMN {column} TEXT")
        self.conn.execute("UPDATE books SET metadata_path=local_path, metadata_sha256=sha256, local_path=NULL, sha256=NULL WHERE lower(local_path) LIKE '%.json'")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_canonical ON books(canonical_key)")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS acquisition_evidence (
            source TEXT NOT NULL, external_id TEXT NOT NULL, path TEXT NOT NULL,
            digest TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL,
            size INTEGER, mtime_ns INTEGER,
            PRIMARY KEY(source,external_id,path,digest))""")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS acquisition_attempts (
            id INTEGER PRIMARY KEY, source TEXT NOT NULL, external_id TEXT NOT NULL,
            state TEXT NOT NULL, evidence TEXT NOT NULL, recorded_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        self.conn.commit()

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _evidence(self,row):
        return self.conn.execute("""SELECT * FROM acquisition_evidence
            WHERE source=? AND external_id=? AND path=? AND digest=?""",
            (row["source"],row["external_id"],row["local_path"],row["sha256"])).fetchone()

    @staticmethod
    def _same_stat(path,evidence):
        try:
            st=Path(path).stat()
            return st.st_size==evidence["size"] and st.st_mtime_ns==evidence["mtime_ns"]
        except OSError:return False

    @staticmethod
    def _hash(path,cancel=None):
        h=hashlib.sha256()
        with Path(path).open("rb") as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b""):
                check_cancel(cancel);h.update(chunk)
        return h.hexdigest()

    def _store_evidence(self,book,path,digest,evidence):
        st=Path(path).stat()
        self.conn.execute("""INSERT OR REPLACE INTO acquisition_evidence
            (source,external_id,path,digest,state,evidence,size,mtime_ns) VALUES(?,?,?,?,?,?,?,?)""",
            (book.source,book.external_id,str(path),digest,evidence["state"],json.dumps(evidence,ensure_ascii=False),
             st.st_size,st.st_mtime_ns))

    def record_attempts(self,book,commit=True,include_success=False):
        attempts=book.metadata.pop("acquisition_attempts",[])
        for evidence in attempts:
            if evidence["state"] in identity.ACCEPTED and not include_success:continue
            self.conn.execute("""INSERT INTO acquisition_attempts(source,external_id,state,evidence)
                VALUES(?,?,?,?)""",(book.source,book.external_id,evidence["state"],json.dumps(evidence,ensure_ascii=False)))
        if commit:self.conn.commit()

    def rows(self):
        rows=[dict(r) for r in self.conn.execute("SELECT * FROM books ORDER BY title COLLATE NOCASE")]
        for row in rows:
            if row["source"] in identity.AFFECTED and row["local_path"]:
                ev=self._evidence(row)
                state="legacy" if ev is None else ev["state"] if self._same_stat(row["local_path"],ev) else "changed"
                row["identity_status"]=identity.LABELS.get(state,state)
                if ev is not None:row["identity_evidence"]=json.loads(ev["evidence"])
            if row["source"] in identity.AFFECTED:
                attempt=self.conn.execute("""SELECT evidence FROM acquisition_attempts
                    WHERE source=? AND external_id=? ORDER BY id DESC LIMIT 1""",(row["source"],row["external_id"])).fetchone()
                if attempt:row["latest_acquisition_attempt"]=json.loads(attempt[0])
        return rows

    def _eligible_duplicate(self,row,cancel=None):
        path=row["local_path"]
        if not path or not row["sha256"] or not Path(path).is_file() or Path(path).suffix.lower()==".json":
            return False
        if row["source"] not in identity.AFFECTED:return True
        ev=self._evidence(row)
        if ev is None or ev["state"] not in identity.ACCEPTED or not self._same_stat(path,ev):return False
        try:return self._hash(path,cancel)==row["sha256"]
        except OSError:return False

    def exists_source_id(self, source, external_id, extension=None, cancel=None):
        row=self.conn.execute("SELECT * FROM books WHERE source=? AND external_id=?",(source,external_id)).fetchone()
        return bool(row and (extension is None or Path(row["local_path"] or "").suffix.lower()=="."+extension)
                    and self._eligible_duplicate(row,cancel))

    def exists_duplicate(self, canonical_key, cancel=None):
        rows=self.conn.execute("SELECT * FROM books WHERE canonical_key=?",(canonical_key,)).fetchall()
        return any(self._eligible_duplicate(r,cancel) for r in rows)

    def review_existing(self,book,cancel=None):
        """Only an explicit download reviews relevant legacy EPUBs. Never scans all files."""
        if book.source not in identity.AFFECTED:return
        row=self.conn.execute("SELECT * FROM books WHERE source=? AND external_id=?",(book.source,book.external_id)).fetchone()
        if not row or not row["local_path"] or not row["sha256"]:return
        path=Path(row["local_path"])
        existing=self._evidence(row)
        if not path.is_file() or (existing is not None and existing["state"]!="legacy"):return
        check_cancel(cancel)
        # Link a legacy association to an explicitly rejected edition only
        # when its prior persisted provenance names that exact Archive item.
        # Never assume an unreviewed PDF is wrong merely from its title.
        if path.suffix.lower() not in (".epub",".kepub"):
            prior=json.loads(existing["evidence"]) if existing is not None else {}
            archive_id=prior.get("legacy_archive_identifier")
            if archive_id and any(r.get("archive_identifier")==archive_id and r["state"] in ("ancillary","mismatch","inconclusive")
                                  for r in book.metadata.get("identity_rejections",[])):
                if self._hash(path,cancel)==row["sha256"]:
                    ev=identity.assessment(book,"inconclusive","Legacy file linked to a now-rejected Archive item",
                                           {"archive_identifier":archive_id})
                    ev.update(path=str(path),sha256=row["sha256"],legacy_review=True)
                    self._store_evidence(book,path,row["sha256"],ev)
                    self.conn.commit()
            return
        try:
            digest=self._hash(path,cancel)
            if digest!=row["sha256"]:return
            ev=identity.assess(book,{"format":path.suffix[1:].lower(),"role":"candidate","attested":False},path,cancel=cancel)
            # Embedded title/creator assessment only; historical licence and
            # acquisition provenance remain in the original association.
            ev.update(path=str(path),sha256=digest,legacy_review=True)
            self._store_evidence(book,path,digest,ev)
            self.conn.commit()
        except OSError:return

    def upsert_book(self, book: BookRecord, local_path: Path | None, sha256: str | None) -> None:
        with self.conn:
            self._upsert_book(book,local_path,sha256)

    def _upsert_book(self, book, local_path, sha256):
        # Preserve the old association's provenance before search metadata
        # refresh or replacement; no content scan or file modification.
        if book.source in identity.AFFECTED:
            prior=self.conn.execute("SELECT * FROM books WHERE source=? AND external_id=?",(book.source,book.external_id)).fetchone()
            if prior and prior["local_path"] and prior["sha256"] and not self._evidence(prior) and Path(prior["local_path"]).is_file():
                old=identity.assessment(book,"legacy","Prior association preserved without identity assessment")
                old.update(path=prior["local_path"],sha256=prior["sha256"])
                try:
                    old_meta=json.loads(prior["raw_json"] or "{}").get("metadata",{})
                    old["legacy_archive_identifier"]=old_meta.get("archive_identifier") or (
                        prior["external_id"] if prior["source"]=="internet_archive" else "")
                except (AttributeError,TypeError,ValueError):pass
                self._store_evidence(book,prior["local_path"],prior["sha256"],old)
        self.conn.execute(
            """
            INSERT INTO books (
                source, external_id, canonical_key, title, authors,
                language, year, license_info, local_path, sha256, raw_json, metadata_path, metadata_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, external_id) DO UPDATE SET
                canonical_key = excluded.canonical_key, title = excluded.title, authors = excluded.authors,
                language = excluded.language, year = excluded.year, license_info = excluded.license_info,
                exported_calibre = CASE WHEN excluded.local_path IS NOT NULL AND
                    (excluded.local_path != COALESCE(books.local_path,'') OR COALESCE(excluded.sha256,'') != COALESCE(books.sha256,'')) THEN 0
                    ELSE books.exported_calibre END,
                local_path = COALESCE(excluded.local_path, books.local_path),
                sha256 = COALESCE(excluded.sha256, books.sha256),
                metadata_path = COALESCE(excluded.metadata_path, books.metadata_path),
                metadata_sha256 = COALESCE(excluded.metadata_sha256, books.metadata_sha256),
                raw_json = excluded.raw_json
            """,
            (
                book.source,
                book.external_id,
                book.canonical_key,
                book.title,
                json.dumps(book.authors),
                book.language,
                book.year,
                book.license_info,
                str(local_path) if local_path and local_path.suffix.lower() != ".json" else None,
                sha256 if local_path and local_path.suffix.lower() != ".json" else None,
                json.dumps({**asdict(book),"metadata":{k:v for k,v in book.metadata.items() if k not in ("acquisition_attempts","acquisition_saved")}}, ensure_ascii=False),
                str(local_path) if local_path and local_path.suffix.lower() == ".json" else None,
                sha256 if local_path and local_path.suffix.lower() == ".json" else None,
            ),
        )
        saved=book.metadata.pop("acquisition_saved",None) if local_path and local_path.suffix.lower()!=".json" else None
        if saved and saved.get("sha256")==sha256 and saved.get("path")==str(local_path):
            self._store_evidence(book,local_path,sha256,saved)
        self.record_attempts(book,commit=False,include_success=bool(saved))

    def unexported_books(self, cancel=None) -> list[tuple[int, str]]:
        rows=self.conn.execute("SELECT * FROM books WHERE local_path IS NOT NULL AND exported_calibre=0").fetchall()
        eligible=[]
        for row in rows:
            check_cancel(cancel)
            ev=self._evidence(row) if row["source"] in identity.AFFECTED else None
            if ev is not None and ev["state"]!="legacy" and (ev["state"] not in identity.ACCEPTED or not self._eligible_duplicate(row,cancel)):
                continue
            eligible.append((row["id"],row["local_path"]))
        return eligible

    def mark_exported(self, book_id: int) -> None:
        self.conn.execute("UPDATE books SET exported_calibre = 1 WHERE id = ?", (book_id,))
        self.conn.commit()


def safe_filename(text: str, max_len: int = 80) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", str(text))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:max_len].rstrip(" .")
    if not cleaned or cleaned.split(".")[0].upper() in {
        "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1,10)), *(f"LPT{i}" for i in range(1,10))
    }:
        cleaned = "_" + cleaned
    return cleaned or "untitled"


def openly_licensed(rights):
    value = str(rights).lower().replace("not_in_copyright","no copyright").replace("not in copyright","no copyright")
    if any(x in value for x in ("restricted", "all rights reserved", "not public domain", "in copyright", "hors domaine public", "pas dans le domaine public", "sous droits", "droits réservés")):
        return False
    return any(x in value for x in ("creativecommons.org/licenses/", "creativecommons.org/publicdomain/",
                                    "rightsstatements.org/vocab/noc-", "public domain", "domaine public", "no copyright", "cc by", "cc-by", "cc0", "creative commons attribution", "open access"))


def pick_format(formats, preferred):
    for ext in preferred:
        if ext in FORMAT_PRIORITY and formats.get(ext):
            return ext, formats[ext]
    return None


def available_formats(book):
    return [ext for ext in FORMAT_PRIORITY if book.formats.get(ext)]


def availability(book):
    if book.metadata.get("availability") in ("restricted","borrow","metadata","browser","unavailable"):
        return book.metadata["availability"]
    if available_formats(book):
        return "pending" if book.metadata.get("unverified_formats") else "offered"
    if book.metadata.get("format_lookup_pending"):
        return "pending"
    return "metadata"


def download_candidate(book):
    return book.source not in RETIRED_SOURCE_NAMES and availability(book) in ("offered","pending")


def availability_label(book):
    state=availability(book)
    if state=="offered":
        return ", ".join(available_formats(book)).upper()+" (offered)"
    if state=="pending" and available_formats(book):
        return ", ".join(available_formats(book)).upper()+" (unverified)"
    return {"pending":"Check on download","metadata":"Metadata only","borrow":"Borrowing required",
            "restricted":"Restricted","browser":"Browser only","unavailable":"Unavailable"}[state]


def unavailable_reason(book, preferred):
    if available_formats(book):
        return f"Selected format not offered. Available: {', '.join(available_formats(book)).upper()}. Choose one or Auto."
    return book.metadata.get("availability_reason") or f"{availability_label(book)} — no verified public file was offered. Open the source record or save metadata."


def public_url(value, hosts=None):
    if not isinstance(value,str) or not value:
        return ""
    p=urlsplit(value)
    return value if p.scheme=="https" and p.hostname and not p.username and not p.password and (hosts is None or p.hostname in hosts) else ""


def _commit(temp, dest):
    # Atomic no-clobber publication, including concurrent Felina instances.
    # A hard link is supported by common local filesystems (NTFS/ext4 etc.).
    for i in range(1000):
        target = dest if i == 0 else dest.with_name(f"{dest.stem} ({i+1}){dest.suffix}")
        try:
            if os.name == "nt":
                os.rename(temp, target)  # Windows rename refuses an existing destination.
            else:
                os.link(temp, target)
            return target
        except FileExistsError:
            continue
        except OSError as exc:
            raise OSError(f"Could not safely publish the file in {dest.parent}: {exc}. Choose a writable local filesystem.") from exc
    raise OSError("Too many files with the same name; choose another library folder.")


def download_book(client, book, out_dir, preferred, save_metadata_only=False, progress=None):
    """Single publication gate and bounded same-format alternatives."""
    if not save_metadata_only:require_active_source(book.source)
    book.metadata.pop("acquisition_attempts",None)
    book.metadata.pop("acquisition_saved",None)
    if not save_metadata_only:book.metadata.pop("provider_failure",None)
    if save_metadata_only or book.source not in identity.AFFECTED:
        return _download_one(client,book,out_dir,preferred,save_metadata_only,progress)
    if not download_candidate(book):
        book.metadata["acquisition_attempts"]=list(book.metadata.get("identity_rejections",[]))
        return None
    candidates=identity.candidate_list(book,preferred)
    if not candidates:return None
    attempts=list(book.metadata.get("identity_rejections",[]))
    book.metadata["acquisition_attempts"]=attempts
    for candidate in candidates:
        check_cancel(client.cancel)
        # Do not advance to a fallback on transport/rights denial. Only a
        # failed identity gate permits a different independently eligible file.
        try:
            if candidate["format"] not in ("epub","kepub") and not candidate.get("attested"):
                raise identity.IdentityRejected(identity.assessment(book,"inconclusive",
                    "Provider evidence does not establish a primary publication; no file requested",candidate))
            result=_download_one(client,book,out_dir,preferred,False,progress,candidate)
        except identity.IdentityRejected as exc:
            attempts.append(exc.assessment)
            continue
        except Cancelled:
            raise
        except Exception as exc:
            attempts.append(identity.assessment(book,"failed",diagnostic(exc),candidate))
            raise
        if result:
            return result
    if attempts:
        raise identity.IdentityRejected(attempts[-1])
    return None


def _download_one(client, book, out_dir, preferred, save_metadata_only=False, progress=None, candidate=None):
    check_cancel(client.cancel)
    if not save_metadata_only:require_active_source(book.source)
    choice = (candidate["format"],candidate["url"]) if candidate is not None else pick_format(book.formats, preferred) if download_candidate(book) else None
    if not save_metadata_only and not choice:
        return None
    root = Path(out_dir).resolve()
    target_dir = root / safe_filename(book.source, 32) / safe_filename(book.authors[0] if book.authors else "Unknown Author", 40)
    target_dir.mkdir(parents=True, exist_ok=True)
    if not target_dir.resolve().is_relative_to(root):
        raise ValueError("Library subfolder resolves outside your chosen location.")
    ext, url = ("json", None) if save_metadata_only else choice
    ident = hashlib.sha256(str(book.external_id).encode()).hexdigest()[:12]
    dest = target_dir / f"{safe_filename(book.title, 60)} ({ident}).{ext}"
    digest = hashlib.sha256()
    fd, temp = tempfile.mkstemp(prefix=".libralina-", suffix=".part", dir=target_dir)
    try:
        with os.fdopen(fd, "wb") as fh:
            if save_metadata_only:
                payload = (json.dumps(asdict(book), ensure_ascii=False, indent=2) + "\n").encode()
                fh.write(payload)
                digest.update(payload)
            else:
                size=0
                options={}
                if candidate is not None:
                    from .sources.open_access import allowed_url
                    def redirect_check(value):
                        if not allowed_url(value):return False
                        host=urlsplit(value).hostname.lower()
                        return book.source=="open_textbook_library" or host=="archive.org" or host.endswith(".archive.org")
                    options["redirect_check"]=redirect_check
                with client.get(url, stream=True, **options) as resp:
                    response_url=getattr(resp,"url","") or url
                    if "redirect_check" in options and not options["redirect_check"](response_url):
                        raise SourceError("Unsafe publication response URL.")
                    chunks=iter(resp.iter_content(chunk_size=65536))
                    first=bytearray()
                    while len(first)<4096:
                        try:
                            chunk=next(chunks)
                        except StopIteration:
                            break
                        check_cancel(client.cancel)
                        first.extend(chunk)
                    prefix=bytes(first).lstrip()
                    lower=prefix.lower()
                    ctype=getattr(resp,"headers",{}).get("Content-Type","").lower()
                    html="text/html" in ctype or "application/xhtml+xml" in ctype or b"<html" in lower or b"<!doctype html" in lower
                    if not first:
                        raise ValueError("Repository returned an empty file.")
                    if ext=="pdf" and not prefix.startswith(b"%PDF-"):
                        raise ValueError(f"Repository returned {ctype or 'non-PDF content'}, not a PDF. Open the source record.")
                    if ext in ("epub","kepub") and not prefix.startswith(b"PK\x03\x04"):
                        raise ValueError(f"Repository returned {ctype or 'non-EPUB content'}, not an EPUB archive. Open the source record.")
                    if ext=="azw3" and bytes(first)[60:68]!=b"BOOKMOBI":
                        raise ValueError("Repository did not return a Kindle book.")
                    if ext=="html" and any(marker in lower for marker in (b"<title>just a moment",b"cf-challenge",b"captcha challenge",b"<title>access denied")):
                        raise ValueError("Provider returned an access challenge instead of the requested page.")
                    if ext=="txt" and (html or "application/json" in ctype or "application/xml" in ctype or lower.startswith(b"<?xml")):
                        raise ValueError("Repository returned a web/API response instead of plain text.")
                    last_report=time.monotonic()
                    for chunk in chain((bytes(first),),chunks):
                        check_cancel(client.cancel)
                        if not chunk: continue
                        fh.write(chunk)
                        digest.update(chunk)
                        size+=len(chunk)
                        now=time.monotonic()
                        if progress and now-last_report>=0.5:
                            progress(size)
                            last_report=now
                if not size:
                    raise ValueError("Repository did not return a usable file.")
                if ext in ("epub","kepub"):
                    fh.flush()
                    try:
                        with zipfile.ZipFile(temp) as epub:
                            mime_entry=epub.getinfo("mimetype")
                            if mime_entry.file_size!=20 or epub.read(mime_entry)!=b"application/epub+zip":
                                raise ValueError("ZIP is not an EPUB publication (invalid EPUB type).")
                            container=epub.getinfo("META-INF/container.xml")
                            if container.file_size>128*1024:
                                raise ValueError("EPUB container descriptor exceeds the safety limit.")
                            raw_container=epub.read(container)
                            if candidate is not None:
                                upper=raw_container.replace(b"\x00",b"").upper()
                                if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
                                    raise ValueError("EPUB container contains forbidden declarations.")
                            root=fromstring(raw_container)
                            paths=[node.get("full-path","") for node in root.iter() if node.tag.rsplit("}",1)[-1]=="rootfile"]
                            if not paths or not all(name and name in epub.namelist() for name in paths):
                                raise ValueError("EPUB contains no valid publication rootfile.")
                    except (zipfile.BadZipFile, KeyError, ParseError) as exc:
                        raise ValueError("Downloaded EPUB is incomplete or invalid.") from exc
            fh.flush()
            os.fsync(fh.fileno())
        check_cancel(client.cancel)
        evidence=None
        if candidate is not None:
            evidence=identity.assess(book,candidate,Path(temp),response_url,client.cancel)
            if evidence["state"] not in identity.ACCEPTED:
                raise identity.IdentityRejected(evidence)
            check_cancel(client.cancel)
        target=_commit(Path(temp), dest)
        sha=digest.hexdigest()
        if evidence is not None:
            evidence.update(path=str(target),sha256=sha)
            book.metadata["acquisition_saved"]=evidence
            book.metadata["acquisition_attempts"].append(evidence)
            book.license_info=candidate.get("rights") or book.license_info
            if candidate.get("archive_identifier"):
                book.metadata["archive_identifier"]=candidate["archive_identifier"]
        return target,sha
    except identity.IdentityRejected:
        raise
    except (SourceError, ValueError) as exc:
        if not save_metadata_only:
            failure_context(exc,book,"File acquisition",ext,choice[1])
        raise
    except requests.RequestException as exc:
        check_cancel(client.cancel)
        err=SourceError(f"Transfer interrupted ({type(exc).__name__}); retry later.")
        raise failure_context(err,book,"File acquisition",ext,choice[1]) from exc
    finally:
        Path(temp).unlink(missing_ok=True)


def export_to_calibre(db, calibre_library, cancel=None, report=print):
    executable = shutil.which("calibredb")
    if not executable:
        raise RuntimeError("Calibre command 'calibredb' not found. Install Calibre, ensure calibredb is on PATH, and retry File → Export Library → Export to Calibre.")
    if not (Path(calibre_library) / "metadata.db").is_file():
        raise ValueError("Choose an existing Calibre library folder containing metadata.db.")
    failures = 0
    for book_id, path_str in db.unexported_books(cancel):
        check_cancel(cancel)
        path = Path(path_str)
        if not path.is_file() or path.suffix.lower() == ".json":
            continue
        with subprocess.Popen([executable, "add", "--with-library", str(calibre_library), str(path)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            deadline = time.monotonic() + 120
            try:
                while True:
                    check_cancel(cancel)
                    if time.monotonic() > deadline:
                        raise TimeoutError("Calibre did not respond within 120 seconds.")
                    try:
                        stdout, stderr = proc.communicate(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException:
                proc.kill()
                proc.communicate()
                raise
        if proc.returncode == 0:
            db.mark_exported(book_id)
            report(f"Calibre added: {path.name}")
        else:
            failures += 1
            report(f"Calibre failed ({path.name}): {stderr.strip() or stdout.strip()}")
    if failures:
        raise RuntimeError(f"Calibre could not import {failures} book(s); review Activity.")
