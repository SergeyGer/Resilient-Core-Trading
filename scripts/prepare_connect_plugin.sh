#!/usr/bin/env bash
# Downloads the pinned official ClickHouse Kafka Connect Sink and unpacks its jars into the
# Docker build context. The archive and the unpacked plugin are build inputs, not source files.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="1.7.0"
SHA256="__PLACEHOLDER__"
TARGET_DIR="${ROOT}/deploy/connect/plugin"
ARCHIVE="${ROOT}/deploy/connect/clickhouse-kafka-connect-v${VERSION}.zip"

mkdir -p "${TARGET_DIR}"
if [[ ! -f "${ARCHIVE}" ]]; then
  URL="https://github.com/ClickHouse/clickhouse-kafka-connect/releases/download/v${VERSION}/clickhouse-kafka-connect-v${VERSION}.zip"
  echo "downloading ${URL}"
  curl -fsSL -o "${ARCHIVE}" "${URL}"
fi

if [[ "${SHA256}" != "__PLACEHOLDER__" ]]; then
  echo "${SHA256}  ${ARCHIVE}" | sha256sum -c -
fi

rm -rf "${TARGET_DIR:?}"/*
python3 - "${ARCHIVE}" "${TARGET_DIR}" <<'PY'
import sys
import zipfile
from pathlib import Path

archive, target = Path(sys.argv[1]), Path(sys.argv[2])
with zipfile.ZipFile(archive) as bundle:
    for entry in bundle.namelist():
        if entry.endswith("/"):
            continue
        if "/lib/" not in entry and not entry.endswith((".jar", "manifest.json")):
            continue
        destination = target / Path(entry).name
        destination.write_bytes(bundle.read(entry))
        print(f"unpacked {destination.name}")
PY
echo "connector plugin ready in ${TARGET_DIR}"
