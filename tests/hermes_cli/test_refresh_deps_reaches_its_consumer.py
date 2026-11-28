"""Behavior of dependency refresh after an already-applied strict update."""

import argparse

from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(("recorded", "expected"), [(False, ["all"]), (True, None)])
def test_refresh_selects_initial_or_recorded_extras(tmp_path, monkeypatch, recorded, expected):
    from hermes_cli import config, source_completion, update_cmd_deps
    from pm import client, extras

    calls = []
    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(extras, "venv_selection_recorded", lambda root: recorded)
    monkeypatch.setattr(client, "sync_venv", lambda **kwargs: calls.append(("sync", kwargs)))
    monkeypatch.setattr(source_completion, "main", lambda args: calls.append(("complete", args)) or 0)
    monkeypatch.setattr(update_cmd_deps.subprocess, "run", lambda *args, **kwargs: calls.append(("restart", args, kwargs)) or SimpleNamespace(returncode=0))

    assert update_cmd_deps._run_post_source_refresh(restart_after=True) == 0
    assert calls[0] == ("sync", {"extras": expected, "explicit": True, "project_root": tmp_path})
    assert calls[1] == ("complete", ["--source", str(tmp_path), "--finish-update"])
    assert calls[2][0] == "restart"
    assert calls[2][1][0][-3:] == ["gateway", "restart", "--all"]
    assert calls[2][2] == {"cwd": tmp_path, "check": False}


@pytest.mark.parametrize("failure", ["sync", "completion"])
def test_refresh_failure_never_restarts(tmp_path, monkeypatch, failure):
    from hermes_cli import config, source_completion, update_cmd_deps
    from pm import client, extras

    calls = []
    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(extras, "venv_selection_recorded", lambda root: False)

    def sync(**kwargs):
        calls.append("sync")
        if failure == "sync":
            raise RuntimeError("dependency sync failed")

    def complete(args):
        calls.append("complete")
        return 7

    monkeypatch.setattr(client, "sync_venv", sync)
    monkeypatch.setattr(source_completion, "main", complete)
    monkeypatch.setattr(update_cmd_deps.subprocess, "run", lambda *args, **kwargs: calls.append("restart"))

    assert update_cmd_deps._run_post_source_refresh(restart_after=True) == (1 if failure == "sync" else 7)
    assert calls == (["sync"] if failure == "sync" else ["sync", "complete"])


def test_parsed_source_refresh_reaches_consumer_before_git_guards(tmp_path, monkeypatch):
    from hermes_cli import config, main, source_completion, update_cmd, update_cmd_deps
    from hermes_cli import update_contract, update_owning_install
    from hermes_cli.subcommands.update import build_update_parser
    from pm import client, extras

    calls = []
    monkeypatch.setattr(main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config, "get_project_root", lambda: tmp_path)
    # Model the source checkout used by the dashboard's successful strict update.
    monkeypatch.setattr(update_owning_install, "retarget_to_owning_install", lambda root: None)
    monkeypatch.setattr(config, "is_managed", lambda: False)
    monkeypatch.setattr(update_contract, "evaluate_update_admission", lambda root: None)
    monkeypatch.setattr(main, "_install_hangup_protection", lambda **kwargs: None)
    monkeypatch.setattr(main, "_finalize_update_output", lambda state: None)
    monkeypatch.setattr(extras, "venv_selection_recorded", lambda root: False)
    monkeypatch.setattr(client, "sync_venv", lambda **kwargs: calls.append(("sync", kwargs)))
    monkeypatch.setattr(source_completion, "main", lambda args: calls.append(("complete", args)) or 0)
    monkeypatch.setattr(update_cmd_deps.subprocess, "run", lambda *args, **kwargs: calls.append(("restart", args, kwargs)) or SimpleNamespace(returncode=0))

    def git_guard(root):
        pytest.fail("post-source refresh must not enter the checkout update guards")

    monkeypatch.setattr(update_cmd, "git_operation_in_progress", git_guard)
    parser = argparse.ArgumentParser()
    build_update_parser(parser.add_subparsers(dest="command"), cmd_update=main.cmd_update)
    args = parser.parse_args(["update", "--refresh-deps", "--restart-after-refresh"])

    with pytest.raises(SystemExit) as exc:
        args.func(args)

    assert exc.value.code == 0
    assert len(calls) == 3
    assert calls[0] == ("sync", {"extras": ["all"], "explicit": True, "project_root": tmp_path})
    assert calls[1] == ("complete", ["--source", str(tmp_path), "--finish-update"])
    assert calls[2][0] == "restart"
    assert calls[2][1][0][-3:] == ["gateway", "restart", "--all"]
    assert calls[2][2] == {"cwd": tmp_path, "check": False}
