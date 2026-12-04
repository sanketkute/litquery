from __future__ import annotations

import csv

import pytest

from helpers import record
from litquery.config import ReviewError
from litquery.dedupe import (
    POSSIBLE_FILE,
    dedupe,
    name_tokens,
    only_small_edits,
    record_decisions,
    years_close,
)
from litquery.store import SOURCE_PRIORITY, Store

TITLE = "Agent-based simulation of pedestrian evacuation in railway stations"


def add(store: Store, *records) -> list[int]:
    run_id = store.start_run(kind="search", source="test")
    _, _, ids = store.add_records(run_id, list(records))
    return ids


def paper(source: str, source_id: str, title: str = TITLE, **fields):
    fields.setdefault("year", 2020)
    fields.setdefault("authors", ["Smith, John", "Doe, Jane"])
    return record(source, source_id, title, **fields)


def merged(store: Store, a: int, b: int) -> bool:
    rows = {r["id"]: r for r in store.get_records([a, b])}
    ca, cb = rows[a]["cluster_id"], rows[b]["cluster_id"]
    return ca is not None and ca == cb


def flagged(store: Store, a: int, b: int):
    low, high = sorted((a, b))
    return store.db.execute(
        "SELECT * FROM dup_links WHERE a = ? AND b = ? AND status = 'possible'", (low, high)
    ).fetchone()


def state(store: Store) -> list[tuple]:
    return [tuple(r) for r in store.db.execute("SELECT id, cluster_id, is_primary FROM records ORDER BY id")]


def links(store: Store) -> list[tuple]:
    return [tuple(r) for r in store.db.execute("SELECT a, b, rule, score, status, note FROM dup_links ORDER BY a, b")]


# ------------------------------------------------------------------- helpers


def test_years_close():
    assert years_close(2020, 2020)
    assert years_close(2020, 2021)
    assert years_close(2021, 2020)
    assert not years_close(2020, 2022)
    assert years_close(None, 2020)
    assert years_close(2020, None)


def test_name_tokens_uses_name_parts_without_fillers():
    assert name_tokens('["Vincent van Gogh", "Müller, Hans"]') == {"vincent", "gogh", "muller", "hans"}


def test_name_tokens_of_bad_json_is_empty():
    assert name_tokens("not json") == frozenset()
    assert name_tokens(None) == frozenset()


@pytest.mark.parametrize(
    "a, b",
    [
        ("agent based modelling of traffic", "agent based modeling of traffic"),
        ("a new data set for traffic", "a new dataset for traffic"),
        ("behaviour of crowds", "behavior of crowds"),
    ],
)
def test_only_small_edits_accepts_spelling_variants(a, b):
    assert only_small_edits(a, b)


@pytest.mark.parametrize(
    "a, b",
    [
        ("traffic simulation part i", "traffic simulation part ii"),
        ("electric cars in china", "electric cars in india"),
        ("covid survey 2020", "covid survey 2021"),
        ("traffic simulation", "traffic simulation revisited"),
    ],
)
def test_only_small_edits_refuses_different_words_or_numbers(a, b):
    assert not only_small_edits(a, b)


# ------------------------------------------------------------------ same DOI


def test_same_doi_merges_across_sources(store):
    a, b = add(store, paper("scopus", "1", doi="10.1000/X"), paper("wos", "2", "Completely different words", doi="10.1000/x"))
    result = dedupe(store)
    assert merged(store, a, b)
    assert result["merged_by"] == {"same DOI": 1}


def test_same_doi_merges_even_with_far_apart_years_and_other_authors(store):
    a, b = add(
        store,
        paper("scopus", "1", doi="10.1000/x", year=2010, authors=["Alpha, A"]),
        paper("crossref", "2", doi="https://doi.org/10.1000/X", year=2020, authors=["Beta, B"]),
    )
    dedupe(store)
    assert merged(store, a, b)


def test_different_dois_are_never_merged_even_with_same_title(store):
    a, b = add(store, paper("scopus", "1", doi="10.1000/a"), paper("wos", "2", doi="10.1000/b"))
    dedupe(store)
    assert not merged(store, a, b)
    link = flagged(store, a, b)
    assert link is not None
    assert "DOI" in link["note"]


def test_different_dois_are_not_merged_through_a_record_without_doi(store):
    a, b, c = add(
        store,
        paper("scopus", "1", doi="10.1000/a"),
        paper("wos", "2", doi="10.1000/b"),
        paper("openalex", "3"),
    )
    dedupe(store)
    assert not merged(store, a, b)
    assert merged(store, a, c) != merged(store, b, c)


def test_record_without_doi_joins_one_of_two_doi_groups_and_the_other_is_flagged(store):
    a, b, c = add(
        store,
        paper("scopus", "1", doi="10.1000/a"),
        paper("wos", "2", doi="10.1000/b"),
        paper("openalex", "3"),
    )
    result = dedupe(store)
    assert result["possible_duplicates"] >= 1
    assert flagged(store, a, b) or flagged(store, b, c) or flagged(store, a, c)


# --------------------------------------------------------------- same title


def test_same_title_with_shared_author_and_close_year_merges(store):
    a, b = add(
        store,
        paper("scopus", "1", "Agent-Based Simulation of Pedestrian Evacuation in Railway Stations", year=2020),
        paper("wos", "2", "agent based simulation of pedestrian evacuation in railway stations.", year=2021,
              authors=["J. Smith"]),
    )
    result = dedupe(store)
    assert merged(store, a, b)
    assert result["merged_by"] == {"same title": 1}


def test_same_title_with_accents_and_markup_differences_merges(store):
    a, b = add(
        store,
        paper("scopus", "1", "Modélisation multi-agents des foules en gare ferroviaire"),
        paper("crossref", "2", "<i>Modelisation</i> multi agents des foules en gare ferroviaire"),
    )
    dedupe(store)
    assert merged(store, a, b)


def test_same_title_with_years_two_apart_is_flagged(store):
    a, b = add(store, paper("scopus", "1", year=2018), paper("wos", "2", year=2020))
    result = dedupe(store)
    assert not merged(store, a, b)
    assert "year" in flagged(store, a, b)["note"]
    assert result["possible_duplicates"] == 1


def test_same_title_without_shared_author_is_flagged(store):
    a, b = add(
        store,
        paper("scopus", "1", authors=["Smith, John"]),
        paper("wos", "2", authors=["Garcia, Maria"]),
    )
    dedupe(store)
    assert not merged(store, a, b)
    assert "author" in flagged(store, a, b)["note"]


def test_same_title_with_one_year_missing_merges(store):
    a, b = add(store, paper("scopus", "1", year=2020), paper("wos", "2", year=None))
    dedupe(store)
    assert merged(store, a, b)


def test_same_title_without_authors_on_one_side_is_flagged_not_merged(store):
    a, b = add(
        store,
        paper("scopus", "1", "Response to the letter to the editor", authors=["Smith, John"], venue="J A"),
        paper("wos", "2", "Response to the letter to the editor", authors=[], venue="J B"),
    )
    dedupe(store)
    assert not merged(store, a, b)
    assert flagged(store, a, b) is not None


@pytest.mark.parametrize("title", ["Introduction", "Editorial", "Book reviews", "Short title"])
def test_short_or_generic_titles_are_not_matched_by_title(store, title):
    a, b = add(store, paper("scopus", "1", title), paper("wos", "2", title))
    result = dedupe(store)
    assert not merged(store, a, b)
    assert result["possible_duplicates"] == 0


# ------------------------------------------------------------ similar titles


def test_modelling_and_modeling_merge(store):
    a, b = add(
        store,
        paper("scopus", "1", "Agent-based modelling of pedestrian evacuation in railway stations"),
        paper("wos", "2", "Agent-based modeling of pedestrian evacuation in railway stations"),
    )
    result = dedupe(store)
    assert merged(store, a, b)
    assert result["merged_by"] == {"similar title": 1}


def test_data_set_and_dataset_merge(store):
    a, b = add(
        store,
        paper("scopus", "1", "A new data set for pedestrian evacuation in railway stations"),
        paper("wos", "2", "A new dataset for pedestrian evacuation in railway stations"),
    )
    dedupe(store)
    assert merged(store, a, b)


def test_typo_in_a_long_title_merges(store):
    a, b = add(
        store,
        paper("scopus", "1", "Agent-based simulation of pedestrian evacuation in railway stations"),
        paper("wos", "2", "Agent-based simulation of pedestrain evacuation in railway stations"),
    )
    dedupe(store)
    assert merged(store, a, b)


@pytest.mark.parametrize(
    "title_a, title_b",
    [
        (
            "Agent-based simulation of pedestrian evacuation in railway stations: Part I",
            "Agent-based simulation of pedestrian evacuation in railway stations: Part II",
        ),
        (
            "The impact of electric vehicle adoption on urban air quality in China",
            "The impact of electric vehicle adoption on urban air quality in India",
        ),
        (
            "Results of the international pedestrian simulation benchmark 2020",
            "Results of the international pedestrian simulation benchmark 2021",
        ),
    ],
)
def test_titles_differing_in_a_word_or_number_are_flagged_not_merged(store, title_a, title_b):
    a, b = add(store, paper("scopus", "1", title_a), paper("wos", "2", title_b))
    result = dedupe(store)
    assert not merged(store, a, b)
    assert flagged(store, a, b) is not None
    assert result["possible_duplicates"] == 1


def test_titles_differing_in_a_number_inside_a_word_are_not_merged(store):
    a, b = add(
        store,
        paper("scopus", "1", "Real-time decoding of MPEG2 video streams on embedded processors"),
        paper("wos", "2", "Real-time decoding of MPEG4 video streams on embedded processors"),
    )
    dedupe(store)
    assert not merged(store, a, b)


def test_similar_titles_with_different_dois_are_flagged(store):
    a, b = add(
        store,
        paper("scopus", "1", "Agent-based modelling of pedestrian evacuation in railway stations", doi="10.1000/a"),
        paper("wos", "2", "Agent-based modeling of pedestrian evacuation in railway stations", doi="10.1000/b"),
    )
    dedupe(store)
    assert not merged(store, a, b)
    assert "DOI" in flagged(store, a, b)["note"]


def test_unrelated_titles_stay_apart_without_flags(store):
    a, b = add(
        store,
        paper("scopus", "1", "Agent-based simulation of pedestrian evacuation in railway stations"),
        paper("wos", "2", "Deep reinforcement learning for warehouse robot scheduling"),
    )
    result = dedupe(store)
    assert not merged(store, a, b)
    assert result["possible_duplicates"] == 0


# ------------------------------------------------------------ writing groups


@pytest.mark.parametrize("sources", [("core", "scopus"), ("crossref", "wos"), ("semanticscholar", "openalex")])
def test_primary_follows_source_priority(store, sources):
    low, high = sources
    assert SOURCE_PRIORITY.index(high) < SOURCE_PRIORITY.index(low)
    a, b = add(store, paper(low, "1", doi="10.1000/x"), paper(high, "2", doi="10.1000/x"))
    dedupe(store)
    rows = {r["id"]: r for r in store.get_records([a, b])}
    assert rows[b]["is_primary"] == 1
    assert rows[a]["is_primary"] == 0


def test_imported_records_rank_after_known_sources(store):
    a, b = add(store, paper("ris-import", "1", doi="10.1000/x"), paper("crossref", "2", doi="10.1000/x"))
    dedupe(store)
    rows = {r["id"]: r for r in store.get_records([a, b])}
    assert rows[b]["is_primary"] == 1
    assert rows[a]["is_primary"] == 0


def test_cluster_id_is_shared_and_one_member_is_primary(store):
    ids = add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"), paper("core", "3", doi="10.1000/x"))
    dedupe(store)
    rows = store.get_records(ids)
    assert len({r["cluster_id"] for r in rows}) == 1
    assert rows[0]["cluster_id"] is not None
    assert sum(r["is_primary"] for r in rows) == 1


def test_singletons_keep_cluster_id_null_and_are_primary(store):
    a, b = add(
        store,
        paper("scopus", "1", "Agent-based simulation of pedestrian evacuation in railway stations"),
        paper("wos", "2", "Deep reinforcement learning for warehouse robot scheduling"),
    )
    dedupe(store)
    for row in store.get_records([a, b]):
        assert row["cluster_id"] is None
        assert row["is_primary"] == 1


def test_a_group_that_falls_apart_is_reset(store):
    a, b = add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"))
    dedupe(store)
    record_decisions(store, keep_apart=[[a, b]])
    dedupe(store)
    for row in store.get_records([a, b]):
        assert row["cluster_id"] is None
        assert row["is_primary"] == 1


def test_export_unique_after_dedupe_has_one_row_per_group(store):
    a, b, c = add(
        store,
        paper("wos", "1", doi="10.1000/x", abstract=None),
        paper("scopus", "2", doi="10.1000/x"),
        paper("core", "3", "Deep reinforcement learning for warehouse robot scheduling", abstract="Robots."),
    )
    store.set_abstract(a, "From the WoS side.", "wos")
    store.db.commit()
    dedupe(store)
    rows = store.export_rows("unique")
    assert len(rows) == 2
    first = next(r for r in rows if b in r["record_ids"])
    assert first["source"] == "scopus"
    assert sorted(first["record_ids"]) == [a, b]
    assert sorted(first["found_in"]) == ["scopus", "wos"]
    assert first["abstract"] == "From the WoS side."


# ------------------------------------------------------------------ decisions


def test_manual_merge_joins_records_rules_would_keep_apart(store):
    a, b = add(store, paper("scopus", "1", "Some first title of a paper", doi="10.1000/a"), paper("wos", "2", "Another title entirely here", doi="10.1000/b"))
    assert record_decisions(store, merge=[[a, b]]) == 1
    result = dedupe(store)
    assert merged(store, a, b)
    assert result["merged_by"] == {"your decision": 1}


def test_keep_apart_overrides_same_doi(store):
    a, b = add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"))
    record_decisions(store, keep_apart=[[a, b]])
    dedupe(store)
    assert not merged(store, a, b)


def test_keep_apart_overrides_same_title(store):
    a, b = add(store, paper("scopus", "1"), paper("wos", "2"))
    record_decisions(store, keep_apart=[[b, a]])
    dedupe(store)
    assert not merged(store, a, b)


def test_decisions_survive_repeated_dedupe(store):
    a, b, c, d = add(
        store,
        paper("scopus", "1", doi="10.1000/x"),
        paper("wos", "2", doi="10.1000/x"),
        paper("ieee", "3", "Some first title of a paper"),
        paper("core", "4", "Another title entirely here"),
    )
    record_decisions(store, merge=[[c, d]], keep_apart=[[a, b]])
    dedupe(store)
    dedupe(store)
    assert merged(store, c, d)
    assert not merged(store, a, b)
    manual = store.db.execute("SELECT COUNT(*) FROM dup_links WHERE rule = 'manual'").fetchone()[0]
    assert manual == 2


def test_later_decision_replaces_earlier_one(store):
    a, b = add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"))
    record_decisions(store, keep_apart=[[a, b]])
    record_decisions(store, merge=[[a, b]])
    dedupe(store)
    assert merged(store, a, b)


def test_keep_apart_is_respected_through_a_third_record(store):
    a, b, c = add(store, paper("scopus", "1"), paper("wos", "2"), paper("openalex", "3"))
    record_decisions(store, keep_apart=[[a, b]])
    dedupe(store)
    assert not merged(store, a, b)


def test_same_doi_records_merge_when_only_a_third_is_kept_apart(store):
    a, b, c = add(
        store,
        paper("scopus", "1", "Short title", doi="10.1000/x"),
        paper("wos", "2", "Other words", doi="10.1000/x"),
        paper("openalex", "3", "Third one", doi="10.1000/x"),
    )
    record_decisions(store, keep_apart=[[a, b], [a, c]])
    dedupe(store)
    assert not merged(store, a, b)
    assert not merged(store, a, c)
    assert merged(store, b, c)


def test_pair_kept_apart_by_the_user_is_not_flagged_again(store):
    a, b = add(store, paper("scopus", "1"), paper("wos", "2"))
    record_decisions(store, keep_apart=[[a, b]])
    result = dedupe(store)
    assert result["possible_duplicates"] == 0


@pytest.mark.parametrize(
    "pair",
    [[1, 1], [1, 999], [1], [1, 2, 3], ["x", 2], None, 5],
)
def test_invalid_pairs_raise_review_error(store, pair):
    add(store, paper("scopus", "1"), paper("wos", "2", "Other title words here"))
    with pytest.raises(ReviewError):
        record_decisions(store, merge=[pair])


def test_invalid_keep_apart_pair_raises_review_error(store):
    add(store, paper("scopus", "1"))
    with pytest.raises(ReviewError):
        record_decisions(store, keep_apart=[[1, 42]])


def test_pair_ids_may_be_strings_of_digits(store):
    a, b = add(store, paper("scopus", "1", "Some first title of a paper"), paper("wos", "2", "Another title entirely here"))
    assert record_decisions(store, merge=[[str(a), str(b)]]) == 1


def test_no_decisions_record_nothing(store):
    assert record_decisions(store) == 0


# --------------------------------------------------------------------- result


def test_result_numbers_are_consistent(store):
    ids = add(
        store,
        paper("scopus", "1", doi="10.1000/x"),
        paper("wos", "2", doi="10.1000/x"),
        paper("core", "3", doi="10.1000/x"),
        paper("scopus", "4", "Deep reinforcement learning for warehouse robot scheduling"),
        paper("ieee", "5", "Deep reinforcement learning for warehouse robot scheduling"),
        paper("openalex", "6", "A completely unrelated study of soil bacteria in alpine meadows"),
        paper("scopus", "7", "Results of the international pedestrian simulation benchmark 2020"),
        paper("wos", "8", "Results of the international pedestrian simulation benchmark 2021"),
    )
    result = dedupe(store)
    assert result["records"] == len(ids) == 8
    assert result["unique_records"] == 5
    assert result["duplicates_removed"] == result["records"] - result["unique_records"] == 3
    assert result["duplicate_groups"] == 2
    assert sum(result["merged_by"].values()) == result["duplicates_removed"]
    assert result["merged_by"] == {"same DOI": 2, "same title": 1}
    assert result["possible_duplicates"] == 1
    assert len(result["possible_examples"]) == 1
    assert sum(s["records"] for s in result["by_source"].values()) == result["records"]
    assert sum(s["found_only_here"] for s in result["by_source"].values()) <= result["unique_records"]
    assert store.stats()["unique_records"] == result["unique_records"]


def test_merged_by_adds_up_with_redundant_manual_decisions(store):
    a, b, c = add(
        store,
        paper("scopus", "1", "Some first title of a paper"),
        paper("wos", "2", "Another title entirely here"),
        paper("core", "3", "A third and unrelated title"),
    )
    record_decisions(store, merge=[[a, b], [b, c], [a, c]])
    result = dedupe(store)
    assert result["duplicates_removed"] == 2
    assert sum(result["merged_by"].values()) == result["duplicates_removed"]


def test_by_source_counts_records_found_only_in_one_source(store):
    add(
        store,
        paper("scopus", "1", doi="10.1000/x"),
        paper("wos", "2", doi="10.1000/x"),
        paper("scopus", "3", "Deep reinforcement learning for warehouse robot scheduling"),
        paper("wos", "4", "A completely unrelated study of soil bacteria in alpine meadows"),
        paper("wos", "5", "Yet another unrelated study, this one about river sediment"),
    )
    result = dedupe(store)
    assert result["by_source"] == {
        "scopus": {"records": 2, "found_only_here": 1},
        "wos": {"records": 3, "found_only_here": 2},
    }


def test_possible_example_describes_both_records(store):
    a, b = add(store, paper("scopus", "1", year=2018, doi="10.1000/a"), paper("wos", "2", year=2020))
    result = dedupe(store)
    (example,) = result["possible_examples"]
    assert {example["a"]["id"], example["b"]["id"]} == {a, b}
    assert example["a"]["title"] == TITLE
    assert example["why_not_merged"]
    assert example["score"] == 100.0


def test_empty_review(store):
    result = dedupe(store)
    assert result["records"] == 0
    assert result["unique_records"] == 0
    assert result["duplicates_removed"] == 0
    assert result["possible_duplicates"] == 0
    assert result["possible_file"] is None


# ------------------------------------------------------------------------ CSV


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def test_possible_duplicates_are_written_to_exports(store, review_dir):
    a, b = add(store, paper("scopus", "1", year=2018), paper("wos", "2", year=2020))
    result = dedupe(store)
    path = review_dir / "exports" / POSSIBLE_FILE
    assert result["possible_file"] == str(path)
    (row,) = read_csv(path)
    assert {row["id_a"], row["id_b"]} == {str(a), str(b)}
    assert row["title_a"] == TITLE
    assert "year" in row["why_not_merged"]


def test_csv_guards_against_spreadsheet_formulas(store, review_dir):
    title = "=HYPERLINK(\"http://evil\") agent based pedestrian evacuation"
    add(store, paper("scopus", "1", title, year=2018), paper("wos", "2", title, year=2020))
    dedupe(store)
    (row,) = read_csv(review_dir / "exports" / POSSIBLE_FILE)
    for key in ("title_a", "title_b"):
        assert not row[key].startswith("=")
        assert row[key].startswith("'=")


@pytest.mark.parametrize("prefix", ["+", "-", "@"])
def test_csv_guards_other_formula_prefixes(store, review_dir, prefix):
    title = f"{prefix}cmd agent based pedestrian evacuation in railway stations"
    add(store, paper("scopus", "1", title, year=2018), paper("wos", "2", title, year=2020))
    dedupe(store)
    (row,) = read_csv(review_dir / "exports" / POSSIBLE_FILE)
    assert row["title_a"].startswith("'" + prefix)


def test_unwritable_csv_does_not_stop_dedupe_and_says_so(store, review_dir):
    (review_dir / "exports" / POSSIBLE_FILE).mkdir()
    a, b = add(store, paper("scopus", "1", year=2018), paper("wos", "2", year=2020))
    c, d = add(
        store,
        paper("ieee", "3", "Deep reinforcement learning for warehouse robot scheduling", doi="10.1000/x"),
        paper("core", "4", "Other words here", doi="10.1000/x"),
    )
    result = dedupe(store)
    assert result["possible_file"] is None
    assert result["possible_duplicates"] == 1
    assert POSSIBLE_FILE in result["note"]
    assert merged(store, c, d)
    assert store.get_meta("dedupe_stale") == "0"


def test_no_csv_without_possible_duplicates(store, review_dir):
    add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"))
    result = dedupe(store)
    assert result["possible_file"] is None
    assert not (review_dir / "exports" / POSSIBLE_FILE).exists()


def test_stale_csv_is_removed_when_nothing_is_left_to_decide(store, review_dir):
    a, b = add(store, paper("scopus", "1", year=2018), paper("wos", "2", year=2020))
    dedupe(store)
    record_decisions(store, merge=[[a, b]])
    result = dedupe(store)
    assert result["possible_duplicates"] == 0
    assert not (review_dir / "exports" / POSSIBLE_FILE).exists()


# ------------------------------------------------------------------ repeat runs


def test_running_dedupe_twice_gives_the_same_result(store):
    add(
        store,
        paper("scopus", "1", doi="10.1000/x"),
        paper("wos", "2", doi="10.1000/x"),
        paper("core", "3"),
        paper("scopus", "4", "Agent-based modelling of pedestrian evacuation in railway stations", year=2018),
        paper("ieee", "5", "Results of the international pedestrian simulation benchmark 2020"),
        paper("wos", "6", "Results of the international pedestrian simulation benchmark 2021"),
    )
    first = dedupe(store)
    first_state, first_links = state(store), links(store)
    second = dedupe(store)
    assert second == first
    assert state(store) == first_state
    assert links(store) == first_links


def test_dedupe_resets_the_stale_flag_and_records_the_time(store):
    add(store, paper("scopus", "1"))
    assert store.get_meta("dedupe_stale") == "1"
    dedupe(store)
    assert store.get_meta("dedupe_stale") == "0"
    assert store.get_meta("dedupe_at")
    assert store.stats()["new_records_since_dedupe"] is False


def test_merge_reasons_are_kept_in_dup_links(store):
    a, b, c = add(
        store,
        paper("scopus", "1", doi="10.1000/x"),
        paper("wos", "2", doi="10.1000/x"),
        paper("core", "3", "Deep reinforcement learning for warehouse robot scheduling"),
    )
    dedupe(store)
    rows = store.db.execute("SELECT a, b, rule, status FROM dup_links").fetchall()
    assert [tuple(r) for r in rows] == [(a, b, "doi", "merged")]


def test_dedupe_is_persisted(store, review_dir):
    a, b = add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"))
    dedupe(store)
    reopened = Store.open(review_dir)
    try:
        assert merged(reopened, a, b)
    finally:
        reopened.close()


# ------------------------------------------------------------- author names


@pytest.mark.parametrize(
    "authors, expected",
    [
        (["Li, X."], {"li"}),
        (["Xin Li"], {"xin", "li"}),
        (["LI X"], {"li"}),
        (["Wu J.", "Smith JA"], {"wu", "smith"}),
        (["Das, Sanjay"], {"das", "sanjay"}),
        (["de Silva, A."], {"silva"}),
        (["Le, T."], {"le"}),
        (["J. A. B."], set()),
        ([], set()),
    ],
)
def test_name_tokens_keep_short_family_names_and_drop_particles(authors, expected):
    import json

    assert name_tokens(json.dumps(authors)) == expected


def test_same_title_by_authors_with_a_two_letter_family_name_merges(store):
    a, b = add(
        store,
        paper("scopus", "1", authors=["Li X."]),
        paper("wos", "2", authors=["Li, X.", "Wu, J."]),
    )
    dedupe(store)
    assert merged(store, a, b)


def test_two_different_short_family_names_do_not_count_as_shared(store):
    a, b = add(
        store,
        paper("scopus", "1", authors=["Li X."]),
        paper("wos", "2", authors=["Wu, J."]),
    )
    dedupe(store)
    assert not merged(store, a, b)
    assert "author" in flagged(store, a, b)["note"]


def test_same_title_without_any_author_names_is_flagged_not_merged(store):
    a, b = add(store, paper("scopus", "1", authors=[]), paper("wos", "2", authors=[]))
    result = dedupe(store)
    assert not merged(store, a, b)
    assert "no author names" in flagged(store, a, b)["note"]
    assert result["possible_duplicates"] == 1


def test_same_doi_merges_without_author_names(store):
    a, b = add(
        store,
        paper("scopus", "1", doi="10.1000/x", authors=[]),
        paper("wos", "2", doi="10.1000/x", authors=[]),
    )
    dedupe(store)
    assert merged(store, a, b)


@pytest.mark.parametrize(
    "a, b",
    [
        ("decoding of mpeg2 video", "decoding of mpeg4 video"),
        ("the h2o cycle", "the h20 cycle"),
        ("windows 10 internals", "windows 11 internals"),
        ("covid19 and schools", "covid21 and schools"),
    ],
)
def test_only_small_edits_refuses_words_whose_numbers_differ(a, b):
    assert not only_small_edits(a, b)


def test_only_small_edits_accepts_a_typo_next_to_a_number():
    assert only_small_edits("simulaton of 5g networks", "simulation of 5g networks")


# ------------------------------------------------- decisions that are settled


def test_groups_kept_apart_are_not_flagged_through_their_other_members(store):
    # a and c share a DOI, b and d share another. The person has said a and b differ:
    # that settles c/d, a/d and c/b too, although all four carry the same title.
    a, b, c, d = add(
        store,
        paper("scopus", "1", doi="10.1000/conf"),
        paper("wos", "2", doi="10.1000/journal"),
        paper("openalex", "3", doi="10.1000/conf"),
        paper("openalex", "4", doi="10.1000/journal"),
    )
    record_decisions(store, keep_apart=[[a, b]])
    result = dedupe(store)
    assert merged(store, a, c) and merged(store, b, d)
    assert not merged(store, a, b)
    assert result["possible_duplicates"] == 0
    assert result["possible_file"] is None


def test_without_the_decision_the_same_groups_are_flagged(store):
    a, b, c, d = add(
        store,
        paper("scopus", "1", doi="10.1000/conf"),
        paper("wos", "2", doi="10.1000/journal"),
        paper("openalex", "3", doi="10.1000/conf"),
        paper("openalex", "4", doi="10.1000/journal"),
    )
    result = dedupe(store)
    assert result["possible_duplicates"] >= 1
    assert all("DOI" in example["why_not_merged"] for example in result["possible_examples"])


def test_merge_decision_settles_a_flagged_pair(store):
    a, b = add(store, paper("scopus", "1", year=2018), paper("wos", "2", year=2020))
    assert dedupe(store)["possible_duplicates"] == 1
    record_decisions(store, merge=[[a, b]])
    result = dedupe(store)
    assert merged(store, a, b)
    assert result["possible_duplicates"] == 0
    assert result["merged_by"] == {"your decision": 1}


# ------------------------------------------------- decisions that cannot be


def manual_links(store: Store) -> list[tuple]:
    return [tuple(r) for r in store.db.execute("SELECT a, b, status FROM dup_links WHERE rule = 'manual' ORDER BY a, b")]


def test_a_wrong_pair_saves_none_of_the_decisions(store):
    a, b = add(store, paper("scopus", "1"), paper("wos", "2", "Other title words here"))
    with pytest.raises(ReviewError):
        record_decisions(store, merge=[[a, b], [a, 999]])
    store.db.commit()
    assert manual_links(store) == []


def test_pair_listed_to_merge_and_to_keep_apart_is_refused(store):
    a, b = add(store, paper("scopus", "1"), paper("wos", "2"))
    with pytest.raises(ReviewError) as info:
        record_decisions(store, merge=[[a, b]], keep_apart=[[b, a]])
    assert "both" in str(info.value)
    assert manual_links(store) == []


def test_decisions_that_contradict_each_other_are_refused(store):
    a, b, c = add(
        store,
        paper("scopus", "1", "Some first title of a paper"),
        paper("wos", "2", "Another title entirely here"),
        paper("core", "3", "A third and unrelated title"),
    )
    with pytest.raises(ReviewError) as info:
        record_decisions(store, merge=[[a, b], [b, c]], keep_apart=[[a, c]])
    assert "contradict" in str(info.value)
    assert manual_links(store) == []


def test_new_decision_that_contradicts_an_earlier_one_is_refused(store):
    a, b, c = add(
        store,
        paper("scopus", "1", "Some first title of a paper"),
        paper("wos", "2", "Another title entirely here"),
        paper("core", "3", "A third and unrelated title"),
    )
    record_decisions(store, merge=[[a, b]], keep_apart=[[a, c]])
    with pytest.raises(ReviewError):
        record_decisions(store, merge=[[b, c]])
    assert manual_links(store) == [(a, b, "merged"), (a, c, "distinct")]


def test_changing_a_decision_is_not_a_contradiction(store):
    a, b = add(store, paper("scopus", "1"), paper("wos", "2"))
    record_decisions(store, keep_apart=[[a, b]])
    assert record_decisions(store, merge=[[a, b]]) == 1
    assert manual_links(store) == [(a, b, "merged")]


def test_the_same_pair_twice_counts_once(store):
    a, b = add(store, paper("scopus", "1"), paper("wos", "2"))
    assert record_decisions(store, merge=[[a, b], [b, a]]) == 1


def test_stale_csv_that_cannot_be_removed_does_not_stop_dedupe(store, review_dir):
    (review_dir / "exports" / POSSIBLE_FILE).mkdir()
    add(store, paper("scopus", "1", doi="10.1000/x"), paper("wos", "2", doi="10.1000/x"))
    result = dedupe(store)
    assert result["possible_duplicates"] == 0
    assert result["possible_file"] is None
