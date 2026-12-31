<p align="center">
  <a href="https://github.com/brunonlinespace/libralina">
    <img src="engine/assets/branding/libralina.png" alt="Libralina" width="256">
  </a>
</p>

# Libralina

**Friendly. Fast. Focused.**

Libralina is a focused digital-book discovery and acquisition engine for Felina Fetcher. It searches public repositories, presents bibliographic records and previews, acquires accessible native files and maintains a local SQLite library.

Current release: **0.0.8**

Repository: <https://github.com/brunonlinespace/libralina>

## What Libralina is

Libralina helps readers discover digital books across multiple repositories without repeatedly visiting separate websites. Search by title, author or subject, select sources, inspect records, acquire eligible public files or save bibliographic metadata.

A catalogue result does not guarantee that a particular edition can be downloaded. Libralina distinguishes public acquisition from lending, membership, restricted access and catalogue-only records. It never bypasses borrowing, authentication, membership or DRM.

## Highlights

- Nine repository adapters: Gutenberg, Standard Ebooks, Internet Archive, Open Library, Library of Congress, OAPEN, Gallica, OpenStax and Wikisource.
- Concurrent independent searches, up to four sources at once.
- Local official Gutenberg and OAPEN catalogue indexes with refresh diagnostics.
- Auto, EPUB, PDF, AZW3, TXT, HTML or KEPUB native format selection.
- Optional duplicate skipping, metadata-only acquisition and inclusion of catalogue-only/lending results.
- Results and local Library tabs with read-only metadata previews.
- Selected file acquisition, native validation, SHA-256 and local SQLite records.
- Open Source Record in the system browser; optional local Calibre export.
- Separate Errors and Activity tabs, shared layouts and searchable shortcuts.

## Interface

**File · View · Search · Engines · Help**

SOURCE holds search terms, CONFIGURATION controls repositories and acquisition options, REVIEW presents results and saved library entries, and PROGRESS controls search, transfer and stop.

### File

Choose Library Folder…, Open Library Folder, Refresh Library, Export Library → Export to Calibre… and Exit.

### View

Engine Selector, Configuration, Review, Status Bar, Default Review, Layout and Filter Results.

### Search

Search, Download Selected, Open Source Record, Stop and Repositories….

### Help

Help begins with the shared searchable Keyboard Shortcuts dialog, followed by a Felina Fetcher group (documentation, GitHub repository, issue tracker and About) and a separate active engine group with the same four entries. Any engine-specific Help commands appear below a separator.

## Searching and downloading

Choose repositories and type title, author or subject in SOURCE. Search (F5). Results appear as individual providers finish. Filter visible rows, select records and inspect their bibliographic preview.

- Known metadata-only, restricted and lending records are excluded by default. Offered files are not proof of successful acquisition; a selected edition may need further public-format/rights verification.
- Enable **Include catalogue-only / lending records** before searching to include such entries. **Save metadata only** also includes catalogue records and saves bibliographic JSON rather than an ebook.
- Use **Download Selected** to acquire public formats. A specific format is never silently substituted. Restricted files are never downloaded.
- **Open Source Record** opens the provider's original published record to inspect access information; it is not an access-control workaround.
- Stop signals active searches and prevents new queued work; completed results are retained.

## Configuration

| Setting | Purpose |
| --- | --- |
| Repositories | Choose which of the nine sources to query. |
| Results per repository | Limit from 1 to 100. |
| Format | Auto or a specific native EPUB, PDF, AZW3, TXT, HTML or KEPUB. |
| Skip duplicate titles / authors | Avoid duplicate title/author acquisitions. |
| Save metadata only | Save bibliographic JSON rather than ebooks. |
| Include catalogue-only / lending records | Include records not confirmed to have accessible public files. |
| Library folder | Default `~/Downloads/Libralina/`. |

## Review and previews

| Tab | Contents |
| --- | --- |
| Results | Title, author, repository, year, availability/formats; selected-record metadata preview. |
| Library | Title, author, repository, status, file; saved-record metadata preview. |
| Errors | Provider and file acquisition failures. |
| Activity | Search, indexing, file acquisition and status messages. |

The review filter covers Results or Library. Library records are local. Double-click a saved item to open its file when available.

## Saving and library management

Ebook files are stored under repository/author subfolders in the chosen library. The local SQLite catalogue records saved items and metadata; bibliographic JSON can be saved independently. Transfers use temporary files, validate native file content and store SHA-256. EPUB validation includes ZIP, MIME and publication rootfile; PDF checks its signature, not readability of every page. Wikisource retrieves HTML pages, not automatically assembled multi-page books.

Optional Calibre export uses the locally installed `calibredb` command and an existing Calibre library.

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

The first Gutenberg and OAPEN search automatically downloads and builds an independent local SQLite search index. This can take minutes; Activity shows transfer and indexing progress. Later searches reuse the cached indexes, including offline searches. Refresh on first search after seven days for Gutenberg or one day for OAPEN. Failed refreshes retain and explicitly report the prior searchable snapshot. The indexes are in XDG_CACHE_HOME/brunonlinespace/felina-fetcher/libralina/catalogues (default ~/.cache/...); Windows uses LOCALAPPDATA. They are separate from the existing download library. Deleting the cache while Felina is closed forces a fresh download.

Ordinary metadata search budget: 75 seconds; 10s connect and 25s metadata read inactivity. Cold official catalogues allow a 240s cooperative budget, 384 MiB transfer safety cap, and up to 500,000 parsed records; large file transfers use a 45s inactivity timeout, not a fixed total duration. Selected item lookup uses 60s. Per-provider pacing and HTTP 429 cooldown are shared within a process, not across multiple instances or networks. No automatic retries of 403. Stop signals active operations and prevents new queued work; operating-system DNS and in-flight calls can outlast a cooperative deadline.

## Errors and Activity

Each repository outcome is reported separately. A genuinely empty result is not an error. HTTP denials, timeouts, rate limits and provider failures are not treated as successful downloads. Initial Gutenberg/OAPEN indexing can take minutes; Activity reports transfer, indexing and prior-cache reuse. No automatic retry of 403 is performed.

## Drag and drop

Libralina is a title/author/subject search engine, not a URL or local-file intake engine. Dedicated URL/file drag-and-drop is not provided. Type/paste search terms in SOURCE. Review tabs remain reorderable by dragging.

## Layouts

**View → Engine Selector** places the selector at the top, left or right sidebar, with independent Show Labels and Show Logos controls. At least one representation remains visible.

**View → Layout** provides four persistent Configuration placements:

- **Configuration — Top** (`Ctrl+1`)
- **Configuration — Right Sidebar** (`Ctrl+2`)
- **Configuration — Bottom** (`Ctrl+3`)
- **Configuration — Left Sidebar** (`Ctrl+4`)

Top and Bottom use compact control rows. The sidebars group controls vertically and can be resized. Configuration, Review and Status Bar can be shown or hidden independently. Review tabs can be reordered, and **View → Default Review** selects the default tab. Felina owns the common visual settings; operational settings remain independent.

## Useful keyboard shortcuts

| Command | Shortcut |
| --- | --- |
| Open Library Folder | `Ctrl+O` |
| Choose Library Folder… | `Ctrl+Shift+O` |
| Search | `F5` |
| Stop | `Shift+F5 / Esc` |
| Filter Results | `Ctrl+F` |
| Start from source field | `Enter / Return` |
| Engine Manager… | `Ctrl+Shift+E` |
| Previous Engine | `Ctrl+Left / Ctrl+Up` |
| Next Engine | `Ctrl+Right / Ctrl+Down` |
| Configuration | `Ctrl+Alt+C` |
| Review | `Ctrl+Alt+R` |
| Status Bar | `Ctrl+Alt+S` |
| Configuration — Top | `Ctrl+1` |
| Configuration — Right Sidebar | `Ctrl+2` |
| Configuration — Bottom | `Ctrl+3` |
| Configuration — Left Sidebar | `Ctrl+4` |
| Engine Documentation | `F1` |
| Felina Fetcher Documentation | `Shift+F1` |
| Keyboard Shortcuts | `Ctrl+Shift+/` |
| Exit | `Ctrl+Q` |

The searchable **Help → Keyboard Shortcuts** dialog is the authoritative reference for current commands. Ctrl+Arrow navigation is reserved in the main window, including editable text fields.

## Running from source and installation

Libralina is an independently released **API 3 engine for [Felina Fetcher](https://github.com/brunonlinespace/felina-fetcher)**, not a standalone application or individual Suite Pythoine component. This engine uses the unchanged API 3 contract with the reorganised repository layout supported by Felina Fetcher 0.3.0 and later.

Install Felina from its own source or native build, or as a single Extension through a compatible [Suite Pythoine](https://github.com/pythoine/suite/) catalogue. Engines are installed within Felina.

From the extracted Felina source root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r felina_fetcher/requirements.txt
python main.py
```

On Windows use `.venv\Scripts\python.exe` instead of the activated interpreter. For an additional engine dependency, install `python -m pip install -r /path/to/libralina/engine/requirements.txt` in the *same* Python environment. Frozen hosts must contain the Python runtime dependencies at build time.

Open the [Libralina GitHub repository](https://github.com/brunonlinespace/libralina) and select **Code → Download ZIP**. Felina Fetcher 0.3.0 or later accepts the repository ZIP directly; a separately published engine ZIP is optional. In Felina use **Engines → Engine Manager… → Install…** (`Ctrl+Shift+E` opens Engine Manager), then restart. Alternatively, while every Felina instance is closed, manually extract the engine payload under its canonical `libralina/` directory (not the GitHub repository wrapper) into one of these locations:

| Mode | Engine directory |
| --- | --- |
| Linux user | `$XDG_DATA_HOME/brunonlinespace/felina-fetcher/engines/` (default `~/.local/share/brunonlinespace/felina-fetcher/engines/`) |
| Windows user | `%LOCALAPPDATA%\brunonlinespace\felina-fetcher\engines\` |
| Source portable | `felina_fetcher/engines/` under the Felina source root |
| Frozen portable | `engines/` beside the executable or outer AppImage |

Engines opens both stores. User packages take precedence; update by uninstalling the old package in Engine Manager, exiting if scheduled, and installing the new ZIP (do not merge files). This release changes the package identity: close all instances and remove or back up the former `librina/` engine package outside both engine stores before installing `libralina/`. Otherwise Felina sees two independent engines. Existing books are not moved; select your previous library folder explicitly if you want to continue using it. Only install trusted code. Engine Manager (`Ctrl+Shift+E`) installs, uninstalls and reports engine identity and availability. Close other Felina instances before uninstalling; packages discovered at startup are removed on exit. Host version probe: `python3 -S main.py --version`. The actual engine version appears in the title bar and About dialog. No automatic dependency installation or preference migration.

Libralina requires Requests and Python's SQLite module; Calibre is optional. The headless diagnostic command from Felina's source root is:

```bash
python main.py --libralina-fetch --diagnose "pride and prejudice" --limit 3
```

Add `--include-unavailable` for bibliographic results or `--sources gutenberg` for one source. Diagnostic mode writes no book files or library records, though it may populate the independent repository cache.

## Validation

From the extracted `libralina/` package directory:

```bash
sha256sum --check engine/ENGINE_MANIFEST.sha256
```

Run from the repository root. The manifest in engine/ covers every repository file except itself. Felina validates API 3 metadata and integrity before loading. With the engine installed, from the host source root:

```bash
python main.py --felina-host-smoke-test
```

Controlled tests cover data parsing, cache reuse and rollback, public/restricted records, Standard Ebooks refresh, valid EPUB, transport limits, cancellation and host integration. Live provider availability on all nine sources remains unqualified; this release does not alter provider adapters.

The host smoke probe tests local startup and workspace construction, not public-provider availability. See release validation for native Qt, frozen-runtime and live-operation limitations. Repository adapters, search and acquisition algorithms remain unchanged from the preceding engine release. Only identity literals, including the HTTP User-Agent, have changed.

## Preferences and diagnostics

Libralina stores its operational preferences separately in the Felina Fetcher configuration directory. Default Linux path:

```text
~/.config/brunonlinespace/felina-fetcher/engines/libralina.conf
```

The XDG configuration location is respected; Windows uses `%APPDATA%\brunonlinespace\felina-fetcher\engines\libralina.conf`. About shows the actual configuration file.

Preferences include selected sources, limits, format, duplicate/metadata toggles and library folder. Local catalogue and downloaded files stay in the library; independent official catalogue indexes use the user cache directory.

Felina owns window geometry, selector options, visual layout, visibility and per-engine review order/default. Unhandled failures are logged by Felina where possible. No standalone preference migration is performed.

## Scope

Libralina searches public catalogues and acquires eligible files in native formats. It is not a lending service, access-control bypass, automatic conversion tool or guarantee of provider availability. Respect applicable content rights and provider terms. The 0.0.5 processing foundation is unchanged. This release is an identity-only rebrand of 0.0.6; no preference or cache migration is performed.

## License

Libralina is licensed under the **GNU General Public License v3.0 or later**. See [LICENSE](LICENSE) for the complete license text.

## Links

- Libralina: <https://github.com/brunonlinespace/libralina>
- Felina Fetcher: <https://github.com/brunonlinespace/felina-fetcher>
- Issues: <https://github.com/brunonlinespace/libralina/issues>
- Suite Pythoine: <https://github.com/pythoine/suite>
- Publisher: <https://github.com/brunonlinespace/>

Copyright © 2026 Bruno Machado.
