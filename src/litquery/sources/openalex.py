"""OpenAlex works API.

An extra search source and a supplier of abstracts by DOI. It works without a
key on a small shared daily allowance; a free key raises it.

OpenAlex has two kinds of text index. The normal one matches word stems
(simulation also finds simulations) and takes no wildcards. The exact one
(field name ending in .exact) matches words as written and takes wildcards.
A search string is split at its top-level ANDs so that only the parts with
wildcards go to the exact index.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from ..http import ApiError, body_snippet, json_of, scrub
from ..models import Page, Record, Translation
from ..query import And, AndNot, Node, Phrase, Renderer, leaves
from ..textnorm import as_list, normalize_doi, to_int
from .base import Source, TranslationError, check_fields, check_years, wildcard_notes

URL = "https://api.openalex.org/works"
SELECT = (
    "id,doi,display_name,publication_year,type,authorships,primary_location,biblio,"
    "cited_by_count,abstract_inverted_index,keywords"
)
PER_PAGE = 200
DOI_CHUNK = 50
_FILTER_BREAKERS = re.compile(r"[,|:]")


_SEARCH_FIELD = {
    "tak": "title_abstract_keywords.search",
    "title_abs": "title_and_abstract.search",
    "title": "title.search",
}


class _Renderer(Renderer):
    not_op = " NOT "

    def phrase(self, node: Phrase) -> str:
        # A comma or a bar would end the filter value; the index ignores punctuation anyway.
        text = " ".join(_FILTER_BREAKERS.sub(" ", node.text).split())
        return f'"{text}"'


def _has_wildcard(node: Node) -> bool:
    return any(leaf.wildcard for leaf in leaves(node))


def _split(node: Node) -> tuple[list[Node], list[Node]]:
    """The parts joined by AND at the top level, and the parts excluded with NOT."""
    if isinstance(node, AndNot):
        wanted, unwanted = _split(node.left)
        return wanted, unwanted + [node.right]
    if isinstance(node, And):
        wanted, unwanted = [], []
        for item in node.items:
            if isinstance(item, AndNot):
                more, less = _split(item)
                wanted += more
                unwanted += less
            else:
                wanted.append(item)
        return wanted, unwanted
    return [node], []


def _join(wanted: list[Node], unwanted: list[Node] | None = None) -> Node:
    node = wanted[0] if len(wanted) == 1 else And(tuple(wanted))
    for part in unwanted or []:
        node = AndNot(node, part)
    return node


def _year_filter(year_from: int | None, year_to: int | None) -> str:
    if year_from is not None and year_to is not None:
        return f"publication_year:{year_from}-{year_to}"
    if year_from is not None:
        return f"publication_year:>{year_from - 1}"
    if year_to is not None:
        return f"publication_year:<{year_to + 1}"
    return ""


def abstract_from_index(index: Any) -> str | None:
    """OpenAlex stores an abstract as {word: [positions]}; put it back in order."""
    if not isinstance(index, dict) or not index:
        return None
    slots: dict[int, str] = {}
    for word, positions in index.items():
        for pos in as_list(positions):
            if isinstance(pos, int):
                slots[pos] = str(word)
    return " ".join(slots[i] for i in sorted(slots)) or None


def _classify(source: str, response: httpx.Response) -> ApiError | None:
    status = response.status_code
    if status < 400:
        return None
    text = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            text = " ".join(str(body.get(k) or "") for k in ("error", "message")).strip()
    except ValueError:
        pass
    text = scrub(text or body_snippet(response, 200))[:300]
    if status == 429:
        try:
            spent = float(response.headers.get("x-ratelimit-remaining-usd", "1")) <= 0
        except ValueError:
            spent = False
        if spent or "daily" in text.lower() or "budget" in text.lower():
            return ApiError(
                source,
                "today's free allowance is used up. A free OpenAlex key raises it "
                "(openalex.org/settings/api; store it with: litquery keys set openalex_api_key).",
                status=status,
                kind="quota",
            )
        return ApiError(source, "too many requests per second.", status=status, kind="rate")
    if status in (401, 403):
        return ApiError(source, f"the API key was refused: {text}", status=status, kind="auth")
    if status in (400, 404):
        return ApiError(source, f"OpenAlex could not read the request: {text}", status=status, kind="query")
    kind = "server" if status >= 500 else "error"
    return ApiError(source, f"HTTP {status}: {text}", status=status, kind=kind)


class OpenAlex(Source):
    name = "openalex"
    label = "OpenAlex"
    role = "extra"
    about = "Open index of scholarly works. Extra search over title and abstract, and abstracts by DOI."
    key_name = "openalex_api_key"
    key_required = False
    min_interval = 0.15
    check_query = 'title.search:"systematic literature review",publication_year:2020'

    # ---------------------------------------------------------- translation

    def translate(self, node: Node, *, fields="tak", year_from=None, year_to=None) -> Translation:
        check_fields(fields)
        year_from, year_to = check_years(year_from, year_to)
        for leaf in leaves(node):
            if any(word[0] in "*?" for word in leaf.text.split()):
                raise TranslationError(
                    f'OpenAlex does not allow a wildcard at the start of a word ("{leaf.text}"). '
                    "Pass a native OpenAlex filter, or leave OpenAlex out of this search."
                )
        base = _SEARCH_FIELD[fields]
        # The parts joined by AND at the top level can go to different indexes.
        wanted, unwanted = _split(node)
        stemmed = [p for p in wanted if not _has_wildcard(p)]
        exact = [p for p in wanted if _has_wildcard(p)]
        not_stemmed = [p for p in unwanted if not _has_wildcard(p)]
        not_exact = [p for p in unwanted if _has_wildcard(p)]
        if not_exact and not exact:
            # An exclusion with a wildcard needs the exact index, and something there to exclude from.
            exact, stemmed = stemmed + exact, []
            not_exact, not_stemmed = not_stemmed + not_exact, []
        elif not_stemmed and not stemmed:
            not_exact, not_stemmed = not_stemmed + not_exact, []
        renderer = _Renderer()
        filters: list[str] = []
        warnings = wildcard_notes(node, self.label)
        if stemmed:
            filters.append(f"{base}:({renderer.render(_join(stemmed, not_stemmed))})")
            warnings.append(
                "OpenAlex matches word stems (simulation also finds simulations), also inside "
                "quoted phrases."
            )
        if exact:
            filters.append(f"{base}.exact:({renderer.render(_join(exact, not_exact))})")
            warnings.append(
                "The parts with wildcards were searched in OpenAlex's exact-word index: there, "
                "words without a wildcard match only as written (model does not find models)."
            )
        if fields == "tak":
            warnings.append("The keywords OpenAlex searches come from its own classifier, not from the authors.")
        years = _year_filter(year_from, year_to)
        if years:
            filters.append(years)
        return Translation(native=",".join(filters), warnings=warnings)

    def native(self, text: str, *, year_from=None, year_to=None) -> Translation:
        year_from, year_to = check_years(year_from, year_to)
        years = _year_filter(year_from, year_to)
        native = f"{text.strip()},{years}" if years else text.strip()
        return Translation(native=native)

    # -------------------------------------------------------------- request

    def _get(self, params: dict[str, Any]) -> dict[str, Any]:
        key = self.key()
        if key:
            params = {**params, "api_key": key}
        response = self.http.get(
            self.name,
            URL,
            params=params,
            min_interval=self.min_interval,
            classify=_classify,
            secrets=[key],
        )
        left = response.headers.get("x-ratelimit-remaining-usd")
        if left is not None:
            self.http.quota.note(self.name, remaining_usd_today=left)
        data = json_of(self.name, response)
        if not isinstance(data, dict):
            raise ApiError(self.name, "the reply had an unexpected shape.", kind="server")
        return data

    def fetch(self, tr: Translation, state=None, size=None, relevance=False) -> Page:
        params: dict[str, Any] = {
            "filter": tr.native,
            "per-page": min(size or PER_PAGE, PER_PAGE),
            "select": SELECT,
            "cursor": (state or {}).get("cursor", "*"),
            **tr.params,
        }
        data = self._get(params)
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        works = [w for w in as_list(data.get("results")) if isinstance(w, dict)]
        records = [self.record(w) for w in works if w.get("id")]
        cursor = meta.get("next_cursor")
        next_state = {"cursor": cursor} if cursor and works else None
        return Page(records=records, total=to_int(meta.get("count")), next_state=next_state, raw=data)

    def count(self, tr: Translation) -> int | None:
        data = self._get({"filter": tr.native, "per-page": 1, "select": "id", **tr.params})
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        return to_int(meta.get("count"))

    # --------------------------------------------------------------- lookup

    def abstracts_by_doi(self, dois: list[str]) -> dict[str, str]:
        """One call for up to 50 DOIs. Returns {doi: abstract} for those that have one."""
        usable = [d for d in dois[:DOI_CHUNK] if not _FILTER_BREAKERS.search(d)]
        if not usable:
            return {}
        data = self._get(
            {
                "filter": "doi:" + "|".join(usable),
                "per-page": DOI_CHUNK,
                "select": "doi,abstract_inverted_index",
            }
        )
        found: dict[str, str] = {}
        for work in as_list(data.get("results")):
            if not isinstance(work, dict):
                continue
            doi = normalize_doi(work.get("doi"))
            abstract = abstract_from_index(work.get("abstract_inverted_index"))
            if doi and abstract:
                found[doi] = abstract
        return found

    # --------------------------------------------------------------- record

    def record(self, work: dict[str, Any]) -> Record:
        location = work.get("primary_location") if isinstance(work.get("primary_location"), dict) else {}
        venue = location.get("source") if isinstance(location.get("source"), dict) else {}
        biblio = work.get("biblio") if isinstance(work.get("biblio"), dict) else {}
        authors = []
        for item in as_list(work.get("authorships")):
            if not isinstance(item, dict):
                continue
            author = item.get("author") if isinstance(item.get("author"), dict) else {}
            name = author.get("display_name") or item.get("raw_author_name")
            if name:
                authors.append(str(name).strip())
        first, last = biblio.get("first_page"), biblio.get("last_page")
        pages = None
        if first and last and first != last:
            pages = f"{first}-{last}"
        elif first:
            pages = str(first)
        work_id = str(work.get("id") or "")
        return Record(
            source=self.name,
            source_id=work_id.rsplit("/", 1)[-1],
            title=str(work.get("display_name") or ""),
            authors=authors,
            year=to_int(work.get("publication_year")),
            venue=venue.get("display_name"),
            doi=work.get("doi"),
            abstract=abstract_from_index(work.get("abstract_inverted_index")),
            keywords=[
                str(k.get("display_name"))
                for k in as_list(work.get("keywords"))
                if isinstance(k, dict) and k.get("display_name")
            ],
            doc_type=work.get("type"),
            url=location.get("landing_page_url") or work_id or None,
            volume=biblio.get("volume"),
            issue=biblio.get("issue"),
            pages=pages,
            publisher=venue.get("host_organization_name"),
            issn=venue.get("issn_l"),
            cited_by=to_int(work.get("cited_by_count")),
        )
