"""Sprint 7 §1: the 'Evidence used' field must render as N bullets, never as
one-character-per-bullet from a string being iterated as a list."""

from reporting.discord_reporter import _render_evidence


def test_string_input_produces_at_most_one_bullet():
    # A plain sentence with no delimiter is a single evidence item, NOT one
    # bullet per character.
    out = _render_evidence("chess.com")
    assert out == ["chess.com"]
    assert len(out) <= 1


def test_list_input_produces_n_bullets():
    items = ["Lichess blitz rating: 3146", "Recent form: 14W-2L last 30d",
             "Field median 2400"]
    assert _render_evidence(items) == items
    assert len(_render_evidence(items)) == 3


def test_none_produces_nothing():
    assert _render_evidence(None) == []


def test_empty_string_produces_nothing():
    assert _render_evidence("") == []
    assert _render_evidence("   ") == []


def test_tuple_is_handled_like_list():
    assert _render_evidence(("a fact", "another fact")) == ["a fact",
                                                            "another fact"]


def test_delimited_string_is_split():
    # The AI mistakenly returned a single delimited string; split it back out.
    assert _render_evidence("rating 3146\nform good\nfield strong") == [
        "rating 3146", "form good", "field strong"]
    assert _render_evidence("rating 3146; form good") == ["rating 3146",
                                                          "form good"]


def test_blank_items_are_dropped():
    assert _render_evidence(["", "real", "   ", "also real"]) == ["real",
                                                                 "also real"]
