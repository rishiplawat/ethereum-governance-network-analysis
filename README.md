# Ethereum Governance Network Analysis

**A Python and SQLite research pipeline for studying decentralisation in Ethereum's public governance discussions.**

This is the code for my final-year Computer Science dissertation at the University of Edinburgh,
*Decentralisation in Practice: A Network Analysis of Ethereum Governance* (2026).
I linked proposal metadata to discussion threads, extracted directed interactions, and used
social network analysis to investigate how participation and structural prominence are distributed.

[Read the dissertation](docs/dissertation.pdf) · [Selected figures](docs/results.md) ·
[Run the pipeline](docs/reproducing.md) · [Implementation and scope](docs/implementation.md)

## Research questions

1. **RQ1:** How decentralised is participation in Ethereum's visible governance process?
2. **RQ2:** What community structure emerges within Ethereum's visible governance process,
   and to what extent is influence concentrated within particular actors or clusters?
3. **RQ3:** How have participation, influence, and governance dynamics changed over time
   as Ethereum's governance process has matured?

## What the pipeline does

```text
EIP/ERC Markdown       Ethereum Magicians JSON       GitHub issue/PR comments
       │                          │                            │
       └─────────── parse, collect, clean, link ────────────────┘
                                  │
                   SQLite + provenance + quality checks
                                  │
               directed, weighted account interaction graphs
                                  │
        participation inequality · centrality · communities · change over time
                                  │
                        CSV / JSON / local charts
```

- Parses proposal frontmatter from local copies of the Ethereum EIPs and ERCs repositories.
- Collects linked forum threads and GitHub issue/PR conversations with pagination,
  retries, queue status, and raw-response provenance.
- Stores proposals, authors, threads, posts, accounts, and typed reply/mention/quote
  events in a relational SQLite schema with foreign keys and uniqueness constraints.
- Pseudonymises account labels and author strings using keyed HMAC identifiers.
- Uses NetworkX for weighted PageRank, betweenness, eigenvector centrality, k-core,
  Louvain communities, and optional Girvan–Newman analysis. Additional scripts calculate
  Gini coefficients, entropy, participation concentration, cohort comparisons, yearly
  networks, and activity bursts.

The main analytical graph uses platform-scoped account records as nodes. Repeated
events between two accounts add to an edge's weight. Pseudonym matching supports
author linkage; it does not establish that accounts belong to the same person.

## Main findings

The dissertation describes a formally open governance process with unequal visible
participation and structural prominence. The following baseline findings were also
reproduced from the archived database during preparation of this repository:

| Measure | Result |
| --- | ---: |
| Proposals / collected posts | 1,105 / 18,875 |
| Accounts in the interaction graph / directed ties | 2,125 / 6,210 |
| Post-participation Gini, among graph accounts | 0.724 |
| Smallest cohort producing 51% of graph-account posts | 94 accounts |
| Louvain communities / modularity | 76 / 0.614 |

![Figure 4.3: cumulative share of posts among graph accounts, ranked by post volume; 94 accounts reach 51%.](docs/figures/fig-4-3-participation-concentration.png)

The 94-account measure describes posting concentration in the interaction graph;
it is not a voting threshold or a measure of protocol control. Accounts with no
extracted interaction are outside that graph.

The dissertation's temporal analysis finds network growth after 2017, persistently
high inequality, turnover among leading accounts, and shorter estimated discussion
durations after 2021. Early years are sparse and 2026 is incomplete.

![Figure 4.8: yearly inequality of posts and outgoing interactions; 2026 is marked as partial.](docs/figures/fig-4-8-inequality-over-time.png)

**Reproducibility qualification:** the dissertation also reports associations between
elite involvement and proposal acceptance. Its outcome-table denominators and older
identity-mapping exports do not agree with the archived database and current exact-PID
pipeline. Those findings are historical reported results, not validated outputs of a
fresh run. [The audit notes document the discrepancies](docs/research-notes.md).

All four published chart files were extracted directly from the final dissertation.
[Figure explanations and page references](docs/results.md) and a
[hash manifest](docs/figures/manifest.json) identify their source. Generated demo
and exploratory charts are excluded from Git.

## Try it offline

Use **Python 3.11 or 3.12**. The public export was tested locally with Python 3.12.

```bash
git clone https://github.com/rishiplawat/ethereum-governance-network-analysis.git
cd ethereum-governance-network-analysis
python -m venv .venv
```

Activate the environment:

```powershell
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
```

```bash
# macOS / Linux
source .venv/bin/activate
```

Then run:

```bash
python -m pip install -r requirements-lock.txt
python scripts/run_demo.py
python -m unittest discover -s tests -v
```

The demo processes **4 invented proposals and 30 invented posts** through the real
frontmatter parser, both collectors, SQLite, quality checks, identity linkage, and
RQ1–RQ3 analysis scripts. HTTP calls are answered by checked-in synthetic fixtures;
unknown URLs are refused. It needs no token or scraping after dependencies are installed.
Its numbers illustrate the software and are not research findings.

Open `outputs/demo/demo_summary.json`, `outputs/demo/sample.db`, and the CSVs/charts
under `outputs/demo/rq1`, `rq2`, and `rq3`. To run again, choose a fresh output
directory, for example `python scripts/run_demo.py --output-dir outputs/demo-2`.

For the full research data, use the separately published
[Zenodo dataset, DOI 10.5281/zenodo.19685126](https://zenodo.org/records/19685126).
The database is not bundled in Git. [Reproduction instructions](docs/reproducing.md)
cover running on the archive, rebuilding a collection, environment variables, and execution order.

## Engineering scope

I implemented the collection, parsing, relational storage, interaction extraction,
pseudonymisation, orchestration scripts, and research-specific analyses. The graph
algorithms are provided by **NetworkX**; numerical and tabular work uses **NumPy,
pandas, and SciPy**, plots use **Matplotlib**, HTTP uses **Requests**, and proposal
frontmatter uses **python-frontmatter / PyYAML**. SQLite, HMAC, hashing, regexes, and
the test framework come from Python's standard library.

Live collection depends on public Discourse endpoints and the GitHub REST API.
GitHub tokens affect access and rate limits. Proposal text analysis may also fetch
upstream content unless explicitly disabled. There is no hosted application,
custom graph-algorithm implementation, or deployed ML service.

This remains a research codebase: the supported entry points are command-line
scripts. Historical figure builders and migration utilities are retained with
[their prerequisites and limitations](docs/implementation.md), alongside the tested
offline entry point. [Public-release changes](docs/release-notes.md) describe the
cleanup separately from the dissertation work.

## Limitations

- Public proposal-linked conversations cover only part of governance. Private coordination,
  unlinked discussions, calls, and silent participants are not measured.
- Centrality measures structural prominence. A reply or mention may express disagreement;
  these edges do not measure endorsement, legitimacy, or causal influence.
- Exact-PID author matching misses aliases and differently written names, and identical
  labels can be ambiguous. The main graph does not merge platform accounts into people.
- GitHub collection covers issue/PR issue-comments, not GitHub Discussions or inline
  review-comment threads. Ordinary issue comments usually lack reply pointers.
- Status-based outcome labels, the text-complexity score, and gap-based discussion
  end-points are proxies. Outcome associations are observational, and the archived
  outcome analysis has the reproducibility gap described above.
- Live APIs and proposal statuses change. Re-scraping today does not recreate the
  original collection snapshot.

## Repository guide

| Path | Purpose |
| --- | --- |
| [`src/`](src/) | Collectors, schema, analyses, sensitivity checks, historical figure builders |
| [`scripts/run_demo.py`](scripts/run_demo.py) | Offline end-to-end entry point |
| [`data/sample/`](data/sample/) | Small synthetic proposal and API fixtures |
| [`tests/`](tests/) | Ingestion, idempotency, identity, outcome-classification, and storage tests |
| [`docs/dissertation.pdf`](docs/dissertation.pdf) | Final submitted write-up |
| [`docs/results.md`](docs/results.md) | Four selected dissertation charts with explanations |
| [`docs/research-notes.md`](docs/research-notes.md) | Reproducibility audit and interpretation cautions |

Author: [Rishi Plawat](https://github.com/rishiplawat). If you use the research,
please cite the dissertation and the dataset; see [CITATION.cff](CITATION.cff).
