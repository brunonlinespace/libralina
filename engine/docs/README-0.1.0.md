# Libralina 0.1.0 — Acquisition Integrity Corrective

Based on exact 0.0.9. API 3, all eleven repositories, host requirements,
settings, shortcuts, existing workspace, dependencies and native formats retained.

Internet Archive / Open Library now distinguish text publications from audio
companions and legacy union-catalogue records, prefer primary scan evidence,
and preserve bounded, eligible same-format alternatives. Open Textbook Library
retains explicitly declared eligible same-format alternatives and checks EPUB
publication metadata before saving. A material title/creator mismatch,
ancillary file or insufficient identity evidence is not a successful download.

Embedded EPUB matching is separate from source-attested primary publication.
PDF and OCR identity is assessed from provider/edition/file-role provenance,
not an embedded PDF parser or a guarantee of complete textual content.
Ambiguous PDF/TXT candidates are withheld rather than fetched on speculation.
Other repositories retain the previous acquisition path.

The library records identity and provenance separately from refreshed search
metadata. Older files remain in place; targeted legacy associations are
labelled unverified and may be reacquired by an explicit download. A local
legacy EPUB can be assessed on that action, and a known suspect association
does not suppress a new correct acquisition. Old files are never overwritten
or deleted, and rejected/suspect assessed associations do not auto-export.
Saved evidence is bound to the actual file path and digest.
 
Diagnostics remain in the current result/library details, Activity and Errors
and equivalent CLI output. No additional dialog or configuration. Provider
availability failures (including Standard Ebooks verification, LOC, Gallica
PDF and OAPEN) remain separate from identity; no bypass is attempted.
