"""Tables for Markdown: one line for a row, the same number of cells in each."""
from __future__ import annotations

CELL_LINE = "\U0001013e"  # between the lines of a cell; writer.py makes it <br>
_LINES = ("p", "div", "li", "ul", "ol", "dl", "dt", "dd", "blockquote", "section", "figure", "figcaption",
          "h1", "h2", "h3", "h4", "h5", "h6")


def square_tables(root) -> None:
    """Prepare tables for Markdown, where a row is one line and every row has the same columns.

    A merged cell keeps its text in its first column, the columns it covers stay empty.
    Lines, lists and code inside a cell are kept apart with <br>."""
    for table in list(root.iter("table")):
        if table.getparent() is None:
            continue
        if table.find(".//table") is not None and not _unpack(table):
            continue  # it only placed other things
        rows = []
        for row in _rows(table):
            cells = [c for c in row if c.tag in ("td", "th")]
            if cells:
                rows.append((row, cells))
            else:
                row.drop_tree()
        spans = [[(_span(c, "colspan"), _span(c, "rowspan")) for c in cells] for _, cells in rows]
        # colspan="99" means "the whole row"
        width = max((sum(wide if wide <= 20 else 1 for wide, _ in row) for row in spans), default=0)
        below: dict[int, int] = {}  # column -> rows still covered by a cell above
        for (row, cells), sizes in zip(rows, spans):
            column = 0
            for cell, (wide, high) in zip(cells, sizes):
                while below.get(column):
                    below[column] -= 1
                    cell.addprevious(cell.makeelement(cell.tag))
                    column += 1
                for n in range(min(wide, width)):
                    if high > 1:
                        below[column] = high - 1
                    if n:
                        cell.addnext(cell.makeelement(cell.tag))
                    column += 1
                _on_one_row(cell)
            while below.get(column):
                below[column] -= 1
                row.append(row.makeelement("td"))
                column += 1


def _rows(table) -> list:
    return table.xpath("./tr | ./thead/tr | ./tbody/tr | ./tfoot/tr")


def _unpack(table) -> bool:
    """Handle a table with tables in its cells. False: it had one row or one column and only
    placed its contents, which now stand below each other. True: it is still a table, and the
    tables inside are lines in their cells, with " · " between the columns."""
    rows = [[c for c in row if c.tag in ("td", "th")] for row in _rows(table)]
    rows = [cells for cells in rows if cells]
    if len(rows) < 2 or all(len(cells) == 1 for cells in rows):
        for el in [table, *table.xpath("./thead | ./tbody | ./tfoot"), *_rows(table)]:
            el.tag = "div"
        for cells in rows:
            for cell in cells:
                cell.tag = "div"
        return False
    for inner in table.findall(".//table"):
        for row in _rows(inner):
            cells = [c for c in row if c.tag in ("td", "th")]
            for n, cell in enumerate(cells):
                cell.tag = "span"
                if n and cell.text_content().strip():
                    cell.text = " · " + (cell.text or "")
                for el in cell.iter("p", "div"):
                    el.tag = "span"
                    el.tail = " " + (el.tail or "")
            row.tag = "div"
        for el in [inner, *inner.xpath("./caption | ./thead | ./tbody | ./tfoot")]:
            el.tag = "div"
    return True


def _span(cell, name: str) -> int:
    value = cell.attrib.pop(name, "1").strip()
    return max(int(value[:5]), 1) if value.isdecimal() else 1


def _on_one_row(cell) -> None:
    for pre in cell.findall(".//pre"):
        lines = [line for line in pre.text_content().split("\n") if line.strip()]
        tail = pre.tail
        pre.clear()
        pre.tag, pre.tail = "div", tail
        for line in lines:
            code = pre.makeelement("code")
            code.text, code.tail = line, CELL_LINE
            pre.append(code)
    for el in list(cell.iter()):
        if el.tag == "br":
            el.tag, el.text = "span", CELL_LINE
        elif el.tag in _LINES:
            el.tag = "span"
            el.text = CELL_LINE + (el.text or "")
            el.tail = CELL_LINE + (el.tail or "")
    for link in cell.iter("a"):
        if "|" in (link.get("href") or ""):
            link.set("href", link.get("href").replace("|", "%7C"))
    for el in cell.iter():  # a bar in the text does not end the column
        if isinstance(el.tag, str):
            el.text = el.text and el.text.replace("|", "\\|")
        if el is not cell:
            el.tail = el.tail and el.tail.replace("|", "\\|")
