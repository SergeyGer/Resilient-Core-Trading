#!/usr/bin/env bash
# Registers the 64 GiB laptop as a self-hosted GitHub Actions runner for the heavy campaigns.
# Usage: ./deploy/laptop/runner-bootstrap.sh <owner/repo> <registration-token>
# The token is created in Settings -> Actions -> Runners -> New self-hosted runner (valid for 1 hour).
set -euo pipefail
if [ "$#" -ne 2 ]; then
  echo "usage: $0 <owner/repo> <registration-token>" >&2
  exit 2
fi
REPO="$1"
TOKEN="$2"
RUNNER_VERSION="${RUNNER_VERSION:-2.331.0}"
RUNNER_DIR="${RUNNER_DIR:-$HOME/actions-runner}"
LABELS="${RUNNER_LABELS:-rct-perf}"
RUNNER_NAME="${RUNNER_NAME:-$(hostname)-rct-perf}"

sudo apt-get update -qq
sudo apt-get install -y -qq curl tar libicu-dev >/dev/null
mkdir -p "$RUNNER_DIR" && cd "$RUNNER_DIR"
if [ ! -f ./config.sh ]; then
  curl -fsSL -o runner.tar.gz \
    "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
  tar xzf runner.tar.gz && rm runner.tar.gz
fi
if [ ! -f .runner ]; then
  ./config.sh --url "https://github.com/${REPO}" --token "${TOKEN}" \
    --name "${RUNNER_NAME}" --labels "${LABELS}" --unattended --replace
fi
sudo ./svc.sh install "${USER}"
sudo ./svc.sh start
echo "runner registered for ${REPO}: ${RUNNER_NAME} (labels: ${LABELS})"
echo "dispatch a campaign with: gh workflow run heavy-certification.yml -f profile=performance"
