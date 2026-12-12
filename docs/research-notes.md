# Reproducibility audit and interpretation

The final dissertation is preserved as submitted. Preparing this public export
included checking the current source, historical outputs, and archived database.
The checks below distinguish reproduced findings from unresolved discrepancies.

## Data snapshot

The local research database matches the file distributed in the
[Zenodo v1 record](https://zenodo.org/records/19685126):

```text
File: eip_network.db
Bytes: 50,962,432
MD5: 7503640de3d8e04ac17a648c7de127b8
```

The record's 2015-10-27 to 2026-02-12 date range describes proposal metadata.
Observed post timestamps extend from 2016-01-14 to 2026-03-11; these are different
time dimensions. The database contains 1,105 proposals, 997 collected threads,
18,875 posts, 2,926 platform-scoped account records, and 14,411 interaction events.
Foreign-key validation found no violations.
The quality report still lists 8 failed and 15 pending discussion targets and
14 posts with empty cleaned content. The strict check passes because those are
coverage diagnostics, not its error-level conditions; passing it does not mean
collection coverage is complete.

## Baseline results reproduced

Running `build_analysis_views.py` on that database with the pinned runtime
dependencies reproduces:

| Metric | Fresh result |
| --- | ---: |
| Graph accounts / directed account pairs | 2,125 / 6,210 |
| Directed density | 0.0013758724 |
| Post-participation Gini | 0.7240239467 |
| Outgoing-strength Gini | 0.8093482185 |
| Post concentration, 51% threshold | 94 graph accounts |
| Louvain communities / modularity | 76 / 0.6139830725 |

The standard baseline excludes accounts with no extracted edge. Consequently,
post inequality and concentration are calculated over graph accounts, not all
2,926 posting accounts and not necessarily all 18,875 posts. The dissertation's
phrase “all observed posts” is broader than this baseline implementation.

The cohort/outcome script uses **all posting accounts** when selecting its
51% cohort, producing **110 accounts** on this snapshot. That is a different
population from the 94-account baseline measure and should not be treated as
the same statistic.

## Proposal outcomes are not fully reproducible

The archived database contains **713** proposals with binary outcome labels:
270 accepted and 443 rejected; 392 have no binary label. Labels map Final/Living
to accepted and Withdrawn/Stagnant to rejected. They are a status proxy, not a
record of votes or explicit rejection decisions.

Dissertation Table 4.3 instead totals **879** binary outcomes: 332 across mapped
classes and 547 unmapped. Those totals cannot be recovered from the archived
labels. Older local cohort CSVs also use materially different mappings from the
current exact-PID source: an earlier export classifies 115 proposals as
elite-authored, while the current exact-PID export classifies 23. Neither those
older class totals nor every proposal in a class can be assumed to be a
binary-outcome observation.

The precise lineage linking the submitted outcome table to the stored snapshot
has not been established. This repository therefore presents the outcome
comparison as a **reported dissertation finding with an unresolved reproducibility
gap**. It does not claim to have independently confirmed the dissertation's
acceptance rates, confidence intervals, or significance tests. Correcting that
analysis would require rebuilding and reviewing the outcome and identity mapping
tables as a separate research revision.

## Other methodological boundaries

- Nodes are platform accounts; matching labels do not prove shared identity.
  The main baseline does not merge accounts across platforms.
- Undirected projections use NetworkX `DiGraph.to_undirected()`. For reciprocal
  directed edges, this does not sum the two weights. This is retained for
  compatibility with the submitted analysis and matters for weighted community
  and eigenvector metrics.
- Approximate betweenness uses at most 200 sampled source accounts with seed 42;
  Louvain also uses seed 42. The first-level Girvan–Newman calculation is optional
  and can be expensive. It is not computed by the ordinary full-data example.
- Reply, mention, and quote events all carry unit weight. Multiple event types
  can arise from the same post, so event count is not post count. Their meaning,
  sentiment, or stance is not modelled.
- The RQ3 script's `rank_spearman` field computes Pearson correlation of existing
  yearly rank numbers within the retained top-k intersection; it does not re-rank
  that intersection. Treat it as the implementation's rank-stability diagnostic.
- Resolution time estimates the active discussion span using inactivity gaps;
  it is not an official decision timestamp. Complexity is a text heuristic.
- Re-scraping live endpoints may change coverage, statuses, text, and graph
  structure. The offline synthetic sample validates the software path, not the
  dissertation's empirical conclusions.
