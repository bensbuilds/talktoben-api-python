---
name: talktoben-api-python
description: Standards and workflows for the TalkToBen FastAPI twin. Use when changing Python API routes, content loading, OpenAPI parity with Go, Ruff, or CI for talktoben-api-python.
---

# TalkToBen Python API skill

## Hard rules

1. **Follow Go + `talktoben-openapi`** — vendor matching `openapi.yaml` (CI drift-check), same S3 layout, SSE events, and CORS rules.
2. **No content in git** — load via `CONTENT_S3_BUCKET` or `CONTENT_DIR`.
3. **Tooling** — `uv sync --extra dev`; Ruff; Python 3.12+; Pydantic v2.

## Quality bar

1. **100% test coverage** of `app/` — pytest + pytest-cov; `fail_under = 100`. Use tmp `CONTENT_DIR` fixtures; mock OpenAI/S3. Exclude only `__repr__`-style noise if listed in `.coveragerc` / `omit` with justification.
2. **100% docstring coverage** — `interrogate -v --fail-under 100 app` (modules, classes, functions). Keep docstrings one sentence unless behavior is non-obvious.
3. **No smells** — `uv run ruff check .` and `uv run ruff format --check .` clean. Prefer parity with Go over Python-only shortcuts.

## Local checks

```powershell
uv run ruff check .
uv run ruff format --check .
uv run interrogate -v --fail-under 100 app
$env:CONTENT_DIR = "C:\Repos\talktoben-knowledge"
$env:CHAT_PROVIDER = "stub"
uv run pytest --cov=app --cov-report=term-missing --cov-fail-under=100
```

## Parity checklist (when changing behavior)

- [ ] Update `talktoben-openapi`, then copy `openapi.yaml` into both API repos
- [ ] Mirror Go validation messages where clients depend on them
- [ ] Keep Allow-Headers `Content-Type, Accept`
- [ ] Size limits on chat
- [ ] Tests + docstrings still at 100%

## Image smoke

`scripts/smoke-image.sh` runs the built image as its default user with `CHAT_PROVIDER=stub`. `POST /api/chat` must return 200, end in `event: done`, and append the question to `/app/data/chat-questions.jsonl`. CI does this on every pull request. Deploy does it after `docker build` and before push or rollout.

## Docs

Update `README.md` in the same change when hosts, CI, or deploy facts change. The public URL is `https://api.python.talktoben.ai`. Pages call it with `?backend=python` on `https://talktoben.ai` and `https://angular.talktoben.ai`. The Express hostname is a rollback fallback in `docs/deploy.md`. The CI blurb includes the contract job that checks responses against `openapi.yaml`. A job with `continue-on-error` is report-only. If visitor-facing storage or routes change, also update `talktoben.ai` `components/under-the-hood.tsx` and `talktoben-knowledge` `knowledge/site.md`. Follow `portfolio-docs` for the full map.

## Related

- Reference: `talktoben-api-go`
- UI: `talktoben.ai`
- Content: `talktoben-knowledge`
