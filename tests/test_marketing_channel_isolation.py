"""The marketing-only channel: nothing but marketing packs may post to a
marketing-only niche webhook, and system messages no longer fall back into a
niche channel when no system webhook is set."""

import types

import reporting.discord_reporter as dr


def _reporter(monkeypatch, sent):
    monkeypatch.setattr(
        dr.requests, "post",
        lambda url, json=None, timeout=None:
        sent.append((url, json)) or type("R", (), {"status_code": 204})())
    cfg = types.SimpleNamespace(
        discord_enabled=True,
        discord_niche_webhooks={"mlb": "https://discord.test/mlb"},
        discord_marketing_only_niches=["mlb"],
        discord_system_fallback_to_niche=False,
        discord_system_webhook="",
    )
    rep = dr.DiscordReporter(cfg)
    rep._autostart = False
    return rep


def _drain(rep):
    for client in rep._clients.values():
        client.drain_pending()


def test_marketing_only_channel_drops_non_marketing(monkeypatch):
    sent: list = []
    rep = _reporter(monkeypatch, sent)
    # A normal niche message (e.g. a scan summary) is dropped for a marketing-
    # only channel...
    rep.send_to_niche("mlb", {"title": "scan summary"})
    _drain(rep)
    assert sent == []
    # ...but a marketing pack goes through.
    rep.send_to_niche("mlb", {"title": "🧁 pick"}, marketing=True)
    _drain(rep)
    assert len(sent) == 1 and sent[0][0] == "https://discord.test/mlb"


def test_marketing_sends_plain_content_not_an_embed(monkeypatch):
    # Marketing packs go as plain message CONTENT (copyable on mobile), not an
    # embed — the payload must carry "content", never "embeds".
    sent: list = []
    rep = _reporter(monkeypatch, sent)
    rep.send_to_niche("mlb", content="🧁 Angle 1/3\n```tweet```",
                      marketing=True)
    _drain(rep)
    assert len(sent) == 1
    payload = sent[0][1]
    assert "content" in payload and "embeds" not in payload
    assert "Angle 1/3" in payload["content"]


def test_system_message_does_not_leak_into_a_niche_channel(monkeypatch):
    sent: list = []
    rep = _reporter(monkeypatch, sent)
    # No system webhook + fallback off → the startup/pulse message drops rather
    # than landing in the marketing channel.
    rep.send_to_system({"title": "onus4 — Startup ritual complete"})
    _drain(rep)
    assert sent == []
