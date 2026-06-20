"""Deterministic prop parsing, fail-loud interpreter, and discovery audit."""

from niches.mlb import prop_interpreter
from niches.mlb.discovery import MLBDiscovery
from niches.mlb.discovery_audit import discovery_audit_findings
from niches.mlb.prop_ticker_patterns import known_prop_prefixes, parse_known_prop
from store.market_memory import MarketMemory


# ------------------------------------------------------ deterministic parser
# Real Kalshi subtitle format is "Player Name: N+" (verified against the live
# catalog via scripts/diagnose_mlb_prop_tickers.py).
def test_known_prefix_home_run_no_llm():
    market = {"ticker": "KXMLBHR-26JUN201610SFMIA-MIAERUIZ3-1",
              "series_ticker": "KXMLBHR",
              "title": "Will a Marlin homer?", "subtitle": "Esteury Ruiz: 1+"}
    meta = parse_known_prop(market)
    assert meta["market_type"] == "player_home_run"
    assert meta["subject_player"] == "Esteury Ruiz"
    assert meta["threshold"] == 1.0
    assert meta["threshold_mode"] == "at_least"
    assert meta["matched_by"] == "deterministic_prop"
    assert "parse_incomplete" not in meta


def test_known_prefix_strikeouts_with_line():
    market = {"ticker": "KXMLBKS-26JUN201610WSHTB-TBISEYMOUR61-9",
              "series_ticker": "KXMLBKS",
              "title": "Strikeouts", "subtitle": "Ian Seymour: 9+"}
    meta = parse_known_prop(market)
    assert meta["market_type"] == "player_strikeouts"
    assert meta["subject_player"] == "Ian Seymour"
    assert meta["threshold"] == 9.0
    assert meta["threshold_mode"] == "at_least"


def test_prop_ticker_parses_game_context():
    # The daily ticker encodes date + UTC start + both teams + the subject's
    # side, so the game resolves before lineups post (fixes DH abstaining).
    meta = parse_known_prop({
        "ticker": "KXMLBHRR-26JUN201915CLEHOU-HOUYDIAZ21-5",
        "series_ticker": "KXMLBHRR", "subtitle": "Yainer Diaz: 5+"})
    assert meta["game_date"] == "2026-06-20"
    assert meta["game_time_utc"] == "1915"
    assert meta["home_team"] == "HOU"
    assert meta["away_team"] == "CLE"
    assert meta["subject_team"] == "HOU"
    assert meta["opponent_team"] == "CLE"
    assert meta["is_home"] is True


def test_known_prefix_total_bases_and_hrr():
    tb = parse_known_prop({"series_ticker": "KXMLBTB",
                           "subtitle": "Esteury Ruiz: 4+"})
    assert tb["market_type"] == "player_total_bases"
    assert tb["threshold"] == 4.0
    hrr = parse_known_prop({"series_ticker": "KXMLBHRR",
                            "subtitle": "Michael Harris: 5+"})
    assert hrr["market_type"] == "player_hits_runs_rbis"
    assert hrr["threshold"] == 5.0


def test_known_prefix_missing_line_is_incomplete():
    market = {"ticker": "KXMLBHIT-26JUN19-BETTS", "series_ticker": "KXMLBHIT",
              "title": "Mookie Betts hits", "subtitle": "Mookie Betts"}
    meta = parse_known_prop(market)
    assert meta["market_type"] == "player_hits"
    assert meta["subject_player"] == "Mookie Betts"
    assert meta["parse_incomplete"] is True
    assert meta["parse_missing"] == ["threshold"]


def test_unknown_prefix_returns_none():
    assert parse_known_prop({"series_ticker": "KXMLBMYSTERY"}) is None


def test_known_prefixes_seeded():
    prefixes = known_prop_prefixes()
    for p in ("KXMLBHR", "KXMLBKS", "KXMLBHIT", "KXMLBTB", "KXMLBHRR"):
        assert p in prefixes


def test_discovery_uses_deterministic_parser_without_llm():
    mem = MarketMemory(":memory:")
    try:
        # No matcher => LLM path unavailable; the deterministic parser must still
        # classify a known prop series.
        disc = MLBDiscovery(matcher=None, memory=mem)
        market = {"ticker": "KXMLBHR-26JUN201610SFMIA-MIAERUIZ3-1",
                  "series_ticker": "KXMLBHR",
                  "title": "Will a Marlin homer?", "subtitle": "Esteury Ruiz: 1+"}
        meta = disc.extract_metadata(market)
        assert meta["market_type"] == "player_home_run"
        assert meta["subject_player_name"] == "Esteury Ruiz"
        assert meta["bet_type"] == "Player Home Run"
    finally:
        mem.close()


def test_real_prop_series_allowlisted_zero_llm():
    # The confirmed daily player-prop series claim with NO matcher (no LLM).
    for prefix in ("KXMLBKS", "KXMLBHR", "KXMLBHIT", "KXMLBTB", "KXMLBHRR"):
        disc = MLBDiscovery(matcher=None, memory=None)
        cls, method, _ = disc.classify_series_cheap(
            {"series_ticker": prefix, "title": "x", "category": "Sports"})
        assert cls == "match", f"{prefix} should be allowlisted"


# ------------------------------------------------------ interpreter fail-loud
def test_interpreter_flags_missing_line():
    pattern = {"market_type": "player_hits",
               "template": {"player_field": "subtitle",
                            "player_mode": "verbatim"}}
    market = {"ticker": "KXMLBHITS-1", "series_ticker": "KXMLBHITS",
              "title": "Mookie Betts hits", "subtitle": "Mookie Betts"}
    meta = prop_interpreter.interpret(market, pattern)
    assert meta["parse_incomplete"] is True
    assert "threshold" in meta["parse_missing"]


# ------------------------------------------------------ discovery audit
class _FollowedMemory:
    def __init__(self, followed, patterns=None):
        self._followed = followed
        self.mlb_ticker_patterns = _Patterns(patterns or [])

    def get_followed_markets(self, niche):
        return self._followed


class _Patterns:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


def test_audit_flags_unclassified_followed():
    followed = [
        {"market_id": "A", "metadata": {"market_type": "unknown"}},
        {"market_id": "B", "metadata": {"market_type": None}},
    ]
    findings = discovery_audit_findings(_FollowedMemory(followed))
    assert any("never classified" in f.title for f in findings)


def test_audit_flags_incomplete_and_missing_subject():
    followed = [
        {"market_id": "A", "metadata": {"market_type": "player_hits",
                                        "parse_incomplete": True}},
        {"market_id": "B", "metadata": {"market_type": "player_hits",
                                        "parse_incomplete": True}},
        {"market_id": "C", "metadata": {"market_type": "player_home_run"}},
        {"market_id": "D", "metadata": {"market_type": "player_home_run"}},
    ]
    findings = discovery_audit_findings(_FollowedMemory(followed))
    titles = [f.title for f in findings]
    assert any("parse_incomplete" in t for t in titles)
    assert any("without a named player" in t for t in titles)


def test_audit_quiet_when_clean():
    followed = [{"market_id": "A", "metadata": {
        "market_type": "player_home_run", "subject_player": "Aaron Judge"}}]
    assert discovery_audit_findings(_FollowedMemory(followed)) == []
