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
MAX_SPAN = 50
# Above this share of digits, a table holds vote counts, not treatment.
COUNTS_SHARE = 0.3


def _count(cell: Tag, name: str) -> int:
    raw = str(cell.get(name) or "1")
    return min(int(raw), MAX_SPAN) if raw.isdigit() and int(raw) > 0 else 1


def _rows(table: Tag) -> list[str]:
    """Lay the table out on a grid, one line per row.

    A cell fills every column and row it spans, and a row gets every merged cell
    above it, even past its own last cell, so none leaks into a later row (final
    review).
    """
    carried: dict[int, tuple[str, int]] = {}  # column -> (text, rows still covered)
    lines: list[str] = []
    for tr in table.find_all("tr"):
        assert isinstance(tr, Tag)
        row: dict[int, str] = {}
        column = 0
        for cell in tr.find_all(["td", "th"], recursive=False):
            assert isinstance(cell, Tag)
            while column in carried:
                column += 1
            text = _WHITESPACE.sub(" ", cell.get_text(" ")).strip()
            span, down = _count(cell, "colspan"), _count(cell, "rowspan")
            for offset in range(span):
                # The text once, at the cell's first column.
                row[column + offset] = text if offset == 0 else ""
                if down > 1:
                    carried[column + offset] = (row[column + offset], down)
            column += span
        for col, (text, left) in list(carried.items()):
            row.setdefault(col, text)
            if left > 1:
                carried[col] = (text, left - 1)
            else:
                del carried[col]
        # A cell spanning rows was entered above with its full count, so the
        # row it started on used one of them.
        words = [row[c] for c in sorted(row) if row[c]]
        if words:
            lines.append(SEPARATOR.join(words))
    return lines


def _counts_table(table: Tag) -> bool:
    """A table of vote counts (last year's results), not a statement of treatment."""
    chars = [c for c in table.get_text("") if not c.isspace()]
    return bool(chars) and sum(c.isdigit() for c in chars) / len(chars) > COUNTS_SHARE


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
        if _VOTE_TABLE.search(table.get_text(" ")) and not _counts_table(table):
            rows = _rows(table)
            if rows:
                tables.append("\n".join(rows))
    return "\n\n".join(tables)
