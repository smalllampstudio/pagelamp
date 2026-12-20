# Benchmark results

Dataset: [Zyte article-extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark),
181 real news and blog pages with hand-checked article text. Score: F1 over word shingles, as in
the benchmark's own `evaluate.py` (1,000 bootstrap rounds). Measured 2026-12-20 with PageLamp 0.1.0.

| Tool | F1 | Precision | Recall | Notes |
|---|---|---|---|---|
| Zyte AutoExtract (paid API) | 0.970 | 0.984 | 0.956 | from the benchmark repo |
| trafilatura 2.0 | 0.958 | 0.938 | 0.978 | from the benchmark repo |
| **PageLamp 0.1.0** | **0.955** | 0.944 | 0.966 | `benchmarks/run.py` |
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
because article extractors drop link lists and side facts there. That choice is not measured here.
