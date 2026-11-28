# Deploy TalkToBen API (Python)

Optional second language backend. Same OpenAPI + S3 content as [`talktoben-api-go`](https://github.com/bensbuilds/talktoben-api-go).

| Piece | Host | Notes |
| --- | --- | --- |
| This repo | Amazon ECS Express Mode | ECR `talktoben-api-python` |
| UI | [`talktoben.ai`](https://github.com/bensbuilds/talktoben.ai) | Point `NEXT_PUBLIC_API_BASE_URL` / CORS at whichever API you run |

## Build

```powershell
docker build -t talktoben-api-python .
```

## Runtime env / secrets

Same variables as the Go API:

| Env / secret | Value |
| --- | --- |
| `PORT` | `8080` |
| `CORS_ALLOWED_ORIGIN` | Exact site origin |
| `CHAT_PROVIDER` | `openai` |
| `LOG_FORMAT` | `json` |
| `OPENAI_API_KEY` | Secrets Manager `talktoben/openai` |
| `CONTENT_S3_BUCKET` | `talktoben-knowledge-513594860898-us-east-2` |
| `AWS_REGION` | `us-east-2` |

Task role needs `s3:GetObject` / `s3:ListBucket` on the knowledge bucket.
