#!/usr/bin/env bash
# Start IMAGE as its default user and require a finished stub chat.
# The question must also land in /app/data. A 200 alone stays green when that
# write is swallowed, which is how a missing log directory shipped last time.
set -euo pipefail

if [[ $# -ne 1 || -z "${1}" ]]; then
  echo "usage: scripts/smoke-image.sh IMAGE" >&2
  exit 2
fi

image="$1"
root="$(cd "$(dirname "$0")/.." && pwd)"
port="${SMOKE_PORT:-18080}"
name="talktoben-smoke-$$"
content="$(mktemp -d)"
body="$(mktemp)"
payload="$(mktemp)"
question="Is this working?"

cleanup() {
  # Fixture files are created by root in the container. The runner cannot
  # delete them, and a failing rm must not fail the job after a passing smoke.
  local status=$?
  docker rm -f "$name" >/dev/null 2>&1 || true
  if [[ -n "${content:-}" && -d "${content}" ]]; then
    docker run --rm --user root --entrypoint chmod \
      -v "${content}:/out" "$image" -R a+rwX /out >/dev/null 2>&1 || true
  fi
  rm -rf "${content:-}" "${body:-}" "${payload:-}" || true
  exit "$status"
}
trap cleanup EXIT

show_failure() {
  echo "$1" >&2
  if [[ -s "$body" ]]; then
    echo "----- chat body -----" >&2
    cat "$body" >&2
  fi
  echo "----- container logs -----" >&2
  docker logs "$name" >&2 || true
}

docker run --rm --user root --entrypoint python \
  -v "${content}:/out" \
  -v "${root}/scripts/write_smoke_content.py:/write_smoke_content.py:ro" \
  "$image" /write_smoke_content.py /out

docker run -d --name "$name" \
  -e CHAT_PROVIDER=stub \
  -e CONTENT_S3_BUCKET= \
  -e CONTENT_DIR=/content \
  -p "127.0.0.1:${port}:8080" \
  -v "${content}:/content:ro" \
  "$image" >/dev/null

ready=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${port}/health" >/dev/null; then
    ready=1
    break
  fi
  sleep 1
done
if [[ "$ready" -ne 1 ]]; then
  show_failure "image did not become healthy"
  exit 1
fi

printf '{"messages":[{"role":"user","content":"%s"}]}' "$question" >"$payload"

set +e
code="$(
  curl -sS --max-time 30 -o "$body" -w "%{http_code}" \
    -X POST "http://127.0.0.1:${port}/api/chat" \
    -H "Accept: text/event-stream" \
    -H "Content-Type: application/json" \
    --data-binary @"$payload"
)"
curl_status=$?
set -e
if [[ "$curl_status" -ne 0 ]]; then
  show_failure "chat request failed (curl ${curl_status})"
  exit 1
fi
if [[ "$code" != "200" ]] || ! grep -q "event: done" "$body"; then
  show_failure "chat failed: HTTP ${code}"
  exit 1
fi

if ! docker exec -e SMOKE_QUESTION="$question" "$name" /usr/local/bin/python -c 'import os; from pathlib import Path; text = Path("/app/data/chat-questions.jsonl").read_text(encoding="utf-8"); raise SystemExit(0 if os.environ["SMOKE_QUESTION"] in text else 1)'; then
  show_failure "question log was not written at /app/data/chat-questions.jsonl"
  exit 1
fi

echo "smoke ok: ${image}"
