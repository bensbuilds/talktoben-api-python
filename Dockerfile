# TalkToBen FastAPI — same OpenAPI contract as talktoben-api-go.
# Content loads at runtime from S3 or CONTENT_DIR (private talktoben-knowledge).
FROM python:3.12-slim-bookworm AS build
WORKDIR /src
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir .

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PORT=8080
ENV LOG_FORMAT=json
ENV PYTHONUNBUFFERED=1
COPY --from=build /usr/local /usr/local
COPY app ./app
COPY openapi.yaml ./openapi.yaml
EXPOSE 8080
USER nobody
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
