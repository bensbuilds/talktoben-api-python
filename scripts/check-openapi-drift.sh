#!/usr/bin/env bash
# Fail if vendored openapi.yaml differs from talktoben-openapi@main.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONTRACT_URL="${OPENAPI_CONTRACT_URL:-https://raw.githubusercontent.com/bensbuilds/talktoben-openapi/main/openapi.yaml}"
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
curl -fsSL "$CONTRACT_URL" -o "$tmp"
if ! cmp -s "$ROOT/openapi.yaml" "$tmp"; then
  echo "openapi.yaml drifted from talktoben-openapi (main)."
  echo "Update the contract repo first, then copy openapi.yaml into this repo."
  diff -u "$tmp" "$ROOT/openapi.yaml" || true
  exit 1
fi
echo "openapi.yaml matches talktoben-openapi"
