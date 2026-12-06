---
name: upstream-sync
description: Use when merging a chosen NousResearch/hermes-agent release into the Interstellar-code fork on a sync branch, with preservation gates and a reviewed PR. Not for publishing a release (use `release`).
---

# Upstream sync

Maintainer workflow for `Interstellar-code/hermes-agent`, upstream `NousResearch/hermes-agent`. Integrate a release Rohit chooses, preserve intended fork behavior, then hand off to the companion `release` skill. Run on the present system; never silently move the sync to another host.

## Rules

- Fork only. Every GitHub mutation explicitly targets `Interstellar-code/hermes-agent`. Never publish, comment, or open PRs upstream.
- Ask Rohit before committing, pushing, merging a PR, or publishing.
- Never merge upstream directly on main; use `sync/upstream-<label>`, where `<label>` is the chosen upstream tag (for example `sync/upstream-v0.23.4`).
- Never discard user changes, stash, reset hard, or force push. Stop on a dirty checkout or uncertain disposition. Whole-file side selection on a conflicted path is allowed only with a recorded disposition; restoring or overwriting the working tree outside the merge is banned.
- Preserve fork behavior, not merely paths. Ask before retirement, convergence that removes a fork contract, or any uncertain conflict.
- After three materially different failed attempts, stop and report exact errors. No silent workaround or suppressed gate.
- Gates run sequentially in one checkout. Report incomplete checks and accepted risks explicitly.

## Parallel helpers and context-mode

- Start independent read-only work in preflight: one helper can inspect the registry and prior integration, another can list release candidates while the lead checks the checkout and remotes. Verify cleanliness and remote ownership before fetching; wait for Rohit's choice and pin B/F/U before assigning inventory slices.
- Split inventory and review by feature or non-overlapping paths. Give each helper pinned refs, its scope, and the evidence expected back. Delegate merge edits only with disjoint file ownership and no Git writes. The lead integrates results, handles approvals and Git mutations, and runs shared-checkout gates sequentially. Without a helper tool, run the same slices inline.
- Before opening a merge, check whether the required commit tool supports completing it with hooks enabled. If not, arrange for Rohit to conclude the merge; do not bypass the tool restriction or flatten the history.
- Use context-mode where available (OMP `ctx_execute`, `ctx_batch`, `ctx_search`, or MCP equivalents) for large registry, diff, and log queries. Otherwise filter with shell or Python. Keep full raw gate logs in `$SNAP` either way; report exact commands, pinned inputs, exit statuses, and unresolved findings. Do not rely on filtered output for patch artifacts.

## Facts to verify every run

`FORK-REGISTRY.md` is an evidence ledger, not a completeness guarantee. Reconcile it against git history and actual consumers. Old SHAs, counts and replay advice can be stale.

The fork previously adopted upstream trees without recording upstream ancestry. A current merge-base can therefore predate the last integrated tree. Do not infer the integration baseline from merge-base alone or trust a large ahead/behind count.

Upstream and fork tags can have the same name and different objects. Fetch upstream tags into `refs/upstream-tags/` with `--no-tags`, never overwrite local tags or use `--tags` to fetch them into the shared tag namespace. Integrate the chosen release's actual tagged commit, not an assumed cut point on upstream `main`.

The drop checker omits merge resolutions and non-Python candidate extraction. Its string-presence check includes tests; global matches can mask lost production behavior. Submodule seam checks inspect the checked-out submodule, not the parent gitlink.

## Procedure

### 1. Preflight and choose the release

1. Read the registry and applicable repository instructions. Record clean status, fork main SHA F, origin/upstream URLs, Git version, and release activity. Origin must be the fork; upstream must be NousResearch. Do not alter unrelated work.
2. Fetch upstream tags into an isolated namespace, and detect moved tags yourself. Under `refs/upstream-tags/` a fast-forward tag move updates silently with exit 0; a non-fast-forward move is rejected with exit 1 while the other refs still update. Keep the snapshots outside the repo so the checkout stays clean: `SNAP=$(mktemp -d)` (record the path: each shell call starts fresh, so reuse the literal path later), then `git for-each-ref --format='%(refname) %(objectname)' refs/upstream-tags > "$SNAP/before.txt"`, then `git fetch --no-tags upstream 'refs/tags/*:refs/upstream-tags/*'`, then the same `for-each-ref` into `"$SNAP/after.txt"`, then `LC_ALL=C join "$SNAP/before.txt" "$SNAP/after.txt" | awk '$2 != $3'`. Any output line is a moved upstream tag: stop and investigate. A non-zero fetch exit also means stop, not partial success.
3. List upstream GitHub releases with dates and prerelease status: `gh release list --repo NousResearch/hermes-agent --limit 20`. Ask Rohit which release; do not pick one automatically. Pin tag object and peeled commit U, provenance and signature result where available.
4. Establish B, the last *content-integrated* upstream commit, using the registry and prior integration evidence. Verify B is an ancestor of U; otherwise stop for rollback/rewrite analysis. Record actual merge-base separately.

### 2. Inventory before integration

Draft a dated sync report outside the repo (for example in `$SNAP`), so the checkout stays clean for branching. After section 4, copy it to `docs/sync-reports/<YYYY-MM-DD>-<upstream-tag>.md` (create the folder if missing) and commit it on the sync branch as a docs-only commit on top of R. Its header records B, F, U, tool versions and all command exit statuses. Include a ledger with these columns:

`candidate path/commit | owning feature | behavior/consumers | provenance | tests | disposition | evidence | unresolved risk`.

1. Enumerate B→F changed paths with `git diff --name-status --no-renames B F` and a rename-aware view. Enumerate B→U the same way. Use literal pinned SHAs in commands, not these placeholder letters.
2. Review fork commits and merge-resolution changes since the previous integration. Tree differences are candidates, not proof of fork authorship. Explain upstream/mechanical changes separately.
3. Map every candidate to a feature or evidenced retirement. Inspect shared-file fork symbols and their consumers, not just registry path matches. Enumerate fork-added paths, gitlinks, `.gitmodules`, and fork-owned paths deleted or renamed upstream.
4. Give clean auto-merges in the both-sides overlap an explicit semantic disposition. A conflict-free merge is not preservation evidence.
5. List inaccurate registry claims and missing features in the report draft; apply them on the sync branch as part of R (section 4, step 1), never on `main`. Stamp only completed verification. Preserve historical decisions as historical, not current instructions. Every unresolved candidate or preservation gate blocks merge/release unless Rohit explicitly accepts its particular impact.

### 3. Choose a justified integration construction

Require Git support for `merge-tree --write-tree --merge-base` (Git 2.40 or newer). Missing objects in a partial clone or failed lazy fetching are hard failures, not conflicts. Preview with `git merge-tree --write-tree --merge-base=B F U`; exit 0 means clean, 1 means conflicts, any other failure blocks.

Whichever construction below you choose, first exercise it in a disposable repository: independent additions, upstream deletion, conflicting edits and their resolution, renamed paths, gitlink survival, and subsequent upstream changes. Verify result trees as well as parents. Stop if a case is unverified; do not claim a toy fixture proves real behavior.

If the actual ancestry already represents B correctly, use a normal merge: from a clean tree, `git switch -c sync/upstream-<label> F`, then `git merge --no-ff --no-commit <peeled-U>` and resolve and commit as in step 3 (resolution only) and steps 4–6 below. Otherwise use this topology repair only after reviewing and approving B:

1. Create a zero-tree-change graft M with `git commit-tree F^{tree} -p F -p B -m "<why B is the prior integrated tree>"`. `-m`/`-F` is required or it waits on stdin. This bypasses commit hooks: apply the project's required checks explicitly. Ask permission before creating the commit.
2. Verify `git diff F M` is empty, parent order is F then B, and `git merge-base --all M U` returns only B. If not, stop.
3. From a clean tree, create the branch at the graft: `git switch -c sync/upstream-<label> M`, then merge the **peeled commit** of U, not the tag name (merging an annotated tag embeds a `mergetag` header): `git merge --no-ff --no-commit <peeled-U>`. Resolve using normal index stages. Keep fork contracts on upstream's structure. For generated files run the owning generator; regenerate locks from merged manifests, never blindly transplant them.
4. Before abandoning an in-progress merge, record/export work and ask Rohit; do not run destructive recovery over worker/user edits. `merge-tree` alone provides no merge index or abort state.
5. After reconciliation, the integration commit must retain parents M and U (or F and U for a normal merge). The ancestry graft is not evidence that either side's content survived.
6. Stage the conflict resolutions and the registry corrections listed in section 2, then, on Rohit's go, conclude the merge with `git commit` (no `--amend`). That merge commit is R. Never amend R once section 4's gates start, since they ran against it: gate-produced registry stamps, allowlist entries and the sync report go in the docs-only follow-up commit on top of R.


### 4. Preservation gates and registry

1. Record result commit R (section 3, step 6). Compare B→U and F→R; account for every intentional omission and fork change. Update merge-affected registry rows inside R. Record H from the prior **post-sync merge-base** anchor in `FORK-REGISTRY.md`; do not use a historical analysis table. Once the section 4 gates are resolved (mark any explicitly accepted exceptions as such), record U as the next post-sync merge-base in the reporting commit. This anchor applies after the sync reaches fork `main`.
2. Verify each active fork-added path or approved replacement. For memory, separately verify `.gitmodules`, the gitlink and provider shim. By default keep the exact F gitlink; a change requires compatibility evidence, tests and Rohit's approval. Initialize the submodule and prove its HEAD equals R's gitlink before seam checks.
3. Use the project test interpreter (on this checkout `venv/bin/python`, not bare `python`) to run `scripts/check_fork_drops.py --before F --fork-base H --after R`. Verify `git merge-base F <peeled-U>` equals H (compare by prefix for a short registry anchor). If it differs or the anchor is absent, establish the correct H with Rohit before scanning. Do not substitute B when B is not an ancestor of F. Record the interpreter, scanned commit count and exclusions. Review all findings and allowlist reasons: tree-adoption commits can attribute old upstream code as fork candidates. Prefer exact candidate-scoped `--dispositions` records over new global name exceptions. A timeout, subprocess error or non-UTF-8 diff abort is not a pass. Independently inspect merge-resolution, non-Python, submodule and inline behavior; the checker cannot scan an F→R tree diff directly.
   Runtime is roughly quadratic in scanned commits; the measured figures live in the "Upgrade checklist" of `FORK-REGISTRY.md` §5. Do not repeat an expensive full baseline scan when recorded results identify the same pinned inputs, checker and relevant content hashes. Preserve that evidence and run narrow checks for changed inputs or code; explain exactly what prior evidence covers. If the full required scan has not passed for the applicable inputs, it remains an unmet gate unless Rohit explicitly accepts the particular risk. When a full scan is necessary, run it in the background with an explicit deadline and record elapsed time; an unfinished or killed run is not a pass.
4. Run the same interpreter with `--seams-only --after R`, with the submodule checkout verified against R's gitlink.
5. Derive test files from each feature's consumers and existing registry contracts. Run them through `scripts/run_tests.sh`, including `tests/gateway/test_switchui_contract.py`. Record exact selected files and results. Explicitly cover applicable memory and integration suites excluded by default discovery. Test plugin loading and affected I/O with isolated temporary Hermes state, not production credentials.
   When a SwitchUI Orca handoff is explicitly requested, send it through the requested channel, confirm actual receipt, and follow through on the response before claiming the handoff complete. A passing local contract test does not establish cross-project compatibility: report SwitchUI compatibility as UNVERIFIED until actual compatibility evidence exists, distinct from passing checks.
   Budget honestly for the full-suite scope: `scripts/run_tests.sh -j 6 --file-timeout 300` is the registry's checklist entry and can take hours. Agree its scope with Rohit before starting rather than discovering the cost mid-sync.
6. Version fields (`__version__` and `__release_date__` in `hermes_cli/__init__.py`, `version` in `pyproject.toml`): on conflict take upstream's values, so the merge matches upstream's manifests and `uv.lock`. Select the fork release identity separately under the `release` skill, never during the sync. Run `uv lock --check` when version/dependencies change; regenerate using `uv lock` if required. No new dependencies without approval. Investigate retry flakes and preserve runner exit codes. The known-failures parser is supplementary, never proof that tests ran completely.
7. The registry's full upgrade checklist remains an additional release requirement; agree its execution with Rohit rather than silently replacing it with a partial run. Report unavailable host/credential checks as blocking or obtain a specific waiver.
   A passing drop checker does not replace the full test suite: the checker only looks for added symbols and log strings, and never imports code, loads plugins or exercises runtime behavior.

### 5. Independent review and PR

First review: inventory completeness, clean auto-merges, conflict resolutions and fork contracts. Second fresh review: final gate evidence and release readiness. Ask the designated Claude Orca reviewer at major decisions when Rohit supplies a tab; report actual reviewers/models used, not intended ones.

Then, in this order:

1. Predict which PR checks will be noisy or fail because of this topology: the graft's parents make the PR's merge-base..HEAD span tens of thousands of upstream commits, so contributor-authorship and supply-chain diff checks will see upstream commits. State them for Rohit with each waiver or fix; never silence them by squashing. This is a known consequence, not a defect in the repo.
2. Obtain Rohit's approval to push and open the PR.
3. Push the sync branch: first confirm `git remote get-url --push origin` prints the fork's URL (`https://github.com/Interstellar-code/hermes-agent`, with or without `.git`, or its SSH form); otherwise stop. Then `git push origin refs/heads/sync/upstream-<label>:refs/heads/sync/upstream-<label>` (no `+`, no `--force`).
4. Create the PR against the fork explicitly, with title and body given so `gh` does not prompt: `gh pr create --repo Interstellar-code/hermes-agent --base main --head sync/upstream-<label> --title "<title>" --body-file <file>`. If GraphQL fails, use REST: `gh api repos/Interstellar-code/hermes-agent/pulls -f base=main -f head=sync/upstream-<label> -f title="<title>" -F body=@<file>`.
5. After the reviews and Rohit's approval to merge, merge only with `gh pr merge <n> --merge --repo Interstellar-code/hermes-agent`. The repo allows squash and rebase merges: **never squash or rebase this sync**, since that drops U's ancestry.

### 6. Release and report

After the PR merges, bring local `main` up to date: `git fetch --no-tags origin && git switch main && git merge --ff-only origin/main` (stop if it is not a fast-forward). Then load `.claude/skills/release/SKILL.md`. Supply final verified SHA, upstream release, sync report, reviews and accepted risks. Do not treat the sync approval as publish approval.

If a runtime refresh is requested, inspect the actual installed launchd job and its configuration separately from any ephemeral ensure/start action. Check whether idle-exit applies and report observed state and limitations; do not claim a durable service merely because an ensure or start succeeded.

Report: selected upstream release and commit, fork PR, registry changes, conflict/clean-merge dispositions, gate outcomes and exclusions, final fork SHA, release link if actually published, and actions remaining for Rohit. Never call an incomplete or waived sync unconditionally clean.
