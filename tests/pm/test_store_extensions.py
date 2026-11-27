"""A bundle reuses shipped bytes and adds missing pinned tools outside its seal."""

import pytest

from pm import paths
from pm.lock import Facts
from tests.pm.test_pm_authority import core_env, pm_env, served

@pytest.mark.parametrize("git_directory", [True, False])
def test_checkout_does_not_probe_parent_manifest(tmp_path, monkeypatch, git_directory):
    from pathlib import Path
    from pm.environments import payload_venv

    checkout = tmp_path / "hermes-agent"
    checkout.mkdir()
    git = checkout / ".git"
    if git_directory:
        git.mkdir()
    else:
        git.write_text("gitdir: /elsewhere", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"repo":"hermes-agent","venv":"venv"}', encoding="utf-8")
    read_text = Path.read_text

    def guarded_read(path, *args, **kwargs):
        assert path != manifest, "checkout probed its parent's manifest"
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read)
    assert payload_venv(checkout) is None


@pytest.mark.parametrize("repo", ["hermes-agent", "."])
def test_payload_manifest_selects_shipped_environment(tmp_path, repo):
    from pm.environments import payload_venv

    root = tmp_path if repo == "." else tmp_path / repo
    root.mkdir(exist_ok=True)
    (tmp_path / "manifest.json").write_text(
        '{"repo":"' + repo + '","venv":"venv"}', encoding="utf-8")
    assert payload_venv(root) == tmp_path / "venv"



@pytest.mark.parametrize("sealed_install", [True, False])
def test_missing_bundle_tool_is_installed_in_writable_store(pm_env, tmp_path, monkeypatch, sealed_install):
    from pm.install import ensure, env_for, is_installed
    import importlib

    shipped = tmp_path / "payload" / "tools"
    shipped.mkdir(parents=True)
    (shipped.parent / "manifest.json").write_text('{"repo":"core","store":"tools","venv":"venv"}')
    monkeypatch.setattr(paths, "store_root", lambda: shipped)
    monkeypatch.setattr(paths, "facts_path", lambda: shipped / "facts.json")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    ensure_module = importlib.import_module("pm.install")
    monkeypatch.setattr(ensure_module, "lazy_installs_allowed", lambda: True)
    monkeypatch.setattr(ensure_module, "sealed", lambda: sealed_install)
    before = sorted(p.relative_to(shipped).as_posix() for p in shipped.rglob("*"))
    runner = ensure("faketool", explicit=True, base_env={})
    assert is_installed("faketool")
    assert sorted(p.relative_to(shipped).as_posix() for p in shipped.rglob("*")) == before
    writable = paths.writable_store_root()
    fact = Facts(writable / "facts.json").get("faketool")
    assert fact is not None and (writable / fact["entry"] / "bin" / "faketool").is_file()
    assert str(writable) in runner.env["PATH"]
    assert env_for("faketool", base_env={}) == runner.env


def test_corrupt_shipped_facts_are_only_read(tmp_path, monkeypatch):
    store = tmp_path / "payload" / "tools"
    store.mkdir(parents=True)
    (store.parent / "manifest.json").write_text("{}")
    facts = store / "facts.json"
    facts.write_text("{broken")
    monkeypatch.setattr(paths, "store_root", lambda: store)
    assert Facts(facts).get("anything") is None
    assert facts.read_text() == "{broken"
    assert not facts.with_suffix(".corrupt").exists()
