"""Text clean-up used for storing, matching and exporting records."""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Any, Iterable

# A markup tag: <name>, </name>, <ns:name attr="value">, <name/>. Attributes must have the
# form name=value, so that "a<b and c>d" in running text is not mistaken for a tag.
_TAG = re.compile(
    r"</?(?:[A-Za-z][A-Za-z0-9_-]*:)?([A-Za-z][A-Za-z0-9_-]*)"
    r"(?:\s+[\w:.-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s<>\"']+))*\s*/?>"
)
# Tags that sit inside a word or sentence. They go without leaving a space, so that
# CO<sub>2</sub> reads CO2 like everywhere else. ("inf" is Scopus's subscript tag.)
_INLINE_TAGS = frozenset(
    {
        "sub", "sup", "inf", "i", "b", "em", "strong", "span", "u", "sc", "small", "tt", "font",
        "a", "italic", "bold", "underline", "monospace", "smallcaps", "roman", "hi",
    }
)
_WS = re.compile(r"\s+")
_NONALNUM = re.compile(r"[^a-z0-9]+")
_DOI = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
_YEAR = re.compile(r"(?<!\d)(1[5-9]\d\d|20\d\d|2100)(?!\d)")
_INITIALS = re.compile(r"^(?:[A-Z]\.?-?){1,4}$")
# Lower-case words that come before a family name. They are left out of the matching key,
# because sources disagree on whether they belong to it ("van Gogh, V." / "Vincent van Gogh").
NAME_PARTICLES = frozenset(
    {
        "van", "von", "vom", "de", "der", "den", "da", "di", "du", "le", "la", "del", "della",
        "dos", "das", "ten", "ter", "el", "al", "bin", "ibn", "zu", "zur", "af", "av",
    }
)


# The heading "Abstract", delivered by some indexes as the first word of the abstract. With
# punctuation behind it, or in capitals before ordinary text, it is always the heading.
_HEADING_MARKED = re.compile(r"^(?i:abstract)\s*(?:[:.‒-―]|-(?=\s*[A-Z]))\s*")
_HEADING_CAPITALS = re.compile(r"^ABSTRACT\s+(?=[A-Z][a-z]|[A-Z]\s|[a-z0-9\"'(\[])")
# Without punctuation it is only taken for the heading before a word that cannot belong to
# it, so that "Abstract Meaning Representation ..." and "Abstract Art was ..." stay whole.
_HEADING_PLAIN = re.compile(
    r"^Abstract\s+(?=(?:A|An|The|This|These|Those|In|On|At|By|For|From|To|With|Within|Among|"
    r"Under|Over|After|Before|During|Since|Despite|Due|Given|Based|Using|As|We|Our|It|Its|"
    r"There|Here|One|Two|Three|Many|Most|Some|Several|Each|Every|All|Both|Such|New|Recent|"
    r"Recently|Today|Nowadays|Current|Currently|Although|While|When|If|Because|How|What|Why|"
    r"Background|Purpose|Objective|Objectives|Aim|Aims|Context|Introduction|Motivation)\b)"
)
# What a database sends where it has no abstract, e.g. Scopus: "[No abstract available]".
_NO_ABSTRACT = re.compile(
    r"^\W*(?:no abstract|abstract (?:is )?(?:not |un)available|not available|"
    r"(?:n/?a|none|null|abstract)\W*$)",
    re.IGNORECASE,
)


def _untag(match: re.Match) -> str:
    return "" if match.group(1).lower() in _INLINE_TAGS else " "


def clean_text(value: Any) -> str | None:
    """Unescape entities, drop markup tags and collapse whitespace."""
    if value is None:
        return None
    text = html.unescape(str(value))
    text = _TAG.sub(_untag, text)
    text = _WS.sub(" ", text).strip()
    return text or None


def clean_abstract(value: Any) -> str | None:
    """clean_text for an abstract: also drops a leading "Abstract" heading, and gives None
    for the notes databases send in place of a missing abstract."""
    text = clean_text(value)
    if not text:
        return None
    for heading in (_HEADING_MARKED, _HEADING_CAPITALS, _HEADING_PLAIN):
        match = heading.match(text)
        if match:
            text = text[match.end() :].strip()
            break
    if not text or (len(text) < 100 and _NO_ABSTRACT.match(text)):
        return None
    return text


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_title(title: Any) -> str:
    """Lower-case letters and digits only, single spaces. Used for matching."""
    text = clean_text(title) or ""
    text = strip_accents(text).lower()
    return _NONALNUM.sub(" ", text).strip()


def normalize_doi(value: Any) -> str | None:
    """Return the bare lower-case DOI, or None if the value holds none."""
    if not value:
        return None
    match = _DOI.search(str(value).strip())
    if not match:
        return None
    doi = match.group(0)
    while doi:
        last = doi[-1]
        if last in ".,;\"'":
            doi = doi[:-1]
        elif last == ")" and doi.count(")") > doi.count("("):
            doi = doi[:-1]
        elif last == "]" and doi.count("]") > doi.count("["):
            doi = doi[:-1]
        elif last == ">" and doi.count(">") > doi.count("<"):
            doi = doi[:-1]
        else:
            break
    return doi.lower() or None


def surname(author: str) -> str:
    """Best guess at the family name inside an author string."""
    text = (author or "").strip()
    if not text:
        return ""
    if "," in text:
        return text.split(",", 1)[0].strip()
    parts = text.split()
    if len(parts) == 1:
        return parts[0]
    # "Smith J." and "WU J" end in initials. A short all-capitals family name ("WU") looks
    # like initials too, so the longer of the two ends counts as the name.
    last_is_initials = _INITIALS.match(parts[-1]) and (
        not _INITIALS.match(parts[0]) or len(parts[0].strip(".")) > len(parts[-1].strip("."))
    )
    if last_is_initials:
        while len(parts) > 1 and _INITIALS.match(parts[-1]):
            parts.pop()
        return " ".join(parts)
    return parts[-1]


def author_key(authors: Iterable[str] | None) -> str:
    """Normalised family name of the first author, for matching."""
    for author in authors or []:
        words = strip_accents(surname(author)).lower().split()
        while len(words) > 1 and words[0] in NAME_PARTICLES:
            words.pop(0)
        name = re.sub(r"[^a-z]", "", "".join(words))
        if name:
            return name
    return ""


def _person_key(name: str) -> str:
    """The name in given-family order, letters and digits only: equal for "Li, Wei" and "Wei Li"."""
    if "," in name:
        family, given = name.split(",", 1)
        name = f"{given} {family}"
    text = strip_accents(name).casefold()
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text).split())


def drop_repeated_authors(authors: Iterable[str]) -> list[str]:
    """Drop a name that an earlier entry gives in the other order ("Wei Li", then "Li, Wei").

    An aggregator that joins the author lists of several copies of a paper lists a person
    once per spelling. Two entries written the same way stay: they can be two people.
    """
    kept: list[str] = []
    first_form: dict[str, bool] = {}
    for author in authors:
        key = _person_key(author)
        with_comma = "," in author
        if key and key in first_form and first_form[key] != with_comma:
            continue
        first_form.setdefault(key, with_comma)
        kept.append(author)
    return kept


def to_int(value: Any) -> int | None:
    """A whole number from an int, a float without fraction ("12.0") or text; else None."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    try:
        return int(text)
    except ValueError:
        pass
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() else None


def year_of(value: Any) -> int | None:
    """First plausible four-digit year found in the value."""
    if value is None:
        return None
    if isinstance(value, int):
        return value if 1500 <= value <= 2100 else None
    match = _YEAR.search(str(value))
    return int(match.group(1)) if match else None


def as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def shorten(text: str | None, limit: int) -> str | None:
    if text is None or len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace():  # the cut falls inside a word: drop the broken word
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.;:") + " ..."
