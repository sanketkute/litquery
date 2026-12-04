from __future__ import annotations

import pytest

from litquery.query import (
    And,
    AndNot,
    Or,
    Phrase,
    QueryError,
    Renderer,
    Term,
    canonical,
    leaves,
    parse,
)


def tree(text: str):
    node, _warnings = parse(text)
    return node


def warnings_of(text: str) -> list[str]:
    _node, warnings = parse(text)
    return warnings


def error_of(text: str) -> str:
    with pytest.raises(QueryError) as info:
        parse(text)
    return str(info.value)


# ---------------------------------------------------------------- atoms


def test_single_word_is_a_term():
    assert tree("simulation") == Term("simulation")


def test_quoted_words_are_a_phrase():
    assert tree('"digital twin"') == Phrase("digital twin")


def test_whitespace_inside_a_phrase_is_collapsed():
    assert tree('"  digital \t  twin "') == Phrase("digital twin")


def test_operator_word_inside_quotes_is_a_phrase_not_an_operator():
    assert tree('"AND"') == Phrase("AND")
    assert tree('"or"') == Phrase("or")


def test_surrounding_whitespace_is_ignored():
    assert tree("   simulation  \n") == Term("simulation")


def test_brackets_around_a_single_term_are_dropped():
    assert tree("((simulation))") == Term("simulation")


def test_word_with_hyphen_and_apostrophe_is_one_term():
    assert tree("agent-based") == Term("agent-based")
    assert tree("Fitts'") == Term("Fitts'")


def test_accented_word_is_accepted():
    assert tree("Fahrzeugsimulation-für-Ärzte") == Term("Fahrzeugsimulation-für-Ärzte")


# ------------------------------------------------------------- operators


def test_and():
    assert tree("a AND b") == And((Term("a"), Term("b")))


def test_or():
    assert tree("a OR b") == Or((Term("a"), Term("b")))


def test_not():
    assert tree("a NOT b") == AndNot(Term("a"), Term("b"))


def test_and_not_means_the_same_as_not():
    assert tree("a AND NOT b") == tree("a NOT b")


def test_a_and_b_not_c_groups_as_a_and_b_then_not_c():
    assert tree("a AND b NOT c") == AndNot(And((Term("a"), Term("b"))), Term("c"))


def test_not_excludes_a_bracketed_group():
    assert tree("a NOT (b OR c)") == AndNot(Term("a"), Or((Term("b"), Term("c"))))


def test_chained_ands_are_flattened():
    assert tree("a AND b AND c AND d") == And((Term("a"), Term("b"), Term("c"), Term("d")))


def test_chained_ors_are_flattened():
    assert tree("a OR b OR c") == Or((Term("a"), Term("b"), Term("c")))


def test_bracketed_and_inside_and_is_flattened():
    assert tree("a AND (b AND c)") == And((Term("a"), Term("b"), Term("c")))


def test_bracketed_or_inside_or_is_flattened():
    assert tree("(a OR b) OR c") == Or((Term("a"), Term("b"), Term("c")))


def test_or_inside_and_is_kept_as_a_group():
    assert tree("(a OR b) AND c") == And((Or((Term("a"), Term("b"))), Term("c")))


def test_nested_brackets():
    assert tree('((a OR "b c") AND (d OR (e AND f)))') == And(
        (
            Or((Term("a"), Phrase("b c"))),
            Or((Term("d"), And((Term("e"), Term("f"))))),
        )
    )


def test_operators_next_to_brackets_without_spaces():
    assert tree("(a OR b)AND(c OR d)") == And((Or((Term("a"), Term("b"))), Or((Term("c"), Term("d")))))


# ------------------------------------------------------------ precedence


def test_and_binds_tighter_than_or_on_the_right():
    assert tree("a OR b AND c") == Or((Term("a"), And((Term("b"), Term("c")))))


def test_and_binds_tighter_than_or_on_the_left():
    assert tree("a AND b OR c") == Or((And((Term("a"), Term("b"))), Term("c")))


def test_mixing_and_with_or_without_brackets_warns():
    warnings = warnings_of("a OR b AND c")
    assert len(warnings) == 1
    assert "AND" in warnings[0] and "OR" in warnings[0] and "bracket" in warnings[0].lower()


def test_mixing_with_and_first_also_warns():
    assert len(warnings_of("a AND b OR c")) == 1


def test_mixing_not_with_or_without_brackets_warns():
    assert warnings_of("a NOT b OR c")


def test_brackets_make_the_mix_explicit_so_no_warning():
    assert warnings_of("(a AND b) OR c") == []
    assert warnings_of("a AND (b OR c)") == []


def test_plain_queries_have_no_warnings():
    assert warnings_of("a AND b AND c") == []
    assert warnings_of("a OR b OR c") == []
    assert warnings_of("a") == []


def test_mix_inside_brackets_is_also_warned():
    assert warnings_of("x AND (a OR b AND c)")


# ---------------------------------------------------------------- quotes


def test_curly_double_quotes_make_a_phrase():
    assert tree("“digital twin”") == Phrase("digital twin")


def test_german_low_high_quotes_make_a_phrase():
    assert tree("„digital twin“") == Phrase("digital twin")


def test_guillemets_make_a_phrase():
    assert tree("«digital twin»") == Phrase("digital twin")


def test_curly_apostrophe_in_a_word_is_accepted():
    assert tree("Fitts’") == Term("Fitts'")


def test_curly_quotes_in_a_larger_query():
    assert tree("“machine learning” AND simulation") == And((Phrase("machine learning"), Term("simulation")))


# ------------------------------------------------------------- wildcards


def test_truncation_star_is_kept_in_the_term():
    assert tree("simulat*") == Term("simulat*")


def test_term_with_star_is_a_wildcard():
    assert tree("simulat*").wildcard is True


def test_term_with_question_mark_is_a_wildcard():
    node = tree("organi?ation")
    assert node == Term("organi?ation")
    assert node.wildcard is True


def test_plain_term_is_not_a_wildcard():
    assert Term("simulation").wildcard is False


def test_phrase_with_star_is_a_wildcard():
    node = tree('"machine learn*"')
    assert isinstance(node, Phrase)
    assert node.wildcard is True


def test_plain_phrase_is_not_a_wildcard():
    assert Phrase("machine learning").wildcard is False


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("word, capital", [("and", "AND"), ("or", "OR"), ("not", "NOT"), ("And", "AND"), ("Or", "OR")])
def test_lower_case_operator_is_refused_with_a_hint(word, capital):
    message = error_of(f"a {word} b")
    assert capital in message
    assert "capitals" in message
    assert "quotes" in message


def test_unclosed_quote():
    assert "quotation mark" in error_of('"digital twin')


def test_unclosed_quote_after_a_term():
    assert "quotation mark" in error_of('simulation AND "digital twin')


def test_lone_quote_at_the_end():
    assert "quotation mark" in error_of('simulation "')


def test_unclosed_bracket():
    message = error_of("(a OR b")
    assert "bracket" in message and "never closed" in message


def test_unclosed_nested_bracket():
    assert "never closed" in error_of("((a OR b) AND c")


def test_extra_closing_bracket():
    message = error_of("a OR b)")
    assert "closing bracket" in message


def test_empty_brackets():
    assert "bracket" in error_of("()")


def test_two_terms_without_an_operator():
    message = error_of("digital twin")
    assert "twin" in message
    assert "AND" in message and "OR" in message
    assert "quotes" in message


def test_term_followed_by_bracket_without_operator():
    message = error_of("a (b OR c)")
    assert "without AND or OR" in message


def test_bracket_followed_by_term_without_operator():
    message = error_of("(a OR b) c")
    assert '"c"' in message


@pytest.mark.parametrize("text", ["NOT survey", "a OR NOT b", "a AND (NOT b)"])
def test_not_without_something_before_it_is_refused_with_a_hint(text):
    message = error_of(text)
    assert "NOT stands where a search term was expected" in message
    assert "wanted NOT unwanted" in message


@pytest.mark.parametrize("text", ['"--"', '"..."', 'a AND "- -"'])
def test_phrase_without_letter_or_digit_is_refused(text):
    assert "no letter or digit" in error_of(text)


@pytest.mark.parametrize("text", ["--", "a AND ...", "&", "'"])
def test_term_without_letter_or_digit_is_refused(text):
    assert "no letter or digit" in error_of(text)


@pytest.mark.parametrize("text", ["C++", "R&D", "3-D", "x", "7"])
def test_short_terms_with_a_letter_or_digit_are_fine(text):
    assert tree(text) == Term(text)


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_search_string(text):
    assert "empty" in error_of(text)


@pytest.mark.parametrize("text", ["a AND", "a OR", "a NOT", "a AND NOT"])
def test_dangling_operator_at_the_end(text):
    assert "ends where a term was expected" in error_of(text)


@pytest.mark.parametrize("text", ["AND a", "OR a", "a AND OR b"])
def test_operator_where_a_term_was_expected(text):
    assert "where a search term was expected" in error_of(text)


@pytest.mark.parametrize("text", ['""', '"   "', 'a AND ""'])
def test_empty_quotes(text):
    assert "Empty quotation marks" in error_of(text)


@pytest.mark.parametrize("text", ["title:simulation", "a=b", "price$", "[a]", "{a}", "a;b", "50%"])
def test_illegal_character_is_refused_and_named(text):
    message = error_of(text)
    assert f'"{text}"' in message
    assert "quotes" in message


@pytest.mark.parametrize("text", ["*", "a AND *", "?", "**"])
def test_lone_wildcard_is_refused(text):
    assert "wildcard needs letters" in error_of(text)


def test_query_error_is_a_value_error():
    assert issubclass(QueryError, ValueError)


# ---------------------------------------------------------------- leaves


def test_leaves_lists_every_term_and_phrase_in_order():
    node = tree('(a OR "b c") AND d NOT (e OR f*)')
    assert list(leaves(node)) == [Term("a"), Phrase("b c"), Term("d"), Term("e"), Term("f*")]


def test_leaves_of_a_single_term():
    assert list(leaves(Term("x"))) == [Term("x")]


# -------------------------------------------------------------- rendering


def test_canonical_of_a_term_has_no_brackets():
    assert canonical(tree("simulation")) == "simulation"


def test_canonical_quotes_phrases():
    assert canonical(tree("“digital   twin”")) == '"digital twin"'


def test_canonical_top_level_is_not_bracketed():
    assert canonical(tree("a AND b AND c")) == "a AND b AND c"


def test_canonical_makes_precedence_explicit():
    assert canonical(tree("a OR b AND c")) == "a OR (b AND c)"


def test_canonical_writes_not_as_and_not():
    assert canonical(tree("a NOT b")) == "a AND NOT b"


def test_canonical_brackets_the_left_side_of_and_not_when_it_is_a_group():
    assert canonical(tree("a AND b NOT c")) == "(a AND b) AND NOT c"


def test_canonical_brackets_every_nested_group():
    assert canonical(tree("((a OR b) AND (c OR (d AND e)))")) == "(a OR b) AND (c OR (d AND e))"


def test_canonical_brackets_a_negated_group():
    assert canonical(tree("a NOT (b OR c)")) == "a AND NOT (b OR c)"


@pytest.mark.parametrize(
    "text",
    [
        "a",
        '"a b"',
        "a OR b AND c",
        "a AND b NOT c",
        "a NOT b NOT c",
        '(simulat* OR "digital twin") AND (manufactur* OR factory) NOT review',
        "((a OR b) AND (c OR (d AND e))) OR f",
        "x AND NOT (y OR (z AND w))",
    ],
)
def test_canonical_is_stable_when_parsed_again(text):
    once = canonical(tree(text))
    assert canonical(tree(once)) == once


def test_canonical_parses_back_to_the_same_tree():
    node = tree('(a OR "b c") AND d NOT (e OR f*)')
    assert tree(canonical(node)) == node


class SymbolRenderer(Renderer):
    and_op = " & "
    or_op = " | "
    not_op = " -"


def test_renderer_subclass_uses_its_own_operators():
    node = tree("(a OR b) AND c NOT d")
    assert SymbolRenderer().render(node) == "((a | b) & c) -d"


class FieldRenderer(Renderer):
    def term(self, node):
        return f"TITLE({node.text})"

    def phrase(self, node):
        return f"TITLE({{{node.text}}})"


def test_renderer_subclass_can_override_term_and_phrase():
    node = tree('a OR "b c"')
    assert FieldRenderer().render(node) == "TITLE(a) OR TITLE({b c})"


def test_renderer_override_applies_inside_nested_groups():
    node = tree('x AND (a OR "b c")')
    assert FieldRenderer().render(node) == "TITLE(x) AND (TITLE(a) OR TITLE({b c}))"


class SquareRenderer(Renderer):
    def group(self, text):
        return f"[{text}]"


def test_renderer_subclass_can_override_group():
    assert SquareRenderer().render(tree("a OR b AND c")) == "a OR [b AND c]"


def test_renderer_brackets_top_level_when_asked():
    assert Renderer().render(tree("a OR b"), top=False) == "(a OR b)"
