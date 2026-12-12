# Running and reproducing the project

Run commands from the repository root. Relative database and analysis paths in
`src/` resolve against that root. Python 3.11 and 3.12 are the supported targets
for this export; local validation used Python 3.12 on Windows.

## 1. Install dependencies

```bash
python -m venv .venv
```

Activate with `.\.venv\Scripts\Activate.ps1` in PowerShell or
`source .venv/bin/activate` on macOS/Linux, then:

```bash
python -m pip install -r requirements-lock.txt
```

`requirements.txt` lists direct runtime dependencies;
`requirements-lock.txt` pins the tested transitive environment. Tests use the
standard-library `unittest` framework. No database server is required.

## 2. Offline sample: no collection required

```bash
python scripts/run_demo.py
python -m unittest discover -s tests -v
```

The entry point performs these stages in order:

1. Apply the SQLite schema and parse the four synthetic proposal files.
2. Run the production Discourse/GitHub collector functions against canned HTTP
   responses, including missing-post reconstruction and deduplication.
3. Build exact-PID identity links and run strict data-quality checks.
4. Run baseline network/inequality/community analysis, proposal-cohort analysis,
   RQ2 domain/elite analysis, and both RQ3 scripts.

Results are written under `outputs/demo/`:

| Path | Contents |
| --- | --- |
| `sample.db` | Queryable SQLite sample: 4 proposals, 4 threads, 10 accounts, 30 posts |
| `demo_summary.json` | Counts, fixture hash, and HTTP fixture-request count |
| `raw_data/` | Local copies of the synthetic responses, with provenance hashes |
| `identity/` | Exact-PID linkage summary |
| `rq1/overall/` | Actor metrics, edge lists, inequality metrics, community sizes, charts |
| `cohorts/` | Cohort memberships and proposal outcome-classification example |
| `rq2/` | Assortativity, domain overlap, and authorship/discussion comparisons |
| `rq3/` | Yearly networks, inequality, churn, discussion-duration proxy, weekly activity |

To inspect only storage/ingestion, use
`python scripts/run_demo.py --ingest-only --output-dir outputs/ingestion-example`.
Every run requires a fresh output directory and refuses to replace an existing
sample database. It supplies a fixed public key only for synthetic accounts and
does not use an existing research secret.

Example SQL queries in any SQLite client:

```sql
SELECT platform, COUNT(*) AS posts FROM posts GROUP BY platform;
SELECT interaction_type, COUNT(*) AS events
FROM interactions GROUP BY interaction_type;
PRAGMA foreign_key_check;
```

Small samples can produce trivial centrality rankings or undefined correlations.
The sample demonstrates execution, not statistically meaningful findings.

## 3. Analyse the archived research snapshot

Download `eip_network.db` from the
[versioned Zenodo record](https://zenodo.org/records/19685126) into `data/eip_network.db`.
The record provides the dataset's CC BY 4.0 licence and citation. Check the
download against its published checksum before analysis:

```bash
python -c "import hashlib,pathlib; p=pathlib.Path('data/eip_network.db'); print(hashlib.md5(p.read_bytes()).hexdigest())"
```

Expected MD5: `7503640de3d8e04ac17a648c7de127b8`.
The snapshot is 50,962,432 bytes. Analysis reads this file without collection or
a `PSEUDONYM_KEY`. The full database stays ignored by Git.

```bash
python src/validate_data_quality.py --db-path data/eip_network.db --strict
python src/build_analysis_views.py --db-path data/eip_network.db --output-dir outputs/research/rq1
python src/analyze_nakamoto_cohort_influence.py --db-path data/eip_network.db --output-dir outputs/research/cohorts --mapping-source exact_pid
python src/analyze_rq2_network_structure.py --db-path data/eip_network.db --output-dir outputs/research/rq2
python src/analyze_rq3_temporal.py --db-path data/eip_network.db --output-dir outputs/research/rq3
python src/analyze_rq3_governance_dynamics.py --db-path data/eip_network.db --output-dir outputs/research/rq3
```

Use `--compute-girvan` on `build_analysis_views.py` only when you want the optional
first split; the script skips graphs beyond its configured edge limit. Exact
betweenness runs on small graphs; larger graphs use seed-42 sampling with
`--betweenness-k 200` by default. Charts use Matplotlib and can be generated on a
headless system by setting `MPLBACKEND=Agg`.

These commands reproduce the implementation on the archived snapshot. They do
**not** reproduce every submitted table: see the outcome/mapping and denominator
discrepancies in [research notes](research-notes.md).

## 4. Collect a new research dataset

This is optional and requires network access. Use a new database path to retain
the archived snapshot. The collectors use public endpoints and respect their
configured request delays and retry behaviour. Rate limits and inaccessible
threads can leave queue items pending or failed.

### Proposal sources

The metadata parser reads local Markdown, rather than crawling the rendered
`eips.ethereum.org` site:

```bash
git clone https://github.com/ethereum/EIPs.git EIPs
git clone https://github.com/ethereum/ERCs.git ercs
```

The local source checkouts inspected for this export had these revisions:

| Repository | Revision |
| --- | --- |
| `ethereum/EIPs` | `2175b810f3fd7aa07f356e5e9799985ad47d04a5` |
| `ethereum/ERCs` | `6fd139ed669c284dbed4c4b4be9d09e2110a4ca9` |

To inspect that proposal snapshot after cloning, run `git -C EIPs checkout <revision>`
and `git -C ercs checkout <revision>` with the corresponding hashes. Source
revisions cannot freeze later API responses or restore inaccessible threads.

### Environment variables

| Variable | Required when | Purpose |
| --- | --- | --- |
| `PSEUDONYM_KEY` | Proposal/actor ingestion or PID backfill | Secret HMAC key; keep the same value across a collection |
| `GITHUB_TOKEN` | Optional for GitHub collection | API authentication and applicable rate limits |
| `EIP_DB_PATH` | Optional | Default database path when `--db-path` is absent |
| `MPLBACKEND` | Optional | Use `Agg` for plotting without a display |

Generate a private pseudonymisation key in your shell:

```powershell
# PowerShell
$env:PSEUDONYM_KEY = python -c "import secrets; print(secrets.token_hex(32))"
```

```bash
# macOS / Linux
export PSEUDONYM_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
```

Keep that key outside Git if you want to append a compatible collection later.
Set `GITHUB_TOKEN` locally if needed; prefer the environment over a command-line
token, which may enter shell history. `.env.example` documents variable names;
scripts do not automatically load `.env` files.

### Execution order

```bash
python src/migrate_schema.py --db-path data/new-research.db
python src/build_database.py --db-path data/new-research.db --eip-glob "EIPs/EIPS/*.md" --erc-glob "ercs/ERCS/*.md"
python src/build_discussion_targets.py --db-path data/new-research.db --refresh
python src/mass_scrape_magicians.py --db-path data/new-research.db --limit 100
python src/freeze_magicians_snapshot.py --db-path data/new-research.db --label magicians-pre-github
python src/mass_scrape_github.py --db-path data/new-research.db --limit 50
python src/validate_data_quality.py --db-path data/new-research.db --strict
python src/build_identity_links.py --db-path data/new-research.db
```

Repeat limited scrape runs to drain the queue. Use `--include-failed` to retry
failed targets. Then run the analyses from step 3 against `data/new-research.db`.
Both mass collectors report failures in the run ledger; inspect the quality
summary and `scrape_runs`, rather than assuming a completed process captured
every target.

`build_database.py` initially creates the schema automatically. Its non-append
mode replaces proposal metadata only before discussion collection;
`--append` is required once linked threads exist. Mutating scripts make SQLite
backups by default under `backups/`. The legacy `phase2_setup.py` defaults to
resetting social tables and is **not** needed in this execution order.

For proposal-text complexity analysis, clone the proposal sources first, then:

```bash
python src/analyze_bikeshedding_effect.py --db-path data/new-research.db --output-dir outputs/research/complexity --no-fetch-proposal-content
```

The flag prevents remote text fetching. Inspect `bikeshedding_content_source_coverage.csv`:
missing local bodies fall back to titles, which do not support a comparable
complexity estimate. Without the flag, the inherited fallback attempts upstream
raw Markdown and rendered proposal pages; live availability and formats can vary.

## 5. Figure provenance and publication checks

The checked-in figures are fixed extracts from the submitted PDF. Analysis runs
create new local charts and do not replace the selected images automatically.

To verify or recreate the PDF extracts, install the optional review dependency
and use the extraction script:

```bash
python -m pip install PyMuPDF==2.2
python scripts/extract_dissertation_figures.py --check
```

`python scripts/check_publication.py` checks tracked files for unselected visual
assets, data dumps, common credential patterns, machine-specific paths, oversized
files, and mismatched figure/PDF hashes. It is a targeted check, not a guarantee
that arbitrary text cannot contain sensitive data.

## Optional GitHub Actions

[`ci-workflow.yml`](ci-workflow.yml) is a ready-to-use configuration for testing
Python 3.11/3.12 on Linux and Windows. Hosted CI is not currently enabled: the
publishing token lacked GitHub's additional `workflow` scope. To enable it after
granting that permission, copy the template to `.github/workflows/ci.yml` and
commit it. This permission is not needed to run any local command above.
