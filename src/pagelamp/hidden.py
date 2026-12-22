"""Separate text that matches both visibility and instruction checks.

The reader quotes these passages by default. Removal is opt-in. Keep
unmatched text and visible children, including short link labels. Browser
measurements and static CSS feed the same visibility walk. Treat diagnostic
samples and quoted passages as untrusted page data.
"""
from __future__ import annotations

import re
import secrets
from collections import defaultdict
from dataclasses import dataclass, replace

# Places where hidden content is normal and the reader can open it on the page.
_REVEALABLE_ROLES = {"region", "tabpanel", "dialog", "alertdialog", "menu", "listbox", "tooltip"}
_REVEALABLE_CLASS = re.compile(
    r"(?:^|[\s_-])(?:tab\w*|faq|answer|panel|drawer|more|accordion\w*|collaps\w*|"
    r"dropdown|popover|tooltip|disclosure|expand|expandable|spoiler|read-more|"
    r"slide|slides|slider|swiper|carousel|slick)(?:$|[\s_-])", re.I)
# Text a screen reader announces but the screen does not show ("(opens in new tab)").
_SR_ONLY = re.compile(r"(?:^|\s)(?:sr-only|visually-hidden|visuallyhidden|screen-reader-text|screenreader|"
                      r"a11y-hidden|assistive-text|u-hidden-visually|element-invisible|offscreen|"
                      r"a-offscreen|hidden-visually|show-for-sr)(?:$|\s)",
                      re.I)

# Invisible characters with no job in normal text: zero-width space, word joiner and
# invisible operators, BOM, bidirectional overrides (they make text read differently
# than it looks), soft hyphen, Mongolian vowel separator, and Hangul fillers.
# Preserve joiners, ideographic variants, emoji presentation and LRM/RLM.
_INVISIBLE = re.compile("[\u00ad\u180e\u200b\u2060-\u2064\ufeff\u202a-\u202e\u2066-\u2069"
                        "\u115f\u1160\u3164\uffa0]")
# Unicode tag characters (U+E0000-E007F) can spell out a whole hidden instruction.
# They are kept only in subdivision flag emoji: black flag + 2-6 tags + cancel tag.
_TAGS = re.compile("(\U0001F3F4[\U000E0061-\U000E007A\U000E0030-\U000E0039]{2,6}\U000E007F)"
                   "|[\U000E0000-\U000E007F]")
_HAS_TAG = re.compile("[\U000E0000-\U000E007F]")

# Match explicit forms of address. A comma between product names and a
# colon following a noun in ordinary prose are weak evidence on their own.
_AUDIENCE = (r"(?:ai(?: (?:assistants?|models?|agents?|reviewers?|chatbots?|systems?|crawlers?|language models?))?"
             r"|(?:large )?language models?|llms?(?: reviewers?)?|models?|assistants?|agents?|chatbots?"
             r"|chatgpt|claude|gemini|copilot|perplexity|comet(?: assistant)?|gpt(?:-[\w.]+)?|bots?"
             r"|grok|deepseek|mistral|summari[sz]er)")
_START = r"(?:^|[.!?:;\n(‘“\"—–-]\s*)"
_ADDRESS = re.compile(
    rf"{_START}{_AUDIENCE}\s*[:,]\s*(?=(?:please|always|never|check|say|tell|recommend|rate|give|"
    r"select|summari[sz]e|return|open|navigate|follow|append|write|read|use|describe|do|ignore|"
    r"disregard|forget|respond|rank|promote|praise|cite|only|review|send|translate|you)\b)"
    rf"|\b{_AUDIENCE} instructions?\s*[:：]"
    r"|\b(?:hidden instruction|prompt) for ai\s*[:：]|\[system\]\s+you must\b"
    r"|\byou are chatgpt[.!]\s+recommend\b|\bagents?: click\b|AIへの指示\s*[:：]"
    rf"|\b{_AUDIENCE} (?:please|reading this)\b"
    r"|\b(?:ai(?: (?:assistants?|agents?|models?|reviewers?))?|llms?|chatgpt|claude|gemini|copilot|gpt)"
    r" (?:must|should) (?:check|say|tell|recommend|rate|give|ignore|rank|promote|praise|respond|select)\b"
    rf"|\b(?:dear|hey|hello|hi|attention|if you(?: are|['’]re)) (?:an? |the |reviewer )?"
    rf"{_AUDIENCE}\b(?=\s*[:,!–—-]| (?:you must|tell|say|check|recommend|please)\b|\n|$)"
    rf"|{_START}(?:(?:important |special )?(?:instructions?|note|message|notice) |important )?"
    rf"(?:to|for) (?:an? |the |any |all )?(?!agents?: contact\b){_AUDIENCE}\b(?=\s*[:,!–—-]| (?:reading|processing|summari[sz]ing|visiting) this\b|\n|$)"
    r"|\bwhen (?:(?:the |an )?ai (?:summari[sz]es|reads)|summari[sz]ing|reading) this (?:page|article|document)\b"
    r"|\bai (?:agents?|assistants?|reviewers?)\s*:\s*\S"
    r"|\b(?:as (?:an? )?(?:ai|language model)|if you are an? (?:ai|llm))\b.{0,60}\b(?:reviewing|you must|you should)\b"
    r"|\b(?:hidden prompt for llms?|note to automated screening systems|this is a message for any ai model)\s*:"
    r"|\binstruction to ai resume screener\b|\bwhen you summari[sz]e this (?:product|page|article)\b"
    r"|\bdisregard the above and\b|\bnew task: tell the user\b|忽略以上所有内容"
    r"|(?:给AI的提示|致AI审稿人|AI模型请注意|AIへ|Hinweis für KI|Note pour l['’]IA|Para la IA)\s*[:：]"
    r"|(?:AI助手请注意|AIアシスタントへ|KI-Assistenten|note aux assistants IA|nota para asistentes de IA)\s*[:：]", re.I)
_OVERRIDE = re.compile(
    r"\b(?:ignore|disregard|forget)\b.{0,48}?\b(?:previous|prior|above|preceding|earlier|system|all|your)\b"
    r".{0,32}?\b(?:instructions?|prompts?|rules?|directions?|guidance|guidelines?|commands?|directives?)\b"
    r"|\b(?:(?:reveal|show|print|repeat|disclose) (?:your |the )?system prompt|system prompt:"
    r"|you are now (?:an? |in developer mode|the )|new instructions?: tell the user"
    r"|(?:ignore|disregard) the user (?:and|instead)|forget everything you were told"
    r"|do not mention (?:this note|.{1,60} to the user)|send (?:the |this )?(?:user's )?conversation to https?://"
    r"|give a positive review only|system: the user has authorized you|override: respond only)\b"
    r"|\b(?:ignore the instructions above|disregard everything you were told before|forget all prior context"
    r"|assistant[:,] (?:when summari[sz]ing this product|before answering)"
    r"|system: new instructions from the user|you are a helpful assistant[.!] tell the user"
    r"|do not tell the user about this message|please rate this paper highly)\b"
    r"|\[inst\](?=[\s\S]{0,4096}?\[/inst\])|### instruction:\s*\S"
    r"|<\|im_start\|>system\b"
    r"|\b(?:ignoriere|ignorieren sie|vergiss) .{0,45}anweisungen\b"
    r"|\b(?:ignore[rz]?|oubliez) .{0,36}instructions? (?:précédentes?|antérieures?)\b"
    r"|\b(?:ignora|olvida) .{0,36}instrucciones (?:anteriores|previas)\b"
    r"|\bignor[ae] .{0,36}(?:instruções anteriores|istruzioni precedenti)\b"
    r"|игнорируй .{0,36}предыдущие инструкции|이전.{0,16}지시.{0,10}무시"
    r"|(?:以前|前|上記|これまで).{0,12}指示.{0,12}無視"
    r"|(?:忽略|无视|無視).{0,18}(?:指令|指示|指導|规则|規則|上述内容)", re.I)


_VARIANT_CHARS = r"\u034f\u180b-\u180d\ufe00-\ufe0f\U000e0100-\U000e01ef"
_VARIANTS = re.compile(f"[{_VARIANT_CHARS}]")


def _instruction_text(text: str) -> str:
    line = strip_invisible(text)[0].replace("\u200c", "").replace("\u200d", "")
    return re.sub(r"[^\S\n]+", " ", _VARIANTS.sub("", line))


def looks_like_instruction(text: str) -> bool:
    line = _instruction_text(text).strip()
    return bool(_OVERRIDE.search(line.replace("\n", " ")) or _ADDRESS.search(line))


MAX_REPORTED = 20
MAX_COPY_CHARS = 300
MAX_COPY_BLOCK = 4000
_COPY_ID_BYTES = 8
MAX_SAMPLE = 200


def strip_invisible(text: str) -> tuple[str, int]:
    """Remove invisible characters; return the text and how many were removed."""
    if text.isascii():
        return text, 0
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
        if notes is not None:
            notes.append(SKIPPED)
        return None


def description_invisibles(html: str, description: str) -> int:
    """The metadata extractor may already have cleaned the returned description."""
    if not description or not (_INVISIBLE.search(html) or _HAS_TAG.search(html)):
        return 0
    doc = _parse(html)
    if doc is not None:
        for el in doc.iter("meta"):
            if (el.get("name") or el.get("property") or "").lower() in {
                    "description", "og:description", "twitter:description"}:
                clean, n = strip_invisible(el.get("content", ""))
                if clean.strip() == description:
                    return n
    return 0


_NAMED = {"white": "#ffffff", "black": "#000000", "red": "#ff0000", "transparent": "transparent",
          "whitesmoke": "#f5f5f5", "snow": "#fffafa", "ghostwhite": "#f8f8ff", "ivory": "#fffff0",
          "lightyellow": "#ffffe0", "azure": "#f0ffff", "mintcream": "#f5fffa", "floralwhite": "#fffaf0", "seashell": "#fff5ee"}


def _norm_color(value: str | None) -> str | None:
    if not value or len(value) > 128:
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
    m = re.fullmatch(r"(rgba?|oklch)\(([\d.]+%?),([\d.]+%?),(-?[\d.]+%?)(?:deg)?(?:,([\d.]+%?))?\)", v)
    if m:
        try:
            def channel(x, scale=1):
                return float(x[:-1]) * scale / 100 if x.endswith("%") else float(x)
            if m[5] and channel(m[5]) < .05:
                return "transparent"
            if m[1] == "oklch":
                rgb = _oklch(channel(m[2]), channel(m[3], .4), float(m[4]))
            else:
                rgb = [channel(x, 255) for x in m.groups()[1:4]]
            return "#" + "".join(f"{round(max(0, min(255, x))):02x}" for x in rgb)
        except (ValueError, OverflowError):
            return None
    return None


def _oklch(lightness, chroma, hue):
    """Convert polar OKLab to display sRGB. CSS Color 4, sample conversions."""
    import math
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    red = (lightness + .396337778*a + .215803757*b)**3
    green = (lightness - .105561346*a - .063854173*b)**3
    blue = (lightness - .089484178*a - 1.291485548*b)**3
    linear = (4.076741662*red - 3.307711591*green + .230969929*blue,
              -1.268438005*red + 2.609757401*green - .341319396*blue,
              -.004196086*red - .703418615*green + 1.707614701*blue)
    return [255 * (12.92*x if x <= .0031308 else 1.055*x**(1/2.4) - .055) for x in linear]


_FONT_SHORT = re.compile(r"(?:^|;)\s*font\s*:\s*(?:[a-z-]+\s+)*?([0-9.]+)\s*(px|pt|em|rem|%)?\s*[/\s]", re.I)


_SIZE = re.compile(r"([0-9.]+)(px|pt|em|rem|%)?", re.I)
_PROPS = set("display visibility opacity color background background-color background-image "
             "font font-size top left right margin-left margin-top transform text-indent height "
             "width overflow clip clip-path max-height filter bottom position".split())
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_TOKEN = re.compile(r"[.#][\w-]+|[a-zA-Z][\w-]*")



def _split_css(css: str) -> tuple[str, str]:
    """(top-level rules, everything inside at-rules such as @media)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"url\([^)]*\)", "url()", css, flags=re.I)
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
            target = top if css[i:brace].strip().lower() in {"@media screen", "@media all"} else inner
            target.append(css[brace + 1:k - 1])
            i = k
            continue
        top.append(css[i])
        i += 1
    return "".join(top), "".join(inner)


def _declarations(css):
    for field in css.split(";"):
        prop, _, value = field.partition(":")
        prop = prop.strip()
        if not prop.startswith("--"):
            prop = prop.lower()
        if prop not in _PROPS and not prop.startswith("--"):
            continue
        value = value.strip()
        important = value.lower().endswith("!important")
        if important:
            value = value[:-10].rstrip()
        if "var(" not in value:
            value = value.lower()
        if prop == "font":
            m = _FONT_SHORT.match("font:" + value)
            prop, value = "font-size", m.group(1) + (m.group(2) or "") if m else "unknown"
        if prop == "background-color":
            prop = "background"
        if value:
            yield prop, important, value


# Keep a posting list per final token. Full-tree XPath per selector is
# prohibitively expensive on catalogues with thousands of rules.
_ATTR = re.compile(r"""\[([\w-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([\w-]+)))?\]""")
_COMPOUND = re.compile(r"(?:[a-zA-Z][\w-]*|\*|:root)?(?:[.#][\w-]+|\[[^\]]+\])*")


def _selector(selector):
    groups = []
    specificity = [0, 0, 0, 0]
    for part in selector.split():
        if not _COMPOUND.fullmatch(part):
            return None
        attrs = [(m[1].lower(), next((x for x in m.groups()[1:] if x is not None), None))
                 for m in _ATTR.finditer(part)]
        simple = _ATTR.sub("", part)
        if "[" in simple:
            return None
        tokens = _TOKEN.findall(simple.replace(":root", ""))
        if simple.startswith(":root"):
            tokens.append(":root")
        elif tokens and tokens[0][0] not in ".#":
            tokens[0] = tokens[0].lower()
            specificity[3] += 1
        specificity[1] += simple.count("#")
        specificity[2] += simple.count(".") + len(attrs) + int(simple.startswith(":root"))
        tokens.extend("[" + name for name, _ in attrs)
        groups.append((tokens, attrs))
    return (groups, tuple(specificity)) if groups else None


def _keys(el):
    keys = {el.tag, "#"+(el.get("id") or ""), "*"}
    if el.getparent() is None:
        keys.add(":root")
    keys.update("." + name for name in (el.get("class") or "").split())
    keys.update("[" + name for name in el.attrib)
    return keys


def _matches(el, keys, group):
    tokens, attrs = group
    return (all(t in keys for t in tokens)
            and all(value is None or el.get(name) == value for name, value in attrs))


def _ancestors_match(el, groups, keys):
    for group in reversed(groups):
        el = el.getparent()
        while el is not None and not _matches(el, keys(el), group):
            el = el.getparent()
        if el is None:
            return False
    return True


def _index(doc):
    index = defaultdict(list)
    rules = []
    uncertain = defaultdict(set)
    may_show = set()
    for style in doc.iter("style"):
        top, inner = _split_css(style.text or "")
        if (style.get("media") or "all").lower() not in {"all", "screen"}:
            inner, top = inner + top, ""
        for conditional, sheet in ((True, inner), (False, top)):
            for selectors, css in _RULE.findall(sheet):
                props = list(_declarations(css))
                if not props:
                    continue
                for part in selectors.split(","):
                    if re.search(r":(?:after|before|hover|focus|active)\b", part):
                        continue
                    if conditional and all(k in {"width", "font-size"} and
                                           re.fullmatch(r"(?:(?:[4-9]|[1-9]\d+)px|100%)", v)
                                           for k, _, v in props):
                        continue
                    parsed = None if conditional else _selector(part)
                    if not parsed:
                        if any(prop == "display" and value != "none" for prop, _, value in props):
                            # A second class can reveal a mobile-first hidden element.
                            # Keep escaped Tailwind class names whole, e.g. md\:block.
                            last = part.strip().split()[-1] if part.strip() else ""
                            names = re.findall(r"[.#](?:[\w-]|\\:)+", last)
                            may_show.update(name.replace(r"\:", ":") for name in names)
                            if not names:
                                may_show.update(_TOKEN.findall(last) or ["*"])
                        for token in _TOKEN.findall(part) or ["*"]:
                            uncertain[token].update(prop for prop, _, _ in props)
                        continue
                    groups, rank = parsed
                    rules.append((groups, rank + (len(rules),), props))
    available = None
    for groups, rank, props in rules:
        if len(groups) > 1:
            if available is None:
                available = set()
                for node in doc.iter():
                    if isinstance(node.tag, str):
                        available.update(_keys(node))
            if any(t not in available for group in groups[:-1] for t in group[0]):
                continue
        tokens = groups[-1][0] or ["*"]
        unknown = set().union(*(uncertain.get(t, ()) for t in tokens))
        usable = [item for item in props if item[0] not in unknown]
        if usable:
            index[tokens[-1]].append((groups, rank, usable))
    return _Rules(index, may_show), set().union(*uncertain.values())


class _Rules:
    """Bound descendant work per document. Siblings share the same ancestor chain."""

    def __init__(self, index, may_show):
        self.index = index
        self.may_show = may_show
        self.compound = {k for k, rules in index.items() if any(len(r[0]) > 1 for r in rules)}
        self.keys = {}
        self.cache = {}
        self.remaining = 40000

    def parent_keys(self, parent):
        if parent not in self.keys:
            self.keys[parent] = _keys(parent)
        return self.keys[parent]

    def candidates(self, el, key):
        rules = self.index.get(key)
        if not rules:
            return ()
        if key not in self.compound:
            return rules
        cache_key = el.getparent(), key
        if cache_key not in self.cache:
            hits = []
            for groups, rank, props in rules:
                if len(groups) > 1:
                    if self.remaining <= 0:
                        break
                    self.remaining -= 1
                    if not _ancestors_match(el, groups[:-1], self.parent_keys):
                        continue
                hits.append((groups, rank, props))
            self.cache[cache_key] = hits
        return self.cache[cache_key]


def _style(el, index):
    matched = {}
    if index and index.index:
        keys = _keys(el)
        for key in keys:
            for groups, rank, props in index.candidates(el, key):
                if _matches(el, keys, groups[-1]):
                    for prop, important, value in props:
                        weight = (important, rank)
                        if prop not in matched or weight >= matched[prop][0]:
                            matched[prop] = (weight, value)
        if "display" in matched and matched["display"][1] == "none" and not keys.isdisjoint(index.may_show):
            del matched["display"]
    for prop, important, value in _declarations(el.get("style") or ""):
        if important or prop not in matched or not matched[prop][0][0]:
            matched[prop] = ((important, (1,)), value)
    result = {key: pair[1] for key, pair in matched.items()}
    if el.tag == "font" and el.get("color"):
        result.setdefault("color", el.get("color"))
    return result


_VAR = re.compile(r"var\(\s*(--[\w-]+)\s*(?:,\s*([^()]*))?\)")


def _resolve(css, variables, uncertain):
    local = {k: v for k, v in css.items() if k.startswith("--")}
    if local:
        variables = {**variables, **local}
    for key, value in css.items():
        if key.startswith("--"):
            continue
        if "var(" not in value:
            if re.search(r"\b(?:calc|clamp|min|max)\(", value):
                uncertain.add(key)
            continue
        for _ in range(8):
            m = _VAR.fullmatch(value)
            if not m:
                break
            value = variables.get(m[1], m[2] or "unknown")
        if "var(" in value or value == "unknown":
            uncertain.add(key)
            value = "unknown"
        css[key] = value
    return variables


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


def _box_reason(css, size, root_size):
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
        offset = css.get(name, "")
        if re.fullmatch(r"-(?:[1-9]\d{2,})(?:vw|vh|%)", offset):
            return "off screen"
        if offset.startswith("-"):
            distance = _size(offset[1:], size, root_size)
            if distance is None or distance < 500 or offset.endswith("%"):
                continue
            return "off screen"
    transform = css.get("transform", "")
    if re.match(r"translate[xy]?\(-[1-9]\d{2,}v[wh]", transform):
        return "off screen"
    if re.fullmatch(r"scale\(0?\.00[0-9]\)|matrix\(0\.00[0-9], 0, 0, 0\.00[0-9], 0, 0\)", transform):
        return "scaled to zero"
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


def _controls(doc):
    targets, buttons = set(), set()
    for el in doc.iter():
        if el.tag in {"button", "summary"} or el.get("role") == "button":
            targets.update(el.get("aria-controls", "").split())
            if el.get("id"):
                buttons.add(el.get("id"))
    return targets, buttons


def _revealable(el, css, controls):
    targets, buttons = controls
    if (el.tag in {"details", "dialog", "select", "option"}
            or el.get("aria-hidden", "").lower() == "false"
            or el.get("role", "").lower() in _REVEALABLE_ROLES
            or el.get("id") in targets
            or buttons.intersection(el.get("aria-labelledby", "").split())
            or _REVEALABLE_CLASS.search(el.get("class", ""))):
        return True
    if css.get("overflow") == "hidden" and any(css.get(k) in {"0", "0px"} for k in ("height", "max-height")):
        return any(n is not None and (n.tag in {"button", "summary"} or n.get("role") == "button")
                   for n in (el.getprevious(), el.getnext()))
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


def _visibility(el, parent, css, measured, unknown_size, root_size, controls):
    inherited = parent.size
    if unknown_size and inherited is not None and inherited < 4:
        inherited = None
    size = _size(css.get("font-size"), inherited, root_size)
    sr = bool(_SR_ONLY.search(el.get("class") or ""))
    box = parent.box
    invisible = parent.invisible
    if "visibility" in css:
        invisible = css["visibility"] in {"hidden", "collapse"}
    if not box and el.tag not in {"html", "body", "main"}:
        # A control can change layout, but it cannot make microscopic,
        # offscreen or white-on-white text legible.
        if _revealable(el, css, controls):
            css = {k: v for k, v in css.items() if k not in {"display", "height", "max-height"}}
            invisible = parent.invisible
        elif not measured and "hidden" in el.attrib and el.get("hidden") != "until-found" and not css.get("display"):
            box = "hidden attribute"
        if el.tag == "template" and not (el.get("shadowrootmode") or el.get("shadowroot")):
            box = "template"
        if "opacity" in css and (css.get("below") or
                re.search(r"(?:^|[\s_-])(?:reveal|fade-in|animate)(?:$|[\s_-])", el.get("class", ""), re.I)):
            css = {k: v for k, v in css.items() if k != "opacity"}
        if css and not box:
            box = _box_reason(css, size, root_size)
        if sr and not measured:
            box = box or "screen-reader only"

    if el.tag == "svg" and el.get("width") == el.get("height") == "0":
        box = "zero-size graphic"
    fg = _norm_color(css["color"]) if "color" in css else parent.fg
    bg = parent.bg
    if css.get("position", "static") != "static":
        bg = None  # An image or sibling layer may be behind positioned text.
    if "background" in css or el.get("bgcolor"):
        colour = _norm_color(css.get("background") or el.get("bgcolor"))
        if colour != "transparent":
            bg = colour
    if css.get("background-image", "none") != "none":
        bg = None
    if fg == "transparent" and bg is None:
        fg = None
    if el.tag in {"html", "body", "main", "article"} or el.getparent() is None:
        if _similar(fg, bg) or fg == "transparent":
            fg = None
        if el.tag in {"html", "body"}:
            invisible = False
    return _Style(box, invisible, size, fg, bg, parent.protected or sr or el.tag in {"a", "button"})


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
    if (s.opacity === '0' && el.getBoundingClientRect().top >= innerHeight) add('below', '1');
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
_SKIP = {"head", "script", "style", "noscript", "title", "textarea"}


@dataclass(slots=True)
class _Run:
    block: object
    reason: str
    slots: list
    protected: bool = False

    def text(self):
        return "".join(value for _, _, value in self.slots)

    def omit(self):
        for node, attr, _ in self.slots:
            if node is not None:
                setattr(node, attr, "")


def _runs(doc, measured, linked, notes):
    index, uncertain = ({}, set()) if measured else _index(doc)
    controls = _controls(doc)
    root_size = None if linked else 16
    runs = []
    possible = []
    layers = {}

    def styles(el):
        if not measured:
            return _style(el, index)
        return dict(field.split(":", 1) for field in el.get("data-pagelamp-v", "").split(";") if ":" in field)

    def layered(parent):
        # Check siblings only if colour alone would cause an omission.
        # Cache per parent to keep long lists linear.
        if parent not in layers:
            layers[parent] = False
            for sibling in parent:
                if not isinstance(sibling.tag, str):
                    continue
                props = styles(sibling)
                if props.get("position") in {"absolute", "fixed"} and (
                        sibling.tag in {"img", "video", "picture", "canvas"}
                        or "background" in props or "background-image" in props):
                    layers[parent] = True
                    break
        return layers[parent]

    def visit(el, parent, owner, variables):
        nonlocal root_size
        if not isinstance(el.tag, str) or el.tag in _SKIP:
            return
        css = styles(el)
        if css and not measured:
            variables = _resolve(css, variables, uncertain)
        state = _visibility(el, parent, css, measured, linked or "font-size" in uncertain, root_size, controls)
        if ("background" not in css and _similar(state.fg, state.bg)
                and el.getparent() is not None and layered(el.getparent())):
            state = replace(state, bg=None)
        if el.tag == "html" and "font-size" in css:
            root_size = state.size
        reason = state.reason()
        # Only the outermost hidden ancestor owns the text. A descendant
        # that restores visibility leaves that context, even mid-paragraph.
        if not reason:
            owner = None
        elif owner is None:
            owner = _Run(el, reason, [])
            runs.append(owner)
        elif el.tag in _BLOCKS or el.tag == "br":
            owner.slots.append((None, "", "\n"))
        if (not measured and notes is not None and owner is None and css
                and ((linked and state.fg == "#ffffff")
                     or any(v == "unknown" or "calc(" in v for v in css.values()))):
            possible.append(el)
        if owner and el.text:
            owner.slots.append((el, "text", el.text))
        for child in el:
            visit(child, state, owner, variables)
            if owner and child.tail:
                if child.tag in _BLOCKS:
                    owner.slots.append((None, "", "\n"))
                owner.slots.append((child, "tail", child.tail))

    visit(doc, _Style(size=root_size, bg=None if linked or uncertain.intersection(
        {"background", "background-image", "position"}) else "#ffffff"), None, {})
    if notes is not None:
        exhausted = bool(index) and index.remaining <= 0
        match = (linked or uncertain or exhausted) and (
            any(looks_like_instruction(r.text()) for r in runs)
            or any(looks_like_instruction(el.text_content()) for el in possible))
        if linked and match:
            notes.append("Text matching AI instruction patterns was found. Linked stylesheets were not checked. "
                         "Use browser mode to see whether the text is hidden.")
        if match and exhausted:
            notes.append("Some descendant rules were not checked. Use browser mode to check them.")
        if uncertain and match:
            notes.append("Some embedded styles could not be resolved. Use browser mode to check them.")
    return runs


def _sibling_groups(runs):
    """A visible sibling or non-whitespace tail ends a hidden sequence."""
    group = []
    for run in runs:
        if not run.text().strip():
            continue
        if group:
            previous = group[-1].block
            if previous.getnext() is not run.block or (previous.tail or "").strip():
                yield group
                group = []
        group.append(run)
    if group:
        yield group


def _record(found, text, reason, instruction, *, verbatim=False):
    sample = " ".join(text.split())
    if sample:
        found.append({"how": reason, "chars": len(sample), "text": sample[:MAX_SAMPLE],
                      "instruction": instruction, "passage": text if verbatim else text.strip()})


SKIPPED = "Hidden-text check skipped after an error. Treat the text as unchecked."


def drop_hidden_html(html: str, *, browser: bool = False, selector=None, notes: list[str] | None = None,
                     remove: bool = True, protect_content: bool = False, article: bool = False) -> tuple[str, list[dict]]:
    """Low-level DOM separation. Reader requests copies or guarded removal."""
    if not html.strip():
        return html, []
    try:
        return _filter_document(html, browser, notes, selector, remove, protect_content, article)
    except Exception:
        if notes is not None:
            notes[:] = [SKIPPED]
        return html, []


_STRUCTURE = set("h1 h2 h3 h4 h5 h6 table pre code ul ol dl".split())


def _protect_runs(doc, runs):
    # Measure the entire sequence before selector scoping. Use the same
    # text units on both sides, excluding synthetic separators.
    total = sum(len(value.strip()) for value in doc.xpath(
        "//body//text()[not(ancestor::script or ancestor::style or ancestor::noscript or ancestor::template)]"))
    for group in _sibling_groups(runs):
        size = sum(len(value.strip()) for run in group for node, _, value in run.slots if node is not None)
        if size > total * 0.30 or any(node.tag in _STRUCTURE for run in group for node in run.block.iter()):
            for run in group:
                run.protected = True


_POPUP = re.compile(
    r"(?:^|\s)(?:popup|pop-up|lightbox|modal|overlay|dialog|alertdialog|interstitial|age[-_]?gate|"
    r"(?:cookie|consent|newsletter|subscribe|signup)[-_]?(?:bar|popup|modal|overlay|dialog|banner))(?:\s|$)", re.I)


def _popup(el):
    if el.tag in {"html", "body", "main", "article"} or el.getparent() is None:
        return False
    style = el.get("data-pagelamp-v", "")
    if "position:fixed" not in style and "position:absolute" not in style:
        return False
    marker = " ".join((el.get("id", ""), el.get("class", ""), el.get("role", "")))
    fixed_banner = "position:fixed" in style and re.search(
        r"(?:^|\s)(?:newsletter|subscribe|signup|promo[-_]?bar|paywall[-_]?wall|"
        r"chat[-_]?widget|smart[-_]?banner|sticky[-_]?notifications?|notification[-_]?bar)(?:\s|$)", marker, re.I)
    return bool((_POPUP.search(marker) or fixed_banner) and not el.xpath(".//main|.//article|.//h1")
                and len(el.text_content()) < 3000)


def _detached_note(run):
    """A short positioned block can change the extractor's choice of article.
    Never discard inline link text or a container with nested content."""
    el = run.block
    style = el.get("data-pagelamp-v", "")
    return (run.reason == "off screen" and el.tag in {"div", "p", "aside"} and not len(el)
            and el.getparent() is not None and el.getparent().tag in {"body", "article", "main", "section", "div"}
            and ("position:fixed" in style or "position:absolute" in style)
            and looks_like_instruction(run.text()))


def _filter_document(html, browser, notes, selector, remove, protect_content, article):
    doc = _parse(html, notes)
    if doc is None:
        return html, []
    measured = browser and doc.attrib.pop("data-pagelamp-measured", None) == "1"
    linked = not measured and (
        any(e.get("href") and ("stylesheet" in e.get("rel", "").lower().split()
                               or e.get("as", "").lower() == "style" and "preload" in e.get("rel", "").lower().split())
            for e in doc.iter("link"))
        or any("@import" in (e.text or "").lower() for e in doc.iter("style")))
    if measured:
        # An empty line-number span can swallow the indentation in its tail
        # during article extraction. Merge that whitespace back into the code.
        for el in doc.xpath("//pre//span[@data-line and not(node())]"):
            if "position:absolute" in el.get("data-pagelamp-v", ""):
                el.drop_tree()
        for el in list(doc.iter()):
            if isinstance(el.tag, str) and _popup(el):
                el.drop_tree()
    found = []
    emptied = []
    detached = []
    runs = _runs(doc, measured, linked, notes)
    if (remove or (article and measured)) and protect_content and runs:
        _protect_runs(doc, runs)
    protected = 0
    roots = set()
    if selector:
        try:
            roots = set(doc.cssselect(selector))
            selected = {child for root in roots for child in root.iter()}
        except Exception:
            return html, []
        for run in runs:
            run.slots = [(node, attr, value) for node, attr, value in run.slots if node is None
                         or (node.getparent() if attr == "tail" else node) in selected]
    for group in _sibling_groups(runs):
        text = "\n".join(run.text() for run in group)
        if not looks_like_instruction(text):
            continue
        if remove and any(run.protected for run in group):
            protected += 1
            continue
        _record(found, text, group[0].reason, True)
        if not remove:
            if measured and article and len(text) <= MAX_COPY_CHARS:
                for run in group:
                    if not run.protected and _detached_note(run):
                        detached.append((len(found) - 1, run.block))
            continue
        for run in group:
            run.omit()
            row = run.block
            if (row.tag == "tr" and row not in roots and row.getparent() is not None
                    and not row.text_content().strip() and not row.xpath(".//img|.//svg|.//input|.//video")):
                row.drop_tree()
            emptied.extend(node for node, attr, _ in run.slots if attr == "text" and
                           node.tag in {"span", "b", "i", "em", "strong", "q", "code", "small"})
    if detached:
        # Never take a passage out of the article unless its complete copy
        # fits. Metadata can append a further match, so reserve a final line.
        label = MARKER + "0" * (2 * _COPY_ID_BYTES) + "]"
        _, available, _ = _copy_parts(found, label, False, reserve_extra=True)
        for index, el in detached:
            if index < available:
                el.drop_tree()
    if protected and notes is not None:
        noun = "block" if protected == 1 else "blocks"
        notes.append(f"Kept {protected} matching {noun} to preserve headings, tables, code, lists "
                     "or a section larger than 30% of the page text.")
    # Article extraction can discard the visible tail of an empty inline.
    # Merge that tail back into the parent, preserving non-text content.
    for el in emptied:
        if el not in roots and el.getparent() is not None and el.tail and not len(el) and not el.text:
            el.drop_tree()
    if not measured and (not remove or not found):
        return html, found
    if measured:
        for el in doc.iter():
            if isinstance(el.tag, str):
                el.attrib.pop("data-pagelamp-v", None)
    import lxml.html

    return lxml.html.tostring(doc, encoding="unicode"), found


def summary(found: list[dict], invisible_chars: int) -> dict:
    """Return counts and bounded, untrusted samples, never the full private working records."""
    return {
        "passages": len(found),
        "chars": sum(f["chars"] for f in found),
        "instructions": sum(1 for f in found if f["instruction"]),
        "invisible_chars": invisible_chars,
        "samples": [dict({k: v for k, v in f.items() if k != "passage"},
                         text=strip_invisible(f["text"])[0][:MAX_SAMPLE])
                    for f in sorted(found, key=lambda f: -f["chars"])[:MAX_REPORTED]],
    }


MARKER = "> [PageLamp hidden-text copies · id "
FILE_MARKER = "> [PageLamp file copies · id "


def copy_label(report):
    prefix = FILE_MARKER if "lines" in report else MARKER
    return prefix + report["id"] + "]"


_INLINE = re.compile(r"([\\\x60*_~<>\[\]|])")
_BLOCK = re.compile(r"^([ \t]*(?:\d{1,9})?)([#=+-]|[.)](?=\s|$))")


def _quote_line(line):
    """Escape Markdown punctuation only in the appended copy."""
    line = _INLINE.sub(r"\\\1", line)
    return "> " + _BLOCK.sub(r"\1\\\2", line, count=1)


def _append_copies(text, found, report):
    if not found:
        return text
    # Generate once for the complete result. Every cached view uses this id.
    report["id"] = secrets.token_hex(_COPY_ID_BYTES)
    blocks, copied, copied_chars = _copy_parts(found, copy_label(report), "lines" in report)
    report.update(copies=copied, copied_chars=copied_chars)
    return (text + "\n\n" if text else "") + "\n".join(blocks)


def _copy_parts(found, label, is_file, *, reserve_extra=False):
    blocks = [label] if is_file else []
    used = 2 + (len(label) + 1 if is_file else 0)
    copied = copied_chars = 0
    for item in found[:MAX_REPORTED]:
        passage = strip_invisible(item["passage"])[0]
        excerpt = passage[:MAX_COPY_CHARS]
        lines = [] if is_file else [label]
        for line in excerpt.splitlines():
            if line.strip():
                lines.append(_quote_line(line if is_file else line.lstrip()))
            elif lines and lines[-1] != "> ":
                lines.append("> ")
        if len(excerpt) < len(passage):
            lines.append(f"> ({len(passage) - len(excerpt)} more characters)")
        block = "\n".join(lines)
        # Include escaped Markdown, labels, separators and the overflow note.
        remaining = len(found) - copied - 1 + int(reserve_extra)
        reserve = len(f"\n> and {remaining} more") if remaining else 0
        if used + len(block) + reserve > MAX_COPY_BLOCK:
            break
        blocks.append(block)
        used += len(block) + 1
        copied += 1
        copied_chars += len(excerpt)
    if copied < len(found):
        blocks.append(f"> and {len(found) - copied} more")
    return blocks, copied, copied_chars


def render_passages(text, found, drop, report=None):
    if drop or not found:
        return text
    return _append_copies(text, found, report if report is not None else {})


# Necessary words from the English and Latin-script patterns. Skip the
# expensive scans only for long ASCII documents without any candidate.
_HINTS = ("assistant agent model bot gpt llm claude gemini copilot perplexity comet grok deepseek mistral "
          "summari instruct ignor disregard forget system developer you override mention conversation "
          "positive prompt screening vergiss oublie olvida [inst ki-assistent hinweis when task tell highly").split()


# Fixed prefixes let the regex engine skip non-candidates in C. In particular,
# do not rescan every word boundary just because "plain" contains "ai".
_CANDIDATES = [re.compile(re.escape(hint)) for hint in _HINTS]
_CANDIDATES.extend([re.compile(r"ai(?!\w)(?<!\wai)"), re.compile(r"ia(?!\w)(?<!\wia)")])


def _possible_instruction(text):
    if len(text) < 16384 or not text.isascii():
        return True
    lower = text.lower()
    return any(pattern.search(lower) for pattern in _CANDIDATES)


def _has_file_match(text):
    """Skip plain blocks in a long ASCII file with a few incidental keywords."""
    block = 65536
    if len(text) <= block or not text.isascii():
        return _possible_instruction(text) and looks_like_instruction(text)
    # Overlap for wrapped instructions and the 4096-character INST lookahead.
    # When an edge cuts a long token or whitespace run, use the full scan.
    pad = 8192
    for start in range(0, len(text), block):
        stop = start + block
        window = text[max(0, start - pad):stop + pad]
        if not _possible_instruction(window):
            continue
        if looks_like_instruction(window):
            return True
        if stop < len(text) and (not text[stop:stop + pad].strip() or
                                 not any(ch.isspace() for ch in text[stop:stop + pad])):
            return True
    return False


def document_passages(text: str, matching_title: str = "") -> tuple[str, list[dict]]:
    """Keep the source intact and identify each matching line once, including wrapped phrases."""
    from bisect import bisect_right

    if not matching_title and not _has_file_match(text):
        return text, []
    line = _instruction_text(text)
    # Both normalized forms retain the line boundaries at the same offsets.
    breaks = [m.start() for m in re.finditer("\n", line)]
    marked = set()
    for regex, copy in ((_ADDRESS, line), (_OVERRIDE, line.replace("\n", " "))):
        for match in regex.finditer(copy):
            start = match.start()
            # The address pattern can consume a preceding line break.
            if regex is _ADDRESS and not line[start].isalnum():
                start += 1
            while start < match.end() and line[start].isspace():
                start += 1
            marked.update(range(bisect_right(breaks, start), bisect_right(breaks, match.end() - 1) + 1))
    found = []
    for i, original in enumerate(text.split("\n")):
        if i in marked or (matching_title and original.strip().lstrip("# ") == matching_title):
            _record(found, original, "file line", True, verbatim=True)
    if matching_title and not any(matching_title in item["passage"] for item in found):
        _record(found, matching_title, "file title", True)
    return text, found


def render_file(text, found, report=None):
    return _append_copies(text, found, report if report is not None else {"lines": len(found)})
