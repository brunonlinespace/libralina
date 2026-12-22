"""Library of Congress JSON search and documented full-item resource resolution."""
from ..core import BookRecord, PoliteClient, require_list, openly_licensed, public_url, SourceError
from urllib.parse import urlsplit

HOSTS=("www.loc.gov","loc.gov","tile.loc.gov","hdl.loc.gov","lccn.loc.gov","memory.loc.gov")

def _loc_url(value,hosts=HOSTS):
    if isinstance(value,str) and value.startswith("http://") and urlsplit(value).hostname in hosts:
        value="https://"+value[len("http://"):]
    return public_url(value,hosts)

def search(client: PoliteClient,query:str,limit:int=10):
    data=client.get("https://www.loc.gov/books/",params={"q":query,"fo":"json","c":limit,"at":"results,pagination"}).json()
    records=[]
    for item in require_list(data,"results")[:limit]:
        ident=str(item.get("id") or item.get("url") or "")
        url=_loc_url(item.get("url") or ident)
        valid=bool(url and urlsplit(url).hostname in ("loc.gov","www.loc.gov") and urlsplit(url).path.startswith("/item/"))
        authors=item.get("contributor") or []
        records.append(BookRecord("loc",ident or item.get("title","Untitled"),item.get("title","Untitled"),
            authors if isinstance(authors,list) else [str(authors)],year=str(item.get("date",""))[:4],
            license_info="Library of Congress — rights and digital files checked on selected item",
            metadata={"source_url":url,"format_lookup_pending":valid,"record":item}))
    return records

def resolve(client,book):
    url=_loc_url(book.metadata.get("source_url"),("loc.gov","www.loc.gov"))
    if not url or not urlsplit(url).path.startswith("/item/"):
        raise SourceError("No Library of Congress item API URL supplied. Open the catalogue record.")
    data=client.get(url,params={"fo":"json"}).json()
    if not isinstance(data,dict) or not isinstance(data.get("item"),dict):
        raise SourceError("Library of Congress did not return an item response.")
    resources=[] if data.get("resources") is None else require_list(data,"resources")
    item=data["item"]
    rights="; ".join(str(item.get(k) or data.get(k) or "") for k in ("rights_advisory","rights_information","rights","access_advisory")).strip("; ")
    restricted=any(x is True or str(x).casefold() in ("true","1","yes") for x in (data.get("access_restricted"),item.get("access_restricted"),item.get("restriction")))
    lower=rights.casefold()
    allowed=not restricted and (openly_licensed(rights) or "no known restrictions" in lower) and not any(x in lower for x in ("all rights reserved","permission required","access restricted","in copyright"))
    formats={}
    if allowed:
        for resource in resources:
            if not isinstance(resource,dict) or resource.get("download_restricted") or resource.get("rights_restricted"):continue
            for ext,key in (("pdf","pdf"),("txt","djvu_text_file")):
                link=_loc_url(resource.get(key))
                if link: formats.setdefault(ext,link)
            # The documented files array is grouped by page/view. Do not
            # mistake one PDF page from a multi-view resource for a book.
            groups=resource.get("files")
            if isinstance(groups,list) and len(groups)==1 and isinstance(groups[0],list):
                for file in groups[0]:
                    if not isinstance(file,dict) or file.get("rights_restricted") or file.get("canDownload") is False:continue
                    mime=str(file.get("mimetype","")).lower()
                    if mime=="application/pdf":
                        link=_loc_url(file.get("url") or file.get("download"))
                        if link:formats.setdefault("pdf",link)
    book.formats=formats
    book.license_info=rights or "Library of Congress — rights unconfirmed"
    book.metadata["format_lookup_pending"]=False
    if not formats:
        book.metadata.update(availability="restricted" if restricted else "metadata",
            availability_reason="Library of Congress has no confirmed unrestricted PDF or text resource for this item.")
    return book
