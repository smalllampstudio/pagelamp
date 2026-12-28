"""Score PageLamp on the Zyte article-extraction benchmark (181 real pages, saved HTML).

    git clone --depth 1 https://github.com/scrapinghub/article-extraction-benchmark
    python benchmarks/run.py article-extraction-benchmark
    cd article-extraction-benchmark && python evaluate.py

Writes output/pagelamp.json (and output/markitdown.json if MarkItDown is installed) next to the benchmark's own results for 30+ other tools.
No network is used: every page is read from the saved HTML.
"""
import asyncio
import gzip
import io
import json
import re
import sys
from pathlib import Path

from pagelamp.core import Reader, Want


def md_to_text(md: str) -> str:
    """The benchmark compares plain text, so strip Markdown syntax first (same for every tool)."""
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", md)
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    md = re.sub(r"<[^>]+>", " ", md)
    md = re.sub(r"^\s{0,3}(#{1,6}|[*+-]|\d+\.|>)\s+", "", md, flags=re.M)
    md = re.sub(r"[*_`]{1,3}", "", md)
    md = re.sub(r"^\s*[-*_]{3,}\s*$", "", md, flags=re.M)
    return re.sub(r"[ \t]+", " ", md.replace("|", " ")).strip()


async def read(reader: Reader, html: str, url: str | None):
    """Read saved HTML the way `pagelamp URL` reads the same page from the network."""
    return await reader._read_html(html, url or "https://example.com/", "http", Want())


async def main(bench: Path) -> None:
    truth = json.loads((bench / "ground-truth.json").read_text())
    pages = {f.name.split(".")[0]: gzip.decompress(f.read_bytes()).decode("utf-8", "replace")
             for f in sorted((bench / "html").glob("*.html.gz"))}
    reader = Reader()
    ours = {}
    for key, html in pages.items():
        ours[key] = {"articleBody": md_to_text((await read(reader, html, truth[key].get("url"))).markdown)}
    await reader.close()
    out = bench / "output"
    (out / "pagelamp.json").write_text(json.dumps(ours, ensure_ascii=False))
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
