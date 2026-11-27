---
name: upstream-sync
description: Sync an upstream release into the Hermes fork safely.
---

# Upstream sync

Maintainer workflow for `Interstellar-code/hermes-agent`, upstream `NousResearch/hermes-agent`. Integrate a release Rohit chooses, preserve intended fork behavior, then hand off to the companion `release` skill. Run on the present system; never silently move the sync to another host.

## Rules

- Fork only. Every GitHub mutation explicitly targets `Interstellar-code/hermes-agent`. Never publish, comment, or open PRs upstream.
- Ask Rohit before committing, pushing, merging a PR, or publishing. Building the skills does not authorize any of these operations.
- Never merge upstream directly on main; use `sync/upstream-<label>`.
- Never discard user changes, stash, reset hard, or force push. Stop on a dirty checkout or uncertain disposition. Whole-file side selection on a conflicted path is allowed only with a recorded disposition; restoring or overwriting the working tree outside the merge is banned.
- Preserve fork behavior, not merely paths. Ask before retirement, convergence that removes a fork contract, or any uncertain conflict.
- After three materially different failed attempts, stop and report exact errors. No silent workaround or suppressed gate.
- Gates run sequentially in one checkout. Report incomplete checks and accepted risks explicitly.

## Facts to verify every run

`FORK-REGISTRY.md` is an evidence ledger, not a completeness guarantee. Reconcile it against git history and actual consumers. Old SHAs, counts and replay advice can be stale.

The fork previously adopted upstream trees without recording upstream ancestry. A current merge-base can therefore predate the last integrated tree. Do not infer the integration baseline from merge-base alone or trust a large ahead/behind count.

Upstream and fork tags can have the same name and different objects. Fetch upstream tags into `refs/upstream-tags/`, never overwrite local tags. Hermes release topology is not Orca's: include the chosen release's actual commit, not an assumed upstream-main cut point.

The drop checker omits merge resolutions and non-Python candidate extraction. Its string-presence check includes tests; global matches can mask lost production behavior. Submodule seam checks inspect the checked-out submodule, not the parent gitlink.

## Procedure

### 1. Preflight and choose the release

1. Read the registry and applicable repository instructions. Record clean status, fork main SHA F, origin/upstream URLs, Git version, and release activity. Origin must be the fork; upstream must be NousResearch. Do not alter unrelated work.
2. Fetch upstream tags into an isolated namespace: `git fetch --no-tags upstream 'refs/tags/*:refs/upstream-tags/*'`. The refspec has no `+`, so a moved upstream tag is rejected; a non-zero exit means stop and investigate, not partial success.
3. List upstream GitHub releases with dates and prerelease status. Ask Rohit which release; do not pick one automatically. Pin tag object and peeled commit U, provenance and signature result where available.
4. Establish B, the last *content-integrated* upstream commit, using the registry and prior integration evidence. Verify B is an ancestor of U; otherwise stop for rollback/rewrite analysis. Record actual merge-base separately.

### 2. Inventory before integration

Create a dated sync report in the session artifacts. Its header records B, F, U, tool versions and all command exit statuses. Include a ledger with these columns:

`candidate path/commit | owning feature | behavior/consumers | provenance | tests | disposition | evidence | unresolved risk`.

1. Enumerate B→F changed paths with `git diff --name-status --no-renames B F` and a rename-aware view. Enumerate B→U the same way. Use literal pinned SHAs in commands, not these placeholder letters.
2. Review fork commits and merge-resolution changes since the previous integration. Tree differences are candidates, not proof of fork authorship. Explain upstream/mechanical changes separately.
3. Map every candidate to a feature or evidenced retirement. Inspect shared-file fork symbols and their consumers, not just registry path matches. Enumerate fork-added paths, gitlinks, `.gitmodules`, and fork-owned paths deleted or renamed upstream.
4. Give clean auto-merges in the both-sides overlap an explicit semantic disposition. A conflict-free merge is not preservation evidence.
5. Update inaccurate registry claims and missing features; stamp only completed verification. Preserve historical decisions as historical, not current instructions. Every unresolved candidate or preservation gate blocks merge/release unless Rohit explicitly accepts its particular impact.

### 3. Choose a justified integration construction

Require Git support for `merge-tree --write-tree --merge-base` (Git 2.40 or newer). Missing objects in a partial clone or failed lazy fetching are hard failures, not conflicts. Preview with `git merge-tree --write-tree --merge-base=B F U`; exit 0 means clean, 1 means conflicts, any other failure blocks.

If the actual ancestry already represents B correctly, use a normal no-commit merge on the sync branch. Otherwise use this topology repair only after reviewing and approving B:

1. Create a zero-tree-change graft M with `git commit-tree F^{tree} -p F -p B -m "<why B is the prior integrated tree>"`. `-m`/`-F` is required or it waits on stdin. This bypasses commit hooks: apply the project's required checks explicitly. Ask permission before creating the commit.
2. Verify `git diff F M` is empty, parent order is F then B, and `git merge-base --all M U` returns only B. If not, stop.
3. From a clean tree, create the branch at the graft: `git switch -c sync/upstream-<label> M`, then merge the **peeled commit** of U, not the tag name (merging an annotated tag embeds a `mergetag` header): `git merge --no-ff --no-commit <peeled-U>`. Resolve using normal index stages. Keep fork contracts on upstream's structure. For generated files run the owning generator; regenerate locks from merged manifests, never blindly transplant them.
4. Before abandoning an in-progress merge, record/export work and ask Rohit; do not run destructive recovery over worker/user edits. `merge-tree` alone provides no merge index or abort state.
5. After reconciliation, the integration commit must retain parents M and U (or F and U for a normal merge). The ancestry graft is not evidence that either side's content survived.

Exercise the selected method in a disposable repository before using it: independent additions, upstream deletion, conflicting edits and their resolution, renamed paths, gitlink survival, subsequent upstream changes, and PR merge topology. Verify result trees as well as parents. Stop if a case is unverified; do not claim a toy fixture proves real behavior.

### 4. Preservation gates and registry

1. Record result commit R. Compare B→U and F→R; account for every intentional omission and fork change. Update every affected registry row in the same divergence-touching commit, including moved paths and tests.
2. Verify each active fork-added path or approved replacement. For memory, separately verify `.gitmodules`, the gitlink and provider shim. By default keep the exact F gitlink; a change requires compatibility evidence, tests and Rohit's approval. Initialize the submodule and prove its HEAD equals R's gitlink before seam checks.
3. Run the checker with the interpreter `scripts/run_tests.sh` selects, never bare `python` (bare `python` resolves outside the project venv on this Mac). Determine it once: `scripts/run_tests.sh` probes `.venv` then `venv` and skips any without pytest; on this checkout that is `venv/bin/python`. Then `venv/bin/python scripts/check_fork_drops.py --before F --fork-base H --after R`, where H is a recorded common-history fork boundary justified by the prior audit. Do not substitute B when B is not an ancestor of F. Record the interpreter, scanned commit count and exclusions. Review all findings and allowlist reasons. The checker's commit enumeration includes tree-adopt commits as "fork" commits, so expect upstream-authored symbol noise; allowlist reasons must say so. A timeout or subprocess error is not a pass. A non-UTF-8 diff byte now aborts the scan by design. Independently inspect merge-resolution, non-Python, submodule and inline behavior; the checker cannot scan an F→R tree diff directly.
   **Measured cost, 2026-11-27 (this checkout):** 3 commits 0.4 s, 25 commits 21 s, 75 commits 141 s — roughly quadratic, because every distinct candidate triggers cached whole-tree `git grep`s per distinct ref. 425 commits did not finish in 30 minutes. The registry's "~15 min" is stale. Run the full scan in the background with an explicit deadline, record elapsed time, and treat an unfinished or killed run as an unmet gate. For iteration, scan a bounded range first; the release gate still needs the full range.
4. Run the same interpreter with `--seams-only --after R`, with the submodule checkout verified against R's gitlink.
5. Derive test files from each feature's consumers and existing registry contracts. Run them through `scripts/run_tests.sh`, including `tests/gateway/test_switchui_contract.py`. Record exact selected files and results. Explicitly cover applicable memory and integration suites excluded by default discovery. Test plugin loading and affected I/O with isolated temporary Hermes state, not production credentials.
   Budget honestly for the full-suite scope: `scripts/run_tests.sh -j 6 --file-timeout 300` is the registry's checklist entry and can take hours. Agree its scope with Rohit before starting rather than discovering the cost mid-sync.
6. Run `uv lock --check` when version/dependencies change; regenerate using `uv lock` if required. No new dependencies without approval. Investigate retry flakes and preserve runner exit codes. The known-failures parser is supplementary, never proof that tests ran completely.
7. The registry's full upgrade checklist remains an additional release requirement; agree its execution with Rohit rather than silently replacing it with a partial run. Report unavailable host/credential checks as blocking or obtain a specific waiver.
   The scanner's own runtime is not a substitute for the full-suite run: it inspects added symbols and log strings only, never imports, plugin loading, or runtime behavior.

### 5. Independent review and PR

First review: inventory completeness, clean auto-merges, conflict resolutions and fork contracts. Second fresh review: final gate evidence and release readiness. Ask the designated Claude Orca reviewer at major decisions when Rohit supplies a tab; report actual reviewers/models used, not intended ones.

Use fork-explicit REST PR creation/inspection where GraphQL fails. Obtain approval before push and merge. Require merge-commit or verified fast-forward integration: **never squash or rebase this sync**, since that can drop U's ancestry.

Before opening the PR, predict which PR checks will be noisy or fail because of this topology: the graft's parents make the PR's merge-base..HEAD span tens of thousands of upstream commits, so contributor-authorship and supply-chain diff checks will see upstream commits. State them for Rohit with each waiver or fix; never silence them by squashing. This is a known consequence, not a defect in the repo.

### 6. Release and report

Load `.claude/skills/release/SKILL.md`. Supply final verified SHA, upstream release, sync report, reviews and accepted risks. Do not treat the sync approval as publish approval.

Report: selected upstream release and commit, fork PR, registry changes, conflict/clean-merge dispositions, gate outcomes and exclusions, final fork SHA, release link if actually published, and actions remaining for Rohit. Never call an incomplete or waived sync unconditionally clean.
