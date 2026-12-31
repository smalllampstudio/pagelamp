"""Find the passages of a page that answer a question, on this machine: words first, then two small
models that come with the package (judge.py)."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from .judge import Judge, judge
from .sections import _closing_fences, find_sections, path_of

PIECE = 700  # characters a piece of running text should not go far beyond
ENOUGH = 4000  # characters of passages to return when the caller names no limit
CLOSE = 5.0  # how far below the best passage another one may be
ELSEWHERE = -9.0  # when even the best passage has less than this, the page is about something else
ANSWERS = -4.0
ANSWERS_EVERY = -2.0  # the same for the model that knows many languages
SPAN_SURE = 3.0  # how clearly the words of an answer are found, plus how well the best passage fits

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?|_+", re.UNICODE)
_CJK = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]+")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])\s")
_RULE = re.compile(r"[\s:|-]+$")
_SENTENCE = re.compile(r"(?<=[.!?])([\"'”’)\]]*)\s+(?=[\"'“‘(\[]?[A-Z0-9])|(?<=[。！？])")

# Words that say how something is asked, not what about.
_ENGLISH = frozenset("""
a an the this that these those there here it its i you we they he she him her his their our your my me us them
is are was were be been being am do does did done has have had can could will would shall should may might must
of in on at to for from by with about as into onto than then and or but if so not no
what which who whom whose when where why how
please tell show find explain describe give list get
""".split())
_OTHER = frozenset("""
der die das ein eine einer eines einem einen den dem des ist sind war waren wird werden kann können hat haben ich
und oder aber nicht mit von zu zum zur im in am an auf für bei aus wie was wer wo wann warum welche welcher welches
le la les un une des du de et ou est sont était dans sur pour par avec ce cette ces que qui quoi quand où comment pourquoi quel quelle
el los las unos unas y o es son era en por para con como qué cuál cuándo dónde quién cómo se su sus
""".split())
_ASKING = _ENGLISH | _OTHER
_BOTH = frozenset("die war hat des la le les las los el son era con par para pour est sur o y es se du".split())  # in English questions too: names, "o ring"


def stem(word: str) -> str:
    """An English word without its ending, so that "installing" finds "installed"."""
    if len(word) < 4 or not word.isascii() or not word.isalpha():
        return word
    for ending, instead in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("edly", ""), ("ed", ""), ("ely", ""), ("ly", ""), ("es", ""), ("s", "")):
        if word.endswith(ending):
            if ending == "s" and word[-2] in "su" or ending == "ed" and word[-3] == "e":
                break
            root = word[: -len(ending)] + instead
            if len(root) >= 3 and re.search("[aeiouy]", root):
                word = root
            break
    if len(word) > 4 and word[-1] == word[-2] and word[-1] in "bdgmnprt":
        word = word[:-1]
    return word[:-1] if len(word) > 3 and word.endswith("e") else word[:-1] + "i" if len(word) > 3 and word.endswith("y") else word


def terms(text: str) -> list[str]:
    """The words of a text as they are compared. Names from code count whole and in their parts;
    writing without spaces counts in pairs of signs."""
    out: list[str] = []
    text = unicodedata.normalize("NFKC", text)
    for m in re.finditer(r"[^\W_]+(?:[._'’-]?[^\W_]+)*", text):
        whole = m[0]
        if run := _CJK.search(whole):
            for part in _CJK.findall(whole):
                out += [part[i:i + 2] for i in range(len(part) - 1)] or [part]
            whole = _CJK.sub(" ", whole).strip()
            if not whole or not run:
                continue
        parts = re.split(r"[\W_]+", whole)
        if len(parts) > 1:
            out.append(whole.casefold().replace("’", "'"))
        for part in parts:
            if len(part) > 1 or part.isdigit() or len(parts) == 1:
                out.append(stem(_bare(part.casefold())))
                pieces = _CAMEL.findall(part)
                if len(pieces) > 1 and not part.isupper() and re.search("[a-z][A-Z]", part):
                    out += [stem(p.casefold()) for p in pieces if len(p) > 1]
    return out


def _bare(word: str) -> str:
    """Without accents: a question is often typed without them."""
    if word.isascii():
        return word
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)) or word


def asked(question: str) -> list[str]:
    """The words of a question that say what it is about."""
    kept = [w for w in re.split(r"\s+", question) if (re.search(r"\w(?:.*\w)?", w) or [""])[0].casefold() not in _ASKING]
    return list(dict.fromkeys(terms(" ".join(kept)) or terms(question)))


@dataclass(eq=False)
class Piece:
    """A paragraph, some items of a list, rows of a table or a block of code."""

    start: int
    end: int
    path: str = ""  # the headings above it
    head: str = ""  # the header of its table
    kind: str = "text"
    words: Counter = field(default_factory=Counter)
    size: int = 0
    score: float = 0.0
    page: int = 0  # which of several pages it is from
    alone: float = -math.inf  # what the model gives it for the question without the words that came along

    @property
    def fit(self) -> float:
        """How well it answers: the words help to choose, and take nothing from a passage that answers the question as it is."""
        return max(self.score, self.alone)


def cut(text: str, headings: bool = True) -> list[Piece]:
    """The page in pieces, each of which can be read alone."""
    sections = find_sections(text) if headings else []
    lines = text.split("\n")
    closing = _closing_fences(lines)
    starts, at = [], 0
    for line in lines:
        starts.append(at)
        at += len(line) + 1
    starts.append(at)
    heads = {s.start: s for s in sections if s.number}
    path, out, i, n = "", [], 0, len(lines)

    def add(first: int, last: int, kind: str = "text", head: str = "") -> None:
        out.append(Piece(starts[first], min(starts[last] - 1, len(text)), path, head, kind))

    while i < n:
        line = lines[i]
        if starts[i] in heads:
            path = path_of(sections, heads[starts[i]])
            i += 1
        elif not line.strip():
            i += 1
        elif i in closing:
            _code(add, out, lines, starts, i, closing[i] + 1)
            i = closing[i] + 1
        elif line.lstrip().startswith("|"):
            if len(line) > 6 * PIECE:  # a page laid out as a table
                _sentences(out, text, starts[i], starts[i] + len(line), path)
                i += 1
                continue
            j = i
            while j < n and lines[j].lstrip().startswith("|") and len(lines[j]) <= 6 * PIECE:
                j += 1
            has_head = j - i > 2 and _RULE.match(lines[i + 1]) and "-" in lines[i + 1]
            first, head = (i + 2, "\n".join(lines[i:i + 2])) if has_head else (i, "")
            while first < j:
                last = first + 1
                while last < j and starts[last + 1] - starts[first] < PIECE // 2:
                    last += 1
                add(first, last, "table", head)
                first = last
            i = j
        else:
            j = i + 1
            while j < n and lines[j].strip() and j not in closing and starts[j] not in heads and not lines[j].lstrip().startswith("|") \
                    and not (_ITEM.match(lines[j]) and starts[j] - starts[i] > PIECE // 2):
                j += 1
            if starts[j] - starts[i] > 2 * PIECE:
                _sentences(out, text, starts[i], min(starts[j] - 1, len(text)), path)
            else:
                add(i, j, "list" if _ITEM.match(line) else "text")
            i = j
    return _joined(text, out)


JOINED = 500  # characters up to which neighbours under one heading are one piece


def _joined(text: str, pieces: list[Piece]) -> list[Piece]:
    """Small neighbours under the same heading together: a sentence and the code it speaks of, a
    signature and what it does, the short items of a list, a text that ends with ":" and what follows."""
    out: list[Piece] = []
    for p in pieces:
        last = out[-1] if out else None
        if last and last.path == p.path and not p.head and not last.head and (
                p.end - last.start <= JOINED or p.end - last.start <= 3 * JOINED and (
                    p.kind == "code" and last.kind != "code" or text[last.end - 1:last.end] == ":")):
            last.end, last.kind = p.end, p.kind
        else:
            out.append(p)
    return out


def _code(add, pieces: list[Piece], lines: list[str], starts: list[int], first: int, last: int) -> None:
    """A block of code stays whole unless it is long; then it is cut before a line that begins something."""
    while first < last:
        end = first + 1
        if starts[end] - starts[first] > 6 * PIECE:  # code on one line, as machines write it
            for at in range(starts[first], starts[end], 2 * PIECE):
                add(first, end, "code")
                pieces[-1].start, pieces[-1].end = at, min(at + 2 * PIECE, starts[end] - 1)
            first = end
            continue
        while end < last and starts[end + 1] - starts[first] < 3 * PIECE:
            end += 1
        if end < last:
            late = range(end, first + 1, -1)
            end = next((n for n in late if not lines[n - 1].strip() and re.match(r"[\w@#/]", lines[n])),
                       next((n for n in late if re.match(r"[\w@#/]", lines[n])), end))
        add(first, end, "code")
        first = end


def _sentences(out: list[Piece], text: str, start: int, end: int, path: str) -> None:
    def add(begin: int, end: int) -> None:
        while end - begin > 3 * PIECE:  # a log, a transcript or a list without the end of a sentence
            at = max(text.rfind("\n", begin + PIECE, begin + 2 * PIECE), 0) or max(text.rfind(" ", begin + PIECE, begin + 2 * PIECE), 0) or begin + 2 * PIECE
            out.append(Piece(begin, at, path))
            begin = at
        out.append(Piece(begin, end, path))

    begin = start
    for m in _SENTENCE.finditer(text, start, end):
        if m.end() - begin >= PIECE:
            add(begin, m.end(1) if m[1] else m.start())
            begin = m.end()
    if begin < end:
        add(begin, end)


_NUMBER, _DATE = re.compile(r"\d"), re.compile(r"\b(?:1\d|20)\d\d\b|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b")
_NAME = re.compile(r"(?<![.!?]\s)(?<!^)\b[A-Z][a-z]+ [A-Z][a-z]+")


def _looks_right(question: str, piece: str) -> float:
    """A small bonus for a piece that has the kind of thing asked for."""
    q = question.casefold()
    if re.search(r"\bwhen\b|\bwhat (?:year|date|day)\b", q):
        return 0.12 if _DATE.search(piece) else 0.0
    if re.search(r"\bhow (?:many|much|long|old|far|big|tall|high|often)\b|\bprice|\bcosts?\b", q):
        return 0.12 if _NUMBER.search(piece) else 0.0
    if re.search(r"\bwho\b|\bwhose\b", q):
        return 0.12 if _NAME.search(piece) else 0.0
    return 0.0


def by_words(texts: list[str], question: str, headings: list[bool] | None = None, words: tuple[str, ...] = ()) -> list[Piece]:
    """The pieces of one or more pages with the words they share with the question as their score
    (BM25; the headings above a piece count as part of it, at less weight). words: more words to look for."""
    wanted = list(dict.fromkeys(asked(question) + terms(" ".join(words))))
    pieces = []
    for n, text in enumerate(texts):
        of_page = cut(text, headings[n] if headings else True)
        for p in of_page:
            p.page = n
        pieces += of_page
    if not wanted or not pieces:
        return pieces
    known: dict[str, Counter] = {}
    for p in pieces:
        own = terms(texts[p.page][p.start:p.end])
        p.words, p.size = Counter(own), len(own)
        for above in (p.path, p.head):
            if above and above not in known:
                known[above] = Counter(terms(above))
    average = sum(p.size for p in pieces) / len(pieces) or 1
    places = {w: sum(1 for p in pieces if w in p.words or w in known.get(p.path, ()) or w in known.get(p.head, ())) for w in wanted}
    weight = {w: math.log(1 + (len(pieces) - n + 0.5) / (n + 0.5)) for w, n in places.items()}
    most = sum(weight[w] for w in wanted if places[w]) or 1
    for p in pieces:
        above, head = known.get(p.path, {}), known.get(p.head, {})
        long = 1.2 * (0.4 + 0.6 * p.size / average)
        for w in wanted:
            often = p.words[w] + 0.7 * bool(above.get(w)) + 0.5 * bool(head.get(w))
            if often:
                p.score += weight[w] * often * 2.2 / (often + long) / most
    return pieces


JUDGED = 160  # pieces of one page the first model looks at
READ_AGAIN = 24  # and the second one, which also reads
BY_WORDS = 16  # the best by words alone: names, options and numbers mean little to the first model
ALWAYS = 2  # and this many of those come along whatever the models say
IN_ANY_LANGUAGE = 24  # pieces that the model for many languages reads: those with words of the question
WITHOUT_WORDS = 48  # and when few have any, as with a question in another language than the page
WITH_WORDS = 16  # pieces it reads for the question, after it chose them by the words that came along
OPENING = 900  # characters at the start of a page, where it says what it is about


def is_english(text: str) -> bool:
    """Whether the small model can read this; it was taught English only."""
    letters = [c for c in text if c.isalpha()]
    words = set(re.findall(r"[^\W\d_]+", text.casefold()))
    other, english = words & (_OTHER - _ENGLISH), words & (_ENGLISH - _OTHER)
    if len(other) > len(english) and (len(other) > 1 or not other <= _BOTH or not text.isascii()):
        return False
    return bool(letters) and sum(c < "\u0250" for c in letters) >= 0.8 * len(letters)


def _order(p: Piece) -> tuple:
    return -p.score, p.page, p.start


def rank(text: str, question: str, title: str = "", headings: bool = True, words: tuple[str, ...] = ()) -> list[Piece]:
    """The pieces of a page, the best answer first."""
    return rank_pages([text], question, [title], [headings], words)


def rank_pages(texts: list[str], question: str, titles: list[str], headings: list[bool] | None = None,
               words: tuple[str, ...] = ()) -> list[Piece]:
    """The pieces of several pages together, the best answer first."""
    pieces = by_words(texts, question, headings, words)
    first, second = models(question, texts)
    if second is None:
        for p in pieces:
            if p.score:
                p.score *= 1 + _looks_right(question, texts[p.page][p.start:p.end])
            if p.start < OPENING:
                p.score += 0.3
        return sorted((p for p in pieces if p.score > 0), key=_order)
    by_word = sorted(pieces, key=_order)[:JUDGED]
    if first is None:
        by_word = [p for p in by_word if p.score > 0][:IN_ANY_LANGUAGE]
        if len(by_word) < IN_ANY_LANGUAGE:
            by_word += _spread([p for p in pieces if p.score <= 0], WITHOUT_WORDS - len(by_word), len(texts))
        best = by_word
    else:
        best = by_word + [p for p in pieces if p.start < OPENING and p not in by_word]

    said = ", ".join(words)

    def values(model, these: list[Piece], asked: str) -> list[float]:
        return model.scores(asked, [f"{titles[p.page]} {p.path.split(' > ')[-1]}: ".lstrip() + (p.head.split("\n")[0] + " " if p.head else "")
                                    + texts[p.page][p.start:p.end] for p in these])

    def read(model, these: list[Piece]) -> list[Piece]:
        """The models know a question by its words more than by its sense, so the words that whoever asks expects near the answer count as much."""
        found = alone = values(model, these, question)
        if said:
            found = [(a + b) / 2 for a, b in zip(found, values(model, these, said))]
        for p, value, one in zip(these, found, alone):
            p.score, p.alone = value + (1 if p.start < OPENING else 0), one + (1 if p.start < OPENING else 0)
        return sorted(these, key=_order)

    if first is None:
        if said:  # this model is slow: the words choose what it reads
            by = dict(zip(map(id, best), values(second, best, said)))
            best.sort(key=lambda p: -by[id(p)])
            for p, value in zip(best, values(second, best[:WITH_WORDS], question)):
                p.score, p.alone = (value + by[id(p)]) / 2 + (1 if p.start < OPENING else 0), value + (1 if p.start < OPENING else 0)
            return sorted(best[:WITH_WORDS], key=_order)
        return read(second, best)
    best = read(first, best)
    again = best[:READ_AGAIN] + [p for p in by_word[:BY_WORDS] if p not in best[:READ_AGAIN]]
    rest = [p for p in best if p not in again]
    again = read(second, again)
    for place, p in enumerate(by_word[:ALWAYS]):
        p.score = max(p.score, again[0].score - 1 - place / 2)
    return sorted(again, key=_order) + rest


def models(question: str, texts: list[str]) -> tuple[Judge | None, Judge | None]:
    """The quick and the better model for a question about these texts; without a quick one, the better one knows many languages."""
    if is_english(question) and is_english(" ".join(text[:3000] for text in texts)):
        return judge("first"), judge("second") if judge("first") else None
    return None, judge("every")


def _spread(pieces: list[Piece], many: int, pages: int) -> list[Piece]:
    """The first pieces of each page, the same number of every page."""
    taken = [0] * pages
    out = []
    for p in pieces:
        if taken[p.page] < max(many // pages, 1):
            taken[p.page] += 1
            out.append(p)
    return out[:max(many, 0)]


def sure(ranked: list[Piece], question: str, texts: list[str]) -> bool | None:
    """Whether the best passages seem to answer the question. None: that is not certain. False: the page is about
    something else. That a page on the subject leaves out the answer cannot be told: a model fifty times as large
    could not tell it from an answer in other words than the question's."""
    first, second = models(question, texts)
    if second is None:
        return None if ranked else False
    if not ranked:
        return False
    best = ranked[0].fit - (ranked[0].start < OPENING)
    if first is None:  # it gives less when question and page are in different languages, so between the two it is not known
        return best >= ANSWERS_EVERY or None
    span = judge("span")
    if best < ANSWERS or span is None:
        return False if best < ELSEWHERE else best >= ANSWERS or None
    found = max(span.spans(question, _paragraphs(ranked, texts))) + best  # it knows facts better than steps and lists
    return found >= SPAN_SURE or None


def _paragraphs(ranked: list[Piece], texts: list[str], many: int = 3, long: int = 1400) -> list[str]:
    """The paragraphs that the best pieces are from; a short one with its heading, rows with the head of their table."""
    out: list[str] = []
    for p in ranked[:2 * many]:
        text = texts[p.page]
        start, end = text.rfind("\n\n", 0, p.start + 1), text.find("\n\n", p.start)
        start, end = start + 2 if start >= 0 else 0, end if end >= 0 else len(text)
        start = min(max(start, p.end - long), p.start)
        shown = text[start:max(p.end, min(end, start + long))]
        if p.head:
            shown = f"{p.head}\n{shown}"
        if len(shown) < 300 and p.path:
            shown = f"{p.path.split(' > ')[-1]}: {shown}"
        if shown not in out:
            out.append(shown)
    return out[:many]


def _slim(rows: str) -> str:
    """Rows of a table without the spaces that only line up its columns."""
    lines = rows.split("\n")
    if not all(line.lstrip().startswith("|") for line in lines if line.strip()):
        return rows  # the code or the sentence before the rows is in the same piece
    return "\n".join(re.sub(r"-{4,}", "---", line) if _RULE.match(line) else re.sub(r"[ \t]{2,}(?=\|)|(?<=\|)[ \t]{2,}", " ", line) for line in lines)


def pick(ranked: list[Piece], limit: int, texts: list[str] | None = None) -> list[Piece]:
    """The best pieces that fit, in the order of the page."""
    ranked = [p for p in ranked if p.score >= ranked[0].score - CLOSE]
    out, used, headed = [], 0, set()
    for p in ranked:
        long = len(_slim(texts[p.page][p.start:p.end])) if texts and p.kind == "table" else p.end - p.start
        cost = long + (0 if (p.page, p.path) in headed else len(p.path) + 8) + len(_slim(p.head))
        if used and used + cost > limit:
            if limit - used < 200:
                break
            continue
        out.append(p)
        used += cost
        headed.add((p.page, p.path))
    return sorted(out, key=lambda p: (p.page, p.start))


def _fenced(text: str, spans: list[tuple[int, int]]) -> list[tuple[str, str]]:
    """For each part of the text the fences it needs around it, because it begins or ends inside a block of code."""
    lines = text.split("\n")
    starts, at = [], 0
    for line in lines:
        starts.append(at)
        at += len(line) + 1
    blocks = [(starts[a], starts[b], lines[a], lines[b]) for a, b in _closing_fences(lines).items()]
    out = []
    for start, end in spans:
        before = next((a for s, e, a, _ in blocks if s < start <= e), "")
        after = next((b for s, e, _, b in blocks if s < end <= e), "")
        out.append((before + "\n" if before else "", "\n" + after if after else ""))
    return out


def _is_title(first: str, title: str) -> bool:
    """Whether the first heading is the title of the page, and not a part of it like "Linux" in "Install on Linux and Windows"."""
    first, title = first.casefold(), title.casefold()
    return bool(first) and (title.startswith(first) and not title[len(first):][:1].isalnum() or first in title and 2 * len(first) > len(title))


def show(text: str, chosen: list[Piece], title: str = "") -> str:
    """The pieces under their headings, with "[…]" where the page goes on between them. The title
    of the page is not repeated in front of every heading."""
    out, path, end, head = [], None, None, ""
    parts: list[Piece] = []  # the pieces of one block of code that follow each other as one
    for p in chosen:
        last = parts[-1] if parts else None
        if last and p.kind == last.kind == "code" and p.path == last.path and not text[last.end:p.start].strip():
            parts[-1] = Piece(last.start, p.end, p.path, p.head, p.kind)
        else:
            parts.append(p)
    same = len({p.path.partition(" > ")[0] for p in chosen}) == 1
    for p, (opened, closed) in zip(parts, _fenced(text, [(p.start, p.end) for p in parts])):
        if p.path != path:
            first, _, below = p.path.partition(" > ")
            name = below if same and _is_title(first, title) else p.path
            out.append(f"## {name}" if name else "[…]" if out else "")
            path, head = p.path, ""
        elif end is not None and text[end:p.start].strip():
            out.append("[…]")
        body = opened + text[p.start:p.end].strip("\n") + closed
        if p.kind == "table":
            body = _slim(body)
        if p.head and p.head != head:
            body = _slim(p.head) + "\n" + body
        elif p.head and out and out[-1] != "[…]":
            out[-1] += "\n" + body
            end = p.end
            continue
        head = p.head
        if end == p.start and out and p.kind == "text":  # cut in the middle of a line
            out[-1] += body if text[end - 1:end].isspace() else text[p.start:p.end].rstrip("\n")
        else:
            out.append(body)
        end = p.end
    return "\n\n".join(filter(None, out))
