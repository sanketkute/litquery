"""IEEE Xplore Metadata Search API.

IEEE's documentation is thin and partly contradictory, so two things here are
choices to confirm against the live API with a real key:

* The default scope uses the ``meta_data`` parameter (metadata fields and
  abstract), the closest documented match to the website's "All Metadata".
* Title-only and title-plus-abstract searches use field names inside
  ``querytext`` and are marked approximate until confirmed.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..http import ApiError, body_snippet, json_of
from ..models import Page, Record, Translation
from ..query import And, AndNot, Node, Or, Phrase, Renderer, Term
from ..textnorm import as_list, to_int, year_of
from .base import Source, check_fields, check_years, wildcard_notes

URL = "https://ieeexploreapi.ieee.org/api/v1/search/articles"
MAX_PAGE = 200


class _Renderer(Renderer):
    not_op = " NOT "


class _FieldRenderer(Renderer):
    """Prefixes every term with one or more IEEE field names."""

    not_op = " NOT "

    def __init__(self, field_names: list[str]):
        self.field_names = field_names

    def _qualify(self, text: str) -> str:
        parts = [f'"{name}":{text}' for name in self.field_names]
        return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"

    def term(self, node: Term) -> str:
        return self._qualify(node.text)

    def phrase(self, node: Phrase) -> str:
        return self._qualify(f'"{node.text}"')


def _classify(source: str, response: httpx.Response) -> ApiError | None:
    status = response.status_code
    if status < 400:
        return None
    code = response.headers.get("X-Mashery-Error-Code", "").upper()
    detail = response.headers.get("X-Error-Detail-Header") or body_snippet(response, 160)
    if "OVER_QPS" in code:
        return ApiError(source, "too many requests per second.", status=status, kind="rate")
    if "OVER_RATE" in code:
        return ApiError(source, "today's allowance for this key is used up.", status=status, kind="quota")
    if "INACTIVE" in code or "NOT_AUTHORIZED" in code or status in (401, 403):
        return ApiError(
            source,
            f"the API key was refused ({detail}). A new IEEE key only works after IEEE has activated it.",
            status=status,
            kind="auth",
        )
    if status in (400, 404, 414):
        return ApiError(source, f"IEEE could not read the query: {detail}", status=status, kind="query")
    kind = "server" if status >= 500 else "error"
    return ApiError(source, f"HTTP {status}: {detail}", status=status, kind=kind)


def _terms(block: Any) -> list[str]:
    if isinstance(block, dict):
        return [str(t) for t in as_list(block.get("terms")) if t]
    return []


class Ieee(Source):
    name = "ieee"
    label = "IEEE Xplore"
    role = "main"
    about = "IEEE journals, conferences and standards. About 200 calls a day on a standard key."
    key_name = "ieee_api_key"
    key_required = True
    min_interval = 0.25
    daily_limit = 200
    check_query = '("systematic literature review")'

    # ---------------------------------------------------------- translation

    def translate(self, node: Node, *, fields="tak", year_from=None, year_to=None) -> Translation:
        check_fields(fields)
        year_from, year_to = check_years(year_from, year_to)
        warnings = wildcard_notes(node, self.label, question=False, in_phrase=False, max_words=2)
        approximate = False
        if fields == "tak":
            native = f"({_Renderer().render(node)})"
            search_param = "meta_data"
            warnings.append(
                "IEEE Xplore is searched in its metadata scope (title, abstract, index terms and "
                "other metadata fields), the counterpart of the website's All Metadata search."
            )
        else:
            names = ["Document Title"] if fields == "title" else ["Document Title", "Abstract"]
            native = f"({_FieldRenderer(names).render(node)})"
            search_param = "querytext"
            approximate = True
            warnings.append(
                "Field-restricted searching through the IEEE API is not confirmed to behave like "
                "the website. Check the count against the website before relying on it."
            )
        params: dict[str, Any] = {"search_param": search_param}
        if year_from is not None:
            params["start_year"] = year_from
        if year_to is not None:
            params["end_year"] = year_to
        return Translation(native=native, params=params, warnings=warnings, approximate=approximate)

    def native(self, text: str, *, year_from=None, year_to=None) -> Translation:
        year_from, year_to = check_years(year_from, year_to)
        text = text.strip()
        if not text.startswith("("):
            text = f"({text})"
        params: dict[str, Any] = {"search_param": "querytext"}
        if year_from is not None:
            params["start_year"] = year_from
        if year_to is not None:
            params["end_year"] = year_to
        return Translation(native=text, params=params)

    # -------------------------------------------------------------- request

    def fetch(self, tr: Translation, state=None, size=None, relevance=False) -> Page:
        key = self.require_key()
        start = int((state or {}).get("start", 1))
        request = dict(tr.params)
        search_param = request.pop("search_param", "querytext")
        params: dict[str, Any] = {
            "apikey": key,
            "format": "json",
            search_param: tr.native,
            "max_records": min(size or MAX_PAGE, MAX_PAGE),
            "start_record": start,
            **request,
        }
        if not relevance:
            params["sort_field"] = "article_number"
            params["sort_order"] = "asc"
        response = self.http.get(
            self.name,
            URL,
            params=params,
            min_interval=self.min_interval,
            daily_limit=self.daily_limit,
            classify=_classify,
            secrets=[key],
        )
        data = json_of(self.name, response)
        if not isinstance(data, dict):
            raise ApiError(self.name, "the reply had an unexpected shape.", kind="server")
        if "total_records" not in data and "articles" not in data:
            message = data.get("error") or data.get("message") or body_snippet(response, 160)
            raise ApiError(self.name, f"IEEE could not run the query: {message}", kind="query")
        total = to_int(data.get("total_records"))
        articles = [a for a in as_list(data.get("articles")) if isinstance(a, dict)]
        records = [self._record(article) for article in articles]
        next_start = start + len(articles)
        next_state = None
        if articles and total is not None and next_start <= total:
            next_state = {"start": next_start}
        return Page(records=records, total=total, next_state=next_state, raw=data)

    def count(self, tr: Translation) -> int | None:
        # A page of one record has been reported to return odd totals, so ask for a normal page.
        return self.fetch(tr, None, size=25, relevance=True).total

    # --------------------------------------------------------------- record

    def _record(self, article: dict[str, Any]) -> Record:
        authors = []
        block = article.get("authors")
        if isinstance(block, dict):
            listed = [a for a in as_list(block.get("authors")) if isinstance(a, dict)]
            listed.sort(key=lambda a: to_int(a.get("author_order")) or 0)
            authors = [str(a.get("full_name")).strip() for a in listed if a.get("full_name")]
        index = article.get("index_terms") if isinstance(article.get("index_terms"), dict) else {}
        keywords: list[str] = []
        for group in ("author_terms", "ieee_terms"):
            for term in _terms(index.get(group)):
                if term not in keywords:
                    keywords.append(term)
        start_page = article.get("start_page")
        end_page = article.get("end_page")
        pages = None
        if start_page and end_page:
            pages = f"{start_page}-{end_page}"
        elif start_page:
            pages = str(start_page)
        number = str(article.get("article_number") or "").strip()
        return Record(
            source=self.name,
            source_id=number,
            title=str(article.get("title") or ""),
            authors=authors,
            year=year_of(article.get("publication_year")) or year_of(article.get("publication_date")),
            venue=article.get("publication_title"),
            doi=article.get("doi"),
            abstract=article.get("abstract"),
            keywords=keywords,
            doc_type=article.get("content_type"),
            url=article.get("html_url") or article.get("abstract_url"),
            volume=article.get("volume"),
            issue=article.get("issue"),
            pages=pages,
            publisher=article.get("publisher"),
            issn=article.get("issn"),
            isbn=article.get("isbn"),
            cited_by=to_int(article.get("citing_paper_count")),
            extra={
                k: v
                for k, v in {
                    "access_type": article.get("access_type"),
                    "conference_dates": article.get("conference_dates"),
                    "conference_location": article.get("conference_location"),
                }.items()
                if v
            },
        )

    # ---------------------------------------------------------------- check

    def check(self) -> dict[str, Any]:
        if not self.key():
            return {"ok": False, "detail": "no API key stored"}
        try:
            total = self.count(Translation(native=self.check_query, params={"search_param": "querytext"}))
        except ApiError as err:
            return {"ok": False, "detail": err.message, "kind": err.kind}
        return {"ok": True, "detail": f"answered a test query ({total} hits)"}
