from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import litquery.cli as cli
from helpers import FakeKeyring, make_http
from litquery import __version__
from litquery.keys import KEYS as KEY_INFO
from litquery.keys import SERVICE, KeyStore
from litquery.service import Service
from world import KEYS, World

RIS = """\
TY  - JOUR
TI  - A hand exported study of conveyor simulation in Estonia
AU  - Tamm, Kadri
PY  - 2022
DO  - 10.5555/hand.001
AB  - We simulate conveyors by hand.
ER  -

TY  - CONF
TI  - Another hand exported paper on airport gate scheduling
AU  - Kask, Mart
PY  - 2021
DO  - 10.5555/hand.002
ER  -
"""


class Terminal:
    """Stands in for sys.stdin."""

    def __init__(self, tty: bool):
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


@pytest.fixture
def world():
    return World()


@pytest.fixture
def keyring():
    return FakeKeyring({(SERVICE, name): value for name, value in KEYS.items()})


@pytest.fixture
def services(monkeypatch, tmp_path, clock, world, keyring):
    """Point the command line at the pretend world and the fake credential store.

    Returns a list that collects every Service the commands build.
    """
    built: list[Service] = []

    def make_store() -> KeyStore:
        return KeyStore(backend=keyring, environ={})

    def make_service(keys: KeyStore | None = None) -> Service:
        svc = Service(http=make_http(world, tmp_path, clock), keys=keys or make_store(), clock=clock)
        built.append(svc)
        return svc

    monkeypatch.setattr("litquery.cli.KeyStore", make_store)
    monkeypatch.setattr("litquery.cli.Service", make_service)
    return built


def run(capsys, *argv: str, secrets: tuple[str, ...] = ()) -> tuple[int, str, str]:
    """Run the command line; no key value may ever show up in its output."""
    code = cli.main([str(a) for a in argv])
    out, err = capsys.readouterr()
    for value in (*KEYS.values(), *secrets):
        assert value not in out
        assert value not in err
    return code, out, err


def run_json(capsys, *argv: str) -> dict:
    code, out, err = run(capsys, *argv)
    assert code == 0, err
    return json.loads(out)


@pytest.fixture
def review(tmp_path, services, capsys) -> Path:
    path = tmp_path / "review"
    run_json(capsys, "init", path, "--name", "Conveyor review")
    return path


@pytest.fixture
def searched(review, capsys) -> Path:
    run_json(capsys, "run", "simulation", "--review", review)
    return review


@pytest.fixture
def deduped(searched, capsys) -> Path:
    run_json(capsys, "dedupe", "--review", searched)
    return searched


# ------------------------------------------------------------ basics


def test_version_prints_the_package_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"litquery {__version__}"


def test_no_command_prints_help_and_returns_2(capsys):
    code, out, _ = run(capsys)
    assert code == 2
    assert "usage: litquery" in out
    assert "fill-abstracts" in out


def test_keys_without_action_prints_its_help_and_returns_2(services, capsys):
    code, out, _ = run(capsys, "keys")
    assert code == 2
    assert "setup" in out and "delete" in out


def test_init_creates_the_review_folder_and_prints_json(tmp_path, services, capsys):
    folder = tmp_path / "new review"
    data = run_json(capsys, "init", folder, "--name", "My review")
    assert data["created"] is True
    assert data["name"] == "My review"
    assert data["records"] == 0
    assert (folder / "litquery.sqlite").is_file()
    assert (folder / "raw").is_dir() and (folder / "exports").is_dir()
    assert data["exports"] == str(folder.resolve() / "exports")


def test_init_twice_reports_the_existing_review(tmp_path, services, capsys):
    run_json(capsys, "init", tmp_path / "r")
    data = run_json(capsys, "init", tmp_path / "r")
    assert data["created"] is False


def test_init_resolves_a_relative_folder_against_the_current_one(tmp_path, services, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = run_json(capsys, "init", "relative")
    assert data["folder"] == str(tmp_path.resolve() / "relative")


# --------------------------------------------------------- round trip


def test_count_reports_hits_per_main_database(services, capsys):
    data = run_json(capsys, "count", "simulation")
    hits = {item["source"]: item["hits"] for item in data["results"]}
    assert hits == {"scopus": 60, "wos": 55, "ieee": 10}
    assert data["query"] == "simulation"
    assert data["logged_in_review"] is False


def test_count_with_review_logs_the_probe(review, capsys):
    data = run_json(capsys, "count", "simulation", "-s", "scopus", "--from", "2020", "--review", review)
    assert data["logged_in_review"] is True
    assert data["years"] == "from 2020"
    log = run_json(capsys, "log", "--counts", "--review", review)
    assert [(c["source"], c["hits"]) for c in log["counts_tried"]] == [("scopus", 60)]


def test_preview_shows_n_records_from_one_source(services, capsys):
    data = run_json(capsys, "preview", "simulation", "-s", "ieee", "-n", "3")
    assert data["source"] == "ieee"
    assert data["hits"] == 10
    assert len(data["records"]) == 3
    assert all(r["doi"].startswith("10.1000/work.") for r in data["records"])


def test_preview_requires_a_source(services, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["preview", "simulation"])
    assert exc.value.code == 2
    assert "--source" in capsys.readouterr().err


def test_run_downloads_every_record_into_the_review(review, capsys):
    data = run_json(capsys, "run", "simulation", "--label", "final", "--review", review)
    runs = {r["source"]: r for r in data["runs"]}
    assert {s: r["retrieved"] for s, r in runs.items()} == {"scopus": 60, "wos": 55, "ieee": 10}
    assert all(r["status"] == "complete" and r["label"] == "final" for r in runs.values())
    assert "unfinished_run_ids" not in data
    assert len(list((review / "raw").glob("run-*/page-*.json"))) >= 3


def test_run_with_one_source_only(review, capsys):
    data = run_json(capsys, "run", "simulation", "-s", "wos", "--review", review)
    assert [(r["source"], r["new_records"]) for r in data["runs"]] == [("wos", 55)]


def test_run_refuses_more_hits_than_max_records(review, capsys):
    data = run_json(capsys, "run", "simulation", "-s", "scopus", "--max-records", "10", "--review", review)
    run_ = data["runs"][0]
    assert run_["status"] == "too_many"
    assert run_["retrieved"] == 0


def test_run_stops_at_max_seconds_and_resume_finishes_it(review, capsys, clock, world, monkeypatch):
    # Each request to the pretend services takes ten seconds on the test clock.
    def slow(request):
        clock.now += 10
        return world(request)

    monkeypatch.setattr("litquery.cli.Service", _service_with_handler(slow, review.parent, clock))
    data = run_json(capsys, "run", "simulation", "-s", "scopus", "--max-seconds", "5", "--review", review)
    assert data["unfinished_run_ids"] == [1]
    assert data["runs"][0]["status"] == "partial"
    assert 0 < data["runs"][0]["retrieved"] < 60

    data = run_json(capsys, "run", "--resume", "1", "--review", review)
    assert data["runs"][0]["status"] == "complete"
    assert data["runs"][0]["retrieved"] == 60
    assert "unfinished_run_ids" not in data


def _service_with_handler(handler, tmp_path, clock):
    keyring = FakeKeyring({(SERVICE, n): v for n, v in KEYS.items()})

    def factory(keys=None):
        return Service(
            http=make_http(handler, tmp_path, clock),
            keys=keys or KeyStore(backend=keyring, environ={}),
            clock=clock,
        )

    return factory


def test_resume_of_an_unknown_run_is_an_error(review, capsys):
    code, _, err = run(capsys, "run", "--resume", "99", "--review", review)
    assert code == 1
    assert err.startswith("Error: ")


def test_dedupe_finds_85_unique_works(searched, capsys):
    data = run_json(capsys, "dedupe", "--review", searched)
    assert data["records"] == 125
    assert data["unique_records"] == 85
    assert data["duplicates_removed"] == 40


def test_dedupe_keep_apart_and_merge_are_passed_as_pairs(searched, capsys):
    # Records 31 (Scopus) and 61 (Web of Science) are both work 30; 1 and 2 are different works.
    data = run_json(capsys, "dedupe", "--keep-apart", "31,61", "--review", searched)
    assert data["decisions_recorded"] == 1
    assert data["unique_records"] == 86
    data = run_json(capsys, "dedupe", "--merge", "1 2", "--review", searched)
    assert data["unique_records"] == 85
    assert data["merged_by"]["your decision"] == 1


@pytest.mark.parametrize("value", ["1", "1,2,3", "1,x", "a,b", ""])
def test_malformed_pair_exits_with_a_message(searched, capsys, value):
    with pytest.raises(SystemExit) as exc:
        cli.main(["dedupe", "--merge", value, "--review", str(searched)])
    assert "is not a pair of record ids" in str(exc.value.code)


def test_malformed_keep_apart_pair_exits_with_a_message(searched, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["dedupe", "--keep-apart", "7;8;9", "--review", str(searched)])
    assert "'7;8;9' is not a pair" in str(exc.value.code)


def test_dedupe_pair_of_unknown_records_is_an_error(searched, capsys):
    code, _, err = run(capsys, "dedupe", "--merge", "1,9999", "--review", searched)
    assert code == 1
    assert "[1, 9999] is not a pair of two different records" in err


def test_fill_abstracts_fills_all_but_the_two_nobody_knows(deduped, capsys):
    data = run_json(capsys, "fill-abstracts", "--review", deduped)
    assert data["missing_before"] == 55
    assert data["filled"] == 53
    assert data["still_missing"] == 2
    assert data["filled_from"] == {
        "another record of the same work": 35, "semanticscholar": 10, "openalex": 5, "crossref": 3,
    }


def test_fill_abstracts_with_chosen_providers(deduped, capsys):
    data = run_json(capsys, "fill-abstracts", "--providers", "crossref", "--review", deduped)
    assert data["filled_from"].get("crossref") == 3
    assert "semanticscholar" not in data["filled_from"]


def test_find_by_text_unique_and_ids(deduped, capsys):
    # Works 0, 11, 22, ... 77 are about warehouse conveyors: 8 works, 12 records.
    data = run_json(capsys, "find", '"warehouse conveyors"', "--review", deduped)
    assert data["total"] == 12
    data = run_json(capsys, "find", '"warehouse conveyors"', "--unique", "--review", deduped)
    assert data["total"] == 8
    data = run_json(capsys, "find", "--ids", "31", "61", "--full", "--review", deduped)
    assert sorted(r["id"] for r in data["records"]) == [31, 61]
    assert {r["doi"] for r in data["records"]} == {"10.1000/work.030"}


def test_find_filters_by_source_abstract_and_limit(deduped, capsys):
    data = run_json(capsys, "find", "--source", "wos", "--limit", "5", "--review", deduped)
    assert data["total"] == 55
    assert data["showing"] == 5
    data = run_json(capsys, "find", "--without-abstract", "--review", deduped)
    assert data["total"] == 55  # Web of Science never sends abstracts
    data = run_json(capsys, "find", "--with-abstract", "--source", "ieee", "--review", deduped)
    assert data["total"] == 10


def test_find_refuses_both_abstract_filters_at_once(deduped, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["find", "--with-abstract", "--without-abstract", "--review", str(deduped)])
    assert exc.value.code == 2


def test_find_unique_before_dedupe_says_so(searched, capsys):
    data = run_json(capsys, "find", "--unique", "--review", searched)
    assert "run dedupe first" in data["note"]


def test_export_writes_one_ris_record_per_work(deduped, capsys):
    data = run_json(capsys, "export", "--filename", "final", "--review", deduped)
    path = Path(data["file"])
    assert path == deduped.resolve() / "exports" / "final.ris"
    assert data["records"] == 85
    text = path.read_text(encoding="utf-8-sig")
    assert text.count("TY  - ") == 85
    assert "10.1000/work.084" in text


def test_export_csv_of_one_run(deduped, capsys):
    data = run_json(capsys, "export", "--format", "csv", "--scope", "3", "--review", deduped)
    assert data["scope"] == "run 3"
    assert data["records"] == 10
    assert Path(data["file"]).suffix == ".csv"
    assert Path(data["file"]).is_file()


def test_export_dedupes_first_when_needed(searched, capsys):
    data = run_json(capsys, "export", "--format", "bibtex", "--review", searched)
    assert data["records"] == 85
    assert "Duplicates were removed first (40 of 125 records)" in data["note"]


def test_log_write_produces_markdown_and_csv(deduped, capsys):
    data = run_json(capsys, "log", "--write", "--review", deduped)
    assert data["review"] == "Conveyor review"
    assert [(r["source"], r["retrieved"]) for r in data["runs"]] == [("scopus", 60), ("wos", 55), ("ieee", 10)]
    assert data["totals"]["unique_records"] == 85
    md, csv_file = (Path(p) for p in data["files"])
    assert md.name == "search-log.md" and csv_file.name == "search-log.csv"
    assert "# Search log: Conveyor review" in md.read_text(encoding="utf-8")
    assert len(csv_file.read_text(encoding="utf-8-sig").strip().splitlines()) == 4


def test_import_adds_a_ris_file_once(review, tmp_path, capsys):
    file = tmp_path / "acm.ris"
    file.write_text(RIS, encoding="utf-8")
    data = run_json(
        capsys, "import", file, "--source-name", "ACM", "--query", "conveyor*",
        "--searched-on", "2026-12-01", "--review", review,
    )
    assert data["source"] == "acm"
    assert data["format"] == "ris"
    assert (data["records_in_file"], data["stored"], data["new_records"]) == (2, 2, 2)
    assert data["with_doi"] == 2 and data["with_abstract"] == 1
    assert "reminder" not in data

    again = run_json(capsys, "import", file, "--source-name", "acm", "--review", review)
    assert again["new_records"] == 0
    assert "reminder" in again  # no search string was given this time


def test_import_of_a_relative_path_is_resolved(review, tmp_path, capsys, monkeypatch):
    (tmp_path / "list.ris").write_text(RIS, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    data = run_json(capsys, "import", "list.ris", "--review", review)
    assert data["records_in_file"] == 2


def test_import_of_a_missing_file_is_an_error(review, tmp_path, capsys):
    code, _, err = run(capsys, "import", tmp_path / "nothing.ris", "--review", review)
    assert code == 1
    assert "There is no file at" in err


def test_snowball_follows_references_of_a_record(searched, capsys):
    data = run_json(capsys, "snowball", "1", "--direction", "backward", "--label", "chase", "--review", searched)
    seed = data["seeds"][0]
    assert seed["record_id"] == 1
    assert seed["backward"] == 2
    assert "forward" not in seed
    assert data["status"] == "complete"
    log = run_json(capsys, "log", "--review", searched)
    assert log["runs"][-1]["kind"] == "snowball"
    assert log["runs"][-1]["label"] == "chase"


# ------------------------------------------------------ --native


def test_native_query_is_sent_unchanged(services, capsys, world):
    data = run_json(capsys, "count", "-s", "scopus", "--native", "scopus=TITLE(conveyor) AND PUBYEAR > 2020")
    assert data["results"][0]["native_query"].startswith("TITLE(conveyor) AND PUBYEAR > 2020")
    assert data["results"][0]["hits"] == 60
    sent = world.calls("elsevier")[-1].url.params["query"]
    assert sent.startswith("TITLE(conveyor) AND PUBYEAR > 2020")


def test_native_can_be_repeated_and_splits_at_the_first_equals_sign(services, capsys):
    data = run_json(
        capsys, "count", "-s", "scopus,wos", "--native", "scopus=TITLE(a=b)", "--native", " wos = TS=(rfid) ",
    )
    sent = {r["source"]: r["native_query"] for r in data["results"]}
    assert sent["scopus"].startswith("TITLE(a=b)")
    assert sent["wos"].startswith("TS=(rfid)")


@pytest.mark.parametrize("value", ["scopus", "=TITLE(x)", "scopus=", "  =  "])
def test_malformed_native_exits_with_a_message(services, capsys, value):
    with pytest.raises(SystemExit) as exc:
        cli.main(["count", "-s", "scopus", "--native", value])
    assert "--native takes SOURCE=QUERY" in str(exc.value.code)


def test_native_for_an_unknown_source_is_an_error(services, capsys):
    code, _, err = run(capsys, "count", "-s", "scopus", "--native", "nosuch=x")
    assert code == 1
    assert "Unknown source 'nosuch' in native" in err


# ------------------------------------------- which review folder


def _review_name(capsys) -> str | None:
    data = run_json(capsys, "status", "--json")
    return data.get("review", {}).get("name")


@pytest.fixture
def two_reviews(tmp_path, services, capsys):
    run_json(capsys, "init", tmp_path / "a", "--name", "A")
    run_json(capsys, "init", tmp_path / "b", "--name", "B")
    return tmp_path / "a", tmp_path / "b"


def test_review_option_wins_over_environment_and_current_folder(two_reviews, capsys, monkeypatch, tmp_path):
    a, b = two_reviews
    monkeypatch.setenv("LITQUERY_REVIEW_DIR", str(a))
    monkeypatch.chdir(a)
    data = run_json(capsys, "status", "--json", "--review", b)
    assert data["review"]["name"] == "B"


def test_environment_variable_wins_over_current_folder(two_reviews, capsys, monkeypatch):
    a, b = two_reviews
    monkeypatch.setenv("LITQUERY_REVIEW_DIR", str(a))
    monkeypatch.chdir(b)
    assert _review_name(capsys) == "A"


def test_current_folder_is_used_when_it_holds_a_review(two_reviews, capsys, monkeypatch):
    _, b = two_reviews
    monkeypatch.chdir(b)
    assert _review_name(capsys) == "B"
    data = run_json(capsys, "run", "simulation", "-s", "ieee")
    assert data["runs"][0]["new_records"] == 10
    assert run_json(capsys, "find", "--review", b)["total"] == 10


def test_no_review_anywhere_means_none_is_used(tmp_path, services, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert _review_name(capsys) is None
    code, _, err = run(capsys, "find")
    assert code == 1
    assert "Error: No review folder given" in err


def test_relative_review_option_is_resolved(two_reviews, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    data = run_json(capsys, "status", "--json", "-r", "a")
    assert data["review"]["name"] == "A"


# ------------------------------------------------------------ keys


def test_keys_list_shows_names_and_state_never_values(services, capsys, keyring):
    code, out, _ = run(capsys, "keys", "list")
    assert code == 0
    assert "Key values are never shown." in out
    lines = {line.split()[0]: line for line in out.splitlines() if line.startswith("  ")}
    assert set(lines) == set(KEY_INFO)
    assert "stored (credential store)" in lines["scopus_api_key"]
    assert "not stored" in lines["core_api_key"]


def test_keys_set_without_a_terminal_stores_nothing(services, capsys, keyring, monkeypatch):
    keyring.values.clear()
    monkeypatch.setattr("sys.stdin", Terminal(False))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": pytest.fail("must not prompt"))
    code, out, err = run(capsys, "keys", "set", "scopus_api_key")
    assert code == 1
    assert "needs an interactive terminal" in err
    assert keyring.values == {}


def test_keys_set_without_stdin_at_all_stores_nothing(services, capsys, keyring, monkeypatch):
    keyring.values.clear()
    monkeypatch.setattr("sys.stdin", None)
    code, _, err = run(capsys, "keys", "set", "wos_api_key")
    assert code == 1
    assert keyring.values == {}


def test_keys_set_stores_the_hidden_value(services, capsys, keyring, monkeypatch):
    secret = "TYPED-SECRET-VALUE-42"
    monkeypatch.setattr("sys.stdin", Terminal(True))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": f"  {secret}  ")
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("a secret must not be echoed"))
    code, out, _ = run(capsys, "keys", "set", "core_api_key", secrets=(secret,))
    assert code == 0
    assert "stored" in out
    assert keyring.values[(SERVICE, "core_api_key")] == secret


def test_keys_set_with_empty_input_changes_nothing(services, capsys, keyring, monkeypatch):
    before = dict(keyring.values)
    monkeypatch.setattr("sys.stdin", Terminal(True))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "   ")
    code, out, _ = run(capsys, "keys", "set", "scopus_api_key")
    assert code == 0
    assert "nothing changed" in out
    assert keyring.values == before


def test_keys_set_contact_email_is_asked_with_visible_input(services, capsys, keyring, monkeypatch):
    monkeypatch.setattr("sys.stdin", Terminal(True))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": pytest.fail("the email is not secret"))
    monkeypatch.setattr("builtins.input", lambda prompt="": "someone@example.org")
    code, out, _ = run(capsys, "keys", "set", "contact_email")
    assert code == 0
    assert keyring.values[(SERVICE, "contact_email")] == "someone@example.org"


def test_keys_set_unknown_name_is_an_argparse_error(services, capsys, keyring):
    before = dict(keyring.values)
    with pytest.raises(SystemExit) as exc:
        cli.main(["keys", "set", "github_token"])
    assert exc.value.code == 2
    assert "invalid choice: 'github_token'" in capsys.readouterr().err
    assert keyring.values == before


def test_keys_delete_removes_a_stored_key(services, capsys, keyring):
    code, out, _ = run(capsys, "keys", "delete", "ieee_api_key")
    assert (code, out.strip()) == (0, "removed")
    assert (SERVICE, "ieee_api_key") not in keyring.values
    code, out, _ = run(capsys, "keys", "delete", "ieee_api_key")
    assert (code, out.strip()) == (0, "there was nothing stored under this name")


def test_keys_delete_unknown_name_is_an_argparse_error(services, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["keys", "delete", "nope"])
    assert exc.value.code == 2


def _answer_setup(monkeypatch, secret_answers: dict[str, str], email: str = ""):
    """Answer the setup prompts in the order of KEYS: hidden ones by getpass, the email by input."""
    hidden = iter([secret_answers.get(info.name, "") for info in KEY_INFO.values() if info.secret])
    monkeypatch.setattr("sys.stdin", Terminal(True))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(hidden))
    monkeypatch.setattr("builtins.input", lambda prompt="": email)


def test_keys_setup_no_check_stores_what_was_typed(services, capsys, keyring, monkeypatch):
    keyring.values.clear()
    typed = {"scopus_api_key": "SETUP-SCOPUS-AAA", "core_api_key": "SETUP-CORE-BBB"}
    _answer_setup(monkeypatch, typed, email="me@example.org")
    code, out, _ = run(capsys, "keys", "setup", "--no-check", secrets=tuple(typed.values()))
    assert code == 0
    assert "3 value(s) stored." in out
    assert out.count("  skipped") == len(KEY_INFO) - 3
    assert "litquery status --check" in out
    assert keyring.values == {
        (SERVICE, "scopus_api_key"): "SETUP-SCOPUS-AAA",
        (SERVICE, "core_api_key"): "SETUP-CORE-BBB",
        (SERVICE, "contact_email"): "me@example.org",
    }
    assert services == []  # nothing was contacted


def test_keys_setup_checks_the_new_keys_and_prints_the_status_table(services, capsys, keyring, monkeypatch, world):
    keyring.values.clear()
    _answer_setup(monkeypatch, dict(KEYS))
    code, out, _ = run(capsys, "keys", "setup")
    assert code == 0
    assert "3 value(s) stored." in out
    assert "Checking each service" in out
    assert "Keys (values are never shown)" in out
    assert "OK: the key works and abstracts are available" in out
    assert "FAILED" not in out.split("Sources", 1)[1].split("Semantic Scholar", 1)[0]
    assert world.calls("elsevier") and world.calls("clarivate") and world.calls("ieee")


def test_keys_setup_without_a_terminal_stores_nothing(services, capsys, keyring, monkeypatch):
    keyring.values.clear()
    monkeypatch.setattr("sys.stdin", Terminal(False))
    code, _, err = run(capsys, "keys", "setup")
    assert code == 1
    assert "interactive terminal" in err
    assert keyring.values == {}


def test_keys_setup_keeps_stored_keys_when_enter_is_pressed(services, capsys, keyring, monkeypatch):
    before = dict(keyring.values)
    _answer_setup(monkeypatch, {})
    code, out, _ = run(capsys, "keys", "setup", "--no-check")
    assert code == 0
    assert "0 value(s) stored." in out
    assert out.count("now: stored (credential store)") == 3
    assert keyring.values == before


# ---------------------------------------------------------- status


def test_status_text_lists_keys_sources_and_review(deduped, capsys):
    code, out, _ = run(capsys, "status", "--review", deduped)
    assert code == 0
    assert out.startswith(f"litquery {__version__}")
    lines = out.splitlines()
    assert any(line.split()[:3] == ["scopus_api_key", "stored", "(credential"] for line in lines)
    assert any(line.strip().startswith("core_api_key") and "not stored" in line for line in lines)
    assert any(line.strip().startswith("Scopus") and "ready" in line for line in lines)
    assert any(
        line.strip().startswith("Semantic Scholar") and "ready (no key: shared public limits)" in line
        for line in lines
    )
    assert any(line.strip().startswith("IEEE Xplore") and "calls today: 1 of 200" in line for line in lines)
    assert "Conveyor review" in out
    assert "records: 125, unique: 85" in out
    assert "OK:" not in out  # nothing was checked


def test_status_without_keys_says_the_main_databases_need_one(services, capsys, keyring):
    keyring.values.clear()
    code, out, _ = run(capsys, "status")
    assert code == 0
    for label in ("Scopus", "Web of Science", "IEEE Xplore"):
        assert any(line.strip().startswith(label) and "needs a key" in line for line in out.splitlines())
    code, _, err = run(capsys, "count", "simulation")
    assert code == 1
    assert "No main database has an API key stored yet" in err


def test_status_json_matches_the_service(deduped, capsys):
    data = run_json(capsys, "status", "--json", "--review", deduped)
    assert data["version"] == __version__
    keys = {k["name"]: k["stored"] for k in data["keys"]}
    assert keys["scopus_api_key"] is True and keys["core_api_key"] is False
    assert data["review"]["records"] == 125
    assert data["review"]["unique_records"] == 85
    assert all("check" not in s for s in data["sources"])


def test_status_check_contacts_each_ready_source(services, capsys, world):
    code, out, _ = run(capsys, "status", "--check")
    assert code == 0
    assert "OK: the key works and abstracts are available (60 hits" in out
    assert "OK: answered a test query (55 hits)" in out
    assert world.calls("elsevier") and world.calls("clarivate") and world.calls("ieee")


def test_status_check_json_reports_a_rejected_key(services, capsys, keyring):
    keyring.values[(SERVICE, "wos_api_key")] = "WRONG-WOS-KEY"
    data = run_json(capsys, "status", "--check", "--json")
    checks = {s["name"]: s.get("check") for s in data["sources"]}
    assert checks["scopus"]["ok"] is True
    assert checks["wos"]["ok"] is False
    assert "WRONG-WOS-KEY" not in json.dumps(data)


def test_status_with_a_folder_that_is_not_a_review(tmp_path, services, capsys):
    code, out, _ = run(capsys, "status", "--review", tmp_path / "empty")
    assert code == 0
    assert "No review store in" in out


# ----------------------------------------------------------- errors


def test_bad_search_string_is_a_plain_error(services, capsys):
    code, out, err = run(capsys, "count", "a b")
    assert code == 1
    assert out == ""
    assert err.startswith("Error: Two search terms stand next to each other")
    assert "Traceback" not in err


def test_missing_review_folder_is_a_plain_error(tmp_path, services, capsys):
    code, _, err = run(capsys, "dedupe", "--review", tmp_path / "missing")
    assert code == 1
    assert err.startswith("Error: No review store in")
    assert "Traceback" not in err


def _break(monkeypatch, services, method: str, exc: BaseException):
    """Make every Service the command line builds raise exc from method."""
    factory = cli.Service

    def broken(*args, **kwargs):
        svc = factory(*args, **kwargs)

        def fail(*a, **k):
            raise exc

        setattr(svc, method, fail)
        return svc

    monkeypatch.setattr("litquery.cli.Service", broken)


def test_sqlite_error_is_a_plain_error(searched, capsys, monkeypatch, services):
    _break(monkeypatch, services, "find", sqlite3.OperationalError("database is locked"))
    code, out, err = run(capsys, "find", "--review", searched)
    assert code == 1
    assert out == ""
    assert err.startswith("Error: the review store could not be used (database is locked).")
    assert "Traceback" not in err


def test_os_error_is_a_plain_error(searched, capsys, monkeypatch, services):
    _break(monkeypatch, services, "export", PermissionError(13, "Permission denied", "x.ris"))
    code, out, err = run(capsys, "export", "--review", searched)
    assert code == 1
    assert err.startswith("Error: a file or folder could not be used: ")
    assert "Permission denied" in err
    assert "Traceback" not in err


def test_os_error_message_is_scrubbed_of_key_values(searched, capsys, monkeypatch, services):
    # The run above sent the keys, so scrub knows them.
    _break(monkeypatch, services, "search_log", OSError(f"cannot open {KEYS['ieee_api_key']}.md"))
    code, _, err = run(capsys, "log", "--review", searched)
    assert code == 1
    assert "cannot open" in err


def test_keyboard_interrupt_returns_130(services, capsys, monkeypatch):
    _break(monkeypatch, services, "count", KeyboardInterrupt())
    code, _, err = run(capsys, "count", "simulation")
    assert code == 130
    assert "Stopped." in err
    assert "Traceback" not in err


def test_unknown_source_is_a_plain_error(services, capsys):
    code, _, err = run(capsys, "count", "simulation", "-s", "pubmed")
    assert code == 1
    assert "Error: Unknown source 'pubmed'" in err


def test_years_the_wrong_way_round_are_a_plain_error(services, capsys):
    code, _, err = run(capsys, "count", "simulation", "--from", "2024", "--to", "2020")
    assert code == 1
    assert err.startswith("Error: ")
