# Selected dissertation results

These four images are the embedded raster figures from
[the final dissertation](dissertation.pdf), extracted without redrawing the charts.
Page numbers below distinguish printed dissertation pages from PDF viewer pages.
[The manifest](figures/manifest.json) records image identifiers, dimensions, and SHA-256 hashes.

## Participation concentration — Figure 4.3

![Cumulative post share by accounts ranked by posting volume, reaching 51% at 94 accounts.](figures/fig-4-3-participation-concentration.png)

Printed page **23**, PDF page **29**. The first 94 accounts account for 51% of
posts attributed to accounts included in the interaction graph. This supports
concentrated participation; it does not imply control of 51% of governance decisions.
The graph contains 2,125 account nodes, while the database contains 2,926 posting
accounts. [Audit notes](research-notes.md) explain this denominator distinction.

## Community sizes — Figure 4.5

![Sizes of the largest Louvain communities, with many more accounts in the leading communities.](figures/fig-4-5-community-sizes.png)

Printed page **26**, PDF page **32**. The reported Louvain partition has 76
communities and modularity 0.614. The largest contains 413 accounts; the largest
10 contain 83.86% of graph accounts. This describes uneven clustering, not verified
organisations or factions. Louvain is an algorithmic partition with a fixed seed.

## Cross-domain overlap — Figure 4.6

![Jaccard overlap between top-ranked account sets for Core, ERC, and Meta proposals.](figures/fig-4-6-domain-overlap.png)

Printed page **28**, PDF page **34**. The dissertation reports Jaccard overlap of
0.1111 for Core–ERC, 0.2000 for Core–Meta, and 0.0909 for ERC–Meta. These values
describe overlap between the top 30 accounts in each domain's PageRank ranking.
Limited overlap suggests that prominence is partly domain-specific. The result
depends on the chosen ranking and cutoff.

## Inequality over time — Figure 4.8

![Yearly Gini coefficients for posting and outgoing interaction activity from 2016 through partial 2026.](figures/fig-4-8-inequality-over-time.png)

Printed page **30**, PDF page **36**. Inequality remains high through the main
2018–2025 observation period despite growth in network size. The yearly metrics
use each year's active posting/outgoing accounts; they are not the same population
as the whole-period graph metric. Early observations are sparse, and the shaded
2026 point represents an incomplete year.

The repository does not publish the other experimental plots or raw analysis
exports. The PDF retains the complete submitted results. Its proposal-outcome
claims require the qualifications in [research notes](research-notes.md).
