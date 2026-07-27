"""Identity: deciding WHICH REAL PERSON a row refers to.

The rule this file defends (CLAUDE.md RULE 1): an unresolved player is not a
player. We would rather publish nothing about someone than attach a confident
number to the wrong name. So every test here is really asking one of two
questions — did we match the right person, or did we correctly refuse to
guess?
"""

from niches.soccer.identity import (canonical, build_registry, coverage,
                                    espn_id_for, fpl_id_for, is_resolved,
                                    merge)


def _fpl(pid, name, web=None):
    return {"player_id": pid, "player": name, "web_name": web or name.split()[-1]}


def _espn(pid, name):
    return {"player_id": pid, "player": name}


# ------------------------------------------------------------- normalization

def test_canonical_folds_everything_that_is_not_identity():
    # Accents, case and punctuation are spelling, not identity.
    assert canonical("Buendía") == canonical("Buendia") == "buendia"
    assert canonical("Kroupi.Jr") == "kroupi"
    assert canonical("N'Golo Kanté") == "ngolo kante"
    # Particles carry no distinguishing information.
    assert canonical("Virgil van Dijk") == "virgil dijk"
    assert canonical("  ") == "" and canonical(None) == ""


# ------------------------------------------------------------ the happy paths

def test_an_exact_name_resolves_and_carries_the_rule_that_matched():
    reg = build_registry([_fpl(355, "Erling Haaland")],
                         [_espn(281564, "Erling Haaland")])
    assert is_resolved(reg, 355)
    entry = reg["resolved"][355]
    assert entry["espn_id"] == 281564 and entry["rule"] == "exact"
    # Both directions, because settlement travels ESPN -> us.
    assert espn_id_for(reg, 355) == 281564
    assert fpl_id_for(reg, 281564) == 355


def test_a_full_legal_name_still_finds_the_popular_name():
    """The single most common soccer case: FPL stores the legal name, ESPN
    shows what the shirt says."""
    reg = build_registry(
        [_fpl(20, "Gabriel Teodoro Martinelli Silva", web="Martinelli")],
        [_espn(300001, "Gabriel Martinelli")])
    assert is_resolved(reg, 20)
    assert reg["resolved"][20]["rule"] in ("last_first", "subset")


def test_the_ids_are_never_assumed_to_share_a_namespace():
    """The bug this module exists to kill: FPL numbers players 1..563 and
    ESPN uses six digits, so a raw id comparison is meaningless — and a
    collision would silently return the WRONG person."""
    reg = build_registry([_fpl(281564, "Some Other Player")],
                         [_espn(281564, "Mads Hermansen")])
    # Same integer, different people. Refused.
    assert not is_resolved(reg, 281564)
    assert reg["unresolved"][0]["name"] == "Some Other Player"


# ----------------------------------------------------- the refusals (RULE 1)

def test_two_plausible_candidates_leave_the_player_unresolved():
    """A coin flip between two real people is the worst possible outcome, so
    ambiguity must resolve to nothing rather than to a guess."""
    reg = build_registry(
        [_fpl(1, "Danny Welbeck", web="Welbeck")],
        [_espn(100, "Daniel Welbeck"), _espn(101, "David Welbeck")])
    assert not is_resolved(reg, 1)
    assert "ambiguous" in reg["unresolved"][0]["reason"]


def test_the_only_silva_on_each_list_is_not_assumed_to_be_the_same_silva():
    """One-way uniqueness would pair these two happily: he is the only Silva
    we have, and that's the only Silva they have. But they are different men —
    ours simply isn't in their squad. Uniqueness has to hold BOTH ways."""
    reg = build_registry(
        [_fpl(1, "Bernardo Silva", web="Silva"),
         _fpl(2, "Thiago Silva", web="Silva")],
        [_espn(900, "Thiago Silva")])
    # Thiago resolves on the strong rule; Bernardo is refused, not paired off.
    assert espn_id_for(reg, 2) == 900
    assert not is_resolved(reg, 1)


def test_a_player_absent_from_the_espn_roster_is_reported_by_name():
    """Silent dropping is what we're trying to eliminate — an unresolved
    player must be nameable, so somebody can go look at him."""
    reg = build_registry([_fpl(7, "Ghost Player")], [_espn(1, "Real Person")])
    assert not is_resolved(reg, 7)
    assert reg["unresolved"] == [
        {"fpl_id": 7, "name": "Ghost Player",
         "reason": "no candidate on the ESPN roster"}]


def test_one_espn_record_is_never_claimed_by_two_players():
    """Whoever matches on the stronger rule wins; the loser stays unresolved
    rather than sharing an identity."""
    reg = build_registry(
        [_fpl(1, "Bruno Fernandes"), _fpl(2, "Bruno Guimaraes Fernandes")],
        [_espn(500, "Bruno Fernandes")])
    assert len(reg["resolved"]) == 1
    assert reg["resolved"][1]["rule"] == "exact"   # the exact match takes it
    assert not is_resolved(reg, 2)
    assert len(reg["by_espn"]) == 1


def test_an_empty_or_broken_feed_resolves_nobody_and_does_not_raise():
    for reg in (build_registry([], []), build_registry(None, None),
                build_registry([{"player": "No Id"}], [{"player": "No Id"}])):
        assert reg["resolved"] == {}
        assert is_resolved(reg, 1) is False
    assert is_resolved(None, 1) is False
    assert espn_id_for(None, 1) is None and fpl_id_for(None, 1) is None


# ------------------------------------------------------------- the reporting

def test_coverage_measures_the_join_rate_rather_than_assuming_it():
    """The layer has to be able to tell us it's unhealthy — that's what makes
    it a guarantee instead of a hope."""
    reg = build_registry(
        [_fpl(1, "Erling Haaland"), _fpl(2, "Mads Hermansen"),
         _fpl(3, "Nobody Here")],
        [_espn(10, "Erling Haaland"), _espn(11, "Mads Hermansen")])
    cov = coverage(reg)
    assert cov["n_fpl"] == 3 and cov["resolved"] == 2 and cov["unresolved"] == 1
    assert cov["rate"] == round(2 / 3, 4)
    assert cov["by_rule"]["exact"] == 2
    assert coverage(None)["rate"] is None


def test_clubs_resolve_independently_then_merge():
    """Squad-scoped resolution keeps two same-named players at different
    clubs from ever competing for one identity."""
    a = build_registry([_fpl(1, "James Smith")], [_espn(10, "James Smith")])
    b = build_registry([_fpl(2, "James Smith")], [_espn(20, "James Smith")])
    both = merge([a, b])
    assert espn_id_for(both, 1) == 10 and espn_id_for(both, 2) == 20
    assert coverage(both)["resolved"] == 2
    assert merge([])["resolved"] == {} and merge(None)["resolved"] == {}
