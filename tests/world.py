"""A pretend set of services with a small, known literature, for end-to-end tests.

85 works, numbered 0-84. Scopus holds 0-59, Web of Science 30-84, IEEE 55-64.
Scopus and IEEE deliver abstracts, Web of Science never does. For the works
only Web of Science has (65-84), Semantic Scholar knows the abstracts of
65-74, OpenAlex of 75-79, Crossref of 80-82, and nobody of 83 and 84.
"""

from __future__ import annotations

import json
from urllib.parse import unquote

import httpx

KEYS = {
    "scopus_api_key": "SCOPUS-SECRET-KEY-123",
    "wos_api_key": "WOS-SECRET-KEY-456",
    "ieee_api_key": "IEEE-SECRET-KEY-789",
}

_KINDS = ["Calibrating", "Verifying", "Scheduling", "Forecasting", "Optimising", "Visualising", "Benchmarking"]
_THINGS = [
    "warehouse conveyors", "hospital wards", "container terminals", "assembly cells", "railway yards",
    "airport gates", "semiconductor fabs", "call centres", "supply networks", "battery plants", "mining fleets",
]
_METHODS = [
    "queueing analysis", "agent populations", "petri nets", "bond graphs", "system dynamics",
    "cellular automata", "markov chains", "bayesian updating", "process mining", "surrogate regression",
    "reinforcement learning", "constraint solving", "monte carlo sampling",
]
_PLACES = [
    "Norway", "Brazil", "Japan", "Kenya", "Canada", "Portugal", "Vietnam", "Morocco", "Finland",
    "Chile", "Thailand", "Austria", "Ghana", "Iceland", "Peru", "Jordan", "Latvia",
]
_SURNAMES = [
    "Abernathy", "Bergstrom", "Castellanos", "Dimitrov", "Eriksen", "Fitzgerald", "Grunewald",
    "Hashimoto", "Iwanowski", "Jaramillo", "Kowalczyk", "Lindqvist", "Montgomery", "Nakagawa",
    "Okonkwo", "Papadakis", "Quintanilla", "Rasmussen", "Szymanski",
]


def title(i: int) -> str:
    return f"{_KINDS[i % 7]} {_THINGS[i % 11]} with {_METHODS[i % 13]}: evidence from {_PLACES[i % 17]}"


def doi(i: int) -> str:
    return f"10.1000/work.{i:03d}"


def year(i: int) -> int:
    return 2019 + i % 6


def surname(i: int) -> str:
    return _SURNAMES[i % 19]


def abstract(i: int, origin: str) -> str:
    return f"Abstract of work {i} as delivered by {origin}: we study {_THINGS[i % 11]} using {_METHODS[i % 13]}."


SCOPUS_WORKS = list(range(0, 60))
WOS_WORKS = list(range(30, 85))
IEEE_WORKS = list(range(55, 65))
S2_ABSTRACTS = set(range(65, 75))
OPENALEX_ABSTRACTS = set(range(75, 80))
CROSSREF_ABSTRACTS = set(range(80, 83))
UNIQUE_WORKS = 85


def _index_of(doi_text: str) -> int | None:
    text = doi_text.lower()
    if not text.startswith("10.1000/work."):
        return None
    try:
        return int(text.rsplit(".", 1)[1])
    except ValueError:
        return None


def scopus_entry(i: int, complete: bool) -> dict:
    entry = {
        "dc:identifier": f"SCOPUS_ID:{85000 + i}",
        "eid": f"2-s2.0-{85000 + i}",
        "dc:title": title(i),
        "dc:creator": f"{surname(i)} A.",
        "prism:publicationName": "Journal of Simulation Practice",
        "prism:coverDate": f"{year(i)}-05-01",
        "prism:doi": doi(i),
        "prism:volume": "12",
        "prism:issueIdentifier": "3",
        "prism:pageRange": "100-110",
        "prism:issn": "17477778",
        "citedby-count": str(i),
        "subtypeDescription": "Article",
        "prism:aggregationType": "Journal",
        "link": [
            {"@ref": "self", "@href": "https://api.elsevier.com/content/abstract/scopus_id/1"},
            {"@ref": "scopus", "@href": f"https://www.scopus.com/record/display.uri?eid=2-s2.0-{85000 + i}"},
        ],
    }
    if complete:
        entry["author"] = [
            {"authname": f"{surname(i)} A.", "surname": surname(i), "given-name": "Ada", "initials": "A."},
            {"authname": "Zeller B.", "surname": "Zeller", "given-name": "Bo", "initials": "B."},
        ]
        entry["dc:description"] = abstract(i, "Scopus")
        entry["authkeywords"] = "Simulation | Digital twin"
    return entry


def wos_hit(i: int) -> dict:
    return {
        "uid": f"WOS:{i:015d}",
        "title": title(i),
        "types": ["Article"],
        "sourceTypes": ["Article"],
        "source": {
            "sourceTitle": "JOURNAL OF SIMULATION PRACTICE",
            "publishYear": year(i),
            "volume": "12",
            "issue": "3",
            "pages": {"range": "100-110", "begin": "100", "end": "110", "count": 11},
        },
        "names": {"authors": [{"displayName": f"{surname(i)}, Ada", "wosStandard": f"{surname(i)}, A"}]},
        "links": {"record": f"https://www.webofscience.com/wos/woscc/full-record/WOS:{i:015d}"},
        "citations": [{"db": "WOS", "count": i}],
        "identifiers": {"doi": doi(i).upper(), "issn": "1747-7778"},
        "keywords": {"authorKeywords": ["Simulation", "Digital twin"]},
    }


def ieee_article(i: int) -> dict:
    return {
        "article_number": str(9000000 + i),
        "title": title(i),
        "abstract": abstract(i, "IEEE Xplore"),
        "doi": doi(i),
        "publication_title": "IEEE Transactions on Simulation",
        "publication_year": year(i),
        "volume": "12",
        "issue": "3",
        "start_page": "100",
        "end_page": "110",
        "publisher": "IEEE",
        "issn": "1747-7778",
        "content_type": "Journals",
        "citing_paper_count": i,
        "html_url": f"https://ieeexplore.ieee.org/document/{9000000 + i}/",
        "authors": {
            "authors": [
                {"full_name": "Bo Zeller", "author_order": 2},
                {"full_name": f"Ada {surname(i)}", "author_order": 1},
            ]
        },
        "index_terms": {
            "ieee_terms": {"terms": ["Digital twins", "Simulation"]},
            "author_terms": {"terms": ["Simulation", "Conveyors"]},
        },
    }


def s2_paper(paper_id: str, text: str, doi_text: str | None = None, with_abstract: bool = True) -> dict:
    return {
        "paperId": paper_id,
        "externalIds": {"DOI": doi_text, "CorpusId": 1} if doi_text else {"CorpusId": 2},
        "url": f"https://www.semanticscholar.org/paper/{paper_id}",
        "title": text,
        "abstract": f"Semantic Scholar abstract of {text}, long enough to be kept as a real abstract." if with_abstract else None,
        "venue": "Simulation Letters",
        "year": 2021,
        "citationCount": 7,
        "publicationTypes": ["JournalArticle"],
        "journal": {"name": "Simulation Letters", "volume": "4", "pages": "1-9"},
        "authors": [{"authorId": "1", "name": "C. Reference"}],
    }


class World:
    """Routes requests by host. Records every request it gets."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.scopus_complete = True  # False: Scopus refuses the COMPLETE view (off campus)
        self.scopus_cursor = True  # False: Scopus also refuses cursor paging
        self.scopus_works = list(SCOPUS_WORKS)
        self.wos_works = list(WOS_WORKS)
        self.ieee_works = list(IEEE_WORKS)
        self.fail: dict[str, list[httpx.Response]] = {}  # host -> replies to give first

    def calls(self, host_part: str) -> list[httpx.Request]:
        return [r for r in self.requests if host_part in r.url.host]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        queued = self.fail.get(host)
        if queued:
            return queued.pop(0)
        if host == "api.elsevier.com":
            return self._scopus(request)
        if host == "api.clarivate.com":
            return self._wos(request)
        if host == "ieeexploreapi.ieee.org":
            return self._ieee(request)
        if host == "api.semanticscholar.org":
            return self._s2(request)
        if host == "api.openalex.org":
            return self._openalex(request)
        if host == "api.crossref.org":
            return self._crossref(request)
        return httpx.Response(599, json={"error": f"unexpected host {host}"})

    # ---------------------------------------------------------------- Scopus

    def _scopus(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-ELS-APIKey") != KEYS["scopus_api_key"]:
            return httpx.Response(401, json={"service-error": {"status": {"statusCode": "AUTHENTICATION_ERROR", "statusText": "Invalid API Key"}}})
        params = request.url.params
        view = params.get("view", "STANDARD")
        denied = {"service-error": {"status": {"statusCode": "AUTHORIZATION_ERROR", "statusText": "The requestor is not authorized to access the requested view or fields of the resource"}}}
        if view == "COMPLETE" and not self.scopus_complete:
            return httpx.Response(401, json=denied)
        if "cursor" in params and not self.scopus_cursor:
            return httpx.Response(401, json=denied)
        count = int(params.get("count", 25))
        if count > (25 if view == "COMPLETE" else 200):
            return httpx.Response(400, json={"service-error": {"status": {"statusCode": "INVALID_INPUT", "statusText": "Exceeds the maximum number allowed for the service level"}}})
        if "cursor" in params:
            cursor = params["cursor"]
            start = 0 if cursor == "*" else int(cursor[1:])
        else:
            start = int(params.get("start", 0))
        chosen = self.scopus_works[start : start + count]
        entries = [scopus_entry(i, view == "COMPLETE") for i in chosen]
        results: dict = {
            "opensearch:totalResults": str(len(self.scopus_works)),
            "opensearch:startIndex": str(start),
            "opensearch:itemsPerPage": str(len(entries)),
            "entry": entries or [{"@_fa": "true", "error": "Result set was empty"}],
        }
        if "cursor" in params:
            results["cursor"] = {"@current": params["cursor"], "@next": f"c{start + len(entries)}"}
        headers = {"X-RateLimit-Limit": "20000", "X-RateLimit-Remaining": "19990", "X-RateLimit-Reset": "1796000000"}
        return httpx.Response(200, json={"search-results": results}, headers=headers)

    # ------------------------------------------------------- Web of Science

    def _wos(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("X-ApiKey") != KEYS["wos_api_key"]:
            return httpx.Response(401, json={"error_description": "API key is invalid", "error": "invalid_request"})
        params = request.url.params
        limit = int(params.get("limit", 10))
        page = int(params.get("page", 1))
        if not self.wos_works:
            return httpx.Response(404, json={"error": {"status": 404, "title": "Not Found", "details": "There is no record found for this query"}})
        chosen = self.wos_works[(page - 1) * limit : page * limit]
        body = {
            "metadata": {"total": len(self.wos_works), "page": page, "limit": limit},
            "hits": [wos_hit(i) for i in chosen],
        }
        return httpx.Response(200, json=body, headers={"X-RateLimit-Remaining-Day": "4990"})

    # ------------------------------------------------------------------ IEEE

    def _ieee(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        if params.get("apikey") != KEYS["ieee_api_key"]:
            return httpx.Response(403, text="<h1>Developer Inactive</h1>", headers={"X-Mashery-Error-Code": "ERR_403_DEVELOPER_INACTIVE"})
        size = int(params.get("max_records", 25))
        start = int(params.get("start_record", 1))
        chosen = self.ieee_works[start - 1 : start - 1 + size]
        body = {
            "total_records": len(self.ieee_works),
            "total_searched": 6000000,
            "articles": [ieee_article(i) for i in chosen],
        }
        return httpx.Response(200, json=body)

    # ------------------------------------------------------ Semantic Scholar

    def _s2(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        if path.endswith("/paper/batch"):
            ids = json.loads(request.content)["ids"]
            out = []
            for item in ids:
                i = _index_of(item.removeprefix("DOI:"))
                if i is None:
                    out.append(None)
                elif i in S2_ABSTRACTS:
                    paper = s2_paper(f"s2work{i}", title(i), doi(i))
                    paper["abstract"] = abstract(i, "Semantic Scholar")
                    out.append(paper)
                else:
                    out.append(s2_paper(f"s2work{i}", title(i), doi(i), with_abstract=False))
            return httpx.Response(200, json=out)
        if path.endswith("/references"):
            data = [
                {"citedPaper": s2_paper("refA", "Foundations of conveyor simulation", "10.2000/ref.a")},
                {"citedPaper": s2_paper("refB", "A handbook of queueing models for logistics", None)},
                {"citedPaper": {"paperId": None, "title": "An unresolved technical report"}},
            ]
            return httpx.Response(200, json={"offset": 0, "data": data})
        if path.endswith("/citations"):
            data = [{"citingPaper": s2_paper("citA", "A later survey of warehouse digital twins", "10.2000/cit.a")}]
            return httpx.Response(200, json={"offset": 0, "data": data})
        if path.endswith("/paper/search/bulk"):
            token = request.url.params.get("token")
            papers = [s2_paper(f"bulk{n}", f"Bulk search result number {n} about simulation", f"10.3000/bulk.{n}") for n in range(3)]
            if token is None:
                return httpx.Response(200, json={"total": 5, "token": "NEXT", "data": papers[:2]})
            return httpx.Response(200, json={"total": 5, "token": None, "data": papers[2:]})
        if "/paper/DOI:" in path:
            wanted = path.split("/paper/DOI:", 1)[1]
            if wanted == "10.2000/seed.x":
                return httpx.Response(200, json=s2_paper("seedX", "A seed paper fetched by DOI", "10.2000/seed.x"))
            return httpx.Response(404, json={"error": f"Paper with id DOI:{wanted} not found"})
        return httpx.Response(404, json={"error": "unknown path"})

    # -------------------------------------------------------------- OpenAlex

    def _openalex(self, request: httpx.Request) -> httpx.Response:
        flt = request.url.params.get("filter", "")
        if flt.startswith("doi:"):
            results = []
            for item in flt[4:].split("|"):
                i = _index_of(item)
                if i is None:
                    continue
                index = None
                if i in OPENALEX_ABSTRACTS:
                    words = abstract(i, "OpenAlex").split()
                    index = {}
                    for position, word in enumerate(words):
                        index.setdefault(word, []).append(position)
                results.append({"doi": f"https://doi.org/{doi(i)}", "abstract_inverted_index": index})
            return httpx.Response(200, json={"meta": {"count": len(results)}, "results": results}, headers={"x-ratelimit-remaining-usd": "0.09"})
        return httpx.Response(200, json={"meta": {"count": 0, "next_cursor": None}, "results": []})

    # -------------------------------------------------------------- Crossref

    def _crossref(self, request: httpx.Request) -> httpx.Response:
        wanted = unquote(request.url.path).split("/works/", 1)[1]
        i = _index_of(wanted)
        if i is None:
            return httpx.Response(404, text="Resource not found.")
        message = {"DOI": doi(i), "title": [title(i)]}
        if i in CROSSREF_ABSTRACTS:
            message["abstract"] = f"<jats:title>Abstract</jats:title><jats:p>{abstract(i, 'Crossref')}</jats:p>"
        return httpx.Response(200, json={"status": "ok", "message": message})
