#!/usr/bin/env bash
# Registers the 64 GiB laptop as a self-hosted GitHub Actions runner for the heavy campaigns.
#
# Run this INSIDE WSL2 Ubuntu (or native Ubuntu), from any directory:
#   ./deploy/laptop/runner-bootstrap.sh <owner/repo> <registration-token>
#
# The token is NOT a personal access token: open
# Settings -> Actions -> Runners -> New self-hosted runner and copy the short-lived token from the
# "Configure" section (it expires after about one hour). A native Windows shell (UCRT64/MSYS2/
# Git Bash) cannot run this script because it needs apt and systemd; use WSL2 or native Ubuntu.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 <owner/repo> <registration-token>" >&2
  echo "example: $0 SergeyGer/Resilient-Core-Trading ABCDEFGHIJKLMNOPQRSTUVWXYZ" >&2
  exit 2
fi
REPO="$1"
TOKEN="$2"
RUNNER_VERSION="${RUNNER_VERSION:-2.331.0}"
RUNNER_DIR="${RUNNER_DIR:-$HOME/actions-runner}"
LABELS="${RUNNER_LABELS:-rct-perf}"
RUNNER_NAME="${RUNNER_NAME:-$(hostname)-rct-perf}"

if [ "$(id -u)" = "0" ]; then
  echo "error: run this script as your normal Linux user, not as root/sudo." >&2
  echo "       the GitHub Actions runner refuses to configure itself as root;" >&2
  echo "       this script already calls sudo internally where needed." >&2
  exit 2
fi
case "$(uname -s)" in
  Linux) ;;
  *)
    echo "error: this script must run inside WSL2 Ubuntu or native Ubuntu, not a Windows shell." >&2
    echo "       PowerShell (admin): wsl --install -d Ubuntu-24.04" >&2
    echo "       Then open Ubuntu, clone the repository and rerun the script there." >&2
    echo "       See deploy/laptop/WINDOWS-QUICKSTART.md" >&2
    exit 2
    ;;
esac
if [ ! -f /etc/os-release ] || ! grep -qiE '^(ID|ID_LIKE)=.*(ubuntu|debian)' /etc/os-release; then
  echo "warning: this script is tested on Ubuntu/Debian; continuing on $(uname -s)" >&2
fi
if ! command -v sudo >/dev/null 2>&1; then
  echo "error: sudo is required to install the runner service" >&2
  exit 2
fi

echo "== installing runner prerequisites (apt)"
sudo apt-get update -qq
sudo apt-get install -y -qq curl tar libicu-dev >/dev/null
if ! command -v java >/dev/null 2>&1; then
  echo "== installing JDK 21, Maven, Python (needed by the certification jobs)"
  sudo apt-get install -y -qq openjdk-21-jdk maven python3 python3-pip git >/dev/null
fi

mkdir -p "$RUNNER_DIR"
cd "$RUNNER_DIR"
if [ ! -f ./config.sh ]; then
  echo "== downloading actions runner ${RUNNER_VERSION}"
  curl -fsSL -o runner.tar.gz \
    "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
  tar xzf runner.tar.gz && rm runner.tar.gz
fi
if [ ! -f .runner ]; then
  # The registration token is short-lived and single use; generate a fresh one if this fails.
  ./config.sh --url "https://github.com/${REPO}" --token "${TOKEN}" \
    --name "${RUNNER_NAME}" --labels "${LABELS}" --unattended --replace
fi

if command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1; then
  sudo ./svc.sh install "${USER}"
  sudo ./svc.sh start
  echo "== runner service started"
else
  echo "== systemd is not running (WSL2 without systemd). Starting the runner in the background."
  echo "   For a persistent service, add '[boot]\\nsystemd=true' to /etc/wsl.conf, run 'wsl --shutdown',"
  echo "   reopen Ubuntu and rerun this script."
  nohup ./run.sh > "$RUNNER_DIR/runner.log" 2>&1 &
  echo "== runner started in background; log: $RUNNER_DIR/runner.log"
fi

echo "runner registered for ${REPO}: ${RUNNER_NAME} (labels: ${LABELS})"
echo "verify from Windows: gh workflow run heavy-certification.yml -f profile=performance"
