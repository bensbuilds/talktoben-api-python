# TalkToBen API (Python / FastAPI)

FastAPI implementation of the TalkToBen HTTP API. Same contract and content layout as the Go reference — do not fork the knowledge store.

**Contract:** [`openapi.yaml`](openapi.yaml) (shared with [`talktoben-api-go`](https://github.com/bensbuilds/talktoben-api-go))  
**UI:** [`talktoben.ai`](https://github.com/bensbuilds/talktoben.ai)  
**Content:** private `talktoben-knowledge` → S3 / `CONTENT_DIR`

## Prerequisites

- Python 3.12+
- OpenAI API key for real replies (optional; stub provider without it)
- Local `talktoben-knowledge` checkout **or** AWS credentials for the private bucket

## Run locally

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

$env:CONTENT_DIR = "C:\Repos\talktoben-knowledge"
# $env:OPENAI_API_KEY = "sk-..."
python -m uvicorn app.main:app --reload --port 8080
```

```powershell
curl.exe http://localhost:8080/health
curl.exe http://localhost:8080/api/profile
```

## Tests

```powershell
$env:CONTENT_DIR = "C:\Repos\talktoben-knowledge"   # optional; unit tests use fixtures
pytest
```

CI syncs fixtures from S3, same pattern as the Go API.

## Deploy

Amazon ECS Express Mode (optional second backend). See [`docs/deploy.md`](docs/deploy.md). ECR repository: `talktoben-api-python`.
