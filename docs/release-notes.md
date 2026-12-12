# Public-export preparation

This is a curated public export of the dissertation project. The original local
working folder and its four Git commits were retained separately. This repository
starts a new, normally dated history with the author's approval; it does not
rewrite or replace the earlier private repository.

## Added for the public repository

- README with the exact research questions, implementation scope, selected
  findings, limitations, and a runnable entry point.
- Pinned direct/runtime dependency lists, a synthetic dataset, and an offline
  pipeline that exercises the production parser and collectors.
- Regression tests and a CI workflow template for the supported sample; obsolete tests that imported
  removed heuristic identity functions were replaced with exact-PID tests.
- The submitted dissertation PDF and four images extracted directly from it,
  with page references and SHA-256 provenance.
- Reproduction instructions, code-scope notes, a publication audit, and explicit
  documentation of outcome-table and population discrepancies.

## Small implementation fixes

- Database backups use SQLite's backup API, including committed WAL pages, and
  microsecond filenames to reduce collisions. Backup connections are closed
  explicitly to avoid Windows file-handle leaks.
- Read-only connections use properly escaped file URIs, including paths with
  spaces and `#` characters.
- Proposal ingestion rejects wholly unmatched input globs before changing a
  database, refuses a non-append rebuild after discussion ingestion, and uses
  an upsert that preserves proposal foreign-key references.
- Failed proposal-ingestion transactions are rolled back before recording the
  run failure.
- The rich-club plot title reflects the chosen top-N value.

Network metric definitions, identity matching rules, status labels, and the
submitted dissertation were not revised. The baseline graph and inequality
metrics were checked against the archived database after these changes.

## Excluded from publication

The full databases and backups, raw scrapes, virtual environments, IDE state,
upstream EIP/ERC repository clones, temporary scripts, planning notes, and all
historical/generated output folders are excluded. Only the four selected PDF
figures are published as chart files. No credentials or research pseudonymisation
key are included. The public sample uses an explicitly non-secret fixed value
for invented actors only.

The source remains research software. The tests validate selected ingestion,
storage, and classification behaviours; they do not establish that every
historical analysis or statistical interpretation is correct.

The workflow is stored at `docs/ci-workflow.yml`. GitHub rejected the initial
workflow upload because the active OAuth token lacked `workflow` scope, so
hosted CI is not enabled in this export. The local tests and offline demo were
validated in a fresh checkout with only the pinned runtime dependencies.
