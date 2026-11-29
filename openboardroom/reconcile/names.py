"""Nominee names as proxies and 8-Ks print them: parsing and matching (spec §6.5).

The same director is printed many ways: "Dr. Wanda M. Austin", "Allen, B. Marc",
"M.C. Brown", "Henry Samueli, Ph.D.", "Mary Agnes (Maggie) Wilderotter". Names
match when their surnames agree and their given names are compatible. A
short nickname that isn't printed ("Bob" for a stored "Bo") still doesn't
match, so it goes to review.
"""

import re
from dataclasses import dataclass

_TITLES = {"dr", "mr", "mrs", "ms", "prof", "sir", "dame", "hon", "rev"}
_SUFFIXES = {
    "jr", "sr", "ii", "iii", "iv", "phd", "md", "mph", "mba", "cbe", "obe", "dbe", "kbe",
    "esq", "jd", "cpa", "dds", "rn", "ret", "usn", "usa", "usaf", "usmc",
    "dvm", "edd", "dphil", "pharmd", "rph", "cfa", "frcp", "faan", "faap", "facp",
}  # fmt: skip
# A shortened given name matches its long form only from this many letters ("Geoff").
_MIN_PREFIX = 4


@dataclass(frozen=True)
class Name:
    """A parsed nominee name.

    Attributes:
        last: The surname, lowercased, without punctuation (for matching).
        printed_last: The surname as printed, lowercased, with hyphens and
            apostrophes kept (for finding it in an 8-K).
        given: Given names and initials, lowercased, in order.
        nicknames: Names printed in parentheses.
    """

    last: str
    printed_last: str
    given: tuple[str, ...]
    nicknames: tuple[str, ...]


def _bare(token: str) -> str:
    return re.sub(r"[^\w]", "", token)


def _is_suffix(part: str) -> bool:
    words = [_bare(w).lower() for w in part.split()]
    return bool(words) and all(w in _SUFFIXES for w in words)


def parse(name: str) -> Name:
    """Parse a name as printed.

    Args:
        name: The name, e.g. ``"Allen, B. Marc"`` or ``"Dr. Wanda M. Austin"``.

    Returns:
        Its parts.
    """
    text = name.replace("’", "'").replace("‘", "'")
    nicknames = tuple(_bare(n).lower() for n in re.findall(r"\(([^)]*)\)", text) if _bare(n))
    text = re.sub(r"\([^)]*\)", " ", text)
    parts = [p.strip() for p in text.split(",") if p.strip()]
    while len(parts) > 1 and _is_suffix(parts[-1]):
        parts.pop()
    if len(parts) == 2 and " " not in parts[0]:
        parts = [parts[1], parts[0]]  # "Allen, B. Marc" is "B. Marc Allen"
    tokens: list[str] = []
    for word in " ".join(parts).split():
        word = word.strip(".,;:").lower()
        # "M.C." is two initials.
        if re.fullmatch(r"(?:[a-z]\.){2,}[a-z]?\.?|(?:[a-z]\.)+[a-z]", word):
            tokens += [c for c in word if c.isalpha()]
        elif word:
            tokens.append(word)
    while tokens and _bare(tokens[0]) in _TITLES:
        tokens.pop(0)
    while tokens and _bare(tokens[-1]) in _SUFFIXES:
        tokens.pop()
    if not tokens:
        return Name("", "", (), nicknames)
    printed = tokens[-1].strip("'")
    given = tuple(_bare(t) for t in tokens[:-1] if _bare(t))
    return Name(_bare(printed), printed, given, nicknames)


def _given_compatible(a: Name, b: Name) -> bool:
    if not a.given or not b.given:
        return True
    first_a, first_b = a.given[0], b.given[0]
    if len(first_a) == 1 or len(first_b) == 1:
        return first_a[0] == first_b[0]
    names_a = {t for t in (*a.given, *a.nicknames) if len(t) > 1}
    names_b = {t for t in (*b.given, *b.nicknames) if len(t) > 1}
    if names_a & names_b:
        return True
    short, long = sorted((first_a, first_b), key=len)
    return len(short) >= _MIN_PREFIX and long.startswith(short)


def compatible(a: Name, b: Name) -> bool:
    """Whether two parsed names can be the same person.

    Surnames must agree. Given names agree when they share a name (a middle
    name or a nickname counts), when either first name is an initial of the
    other, or when one first name is a shortened form of at least four
    letters ("Geoff" for "Geoffrey").

    Args:
        a: One name.
        b: The other.

    Returns:
        True when they can match.
    """
    return bool(a.last) and a.last == b.last and _given_compatible(a, b)
