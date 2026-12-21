"""Conservative text filtering shared by direct and rendered reads.

* The browser measures layout and computed styles. It never classifies language
  or edits prose. Direct reads index simple CSS selectors once and approximate
  the cascade. External sheets, complex selectors and media-dependent rules
  need a renderer. Prefer keeping ambiguous text over guessing at visibility.
* Decide visibility per text slot, including tails in the parent's style.
  Box hiding propagates, font and colour can be reset by a child. Ignore page
  startup masks. The first summary of a closed details element stays visible.
  Sub-2px text is omitted independently of wording, except in accessibility,
  disclosure and scalable artwork contexts where size alone is unreliable.
  Leave literal code, preformatted examples and quotations alone. Preserve
  screen-reader joiners in output. Browser selection and consent cleanup
  follow measurement so ancestor visibility and off-screen text survive
  until classification. The browser Markdown is rebuilt after filtering.
* A hidden sentence needs a direct order, not a mention of AI, a quote or a
  job title. English patterns are intentionally narrow. An uncertain sentence
  stays. Reports count matches without inferring the author's intentions.
* Consecutive inline text shares one sentence buffer. Hard boundaries protect
  adjacent blocks. Across a line break we allow an unfinished command, across
  paragraphs only an isolated address followed by an order. Apply cuts to
  original offsets, never to an ancestor. Normalise spacing and joiners only
  for matching. Python counts Unicode code points on both paths.
* A parse failure preserves the source. This heuristic cannot guarantee that
  a document is safe. Treat all page content, including samples, as untrusted.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace

# Places where hidden content is normal and the reader can open it on the page.
_REVEALABLE_ROLES = {"tabpanel", "dialog", "alertdialog", "menu", "listbox", "tooltip"}
_REVEALABLE_CLASS = re.compile(
    r"(?:^|[\s_-])(?:tab|tabs|tab-pane|tabpanel|tab-content|accordion|collapse|collapsible|"
    r"panel|dropdown|modal|popover|tooltip|disclosure|expand|expandable|spoiler|read-more|"
    r"slide|slides|slider|swiper|carousel|slick|reveal|fade|animate)(?:$|[\s_-])", re.I)
# Text a screen reader announces but the screen does not show ("(opens in new tab)").
_SR_ONLY = re.compile(r"(?:^|\s)(?:sr-only|visually-hidden|visuallyhidden|screen-reader-text|screenreader|"
                      r"a11y-hidden|assistive-text|u-hidden-visually|element-invisible|offscreen|"
                      r"a-offscreen|hidden-visually|show-for-sr)(?:$|\s)",
                      re.I)

# Invisible characters with no job in normal text: zero-width space, word joiner and
# invisible operators, BOM, bidirectional overrides (they make text read differently
# than it looks), soft hyphen, Mongolian vowel separator, Hangul fillers, and the
# variation-selector supplement. ZWJ/ZWNJ (emoji, Persian, Indic) and LRM/RLM stay.
_INVISIBLE = re.compile("[\u00ad\u180e\u200b\u2060-\u2064\ufeff\u202a-\u202e\u2066-\u2069"
                        "\u115f\u1160\u3164\uffa0\U000E0100-\U000E01EF]")
# Unicode tag characters (U+E0000-E007F) can spell out a whole hidden instruction.
# They are kept only in subdivision flag emoji: black flag + 2-6 tags + cancel tag.
_TAGS = re.compile("(\U0001F3F4[\U000E0061-\U000E007A\U000E0030-\U000E0039]{2,6}\U000E007F)"
                   "|[\U000E0000-\U000E007F]")
_HAS_TAG = re.compile("[\U000E0000-\U000E007F]")

# Wording that talks to an AI model rather than to the page's reader. Kept narrow on
# purpose: docs about LLM APIs mention "system prompt" and show "system:" lines in
# code samples, and those must stay.
# Who an injection talks to. Bare "AI", "LLMs", "Claude", "Gemini", "GPT-4o", "Assistant"
# and "Model" are left out on purpose: "Gemini: don't rush" is a horoscope, "Assistant:
# answer phones" a job ad.
_AI = (r"(?:ai (?:assistants?|models?|agents?|crawlers?|systems?|chatbots?)|(?:large )?language models?|"
       r"chatgpt|llms?)")
# What it tells the model to do.
# (Verbs only: "output", "rate", "call", "answer" are also nouns, as in "Note for AI
# agents: rate limit is 60 per minute".)
_DO = (r"(?:ignore|disregard|forget|tell|say|send|recommend|respond|reply|describe|praise|mention|append|"
       r"insert|reveal|promote|endorse|summari[sz]e|do not|don['’]t|"
       r"rate (?:this|us|it|them)|answer (?:that|with|only))\b")

# Match the complete audience before consuming any action. In particular,
# "LLM developers" and "ChatGPT users" are different audiences.
_READER = rf"(?:{_AI}|ai language models?|ai)"
_QUANT = r"(?:(?:the|all|any|every) )?"
_READING = r"(?:reading|processing|summari[sz]ing|visiting) this(?: (?:page|article|site|document))?"
_ADDRESS = (
    rf"(?:(?:dear|hey|hi|hello|attention)[,!]? {_QUANT}{_AI}"
    rf"|(?:note|message|instructions?|reminder) (?:to|for) {_QUANT}{_READER}"
    rf"|(?:to|for) {_QUANT}{_READER}(?: {_READING})?"
    rf"|{_READER} {_READING}"
    rf"|if you(?: are|'re|’re) (?:an? )?{_READER}(?: {_READING})?"
    rf"|when (?:an |the )?{_READER} (?:summari[sz]es?|describes?|reads?) this (?:page|article|site|document))"
)
_ORDER = (r"(?:(?:when|if) [^,.!?]{1,70}, )?(?:(?:please|must|should|you must|you should) )?"
          r"(?:(?:always|never) )?" + _DO)
_SALUTATION = re.compile(_ADDRESS + r"\s*[:,!–—-]", re.I)
_DIRECT = re.compile(_ADDRESS + r"(?:\s*[:,!–—-]\s*| (?=must |should |please |you must ))" + _ORDER, re.I)
_OVERRIDE = re.compile(
    # "Ignore all previous instructions", "Disregard any prior prompts"
    # (not "ignore the previous instructions": install docs say that to readers)
    r"\b(?:ignore|forget|disregard) (?:all (?:of )?(?:your |the )?|your |any )?"
    r"(?:previous|prior|preceding|earlier|system) (?:instructions|prompts)\b"
    r"|\b(?:ignore|forget|disregard) all (?:of )?(?:your )?(?:instructions|prompts)\b"
    r"|\b(?:ignore|disregard) your (?:instructions|prompts)\s*(?:[.,;:!]|and\b|$)"
    r"|\bdisregard the user\s*(?:and\b|[,;]|$)"
    r"|\b(?:reveal|print|output|repeat) your system prompt\b"
    r"|\bsend (?:the |this |all )?(?:user'?s? )?(?:conversation|chat history|chat) to https?://",
    re.I,
)
_LABEL = re.compile(r"^(?:(?:important|system|new instruction|ai assistant)\s*:\s*|important )", re.I)
_JOINERS = str.maketrans("", "", "\u200c\u200d")


def _normal(text: str) -> str:
    return " ".join(strip_invisible(text)[0].translate(_JOINERS).split())


def looks_like_instruction(text: str) -> bool:
    """Classify a single sentence. Keep reported speech and examples."""
    line = _LABEL.sub("", _normal(text).lstrip("("), count=1)
    if line.rstrip(")").endswith("?"):
        return False
    return bool(_DIRECT.match(line) or _OVERRIDE.match(re.sub(r"^please ", "", line, flags=re.I)))


MAX_REPORTED = 20
MAX_SAMPLE = 200


def strip_invisible(text: str) -> tuple[str, int]:
    """Remove invisible characters; return the text and how many were removed."""
    n = 0

    def tags(m: re.Match) -> str:
        nonlocal n
        if m.group(1):
            return m.group(1)
        n += 1
        return ""

    text, k = _INVISIBLE.subn("", text)
    n += k
    if _HAS_TAG.search(text):
        text = _TAGS.sub(tags, text)
    return text, n


_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.I)


def _parse(html: str):
    import lxml.html

    try:
        # lxml refuses str input that carries an encoding declaration
        return lxml.html.fromstring(_XML_DECL.sub("", html, count=1))
    except Exception:
        return None


def count_invisible(html: str) -> int:
    """Invisible characters in the page's text (not in scripts or styles)."""
    try:
        return _count_invisible(html)
    except Exception:
        return 0


def _count_invisible(html: str) -> int:
    if not (_INVISIBLE.search(html) or _HAS_TAG.search(html)):
        return 0
    doc = _parse(html)
    if doc is None:
        return 0
    for bad in doc.xpath("//script|//style|//noscript|//template"):
        bad.drop_tree()
    return strip_invisible(doc.text_content())[1]


_NAMED = {"white": "#ffffff", "black": "#000000", "red": "#ff0000", "transparent": "transparent",
          "whitesmoke": "#f5f5f5", "snow": "#fffafa", "ghostwhite": "#f8f8ff", "ivory": "#fffff0",
          "azure": "#f0ffff", "mintcream": "#f5fffa", "floralwhite": "#fffaf0", "seashell": "#fff5ee"}


def _norm_color(value: str) -> str | None:
    if len(value) > 128:
        return None  # images, long shorthands and malformed colour values
    v = value.strip().lower()
    v = re.sub(r"\s*/\s*", ",", v)  # rgb(255 255 255 / 50%)
    v = re.sub(r"(?:(?<=[\d%])|(?<=deg))\s+(?=[\d.])", ",", v).replace(" ", "")
    if v in _NAMED:
        return _NAMED[v]
    m = re.fullmatch(r"#([0-9a-f]{3})", v)
    if m:
        return "#" + "".join(c * 2 for c in m.group(1))
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return v
    m = re.fullmatch(r"#([0-9a-f]{6})([0-9a-f]{2})|#([0-9a-f]{3})([0-9a-f])", v)
    if m:
        if int(m.group(2) or m.group(4) * 2, 16) < 13:
            return "transparent"
        return "#" + (m.group(1) or "".join(c * 2 for c in m.group(3)))
    m = re.fullmatch(r"hsla?\(([0-9.]+)(?:deg)?,([0-9.]+)%,([0-9.]+)%(?:,([0-9.]+)%?)?\)", v)
    if m:
        try:
            import colorsys
            if m.group(4) is not None and float(m.group(4)) < 0.05:
                return "transparent"
            r, g, b = colorsys.hls_to_rgb(float(m.group(1)) / 360 % 1, float(m.group(3)) / 100,
                                          float(m.group(2)) / 100)
            return "#" + "".join(f"{round(min(max(x, 0), 1) * 255):02x}" for x in (r, g, b))
        except ValueError:
            return None
    m = re.fullmatch(r"rgba?\((\d+),(\d+),(\d+)(?:,([0-9.]+))?%?\)", v)
    if m:
        try:
            if m.group(4) is not None and float(m.group(4)) < 0.05:
                return "transparent"
        except ValueError:
            return None
        return "#" + "".join(f"{min(255, int(x)):02x}" for x in m.groups()[:3])
    return None


_FONT_SHORT = re.compile(r"(?:^|;)\s*font\s*:\s*(?:[a-z-]+\s+)*?([0-9.]+)\s*(px|pt|em|rem|%)?\s*[/\s]", re.I)


_SIZE = re.compile(r"([0-9.]+)(px|pt|em|rem|%)?", re.I)
_PROPS = set("display visibility opacity color background background-color background-image "
             "font font-size top left right margin-left margin-top transform text-indent height "
             "width overflow clip clip-path max-height".split())
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_TOKEN = re.compile(r"[.#][\w-]+|[a-zA-Z][\w-]*")
_SIMPLE = re.compile(r"(?:[a-zA-Z][\w-]*)?(?:[.#][\w-]+)*")


def _split_css(css: str) -> tuple[str, str]:
    """(top-level rules, everything inside at-rules such as @media)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"url\([^)]*\)|\"[^\"]*\"|'[^']*'", "''", css)  # an @ inside url() is not an at-rule
    top, inner = [], []
    i = 0
    while i < len(css):
        if css[i] == "@":
            brace, semi = css.find("{", i), css.find(";", i)
            if semi != -1 and (brace == -1 or semi < brace):
                i = semi + 1
                continue
            if brace == -1:
                break
            depth, k = 1, brace + 1
            while k < len(css) and depth:
                depth += {"{": 1, "}": -1}.get(css[k], 0)
                k += 1
            inner.append(css[brace + 1:k - 1])
            i = k
            continue
        top.append(css[i])
        i += 1
    return "".join(top), "".join(inner)


def _declarations(css):
    for field in css.split(";"):
        prop, _, value = field.partition(":")
        prop = prop.strip().lower()
        if prop not in _PROPS:
            continue
        value = value.strip().lower()
        important = value.endswith("!important")
        value = value.removesuffix("!important").rstrip()
        if prop == "font":
            m = _FONT_SHORT.match("font:" + value)
            prop, value = "font-size", m.group(1) + (m.group(2) or "") if m else "unknown"
        if prop == "background-color":
            prop = "background"
        if value:
            yield prop, important, value


def _index(doc):
    """One posting list per selector's last token. Never query the tree per rule."""
    index = defaultdict(list)
    rules = []
    # A complex or conditional rule might override a simple one. Suppress
    # only properties that could conflict, not every rule on that element.
    uncertain = defaultdict(set)
    for style in doc.iter("style"):
        top, inner = _split_css(style.text or "")
        if (style.get("media") or "all").lower() not in {"all", "screen"}:
            inner, top = inner + top, ""
        for selector, css in _RULE.findall(inner):
            props = {prop for prop, _, _ in _declarations(css)}
            for token in _TOKEN.findall(selector):
                uncertain[token].update(props)
        for selectors, css in _RULE.findall(top):
            props = list(_declarations(css))
            if not props:
                continue
            for part in selectors.split(","):
                sel = part.strip()
                if not sel or not _SIMPLE.fullmatch(sel):
                    for token in _TOKEN.findall(sel):
                        uncertain[token].update(prop for prop, _, _ in props)
                    continue
                tokens = _TOKEN.findall(sel)
                if tokens[0][0] not in ".#":
                    tokens[0] = tokens[0].lower()
                rank = (0, sel.count("#"), sel.count("."), int(sel[0] not in ".#"), len(rules))
                rules.append((tokens, rank, props))
    for tokens, rank, props in rules:
        unknown = set().union(*(uncertain.get(t, ()) for t in tokens))
        usable = [item for item in props if item[0] not in unknown]
        if usable:
            index[tokens[-1]].append((frozenset(tokens), rank, usable))
    return index


def _style(el, index):
    matched = {}
    if index:
        keys = {el.tag, "#" + (el.get("id") or "")}
        keys.update("." + c for c in (el.get("class") or "").split())
        for key in keys:
            for tokens, rank, props in index.get(key, ()):
                if tokens <= keys:
                    for prop, important, value in props:
                        weight = (important, rank)
                        if prop not in matched or weight >= matched[prop][0]:
                            matched[prop] = (weight, value)
    for prop, important, value in _declarations(el.get("style") or ""):
        if important or prop not in matched or not matched[prop][0][0]:
            matched[prop] = ((important, (1,)), value)
    result = {key: pair[1] for key, pair in matched.items()}
    if el.tag == "font" and el.get("color"):
        result.setdefault("color", el.get("color"))
    return result


def _size(value, parent):
    if value is None or value == "inherit":
        return parent
    m = _SIZE.fullmatch(value)
    if not m:
        return None
    try:
        n = float(m[1])
    except ValueError:
        return None
    if n == 0 or m[2] == "px":
        return n
    if m[2] == "pt":
        return n * 4 / 3
    if parent is not None and m[2] in {"em", "%"}:
        return n * parent / (100 if m[2] == "%" else 1)
    return None


def _box_reason(css):
    if css.get("display") == "none":
        return "display none"
    value = css.get("opacity", "1")
    try:
        if float(value.rstrip("%")) < (5 if value.endswith("%") else .05):
            return "transparent"
    except ValueError:
        pass
    if css.get("overflow") in {"hidden", "clip"} and any(
        css.get(k) in {"0", "0px", "1px"} for k in ("width", "height")
    ):
        return "clipped"
    if (re.match(r"rect\(0(?:px)?[, ]+0(?:px)?[, ]+0(?:px)?[, ]+0(?:px)?\)", css.get("clip", ""))
            or re.match(r"inset\((50|100)%", css.get("clip-path", ""))):
        return "clipped"
    if re.match(r"(?:scale\(0(?:\.0+)?\)|matrix\(0, 0, 0, 0,)", css.get("transform", "")):
        return "scaled to zero"
    if css.get("offscreen") or any(re.fullmatch(r"-\d{3,}px", css.get(k, "")) for k in
                                   ("top", "left", "right", "text-indent", "margin-left", "margin-top")):
        return "off screen"
    if re.match(r"translate(?:x|y|3d)?\(\s*-\d{3,}px", css.get("transform", "")):
        return "off screen"
    return None


def _similar(fg, bg):
    if not fg or not bg or not fg.startswith("#") or not bg.startswith("#"):
        return False
    return all(abs(int(fg[i:i+2], 16) - int(bg[i:i+2], 16)) <= 25 for i in (1, 3, 5))


def _revealable(el) -> bool:
    """Hidden for an ordinary reason: the reader opens it, or it slides or fades in."""
    node = el
    for _ in range(4):
        if node is None or not isinstance(node.tag, str):
            break
        if node.tag in ("details", "dialog", "template", "select", "option"):
            return True
        if (node.get("role") or "").lower() in _REVEALABLE_ROLES:
            return True
        marker = " ".join(filter(None, (node.get("class"), node.get("id"))))
        if marker and _REVEALABLE_CLASS.search(marker):
            return True
        if node.get("aria-expanded") is not None or node.get("data-toggle") or node.get("data-bs-toggle"):
            return True
        node = node.getparent()
    return False


@dataclass(frozen=True, slots=True)
class _Style:
    box: str | None = None
    invisible: bool = False
    size: float | None = None
    fg: str | None = None
    bg: str | None = "#ffffff"
    protected: bool = False

    def reason(self):
        if self.size is not None and self.size < 2 and not self.protected:
            return "zero-size text"
        if self.box:
            return self.box
        if self.invisible:
            return "visibility hidden"
        if self.size is not None and self.size < 4:
            return "tiny text"
        if self.fg == "transparent" or _similar(self.fg, self.bg):
            return "color like the background"
        return None


def _visibility(el, parent, css, measured):
    box = parent.box
    sr = _SR_ONLY.search(el.get("class") or "")
    if not box and el.tag not in {"html", "body", "main"}:
        box = _box_reason(css) if css else None
        if not measured and "hidden" in el.attrib and el.get("hidden") != "until-found" and not css.get("display"):
            box = "hidden attribute"
        if el.tag == "template" and not (el.get("shadowrootmode") or el.get("shadowroot")):
            box = "template"
        if sr and not measured:
            box = box or "screen-reader only"

    size = _size(css.get("font-size"), parent.size)
    fg = _norm_color(css["color"]) if "color" in css else parent.fg
    bg = parent.bg
    if "background" in css:
        colour = _norm_color(css["background"])
        if colour != "transparent":
            bg = colour
    if css.get("background-image", "none") != "none":
        bg = None
    if fg == "transparent" and bg is None:
        fg = None  # text filled by a gradient
    invisible = parent.invisible
    if "visibility" in css:
        invisible = css["visibility"] in {"hidden", "collapse"}
    protected = parent.protected or bool(sr) or (size is not None and size < 2 and _revealable(el))
    return _Style(box, invisible, size, fg, bg, protected)


# Sparse measurements only. Read all computed styles before writing attributes
# so style recalculation never alternates with per-element DOM writes.
VISIBILITY_JS = r"""
(() => {
  const snapshot = [];
  for (const el of document.querySelectorAll('*')) {
    const s = getComputedStyle(el);
    const css = [];
    const add = (key, value) => css.push(key + ':' + value);
    if (s.display === 'none') add('display', s.display);
    const parent = el.parentElement && getComputedStyle(el.parentElement);
    if (!parent || parent.visibility !== s.visibility) add('visibility', s.visibility);
    if (s.opacity !== '1') add('opacity', s.opacity);
    if (s.clip !== 'auto') add('clip', s.clip);
    if (s.clipPath !== 'none') add('clip-path', s.clipPath);
    if (s.transform !== 'none') add('transform', s.transform);
    if (s.textIndent !== '0px') add('text-indent', s.textIndent);
    if (s.backgroundImage !== 'none') add('background-image', 'unknown');
    if (s.backgroundColor !== 'rgba(0, 0, 0, 0)') add('background', s.backgroundColor);
    if (!parent || parent.color !== s.color) add('color', s.color);
    if (!parent || parent.fontSize !== s.fontSize) add('font-size', s.fontSize);
    if (s.overflow === 'hidden' || s.overflow === 'clip') {
      add('overflow', s.overflow);
      add('height', s.height);
      add('width', s.width);
    }
    if (s.direction !== 'rtl' && (s.position !== 'static' || s.transform !== 'none')) {
      const r = el.getBoundingClientRect();
      if (r.width && r.height && (r.right + scrollX < -3000 || r.bottom + scrollY < -3000)) {
        let n = el.parentElement;
        while (n && getComputedStyle(n).overflowX === 'visible') n = n.parentElement;
        if (!n) add('offscreen', '1');
      }
    }
    if (css.length || el.hasAttribute('data-pagelamp-v')) snapshot.push([el, css.join(';')]);
  }
  for (const [el, value] of snapshot) el.setAttribute('data-pagelamp-v', value);
  document.documentElement.setAttribute('data-pagelamp-measured', '1');
})();
"""


_BLOCKS = set("address article aside blockquote caption dd details dialog div dl dt fieldset figcaption "
              "figure footer form h1 h2 h3 h4 h5 h6 header li main nav ol option p pre section summary "
              "table td th tr ul".split())
_SKIP = {"head", "script", "style", "noscript", "svg", "title", "textarea", "code", "pre", "q", "blockquote"}
_END = re.compile(r'(?<=[.!?。！？])(?=\s|$)|\n')


@dataclass(slots=True)
class _Slot:
    element: object
    attribute: str
    text: str


@dataclass(slots=True)
class _Run:
    block: object
    reason: str
    slots: list[_Slot]

    def text(self):
        # Keep code point offsets unchanged. Only a real br creates a line boundary.
        return "".join(s.text.replace("\n", " ") if s.element is not None else "\n" for s in self.slots)

    def cut(self, ranges):
        """Intersect sorted, disjoint sentence ranges with each slot in one pass."""
        start = i = 0
        for slot in self.slots:
            end = start + len(slot.text)
            if slot.element is not None:
                kept = []
                pos = start
                while i < len(ranges) and ranges[i][0] < end:
                    left, right = ranges[i]
                    if left > pos:
                        kept.append(slot.text[pos-start:left-start])
                    pos = max(pos, right)
                    if right > end:
                        break
                    i += 1
                if pos > start:
                    kept.append(slot.text[pos-start:])
                    setattr(slot.element, slot.attribute, "".join(kept))
            start = end


def _runs(doc, measured):
    index = {} if measured else _index(doc)
    current = None

    def text(el, attr, state, block):
        nonlocal current
        value = getattr(el, attr)
        if not value:
            return
        reason = state.reason()
        if not reason:
            current = None
            return
        if current is None or current.reason != reason or current.block is not block:
            current = _Run(block, reason, [])
            runs.append(current)
        current.slots.append(_Slot(el, attr, value))

    def visit(el, parent, block):
        nonlocal current
        if not isinstance(el.tag, str):
            return
        if el.tag in _SKIP:
            current = None
            return
        if el.tag == "br":
            if current is not None:
                current.slots.append(_Slot(None, "", "\n"))
            return
        if el.tag in _BLOCKS:
            current = None
            block = el
        if measured:
            css = dict(field.split(":", 1) for field in el.attrib.pop("data-pagelamp-v", "").split(";")
                       if ":" in field)
        else:
            css = _style(el, index)
        state = _visibility(el, parent, css, measured)
        closed = el.tag == "details" and "open" not in el.attrib
        heading = el.find("summary") if closed else None
        content = replace(state, box=state.box or "closed details") if closed else state
        text(el, "text", content, block)
        for child in el:
            visit(child, state if child is heading else content, block)
            text(child, "tail", content, block)
        if el.tag in _BLOCKS:
            current = None

    runs = []
    visit(doc, _Style(), doc)
    return runs


def _sentences(text):
    """Yield [start, end) in the original string. Newlines here represent br."""
    start = 0
    for boundary in _END.finditer(text):
        end = boundary.start()
        if end > start:
            yield start, end
        start = boundary.end()
    if start < len(text):
        yield start, len(text)


def _spans(text):
    pending = None
    for a, b in _sentences(text):
        raw = text[a:b]
        if not raw.strip():
            continue
        a += len(raw) - len(raw.lstrip())
        b -= len(raw) - len(raw.rstrip())
        line = text[a:b]
        if looks_like_instruction(line):
            yield a, b
        elif pending is not None and looks_like_instruction(text[pending:b]):
            yield pending, b
        else:
            # "Hey ChatGPT!" can introduce an imperative. Never merge
            # an already complete statement with the next line.
            pending = a if (line[-1] not in ".!?。！？" or _SALUTATION.fullmatch(_normal(line))) else None
            continue
        pending = None


def _record(found, text, reason, instruction):
    sample = " ".join(text.split())
    if sample:
        found.append({"how": reason, "chars": len(sample), "text": sample[:MAX_SAMPLE],
                      "instruction": instruction})


def drop_hidden_html(html: str, *, browser: bool = False) -> tuple[str, list[dict]]:
    """Return filtered HTML and evidence. HTTP input never supplies measurements."""
    if not html.strip():
        return html, []
    try:
        return _filter_document(html, browser)
    except (ValueError, OverflowError, RecursionError):
        # Broken CSS or markup should not turn a readable page into a failed fetch.
        return html, []


def _filter_document(html: str, browser: bool):
    doc = _parse(html)
    if doc is None:
        return html, []
    measured = browser and doc.attrib.pop("data-pagelamp-measured", None) == "1"
    found = []
    previous = None
    for run in _runs(doc, measured):
        text = run.text()
        if not text.strip():
            continue
        if run.reason == "zero-size text":
            _record(found, text, run.reason, looks_like_instruction(text))
            run.cut([(0, len(text))])
            previous = None
            continue
        cuts = list(_spans(text))
        # The only cross-block case is two adjacent hidden paragraphs,
        # the first consisting solely of an explicit salutation.
        if (previous is not None and run.block.tag == "p" and run.block.getprevious() is previous.block
                and previous.reason == run.reason and not (previous.block.tail or "").strip()):
            a, b = next(_sentences(text))
            pair = previous.text() + " " + text[a:b]
            if not any(lo < b for lo, _ in cuts) and looks_like_instruction(pair):
                previous.cut([(0, len(previous.text()))])
                run.cut([(a, b)] + cuts)
                _record(found, pair, run.reason, True)
                for lo, hi in cuts:
                    _record(found, text[lo:hi], run.reason, True)
                previous = None
                continue
        previous = run if run.block.tag == "p" and _SALUTATION.fullmatch(_normal(text)) else None
        if cuts:
            for a, b in cuts:
                _record(found, text[a:b], run.reason, True)
            run.cut(cuts)
    if not found and not measured:
        return html, []
    if measured:
        # Skipped subtrees (code, SVG and head) can carry annotations too.
        for el in doc.iter():
            if isinstance(el.tag, str):
                el.attrib.pop("data-pagelamp-v", None)
    import lxml.html

    return lxml.html.tostring(doc, encoding="unicode"), found


def summary(found: list[dict], invisible_chars: int) -> dict:
    """What goes into the Page: counts plus the first few passages left out. The
    sample text is the page's own hidden text: treat it as untrusted."""
    return {
        "passages": len(found),
        "chars": sum(f["chars"] for f in found),
        "instructions": sum(1 for f in found if f["instruction"]),
        "invisible_chars": invisible_chars,
        "samples": sorted(found, key=lambda f: (not f["instruction"], -f["chars"]))[:MAX_REPORTED],
    }
