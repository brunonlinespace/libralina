# Libralina 0.0.9 — Open Academic Literature Expansion

The existing nine repository adapters are unchanged. Two new adapters bring the total to eleven:
DOAB (`doab`) and Open Textbook Library (`open_textbook_library`). No new dependencies,
engine API changes, host changes or other engine releases are involved.

## DOAB
- Official full metadata CSV: https://memo.doabooks.org/file/oapen/DOAB.csv
- Provider documentation: https://doabooks.org/en/librarians/doab-metadata
- The shared local SQLite catalogue indexes book records, title, author and subjects.
  Chapter rows are excluded. ISBN, DOI, publisher, item licence and source link are retained.
- The CSV export is large. First search downloads and indexes it; subsequent searches reuse
  the independent cache. Refresh on first search after seven days. Failed refresh retains
  the previous valid snapshot. Existing 384 MiB / 500,000 records / 240-second bounds apply.
- Only explicit published download URL fields with positive open-access licence evidence
  are eligible. Multiple licence declarations must all be open. Unmarked or unconfirmed
  rights retain metadata but not file acquisition. Catalogue metadata's CC0 status is
  not a licence to the book content.

## Open Textbook Library
- Official API: https://open.umn.edu/opentextbooks/api-docs/index.html
- Live title/author/subject searches use the documented textbooks JSON list endpoint and
  its `q` / `page` parameters with bounded pagination (eight pages, shared time/request
  budgets). Partial network failures preserve earlier results and report the issue.
- Licence names and item metadata are retained. Only explicit free PDF or ebook format
  records may supply a candidate; paid, unpriced, hardcopy and browser-only formats are
  not promoted to native files. No local full-catalogue cache is introduced for OTL because
  the supported live search API is already bounded.

## Acquisition and use
Both adapters share the existing PDF/EPUB native validation, destination handling,
SHA-256 records, and optional title/author duplicate skipping. DOI and ISBN are recorded
when published; this release does not change duplicate semantics or promise automatic
cross-source edition merging.

Typed native URLs are offered but unverified until downloaded. Untyped declared files
are checked on selection (maximum three). A publisher landing page is not a book;
no guessed bitstream, HTML viewer scraping, conversion, access bypass or paid download
is attempted. A provider may refuse a legitimate candidate or publish an out-of-date link.

Use **Search → Repositories…** to enable the two additions. Upgraded installations
retain their previous explicit repository selections; fresh configurations include all
eleven. Existing shortcuts, workspace and operational settings remain unchanged.

From the Felina source root, after installing the engine and restarting:

```sh
python main.py --libralina-fetch --diagnose "algebra" --sources doab open_textbook_library --limit 5
```

Use `--download` (without `--diagnose`) to acquire eligible native files. Only the two
new providers were live-qualified for this release; the full eleven-provider regression
audit is a separate future stage. The public root README is preserved except its version
line under the user's standing instruction; this internal supplement documents the additions.
