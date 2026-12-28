"""Find your way in a long page: its headings as an outline, and the text under one of them."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_ATX = re.compile(r" {0,3}(#{1,6})[ \t]+(.*)")
_FENCE = re.compile(r"((?:[ \t]*>)*)[ \t]*(?:[-*+][ \t]+|\d{1,9}[.)][ \t]+)?(`{3,}|~{3,})(.*)")
_UNDERLINE = re.compile(r" {0,3}(=+|-+)[ \t]*$")
# A line that cannot be the text of an underlined heading: a list, quote, table, heading or indented code.
_NOT_A_TITLE = re.compile(r"\s*$| {4}|\t| {0,3}(?:[-*+>|]|\d{1,9}[.)] |#{1,6}(?:\s|$)|(?:[-*_] *){3,}$|`{3}|~{3})")
_FRONT_MATTER = re.compile(r"[\w.-]+[ \t]*:")
_PAGE_MARK = re.compile(r"<!-- page \d+ -->")  # of a PDF, see pdf.py
MAX_TITLE = 1000  # characters of a heading line that are looked at
MAX_OUTLINE = 6000  # characters; a longer outline leaves out its deepest headings


class NoSuchSection(LookupError):
    """The section asked for is not on the page, or the name fits several."""


@dataclass(frozen=True)
class Section:
    number: int  # as shown in the outline; 0 is the text before the first heading
    title: str
    depth: int  # how far it is nested, counted from 0
    start: int  # where it begins in the Markdown
    end: int  # where the next heading of the same or a higher level begins

    @property
    def chars(self) -> int:
        return self.end - self.start


def _plain(title: str) -> str:
    """A heading as a reader sees it: no link addresses, code ticks, emphasis, or signs that
    only mark a link to the heading."""
    from .core import drop_link_targets

    title = title.strip()
    if len(title) > MAX_TITLE:  # not a heading somebody wrote; keep the clean-up below cheap
        title = title[:200] + "…"
    title = drop_link_targets(re.sub(r"[ \t]+#+$", "", title))
    parts = re.split(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", title)  # text, ticks, code, text, ...
    for i in range(0, len(parts), 3):
        text = re.sub(r"(?<!\\)(\*\*|__)(?=\S)(.{1,200}?)(?<=[^\s\\])\1", r"\2", parts[i])
        text = re.sub(r"(?<![\w*\\])([*_])(?=\S)(.{1,200}?)(?<=[^\s\\])\1(?![\w*])", r"\2", text)
        parts[i] = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)
    title = "".join(part for i, part in enumerate(parts) if i % 3 != 1)
    return " ".join(title.strip("§¶ \t").split())


def _headings(text: str, underlined: bool) -> list[tuple[int, int, str]]:
    """(offset, level, title) of every heading outside code blocks. Headings underlined with
    === or --- count only in Markdown somebody wrote; PageLamp's own never has them."""
    lines = text.split("\n")
    starts, at = [], 0
    for line in lines:
        starts.append(at)
        at += len(line) + 1
    lines = [line.rstrip("\r") for line in lines]
    out: list[tuple[int, int, str]] = []
    i, n = 0, len(lines)
    if lines[0].rstrip() == "---" and n > 1 and _FRONT_MATTER.match(lines[1]):
        for j in range(1, min(n, 200)):
            if lines[j].rstrip() in ("---", "..."):
                i = j + 1
                break
    closed_before = _closing_fences(lines)
    comments_close = True
    while i < n:
        line = lines[i]
        if i in closed_before:
            i = closed_before[i] + 1
            continue
        if comments_close and re.match(r" {0,3}<!--", line) and "-->" not in line:
            end = next((j for j in range(i + 1, n) if "-->" in lines[j]), None)
            if end is None:
                comments_close = False
            else:
                i = end + 1
                continue
        m = _ATX.match(line)
        if m:
            title = _plain(m.group(2))
            if title and set(title) != {"#"}:
                out.append((starts[i], len(m.group(1)), title))
        elif underlined and i and (m := _UNDERLINE.match(line)) and not _NOT_A_TITLE.match(lines[i - 1]) \
                and (i == 1 or not lines[i - 2].strip()):
            title = _plain(lines[i - 1])
            if title:
                out.append((starts[i - 1], 1 if m.group(1)[0] == "=" else 2, title))
        i += 1
    return out


def _closing_fences(lines: list[str]) -> dict[int, int]:
    """Opening line of each code block -> its closing line. A fence that nothing closes is
    left out, so that a stray one does not hide the rest of the page."""
    out: dict[int, int] = {}
    # For each fence character, the closing candidates still ahead, found once from the end.
    closers = []
    for i, line in enumerate(lines):
        m = re.fullmatch(r"(?:[ \t]*>)*[ \t]*(`{3,}|~{3,})[ \t]*", line)
        if m:
            closers.append((i, m.group(1)))
    i, k, n = 0, 0, len(lines)
    longest_ahead = _longest_after(closers)
    while i < n:
        m = _FENCE.match(lines[i])
        if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
            i += 1
            continue
        mark = m.group(2)
        while k < len(closers) and closers[k][0] <= i:
            k += 1
        if k >= len(closers) or longest_ahead[k][mark[0]] < len(mark):
            i += 1
            continue
        j = k
        while not (closers[j][1][0] == mark[0] and len(closers[j][1]) >= len(mark)):
            j += 1
        out[i] = closers[j][0]
        i = closers[j][0] + 1
    return out


def _longest_after(closers: list[tuple[int, str]]) -> list[dict[str, int]]:
    out, best = [], {"`": 0, "~": 0}
    for _, mark in reversed(closers):
        best = dict(best, **{mark[0]: max(best[mark[0]], len(mark))})
        out.append(best)
    return out[::-1]


def find_sections(text: str, underlined: bool = False) -> list[Section]:
    """Every heading with the text it covers, in page order."""
    found = _headings(text, underlined)
    out: list[Section] = []
    first = found[0][0] if found else len(text)
    before = text[:first].strip()
    if before and not _PAGE_MARK.fullmatch(before):
        out.append(Section(0, "(text before the first heading)", 0, 0, first))
    ends = [len(text)] * len(found)
    depths = []
    open_: list[int] = []
    for i, (start, level, _) in enumerate(found):
        while open_ and found[open_[-1]][1] >= level:
            ends[open_.pop()] = start
        depths.append(len(open_))
        open_.append(i)
    for i, (start, _, title) in enumerate(found):
        out.append(Section(i + 1, title, depths[i], start, ends[i]))
    return out


def parents(sections: list[Section], of: Section) -> list[Section]:
    """The headings a section sits under, outermost first."""
    return [s for s in sections if s.number and s.number < of.number and s.start < of.start < s.end]


def path_of(sections: list[Section], of: Section) -> str:
    return " > ".join(s.title for s in [*parents(sections, of), of])


def inside(sections: list[Section], of: Section) -> list[Section]:
    """A section and every heading in it."""
    return [s for s in sections if of.start <= s.start < of.end]


_SAME = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "‐": "-", "‑": "-", "–": "-", "—": "-", "−": "-"})


# Chinese, Japanese, Thai and their neighbours write words without spaces, so a word may begin
# or end anywhere in them. Korean has spaces but joins endings to its words.
_NO_SPACES = ("\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3040-\u30ff"
              "\u3130-\u318f\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff")
_LETTER = rf"[^\W{_NO_SPACES}]"


def _as_words(pattern: str, key: str) -> str:
    """The pattern for these words, not matching inside a longer word or number."""
    before = after = ""
    if key[0].isdigit():
        before = r"(?<![\d.])"  # "1.10.0" is in "v1.10.0", "2.0" is not in "3.2.0"
    elif re.match(_LETTER, key[0]):
        before = rf"(?<!{_LETTER})"
    if key[-1].isdigit():
        after = rf"(?!\.?\d)(?!{_LETTER})"
    elif re.match(_LETTER, key[-1]):
        after = rf"(?!{_LETTER})"
    if re.search(r"(?:^|\W)[a-z]$", key, re.IGNORECASE):
        after += r"(?![+#])"  # C, C++ and C# are three names
    return before + pattern + after


def _name(title: str) -> str:
    """A title for comparing: case, spacing and the style of quotes and dashes don't count."""
    return " ".join(unicodedata.normalize("NFKC", title).translate(_SAME).casefold().split())


def _listed_as(sections: list[Section], wanted: str) -> Section | None:
    """A section given the way PageLamp shows it: "12", "12. Usage (1,204)" or "Guide > Usage"."""
    m = re.fullmatch(r"#?(\d{1,6})(?:\.?|\.\s+(.+?)(?:\s+\([\d,]+(?:; .*)?\))?)", wanted)
    if m:
        for s in sections:
            if s.number == int(m.group(1)) and (not m.group(2) or _name(_short(s.title)) == _name(m.group(2))):
                return s
    if " > " in wanted:
        path = _name(wanted)
        full = [s for s in sections if s.number and path.endswith("> " + _name(s.title))
                and (" > " + _name(path_of(sections, s))).endswith(" > " + path)]
        if full:
            return _only(sections, full, wanted)
    return None


def pick_section(sections: list[Section], wanted: str, text: str = "") -> Section:
    """The section with this number or name. An exact name wins over a part of one; a part
    that fits several headings is an error that lists them. With the page's text, the error
    for an unknown name says where the words are."""
    wanted = wanted.strip()
    if not any(s.number for s in sections):
        raise NoSuchSection("this page has no headings, so it cannot be read by section")
    if listed := _listed_as(sections, wanted):
        return listed
    names = [(s, _name(s.title)) for s in sections if s.number]
    bare = re.sub(r"^#{1,6}\s+|\s+\([\d,]+\)$", "", wanted)
    for key in dict.fromkeys(filter(None, (_name(wanted), _name(bare), _name(_plain(bare))))):
        found = [s for s, name in names if name == key]
        if found:
            return _only(sections, found, wanted)
    key = _name(re.sub(r"`|\*\*", "", bare))
    near: list[Section] = []
    if key:
        word = re.compile(_as_words(re.escape(key), key))
        found = [s for s, name in names if word.search(name)]
        if found:
            return _only(sections, found, wanted)
        near = [s for s, name in names if len(key) > 2 and key in name][:4]
    # Part of a word is too little to go by: "set" is in "OFFSET".
    close = "; close: " + ", ".join(f"{s.number} ({_short(s.title, 60)})" for s in near) if near else ""
    raise NoSuchSection(f"no section is called \"{_short(wanted)}\"" + close + _where(sections, bare, text))


def _only(sections: list[Section], found: list[Section], wanted: str) -> Section:
    if len(found) == 1:
        return found[0]
    shown = ", ".join(f"{s.number} ({_short(path_of(sections, s))})" for s in found[:12])
    more = f" and {len(found) - 12} more" if len(found) > 12 else ""
    raise NoSuchSection(f"{len(found)} sections fit \"{_short(wanted)}\"; ask for one by number: {shown}{more}")


def _where(sections: list[Section], wanted: str, text: str) -> str:
    """Where the words of an unknown name are in the text: option lists and terms have no headings."""
    words = wanted.split()
    if not text or not words or len(wanted) < 3 or len(wanted) > 100:
        return ""
    # In the text a sign may have a backslash before it, and words may be in code or bold.
    def sign(c: str) -> str:
        same = {k for k, v in _SAME.items() if v == _SAME.get(ord(c), c)} | {ord(_SAME.get(ord(c), c))}
        return r"\\?[" + "".join(re.escape(chr(k)) for k in sorted(same)) + "]"

    pattern = r"[`*_]{0,3}\s+[`*_]{0,3}".join("".join(c if c.isalnum() else sign(c) for c in w) for w in words)
    pattern = _as_words(pattern, wanted)
    places: dict[int, tuple[bool, int, Section]] = {}
    at = 0
    for m in re.finditer(pattern, text, re.IGNORECASE):
        while at + 1 < len(sections) and sections[at + 1].start <= m.start():
            at += 1
        line = text.rfind("\n", 0, m.start()) + 1
        # A line that begins with the words is where a term or an option is explained.
        rank = (not re.fullmatch(r"[\W_]*", text[line:m.start()]), line, sections[at])
        if at not in places or rank[0] < places[at][0]:
            places[at] = rank
    if not places:
        return ", and these exact words are not in its text"
    best = sorted(places.values(), key=lambda p: p[:2])[:4]
    shown = []
    for _, line, s in best:
        body = s.start + len(text[s.start:s.end]) - len(text[s.start:s.end].lstrip())
        offset = max(0, line - body)
        shown.append(f"{s.number} ({_short(s.title, 60)})" + (f" at start={offset}" if offset > 1000 else ""))
    more = f" and {len(places) - len(best)} more" if len(places) > len(best) else ""
    return "; the words are in section " + ", ".join(shown) + more


def _short(text: str, limit: int = 120) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def outline_text(sections: list[Section], limit: int = MAX_OUTLINE) -> str:
    """The headings as an indented list, each with its number and its length in characters.
    When the list is long, the deepest headings are only counted."""
    if not sections:
        return ""
    top = min(s.depth for s in sections)
    deepest = max(s.depth for s in sections)
    while True:
        lines = []
        for i, s in enumerate(sections):
            if s.depth > deepest:
                continue
            size = f"{s.chars:,}"
            if s.depth == deepest:
                hidden = 0
                for t in sections[i + 1:]:
                    if t.start >= s.end:
                        break
                    hidden += 1
                if hidden:
                    size += f"; {hidden} more heading{'s' if hidden > 1 else ''} inside"
            lines.append(f"{'  ' * (s.depth - top)}{s.number}. {_short(s.title)} ({size})")
        text = "\n".join(lines)
        if len(text) <= limit or deepest <= top + 1 or len(lines) < 2:
            return text
        deepest -= 1
