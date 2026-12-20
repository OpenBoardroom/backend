"""HTML pages for the review dashboard (BR-71).

Every value from the database, a filing, the model or the request is
untrusted. It reaches the page only through `esc`.
"""

import html
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from openboardroom.review import render, store
from openboardroom.review.walk import Position

_FACT_LABELS = {
    "type": "type", "category": "category", "effect": "effect", "lead_filer": "lead filer",
    "representative": "representative", "co_filers": "co-filers",
    "board_recommendation": "board recommends", "vote_base": "vote base",
    "vote_threshold_pct": "threshold %", "abstentions_count_against": "abstentions count against",
    "vote_standard_text": "vote standard", "request": "request", "status": "status",
}  # fmt: skip
_QUOTES = (("source_quote", "source"), ("recommendation_quote", "recommendation"),
           ("vote_standard_quote", "vote standard"))  # fmt: skip
_KIND_LABELS = {"summary": "Summary", "proponent_argument": "Proponent argument",
                "board_argument": "Board argument"}  # fmt: skip


_KEYS = (
    '<aside id="keys" hidden><h2>Shortcuts</h2><dl>'
    "<dt>j</dt><dd>skip to the next</dd><dt>k</dt><dd>previous item</dd>"
    "<dt>1–3</dt><dd>focus a text</dd><dt>a</dt><dd>approve the focused text</dd>"
    "<dt>A</dt><dd>approve the whole item</dd><dt>e</dt><dd>edit the focused text</dd>"
    "<dt>r</dt><dd>reject the focused text (type a reason)</dd><dt>f</dt><dd>fix a fact</dd>"
    "<dt>Esc</dt><dd>leave a field</dd><dt>Ctrl/⌘+Enter</dt><dd>submit the form</dd>"
    "<dt>?</dt><dd>show or hide this list</dd></dl></aside>"
)


def esc(value: object) -> str:
    """Escape any value for HTML text or a quoted attribute."""
    return html.escape(str(value), quote=True)


@dataclass(frozen=True)
class Frame:
    """What every page around a position shares.

    Attributes:
        queue: The review queue, for the sidebar.
        token: The form token for this server.
        at: The position on screen, or None off the walk.
        error: A message from the last action, shown above the content.
        tier: The tier ``at``'s filing had when the reviewer arrived, sent with
            every form so the walk goes on in that tier; None when not queued.
    """

    queue: list[store.QueuedFiling]
    token: str
    at: Position | None = None
    error: str | None = None
    tier: int | None = None


def shell(title: str, main: str, frame: Frame) -> str:
    """Wrap a page's content with the sidebar and the page head."""
    error = f'<p class="error" role="alert">{esc(frame.error)}</p>' if frame.error else ""
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        f"<title>{esc(title)} · review</title>"
        '<link rel=stylesheet href="/review.css">'
        '<script src="/shortcuts.js" defer></script></head><body>'
        f"{_sidebar(frame)}<main>{error}{main}</main>{_KEYS}</body></html>"
    )


def _sidebar(frame: Frame) -> str:
    current = frame.at.accession if frame.at else None
    rows: list[str] = []
    for q in frame.queue:
        mark = ' aria-current="page"' if q.accession == current else ""
        counts = f"{q.pending_texts} pending"
        if q.needs_manual:
            counts += f", {q.needs_manual} by hand"
        if q.pending_changes:
            counts += f", {q.pending_changes} changes"
        if q.open_reports:
            counts += f", {q.open_reports} reports" if q.open_reports != 1 else ", 1 report"
        rows.append(
            f'<li><a href="/filing/{esc(q.accession)}"{mark}>{esc(q.ticker)} '
            f"<small>{esc(q.accession)}</small></a> <small>{esc(q.stage)} · {esc(counts)}</small>"
            "</li>"
        )
    return (
        f'<nav class="queue"><h2>Queue ({len(frame.queue)})</h2><ol>{"".join(rows)}</ol>'
        '<p><a href="/regenerate">Regenerate rejected</a> · <a href="/publish">Publish</a></p>'
        "</nav>"
    )


def form(action: str, frame: Frame, fields: str, button: str, *, key: str | None = None) -> str:
    """A POST form carrying the token, the current position, and the arrival tier."""
    at = f'<input type=hidden name=at value="{esc(frame.at.path())}">' if frame.at else ""
    if frame.at and frame.tier is not None:
        at += f'<input type=hidden name=tier value="{frame.tier}">'
    data = f' data-key="{esc(key)}"' if key else ""
    return (
        f'<form method=post action="{esc(action)}"{data}>'
        f'<input type=hidden name=token value="{esc(frame.token)}">{at}{fields}'
        f"<button>{esc(button)}</button></form>"
    )


def _quote(label: str, text: str | None, source_url: str) -> str:
    if not text:
        return ""
    link = render.quote_link(source_url, text)
    return (
        f'<blockquote><span class="label">{esc(label)}</span> “{esc(text)}” '
        f'<a href="{esc(link)}" target=_blank rel="noopener noreferrer">source ↗</a></blockquote>'
    )


def _facts(item: store.ItemView, source_url: str) -> str:
    rows = "".join(
        f"<dt>{esc(label)}</dt><dd>{esc(_value(item.fields.get(field)))}</dd>"
        for field, label in _FACT_LABELS.items()
        if item.fields.get(field) not in (None, "", [])
    )
    nominees = f"<dt>nominees</dt><dd>{esc('; '.join(item.nominees))}</dd>" if item.nominees else ""
    quotes = "".join(_quote(label, item.fields.get(f), source_url) for f, label in _QUOTES)
    return f'<dl class="facts">{rows}{nominees}</dl>{quotes}'


def _value(value: Any) -> str:
    if isinstance(value, list):
        return "; ".join(str(v) for v in value)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    return str(value)


def _header(view: store.FilingView) -> str:
    m = view.meeting or {}
    checks = "".join(f"<li>{esc(name)}: {esc(detail)}</li>" for name, detail in view.failed_checks)
    failed = f'<ul class="failed">{checks}</ul>' if checks else ""
    return (
        f'<p class="filing">{esc(view.ticker)} · <a href="{esc(view.source_url)}" target=_blank '
        f'rel="noopener noreferrer">{esc(view.accession)}</a> · {esc(view.stage)} · meeting '
        f"{esc(m.get('meeting_date') or 'not stated')}</p>{failed}"
    )


def text_block(text: store.TextView, index: int, actions: str) -> str:
    """One text of an item: kind, id, version, origin, status, body, and its actions."""
    body = esc(text.body) if text.body else "<em>(none)</em>"
    return (
        f'<article class="text {esc(text.review_status)}" data-text="{index}" tabindex=-1>'
        f"<h3>{esc(_KIND_LABELS.get(text.kind, text.kind))} <small>#{text.id} · v{text.version} "
        f"· {esc(text.origin)} · {esc(text.review_status)}</small></h3>"
        f"<p class=body>{body}</p>{actions}</article>"
    )


_RESOLUTIONS = (("fixed", "Fixed"), ("no_change", "No change needed"), ("spam", "Spam"))


def _resolve_form(action: str, frame: Frame, button: str) -> str:
    options = "".join(f'<option value="{v}">{esc(label)}</option>' for v, label in _RESOLUTIONS)
    return form(
        action,
        frame,
        f'<select name=status aria-label="Resolution">{options}</select>'
        '<input type=text name=note aria-label="Note" placeholder="Note (optional)">',
        button,
    )


def reports_section(item: store.ItemView, frame: Frame) -> str:
    """The item's open reader reports, before its texts; empty when there are none.

    A report's text and link are untrusted input from anyone. Both are escaped,
    and the link is shown as text, never as an anchor.
    """
    if not item.reports:
        return ""
    blocks = "".join(
        f'<article class="report"><h3>Report #{r.id} <small>· {esc(r.part)} · '
        f"{esc(r.received_at.strftime('%Y-%m-%d %H:%M'))}</small></h3>"
        f"<p class=body>{esc(r.body)}</p>"
        + (
            f"<p><small>Link given (not followed): <code>{esc(r.source_url)}</code></small></p>"
            if r.source_url
            else ""
        )
        + f'<div class="actions">{_resolve_form(f"/report/{r.id}/resolve", frame, "Resolve")}</div>'
        "</article>"
        for r in item.reports
    )
    everything = (
        _resolve_form(f"/item/{item.id}/reports/resolve", frame, "Resolve all reports")
        if len(item.reports) > 1
        else ""
    )
    return (
        f'<section class="reports"><h2>Reader reports ({len(item.reports)})</h2>{blocks}'
        f"{everything}</section>"
    )


def item_page(
    view: store.FilingView,
    item: store.ItemView,
    frame: Frame,
    *,
    texts: Iterable[str],
    actions: str = "",
    nav: str = "",
) -> str:
    """The page for one item: filing header, facts, texts, and item-level actions."""
    number = [i.id for i in view.items].index(item.id) + 1
    title = item.fields.get("title") or f"Item {item.number}"
    main = (
        f"{_header(view)}<h1>Proposal {number} of {len(view.items)}: {esc(title)}"
        f"{' <small>published</small>' if item.published else ''}</h1>"
        f"{_facts(item, view.source_url)}{reports_section(item, frame)}{''.join(texts)}"
        f"{actions}{nav}{_results(view)}"
    )
    return shell(f"{view.ticker} {title}", main, frame)


def change_block(change: store.ChangeView, actions: str) -> str:
    """One pending change, with its quote linked into the supplement."""
    target = f"item {change.item_number}" if change.item_number else "new item"
    proposed = json.dumps(change.proposed, ensure_ascii=False)
    return (
        f'<article class="change"><h3>Change #{change.id} · {esc(target)} · '
        f"{esc(change.field)}</h3><p>Proposed: <code>{esc(proposed)}</code></p>"
        f"<p><small>supplement {esc(change.supplement_accession)}</small></p>"
        f"{_quote('quote', change.source_quote, change.supplement_url)}{actions}</article>"
    )


def changes_page(view: store.FilingView, frame: Frame, blocks: Iterable[str], nav: str) -> str:
    """The filing's pending supplement changes."""
    body = "".join(blocks) or "<p>No pending changes.</p>"
    main = f"{_header(view)}<h1>Pending changes</h1>{body}{nav}"
    return shell(f"{view.ticker} changes", main, frame)


def decide_page(view: store.FilingView, frame: Frame, sections: str, actions: str) -> str:
    """The filing screen: the meeting's and every item's facts, then the filing decision."""
    m = view.meeting
    meeting = (
        "<p>No meeting.</p>"
        if m is None
        else '<dl class="facts">'
        + "".join(
            f"<dt>{esc(k.replace('_', ' '))}</dt><dd>{esc(v)}</dd>"
            for k, v in m.items()
            if k != "date_quote" and v is not None
        )
        + "</dl>"
        + _quote("date", m.get("date_quote"), view.source_url)
    )
    items = "".join(
        f"<section class=item><h2>Item {esc(i.number)}: {esc(i.fields.get('title'))}</h2>"
        f"{_facts(i, view.source_url)}"
        f"{fix_form(f'/item/{i.id}/fix', store.FIXABLE_ITEM_FIELDS, frame)}</section>"
        for i in view.items
    )
    if m is not None:
        meeting += fix_form(
            f"/filing/{view.accession}/fix-meeting", store.FIXABLE_MEETING_FIELDS, frame
        )
    main = (
        f"{_header(view)}<h1>Filing decision</h1><h2>Meeting</h2>{meeting}{sections}{items}"
        f"{_results(view)}{actions}"
    )
    return shell(f"{view.ticker} decision", main, frame)


def _results(view: store.FilingView) -> str:
    if view.results is None:
        return ""
    return f"<pre class=results>{esc(chr(10).join(render.results(view.results)))}</pre>"


def message_page(title: str, message: str, frame: Frame, *, status_line: str = "") -> str:
    """A page with a heading and one message."""
    return shell(title, f"<h1>{esc(title)}</h1><p>{esc(message)}</p>{status_line}", frame)


def correct_form(text: store.TextView, frame: Frame) -> str:
    """Correct an approved text that a reader reported; the old version stays as history."""
    return (
        '<div class="actions"><details><summary>Correct this text</summary>'
        + form(
            f"/text/{text.id}/correct",
            frame,
            f'<textarea name=body required aria-label="Corrected text">{esc(text.body or "")}'
            "</textarea>"
            '<input type=text name=reason required placeholder="Why correct?" '
            'aria-label="Reason for correcting">',
            "Save correction",
        )
        + "</details></div>"
    )


def text_actions(text: store.TextView, frame: Frame, *, reported: bool = False) -> str:
    """The forms for one text: approve and reject when pending, edit when open.

    An approved text offers only a correction, and only while its item has open reports.
    """
    if text.review_status == "approved" and reported:
        return correct_form(text, frame)
    if text.review_status not in ("pending", "needs_manual"):
        return ""
    base = f"/text/{text.id}"
    parts: list[str] = []
    if text.review_status == "pending":
        parts.append(form(f"{base}/approve", frame, "", "Approve", key="approve"))
        parts.append(
            form(
                f"{base}/reject",
                frame,
                '<input type=text name=reason required placeholder="Why reject?" '
                'aria-label="Reason for rejecting" data-key="reason">',
                "Reject",
                key="reject",
            )
        )
    parts.append(
        "<details data-key=edit><summary>Edit</summary>"
        + form(
            f"{base}/edit",
            frame,
            f'<textarea name=body required aria-label="New text">{esc(text.body or "")}</textarea>'
            '<input type=text name=reason required placeholder="Why edit?" '
            'aria-label="Reason for editing">',
            "Save and approve",
        )
        + "</details>"
    )
    return f'<div class="actions">{"".join(parts)}</div>'


def approve_item_form(item: store.ItemView, frame: Frame) -> str:
    """Approve exactly the pending texts on screen; empty when none is pending."""
    shown = [t.id for t in item.texts if t.review_status == "pending"]
    if not shown:
        return ""
    fields = "".join(f'<input type=hidden name=texts value="{i}">' for i in shown)
    return form(f"/item/{item.id}/approve", frame, fields, "Approve whole item", key="approve-item")


def fix_form(action: str, fields: Iterable[str], frame: Frame, *, key: str | None = None) -> str:
    """Change one fact: a field from the fixable list, its new value, and why."""
    options = "".join(
        f'<option value="{esc(f)}">{esc(f.replace("_", " "))}</option>' for f in fields
    )
    return (
        f"<details{' data-key=' + esc(key) if key else ''}><summary>Fix a fact</summary>"
        + form(
            action,
            frame,
            f'<select name=field aria-label="Field">{options}</select>'
            '<input type=text name=value aria-label="New value" '
            'placeholder="New value (empty for none; ; between co-filers)">'
            '<input type=text name=reason required aria-label="Reason" placeholder="Why?">',
            "Fix",
        )
        + "</details>"
    )


def change_actions(change: store.ChangeView, frame: Frame) -> str:
    """Apply or reject one pending change, each with a reason."""
    reason = '<input type=text name=reason required aria-label="Reason" placeholder="Why?">'
    return (
        f'<div class="actions">{form(f"/change/{change.id}/apply", frame, reason, "Apply")}'
        f"{form(f'/change/{change.id}/reject', frame, reason, 'Reject')}</div>"
    )


def filing_actions(view: store.FilingView, frame: Frame, keep_href: str) -> str:
    """Clear, requeue or set aside a filing in review, or keep it in review."""
    # `form` escapes the action, so the accession goes in raw.
    base = f"/filing/{view.accession}"
    reason = '<input type=text name=reason required aria-label="Reason" placeholder="Why?">'
    # For a proxy with no facts whose meeting, read by hand, no index covers (BR-82).
    meeting_date = '<input type=date name=meeting_date required aria-label="Meeting date">'
    return (
        f'<div class="actions"><h2>Decide</h2>{form(f"{base}/clear", frame, reason, "Clear")}'
        f"{form(f'{base}/requeue', frame, reason, 'Requeue')}"
        f"{form(f'{base}/set-aside', frame, meeting_date + reason, 'Set aside')}"
        f'<a href="{esc(keep_href)}" data-key=skip>Keep in review</a></div>'
    )


def regenerate_page(frame: Frame, count: int, calls: int, limit: int) -> str:
    """Confirm a regenerate run: how many filings wait, and what it costs."""
    fields = (
        f'<label>At most <input name=limit type=number min=1 value="{limit}" required> '
        "filings</label>"
    )
    main = (
        "<h1>Regenerate rejected texts</h1>"
        f"<p>{count} filing{'s have' if count != 1 else ' has'} rejected texts.</p>"
        f"<p><strong>This makes up to {calls} paid model calls, one per filing.</strong></p>"
        f"{form('/regenerate', frame, fields, 'Regenerate')}"
        "<p><small>The page returns when the calls finish.</small></p>"
    )
    return shell("Regenerate", main, frame)


def publish_page(frame: Frame, count: int) -> str:
    """Confirm a publish run: how many proxy filings are ready."""
    main = (
        "<h1>Publish</h1>"
        f"<p>{count} checked proxy filing{'s' if count != 1 else ''} ready to publish.</p>"
        "<p>Publishes facts only. Texts go live when they're approved.</p>"
        f"{form('/publish', frame, '', 'Publish')}"
    )
    return shell("Publish", main, frame)


def result_page(title: str, summary: str, failures: Iterable[str], frame: Frame) -> str:
    """The outcome of a regenerate or publish run."""
    failed = "".join(f"<li>{esc(f)}</li>" for f in failures)
    main = f"<h1>{esc(title)}</h1><p>{esc(summary)}</p>" + (
        f'<ul class="failed">{failed}</ul>' if failed else ""
    )
    return shell(title, main + '<p><a href="/">Back to the queue</a></p>', frame)
