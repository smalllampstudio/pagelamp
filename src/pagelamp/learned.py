"""Which pieces of a page are its content, judged by a small model instead of by rules.

The page is cut into pieces: runs of text in one block. Every piece gets numbers (its length, its
links, its place, what the boxes around it hold, what the rules in regions.py and the article
reader made of it) and its words (names of classes, first words). Two small word models and two
sets of decision trees turn them into the chance that the piece is content. They were trained with
tools/train_reader.py on pages that people marked by hand (WebMainBench, Apache-2.0) and on the
development pages of WCXB (CC BY 4.0), and run with NumPy.
"""
from __future__ import annotations

import math
import re
import zlib
from collections import Counter
from functools import lru_cache
from importlib.resources import files

BLOCKS = frozenset(
    "div p li section article header footer aside nav ul ol table tr td th dt dd dl form body main h1 h2 h3 h4 h5 h6 pre "
    "figure figcaption blockquote caption details summary fieldset address center hr option legend thead tbody tfoot "
    "dialog menu".split())
SLOTS = 1 << 18  # places for words in a word model
MOST = 20_000  # pieces; a page with more is left to the rules
CARE = 1.15  # above 1, a lost piece counts for more than one too many
UNSURE = .75  # when the model expects to have less than this share of the content, it takes more
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
_KINDS = {k: i for i, k in enumerate("h1 h2 h3 h4 h5 h6 p li tr td pre blockquote div section a button label figcaption dt dd caption article form option".split())}
_AROUND = {k: i for i, k in enumerate("nav header footer aside main article form table ul ol figure section blockquote details dialog".split())}
_ROLES = {"navigation": 0, "banner": 1, "contentinfo": 2, "complementary": 3, "main": 4, "article": 5, "search": 6, "dialog": 7,
          "listitem": 8, "menu": 9, "menuitem": 9, "tabpanel": 10, "button": 11}
_WORD = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0e00-\u0e7f]|[^\W_]+(?:['’][^\W_]+)?")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_END = re.compile(r"[.!?…。！？][\"'”’)\]]*$")
_STOP = re.compile(r"[.!?。！？](?:\s|$)|[。！？]")
_COMMA = re.compile(r"[,;:，、；：]")
_DATE = re.compile(r"\b(?:19|20)\d\d\b|\b\d{1,2}[:/.]\d\d\b|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.I)
_MONEY = re.compile(r"[$€£¥₹₽₩]\s?\d|\d\s?(?:[€₽₩]|kr\b|zł|usd|eur)", re.I)
_NAME = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[\u3400-\u9fff]+")
_UNSEEN = re.compile(r"display\s*:\s*none")


class Piece:
    """A run of text in one block. places: the strings it is made of, as (element, after it?, the element that holds it)."""
    __slots__ = ("el", "places", "text", "size", "linked", "tag")

    def __init__(self, el):
        self.el, self.tag, self.places, self.text, self.size, self.linked = el, el.tag, [], [], 0, 0


def words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def sentences(text: str) -> int:
    return len(_STOP.findall(text))


def cut(body) -> list[Piece]:
    """The pieces of a page in their order. A row of a table with simple cells is one piece, and so is a block of code."""
    simple = {row for row in body.iter("tr") if not any(d.tag in BLOCKS for cell in row for d in cell.iterdescendants())}
    out: list[Piece] = []
    now = None

    def add(el, after: bool, holder, text, block, link: bool) -> None:
        nonlocal now
        if text and not text.isspace():
            if now is None or now.el is not block:
                now = Piece(block)
                out.append(now)
            now.places.append((el, after, holder))
            now.text.append(text)
            if link:
                now.linked += len("".join(text.split()))

    def opens(el, block) -> bool:
        return el.tag in BLOCKS and block.tag != "pre" and not (el.tag in ("td", "th") and el.getparent() in simple)

    todo = [(body, False, body, False)]
    while todo:
        el, left, block, link = todo.pop()
        if left:
            if opens(el, block):
                now = None
            add(el, True, el.getparent(), el.tail, block, link)
            continue
        if el is not body:
            todo.append((el, True, block, link))
        if not isinstance(el.tag, str):
            continue
        if el is not body and opens(el, block):
            block, now = el, None
        link = link or el.tag in ("a", "button")
        add(el, False, el, el.text, block, link)
        todo.extend((child, False, block, link) for child in reversed(el))
    for p in out:
        p.text = " ".join(" ".join(p.text).split())
        p.size = len("".join(p.text.split()))
    return out


def _place(word: str) -> int:
    return zlib.crc32(word.encode("utf-8", "surrogatepass")) & SLOTS - 1


def _heads(pieces: list[Piece]) -> list[Piece | None]:
    out, last = [], None
    for p in pieces:
        out.append(last)
        if p.tag in _HEADINGS:
            last = p
    return out


def named(pieces: list[Piece]) -> tuple[list, list]:
    """For each piece the places of the names around it, and of its first words, in the two word models."""
    known: dict = {}

    def names(el) -> list[str]:
        got = known.get(el)
        if got is None:
            text = f"{el.get('class') or ''} {el.get('id') or ''}"
            parts = [t.lower() for t in _NAME.findall(" ".join(w for w in text.split() if ":" not in w and "[" not in w)[:300])][:24]
            got = known[el] = [el.tag, *parts, *(f"{a}_{b}" for a, b in zip(parts, parts[1:]))]
        return got

    around, own = [], []
    above: dict = {}
    for p, head in zip(pieces, _heads(pieces)):
        found = above.get(p.el)
        if found is None:
            found, el, level = set(), p.el, 0
            while el is not None and el.tag not in ("body", "html") and level < 15:
                near = "0" if level == 0 else "1" if level < 3 else "2"
                for name in names(el):
                    found.add(_place(near + name))
                    if level:
                        found.add(_place("*" + name))
                el, level = el.getparent(), level + 1
            above[p.el] = found
        inside = {_place("i" + name) for el, after, _ in p.places[:3] if not after and el is not p.el for name in names(el)}
        around.append(sorted(found | inside))
        said = ["0" if w.isdigit() else w for w in words(p.text[:400])]
        first = said[:14]
        got = {_place("w" + w) for w in first} | {_place(f"b{a} {b}") for a, b in zip(first, first[1:])} | {_place("e" + w) for w in said[-3:]}
        if said:
            got.add(_place("f" + said[0]))
        if len(said) <= 6:
            got.add(_place("=" + " ".join(said)))
        if head is not None:
            title = words(head.text[:120])[:8]
            got |= {_place("h" + w) for w in title} | {_place(f"hb{a} {b}") for a, b in zip(title, title[1:])}
        own.append(sorted(got))
    return around, own


class Look:
    """The pieces of a page and what can be measured on them, before the rules change it."""

    def __init__(self, body, title: str, covered=None):
        self.pieces, self.title = cut(body), title
        self.unseen = _under(self.pieces, body, covered) if covered else set()  # the elements in parts that are not shown
        spans = _spans(self.pieces, body)
        rows: dict = {}
        for el, (first, last) in spans.items():
            if last - first > 1 and el.tag not in ("tr", "td", "th", "tbody", "thead"):
                rows.setdefault((el.getparent(), el.tag, el.get("class")), []).append((first, last))
        # the pieces of parts that stand in a row and look the same; without a name for their look it takes more of them
        self.rows = [row for (_, tag, name), row in rows.items() if len(row) > (1 if name or tag in ("li", "article", "details") else 4)]
        # the pieces of every list and table: from, to
        self.lists = sorted((span for el, span in spans.items() if el.tag in ("table", "ul", "ol", "dl")),
                            key=lambda span: span[0] - span[1], reverse=True)  # small ones first
        self.numbers, self.boxes = _measure(body, self.pieces, title) if 0 < len(self.pieces) <= MOST else ([], [])

    def table(self, kept: set, article: str):
        """All numbers of all pieces. kept: the elements that the rules kept. article: the text of the article reader."""
        import numpy as np

        text = f" {' '.join(words(article))} "
        rows, size, by_rules = [], sum(p.size for p in self.pieces) or 1, 0.0
        for p in self.pieces:
            said = words(p.text)
            share = sum(holder in kept for _, _, holder in p.places) / len(p.places)
            by_rules += share * p.size
            rows.append((share, " ".join(said[:12]) in text if said else 0, " ".join(said[-12:]) in text if said else 0, len(said)))
        page = np.tile(np.array([min(len(text) / size, 3), by_rules / size], np.float32), (len(rows), 1))
        return np.hstack([np.array(self.numbers, np.float32), np.array(rows, np.float32), page])


def _under(pieces: list[Piece], body, is_so) -> set:
    known = {body: False}

    def above(el) -> bool:
        path = []
        while el is not None and el not in known:
            path.append(el)
            el = el.getparent()
        found = known.get(el, False)
        for one in reversed(path):
            found = known[one] = found or is_so(one)
        return found

    return {holder for p in pieces for _, _, holder in p.places if above(holder)}


def _spans(pieces: list[Piece], body) -> dict:
    """For every element the pieces in it: from, to."""
    spans: dict = {}
    for i, p in enumerate(pieces):
        el = p.el
        while el is not None and el is not body:
            spans[el] = (spans.get(el, (i, i))[0], i + 1)
            el = el.getparent()
    return spans


def _measure(body, pieces: list[Piece], title: str) -> tuple[list, list]:
    many = len(pieces)
    size: dict = {}
    linked: dict = {}
    count: dict = {}
    prose: dict = {}
    marks: dict = {}
    first: dict = {}
    last: dict = {}
    for i, p in enumerate(pieces):
        long = p.size if p.size >= 60 and p.linked < .5 * p.size else 0
        signs = len(_STOP.findall(p.text)) + len(_COMMA.findall(p.text))
        el = p.el
        while el is not None:
            size[el] = size.get(el, 0) + p.size
            linked[el] = linked.get(el, 0) + p.linked
            count[el] = count.get(el, 0) + 1
            prose[el] = prose.get(el, 0) + long
            marks[el] = marks.get(el, 0) + signs
            first.setdefault(el, i)
            last[el] = i
            if el is body:
                break
            el = el.getparent()
    total, all_prose = size.get(body, 1) or 1, prose.get(body, 0) or 1
    core = body  # the box that holds the running text: from the outside in, while one box has most of it
    while True:
        best = max((c for c in core if c in prose), key=prose.__getitem__, default=None)
        if best is None or not prose[core] or prose[best] < .6 * prose[core]:
            break
        core = best
    title_words = set(words(title))
    said: dict = {}
    for p in pieces:
        said[p.text] = said.get(p.text, 0) + 1
    titles = [i for i, p in enumerate(pieces) if p.tag == "h1"]
    main = next((i for i in titles if len(title_words & set(words(pieces[i].text))) > 1), titles[0] if titles else -1)
    long = [i for i, p in enumerate(pieces) if p.size >= 100 and p.linked < .3 * p.size]
    from_, to = (long[0], long[-1]) if long else (-1, -1)
    alike: dict = {}

    def twins(el) -> tuple[int, int, int]:
        """How many parts beside this one have its tag and class, its place, and how many parts there are."""
        got = alike.get(el)
        if got is None:
            up = el.getparent()
            if up is None or el is body:
                return 0, 0, 0
            beside = list(up)
            many = Counter((c.tag, c.get("class")) for c in beside)
            for at, one in enumerate(beside):
                alike[one] = (many[one.tag, one.get("class")] if len(beside) < 400 else len(beside), at, len(beside))
            got = alike[el]
        return got

    about: dict = {}

    def around(el) -> list:
        got = about.get(el)
        if got is None:
            tags, roles, unseen, in_core, marked = [0] * len(_AROUND), [0] * 12, 0, 0, 0
            up, level = el, 0
            while up is not None:
                at = _AROUND.get(up.tag)
                if at is not None and not tags[at]:
                    tags[at] = level + 1
                role = _ROLES.get(up.get("role") or "")
                if role is not None:
                    roles[role] = 1
                if up.get("hidden") is not None or up.get("aria-hidden") == "true" or _UNSEEN.search(up.get("style") or ""):
                    unseen = 1
                prop = up.get("itemprop")
                if prop:
                    marked = 1 if "articleBody" in prop or "description" in prop else marked or 2
                if up is core:
                    in_core = level + 1
                level += 1
                up = up.getparent() if up is not body else None
            got = about[el] = [*tags, *roles, level, unseen, in_core, marked, *twins(el)]
        return got

    boxes: dict = {}

    def larger(el) -> tuple[list, list]:
        """Of the five nearest boxes that hold more and more pieces: what is in them, and which pieces."""
        got = boxes.get(el)
        if got is None:
            row, spans, up, before = [], [], el, None
            while up is not None and len(spans) < 5:
                if before is None or count[up] != count[before]:
                    all_ = size[up] or 1
                    row += (size[up] / total, linked[up] / all_, math.log1p(count[up]), size[up] / count[up], prose[up] / all_,
                            prose[up] / all_prose, marks[up] / all_ * 100, twins(up)[0])
                    spans.append((first[up], last[up] + 1))
                before = up
                up = up.getparent() if up is not body else None
            got = boxes[el] = (row + [-1] * (40 - len(row)), spans + [(-1, -1)] * (5 - len(spans)))
        return got

    own = []
    for p in pieces:
        text, letters, said_words = p.text, p.size or 1, words(p.text)
        n = len(said_words) or 1
        own.append((
            letters, n, p.linked / letters, sum(map(str.isdigit, text)) / letters, sum(map(str.isupper, text)) / letters,
            len(_STOP.findall(text)), len(_COMMA.findall(text)), bool(_END.search(text)), bool(_DATE.search(text)), bool(_MONEY.search(text)),
            letters / n, "©" in text or "copyright" in text.lower(), said[text], len(title_words & set(said_words)) / n,
            text.endswith(":"), text.endswith("?"), "|" in text or "·" in text or "»" in text, bool(_CJK.search(text)), len(p.places)))
    kinds = [_KINDS.get(p.tag, len(_KINDS)) for p in pieces]
    rows, spans, sofar = [], [], 0
    for i, (p, head) in enumerate(zip(pieces, _heads(pieces))):
        sofar += p.size
        boxed, held = larger(p.el)
        row = [*own[i], kinds[i], kinds[i] < 6, *around(p.el), *boxed,
               i, many, i / many, sofar / total, total, all_prose, i - main if main >= 0 else -999, main >= 0, i - from_, i - to, from_ <= i <= to]
        for j in (i - 3, i - 2, i - 1, i + 1, i + 2, i + 3):
            row += (own[j][0], own[j][2], kinds[j], own[j][5]) if 0 <= j < many else (-1, -1, -1, -1)
        row += (len(head.text), int(head.tag[1])) if head is not None else (-1, -1)
        rows.append(row)
        spans.append(held)
    return rows, spans


def beside(np, values, steps: tuple[int, ...]):
    """The values of the pieces so many places before and after each one; -9 where there is none."""
    many = len(values)
    out = np.full((many, len(steps)), -9, np.float32)
    for k, step in enumerate(steps):
        if abs(step) < many:
            if step < 0:
                out[-step:, k] = values[:step]
            else:
                out[:many - step, k] = values[step:]
    return out


def in_boxes(np, values, sizes, boxes):
    """The mean of the values in the five boxes around each piece and on the whole page; long pieces count for more."""
    weight = np.minimum(sizes, 400).astype(np.float64)
    sums, weights = np.r_[0, np.cumsum(values * weight)], np.r_[0, np.cumsum(weight)]
    start, end = boxes[:, :, 0], boxes[:, :, 1]
    there = start >= 0
    a, b = np.where(there, start, 0), np.where(there, end, 0)
    inside = np.where(there, (sums[b] - sums[a]) / np.maximum(weights[b] - weights[a], 1), -9)
    return np.hstack([inside, np.full((len(values), 1), sums[-1] / max(weights[-1], 1))]).astype(np.float32)


def with_words(np, table, by_name, by_word, sizes, boxes):
    """The numbers for the first set of trees."""
    return np.hstack([table, by_name[:, None], by_word[:, None], beside(np, by_name, (-2, -1, 1, 2)), beside(np, by_word, (-2, -1, 1, 2)),
                      in_boxes(np, by_name, sizes, boxes), in_boxes(np, by_word, sizes, boxes)]).astype(np.float32)


def with_neighbours(np, table, chance, sizes, boxes):
    """The numbers for the second set of trees, which also sees what the first made of the pieces around."""
    return np.hstack([table, chance[:, None], beside(np, chance, (-5, -4, -3, -2, -1, 1, 2, 3, 4, 5)),
                      in_boxes(np, chance, sizes, boxes), in_boxes(np, 4 * (chance - .5) ** 2, sizes, boxes)]).astype(np.float32)


def of_page(np, look: Look, chances, kept: set, article: str):
    """What the chances of the pieces say about the page as a whole, in one row."""
    chances = np.array(chances, np.float64)
    many = np.array([len(words(p.text)) for p in look.pieces], np.float64)
    size, linked = np.array([p.size for p in look.pieces], np.float64), np.array([p.linked for p in look.pieces], np.float64)
    ends = np.array([len(_STOP.findall(p.text)) for p in look.pieces], np.float64)
    ruled = np.array([any(holder in kept for _, _, holder in p.places) for p in look.pieces])
    taken = choose(np, chances, many)
    likely = chances > .5

    def mean(which) -> float:
        return (chances * many)[which].sum() / max(many[which].sum(), 1)

    return np.array([[
        (chances * many).sum(), many.sum(), (chances * many).sum() / max(many.sum(), 1), chances.max(), np.sort(chances)[-5:].mean(),
        likely.sum(), many[likely].sum(), many[chances > .8].sum(), (many * likely).max(), (chances * ends).sum(), ends.sum(),
        many[taken].sum(), mean(taken), linked[taken].sum() / max(size[taken].sum(), 1), many[ruled].sum(), mean(ruled),
        len(words(article)), len(chances), many.max(), chances[np.argsort(-many)[:3]].mean(), any(p.tag == "h1" for p in look.pieces),
        sum(p.tag in _HEADINGS for p in look.pieces), linked.sum() / max(size.sum(), 1)]], np.float32)


class Model:
    def __init__(self) -> None:
        import numpy as np

        self.np = np
        with (files("pagelamp") / "models" / "reader.npz").open("rb") as f:
            kept = np.load(f)
            self.w = {k: kept[k] for k in kept.files}

    def _by_words(self, name: str, places: list[list[int]]):
        np = self.np
        weights, scale = self.w[name], float(self.w[name + ".scale"][0])
        sums = np.array([weights[row].sum(dtype=np.int64) / math.sqrt(len(row)) if row else 0 for row in places], np.float64)
        return (sums * scale + float(self.w[name + ".scale"][1])).astype(np.float32)

    def _trees(self, name: str, x):
        """Walk all trees at the same time, one level at a time."""
        np = self.np
        feature, limit, left, right, value, roots = (self.w[f"{name}.{k}"] for k in ("feature", "limit", "left", "right", "value", "roots"))
        out = np.zeros(len(x), np.float64)
        for start in range(0, len(x), 1000):
            part = x[start:start + 1000]
            row, at = np.repeat(np.arange(len(part)), len(roots)), np.tile(roots, len(part))
            while len(at):
                at = np.where(part[row, feature[at]] <= limit[at], left[at], right[at])
                leaf = at < 0  # the leaves are numbered -1, -2, ...
                out[start:start + 1000] += np.bincount(row[leaf], value[-1 - at[leaf]], len(part))
                row, at = row[~leaf], at[~leaf]
        return 1 / (1 + np.exp(-out))

    def chances(self, look: Look, kept: set, article: str):
        """For each piece the chance that it is content."""
        np = self.np
        sizes, boxes = np.array([p.size for p in look.pieces], np.float64), np.array(look.boxes, np.int64)
        around, own = named(look.pieces)
        table = with_words(np, look.table(kept, article), self._by_words("names", around), self._by_words("words", own), sizes, boxes)
        first = self._trees("first", table).astype(np.float32)
        return self._trees("second", with_neighbours(np, table, first, sizes, boxes))

    def there(self, look: Look, chances, kept: set, article: str) -> float:
        """The chance that the page has its content at all, and is not just the menus around it."""
        return float(self._trees("page", of_page(self.np, look, chances, kept, article))[0]) if "page.roots" in self.w else 1.0


def choose(np, chances, sizes):
    """The pieces that give the best expected balance of nothing lost and nothing too much."""
    order = np.argsort(-chances, kind="stable")
    right, taken = np.cumsum((chances * sizes)[order]), np.cumsum(sizes[order])
    for care in (CARE, 2):
        last = int(np.argmax(right / (taken + care * care * right[-1] + 1e-9)))
        if right[last] >= UNSURE * right[-1]:
            break
    chosen = np.zeros(len(chances), bool)
    chosen[order[:last + 1]] = True
    return chosen


_ADDRESS = re.compile(r"\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")


def alike(one: str, other: str) -> float:
    """How much of the words two texts share, from 0 to 1. Addresses of links do not count."""
    a, b = (Counter(words(_ADDRESS.sub("] ", text))) for text in (one, other))
    return 2 * (a & b).total() / ((a.total() + b.total()) or 1)


@lru_cache(1)
def model() -> Model | None:
    """None when NumPy cannot be loaded on this machine."""
    try:
        return Model()
    except (ImportError, OSError):
        return None
