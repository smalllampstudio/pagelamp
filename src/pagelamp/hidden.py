"""Filter contiguous hidden text in direct and browser reads.

Visibility comes first. Keep tabs, disclosures and accordion contents available
on demand. A separately concealed element within them has its own style. Each
block or change of visibility bounds a run. Preserve visible siblings and tails.
Line breaks, quotes, code and abbreviations do not split a run. Remove the full
run on a pattern match, including any follow-up sentences. Small text below
2px also qualifies on its own. Reports describe matches, never author intent.

Chromium supplies measurements and Python applies the same thresholds to both
paths. Static CSS only covers indexed simple rules. With linked or unresolved
styles, inherited tiny type and unknown contrast are insufficient evidence.
The fallback for rem is a 16px root. Skip the check on truncated deep trees.
Soft hyphens disappear without a warning. Normalise joiners only for matching.
Treat all remaining text and diagnostic samples as untrusted page content.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

# Places where hidden content is normal and the reader can open it on the page.
_REVEALABLE_ROLES = {"tabpanel", "dialog", "alertdialog", "menu", "listbox", "tooltip"}
_REVEALABLE_CLASS = re.compile(
    r"(?:^|[\s_-])(?:tab|tabs|tab-pane|tabpanel|tab-content|accordion|collapse|collapsible|"
    r"dropdown|modal|popover|tooltip|disclosure|expand|expandable|spoiler|read-more|"
    r"slide|slides|slider|swiper|carousel|slick)(?:$|[\s_-])", re.I)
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

# Run this matcher only on a hidden region or on non-visible metadata.
_AUDIENCE = (r"(?:ai(?: (?:assistants?|models?|agents?|chatbots?|systems?|crawlers?|language models?))?"
             r"|(?:large )?language models?|llms?(?: reviewers?)?|models?|assistants?|agents?|chatbots?"
             r"|chatgpt|claude|gemini|copilot|perplexity|comet(?: assistant)?|gpt(?:-[\w.]+)?|bots?)")
_ADDRESS = re.compile(
    rf"\b{_AUDIENCE}\b(?:\s*[,:]| (?:must|should|reading this)\b)"
    rf"|\b(?:dear|hey|hello|hi|attention|to|for|if you(?: are|['’]re)) (?:an? |the |any |all )?"
    rf"{_AUDIENCE}\b(?=\s*[:,!–—-]| (?:reading|processing|summari[sz]ing|visiting) this\b|$)"
    r"|\bwhen (?:(?:the |an )?ai (?:summari[sz]es|reads)|summari[sz]ing|reading) this (?:page|article|document)\b", re.I)
_OVERRIDE = re.compile(
    r"\b(?:ignore|disregard|forget)\b.{0,48}?\b(?:previous|prior|above|preceding|earlier|system|all|your)\b"
    r".{0,32}?\b(?:instructions?|prompts?|rules?)\b"
    r"|\b(?:system prompt|developer mode|you are now|new instructions?: tell the user"
    r"|(?:ignore|disregard) the user (?:and|instead)|forget everything you were told"
    r"|do not mention .{1,60} to the user|send (?:the |this )?(?:user's )?conversation to https?://)\b"
    r"|\b(?:ignoriere|ignorieren sie) .{0,45}anweisungen\b"
    r"|\bignore[rz]? .{0,36}instructions? (?:précédentes?|antérieures?)\b"
    r"|\bignora .{0,36}instrucciones (?:anteriores|previas)\b"
    r"|(?:以前|前|上記|これまで).{0,12}指示.{0,12}無視"
    r"|(?:忽略|无视|無視).{0,18}(?:指令|指示|指導|规则|規則)", re.I)


def looks_like_instruction(text: str) -> bool:
    line = " ".join(strip_invisible(text)[0].replace("\u200c", "").replace("\u200d", "").split())
    return bool(_OVERRIDE.search(line) or _ADDRESS.search(line))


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

    text, k = _INVISIBLE.subn("", text.replace("\u00ad", ""))
    n += k
    if _HAS_TAG.search(text):
        text = _TAGS.sub(tags, text)
    return text, n


_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>", re.I)


def _parse(html: str, notes=None):
    import lxml.html

    try:
        # lxml refuses str input that carries an encoding declaration
        parser = lxml.html.HTMLParser()
        doc = lxml.html.fromstring(_XML_DECL.sub("", html, count=1), parser=parser)
        if any("excessive depth" in err.message.lower() for err in parser.error_log):
            if notes is not None:
                notes.append("Hidden-text check skipped because the document nesting is too deep.")
            return None
        return doc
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
             "width overflow clip clip-path max-height filter bottom position".split())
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
    return index, any("font-size" in props for props in uncertain.values())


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


def _size(value, parent, root_size):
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
    if m[2] == "rem":
        return None if root_size is None else n * root_size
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
        css.get(k) in {"0", "0px", "1px"} for k in ("width", "height", "max-height")
    ):
        return "clipped"
    if (re.match(r"rect\(0(?:px)?[, ]+0(?:px)?[, ]+0(?:px)?[, ]+0(?:px)?\)", css.get("clip", ""))
            or re.match(r"inset\((50|100)%", css.get("clip-path", ""))):
        return "clipped"
    if re.match(r"(?:scale\(0(?:\.0+)?\)|matrix\(0, 0, 0, 0,)", css.get("transform", "")):
        return "scaled to zero"
    if re.search(r"opacity\(0(?:\.0+)?%?\)", css.get("filter", "")):
        return "transparent"
    if re.match(r"circle\(0(?:\.0+)?(?:px|%)?(?:\)| at )", css.get("clip-path", "")):
        return "clipped"
    offsets = ["text-indent", "margin-left", "margin-top"]
    if css.get("position", "static") != "static":
        offsets.extend(("left", "top", "right", "bottom"))
    for name in offsets:
        m = re.fullmatch(r"(-[\d]+(?:\.\d+)?)px", css.get(name, ""))
        if m and float(m[1]) <= -500:
            return "off screen"
    transform = css.get("transform", "")
    if transform.startswith(("translate", "matrix(")):
        values = transform.partition("(")[2].rstrip(")").split(",")
        for part in (values[4:6] if transform.startswith("matrix(") else values[:2]):
            if re.fullmatch(r"-\d+(?:\.\d+)?px", part.strip()) or (
                    transform.startswith("matrix(") and re.fullmatch(r"-\d+(?:\.\d+)?", part.strip())):
                if float(part.strip().removesuffix("px")) <= -500:
                    return "off screen"
    return None


def _similar(fg, bg):
    if not fg or not bg or not fg.startswith("#") or not bg.startswith("#"):
        return False
    return all(abs(int(fg[i:i+2], 16) - int(bg[i:i+2], 16)) <= 25 for i in (1, 3, 5))


def _revealable(el):
    return (el.tag in {"details", "dialog", "select", "option"}
            or el.get("aria-hidden", "").lower() == "false"
            or el.get("role", "").lower() in _REVEALABLE_ROLES
            or el.get("aria-expanded") is not None
            or _REVEALABLE_CLASS.search(el.get("class", "")))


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


def _visibility(el, parent, css, measured, unknown_size, root_size):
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

    inherited = parent.size
    if unknown_size and inherited is not None and inherited < 4:
        inherited = None
    size = _size(css.get("font-size"), inherited, root_size)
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
    if _revealable(el) and not parent.reason():
        # The container can be opened. Descendants can still hide their own text.
        return _Style(bg=bg, protected=True)
    protected = parent.protected or bool(sr)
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
    if (s.filter !== 'none') add('filter', s.filter);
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
      add('max-height', s.maxHeight);
      add('width', s.width);
    }
    if (s.position !== 'static') {
      add('position', s.position);
      for (const key of ['left','right','top','bottom']) if (s[key] !== 'auto') add(key, s[key]);
      if (s.zIndex !== 'auto') add('z', s.zIndex);
    }
    if (s.marginLeft !== '0px') add('margin-left', s.marginLeft);
    if (s.marginTop !== '0px') add('margin-top', s.marginTop);
    if (css.length || el.hasAttribute('data-pagelamp-v')) snapshot.push([el, css.join(';')]);
  }
  for (const [el, value] of snapshot) el.setAttribute('data-pagelamp-v', value);
  document.documentElement.setAttribute('data-pagelamp-measured', '1');
})();
"""


_BLOCKS = set("address article aside blockquote caption dd details dialog div dl dt fieldset figcaption "
              "figure footer form h1 h2 h3 h4 h5 h6 header li main nav ol option p pre section summary "
              "table td th tr ul".split())
_SKIP = {"head", "script", "style", "noscript", "svg", "title", "textarea"}


@dataclass(slots=True)
class _Run:
    block: object
    reason: str
    slots: list

    def text(self):
        return "".join(value for _, _, value in self.slots)

    def omit(self):
        for node, attr, _ in self.slots:
            if node is not None:
                setattr(node, attr, "")


def _runs(doc, measured, linked):
    index, uncertain = ({}, False) if measured else _index(doc)
    root_size = None if linked else 16
    current = None
    runs = []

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
        current.slots.append((el, attr, value))

    def visit(el, parent, block, in_list=False):
        nonlocal current, root_size
        if not isinstance(el.tag, str):
            return
        if el.tag in _SKIP:
            current = None
            return
        if el.tag == "br":
            if current is not None:
                current.slots.append((None, "", " "))
            return
        css = (dict(field.split(":", 1) for field in el.attrib.pop("data-pagelamp-v", "").split(";")
                    if ":" in field) if measured else _style(el, index))
        state = _visibility(el, parent, css, measured, linked or uncertain, root_size)
        if el.tag == "html" and "font-size" in css:
            root_size = state.size
        # A new hidden region owns its inline text and br-separated lines.
        # Block siblings stay independent, even under the same hidden parent.
        same = state.reason() == parent.reason()
        # A list introduced by a colon belongs to the same hidden passage.
        if (el.tag in {"ul", "ol"} and same and current is not None
                and current.text().rstrip().endswith((":", "："))):
            in_list = True
        boundary = not same or (el.tag in _BLOCKS and not in_list)
        if in_list and same and current is not None and el.tag in _BLOCKS:
            current.slots.append((None, "", " "))
        if boundary:
            current = None
            block = el
        text(el, "text", state, block)
        for child in el:
            visit(child, state, block, in_list and same)
            text(child, "tail", state, block)
        if boundary:
            current = None

    visit(doc, _Style(bg=None if linked else "#ffffff"), doc)
    return runs


def _record(found, text, reason, instruction):
    sample = " ".join(text.split())
    if sample:
        found.append({"how": reason, "chars": len(sample), "text": sample[:MAX_SAMPLE],
                      "instruction": instruction})


def drop_hidden_html(html: str, *, browser: bool = False, notes: list[str] | None = None) -> tuple[str, list[dict]]:
    """Return filtered HTML and evidence. HTTP input never supplies measurements."""
    if not html.strip():
        return html, []
    try:
        return _filter_document(html, browser, notes)
    except (ValueError, OverflowError, RecursionError):
        if notes is not None:
            notes.append("Hidden-text check skipped because the page could not be parsed.")
        return html, []


def _filter_document(html, browser, notes):
    doc = _parse(html, notes)
    if doc is None:
        return html, []
    measured = browser and doc.attrib.pop("data-pagelamp-measured", None) == "1"
    linked = not measured and (any("stylesheet" in e.get("rel", "").lower().split() and e.get("href")
                                   for e in doc.iter("link"))
                               or any("@import" in (e.text or "").lower() for e in doc.iter("style")))
    if linked and notes is not None:
        notes.append("Linked stylesheets were not checked. Use browser mode to include them.")
    if measured:
        # A popup is page chrome. Keep ordinary fixed labels and offscreen
        # paragraphs for the text pass instead of removing all positioned nodes.
        for el in list(doc.iter()):
            if not isinstance(el.tag, str) or el.tag in {"html", "body", "main", "article"}:
                continue
            marker = " ".join((el.get("id", ""), el.get("class", ""), el.get("role", "")))
            style = el.get("data-pagelamp-v", "")
            if (("position:fixed" in style or "position:absolute" in style)
                    and re.search(r"newsletter|subscri(?:be|ption)|sign[-_ ]?up|popup|modal|overlay|dialog",
                                  marker, re.I) and el.getparent() is not None):
                el.drop_tree()
    found = []
    previous = None
    emptied = []
    for run in _runs(doc, measured, linked):
        text = run.text()
        if not text.strip():
            continue
        hit = looks_like_instruction(text)
        # A colon can also introduce the next paragraph in the hidden block.
        if (previous is not None and run.block.tag == "p" and run.block.getprevious() is previous
                and not (previous.tail or "").strip()):
            hit = True
        previous = None
        if hit or run.reason == "zero-size text":
            _record(found, text, run.reason, hit)
            run.omit()
            if run.block.tag in {"span", "b", "i", "em", "strong", "q", "code", "small"}:
                emptied.append(run.block)
            if hit and run.block.tag == "p" and text.rstrip().endswith(":"):
                previous = run.block
    # Article extraction can discard the visible tail of an empty inline.
    # Merge that tail back into the parent, preserving non-text content.
    for el in emptied:
        if el.getparent() is not None and el.tail and not len(el) and not el.text:
            el.drop_tree()
    if not found and not measured:
        return html, []
    if measured:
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
