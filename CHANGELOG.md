# Changelog

## 0.1.4 (not released yet)

- PageLamp checks a hidden element as a unit. A matching heading and the instructions below it disappear together. Visible descendants, FAQ answers and ordinary product specifications stay readable.
- Plain reads now handle descendant and attribute selectors, screen rules, simple CSS variables and relative offsets. They report unresolved styles and warn about linked stylesheets when visibility is in doubt.
- Both modes keep text over uncertain backgrounds and check percentage RGB and OKLCH colors. Browser reads remove common fixed popups and keep card titles and price badges.
- PageLamp checks descriptions for instruction patterns and removes selected invisible characters from titles and body text. Soft hyphens no longer add to the count. If nesting exceeds the parser limit, PageLamp skips the hidden text check and reports the gap.
- The filter can miss unfamiliar wording or custom controls. It can also omit ordinary text inside a hidden element that contains a match.
- CLI and MCP report pattern matches and omission counts. Use `--show-hidden` to inspect samples or `--keep-hidden` to disable filtering. MCP and HTTP accept `keep_hidden`.

## 0.1.3

- Short pages that are complete, such as example.com, are read without the headless browser. If the browser is not installed, a short page is returned with a note instead of an error, unless it is an app that draws its content with JavaScript.
- MCP: links are shown as plain text unless `include_links` is true. Before, their addresses were always in the text. `read_pages` has `include_links` too. The command line keeps links as before.
- Wikipedia and other MediaWiki pages start with the introduction; the infobox comes after it.
- MCP: every tool parameter now has its own description, and the three reading modes are listed as choices.
- MCP: each tool says when to use it, when to use one of the others, and what comes back when a page cannot be read.
- MCP: the tools are marked as read-only for clients that show or use that.
- Security: a crafted page with a run of comment markers could make PageLamp hang while it worked out the file type. Fixed; found by CodeQL.

## 0.1.2

- Wikipedia and other MediaWiki pages keep their section headings.
- Spreadsheets: empty rows and columns are dropped, title and note lines come before the table as text, and numbers lose binary noise (150.601969, not 150.60196900000003).
- Slides: nested bullets keep a proper list shape; footers and slide numbers are left out.
- `pagelamp shot` captures the whole page from the top, at 1280 pixels wide. Before, it could return only the last screen of a long page.
- Sites that ask automated readers to say who they are (such as SEC.gov) now get a hint to use `--user-agent`.

## 0.1.1

- Listed in the official MCP Registry as `io.github.smalllampstudio/pagelamp`.

## 0.1.0

- `pagelamp read`: one or more pages as Markdown, JSON or a file. Plain HTTP first, headless Chromium only for pages drawn by JavaScript. PDFs are read as text.
- Article pages are cleaned with trafilatura: F1 0.955 on the Zyte article-extraction benchmark (`benchmarks/RESULTS.md`).
- `pagelamp mcp`: MCP server with `read_page`, `read_pages` and `list_site_pages`.
- `pagelamp site`: reads a docs section (sitemap.xml, then links under the same folder) and writes `llms.txt` and `llms-full.txt`.
- Long pages can be read in pieces (`--start`, MCP `start_index`); pieces come from a 10-minute in-memory cache.
- `--selector` keeps one part of a page; `--wait-for` waits for an element in browser mode.
- Uses the site's own Markdown when it serves `text/markdown`.
- Code blocks keep their line breaks with Shiki, Prism and similar highlighters.
- Page description, author, date, site name and language, when the page states them.
- Office and EPUB files are refused when they expand past 50 MB (counted while decompressing).
- `pagelamp watch` (changes since the last run, with a diff), `pagelamp map` (list a site's pages), `pagelamp shot` (full-page PNG).
- Reads Word, PowerPoint, Excel, EPUB, JSON, CSV/TSV, RSS/Atom and XML as well as PDF; local files from the command line.
- Decodes pages from their declared charset (GBK and others); removes cookie and consent banners (by id or class name) and skip links; GitHub file links read the raw file.
- `pagelamp serve`: local HTTP API on 127.0.0.1.
- Reads robots.txt, waits between requests to the same site, and stops at CAPTCHA, bot-check, 401, 403 and 429 pages.
- `--json` and the Python API list the same-site links on each page.
- At most two browser pages at once; the browser closes after five idle minutes; the command calls `os.nice(10)` where supported.
- Refuses localhost, private network and cloud metadata addresses unless `--allow-private` is given; plain requests and robots.txt are checked when they connect, redirects included; browser requests are checked before Chromium looks up the name. The 198.18.0.0/15 fake-IP range is refused unless `--allow-fake-ip` is given.
