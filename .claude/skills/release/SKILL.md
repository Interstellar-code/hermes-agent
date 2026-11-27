---
name: release
description: Use when tagging and publishing a GitHub release of the Interstellar-code/hermes-agent fork from a merged, verified main commit. Not for upstream releases and never via `scripts/release.py --publish`.
---

# Release the Hermes fork

Publish an already-verified commit from `Interstellar-code/hermes-agent`. Never merge upstream here; that is `upstream-sync`. Never treat a sync approval as publish approval.

## Rules

- Fork only. Every GitHub mutation names `--repo Interstellar-code/hermes-agent`. Never publish, tag or comment upstream. Verify the destination independently instead of trusting a script's origin parsing.
- Rohit approves the exact commit, tag name and target release before the tag push or publish. The version-bump branch push in Procedure step 2 needs its own go. A single approval never covers a different SHA.
- Publish one approved ref. Never `git push --tags`, never force or replace an existing tag, never retry blindly after a timeout.
- Do not run `scripts/release.py --publish`. It pushes `HEAD --tags`, falls back to `NousResearch/hermes-agent` when origin parsing fails, can continue toward release creation after a failed push, and has no canary mode. Its dry run (no `--publish`) is allowed for drafting notes, see Procedure step 4.
- Never commit, push or publish without Rohit's go. Stop and report exact errors; no silent workaround.

## Preconditions

Evaluate these after Procedure step 2 and before step 5. The SHA handed over by `upstream-sync` is the parent of the version-bump commit, not the release target; affected checks re-run on the bump commit's tree.

1. The target SHA is the commit that was tested and reviewed. If merge or version bumps created a new tree, its affected checks and review have run on that tree. Record the evidence path.
2. `git fetch origin` first, then fork `main` equals `origin/main`, and the target SHA is already on it through a merged PR (`git merge-base --is-ancestor <sha> origin/main`). The only branch this skill pushes is the version-bump branch in step 2, on Rohit's go; it never pushes `main`. Also confirm intended upstream ancestry is present (`git merge-base --is-ancestor <upstream-target> origin/main` when relevant).
3. The working tree is clean and the release is not already published or in progress. Recheck remote refs immediately before pushing.
4. Required gates passed on this tree, with exclusions and accepted risks recorded. Unverified credential-dependent gates are blocking unless Rohit waives them explicitly.
5. The version-bump commit (Procedure step 2) is merged, and `uv lock --check` passes on the target SHA.
6. Any tag name that collides with an upstream tag (for example `v2026.9.24`) is understood. Use a fork-specific tag when ambiguity would mislead `git fetch --tags` in other clones. Check `git rev-parse -q --verify refs/tags/<tag>` and `git ls-remote --tags origin refs/tags/<tag>` before tagging: an older clone may hold an upstream tag of that name locally, and `git tag -a` refuses to overwrite it.

## Procedure

1. Inspect the fork's current release automation and the workflows that a push or a published release triggers. Identify jobs, destinations, secrets and repository guards. Ask Rohit to approve the side effects of the exact operation, and check the guard on any workflow that could publish elsewhere.
2. Bump the version through a PR before tagging. Convention (see `gh release list --repo Interstellar-code/hermes-agent`): tag `v<YYYY.M.D>`; for another release the same day append `.2`, then `.3` (what `scripts/release.py` generates; older history also has `.1`). Title: `Hermes Agent v<semver> (<tag without the v>)`, for example `Hermes Agent v0.19.13 (2026.8.12.2)`. Semver: patch +1 from the current `__version__` unless Rohit names one; get the semver approved together with the tag. Before branching: `git fetch origin`; confirm the working tree is clean; confirm the tag name is free (`git rev-parse -q --verify refs/tags/<tag>` prints nothing and `git ls-remote --tags origin refs/tags/<tag>` prints nothing), so a taken name is caught before the bump PR. Then: `git switch -c release/<tag> origin/main`; set `__version__` to the semver and `__release_date__` to the tag without the v in `hermes_cli/__init__.py` and `version` in `pyproject.toml`; run `uv lock`; run the affected tests; commit with Rohit's go; first confirm `git remote get-url --push origin` prints the fork's URL (`https://github.com/Interstellar-code/hermes-agent`, with or without `.git`, or its SSH form); otherwise stop; push with `git push origin refs/heads/release/<tag>:refs/heads/release/<tag>`; open `gh pr create --repo Interstellar-code/hermes-agent --base main --head release/<tag> --title "<title>" --body-file <file>`; after approval merge with `gh pr merge <n> --merge --repo Interstellar-code/hermes-agent`. Then `git fetch origin && git switch main && git merge --ff-only origin/main`. The target SHA is `git rev-parse origin/main` after that merge (the merge commit `gh pr merge --merge` creates); confirm `git diff <bump-commit> <target-sha>` is empty.
3. Record the target SHA and proposed tag. Confirm the tag name is free on the fork, and that no other tag on the fork already points at this SHA (`git ls-remote --tags origin`, filtered for the SHA), so one commit is not released twice under two names.
4. Draft the notes into a file. A starting point is the dry run of `scripts/release.py`, run with HEAD at the target SHA and with no `--bump` (the bump is already merged, so `--bump` would label the notes one version too high): `venv/bin/python scripts/release.py --output <notes-file>`, adding `--date <YYYY.M.D>` when the tag date is not today. Put `<notes-file>` outside the repo; without `--publish` the script then writes nothing to the checkout. The script takes the newest local `v20*` tag as the previous release, not the nearest ancestor, and logs `<prev>..HEAD`. After an upstream sync that range holds tens of thousands of upstream commits, so do not use its output then: draft from `git log --no-merges <previous fork tag>..<target-sha> ^<peeled-U>` instead, plus one line naming the upstream release (from the sync report). Edit it so the notes describe the fork's changes and do not claim upstream authorship or unverified contents. Never fabricate notes or test results.
5. Obtain approval for the exact SHA, tag name and destination in one message. If any of them changes, ask again.
6. Recheck the push destination itself, not just its name, immediately before the tag push: `git remote get-url --push origin` must equal the fork's URL, or push to the explicit `https://github.com/Interstellar-code/hermes-agent` URL instead of `origin`.
7. Create the tag against the approved SHA explicitly: `git tag -a <tag> <sha> -m "<message>"`. Verify `git rev-parse <tag>^{commit}` equals the approved SHA.
8. Push only the tag: `git push origin refs/tags/<tag>:refs/tags/<tag>`. Never push a branch here, and never `--follow-tags` or `--tags`: they can carry other tags. Stop on any error and inspect remote state before retrying.
9. Verify remotely before creating the release that the tag's peeled commit equals the approved SHA. Plain `git ls-remote origin refs/tags/<tag>` shows the tag object, not the commit; use `git ls-remote origin 'refs/tags/<tag>^{}'`. With gh: `gh api repos/Interstellar-code/hermes-agent/git/ref/tags/<tag> --jq .object.sha` gives the tag object, then `gh api repos/Interstellar-code/hermes-agent/git/tags/<obj-sha> --jq .object.sha` gives the commit.
10. Create a draft release bound to the existing remote tag: `gh release create <tag> --repo Interstellar-code/hermes-agent --verify-tag --draft --title "Hermes Agent v<semver> (<tag without the v>)" --notes-file <notes-file>`. `--verify-tag` is mandatory: without it, `gh` creates a new tag at the default branch tip when the tag is missing, which can publish the wrong commit. Then confirm the draft's target tag still peels to the approved SHA, and only after that publish it (`gh release edit <tag> --draft=false --repo Interstellar-code/hermes-agent`).
11. Inspect assets, target SHA and triggered workflow runs. If a push or release call times out or partially fails, determine from remote state whether it took effect before retrying. Never replace a tag. A pushed tag without a published release is partial publication: report it plainly.
12. Report: approved SHA, tag, release link, asset list, triggered workflow outcomes, checks and evidence, and anything unverified. Do not call a release complete without the remote verification evidence.

## Recovery

- **Pushed tag, no release:** report and create a `--verify-tag --draft` release against the existing tag only after confirming its peeled SHA; do not re-tag.
- **Wrong content on the approved SHA:** stop. Never move or force a tag or rewrite published history; raise a follow-up release with Rohit.
- **Failed workflow or deployment:** report the failed run, its destination, and whether it touched an external system. Do not retry publishing to compensate.
- **Upstream guard missing on a workflow:** stop before triggering it and obtain approval to disable that job or otherwise avoid the side effect.
