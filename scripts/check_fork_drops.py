#!/usr/bin/env python3
"""Detect fork features silently dropped by an "adopt + replay" upstream upgrade.

An adopt+replay upgrade takes the upstream tree wholesale (`--after`, default
HEAD) and re-ports fork features on top of the pre-adopt tree (`--before`).
Anything a fork commit added between `--fork-base` (merge-base with upstream)
and `--before` that silently failed to survive the replay is a drop this
script should catch, even though no test failed.

Two passes, both scoped to fork commits (`--fork-base..--before`, no merges):

  Pass 1 (symbols): names added by `+def`/`+async def`/`+class`/
  `+UPPER_CONSTANT =` lines in non-test .py files (tests/ and the
  plugins/memory/_matrix-memory-mnemosyne/ submodule are excluded). A name is
  a real drop if it is DEFINED in --before and defined NOWHERE in --after.

  Pass 2 (strings): distinctive literal strings (28+ chars) inside
  logger.*/raise/print/HTTPException/_set_fatal_error calls, added by the
  same fork commits. A string is a real drop if it is present in --before and
  absent from --after. This catches logic dropped from inside a function that
  still exists (so pass 1's "still defined" check would miss it).

  Pass 3 (pinned seams): fork-only core seams that are pure inline logic (no
  new def, no log string) so passes 1-2 cannot see them -- e.g. 9d75ee0504's
  trusted pre_llm_call routing, dropped in the 0.19 migration. Each SEAMS
  entry is a (path, literal) that must exist at --after. Not allowlistable:
  if a seam is intentionally retired, delete its entry here.

Intentional drops go in scripts/fork_drops_allowlist.txt (`name  # reason`,
one per line). Anything left unclassified is reported but NOT allowlisted --
treat it as a possible real drop.

Optional --dispositions JSON records reviewed drops by exact source SHA and
finding kind, scoped to the resolved fork-base, before and after commits.
Each source entry requires a reason and symbols/strings arrays. Entries must
match findings remaining after the legacy allowlist; stale entries are errors.

Run: python scripts/check_fork_drops.py --before <pre-adopt-ref> --fork-base <merge-base> [--after HEAD]
     python scripts/check_fork_drops.py --seams-only [--after HEAD|WORKTREE]   # pass 3 only
Exit 1 if any unexplained drop or missing seam remains, 0 otherwise.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ALLOWLIST = ROOT / "scripts" / "fork_drops_allowlist.txt"
REPO = ROOT  # overridable via --repo, mainly for tests against a throwaway repo

SUBMODULE_PREFIX = "plugins/memory/_matrix-memory-mnemosyne/"
EXCLUDED_PREFIXES = ("tests/", "plugins/memory/_matrix-memory-mnemosyne/")

DEF_LINE_RE = re.compile(r"(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
CONST_LINE_RE = re.compile(r"([A-Z][A-Z0-9_]*)\s*=")
CALL_STRING_RE = re.compile(
    r"(?:logger\.\w+|logging\.\w+|raise\s+\w*(?:Exception|Error)|print|HTTPException|_set_fatal_error)"
    r"\s*\([^)]*?[\"']([^\"']{28,})[\"']"
)


# (path, literal, why) -- fork-only core seams; a plugin depends on each.
SEAMS = [
    ("agent/turn_context.py", 'r.get("target") in ("system", "developer")',
     "trusted pre_llm_call routing (9d75ee0504; personas overlay -> system prompt)"),
    ("agent/turn_context.py", 'agent._plugin_trusted_context = "\\n\\n".join(_trusted_parts)',
     "trusted pre_llm_call context stashed on the agent by the collector"),
    ("agent/turn_context.py", 'getattr(agent, "_plugin_trusted_context", "")',
     "trusted pre_llm_call context appended to effective_system"),
    ("agent/turn_api_request.py", '"transform_tools"', "transform_tools hook invocation (mcp_lazy)"),
    ("hermes_cli/plugins.py", '"transform_tools"', "transform_tools in VALID_HOOKS (mcp_lazy)"),
    ("agent/usage_pricing.py", "def register_usage_observer(", "usage observer registry (mcp_lazy)"),
    ("agent/usage_pricing.py", "_notify_usage_observers(usage)", "usage observer notify call (mcp_lazy)"),
    ("plugins/memory/_matrix-memory-mnemosyne/hermes_memory_provider/__init__.py",
     "sleep_beam.canonical_owner_id = self._canonical_owner()",
     "Mnemosyne sleep threads inherit canonical owner (model refresh writes to the right owner)"),
    ("plugins/memory/_matrix-memory-mnemosyne/mnemosyne/core/beam.py",
     "beam.canonical_owner_id = self.canonical_owner_id",
     "Mnemosyne cross-session sweep beams inherit canonical owner"),
    ("plugins/memory/_matrix-memory-mnemosyne/mnemosyne/core/beam.py",
     "SLEEP_AGE_HOURS = int(",
     "Mnemosyne sleep age decoupled from WM TTL (TTL=87600 must not stop consolidation)"),
    ("plugins/memory/_matrix-memory-mnemosyne/hermes_memory_provider/__init__.py",
     "self._beam.canonical_hits(",
     "Mnemosyne recall merges canonical facts (plan step 11b)"),
    ("plugins/memory/_matrix-memory-mnemosyne/hermes_memory_provider/__init__.py",
     '_NIGHTLY_META_KEY = "nightly_sleep_last_run"',
     "Mnemosyne nightly consolidation timer (nightly_sleep_enabled)"),
    ("plugins/memory/_matrix-memory-mnemosyne/hermes_memory_provider/__init__.py",
     "def _strip_reply_quotes(",
     "Mnemosyne memory hygiene (skip/strip rules in sync_turn, sleep skip, retention)"),
    ("plugins/memory/_matrix-memory-mnemosyne/mnemosyne/core/local_llm.py",
     "_NOTHING_DURABLE = _NothingDurable()",
     "Mnemosyne dynamic sleep prompts + NOTHING_DURABLE sentinel (no store, no nightly retry)"),
]


def missing_seams(after: str) -> list[tuple[str, str, str]]:
    missing = []
    for path, text, why in SEAMS:
        ref = [] if after == "WORKTREE" else [after]  # WORKTREE = uncommitted tree
        cwd = REPO
        if path.startswith(SUBMODULE_PREFIX):
            # ponytail: parent git can't grep into a submodule; check its checked-out
            # worktree (ignores --after). Upgrade to `git -C sub grep <gitlink-sha>` if needed.
            cwd, path, ref = REPO / SUBMODULE_PREFIX.rstrip("/"), path[len(SUBMODULE_PREFIX):], []
        r = subprocess.run(["git", "grep", "-q", "-F", text, *ref, "--", path],
                           cwd=cwd, capture_output=True, text=True, check=False)
        if r.returncode not in (0, 1):
            raise RuntimeError(f"git grep failed: {r.stderr.strip()}")
        if r.returncode == 1:
            missing.append((path, text, why))
    return missing


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=False)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def is_excluded(path: str) -> bool:
    return path.endswith(".py") is False or any(
        path.startswith(p) or f"/{p}" in path for p in EXCLUDED_PREFIXES
    )


def fork_commits(fork_base: str, before: str) -> list[str]:
    out = git("log", "--no-merges", "--reverse", "--format=%H", f"{fork_base}..{before}")
    return [line for line in out.splitlines() if line]


def commit_subject(sha: str) -> str:
    return git("log", "-1", "--format=%s", sha).strip()


def extract_added(sha: str) -> tuple[dict[str, str], set[str]]:
    """Return ({symbol_name: kind}, {string}) added by this commit's diff."""
    diff = git("-c", "diff.noprefix=false", "show", "--unified=0", "--no-color", "--no-ext-diff", sha)
    symbols: dict[str, str] = {}
    strings: set[str] = set()
    current_file = None
    included = False
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            included = False
            in_hunk = False
            continue
        if line.startswith("@@ "):
            in_hunk = True
            continue
        if not in_hunk and line.startswith("+++ "):
            raw = line[4:].removesuffix("\t")
            if raw.startswith('"'):
                # Git's C quoting is byte-based (including octal UTF-8 and literal quotes).
                escapes = {ord(k): bytes([v]) for k, v in zip('abtnvfr"\\', (7, 8, 9, 10, 11, 12, 13, 34, 92))}
                path_bytes = re.sub(rb'\\([0-7]{1,3}|[abtnvfr"\\])',
                                    lambda m: bytes([int(m[1], 8)]) if m[1][:1].isdigit() else escapes[m[1][0]],
                                    raw[1:-1].encode("utf-8"))
                raw = path_bytes.decode("utf-8", "surrogateescape")
            current_file = raw[2:] if raw.startswith("b/") else None
            included = bool(current_file) and not is_excluded(current_file)
            continue
        if not in_hunk or not included or not line.startswith("+"):
            continue
        content = line[1:].lstrip()
        m = DEF_LINE_RE.match(content)
        if m:
            symbols.setdefault(m.group(1), "def")
        else:
            m = CONST_LINE_RE.match(content)
            if m:
                symbols.setdefault(m.group(1), "const")
        for sm in CALL_STRING_RE.finditer(content):
            strings.add(sm.group(1))
    return symbols, strings


# Constant-size superset of every per-name symbol pattern below. Git decides
# eligibility (-I, diff drivers/attributes via the commit path); Python only
# buckets blobs by identifier tokens and never judges syntax.
BROAD_SYMBOL_PATTERN = (
    r"(^|[^A-Za-z0-9_])((async[[:space:]]+def|def|class)[[:space:]]+[A-Za-z_][A-Za-z0-9_]*[[:space:]]*[(:]"
    r"|[A-Za-z_][A-Za-z0-9_]*[[:space:]]*=)"
)
TOKEN_RE = re.compile(rb"[A-Za-z_][A-Za-z0-9_]*")
NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
EXCLUDED_PREFIXES_B = tuple(p.encode() for p in EXCLUDED_PREFIXES)
VERIFY_BATCH = 256  # blob ids per verification argv (~10 KB)
READ_CHUNK = 1 << 20


def _git_bytes(args: list[str], ok: tuple[int, ...] = (0,)) -> bytes:
    """Run git, fail closed on unexpected status OR any stderr diagnostic.

    Git can report an unreadable object on stderr and carry on as a nonmatch,
    so exit status alone is not enough.
    """
    r = subprocess.run(["git", *args], cwd=REPO, capture_output=True, check=False)
    if r.returncode not in ok or r.stderr.strip():
        command = "grep" if "grep" in args else args[0]
        raise RuntimeError(f"git {command} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def _grep_records(out: bytes):
    """Yield (path, content) from `git grep -n -z` output: path NUL line NUL content LF."""
    pos = 0
    while pos < len(out):
        i = out.find(b"\0", pos)
        j = out.find(b"\0", i + 1) if i >= 0 else -1
        k = out.find(b"\n", j + 1) if j >= 0 else -1
        if k < 0 or not out[i + 1:j].isdigit():
            raise RuntimeError("git grep failed: malformed output framing")
        yield out[pos:i], out[j + 1:k]
        pos = k + 1


def _ls_tree(commit: str) -> dict[bytes, tuple[bytes, str]]:
    """{raw path: (mode, blob id)} for every non-tree entry of the commit."""
    out = _git_bytes(["ls-tree", "-r", "-z", "--full-tree", commit])
    tree: dict[bytes, tuple[bytes, str]] = {}
    if out and not out.endswith(b"\0"):
        raise RuntimeError("git ls-tree failed: truncated output")
    for entry in out.split(b"\0")[:-1]:
        meta, path = entry.split(b"\t", 1)
        mode, _, oid = meta.split(b" ")
        tree[path] = (mode, oid.decode("ascii"))
    return tree


def _symbol_matches(commit: str, tree: dict[bytes, tuple[bytes, str]], symbols: dict[str, str]) -> set[str]:
    """Exact original Git ERE per name, run only on blobs the broad scan tied to that name."""
    from concurrent.futures import ThreadPoolExecutor

    for name in symbols:
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"unsupported symbol name: {name!r}")
    wanted = {name.encode(): name for name in symbols}
    broad = _git_bytes(
        ["-c", "grep.heading=false", "-c", "grep.break=false", "grep", "-I", "-n", "-z", "--no-color", "--no-column", "--full-name", "--no-textconv",
         "--threads=1", "-E", "-e", BROAD_SYMBOL_PATTERN, commit, "--", "*.py"],
        ok=(0, 1),
    )
    prefix = commit.encode() + b":"
    # name -> {blob id: some path with a broad hit is eligible}. Excluded-path hits
    # stay in the bucket (their exact output must still decode strictly) but never count.
    buckets: dict[str, dict[str, bool]] = {}
    for named_path, content in _grep_records(broad):
        if not named_path.startswith(prefix) or named_path[len(prefix):] not in tree:
            raise RuntimeError("git grep failed: unexpected path in output")
        path = named_path[len(prefix):]
        eligible = not any(path.startswith(p) or b"/" + p in path for p in EXCLUDED_PREFIXES_B)
        oid = tree[path][1]
        for token in set(TOKEN_RE.findall(content)):
            name = wanted.get(token)
            if name is not None:
                blobs = buckets.setdefault(name, {})
                blobs[oid] = blobs.get(oid, False) or eligible

    def verify(job: tuple[str, list[str]]) -> tuple[str, set[str]]:
        name, batch = job
        if symbols[name] == "def":
            pattern = rf"(^|[^A-Za-z0-9_])(async[[:space:]]+def|def|class)[[:space:]]+{name}[[:space:]]*[(:]"
        else:
            pattern = rf"(^|[^A-Za-z0-9_]){name}[[:space:]]*="
        out = _git_bytes(
            ["-c", "grep.heading=false", "-c", "grep.break=false", "grep", "-a", "-n", "-z", "--no-color", "--no-column", "--threads=1", "-E", "-e", pattern, *batch],
            ok=(0, 1),
        )
        hits = set()
        for blob, content in _grep_records(out):
            content.decode("utf-8")  # strict, as before: invalid bytes on an exact match fail
            if blob.decode("ascii") not in batch:
                raise RuntimeError("git grep failed: unexpected blob in output")
            hits.add(blob.decode("ascii"))
        return name, hits

    jobs = ((name, batch) for name, blobs in buckets.items()
            for ids in [list(blobs)]
            for batch in (ids[i:i + VERIFY_BATCH] for i in range(0, len(ids), VERIFY_BATCH)))
    found: set[str] = set()
    with ThreadPoolExecutor(max_workers=8) as pool:
        # Limit queued futures as well as workers; executor.map eagerly consumes inputs.
        from itertools import islice
        while batch_jobs := list(islice(jobs, 32)):
            for name, hits in pool.map(verify, batch_jobs):
                if any(buckets[name][oid] for oid in hits):
                    found.add(name)
    return found


def _literal_regex(literals: set[bytes]) -> re.Pattern[bytes]:
    """Longest-first escaped literal union; content is never interpreted as regex."""
    return re.compile(b"|".join(re.escape(s) for s in sorted(literals, key=lambda s: (-len(s), s))))


def _scan_blobs(oids: list[str], literals: set[bytes]) -> set[bytes]:
    """Read framed blobs sequentially; scan bounded escaped unions over overlapping chunks."""
    import tempfile

    ordered = sorted(literals)
    pending = [set(ordered[i:i + 256]) for i in range(0, len(ordered), 256)]
    regexes = [_literal_regex(batch) for batch in pending]
    keep = max(map(len, literals)) - 1
    found: set[bytes] = set()

    def scan(buf: bytes) -> None:
        for i, batch in enumerate(pending):
            pos = 0
            while batch and (m := regexes[i].search(buf, pos)) is not None:
                lit = m.group()
                found.add(lit)
                batch.remove(lit)
                # Restart at this offset to catch other literals beginning here;
                # later starts still include all overlaps. Retiring immediately
                # prevents repeated hits in large or highly repetitive blobs.
                pos = m.start()
                if batch:
                    regexes[i] = _literal_regex(batch)

    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=REPO,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        assert proc.stdin is not None and proc.stdout is not None
        source, sink = proc.stdout, proc.stdin
        try:
            for oid in oids:
                sink.write(oid.encode("ascii") + b"\n")
                sink.flush()
                header = source.readline(256)
                parts = header[:-1].split(b" ")
                if (not header.endswith(b"\n") or len(parts) != 3 or parts[0] != oid.encode()
                        or parts[1] != b"blob" or not parts[2].isdigit()):
                    raise RuntimeError(f"git cat-file failed: unexpected header {header!r}")
                remaining, tail = int(parts[2]), b""
                while remaining:
                    chunk = source.read(min(remaining, READ_CHUNK))
                    if not chunk:
                        raise RuntimeError(f"git cat-file failed: truncated blob {oid}")
                    remaining -= len(chunk)
                    buf = tail + chunk
                    scan(buf)
                    tail = buf[-keep:] if keep else b""
                if source.read(1) != b"\n":
                    raise RuntimeError(f"git cat-file failed: bad framing after blob {oid}")
            sink.close()
            if source.read(1) != b"":
                raise RuntimeError("git cat-file failed: unexpected trailing output")
        except BaseException:
            try:
                proc.kill()
            except OSError:
                pass  # The child may already have exited.
            raise
        finally:
            # Never let a secondary pipe close failure mask the primary error or
            # prevent reaping the child (notably after a broken pipe).
            active_error = sys.exc_info()[0] is not None
            close_error = None
            for stream in (source, sink):
                try:
                    stream.close()
                except OSError as exc:
                    if close_error is None:
                        close_error = exc
            proc.wait()
            if close_error is not None and not active_error:
                raise close_error
        err.seek(0)
        diagnostics = err.read().strip()
        if proc.returncode != 0 or diagnostics:
            raise RuntimeError(f"git cat-file failed: {diagnostics.decode('utf-8', 'replace')}")
    return found


def _string_matches(tree: dict[bytes, tuple[bytes, str]], strings: set[str]) -> set[str]:
    """Fixed-string presence in any regular-file blob (binary included), like `git grep -q -F`."""
    parts_of: dict[str, list[bytes]] = {}
    for text in strings:
        # Git -F treats newlines as pattern separators (OR); a NUL or empty part has no safe equivalent.
        parts = text.encode("utf-8").split(b"\n")
        if any(not p or b"\0" in p for p in parts):
            raise ValueError(f"unsupported fixed string: {text!r}")
        parts_of[text] = parts
    literals = {p for parts in parts_of.values() for p in parts}
    oids = list(dict.fromkeys(oid for mode, oid in tree.values() if mode in (b"100644", b"100755")))
    seen = _scan_blobs(oids, literals)
    return {text for text, parts in parts_of.items() if any(p in seen for p in parts)}
def snapshot_matches(ref: str, symbols: dict[str, str], strings: set[str]) -> tuple[set[str], set[str]]:
    """Broad path-aware Git scan, narrowed exact verification, streaming byte literals."""
    commit = git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    if not symbols and not strings:
        return set(), set()
    tree = _ls_tree(commit)
    return (_symbol_matches(commit, tree, symbols) if symbols else set(),
            _string_matches(tree, strings) if strings else set())


def load_allowlist(path: Path) -> set[str]:
    if not path.exists():
        return set()
    allowed = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        name = line.partition("#")[0].strip()
        if name:
            allowed.add(name)
    return allowed


def apply_dispositions(path: Path, report: dict, fork_base: str, before: str,
                       after: str) -> tuple[dict, int]:
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
    if not isinstance(doc, dict) or set(doc) != {"fork_base", "before", "after", "findings"}:
        raise ValueError("invalid dispositions shape")
    if (doc["fork_base"], doc["before"], doc["after"]) != (fork_base, before, after):
        raise ValueError("dispositions scope does not match resolved commits")
    findings = doc["findings"]
    if not isinstance(findings, dict):
        raise ValueError("dispositions findings must be an object")
    count = 0
    for sha, entry in findings.items():
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"invalid source SHA: {sha}")
        if not isinstance(entry, dict) or set(entry) != {"reason", "symbols", "strings"}:
            raise ValueError(f"invalid disposition for {sha}")
        if not isinstance(entry["reason"], str) or not entry["reason"].strip():
            raise ValueError(f"missing disposition reason for {sha}")
        for kind in ("symbols", "strings"):
            values = entry[kind]
            if (not isinstance(values, list)
                    or any(not isinstance(value, str) or not value for value in values)
                    or len(values) != len(set(values))):
                raise ValueError(f"invalid or duplicate {kind} for {sha}")
            available = set(report.get(sha, {}).get(kind, []))
            if set(values) - available:
                raise ValueError(f"stale {kind} disposition for {sha}")
            count += len(values)
        if not entry["symbols"] and not entry["strings"]:
            raise ValueError(f"empty disposition for {sha}")
    remaining = {}
    for sha, data in report.items():
        entry = findings.get(sha, {})
        excluded_symbols = set(entry.get("symbols", []))
        excluded_strings = set(entry.get("strings", []))
        symbols = [s for s in data["symbols"] if s not in excluded_symbols]
        strings = [s for s in data["strings"] if s not in excluded_strings]
        if symbols or strings:
            remaining[sha] = {"subject": data["subject"], "symbols": symbols, "strings": strings}
    return remaining, count


def find_drops(before: str, after: str, fork_base: str) -> dict[str, dict]:
    before = git("rev-parse", "--verify", f"{before}^{{commit}}").strip()
    after = git("rev-parse", "--verify", f"{after}^{{commit}}").strip()
    commits = fork_commits(fork_base, before)
    per_commit_symbols: dict[str, dict[str, str]] = {}
    per_commit_strings: dict[str, set[str]] = {}
    all_symbols: dict[str, str] = {}
    all_strings: set[str] = set()
    for sha in commits:
        symbols, strings = extract_added(sha)
        per_commit_symbols[sha] = symbols
        per_commit_strings[sha] = strings
        all_symbols.update(symbols)
        all_strings.update(strings)

    before_symbols, before_strings = snapshot_matches(before, all_symbols, all_strings)
    after_symbols, after_strings = snapshot_matches(
        after, {name: all_symbols[name] for name in before_symbols}, before_strings
    )
    dropped_symbols = before_symbols - after_symbols
    dropped_strings = before_strings - after_strings

    report: dict[str, dict] = {}
    for sha in commits:
        syms = sorted(n for n in per_commit_symbols[sha] if n in dropped_symbols)
        strs = sorted(s for s in per_commit_strings[sha] if s in dropped_strings)
        if syms or strs:
            report[sha] = {"subject": commit_subject(sha), "symbols": syms, "strings": strs}
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--before", help="pre-adopt tree ref (required unless --seams-only)")
    ap.add_argument("--after", default="HEAD", help="post-adopt tree ref (default: HEAD)")
    ap.add_argument("--fork-base", help="merge-base with upstream (required unless --seams-only)")
    ap.add_argument("--seams-only", action="store_true", help="only run pass 3 (pinned seams)")
    ap.add_argument("--allowlist", type=Path, default=DEFAULT_ALLOWLIST)
    ap.add_argument("--dispositions", type=Path, help="reviewed, commit-scoped JSON dispositions")
    ap.add_argument("--repo", type=Path, default=ROOT, help="repo to inspect (default: this repo)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if not args.seams_only and not (args.before and args.fork_base):
        ap.error("--before and --fork-base are required unless --seams-only")
    if not args.seams_only and args.after == "WORKTREE":
        ap.error("--after WORKTREE is only valid with --seams-only (passes 1-2 need a git ref)")
    if args.seams_only and args.dispositions:
        ap.error("--dispositions cannot be used with --seams-only")

    global REPO
    REPO = args.repo

    if args.dispositions:
        try:
            args.fork_base, args.before, args.after = (
                git("rev-parse", "--verify", f"{ref}^{{commit}}").strip()
                for ref in (args.fork_base, args.before, args.after)
            )
        except RuntimeError as exc:
            ap.error(f"invalid dispositions scope: {exc}")

    # SEAMS name paths in THIS repo; a throwaway --repo (tests) has none of them.
    seams = missing_seams(args.after) if REPO.resolve() == ROOT else []
    if args.seams_only:
        for path, text, why in seams:
            print(f"missing seam: {path}: {text!r}  ({why})")
        if not seams:
            print(f"All {len(SEAMS)} pinned fork seams present.")
        return 1 if seams else 0
    report = find_drops(args.before, args.after, args.fork_base)
    allowed = load_allowlist(args.allowlist)
    unexplained: dict[str, dict] = {}
    for sha, data in report.items():
        syms = [n for n in data["symbols"] if n not in allowed]
        strs = [s for s in data["strings"] if s not in allowed]
        if syms or strs:
            unexplained[sha] = {"subject": data["subject"], "symbols": syms, "strings": strs}
    applied = None
    if args.dispositions:
        try:
            unexplained, applied = apply_dispositions(
                args.dispositions, unexplained, args.fork_base, args.before, args.after
            )
        except (OSError, ValueError) as exc:
            ap.error(f"invalid dispositions: {exc}")
    if args.json:
        result = {"drops": unexplained, "missing_seams": seams}
        if applied is not None:
            result["applied_dispositions"] = applied
        print(json.dumps(result, indent=2))
    else:
        if applied is not None:
            print(f"Applied dispositions: {applied}")
        for path, text, why in seams:
            print(f"missing seam: {path}: {text!r}  ({why})")
        if not unexplained:
            print("No unexplained fork drops found.")
        for sha, data in unexplained.items():
            print(f"\n{sha[:10]}  {data['subject']}")
            for n in data["symbols"]:
                print(f"  symbol: {n}")
            for s in data["strings"]:
                print(f"  string: {s}")

    return 1 if unexplained or seams else 0


if __name__ == "__main__":
    sys.exit(main())
