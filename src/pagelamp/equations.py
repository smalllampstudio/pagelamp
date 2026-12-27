"""Word equations as LaTeX: Word keeps them in its own markup (OMML), which the converter skips."""
from __future__ import annotations

import io
import re
import zipfile

_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PARTS = ("word/document.xml", "word/footnotes.xml", "word/endnotes.xml")
_MARK = "\U0001013c"  # around the number of an equation while the document is converted
_PLACE = re.compile(f"{_MARK}(\\d+){_MARK}")

_SYMBOLS = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "ε": "varepsilon", "ϵ": "epsilon", "ζ": "zeta",
    "η": "eta", "θ": "theta", "ϑ": "vartheta", "ι": "iota", "κ": "kappa", "λ": "lambda", "μ": "mu", "ν": "nu",
    "ξ": "xi", "π": "pi", "ρ": "rho", "σ": "sigma", "ς": "varsigma", "τ": "tau", "υ": "upsilon", "φ": "varphi",
    "ϕ": "phi", "χ": "chi", "ψ": "psi", "ω": "omega", "Γ": "Gamma", "Δ": "Delta", "Θ": "Theta", "Λ": "Lambda",
    "Ξ": "Xi", "Π": "Pi", "Σ": "Sigma", "Υ": "Upsilon", "Φ": "Phi", "Ψ": "Psi", "Ω": "Omega",
    "×": "times", "÷": "div", "±": "pm", "∓": "mp", "⋅": "cdot", "·": "cdot", "∗": "ast", "∘": "circ",
    "≤": "leq", "≥": "geq", "≠": "neq", "≈": "approx", "≡": "equiv", "≅": "cong", "∝": "propto", "∼": "sim",
    "≪": "ll", "≫": "gg", "∈": "in", "∉": "notin", "∋": "ni", "⊂": "subset", "⊆": "subseteq", "⊃": "supset",
    "⊇": "supseteq", "∪": "cup", "∩": "cap", "∅": "emptyset", "∀": "forall", "∃": "exists", "¬": "neg",
    "∧": "wedge", "∨": "vee", "⊕": "oplus", "⊗": "otimes", "⊥": "perp", "∥": "parallel", "∠": "angle",
    "→": "to", "←": "leftarrow", "↔": "leftrightarrow", "⇒": "Rightarrow", "⇐": "Leftarrow",
    "⇔": "Leftrightarrow", "↦": "mapsto", "↑": "uparrow", "↓": "downarrow", "∞": "infty", "∂": "partial",
    "∇": "nabla", "∑": "sum", "∏": "prod", "∐": "coprod", "∫": "int", "∬": "iint", "∭": "iiint", "∮": "oint",
    "⋃": "bigcup", "⋂": "bigcap", "⋁": "bigvee", "⋀": "bigwedge", "…": "ldots", "⋯": "cdots", "⋮": "vdots",
    "⋱": "ddots", "ℏ": "hbar", "ℓ": "ell", "ℝ": "mathbb{R}", "ℕ": "mathbb{N}", "ℤ": "mathbb{Z}",
    "ℚ": "mathbb{Q}", "ℂ": "mathbb{C}", "′": "prime", "°": "degree", "⟨": "langle", "⟩": "rangle",
    "⌊": "lfloor", "⌋": "rfloor", "⌈": "lceil", "⌉": "rceil", "‖": "|", "√": "surd",
    "{": "{", "}": "}", "%": "%", "#": "#", "&": "&", "$": "$", "_": "_", "\\": "backslash",
}
_ACCENTS = {"\u0302": "hat", "^": "hat", "\u0303": "tilde", "~": "tilde", "\u0304": "bar", "\u0305": "overline",
            "¯": "bar", "\u0307": "dot", "\u0308": "ddot", "\u20db": "dddot", "\u20d7": "vec", "\u20d1": "vec",
            "\u030c": "check", "\u0306": "breve", "\u0301": "acute", "\u0300": "grave"}
_FUNCTIONS = {"sin", "cos", "tan", "cot", "sec", "csc", "sinh", "cosh", "tanh", "coth", "arcsin", "arccos", "arctan",
              "log", "ln", "lg", "exp", "lim", "max", "min", "sup", "inf", "det", "dim", "gcd", "arg", "ker", "deg", "Pr"}


def _text(value: str) -> str:
    """Characters of a formula; letters from the mathematical alphabets (𝑥) become plain ones."""
    import unicodedata

    out = ""
    for c in value:
        if 0x1D400 <= ord(c) <= 0x1D7FF:
            c = unicodedata.normalize("NFKC", c)
        name = _SYMBOLS.get(c)
        if name is None:
            out += {"\u2212": "-", "\u00a0": " ", "\u2061": "", "\u2062": "", "\u2063": ""}.get(c, c)
        else:
            out += "\\" + name + (" " if name[-1].isalpha() else "")
    return out


def _property(el, name: str, default: str | None = None) -> str | None:
    """A setting of an element, such as the brackets of a delimiter."""
    found = el.find(f"{_M}{el.tag[len(_M):]}Pr/{_M}{name}")
    return default if found is None else found.get(_M + "val", "")


def _on(el, name: str) -> bool:
    value = _property(el, name)
    return value is not None and value.lower() not in ("0", "off", "false")


def _part(el, name: str) -> str:
    found = el.find(_M + name)
    return "" if found is None else _latex(found)


def _bracket(sign: str, side: str) -> str:
    return "\\" + side + (_text(sign).strip() if sign else ".")


def _base(value: str) -> str:
    """What an index or a power stands on; more than one sign needs braces."""
    return value if len(value) == 1 or re.fullmatch(r"\\[A-Za-z]+ ?", value) else "{" + value + "}"


def _matrix(rows: list[str]) -> str:
    return r" \\ ".join(rows)


def _latex(el) -> str:
    """LaTeX for one element of a formula; an element it does not know gives the text inside."""
    if not isinstance(el.tag, str) or not el.tag.startswith(_M):
        return "".join(t.text or "" for t in el.iter(_W + "t")) if isinstance(el.tag, str) else ""
    name = el.tag[len(_M):]
    if name == "r":
        value = "".join(t.text or "" for t in el.iter(_M + "t"))
        plain = el.find(f"{_M}rPr/{_M}nor") is not None
        style = el.find(f"{_M}rPr/{_M}sty")
        if value.strip() in _FUNCTIONS:
            return "\\" + value.strip() + " "
        if plain and re.search(r"[^\W\d_]{2}", value):
            return "\\text{" + re.sub(r"([{}%#&$_\\])", r"\\\1", value) + "}"
        if style is not None and style.get(_M + "val") == "p" and re.fullmatch(r"[A-Za-z]{2,}", value):
            return "\\mathrm{" + value + "}"
        return _text(value)
    if name.endswith("Pr"):
        return ""
    if name == "f":
        top, bottom, kind = _part(el, "num"), _part(el, "den"), _property(el, "type")
        if kind == "noBar":
            return f"\\genfrac{{}}{{}}{{0pt}}{{}}{{{top}}}{{{bottom}}}"
        return f"{{{top}}}/{{{bottom}}}" if kind == "lin" else f"\\frac{{{top}}}{{{bottom}}}"
    if name == "sSup":
        return f"{_base(_part(el, 'e'))}^{{{_part(el, 'sup')}}}"
    if name == "sSub":
        return f"{_base(_part(el, 'e'))}_{{{_part(el, 'sub')}}}"
    if name == "sSubSup":
        return f"{_base(_part(el, 'e'))}_{{{_part(el, 'sub')}}}^{{{_part(el, 'sup')}}}"
    if name == "sPre":
        return f"{{}}_{{{_part(el, 'sub')}}}^{{{_part(el, 'sup')}}}{_base(_part(el, 'e'))}"
    if name == "rad":
        degree = "" if _on(el, "degHide") else _part(el, "deg")
        return "\\sqrt" + (f"[{degree}]" if degree else "") + f"{{{_part(el, 'e')}}}"
    if name == "nary":
        low = "" if _on(el, "subHide") else _part(el, "sub")
        high = "" if _on(el, "supHide") else _part(el, "sup")
        return (_text(_property(el, "chr", "∫") or "∫").strip() + (f"_{{{low}}}" if low else "")
                + (f"^{{{high}}}" if high else "") + " " + _part(el, "e"))
    if name == "d":
        between = _text(_property(el, "sepChr", "|") or "|")
        inner = between.join(_latex(e) for e in el.findall(_M + "e"))
        return _bracket(_property(el, "begChr", "("), "left") + " " + inner + " " \
            + _bracket(_property(el, "endChr", ")"), "right")
    if name == "func":
        return f"{_part(el, 'fName').strip()} {_base(_part(el, 'e'))}"
    if name == "limLow":
        base = _part(el, "e").strip()
        low = _part(el, "lim")
        return f"{base}_{{{low}}}" if base[1:] in _FUNCTIONS else f"\\underset{{{low}}}{{{base}}}"
    if name == "limUpp":
        return f"\\overset{{{_part(el, 'lim')}}}{{{_part(el, 'e')}}}"
    if name == "acc":
        return f"\\{_ACCENTS.get(_property(el, 'chr', chr(0x302)), 'hat')}{{{_part(el, 'e')}}}"
    if name == "bar":
        return ("\\overline" if _property(el, "pos") == "top" else "\\underline") + f"{{{_part(el, 'e')}}}"
    if name == "groupChr":
        over = _property(el, "pos") == "top"
        return ("\\overbrace" if over else "\\underbrace") + f"{{{_part(el, 'e')}}}"
    if name == "m":
        return "\\begin{matrix}" + _matrix([" & ".join(_latex(e) for e in row.findall(_M + "e"))
                                            for row in el.findall(_M + "mr")]) + "\\end{matrix}"
    if name == "eqArr":
        return "\\begin{matrix}" + _matrix([_latex(e) for e in el.findall(_M + "e")]) + "\\end{matrix}"
    if name == "borderBox":
        return f"\\boxed{{{_part(el, 'e')}}}"
    return "".join(_latex(child) for child in el)


def mark_equations(body: bytes) -> tuple[bytes, list[str]]:
    """The Word file with a mark in the place of every equation, and the equations as LaTeX."""
    from lxml import etree

    found: list[str] = []
    changed: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        for name in _PARTS:
            if name not in z.namelist() or b"oMath" not in (data := z.read(name)):
                continue
            root = etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
            for el in list(root.iter(_M + "oMathPara", _M + "oMath")):
                if any(a.tag in (_M + "oMathPara", _M + "oMath") for a in el.iterancestors()):
                    continue
                block = el.tag == _M + "oMathPara"
                formulas = [_latex(m) for m in (el.findall(_M + "oMath") if block else [el])]
                texts = [re.sub(r"\s+", " ", f).strip() for f in formulas]
                texts = [t for t in texts if t]
                run = etree.Element(_W + "r")
                for text in texts:
                    found.append(("$$" if block else "$") + text + ("$$" if block else "$"))
                    mark = etree.SubElement(run, _W + "t")
                    mark.text = f"{_MARK}{len(found) - 1}{_MARK}"
                    if text is not texts[-1]:
                        etree.SubElement(run, _W + "br")
                run.tail = el.tail
                parent = el.getparent()
                if parent.tag != _W + "p" and not any(a.tag == _W + "p" for a in el.iterancestors()):
                    paragraph = etree.Element(_W + "p")
                    paragraph.tail, run.tail = run.tail, None
                    paragraph.append(run)
                    run = paragraph
                parent.replace(el, run)
            changed[name] = etree.tostring(root, encoding="UTF-8", xml_declaration=True)
        if not found:
            return body, []
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as new:
            for info in z.infolist():
                new.writestr(info.filename, changed.get(info.filename) or z.read(info.filename))
    return out.getvalue(), found


def put_equations(md: str, found: list[str]) -> str:
    """The equations back at their marks; in a table a bar would start a new column."""
    if not found:
        return md
    lines = []
    for line in md.split("\n"):
        in_table = line.lstrip().startswith("|")

        def put(match) -> str:
            text = found[int(match[1])]
            if in_table:
                text = text.replace("$$", "$").replace("\\|", "\\Vert ").replace("|", "\\vert ")
            return text

        lines.append(_PLACE.sub(put, line))
    return "\n".join(lines)
