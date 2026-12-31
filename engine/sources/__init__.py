from __future__ import annotations

from typing import Callable

from ..core import BookRecord, PoliteClient
from . import (
    gallica,
    gutenberg,
    internet_archive,
    loc,
    oapen,
    open_library,
    openstax,
    standard_ebooks,
    wikisource,
)

AdapterFn = Callable[[PoliteClient, str, int], list[BookRecord]]

ADAPTERS: dict[str, AdapterFn] = {
    "gutenberg": gutenberg.search,
    "standard_ebooks": standard_ebooks.search,
    "internet_archive": internet_archive.search,
    "wikisource": wikisource.search,
    "gallica": gallica.search,
    "loc": loc.search,
    "oapen": oapen.search,
    "openstax": openstax.search,
    "open_library": open_library.search,
}

def resolve_formats(client, book):
    if book.metadata.get("format_lookup_pending"):
        resolvers={"internet_archive":internet_archive.resolve,"standard_ebooks":standard_ebooks.resolve,
                   "openstax":openstax.resolve,"gutenberg":gutenberg.resolve,"oapen":oapen.resolve,
                   "open_library":open_library.resolve,"loc":loc.resolve}
        resolver=resolvers.get(book.source)
        if resolver:
            return resolver(client,book)
    return book
