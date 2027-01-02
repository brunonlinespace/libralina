# Libralina 0.1.1 — Provider Reliability & Diagnostics

Engine-only P1 corrective based on exact issued 0.1.0. All eleven
repositories, API 3, metadata schema 2, required dependencies, settings,
shortcuts, layout and user-selected formats remain unchanged.

Standard Ebooks explicitly identifies provider human verification, stopping
before following a known verification redirect. A browser action remains
user-controlled. Ordinary public same-file downloads retain bounded
refresh/format validation. No access-control workaround.

Gallica uses positive monograph metadata for existing supported native PDF
and OCR routes. Non-book illustrations, explicit parts and ambiguous
records remain catalogue-only. PDF and OCR are separate paths, and OCR
is not guaranteed exact text. Missing monograph evidence or unsupported
ARK types are withheld rather than guessed.

Existing search and acquisition diagnostics now distinguish actual HTTP
status, final responding endpoint, selected source/record, format and
resolution versus acquisition. Declared publisher failures do not imply
catalogue failure; a denial or stale link does not register a successful
book. Existing result details show the latest provider failure and existing
Errors/Activity and CLI report it. No permanent restriction is inferred from
a transient response. No new panels or database schema.

Internet Archive normal-mode discovery shares at most four eager metadata
lookups between known-open and summary-unknown candidates; unknown rights
require positive actual-item evidence and supported primary/pending format.
Explicit negative/restricted rights never qualify. The previous P0 identity,
library safety and bounded candidate gates remain unchanged.

Provider blocks and server errors are external availability conditions;
this release does not claim they have been eliminated. Catalogue-cache
resilience and repository expansion are out of scope.
