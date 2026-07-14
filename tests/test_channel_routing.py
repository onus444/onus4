"""Channel routing for the cs2 niche (Sprint 6 rename esports → cs2).

The niche key is now ``cs2`` and its canonical webhook is ``DISCORD_WEBHOOK_CS2``.
The legacy ``DISCORD_WEBHOOK_ESPORTS`` is still accepted as a backward-compat
fallback (mapped to the cs2 channel, with a deprecation warning) — that fallback
is the ONLY place the old name survives.
"""

import logging

import pytest

from config.global_config import GlobalConfig

_WEBHOOK_VARS = ["DISCORD_WEBHOOK_CHESS", "DISCORD_WEBHOOK_ESPORTS",
                 "DISCORD_WEBHOOK_CS2", "DISCORD_WEBHOOK_MLB",
                 "DISCORD_WEBHOOK_WNBA", "DISCORD_SYSTEM_WEBHOOK",
                 "DISCORD_WEBHOOK_URL"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for v in _WEBHOOK_VARS:
        monkeypatch.delenv(v, raising=False)


def test_cs2_webhook_maps_to_cs2_key(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_CS2", "https://discord.test/cs2")
    cfg = GlobalConfig()
    hooks = cfg.discord_niche_webhooks
    assert hooks["cs2"] == "https://discord.test/cs2"
    # The old "esports" key is gone — nothing else knows about the rename.
    assert "esports" not in hooks


def test_legacy_esports_webhook_maps_to_cs2(monkeypatch, caplog):
    monkeypatch.setenv("DISCORD_WEBHOOK_ESPORTS", "https://discord.test/esports")
    with caplog.at_level(logging.WARNING):
        cfg = GlobalConfig()
    # Legacy var routes to the cs2 channel...
    assert cfg.discord_niche_webhooks["cs2"] == "https://discord.test/esports"
    assert "esports" not in cfg.discord_niche_webhooks
    # ...with a one-time deprecation warning telling the operator to rename it.
    assert any("DISCORD_WEBHOOK_ESPORTS" in r.getMessage()
               for r in caplog.records)


def test_cs2_takes_precedence_when_both_set(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_ESPORTS", "https://discord.test/esports")
    monkeypatch.setenv("DISCORD_WEBHOOK_CS2", "https://discord.test/cs2")
    cfg = GlobalConfig()
    # Canonical CS2 webhook wins; the legacy var is ignored when CS2 is set.
    assert cfg.discord_niche_webhooks["cs2"] == "https://discord.test/cs2"


def test_wnba_webhook_env_var_is_read(monkeypatch):
    # Regression: the niche list in _load_niche_webhooks omitted "wnba" when
    # the basketball niche shipped, so DISCORD_WEBHOOK_WNBA was silently never
    # read no matter what an operator set it to. WNBA marketing fell back to
    # the system webhook (or dropped entirely) instead of its own channel.
    monkeypatch.setenv("DISCORD_WEBHOOK_WNBA", "https://discord.test/wnba")
    cfg = GlobalConfig()
    assert cfg.discord_niche_webhooks["wnba"] == "https://discord.test/wnba"


def test_cs2_routes_to_cs2_channel_via_reporter(monkeypatch):
    import reporting.discord_reporter as dr
    monkeypatch.setenv("DISCORD_WEBHOOK_CS2", "https://discord.test/cs2")
    monkeypatch.setenv("DISCORD_SYSTEM_WEBHOOK", "https://discord.test/system")
    cfg = GlobalConfig()
    sent = []
    monkeypatch.setattr(dr.requests, "post",
                        lambda url, json=None, timeout=None:
                        sent.append((url, json)) or type("R", (), {"status_code": 204})())
    rep = dr.DiscordReporter(cfg)
    rep._autostart = False
    rep.send_to_niche("cs2", {"title": "t"})
    for client in rep._clients.values():
        client.drain_pending()
    assert sent and sent[0][0] == "https://discord.test/cs2"
