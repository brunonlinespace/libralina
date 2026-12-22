"""Use the public human-facing search, not the members-only OPDS feed.

Only request a bounded search page. Explicitly selected books may resolve
published file links from their public item page; no bulk/deep crawl.
"""
from html.parser import HTMLParser
from urllib.parse import urljoin,urlsplit
import re
from ..core import BookRecord, PoliteClient, SourceError

BASE="https://standardebooks.org/"
BOOK_PATH=re.compile(r"^/ebooks/[a-z0-9_-]+/[a-z0-9_-]+(?:/[a-z0-9_-]+)?/?$")

class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links=[]
        self.anchor=None
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=="a":
            if self.anchor:
                self.links.append(self.anchor)
            self.anchor=[attrs.get("href",""),[],attrs.get("title","")]
        elif tag=="img" and self.anchor and attrs.get("alt"):
            self.anchor[1].append(attrs["alt"])
    def handle_data(self,data):
        if self.anchor:
            self.anchor[1].append(data)
    def handle_endtag(self,tag):
        if tag=="a" and self.anchor:
            self.links.append(self.anchor)
            self.anchor=None

def _links(response):
    parser=Links()
    parser.feed(response.content.decode("utf-8",errors="replace"))
    parser.close()
    return parser.links

def _public_url(href):
    if not href:
        return ""
    url=urljoin(BASE,href)
    parsed=urlsplit(url)
    return url if parsed.scheme=="https" and parsed.netloc=="standardebooks.org" else ""

def search(client: PoliteClient,query: str,limit: int=10):
    response=client.get(BASE+"ebooks",params={"query":query,"per-page":12 if limit<=12 else 48,"view":"grid"})
    records={}
    for href,parts,tooltip in _links(response):
        url=_public_url(href)
        path=urlsplit(url).path.rstrip("/")
        if not BOOK_PATH.fullmatch(path) or path.endswith(("/text","/downloads","/feeds")):
            continue
        segments=path.split("/")
        title=" ".join(" ".join(parts).split()) or tooltip or segments[3].replace("-"," ").title()
        # Artwork/combined anchor labels can be verbose. The public item path gives
        # a stable fallback; file URLs themselves are never guessed.
        if len(title)>200 or "cover" in title.lower():
            title=segments[3].replace("-"," ").title()
        authors=[a.replace("-"," ").title() for a in segments[2].split("_")]
        if path not in records:
            records[path]=BookRecord("standard_ebooks",path,title,authors,language="en",
                license_info="Standard Ebooks — public catalogue",
                metadata={"source_url":url,"format_lookup_pending":True})
        if len(records)>=limit:
            break
    if not records:
        html=response.content.decode("utf-8",errors="replace").casefold()
        if not any(x in html for x in ("no ebooks", "no results", "no matching", "nothing found", "no books")):
            raise SourceError("Public catalogue returned no recognisable book links. The page may have changed or returned a challenge; open https://standardebooks.org/ebooks to check.")
    if limit>48:
        getattr(client,"warn",lambda _:None)("Public catalogue search is limited to one page (up to 48 books). Narrow the query for more relevant matches.")
    return list(records.values())

def resolve(client,book):
    url=_public_url(book.metadata.get("source_url"))
    if not url or not BOOK_PATH.fullmatch(urlsplit(url).path.rstrip("/")):
        raise SourceError("Invalid Standard Ebooks item page; search for this book again.")
    formats={}
    for href,parts,tooltip in _links(client.get(url)):
        link=_public_url(href)
        path=urlsplit(link).path.lower()
        if "/downloads/" not in path or not path.startswith(urlsplit(url).path.rstrip("/")+"/downloads/"):
            continue
        if path.endswith(".kepub.epub") or path.endswith(".kepub"):
            formats.setdefault("kepub",link)
        elif path.endswith(".epub"):
            formats.setdefault("epub",link)
        elif path.endswith(".azw3"):
            formats.setdefault("azw3",link)
    if not formats:
        book.metadata.update(format_lookup_pending=False,availability="browser",availability_reason="No public file links were offered by Standard Ebooks. Open the source record.")
        return book
    book.formats=formats
    book.metadata["format_lookup_pending"]=False
    return book


class Refresh(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.targets=[]
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=="meta" and attrs.get("http-equiv","").lower()=="refresh":
            match=re.match(r"^\s*\d+(?:\.\d+)?\s*;\s*url\s*=\s*(.+?)\s*$",attrs.get("content",""),re.I)
            if match:
                self.targets.append(match.group(1).strip("\"'"))


def public_download_target(current,html):
    """Follow the public download page's published browser refresh, once only.

    Do not guess the query parameter or use member-only endpoints. Only the
    very same ebook file path on the same HTTPS host may be requested.
    """
    original=urlsplit(current)
    if original.scheme!="https" or original.netloc!="standardebooks.org" or "/downloads/" not in original.path:
        raise SourceError("Standard Ebooks redirected outside the public download path; open the source page instead.")
    parser=Refresh()
    decoded=html.decode("utf-8",errors="replace")
    if "your download has started" not in decoded.casefold():
        raise SourceError("Standard Ebooks returned an unexpected web page, not its public download interstitial. Open the source page.")
    parser.feed(decoded)
    for target in parser.targets:
        url=urljoin(current,target)
        parsed=urlsplit(url)
        if parsed.scheme=="https" and parsed.netloc==original.netloc and parsed.path==original.path and parsed.query and parsed.query!=original.query and not parsed.fragment:
            return url
    raise SourceError("Standard Ebooks did not publish a usable file refresh. Open the source page; no protected feed or guessed URL was used.")
