# Changelog

## 0.1.4 (not released yet)

- Fixed a browser read failure on pages with an empty background color. A failed check now leaves the text available with a note.
- Style warnings now require a match in text that appears hidden.
- Markdown, PDF and other file reads keep matching lines in place and append copies under a separate file label. The CLI and MCP count matching lines and report that visibility was not checked.
- Each result with copies has a random id in its header and copy labels. PageLamp leaves names in the original text alone. The result shows up to 20 copies and counts every match.
- The removal check considers adjacent hidden elements together. Removing a hidden table row no longer leaves an empty row in the Markdown.
- MCP gives the starting character for quotes on long pages. Copies escape Markdown structure and file copies preserve indentation.
- A higher layer can still conceal text from view. Article extraction can miss a trailing block after a hidden passage.
- PageLamp keeps matching page descriptions and appends quoted copies of matches. A responsive class that may reveal a section makes its display uncertain in a plain read.
- The browser checks hidden text on a separate snapshot. The default read keeps the browser’s usual article and Markdown selection. Explicit browser mode opens Markdown links in Chromium.
- In browser mode, `--drop-hidden` no longer brings back pop-ups or off-screen labels. The browser now flags matching transparent text below the first screen unless the page shows signs of a scroll animation.
- A feature list describing how to set assistant preferences no longer triggers an instruction warning.
- PageLamp closes unfinished code fences before file quotes. MCP keeps the hidden-text details when a requested piece starts past the end.
- `--drop-hidden` counts page text in one pass on pages with many sibling elements.
- Each copy quotes up to 300 characters. The section fits within 4,000 characters and reports omitted text and matches. MCP counts the characters quoted. Each page with copies in `llms-full.txt` includes its copy id.
- Invisible characters in discarded navigation and footers no longer inflate the count. File titles and matching lines have separate counts.
- File titles stay in the result. A keyword scan speeds up long ASCII files with few potential matches.
- Use `--drop-hidden` to omit small HTML matches or `--keep-hidden` to bypass checks. Removal preserves blocks containing headings, tables, code or lists and sections over 30% of the page text. Python, HTTP and both MCP reading tools accept `drop_hidden` and `keep_hidden`. Use `--show-hidden` to inspect samples.
- The check keeps ordinary product specifications and small icon labels. It cleans selected invisible characters in titles and body text. Soft hyphens no longer add to the count.
- Plain reads reuse CSS matches across siblings.
- The check can miss unusual wording and mistake ordinary copy for an instruction. Very deep pages get a note if parsing stops early.
- `pagelamp report <url>` opens a GitHub issue filled in with the page address, the error and your versions, for a page PageLamp read badly. Nothing is sent until you press Submit, and the page's text is never included. A failed read on the command line, and "Could not read" in MCP, point to it.
- A daily check reads a fixed list of real pages (scripts/sites.json) and opens an issue when one no longer comes out whole.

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
