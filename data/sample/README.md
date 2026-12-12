# Offline sample

This dataset is entirely synthetic. Proposal numbers 900001–900004, account
labels beginning `sample-`, discussion text, dates, and outcomes are invented.
They are not observations from the dissertation and must not be used as evidence
about Ethereum governance.

The four Markdown files exercise the actual frontmatter parser. The eight canned
responses in `api_responses.json` exercise the actual Discourse and GitHub
collectors: 4 threads, 30 posts, reply/mention/quote extraction, out-of-order
responses, and duplicated Discourse payload entries. There are 6 invented account
labels and 10 platform-scoped account records; accounts on different platforms
remain separate graph nodes. Standard GitHub issue comments have no structured
reply pointer in this fixture, matching the collector's dependence on mentions
for most GitHub ties.

Run `python scripts/run_demo.py` from the repository root. The transport refuses
unknown URLs, so no scraping token, network connection, or pseudonymisation
secret is needed after installing dependencies. The fixed sample key is public
and used only for invented actors. The demo does not read a real research key.

Generated SQLite files, raw fixture copies, CSVs, and plots stay under the ignored
`outputs/` directory. Demo plots are not dissertation results and are not
published in this repository. See [reproduction instructions](../../docs/reproducing.md).
