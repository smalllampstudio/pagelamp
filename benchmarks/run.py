"""Score PageLamp on the Zyte article-extraction benchmark (181 real pages, saved HTML).

    git clone --depth 1 https://github.com/scrapinghub/article-extraction-benchmark
    python benchmarks/run.py article-extraction-benchmark
    cd article-extraction-benchmark && python evaluate.py

Writes output/pagelamp.json and output/crawl4ai_pruning.json (and output/markitdown.json
if MarkItDown is installed) next to the benchmark's own results for 30+ other tools.
No network is used: every page is read from the saved HTML.
"""
import asyncio
import gzip
import io
import json
import re
import sys
from pathlib import Path

from pagelamp.core import Reader, _run_config


def md_to_text(md: str) -> str:
    """The benchmark compares plain text, so strip Markdown syntax first (same for every tool)."""
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", md)
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    md = re.sub(r"<[^>]+>", " ", md)
    md = re.sub(r"^\s{0,3}(#{1,6}|[*+-]|\d+\.|>)\s+", "", md, flags=re.M)
    md = re.sub(r"[*_`]{1,3}", "", md)
    md = re.sub(r"^\s*[-*_]{3,}\s*$", "", md, flags=re.M)
    return re.sub(r"[ \t]+", " ", md.replace("|", " ")).strip()


async def main(bench: Path) -> None:
    truth = json.loads((bench / "ground-truth.json").read_text())
    pages = {f.name.split(".")[0]: gzip.decompress(f.read_bytes()).decode("utf-8", "replace")
             for f in sorted((bench / "html").glob("*.html.gz"))}
    reader = Reader()
    crawler = await reader._get_http()
    ours, pruning = {}, {}
    for key, html in pages.items():
        res = await crawler.arun("raw:" + html, config=_run_config(30, browser=False, base_url=truth[key].get("url")))
        ours[key] = {"articleBody": md_to_text(Reader._to_page(res, "http", False, url=truth[key].get("url"), html=html).markdown)}
        pruning[key] = {"articleBody": md_to_text(res.markdown.fit_markdown or "")}
    await reader.close()
    out = bench / "output"
    (out / "pagelamp.json").write_text(json.dumps(ours, ensure_ascii=False))
    (out / "crawl4ai_pruning.json").write_text(json.dumps(pruning, ensure_ascii=False))
    try:
        from markitdown import MarkItDown
    except ImportError:
        print("MarkItDown not installed; skipped")
    else:
        m = MarkItDown()
        md = {k: {"articleBody": md_to_text(m.convert_stream(io.BytesIO(h.encode()), file_extension=".html").text_content)}
              for k, h in pages.items()}
        (out / "markitdown.json").write_text(json.dumps(md, ensure_ascii=False))
    print(f"wrote predictions for {len(pages)} pages to {out}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
