"""A proxy's vote-counting tables, rebuilt from its HTML with merged cells repeated (BR-45).

Many proxies state how abstentions and broker non-votes are counted in a table
whose cells span several rows (``rowspan``). Plain-text conversion keeps each
cell once, so the rows it covers look empty: Intel's 2026 proxy gives items 3
to 8 the cells of item 2 that way. Here each such table becomes one line per
row, its cells joined by `` | ``, with a merged cell repeated on every row it
covers. Only tables that mention abstentions or broker non-votes are kept. The
cell text is the filing's own; only the layout is ours.
"""

import re
import warnings

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from bs4.element import Tag

from openboardroom.text import decode

_VOTE_TABLE = re.compile(r"(?i)abstention|abstain|broker\s+non[-‐‑]?votes?")
_WHITESPACE = re.compile(r"\s+")
SEPARATOR = " | "
MAX_ROWSPAN = 50


def _span(cell: Tag) -> int:
    raw = str(cell.get("rowspan") or "1")
    return min(int(raw), MAX_ROWSPAN) if raw.isdigit() and int(raw) > 0 else 1


def _rows(table: Tag) -> list[str]:
    carried: dict[int, tuple[str, int]] = {}  # column -> (text, rows left)
    lines: list[str] = []
    for tr in table.find_all("tr"):
        assert isinstance(tr, Tag)
        cells: list[str] = []
        column = 0
        own = list(tr.find_all(["td", "th"], recursive=False))
        queue = list(own)
        while queue or column in carried:
            if column in carried:
                text, left = carried[column]
                cells.append(text)
                if left > 1:
                    carried[column] = (text, left - 1)
                else:
                    del carried[column]
            else:
                cell = queue.pop(0)
                text = _WHITESPACE.sub(" ", cell.get_text(" ")).strip()
                cells.append(text)
                if _span(cell) > 1:
                    carried[column] = (text, _span(cell) - 1)
            column += 1
        words = [c for c in cells if c]
        if words:
            lines.append(SEPARATOR.join(words))
    return lines


def vote_tables(html: bytes) -> str:
    """The proxy's tables about abstentions or broker non-votes, one row per line.

    Args:
        html: The proxy's raw HTML (untrusted; parsed, never executed).

    Returns:
        Each kept table's rows, tables separated by a blank line; empty when
        there are none.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(decode(html), "html.parser")
    tables: list[str] = []
    for table in soup.find_all("table"):
        if table.find("table") is not None:
            continue
        if _VOTE_TABLE.search(table.get_text(" ")):
            rows = _rows(table)
            if rows:
                tables.append("\n".join(rows))
    return "\n\n".join(tables)
