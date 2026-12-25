from __future__ import annotations

import hashlib
import os
import tempfile
import shutil
from threading import Event, Lock
from urllib.parse import urlsplit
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
        return f"Connection failed — {exc}. Check DNS, proxy, TLS or the provider's availability."
    if isinstance(exc, requests.RequestException):
        return f"HTTP request failed — {exc}."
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

    def get(self, url: str, params: dict | None = None, stream: bool = False):
        remaining = self.remaining()
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Repository supplied an invalid HTTP(S) URL.")
        host = parsed.hostname
        # Shared per-provider pacing within this process.
        provider_intervals = {"www.loc.gov":3.1,"loc.gov":3.1,"openapi.bnf.fr":6.1,
                              "gallica.bnf.fr":15.1,"openlibrary.org":1.1,
                              "archive.org":1.0,"www.gutenberg.org":1.1,
                              "standardebooks.org":1.0}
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
        self.last_endpoint = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        self._last_by_host[host] = time.monotonic()
        timeout = (min(SEARCH_CONNECT, remaining), min(DEFAULT_TIMEOUT if stream else SEARCH_READ, remaining))
        try:
            response = self.session.get(url, params=params, timeout=timeout, stream=True,
                                        headers=None if stream else {"Accept": "application/json, application/xml, text/html;q=0.8, */*;q=0.5"})
        except requests.ConnectTimeout as exc:
            check_cancel(self.cancel)
            raise SourceError(f"Connection timed out at {self.last_endpoint}. Provider unreachable; retry later.") from exc
        except requests.Timeout as exc:
            check_cancel(self.cancel)
            raise SourceError(f"Response timed out at {self.last_endpoint}. Provider did not respond within the read interval; retry later.") from exc
        try:
            self.remaining()
            status = response.status_code
            if status >= 400:
                detail = f"HTTP {status} at {self.last_endpoint}."
                if status == 429:
                    retry=response.headers.get("Retry-After")
                    try:
                        seconds=float(retry)
                    except (TypeError,ValueError):
                        try:
                            seconds=parsedate_to_datetime(retry).timestamp()-time.time()
                        except (TypeError,ValueError,OverflowError):
                            seconds=60
                    if host in provider_intervals:
                        with self._pacing_lock:
                            self._blocked_until[host]=time.monotonic()+max(1,seconds)
                    detail += " Provider rate limit. " + (f"Retry-After: {retry}." if retry else "Wait at least one minute before retrying.")
                elif status in (401, 403):
                    detail += " Access denied or authentication required; no bypass attempted."
                    if host.endswith("loc.gov"):
                        detail += " Library of Congress public API may be blocking this network; open the item or catalogue in your browser and retry later."
                    elif host=="gallica.bnf.fr":
                        detail += " Gallica refused this file request. You may open the source record or explicitly select another offered format."
                    elif host in ("library.oapen.org","memo.oapen.org"):
                        detail += " OAPEN refused this published link; open the source record or retry later."
                elif status in (404, 410):
                    detail += " Endpoint not available; the provider may have moved it."
                elif status >= 500:
                    detail += " Provider server error; retry later."
                raise SourceError(detail)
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
            raise SourceError(f"Transfer interrupted at {self.last_endpoint}: {exc}. Retry later.") from exc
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
        self.conn.commit()

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def rows(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM books ORDER BY title COLLATE NOCASE")]

    def exists_source_id(self, source, external_id, extension=None):
        row = self.conn.execute("SELECT local_path, sha256 FROM books WHERE source=? AND external_id=?",
                                (source, external_id)).fetchone()
        return bool(row and row[0] and row[1] and Path(row[0]).is_file()
                    and Path(row[0]).suffix.lower() != ".json"
                    and (extension is None or Path(row[0]).suffix.lower() == "." + extension))

    def exists_duplicate(self, canonical_key):
        rows = self.conn.execute("SELECT local_path, sha256 FROM books WHERE canonical_key=?", (canonical_key,))
        return any(r[0] and r[1] and Path(r[0]).is_file() and Path(r[0]).suffix.lower() != ".json" for r in rows)

    def upsert_book(self, book: BookRecord, local_path: Path | None, sha256: str | None) -> None:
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
                json.dumps(asdict(book), ensure_ascii=False),
                str(local_path) if local_path and local_path.suffix.lower() == ".json" else None,
                sha256 if local_path and local_path.suffix.lower() == ".json" else None,
            ),
        )
        self.conn.commit()

    def unexported_books(self) -> list[tuple[int, str]]:
        rows = self.conn.execute(
            "SELECT id, local_path FROM books WHERE local_path IS NOT NULL AND exported_calibre = 0"
        ).fetchall()
        return [(r[0], r[1]) for r in rows]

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
    return availability(book) in ("offered","pending")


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
    check_cancel(client.cancel)
    choice = pick_format(book.formats, preferred) if download_candidate(book) else None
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
                for hop in range(2):
                    with client.get(url, stream=True) as resp:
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
                        html="text/html" in ctype or b"<html" in lower or b"<!doctype html" in lower
                        if book.source=="standard_ebooks" and ext in ("epub","kepub","azw3") and html:
                            if hop:
                                raise ValueError("Standard Ebooks returned a second web page instead of the book. Open the source in your browser.")
                            from .sources.standard_ebooks import public_download_target
                            page=bytearray(first)
                            for chunk in chunks:
                                check_cancel(client.cancel)
                                page.extend(chunk)
                                if len(page)>512*1024:
                                    raise ValueError("Standard Ebooks download page too large; use the source page in your browser.")
                            url=public_download_target(getattr(resp,"url",url),bytes(page))
                            continue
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
                        break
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
                            root=fromstring(epub.read(container))
                            paths=[node.get("full-path","") for node in root.iter() if node.tag.rsplit("}",1)[-1]=="rootfile"]
                            if not paths or not all(name and name in epub.namelist() for name in paths):
                                raise ValueError("EPUB contains no valid publication rootfile.")
                    except (zipfile.BadZipFile, KeyError, ParseError) as exc:
                        raise ValueError("Downloaded EPUB is incomplete or invalid.") from exc
            fh.flush()
            os.fsync(fh.fileno())
        check_cancel(client.cancel)
        return _commit(Path(temp), dest), digest.hexdigest()
    finally:
        Path(temp).unlink(missing_ok=True)


def export_to_calibre(db, calibre_library, cancel=None, report=print):
    executable = shutil.which("calibredb")
    if not executable:
        raise RuntimeError("Calibre command 'calibredb' not found. Install Calibre, ensure calibredb is on PATH, and retry File → Export Library → Export to Calibre.")
    if not (Path(calibre_library) / "metadata.db").is_file():
        raise ValueError("Choose an existing Calibre library folder containing metadata.db.")
    failures = 0
    for book_id, path_str in db.unexported_books():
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
