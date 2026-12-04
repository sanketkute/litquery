"""Scopus Search API (Elsevier).

Abstracts and keywords come only with the COMPLETE view, which Elsevier gives
to subscribers: requests from the university network or VPN, or requests that
carry an institutional token. Without it the adapter falls back to the
STANDARD view and says so.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Any

import httpx

from ..http import ApiError, body_snippet, json_of
from ..models import Page, Record, Translation
from ..query import Node, Phrase, Renderer, Term, leaves
from ..textnorm import as_list, to_int, year_of
from .base import Source, check_fields, check_years, wildcard_notes

URL = "https://api.elsevier.com/content/search/scopus"
_CREATOR = re.compile(r"^(?P<last>.+?)\s+(?P<init>(?:[A-Z]\.?-?){1,5})$")

# (view, cursor paging). Tried in order until Elsevier accepts one.
_MODES = [("COMPLETE", True), ("STANDARD", True), ("STANDARD", False)]
_MODE_NOTES = {
    1: (
        "Scopus refused the COMPLETE view, so these records have no abstracts or keywords. "
        "This usually means the request did not come from the university network or VPN."
    ),
    2: (
        "Scopus refused the COMPLETE view and cursor paging: no abstracts or keywords, and at "
        "most 5,000 records per search. This usually means the request did not come from the "
        "university network or VPN."
    ),
}


class _Renderer(Renderer):
    not_op = " AND NOT "


class _TitleAbsRenderer(_Renderer):
    """The API has no combined title-and-abstract field, so every term is asked for in both.

    Wrapping the whole expression as TITLE(...) OR ABS(...) would be wrong: a paper with one
    AND-ed term in the title and the other in the abstract would be missed.
    """

    def term(self, node: Term) -> str:
        return f"(TITLE({node.text}) OR ABS({node.text}))"

    def phrase(self, node: Phrase) -> str:
        return f'(TITLE("{node.text}") OR ABS("{node.text}"))'


_WILDCARD_AFTER_PUNCT = re.compile(r"[-.][*?]")


def _year_clause(year_from: int | None, year_to: int | None) -> str:
    parts = []
    if year_from is not None:
        parts.append(f"PUBYEAR > {year_from - 1}")
    if year_to is not None:
        parts.append(f"PUBYEAR < {year_to + 1}")
    return " AND ".join(parts)


def _text_of(value: Any) -> str | None:
    """Scopus sometimes wraps values as {"$": "..."} or a list of those."""
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("$")
    if isinstance(value, list):
        parts = [_text_of(item) for item in value]
        return ", ".join(p for p in parts if p) or None
    text = str(value).strip()
    return text or None


_ISSN = re.compile(r"^(\d{4})-?(\d{3}[\dXx])$")


def _issn(value: Any) -> str | None:
    """Scopus writes ISSNs without the hyphen (23673370); give them the usual form (2367-3370)."""
    text = _text_of(value)
    match = _ISSN.match(text) if text else None
    return f"{match[1]}-{match[2].upper()}" if match else text


def _isbn(value: Any) -> str | None:
    """Scopus writes ISBNs as text in brackets: "[9783032283788]" or "[9781394311736, 9781394311767]"."""
    text = _text_of(value)
    if not text:
        return None
    parts = (part.strip(" []") for part in text.split(","))
    return ", ".join(part for part in parts if part) or None


def _classify(source: str, response: httpx.Response) -> ApiError | None:
    status = response.status_code
    if status < 400:
        return None
    code = ""
    text = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            st = (body.get("service-error") or {}).get("status") or {}
            code = str(st.get("statusCode") or "")
            text = str(st.get("statusText") or body.get("message") or "")
    except ValueError:
        pass
    text = text or body_snippet(response, 200)
    els_status = response.headers.get("X-ELS-Status", "")
    if status == 429:
        if "QUOTA_EXCEEDED" in els_status.upper():
            reset = to_int(response.headers.get("X-RateLimit-Reset"))
            when = ""
            if reset:
                stamp = dt.datetime.fromtimestamp(reset, dt.timezone.utc)
                when = f" It resets on {stamp:%Y-%m-%d %H:%M} UTC."
            return ApiError(source, f"the weekly allowance for this key is used up.{when}", status=status, kind="quota")
        return ApiError(source, "too many requests per second.", status=status, kind="rate")
    if code == "AUTHORIZATION_ERROR" or status == 403:
        return ApiError(source, f"not entitled: {text}", status=status, kind="entitlement")
    if status == 401:
        return ApiError(source, f"the API key was refused: {text}", status=status, kind="auth")
    if status in (400, 413, 414):
        return ApiError(source, f"Scopus could not read the query: {text}", status=status, kind="query")
    kind = "server" if status >= 500 else "error"
    return ApiError(source, f"HTTP {status}: {text}", status=status, kind=kind)


class Scopus(Source):
    name = "scopus"
    label = "Scopus"
    role = "main"
    about = "Elsevier's abstract database. Abstracts need the university network, VPN or an institutional token."
    key_name = "scopus_api_key"
    key_required = True
    min_interval = 0.15
    check_query = 'TITLE("systematic literature review")'

    # ---------------------------------------------------------- translation

    def translate(self, node: Node, *, fields="tak", year_from=None, year_to=None) -> Translation:
        check_fields(fields)
        year_from, year_to = check_years(year_from, year_to)
        if fields == "tak":
            native = f"TITLE-ABS-KEY({_Renderer().render(node)})"
        elif fields == "title":
            native = f"TITLE({_Renderer().render(node)})"
        else:
            native = _TitleAbsRenderer().render(node, top=False)
        years = _year_clause(year_from, year_to)
        if years:
            native = f"{native} AND {years}"
        warnings = wildcard_notes(node, self.label, left=True)
        for leaf in leaves(node):
            if _WILDCARD_AFTER_PUNCT.search(leaf.text):
                warnings.append(
                    f'Scopus drops a wildcard that follows a hyphen or a dot ("{leaf.text}").'
                )
        return Translation(native=native, warnings=warnings)

    def native(self, text: str, *, year_from=None, year_to=None) -> Translation:
        year_from, year_to = check_years(year_from, year_to)
        years = _year_clause(year_from, year_to)
        native = f"({text.strip()}) AND {years}" if years else text.strip()
        return Translation(native=native)

    # -------------------------------------------------------------- request

    def _headers(self) -> tuple[dict[str, str], list[str | None]]:
        key = self.require_key()
        token = self.keys.get("scopus_insttoken")
        headers = {"X-ELS-APIKey": key, "Accept": "application/json"}
        if token:
            headers["X-ELS-Insttoken"] = token
        return headers, [key, token]

    def _get(self, params: dict[str, Any]) -> httpx.Response:
        headers, secrets = self._headers()
        response = self.http.get(
            self.name,
            URL,
            params=params,
            headers=headers,
            min_interval=self.min_interval,
            classify=_classify,
            secrets=secrets,
        )
        remaining = to_int(response.headers.get("X-RateLimit-Remaining"))
        reset = to_int(response.headers.get("X-RateLimit-Reset"))
        if remaining is not None:
            self.http.quota.note(self.name, remaining_this_week=remaining, resets_at=reset)
        return response

    def count(self, tr: Translation) -> int | None:
        response = self._get({"query": tr.native, "view": "STANDARD", "count": 1, **tr.params})
        results = json_of(self.name, response).get("search-results") or {}
        return to_int(results.get("opensearch:totalResults"))

    def fetch(self, tr: Translation, state=None, size=None, relevance=False) -> Page:
        state = dict(state or {})
        fresh = "cursor" not in state and "start" not in state
        # Every new search tries the full view first: the network may have changed since the last one.
        mode = int(state.get("mode", 0))
        while True:
            view, use_cursor = _MODES[mode]
            per_page = 25 if view == "COMPLETE" else 200
            params: dict[str, Any] = {
                "query": tr.native,
                "view": view,
                "count": min(size or per_page, per_page),
                **tr.params,
            }
            if use_cursor:
                params["cursor"] = state.get("cursor", "*")
            else:
                params["start"] = int(state.get("start", 0))
            try:
                response = self._get(params)
                break
            except ApiError as err:
                if err.kind == "entitlement" and fresh and mode + 1 < len(_MODES):
                    mode += 1
                    continue
                if err.kind == "entitlement" and not fresh and mode == 0:
                    # Switching views in the middle of a download would mix records with and
                    # without abstracts, so the download waits instead.
                    raise ApiError(
                        self.name,
                        "Scopus refused to continue this download. It was started with abstracts "
                        "(COMPLETE view), which needs the university network or VPN. Reconnect, "
                        "then continue the run.",
                        status=err.status,
                        kind="entitlement",
                    ) from None
                raise
        warnings = [_MODE_NOTES[mode]] if mode in _MODE_NOTES and fresh else []

        data = json_of(self.name, response)
        results = data.get("search-results") or {}
        total = to_int(results.get("opensearch:totalResults"))
        entries = [e for e in as_list(results.get("entry")) if isinstance(e, dict) and "error" not in e]
        records = [self._record(entry) for entry in entries]
        fetched = int(state.get("fetched", 0)) + len(entries)

        next_state = None
        if entries and (total is None or fetched < total):
            if use_cursor:
                nxt = (results.get("cursor") or {}).get("@next")
                if nxt and nxt != params["cursor"]:
                    next_state = {"mode": mode, "cursor": nxt, "fetched": fetched}
            else:
                start = params["start"] + len(entries)
                if start < 5000:
                    next_state = {"mode": mode, "start": start, "fetched": fetched}
                else:
                    warnings.append(
                        "Scopus stops at 5,000 records without cursor paging; the rest could not be fetched."
                    )
        return Page(records=records, total=total, next_state=next_state, raw=data, warnings=warnings)

    # --------------------------------------------------------------- record

    @staticmethod
    def _authors(entry: dict[str, Any]) -> list[str]:
        names = []
        for author in as_list(entry.get("author")):
            if not isinstance(author, dict):
                continue
            surname = _text_of(author.get("surname"))
            given = _text_of(author.get("given-name")) or _text_of(author.get("initials"))
            if surname and given:
                names.append(f"{surname}, {given}")
            elif surname or author.get("authname"):
                names.append(surname or str(author.get("authname")))
        if names:
            return names
        creator = _text_of(entry.get("dc:creator"))
        if not creator:
            return []
        match = _CREATOR.match(creator)
        return [f"{match.group('last')}, {match.group('init')}" if match else creator]

    def _record(self, entry: dict[str, Any]) -> Record:
        eid = _text_of(entry.get("eid"))
        scopus_id = (_text_of(entry.get("dc:identifier")) or "").replace("SCOPUS_ID:", "")
        url = None
        for link in as_list(entry.get("link")):
            if isinstance(link, dict) and link.get("@ref") == "scopus":
                url = link.get("@href")
        keywords = _text_of(entry.get("authkeywords")) or ""
        return Record(
            source=self.name,
            source_id=eid or scopus_id,
            title=_text_of(entry.get("dc:title")) or "",
            authors=self._authors(entry),
            year=year_of(entry.get("prism:coverDate")),
            venue=_text_of(entry.get("prism:publicationName")),
            doi=_text_of(entry.get("prism:doi")),
            abstract=_text_of(entry.get("dc:description")),
            keywords=[k.strip() for k in keywords.split("|") if k.strip()],
            doc_type=_text_of(entry.get("subtypeDescription")),
            url=url,
            volume=_text_of(entry.get("prism:volume")),
            issue=_text_of(entry.get("prism:issueIdentifier")),
            pages=_text_of(entry.get("prism:pageRange")),
            issn=_issn(entry.get("prism:issn")) or _issn(entry.get("prism:eIssn")),
            isbn=_isbn(entry.get("prism:isbn")),
            cited_by=to_int(entry.get("citedby-count")),
            extra={
                k: v
                for k, v in {
                    "scopus_id": scopus_id or None,
                    "aggregation_type": _text_of(entry.get("prism:aggregationType")),
                    "open_access": _text_of(entry.get("openaccess")),
                    "article_number": _text_of(entry.get("article-number")),
                }.items()
                if v
            },
        )

    # ---------------------------------------------------------------- check

    def check(self) -> dict[str, Any]:
        if not self.key():
            return {"ok": False, "detail": "no API key stored"}
        try:
            total = self.count(Translation(native=self.check_query))
        except ApiError as err:
            return {"ok": False, "detail": err.message, "kind": err.kind}
        try:
            self._get({"query": self.check_query, "view": "COMPLETE", "count": 1})
        except ApiError as err:
            if err.kind == "entitlement":
                return {
                    "ok": True,
                    "abstracts": False,
                    "detail": (
                        f"the key works ({total} hits for a test query), but Scopus refuses the "
                        "COMPLETE view from this network, so records would come without abstracts. "
                        "Connect to the university network or VPN, or store an institutional token."
                    ),
                }
            return {"ok": True, "abstracts": None, "detail": f"the key works; the abstract check failed: {err.message}"}
        return {
            "ok": True,
            "abstracts": True,
            "detail": f"the key works and abstracts are available ({total} hits for a test query)",
        }
