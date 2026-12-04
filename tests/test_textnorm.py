from __future__ import annotations

import pytest

from litquery.textnorm import (
    as_list,
    author_key,
    clean_abstract,
    clean_text,
    drop_repeated_authors,
    normalize_doi,
    normalize_title,
    shorten,
    strip_accents,
    surname,
    to_int,
    year_of,
)

# ------------------------------------------------------------- clean_text


def test_clean_text_none_stays_none():
    assert clean_text(None) is None


@pytest.mark.parametrize("value", ["", "   ", "\n\t", "<p></p>"])
def test_clean_text_blank_becomes_none(value):
    assert clean_text(value) is None


def test_clean_text_unescapes_entities():
    assert clean_text("Smith &amp; Jones &quot;quoted&quot; &#233;t&eacute;") == 'Smith & Jones "quoted" été'


def test_clean_text_drops_html_tags():
    assert clean_text("A study of <i>in vitro</i> models") == "A study of in vitro models"


def test_clean_text_drops_jats_tags():
    text = "<jats:title>Abstract</jats:title><jats:p>We simulate traffic.</jats:p>"
    assert clean_text(text) == "Abstract We simulate traffic."


def test_clean_text_drops_tags_with_attributes():
    assert clean_text('<span class="x" id=\'y\'>word</span>') == "word"


def test_clean_text_drops_self_closing_tags():
    assert clean_text("line one<br/>line two<br />") == "line one line two"


def test_clean_text_drops_escaped_markup():
    assert clean_text("&lt;i&gt;in vitro&lt;/i&gt; models") == "in vitro models"


def test_clean_text_keeps_spaced_comparison_signs():
    assert clean_text("a < b and c > d") == "a < b and c > d"


def test_clean_text_keeps_escaped_spaced_comparison_signs():
    assert clean_text("a &lt; b and c &gt; d") == "a < b and c > d"


def test_clean_text_keeps_p_value_comparisons():
    assert clean_text("significant (p<0.05) and large (n>100)") == "significant (p<0.05) and large (n>100)"


def test_clean_text_keeps_unspaced_comparison_signs():
    assert clean_text("if a<b and c>d then") == "if a<b and c>d then"


def test_clean_text_sub_tag_is_removed():
    assert "sub" not in clean_text("CO<sub>2</sub> emissions")


def test_clean_text_inline_tags_do_not_split_words():
    assert clean_text("CO<sub>2</sub> emissions") == "CO2 emissions"
    assert clean_text("H<sub>2</sub>O and E=mc<sup>2</sup>") == "H2O and E=mc2"


def test_clean_text_collapses_whitespace():
    assert clean_text("  many \n\n  spaces\there  ") == "many spaces here"


def test_clean_text_accepts_non_strings():
    assert clean_text(2021) == "2021"


# ---------------------------------------------------------- clean_abstract


@pytest.mark.parametrize(
    "delivered, expected",
    [
        ("Abstract: A Digital Twin (DT) is a virtual copy.", "A Digital Twin (DT) is a virtual copy."),
        ("abstract: lower case heading and text.", "lower case heading and text."),
        ("Abstract. We present a model.", "We present a model."),
        ("Abstract—This paper presents a model.", "This paper presents a model."),
        ("Abstract – This paper presents a model.", "This paper presents a model."),
        ("Abstract-This paper presents a model.", "This paper presents a model."),
        ("Abstract - This paper presents a model.", "This paper presents a model."),
        ("ABSTRACT In Warehouse Logistics (WL), adoption grows.", "In Warehouse Logistics (WL), adoption grows."),
        ("ABSTRACT Warehouses store goods.", "Warehouses store goods."),
        ("ABSTRACT: Warehouses store goods.", "Warehouses store goods."),
        ("Abstract In the Logistics 4.0 era, demand grows.", "In the Logistics 4.0 era, demand grows."),
        ("Abstract The concept of industry 4.0 is broad.", "The concept of industry 4.0 is broad."),
        ("Abstract With the growth of logistics, needs rise.", "With the growth of logistics, needs rise."),
        ("Abstract Background: Asset tracking matters.", "Background: Asset tracking matters."),
        ("<jats:p>Abstract: Marked up &amp; labelled.</jats:p>", "Marked up & labelled."),
    ],
)
def test_clean_abstract_drops_the_heading(delivered, expected):
    assert clean_abstract(delivered) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Abstract Meaning Representation (AMR) is a semantic formalism.",
        "Abstract interpretation is a theory of sound approximation.",
        "Abstract Interpretation is a theory of sound approximation.",
        "Abstract Art was a movement of the twentieth century.",
        "Abstract-interpretation-based analysers scale to large programs.",
        "ABSTRACT INTERPRETATION IS A THEORY OF SOUND APPROXIMATION.",
        "Abstract Syntax Trees represent the structure of programs.",
        "Abstractions help engineers to reason about large systems.",
        "Abstract Inbound logistics is a vital step in warehousing.",  # a heading, but not surely one
        "Purpose The purpose of this study is to analyse a warehouse.",
        "Na+ channels open.",
    ],
)
def test_clean_abstract_keeps_text_that_may_belong_to_the_abstract(text):
    assert clean_abstract(text) == text


@pytest.mark.parametrize(
    "note",
    [
        "[No abstract available]",
        "No abstract available.",
        "No abstract is available for this article.",
        "Abstract not available",
        "Abstract is unavailable for this record.",
        "Abstract: not available",
        "Not available",
        "N/A",
        "n/a",
        "NA",
        "None",
        "null",
        "Abstract",
        "Abstract.",
        "ABSTRACT:",
        "",
        "  <p> </p> ",
        None,
    ],
)
def test_clean_abstract_gives_none_for_notes_in_place_of_an_abstract(note):
    assert clean_abstract(note) is None


def test_clean_abstract_keeps_a_real_abstract_that_starts_like_a_note():
    text = (
        "No abstract model of the warehouse was needed: the simulation reads the layout, the "
        "orders and the shift plan straight from the planning system."
    )
    assert clean_abstract(text) == text


# -------------------------------------------------------- normalize_title


def test_normalize_title_lower_case_letters_digits_single_spaces():
    assert normalize_title("Agent-Based Modelling: A Review (2nd ed.)") == "agent based modelling a review 2nd ed"


def test_normalize_title_strips_accents():
    assert normalize_title("Café Résumé Naïve") == "cafe resume naive"


def test_normalize_title_ignores_markup_and_entities():
    assert normalize_title("<i>In vitro</i> &amp; in vivo") == normalize_title("In vitro & in vivo")


def test_normalize_title_same_for_case_and_punctuation_variants():
    assert normalize_title("Digital Twins—A Survey!") == normalize_title("digital twins: a survey")


def test_normalize_title_of_none_is_empty():
    assert normalize_title(None) == ""
    assert normalize_title("") == ""


def test_normalize_title_same_with_and_without_sub_markup():
    assert normalize_title("Capturing CO<sub>2</sub> from air") == normalize_title("Capturing CO2 from air")


# ---------------------------------------------------------- normalize_doi


@pytest.mark.parametrize(
    "value",
    [
        "10.1000/xyz.123",
        "https://doi.org/10.1000/xyz.123",
        "http://dx.doi.org/10.1000/xyz.123",
        "https://doi.org/10.1000/XYZ.123",
        "doi:10.1000/xyz.123",
        "DOI: 10.1000/xyz.123",
        "  10.1000/XYZ.123  ",
        "10.1000/xyz.123.",
        "10.1000/xyz.123,",
        "10.1000/xyz.123;",
        "(10.1000/xyz.123)",
        "[doi:10.1000/xyz.123]",
        "<10.1000/xyz.123>",
        '"10.1000/xyz.123"',
    ],
)
def test_normalize_doi_forms(value):
    assert normalize_doi(value) == "10.1000/xyz.123"


def test_normalize_doi_keeps_balanced_brackets_inside():
    assert normalize_doi("10.1016/S0140-6736(20)30183-5") == "10.1016/s0140-6736(20)30183-5"


def test_normalize_doi_keeps_balanced_brackets_and_strips_outer_ones():
    assert normalize_doi("(https://doi.org/10.1016/S0140-6736(20)30183-5).") == "10.1016/s0140-6736(20)30183-5"


def test_normalize_doi_keeps_sici_style_doi():
    doi = "10.1002/(sici)1097-4636(199601)30:1<1::aid-jbm1>3.0.co;2-n"
    assert normalize_doi(doi.upper()) == doi


@pytest.mark.parametrize("value", [None, "", "not a doi", "10.12/too-short-prefix", "https://example.org/paper", 12345])
def test_normalize_doi_non_dois_give_none(value):
    assert normalize_doi(value) is None


def test_normalize_doi_finds_doi_inside_text():
    assert normalize_doi("Available at https://doi.org/10.5555/ABC-1 (open access)") == "10.5555/abc-1"


# ---------------------------------------------------------------- surname


@pytest.mark.parametrize(
    "author, expected",
    [
        ("Smith, John", "Smith"),
        ("Smith, J.", "Smith"),
        ("John Smith", "Smith"),
        ("Smith J.", "Smith"),
        ("Smith JD", "Smith"),
        ("Smith J.-P.", "Smith"),
        ("J. Smith", "Smith"),
        ("J.D. Zamfirescu-Pereira", "Zamfirescu-Pereira"),
        ("Zamfirescu-Pereira, J.D.", "Zamfirescu-Pereira"),
        ("Müller, Hans", "Müller"),
        ("Plato", "Plato"),
        ("  Smith, John  ", "Smith"),
        ("van Gogh, Vincent", "van Gogh"),
    ],
)
def test_surname(author, expected):
    assert surname(author) == expected


@pytest.mark.parametrize("author", ["", "   ", None])
def test_surname_of_empty_is_empty(author):
    assert surname(author) == ""


# ------------------------------------------------------------- author_key


def test_author_key_same_for_common_author_formats():
    forms = ["Smith, John", "John Smith", "Smith J.", "J. Smith", "SMITH, JOHN", "Smith JD"]
    assert {author_key([form]) for form in forms} == {"smith"}


def test_author_key_strips_accents():
    assert author_key(["José García"]) == "garcia"
    assert author_key(["Müller, Hans"]) == author_key(["Hans Muller"]) == "muller"


def test_author_key_drops_hyphens_and_spaces():
    assert author_key(["J.D. Zamfirescu-Pereira"]) == "zamfirescupereira"


def test_author_key_uses_first_author_only():
    assert author_key(["Smith, John", "Doe, Jane"]) == "smith"


def test_author_key_skips_authors_without_letters():
    assert author_key(["", "   ", "Doe, Jane"]) == "doe"


@pytest.mark.parametrize("authors", [None, [], [""]])
def test_author_key_of_nothing_is_empty(authors):
    assert author_key(authors) == ""


def test_author_key_same_for_name_with_particle_in_all_formats():
    keys = {author_key(["Vincent van Gogh"]), author_key(["van Gogh, Vincent"]), author_key(["van Gogh V."])}
    assert len(keys) == 1


# --------------------------------------------------- drop_repeated_authors


def test_drop_repeated_authors_removes_the_same_name_in_the_other_order():
    assert drop_repeated_authors(["Alessandro Pracucci", "Pracucci, Alessandro"]) == ["Alessandro Pracucci"]
    assert drop_repeated_authors(["Pracucci, Alessandro", "Alessandro Pracucci"]) == ["Pracucci, Alessandro"]


def test_drop_repeated_authors_ignores_case_accents_and_punctuation():
    authors = ["Rosario Domingo", "Joaquín S. Félix-Cigalat", "FELIX-CIGALAT, Joaquin S"]
    assert drop_repeated_authors(authors) == ["Rosario Domingo", "Joaquín S. Félix-Cigalat"]


def test_drop_repeated_authors_keeps_two_entries_written_the_same_way():
    # Two people can share a name; only the change of order marks a repeat.
    assert drop_repeated_authors(["Wei Li", "Wei Li"]) == ["Wei Li", "Wei Li"]
    assert drop_repeated_authors(["Li, Wei", "Li, Wei"]) == ["Li, Wei", "Li, Wei"]


def test_drop_repeated_authors_keeps_names_that_differ_once_put_in_order():
    assert drop_repeated_authors(["Li Wei", "Li, Wei"]) == ["Li Wei", "Li, Wei"]
    assert drop_repeated_authors(["Rosario Domingo", "Domingo Navas, María Rosario"]) == [
        "Rosario Domingo",
        "Domingo Navas, María Rosario",
    ]


def test_drop_repeated_authors_keeps_names_in_other_scripts_and_empty_lists():
    authors = ["А. Р. Бахтизин", "Бекларян Гаянэ Левоновна", "王伟", "伟, 王"]
    assert drop_repeated_authors(authors) == authors
    assert drop_repeated_authors([]) == []


# ----------------------------------------------------------- strip_accents


def test_strip_accents():
    assert strip_accents("Éléonore Ångström") == "Eleonore Angstrom"


# ----------------------------------------------------------------- to_int


@pytest.mark.parametrize("value, expected", [(5, 5), ("12", 12), (" 7 ", 7), ("-3", -3), ("0", 0)])
def test_to_int_numbers(value, expected):
    assert to_int(value) == expected


@pytest.mark.parametrize("value", [None, "", "abc", "12 pages", [], {}])
def test_to_int_non_numbers_give_none(value):
    assert to_int(value) is None


# ---------------------------------------------------------------- year_of


@pytest.mark.parametrize(
    "value, expected",
    [
        (2021, 2021),
        ("2021", 2021),
        ("2021-05-03", 2021),
        ("May 2019", 2019),
        ("[2018, 4, 1]", 2018),
        ("published 1999; reprinted 2005", 1999),
        (1500, 1500),
        (2100, 2100),
    ],
)
def test_year_of_finds_the_year(value, expected):
    assert year_of(value) == expected


@pytest.mark.parametrize("value", [None, "", "no year here", 1499, 2101, 21, "12021", "page 123456"])
def test_year_of_without_plausible_year_gives_none(value):
    assert year_of(value) is None


# ---------------------------------------------------------------- as_list


def test_as_list_none_is_empty():
    assert as_list(None) == []


def test_as_list_wraps_a_single_value():
    assert as_list("a") == ["a"]
    assert as_list({"k": 1}) == [{"k": 1}]


def test_as_list_turns_tuple_into_list():
    assert as_list(("a", "b")) == ["a", "b"]


def test_as_list_returns_a_copy_of_a_list():
    original = ["a"]
    result = as_list(original)
    assert result == ["a"]
    assert result is not original


# ---------------------------------------------------------------- shorten


def test_shorten_none_stays_none():
    assert shorten(None, 10) is None


def test_shorten_leaves_short_text_alone():
    assert shorten("short text", 10) == "short text"


def test_shorten_cuts_at_a_word_boundary_and_marks_the_cut():
    assert shorten("alpha beta gamma delta", 13) == "alpha beta ..."


def test_shorten_drops_trailing_punctuation_before_the_marker():
    assert shorten("alpha, beta gamma", 9) == "alpha ..."


def test_shorten_keeps_a_long_first_word():
    assert shorten("supercalifragilistic word", 5) == "super ..."


def test_shorten_keeps_a_word_that_ends_exactly_at_the_limit():
    assert shorten("hello world foo", 11) == "hello world ..."
