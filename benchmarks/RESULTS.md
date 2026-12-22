# Benchmark results

Dataset: [Zyte article-extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark),
181 real news and blog pages with hand-checked article text. Score: F1 over word shingles, as in
the benchmark's own `evaluate.py` (1,000 bootstrap rounds). Measured 2026-12-20,
PageLamp again on 2026-12-22 with 0.1.5.

| Tool | F1 | Precision | Recall | Notes |
|---|---|---|---|---|
| Zyte AutoExtract (paid API) | 0.970 | 0.984 | 0.956 | from the benchmark repo |
| **PageLamp 0.1.5** | **0.958** | 0.945 | 0.972 | `benchmarks/run.py` (0.1.4: 0.955) |
| trafilatura 2.0 | 0.958 | 0.938 | 0.978 | from the benchmark repo |
| Diffbot (paid API) | 0.951 | 0.958 | 0.944 | from the benchmark repo |
| Readability.js (Firefox reader view) | 0.947 | 0.914 | 0.982 | from the benchmark repo |
| Crawl4AI 0.9.6, PruningContentFilter | 0.795 | 0.672 | 0.975 | `benchmarks/run.py` |
| MarkItDown | 0.665 | 0.501 | 0.988 | same text normalisation, run separately |
| html2text | 0.662 | 0.499 | 0.983 | from the benchmark repo |

PageLamp uses trafilatura for article pages, so on this dataset it scores about the same as
trafilatura. What PageLamp adds is around the extractor: fetching, JavaScript pages, PDFs,
robots.txt, rate limits, an MCP server and a local API.

This dataset has articles only. On other pages (docs indexes, app store listings, product pages)
PageLamp keeps Crawl4AI's pruned page when it holds clearly more text than the article extract,
because article extractors drop link lists and side facts there.

## Other sets

F1 over words on saved pages with a human-made answer, 0.1.4 against 0.1.5:

| Set | Pages | 0.1.4 | 0.1.5 |
|---|---|---|---|
| [WebMainBench](https://github.com/opendatalab/WebMainBench), random pages from the full set, not used to set the rules | 805 | 0.748 | 0.749 |
| [WCXB](https://github.com/Murrough-Foley/web-content-extraction-benchmark) test pages, by Murrough Foley (CC BY 4.0) | 505 | 0.845 | 0.851 |

0.1.5 changes few pages: 19 of the 805. 9 scored better by more than 0.02 and 4 worse, all four because
unrelated text came along. The average difference there is within chance (95% range -0.002 to 0.004).
PageLamp uses trafilatura's wider reading only when it adds whole paragraphs and keeps at least 98% of
the strict one's words, plus its links, table rows, quotes, paragraph breaks and code fences.
WCXB by page type: `benchmarks/run_types.py`.
A bolder set of rules scored higher on such sets, but on real pages it dropped links, prices
and forum posts that 0.1.4 kept, so it was not used.
