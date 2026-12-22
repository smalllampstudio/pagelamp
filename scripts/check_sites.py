"""Read a fixed list of real pages and check each still comes out whole.

Run daily by .github/workflows/sites.yml, so a change in PageLamp, Crawl4AI or a common
site layout shows up before users report it. A page fails when it cannot be read, is
shorter than its min_chars, or lacks its contains text. Usage:
    python scripts/check_sites.py [scripts/sites.json]
Prints one line per page and a Markdown summary (for the job summary); exits 1 on any
failure."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from pagelamp.core import Page, Reader, Settings


async def _read(reader, site):
    try:
        return await asyncio.wait_for(reader.read(site["url"], mode=site.get("mode", "auto")), 120)
    except asyncio.TimeoutError:
        return Page(url=site["url"], ok=False, error="took longer than 2 minutes")


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "/")


async def main(path: str) -> int:
    sites = json.loads(Path(path).read_text())
    rows, failed = [], 0
    async with Reader(Settings()) as reader:
        for site in sites:
            page = await _read(reader, site)
            if not page.ok:  # runner addresses get the odd refusal: one more try, a minute later
                await asyncio.sleep(60)
                page = await _read(reader, site)
            chars = page.total_chars or page.chars
            if not page.ok:
                why = f"could not read: {page.error}"
            elif chars < site["min_chars"]:
                why = f"only {chars} characters (expected at least {site['min_chars']})"
            elif site["contains"].lower() not in f"{page.title}\n{page.markdown}".lower():
                why = f"\"{site['contains']}\" is missing"
            else:
                why = ""
            failed += bool(why)
            rows.append(f"| {'FAIL' if why else 'ok'} | {site['url']} | {page.mode} | {chars} | {_cell(why)} |")
            print(f"{'FAIL' if why else 'ok  '} {site['url']}  {page.mode}  {chars}  {why}", flush=True)
    print("\n| | Page | Mode | Characters | Problem |\n|---|---|---|---|---|\n" + "\n".join(rows))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "scripts/sites.json")))
