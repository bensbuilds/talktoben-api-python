# TalkToBen API (Python / FastAPI)

FastAPI implementation of the TalkToBen HTTP API. Same contract and content layout as the Go reference — do not fork the knowledge store.

**Contract:** [`talktoben-openapi`](https://github.com/bensbuilds/talktoben-openapi) (vendored [`openapi.yaml`](openapi.yaml); CI checks drift). The process does not serve FastAPI's `/docs`, `/redoc`, or `/openapi.json`. Those defaults describe the Python models, not this file. The Go API does not serve them either.  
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
$env:CORS_ALLOWED_ORIGIN = "http://localhost:3000,http://127.0.0.1:4200"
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
uv run interrogate -v --fail-under 100 app
uv run pytest   # pytest-cov: 100% of app/ (line + branch)
```

CI runs Ruff, interrogate, pytest with coverage, a contract job that checks responses against `openapi.yaml`, and an image smoke test. Unit tests use synthetic fixtures (no real knowledge in git).

Quality bar: 100% `app/` coverage, 100% docstring coverage, Ruff clean. See `.cursor/skills/talktoben-api-python/`.

## Deploy

Amazon ECS Express Mode. Public API: `https://api.python.talktoben.ai`. `https://talktoben.ai/?backend=python` and `https://angular.talktoben.ai/?backend=python` call this API. `https://python.talktoben.ai` redirects to the Next.js page with that query. `https://talktoben.ai` without the query stays on the Go API at `https://api.talktoben.ai`.

See [`docs/deploy.md`](docs/deploy.md). The Express hostname in that doc is a rollback fallback. A push that only changes Markdown or `.cursor/` skips the rollout. `RATE_LIMIT_TABLE` names the DynamoDB counter shared with the Go API. Empty uses the same limits in memory (10 chats/minute, 30 chats/5 minutes, 3 Ask Ben/hour, 5 role overlays/hour).
