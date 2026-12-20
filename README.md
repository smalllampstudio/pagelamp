# PageLamp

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
- PageLamp lowers its own CPU priority, so renders, builds and tests come first.
- It reads robots.txt and skips pages the site asks bots not to read. It
  waits a second between requests to the same site and names itself in the User-Agent.
- If a site shows a CAPTCHA or a "checking your browser" page, PageLamp
  stops and tells you. It does not try to get past those checks.
- You can use it as a command, an MCP server for Claude, Cursor and other MCP clients, and a
  small HTTP API on localhost.

Python 3.10+ · tested on macOS · Apache-2.0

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
pagelamp URL --mode http                          # never open a browser
```

`--json` gives `url`, `ok`, `title`, `mode` (`http` or `browser`), `status`, `chars`,
`truncated`, `markdown` and `error`.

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

It adds two tools:

| Tool | What it does |
|---|---|
| `read_page(url, mode, full_page, max_chars)` | One page as Markdown. Long pages are cut at 40,000 characters by default. |
| `read_pages(urls, mode, max_chars_each)` | Up to 10 pages in one call, 15,000 characters each by default. |

When a page is refused (robots.txt, a CAPTCHA, a rate limit), the tool says so in plain words, so
the assistant moves on to another source instead of retrying.

## Local HTTP API

```bash
pagelamp serve                    # http://127.0.0.1:8787
curl "http://127.0.0.1:8787/read?url=https://example.com"
curl "http://127.0.0.1:8787/read?url=https://example.com&format=md"
curl -X POST http://127.0.0.1:8787/read -H 'Content-Type: application/json' \
     -d '{"url": "https://example.com", "max_chars": 20000}'
```

`/read` takes `url`, `mode`, `full_page`, `max_chars`, `timeout` and `format` (`json` or `md`).
It answers 200 when the page was read and 502 when it was not. `/health` reports whether the
browser is open. It listens on 127.0.0.1 only. Put it behind your own authentication before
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

`Settings` changes the limits: `max_browser_pages`, `browser_idle_seconds`, `per_host_delay`,
`respect_robots` and `user_agent`.

## What it will not do

PageLamp reads public pages the way a careful person with a browser would. It has no CAPTCHA
solving, no fingerprint spoofing and no proxy rotation, and those will not be added. Use
`--ignore-robots` only on sites you run yourself.

## How it compares

| | PageLamp | Hosted scraping APIs | Crawl4AI on its own |
|---|---|---|---|
| Cost per page | none | paid credits | none |
| Runs on | your machine | their servers | your machine |
| Opens a browser | only when the page needs JavaScript | n/a | yes, by default |
| robots.txt | read by default | varies | off by default |

PageLamp is a small layer on top of [Crawl4AI](https://github.com/unclecode/crawl4ai), which does
the fetching and the HTML-to-Markdown work. If you need crawling across many pages, structured
extraction or LLM-based filtering, use Crawl4AI directly.

## Development

```bash
git clone https://github.com/smalllampstudio/pagelamp && cd pagelamp
uv venv && uv pip install -e ".[test]"
pagelamp setup
pytest
```

The tests serve their own pages from localhost and never touch the internet. Tests that need the
browser are skipped when it is not installed.

## Support the project

PageLamp is free and will stay free. If it saves you money or time, you can support it through
the Sponsor button at the top of this page. It pays for the time spent on fixes and updates.

## About

PageLamp is made by **[Small Lamp Studio](https://github.com/smalllampstudio)**, a small studio
that makes iPhone apps, including **[MeltTime: Kids Visual Timer](https://apps.apple.com/app/id6843288804)**,
a visual timer for kids' routines, designed for ADHD. We also publish
[MeltDial](https://github.com/smalllampstudio/MeltDial), the SwiftUI countdown dial behind it.

Issues and pull requests are welcome.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

This product includes software developed by UncleCode (https://x.com/unclecode) as part of the
Crawl4AI project (https://github.com/unclecode/crawl4ai).
