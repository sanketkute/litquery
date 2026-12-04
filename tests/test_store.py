from __future__ import annotations

import pytest

from helpers import record
from litquery.config import DB_NAME, ReviewError
from litquery.query import QueryError
from litquery.store import Store, public_record


def add(store: Store, *records, run_id: int | None = None, first_rank: int = 1):
    if run_id is None:
        run_id = store.start_run(kind="search", source=records[0].source if records else "scopus")
    return store.add_records(run_id, list(records), first_rank=first_rank)


def row_of(store: Store, record_id: int):
    return store.get_records([record_id])[0]


def ids_found(store: Store, **kwargs) -> list[int]:
    _total, rows, _note = store.find(**kwargs)
    return [row["id"] for row in rows]


# ------------------------------------------------------------------- create / open


def test_create_makes_the_folders_and_the_database(review_dir, store):
    assert (review_dir / DB_NAME).is_file()
    assert (review_dir / "raw").is_dir()
    assert (review_dir / "exports").is_dir()


def test_create_stores_name_and_schema(store):
    assert store.get_meta("name") == "Test review"
    assert store.get_meta("schema_version") == "1"
    assert store.get_meta("created_at")


def test_create_is_idempotent_and_keeps_records(review_dir, store):
    add(store, record("scopus", "1", "First record title"))
    created = store.get_meta("created_at")
    again = Store.create(review_dir)
    try:
        assert again.stats()["records"] == 1
        assert again.get_meta("created_at") == created
        assert again.get_meta("name") == "Test review"
    finally:
        again.close()


def test_create_again_with_a_name_renames(review_dir, store):
    again = Store.create(review_dir, "New name")
    try:
        assert again.get_meta("name") == "New name"
    finally:
        again.close()


def test_create_without_name_uses_the_folder_name(tmp_path):
    store = Store.create(tmp_path / "my-review")
    try:
        assert store.get_meta("name") == "my-review"
    finally:
        store.close()


def test_open_existing_store(review_dir, store):
    add(store, record("scopus", "1", "First record title"))
    opened = Store.open(review_dir)
    try:
        assert opened.stats()["records"] == 1
    finally:
        opened.close()


def test_open_folder_without_store_raises_review_error(tmp_path):
    with pytest.raises(ReviewError) as info:
        Store.open(tmp_path / "nothing-here")
    assert "init" in str(info.value)


def test_open_does_not_create_anything(tmp_path):
    with pytest.raises(ReviewError):
        Store.open(tmp_path / "nothing-here")
    assert not (tmp_path / "nothing-here").exists()


def test_store_has_full_text_search(store):
    assert store.has_fts


# ------------------------------------------------------------------ runs


def test_start_run_returns_increasing_ids(store):
    first = store.start_run(kind="search", source="scopus")
    second = store.start_run(kind="search", source="wos")
    assert second > first


def test_new_run_is_running_with_its_details(store):
    run_id = store.start_run(
        kind="search", source="scopus", label="main", query="a AND b", native_query="TITLE-ABS-KEY(a AND b)",
        params={"year_from": 2010}, warnings=["careful"],
    )
    run = store.get_run(run_id)
    assert run["status"] == "running"
    assert run["kind"] == "search"
    assert run["source"] == "scopus"
    assert run["label"] == "main"
    assert run["query"] == "a AND b"
    assert run["native_query"] == "TITLE-ABS-KEY(a AND b)"
    assert run["params"] == {"year_from": 2010}
    assert run["warnings"] == ["careful"]
    assert run["cursor"] is None
    assert run["started_at"].endswith("Z")
    assert run["finished_at"] is None
    assert run["tool_version"]


def test_new_run_defaults_to_empty_params_and_warnings(store):
    run = store.get_run(store.start_run(kind="import", source="ris"))
    assert run["params"] == {}
    assert run["warnings"] == []
    assert run["retrieved"] == 0


def test_update_run_with_dict_cursor_and_warning_list(store):
    run_id = store.start_run(kind="search", source="scopus")
    store.update_run(run_id, cursor={"start": 25, "token": "abc"}, warnings=["one", "two"], retrieved=25)
    run = store.get_run(run_id)
    assert run["cursor"] == {"start": 25, "token": "abc"}
    assert run["warnings"] == ["one", "two"]
    assert run["retrieved"] == 25


def test_update_run_can_clear_the_cursor_and_finish(store):
    run_id = store.start_run(kind="search", source="scopus")
    store.update_run(run_id, cursor={"start": 25})
    store.update_run(run_id, cursor=None, status="done", finished_at="2026-12-04T10:00:00Z")
    run = store.get_run(run_id)
    assert run["cursor"] is None
    assert run["status"] == "done"
    assert run["finished_at"] == "2026-12-04T10:00:00Z"


def test_update_run_without_fields_changes_nothing(store):
    run_id = store.start_run(kind="search", source="scopus")
    store.update_run(run_id)
    assert store.get_run(run_id)["status"] == "running"


def test_get_unknown_run_raises_review_error(store):
    with pytest.raises(ReviewError) as info:
        store.get_run(999)
    assert "999" in str(info.value)


def test_list_runs_in_order(store):
    a = store.start_run(kind="search", source="scopus")
    b = store.start_run(kind="search", source="wos")
    store.update_run(a, warnings=["w"])
    runs = store.list_runs()
    assert [run["id"] for run in runs] == [a, b]
    assert runs[0]["warnings"] == ["w"]


def test_list_runs_empty(store):
    assert store.list_runs() == []


# -------------------------------------------------------------- add_records


def test_add_records_returns_new_linked_and_ids(store):
    new, linked, ids = add(store, record("scopus", "1", "One title here"), record("scopus", "2", "Two title here"))
    assert (new, linked) == (2, 2)
    assert len(ids) == 2 and len(set(ids)) == 2


def test_add_records_skips_records_without_source_id(store):
    new, linked, ids = add(store, record("scopus", "", "No id"), record("scopus", "2", "Has an id"))
    assert (new, linked, len(ids)) == (1, 1, 1)
    assert store.stats()["records"] == 1


def test_same_record_in_a_second_run_is_linked_not_new(store):
    _, _, (first_id,) = add(store, record("scopus", "1", "A title"))
    run2 = store.start_run(kind="search", source="scopus")
    new, linked, ids = store.add_records(run2, [record("scopus", "1", "A title")])
    assert (new, linked, ids) == (0, 1, [first_id])
    assert store.stats()["records"] == 1
    assert store.run_size(run2) == 1


def test_same_record_twice_in_one_run_is_linked_once(store):
    run_id = store.start_run(kind="search", source="scopus")
    store.add_records(run_id, [record("scopus", "1", "A title")])
    new, linked, ids = store.add_records(run_id, [record("scopus", "1", "A title")])
    assert (new, linked) == (0, 0)
    assert store.run_size(run_id) == 1


def test_same_source_id_from_another_source_is_a_new_record(store):
    new, _, ids = add(store, record("scopus", "1", "A title"), record("wos", "1", "A title"))
    assert new == 2 and ids[0] != ids[1]


def test_first_run_is_remembered(store):
    run1 = store.start_run(kind="search", source="scopus")
    run2 = store.start_run(kind="search", source="scopus")
    store.add_records(run1, [record("scopus", "1", "A title")])
    _, _, (rid,) = store.add_records(run2, [record("scopus", "1", "A title")])
    assert row_of(store, rid)["first_run"] == run1


def test_second_sighting_fills_empty_fields(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title"))
    add(store, record("scopus", "1", "A title", year=2020, venue="Journal X", doi="10.1000/ABC", authors=["Doe, Jane"]))
    row = row_of(store, rid)
    assert row["year"] == 2020
    assert row["venue"] == "Journal X"
    assert row["doi"] == "10.1000/abc"
    assert row["author_key"] == "doe"


def test_second_sighting_without_data_keeps_existing_fields(store):
    first = record(
        "scopus", "1", "A full title", year=2020, venue="Journal X", doi="10.1000/abc",
        authors=["Doe, Jane"], keywords=["simulation"], abstract="An abstract.", pages="1-10", cited_by=4,
    )
    _, _, (rid,) = add(store, first)
    add(store, record("scopus", "1", ""))
    row = row_of(store, rid)
    assert row["title"] == "A full title"
    assert row["title_norm"] == "a full title"
    assert row["year"] == 2020
    assert row["venue"] == "Journal X"
    assert row["doi"] == "10.1000/abc"
    assert row["authors"] == '["Doe, Jane"]'
    assert row["author_key"] == "doe"
    assert row["keywords"] == '["simulation"]'
    assert row["abstract"] == "An abstract."
    assert row["pages"] == "1-10"
    assert row["cited_by"] == 4


def test_second_sighting_without_abstract_keeps_abstract_and_its_source(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", doi="10.1000/abc"))
    store.set_abstract(rid, "Found later.", "crossref")
    add(store, record("scopus", "1", "A title"))
    row = row_of(store, rid)
    assert row["abstract"] == "Found later."
    assert row["abstract_source"] == "crossref"


def test_second_sighting_with_abstract_replaces_it_and_clears_its_source(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title"))
    store.set_abstract(rid, "Found elsewhere.", "crossref")
    add(store, record("scopus", "1", "A title", abstract="From the source itself."))
    row = row_of(store, rid)
    assert row["abstract"] == "From the source itself."
    assert row["abstract_source"] is None


def test_second_sighting_updates_changed_title(store):
    _, _, (rid,) = add(store, record("scopus", "1", "Old title"))
    add(store, record("scopus", "1", "New title"))
    row = row_of(store, rid)
    assert row["title"] == "New title"
    assert row["title_norm"] == "new title"


def test_text_is_cleaned_on_the_way_in(store):
    rec = record(
        "crossref", "1", "<i>In vitro</i> &amp; in   silico",
        authors=["  M&uuml;ller, Hans ", "", "<b></b>"], abstract="<jats:p>We   study.</jats:p>",
        keywords=[" sim ", ""], venue="J. &amp; Co", doi="https://doi.org/10.1000/ABC.",
    )
    _, _, (rid,) = add(store, rec)
    row = row_of(store, rid)
    assert row["title"] == "In vitro & in silico"
    assert row["title_norm"] == "in vitro in silico"
    assert row["authors"] == '["Müller, Hans"]'
    assert row["author_key"] == "muller"
    assert row["abstract"] == "We study."
    assert row["keywords"] == '["sim"]'
    assert row["venue"] == "J. & Co"
    assert row["doi"] == "10.1000/abc"


def test_blank_abstract_is_stored_as_missing(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", abstract="  <p> </p> "))
    assert row_of(store, rid)["abstract"] is None


@pytest.mark.parametrize("note", ["[No abstract available]", "No abstract available.", "N/A", "Abstract"])
def test_note_in_place_of_an_abstract_is_stored_as_missing(store, note):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", doi="10.1000/abc", abstract=note))
    assert row_of(store, rid)["abstract"] is None
    assert store.dois_without_abstract() == ["10.1000/abc"]  # so it is asked for elsewhere
    assert store.stats()["with_abstract"] == 0


def test_abstract_heading_is_not_stored_with_the_abstract(store):
    _, _, (rid,) = add(store, record("core", "1", "A title", abstract="Abstract: A digital twin mirrors a plant."))
    assert row_of(store, rid)["abstract"] == "A digital twin mirrors a plant."


def test_invalid_doi_is_stored_as_none(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", doi="n/a"))
    assert row_of(store, rid)["doi"] is None


def test_extra_is_kept_as_json(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", extra={"eid": "2-s2.0-1"}))
    assert row_of(store, rid)["extra"] == '{"eid": "2-s2.0-1"}'


def test_ranks_follow_the_order_and_first_rank(store):
    run_id = store.start_run(kind="search", source="scopus")
    store.add_records(run_id, [record("scopus", "a", "Alpha title"), record("scopus", "b", "Beta title")], first_rank=26)
    ranks = store.db.execute("SELECT rank FROM run_records WHERE run_id = ? ORDER BY rank", (run_id,)).fetchall()
    assert [r[0] for r in ranks] == [26, 27]


def test_record_repeated_in_one_batch_keeps_its_first_rank_and_takes_no_rank(store):
    run_id = store.start_run(kind="search", source="scopus")
    new, linked, ids = store.add_records(
        run_id,
        [record("scopus", "a", "Alpha title"), record("scopus", "a", "Alpha title"), record("scopus", "b", "Beta title")],
    )
    assert (new, linked) == (2, 2)
    assert ids[0] == ids[1]
    ranks = dict(store.db.execute("SELECT record_id, rank FROM run_records WHERE run_id = ?", (run_id,)).fetchall())
    assert ranks == {ids[0]: 1, ids[2]: 2}


def test_add_records_without_commit_leaves_saving_to_the_caller(store, review_dir):
    run_id = store.start_run(kind="search", source="scopus")
    store.add_records(run_id, [record("scopus", "1", "A title")], commit=False)
    other = Store.open(review_dir)
    try:
        assert other.db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
        store.db.commit()
        assert other.db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    finally:
        other.close()


def test_add_records_commits_by_default(store, review_dir):
    add(store, record("scopus", "1", "A title"))
    other = Store.open(review_dir)
    try:
        assert other.db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    finally:
        other.close()


def test_new_records_mark_dedupe_stale(store):
    store.set_meta("dedupe_stale", "0")
    add(store, record("scopus", "1", "A title"))
    assert store.get_meta("dedupe_stale") == "1"


def test_only_known_records_do_not_mark_dedupe_stale(store):
    add(store, record("scopus", "1", "A title"))
    store.set_meta("dedupe_stale", "0")
    add(store, record("scopus", "1", "A title"))
    assert store.get_meta("dedupe_stale") == "0"


# --------------------------------------------------------------------- find


@pytest.fixture
def library(store):
    run_id = store.start_run(kind="search", source="scopus")
    _, _, ids = store.add_records(
        run_id,
        [
            record("scopus", "1", "Agent-based simulation of traffic", year=2018, abstract="Cars and drivers."),
            record("scopus", "2", "Machine learning for factories", year=2020, keywords=["manufacturing"]),
            record("wos", "3", "Digital twin of a factory", year=2021, abstract="A digital twin survey."),
            record("wos", "4", "Simulation games in teaching", year=2022),
        ],
    )
    return store, run_id, ids


def test_find_without_filters_returns_all_in_id_order(library):
    store, _, ids = library
    total, rows, note = store.find()
    assert total == 4
    assert [r["id"] for r in rows] == ids
    assert note is None


def test_find_by_source(library):
    store, _, ids = library
    assert ids_found(store, source="wos") == ids[2:]


def test_find_by_years(library):
    store, _, ids = library
    assert ids_found(store, year_from=2020) == ids[1:]
    assert ids_found(store, year_to=2020) == ids[:2]
    assert ids_found(store, year_from=2020, year_to=2021) == ids[1:3]


def test_find_by_abstract_presence(library):
    store, _, ids = library
    assert ids_found(store, has_abstract=True) == [ids[0], ids[2]]
    assert ids_found(store, has_abstract=False) == [ids[1], ids[3]]


def test_find_by_ids(library):
    store, _, ids = library
    assert ids_found(store, ids=[ids[3], ids[1]]) == [ids[1], ids[3]]


def test_find_unique_only(library):
    store, _, ids = library
    store.db.execute("UPDATE records SET cluster_id = ?, is_primary = 0 WHERE id = ?", (ids[0], ids[1]))
    store.db.execute("UPDATE records SET cluster_id = ? WHERE id = ?", (ids[0], ids[0]))
    assert ids_found(store, unique_only=True) == [ids[0], ids[2], ids[3]]


def test_find_by_run_orders_by_rank(store):
    run1 = store.start_run(kind="search", source="scopus")
    _, _, (a, b) = store.add_records(run1, [record("scopus", "a", "Alpha one"), record("scopus", "b", "Beta two")])
    run2 = store.start_run(kind="search", source="scopus")
    store.add_records(run2, [record("scopus", "b", "Beta two"), record("scopus", "a", "Alpha one")])
    assert ids_found(store, run_id=run2) == [b, a]
    assert ids_found(store, run_id=run1) == [a, b]


def test_find_by_run_only_returns_that_run(store):
    run1 = store.start_run(kind="search", source="scopus")
    store.add_records(run1, [record("scopus", "a", "Alpha one")])
    run2 = store.start_run(kind="search", source="scopus")
    _, _, (b,) = store.add_records(run2, [record("scopus", "b", "Beta two")])
    assert ids_found(store, run_id=run2) == [b]


def test_find_filters_combine(library):
    store, _, ids = library
    assert ids_found(store, source="wos", year_from=2022) == [ids[3]]


def test_find_limit_and_offset(library):
    store, _, ids = library
    total, rows, _ = store.find(limit=2, offset=1)
    assert total == 4
    assert [r["id"] for r in rows] == ids[1:3]


def test_find_offset_past_the_end(library):
    store, _, _ = library
    total, rows, _ = store.find(offset=10)
    assert total == 4 and rows == []


def test_find_sample_returns_the_requested_number_from_the_matches(library):
    store, _, ids = library
    total, rows, _ = store.find(source="wos", sample=True, limit=1)
    assert total == 2
    assert len(rows) == 1 and rows[0]["id"] in ids[2:]


def test_find_text_word(library):
    store, _, ids = library
    total, rows, note = store.find(text="factory")
    assert [r["id"] for r in rows] == [ids[2]]
    assert note is None


def test_find_text_searches_abstract_and_keywords(library):
    store, _, ids = library
    assert ids_found(store, text="drivers") == [ids[0]]
    assert ids_found(store, text="manufacturing") == [ids[1]]


def test_find_text_is_case_and_accent_insensitive(store):
    _, _, (rid,) = add(store, record("scopus", "1", "Modélisation des systèmes"))
    assert ids_found(store, text="MODELISATION") == [rid]


def test_find_text_phrase(library):
    store, _, ids = library
    assert ids_found(store, text='"digital twin"') == [ids[2]]
    assert ids_found(store, text='"twin digital"') == []


def test_find_text_prefix(library):
    store, _, ids = library
    assert sorted(ids_found(store, text="simulat*")) == [ids[0], ids[3]]


def test_find_text_and_or_not(library):
    store, _, ids = library
    assert ids_found(store, text="simulation AND traffic") == [ids[0]]
    assert sorted(ids_found(store, text="traffic OR factory")) == [ids[0], ids[2]]
    assert ids_found(store, text="simulation NOT traffic") == [ids[3]]


def test_find_text_with_other_filters(library):
    store, _, ids = library
    assert ids_found(store, text="simulation", year_from=2020) == [ids[3]]


def test_find_text_total_counts_all_matches(library):
    store, _, _ = library
    total, rows, _ = store.find(text="simulat*", limit=1)
    assert total == 2 and len(rows) == 1


def test_find_text_in_a_run_keeps_rank_order(store):
    run_id = store.start_run(kind="search", source="scopus")
    _, _, (a, b) = store.add_records(
        run_id, [record("scopus", "a", "Simulation rare"), record("scopus", "b", "Simulation simulation simulation")]
    )
    assert ids_found(store, text="simulation", run_id=run_id) == [a, b]


def test_find_text_with_a_hyphen_is_matched_through_the_index(library):
    store, _, ids = library
    total, rows, note = store.find(text="agent-based")
    assert [r["id"] for r in rows] == [ids[0]]
    assert total == 1
    assert note is None


def test_find_plain_words_must_all_be_present(library):
    store, _, ids = library
    _, rows, note = store.find(text="agent-based traffic")
    assert note is None
    assert [r["id"] for r in rows] == [ids[0]]
    _, rows, _ = store.find(text="agent-based factory")
    assert rows == []


def test_find_not_excludes_records_after_a_hyphenated_word(store):
    run_id = store.start_run(kind="search", source="scopus")
    _, _, (kept, excluded) = store.add_records(
        run_id,
        [
            record("scopus", "1", "Agent-based simulation of traffic"),
            record("scopus", "2", "Agent-based simulation: a review"),
        ],
    )
    _, rows, _ = store.find(text="agent-based NOT review")
    assert [r["id"] for r in rows] == [kept]


def test_find_brackets_group_the_operators(library):
    store, _, ids = library
    assert ids_found(store, text="(traffic OR factory) AND simulation") == [ids[0]]
    assert sorted(ids_found(store, text="traffic OR (factory AND twin)")) == [ids[0], ids[2]]


def test_find_unbalanced_quote_falls_back(library):
    store, _, ids = library
    _, rows, note = store.find(text='"digital twin')
    assert note and "word by word" in note
    assert [r["id"] for r in rows] == [ids[2]]


@pytest.mark.parametrize("text", ["traffic AND", "NOT traffic", "traffic AND (factory OR", "traffic and factory"])
def test_find_refuses_a_broken_expression_with_operators(library, text):
    store, _, _ = library
    with pytest.raises(QueryError):
        store.find(text=text)


def test_find_punctuation_the_search_syntax_does_not_know_is_harmless(store):
    _, _, (rid, _other) = add(
        store,
        record("scopus", "1", "Savings of 50% in cloud costs"),
        record("scopus", "2", "Savings in cloud costs"),
    )
    assert ids_found(store, text="50%") == [rid]


def test_find_question_mark_stands_for_one_character(store):
    _, _, (a, b, _c) = add(
        store,
        record("scopus", "1", "Organisation of work"),
        record("scopus", "2", "Organization of work"),
        record("scopus", "3", "Organic farming"),
    )
    total, rows, note = store.find(text="organi?ation")
    assert [r["id"] for r in rows] == [a, b]
    assert total == 2
    assert note and "plain text" in note


def test_find_star_inside_a_word_stands_for_any_characters(store):
    _, _, (a, b, _c) = add(
        store,
        record("scopus", "1", "Behaviour of crowds"),
        record("scopus", "2", "Behavior of crowds"),
        record("scopus", "3", "Beaver habitats"),
    )
    assert ids_found(store, text="behavio*r") == [a, b]


# ------------------------------------------- find without the full-text index


@pytest.fixture
def plain_library(library):
    store, run_id, ids = library
    store.set_meta("fts", "0")
    return store, run_id, ids


def test_plain_find_says_how_it_matched(plain_library):
    store, _, ids = plain_library
    total, rows, note = store.find(text="factory")
    assert [r["id"] for r in rows] == [ids[2]]
    assert total == 1
    assert note and "plain text" in note


def test_plain_find_keeps_and_or_not(plain_library):
    store, _, ids = plain_library
    assert ids_found(store, text="simulation AND traffic") == [ids[0]]
    assert ids_found(store, text="traffic OR factory") == [ids[0], ids[2]]
    assert ids_found(store, text="simulation NOT traffic") == [ids[3]]
    assert ids_found(store, text="(traffic OR games) AND simulation") == [ids[0], ids[3]]


def test_plain_find_looks_in_title_abstract_and_keywords(plain_library):
    store, _, ids = plain_library
    assert ids_found(store, text="drivers") == [ids[0]]
    assert ids_found(store, text="manufacturing") == [ids[1]]
    assert ids_found(store, text='"digital twin"') == [ids[2]]


def test_plain_find_not_keeps_records_without_an_abstract(plain_library):
    store, _, ids = plain_library
    assert ids_found(store, text="simulation NOT drivers") == [ids[3]]
    assert ids_found(store, text="factor* NOT survey") == [ids[1]]


def test_plain_find_takes_percent_and_underscore_literally(store):
    _, _, (a, b, _c) = add(
        store,
        record("scopus", "1", "Savings of 50% in cloud costs"),
        record("scopus", "2", "The max_iter setting in solvers"),
        record("scopus", "3", "A 500 node cluster and its maxiiter problem"),
    )
    store.set_meta("fts", "0")
    assert ids_found(store, text="50%") == [a]
    assert ids_found(store, text="max_iter") == [b]


def test_plain_find_combines_with_other_filters(plain_library):
    store, _, ids = plain_library
    assert ids_found(store, text="simulation", year_from=2020) == [ids[3]]
    assert ids_found(store, text="factor*", source="wos") == [ids[2]]


# --------------------------------------------------- abstracts and lookups


def test_fts_follows_set_abstract(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title"))
    assert ids_found(store, text="zebrafish") == []
    assert store.set_abstract(rid, "Zebrafish larvae were studied.", "crossref") == 1
    assert ids_found(store, text="zebrafish") == [rid]


def test_fts_forgets_the_old_title_after_update(store):
    _, _, (rid,) = add(store, record("scopus", "1", "Old wording here"))
    add(store, record("scopus", "1", "Fresh wording here"))
    assert ids_found(store, text="old") == []
    assert ids_found(store, text="fresh") == [rid]


def test_set_abstract_does_not_overwrite(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", abstract="Original."))
    assert store.set_abstract(rid, "Other.", "crossref") == 0
    row = row_of(store, rid)
    assert row["abstract"] == "Original."
    assert row["abstract_source"] is None


def test_set_abstract_records_the_provider(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title"))
    store.set_abstract(rid, "New.", "openalex")
    assert row_of(store, rid)["abstract_source"] == "openalex"


def test_set_abstract_by_doi_fills_every_record_without_one(store):
    _, _, ids = add(
        store,
        record("scopus", "1", "A title", doi="10.1000/x"),
        record("wos", "2", "A title", doi="10.1000/x"),
        record("ieee", "3", "A title", doi="10.1000/x", abstract="Own abstract."),
        record("core", "4", "A title", doi="10.1000/y"),
    )
    assert store.set_abstract_by_doi("10.1000/x", "Shared octopus abstract.", "crossref") == 2
    assert sorted(ids_found(store, text="octopus")) == ids[:2]
    assert row_of(store, ids[2])["abstract"] == "Own abstract."
    assert row_of(store, ids[3])["abstract"] is None


def test_missing_abstracts(store):
    _, _, ids = add(
        store,
        record("scopus", "1", "A title"),
        record("scopus", "2", "B title", abstract="Has one."),
        record("scopus", "3", "C title"),
    )
    assert [r["id"] for r in store.missing_abstracts()] == [ids[0], ids[2]]
    assert [r["id"] for r in store.missing_abstracts(limit=1)] == [ids[0]]


def test_dois_without_abstract_are_distinct_and_sorted(store):
    add(
        store,
        record("scopus", "1", "A title", doi="10.1000/b"),
        record("wos", "2", "A title", doi="10.1000/b"),
        record("scopus", "3", "B title", doi="10.1000/a"),
        record("scopus", "4", "C title", doi="10.1000/c", abstract="Has one."),
        record("scopus", "5", "D title"),
    )
    assert store.dois_without_abstract() == ["10.1000/a", "10.1000/b"]


def test_lookups_are_remembered_per_provider(store):
    store.mark_asked("crossref", ["10.1/a", "10.1/b"], found=["10.1/a"])
    assert store.already_asked("crossref") == {"10.1/a", "10.1/b"}
    assert store.already_asked("openalex") == set()
    found = dict(store.db.execute("SELECT doi, found FROM lookups").fetchall())
    assert found == {"10.1/a": 1, "10.1/b": 0}


def test_asking_again_updates_the_lookup(store):
    store.mark_asked("crossref", ["10.1/a"], found=[])
    store.mark_asked("crossref", ["10.1/a"], found=["10.1/a"])
    assert store.db.execute("SELECT found FROM lookups").fetchall()[0][0] == 1


def test_forget_lookups(store):
    store.mark_asked("crossref", ["10.1/a"], found=[])
    store.forget_lookups()
    assert store.already_asked("crossref") == set()


# -------------------------------------------------------------------- stats


def test_stats_of_an_empty_review(store, review_dir):
    stats = store.stats()
    assert stats["name"] == "Test review"
    assert stats["folder"] == str(review_dir)
    assert stats["records"] == 0
    assert stats["with_abstract"] == 0
    assert stats["by_source"] == {}
    assert stats["runs"] == 0
    assert stats["unique_records"] is None
    assert stats["deduplicated_at"] is None
    assert stats["new_records_since_dedupe"] is False


def test_stats_counts(store):
    add(
        store,
        record("scopus", "1", "A title", abstract="x"),
        record("scopus", "2", "B title"),
        record("wos", "3", "C title", abstract="y"),
    )
    stats = store.stats()
    assert stats["records"] == 3
    assert stats["with_abstract"] == 2
    assert stats["runs"] == 1
    assert stats["by_source"] == {
        "scopus": {"records": 2, "with_abstract": 1},
        "wos": {"records": 1, "with_abstract": 1},
    }
    assert stats["new_records_since_dedupe"] is True


def test_stats_unique_records_after_dedupe(store):
    _, _, ids = add(store, record("scopus", "1", "A title"), record("wos", "2", "A title"))
    store.db.execute("UPDATE records SET cluster_id = ?, is_primary = 0 WHERE id = ?", (ids[0], ids[1]))
    store.set_meta("dedupe_at", "2026-12-04T10:00:00Z")
    store.set_meta("dedupe_stale", "0")
    stats = store.stats()
    assert stats["unique_records"] == 1
    assert stats["deduplicated_at"] == "2026-12-04T10:00:00Z"
    assert stats["new_records_since_dedupe"] is False


# --------------------------------------------------------------- export_rows


def test_export_all_has_one_row_per_record(store):
    _, _, ids = add(store, record("scopus", "1", "A title", authors=["Doe, J"]), record("wos", "2", "A title"))
    rows = store.export_rows("all")
    assert [r["id"] for r in rows] == ids
    assert rows[0]["authors"] == ["Doe, J"]
    assert rows[0]["keywords"] == []
    assert rows[0]["found_in"] == ["scopus"]
    assert rows[0]["record_ids"] == [ids[0]]


def test_export_run_in_rank_order(store):
    run1 = store.start_run(kind="search", source="scopus")
    store.add_records(run1, [record("scopus", "x", "Not in run two")])
    run2 = store.start_run(kind="search", source="scopus")
    _, _, (a, b) = store.add_records(run2, [record("scopus", "a", "Alpha"), record("scopus", "b", "Beta")])
    store.db.execute("UPDATE run_records SET rank = 10 WHERE record_id = ? AND run_id = ?", (a, run2))
    assert [r["id"] for r in store.export_rows(run2)] == [b, a]
    assert [r["id"] for r in store.export_rows(str(run2))] == [b, a]


def test_export_unknown_run_is_empty(store):
    assert store.export_rows(999) == []


def test_export_unknown_scope_raises(store):
    with pytest.raises(ReviewError):
        store.export_rows("everything")


def test_export_unique_without_groups_is_one_row_per_record(store):
    _, _, ids = add(store, record("scopus", "1", "A title"), record("wos", "2", "B title"))
    assert [r["id"] for r in store.export_rows("unique")] == ids


def group(store: Store, primary: int, *others: int) -> None:
    store.db.execute("UPDATE records SET cluster_id = ?, is_primary = 1 WHERE id = ?", (primary, primary))
    for other in others:
        store.db.execute("UPDATE records SET cluster_id = ?, is_primary = 0 WHERE id = ?", (primary, other))
    store.db.commit()


def test_export_unique_merges_a_group_into_one_row(store):
    _, _, ids = add(
        store,
        record("scopus", "1", "Shared title", authors=["Doe, Jane"], year=2020, doi="10.1000/x"),
        record("wos", "2", "Shared title", authors=["Doe, J"], year=2020, doi="10.1000/x"),
        record("core", "3", "Other paper"),
    )
    group(store, ids[0], ids[1])
    rows = store.export_rows("unique")
    assert [r["id"] for r in rows] == [ids[0], ids[2]]
    assert rows[0]["found_in"] == ["scopus", "wos"]
    assert rows[0]["record_ids"] == [ids[0], ids[1]]
    assert rows[1]["found_in"] == ["core"]


def test_export_unique_fills_blanks_from_other_members(store):
    _, _, ids = add(
        store,
        record("scopus", "1", "Shared title", authors=[], year=None),
        record(
            "openalex", "2", "Shared title", authors=["Doe, Jane"], year=2020, venue="J", doi="10.1000/x",
            keywords=["k"], pages="1-2", volume="3", issue="4", publisher="P", issn="1234-5678",
            url="https://x.org", doc_type="article",
        ),
    )
    group(store, ids[0], ids[1])
    (row,) = store.export_rows("unique")
    assert row["source"] == "scopus"
    assert row["authors"] == ["Doe, Jane"]
    assert row["year"] == 2020
    assert row["venue"] == "J"
    assert row["doi"] == "10.1000/x"
    assert row["keywords"] == ["k"]
    assert (row["pages"], row["volume"], row["issue"]) == ("1-2", "3", "4")
    assert (row["publisher"], row["issn"], row["url"], row["doc_type"]) == ("P", "1234-5678", "https://x.org", "article")


def test_export_unique_keeps_the_primary_values(store):
    _, _, ids = add(
        store,
        record("scopus", "1", "Primary title", year=2020, venue="Primary venue", abstract="Primary abstract."),
        record("wos", "2", "Other title", year=2019, venue="Other venue", abstract="Other abstract."),
    )
    group(store, ids[0], ids[1])
    (row,) = store.export_rows("unique")
    assert row["title"] == "Primary title"
    assert row["year"] == 2020
    assert row["venue"] == "Primary venue"
    assert row["abstract"] == "Primary abstract."
    assert row["abstract_source"] is None


def test_export_unique_abstract_source_names_the_donor_source(store):
    _, _, ids = add(
        store, record("scopus", "1", "Shared title"), record("wos", "2", "Shared title", abstract="From WoS.")
    )
    group(store, ids[0], ids[1])
    (row,) = store.export_rows("unique")
    assert row["abstract"] == "From WoS."
    assert row["abstract_source"] == "wos"


def test_export_unique_abstract_source_names_the_donor_provider(store):
    _, _, ids = add(
        store, record("scopus", "1", "Shared title"), record("wos", "2", "Shared title", doi="10.1000/x")
    )
    store.set_abstract(ids[1], "From Crossref.", "crossref")
    group(store, ids[0], ids[1])
    (row,) = store.export_rows("unique")
    assert row["abstract"] == "From Crossref."
    assert row["abstract_source"] == "crossref"


def test_export_unique_uses_the_primary_flag_not_the_lowest_id(store):
    _, _, ids = add(store, record("core", "1", "Shared title"), record("scopus", "2", "Shared title"))
    group(store, ids[1], ids[0])
    (row,) = store.export_rows("unique")
    assert row["id"] == ids[1]
    assert row["source"] == "scopus"
    assert row["record_ids"] == [ids[1], ids[0]]
    assert row["found_in"] == ["scopus", "core"]


def test_export_unique_lists_a_source_once(store):
    _, _, ids = add(store, record("scopus", "1", "Shared title"), record("scopus", "2", "Shared title"))
    group(store, ids[0], ids[1])
    (row,) = store.export_rows("unique")
    assert row["found_in"] == ["scopus"]
    assert row["record_ids"] == ids


# -------------------------------------------------------------- public_record


def test_public_record_short_form(store):
    _, _, (rid,) = add(
        store,
        record("scopus", "1", "A title", authors=["A, A", "B, B", "C, C", "D, D"], abstract="word " * 200, year=2020),
    )
    out = public_record(row_of(store, rid))
    assert out["authors"] == ["A, A", "B, B", "C, C", "et al."]
    assert len(out["abstract"]) <= 305
    assert out["abstract"].endswith("...")
    assert set(out) == {"id", "source", "title", "authors", "year", "venue", "doi", "doc_type", "abstract"}


def test_public_record_short_form_keeps_three_authors(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title", authors=["A, A", "B, B", "C, C"]))
    assert public_record(row_of(store, rid))["authors"] == ["A, A", "B, B", "C, C"]


def test_public_record_full_form(store):
    _, _, (rid,) = add(
        store,
        record(
            "scopus", "1", "A title", authors=["A, A", "B, B", "C, C", "D, D"], abstract="word " * 200,
            keywords=["k"], pages="1-2",
        ),
    )
    out = public_record(row_of(store, rid), full=True)
    assert out["authors"] == ["A, A", "B, B", "C, C", "D, D"]
    assert out["abstract"] == ("word " * 200).strip()
    assert out["keywords"] == ["k"]
    assert out["source_id"] == "1"
    assert out["pages"] == "1-2"
    assert out["is_primary"] is True
    assert out["cluster_id"] is None
    assert "abstract_source" in out


def test_public_record_without_abstract(store):
    _, _, (rid,) = add(store, record("scopus", "1", "A title"))
    assert public_record(row_of(store, rid))["abstract"] is None
