# PageLamp

<!-- mcp-name: io.github.smalllampstudio/pagelamp -->

Read web pages as clean Markdown on your own machine. For you, your scripts and your AI assistant.

```bash
pagelamp https://en.wikipedia.org/wiki/Pomodoro_Technique
```

PageLamp fetches a page, drops the menus, footers and sidebars, and prints the article as
Markdown. It runs locally, needs no account or API key, and costs nothing per page.

We built it for our own research after running out of hosted scraping credits. It runs on the
same Mac that renders video and runs app tests, so it is written to stay out of the way.

- Every page is first fetched with a plain HTTP
  request. Headless Chromium starts only when that comes back empty or nearly empty because the page is drawn
  by JavaScript. At most two browser pages run at once, and the browser closes after five idle
  minutes.
- The command lowers its own CPU priority where the system allows it (`os.nice(10)`).
- It reads robots.txt and skips pages the site asks bots not to read. It
  waits a second between requests to the same site and names itself in the User-Agent.
- If a site shows a CAPTCHA or a "checking your browser" page, or refuses the request
  (403, 429), PageLamp stops and tells you. It does not try to get past those checks.
- It refuses localhost, private network and cloud metadata addresses unless you pass
  `--allow-private`. Plain requests are checked when they connect, redirects included. Browser
  mode checks each request before Chromium looks up the name, so it cannot stop DNS rebinding;
  run hosted copies in a container without access to private networks.
- If you use a proxy app in fake-IP mode (Clash, Surge, sing-box), every name resolves to
  198.18.x.x and PageLamp refuses it until you pass `--allow-fake-ip` (or set
  `PAGELAMP_ALLOW_FAKE_IP=1`). With that on, the proxy decides where a name goes, so a name that
  points at a private address is no longer caught.
- PDFs are read as text.
- You can use it as a command, an MCP server for Claude, Cursor and other MCP clients, and a
  small HTTP API on localhost.

Python 3.11+ · tested on macOS · Apache-2.0 · [Project page](https://smalllampstudio.github.io/pagelamp/)

## Compared with hosted services

| | PageLamp (free, on your machine) | Firecrawl free plan | Jina Reader free |
|---|---|---|---|
| Pages per month | No limit | 1,000 | Rate-limited, token quota |
| Article text, PDF | Yes | Yes | Yes |
| Word, PowerPoint, Excel, EPUB, feeds | Yes | Some | Some |
| Whole site to llms.txt | Yes | Paid feature | No |
| Change tracking with diff | Yes (`watch`) | Yes | No |
| Screenshots | Yes | Yes | Yes |
| Site map | Yes (`map`) | Yes | No |
| Pages stay on your machine | Yes | No | No |
| Search the web, LLM extraction | No, your assistant does this | Yes | Search only |

Prices and limits checked 2026-12-20 on each service's pricing page.

## What it reads

| Kind | How |
|---|---|
| Articles, blogs, news | The article only, without menus or sidebars (F1 0.955 on the Zyte benchmark, see below) |
| Docs sites | The site's own Markdown when it offers it; code blocks keep their line breaks |
| Pages built with JavaScript | Headless Chromium, only when the plain request comes back empty or under 400 characters |
| PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), EPUB | Text, headings, tables, slide notes |
| JSON, CSV/TSV, RSS/Atom feeds, XML, Markdown, plain text | Pretty JSON, Markdown tables, a list of feed items |
| GitHub file links | The raw file instead of the GitHub page around it |
| Local files | `pagelamp report.docx` (command line only, up to 25 MB) |

Pages in GBK, Shift_JIS and other encodings are decoded from the page's own charset. Cookie
and consent banners (elements whose id or class names such a banner, under 3,000 characters)
and "Skip to content" links are removed, except with `--full-page` or `--selector`.

## Install

```bash
uv tool install pagelamp      # or: pipx install pagelamp
pagelamp setup                # downloads headless Chromium once (about 100 MB)
```

Without `pagelamp setup`, plain pages still work. Pages that need JavaScript will fail with a
note telling you to run it.

## Command line

```bash
pagelamp https://example.com/post                 # Markdown to the screen
pagelamp URL1 URL2 -o notes.md                    # several pages into one file
pagelamp URL --json                               # one JSON object per page
pagelamp URL --max-chars 20000                    # cut long pages to fit a prompt
pagelamp URL --full-page                          # keep menus, footers and sidebars
pagelamp URL --mode browser                       # always render JavaScript
pagelamp URL --mode browser --wait-for ".prices"  # wait for this element before reading
pagelamp URL --mode http                          # never open a browser
pagelamp URL --selector "#pricing"                # only this part of the page
pagelamp URL --max-chars 20000 --start 20000      # the second piece of a long page
pagelamp site https://docs.example.com/guide/     # a docs section -> llms.txt + llms-full.txt
                                                  #   (--no-sitemap: follow links only)
pagelamp slides.pptx data.xlsx                    # local files work too
pagelamp map https://docs.example.com/            # list a site's pages without reading them
                                                  #   (--whole-site: not only that folder)
pagelamp watch https://example.com/pricing        # what changed since the last run, as a diff
                                                  #   (copies kept in ./.pagelamp-watch, or --store)
pagelamp shot https://example.com -o page.png     # full-page screenshot
pagelamp URL --user-agent "Your Name you@example.com"  # for sites that ask readers
                                                  #   to say who they are, such as SEC.gov
```

When a site can send Markdown itself (many docs sites can, when asked with
`Accept: text/markdown`), PageLamp uses that instead of converting HTML. Code blocks keep their
line breaks even when a syntax highlighter puts every line in its own element.

`pagelamp site` reads the section's `sitemap.xml` first, then follows links that stay under the
same folder, up to `--max-pages` (default 50), and writes `llms.txt` (a linked index) and
`llms-full.txt` (every page's text) to the current folder or `--out`.

`--json` gives `url`, `ok`, `title`, `mode` (`http`, `browser`, `markdown`, `html` (local files), `pdf`, `docx`,
`pptx`, `xlsx`, `epub`, `json`, `csv`, `tsv`, `feed`, `xml`, `text`, `file`, `robots`,
`blocked` or `invalid`), `status`, `chars`, `truncated`, `markdown`, `error`, `links`
(links to other pages on the same site), `description`, `author`, `published`, `site_name`,
`language`, `start`, `total_chars` and `next_start`. The dates and names come only from what
the page states in its markup.

The exit code is 1 only when every page failed.

## Use it from Claude, Cursor or any MCP client

Add PageLamp as a local (stdio) MCP server. For Claude Code:

```bash
claude mcp add pagelamp -- pagelamp mcp
```

For Claude Desktop, Cursor and others, add this to the client's MCP config:

```json
{
  "mcpServers": {
    "pagelamp": { "command": "pagelamp", "args": ["mcp"] }
  }
}
```

It adds three tools:

| Tool | What it does |
|---|---|
| `read_page(url, mode, full_page, max_chars, start_index, selector, include_links)` | One page or PDF as Markdown, in pieces of 20,000 characters by default. The next piece comes from memory, so the page is fetched once. |
| `read_pages(urls, mode, max_chars_each)` | Up to 10 pages in one call, 15,000 characters each by default. |
| `list_site_pages(url, max_pages)` | The pages of a docs site or section, with titles, so the assistant can pick one to read. |

When a page is refused (robots.txt, a private address, a CAPTCHA, 401, 403 or 429), the tool says so in plain words, so
the assistant moves on to another source instead of retrying.

## Local HTTP API

```bash
pagelamp serve                    # http://127.0.0.1:8787
curl "http://127.0.0.1:8787/read?url=https://example.com"
curl "http://127.0.0.1:8787/read?url=https://example.com&format=md"
curl -X POST http://127.0.0.1:8787/read -H 'Content-Type: application/json' \
     -d '{"url": "https://example.com", "max_chars": 20000}'
```

`/read` takes `url`, `mode`, `full_page`, `max_chars`, `start`, `selector`, `timeout` and
`format` (`json` or `md`). `/site?url=...&max_pages=30` returns `llms.txt` for a docs section
(`&file=llms-full.txt` for the full text).
It answers 200 when the page was read, 400 for a bad request, 403 when robots.txt or the
private-address rule refused it, 429 when the site asked to slow down, and 502 for other failures. `/health` reports whether the
browser is open. It listens on 127.0.0.1 by default and answers only requests whose Host header is a loopback name (or the address passed to `--host`). `/site` reads one site at a time, up to 50 pages. Put it behind your own authentication before
you expose it anywhere else.

## Python

```python
import asyncio
from pagelamp import Reader

async def main():
    async with Reader() as reader:
        page = await reader.read("https://example.com", max_chars=20000)
        print(page.title, page.mode, page.chars)
        print(page.markdown)

asyncio.run(main())
```

`Settings` changes the limits: `max_concurrent` (pages read at once, default 4), `max_browser_pages`, `browser_idle_seconds`, `per_host_delay`,
`respect_robots`, `allow_private_hosts` (default False) and `user_agent`.

## What it will not do

PageLamp reads public pages without getting around bot checks. It has no CAPTCHA
solving, no fingerprint spoofing and no proxy rotation, and those will not be added. Use
`--ignore-robots` only on sites you run yourself.

## How it compares

On the [Zyte article-extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark)
(181 real pages with hand-checked article text), PageLamp keeps the article and drops the rest
about as well as the best open-source extractor, and far better than plain HTML-to-Markdown
converters:

| Tool | F1 |
|---|---|
| trafilatura 2.0 | 0.958 |
| **PageLamp** | **0.955** |
| Readability.js (Firefox reader view) | 0.947 |
| Crawl4AI's pruning filter | 0.795 |
| MarkItDown | 0.665 |

Details and the script to reproduce it: [benchmarks/RESULTS.md](benchmarks/RESULTS.md).

| | PageLamp | trafilatura | Crawl4AI | MarkItDown | Hosted APIs |
|---|---|---|---|---|---|
| Runs locally, free | yes | yes | yes | yes | no, paid credits |
| Pages drawn by JavaScript | headless browser, only when needed | no | yes, browser by default | no | yes |
| PDFs | yes | no | yes | yes | most |
| MCP server | built in | no | via its own server | separate package | varies |
| robots.txt and rate limits | on by default | n/a | off by default | n/a | varies |

PageLamp is built on [trafilatura](https://github.com/adbar/trafilatura) (finding the article)
and [Crawl4AI](https://github.com/unclecode/crawl4ai) (browser and HTML-to-Markdown). If you need
large crawls, structured extraction or LLM-based filtering, use Crawl4AI directly.

## Development

```bash
git clone https://github.com/smalllampstudio/pagelamp && cd pagelamp
uv venv && uv pip install -e ".[test]"
pagelamp setup
pytest
```

The tests serve their own pages from localhost; the only outside lookup is DNS for `no-such-host.invalid`. Tests that need the
browser are skipped when it is not installed.

## Support the project

PageLamp is free and will stay free. Bug reports and pull requests are welcome.

## About

PageLamp is made by **[Small Lamp Studio](https://github.com/smalllampstudio)**.

Issues and pull requests are welcome.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

This product includes software developed by UncleCode (https://x.com/unclecode) as part of the
Crawl4AI project (https://github.com/unclecode/crawl4ai).
