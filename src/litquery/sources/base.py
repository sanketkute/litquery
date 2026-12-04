"""What every source adapter offers, plus helpers they share."""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

from ..http import ApiError, Http
from ..keys import KeyStore
from ..models import Page, Translation
from ..query import Node, Phrase, QueryError, leaves

FIELDS = ("tak", "title_abs", "title")
FIELD_LABELS = {
    "tak": "title, abstract and keywords",
    "title_abs": "title and abstract",
    "title": "title only",
}


class TranslationError(QueryError):
    """The neutral search string cannot be expressed for this source."""


def check_fields(fields: str) -> str:
    if fields not in FIELDS:
        raise QueryError(f"fields must be one of {', '.join(FIELDS)}; got '{fields}'.")
    return fields


def check_years(year_from: int | None, year_to: int | None) -> tuple[int | None, int | None]:
    for value in (year_from, year_to):
        if value is not None and not 1500 <= int(value) <= 2100:
            raise QueryError(f"'{value}' is not a plausible publication year.")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise QueryError("year_from is later than year_to.")
    return year_from, year_to


def this_year() -> int:
    return dt.date.today().year


def wildcard_notes(
    node: Node,
    label: str,
    *,
    min_prefix: int = 3,
    question: bool = True,
    left: bool = False,
    in_phrase: bool = True,
    max_words: int | None = None,
) -> list[str]:
    """Warnings for wildcards the source handles differently or not at all."""
    notes: list[str] = []
    count = 0
    for leaf in leaves(node):
        if not leaf.wildcard:
            continue
        count += 1
        if isinstance(leaf, Phrase) and not in_phrase:
            notes.append(f'{label} does not support wildcards inside a quoted phrase ("{leaf.text}").')
        for word in leaf.text.split():
            if "*" not in word and "?" not in word:
                continue
            if "?" in word and not question:
                notes.append(f'{label} does not support "?" as a wildcard ("{word}").')
            if word[0] in "*?":
                if not left:
                    notes.append(f'{label} does not allow a wildcard at the start of a word ("{word}").')
                continue
            stem = re.split(r"[*?]", word, maxsplit=1)[0]
            if len(stem) < min_prefix:
                notes.append(
                    f'{label} needs at least {min_prefix} characters before a wildcard ("{word}").'
                )
    if max_words is not None and count > max_words:
        notes.append(
            f"{label} allows at most {max_words} truncated terms per search; this string has {count}. "
            "Expect an error or a wrong count, and spell the variants out in a native query instead."
        )
    return notes


class Source:
    """Base class for one bibliographic service."""

    name = ""
    label = ""
    role = "extra"  # "main" search database, "extra" open index, or "lookup" only
    about = ""
    key_name: str | None = None
    key_required = False
    searchable = True
    min_interval = 0.0
    daily_limit: int | None = None
    check_query = ""

    def __init__(self, http: Http, keys: KeyStore):
        self.http = http
        self.keys = keys

    # ----------------------------------------------------------------- keys

    def key(self) -> str | None:
        return self.keys.get(self.key_name) if self.key_name else None

    def configured(self) -> bool:
        return bool(self.key()) if self.key_required else True

    def require_key(self) -> str:
        key = self.key()
        if not key:
            raise ApiError(
                self.name,
                f"no API key is stored. Store one with: litquery keys set {self.key_name}",
                kind="auth",
            )
        return key

    # --------------------------------------------------------------- search

    def translate(
        self,
        node: Node,
        *,
        fields: str = "tak",
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> Translation:
        raise TranslationError(f"{self.label} cannot be searched with a translated query.")

    def native(
        self, text: str, *, year_from: int | None = None, year_to: int | None = None
    ) -> Translation:
        """Wrap a query the caller wrote in this source's own syntax."""
        warnings = []
        if year_from is not None or year_to is not None:
            warnings.append(
                f"Year limits are not added to a native {self.label} query; put them in the query itself."
            )
        return Translation(native=text.strip(), warnings=warnings)

    def fetch(
        self,
        tr: Translation,
        state: dict[str, Any] | None = None,
        size: int | None = None,
        relevance: bool = False,
    ) -> Page:
        raise NotImplementedError

    def count(self, tr: Translation) -> int | None:
        return self.fetch(tr, None, size=1).total

    # ---------------------------------------------------------------- check

    def check(self) -> dict[str, Any]:
        """One small live request to see whether the source answers."""
        if self.key_required and not self.key():
            return {"ok": False, "detail": "no API key stored"}
        try:
            total = self.count(Translation(native=self.check_query))
        except ApiError as err:
            return {"ok": False, "detail": err.message, "kind": err.kind}
        return {"ok": True, "detail": f"answered a test query ({total} hits)"}
