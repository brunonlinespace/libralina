# Librina 0.0.5

Digital-book search and acquisition engine for **Felina Fetcher 0.2.6**, Engine API 3. Publisher: brunonlinespace. GPL-3.0-or-later. Original Librina artwork is unchanged.

This candidate reconstructs repository discovery and file acquisition after the 0.0.4 field failures. It changes Librina only. Public-provider availability still depends on the user's network and the provider. No membership is required or bypassed by the public Standard Ebooks path.

## Installation

Close every Felina Fetcher instance. Back up and remove the old librina engine folder from the appropriate application or user engines directory (Engines → Open User Engines Folder or Open Application Engines Folder). Use Engines → Install Engine… with this ZIP, or extract its single librina folder into the same engine directory. Restart Felina; no host update is needed. The existing library folder and catalogue.sqlite are retained.

## Searching and downloading

Choose repositories, enter a title, author or subject and Search. Results appear as individual sources finish, with up to four running concurrently.

- By default, known metadata-only, restricted and lending records are excluded. Offered file links are **not** proof of a successful transfer. Check on download means a selected edition still needs public-format/rights verification.
- Enable **Include catalogue-only / lending records** before searching to include those records. Save metadata only also includes catalogue records and saves bibliographic JSON, not an ebook.
- Use Download Selected to acquire public formats. Select Auto or a specific format; a specific format is never silently substituted. Restricted files are never downloaded.
- Search → Open Source Record opens the selected provider's published record in the system browser. This helps when the provider requires a browser, borrowing or membership. It is not an access-control workaround.
- Activity and Errors distinguish the searching/indexing phase, offered/downloaded files, failures and provider rate limits. A genuinely empty search is not an error. File transfers use temporary paths and only publish after validation; EPUB checks include the ZIP container, MIME entry and publication rootfile. PDF checks the file signature, not physical readability of every page.
- Wikisource downloads HTML pages, not automatically assembled multi-page books. Calibre export remains optional and uses the installed calibredb command.

## Repository design

| Provider | Acquisition |
|---|---|
| Project Gutenberg | Official weekly pg_catalog.csv, locally indexed. No Gutendex. Selected ebook's published RDF verifies US-public-domain status and explicit supported file URLs. Follow the Gutenberg licence and local copyright rules. |
| OAPEN | Official full-text books MARCXML export from memo.oapen.org; title, author, subject and published 856 full-text links indexed. Untyped published links are checked on selection. No historical REST search or guessed bitstream. |
| Standard Ebooks | Public catalogue search, selected item file links, then follow the public download interstitial's explicitly published same-file HTML refresh once. Reject cross-origin redirects in the HTML instruction, challenges and invalid content. No member-only OPDS access or guessed download query. |
| Internet Archive | Bibliographic title/creator/subject query rather than arbitrary description text; skip known restricted and rights-unconfirmed results by default. Up to two eager item checks; others resolved on selection. Public file metadata and rights checked; private and lending items excluded. |
| Open Library | Search availability and edition Archive IDs; public scan links actually resolved through Archive item metadata. Borrowing is not a download. Work-level public status alone is not used as rights proof for arbitrary editions. |
| Library of Congress | Public JSON catalogue and selected item resources; explicit unrestricted PDF/text URLs only when rights are confirmed. A provider/network 403 remains an access denial rather than a false success. |
| Gallica | Documented SRU gateway, rights/ARK validation and published PDF service. The separately documented full-document OCR TXT endpoint is also offered for rights-confirmed records (deprecated by BnF, may not return text for every title). PDF access may still be denied; select TXT explicitly if wanted. |
| OpenStax | Published live book index exposes actual publisher PDF URLs. Direct PDFs only; reader shells are not ebooks. |
| Wikisource | MediaWiki search and HTML page retrieval, retaining existing functionality. |

## Catalogue cache and timeouts

The first Gutenberg and OAPEN search automatically downloads and builds an independent local SQLite search index. This can take minutes; Activity shows transfer and indexing progress. Later searches reuse the cached indexes, including offline searches. Refresh on first search after seven days for Gutenberg or one day for OAPEN. Failed refreshes retain and explicitly report the prior searchable snapshot. The indexes are in XDG_CACHE_HOME/brunonlinespace/felina-fetcher/librina/catalogues (default ~/.cache/...); Windows uses LOCALAPPDATA. They are separate from the existing download library. Deleting the cache while Felina is closed forces a fresh download.

Ordinary metadata search budget: 75 seconds; 10s connect and 25s metadata read inactivity. Cold official catalogues allow a 240s cooperative budget, 384 MiB transfer safety cap, and up to 500,000 parsed records; large file transfers use a 45s inactivity timeout, not a fixed total duration. Selected item lookup uses 60s. Per-provider pacing and HTTP 429 cooldown are shared within a process, not across multiple instances or networks. No automatic retries of 403. Stop signals active operations and prevents new queued work; operating-system DNS and in-flight calls can outlast a cooperative deadline.

## Diagnostics and current validation status

Use the graphical Activity and Errors tabs first. An optional independent source-tree CLI diagnosis is available:
```sh
python main.py --librina-fetch --diagnose "pride and prejudice" --limit 3
```
Add --include-unavailable for bibliographic results or --sources gutenberg for one source. Diagnostic mode writes no book files or library records; it may populate the independent repository cache.

Controlled tests cover data parsing, cache reuse and rollback, public and restricted book handling, Standard Ebooks refresh and actual local EPUB validation, transport timeouts, cancellation and host integration. Public provider documentation and a returned OpenStax book-index representation were inspected. The release environment cannot directly request public provider APIs or download actual public books; this is a corrective **candidate**, not a claim that all nine live sources work on every network. See the validation report for the precise evidence and limitations.
