#!/usr/bin/env bash
# Publish the editable wiki sources in docs/wiki/ to the repository Wiki.
#
# The repository files remain the editable source; never edit the Wiki in the browser.
# Authentication uses .git-token (ignored by git) through an in-memory credential helper so the
# token never appears in the git configuration or in the remote URL.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOKEN_FILE="${ROOT}/.git-token"
if [[ -n "${GITHUB_TOKEN:-}" ]]; then
  TOKEN="${GITHUB_TOKEN}"
elif [[ -f "${TOKEN_FILE}" ]]; then
  TOKEN="$(cat "${TOKEN_FILE}")"
else
  echo "no token: set GITHUB_TOKEN or provide .git-token" >&2
  exit 2
fi

declare -a SOURCES=(
  "00-Market-Context.md:Market-Context.md"
  "01-Overview-and-Streaming-Demo.md:Overview-and-Streaming-Demo.md"
  "02-Domain-and-Units.md:Domain-and-Units.md"
  "03-Architecture-and-Contracts.md:Architecture-and-Contracts.md"
  "04-Architecture-Decisions.md:Architecture-Decisions.md"
  "05-Analyst-and-AI-Extensions.md:Analyst-and-AI-Extensions.md"
  "06-SRE-and-Failure-Drills.md:SRE-and-Failure-Drills.md"
  "07-Deployment-and-Releases.md:Deployment-and-Releases.md"
)

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

CREDENTIAL_HELPER='!f() { echo username=x-access-token; echo "password=$(cat '"${TOKEN_FILE}"')"; }; f'

git -c credential.helper="${CREDENTIAL_HELPER}" \
  clone --quiet "https://github.com/SergeyGer/Resilient-Core-Trading.wiki.git" "${WORK}/wiki"

for mapping in "${SOURCES[@]}"; do
  source_name="${mapping%%:*}"
  target_name="${mapping##*:}"
  cp "${ROOT}/docs/wiki/${source_name}" "${WORK}/wiki/${target_name}"
done

cat > "${WORK}/wiki/_Sidebar.md" <<'SIDEBAR'
**Resilient Core Trading**

- [Home](Home)
- [Market Context and Relevance](Market-Context)
- [Overview and Streaming Demo](Overview-and-Streaming-Demo)
- [Domain and Units](Domain-and-Units)
- [Architecture and Contracts](Architecture-and-Contracts)
- [Architecture Decisions](Architecture-Decisions)
- [Analyst and AI Extensions](Analyst-and-AI-Extensions)
- [SRE and Failure Drills](SRE-and-Failure-Drills)
- [Deployment and Releases](Deployment-and-Releases)
SIDEBAR

cat > "${WORK}/wiki/Home.md" <<'HOME'
# Resilient Core Trading

A synthetic EUR/USD execution venue that lets an operator trace a retried client order to its
original fills, recover the book after a process failure and reconcile the buyer's session
turnover. The reference incident is a buyer whose trade commits while its reply is lost; the
system must distinguish two genuine partial fills from a repeated delivery and show exactly
what counts against the post-trade limit.

## Guided tour

| Guide | What it covers |
| --- | --- |
| [Market Context and Relevance](Market-Context) | The spot FX domain, trading life cycle, terminology and why the project matters |
| [Overview and Streaming Demo](Overview-and-Streaming-Demo) | The acceptance trade, what the demo proves and how to reproduce it |
| [Domain and Units](Domain-and-Units) | Integer ticks, lots, cents, matching rules and the canonical book hash |
| [Architecture and Contracts](Architecture-and-Contracts) | Writer model, journal, snapshots, events and the API surface |
| [Architecture Decisions](Architecture-Decisions) | The ADRs that constrain future changes |
| [Analyst and AI Extensions](Analyst-and-AI-Extensions) | ML Sentinel and the local incident assistant |
| [SRE and Failure Drills](SRE-and-Failure-Drills) | Failure matrix, readiness, evidence and verdict semantics |
| [Deployment and Releases](Deployment-and-Releases) | Compose profiles, Make commands and the release process |

## Repository

Source, contracts, fixtures, failure tests and release evidence live in
[SergeyGer/Resilient-Core-Trading](https://github.com/SergeyGer/Resilient-Core-Trading).
The binding development and acceptance specification is versioned under
[docs/specification](https://github.com/SergeyGer/Resilient-Core-Trading/tree/main/docs/specification).
Work is tracked as [issues](https://github.com/SergeyGer/Resilient-Core-Trading/issues) and
shipped as tagged releases with attached evidence.

The repository files are the editable source of these pages. Publish updates with
`scripts/sync_wiki.sh`; do not edit the Wiki in the browser.
HOME

git -C "${WORK}/wiki" add -A
if git -C "${WORK}/wiki" diff --cached --quiet; then
  echo "wiki already up to date"
  exit 0
fi
git -C "${WORK}/wiki" -c user.name="SergeyGer" -c user.email="SergeyGer@users.noreply.github.com" \
  commit --quiet -m "docs: sync wiki pages from docs/wiki"
git -C "${WORK}/wiki" -c credential.helper="${CREDENTIAL_HELPER}" push --quiet origin master
echo "wiki published: https://github.com/SergeyGer/Resilient-Core-Trading/wiki"
