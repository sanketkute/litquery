"""Each adapter against canned replies: the request it sends, the records it reads, paging, errors."""

from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest

import world
from helpers import Clock, make_http, make_keys, reply
from litquery.http import ApiError
from litquery.models import Translation
from litquery.query import parse
from litquery.sources import build_sources
from litquery.sources.openalex import SELECT
from world import KEYS, World


def build(handler, tmp_path, clock=None, **keys):
    http = make_http(handler, tmp_path, clock)
    return build_sources(http, make_keys(**keys)), http


def all_pages(source, tr):
    pages, state = [], None
    while True:
        page = source.fetch(tr, state)
        pages.append(page)
        state = page.next_state
        if state is None:
            return pages


def recorder(make_response):
    """A handler that keeps the requests it gets."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return make_response(request)

    return handler, calls


# -------------------------------------------------------------------- Scopus

SCOPUS = Translation(native="TITLE(x)")


def scopus(tmp_path, w, clock=None, **more):
    sources, _ = build(w, tmp_path, clock, scopus_api_key=KEYS["scopus_api_key"], **more)
    return sources["scopus"]


def test_scopus_reads_a_record_from_the_complete_view(tmp_path):
    page = scopus(tmp_path, World()).fetch(SCOPUS)
    rec = page.records[3]
    assert rec.source == "scopus"
    assert rec.source_id == "2-s2.0-85003"
    assert rec.title == world.title(3)
    assert rec.authors == ["Dimitrov, Ada", "Zeller, Bo"]
    assert rec.year == 2022
    assert rec.venue == "Journal of Simulation Practice"
    assert rec.doi == "10.1000/work.003"
    assert rec.abstract == world.abstract(3, "Scopus")
    assert rec.keywords == ["Simulation", "Digital twin"]
    assert rec.doc_type == "Article"
    assert rec.url.startswith("https://www.scopus.com/")
    assert (rec.volume, rec.issue, rec.pages, rec.issn) == ("12", "3", "100-110", "1747-7778")
    assert rec.cited_by == 3
    assert rec.extra == {"scopus_id": "85003", "aggregation_type": "Journal"}
    assert page.total == 60


@pytest.mark.parametrize(
    "isbn, expected",
    [
        ([{"@_fa": "true", "$": "[9783032283788]"}], "9783032283788"),
        ([{"@_fa": "true", "$": "[9781394311736, 9781394311767]"}], "9781394311736, 9781394311767"),
        ([{"@_fa": "true", "$": "[]"}], None),
        ("978-3-16-148410-0", "978-3-16-148410-0"),
    ],
)
def test_scopus_isbn_loses_the_brackets_scopus_puts_around_it(tmp_path, isbn, expected):
    entry = world.scopus_entry(3, True) | {"prism:isbn": isbn}
    assert scopus(tmp_path, World())._record(entry).isbn == expected


def test_scopus_issn_gets_its_hyphen_and_falls_back_to_the_eissn(tmp_path):
    source = scopus(tmp_path, World())
    entry = world.scopus_entry(3, True) | {"prism:issn": None, "prism:eIssn": "1062922x"}
    assert source._record(entry).issn == "1062-922X"
    entry = world.scopus_entry(3, True) | {"prism:issn": "not an issn"}
    assert source._record(entry).issn == "not an issn"


def test_scopus_pages_with_the_cursor(tmp_path):
    w = World()
    pages = all_pages(scopus(tmp_path, w), SCOPUS)
    assert [len(p.records) for p in pages] == [25, 25, 10]
    sent = [r.url.params for r in w.calls("elsevier")]
    assert [p["cursor"] for p in sent] == ["*", "c25", "c50"]
    assert {p["view"] for p in sent} == {"COMPLETE"}
    assert {p["count"] for p in sent} == {"25"}
    assert sent[0]["query"] == "TITLE(x)"
    assert pages[0].warnings == []
    assert pages[0].raw["search-results"]["opensearch:totalResults"] == "60"


def test_scopus_sends_key_and_institutional_token_as_headers(tmp_path):
    w = World()
    scopus(tmp_path, w, scopus_insttoken="INST-TOKEN-4242").fetch(SCOPUS)
    request = w.calls("elsevier")[0]
    assert request.headers["X-ELS-APIKey"] == KEYS["scopus_api_key"]
    assert request.headers["X-ELS-Insttoken"] == "INST-TOKEN-4242"
    assert KEYS["scopus_api_key"] not in str(request.url)
    assert request.headers["User-Agent"].startswith("litquery/")
    assert "@" not in request.headers["User-Agent"]


def test_scopus_falls_back_to_the_standard_view_off_campus(tmp_path):
    w = World()
    w.scopus_complete = False
    page = scopus(tmp_path, w).fetch(SCOPUS)
    assert len(page.records) == 60  # the standard view gives 200 a page
    assert page.next_state is None
    assert page.records[0].abstract is None
    assert page.records[0].authors == ["Abernathy, A."]
    assert any("refused the COMPLETE view" in note for note in page.warnings)
    assert [r.url.params["view"] for r in w.calls("elsevier")] == ["COMPLETE", "STANDARD"]


def test_scopus_tries_the_complete_view_again_for_every_new_search(tmp_path):
    w = World()
    w.scopus_complete = False
    source = scopus(tmp_path, w)
    assert source.fetch(SCOPUS).records[0].abstract is None
    w.scopus_complete = True  # back on the university network
    page = source.fetch(SCOPUS)
    assert page.records[0].abstract == world.abstract(0, "Scopus")
    assert page.warnings == []


def test_scopus_does_not_switch_views_in_the_middle_of_a_download(tmp_path):
    w = World()
    source = scopus(tmp_path, w)
    first = source.fetch(SCOPUS)
    w.scopus_complete = False  # the VPN dropped
    with pytest.raises(ApiError) as caught:
        source.fetch(SCOPUS, first.next_state)
    assert caught.value.kind == "entitlement"
    assert "university network or VPN" in caught.value.message
    assert [r.url.params["view"] for r in w.calls("elsevier")] == ["COMPLETE", "COMPLETE"]


def test_scopus_falls_back_to_numbered_pages_without_cursor(tmp_path):
    w = World()
    w.scopus_complete = False
    w.scopus_cursor = False
    w.scopus_works = list(range(450))
    pages = all_pages(scopus(tmp_path, w), SCOPUS)
    assert [len(p.records) for p in pages] == [200, 200, 50]
    assert any("at most 5,000 records" in note for note in pages[0].warnings)
    numbered = [r.url.params for r in w.calls("elsevier")][2:]
    assert [p["start"] for p in numbered] == ["0", "200", "400"]
    assert all("cursor" not in p for p in numbered)


def test_scopus_empty_result_set(tmp_path):
    w = World()
    w.scopus_works = []
    page = scopus(tmp_path, w).fetch(SCOPUS)
    assert (page.records, page.total, page.next_state) == ([], 0, None)


def test_scopus_count_uses_one_small_request(tmp_path):
    w = World()
    assert scopus(tmp_path, w).count(SCOPUS) == 60
    params = w.calls("elsevier")[0].url.params
    assert (params["view"], params["count"]) == ("STANDARD", "1")


def test_scopus_weekly_allowance_is_reported_and_not_retried(tmp_path, clock):
    handler, calls = recorder(
        lambda request: httpx.Response(
            429,
            json={"error-response": {"error-code": "TOO_MANY_REQUESTS"}},
            headers={"X-ELS-Status": "QUOTA_EXCEEDED - Quota Exceeded", "X-RateLimit-Reset": "1796000000"},
        )
    )
    with pytest.raises(ApiError) as caught:
        scopus(tmp_path, handler, clock).fetch(SCOPUS)
    assert caught.value.kind == "quota"
    stamp = dt.datetime.fromtimestamp(1796000000, dt.timezone.utc)
    assert f"{stamp:%Y-%m-%d %H:%M} UTC" in caught.value.message
    assert len(calls) == 1
    assert clock.slept == []


def test_scopus_rate_limit_is_waited_out(tmp_path, clock):
    w = World()
    w.fail["api.elsevier.com"] = [httpx.Response(429, json={}), httpx.Response(429, json={})]
    page = scopus(tmp_path, w, clock).fetch(SCOPUS)
    assert len(page.records) == 25
    assert clock.slept == [2.0, 4.0]
    assert len(w.calls("elsevier")) == 3


def test_scopus_check_says_whether_abstracts_are_available(tmp_path):
    w = World()
    source = scopus(tmp_path, w)
    assert source.check()["abstracts"] is True
    w.scopus_complete = False
    result = source.check()
    assert result["ok"] is True
    assert result["abstracts"] is False
    assert "VPN" in result["detail"]


def test_scopus_check_with_a_refused_key(tmp_path):
    sources, _ = build(World(), tmp_path, scopus_api_key="WRONG-KEY-000111")
    result = sources["scopus"].check()
    assert result["ok"] is False
    assert result["kind"] == "auth"
    assert "WRONG-KEY-000111" not in result["detail"]


def test_a_source_without_its_key_says_how_to_store_one(tmp_path):
    sources, _ = build(World(), tmp_path)
    assert sources["scopus"].check() == {"ok": False, "detail": "no API key stored"}
    with pytest.raises(ApiError) as caught:
        sources["scopus"].fetch(SCOPUS)
    assert caught.value.kind == "auth"
    assert "litquery keys set scopus_api_key" in caught.value.message
    assert not sources["scopus"].configured()
    assert sources["openalex"].configured()


# ---------------------------------------------------------------------- IEEE

IEEE = Translation(native="(x)", params={"search_param": "querytext"})


def ieee(tmp_path, w, clock=None):
    sources, http = build(w, tmp_path, clock, ieee_api_key=KEYS["ieee_api_key"])
    return sources["ieee"], http


def test_ieee_reads_a_record(tmp_path):
    source, _ = ieee(tmp_path, World())
    page = source.fetch(IEEE)
    rec = page.records[2]
    assert rec.source_id == "9000057"
    assert rec.title == world.title(57)
    assert rec.authors == ["Ada Abernathy", "Bo Zeller"]  # put in author order
    assert rec.keywords == ["Simulation", "Conveyors", "Digital twins"]
    assert rec.year == 2022
    assert rec.venue == "IEEE Transactions on Simulation"
    assert rec.pages == "100-110"
    assert rec.doc_type == "Journals"
    assert rec.abstract == world.abstract(57, "IEEE Xplore")
    assert rec.cited_by == 57
    assert rec.url == "https://ieeexplore.ieee.org/document/9000057/"
    assert (page.total, page.next_state) == (10, None)


def test_ieee_request(tmp_path):
    w = World()
    source, _ = ieee(tmp_path, w)
    node, _ = parse('"digital twin" AND simulation')
    source.fetch(source.translate(node, year_from=2019, year_to=2026))
    assert dict(w.calls("ieee")[0].url.params) == {
        "apikey": KEYS["ieee_api_key"],
        "format": "json",
        "querytext": '("digital twin" AND simulation)',
        "max_records": "200",
        "start_record": "1",
        "start_year": "2019",
        "end_year": "2026",
        "sort_field": "article_number",
        "sort_order": "asc",
    }


def test_ieee_pages_by_record_number(tmp_path):
    w = World()
    w.ieee_works = list(range(450))
    source, _ = ieee(tmp_path, w)
    pages = all_pages(source, IEEE)
    assert [len(p.records) for p in pages] == [200, 200, 50]
    assert [r.url.params["start_record"] for r in w.calls("ieee")] == ["1", "201", "401"]
    assert w.calls("ieee")[0].url.params["querytext"] == "(x)"


def test_ieee_count_and_preview_ask_for_relevance_order(tmp_path):
    w = World()
    source, _ = ieee(tmp_path, w)
    assert source.count(IEEE) == 10
    params = w.calls("ieee")[0].url.params
    assert params["max_records"] == "25"
    assert "sort_field" not in params


@pytest.mark.parametrize(
    "code, kind, calls_made",
    [
        ("ERR_403_DEVELOPER_OVER_RATE", "quota", 1),
        ("ERR_403_DEVELOPER_INACTIVE", "auth", 1),
        ("ERR_403_DEVELOPER_OVER_QPS", "rate", 4),
    ],
)
def test_ieee_error_codes(tmp_path, clock, code, kind, calls_made):
    handler, calls = recorder(
        lambda request: httpx.Response(403, text="<h1>Developer problem</h1>", headers={"X-Mashery-Error-Code": code})
    )
    source, _ = ieee(tmp_path, handler, clock)
    with pytest.raises(ApiError) as caught:
        source.fetch(IEEE)
    assert caught.value.kind == kind
    assert len(calls) == calls_made


def test_ieee_stops_at_its_daily_allowance_without_calling(tmp_path):
    w = World()
    source, http = ieee(tmp_path, w)
    http.quota.add("ieee", 200)
    with pytest.raises(ApiError) as caught:
        source.fetch(IEEE)
    assert caught.value.kind == "quota"
    assert "200" in caught.value.message
    assert w.calls("ieee") == []


def test_ieee_reply_without_results_is_a_query_error(tmp_path):
    source, _ = ieee(tmp_path, lambda request: reply({"error": "Invalid search syntax"}))
    with pytest.raises(ApiError) as caught:
        source.fetch(IEEE)
    assert caught.value.kind == "query"
    assert "Invalid search syntax" in caught.value.message


def test_ieee_zero_hits(tmp_path):
    source, _ = ieee(tmp_path, lambda request: reply({"total_records": 0, "total_searched": 6000000}))
    page = source.fetch(IEEE)
    assert (page.records, page.total, page.next_state) == ([], 0, None)


# --------------------------------------------------------------- key secrecy


def test_an_error_page_that_echoes_the_address_does_not_leak_the_key(tmp_path):
    source, _ = ieee(tmp_path, lambda request: httpx.Response(400, text=f"Bad request: {request.url}"))
    with pytest.raises(ApiError) as caught:
        source.fetch(IEEE)
    assert KEYS["ieee_api_key"] not in caught.value.message
    assert "***" in caught.value.message
    assert KEYS["ieee_api_key"] not in str(caught.value)


def test_a_page_that_is_not_json_does_not_leak_the_key(tmp_path):
    # For example a proxy or a hotel wifi page that answers 200 and shows the address asked for.
    def portal(request):
        return httpx.Response(200, text=f"<html><body>Blocked: {request.url}</body></html>")

    source, _ = ieee(tmp_path, portal)
    with pytest.raises(ApiError) as caught:
        source.fetch(IEEE)
    assert caught.value.kind == "server"
    assert "not JSON" in caught.value.message
    assert KEYS["ieee_api_key"] not in caught.value.message

    sources, _ = build(portal, tmp_path, openalex_api_key="OPENALEX-SECRET-KEY-555")
    with pytest.raises(ApiError) as caught:
        sources["openalex"].count(Translation(native="title.search:x"))
    assert "OPENALEX-SECRET-KEY-555" not in caught.value.message


def test_a_key_cut_off_by_the_length_limit_does_not_leak_in_part(tmp_path):
    padding = "x" * 150  # pushes the key across the place where the message is cut

    def handler(request):
        return httpx.Response(400, text=f"{padding} {request.url.params['apikey']} trailing text")

    source, _ = ieee(tmp_path, handler)
    with pytest.raises(ApiError) as caught:
        source.fetch(IEEE)
    assert "IEEE-SECRET" not in caught.value.message


# ------------------------------------------------------------ Web of Science

WOS = Translation(native="TS=(x)")


def wos(tmp_path, w, clock=None):
    sources, _ = build(w, tmp_path, clock, wos_api_key=KEYS["wos_api_key"])
    return sources["wos"]


def test_wos_reads_a_record(tmp_path):
    page = wos(tmp_path, World()).fetch(WOS)
    rec = page.records[10]
    assert rec.source_id == "WOS:000000000000040"
    assert rec.title == world.title(40)
    assert rec.authors == [f"{world.surname(40)}, Ada"]
    assert rec.year == world.year(40)
    assert rec.venue == "JOURNAL OF SIMULATION PRACTICE"
    assert rec.doi == "10.1000/WORK.040"
    assert rec.abstract is None
    assert rec.keywords == ["Simulation", "Digital twin"]
    assert rec.doc_type == "Article"
    assert (rec.volume, rec.issue, rec.pages, rec.issn) == ("12", "3", "100-110", "1747-7778")
    assert rec.cited_by == 40
    assert rec.url.endswith("WOS:000000000000040")


def test_wos_pages_and_request(tmp_path):
    w = World()
    pages = all_pages(wos(tmp_path, w), WOS)
    assert [len(p.records) for p in pages] == [50, 5]
    first, second = w.calls("clarivate")
    assert dict(first.url.params) == {"q": "TS=(x)", "db": "WOS", "limit": "50", "page": "1", "sortField": "LD+A"}
    assert second.url.params["page"] == "2"
    assert first.headers["X-ApiKey"] == KEYS["wos_api_key"]
    assert b"LD%2BA" in first.url.query  # the plus sign must travel encoded
    assert KEYS["wos_api_key"] not in str(first.url)


def test_wos_no_records_is_an_empty_page_not_an_error(tmp_path):
    w = World()
    w.wos_works = []
    source = wos(tmp_path, w)
    page = source.fetch(WOS)
    assert (page.records, page.total, page.next_state) == ([], 0, None)
    assert source.count(WOS) == 0


def test_wos_daily_allowance_is_not_retried(tmp_path, clock):
    handler, calls = recorder(
        lambda request: httpx.Response(
            429, json={"message": "API rate limit exceeded"}, headers={"X-RateLimit-Remaining-Day": "0"}
        )
    )
    with pytest.raises(ApiError) as caught:
        wos(tmp_path, handler, clock).fetch(WOS)
    assert caught.value.kind == "quota"
    assert len(calls) == 1


def test_wos_burst_limit_is_retried(tmp_path, clock):
    handler, calls = recorder(lambda request: httpx.Response(429, json={"message": "API rate limit exceeded"}))
    with pytest.raises(ApiError) as caught:
        wos(tmp_path, handler, clock).fetch(WOS)
    assert caught.value.kind == "rate"
    assert len(calls) == 4


def test_wos_daily_limit_can_be_lowered(tmp_path, monkeypatch):
    monkeypatch.setenv("LITQUERY_WOS_DAILY_LIMIT", "2")
    w = World()
    source = wos(tmp_path, w)
    source.fetch(WOS)
    source.fetch(WOS)
    with pytest.raises(ApiError) as caught:
        source.fetch(WOS)
    assert caught.value.kind == "quota"
    assert len(w.calls("clarivate")) == 2


def test_wos_refused_key(tmp_path):
    sources, _ = build(World(), tmp_path, wos_api_key="WRONG-WOS-KEY-999")
    result = sources["wos"].check()
    assert (result["ok"], result["kind"]) == (False, "auth")


# ---------------------------------------------------------- Semantic Scholar


def s2(tmp_path, w, clock=None, **keys):
    sources, _ = build(w, tmp_path, clock, **keys)
    return sources["semanticscholar"]


def test_semanticscholar_pages_with_the_token(tmp_path):
    w = World()
    source = s2(tmp_path, w)
    pages = all_pages(source, Translation(native='"digital twin" + simulation', params={"year": "2020-"}))
    assert [len(p.records) for p in pages] == [2, 1]
    assert pages[0].total == 5
    assert any("estimated total" in note for note in pages[0].warnings)
    first, second = w.calls("semanticscholar")
    assert first.url.params["query"] == '"digital twin" + simulation'
    assert first.url.params["year"] == "2020-"
    assert "token" not in first.url.params
    assert second.url.params["token"] == "NEXT"
    assert "x-api-key" not in first.headers
    rec = pages[0].records[0]
    assert (rec.source_id, rec.doi, rec.authors) == ("bulk0", "10.3000/bulk.0", ["C. Reference"])
    assert (rec.venue, rec.volume, rec.pages, rec.doc_type, rec.cited_by) == (
        "Simulation Letters", "4", "1-9", "JournalArticle", 7,
    )


def test_semanticscholar_sends_its_key_when_one_is_stored(tmp_path):
    w = World()
    source = s2(tmp_path, w, semanticscholar_api_key="S2-SECRET-KEY-321")
    assert source.count(Translation(native="x")) == 5
    assert w.calls("semanticscholar")[0].headers["x-api-key"] == "S2-SECRET-KEY-321"


def test_semanticscholar_abstracts_by_doi(tmp_path):
    w = World()
    dois = [world.doi(64), world.doi(65), "10.9999/unknown", world.doi(70)]
    found = s2(tmp_path, w).abstracts_by_doi(dois)
    assert found == {
        world.doi(65): world.abstract(65, "Semantic Scholar"),
        world.doi(70): world.abstract(70, "Semantic Scholar"),
    }
    request = w.calls("semanticscholar")[0]
    assert request.method == "POST"
    assert json.loads(request.content) == {"ids": [f"DOI:{doi}" for doi in dois]}


def test_semanticscholar_matches_batch_replies_by_position_when_the_doi_is_missing(tmp_path):
    papers = [None, {"paperId": "p2", "externalIds": {"CorpusId": 9}, "abstract": "An abstract without its DOI."}]
    source = s2(tmp_path, lambda request: reply(papers))
    assert source.abstracts_by_doi(["10.1/a", "10.1/b"]) == {"10.1/b": "An abstract without its DOI."}
    # A reply of another length cannot be matched by position, so nothing is guessed.
    source = s2(tmp_path, lambda request: reply(papers[1:]))
    assert source.abstracts_by_doi(["10.1/a", "10.1/b"]) == {}
    assert source.abstracts_by_doi([]) == {}


def test_semanticscholar_neighbours(tmp_path):
    w = World()
    source = s2(tmp_path, w)
    records, next_offset, unresolved = source.neighbours("DOI:10.1000/work.001", "references")
    assert [r.source_id for r in records] == ["refA", "refB"]
    assert (next_offset, unresolved) == (None, 1)
    records, next_offset, unresolved = source.neighbours("DOI:10.1000/work.001", "citations")
    assert [r.source_id for r in records] == ["citA"]
    assert (next_offset, unresolved) == (None, 0)
    assert w.calls("semanticscholar")[0].url.path.endswith("/paper/DOI:10.1000/work.001/references")
    with pytest.raises(ValueError):
        source.neighbours("x", "sideways")


def test_semanticscholar_paper_by_doi(tmp_path):
    source = s2(tmp_path, World())
    assert source.paper("DOI:10.2000/seed.x").source_id == "seedX"
    with pytest.raises(ApiError) as caught:
        source.paper("DOI:10.2000/nobody")
    assert caught.value.kind == "notfound"


def test_semanticscholar_rate_limit_hint_without_a_key(tmp_path, clock):
    handler, calls = recorder(lambda request: httpx.Response(429, json={"message": "Too Many Requests"}))
    with pytest.raises(ApiError) as caught:
        s2(tmp_path, handler, clock).count(Translation(native="x"))
    assert caught.value.kind == "rate"
    assert "keys set semanticscholar_api_key" in caught.value.message
    assert clock.slept == [2.0, 4.0, 8.0]
    assert len(calls) == 4


# ------------------------------------------------------------------ OpenAlex

OPENALEX_WORK = {
    "id": "https://openalex.org/W123",
    "doi": "https://doi.org/10.5555/OA.1",
    "display_name": "A digital twin of a conveyor",
    "publication_year": 2023,
    "type": "article",
    "authorships": [{"author": {"display_name": "Ada Lovelace"}}, {"raw_author_name": "B. Zeller"}],
    "primary_location": {
        "landing_page_url": "https://example.org/paper",
        "source": {"display_name": "Journal of Twins", "issn_l": "1234-5678", "host_organization_name": "Twin Press"},
    },
    "biblio": {"volume": "7", "issue": "2", "first_page": "10", "last_page": "19"},
    "cited_by_count": 4,
    "abstract_inverted_index": {"twin": [1, 4], "A": [0], "of": [2], "a": [3]},
    "keywords": [{"display_name": "Digital twin"}],
}


def openalex_pages(request):
    cursor = request.url.params["cursor"]
    if cursor == "*":
        body = {"meta": {"count": 2, "next_cursor": "abc"}, "results": [OPENALEX_WORK]}
    elif cursor == "abc":
        body = {"meta": {"count": 2, "next_cursor": "def"}, "results": [dict(OPENALEX_WORK, id="https://openalex.org/W124")]}
    else:
        body = {"meta": {"count": 2, "next_cursor": None}, "results": []}
    return reply(body, headers={"x-ratelimit-remaining-usd": "0.09"})


def test_openalex_pages_with_the_cursor_and_reads_a_record(tmp_path):
    handler, calls = recorder(openalex_pages)
    sources, http = build(handler, tmp_path)
    pages = all_pages(sources["openalex"], Translation(native="title.search:twin"))
    assert [len(p.records) for p in pages] == [1, 1, 0]
    assert [r.url.params["cursor"] for r in calls] == ["*", "abc", "def"]
    params = calls[0].url.params
    assert (params["filter"], params["per-page"], params["select"]) == ("title.search:twin", "200", SELECT)
    assert "api_key" not in params
    rec = pages[0].records[0]
    assert rec.source_id == "W123"
    assert rec.doi == "https://doi.org/10.5555/OA.1"  # the store keeps the bare DOI
    assert rec.title == "A digital twin of a conveyor"
    assert rec.authors == ["Ada Lovelace", "B. Zeller"]
    assert rec.abstract == "A twin of a twin"
    assert rec.keywords == ["Digital twin"]
    assert (rec.year, rec.venue, rec.doc_type) == (2023, "Journal of Twins", "article")
    assert (rec.volume, rec.issue, rec.pages) == ("7", "2", "10-19")
    assert (rec.publisher, rec.issn, rec.cited_by) == ("Twin Press", "1234-5678", 4)
    assert rec.url == "https://example.org/paper"
    assert pages[0].total == 2
    assert http.quota.snapshot("openalex")["remaining_usd_today"] == "0.09"


def test_openalex_abstracts_by_doi(tmp_path):
    w = World()
    sources, _ = build(w, tmp_path)
    dois = [world.doi(74), world.doi(75), world.doi(79), "10.1234/has,comma"]
    found = sources["openalex"].abstracts_by_doi(dois)
    assert found == {
        world.doi(75): world.abstract(75, "OpenAlex"),
        world.doi(79): world.abstract(79, "OpenAlex"),
    }
    assert w.calls("openalex")[0].url.params["filter"] == "doi:" + "|".join(dois[:3])


def test_openalex_tells_a_spent_allowance_from_a_burst(tmp_path, clock):
    handler, calls = recorder(
        lambda request: httpx.Response(429, json={"error": "Rate limit exceeded"}, headers={"x-ratelimit-remaining-usd": "0"})
    )
    sources, _ = build(handler, tmp_path, clock)
    with pytest.raises(ApiError) as caught:
        sources["openalex"].count(Translation(native="title.search:x"))
    assert caught.value.kind == "quota"
    assert "openalex.org/settings/api" in caught.value.message
    assert len(calls) == 1

    handler, calls = recorder(
        lambda request: httpx.Response(429, json={"error": "Rate limit exceeded"}, headers={"x-ratelimit-remaining-usd": "0.05"})
    )
    sources, _ = build(handler, tmp_path, clock)
    with pytest.raises(ApiError) as caught:
        sources["openalex"].count(Translation(native="title.search:x"))
    assert caught.value.kind == "rate"
    assert len(calls) == 4


def test_openalex_key_travels_in_the_address_and_never_in_messages(tmp_path):
    key = "OPENALEX-SECRET-KEY-777"

    def handler(request):
        assert request.url.params["api_key"] == key
        return httpx.Response(400, json={"error": "Invalid query parameters error.", "message": f"bad filter in {request.url}"})

    sources, _ = build(handler, tmp_path, openalex_api_key=key)
    with pytest.raises(ApiError) as caught:
        sources["openalex"].count(Translation(native="bogus:1"))
    assert caught.value.kind == "query"
    assert key not in caught.value.message


def test_openalex_check(tmp_path):
    sources, _ = build(World(), tmp_path)
    assert sources["openalex"].check() == {"ok": True, "detail": "answered a test query (0 hits)"}


# ---------------------------------------------------------------------- CORE

CORE = Translation(native="title:x")


def core_work(n):
    return {
        "id": 1000 + n,
        "title": f"Open access paper number {n}",
        "authors": [{"name": "Dana Scully"}],
        "yearPublished": 2022,
        "doi": f"10.4000/core.{n}",
        "abstract": "An abstract from a repository copy.",
        "documentType": "research",
        "journals": [{"title": "Open Journal", "identifiers": ["issn:1111-2222"]}],
        "links": [
            {"type": "download", "url": f"https://core.ac.uk/download/{n}.pdf"},
            {"type": "display", "url": f"https://core.ac.uk/works/{1000 + n}"},
        ],
        "publisher": "'Open Press'",
        "citationCount": 2,
        "downloadUrl": f"https://core.ac.uk/download/{n}.pdf",
        "arxivId": None,
    }


def core_pages(request):
    offset = int(request.url.params["offset"])
    limit = int(request.url.params["limit"])
    works = [core_work(n) for n in range(offset, min(offset + limit, 150))]
    return reply(
        {"totalHits": 150, "limit": limit, "offset": offset, "results": works},
        headers={"x-ratelimit-remaining": "9"},
    )


def test_core_pages_by_offset_and_reads_a_record(tmp_path):
    handler, calls = recorder(core_pages)
    sources, http = build(handler, tmp_path)
    pages = all_pages(sources["core"], CORE)
    assert [len(p.records) for p in pages] == [100, 50]
    assert [r.url.params["offset"] for r in calls] == ["0", "100"]
    assert calls[0].url.params["q"] == "title:x"
    assert "Authorization" not in calls[0].headers
    rec = pages[0].records[0]
    assert (rec.source_id, rec.title, rec.authors) == ("1000", "Open access paper number 0", ["Dana Scully"])
    assert (rec.year, rec.venue, rec.doi, rec.doc_type) == (2022, "Open Journal", "10.4000/core.0", "research")
    assert rec.url == "https://core.ac.uk/works/1000"
    assert rec.publisher == "Open Press"
    assert rec.extra == {"download_url": "https://core.ac.uk/download/0.pdf"}
    assert http.quota.snapshot("core")["remaining_now"] == 9


def test_core_lists_an_author_once_when_copies_spell_the_name_in_two_orders(tmp_path):
    def one_work(request):
        work = core_work(0)
        work["authors"] = [{"name": "Dana Scully"}, {"name": "Fox Mulder"}, {"name": "Scully, Dana"}, {"name": ""}]
        work["journals"] = [{"title": None, "identifiers": []}]
        return reply({"totalHits": 1, "limit": 100, "offset": 0, "results": [work]})

    sources, _ = build(one_work, tmp_path)
    rec = sources["core"].fetch(CORE).records[0]
    assert rec.authors == ["Dana Scully", "Fox Mulder"]
    assert rec.venue is None


def test_core_sends_its_key_as_a_bearer_token(tmp_path):
    handler, calls = recorder(core_pages)
    sources, _ = build(handler, tmp_path, core_api_key="CORE-SECRET-KEY-246")
    sources["core"].fetch(CORE)
    assert calls[0].headers["Authorization"] == "Bearer CORE-SECRET-KEY-246"


def test_core_waits_longer_between_calls_without_a_key(tmp_path):
    clock = Clock()
    sources, _ = build(core_pages, tmp_path, clock)
    all_pages(sources["core"], CORE)
    assert clock.slept == [6.5]
    clock = Clock()
    sources, _ = build(core_pages, tmp_path, clock, core_api_key="CORE-SECRET-KEY-246")
    all_pages(sources["core"], CORE)
    assert clock.slept == [2.6]


def test_core_lockout_is_reported_with_its_end_and_not_retried(tmp_path, clock):
    handler, calls = recorder(
        lambda request: httpx.Response(429, text="", headers={"x-ratelimit-retry-after": "2026-12-04T14:35:00+0000"})
    )
    sources, _ = build(handler, tmp_path, clock)
    with pytest.raises(ApiError) as caught:
        sources["core"].fetch(CORE)
    assert caught.value.kind == "quota"
    assert "until 14:35 UTC" in caught.value.message
    assert len(calls) == 1


# ------------------------------------------------------------------ Crossref


def test_crossref_abstract_is_cleaned_of_markup(tmp_path):
    w = World()
    sources, _ = build(w, tmp_path)
    crossref = sources["crossref"]
    assert crossref.abstract_by_doi(world.doi(80)) == world.abstract(80, "Crossref")
    assert crossref.abstract_by_doi(world.doi(84)) is None  # known work, no abstract deposited
    assert crossref.abstract_by_doi("10.9999/unknown") is None  # unknown DOI: 404 is an answer
    first = w.calls("crossref")[0]
    assert first.url.path == "/works/10.1000/work.080"
    assert "mailto" not in first.url.params
    assert not crossref.searchable


def test_crossref_sends_a_contact_address_only_when_one_is_stored(tmp_path):
    w = World()
    sources, _ = build(w, tmp_path, contact_email="someone@example.org")
    sources["crossref"].work(world.doi(80))
    assert w.calls("crossref")[0].url.params["mailto"] == "someone@example.org"


def test_crossref_check(tmp_path):
    sources, _ = build(lambda request: reply({"status": "ok", "message": {"DOI": "10.1038/nature12373"}}), tmp_path)
    assert sources["crossref"].check() == {"ok": True, "detail": "answered a test lookup"}
    sources, _ = build(World(), tmp_path)
    assert sources["crossref"].check() == {"ok": False, "detail": "a known DOI was not found"}
