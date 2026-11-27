---
name: release
description: Publish a verified fork commit and its release.
---

# Release the Hermes fork

Publish an already-verified commit from `Interstellar-code/hermes-agent`. Never merge upstream here; that is `upstream-sync`. Never treat a sync approval as publish approval.

## Rules

- Fork only. Every GitHub mutation names `--repo Interstellar-code/hermes-agent`. Never publish, tag or comment upstream. Verify the destination independently instead of trusting a script's origin parsing.
- Rohit approves the exact commit, tag name and target release before any push or publish. A single approval never covers a different SHA.
- Publish one approved ref. Never `git push --tags`, never force or replace an existing tag, never retry blindly after a timeout.
- Do not run `scripts/release.py --publish`. It pushes `HEAD --tags`, falls back to `NousResearch/hermes-agent` when origin parsing fails, can continue toward release creation after a failed push, and has no canary mode. Use its useful parts only on a throwaway branch if Rohit approves an explicit change.
- Never commit, push or publish without Rohit's go. Stop and report exact errors; no silent workaround.

## Preconditions

Confirm all of these before publishing:

1. The target SHA is the commit that was tested and reviewed. If merge or version bumps created a new tree, its affected checks and review have run on that tree. Record the evidence path.
2. `git fetch origin` first, then fork `main` equals `origin/main` and is the expected commit; intended upstream ancestry is present (`git merge-base --is-ancestor <upstream-target> origin/main` when relevant).
3. The working tree is clean and the release is not already published or in progress. Recheck remote refs immediately before pushing.
4. Required gates passed on this tree, with exclusions and accepted risks recorded. Unverified credential-dependent gates are blocking unless Rohit waives them explicitly.
5. Version metadata, changelog source, `uv.lock` consistency and any generated artifacts match the intended tree.
6. Any tag name that collides with an upstream tag (for example `v2026.9.24`) is understood. Use a fork-specific tag when ambiguity would mislead `git fetch --tags` in other clones. Check `git rev-parse -q --verify refs/tags/<tag>` and `git ls-remote --tags origin refs/tags/<tag>` before tagging: an older clone may hold an upstream tag of that name locally, and `git tag -a` refuses to overwrite it.

## Procedure

1. Inspect the fork's current release automation and the workflows that a push or a published release triggers. Identify jobs, destinations, secrets and repository guards. Ask Rohit to approve the side effects of the exact operation, and check the guard on any workflow that could publish elsewhere.
2. Record the target SHA and proposed tag. Confirm the tag name is free on the fork and that no remote tag names your target differently.
3. Confirm the release notes/changelog describe the fork's changes and do not claim upstream authorship or unverified contents. Never fabricate notes or test results.
4. Obtain approval for the exact SHA, tag name and destination in one message. If any of them changes, ask again.
5. Verify the push destination itself, not just its name: `git remote get-url --push origin` must equal the fork's URL, or push to the explicit `https://github.com/Interstellar-code/hermes-agent` URL instead of `origin`.
6. Create the tag against the approved SHA explicitly: `git tag -a <tag> <sha> -m "<message>"`. Verify `git rev-parse <tag>^{commit}` equals the approved SHA.
7. Push closed, one ref at a time. Branch only if the remote lacks it: skip when `git ls-remote origin refs/heads/main` already equals the SHA; otherwise `git push origin <sha>:refs/heads/main` (no `+`, no `--force`, so non-fast-forward is rejected). Then `git push origin refs/tags/<tag>:refs/tags/<tag>`. Never `--follow-tags` or `--tags`: they can carry other tags. Stop on any error and inspect remote state before retrying.
8. Verify remotely before creating the release: the tag ref exists and its peeled commit equals the approved SHA (`git ls-remote origin refs/tags/<tag>` plus `gh api repos/Interstellar-code/hermes-agent/git/ref/tags/<tag>`, dereferencing an annotated tag object).
9. Create a draft release bound to the existing remote tag: `gh release create <tag> --repo Interstellar-code/hermes-agent --verify-tag --draft --notes-file <file>`. `--verify-tag` is mandatory: without it, `gh` creates a new tag at the default branch tip when the tag is missing, which can publish the wrong commit. Then confirm the draft's target tag still peels to the approved SHA, and only after that publish it (`gh release edit <tag> --draft=false --repo Interstellar-code/hermes-agent`).
10. Inspect assets, target SHA and triggered workflow runs. If a push or release call times out or partially fails, determine from remote state whether it took effect before retrying. Never replace a tag. A pushed tag without a published release is partial publication: report it plainly.
11. Report: approved SHA, tag, release link, asset list, triggered workflow outcomes, checks and evidence, and anything unverified. Do not call a release complete without the remote verification evidence.

## Recovery

- **Pushed tag, no release:** report and create a `--verify-tag --draft` release against the existing tag only after confirming its peeled SHA; do not re-tag.
- **Wrong content on the approved SHA:** stop. Never move or force a tag or rewrite published history; raise a follow-up release with Rohit.
- **Failed workflow or deployment:** report the failed run, its destination, and whether it touched an external system. Do not retry publishing to compensate.
- **Upstream guard missing on a workflow:** stop before triggering it and obtain approval to disable that job or otherwise avoid the side effect.
