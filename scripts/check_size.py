"""Fail when an installed PageLamp takes more room than promised.

    python scripts/check_size.py                  # PageLamp and every package it needs: at most 300 MB
    python scripts/check_size.py --with-browser   # the same plus the downloaded browser: at most 500 MB

Counts the files of PageLamp's own dependencies, so test tools in the same environment do not matter."""
from __future__ import annotations

import re
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

PACKAGES_MB, WITH_BROWSER_MB = 300, 500


def needed(name: str = "pagelamp") -> dict[str, int]:
    """Every package PageLamp needs on this computer, with the bytes of its installed files."""
    from packaging.requirements import Requirement

    sizes, waiting = {}, [Requirement(name)]
    while waiting:
        wanted = waiting.pop()
        key = re.sub(r"[-_.]+", "-", wanted.name).lower()
        if key in sizes and not wanted.extras:
            continue
        try:
            found = distribution(wanted.name)
        except PackageNotFoundError:
            continue
        files = {found.locate_file(f) for f in found.files or ()}
        sizes[key] = sum(Path(f).stat().st_size for f in files if Path(f).is_file())
        if key == "pagelamp":  # installed with -e, its list names a single file
            import pagelamp

            sizes[key] = max(sizes[key], sum(f.stat().st_size for f in Path(pagelamp.__file__).parent.rglob("*")
                                             if f.is_file() and f.suffix != ".pyc"))
        for line in found.requires or ():
            part = Requirement(line)
            if part.marker is None or any(part.marker.evaluate({"extra": extra}) for extra in wanted.extras or {""}):
                waiting.append(part)
    return sizes


def main(with_browser: bool) -> int:
    sizes = needed()
    total, limit = sum(sizes.values()), PACKAGES_MB
    for name, size in sorted(sizes.items(), key=lambda item: -item[1])[:10]:
        print(f"{size / 1e6:8.1f} MB  {name}")
    print(f"{total / 1e6:8.1f} MB  {len(sizes)} packages")
    if with_browser:
        from pagelamp.browser import cache_folder

        browser = sum(f.stat().st_size for f in cache_folder().rglob("*") if f.is_file())
        if not browser:
            print("no downloaded browser; run `pagelamp setup --download` first")
            return 1
        total, limit = total + browser, WITH_BROWSER_MB
        print(f"{browser / 1e6:8.1f} MB  downloaded browser\n{total / 1e6:8.1f} MB  together")
    if total > limit * 1e6:
        print(f"over the limit of {limit} MB")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main("--with-browser" in sys.argv[1:]))
