"""Provider catalogue snapshots; never write discovered records into the user's library DB.

Download official machine-readable exports once, build a separate SQLite index in
a temporary file, then publish atomically. A failed refresh never destroys the
previous searchable snapshot.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from unicodedata import normalize

from .core import BookRecord, Cancelled, SourceError, check_cancel, diagnostic, download_candidate

MAX_CATALOG_BYTES = 384 * 1024 * 1024
MAX_RECORDS = 500_000
CATALOG_BUDGET = 240.0

def default_cache():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
    return base / "brunonlinespace" / "felina-fetcher" / "libralina" / "catalogues"

def search_text(text):
    return " ".join(re.findall(r"\w+", normalize("NFKC", str(text)).casefold()))

def _valid(path):
    if not path.is_file():
        return False
    try:
        conn=sqlite3.connect(path)
        try:
            row = conn.execute("SELECT 1 FROM books LIMIT 1").fetchone()
            return bool(row and conn.execute("PRAGMA user_version").fetchone()[0] == 1)
        finally:
            conn.close()
    except sqlite3.Error:
        return False

def _build(client, path, url, parser):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_name = tempfile.mkstemp(prefix=path.stem+"-", suffix=".download", dir=path.parent)
    os.close(fd)
    fd, index_name = tempfile.mkstemp(prefix=path.stem+"-", suffix=".sqlite.tmp", dir=path.parent)
    os.close(fd)
    raw, index = Path(raw_name), Path(index_name)
    try:
        client.note(f"Fetching official catalogue from {url} (first use or scheduled refresh).")
        size=0
        with client.get(url, stream=True) as response, raw.open("wb") as output:
            for chunk in response.iter_content(chunk_size=128*1024):
                client.remaining()
                size += len(chunk)
                if size > MAX_CATALOG_BYTES:
                    raise SourceError("Official catalogue exceeds the 384 MiB safety limit.")
                if chunk:
                    output.write(chunk)
                # First fetch can take minutes; provide visible byte progress.
                if size // (4*1024*1024) > (size-len(chunk)) // (4*1024*1024):
                    client.note(f"Catalogue received: {size/1048576:.0f} MiB")
        if not size:
            raise SourceError("Official catalogue is empty.")
        client.note("Building local search index…")
        count=0
        conn=sqlite3.connect(index)
        try:
            conn.execute("PRAGMA user_version=1")
            conn.execute("CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT, author TEXT, words TEXT, candidate INTEGER, payload TEXT)")
            for book, subjects in parser(raw):
                client.remaining()
                count += 1
                if count % 10000 == 0:
                    client.note(f"Indexed {count:,} catalogue records…")
                if count > MAX_RECORDS:
                    raise SourceError("Catalogue exceeds record safety limit.")
                title = search_text(book.title)
                author = search_text(" ".join(book.authors))
                words = search_text(" ".join((book.title, " ".join(book.authors), subjects)))
                conn.execute("INSERT OR IGNORE INTO books VALUES (?, ?, ?, ?, ?, ?)",
                             (book.external_id,title,author,words,int(download_candidate(book)),json.dumps(asdict(book),ensure_ascii=False)))
            if not count:
                raise SourceError("Official catalogue contains no recognised book records; format may have changed.")
            conn.commit()
            count=conn.execute("SELECT count(*) FROM books").fetchone()[0]
        finally:
            conn.close()
        check_cancel(client.cancel)
        os.replace(index,path)
        client.note(f"Local catalogue updated: {count:,} titles.")
    finally:
        raw.unlink(missing_ok=True)
        index.unlink(missing_ok=True)

def search_catalogue(client, source, url, parser, query, limit, ttl):
    root = Path(getattr(client, "cache_dir", None) or default_cache())
    path=root/(source+"-v1.sqlite")
    good=_valid(path)
    if not good or time.time()-path.stat().st_mtime>ttl:
        try:
            _build(client,path,url,parser)
            good=True
        except Cancelled:
            raise
        except Exception as exc:
            if not good:
                raise SourceError(f"{source} catalogue not available — {diagnostic(exc)}. First search needs a successful catalogue download.") from exc
            client.warn(f"Catalogue refresh failed — {diagnostic(exc)}. Searching the previous local snapshot.")
    else:
        client.note("Searching cached official catalogue (no network request).")
    tokens=search_text(query).split()
    if not tokens:
        return []
    # LIKE parameters are escaped. Rank exact title, title phrase, then author/subject.
    pattern=lambda s: "%"+s.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%"
    clauses=" AND ".join("words LIKE ? ESCAPE '\\'" for _ in tokens)
    if not getattr(client,"include_unavailable",True):
        clauses+=" AND candidate=1"
    phrase=" ".join(tokens)
    values=[pattern(t) for t in tokens]+[phrase,pattern(phrase),pattern(phrase),limit]
    conn=sqlite3.connect(path)
    try:
        rows=conn.execute("SELECT payload FROM books WHERE "+clauses+
            " ORDER BY CASE WHEN title=? THEN 0 WHEN title LIKE ? ESCAPE '\\' THEN 1 WHEN author LIKE ? ESCAPE '\\' THEN 2 ELSE 3 END, length(title), title LIMIT ?",values).fetchall()
    finally:
        conn.close()
    return [BookRecord(**json.loads(row[0])) for row in rows]
