"""Score PageLamp by page type on WCXB (articles, forums, products, docs and more; saved HTML).

    git clone --depth 1 https://github.com/Murrough-Foley/web-content-extraction-benchmark wcxb
    python benchmarks/run_types.py wcxb dev

Use "dev" while changing the extraction rules. "test" is for a finished, committed change
only: once rules are tuned on it, its score says nothing about new pages.
Score: F1 over words, averaged over pages. Pages without a reference text are skipped.
"""
import asyncio
import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from pagelamp.core import Reader, _run_config
from run import md_to_text


def word_f1(text: str, reference: str) -> float:
    got, want = (Counter(re.findall(r"\w+", t.lower())) for t in (text, reference))
    shared = sum((got & want).values())
    return 2 * shared / (sum(got.values()) + sum(want.values())) if shared else 0.0


async def main(bench: Path, split: str) -> None:
    kinds = json.loads((bench / "metadata.json").read_text())["files"]
    scores = defaultdict(list)
    reader = Reader()
    crawler = await reader._get_http()
    for file in sorted((bench / split / "ground-truth").glob("*.json")):
        page = json.loads(file.read_text())
        url, reference = page.get("url"), page["ground_truth"].get("main_content")
        if not reference:
            continue
        html = gzip.decompress((bench / split / "html" / f"{file.stem}.html.gz").read_bytes()).decode("utf-8", "replace")
        res = await crawler.arun("raw:" + html, config=_run_config(30, browser=False, base_url=url))
        score = word_f1(md_to_text(Reader._to_page(res, "http", False, url=url, html=html).markdown), reference)
        scores[kinds[file.stem]["page_type"]].append(score)
        scores["all"].append(score)
    await reader.close()
    for kind, values in sorted(scores.items()):
        print(f"{kind:14} {len(values):5} pages  F1 {mean(values):.3f}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "dev"))
