from __future__ import annotations

from urllib.parse import quote

from ..core import BookRecord, PoliteClient, require_list, require_mapping, SourceError


def search(client: PoliteClient, query: str, limit: int = 10) -> list[BookRecord]:
    data = (
        client.get(
            "https://en.wikisource.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srnamespace": 0,
                "srlimit": limit,
                "format": "json",
                "formatversion": 2,
            },
        )
        .json()

    )
    if isinstance(data,dict) and data.get("error"):
        raise SourceError(f"Wikisource API error: {data['error']}")
    hits=require_list(require_mapping(data,"query"),"search")
    records: list[BookRecord] = []
    for hit in hits:
        title = hit.get("title", "")
        page_url = "https://en.wikisource.org/wiki/" + quote(title.replace(" ", "_"), safe="")
        records.append(
            BookRecord(
                source="wikisource",
                external_id=str(hit.get("pageid", title)),
                title=title,
                language="en",
                license_info="CC BY-SA / Public Domain (Wikisource)",
                formats={"html": page_url},
                metadata={**hit,"source_url":page_url,"html_scope":"Wikisource page; not necessarily a complete multi-page book"},
            )
        )
    return records