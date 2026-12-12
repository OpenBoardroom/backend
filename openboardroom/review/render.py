"""Plain-text rendering of a filing for review in a terminal."""

import json
import unicodedata
from typing import Any
from urllib.parse import quote

from openboardroom.review.store import ChangeView, FilingView, ItemView

# Spec §8.4: the two arguments stay within a quarter of each other's length.
_UNEVEN_SHARE = 0.25
_FRAGMENT_WORDS = 4


_NAMED = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}


def visible(value: str) -> str:
    """Show control, format and line-separator characters as escapes.

    Untrusted text (a reader's report) must not forge lines, move the cursor or
    plant a terminal hyperlink. Ordinary text passes through unchanged.
    """

    def one(c: str) -> str:
        if unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp"):
            return c
        if c in _NAMED:
            return _NAMED[c]
        return f"\\x{ord(c):02x}" if ord(c) < 0x100 else f"\\u{ord(c):04x}"

    return "".join(one(c) for c in value)


def quote_link(source_url: str, text: str) -> str:
    """Link to a quote inside the EDGAR document with a URL text fragment.

    Browsers that support text fragments scroll to and highlight the quote.
    Long quotes are matched by their first and last four words.

    Args:
        source_url: The EDGAR document.
        text: The verbatim quote.

    Returns:
        The link, or ``source_url`` alone for a blank quote.
    """
    words = text.split()
    if not words:
        return source_url

    def encode(part: list[str]) -> str:
        return quote(" ".join(part), safe="")

    if len(words) <= 2 * _FRAGMENT_WORDS:
        fragment = encode(words)
    else:
        fragment = f"{encode(words[:_FRAGMENT_WORDS])},{encode(words[-_FRAGMENT_WORDS:])}"
    return f"{source_url}#:~:text={fragment}"


def _quote(label: str, text: str | None, source_url: str) -> list[str]:
    if not text:
        return [f"  {label}: (none)"]
    return [f'  {label}: "{text}"', f"    {quote_link(source_url, text)}"]


def _arguments(item: ItemView) -> list[str]:
    counts = {t.kind: len((t.body or "").split()) for t in item.texts if t.kind != "summary"}
    proponent, board = counts.get("proponent_argument", 0), counts.get("board_argument", 0)
    if not proponent and not board:
        return []
    low, high = sorted((proponent, board))
    # One side missing is the most uneven case of all (spec §8.4).
    flag = " ONE-SIDED" if not low else " UNEVEN" if high - low > _UNEVEN_SHARE * high else ""
    return [f"  arguments: proponent {proponent}, board {board} words{flag}"]


def item(view: ItemView, source_url: str) -> str:
    """Render one ballot item: facts, quotes with links, and its texts.

    Args:
        view: The item.
        source_url: The EDGAR document, for quote links.

    Returns:
        Lines of text joined by newlines.
    """
    f = view.fields
    lines = [
        f"Item {view.number} (id {view.id}): {f['title']}"
        + ("  [published]" if view.published else ""),
        f"  {f['type']} · {f['category']} · {f['effect']} · board: {f['board_recommendation']}"
        + ("" if f["status"] == "active" else f" · {f['status']}"),
    ]
    if f["type"] == "shareholder":
        filers = [f"lead filer: {f['lead_filer'] or '(none named)'}"]
        if f["representative"]:
            filers.append(f"representative: {f['representative']}")
        if f["co_filers"]:
            filers.append(f"co-filers: {'; '.join(f['co_filers'])}")
        lines += [f"  {' · '.join(filers)}", f"  request: {f['request'] or '(none)'}"]
    threshold = "" if f["vote_threshold_pct"] is None else f" {f['vote_threshold_pct']}%,"
    against = f["abstentions_count_against"]
    lines.append(
        f"  vote: {f['vote_base']},{threshold} abstentions count against: "
        f"{'not stated' if against is None else against}"
    )
    if f["vote_standard_text"]:
        lines.append(f"  vote standard as written: {f['vote_standard_text']}")
    if view.nominees:
        lines.append(f"  nominees: {'; '.join(view.nominees)}")
    lines += _quote("source", f["source_quote"], source_url)
    lines += _quote("recommendation", f["recommendation_quote"], source_url)
    lines += _quote("vote standard", f["vote_standard_quote"], source_url)
    for report in view.reports:
        lines.append(f"  [report {report.id}] {report.part}: {visible(report.body)}")
        if report.source_url:
            lines.append(f"    link given: {visible(report.source_url)}")
    for text in view.texts:
        lines.append(
            f"  [{text.id}] {text.kind} v{text.version} {text.origin} {text.review_status}: "
            f"{text.body or '(none)'}"
        )
    lines += _arguments(view)
    return "\n".join(lines)


def change(view: ChangeView) -> str:
    """Render one pending change, with its quote linked into the supplement.

    Args:
        view: The change.

    Returns:
        Lines of text joined by newlines.
    """
    target = f"item {view.item_number}" if view.item_number else "new item"
    proposed = json.dumps(view.proposed, ensure_ascii=False)
    lines = [f"[change {view.id}] supplement {view.supplement_accession}: "
             f"{target}: {view.field} → {proposed}"]  # fmt: skip
    lines += _quote("quote", view.source_quote, view.supplement_url)
    return "\n".join(lines)


_COUNT_NAMES = ("for", "against", "abstain", "withheld", "broker_non_votes", "one_year",
                "two_years", "three_years")  # fmt: skip


def _count_line(label: str, entry: dict[str, Any]) -> str:
    counts = ", ".join(
        f"{name} {entry['counts'][name]}"
        for name in _COUNT_NAMES
        if entry["counts"].get(name) is not None
    )
    outcome = entry.get("stated_outcome") or "no stated outcome"
    if entry.get("computed_outcome"):
        outcome += f" (computed {entry['computed_outcome']})"
    return f"  {label}: {outcome}" + (f" · {counts}" if counts else "")


def results(read: dict[str, Any]) -> list[str]:
    """An 8-K's results read, item by item and nominee by nominee."""
    lines = [f"Results read from the 8-K (meeting {read.get('meeting_date')}):"]
    for item in read.get("items", []):
        label = f"item {item['number']}{item['part']}"
        stored = f" [{item['stored_title']}]" if item.get("stored_title") else ""
        lines.append(_count_line(label + stored, item))
        lines += [_count_line(f"{label}, {n['name']}", n) for n in item.get("nominees", [])]
    return lines


def filing(view: FilingView) -> str:
    """Render a whole filing: header, failed checks, meeting, and every item.

    Args:
        view: The filing.

    Returns:
        Text ending in a newline.
    """
    lines = [f"{view.ticker} {view.accession} [{view.stage}]", view.source_url]
    lines += [f"FAILED {name}: {detail}" for name, detail in view.failed_checks]
    m = view.meeting
    if m is None:
        lines.append("no meeting")
    else:
        lines.append(
            f"{m['kind']} meeting {m['meeting_date']} {m['meeting_time']}, {m['format']}; "
            f"record date {m['record_date'] or 'not stated'}; "
            + (
                "shares not stated"
                if m["shares_outstanding"] is None
                else f"{m['shares_outstanding']} shares"
            )
        )
        lines += _quote("date", m["date_quote"], view.source_url)
    if not view.items:
        lines.append("no items")
    for each in view.items:
        lines += ["", item(each, view.source_url)]
    if view.results is not None:
        lines += ["", *results(view.results)]
    if view.changes:
        lines += ["", "Pending changes from supplements:"]
        lines += [change(each) for each in view.changes]
    return "\n".join(lines) + "\n"
