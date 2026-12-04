"""The whole tool end to end, against a pretend set of services (see world.py)."""

from __future__ import annotations

import csv
import json

import httpx
import pytest

import world as w
from helpers import make_service
from litquery.config import ReviewError
from litquery.importers import ImportFormatError
from litquery.keys import SERVICE
from litquery.query import QueryError
from litquery.store import Store
from world import KEYS, World

QUERY = '("digital twin" OR simulat*) AND warehouse'
PLAIN_QUERY = '"digital twin" AND warehouse'

RIS = """\
TY  - JOUR
TI  - A hand-exported paper about warehouse simulation
AU  - Tester, Tina
PY  - 2021
DO  - 10.5555/hand.1
AB  - An abstract that is long enough to count as a real abstract in the store.
ER  -

TY  - CONF
TI  - Another hand-exported paper on digital twins
AU  - Probe, Paul
PY  - 2022
ER  -
"""


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def service(world, tmp_path, clock):
    svc = make_service(world, tmp_path, clock, **KEYS)
    yield svc
    svc.close()


@pytest.fixture
def review(service, review_dir) -> str:
    service.init_review(str(review_dir), "Demo review")
    return str(review_dir)


@pytest.fixture
def searched(service, review) -> str:
    """A review with the main search downloaded."""
    service.run_search(review, QUERY, label="main")
    return review


def by_source(result: dict) -> dict[str, dict]:
    key = "results" if "results" in result else "runs"
    return {item["source"]: item for item in result[key]}


def count_rows(review: str, sql: str, *args) -> int:
    store = Store.open(review)
    try:
        return int(store.db.execute(sql, args).fetchone()[0])
    finally:
        store.close()


def no_key_in(data) -> bool:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return not any(value in text for value in KEYS.values())


# ------------------------------------------------------------------- status


def test_status_shows_which_keys_are_stored_but_never_a_value(service):
    result = service.status()
    stored = {key["name"]: key["stored"] for key in result["keys"]}
    assert stored["scopus_api_key"] and stored["wos_api_key"] and stored["ieee_api_key"]
    assert not stored["core_api_key"] and not stored["scopus_insttoken"]
    assert {key["read_from"] for key in result["keys"] if key["stored"]} == {"credential store"}
    assert no_key_in(result)


def test_status_says_which_sources_are_ready(world, tmp_path, clock):
    svc = make_service(world, tmp_path, clock, scopus_api_key=KEYS["scopus_api_key"])
    ready = {s["name"]: s["ready"] for s in svc.status()["sources"]}
    assert ready["scopus"] is True
    assert ready["wos"] is False and ready["ieee"] is False
    assert ready["openalex"] is True and ready["semanticscholar"] is True and ready["crossref"] is True


def test_status_check_contacts_each_ready_source(service, world):
    checks = {s["name"]: s.get("check") for s in service.status(check=True)["sources"]}
    assert checks["scopus"]["ok"] is True and checks["scopus"]["abstracts"] is True
    assert checks["wos"]["ok"] is True and checks["ieee"]["ok"] is True
    assert len(world.calls("clarivate")) == 1
    assert no_key_in(checks)


def test_status_check_tells_when_scopus_gives_no_abstracts(service, world):
    world.scopus_complete = False
    scopus = next(s for s in service.status(check=True)["sources"] if s["name"] == "scopus")["check"]
    assert scopus["ok"] is True
    assert scopus["abstracts"] is False


def test_status_without_check_makes_no_request(service, world):
    service.status()
    assert world.requests == []


def test_status_counts_todays_calls(service):
    service.count(PLAIN_QUERY, sources=["scopus"])
    scopus = next(s for s in service.status()["sources"] if s["name"] == "scopus")
    assert scopus["calls_today"] == 1


def test_status_check_counts_its_own_requests(service):
    sources = service.status(check=True)["sources"]
    checked = [s for s in sources if s.get("check")]
    assert checked
    assert all(s["calls_today"] >= 1 for s in checked)


def test_status_describes_the_review(service, searched):
    review = service.status(review_dir=searched)["review"]
    assert review["name"] == "Demo review"
    assert review["records"] == 125
    assert review["unique_records"] is None
    assert review["new_records_since_dedupe"] is True


def test_status_reports_a_missing_review_instead_of_failing(service, tmp_path):
    result = service.status(review_dir=str(tmp_path / "nowhere"))
    assert "No review store" in result["review"]["problem"]


# -------------------------------------------------------------- init_review


def test_init_review_creates_the_folder_once(service, review_dir):
    first = service.init_review(str(review_dir), "Demo review")
    assert first["created"] is True
    assert (review_dir / "litquery.sqlite").is_file()
    assert (review_dir / "raw").is_dir() and (review_dir / "exports").is_dir()
    again = service.init_review(str(review_dir))
    assert again["created"] is False
    assert again["name"] == "Demo review"


def test_init_review_needs_an_absolute_folder(service):
    with pytest.raises(ReviewError):
        service.init_review("relative/folder")
    with pytest.raises(ReviewError):
        service.init_review(None)


def test_review_folder_can_come_from_the_environment(service, review_dir, monkeypatch):
    monkeypatch.setenv("LITQUERY_REVIEW_DIR", str(review_dir))
    service.init_review(name="From the environment")
    assert service.status()["review"]["name"] == "From the environment"
    assert service.count(PLAIN_QUERY)["logged_in_review"] is True


# -------------------------------------------------------------------- count


def test_count_gives_hits_and_the_query_sent_to_each_database(service, review):
    result = service.count(QUERY, review_dir=review)
    items = by_source(result)
    assert [item["source"] for item in result["results"]] == ["scopus", "wos", "ieee"]
    assert {name: item["hits"] for name, item in items.items()} == {"scopus": 60, "wos": 55, "ieee": 10}
    assert items["scopus"]["native_query"] == 'TITLE-ABS-KEY(("digital twin" OR simulat*) AND warehouse)'
    assert items["wos"]["native_query"] == 'TS=(("digital twin" OR simulat*) AND warehouse)'
    assert result["query"] == QUERY
    assert result["searched_in"] == "title, abstract and keywords"
    assert result["logged_in_review"] is True


def test_count_downloads_and_stores_nothing(service, review):
    service.count(QUERY, review_dir=review)
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 0
    assert count_rows(review, "SELECT COUNT(*) FROM runs") == 0
    assert count_rows(review, "SELECT COUNT(*) FROM probes") == 3


def test_count_works_without_a_review(service):
    result = service.count(QUERY)
    assert result["logged_in_review"] is False
    assert by_source(result)["scopus"]["hits"] == 60


@pytest.mark.parametrize("sources", ["scopus, wos", ["Scopus", "web_of_science"], "scopus;wos scopus"])
def test_sources_can_be_named_loosely(service, sources):
    result = service.count(PLAIN_QUERY, sources=sources)
    assert [item["source"] for item in result["results"]] == ["scopus", "wos"]


def test_unknown_source_is_refused(service):
    with pytest.raises(QueryError) as info:
        service.count(PLAIN_QUERY, sources=["pubmed"])
    assert "pubmed" in str(info.value) and "scopus" in str(info.value)


def test_crossref_cannot_be_searched(service):
    with pytest.raises(QueryError) as info:
        service.count(PLAIN_QUERY, sources=["crossref"])
    assert "abstracts" in str(info.value)


def test_default_sources_need_a_key(world, tmp_path, clock):
    svc = make_service(world, tmp_path, clock)
    with pytest.raises(QueryError) as info:
        svc.count(PLAIN_QUERY)
    assert "litquery keys setup" in str(info.value)


def test_default_sources_are_the_main_databases_with_a_key(world, tmp_path, clock):
    svc = make_service(world, tmp_path, clock, wos_api_key=KEYS["wos_api_key"])
    assert [item["source"] for item in svc.count(PLAIN_QUERY)["results"]] == ["wos"]


def test_a_source_that_cannot_take_the_query_does_not_stop_the_others(service, world):
    result = service.count(QUERY, sources=["scopus", "core"])
    items = by_source(result)
    assert items["scopus"]["hits"] == 60
    assert "wildcards" in items["core"]["error"] and "hits" not in items["core"]
    assert world.calls("core.ac.uk") == []


def test_a_source_that_fails_does_not_stop_the_others(service, world):
    world.fail["api.clarivate.com"] = [httpx.Response(500, text="boom")] * 4
    items = by_source(service.count(PLAIN_QUERY))
    assert "error" in items["wos"] and "hits" not in items["wos"]
    assert items["scopus"]["hits"] == 60 and items["ieee"]["hits"] == 10


def test_count_with_years_and_title_only(service):
    result = service.count(PLAIN_QUERY, sources=["scopus"], fields="title", year_from=2020, year_to=2022)
    native = by_source(result)["scopus"]["native_query"]
    assert native.startswith('TITLE("digital twin" AND warehouse)')
    assert "PUBYEAR > 2019" in native and "PUBYEAR < 2023" in native
    assert result["years"] == "2020-2022"
    assert result["searched_in"] == "title only"


@pytest.mark.parametrize(
    "kwargs",
    [{"fields": "everything"}, {"year_from": 2022, "year_to": 2020}, {"year_from": 12}],
)
def test_count_refuses_bad_settings(service, kwargs):
    with pytest.raises(QueryError):
        service.count(PLAIN_QUERY, **kwargs)


@pytest.mark.parametrize("query", ["digital twin", '"digital twin" AND', "a and b", None, "  "])
def test_count_refuses_a_bad_or_missing_search_string(service, query):
    with pytest.raises(QueryError):
        service.count(query)


def test_native_query_is_sent_unchanged(service, world):
    result = service.count(native={"scopus": "TITLE(conveyor) AND SRCTYPE(j)"}, sources=["scopus"])
    assert by_source(result)["scopus"]["native_query"] == "TITLE(conveyor) AND SRCTYPE(j)"
    assert world.calls("elsevier")[0].url.params["query"] == "TITLE(conveyor) AND SRCTYPE(j)"
    assert result["query"] is None


def test_native_query_for_one_source_next_to_the_neutral_one(service):
    result = service.count(PLAIN_QUERY, sources=["scopus", "wos"], native={"wos": "TI=(conveyor)"})
    items = by_source(result)
    assert items["wos"]["native_query"] == "TI=(conveyor)"
    assert items["scopus"]["native_query"].startswith("TITLE-ABS-KEY(")


def test_native_query_for_a_source_that_is_not_searched_is_mentioned(service):
    result = service.count(PLAIN_QUERY, sources=["scopus"], native={"ieee": "rfid"})
    assert any("ieee" in note and "not used" in note for note in result["warnings"])


def test_native_query_as_plain_text_needs_one_source(service):
    with pytest.raises(QueryError):
        service.count(native="TITLE(conveyor)", sources=["scopus", "wos"])
    result = service.count(native="TITLE(conveyor)", sources=["scopus"])
    assert by_source(result)["scopus"]["native_query"] == "TITLE(conveyor)"


def test_mixed_and_or_without_brackets_gives_a_warning(service):
    result = service.count("twin AND warehouse OR conveyor", sources=["scopus"])
    assert any("brackets" in note for note in result["warnings"])
    assert result["query"] == "(twin AND warehouse) OR conveyor"


# ------------------------------------------------------------------ preview


def test_preview_shows_the_first_records_and_stores_none(service, review):
    result = service.preview(QUERY, source="scopus", n=2, review_dir=review)
    assert result["hits"] == 60
    assert [r["title"] for r in result["records"]] == [w.title(0), w.title(1)]
    assert result["records"][0]["doi"] == w.doi(0)
    assert result["records"][0]["abstract"].startswith("Abstract of work 0")
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 0
    assert count_rows(review, "SELECT COUNT(*) FROM probes") == 1


def test_preview_shows_at_most_25(service):
    assert len(service.preview(QUERY, source="wos", n=400)["records"]) == 25


def test_preview_raises_what_count_would_report(service):
    with pytest.raises(QueryError) as info:
        service.preview(QUERY, source="core")
    assert "wildcards" in str(info.value)


# --------------------------------------------------------------- run_search


def test_run_search_downloads_every_record_of_every_source(service, review):
    result = service.run_search(review, QUERY, label="main")
    runs = by_source(result)
    assert {name: run["status"] for name, run in runs.items()} == {
        "scopus": "complete", "wos": "complete", "ieee": "complete",
    }
    assert {name: run["retrieved"] for name, run in runs.items()} == {"scopus": 60, "wos": 55, "ieee": 10}
    assert {name: run["new_records"] for name, run in runs.items()} == {"scopus": 60, "wos": 55, "ieee": 10}
    assert all(run["hits_reported"] == run["retrieved"] for run in runs.values())
    assert "unfinished_run_ids" not in result
    assert "dedupe" in result["next_step"]
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 125


def test_run_search_keeps_the_original_replies(service, searched, review_dir):
    pages = sorted(str(p.relative_to(review_dir / "raw")).replace("\\", "/") for p in (review_dir / "raw").rglob("*.json"))
    assert pages == [
        "run-0001/page-0001.json", "run-0001/page-0002.json", "run-0001/page-0003.json",
        "run-0002/page-0001.json", "run-0002/page-0002.json",
        "run-0003/page-0001.json",
    ]
    first = json.loads((review_dir / "raw" / "run-0001" / "page-0001.json").read_text(encoding="utf-8"))
    assert first["search-results"]["opensearch:totalResults"] == "60"


def test_scopus_and_ieee_bring_abstracts_and_web_of_science_does_not(service, searched):
    stats = service.status(review_dir=searched)["review"]["by_source"]
    assert stats == {
        "ieee": {"records": 10, "with_abstract": 10},
        "scopus": {"records": 60, "with_abstract": 60},
        "wos": {"records": 55, "with_abstract": 0},
    }


def test_running_the_same_search_again_adds_runs_but_no_records(service, searched):
    result = service.run_search(searched, QUERY, label="again")
    assert [run["run_id"] for run in result["runs"]] == [4, 5, 6]
    assert all(run["new_records"] == 0 for run in result["runs"])
    assert [run["retrieved"] for run in result["runs"]] == [60, 55, 10]
    assert "next_step" not in result
    assert count_rows(searched, "SELECT COUNT(*) FROM records") == 125


def test_a_search_with_too_many_hits_is_refused_before_downloading(service, review):
    runs = by_source(service.run_search(review, QUERY, max_records=50))
    assert runs["scopus"]["status"] == "too_many" and runs["wos"]["status"] == "too_many"
    assert runs["scopus"]["retrieved"] == 0 and runs["scopus"]["hits_reported"] == 60
    assert any("max_records=50" in note for note in runs["scopus"]["warnings"])
    assert runs["ieee"]["status"] == "complete"
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 10


def test_a_source_without_a_key_is_not_run(world, tmp_path, clock, review_dir):
    svc = make_service(world, tmp_path, clock, scopus_api_key=KEYS["scopus_api_key"])
    svc.init_review(str(review_dir))
    runs = by_source(svc.run_search(str(review_dir), QUERY, sources=["scopus", "wos"]))
    assert runs["scopus"]["status"] == "complete"
    assert runs["wos"]["status"] == "not_run"
    assert "wos_api_key" in runs["wos"]["error"]
    assert world.calls("clarivate") == []


def test_a_source_that_cannot_take_the_query_is_not_run(service, review):
    runs = by_source(service.run_search(review, QUERY, sources=["ieee", "core"]))
    assert runs["core"]["status"] == "not_run" and "wildcards" in runs["core"]["error"]
    assert runs["ieee"]["status"] == "complete"


def test_run_search_needs_an_existing_review(service, tmp_path):
    with pytest.raises(ReviewError) as info:
        service.run_search(str(tmp_path / "nowhere"), QUERY)
    assert "init_review" in str(info.value)


def slow(world: World, clock, seconds: float):
    """The same services, but every reply takes this long."""

    def handler(request: httpx.Request) -> httpx.Response:
        clock.now += seconds
        return world(request)

    return handler


def test_time_limit_stops_between_pages_and_resume_finishes(world, tmp_path, clock, review_dir):
    svc = make_service(slow(world, clock, 20), tmp_path, clock, **KEYS)
    review = str(review_dir)
    svc.init_review(review)
    first = svc.run_search(review, QUERY, max_seconds=30)
    runs = by_source(first)
    assert runs["scopus"]["status"] == "partial" and runs["scopus"]["retrieved"] == 50
    assert runs["wos"]["status"] == "queued" and runs["ieee"]["status"] == "queued"
    assert first["unfinished_run_ids"] == [1, 2, 3]
    assert "resume_run_ids=[1, 2, 3]" in first["next_step"]

    second = svc.run_search(review, resume_run_ids=first["unfinished_run_ids"])
    runs = by_source(second)
    assert {name: run["status"] for name, run in runs.items()} == {
        "scopus": "complete", "wos": "complete", "ieee": "complete",
    }
    assert {name: run["retrieved"] for name, run in runs.items()} == {"scopus": 60, "wos": 55, "ieee": 10}
    assert "unfinished_run_ids" not in second
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 125
    assert len(list((review_dir / "raw" / "run-0001").glob("*.json"))) == 3


def test_every_call_makes_progress_even_when_time_is_already_up(world, tmp_path, clock, review_dir):
    svc = make_service(slow(world, clock, 100), tmp_path, clock, **KEYS)
    review = str(review_dir)
    svc.init_review(review)
    result = svc.run_search(review, QUERY, max_seconds=5)
    unfinished = result["unfinished_run_ids"]
    rounds = 1
    while unfinished:
        result = svc.run_search(review, resume_run_ids=unfinished, max_seconds=5)
        unfinished = result.get("unfinished_run_ids", [])
        rounds += 1
        assert rounds < 20
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 125
    assert rounds == 6  # one page per call: 3 Scopus, 2 Web of Science, 1 IEEE


def test_resumed_runs_do_not_count_records_twice(world, tmp_path, clock, review_dir):
    svc = make_service(slow(world, clock, 20), tmp_path, clock, **KEYS)
    review = str(review_dir)
    svc.init_review(review)
    first = svc.run_search(review, QUERY, sources=["scopus"], max_seconds=30)
    second = svc.run_search(review, resume_run_ids=first["unfinished_run_ids"])
    run = second["runs"][0]
    assert run["retrieved"] == 60 and run["new_records"] == 60
    assert count_rows(review, "SELECT COUNT(*) FROM run_records WHERE run_id = 1") == 60
    assert count_rows(review, "SELECT COUNT(DISTINCT rank) FROM run_records WHERE run_id = 1") == 60


def test_rate_limit_leaves_the_run_unfinished_and_resume_completes_it(service, world, review):
    world.fail["api.elsevier.com"] = [httpx.Response(429, json={"error": "slow down"})] * 4
    first = service.run_search(review, QUERY, sources=["scopus"])
    run = first["runs"][0]
    assert run["status"] == "partial" and run["retrieved"] == 0 and run["error"]
    assert first["unfinished_run_ids"] == [1]
    second = service.run_search(review, resume_run_ids=[1])
    assert second["runs"][0]["status"] == "complete" and second["runs"][0]["retrieved"] == 60
    assert "error" not in second["runs"][0]


def test_refused_key_fails_the_run_and_it_can_be_tried_again(world, tmp_path, clock, review_dir):
    svc = make_service(world, tmp_path, clock, scopus_api_key="A-WRONG-KEY-000")
    review = str(review_dir)
    svc.init_review(review)
    first = svc.run_search(review, QUERY, sources=["scopus"])
    run = first["runs"][0]
    assert run["status"] == "failed" and run["retrieved"] == 0
    assert "A-WRONG-KEY-000" not in json.dumps(first)
    assert "unfinished_run_ids" not in first

    svc.keys._backend.values[(SERVICE, "scopus_api_key")] = KEYS["scopus_api_key"]
    second = svc.run_search(review, resume_run_ids=[1])
    assert second["runs"][0]["status"] == "complete" and second["runs"][0]["retrieved"] == 60


def test_losing_the_university_network_mid_download_can_be_continued(world, tmp_path, clock, review_dir):
    seen = {"scopus": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.elsevier.com":
            seen["scopus"] += 1
            if seen["scopus"] == 2:
                world.scopus_complete = False  # the VPN drops after the first page
        return world(request)

    svc = make_service(handler, tmp_path, clock, **KEYS)
    review = str(review_dir)
    svc.init_review(review)
    first = svc.run_search(review, QUERY, sources=["scopus"])
    run = first["runs"][0]
    assert run["status"] == "partial" and run["retrieved"] == 25
    assert "VPN" in run["error"]
    assert first["unfinished_run_ids"] == [1]

    world.scopus_complete = True
    second = svc.run_search(review, resume_run_ids=[1])
    assert second["runs"][0]["status"] == "complete" and second["runs"][0]["retrieved"] == 60
    assert count_rows(review, "SELECT COUNT(*) FROM records WHERE abstract IS NOT NULL") == 60


def test_scopus_without_abstract_access_downloads_without_abstracts_and_says_so(service, world, review):
    world.scopus_complete = False
    run = service.run_search(review, QUERY, sources=["scopus"])["runs"][0]
    assert run["status"] == "complete" and run["retrieved"] == 60
    assert any("abstract" in note.lower() for note in run["warnings"])
    assert count_rows(review, "SELECT COUNT(*) FROM records WHERE abstract IS NOT NULL") == 0


def test_an_unexpected_error_fails_the_run_instead_of_leaving_it_running(service, review, monkeypatch):
    service.count(PLAIN_QUERY, sources=["ieee"])  # the key has now been sent once

    def boom(*args, **kwargs):
        raise RuntimeError(f"surprise near apikey={KEYS['ieee_api_key']}")

    monkeypatch.setattr(service.sources["ieee"], "fetch", boom)
    result = service.run_search(review, QUERY)
    runs = by_source(result)
    assert runs["scopus"]["status"] == "complete" and runs["wos"]["status"] == "complete"
    assert runs["ieee"]["status"] == "failed"
    assert "unexpected problem (RuntimeError)" in runs["ieee"]["error"]
    assert no_key_in(result)
    assert count_rows(review, "SELECT COUNT(*) FROM runs WHERE status = 'running'") == 0


def test_only_search_runs_can_be_resumed(service, searched, tmp_path):
    file = tmp_path / "hand.ris"
    file.write_text(RIS, encoding="utf-8")
    imported = service.import_file(searched, path=str(file))
    with pytest.raises(ReviewError):
        service.run_search(searched, resume_run_ids=[imported["run_id"]])
    with pytest.raises(ReviewError):
        service.run_search(searched, resume_run_ids=[999])


def test_resuming_a_finished_run_changes_nothing(service, searched, world):
    before = len(world.requests)
    result = service.run_search(searched, resume_run_ids=[1, 1])
    assert [run["run_id"] for run in result["runs"]] == [1]
    assert result["runs"][0]["status"] == "complete"
    assert len(world.requests) == before


# ------------------------------------------------------------------- dedupe


def test_dedupe_gives_the_numbers_for_the_flow_diagram(service, searched):
    result = service.dedupe(searched)
    assert result["records"] == 125
    assert result["unique_records"] == w.UNIQUE_WORKS == 85
    assert result["duplicates_removed"] == 40
    assert result["merged_by"] == {"same DOI": 40}
    assert result["by_source"] == {
        "ieee": {"records": 10, "found_only_here": 0},
        "scopus": {"records": 60, "found_only_here": 30},
        "wos": {"records": 55, "found_only_here": 20},
    }
    assert result["possible_duplicates"] == 0
    assert service.status(review_dir=searched)["review"]["unique_records"] == 85


def test_dedupe_takes_decisions_about_pairs(service, searched):
    result = service.dedupe(searched, merge=[[1, 2]], keep_apart=[[3, 4]])
    assert result["decisions_recorded"] == 2
    assert result["merged_by"]["your decision"] == 1
    assert result["unique_records"] == 84


def test_dedupe_refuses_contradicting_decisions_and_changes_nothing(service, searched):
    service.dedupe(searched)
    with pytest.raises(ReviewError):
        service.dedupe(searched, merge=[[1, 2]], keep_apart=[[2, 1]])
    assert service.status(review_dir=searched)["review"]["unique_records"] == 85


# ----------------------------------------------------------- fill_abstracts


def test_fill_abstracts_uses_duplicates_first_and_then_the_open_indexes(service, searched, world):
    service.dedupe(searched)
    result = service.fill_abstracts(searched)
    assert result["missing_before"] == 55
    assert result["filled_from"] == {
        "another record of the same work": 35,
        "semanticscholar": 10,
        "openalex": 5,
        "crossref": 3,
    }
    assert result["filled"] == 53 and result["still_missing"] == 2
    assert result["finished"] is True
    # The 20 works only Web of Science has are asked for by DOI; nothing else is.
    assert len(world.calls("semanticscholar")) == 1
    assert len(world.calls("crossref")) == 5


def test_fill_abstracts_works_before_dedupe_too(service, searched):
    result = service.fill_abstracts(searched)
    assert result["filled_from"]["another record of the same work"] == 35
    assert result["still_missing"] == 2


def test_each_abstract_remembers_where_it_came_from(service, searched):
    service.fill_abstracts(searched)
    store = Store.open(searched)
    try:
        rows = store.db.execute(
            "SELECT abstract_source, COUNT(*) FROM records WHERE source = 'wos' GROUP BY abstract_source"
        ).fetchall()
    finally:
        store.close()
    origins = {row[0]: row[1] for row in rows}
    assert origins == {None: 2, "crossref": 3, "ieee": 5, "openalex": 5, "scopus": 30, "semanticscholar": 10}


def test_fill_abstracts_does_not_ask_twice_for_the_same_doi(service, searched, world):
    service.fill_abstracts(searched)
    before = len(world.requests)
    again = service.fill_abstracts(searched)
    assert again["missing_before"] == 2 and again["filled"] == 0
    assert len(world.requests) == before
    service.fill_abstracts(searched, retry=True)
    assert len(world.requests) > before


def test_fill_abstracts_with_one_provider(service, searched, world):
    result = service.fill_abstracts(searched, providers="crossref")
    assert result["filled_from"] == {"another record of the same work": 35, "crossref": 3}
    assert result["still_missing"] == 17
    assert world.calls("semanticscholar") == [] and world.calls("openalex") == []


def test_fill_abstracts_refuses_an_unknown_provider(service, searched):
    with pytest.raises(QueryError):
        service.fill_abstracts(searched, providers=["scopus"])


def test_fill_abstracts_goes_on_when_one_provider_fails(service, searched, world):
    world.fail["api.semanticscholar.org"] = [httpx.Response(500, text="down")] * 4
    result = service.fill_abstracts(searched)
    assert "semanticscholar" in result["errors"]
    assert result["finished"] is False
    assert result["filled_from"]["openalex"] == 5 and result["filled_from"]["crossref"] == 3
    assert result["dois_still_to_ask"] == 12
    again = service.fill_abstracts(searched)
    assert again["filled_from"] == {"semanticscholar": 10}
    assert again["still_missing"] == 2 and again["finished"] is True


def test_fill_abstracts_stops_at_the_time_limit_and_continues_later(world, tmp_path, clock, review_dir):
    svc = make_service(slow(world, clock, 20), tmp_path, clock, **KEYS)
    review = str(review_dir)
    svc.init_review(review)
    svc.run_search(review, QUERY)
    first = svc.fill_abstracts(review, max_seconds=30)
    assert first["finished"] is False and "time limit" in first["note"]
    rounds = 1
    result = first
    while not result["finished"]:
        result = svc.fill_abstracts(review, max_seconds=30)
        rounds += 1
        assert rounds < 20
    assert result["still_missing"] == 2
    assert count_rows(review, "SELECT COUNT(*) FROM records WHERE abstract IS NULL") == 2


# --------------------------------------------------------------------- find


def test_find_filters_and_pages(service, searched):
    result = service.find(searched, source="ieee", limit=4, offset=8)
    assert result["total"] == 10 and result["showing"] == 2 and result["offset"] == 8
    assert all(r["source"] == "ieee" for r in result["records"])


def test_find_by_text_uses_the_search_syntax(service, searched):
    both = service.find(searched, text='"warehouse conveyors" AND queueing', source="scopus")
    assert both["total"] >= 1
    assert all("warehouse conveyors" in r["title"] and "queueing" in r["title"] for r in both["records"])
    neither = service.find(searched, text='"warehouse conveyors" NOT warehouse')
    assert neither["total"] == 0
    with pytest.raises(QueryError):
        service.find(searched, text="warehouse AND")


def test_find_short_and_full_records(service, searched):
    short = service.find(searched, ids=[1])["records"][0]
    full = service.find(searched, ids=[1], full=True)["records"][0]
    assert "keywords" not in short and "source_id" not in short
    assert full["keywords"] == ["Simulation", "Digital twin"]
    assert full["source_id"] and full["is_primary"] is True


def test_find_limits_how_much_comes_back(service, searched):
    assert service.find(searched, limit=500)["showing"] == 50
    assert service.find(searched, limit=500, full=True)["showing"] == 20


def test_find_unique_only_warns_until_duplicates_are_removed(service, searched):
    before = service.find(searched, unique_only=True)
    assert "run dedupe first" in before["note"]
    service.dedupe(searched)
    after = service.find(searched, unique_only=True)
    assert "note" not in after and after["total"] == 85


def test_find_by_run_and_alias(service, searched):
    assert service.find(searched, run_id=3)["total"] == 10
    assert service.find(searched, source="Web_Of_Science")["total"] == 55


# ------------------------------------------------------------------- export


def read_csv(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def test_export_unique_removes_duplicates_first(service, searched, review_dir):
    result = service.export(searched, fmt="csv")
    assert result["records"] == 85 and result["scope"] == "unique"
    assert "Duplicates were removed first (40 of 125 records)" in result["note"]
    assert result["without_abstract"] == 20
    path = review_dir / "exports" / result["file"].replace("\\", "/").rsplit("/", 1)[1]
    assert path.is_file() and path.name.startswith("demo-review-unique-") and path.suffix == ".csv"
    assert len(read_csv(path)) == 85


def test_export_fills_gaps_from_duplicates(service, searched):
    service.dedupe(searched)
    service.fill_abstracts(searched)
    result = service.export(searched, fmt="csv", filename="filled")
    assert "note" not in result
    assert result["file"].endswith("filled.csv")
    assert result["without_abstract"] == 2


@pytest.mark.parametrize("fmt, ext, marker", [("ris", ".ris", "TY  - "), ("bibtex", ".bib", "@"), ("bib", ".bib", "@")])
def test_export_formats(service, searched, fmt, ext, marker):
    result = service.export(searched, fmt=fmt, scope="all")
    assert result["records"] == 125
    assert result["file"].endswith(ext)
    text = open(result["file"], encoding="utf-8").read()
    assert text.count(marker) >= 125


@pytest.mark.parametrize("scope", [3, "3", "run 3", "run:3"])
def test_export_one_run(service, searched, scope):
    result = service.export(searched, fmt="csv", scope=scope)
    assert result["records"] == 10 and result["scope"] == "run 3"


def test_export_file_name_cannot_leave_the_exports_folder(service, searched, review_dir):
    result = service.export(searched, fmt="csv", scope="all", filename="..\\..\\outside")
    assert (review_dir / "exports" / "outside.csv").is_file()
    assert not (review_dir.parent / "outside.csv").exists()
    assert result["file"] == str(review_dir / "exports" / "outside.csv")


@pytest.mark.parametrize("kwargs", [{"fmt": "docx"}, {"scope": "some"}, {"scope": 99}])
def test_export_refuses_what_it_does_not_know(service, searched, kwargs):
    with pytest.raises(ReviewError):
        service.export(searched, **kwargs)


def test_export_of_an_empty_review_is_refused(service, review):
    with pytest.raises(ReviewError) as info:
        service.export(review)
    assert "no records" in str(info.value)


def test_export_to_a_file_that_cannot_be_written_says_what_to_do(service, searched, review_dir):
    (review_dir / "exports" / "taken.csv").mkdir()
    with pytest.raises(ReviewError) as info:
        service.export(searched, fmt="csv", scope="all", filename="taken")
    assert "close it there" in str(info.value)


# -------------------------------------------------------------- import_file


@pytest.fixture
def ris_file(tmp_path):
    path = tmp_path / "acm-export.ris"
    path.write_text(RIS, encoding="utf-8")
    return path


def test_import_file_adds_records_as_a_logged_run(service, searched, ris_file):
    result = service.import_file(
        searched, path=str(ris_file), source_name="ACM", query="[Title: warehouse]", searched_on="2026-12-01"
    )
    assert result["source"] == "acm" and result["format"] == "ris"
    assert result["records_in_file"] == 2 and result["stored"] == 2 and result["new_records"] == 2
    assert result["with_doi"] == 1 and result["with_abstract"] == 1
    assert "reminder" not in result
    entry = service.search_log(searched)["runs"][-1]
    assert entry["kind"] == "import" and entry["query"] == "[Title: warehouse]"
    assert entry["settings"]["searched_on"] == "2026-12-01" and len(entry["settings"]["sha256"]) == 64


def test_importing_the_same_file_twice_adds_nothing(service, review, ris_file):
    service.import_file(review, path=str(ris_file), source_name="acm")
    again = service.import_file(review, path=str(ris_file), source_name="acm")
    assert again["new_records"] == 0 and again["stored"] == 2
    assert "reminder" in again
    assert count_rows(review, "SELECT COUNT(*) FROM records") == 2


def test_imported_file_is_kept_apart_from_api_records_of_the_same_database(service, review, ris_file):
    assert service.import_file(review, path=str(ris_file), source_name="Scopus")["source"] == "scopus_file"


@pytest.mark.parametrize("path", [None, "", "relative.ris"])
def test_import_needs_an_absolute_path(service, review, path):
    with pytest.raises(ReviewError):
        service.import_file(review, path=path)


def test_import_of_a_missing_or_unreadable_file(service, review, tmp_path):
    with pytest.raises(ReviewError):
        service.import_file(review, path=str(tmp_path / "missing.ris"))
    odd = tmp_path / "notes.txt"
    odd.write_text("just some notes, not a reference file", encoding="utf-8")
    with pytest.raises(ImportFormatError):
        service.import_file(review, path=str(odd))
    assert count_rows(review, "SELECT COUNT(*) FROM runs") == 0


# --------------------------------------------------------------- search_log


def test_search_log_lists_every_run_with_the_query_sent(service, searched):
    log = service.search_log(searched)
    assert log["review"] == "Demo review"
    assert [(e["run_id"], e["source"], e["kind"], e["status"]) for e in log["runs"]] == [
        (1, "scopus", "search", "complete"), (2, "wos", "search", "complete"), (3, "ieee", "search", "complete"),
    ]
    first = log["runs"][0]
    assert first["query"] == QUERY and first["label"] == "main"
    assert first["native_query"] == 'TITLE-ABS-KEY(("digital twin" OR simulat*) AND warehouse)'
    assert first["hits_reported"] == 60 and first["retrieved"] == 60 and first["new_records"] == 60
    assert first["settings"]["fields"] == "tak" and first["settings"]["max_records"] == 5000
    assert log["totals"]["records"] == 125 and log["totals"]["unique_records"] is None
    assert "run dedupe" in log["note"]


def test_search_log_can_include_the_counts_tried(service, review):
    service.count(QUERY, review_dir=review)
    service.count(PLAIN_QUERY, sources=["scopus"], review_dir=review)
    tried = service.search_log(review, include_counts=True)["counts_tried"]
    assert [(t["source"], t["hits"]) for t in tried] == [("scopus", 60), ("wos", 55), ("ieee", 10), ("scopus", 60)]
    assert "counts_tried" not in service.search_log(review)


def test_search_log_files_for_the_methods_section(service, searched, review_dir):
    service.count(QUERY, review_dir=searched)
    service.dedupe(searched)
    log = service.search_log(searched, write_files=True)
    md, table = review_dir / "exports" / "search-log.md", review_dir / "exports" / "search-log.csv"
    assert log["files"] == [str(md), str(table)]
    text = md.read_text(encoding="utf-8")
    assert "# Search log: Demo review" in text
    assert "After removing duplicates: 85 (40 removed" in text
    assert 'TITLE-ABS-KEY(("digital twin" OR simulat*) AND warehouse)' in text
    assert "| Web of Science | 55 | 0 |" in text
    assert "## Counts tried while developing the search string" in text
    rows = read_csv(table)
    assert [row["source"] for row in rows] == ["Scopus", "Web of Science", "IEEE Xplore"]
    assert rows[0]["search_string"] == QUERY and rows[0]["retrieved"] == "60"


# ----------------------------------------------------------------- snowball


def test_snowball_follows_references_and_citations(service, searched, world):
    result = service.snowball(searched, seeds=[1, "10.2000/seed.x", "10.9999/unknown"], label="chase")
    assert result["status"] == "complete"
    by_seed = {item["seed"]: item for item in result["seeds"]}
    assert by_seed["1"]["backward"] == 2 and by_seed["1"]["forward"] == 1
    assert by_seed["1"]["backward_without_record"] == 1
    assert by_seed["10.2000/seed.x"]["title"] == "A seed paper fetched by DOI"
    assert by_seed["10.9999/unknown"]["status"] == "Semantic Scholar does not know this DOI"
    # Three neighbours shared by both seeds, plus the seed that was not in the review yet.
    assert result["records_found"] == 4 and result["new_records"] == 4
    assert count_rows(searched, "SELECT COUNT(*) FROM records WHERE source = 'semanticscholar'") == 4
    assert count_rows(searched, "SELECT COUNT(*) FROM citations") == 6
    entry = service.search_log(searched)["runs"][-1]
    assert entry["kind"] == "snowball" and entry["label"] == "chase" and entry["new_records"] == 4


def test_snowball_one_direction(service, searched):
    result = service.snowball(searched, seeds=1, direction="forward")
    assert result["seeds"][0] == {
        "seed": "1", "record_id": 1, "title": w.title(0), "status": "done", "forward": 1,
    }
    assert result["new_records"] == 1


@pytest.mark.parametrize("kwargs", [{"seeds": []}, {"seeds": None}, {"seeds": [1], "direction": "sideways"}])
def test_snowball_refuses_bad_input(service, searched, kwargs):
    with pytest.raises(QueryError):
        service.snowball(searched, **kwargs)


def test_snowball_reports_seeds_it_cannot_use(service, searched):
    result = service.snowball(searched, seeds=[9999, "not a doi"])
    assert [item["status"] for item in result["seeds"]] == [
        "there is no record with this id", "not a record id and not a DOI",
    ]
    assert result["records_found"] == 0


# ------------------------------------------------------------------ secrets


def test_no_key_value_is_returned_or_written_anywhere(service, review, review_dir, tmp_path, ris_file):
    results = [
        service.status(check=True, review_dir=review),
        service.count(QUERY, review_dir=review),
        service.preview(QUERY, source="ieee", review_dir=review),
        service.run_search(review, QUERY, label="main"),
        service.dedupe(review),
        service.fill_abstracts(review),
        service.snowball(review, seeds=[1]),
        service.import_file(review, path=str(ris_file)),
        service.find(review, text="warehouse", full=True),
        service.export(review, fmt="ris"),
        service.export(review, fmt="csv", scope="all"),
        service.search_log(review, write_files=True, include_counts=True),
    ]
    assert all(no_key_in(result) for result in results)
    service.close()
    secrets = [value.encode() for value in KEYS.values()]
    checked = 0
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            checked += 1
            assert not any(secret in data for secret in secrets), f"a key value was written to {path}"
    assert checked > 10
    assert (tmp_path / "calls.json").is_file()


def test_a_key_echoed_by_a_service_is_not_kept_in_the_raw_replies(world, tmp_path, clock, review_dir):
    def echoing(request: httpx.Request) -> httpx.Response:
        response = world(request)
        if request.url.host == "ieeexploreapi.ieee.org" and response.status_code == 200:
            body = response.json()
            body["echo"] = str(request.url)  # a service that repeats the request, key included
            return httpx.Response(200, json=body)
        return response

    svc = make_service(echoing, tmp_path, clock, **KEYS)
    review = str(review_dir)
    svc.init_review(review)
    svc.run_search(review, QUERY, sources=["ieee"])
    raw = (review_dir / "raw" / "run-0001" / "page-0001.json").read_text(encoding="utf-8")
    assert "echo" in raw
    assert KEYS["ieee_api_key"] not in raw
