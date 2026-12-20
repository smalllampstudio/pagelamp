# Changelog

## 0.1.0

- `pagelamp read`: one or more pages as Markdown, JSON or a file. Plain HTTP first, headless Chromium only for pages drawn by JavaScript. PDFs are read as text.
- Article pages are cleaned with trafilatura: F1 0.955 on the Zyte article-extraction benchmark (`benchmarks/RESULTS.md`).
- `pagelamp mcp`: MCP server with `read_page` and `read_pages`.
- `pagelamp serve`: local HTTP API on 127.0.0.1.
- Reads robots.txt, waits between requests to the same site, and stops at CAPTCHA, bot-check, 403 and 429 pages.
- `--json` and the Python API list the same-site links on each page.
- At most two browser pages at once; the browser closes after five idle minutes; the command calls `os.nice(10)` where supported.
- Refuses localhost, private network and cloud metadata addresses unless `--allow-private` is given; checked at connect time for every redirect, for robots.txt and for browser subrequests.
