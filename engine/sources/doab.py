"""Directory of Open Access Books: official CSV metadata export, indexed locally."""
import csv
import re
from urllib.parse import urlsplit
from ..catalogs import search_catalogue
from ..core import BookRecord, SourceError
from .open_access import allowed_url, attach_links, open_rights, resolve_pending

CATALOG = "https://memo.doabooks.org/file/oapen/DOAB.csv"
REQUIRED = {"id", "dc.title", "dc.type", "dc.identifier.uri",
            "BITSTREAM_Download_URL", "BITSTREAM_License"}


def parts(value):
    return [v.strip() for v in re.split(r";|\|\|", value or "") if v.strip()]


def urls(value):
    # Only split at documented multi-value separators followed by a URL,
    # rather than breaking semicolons within URLs themselves.
    return [v.strip() for v in re.split(r"(?:;|\|\|)\s*(?=https?://)", value or "") if v.strip()]


def records(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, strict=True)
        if not REQUIRED.issubset(reader.fieldnames or ()):
            raise SourceError("DOAB CSV catalogue has missing or changed required columns.")
        for row in reader:
            if None in row or any(row[k] is None for k in REQUIRED):
                raise SourceError("DOAB CSV contains a malformed record.")
            # DOAB exports also contain chapters; they are not complete books.
            if row["dc.type"].strip().casefold() not in ("book", "monograph"):
                continue
            if row.get("oapen.relation.isPartOfBook", "").strip():
                continue
            title = row["dc.title"].strip()
            ident = row["id"].strip()
            if not title or not ident:
                continue
            subtitle = row.get("dc.title.alternative", "").strip()
            if subtitle and subtitle not in title:
                title += ": " + subtitle
            source = allowed_url(row["dc.identifier.uri"].strip())
            if source and urlsplit(source).hostname != "directory.doabooks.org":
                source = ""
            authors = parts(row.get("dc.contributor.author")) or parts(row.get("dc.contributor.editor"))
            licence = row["BITSTREAM_License"].strip()
            rights = parts(licence)
            subjects = parts(row.get("dc.subject.classification.description")) + parts(row.get("dc.subject.other"))
            year = re.search(r"\b\d{4}\b", row.get("dc.date.issued", ""))
            book = BookRecord("doab", ident, title, list(dict.fromkeys(authors)),
                language=row.get("dc.language", ""), year=year.group() if year else "",
                license_info=licence or "DOAB — licence not stated",
                metadata={"source_url": source, "isbn": parts(row.get("BITSTREAM_ISBN")) or parts(row.get("oapen.relation.isbn")),
                          "doi": row.get("oapen.identifier.doi", ""), "publisher": row.get("oapen.relation.isPublishedBy_publisher.name", ""),
                          "subjects": subjects, "format_lookup_pending": False})
            if rights and all(open_rights(v) for v in rights):
                attach_links(book, [(url, "") for url in urls(row["BITSTREAM_Download_URL"])])
            else:
                book.metadata.update(availability="metadata", availability_reason=
                    "DOAB did not identify an open licence for the downloadable content.")
            yield book, " ".join(subjects)


def search(client, query, limit=10):
    return search_catalogue(client, "doab", CATALOG, records, query, limit, 7 * 86400)


def resolve(client, book):
    return resolve_pending(client, book)
