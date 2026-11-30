# Deploy TalkToBen API (Python)

Optional second language backend. Same OpenAPI + S3 content as [`talktoben-api-go`](https://github.com/bensbuilds/talktoben-api-go).

| Piece | Host | Notes |
| --- | --- | --- |
| This repo | Amazon ECS Express Mode | ECR `talktoben-api-python` |
| Live URL | `https://ta-27d1d9538e1945a2a79a4d5de9c1286b.ecs.us-east-2.on.aws` | Showcase; UI still defaults to Go |
| UI | [`talktoben.ai`](https://github.com/bensbuilds/talktoben.ai) | Point `NEXT_PUBLIC_API_BASE_URL` / CORS if you switch backends |

## Build

```powershell
docker build -t talktoben-api-python .
```

## Runtime env / secrets

| Env / secret | Value |
| --- | --- |
| `PORT` | `8080` |
| `CORS_ALLOWED_ORIGIN` | Exact UI origin (`https://talktoben.ai` after cutover, or the Express web URL until then) |
| `CHAT_PROVIDER` | `openai` |
| `LOG_FORMAT` | `json` |
| `OPENAI_API_KEY` | Secrets Manager `talktoben/openai` → JSON key `OPENAI_API_KEY` |
| `CONTENT_S3_BUCKET` | `talktoben-knowledge-513594860898-us-east-2` |
| `AWS_REGION` | `us-east-2` |

Task role `talktoben-api-task-role` needs `s3:GetObject` / `s3:ListBucket` on that bucket.

Health check: `GET /health`.

GitHub Actions OIDC role: `arn:aws:iam::513594860898:role/talktoben-github-actions-ecr`. Deploy workflow builds, pushes ECR, and rolls out the Express service.
