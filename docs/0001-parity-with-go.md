# ADR 0001: Parity with the Go reference API

## Status

Accepted

## Context

This FastAPI service is a language showcase twin of `talktoben-api-go`, not a fork of product behavior.

## Decision

Share [`talktoben-openapi`](https://github.com/bensbuilds/talktoben-openapi). Vendor `openapi.yaml` and fail CI on drift. Load the same S3 / `CONTENT_DIR` layout. Prefer porting Go semantics over inventing Python-only endpoints.

## Consequences

Features land in Go first unless the task is Python-only demo work. Contract changes go through the OpenAPI repo.
