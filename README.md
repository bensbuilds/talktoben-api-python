# TalkToBen API (Python / FastAPI)

FastAPI implementation of the TalkToBen HTTP API. Same contract and content layout as the Go reference — do not fork the knowledge store.

**Contract:** [`talktoben-openapi`](https://github.com/bensbuilds/talktoben-openapi) (vendored [`openapi.yaml`](openapi.yaml); CI checks drift)  
**UI:** [`talktoben.ai`](https://github.com/bensbuilds/talktoben.ai)  
**Go reference:** [`talktoben-api-go`](https://github.com/bensbuilds/talktoben-api-go)  
**Content:** private `talktoben-knowledge` → S3 / `CONTENT_DIR`

## Prerequisites

- Python 3.12+
- OpenAI API key for real replies (optional; stub provider without it)
- Local `talktoben-knowledge` checkout **or** AWS credentials for the private bucket

## Run locally

Full stack steps: [`talktoben-openapi` local-dev](https://github.com/bensbuilds/talktoben-openapi/blob/main/docs/local-dev.md).

```powershell
# Requires uv (https://docs.astral.sh/uv/)
uv sync --extra dev
$env:CONTENT_DIR = "C:\Repos\talktoben-knowledge"
$env:CORS_ALLOWED_ORIGIN = "http://localhost:3000"
$env:CHAT_PROVIDER = "stub"   # or set OPENAI_API_KEY
uv run uvicorn app.main:app --reload --port 8080
```

```powershell
curl.exe http://localhost:8080/health
curl.exe http://localhost:8080/api/profile
curl.exe "http://localhost:8080/api/profile?for=example"
```

## Tests / lint

```powershell
uv run ruff check .
uv run ruff format --check .
$env:CONTENT_DIR = "C:\Repos\talktoben-knowledge"   # optional; unit tests use fixtures
uv run pytest
```

CI runs Ruff then pytest (S3 fixtures available like the Go API).

Agent standards: `.cursor/rules/` and `.cursor/skills/talktoben-api-python/`.

## Deploy

Amazon ECS Express Mode (live showcase):  
`https://ta-27d1d9538e1945a2a79a4d5de9c1286b.ecs.us-east-2.on.aws`

See [`docs/deploy.md`](docs/deploy.md). The UI still defaults to the Go API; swap `NEXT_PUBLIC_API_BASE_URL` to try this backend.
