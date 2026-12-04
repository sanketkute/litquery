"""Web of Science Starter API (Clarivate).

The Starter tier returns bibliographic data without abstracts. Abstracts are
filled in afterwards from other sources by DOI (see enrich.py).
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from ..http import ApiError, body_snippet, json_of
from ..models import Page, Record, Translation
from ..query import Node, Renderer
from ..textnorm import as_list, to_int
from .base import Source, check_fields, check_years, this_year, wildcard_notes

URL = "https://api.clarivate.com/apis/wos-starter/v1/documents"
MAX_PAGE = 50
MAX_DEPTH = 100_000


class _Renderer(Renderer):
    not_op = " NOT "


def _year_clause(year_from: int | None, year_to: int | None) -> str:
    if year_from is None and year_to is None:
        return ""
    low = year_from if year_from is not None else 1900
    high = year_to if year_to is not None else this_year() + 1
    return f"PY=({low}-{high})"


def _classify(source: str, response: httpx.Response) -> ApiError | None:
    status = response.status_code
    if status < 400 or status == 404:  # 404 is how the API may report "no records"
        return None
    text = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                text = " ".join(str(err.get(k) or "") for k in ("title", "details")).strip()
            else:
                text = str(body.get("error_description") or err or body.get("message") or "")
    except ValueError:
        pass
    text = text or body_snippet(response, 200)
    if status == 401:
        return ApiError(source, f"the API key was refused: {text}", status=status, kind="auth")
    if status == 403:
        return ApiError(source, f"not allowed: {text}", status=status, kind="entitlement")
    if status == 429:
        remaining = to_int(response.headers.get("X-RateLimit-Remaining-Day"))
        if remaining == 0 or "day" in text.lower() or "quota" in text.lower():
            return ApiError(source, "today's allowance for this key is used up.", status=status, kind="quota")
        return ApiError(source, "too many requests per second.", status=status, kind="rate")
    if status == 400:
        return ApiError(source, f"Web of Science could not read the query: {text}", status=status, kind="query")
    kind = "server" if status >= 500 else "error"
    return ApiError(source, f"HTTP {status}: {text}", status=status, kind=kind)


def _daily_limit() -> int:
    return to_int(os.environ.get("LITQUERY_WOS_DAILY_LIMIT")) or 5000


class Wos(Source):
    name = "wos"
    label = "Web of Science"
    role = "main"
    about = "Web of Science Core Collection through the Starter API. No abstracts in this tier."
    key_name = "wos_api_key"
    key_required = True
    min_interval = 0.25
    check_query = 'TI=("systematic literature review")'

    @property
    def daily_limit(self) -> int:  # type: ignore[override]
        return _daily_limit()

    # ---------------------------------------------------------- translation

    def translate(self, node: Node, *, fields="tak", year_from=None, year_to=None) -> Translation:
        check_fields(fields)
        year_from, year_to = check_years(year_from, year_to)
        expr = _Renderer().render(node)
        warnings = wildcard_notes(node, self.label, left=True)
        if fields == "title":
            native = f"TI=({expr})"
        else:
            native = f"TS=({expr})"
            if fields == "tak":
                warnings.append(
                    "Web of Science topic search (TS) also covers Keywords Plus, which Clarivate "
                    "assigns, next to title, abstract and author keywords."
                )
            else:
                warnings.append(
                    "The Starter API has no title-plus-abstract field; topic search (TS) was used, "
                    "which also covers author keywords and Keywords Plus."
                )
        years = _year_clause(year_from, year_to)
        if years:
            native = f"{native} AND {years}"
        return Translation(native=native, warnings=warnings)

    def native(self, text: str, *, year_from=None, year_to=None) -> Translation:
        year_from, year_to = check_years(year_from, year_to)
        years = _year_clause(year_from, year_to)
        native = f"({text.strip()}) AND {years}" if years else text.strip()
        return Translation(native=native)

    # -------------------------------------------------------------- request

    def fetch(self, tr: Translation, state=None, size=None, relevance=False) -> Page:
        key = self.require_key()
        page = int((state or {}).get("page", 1))
        limit = min(size or MAX_PAGE, MAX_PAGE)
        params: dict[str, Any] = {
            "q": tr.native,
            "db": "WOS",
            "limit": limit,
            "page": page,
            "sortField": "RS+D" if relevance else "LD+A",
            **tr.params,
        }
        response = self.http.get(
            self.name,
            URL,
            params=params,
            headers={"X-ApiKey": key, "Accept": "application/json"},
            min_interval=self.min_interval,
            daily_limit=self.daily_limit,
            classify=_classify,
            secrets=[key],
        )
        remaining = to_int(response.headers.get("X-RateLimit-Remaining-Day"))
        if remaining is not None:
            self.http.quota.note(self.name, remaining_today=remaining)
        if response.status_code == 404:
            return Page(records=[], total=0, next_state=None, raw=None)
        data = json_of(self.name, response)
        meta = data.get("metadata") or {}
        total = to_int(meta.get("total"))
        hits = [h for h in as_list(data.get("hits")) if isinstance(h, dict)]
        records = [self._record(hit) for hit in hits]
        warnings = []
        next_state = None
        if hits and total is not None and page * limit < total:
            if (page + 1) * limit <= MAX_DEPTH:
                next_state = {"page": page + 1}
            else:
                warnings.append(
                    "The Starter API reaches only the first 100,000 records of a search; the rest "
                    "could not be fetched. Split the search by year."
                )
        return Page(records=records, total=total, next_state=next_state, raw=data, warnings=warnings)

    # --------------------------------------------------------------- record

    def _record(self, hit: dict[str, Any]) -> Record:
        source = hit.get("source") if isinstance(hit.get("source"), dict) else {}
        names = hit.get("names") if isinstance(hit.get("names"), dict) else {}
        ids = hit.get("identifiers") if isinstance(hit.get("identifiers"), dict) else {}
        links = hit.get("links") if isinstance(hit.get("links"), dict) else {}
        keywords = hit.get("keywords") if isinstance(hit.get("keywords"), dict) else {}
        pages = source.get("pages") if isinstance(source.get("pages"), dict) else {}
        authors = [
            str(a.get("displayName") or a.get("wosStandard")).strip()
            for a in as_list(names.get("authors"))
            if isinstance(a, dict) and (a.get("displayName") or a.get("wosStandard"))
        ]
        cited = None
        for item in as_list(hit.get("citations")):
            if isinstance(item, dict) and item.get("db") == "WOS":
                cited = to_int(item.get("count"))
        types = [str(t) for t in as_list(hit.get("types")) if t]
        return Record(
            source=self.name,
            source_id=str(hit.get("uid") or ""),
            title=str(hit.get("title") or ""),
            authors=authors,
            year=to_int(source.get("publishYear")),
            venue=source.get("sourceTitle"),
            doi=ids.get("doi"),
            abstract=None,
            keywords=[str(k) for k in as_list(keywords.get("authorKeywords")) if k],
            doc_type=", ".join(types) or None,
            url=links.get("record"),
            volume=source.get("volume"),
            issue=source.get("issue"),
            pages=pages.get("range"),
            issn=ids.get("issn") or ids.get("eissn"),
            isbn=ids.get("isbn") or ids.get("eisbn"),
            cited_by=cited,
            extra={
                k: v
                for k, v in {
                    "article_number": source.get("articleNumber"),
                    "pmid": ids.get("pmid"),
                    "publish_month": source.get("publishMonth"),
                }.items()
                if v
            },
        )
