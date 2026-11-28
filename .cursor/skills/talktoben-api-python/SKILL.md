---
name: talktoben-api-python
description: Standards and workflows for the TalkToBen FastAPI twin. Use when changing Python API routes, content loading, OpenAPI parity with Go, Ruff, or CI for talktoben-api-python.
---

# TalkToBen Python API skill

## Hard rules

1. **Follow Go + `talktoben-openapi`** — vendor matching `openapi.yaml` (CI drift-check), same S3 layout, SSE events, and CORS rules.
2. **No content in git** — load via `CONTENT_S3_BUCKET` or `CONTENT_DIR`.
3. **Tooling** — `uv sync --extra dev`; Ruff; Python 3.12+; Pydantic v2.

## Local checks

```powershell
uv run ruff check .
uv run ruff format --check .
$env:CONTENT_DIR = "C:\Repos\talktoben-knowledge"
$env:CHAT_PROVIDER = "stub"
uv run pytest
```

## Parity checklist (when changing behavior)

- [ ] Update `talktoben-openapi`, then copy `openapi.yaml` into both API repos
- [ ] Mirror Go validation messages where clients depend on them
- [ ] Keep Allow-Headers `Content-Type, Accept`
- [ ] Size limits on chat / transcribe

## Related

- Reference: `talktoben-api-go`
- UI: `talktoben.ai`
- Content: `talktoben-knowledge`
