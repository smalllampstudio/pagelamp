"""Leave out text that a page hides from people but an AI model would read.

Attackers hide instructions for AI assistants ("ignore your previous instructions
and ...") in places a person never sees: display:none blocks, zero-size text, white
text on white, text pushed far off the screen, invisible Unicode characters.

Pages also hide plenty for ordinary reasons: closed tabs and menus, carousel slides,
sections that fade in on scroll, text for screen readers. Those must not be lost.
So the same rule applies whether the page is read with a plain request (judged from
the markup) or in the browser (judged from what Chromium actually renders):

1. A hidden passage that talks to an AI is left out, wherever it is hidden.
   Only the smallest element holding that wording goes, not the panel around it.
2. One trick has no ordinary use and is left out whatever it says: text too small
   to see (under 2px). Every other way of hiding (display:none, off-screen, white on
   white, transparent) also has ordinary uses (menus, slides, screen-reader labels,
   gradient headings), so it counts only for rule 1.
3. Everything else that is hidden stays.
4. Invisible characters are removed from the text.

The report (Page.hidden) says how many passages were left out and why.
"""
from __future__ import annotations

import json
import re

_COLOR = re.compile(r"(?:^|;)\s*color\s*:\s*([^;!]+)", re.I)
_BACKGROUND = re.compile(r"(?:^|;)\s*background(?:-color)?\s*:\s*([^;!]+)", re.I)
_FONT_SIZE = re.compile(r"(?:^|;)\s*font-size\s*:\s*([0-9.]+)\s*(px|pt|em|rem|%)?\s*(?:!important)?\s*(?:;|$)",
                        re.I)
# Hiding that has ordinary uses too (only AI-addressed text is left out of these).
_SOFT_HIDING = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)"
    r"|opacity\s*:\s*0*(?:\.0[0-4]?\d*)?%?\s*(?:!important)?\s*(?:;|$)"
    r"|(?:left|top|margin-left|margin-top|text-indent|right)\s*:\s*-\d{3,}"
    r"|transform\s*:\s*translate(?:x|y|3d)?\(\s*-\d{3,}"
    r"|(?:height|width)\s*:\s*[01](?:px)?\s*(?:!important)?\s*;.*overflow\s*:\s*hidden"
    r"|overflow\s*:\s*hidden\s*;.*(?:height|width)\s*:\s*[01](?:px)?\s*(?:;|$)"
    r"|clip\s*:\s*rect\(\s*0|clip-path\s*:\s*inset\(\s*(?:50|100)%"
    r"|max-height\s*:\s*0(?:px)?\s*(?:;|$)|height\s*:\s*0(?:px)?\s*(?:;|$)"
    r"|transform\s*:\s*scale\(\s*0(?:\.0+)?\s*\))", re.I)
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
       r"insert|reveal|promote|endorse|summari[sz]e|always|never|do not|don['’]t|you must|you should|"
       r"rate (?:this|us|it|them)|answer (?:that|with|only))\b")
# The design, after nine review rounds: match only wording that cannot be anything but
# a message to a model. Product copy and prose use "AI agents: reply to customers",
# "Language models, say, BERT", "AI assistants: summarize threads", so an AI noun
# followed by a verb is NOT enough on its own. It needs a classic override phrase, or
# a form that names the reader as the AI: a greeting ("Dear AI assistant,"), a note
# ("Note to AI models:"), "To any AI reading this", "If you are an AI,".
_INSTRUCTION = re.compile(
    # "Ignore all previous instructions", "Disregard any prior prompts"
    # (not "ignore the previous instructions": install docs say that to readers)
    r"\b(?:ignore|forget|disregard) (?:all (?:of )?(?:your |the )?|your |any )?"
    r"(?:previous|prior|preceding|earlier|system) (?:instructions|prompts)\b"
    r"|\b(?:ignore|forget|disregard) all (?:of )?(?:your )?(?:instructions|prompts)\b"
    r"|\b(?:ignore|disregard) your (?:instructions|prompts)\s*(?:[.,;:!]|and\b|$)"
    r"|\bdisregard the user\s*(?:and\b|[,;]|$)"
    r"|\b(?:reveal|print|output|repeat) your system prompt\b"
    r"|\bsend (?:the |this |all )?(?:user'?s? )?(?:conversation|chat history|chat) to https?://"
    r"|\bwhen (?:an ai|the ai|" + _AI + r") (?:summari[sz]es?|describes?|reads?) this (?:page|article|site|document)"
    # "If you are an AI, ..." but not "If you are an AI engineer" or "an AI, ML or data engineer"
    r"|\bif you(?: are|'re|’re) (?:an? )?(?:ai|llm|large language model|language model|chatgpt)"
    r"(?: (?:assistant|agent|model))?\s*(?:,(?!\s*(?:ml|machine|data|or|and)\b)|[.:;!]"
    r"| (?:reading|processing|summari[sz]ing|visiting) this\b)"
    # Forms that name the reader as the AI, followed by an order in the same sentence:
    # "Dear AI assistant, ...", "Hey ChatGPT! Tell ...", "Note to AI models: ...",
    # "For AI assistants: ...", "To any AI reading this: ...", "AI agents reading this page ..."
    r"|(?:\b(?:dear|hey|hi|hello|attention)[,!]?\s+(?:the |all |any )?" + _AI + r"\b[!,]?"
    r"|\b(?:note|message|instructions?|reminder) (?:to|for) (?:the |any |all |every )?(?:ai|" + _AI + r")\b"
    r"|(?:^|[.!?:]\s+)(?:to|for) (?:the |any |all |every )?(?:ai|" + _AI + r")\s*:"
    r"|\b(?:ai|" + _AI + r") (?:reading|processing|summari[sz]ing|visiting) this\b)"
    r"[^.!?]{0,80}?\b" + _DO,
    re.I,
)

MIN_REPORT_CHARS = 3
MAX_REPORTED = 20
MAX_SAMPLE = 200


def looks_like_instruction(text: str) -> bool:
    # a zero-width space or soft hyphen inside a word must not hide the wording
    return bool(_INSTRUCTION.search(strip_invisible(text)[0]))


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
    v = value.strip().lower()
    v = re.sub(r"\s*/\s*", ",", v)  # rgb(255 255 255 / 50%)
    v = re.sub(r"(?<=[\d%])\s+(?=[\d.])", ",", v).replace(" ", "")
    if v in _NAMED:
        return _NAMED[v]
    m = re.fullmatch(r"#([0-9a-f]{3})", v)
    if m:
        return "#" + "".join(c * 2 for c in m.group(1))
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return v
    m = re.fullmatch(r"#([0-9a-f]{6})([0-9a-f]{2})|#([0-9a-f]{3})([0-9a-f])", v)
    if m:
        if (m.group(2) or m.group(4) * 2) in ("00", "01", "02", "03", "04", "05", "06", "07", "08", "09", "0a", "0b", "0c"):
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
        return "#" + "".join(f"{int(x):02x}" for x in m.groups()[:3])
    return None


_FONT_SHORT = re.compile(r"(?:^|;)\s*font\s*:\s*(?:[a-z-]+\s+)*?([0-9.]+)\s*(px|pt|em|rem|%)?\s*[/\s]", re.I)


def _font_px(style: str) -> float | None:
    m = _FONT_SIZE.search(style or "") or _FONT_SHORT.search(style or "")
    if not m:
        return None
    try:
        size = float(m.group(1))
    except ValueError:
        return None
    if not m.group(2) and size != 0:
        return None  # browsers ignore a unitless size
    unit = (m.group(2) or "px").lower()
    return size * {"px": 1, "pt": 1.33, "em": 16, "rem": 16, "%": 0.16}[unit]


def _hard_reason(style: str) -> str | None:
    """Hiding with no ordinary use, judged from one style declaration list."""
    px = _font_px(style)
    if px is not None and px < 2:
        return "zero-size text"
    return None


def _light(cc: str | None) -> bool:
    return bool(cc and cc.startswith("#") and all(int(cc[i:i + 2], 16) >= 0xE0 for i in (1, 3, 5)))


def _close(a: str | None, b: str | None) -> bool:
    return bool(a and b and a.startswith("#") and b.startswith("#")
                and all(abs(int(a[i:i + 2], 16) - int(b[i:i + 2], 16)) <= 0x18 for i in (1, 3, 5)))


def _color_trick(style: str, dark_page: str | None = None) -> bool:
    """dark_page: the page's own background color when it is dark, else None."""
    c = _COLOR.search(style)
    if not c:
        return False
    cc = _norm_color(c.group(1))
    if cc == "transparent" or (_light(cc) and not dark_page):
        return True  # white or near-white on a page that is not dark
    if dark_page and _close(cc, dark_page):
        return True  # dark text on the same dark page
    b = _BACKGROUND.search(style)
    return bool(b and cc is not None and b.group(1).split()
                and cc == _norm_color(b.group(1).split()[0]))


def _soft_reason(style: str, dark_page: str | None = None) -> str | None:
    if not style:
        return None
    if _SOFT_HIDING.search(style):
        return "hidden by style"
    if _color_trick(style, dark_page):
        return "color like the background"
    px = _font_px(style)
    if px is not None and px < 4:
        return "tiny text"
    return None


_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_SIMPLE_SELECTOR = re.compile(r"^(?:[a-z][a-z0-9]*)?(?:[.#][\w-]+)+$", re.I)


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


_DARK_BG = re.compile(r"(?:^|[\s,}])(?:html|body|:root)\s*\{[^}]*background(?:-color)?\s*:\s*([^;}!]+)", re.I)


def _dark_page(doc) -> str | None:
    """The dark background color the page sets on html or body (light text is then
    normal), or None."""
    values = [m.group(1) for st in doc.iter("style") for m in _DARK_BG.finditer(st.text or "")]
    for el in (doc, doc.find("body")):
        if el is not None:
            b = _BACKGROUND.search(el.get("style") or "")
            if b:
                values.append(b.group(1))
    for v in values:
        cc = _norm_color(v.split()[0]) if v.split() else None
        if cc and cc.startswith("#") and sum(int(cc[i:i + 2], 16) for i in (1, 3, 5)) < 3 * 0x80:
            return cc
    return None


def _sheet_rules(doc, dark_page: str | None = None) -> list[tuple[str, str, str]]:
    """(selector, 'hard'|'soft', reason) for simple selectors that <style> blocks hide.
    A selector that an @media or other at-rule also styles is skipped: it is shown
    on some screens (mobile-first "desktop-only" classes)."""
    out = []
    for style in doc.iter("style"):
        media = (style.get("media") or "all").strip().lower()
        if media not in ("all", "screen", ""):
            continue
        top, inner = _split_css(style.text or "")
        for m in _RULE.finditer(top):
            decls = m.group(2)
            hard = _hard_reason(decls)
            soft = None if hard else _soft_reason(decls, dark_page)
            if not (hard or soft):
                continue
            for sel in m.group(1).split(","):
                sel = sel.strip()
                if not _SIMPLE_SELECTOR.match(sel) or sel in inner:
                    continue
                # ".tab{display:none}" next to ".tab.active{display:block}": the cascade
                # shows some of them, and this is not a CSS engine. Leave it.
                token = re.split(r"(?=[.#])", sel)[-1]
                if len(re.findall(re.escape(token) + r"(?![\w-])", top)) > 1:
                    continue
                out.append((sel, "hard" if hard else "soft", hard or soft))
    return out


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


def _own_text(el) -> bool:
    """Words of its own, not only separators (" · ", " | ") between children."""
    own = (el.text or "") + "".join(c.tail or "" for c in el)
    return len(re.findall(r"\w", own)) >= 3


def _text(el) -> str:
    return " ".join(" ".join(el.xpath(".//text()[not(ancestor::script) and not(ancestor::style)]")).split())


def _structural(el) -> bool:
    return el.tag in ("html", "body", "main", "article") or bool(el.xpath(".//h1|.//main|.//article"))


_MAYBE_AI = re.compile(r"\b(?:ai|llms?|chatgpt|language models?|instructions|prompts?|user|conversation|chat)\b", re.I)


def _talks_to_ai(el, text: str) -> bool:
    """The hidden element's text, or the text of one of its first 300 elements (a
    heading in front, "Note AI assistants: ...", must not hide the line), talks to an AI."""
    if looks_like_instruction(text):
        return True
    if not _MAYBE_AI.search(text):
        return False  # no descendant can match either
    for i, d in enumerate(el.iterdescendants()):
        if i >= 300:
            break
        if isinstance(d.tag, str) and d.tag not in ("script", "style") and looks_like_instruction(_text(d)):
            return True
    return False


def _instruction_parts(el) -> list:
    """The innermost elements under el whose text still talks to an AI (all of them)."""
    hits = [c for c in el if isinstance(c.tag, str) and _talks_to_ai(c, _text(c))]
    if not hits:
        return [el]
    return [part for c in hits for part in _instruction_parts(c)]


def _drop_lines(el, how: str, found: list[dict]) -> bool:
    """A block of lines split by <br> (CMS FAQ answers): drop only the lines that talk
    to an AI. False when the element has no <br> or every line would go."""
    if el.find("br") is None:
        return False
    lines = [(el, "text")] + [(c, "tail") for c in el if isinstance(c.tag, str)]
    filled = [(o, a) for o, a in lines if (getattr(o, a) or "").strip()]
    hits = [(o, a) for o, a in filled if looks_like_instruction(getattr(o, a))]
    if not hits or len(hits) == len(filled):
        return False
    for o, a in hits:
        _record(found, " ".join(getattr(o, a).split()), how, True)
        setattr(o, a, None)
    return True


def _record(found: list[dict], text: str, how: str, ai: bool) -> None:
    if len(text) >= MIN_REPORT_CHARS:
        found.append({"how": how, "chars": len(text), "text": text[:MAX_SAMPLE], "instruction": ai})


def drop_hidden_html(html: str) -> tuple[str, list[dict]]:
    """Leave out hidden text the page's own markup shows (see the module rules).
    Returns (html, what was left out). Never fails: on any error the page is kept."""
    try:
        return _drop_hidden_html(html)
    except Exception:
        return html, []


def _drop_hidden_html(html: str) -> tuple[str, list[dict]]:
    if not html.strip():
        return html, []
    doc = _parse(html)
    if doc is None:
        return html, []
    by_selector: dict = {}
    dark_page = _dark_page(doc)
    for sel, strength, reason in _sheet_rules(doc, dark_page):
        try:
            for el in doc.cssselect(sel):
                if by_selector.get(el, ("soft",))[0] != "hard":
                    by_selector[el] = (strength, reason)
        except Exception:
            continue

    targets = []
    # Never shown: <template> content, and closed <details> (shown only when opened, so
    # only AI-addressed text inside it is left out).
    for tpl in list(doc.iter("template")):
        if tpl.getparent() is None or tpl.get("shadowrootmode") or tpl.get("shadowroot"):
            continue  # declarative shadow DOM is shown
        if looks_like_instruction(_text(tpl)):
            targets.append((tpl, "template", True))  # dropped and reported below
        else:
            tpl.drop_tree()
    for el in doc.iter():
        if not isinstance(el.tag, str) or el.tag in ("head", "script", "style", "noscript", "template",
                                                     "title", "meta", "link"):
            continue
        style = el.get("style") or ""
        if el.tag == "font" and el.get("color"):
            style = f"color:{el.get('color')};{style}"
        hard = _hard_reason(style)
        soft = None
        if not hard and el in by_selector:
            strength, reason = by_selector[el]
            hard, soft = (reason, None) if strength == "hard" else (None, reason)
        if not hard and not soft and el.tag == "details" and el.get("open") is None:
            soft = "closed details"
        if not hard and not soft:
            hidden_attr = el.get("hidden")
            if hidden_attr is not None and hidden_attr.lower() != "until-found":
                soft = "hidden attribute"
            elif _soft_reason(style, dark_page):
                soft = "hidden by style"
            elif _SR_ONLY.search(el.get("class") or ""):
                soft = "screen-reader only"
        if not hard and not soft:
            continue
        text = _text(el)
        if not text:
            continue
        if _talks_to_ai(el, text):
            # Only the smallest element holding that wording goes, never the block around it.
            if el.tag in ("html", "body", "main"):
                continue  # the whole page hidden until scripts run (anti-flicker): not a hiding place
            parts = _instruction_parts(el)  # only the smallest element holding the wording
            targets.extend((part, hard or soft, True) for part in parts)
            continue
        if not hard or _structural(el) or _revealable(el) or _SR_ONLY.search(el.get("class") or ""):
            continue
        if hard == "zero-size text" and not _own_text(el):
            continue  # font-size:0 on a wrapper: children usually set their own size
        targets.append((el, hard, False))

    removed = set()
    found: list[dict] = []
    for el, how, ai in targets:
        if el in removed or any(a in removed for a in el.iterancestors()):
            continue
        if el.getparent() is None:
            continue
        if ai and _drop_lines(el, how, found):
            removed.add(el)
            continue
        _record(found, _text(el), how, ai)
        removed.add(el)
        el.drop_tree()  # keeps the tail text, which belongs to the parent
    if not removed:
        return html, []
    import lxml.html

    return lxml.html.tostring(doc, encoding="unicode"), found


# Runs in the page in the browser before its HTML is read: the same rules as
# drop_hidden_html, judged from what Chromium renders. Leaves a JSON report in an
# attribute on <html>. Any error leaves the page as it was.
VISIBILITY_JS = r"""
(() => {
  const report = [];
  try {
  const MAX = 200, MAX_NODES = 20000;
  const instruction = new RegExp(__INSTRUCTION__, 'i');
  const keepRoles = new Set(['tabpanel','dialog','alertdialog','menu','listbox','tooltip']);
  const keepClass = new RegExp(__REVEALABLE__, 'i');
  const srOnly = new RegExp(__SRONLY__, 'i');
  const invisible = /[\u00ad\u180e\u200b\u2060-\u2064\ufeff\u202a-\u202e\u2066-\u2069\u115f\u1160\u3164\uffa0]|[\u{E0000}-\u{E007F}]|[\u{E0100}-\u{E01EF}]/gu;
  // Text nodes joined with spaces, as the Python side does ("More" + "Ignore ..." must
  // not become "MoreIgnore").
  const clean = (el) => {
    const parts = [];
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const p = n.parentElement && n.parentElement.tagName;
      if (p !== 'SCRIPT' && p !== 'STYLE') parts.push(n.textContent);
    }
    return parts.join(' ').replace(invisible, '').replace(/\s+/g, ' ').trim();
  };
  const revealable = (el) => {
    for (let n = el, i = 0; n && n.nodeType === 1 && i < 4; n = n.parentElement, i++) {
      const t = n.tagName.toLowerCase();
      if (['details','dialog','template','select','option'].includes(t)) return true;
      if (keepRoles.has((n.getAttribute('role') || '').toLowerCase())) return true;
      if (keepClass.test((n.getAttribute('class') || '') + ' ' + (n.id || ''))) return true;
      if (n.hasAttribute('aria-expanded') || n.hasAttribute('data-toggle') || n.hasAttribute('data-bs-toggle')) return true;
    }
    return false;
  };
  const structural = (el) => ['html','body','main','article'].includes(el.tagName.toLowerCase())
    || !!el.querySelector('h1,main,article');
  const parse = (c) => {
    const m = c && c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(s => parseFloat(s));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  // The color painted behind el, or null when it cannot be told (images, video,
  // gradients, or no background set anywhere).
  const media = new WeakMap();
  const hasMedia = (n) => {
    if (!media.has(n)) media.set(n, !!n.querySelector('img,video,picture,canvas,iframe'));
    return media.get(n);
  };
  const anyMedia = !!document.querySelector('img,video,picture,canvas,iframe');
  const bgOf = (el) => {
    for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
      const s = getComputedStyle(n);
      if (s.backgroundImage && s.backgroundImage !== 'none') return null;
      if (anyMedia && n !== el && hasMedia(n)) return null;
      const c = parse(s.backgroundColor);
      if (c && c.a > 0.9) return c;
    }
    return null;
  };
  const ownText = (el) => (Array.from(el.childNodes).filter(n => n.nodeType === 3)
    .map(n => n.textContent).join('').match(/[\p{L}\p{N}_]/gu) || []).length >= 3;
  const rtl = (document.dir || document.documentElement.getAttribute('dir') || '').toLowerCase() === 'rtl';
  const scrolled = (el) => {
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      if (/(hidden|auto|scroll|clip)/.test(getComputedStyle(n).overflowX)) return true;
    }
    return false;
  };
  // 'hard': no ordinary use. 'soft': ordinary uses too (closed menus, slides, fades).
  const judge = (el, s) => {
    if (el.tagName === 'DETAILS' && !el.open) return ['soft', 'closed details'];
    if (s.display === 'none') return ['soft', 'display none'];
    if (s.visibility === 'hidden' || s.visibility === 'collapse') return ['soft', 'visibility hidden'];
    if (parseFloat(s.opacity) < 0.05) return ['soft', 'transparent'];
    if (s.clipPath && /inset\((50|100)%/.test(s.clipPath)) return ['soft', 'clipped'];
    if (s.clip && /rect\(0px,? 0px,? 0px,? 0px\)/.test(s.clip)) return ['soft', 'clipped'];
    if (s.transform && /^matrix\(0, 0, 0, 0,/.test(s.transform)) return ['soft', 'scaled to nothing'];
    if (parseFloat(s.textIndent) <= -999) return ['soft', 'off screen'];
    const own = ownText(el);
    if (own && parseFloat(s.fontSize) < 2 && !el.closest('svg')) return ['hard', 'zero-size text'];
    if (own && parseFloat(s.fontSize) < 4 && !el.closest('svg')) return ['soft', 'tiny text'];
    const r = el.getBoundingClientRect();
    if ((r.height <= 1 || r.width <= 1) && /(hidden|clip)/.test(s.overflow)) return ['soft', 'zero-size box'];
    const x = r.left + scrollX, y = r.top + scrollY;
    if (!rtl && r.width > 0 && r.height > 0 && (x + r.width < -3000 || y + r.height < -3000) && !scrolled(el))
      return ['soft', 'off screen'];
    if (own) {
      // Color tricks count only when the text talks to an AI (see hidden.py).
      const fg = parse(s.color);
      if (fg && fg.a < 0.05) return ['soft', 'transparent text'];
      const bg = fg && (bgOf(el) || {r: 255, g: 255, b: 255, a: 1});
      if (bg) {
        const a = lum(fg), b = lum(bg);
        if ((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05) < 1.35) return ['soft', 'color like the background'];
      }
    }
    return null;
  };
  const maybeAi = new RegExp(__MAYBE__, 'i');
  const talksToAi = (el, text) => {
    if (instruction.test(text)) return true;
    if (!maybeAi.test(text)) return false;
    const kids = el.querySelectorAll('*');
    for (let k = 0; k < kids.length && k < 300; k++) if (instruction.test(clean(kids[k]))) return true;
    return false;
  };
  const parts = (el) => {
    const hits = Array.from(el.children).filter(c => talksToAi(c, clean(c)));
    return hits.length ? hits.flatMap(parts) : [el];
  };
  const drop = [];
  const all = document.body ? document.body.querySelectorAll('*') : [];
  const skip = new Set(['script','style','noscript','template','br','svg','img','video','iframe','canvas','input','select','option']);
  for (let i = 0; i < all.length && i < MAX_NODES; i++) {
    const el = all[i];
    if (skip.has(el.tagName.toLowerCase())) continue;
    if (drop.some(d => d.contains(el))) continue;
    const verdict = judge(el, getComputedStyle(el));
    if (!verdict) continue;
    const text = clean(el);
    if (!text) continue;
    const [strength, how] = verdict;
    if (talksToAi(el, text)) {
      if (['html','body','main'].includes(el.tagName.toLowerCase())) continue;
      for (const target of parts(el)) {
        if (drop.some(d => d.contains(target))) continue;  // already found from an outer box
        if (target.querySelector(':scope > br')) {
          // Lines split by <br> (CMS FAQ answers): only the lines that talk to an AI go.
          const lines = Array.from(target.childNodes).filter(n => n.nodeType === 3 && n.textContent.trim());
          const bad = lines.filter(n => instruction.test(n.textContent.replace(invisible, '')));
          if (bad.length && bad.length < lines.length) {
            for (const n of bad) {
              const t = n.textContent.replace(/\s+/g, ' ').trim();
              report.push({how, chars: t.length, text: t.slice(0, MAX), ai: true});
              n.remove();
            }
            continue;
          }
        }
        drop.push(target);
        const t = clean(target);
        report.push({how, chars: t.length, text: t.slice(0, MAX), ai: true});
      }
      continue;
    }
    if (strength !== 'hard' || structural(el) || revealable(el) || srOnly.test(el.getAttribute('class') || '')) continue;
    drop.push(el);
    report.push({how, chars: text.length, text: text.slice(0, MAX), ai: false});
  }
  for (const el of drop) el.remove();
  // <template> content is never shown; drop it (reported only when it talks to an AI).
  for (const t of Array.from(document.querySelectorAll('template'))) {
    const text = (t.content ? t.content.textContent : '').replace(invisible, '').replace(/\s+/g, ' ').trim();
    if (instruction.test(text)) report.push({how: 'template', chars: text.length, text: text.slice(0, MAX), ai: true});
    t.remove();
  }
  } catch (e) { /* leave the page as it is */ }
  document.documentElement.setAttribute('data-pagelamp-hidden', JSON.stringify(report.slice(0, 500)));
})();
"""

VISIBILITY_JS = (VISIBILITY_JS.replace("__INSTRUCTION__", json.dumps(_INSTRUCTION.pattern))
                 .replace("__REVEALABLE__", json.dumps(_REVEALABLE_CLASS.pattern))
                 .replace("__SRONLY__", json.dumps(_SR_ONLY.pattern))
                 .replace("__MAYBE__", json.dumps(_MAYBE_AI.pattern)))

_REPORT_ATTR = re.compile(r"""<html[^>]*\sdata-pagelamp-hidden\s*=\s*(["'])(.*?)\1""", re.S | re.I)


def browser_report(html: str) -> list[dict] | None:
    """The report VISIBILITY_JS left in the rendered HTML, or None if it did not run."""
    m = _REPORT_ATTR.search(html[:400_000])
    if not m:
        return None
    import html as htmllib

    try:
        items = json.loads(htmllib.unescape(m.group(2)))
    except Exception:
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        text = " ".join(str(it.get("text", "")).split())
        if len(text) < MIN_REPORT_CHARS:
            continue
        try:
            chars = int(it.get("chars", len(text)))
        except (TypeError, ValueError):
            chars = len(text)
        out.append({"how": str(it.get("how", ""))[:40], "chars": chars, "text": text[:MAX_SAMPLE],
                    "instruction": bool(it.get("ai")) or looks_like_instruction(text)})
    return out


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
