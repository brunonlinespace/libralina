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
import shutil
from contextlib import contextmanager
from threading import Lock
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

RAW_LIMITS = {"gutenberg": MAX_CATALOG_BYTES, "doab": 512*1024*1024}
STAGE_LIMITS = {"gutenberg": 1024*1024*1024, "doab": 1536*1024*1024}
RESERVE = 32*1024*1024
LOCK_WAIT = 30.0
BATCH = 1000
COOLDOWN = 15.0
_recent_failures = {}
_failure_lock = Lock()
COLUMNS = ("id","title","author","words","candidate","payload")

def _read(path):
    return sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)

def _book(payload, source, ident):
    book=BookRecord(**json.loads(payload))
    if book.source!=source or str(book.external_id)!=str(ident) or not book.title:
        raise ValueError("Catalogue record identity mismatch.")
    return book

def _inspect(path, source, thorough=False, client=None):
    if not path.is_file(): return None
    try:
        with _closing(_read(path)) as conn:
            if client:
                conn.set_progress_handler(lambda: _interrupted(client),10000)
            if conn.execute("PRAGMA user_version").fetchone()[0]!=1: return None
            if tuple(r[1] for r in conn.execute("PRAGMA table_info(books)"))!=COLUMNS: return None
            row=conn.execute("SELECT id,payload FROM books LIMIT 1").fetchone()
            if not row: return None
            _book(row[1],source,row[0])
            meta=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalogue_meta'").fetchone()
            count=None
            if meta:
                saved=conn.execute("SELECT source,records,raw_bytes FROM catalogue_meta").fetchall()
                if len(saved)!=1 or saved[0][0]!=source or not 0<saved[0][1]<=MAX_RECORDS or not 0<saved[0][2]<=RAW_LIMITS[source]:return None
                count=saved[0][1]
            if thorough:
                if conn.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:return None
                actual=conn.execute("SELECT count(*) FROM books").fetchone()[0]
                if not 0<actual<=MAX_RECORDS or (count is not None and count!=actual):return None
                count=actual
            return (count,path.stat().st_mtime)
    except (sqlite3.Error,ValueError,TypeError,OSError):
        if client: client.remaining()
        return None

from contextlib import closing as _closing

def _interrupted(client):
    try: client.remaining(); return 0
    except Exception: return 1

@contextmanager
def _writer(path, client, wait):
    # Permanent small lock inode; never unlink (would race other processes).
    path.parent.mkdir(parents=True,exist_ok=True)
    lock=open(str(path)+".lock","a+b")
    acquired=False
    try:
        if os.name=="nt":
            import msvcrt
            if not lock.seek(0,2):lock.write(b"0");lock.flush()
            def acquire():
                lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            def release():
                lock.seek(0);msvcrt.locking(lock.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            def acquire():fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            def release():fcntl.flock(lock.fileno(),fcntl.LOCK_UN)
        deadline=time.monotonic()+min(LOCK_WAIT,max(0,client.remaining()))
        while True:
            client.remaining()
            try:acquire();acquired=True;break
            except (BlockingIOError,PermissionError,OSError):
                if not wait or time.monotonic()>=deadline:break
                time.sleep(.1)
        yield acquired
    finally:
        try:
            if acquired:release()
        finally:lock.close()

def _space(root, raw, index, source, growth=0):
    used=sum(p.stat().st_size for p in (raw,index,Path(str(index)+"-journal"),Path(str(index)+"-wal")) if p.exists())
    if used+growth>STAGE_LIMITS[source]:
        raise SourceError("Catalogue staging footprint exceeds safety limit.")
    if shutil.disk_usage(root).free<RESERVE+growth:
        raise SourceError("Insufficient catalogue cache disk space; free space and retry.")
    return used

def _build(client,path,source,url,parser,prior):
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,raw_name=tempfile.mkstemp(prefix=path.stem+"-",suffix=".download",dir=path.parent);os.close(fd)
    raw=Path(raw_name);index=None
    try:
        fd,index_name=tempfile.mkstemp(prefix=path.stem+"-",suffix=".sqlite.tmp",dir=path.parent);os.close(fd)
        index=Path(index_name)
        peak=_space(path.parent,raw,index,source)
        client.note(f"Fetching official catalogue from {url} (first use or scheduled refresh).")
        size=0;cap=RAW_LIMITS[source]
        with client.get(url,stream=True) as response,raw.open("wb") as output:
            headers={str(k).lower():str(v) for k,v in getattr(response,"headers",{}).items()}
            declared=None
            if headers.get("content-encoding","").lower().strip() in ("","identity") and not headers.get("transfer-encoding"):
                length=headers.get("content-length","")
                if length.isdecimal():declared=int(length)
            if declared is not None:
                if declared>cap:raise SourceError("Official catalogue exceeds source byte safety limit.")
                _space(path.parent,raw,index,source,declared)
            for chunk in response.iter_content(chunk_size=128*1024):
                client.remaining()
                size+=len(chunk)
                if size>cap:raise SourceError("Official catalogue exceeds source byte safety limit.")
                _space(path.parent,raw,index,source,len(chunk))
                if chunk:output.write(chunk)
                if size//4194304>(size-len(chunk))//4194304:
                    client.note(f"Catalogue received: {size/1048576:.0f} MiB")
            if declared is not None and declared!=size:raise SourceError("Catalogue transfer length mismatch.")
        if not size:raise SourceError("Official catalogue is empty.")
        peak=max(peak,_space(path.parent,raw,index,source))
        client.note("Building local search index…")
        count=0
        with _closing(sqlite3.connect(index)) as conn:
            conn.execute("PRAGMA user_version=1")
            conn.execute("PRAGMA cache_size=-8192")
            conn.execute("PRAGMA journal_mode=DELETE")
            page=conn.execute("PRAGMA page_size").fetchone()[0]
            conn.execute(f"PRAGMA max_page_count={max(1,(STAGE_LIMITS[source]-size)//page)}")
            conn.execute("CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT, author TEXT, words TEXT, candidate INTEGER, payload TEXT)")
            for book,subjects in parser(raw):
                client.remaining();count+=1
                if count>MAX_RECORDS:raise SourceError("Catalogue exceeds record safety limit.")
                if book.source!=source or not book.external_id or not book.title:raise SourceError("Invalid catalogue record identity.")
                payload=json.dumps(asdict(book),ensure_ascii=False)
                if len(payload.encode())>2*1024*1024 or len(subjects)>2*1024*1024:raise SourceError("Catalogue record exceeds safety limit.")
                title=search_text(book.title);author=search_text(" ".join(book.authors))
                words=search_text(" ".join((book.title," ".join(book.authors),subjects)))
                conn.execute("INSERT OR IGNORE INTO books VALUES (?, ?, ?, ?, ?, ?)",(book.external_id,title,author,words,int(download_candidate(book)),payload))
                if count%BATCH==0:
                    peak=max(peak,_space(path.parent,raw,index,source));conn.commit()
                    if count%10000==0:client.note(f"Indexed {count:,} catalogue records…")
            peak=max(peak,_space(path.parent,raw,index,source));conn.commit()
            actual=conn.execute("SELECT count(*) FROM books").fetchone()[0]
            if not actual:raise SourceError("Official catalogue contains no recognised book records; format may have changed.")
            if prior and prior[0] is None:prior=_inspect(path,source,True,client)
            if prior and prior[0] and prior[0]>=100 and actual*2<prior[0]:
                raise SourceError(f"Catalogue count collapsed from {prior[0]:,} to {actual:,}; refusing suspect incomplete refresh.")
            conn.execute("CREATE TABLE catalogue_meta (source TEXT, records INTEGER, raw_bytes INTEGER)")
            conn.execute("INSERT INTO catalogue_meta VALUES (?,?,?)",(source,actual,size));conn.commit()
        peak=max(peak,_space(path.parent,raw,index,source))
        if not _inspect(index,source,True,client):raise SourceError("New catalogue failed integrity validation.")
        client.remaining();check_cancel(client.cancel)
        os.replace(index,path)
        client.note(f"Local catalogue updated: {actual:,} titles; raw {size:,} bytes; index {path.stat().st_size:,} bytes; sampled staged peak {peak:,} bytes.")
    finally:
        raw.unlink(missing_ok=True)
        if index:
            for p in (index,Path(str(index)+"-journal"),Path(str(index)+"-wal"),Path(str(index)+"-shm")):p.unlink(missing_ok=True)

def _stale(client,prior,reason):
    age=max(0,(time.time()-prior[1])/86400)
    client.warn(f"Catalogue refresh failed/deferred — {reason}. Searching the previous local snapshot (stale; {age:.1f} days old).")

def _refresh(client,path,source,url,parser,ttl,prior,force=False):
    try:
        with _writer(path,client,not prior or force) as acquired:
            if not acquired:raise SourceError("Another catalogue refresh is in progress; retry later.")
            current=_inspect(path,source)
            if current and (not force or current!=prior) and time.time()-current[1]<=ttl:return
            _build(client,path,source,url,parser,current)
    except Cancelled:raise
    except Exception as exc:
        check_cancel(client.cancel)
        if not prior or force:raise SourceError(f"{source} catalogue not available — {diagnostic(exc)}.") from exc
        reason=diagnostic(exc)
        with _failure_lock:
            if len(_recent_failures)>=256:_recent_failures.clear()
            _recent_failures[str(path.resolve())]=(time.monotonic()+COOLDOWN,prior,reason)
        _stale(client,prior,reason)

def search_catalogue(client, source, url, parser, query, limit, ttl):
    root=Path(getattr(client,"cache_dir",None) or default_cache())
    path=root/(source+"-v1.sqlite")
    prior=_inspect(path,source)
    refreshed=not prior or time.time()-prior[1]>ttl
    if refreshed:
        with _failure_lock:
            recent=_recent_failures.get(str(path.resolve()))
        if prior and recent and recent[0]>time.monotonic() and recent[1]==prior:
            check_cancel(client.cancel)
            _stale(client,prior,recent[2]+"; brief retry cooldown")
        else:_refresh(client,path,source,url,parser,ttl,prior)
    else:client.note("Searching cached official catalogue (no network request).")
    try:return _query(client,path,source,query,limit)
    except (sqlite3.Error,ValueError,TypeError,OSError) as exc:
        check_cancel(client.cancel)
        if refreshed:raise SourceError(f"{source} catalogue unreadable — {diagnostic(exc)}.") from exc
        client.warn("Cached catalogue is unreadable; attempting one safe rebuild.")
        _refresh(client,path,source,url,parser,ttl,prior,force=True)
        try:return _query(client,path,source,query,limit)
        except (sqlite3.Error,ValueError,TypeError,OSError) as e:
            check_cancel(client.cancel)
            raise SourceError(f"{source} catalogue unreadable — {diagnostic(e)}.") from e

def _query(client,path,source,query,limit):
    check_cancel(client.cancel)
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
    conn=_read(path)
    try:
        deadline=time.monotonic()+5
        conn.set_progress_handler(lambda: int(client.cancel.is_set() or time.monotonic()>deadline),10000)
        rows=conn.execute("SELECT id,payload FROM books WHERE "+clauses+
            " ORDER BY CASE WHEN title=? THEN 0 WHEN title LIKE ? ESCAPE '\\' THEN 1 WHEN author LIKE ? ESCAPE '\\' THEN 2 ELSE 3 END, length(title), title LIMIT ?",values).fetchall()
    finally:
        conn.close()
    return [_book(row[1],source,row[0]) for row in rows]
