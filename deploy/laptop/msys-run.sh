#!/usr/bin/env bash
# Runs one heavy-certification step inside MSYS2 UCRT64 on the Windows laptop.
# Invoked by .github/workflows/heavy-certification-windows.yml as:
#   <msys>\usr\bin\bash.exe deploy/laptop/msys-run.sh <step> [profile]
# The workflow provides INPUT_MAVEN_BIN / INPUT_JAVA_HOME / GITHUB_WORKSPACE in the environment,
# so the runner service PATH does not need to be configured for Java/Maven.
set -euo pipefail

MAVEN_BIN="${INPUT_MAVEN_BIN:-/c/tools/apache-maven-3.9.9/bin}"
WORKSPACE="${GITHUB_WORKSPACE:-$(pwd)}"

# Java: the runner service often does not inherit the interactive user PATH. Prefer an explicit
# INPUT_JAVA_HOME, otherwise auto-detect the newest Temurin/Java installation under Program Files.
if [ -n "${INPUT_JAVA_HOME:-}" ]; then
  export JAVA_HOME="$(cygpath -u "${INPUT_JAVA_HOME}" 2>/dev/null || echo "${INPUT_JAVA_HOME}")"
fi
if [ -z "${JAVA_HOME:-}" ] || [ ! -x "${JAVA_HOME}/bin/java.exe" ]; then
  for candidate in "/c/Program Files/Eclipse Adoptium"/* "/c/Program Files/Java"/*                    "/c/Program Files/Microsoft"/jdk-* ; do
    if [ -x "${candidate}/bin/java.exe" ]; then
      export JAVA_HOME="${candidate}"
      break
    fi
  done
fi
if [ -n "${JAVA_HOME:-}" ]; then
  export PATH="${JAVA_HOME}/bin:${PATH}"
fi

# Maven: explicit input, then the documented C:\tools location, then any apache-maven-* under C:\tools.
if [ ! -d "$(cygpath -u "${MAVEN_BIN}" 2>/dev/null || echo "${MAVEN_BIN}")" ]; then
  for candidate in /c/tools/apache-maven-*/bin /c/apache-maven-*/bin /c/Program\ Files/apache-maven-*/bin; do
    if [ -d "${candidate}" ]; then MAVEN_BIN="${candidate}"; break; fi
  done
fi
export PATH="$(cygpath -u "${MAVEN_BIN}" 2>/dev/null || echo "${MAVEN_BIN}"):${PATH}"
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
    # The performance profile needs the analytical pipeline for freshness and gateway-to-Kafka
    # evidence; the v1 profile includes the journal and all analytical services.
    docker compose -f deploy/compose/docker-compose.v1.yml up -d --wait
    ;;
  certify)
    python3 scripts/certify.py --profile "${profile}"
    ;;
  diag)
    echo "== host =="
    uname -a
    echo "== wsl =="
    /c/Windows/System32/wsl.exe --version 2>&1 | tr -d '\r' | head -6 || true
    /c/Windows/System32/wsl.exe -l -v 2>&1 | tr -d '\r' || true
    echo "== network from MSYS/Windows =="
    curl -sS -I --connect-timeout 8 https://github.com | head -1 || echo "github unreachable"
    echo "== toolchain =="
    git --version
    java -version 2>&1 | head -1 || true
    (mvn -version 2>&1 | head -2) || echo "mvn: NOT FOUND"
    python3 --version
    docker version --format 'docker client {{.Client.Version}} server {{.Server.Version}}' 2>&1 || true
    docker compose version 2>&1 || true
    echo "== environment =="
    echo "JAVA_HOME=${JAVA_HOME:-unset}"
    echo "M2_HOME=${M2_HOME:-unset}"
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
