---
name: release
description: Use when tagging and publishing a GitHub release of the Interstellar-code/hermes-agent fork from a merged, verified main commit. Not for upstream releases and never via `scripts/release.py --publish`.
---

# Release the Hermes fork

Publish an already-verified commit from `Interstellar-code/hermes-agent`. Never merge upstream here; that is `upstream-sync`. Never treat a sync approval as publish approval.

## Rules

- Fork only. Every GitHub mutation names `--repo Interstellar-code/hermes-agent`. Never publish, tag or comment upstream. Verify the destination independently instead of trusting a script's origin parsing.
- Rohit approves the exact commit, version, release type and destinations before publication. A changed SHA, version or lane set needs new approval. Never substitute the claim pipeline for an explicitly chosen plain GitHub source-and-notes release.
- For a plain GitHub source-and-notes release, no R2, Cloudflare, signing or container provisioning is required. Do not trigger artifact lanes or claim their gates passed. Use the claim-based sequencer documented in `website/docs/developer-guide/stable-releases.md` only when that lane is explicitly chosen and its version and destinations match the approval; do not silently derive a different version.
- Never bump source version files on `main` merely to publish, or edit `pyproject.toml`'s release placeholder or regenerate `uv.lock` for a stable release. Never move or replace a published tag; corrections require approval of the next fork cut.
- Never commit, push or publish without Rohit's go. Stop and report exact errors; no silent workaround.

## Preconditions

Evaluate these before publication:

1. The exact commit is already on fork `main` and passed the agreed gates. Record the SHA and evidence; report unverified gates and specific waivers honestly.
2. Select the exact version with Rohit before publishing: `v<upstream>.fork.N`, where N is a positive integer that resets for each upstream version. Check existing fork tags and releases to select the next available fork cut. Do not generate CalVer or derive the fork ordinal from the upstream version. The release title and tag must use exactly the same selected identity.
3. Check fork-only clone behavior before publication: both derived and displayed identities retain the `.fork.N` suffix; the numeric upstream base is kept separate for comparison, and a higher fork ordinal wins when upstream bases tie. Record the evidence; do not claim compatibility based on a passing unrelated check.
4. Confirm the working tree and release state, exact destination, and applicable workflow side effects. Fetch tags without collisions: keep upstream tags in an isolated namespace with `--no-tags`; never use `--tags` to overwrite or mix upstream and fork tags. Inspect claim and marker refs and credentials only when relevant to the selected lane. Unverified applicable gates block unless Rohit explicitly accepts the particular risk.
5. If manifests changed, check that `uv.lock` matches them (`uv lock --check`). Reuse recorded results tied to the same SHA and content hashes; use narrow checks for changes rather than repeating an expensive full baseline scan. Never represent missing evidence as a pass.

## Procedure

1. Reconfirm `git remote get-url --push origin` targets `Interstellar-code/hermes-agent`; obtain approval for the exact SHA, fork version, release type and destinations. Inspect any workflows that the chosen action actually triggers and their guards before mutation.
2. For an explicitly selected plain GitHub source-and-notes release, publish the approved tag and notes to `Interstellar-code/hermes-agent` without provisioning or invoking unrelated artifact lanes. Ensure the release title equals the tag exactly. Verify the tag resolves to the approved commit and the release contains the intended notes and GitHub-generated source archives.
3. For an explicitly selected claim-based lane, follow `website/docs/developer-guide/stable-releases.md`, including separate publication approval and documented `release`, `publish`, and `abandon` commands. If the sequencer cannot preserve the approved fork identity, stop rather than substituting its generated version or a different lane. Review retry, older-draft and external artifact side effects before dispatch.
4. Verify the final tag, release and applicable assets and workflow outcomes against the approved commit. Report unverified checks and partial failures plainly; do not imply non-selected artifact gates ran.

## Recovery

- **Claim pushed, dispatch incomplete:** inspect remote claim, draft and workflow state before recovery; never replace or delete the claim, create a manual draft, or blindly repeat `release`.
- **Wrong content or failed gate:** report the exact attempt and obtain approval before retrying. A published tag is immutable: never move, delete or retarget it; select and approve the next fork cut for a correction. For claim-based attempts follow the documented `abandon` procedure where applicable.
- **Partial publication:** inspect the actual release and applicable receipts and destinations, then obtain approval for recovery. Never rebuild or replace accepted bytes, retarget a public release, or move a final tag.
- **Upstream guard missing on a workflow:** stop before triggering it and obtain approval to disable that job or otherwise avoid the side effect.
