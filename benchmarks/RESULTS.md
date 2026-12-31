# Benchmark results

Dataset: [Zyte article-extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark),
181 real news and blog pages with hand-checked article text. Score: F1 over word shingles, as in
the benchmark's own `evaluate.py` (1,000 bootstrap rounds). Measured 2026-12-20,
PageLamp again on 2026-12-31 with 0.4.0.

| Tool | F1 | Precision | Recall | Notes |
|---|---|---|---|---|
| Zyte AutoExtract (paid API) | 0.970 | 0.984 | 0.956 | from the benchmark repo |
| trafilatura 2.0 | 0.958 | 0.938 | 0.978 | from the benchmark repo |
| **PageLamp 0.4.0** | **0.951** | 0.919 | 0.985 | `benchmarks/run.py` (0.2.0 and 0.3.0: 0.959, 0.946, 0.972) |
| Diffbot (paid API) | 0.951 | 0.958 | 0.944 | from the benchmark repo |
| Readability.js (Firefox reader view) | 0.947 | 0.914 | 0.982 | from the benchmark repo |
| Crawl4AI 0.9.6, PruningContentFilter | 0.795 | 0.672 | 0.975 | measured with PageLamp 0.1 |
| MarkItDown | 0.665 | 0.501 | 0.988 | same text normalisation, run separately |
| html2text | 0.662 | 0.499 | 0.983 | from the benchmark repo |

PageLamp starts from trafilatura on article pages and adds what its own model finds missing, so it
misses less and leaves more around the article (the error of each F1 is 0.006). What PageLamp adds is around the extractor: fetching, JavaScript pages, PDFs,
robots.txt, rate limits, an MCP server and a local API.

This dataset has articles only. Other pages (documentation, forums, shops, front pages) go through
PageLamp's own reader, because article extractors drop link lists, tables and side facts there.

## Other kinds of pages

F1 over words on saved pages with a hand-made answer, 0.1.8 against 0.2.0, from
[WCXB](https://github.com/Murrough-Foley/web-content-extraction-benchmark) by Murrough Foley (CC BY 4.0).
The rules were written with its "dev" pages. Its "test" pages were scored once, after the last change to
the rules. (They had been scored once before for 0.1.5, as a total only.)

| Page type | Test pages | 0.1.8 | 0.2.0 | Dev pages | 0.1.8 | 0.2.0 |
|---|---|---|---|---|---|---|
| Article | 256 | 0.949 | 0.956 | 197 | 0.927 | 0.946 |
| Documentation | 42 | 0.946 | 0.956 | 91 | 0.917 | 0.939 |
| Service | 57 | 0.805 | 0.838 | 165 | 0.817 | 0.864 |
| Product | 27 | 0.735 | 0.783 | 112 | 0.557 | 0.618 |
| Forum | 51 | 0.689 | 0.765 | 112 | 0.630 | 0.742 |
| Listing | 39 | 0.716 | 0.763 | 96 | 0.684 | 0.744 |
| Collection | 33 | 0.631 | 0.727 | 112 | 0.640 | 0.726 |
| Average of the types | 505 | 0.782 | 0.827 | 885 | 0.739 | 0.797 |

Over all 505 test pages the average went from 0.856 to 0.884 (95% range of the difference 0.016 to 0.041).
116 pages scored better by more than 0.02 and 52 worse. The gain on the test pages is about three
quarters of the gain on the pages the rules were written with, so expect the smaller one.

On 1,262 random pages of [WebMainBench](https://github.com/opendatalab/WebMainBench), from sites not used
for the rules, the score went from 0.773 to 0.797 (95% range 0.016 to 0.033), and the share of the
hand-marked text that comes through from 92% to 96%. Half of these pages were looked at while a few
general faults were fixed. On the other half, which nobody looked at, it went from 0.776 to 0.803.

By page type: `benchmarks/run_types.py`.
