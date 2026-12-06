"""Tests for consolidated /goal criteria and retired /subgoal routing in the TUI."""

from __future__ import annotations

import importlib
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.fixture()
def hermes_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(home))

    from hermes_cli import goals

    goals._DB_CACHE.clear()
    yield home
    goals._DB_CACHE.clear()


@pytest.fixture()
def server(hermes_home, monkeypatch):
    with __import__("unittest.mock", fromlist=["patch"]).patch.dict(
        "sys.modules",
        {
            "hermes_cli.env_loader": MagicMock(),
            "hermes_cli.banner": MagicMock(),
        },
    ):
        mod = importlib.import_module("tui_gateway.server")
    monkeypatch.setattr(mod, "_hermes_home", hermes_home)
    monkeypatch.setattr(mod, "_cfg_cache", None)
    monkeypatch.setattr(mod, "_cfg_sig", None)
    monkeypatch.setattr(mod, "_cfg_path", None)
    yield mod
    mod._sessions.clear()
    __import__("tui_gateway.server_requests", fromlist=["x"]).reset_for_tests()


@pytest.fixture()
def session(server):
    sid = "sid-test"
    session_key = "tui-subgoal-session-1"
    s = {
        "session_key": session_key,
        "history": [],
        "history_lock": threading.Lock(),
        "history_version": 0,
        "running": False,
        "attached_images": [],
        "cols": 120,
    }
    server._sessions[sid] = s
    return sid, session_key, s


def _call(server, method, **params):
    handler = server._methods[method]
    return handler(1, params)


@pytest.mark.parametrize("method", ["command.dispatch", "slash.exec"])
def test_retired_subgoal_returns_notice_without_changing_goal(server, session, method):
    from hermes_cli.commands import retired_command_notice
    from hermes_cli.goals import GoalManager

    sid, session_key, live = session
    GoalManager(session_key).set("finish the benchmark", max_turns=10)
    params = ({"name": "subgoal", "arg": "tests pass"} if method == "command.dispatch"
              else {"command": "subgoal tests pass"})
    result = _call(server, method, session_id=sid, **params)
    assert result["result"]["output"] == retired_command_notice("subgoal")
    assert GoalManager(session_key).state.subgoals == []
    assert live.get("slash_worker") is None


def test_goal_criteria_are_dispatched_in_process(server, session):
    from hermes_cli.goals import GoalManager

    sid, session_key, live = session
    GoalManager(session_key).set("finish the benchmark", max_turns=10)
    for command in ("goal add tests pass", "goal add lint passes"):
        result = _call(server, "slash.exec", command=command, session_id=sid)
        assert result["result"]["type"] == "exec"
        assert "Added subgoal" in result["result"]["output"]
    result = _call(server, "slash.exec", command="goal subgoals", session_id=sid)
    assert "tests pass" in result["result"]["output"]
    assert "lint passes" in result["result"]["output"]
    result = _call(server, "slash.exec", command="goal remove 1", session_id=sid)
    assert "Removed subgoal 1" in result["result"]["output"]
    assert GoalManager(session_key).state.subgoals == ["lint passes"]
    result = _call(server, "slash.exec", command="goal remove all", session_id=sid)
    assert "Cleared 1 subgoal" in result["result"]["output"]
    assert GoalManager(session_key).state.subgoals == []
    assert live.get("slash_worker") is None
