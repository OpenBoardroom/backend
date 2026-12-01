"""Selecting the passages of a proxy that describe how votes are counted (BR-45).

The proxy's converted text keeps one paragraph per line. Lines that mention
abstentions, broker non-votes, withheld votes, the vote required, or the
shareholder-proposal deadline are kept with one line of context each side,
merged where they overlap, and capped in order, so the model reads a short
excerpt instead of the whole proxy.
"""

import re

_COUNTING = re.compile(
    r"(?i)broker\s+non[-\u2010\u2011]?votes?|\babstain|\babstention|\bwithh(old|eld)|"
    r"\bvotes?\s+required|required\s+vote|\beffect\s+of\b"
)
_PROPOSAL = re.compile(r"(?i)shareholder\s+proposals?|stockholder\s+proposals?|\bproposals?\b")
_DEADLINE = re.compile(r"(?i)deadline|must\s+be\s+received|14a-8|no\s+later\s+than")
CONTEXT_LINES = 1


def _wanted(line: str) -> bool:
    return bool(_COUNTING.search(line)) or bool(_PROPOSAL.search(line) and _DEADLINE.search(line))


def select_passages(text: str, max_words: int = 8000) -> str:
    """The proxy's vote-counting and proposal-deadline passages.

    Args:
        text: The proxy's plain text, one paragraph per line.
        max_words: The most words to keep; later passages are dropped first.

    Returns:
        The kept lines in document order, with ``…`` between gaps; empty when
        nothing matches.
    """
    lines = text.splitlines()
    keep: set[int] = set()
    for index, line in enumerate(lines):
        if _wanted(line):
            keep.update(range(max(0, index - CONTEXT_LINES),
                              min(len(lines), index + CONTEXT_LINES + 1)))  # fmt: skip
    out: list[str] = []
    words = 0
    previous = -2
    for index in sorted(keep):
        line = lines[index].strip()
        if not line:
            continue
        count = len(line.split())
        if words + count > max_words:
            break
        if index != previous + 1 and out:
            out.append("…")
        out.append(line)
        words += count
        previous = index
    return "\n".join(out)
