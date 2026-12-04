"""Semantic Scholar Academic Graph API.

Used three ways: as an extra search source (bulk search over title and
abstract), to fetch abstracts by DOI, and to follow citations in both
directions. It works without a key, but anonymous callers share one small
allowance, so requests are often refused until a key is stored.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from ..http import ApiError, body_snippet, json_of
from ..models import Page, Record, Translation
from ..query import Node, Phrase, Renderer, Term
from ..textnorm import as_list, normalize_doi, to_int
from .base import Source, check_fields, check_years, wildcard_notes

BASE = "https://api.semanticscholar.org/graph/v1"
FIELDS = "paperId,externalIds,title,abstract,year,venue,publicationTypes,journal,authors,citationCount,url"
BATCH = 500
_PLAIN = re.compile(r"^\w[\w\-]*\*?$", re.UNICODE)


class _Renderer(Renderer):
    """Bulk-search syntax: + is AND, | is OR, a leading - excludes."""

    and_op = " + "
    or_op = " | "
    not_op = " -"

    def term(self, node: Term) -> str:
        if _PLAIN.match(node.text):
            return node.text
        if node.wildcard:
            return node.text
        return f'"{node.text}"'  # punctuation such as + or & would be read as an operator

    def phrase(self, node: Phrase) -> str:
        return f'"{node.text}"'


def year_param(year_from: int | None, year_to: int | None) -> str | None:
    if year_from is None and year_to is None:
        return None
    return f"{year_from if year_from is not None else ''}-{year_to if year_to is not None else ''}"


class SemanticScholar(Source):
    name = "semanticscholar"
    label = "Semantic Scholar"
    role = "extra"
    about = "Open index. Extra search over title and abstract, abstracts by DOI, and citation chasing."
    key_name = "semanticscholar_api_key"
    key_required = False
    min_interval = 1.05
    check_query = '"systematic literature review" + "digital twin"'

    # ---------------------------------------------------------- translation

    def translate(self, node: Node, *, fields="tak", year_from=None, year_to=None) -> Translation:
        check_fields(fields)
        year_from, year_to = check_years(year_from, year_to)
        warnings = wildcard_notes(
            node, self.label, min_prefix=1, question=False, in_phrase=False
        )
        approximate = False
        if fields == "tak":
            warnings.append(
                "Semantic Scholar searches title and abstract only; keywords are not covered."
            )
        elif fields == "title":
            approximate = True
            warnings.append(
                "Semantic Scholar cannot limit a search to the title; title and abstract were "
                "searched instead, so expect more hits than a title-only search."
            )
        params: dict[str, Any] = {}
        years = year_param(year_from, year_to)
        if years:
            params["year"] = years
        return Translation(
            native=_Renderer().render(node), params=params, warnings=warnings, approximate=approximate
        )

    def native(self, text: str, *, year_from=None, year_to=None) -> Translation:
        year_from, year_to = check_years(year_from, year_to)
        params: dict[str, Any] = {}
        years = year_param(year_from, year_to)
        if years:
            params["year"] = years
        return Translation(native=text.strip(), params=params)

    # -------------------------------------------------------------- request

    def _classify(self, source: str, response: httpx.Response) -> ApiError | None:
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
            hint = "" if self.key() else (
                " Without an API key all anonymous users share one small allowance; "
                "store a key with: litquery keys set semanticscholar_api_key"
            )
            return ApiError(source, f"too many requests.{hint}", status=status, kind="rate")
        if status in (401, 403):
            return ApiError(source, f"the API key was refused: {text}", status=status, kind="auth")
        if status == 404:
            return ApiError(source, f"not found: {text}", status=status, kind="notfound")
        if status == 400:
            return ApiError(source, f"Semantic Scholar could not read the request: {text}", status=status, kind="query")
        kind = "server" if status >= 500 else "error"
        return ApiError(source, f"HTTP {status}: {text}", status=status, kind=kind)

    def _call(self, method: str, url: str, *, params: dict[str, Any], json_body: Any = None) -> Any:
        key = self.key()
        response = self.http.request(
            self.name,
            method,
            url,
            params=params,
            json_body=json_body,
            headers={"x-api-key": key} if key else None,
            min_interval=self.min_interval,
            classify=self._classify,
            secrets=[key],
        )
        return json_of(self.name, response)

    # --------------------------------------------------------------- search

    def fetch(self, tr: Translation, state=None, size=None, relevance=False) -> Page:
        params: dict[str, Any] = {"query": tr.native, "fields": FIELDS, **tr.params}
        if relevance:
            params["sort"] = "citationCount:desc"
        token = (state or {}).get("token")
        if token:
            params["token"] = token
        data = self._call("GET", f"{BASE}/paper/search/bulk", params=params)
        if not isinstance(data, dict):
            raise ApiError(self.name, "the reply had an unexpected shape.", kind="server")
        papers = [p for p in as_list(data.get("data")) if isinstance(p, dict)]
        records = [self.record(p) for p in papers if p.get("paperId")]
        next_token = data.get("token")
        next_state = {"token": next_token} if next_token and papers else None
        warnings = []
        if not token and next_state:
            warnings.append("Semantic Scholar reports an estimated total; the number retrieved can differ.")
        return Page(
            records=records,
            total=to_int(data.get("total")),
            next_state=next_state,
            raw=data,
            warnings=warnings,
        )

    def count(self, tr: Translation) -> int | None:
        params = {"query": tr.native, "fields": "paperId", **tr.params}
        data = self._call("GET", f"{BASE}/paper/search/bulk", params=params)
        return to_int(data.get("total")) if isinstance(data, dict) else None

    # --------------------------------------------------------------- lookup

    def abstracts_by_doi(self, dois: list[str]) -> dict[str, str]:
        """One call for up to 500 DOIs. Returns {doi: abstract} for those that have one."""
        dois = dois[:BATCH]
        if not dois:
            return {}
        data = self._call(
            "POST",
            f"{BASE}/paper/batch",
            params={"fields": "externalIds,abstract"},
            json_body={"ids": [f"DOI:{doi}" for doi in dois]},
        )
        items = as_list(data)
        aligned = len(items) == len(dois)
        asked = set(dois)
        found: dict[str, str] = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict) or not item.get("abstract"):
                continue
            ids = item.get("externalIds") if isinstance(item.get("externalIds"), dict) else {}
            doi = normalize_doi(ids.get("DOI"))
            if doi not in asked:
                doi = dois[index] if aligned else None
            if doi:
                found[doi] = str(item["abstract"])
        return found

    def paper(self, paper_id: str) -> Record:
        """One paper by Semantic Scholar id or by 'DOI:<doi>'."""
        data = self._call("GET", f"{BASE}/paper/{quote(paper_id, safe=':/')}", params={"fields": FIELDS})
        if not isinstance(data, dict) or not data.get("paperId"):
            raise ApiError(self.name, "not found.", kind="notfound")
        return self.record(data)

    def neighbours(
        self, paper_id: str, direction: str, offset: int = 0, limit: int = 1000
    ) -> tuple[list[Record], int | None, int]:
        """Papers a paper cites ('references') or is cited by ('citations').

        Returns (records, offset of the next page or None, entries without an id).
        """
        if direction not in ("references", "citations"):
            raise ValueError("direction must be 'references' or 'citations'")
        data = self._call(
            "GET",
            f"{BASE}/paper/{quote(paper_id, safe=':/')}/{direction}",
            params={"fields": FIELDS, "offset": offset, "limit": limit},
        )
        if not isinstance(data, dict):
            raise ApiError(self.name, "the reply had an unexpected shape.", kind="server")
        inner = "citedPaper" if direction == "references" else "citingPaper"
        records: list[Record] = []
        unresolved = 0
        for edge in as_list(data.get("data")):
            paper = edge.get(inner) if isinstance(edge, dict) else None
            if isinstance(paper, dict) and paper.get("paperId"):
                records.append(self.record(paper))
            else:
                unresolved += 1
        return records, to_int(data.get("next")), unresolved

    # --------------------------------------------------------------- record

    def record(self, paper: dict[str, Any]) -> Record:
        ids = paper.get("externalIds") if isinstance(paper.get("externalIds"), dict) else {}
        journal = paper.get("journal") if isinstance(paper.get("journal"), dict) else {}
        authors = [
            str(a.get("name")).strip()
            for a in as_list(paper.get("authors"))
            if isinstance(a, dict) and a.get("name")
        ]
        types = [str(t) for t in as_list(paper.get("publicationTypes")) if t]
        pages = " ".join(str(journal.get("pages") or "").split()) or None
        paper_id = str(paper.get("paperId"))
        return Record(
            source=self.name,
            source_id=paper_id,
            title=str(paper.get("title") or ""),
            authors=authors,
            year=to_int(paper.get("year")),
            venue=paper.get("venue") or journal.get("name"),
            doi=ids.get("DOI"),
            abstract=paper.get("abstract"),
            doc_type=", ".join(types) or None,
            url=paper.get("url") or f"https://www.semanticscholar.org/paper/{paper_id}",
            volume=str(journal.get("volume")).strip() if journal.get("volume") else None,
            pages=pages,
            cited_by=to_int(paper.get("citationCount")),
            extra={
                k: v
                for k, v in {
                    "arxiv": ids.get("ArXiv"),
                    "corpus_id": ids.get("CorpusId"),
                    "pubmed": ids.get("PubMed"),
                }.items()
                if v
            },
        )
