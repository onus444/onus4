"""The weekly self-audit post: factor scorecard + miss taxonomy + the week's
worst misses audited one angle at a time, as system-channel specs — weekly
dedup, silent until a settled attribution sample exists, config-gated."""

from datetime import datetime, timezone

from props_core.autopsy import due_autopsy, render_autopsy
from store.market_memory import MarketMemory

_NOW = datetime(2026, 7, 17, 17, 0, tzinfo=timezone.utc).timestamp()


class _Cfg:
    pass


def _report(settled=90):
    return {"as_of": "2026-07-17T09:00:00+00:00", "date_ct": "2026-07-17",
            "epoch": 2, "settled": settled,
            "factors": [
                {"key": "usage_factor", "label": "Usage bump", "n": 87,
                 "predicted": 0.60, "realized": 0.64, "gap": 0.04,
                 "verdict": "earning"},
                {"key": "pace_factor", "label": "Pace", "n": 64,
                 "predicted": 0.61, "realized": 0.52, "gap": -0.09,
                 "verdict": "unreliable"},
                {"key": "rest_factor", "label": "Schedule spot", "n": 12,
                 "predicted": 0.58, "realized": 0.5, "gap": -0.08}],
            "misses": {"n": 41, "projection_misses": 24, "line_misses": 17,
                       "near_misses": 12, "blowout_misses": 9},
            "dampeners": {"pace_factor": 0.775}}


def _miss(player, date_ct="2026-07-16", cleared_by=-4.5, evidence=None):
    return {"player": player, "date_ct": date_ct, "call_hit": 0, "side": "YES",
            "market_type": "wnba_player_points", "line": 15.5,
            "line_label": "over 15.5 points", "model_prob": 0.63,
            "projected": 18.0, "actual": 11.0, "cleared_by": cleared_by,
            "note": "Projected 18 points; called over 15.5; she got 11 — "
                    "missed the line by 4.5.",
            "evidence": evidence or {"pace_factor": 1.08,
                                     "opponent_factor": 0.94}}


def test_render_names_each_miss_with_its_factors_and_the_scorecard():
    embeds = render_autopsy("wnba", _report(),
                            [_miss("Arike Ogunbowale"),
                             _miss("Paige Bueckers", cleared_by=-0.5),
                             {**_miss("A Hit"), "call_hit": 1},
                             _miss("Old Miss", date_ct="2026-06-01")],
                            "2026-07-17")
    assert len(embeds) == 2
    card = embeds[0]["description"]
    assert "Usage bump: 64% realized vs 60% forecast (+4) on 87 — earning" \
        in card
    assert "⚠️ Pace" in card and "unreliable" in card
    assert "Schedule spot" in card and "small sample" in card   # n=12, honest
    assert "41 misses" in card and "24 projection" in card
    assert "Trust cuts earned" in card and "pace ×0.775" in card

    misses = embeds[1]["description"]
    # Worst first (4.5 off before 0.5 off); the settled hit and the stale
    # miss from last month never appear.
    assert misses.index("Arike") < misses.index("Paige")
    assert "A Hit" not in misses and "Old Miss" not in misses
    assert "called over 15.5 points at 63%" in misses
    assert "factors: matchup ×0.94, pace ×1.08" in misses
    assert "missed the line by 4.5" in misses


def test_data_audit_section_renders_scorecard_and_wishlist():
    from props_core.autopsy import render_autopsy
    data_report = {"settled": 200, "layers": [
        {"layer": "consensus_line", "present_n": 150, "absent_n": 50,
         "present_hit": 0.61, "absent_hit": 0.49, "delta": 0.11,
         "miss_missing_rate": 0.45, "hit_missing_rate": 0.18,
         "verdict": "load_bearing"},
        {"layer": "rotowire_dvp", "present_n": 90, "absent_n": 110,
         "present_hit": 0.55, "absent_hit": 0.55, "delta": 0.003,
         "miss_missing_rate": 0.5, "hit_missing_rate": 0.52,
         "verdict": "inert"},
        {"layer": "gamelog", "present_n": 200, "absent_n": 0,
         "present_hit": 0.56, "absent_hit": None, "delta": None,
         "miss_missing_rate": 0.0, "hit_missing_rate": 0.0}]}
    embeds = render_autopsy("wnba", _report(), [], "2026-07-19",
                            data_report=data_report)
    data = next(e for e in embeds if "data audit" in e["title"])
    body = data["description"]
    assert "✅ consensus_line: 61% with (n=150) vs 49% without (n=50)" in body
    assert "load_bearing" in body and "🗑️ rotowire_dvp" in body
    assert "no comparison yet" in body                 # the one-sided layer
    assert "Data wishlist" in body
    assert "missing on 45% of misses vs 18% of hits" in body
    # No data report → no third embed, the rest unchanged.
    assert len(render_autopsy("wnba", _report(), [], "2026-07-19")) == 1


def test_due_autopsy_posts_weekly_to_the_system_channel_only():
    mem = MarketMemory(":memory:")
    try:
        # No attribution report yet → silent, and the week is NOT consumed.
        assert due_autopsy(mem, _Cfg(), _NOW, sport="wnba") == []

        mem.system.set_system_state("wnba_attribution", _report())
        specs = due_autopsy(mem, _Cfg(), _NOW, sport="wnba", epoch=2)
        assert specs and all(s["system"] is True for s in specs)
        assert "self-audit" in specs[0]["embed"]["title"]

        # Same week again → deduped.
        assert due_autopsy(mem, _Cfg(), _NOW + 86400, sport="wnba") == []
        # A week later → due again.
        assert due_autopsy(mem, _Cfg(), _NOW + 8 * 86400, sport="wnba")
    finally:
        mem.close()


def test_due_autopsy_respects_the_flag_and_missing_memory():
    class _Off:
        wnba_autopsy_enabled = False
    mem = MarketMemory(":memory:")
    try:
        mem.system.set_system_state("wnba_attribution", _report())
        assert due_autopsy(mem, _Off(), _NOW, sport="wnba") == []
    finally:
        mem.close()
    assert due_autopsy(None, _Cfg(), _NOW, sport="wnba") == []
