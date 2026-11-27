---
name: release
description: Use when tagging and publishing a GitHub release of the Interstellar-code/hermes-agent fork from a merged, verified main commit. Not for upstream releases and never via `scripts/release.py --publish`.
---

# Release the Hermes fork

Publish an already-verified commit from `Interstellar-code/hermes-agent`. Never merge upstream here; that is `upstream-sync`. Never treat a sync approval as publish approval.

## Rules

- Fork only. Every GitHub mutation names `--repo Interstellar-code/hermes-agent`. Never publish, tag or comment upstream. Verify the destination independently instead of trusting a script's origin parsing.
- Rohit approves the exact commit, proposed version, and lane set before the release claim is created. Rohit separately approves publication of the exact green version. A changed SHA or version needs new approval.
- Use the claim-based `release`, `publish`, and `abandon` commands documented in `website/docs/developer-guide/stable-releases.md`. Never bump source version files on `main`, and never edit `pyproject.toml`'s release placeholder or regenerate `uv.lock` for a stable release.
- Never publish through GitHub's UI or call `gh release create`/`gh release edit` directly. The sequencer binds the draft, claim, final tag and artifacts; bypassing it skips the custody checks.
- Never commit, push or publish without Rohit's go. Stop and report exact errors; no silent workaround.

## Preconditions

Evaluate these before claiming a release:

1. The exact commit is already on fork `main` and passed the agreed gates. Record the SHA and evidence.
2. The working tree is clean; no release of this version is already in progress. Inspect remote claim and marker refs.
3. `uv.lock` matches the committed manifests (`uv lock --check`). The source version remains the intentional `0.0.0` placeholder; release identity comes from the immutable claim.
4. Inspect workflows, destinations, credentials and repository guards before any mutation. Unverified host/credential-dependent gates block unless Rohit waives them explicitly.

## Procedure

1. Inspect the stable release workflow and all triggered jobs. Confirm every publish destination and workflow guard. Obtain approval for the exact commit, proposed version and lane set.
2. Reconfirm `git remote get-url --push origin` targets `Interstellar-code/hermes-agent`, then create the approved release claim with `python scripts/release.py release --commit <sha> --bump <patch|minor|major> --remote origin`. Follow `website/docs/developer-guide/stable-releases.md`; do not edit source versions. Do not enable autopublish: publication requires separate approval. Review automatic retry, older-draft publication and external artifact side effects before dispatch.
3. Wait for the claimed gate. Publish only a green, reviewed version with `python scripts/release.py publish --version <version> --remote origin`, and only after Rohit's separate approval of that exact version. For an abandoned attempt use the documented `abandon` command; never delete or move claim refs manually.
4. Verify final tag, release, assets and workflow outcomes against the approved commit. Report unverified checks and partial failures plainly.

## Recovery

- **Claim pushed, dispatch incomplete:** inspect remote claim, draft and workflow state before recovery; never replace or delete the claim, create a manual draft, or blindly repeat `release`.
- **Wrong content or failed gate:** report the exact attempt. Obtain approval before retrying or using `abandon`; a new commit requires a new approved claim.
- **Partial publication:** verify receipt-bound assets and destinations, then obtain approval for the documented sequencer recovery. Never rebuild or replace accepted bytes, retarget a public release, or move a final tag.
- **Upstream guard missing on a workflow:** stop before triggering it and obtain approval to disable that job or otherwise avoid the side effect.
