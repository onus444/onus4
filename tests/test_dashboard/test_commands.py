"""The dashboard's write surface: submit / status / recent round-trip."""

import pytest

from dashboard.data import commands as cmd


def test_submit_and_status_roundtrip(dbs):
    cid = cmd.submit_command(dbs["memory_path"], "toggle_niche",
                             {"niche": "chess", "enabled": False})
    assert isinstance(cid, int)
    status = cmd.get_command_status(dbs["memory_path"], cid)
    assert status["command_type"] == "toggle_niche"
    assert status["status"] == "pending"
    assert status["params"] == {"niche": "chess", "enabled": False}


def test_recent_commands_newest_first(dbs):
    a = cmd.submit_command(dbs["memory_path"], "pause_orchestrator", {})
    b = cmd.submit_command(dbs["memory_path"], "resume_orchestrator", {})
    recent = cmd.get_recent_commands(dbs["memory_path"], limit=10)
    ids = [r["id"] for r in recent]
    assert ids[0] == b and a in ids             # newest first


def test_unknown_command_rejected_client_side(dbs):
    with pytest.raises(cmd.UnknownCommand):
        cmd.submit_command(dbs["memory_path"], "drop_tables", {})


def test_status_missing_returns_none(dbs):
    assert cmd.get_command_status(dbs["memory_path"], 999999) is None
