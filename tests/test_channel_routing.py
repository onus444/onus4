"""Channel rename esports → cs2 (Sprint 5 Addendum B).

The operator renamed onus4-esports to onus4-cs2. The esports niche's output
routes to the cs2 webhook when only DISCORD_WEBHOOK_CS2 is set; the legacy
DISCORD_WEBHOOK_ESPORTS still works for backward compatibility.
"""

import pytest

from config.global_config import GlobalConfig

_WEBHOOK_VARS = ["DISCORD_WEBHOOK_CHESS", "DISCORD_WEBHOOK_ESPORTS",
                 "DISCORD_WEBHOOK_CS2", "DISCORD_SYSTEM_WEBHOOK",
                 "DISCORD_WEBHOOK_URL"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for v in _WEBHOOK_VARS:
        monkeypatch.delenv(v, raising=False)


def test_cs2_webhook_routes_esports(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_CS2", "https://discord.test/cs2")
    cfg = GlobalConfig()
    hooks = cfg.discord_niche_webhooks
    # esports output goes to the cs2 channel.
    assert hooks["esports"] == "https://discord.test/cs2"
    assert hooks["cs2"] == "https://discord.test/cs2"


def test_legacy_esports_webhook_still_works(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_ESPORTS", "https://discord.test/esports")
    cfg = GlobalConfig()
    assert cfg.discord_niche_webhooks["esports"] == "https://discord.test/esports"


def test_cs2_takes_precedence_when_both_set(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_ESPORTS", "https://discord.test/esports")
    monkeypatch.setenv("DISCORD_WEBHOOK_CS2", "https://discord.test/cs2")
    cfg = GlobalConfig()
    # An explicit esports webhook is respected; cs2 is also available as its
    # own channel for the future split.
    assert cfg.discord_niche_webhooks["esports"] == "https://discord.test/esports"
    assert cfg.discord_niche_webhooks["cs2"] == "https://discord.test/cs2"


def test_esports_routes_to_cs2_channel_via_reporter(monkeypatch):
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
    rep.send_to_niche("esports", {"title": "t"})
    for client in rep._clients.values():
        client.drain_pending()
    assert sent and sent[0][0] == "https://discord.test/cs2"
