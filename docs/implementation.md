# Implementation and scope

This repository contains the dissertation's research scripts plus a small public
demo and release checks. The code is a command-line research pipeline, with a
shared SQLite schema and utilities; it is not packaged as a hosted service.

## Implemented work and library boundaries

| Area | Project implementation | Dependencies / boundary |
| --- | --- | --- |
| Proposal ingestion | Frontmatter field selection, status mapping, author normalisation, dependency parsing, queue population | python-frontmatter, PyYAML |
| Collection | Discourse missing-post reconstruction; GitHub pagination; retries, delays, queue updates, response provenance | Requests; external Discourse/GitHub endpoints |
| Storage | SQLite schema, migration, joins, constraints, run ledger, quality reports | Python sqlite3 |
| Actor labels | Normalisation and deterministic HMAC-based pseudonyms; exact-PID author/account linkage | Python hmac/hashlib/base64/unicodedata |
| Networks | SQL extraction, graph construction, event aggregation, metric selection, research comparisons | NetworkX implements centrality and community algorithms |
| Research analysis | Gini, entropy, concentration, proposal cohorts, domain overlap, yearly metrics, discussion-duration and burstiness rules | pandas, NumPy, SciPy-backed NetworkX routines; standard-library statistics |
| Figures | Research-specific Matplotlib figure construction; selected static extracts from the final PDF | Matplotlib; optional PyMuPDF for extraction only |
| Public demo and checks | Synthetic fixtures, offline transport, orchestration, regression tests, publication audit | unittest and other standard-library modules |

The runtime does not use scikit-learn, seaborn, a graph database, a cloud database,
or an ML inference service. Those packages appeared in the original environment
dump but are not runtime requirements here. The schema has a `sentiment_scores`
extension table; sentiment or stance inference is not implemented in the research
pipeline.

## Data flow and invariants

`build_database.py` parses local EIP/ERC Markdown into `proposals`,
`proposal_authors`, `proposal_dependencies`, and `discussion_targets`.
Proposals link to `threads`, which contain `posts` and associated `users`.
`interactions` reference source and target accounts, a source post, and an
optional target post. Every interaction has a platform, type, timestamp, weight,
and extraction method.

Accounts are unique by `(platform, user_platform_id)`. Posts are unique by
`(platform, post_id)` and `(thread_pk, post_number)`. Recollecting a thread deletes
its prior post/interaction rows before rebuilding it; this supports refreshes
without accumulating duplicate discussion events. The refresh spans commits and
is not an atomic thread-level transaction, so an interrupted collection can
require a retry or restore from backup.

`scrape_runs` records job configuration, version, timestamps, counts, and status.
`raw_payloads` records response URLs, hashes, timestamps, and file locations.
Raw payloads support traceability, but there is no general historical replay
command; the public demo uses a dedicated synthetic transport.

The main baseline selects interaction endpoints as graph nodes and aggregates
event weights by directed account pair. It does not add isolated posters or
merge identities across platforms. `build_graph.py` is an earlier inspection
utility that groups by PID labels; use `build_analysis_views.py` for the
dissertation baseline.

## Collection coverage

The Discourse collector reconstructs missing posts in batches of 20 and extracts
reply pointers, quote post numbers, and mentions. GitHub uses the REST issue
endpoint and issue-comments endpoint, including for PR URLs. It does not fetch
inline PR review comments or GitHub Discussions. GitHub replies only become
structured reply edges when an `in_reply_to_id` is available; standard issue
comments normally provide mentions instead. GitHub quote edges are not extracted.

Mention extraction is regex-assisted and generally resolves targets among
accounts present in the same thread. Source coverage depends on valid
`discussions-to` metadata and successful requests. Neither collector performs a
complete crawl of all Ethereum governance conversations.

## Pseudonymisation scope

Account labels are converted to `usr_...` PIDs using HMAC-SHA256; the key is supplied
through `PSEUDONYM_KEY`. The active collectors leave the explicit username columns
empty. Author strings are normalised and pseudonymised separately; exact equality
can link an author PID to an account PID. This is conservative string matching,
not verified person resolution, and the same label can occur on two platforms.

Pseudonymised label columns do **not** make the entire collection anonymous.
Raw API files, post text, URLs, platform IDs, and provenance can still identify
public participants. This public Git repository therefore contains synthetic
sample data rather than raw responses or the full database. The separate Zenodo
archive has its own dataset terms. Legacy sanitisation utilities are not evidence
that every free-text field has been anonymised.

## Script map

| Stage | Entry points |
| --- | --- |
| Setup | `migrate_schema.py`, `build_database.py`, `build_discussion_targets.py` |
| Collection | `scrape_one_thread.py`, `mass_scrape_magicians.py`, `mass_scrape_github.py`, `freeze_magicians_snapshot.py` |
| Quality / linkage | `validate_data_quality.py`, `build_identity_links.py` |
| Baseline / RQ1 | `build_analysis_views.py`, `analyze_bikeshedding_effect.py` |
| RQ2 | `analyze_nakamoto_cohort_influence.py`, `analyze_rq2_network_structure.py` |
| RQ3 | `analyze_rq3_temporal.py`, `analyze_rq3_governance_dynamics.py` |
| Sensitivity | `reviewer_check_pagerank_damping.py`, `reviewer_check_unmapped_authorship.py`, `reviewer_check_elite_assortativity_null.py` |
| Shared code | `project_utils.py`, `schema.py`, `pseudonym_utils.py`, `identity_resolution_utils.py` |

Run `python src/<script>.py --help` for arguments on the supported command-line
scripts. The sensitivity scripts expect baseline/classification CSVs; use
`--accepted-top-metrics` or `--accepted-classification` to point them at fresh
outputs. Their statistical checks do not resolve the historical outcome-table
lineage discrepancy.

## Retained historical utilities

These original scripts are retained as research source, but are not part of the
offline demo or guaranteed to run against an arbitrary fresh output layout:

- `build_ch4_final_artifacts.py` assembles dissertation tables/figures from
  existing analysis outputs. Its root paths can be supplied as arguments.
- `build_rq1_bikeshedding_deciles.py`, `build_rq1_final_extra_figures.py`,
  `build_rq2_confidence_linkage_artifacts.py`, and
  `build_rq3_bureaucratisation_main_v2.py` assume the original relative
  `analysis_outputs*` directory structure. The confidence-linkage script
  specifically reads a pre-shift export. Those frozen exports are not bundled.
- `analyze_candidate_replacements.py` contains exploratory concentration,
  community-breadth, and early-participation analyses, including work related to
  the dissertation's community-breadth result. It expects prior actor and
  resolution CSVs in the historical layout.
- `post_check_audit.py` compares current and historical exports and likewise
  requires pre-existing outputs.
- `backfill_username_pid.py`, `sanitize_to_pid_only.py`, and `phase2_setup.py`
  are migration/reset tools for earlier database states. They mutate data and
  are not needed to analyse the archive or run the sample.
- Name-scoring helpers in `identity_resolution_utils.py` remain from an earlier
  matching approach. The active identity builder uses exact PID equality and
  ignores deprecated heuristic/review-CSV flags.

No historical output folder is published. This preserves the source's research
context without presenting every experimental result as a final finding.
