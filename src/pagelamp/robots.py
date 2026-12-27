"""robots.txt as RFC 9309 describes it, the same on every Python version.

urllib.robotparser learned about "*" and "$" in rules only in late releases of Python."""
from __future__ import annotations

import re
from urllib.parse import quote, unquote, urlsplit


def _plain(path: str) -> str:
    """One way to write each address: /%7Ejoe and /~joe are the same, /a%2Fb and /a/b are not."""
    path = re.sub(r"%(2[fF]|2[aA]|24|3[fF])", lambda m: "%25" + m.group(1).upper(), path)
    return quote(unquote(path, errors="surrogateescape"), safe="/*$?=&;:@!+,~()'%", errors="surrogateescape")


def _fits(rule: str, path: str) -> bool:
    """Whether a rule covers a path. Takes each piece between two "*" at the first place it is found, so a
    rule with many of them costs no more than one with few."""
    end = rule.endswith("$")
    first, *rest = (rule[:-1] if end else rule).split("*")
    if not path.startswith(first):
        return False
    at = len(first)
    if not rest:
        return not end or at == len(path)
    last = rest.pop() if end else ""
    for piece in rest:
        found = path.find(piece, at)
        if found < 0:
            return False
        at = found + len(piece)
    return path.endswith(last) and len(path) - len(last) >= at


class Robots:
    """What one robots.txt lets a reader with this name fetch."""

    def __init__(self, text: str, name: str) -> None:
        groups: dict[str, list[tuple[int, bool, str]]] = {}
        names: list[str] = []
        open_ = False  # several User-agent lines in a row share the rules that follow
        for line in text.lstrip("\ufeff").splitlines():
            key, colon, value = line.partition("#")[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not colon:
                continue
            if key == "user-agent":
                if not open_:
                    names = []
                token = value if value == "*" else re.match(r"[A-Za-z_-]*", value).group().lower()
                names.append(token)
                groups.setdefault(token, [])
                open_ = True
            elif key in ("allow", "disallow"):
                open_ = False
                if value:
                    for token in names:
                        groups[token].append((len(value), key == "allow", _plain(value)))
        own = re.match(r"[A-Za-z_-]*", name).group().lower()
        rules = groups[own] if own and own in groups else groups.get("*", [])
        self._rules = sorted(rules, key=lambda rule: rule[:2], reverse=True)  # the longest rule counts, then "allow"

    def allows(self, url: str) -> bool:
        parts = urlsplit(url)
        path = _plain((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        if path == "/robots.txt":
            return True
        return next((allow for _, allow, rule in self._rules if _fits(rule, path)), True)
