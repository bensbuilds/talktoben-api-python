"""S3-backed content loader."""

from __future__ import annotations

import json

import boto3
from botocore.exceptions import ClientError

from app.config import DEFAULT_AWS_REGION
from app.content.loader import Bundle, load_audiences_map, load_knowledge_map
from app.models import Profile

# Written last by the knowledge sync. Its revision marks a complete upload.
MANIFEST_KEY = "manifest.json"


def load_s3(*, bucket: str, region: str) -> Bundle:
    """Load a content bundle from an S3 bucket."""
    client = boto3.client("s3", region_name=region.strip() or DEFAULT_AWS_REGION)
    return load_s3_with(client, bucket=bucket)


def load_s3_with(client, *, bucket: str) -> Bundle:
    """Read a full content set.

    The manifest revision is read before and after the reads. If it changed in
    between, a sync landed mid-load, so this raises and the next check retries
    instead of mixing two revisions.
    """
    before = read_revision(client, bucket=bucket)

    profile_raw = _get_object(client, bucket, "profile.json")
    profile = Profile.model_validate_json(profile_raw)
    profile.validate_document()

    knowledge_files: dict[str, str] = {}
    for key in _list_keys(client, bucket, "knowledge/"):
        if not key.endswith(".md"):
            continue
        knowledge_files[key.rsplit("/", 1)[-1]] = _get_object(client, bucket, key).decode("utf-8")
    knowledge = load_knowledge_map(knowledge_files)

    audience_files: dict[str, bytes] = {}
    for key in _list_keys(client, bucket, "audiences/"):
        if not key.endswith(".json"):
            continue
        audience_files[key.rsplit("/", 1)[-1]] = _get_object(client, bucket, key)
    audiences = load_audiences_map(audience_files)

    after = read_revision(client, bucket=bucket)
    if after != before:
        raise ValueError(
            f"content revision changed while loading ({before!r} -> {after!r}); "
            "retrying on next check"
        )

    return Bundle(
        profile=profile,
        knowledge=knowledge,
        audiences=audiences,
        source=f"s3://{bucket}",
        revision=before,
    )


def read_revision(client, *, bucket: str) -> str:
    """Return the revision in `manifest.json`, or "" when the manifest is absent."""
    try:
        raw = _get_object(client, bucket, MANIFEST_KEY)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "NoSuchKey":
            return ""
        raise
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"parse {MANIFEST_KEY}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"parse {MANIFEST_KEY}: expected a JSON object")
    return str(doc.get("revision", "")).strip()


def _get_object(client, bucket: str, key: str) -> bytes:
    """Read an S3 object body."""
    response = client.get_object(Bucket=bucket, Key=key)
    return response["Body"].read()


def _list_keys(client, bucket: str, prefix: str) -> list[str]:
    """List non-directory keys under `prefix`, following pagination."""
    keys: list[str] = []
    token = None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        page = client.list_objects_v2(**kwargs)
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.endswith("/"):
                keys.append(key)
        if not page.get("IsTruncated"):
            break
        token = page.get("NextContinuationToken")
    return keys
