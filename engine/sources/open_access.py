"""Shared, conservative PDF/EPUB link handling for DOAB and OTL only."""
from ipaddress import ip_address
from urllib.parse import unquote, urlsplit
from ..core import openly_licensed, public_url, check_cancel, Cancelled, SourceError, failure_context, stop_provider_lookup


def allowed_url(value):
    try:
        url = public_url(value)
        if not url:
            return ""
        p = urlsplit(url)
        host = p.hostname.rstrip(".").lower()
        if host == "localhost" or "." not in host or host.endswith((".localhost", ".local", ".internal")):
            return ""
        try:
            if not ip_address(host).is_global:
                return ""
        except ValueError:
            pass
        return url
    except (ValueError, AttributeError):
        return ""


def explicit_format(url):
    path = unquote(urlsplit(url).path).lower()
    return next((ext for ext in ("epub", "pdf") if path.endswith("." + ext)), "")


def open_rights(value):
    """Catalogue licence values (not the licence of the catalogue itself)."""
    if not isinstance(value, str):
        return False
    v = value.strip().casefold()
    if any(mark in v for mark in ("all rights reserved", "restricted", "embargo",
                                  "not open access", "not public domain", "permission required")):
        return False
    # OTL publishes named Creative Commons licences rather than their URLs.
    if v in {"attribution", "attribution-sharealike", "attribution-noncommercial",
             "attribution-noncommercial-sharealike", "attribution-noderivatives",
             "attribution-noncommercial-noderivatives", "attribution-noderivs",
             "attribution-noncommercial-noderivs", "no rights reserved",
             "free documentation license (gnu)", "gnu free documentation license",
             "public domain", "open access"}:
        return True
    return openly_licensed(v)


def attach_links(book, candidates):
    """Preserve explicit URL provenance; no format inferred from a landing page."""
    verified_candidates = []
    for url, expected in candidates:
        url = allowed_url(url)
        if not url:
            continue
        ext = explicit_format(url)
        if expected and ext and ext != expected:
            continue
        if ext:
            book.formats.setdefault(ext, url)
        else:
            verified_candidates.append((url, expected))
    if book.formats:
        book.metadata["unverified_formats"] = True
    if verified_candidates:
        book.metadata["pending_file_links"] = list(dict.fromkeys(verified_candidates))[:3]
        book.metadata["format_lookup_pending"] = True
    elif not book.formats:
        book.metadata.update(availability="metadata", availability_reason=
                             "No supported public PDF or EPUB link is declared for this edition.")
    return book


def resolve_pending(client, book):
    """Inspect only declared file candidates; never scrape a viewer or invent a URL."""
    failures = []
    for url, expected in book.metadata.get("pending_file_links", [])[:3]:
        check_cancel(client.cancel)
        if not allowed_url(url):
            continue
        try:
            with client.get(url, stream=True, **({"redirect_check": allowed_url} if book.source=="open_textbook_library" else {})) as reply:
                final = getattr(reply, "url", url)
                if not allowed_url(final):
                    continue
                it = iter(reply.iter_content(chunk_size=4096))
                prefix = b""
                for chunk in it:
                    check_cancel(client.cancel)
                    prefix += chunk
                    if len(prefix) >= 8:
                        break
                ext = ""
                if prefix.lstrip().startswith(b"%PDF-"):
                    ext = "pdf"
                elif prefix.startswith(b"PK\x03\x04"):
                    # A generic ZIP is not considered an EPUB just because it
                    # has a ZIP signature. Full EPUB validation still follows.
                    mime = reply.headers.get("Content-Type", "").lower()
                    disposition = reply.headers.get("Content-Disposition", "").lower()
                    if ("application/epub+zip" in mime or ".epub" in disposition
                            or explicit_format(final) == "epub"):
                        ext = "epub"
                if ext and (not expected or expected == ext):
                    book.formats.setdefault(ext, url)
        except Cancelled:
            raise
        except SourceError as exc:
            # Preserve existing HTTP diagnostics, rather than a false success.
            failures.append(failure_context(exc,book,"Declared file resolution",expected or None,url))
            if stop_provider_lookup(exc):
                break
    if failures and not book.formats:
        raise failures[0]
    for exc in failures:
        client.warn(str(exc))
    book.metadata["format_lookup_pending"] = False
    if not book.formats:
        book.metadata.update(availability="metadata", availability_reason=
                             "Published links did not return a native PDF or EPUB; open the source record.")
    else:
        book.metadata["unverified_formats"] = True
    return book
