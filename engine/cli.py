"""Libralina CLI uses the same bounded searches and download logic as the GUI."""
import argparse
from pathlib import Path
from threading import Event
from .core import CatalogDB, PoliteClient, FORMAT_PRIORITY, download_book, export_to_calibre, pick_format, diagnostic, LOOKUP_BUDGET, availability_label, unavailable_reason, download_candidate
from .sources import ADAPTERS, resolve_formats
from .search import search_many
from .identity import format_assessment

def main(argv=None):
    parser=argparse.ArgumentParser(description="Libralina — multi-repository book search and diagnostics")
    parser.add_argument("query",nargs="?",default="")
    parser.add_argument("--sources",nargs="+",choices=list(ADAPTERS),default=list(ADAPTERS))
    parser.add_argument("--formats",nargs="+",choices=FORMAT_PRIORITY,default=FORMAT_PRIORITY)
    parser.add_argument("--limit",type=int,default=5)
    parser.add_argument("--library-dir",type=Path,default=Path.home()/"Downloads"/"Libralina")
    parser.add_argument("--download",action="store_true")
    parser.add_argument("--metadata-only",action="store_true")
    parser.add_argument("--include-unavailable",action="store_true",help="Include catalogue-only and lending records.")
    parser.add_argument("--skip-duplicates",action="store_true")
    parser.add_argument("--calibre-library",type=Path)
    parser.add_argument("--diagnose",action="store_true",help="Test each repository with the query; repository cache may be refreshed, but no library DB or ebook is written.")
    args=parser.parse_args(argv)
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    if args.diagnose and (args.download or args.metadata_only or args.calibre_library):
        parser.error("--diagnose performs searches only; omit download/export flags")
    cancel=Event()
    failures=0
    def reports(query):
        for result in search_many(query,args.sources,args.limit,cancel,include_unavailable=args.include_unavailable or args.metadata_only,note=lambda message:print(message,flush=True)):
            print(result.summary(),flush=True)
            if result.error:
                print("  Error: "+result.error,flush=True)
            for warning in result.warnings:
                print("  Warning: "+warning,flush=True)
            yield result
    if args.diagnose:
        try:
            for result in reports(args.query or "history"):
                failures+=bool(result.error or result.warnings)
        except KeyboardInterrupt:
            cancel.set()
            return 130
        return int(bool(failures))
    folder=args.library_dir.expanduser().resolve()
    folder.mkdir(parents=True,exist_ok=True)
    try:
        with CatalogDB(folder/"catalog.sqlite") as db, PoliteClient(cancel=cancel) as client:
            for result in reports(args.query) if args.query else ():
                failures+=bool(result.error or result.warnings)
                for book in result.books:
                    db.upsert_book(book,None,None)
                    print(f"{book.source}: {book.title} — {', '.join(book.authors)} | {availability_label(book)}")
                    if not (args.download or args.metadata_only):
                        continue
                    try:
                        if not args.metadata_only and book.metadata.get("format_lookup_pending"):
                            with PoliteClient(cancel=cancel,budget=LOOKUP_BUDGET) as lookup:
                                book=resolve_formats(lookup,book)
                            db.upsert_book(book,None,None)
                        if not args.metadata_only:db.review_existing(book,cancel)
                        choice=pick_format(book.formats,args.formats)
                        if not args.metadata_only and choice and db.exists_source_id(book.source,book.external_id,choice[0],cancel):
                            continue
                        if not args.metadata_only and args.skip_duplicates and db.exists_duplicate(book.canonical_key,cancel) and not db.exists_source_id(book.source,book.external_id,cancel=cancel):
                            continue
                        saved=download_book(client,book,folder/"files",args.formats,args.metadata_only)
                        if not saved:
                            db.record_attempts(book)
                            print(unavailable_reason(book,args.formats))
                            failures+=1
                            continue
                        evidence=book.metadata.get("acquisition_saved")
                        db.upsert_book(book,*saved)
                        if evidence:print(format_assessment(evidence))
                        print(f"Saved {saved[0]} — SHA-256 {saved[1]}")
                    except Exception as exc:
                        db.record_attempts(book)
                        print(f"Download failed: {diagnostic(exc)}")
                        failures+=1
            if args.calibre_library:
                try:
                    export_to_calibre(db,args.calibre_library)
                except Exception as exc:
                    print(f"Calibre export failed: {exc}")
                    failures+=1
    except KeyboardInterrupt:
        cancel.set()
        return 130
    return int(bool(failures))
