"""scripts/check_fork_drops.py catches fork features silently dropped by an
adopt+replay upgrade: a def added by a fork commit that no longer exists
anywhere post-adopt (pass 1), and a distinctive log string dropped from
inside a function that still exists (pass 2)."""
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_fork_drops.py"

ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "PATH": "/usr/bin:/bin:/usr/local/bin",
}


def _dispositions(base, before, after, findings):
    return {"fork_base": base, "before": before, "after": after, "findings": findings}


def test_scoped_dispositions_match_exact_source_kind_and_text(tmp_path):
    apply = runpy.run_path(str(SCRIPT))["apply_dispositions"]
    a, b = "a" * 40, "b" * 40
    scope = ("c" * 40, "d" * 40, "e" * 40)
    report = {
        a: {"subject": "one", "symbols": ["same", "keep"],
            "strings": ["same", " text # exact "]},
        b: {"subject": "two", "symbols": ["same"], "strings": ["same"]},
    }
    entry = {"reason": "reviewed", "symbols": ["same"], "strings": [" text # exact "]}
    doc = _dispositions(*scope, {a: entry})
    path = tmp_path / "dispositions.json"
    path.write_text(json.dumps(doc))
    remaining, count = apply(path, report, *scope)
    assert count == 2
    assert remaining[a] == {"subject": "one", "symbols": ["keep"], "strings": ["same"]}
    assert remaining[b] == report[b]
    with pytest.raises(ValueError, match="scope"):
        apply(path, report, *scope[:2], "f" * 40)
    for invalid in (
        {**entry, "strings": ["text # exact"]},
        {**entry, "symbols": ["same", "same"]},
        {**entry, "reason": " "},
    ):
        path.write_text(json.dumps(_dispositions(*scope, {a: invalid})))
        with pytest.raises(ValueError):
            apply(path, report, *scope)
    path.write_text('{"fork_base": "x", "fork_base": "y"}')
    with pytest.raises(ValueError, match="duplicate JSON key"):
        apply(path, report, *scope)


def test_dispositions_cli_resolves_refs_and_keeps_seams(tmp_path, monkeypatch, capsys):
    main = runpy.run_path(str(SCRIPT))["main"]
    g = main.__globals__
    sha, base, before, after = (letter * 40 for letter in "abcd")
    calls = []

    def seams(ref):
        calls.append(("seams", ref))
        return [("x", "seam", "required")]

    def drops(before_ref, after_ref, base_ref):
        calls.append(("drops", before_ref, after_ref, base_ref))
        return {sha: {"subject": "s", "symbols": ["lost"], "strings": []}}

    def resolve(*args):
        calls.append(("resolve", args[-1]))
        return {"base^{commit}": base, "before^{commit}": before,
                "after^{commit}": after}[args[-1]]

    g.update(missing_seams=seams, ROOT=tmp_path, find_drops=drops, git=resolve)
    path = tmp_path / "d.json"
    path.write_text(json.dumps(_dispositions(base, before, after, {
        sha: {"reason": "reviewed", "symbols": ["lost"], "strings": []}
    })))
    monkeypatch.setattr(sys, "argv", ["scanner", "--repo", str(tmp_path), "--before", "before",
                                     "--fork-base", "base", "--after", "after",
                                     "--dispositions", str(path), "--json"])
    assert main() == 1
    assert calls == [
        ("resolve", "base^{commit}"), ("resolve", "before^{commit}"),
        ("resolve", "after^{commit}"), ("seams", after),
        ("drops", before, after, base),
    ]
    assert json.loads(capsys.readouterr().out) == {
        "drops": {}, "applied_dispositions": 1, "missing_seams": [["x", "seam", "required"]],
    }


def test_dispositions_cli_applies_after_allowlist(tmp_path):
    repo, base, before, after = _make_repo(tmp_path)
    allowlist = tmp_path / "allowlist"
    allowlist.write_text("lost_feature\n")
    path = tmp_path / "d.json"
    entry = {"reason": "reviewed", "symbols": [], "strings": [
        "distinctive lost feature message across the upgrade"
    ]}
    path.write_text(json.dumps(_dispositions(base, before, after, {before: entry})))
    args = [sys.executable, str(SCRIPT), "--repo", str(repo), "--before", before[:12],
            "--after", after[:12], "--fork-base", base[:12], "--allowlist", str(allowlist),
            "--dispositions", str(path), "--json"]
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"drops": {}, "missing_seams": [], "applied_dispositions": 1}
    entry["symbols"] = ["lost_feature"]
    path.write_text(json.dumps(_dispositions(base, before, after, {before: entry})))
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert "stale" in result.stderr


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], check=True,
                        capture_output=True, text=True, env=ENV)
    return r.stdout.strip()


def _run(repo, before, after, fork_base, allowlist):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--before", before,
         "--after", after, "--fork-base", fork_base, "--allowlist", str(allowlist)],
        capture_output=True, text=True, check=False,
    )


def _make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    mod = repo / "mod.py"

    mod.write_text("def existing():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "upstream base")
    fork_base = _git(repo, "rev-parse", "HEAD")

    mod.write_text(
        "def existing():\n    pass\n\n\n"
        "def lost_feature():\n"
        '    logger.warning("distinctive lost feature message across the upgrade")\n'
        "    return True\n"
    )
    _git(repo, "commit", "-aqm", "fork: add lost_feature")
    before = _git(repo, "rev-parse", "HEAD")

    mod.write_text("def existing():\n    pass\n")
    _git(repo, "commit", "-aqm", "adopt: replace tree wholesale")
    after = _git(repo, "rev-parse", "HEAD")

    return repo, fork_base, before, after


def test_drop_detected_and_allowlist_suppresses_it(tmp_path):
    repo, fork_base, before, after = _make_repo(tmp_path)
    allowlist = tmp_path / "allowlist.txt"

    result = _run(repo, before, after, fork_base, allowlist)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "lost_feature" in result.stdout
    assert "distinctive lost feature message across the upgrade" in result.stdout

    allowlist.write_text(
        "lost_feature  # test: intentionally dropped\n"
        "distinctive lost feature message across the upgrade  # test: intentionally dropped\n"
    )
    result = _run(repo, before, after, fork_base, allowlist)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "No unexplained fork drops found." in result.stdout


def test_pinned_seams_present_in_worktree():
    """Pass 3: fork-only inline seams (trusted pre_llm_call routing, transform_tools,
    register_usage_observer) must exist in this repo's working tree."""
    r = subprocess.run([sys.executable, str(SCRIPT), "--seams-only", "--after", "WORKTREE"],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_failed_commit_inspection_raises(tmp_path):
    import runpy

    import pytest

    scanner = runpy.run_path(str(SCRIPT))
    repo, _, _, _ = _make_repo(tmp_path)
    extract_added = scanner["extract_added"]
    extract_added.__globals__["REPO"] = repo

    with pytest.raises(RuntimeError, match="git .*show .* failed:"):
        extract_added("nonexistent-commit")


def test_snapshot_batch_preserves_matching_semantics(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, _, _, _ = _make_repo(tmp_path)
    match = scanner["snapshot_matches"]
    match.__globals__["REPO"] = repo
    (repo / "tests").mkdir()
    (repo / "tests" / "only.py").write_text(
        'def test_only(): pass\nmessage = "shared distinctive message inside test file"\n'
    )
    (repo / "nested").mkdir()
    (repo / "nested" / "name:with newline\n.py").write_text(
        'async def kept_one(): pass\nclass kept_two: pass\nVALUE = 1\n'
    )
    (repo / "binary.dat").write_bytes(b'\x00binary distinctive message in binary file\x00')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "snapshot")
    symbols, strings = match("HEAD", {
        "kept_one": "def", "kept_two": "def", "VALUE": "const",
        "test_only": "def", "kept": "def", "VALUE_wrong": "const",
    }, {
        "shared distinctive message inside test file",
        "distinctive message inside test file",
        "binary distinctive message in binary file",
        "message absent from the snapshot entirely",
    })
    assert symbols == {"kept_one", "kept_two", "VALUE"}
    assert strings == {
        "shared distinctive message inside test file",
        "distinctive message inside test file",
        "binary distinctive message in binary file",
    }


def test_snapshot_git_error_and_non_utf8_fail_closed(tmp_path):
    import runpy

    import pytest

    scanner = runpy.run_path(str(SCRIPT))
    repo, _, _, _ = _make_repo(tmp_path)
    match = scanner["snapshot_matches"]
    match.__globals__["REPO"] = repo
    with pytest.raises(RuntimeError, match="git .* failed"):
        match("not-a-ref", {"name": "def"}, set())
    (repo / "bad.py").write_bytes(b'def name(): pass  # \xff\n')
    _git(repo, "add", "bad.py")
    _git(repo, "commit", "-qm", "non utf8")
    with pytest.raises(UnicodeDecodeError):
        match("HEAD", {"name": "def"}, set())


def test_repeated_candidate_attribution_and_last_kind(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, fork_base, _, _ = _make_repo(tmp_path)
    (repo / "mod.py").write_text('def repeated(): pass\ndef MIXED(): pass\n')
    _git(repo, "commit", "-aqm", "first occurrence")
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "mod.py").write_text('REPEATED = 1\nMIXED = 1\n')
    _git(repo, "commit", "-aqm", "second occurrence")
    (repo / "mod.py").write_text('def repeated(): pass\nREPEATED = 1\nMIXED = 2\n')
    _git(repo, "commit", "-aqm", "third occurrence")
    third = _git(repo, "rev-parse", "HEAD")
    (repo / "mod.py").write_text('REPEATED = 1\ndef MIXED(): pass\n')
    _git(repo, "commit", "-aqm", "adopt")
    find_drops = scanner["find_drops"]
    find_drops.__globals__["REPO"] = repo
    report = find_drops(third, "HEAD", fork_base)
    assert "repeated" in report[first]["symbols"]
    assert "repeated" in report[third]["symbols"]
    assert "MIXED" in report[first]["symbols"]
    assert "MIXED" in report[third]["symbols"]


def test_leading_dash_literal_is_not_a_git_option(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, fork_base, _, _ = _make_repo(tmp_path)
    message = "--distinctive fork message beginning with dashes"
    (repo / "mod.py").write_text(f'print("{message}")\n')
    _git(repo, "commit", "-aqm", "fork: leading dash literal")
    before = _git(repo, "rev-parse", "HEAD")
    (repo / "mod.py").write_text("pass\n")
    _git(repo, "commit", "-aqm", "adopt: remove literal")
    find_drops = scanner["find_drops"]
    find_drops.__globals__["REPO"] = repo
    report = find_drops(before, "HEAD", fork_base)
    assert report[before]["strings"] == [message]


def test_quoted_paths_preserve_exclusions_and_candidate_attribution(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, base, _, _ = _make_repo(tmp_path)
    (repo / 'tests').mkdir()
    (repo / 'tests' / 'quoted"\tname.py').write_text('def excluded_name(): pass\n')
    path = repo / '-quoted"\nname.py'
    path.write_text('def quoted_feature(): pass\n')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-qm', 'fork quoted names')
    before = _git(repo, 'rev-parse', 'HEAD')
    extract = scanner['extract_added']
    extract.__globals__['REPO'] = repo
    assert extract(before)[0] == {'quoted_feature': 'def'}
    match = scanner['snapshot_matches']
    assert match(before, {'excluded_name': 'def', 'quoted_feature': 'def'}, set())[0] == {'quoted_feature'}
    path.write_text('pass\n')
    _git(repo, 'commit', '-aqm', 'adopt quoted file')
    assert scanner['find_drops'](before, 'HEAD', base)[before]['symbols'] == ['quoted_feature']


def test_binary_literals_overlap_cross_chunks_and_not_blob_boundaries(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, _, _, _ = _make_repo(tmp_path)
    (repo / 'a.bin').write_bytes(b'\0xxabababa\xffcaf\xc3\xa9\0tail')
    (repo / 'b.bin').write_bytes(b'head')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-qm', 'binary overlap')
    match = scanner['snapshot_matches']
    match.__globals__.update(REPO=repo, READ_CHUNK=3)
    strings = {'aba', 'ababa', 'baba', 'café', 'tailhead', '--missing', 'absent\naba'}
    assert match('HEAD', {}, strings)[1] == {'aba', 'ababa', 'baba', 'café', 'absent\naba'}


def test_symbol_attributes_and_excluded_invalid_utf8(tmp_path):
    import runpy
    import pytest

    scanner = runpy.run_path(str(SCRIPT))
    repo, _, _, _ = _make_repo(tmp_path)
    (repo / '.gitattributes').write_text('textual.py diff\nhidden.py -diff\n')
    (repo / 'textual.py').write_bytes(b'\0def textual(): pass\n')
    (repo / 'hidden.py').write_text('def hidden(): pass\n')
    (repo / 'tests').mkdir()
    (repo / 'tests' / 'bad.py').write_bytes(b'def rejected(): pass # \xff\n')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-qm', 'attribute eligibility')
    match = scanner['snapshot_matches']
    match.__globals__['REPO'] = repo
    assert match('HEAD', {'textual': 'def', 'hidden': 'def'}, set())[0] == {'textual'}
    with pytest.raises(UnicodeDecodeError):
        match('HEAD', {'rejected': 'def'}, set())


def test_cat_file_partial_reads_and_failures(monkeypatch):
    import io
    import runpy
    import pytest

    scanner = runpy.run_path(str(SCRIPT))
    scan = scanner['_scan_blobs']
    oid = 'a' * 40

    class Partial(io.BytesIO):
        def read(self, n=-1):
            return super().read(min(n, 2) if n >= 0 else n)

    class Process:
        def __init__(self, output, code=0):
            self.stdin = io.BytesIO()
            self.stdout = Partial(output)
            self.returncode = code
        def kill(self):
            self.returncode = -9
        def wait(self):
            return self.returncode

    def use(output, code=0):
        monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: Process(output, code))

    good = f'{oid} blob 6\n'.encode() + b'abcdef\n'
    use(good)
    assert scan([oid], {b'bcde'}) == {b'bcde'}
    for output in (good[:-2], good[:-1] + b'!', f'{oid} missing\n'.encode(),
                   good.replace(b'blob', b'tree'), good.replace(oid.encode(), b'b' * 40)):
        use(output)
        with pytest.raises(RuntimeError, match='git cat-file failed'):
            scan([oid], {b'bcde'})
    use(good, 1)
    with pytest.raises(RuntimeError, match='git cat-file failed'):
        scan([oid], {b'bcde'})

    def with_diagnostic(*args, **kwargs):
        kwargs['stderr'].write(b'object access warning\n')
        return Process(good)

    monkeypatch.setattr(subprocess, 'Popen', with_diagnostic)
    with pytest.raises(RuntimeError, match='object access warning'):
        scan([oid], {b'bcde'})


def test_grep_diagnostic_is_not_silently_a_nonmatch(monkeypatch):
    import runpy
    import pytest

    scanner = runpy.run_path(str(SCRIPT))
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(
        a, 1, stdout=b'', stderr=b'error: unable to read object'))
    with pytest.raises(RuntimeError, match='unable to read object'):
        scanner['_git_bytes'](['grep', '-e', 'name', 'HEAD'], ok=(0, 1))


def test_space_paths_are_extracted_and_attributed(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, base, _, _ = _make_repo(tmp_path)
    (repo / 'space name.py').write_text('def spaced_feature(): pass\n')
    (repo / 'quoted space " name.py').write_text('def quoted_spaced_feature(): pass\n')
    (repo / 'tests').mkdir()
    (repo / 'tests' / 'excluded space.py').write_text('def excluded_feature(): pass\n')
    _git(repo, 'add', '-A')
    _git(repo, 'commit', '-qm', 'fork space names')
    before = _git(repo, 'rev-parse', 'HEAD')
    extract = scanner['extract_added']
    extract.__globals__['REPO'] = repo
    assert extract(before)[0] == {'spaced_feature': 'def', 'quoted_spaced_feature': 'def'}
    (repo / 'space name.py').write_text('pass\n')
    (repo / 'quoted space " name.py').write_text('pass\n')
    _git(repo, 'commit', '-aqm', 'adopt space names')
    report = scanner['find_drops'](before, 'HEAD', base)
    assert report[before]['symbols'] == ['quoted_spaced_feature', 'spaced_feature']


def test_added_plus_plus_line_does_not_reset_file_scope(tmp_path):
    import runpy

    scanner = runpy.run_path(str(SCRIPT))
    repo, base, _, _ = _make_repo(tmp_path)
    (repo / 'mod.py').write_text('++ heading\ndef after_heading(): pass\n')
    _git(repo, 'commit', '-aqm', 'fork hunk heading')
    before = _git(repo, 'rev-parse', 'HEAD')
    extract = scanner['extract_added']
    extract.__globals__['REPO'] = repo
    assert extract(before)[0] == {'after_heading': 'def'}
    (repo / 'mod.py').write_text('pass\n')
    _git(repo, 'commit', '-aqm', 'adopt hunk heading')
    assert scanner['find_drops'](before, 'HEAD', base)[before]['symbols'] == ['after_heading']


def test_cat_file_broken_pipe_preserves_error_and_reaps(monkeypatch):
    import io
    import runpy
    import pytest

    scan = runpy.run_path(str(SCRIPT))['_scan_blobs']

    class BrokenSink(io.BytesIO):
        def write(self, data):
            raise BrokenPipeError('primary write failure')

        def close(self):
            raise BrokenPipeError('secondary close failure')

    class Process:
        def __init__(self):
            self.stdin = BrokenSink()
            self.stdout = io.BytesIO()
            self.returncode = None
            self.waited = False

        def kill(self):
            self.returncode = -9

        def wait(self):
            self.waited = True
            return self.returncode

    proc = Process()
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: proc)
    with pytest.raises(BrokenPipeError, match='primary write failure'):
        scan(['a' * 40], {b'candidate'})
    assert proc.waited
