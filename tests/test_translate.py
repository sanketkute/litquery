"""The neutral search string as each database receives it."""

from __future__ import annotations

import httpx
import pytest

from helpers import make_http, make_keys
from litquery.query import QueryError, parse
from litquery.sources import SEARCHABLE, TranslationError, build_sources

FULL = '("digital twin*" OR "cyber-physical system") AND (simulat* OR model*) AND manufacturing NOT healthcare'
PLAIN = '"discrete event simulation" AND ("large language model" OR LLM)'


@pytest.fixture
def sources(tmp_path):
    http = make_http(lambda request: httpx.Response(500), tmp_path)
    return build_sources(http, make_keys())


def translate(sources, name, text, **kwargs):
    node, _ = parse(text)
    return sources[name].translate(node, **kwargs)


def test_scopus_title_abstract_keywords(sources):
    tr = translate(sources, "scopus", FULL, year_from=2019, year_to=2026)
    assert tr.native == (
        'TITLE-ABS-KEY((("digital twin*" OR "cyber-physical system") AND (simulat* OR model*) '
        "AND manufacturing) AND NOT healthcare) AND PUBYEAR > 2018 AND PUBYEAR < 2027"
    )
    assert tr.params == {}
    assert not tr.approximate


def test_scopus_other_field_scopes(sources):
    assert translate(sources, "scopus", PLAIN, fields="title").native == (
        'TITLE("discrete event simulation" AND ("large language model" OR LLM))'
    )


def test_scopus_title_and_abstract_puts_the_fields_on_every_term(sources):
    # TITLE(a AND b) OR ABS(a AND b) would miss a paper with a in the title and b in the abstract.
    both = translate(sources, "scopus", "simulation AND twin", fields="title_abs").native
    assert both == "((TITLE(simulation) OR ABS(simulation)) AND (TITLE(twin) OR ABS(twin)))"
    one = translate(sources, "scopus", '"digital twin"', fields="title_abs", year_from=2020).native
    assert one == '(TITLE("digital twin") OR ABS("digital twin")) AND PUBYEAR > 2019'
    either = translate(sources, "scopus", "twin OR shadow NOT health", fields="title_abs", year_to=2024)
    assert either.native == (
        "((TITLE(twin) OR ABS(twin)) OR ((TITLE(shadow) OR ABS(shadow)) AND NOT "
        "(TITLE(health) OR ABS(health)))) AND PUBYEAR < 2025"
    )


def test_scopus_wildcard_notes(sources):
    assert translate(sources, "scopus", "*tocopherol AND behav*").warnings == []
    notes = translate(sources, "scopus", "ab* AND art-*").warnings
    assert any("at least 3 characters" in note for note in notes)
    assert any("follows a hyphen or a dot" in note for note in notes)


def test_scopus_one_sided_year_limits(sources):
    assert translate(sources, "scopus", "simulation", year_from=2020).native.endswith("AND PUBYEAR > 2019")
    assert translate(sources, "scopus", "simulation", year_to=2020).native.endswith("AND PUBYEAR < 2021")


def test_wos_topic_search(sources):
    tr = translate(sources, "wos", FULL, year_from=2019, year_to=2026)
    assert tr.native == (
        'TS=((("digital twin*" OR "cyber-physical system") AND (simulat* OR model*) '
        "AND manufacturing) NOT healthcare) AND PY=(2019-2026)"
    )
    assert any("Keywords Plus" in note for note in tr.warnings)


def test_wos_title_and_title_abstract(sources):
    assert translate(sources, "wos", PLAIN, fields="title").native.startswith("TI=(")
    tr = translate(sources, "wos", PLAIN, fields="title_abs")
    assert tr.native.startswith("TS=(")
    assert any("no title-plus-abstract field" in note for note in tr.warnings)


def test_ieee_all_metadata_scope_goes_in_querytext(sources):
    # The meta_data parameter finds nothing for a query in brackets; querytext matches the website.
    tr = translate(sources, "ieee", PLAIN, year_from=2019, year_to=2026)
    assert tr.native == '("discrete event simulation" AND ("large language model" OR LLM))'
    assert tr.params == {"search_param": "querytext", "start_year": 2019, "end_year": 2026}
    assert not tr.approximate
    assert any("All Metadata" in note for note in tr.warnings)


def test_ieee_field_search_uses_field_names(sources):
    tr = translate(sources, "ieee", "rfid AND sensor", fields="title")
    assert tr.native == '("Document Title":rfid AND "Document Title":sensor)'
    assert tr.params["search_param"] == "querytext"
    assert not tr.approximate
    both = translate(sources, "ieee", "rfid", fields="title_abs")
    assert both.native == '(("Document Title":rfid OR "Abstract":rfid))'
    assert not both.approximate


def test_ieee_warns_about_its_wildcard_limits(sources):
    tr = translate(sources, "ieee", FULL)
    text = " ".join(tr.warnings)
    assert "at most 2 truncated terms" in text
    assert "inside a quoted phrase" in text


def test_semanticscholar_bulk_syntax(sources):
    tr = translate(sources, "semanticscholar", FULL, year_from=2019, year_to=2026)
    assert tr.native == (
        '(("digital twin*" | "cyber-physical system") + (simulat* | model*) + manufacturing) -healthcare'
    )
    assert tr.params == {"year": "2019-2026"}


def test_semanticscholar_open_year_ranges_and_title_scope(sources):
    assert translate(sources, "semanticscholar", "simulation", year_from=2020).params == {"year": "2020-"}
    assert translate(sources, "semanticscholar", "simulation", year_to=2020).params == {"year": "-2020"}
    tr = translate(sources, "semanticscholar", "simulation", fields="title")
    assert tr.approximate


def test_semanticscholar_quotes_terms_with_operator_characters(sources):
    tr = translate(sources, "semanticscholar", "C++ OR agent-based OR R&D")
    assert tr.native == '"C++" | agent-based | "R&D"'


def test_openalex_without_wildcards_uses_the_stemmed_index(sources):
    tr = translate(sources, "openalex", PLAIN, year_from=2019, year_to=2026)
    assert tr.native == (
        'title_abstract_keywords.search:("discrete event simulation" AND ("large language model" OR LLM)),'
        "publication_year:2019-2026"
    )


def test_openalex_sends_only_wildcard_parts_to_the_exact_index(sources):
    tr = translate(sources, "openalex", FULL, year_from=2019, year_to=2026)
    assert tr.native == (
        "title_abstract_keywords.search:(manufacturing NOT healthcare),"
        'title_abstract_keywords.search.exact:(("digital twin*" OR "cyber-physical system") '
        "AND (simulat* OR model*)),"
        "publication_year:2019-2026"
    )
    assert any("exact-word index" in note for note in tr.warnings)


def test_openalex_exclusion_with_wildcard_needs_the_exact_index(sources):
    tr = translate(sources, "openalex", "simulation NOT medic*", fields="title_abs")
    assert tr.native == "title_and_abstract.search.exact:(simulation NOT medic*)"
    tr = translate(sources, "openalex", "simulat* NOT medical", fields="title")
    assert tr.native == "title.search.exact:(simulat* NOT medical)"


def test_openalex_year_limits_and_filter_safe_phrases(sources):
    assert translate(sources, "openalex", "simulation", year_from=2020).native.endswith("publication_year:>2019")
    assert translate(sources, "openalex", "simulation", year_to=2020).native.endswith("publication_year:<2021")
    tr = translate(sources, "openalex", '"simulation, modelling: a review"')
    assert tr.native == 'title_abstract_keywords.search:("simulation modelling a review")'


def test_openalex_refuses_a_leading_wildcard(sources):
    with pytest.raises(TranslationError, match="start of a word"):
        translate(sources, "openalex", "*ology")


def test_core_puts_the_field_on_every_term(sources):
    tr = translate(sources, "core", PLAIN, year_from=2019, year_to=2026)
    assert tr.native == (
        '((title:"discrete event simulation" OR abstract:"discrete event simulation") AND '
        '((title:"large language model" OR abstract:"large language model") OR '
        "(title:LLM OR abstract:LLM))) AND yearPublished>=2019 AND yearPublished<=2026"
    )
    title_only = translate(sources, "core", "agent-based AND model", fields="title")
    assert title_only.native == 'title:"agent-based" AND title:model'


def test_core_refuses_what_it_cannot_do(sources):
    with pytest.raises(TranslationError, match="NOT"):
        translate(sources, "core", "simulation NOT medical")
    with pytest.raises(TranslationError, match="wildcards"):
        translate(sources, "core", "simulat*")


def test_every_source_rejects_bad_settings(sources):
    node, _ = parse("simulation")
    for name in SEARCHABLE:
        with pytest.raises(QueryError):
            sources[name].translate(node, fields="everything")
        with pytest.raises(QueryError):
            sources[name].translate(node, year_from=2025, year_to=2020)


def test_native_queries_pass_through_with_year_limits(sources):
    assert sources["scopus"].native("TITLE(x)", year_from=2020, year_to=2021).native == (
        "(TITLE(x)) AND PUBYEAR > 2019 AND PUBYEAR < 2022"
    )
    assert sources["wos"].native("TI=(x)", year_from=2020).native.startswith("(TI=(x)) AND PY=(2020-")
    ieee = sources["ieee"].native('"Abstract":x', year_to=2021)
    assert ieee.native == '("Abstract":x)'
    assert ieee.params == {"search_param": "querytext", "end_year": 2021}
    assert sources["semanticscholar"].native("a | b", year_from=2020).params == {"year": "2020-"}
    assert sources["openalex"].native("title.search:x", year_from=2020, year_to=2021).native == (
        "title.search:x,publication_year:2020-2021"
    )
    assert sources["core"].native("title:x", year_from=2020).native == "(title:x) AND yearPublished>=2020"
