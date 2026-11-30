"""S3-backed content loader."""

from __future__ import annotations

import boto3

from app.content.loader import Bundle, load_audiences_map, load_knowledge_map
from app.models import Profile


def load_s3(*, bucket: str, region: str) -> Bundle:
    """Load a content bundle from an S3 bucket."""
    client = boto3.client("s3", region_name=region.strip() or "us-east-2")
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

    return Bundle(
        profile=profile, knowledge=knowledge, audiences=audiences, source=f"s3://{bucket}"
    )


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
