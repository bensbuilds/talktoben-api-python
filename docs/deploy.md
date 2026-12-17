# Deploy TalkToBen API (Python)

Optional second language backend. Same OpenAPI + S3 content as [`talktoben-api-go`](https://github.com/bensbuilds/talktoben-api-go).

| Piece | Host | Notes |
| --- | --- | --- |
| This repo | Amazon ECS Express Mode | ECR `talktoben-api-python` |
| Public API | `https://api.python.talktoben.ai` | Custom host on the Express ALB |
| Chat UI | `https://talktoben.ai/?backend=python` | Same Next.js image; the query selects this API |
| Express fallback | `https://ta-27d1d9538e1945a2a79a4d5de9c1286b.ecs.us-east-2.on.aws` | Keep for rollback |

## Build

```powershell
docker build -t talktoben-api-python .
```

The image uses `public.ecr.aws/docker/library/python:3.12-slim-bookworm`, the ECR Public copy of the official Python image. GitHub-hosted runners get `401 Unauthorized` when they pull that tag anonymously from Docker Hub.

## Runtime env / secrets

| Env / secret | Value |
| --- | --- |
| `PORT` | `8080` |
| `CORS_ALLOWED_ORIGIN` | Comma-separated exact origins. Production allows `https://talktoben.ai`, `https://angular.talktoben.ai`, and `https://docs.talktoben.ai`. The pages call this API with `?backend=python`. The API reference sends Test Request from `https://docs.talktoben.ai`. |
| `CHAT_PROVIDER` | `openai` |
| `LOG_FORMAT` | `json` |
| `OPENAI_API_KEY` | Secrets Manager `talktoben/openai` → JSON key `OPENAI_API_KEY` |
| `CONTENT_S3_BUCKET` | `talktoben-knowledge-513594860898-us-east-2` |
| `AWS_REGION` | `us-east-2` |
| `RATE_LIMIT_TABLE` | `talktoben-rate-limit` |

Task role `talktoben-api-task-role` needs `s3:GetObject` / `s3:ListBucket` on that bucket and `dynamodb:UpdateItem` on `talktoben-rate-limit`. Apply the infra change that creates the table before this env var is set. A missing table lets chat continue and refuses Ask Ben.

Health check: `GET /health`.

GitHub Actions OIDC role: `arn:aws:iam::513594860898:role/talktoben-github-actions-ecr`. The deploy workflow builds the image, smoke-tests it, pushes ECR, and then rolls out the Express service.

## Smoke

`scripts/smoke-image.sh` starts that image as its default user (`nobody`) with `CHAT_PROVIDER=stub` and a synthetic content directory. It requires `POST /api/chat` to return 200, finish with `event: done`, and append the question to `/app/data/chat-questions.jsonl`. CI runs the same script on every pull request. Deploy runs it after `docker build` and before the image is pushed or rolled out.
