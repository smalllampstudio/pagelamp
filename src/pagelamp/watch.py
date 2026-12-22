"""Watch pages for changes: keep the last Markdown of each page and report what changed."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .core import Reader
from .hidden import copy_label


@dataclass
class Change:
    url: str
    status: str  # "new", "same", "changed" or "failed"
    diff: str = ""
    error: str | None = None


def _normal(text: str) -> str:
    """Ignore what changes on every visit without the content changing."""
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n\n", text)
    return text.strip()


def _key(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:20]


async def check(reader: Reader, urls: list[str], store: Path, *, context: int = 2,
                max_diff_lines: int = 80, **read_kw) -> list[Change]:
    """Read each URL, compare with the copy kept in store, then keep the new copy."""
    store.mkdir(parents=True, exist_ok=True)
    index_path = store / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    results = []
    pages = await reader.read_many(urls, fresh=True, **read_kw)
    for url, page in zip(urls, pages):
        if not page.ok:
            results.append(Change(url, "failed", error=page.error))
            continue
        # Exclude the per-read id from comparison, preserving source labels.
        text = page.markdown
        if page.hidden and page.hidden.get("id"):
            label = copy_label(page.hidden)
            text = text.replace(label, label.replace(page.hidden["id"], "<id>"))
        new = _normal(text)
        path = store / f"{_key(url)}.md"
        if not path.exists():
            status, diff = "new", ""
        else:
            old = path.read_text(encoding="utf-8")
            if old == new:
                status, diff = "same", ""
            else:
                status = "changed"
                lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(),
                                                  "before", "now", n=context, lineterm=""))
                if len(lines) > max_diff_lines:
                    lines = lines[:max_diff_lines] + [f"... {len(lines) - max_diff_lines} more lines"]
                diff = "\n".join(lines)
        path.write_text(new, encoding="utf-8")
        index[url] = {"file": path.name, "checked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "status": status}
        results.append(Change(url, status, diff))
    index_path.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
    return results
