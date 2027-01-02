from __future__ import annotations

from typing import Callable

from ..core import BookRecord, PoliteClient, SourceError, failure_context, require_active_source
from . import (
    doab,
    open_textbook_library,
    gallica,
    gutenberg,
    internet_archive,
    open_library,
    openstax,
    wikisource,
)

AdapterFn = Callable[[PoliteClient, str, int], list[BookRecord]]

ADAPTERS: dict[str, AdapterFn] = {
    "gutenberg": gutenberg.search,
    "internet_archive": internet_archive.search,
    "wikisource": wikisource.search,
    "gallica": gallica.search,
    "openstax": openstax.search,
    "open_library": open_library.search,
    "doab": doab.search,
    "open_textbook_library": open_textbook_library.search,
}

def resolve_formats(client, book):
    require_active_source(book.source)
    if book.metadata.get("format_lookup_pending"):
        resolvers={"internet_archive":internet_archive.resolve,
                   "openstax":openstax.resolve,"gutenberg":gutenberg.resolve,
                   "open_library":open_library.resolve,
                   "doab":doab.resolve,"open_textbook_library":open_textbook_library.resolve}
        resolver=resolvers.get(book.source)
        if resolver:
            book.metadata.pop("provider_failure",None)
            try:
                return resolver(client,book)
            except SourceError as exc:
                raise failure_context(exc,book,"Format resolution")
    return book
