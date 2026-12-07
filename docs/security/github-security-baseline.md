# GitHub security baseline

This page records the GitHub controls applied to
`SergeyGer/Resilient-Core-Trading`, how each one is set, and how a reviewer verifies it. The
configuration is stored as code in
[`scripts/tools/github_governance.py`](../../scripts/tools/github_governance.py), which is
idempotent: running it again converges the repository to the declared state.

The controls protect the integrity of the code and the release path. They are supply-chain and
repository controls for a demonstrator that uses synthetic market data, synthetic identities and
locally issued test credentials. They are not a claim of regulatory compliance; any such claim
requires a separate assessment.

## Control summary

| Control | State | How set | How verified |
| --- | --- | --- | --- |
| Main branch protection: pull request required, 1 approving review, linear history, no force pushes, no deletions | Enabled | `PUT /repos/{owner}/{repo}/branches/main/protection` from the governance script | `gh api repos/SergeyGer/Resilient-Core-Trading/branches/main/protection` |
| Dependabot alerts | Enabled | `PUT /repos/{owner}/{repo}/vulnerability-alerts` from the governance script | `gh api repos/SergeyGer/Resilient-Core-Trading/vulnerability-alerts` returns HTTP 204 |
| Dependabot security updates | Enabled | `PUT /repos/{owner}/{repo}/automated-security-fixes` from the governance script | `gh api repos/SergeyGer/Resilient-Core-Trading/automated-security-fixes` returns HTTP 204 |
| Dependabot version updates | Configured | [`.github/dependabot.yml`](../../.github/dependabot.yml), committed | File review; `gh api repos/SergeyGer/Resilient-Core-Trading/contents/.github/dependabot.yml` |
| Secret scanning | Enabled | GitHub default for a public repository; confirmed in Settings → Code security | `gh api repos/SergeyGer/Resilient-Core-Trading --jq '.security_and_analysis.secret_scanning.status'` |
| Secret scanning push protection | Enabled | GitHub default for a public repository; confirmed in Settings → Code security | `gh api repos/SergeyGer/Resilient-Core-Trading --jq '.security_and_analysis.secret_scanning_push_protection.status'` |
| Private vulnerability reporting | Enabled | `PUT /repos/{owner}/{repo}/private-vulnerability-reporting` from the governance script | `gh api repos/SergeyGer/Resilient-Core-Trading/private-vulnerability-reporting` |
| Default workflow permissions: read-only, no PR approval | Enabled | `PUT /repos/{owner}/{repo}/actions/permissions/workflow` from the governance script | `gh api repos/SergeyGer/Resilient-Core-Trading/actions/permissions/workflow` |
| Third-party actions pinned by commit SHA | Policy, enforced on every workflow | Repository policy; review requirement in the CI change | Workflow review plus a static check for `uses:` refs that are not full SHAs |
| Dependabot malware alerts | Manual step pending | GitHub UI: Settings → Code security → Dependabot alerts → Malware alerts | UI state; no REST field exists yet (upstream `github/rest-api-description` issue 6251) |

## Verified public release state

## Verified public release state

The repository is public, the default branch is `main`, and no self-hosted runners are registered.
Branch protection on `main` requires the `build-and-test` status check, one approving review with stale
review dismissal, no force pushes and no branch deletion. Dependabot vulnerability alerts and security
updates are enabled, the open Dependabot alert count is zero, secret scanning and push protection are
enabled, and the open secret-scanning alert count is zero. Dependabot version updates are declared in
`.github/dependabot.yml`. The release path additionally requires both `CI` and `Analytics E2E` green on
the exact candidate SHA through the publication guard, so a repository status context for the
dispatched analytical workflow is not needed for PR merges.

Dependabot malware alerts are exposed only as a UI toggle under the Dependabot alerts configuration;
GitHub does not publish a REST field for that toggle. The release sign-off records the manual UI check
separately from the API-verifiable controls. The machine-readable snapshot of the current API-verifiable
state is `evidence/examples/v1.4.1/repository-governance.json`.

## Branch protection on `main`

The protected branch requires a pull request with one approving review, a linear commit history,
and it rejects force pushes and branch deletions. Stale reviews are dismissed on new commits, the
branch cannot be deleted, and conversation resolution is required. Squash merging is the only
enabled merge method and the merged branch is deleted automatically.

Required status checks are deliberately not set yet. The governance script leaves
`required_status_checks` unset until the CI workflow exists and its check name is stable; adding a
check name that no workflow produces would block every pull request. The CI work item adds
`CI / build-and-test` as a required check together with the workflow.

Verification:

```bash
gh api repos/SergeyGer/Resilient-Core-Trading/branches/main/protection \
  --jq '{pr: .required_pull_request_reviews.required_approving_review_count,
         linear: .required_linear_history.enabled,
         force: .allow_force_pushes.enabled,
         deletions: .allow_deletions.enabled,
         checks: .required_status_checks}'
```

The expected result is one approving review, linear history enabled, force pushes disabled,
deletions disabled, and an empty or absent required-status-check block until CI lands.

## Dependency controls

Dependabot alerts and Dependabot security updates are enabled for the repository. Version updates
are declared in `.github/dependabot.yml` for four ecosystems:

| Ecosystem | Directory | Schedule | Notes |
| --- | --- | --- | --- |
| `maven` | `/` | Weekly | Minor and patch updates grouped; limit of 10 open pull requests |
| `github-actions` | `/` | Weekly | Limit of 5 open pull requests |
| `docker` | `/deploy/compose` | Weekly | Image updates for the Compose profiles |
| `pip` | `/` | Weekly | Python tooling used by the verifier and scripts |

Dependabot pull requests follow the same branch protection and review rules as any other change;
an automated update is never exempt from the gate.

Verification:

```bash
gh api repos/SergeyGer/Resilient-Core-Trading/vulnerability-alerts -i | head -1
gh api repos/SergeyGer/Resilient-Core-Trading/automated-security-fixes -i | head -1
gh api repos/SergeyGer/Resilient-Core-Trading/contents/.github/dependabot.yml \
  --jq '.content' | base64 -d
```

## Secret scanning and push protection

Secret scanning is enabled, and push protection rejects a push that contains a recognised
credential before it reaches the repository. Local development secrets are never committed:
`.git-token` and `.env` files are ignored, and the repository contains only synthetic identities
and locally issued test credentials.

Verification:

```bash
gh api repos/SergeyGer/Resilient-Core-Trading \
  --jq '.security_and_analysis | {secret_scanning, secret_scanning_push_protection}'
gh api repos/SergeyGer/Resilient-Core-Trading/secret-scanning/alerts
```

A push-protection bypass, if one is ever used, is recorded as an alert with the reason it was
allowed and is reviewed like any other security event.

## Private vulnerability reporting

Private vulnerability reporting is enabled, so a reporter can submit an advisory without opening
a public issue. The supported path is documented in [`SECURITY.md`](../../SECURITY.md): use the
Security tab → Report a vulnerability, and include the affected component, a reproduction and the
expected impact. Reports must not contain real credentials, personal data or production market
data.

Verification:

```bash
gh api repos/SergeyGer/Resilient-Core-Trading/private-vulnerability-reporting
```

## Workflow permissions and action pinning

The default `GITHUB_TOKEN` permission for workflows is read-only, and workflows cannot approve
pull requests. A workflow that needs more must request it explicitly with a `permissions:` block,
which makes the elevation visible in review rather than implicit.

Third-party actions are pinned by full commit SHA, not by a moving tag. A tag can be reassigned;
a SHA cannot. The pinned SHA and the upstream release it corresponds to are recorded in the
workflow, and Dependabot updates the pin through a reviewed pull request.

Verification:

```bash
gh api repos/SergeyGer/Resilient-Core-Trading/actions/permissions/workflow
grep -RnE 'uses:[[:space:]]+[^#]+@(v[0-9]|main|master)' .github/workflows || echo "all uses pinned"
```

The static check is part of the CI work item. Until the first workflow lands, the policy is
enforced by review; the repository has no other workflow definitions that could bypass it.

## Malware alerts

GitHub exposes a "Malware alerts" toggle under Settings → Code security → Dependabot alerts. It
is a manual UI step because the GitHub REST API has no field for it yet (upstream:
[github/rest-api-description issue
6251](https://github.com/github/rest-api-description/issues/6251)). The toggle is switched on in
the UI and recorded here; the control table lists it as pending until a reviewer has observed the
enabled state, because no automated check can. The governance script sends the field
optimistically; the request is harmless and becomes effective if the API gains it, but it is not
evidence that the toggle is on.

Because there is no API, the state is verified by a human in the settings page, and the
configuration-as-code record cannot converge this one setting. Until the API exposes it, the
repository's release checklist includes the manual confirmation, and the governance issue remains
open for that item.

## Residual risks and review

- The malware-alert toggle is the only control without an API, so it can drift unnoticed between
  manual checks.
- Required status checks are absent until CI exists; during that period branch protection relies
  on review and linear history rather than on an automated build.
- Branch protection applies to `main` only. Release tags are protected by the release process and
  by the immutability of `releases/<tag>/`, not by a separate tag-protection rule.
- Dependabot alerts and secret scanning produce findings that still need a human decision; an
  open alert is not a remediation.

Review these controls whenever a security-relevant change is proposed, whenever a new workflow or
dependency ecosystem is added, and before each release tag. A change to an architectural control
is recorded as an ADR; other changes are recorded as issues.
