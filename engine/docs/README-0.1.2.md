# Libralina 0.1.2
Repository Consolidation & Catalogue Resilience — 2 January 2027

Eight active repositories: Project Gutenberg, Internet Archive, Wikisource,
Gallica, OpenStax, Open Library, DOAB and Open Textbook Library.

Standard Ebooks, Library of Congress and OAPEN are no longer active adapters.
Existing library files, catalogue rows, source labels and provenance remain.
DOAB's independently declared OAPEN-hosted files are still eligible. An old
OAPEN catalogue cache is left alone; it can optionally be removed by the user
when Felina Fetcher is closed (oapen-v1.sqlite in the Libralina catalogues cache).
No claim is made that retired providers are unavailable everywhere.
The locked root README has only its version updated, so its historic source
list and count are not authoritative for 0.1.2.

Gutenberg and DOAB retain seven-day cache reuse and v1 index compatibility.
Streamed raw limits are 384 and 512 MiB respectively; combined staged ceilings
1 and 1.5 GiB respectively, excluding the prior published index. These allow
headroom above the measured previous raw/index sizes, with 32 MiB free-space
reserve. Records limited to 500,000; staged inserts committed in batches.
New snapshots are validated for schema, source, unique count and SQLite
quick_check before atomic publication. A greater-than-50% count drop from
a previous snapshot of at least 100 titles is treated as suspect, not as a
proof of feed completeness. Without trustworthy transport length, a CSV
truncated at a complete row may be indistinguishable from a legitimate feed.
Stale fallback retains the old timestamp; brief 15-second retry cooldown.
Lock files are persistent coordination markers, not stale lock ownership.
Cold callers wait at most 30 seconds within their own budget; warm valid
snapshots need no download. Unowned/orphan temporary files are not swept.
No new dependencies, API change, UI layout or shortcut changes.
