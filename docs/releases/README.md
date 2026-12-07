# Releases

One release is implemented at a time. A tag is created only when that release's gate passes, and
every tag carries its acceptance evidence. This directory holds the gate definitions and, for each
tag, an immutable directory with the manifest, checksums, release notes and evidence index.

## Principles

1. **One release at a time.** The next release is not started until the previous one is tagged, or
   explicitly deferred with its gate unmet and its evidence recorded.
2. **Tag only on a passing gate.** A release candidate is a commit whose gate evaluation returns
   PASS with nonzero expected traffic and a complete reconciliation. A FAIL or a BLOCKED result is
   not a release; it is a recorded outcome that the next change must address.
3. **Evidence is immutable.** A run directory is written once. A corrected run is a new directory
   with a new identifier, and the release report names both.
4. **Tag and directory record each other.** The annotated tag points at the released commit, and
   the directory `releases/<tag>/` records that same commit. The directory is documentation
   committed after the tag; the tag is never moved to include it, and the directory is never
   edited after publication.
5. **Release notes are in English and carry no dates.** Behaviour is described, not dated.
6. **The licence decision is recorded in the manifest** as Apache-2.0 with the `LICENSE` text digest, not only in `LICENSE`.

## Directory layout

```text
releases/
  README.md
  release-gates.md
  <tag>/                      # one directory per released tag, immutable
    manifest.json
    checksums.sha256
    release-notes.md
    verdict.json
    evidence-index.md
```

| File | Content |
| --- | --- |
| `manifest.json` | Tag, commit SHA, pinned versions and image digests, fixtures, gate identifiers, verdict, evidence paths and licence decision |
| `checksums.sha256` | SHA-256 of every attached artifact and evidence file, in `sha256sum` format |
| `release-notes.md` | What the release delivers, its gate result, known limitations and how to reproduce it, in English and without dates |
| `verdict.json` | The gate evaluation result for the released commit: PASS, FAIL or BLOCKED, with reasons |
| `evidence-index.md` | Where each piece of evidence lives, which drill or gate it supports and what it proves |

The full evidence directories are attached to the tagged GitHub release and referenced from
`evidence-index.md`. A compact example may be committed in the repository; the full artifacts are
attached with checksums because they can be large.

## Manifest

The manifest pins what a reviewer needs to reproduce the release. Pinning is not optional: a
floating image tag would make the attached evidence unreproducible.

| Field | Content |
| --- | --- |
| `tag` | Annotated tag name, for example `v0.1` |
| `commit` | Full 40-character Git SHA the tag points at |
| `verdict` | PASS, FAIL or BLOCKED from the gate evaluation |
| `fixtures` | Fixture identifiers and expected outputs the release claims |
| `gates` | Gate identifiers passed, including drill IDs such as F01 and, for later releases, ML01 or AI01 |
| `versions` | Engine and schema versions, including the canonical document and contract versions |
| `images` | Component name to image digest, not a tag |
| `dependencies` | Pinned versions of every shipped dependency, including the ClickHouse connector and the model bundle digest where applicable |
| `evidence` | Relative paths of run directories and the SHA-256 of each |
| `licence` | The licence decision for the release and the path of the recorded licence text |
| `host` | The declared reference host for performance claims; absent when the release makes no performance claim |

The licence is Apache-2.0, confirmed by the project owner. The
confirmation is a recorded decision in the manifest; changing it later is a new release, because
the manifest is immutable.

## Release procedure

1. **Freeze scope.** The release issue lists the accepted scope, the affected contracts, the test
   IDs and the expected evidence. No new capability is added after the gate run starts.
2. **Run the gate.** Evaluate the release gate from
   [`release-gates.md`](release-gates.md) on the candidate commit with the same services and
   durable settings as the release. Gate evaluation runs by default; it returns `0` for PASS, `1`
   for FAIL and `2` for BLOCKED. For v1.4.2 and later the publication guard also requires the
   candidate's F07 same-offset sink witness artifact; a green workflow conclusion without a valid
   witness is BLOCKED.
3. **Collect evidence.** Write the run directories, the fault timelines, the expected and observed
   results, the differences and the timings. Include the reproducible seed, Git SHA, configuration
   and reference host. Confirm that every run directory is complete and that the verifier
   reconciled every intent.
4. **Complete the manifest.** Fill every field, compute the checksums and confirm that the pinned
   image digests and dependency versions are the ones actually exercised.
5. **Write the release notes.** English, no dates, no performance claim that the attached report
   does not support. State the gate result and the known limitations plainly.
6. **Create the annotated tag** at the candidate commit, publish the GitHub release and attach the
   manifest, checksums, notes, verdict and evidence index, plus the evidence artifacts.
7. **Record the directory** under `releases/<tag>/` in a documentation commit after the tag, and
   link the tag from the Wiki. The manifest names the tagged commit, so the directory and the tag
   can be checked against each other.

A release that fails or is blocked does not get a tag. Its evidence is still recorded, because a
recorded failure is what prevents the same defect from being rediscovered later.

## Release notes

Release notes describe:

- The behaviour delivered, in the vocabulary of the specification (fills, receipts, turnover,
  journals, streams).
- The gate identifiers that passed, including each drill ID.
- The reproduction command and the evidence directory name.
- Known limitations and any deferred scope, named as deferred rather than fixed.
- For v1.0 and later, the link to the performance report and the declared reference host.

They do not describe a date, a schedule or an intention that is not in the tagged commit.

## Withdrawing or superseding a release

A published tag and its directory are never moved, deleted or rewritten. When a release is found
to be defective:

- It is marked as superseded in a new release's notes, with a pointer to the new tag.
- The old evidence is preserved, because it is the record of what was actually certified.
- The defect is fixed forward in a new release whose gate includes the previously failed check.

This is the same rule that applies to architecture decisions: a record of what happened is not
edited to look like a record of what should have happened.

## Checklist

- [ ] The release issue's accepted scope is frozen and every item is implemented.
- [ ] The gate in `release-gates.md` returns PASS with nonzero expected traffic.
- [ ] Every run directory is complete, immutable and named in the evidence index.
- [ ] The manifest is complete, including pinned image digests and the licence decision.
- [ ] `checksums.sha256` verifies against the attached artifacts.
- [ ] Release notes are in English, carry no dates and make no unsupported claim.
- [ ] The annotated tag points at the manifest commit.
- [ ] `releases/<tag>/` is committed, and the tag is linked from the Wiki.

## Related documents

- [`release-gates.md`](release-gates.md) — the per-tag gate definitions.
- [Wiki: Deployment and Releases](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/Deployment-and-Releases)
- [Wiki: SRE and Failure Drills](https://github.com/SergeyGer/Resilient-Core-Trading/wiki/SRE-and-Failure-Drills)
- [`docs/security/github-security-baseline.md`](../security/github-security-baseline.md) — the
  controls that protect this path.
