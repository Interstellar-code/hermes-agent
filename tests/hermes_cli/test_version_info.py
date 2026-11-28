import json
import os
from pathlib import Path
import subprocess

import pytest

from hermes_cli.version_info import (
    VersionInfo,
    _derived_version,
    _git_version_info,
    _reset_version_info_cache,
    _resolve_stamp_file,
    _stamp_version_info,
    get_version_info,
)


def setup_function():
    _reset_version_info_cache()


def test_derived_version_shows_plus_question_for_dirty_unknown_distance():
    assert _derived_version("0.19.0", None, dirty=True) == "0.19.0+?"
    assert _derived_version("0.19.0", None, dirty=False) == "0.19.0"
    assert _derived_version("0.19.0", 5, dirty=True) == "0.19.0+5"
    assert _derived_version("0.19.0", 0, dirty=True) == "0.19.0"


def test_display_version_names_the_distance_without_the_commit():
    """Labels say how far past the release an install is; the commit is shown
    beside them where there is room (`hermes --version` keeps `.g<sha>`)."""
    ahead = VersionInfo("0.21.5", "0.21.5+1913.gf83a9e9", 1913, "f83a9e9" + "0" * 33, "main", "git")
    assert ahead.display_version == "0.21.5+1913"
    assert VersionInfo("0.21.5", "0.21.5", 0, None, None, "git").display_version == "0.21.5"


def test_display_version_keeps_tagless_stamp_identity(tmp_path, monkeypatch):
    stamp = {
        "commit": "a" * 40,
        "baseVersion": "unknown",
        "displayVersion": "git.aaaaaaa",
        "source": "git",
        "payload": "bootstrap",
        "updateMechanism": "self",
    }
    stamp_file = tmp_path / "install-stamp.json"
    stamp_file.write_text(json.dumps(stamp), encoding="utf-8")
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: stamp_file)

    info = get_version_info()

    assert info.base_version == "unknown"
    assert info.display_version == stamp["displayVersion"]
    assert info.commit == stamp["commit"]


def test_display_version_keeps_unknown_when_no_identity():
    info = VersionInfo("unknown", "unknown", None, None, None, "unknown")
    assert info.display_version == "unknown"


def test_stamp_version_info_reads_nix_stamp(tmp_path, monkeypatch):
    stamp = {
        "schemaVersion": 2,
        "commit": "a" * 40,
        "branch": "feature/version",
        "baseVersion": "0.19.0",
        "displayVersion": "0.19.0+3",
        "distance": 3,
        "dirty": False,
        "source": "nix",
        "distribution": "nix",
        "updateMechanism": "external",
    }
    stamp_file = tmp_path / "install-stamp.json"
    stamp_file.write_text(json.dumps(stamp))
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: stamp_file)

    info = get_version_info()

    assert info == VersionInfo("0.19.0", "0.19.0+3", 3, "a" * 40, "feature/version", "nix", distribution="nix")


def test_stamp_version_info_preserves_ci_provenance_and_docker_distribution(tmp_path, monkeypatch):
    stamp = {"commit": "d" * 40, "source": "ci", "distribution": "docker", "updateMechanism": "external"}
    stamp_file = tmp_path / "install-stamp.json"
    stamp_file.write_text(json.dumps(stamp))
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: stamp_file)

    info = get_version_info()

    assert info.source == "ci"
    assert info.distribution == "docker"


def test_stamp_version_info_preserves_missing_branch(tmp_path, monkeypatch):
    stamp = {
        "schemaVersion": 2,
        "commit": "b" * 40,
        "branch": None,
        "baseVersion": "0.19.0",
        "displayVersion": "0.19.0+?",
        "distance": None,
        "dirty": True,
        "source": "docker",
        "updateMechanism": "external",
    }
    stamp_file = tmp_path / "install-stamp.json"
    stamp_file.write_text(json.dumps(stamp))
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: stamp_file)

    info = get_version_info()

    assert info == VersionInfo("0.19.0", "0.19.0+?", None, "b" * 40, None, "docker", True)


def test_stamp_version_info_ignores_fallback_commit(tmp_path, monkeypatch):
    """All-zero commit means the stamp has no real SHA — skip it."""
    stamp = {
        "schemaVersion": 2,
        "commit": "0" * 40,
        "branch": "main",
        "source": "fallback",
        "updateMechanism": "self",
    }
    stamp_file = tmp_path / "install-stamp.json"
    stamp_file.write_text(json.dumps(stamp))
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: stamp_file)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: None)

    info = get_version_info()

    assert info.source == "unknown"
    assert info.commit is None


def test_stamp_version_info_returns_none_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    assert _stamp_version_info() is None


def test_get_version_info_unknown_when_no_stamp_and_no_git(monkeypatch):
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: None)

    info = get_version_info()

    assert info.base_version == "unknown"
    assert info.derived_version == "unknown"
    assert info.distance is None
    assert info.commit is None
    assert info.source == "unknown"


def test_get_version_info_derives_identity_from_reachable_release_tag(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=repo, text=True, capture_output=True, check=True,
            env={"HOME": str(tmp_path), "PATH": __import__("os").environ["PATH"]},
        )
        return result.stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Hermes Test")
    git("config", "user.email", "hermes@example.invalid")
    (repo / "tracked").write_text("release\n", encoding="utf-8")
    git("add", "tracked")
    git("commit", "-qm", "release")
    git("tag", "v0.21.4")
    git("tag", "v2026.9.21")
    (repo / "tracked").write_text("next\n", encoding="utf-8")
    git("commit", "-qam", "next")

    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: repo)

    info = get_version_info()

    assert info.base_version == "0.21.4"
    assert info.derived_version == f"0.21.4+1.g{git('rev-parse', '--short=7', 'HEAD')}"
    assert info.distance == 1
    assert info.commit == git("rev-parse", "HEAD")
    assert info.source == "git"


def test_get_version_info_takes_the_version_a_calver_only_release_shipped(tmp_path, monkeypatch):
    """Releases tagged only vYYYY.M.D resolve to their pyproject version, not "unknown"."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=repo, text=True, capture_output=True, check=True,
            env={"HOME": str(tmp_path), "PATH": __import__("os").environ["PATH"]},
        )
        return result.stdout.strip()

    git("init", "-q")
    git("config", "user.name", "Hermes Test")
    git("config", "user.email", "hermes@example.invalid")
    (repo / "pyproject.toml").write_text('[project]\nname = "hermes-agent"\nversion = "0.21.4"\n', encoding="utf-8")
    git("add", "pyproject.toml")
    git("commit", "-qm", "release")
    git("tag", "v2026.9.21")
    (repo / "pyproject.toml").write_text('[project]\nname = "hermes-agent"\nversion = "0.0.0"\n', encoding="utf-8")
    git("commit", "-qam", "next")

    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: repo)

    info = get_version_info()

    assert info.base_version == "0.21.4"
    assert info.distance == 1
    assert info.derived_version == f"0.21.4+1.g{git('rev-parse', '--short=7', 'HEAD')}"


def test_resolve_stamp_file_honors_install_root(tmp_path, monkeypatch):
    """Sealed installs (the Nix wrapper) point HERMES_INSTALL_ROOT at the stamp dir."""
    stamp = {"commit": "e" * 40, "source": "nix", "distribution": "nix", "updateMechanism": "external"}
    (tmp_path / "install-stamp.json").write_text(json.dumps(stamp))
    monkeypatch.setenv("HERMES_INSTALL_ROOT", str(tmp_path))

    assert _resolve_stamp_file() == tmp_path / "install-stamp.json"

    info = get_version_info()
    assert info.commit == "e" * 40
    assert info.source == "nix"
    assert info.distribution == "nix"


def test_resolve_stamp_file_install_root_without_stamp_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_INSTALL_ROOT", str(tmp_path))
    assert _resolve_stamp_file() is None


def test_resolve_stamp_file_falls_back_to_code_root_when_env_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_INSTALL_ROOT", raising=False)
    stamp = {"commit": "f" * 40, "source": "docker", "updateMechanism": "external"}
    (tmp_path / "install-stamp.json").write_text(json.dumps(stamp))
    monkeypatch.setattr("pm.paths.repo_root", lambda: tmp_path)

    assert _resolve_stamp_file() == tmp_path / "install-stamp.json"


def test_old_updater_version_stub_reads_the_same_stamp_as_version_info(tmp_path):
    """``hermes_cli.__version__`` exists only for shipped updaters that import it after the
    checkout swap (tests/compat/old_updater_surface.json). It must report the stamp's base
    version exactly as get_version_info() does, and the pre-stamp placeholder without one.
    A fresh interpreter, since the stub is evaluated when the package is imported."""
    import os
    import sys

    repo = Path(__file__).resolve().parents[2]
    probe = (
        f"import sys; sys.path.insert(0, {str(repo)!r}); import hermes_cli; "
        "from hermes_cli.version_info import get_version_info; "
        "print(hermes_cli.__version__, get_version_info().base_version)"
    )

    def read(install_root: Path) -> list[str]:
        env = {**os.environ, "HERMES_INSTALL_ROOT": str(install_root)}
        return subprocess.run(
            [sys.executable, "-c", probe], env=env, capture_output=True, text=True, check=True
        ).stdout.split()

    stamped = tmp_path / "stamped"
    stamped.mkdir()
    stamp = {"commit": "c" * 40, "baseVersion": "9.8.7", "source": "ci", "updateMechanism": "external"}
    (stamped / "install-stamp.json").write_text(json.dumps(stamp))
    compat, identity = read(stamped)
    assert compat == identity == stamp["baseVersion"]

    unstamped = tmp_path / "unstamped"
    unstamped.mkdir()
    assert read(unstamped)[0] == "0.0.0"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="the blocking untracked scan uses a FIFO")
def test_a_timed_out_status_probe_never_strands_index_lock(tmp_path):
    """The update opens its receipt with this probe; killed by its 3 s timeout while refreshing
    the index, it used to leave .git/index.lock for the same run's merge to die on (#132089)."""
    def git(*args):
        subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-qm", "a")
    (tmp_path / "junk").mkdir()
    os.mkfifo(tmp_path / "junk" / ".gitignore")  # the untracked scan blocks reading it
    (tmp_path / "junk" / "x").touch()
    (tmp_path / "a.txt").touch()  # stat-dirty: a locking status would refresh the index

    _git_version_info(tmp_path, include_untracked=True)

    assert not (tmp_path / ".git" / "index.lock").exists()


# --- Fork tags (v<upstream>.fork.N) -----------------------------------------


def _git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` with an isolated HOME and no global identity."""
    result = subprocess.run(
        [
            "git",
            "-c", "user.email=hermes@example.invalid",
            "-c", "user.name=Hermes Test",
            *args,
        ],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
        env={"HOME": str(repo.parent), "PATH": os.environ["PATH"]},
    )
    return result.stdout.strip()


def _commit(repo: Path, name: str) -> None:
    (repo / "tracked").write_text(f"{name}\n", encoding="utf-8")
    _git(repo, "add", "tracked")
    _git(repo, "commit", "-qm", name)


def _init_repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q")
    _commit(path, "one")
    return path


def _clone_of(origin: Path, dest: Path) -> Path:
    _git(dest.parent, "clone", "-q", str(origin), str(dest))
    return dest


def _resolve(repo: Path, monkeypatch) -> VersionInfo:
    """Resolve identity for ``repo`` with no install stamp in the way."""
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: None)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: repo)
    _reset_version_info_cache()
    return get_version_info()


def test_fork_only_clone_resolves_the_upstream_base(tmp_path, monkeypatch):
    """A fork clone carries only v0.23.4.fork.1: it must resolve 0.23.4,
    never "unknown" as a stable-only selector would."""
    origin = _init_repo(tmp_path / "origin")
    _git(origin, "tag", "v0.23.4.fork.1")
    repo = _clone_of(origin, tmp_path / "clone")

    info = _resolve(repo, monkeypatch)

    assert info.base_version == "0.23.4"
    assert info.base_version != "unknown"
    assert info.source == "git"


def test_fork_only_clone_counts_from_the_fork_tag(tmp_path, monkeypatch):
    """Distance counts from the fork tag itself (v0.23.4.fork.1..HEAD is 1
    after a second commit), never None, and the derived label agrees."""
    origin = _init_repo(tmp_path / "origin")
    _git(origin, "tag", "v0.23.4.fork.1")
    _commit(origin, "two")
    repo = _clone_of(origin, tmp_path / "clone")

    info = _resolve(repo, monkeypatch)

    # The clone has no ref named v0.23.4, so a wrong base_ref would fail here.
    assert info.base_version == "0.23.4"
    assert info.distance == 1
    short = _git(repo, "rev-parse", "--short=7", "HEAD")
    assert info.derived_version == f"0.23.4.fork.1+1.g{short}"
    assert info.display_version == "0.23.4.fork.1+1"


def test_git_stamp_with_current_commit_uses_live_fork_identity(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    _git(repo, "tag", "v0.23.4.fork.2")
    _commit(repo, "after-release")
    commit = _git(repo, "rev-parse", "HEAD")
    stamp_file = tmp_path / "install-stamp.json"
    stamp_file.write_text(json.dumps({
        "commit": commit,
        "baseVersion": "0.23.4",
        "displayVersion": "0.23.4+1",
        "distance": 1,
        "source": "git",
        "updateMechanism": "self",
    }), encoding="utf-8")
    monkeypatch.setattr("hermes_cli.version_info._resolve_stamp_file", lambda: stamp_file)
    monkeypatch.setattr("hermes_cli.version_info._resolve_repo_dir", lambda: repo)

    info = get_version_info()

    assert info.commit == commit
    assert info.base_version == "0.23.4"
    assert info.distance == 1
    assert info.derived_version == f"0.23.4.fork.2+1.g{commit[:7]}"
    assert info.display_version == "0.23.4.fork.2+1"


def test_plain_stable_clone_still_resolves_its_version(tmp_path, monkeypatch):
    """The stable path is unchanged: upstream's v0.23.4 still wins."""
    origin = _init_repo(tmp_path / "origin")
    _git(origin, "tag", "v0.23.4")
    repo = _clone_of(origin, tmp_path / "clone")

    info = _resolve(repo, monkeypatch)

    assert info.base_version == "0.23.4"
    assert info.derived_version == "0.23.4"
    assert info.distance == 0
    assert info.display_version == "0.23.4"


def test_fork_cut_of_a_newer_upstream_beats_an_older_plain_stable(
    tmp_path, monkeypatch
):
    """v0.23.4.fork.1/.fork.2 beside v0.22.0: the 0.23.4 line wins."""
    origin = _init_repo(tmp_path / "origin")
    _git(origin, "tag", "v0.22.0")
    _commit(origin, "two")
    _git(origin, "tag", "v0.23.4.fork.1")
    _commit(origin, "three")
    _git(origin, "tag", "v0.23.4.fork.2")
    _commit(origin, "four")
    repo = _clone_of(origin, tmp_path / "clone")

    info = _resolve(repo, monkeypatch)

    # 0.23.4 wins over 0.22.0; a stable-only selector would answer 0.22.0.
    # Higher numeric core wins; for equal cores, the larger fork ordinal wins.
    assert info.base_version == "0.23.4"
    assert info.derived_version.startswith("0.23.4.fork.2+")
    # Counted from fork.2 (one commit back), never from v0.22.0 (3).
    assert info.distance == 1
    assert info.display_version == "0.23.4.fork.2+1"


def test_fork_ordinal_selection_is_numeric_and_beats_same_core_stable(
    tmp_path, monkeypatch
):
    origin = _init_repo(tmp_path / "origin")
    _git(origin, "tag", "v0.23.4.fork.2")
    _commit(origin, "ten")
    _git(origin, "tag", "v0.23.4.fork.10")
    _git(origin, "tag", "v0.23.4")
    _commit(origin, "after-release")
    repo = _clone_of(origin, tmp_path / "clone")

    info = _resolve(repo, monkeypatch)

    short = _git(repo, "rev-parse", "--short=7", "HEAD")
    assert info.base_version == "0.23.4"
    assert info.derived_version == f"0.23.4.fork.10+1.g{short}"
    assert info.display_version == "0.23.4.fork.10+1"
    assert info.distance == 1
