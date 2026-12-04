"""CORE search API (open-access aggregator).

CORE holds repository copies and preprints, so its records overlap with the
main databases and their metadata is less tidy. Two limits found when testing
the live API: a search with NOT returned nothing, and wildcards are not
expanded. A search string that needs either cannot be translated for CORE.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import httpx

from ..http import ApiError, body_snippet, json_of
from ..models import Page, Record, Translation
from ..query import AndNot, And, Node, Or, Phrase, Renderer, Term, leaves
from ..textnorm import as_list, drop_repeated_authors, to_int
from .base import Source, TranslationError, check_fields, check_years

URL = "https://api.core.ac.uk/v3/search/works"
PAGE = 100
MAX_OFFSET = 10_000
_WORD = re.compile(r"^\w+$", re.UNICODE)


class _Renderer(Renderer):
    """Puts the field name in front of every term: (title:x OR abstract:x)."""

    def __init__(self, names: list[str]):
        self.names = names

    def _qualify(self, text: str) -> str:
        parts = [f"{name}:{text}" for name in self.names]
        return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"

    def term(self, node: Term) -> str:
        # Anything but letters and digits is quoted, so it cannot be read as an operator.
        return self._qualify(node.text if _WORD.match(node.text) else f'"{node.text}"')

    def phrase(self, node: Phrase) -> str:
        return self._qualify(f'"{node.text}"')


def _has_not(node: Node) -> bool:
    if isinstance(node, AndNot):
        return True
    if isinstance(node, (And, Or)):
        return any(_has_not(item) for item in node.items)
    return False


def _year_clause(year_from: int | None, year_to: int | None) -> str:
    parts = []
    if year_from is not None:
        parts.append(f"yearPublished>={year_from}")
    if year_to is not None:
        parts.append(f"yearPublished<={year_to}")
    return " AND ".join(parts)


def _classify(source: str, response: httpx.Response) -> ApiError | None:
    status = response.status_code
    if status < 400:
        return None
    text = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            text = str(body.get("message") or body.get("error") or "")
    except ValueError:
        pass
    text = text or body_snippet(response, 200)
    if status == 429:
        # CORE locks a caller out for minutes, so waiting a few seconds and retrying is no use.
        until = ""
        stamp = response.headers.get("x-ratelimit-retry-after", "")
        try:
            when = dt.datetime.fromisoformat(stamp.replace("+0000", "+00:00"))
            until = f" until {when.astimezone(dt.timezone.utc):%H:%M} UTC"
        except ValueError:
            pass
        return ApiError(
            source,
            f"the request allowance is used up{until}. An API key allows more requests.",
            status=status,
            kind="quota",
        )
    if status in (401, 403):
        return ApiError(source, f"the API key was refused: {text}", status=status, kind="auth")
    if status in (400, 404, 422):
        return ApiError(source, f"CORE could not read the query: {text}", status=status, kind="query")
    kind = "server" if status >= 500 else "error"
    return ApiError(source, f"HTTP {status}: {text}", status=status, kind=kind)


class Core(Source):
    name = "core"
    label = "CORE"
    role = "extra"
    about = "Open-access aggregator (repository copies and preprints). No NOT, no wildcards."
    key_name = "core_api_key"
    key_required = False
    check_query = 'title:"systematic literature review" AND yearPublished>=2023 AND yearPublished<=2023'

    @property
    def min_interval(self) -> float:  # type: ignore[override]
        return 2.6 if self.key() else 6.5

    # ---------------------------------------------------------- translation

    def translate(self, node: Node, *, fields="tak", year_from=None, year_to=None) -> Translation:
        check_fields(fields)
        year_from, year_to = check_years(year_from, year_to)
        if _has_not(node):
            raise TranslationError(
                "CORE does not handle NOT reliably (a test search with AND NOT returned nothing). "
                "Remove the NOT part for CORE, pass a native CORE query, or leave CORE out of this search."
            )
        wild = list(dict.fromkeys(leaf.text for leaf in leaves(node) if leaf.wildcard))
        if wild:
            raise TranslationError(
                f"CORE does not expand wildcards ({', '.join(wild[:4])}). Spell the variants out "
                "with OR, pass a native CORE query, or leave CORE out of this search."
            )
        names = ["title"] if fields == "title" else ["title", "abstract"]
        native = _Renderer(names).render(node)
        warnings = []
        if fields == "tak":
            warnings.append("CORE searches title and abstract; keywords are not covered.")
        years = _year_clause(year_from, year_to)
        if years:
            native = f"({native}) AND {years}"
        return Translation(native=native, warnings=warnings)

    def native(self, text: str, *, year_from=None, year_to=None) -> Translation:
        year_from, year_to = check_years(year_from, year_to)
        years = _year_clause(year_from, year_to)
        native = f"({text.strip()}) AND {years}" if years else text.strip()
        return Translation(native=native)

    # -------------------------------------------------------------- request

    def fetch(self, tr: Translation, state=None, size=None, relevance=False) -> Page:
        key = self.key()
        offset = int((state or {}).get("offset", 0))
        response = self.http.get(
            self.name,
            URL,
            params={"q": tr.native, "limit": min(size or PAGE, PAGE), "offset": offset, **tr.params},
            headers={"Authorization": f"Bearer {key}"} if key else None,
            min_interval=self.min_interval,
            classify=_classify,
            secrets=[key],
        )
        remaining = to_int(response.headers.get("x-ratelimit-remaining"))
        if remaining is not None:
            self.http.quota.note(self.name, remaining_now=remaining)
        data = json_of(self.name, response)
        if not isinstance(data, dict):
            raise ApiError(self.name, "the reply had an unexpected shape.", kind="server")
        total = to_int(data.get("totalHits"))
        works = [w for w in as_list(data.get("results")) if isinstance(w, dict)]
        records = [self._record(w) for w in works if w.get("id") is not None]
        warnings = []
        next_state = None
        next_offset = offset + len(works)
        if works and total is not None and next_offset < total:
            if next_offset < MAX_OFFSET:
                next_state = {"offset": next_offset}
            else:
                warnings.append("CORE returns at most the first 10,000 records of a search.")
        return Page(records=records, total=total, next_state=next_state, raw=data, warnings=warnings)

    # --------------------------------------------------------------- record

    def _record(self, work: dict[str, Any]) -> Record:
        # CORE joins the author lists of all copies of a paper, so a person can be there twice.
        authors = drop_repeated_authors(
            str(a.get("name")).strip()
            for a in as_list(work.get("authors"))
            if isinstance(a, dict) and a.get("name")
        )
        venue = None
        for journal in as_list(work.get("journals")):
            if isinstance(journal, dict) and journal.get("title"):
                venue = str(journal["title"])
                break
        url = None
        for link in as_list(work.get("links")):
            if isinstance(link, dict) and link.get("type") == "display":
                url = link.get("url")
        publisher = work.get("publisher")
        if isinstance(publisher, dict):
            publisher = publisher.get("name")
        publisher = str(publisher).strip(" '\"") if publisher else None
        return Record(
            source=self.name,
            source_id=str(work.get("id")),
            title=str(work.get("title") or ""),
            authors=authors,
            year=to_int(work.get("yearPublished")),
            venue=venue,
            doi=work.get("doi"),
            abstract=work.get("abstract"),
            doc_type=work.get("documentType") or None,
            url=url or work.get("downloadUrl"),
            publisher=publisher or None,
            cited_by=to_int(work.get("citationCount")),
            extra={
                k: v
                for k, v in {
                    "download_url": work.get("downloadUrl"),
                    "arxiv": work.get("arxivId"),
                }.items()
                if v
            },
        )
