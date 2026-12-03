#!/usr/bin/env bash
# Runs one heavy-certification step inside MSYS2 UCRT64 on the Windows laptop.
# Invoked by .github/workflows/heavy-certification-windows.yml as:
#   <msys>\usr\bin\bash.exe deploy/laptop/msys-run.sh <step> [profile]
# The workflow provides INPUT_MAVEN_BIN / INPUT_JAVA_HOME / GITHUB_WORKSPACE in the environment,
# so the runner service PATH does not need to be configured for Java/Maven.
set -euo pipefail

MAVEN_BIN="${INPUT_MAVEN_BIN:-/c/tools/apache-maven-3.9.9/bin}"
WORKSPACE="${GITHUB_WORKSPACE:-$(pwd)}"

export PATH="$(cygpath -u "${MAVEN_BIN}" 2>/dev/null || echo "${MAVEN_BIN}"):${PATH}"
if [ -n "${INPUT_JAVA_HOME:-}" ]; then
  export JAVA_HOME="$(cygpath -u "${INPUT_JAVA_HOME}" 2>/dev/null || echo "${INPUT_JAVA_HOME}")"
fi
export MSYSTEM="${MSYSTEM:-UCRT64}"
export PYTHONUTF8=1

ws="$(cygpath -u "${WORKSPACE}" 2>/dev/null || echo "${WORKSPACE}")"
cd "${ws}"

step="${1:-help}"
profile="${2:-performance}"
echo "== msys-run step=${step} profile=${profile}"
echo "   workspace=${ws}"
echo "   maven_bin=${MAVEN_BIN}"

case "${step}" in
  check)
    git --version
    java -version 2>&1 | head -1
    (command -v mvn >/dev/null && mvn -version | head -2) || {
      echo "ERROR: mvn not found on PATH (expected in ${MAVEN_BIN})" >&2; exit 2; }
    python3 --version
    docker version --format 'docker client {{.Client.Version}} server {{.Server.Version}}'
    docker compose version
    ;;
  host)
    python3 scripts/host_budget.py --json --out host-report.json
    ;;
  build)
    mvn -B -q -DskipTests package
    ;;
  infra)
    docker compose -f deploy/compose/docker-compose.core.yml up -d --wait
    ;;
  certify)
    python3 scripts/certify.py --profile "${profile}"
    ;;
  quick)
    python3 scripts/host_budget.py --json --out host-report.json
    python3 -m unittest discover -s tests/certification -p 'test_*.py' -v
    ;;
  *)
    echo "usage: $0 {check|host|build|infra|certify|quick} [profile]" >&2
    exit 2
    ;;
esac
