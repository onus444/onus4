"""Deterministic prop parsing, fail-loud interpreter, and discovery audit."""

from niches.mlb import prop_interpreter
from niches.mlb.discovery import MLBDiscovery
from niches.mlb.discovery_audit import discovery_audit_findings
from niches.mlb.prop_ticker_patterns import known_prop_prefixes, parse_known_prop
from store.market_memory import MarketMemory


# ------------------------------------------------------ deterministic parser
def test_known_prefix_home_run_no_llm():
    market = {"ticker": "KXMLBHR-26JUN19NYYBOS-1", "series_ticker": "KXMLBHR",
              "title": "Will a Yankee homer?", "subtitle": "Aaron Judge"}
    meta = parse_known_prop(market)
    assert meta["market_type"] == "player_home_run"
    assert meta["subject_player"] == "Aaron Judge"
    assert meta["matched_by"] == "deterministic_prop"
    assert "parse_incomplete" not in meta


def test_known_prefix_strikeouts_with_line():
    market = {"ticker": "KXMLBSO-26JUN19-COLE", "series_ticker": "KXMLBSO",
              "title": "Gerrit Cole over 6.5 strikeouts", "subtitle": "Gerrit Cole"}
    meta = parse_known_prop(market)
    assert meta["market_type"] == "player_strikeouts"
    assert meta["threshold"] == 6.5


def test_known_prefix_missing_line_is_incomplete():
    market = {"ticker": "KXMLBHITS-26JUN19-BETTS", "series_ticker": "KXMLBHITS",
              "title": "Mookie Betts hits", "subtitle": "Mookie Betts"}
    meta = parse_known_prop(market)
    assert meta["market_type"] == "player_hits"
    assert meta["parse_incomplete"] is True
    assert meta["parse_missing"] == ["threshold"]


def test_unknown_prefix_returns_none():
    assert parse_known_prop({"series_ticker": "KXMLBMYSTERY"}) is None


def test_known_prefixes_seeded():
    prefixes = known_prop_prefixes()
    assert "KXMLBHR" in prefixes
    assert "KXMLBSO" in prefixes
    assert "KXMLBHITS" in prefixes


def test_discovery_uses_deterministic_parser_without_llm():
    mem = MarketMemory(":memory:")
    try:
        # No matcher => LLM path unavailable; the deterministic parser must still
        # classify a known prop series.
        disc = MLBDiscovery(matcher=None, memory=mem)
        market = {"ticker": "KXMLBHR-26JUN19NYYBOS-1", "series_ticker": "KXMLBHR",
                  "title": "Will Aaron Judge homer?", "subtitle": "Aaron Judge"}
        meta = disc.extract_metadata(market)
        assert meta["market_type"] == "player_home_run"
        assert meta["subject_player_name"] == "Aaron Judge"
        assert meta["bet_type"] == "Player Home Run"
    finally:
        mem.close()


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
