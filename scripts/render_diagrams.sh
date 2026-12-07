#!/usr/bin/env bash
# Render the editable Mermaid sources to Wiki SVG + PNG assets.
#
# Requires Node with @mermaid-js/mermaid-cli and a Chromium executable (set
# PUPPETEER_EXECUTABLE_PATH when the bundled browser is unavailable).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="${ROOT}/deploy/diagrams"
TARGET="${ROOT}/docs/wiki/images"
mkdir -p "${TARGET}" /tmp/rct-diagram-render
cat > /tmp/rct-diagram-render/puppeteer-config.json <<'JSON'
{"args":["--no-sandbox","--disable-setuid-sandbox","--disable-dev-shm-usage"]}
JSON
for file in "${SOURCE}"/*.mmd; do
  name="$(basename "${file}" .mmd)"
  echo "rendering ${name}"
  npx --yes @mermaid-js/mermaid-cli -i "${file}" -o "${TARGET}/${name}.svg" \
    -b transparent -p /tmp/rct-diagram-render/puppeteer-config.json
  npx --yes @mermaid-js/mermaid-cli -i "${file}" -o "${TARGET}/${name}.png" \
    -b white --size 2400 -p /tmp/rct-diagram-render/puppeteer-config.json
done
echo "rendered diagrams into ${TARGET}"
