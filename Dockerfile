# TalkToBen FastAPI — same OpenAPI contract as talktoben-api-go.
# Content loads at runtime from S3 or CONTENT_DIR (private talktoben-knowledge).
# ECR Public mirrors the official image. Anonymous Docker Hub pulls return 401
# on GitHub-hosted runners.
FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm AS build
WORKDIR /src
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir .

FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm
WORKDIR /app
ENV PORT=8080
ENV LOG_FORMAT=json
ENV PYTHONUNBUFFERED=1
COPY --from=build /usr/local /usr/local
COPY app ./app
COPY openapi.yaml ./openapi.yaml
# nobody cannot create directories under root-owned /app. Chat and ask-ben
# append JSONL here; create the directory before dropping privileges.
RUN mkdir -p /app/data && chown nobody:nogroup /app/data
EXPOSE 8080
USER nobody
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
