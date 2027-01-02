"""Concurrent bounded repository search shared by GUI and CLI."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import dataclass, field
from time import monotonic

from .core import PoliteClient, Cancelled, check_cancel, diagnostic, SEARCH_BUDGET, BookRecord, download_candidate, RETIRED_SOURCE_NAMES, require_active_source
from .sources import ADAPTERS
from .catalogs import CATALOG_BUDGET

NAMES = dict(gutenberg="Project Gutenberg",internet_archive="Internet Archive",
    wikisource="Wikisource",gallica="Gallica",openstax="OpenStax",open_library="Open Library",doab="DOAB",
    open_textbook_library="Open Textbook Library")
MAX_PARALLEL = 4

@dataclass
class SourceResult:
    source: str
    books: list[BookRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    elapsed: float = 0
    requests: int = 0
    endpoint: str = ""
    omitted: int = 0

    def summary(self):
        status = "FAILED" if self.error else "PARTIAL" if self.warnings else "OK"
        return f"{NAMES.get(self.source,self.source)}: {status} — {len(self.books)} result(s), {self.elapsed:.1f}s, {self.requests} HTTP call(s)" + (f" — {self.omitted} known non-downloadable result(s) omitted" if self.omitted else "") + (f" — {self.endpoint}" if self.endpoint else "")


def source_display_name(source):
    return NAMES.get(source,RETIRED_SOURCE_NAMES.get(source,source))


def run_source(source,query,limit,cancel,budget,include_unavailable,cache_dir,note):
    start = monotonic()
    result = SourceResult(source)
    if source in RETIRED_SOURCE_NAMES:
        try:require_active_source(source)
        except Exception as exc:result.error=diagnostic(exc)
        return result
    effective_budget=CATALOG_BUDGET if source in ("gutenberg","doab") and budget==SEARCH_BUDGET else budget
    with PoliteClient(cancel=cancel,budget=effective_budget,warn=result.warnings.append,
                      note=lambda value:note(f"{NAMES[source]} — {value}"),cache_dir=cache_dir,
                      include_unavailable=include_unavailable) as client:
        try:
            books=ADAPTERS[source](client,query,limit)
            if not include_unavailable:
                filtered=[book for book in books if download_candidate(book)]
                result.omitted=len(books)-len(filtered)
                books=filtered
            result.books=books[:limit]
            check_cancel(cancel)
        except Cancelled:
            raise
        except Exception as exc:
            result.error = diagnostic(exc)
        finally:
            result.elapsed=monotonic()-start
            result.requests=client.requests
            result.endpoint=client.last_endpoint
    return result


def search_many(query,sources,limit,cancel,*,budget=SEARCH_BUDGET,progress=lambda *_:None,include_unavailable=True,cache_dir=None,note=lambda *_:None):
    """Submit only a bounded active set; yield completed sources immediately.

    Cancellation prevents queued submissions and cooperatively stops in-flight
    I/O, using bounded socket timeouts. No network worker survives the job.
    """
    ids = list(dict.fromkeys(sources))
    if not ids:
        return
    pending_ids=iter(ids)
    futures={}
    complete=0
    last_state=None
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL,len(ids)),thread_name_prefix="libralina-source") as pool:
        def schedule():
            check_cancel(cancel)
            key=next(pending_ids,None)
            if key is not None:
                futures[pool.submit(run_source,key,query,limit,cancel,budget,include_unavailable,cache_dir,note)]=key
        try:
            for _ in range(min(MAX_PARALLEL,len(ids))):
                schedule()
            while futures:
                check_cancel(cancel)
                state=(tuple(futures.values()),complete,len(ids))
                if state!=last_state:
                    progress(*state)
                    last_state=state
                done,_=wait(tuple(futures),timeout=0.1,return_when=FIRST_COMPLETED)
                for future in done:
                    check_cancel(cancel)
                    futures.pop(future)
                    result=future.result()
                    complete+=1
                    yield result
                    schedule()
            progress((),complete,len(ids))
        finally:
            if futures:
                cancel.set()
            for future in futures:
                future.cancel()
