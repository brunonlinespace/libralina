"""OpenStax's published book index with real PDF URL fields."""
from html import unescape
from urllib.parse import urlsplit
from ..core import BookRecord, PoliteClient, public_url, require_list, SourceError
from ..catalogs import search_text

CATALOG="https://openstax.org/apps/cms/api/books/"
HOSTS=("assets.openstax.org","openstax.org","www.openstax.org")

def search(client: PoliteClient,query:str,limit:int=10):
    # The current legacy alias redirects to the Wagtail BookIndex object.
    # It contains a books array, including pdf_url/high_resolution_pdf_url.
    data=client.get(CATALOG,params={"format":"json"}).json()
    items=require_list(data,"books") if isinstance(data,dict) else require_list(data)
    tokens=search_text(query).split()
    phrase=" ".join(tokens)
    matches=[]
    for item in items:
        if not isinstance(item,dict) or not item.get("title") or item.get("book_state")!="live":continue
        title=unescape(str(item["title"]))
        topic=" ".join(str(item.get(key) or "") for key in ("subjects","subject_categories","k12subject"))
        title_key=search_text(title)
        words=search_text(title+" "+topic)
        if not tokens or not all(token in words for token in tokens):continue
        formats={}
        for field in ("pdf_url","high_resolution_pdf_url"):
            url=public_url(item.get(field),HOSTS)
            if url and urlsplit(url).path.lower().endswith(".pdf"):
                formats["pdf"]=url
                break
        slug=str(item.get("slug") or "")
        source_url="https://openstax.org/"+slug.lstrip("/") if slug.startswith("books/") else public_url(item.get("webview_rex_link"),HOSTS)
        book=BookRecord("openstax",str(item.get("id") or slug or title),title,["OpenStax"],
            license_info="OpenStax free textbook — consult the title's Creative Commons licence and attribution in the publication",
            formats=formats,metadata={"source_url":source_url,"item":item,
                "availability_reason":"OpenStax book index did not publish a PDF URL."})
        matches.append((0 if title_key==phrase else 1 if phrase in title_key else 2,len(title_key),title_key,book))
    matches.sort(key=lambda row:row[:3])
    return [row[-1] for row in matches[:limit]]

def resolve(client,book):
    # Retain API compatibility for already-saved pending records. New records
    # use the published index rather than making N extra detail requests.
    for match in search(client,book.title,100):
        if match.external_id==book.external_id:
            return match
    raise SourceError("OpenStax no longer publishes this title in its public book index; search again.")
