"""Manifest revisions, hot reloads, and the background watcher."""

from __future__ import annotations

import asyncio
import io
import json
import logging

import pytest
from botocore.exceptions import ClientError

from app.content import s3 as s3_module
from app.content import store as store_module
from app.content.loader import Bundle
from app.content.s3 import MANIFEST_KEY, load_s3_with, read_revision
from app.content.store import ContentStore, refresh_once, watch
from app.models import KNOWLEDGE_ORDER
from tests.helpers import audience_doc, knowledge_files, profile_doc


class ManifestS3:
    """In-memory bucket with a manifest, boto3-style misses, and optional sequences."""

    def __init__(self, revision: str | None = "r1", revisions: list[str] | None = None) -> None:
        self.objects: dict[str, bytes] = {
            "profile.json": json.dumps(profile_doc()).encode(),
            "audiences/example.json": json.dumps(audience_doc()).encode(),
        }
        for name, content in knowledge_files().items():
            self.objects[f"knowledge/{name}"] = content.encode()
        if revision is not None:
            self.objects[MANIFEST_KEY] = json.dumps({"revision": revision}).encode()
        self.revisions = revisions
        self.manifest_reads = 0

    def set_revision(self, revision: str) -> None:
        """Point the manifest at a new revision."""
        self.objects[MANIFEST_KEY] = json.dumps({"revision": revision}).encode()

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        """Return an object body, serving scripted manifest revisions when set."""
        if Key == MANIFEST_KEY:
            self.manifest_reads += 1
            if self.revisions is not None:
                index = min(self.manifest_reads - 1, len(self.revisions) - 1)
                return {
                    "Body": io.BytesIO(json.dumps({"revision": self.revisions[index]}).encode())
                }
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, **kwargs) -> dict:
        """Return every key under the requested prefix in one page."""
        keys = sorted(k for k in self.objects if k.startswith(kwargs["Prefix"]))
        return {"Contents": [{"Key": k} for k in keys]}


def initial_bundle(client: ManifestS3) -> Bundle:
    """Load the bucket once, the way startup does."""
    return load_s3_with(client, bucket="b")


# --- revisions -------------------------------------------------------------


def test_load_records_manifest_revision():
    """A bundle remembers the manifest revision it was read from."""
    bundle = initial_bundle(ManifestS3(revision="abc"))
    assert bundle.revision == "abc"
    assert bundle.source == "s3://b"
    assert len(bundle.knowledge.documents) == len(KNOWLEDGE_ORDER)


def test_missing_manifest_means_empty_revision():
    """Buckets synced before manifests existed still load."""
    bundle = initial_bundle(ManifestS3(revision=None))
    assert bundle.revision == ""


def test_revision_is_trimmed():
    """Whitespace around the manifest revision is ignored."""
    assert read_revision(ManifestS3(revision="  r9  "), bucket="b") == "r9"


def test_revision_must_be_json_object():
    """A manifest that is not a JSON object is rejected."""
    client = ManifestS3()
    client.objects[MANIFEST_KEY] = b"[]"
    with pytest.raises(ValueError, match="expected a JSON object"):
        read_revision(client, bucket="b")


def test_revision_must_be_valid_json():
    """Malformed manifests fail loudly instead of reading as empty."""
    client = ManifestS3()
    client.objects[MANIFEST_KEY] = b"{"
    with pytest.raises(ValueError, match="parse manifest.json"):
        read_revision(client, bucket="b")


def test_other_client_errors_propagate():
    """Only NoSuchKey counts as a missing manifest; other errors surface."""
    client = ManifestS3()

    def denied(**_kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "GetObject")

    client.get_object = denied
    with pytest.raises(ClientError):
        read_revision(client, bucket="b")


def test_load_fails_when_revision_changes_mid_load():
    """A sync landing mid-read must not mix two revisions."""
    client = ManifestS3(revisions=["r1", "r2"])
    with pytest.raises(ValueError, match="changed while loading"):
        load_s3_with(client, bucket="b")


# --- store -----------------------------------------------------------------


def test_store_swaps_bundles():
    """Readers see the bundle that was swapped in."""
    first = Bundle(profile=None, knowledge=None, audiences={}, source="a", revision="1")
    second = Bundle(profile=None, knowledge=None, audiences={}, source="b", revision="2")
    store = ContentStore(first)
    assert store.current is first
    store.swap(second)
    assert store.current is second


def test_refresh_swaps_on_new_revision(caplog: pytest.LogCaptureFixture):
    """A new manifest revision loads and replaces the served bundle."""
    client = ManifestS3(revision="r1")
    store = ContentStore(initial_bundle(client))
    client.set_revision("r2")
    client.objects["knowledge/skills.md"] = b"Updated skills note."

    with caplog.at_level(logging.INFO, logger="talktoben"):
        refresh_once(store, client, bucket="b")

    assert store.current.revision == "r2"
    assert "content reloaded revision=r2 previous_revision=r1" in caplog.text
    assert store.current.knowledge.documents[KNOWLEDGE_ORDER.index("skills.md")][1] == (
        "Updated skills note."
    )


def test_refresh_noop_on_same_revision():
    """An unchanged manifest does not touch the served bundle."""
    client = ManifestS3(revision="r1")
    store = ContentStore(initial_bundle(client))
    before = store.current
    refresh_once(store, client, bucket="b")
    assert store.current is before


def test_refresh_keeps_last_good_when_check_fails(caplog: pytest.LogCaptureFixture):
    """An unreadable manifest keeps the current bundle and logs a warning."""
    client = ManifestS3(revision="r1")
    store = ContentStore(initial_bundle(client))
    before = store.current

    def broken(**_kwargs):
        raise ClientError({"Error": {"Code": "Throttling", "Message": "slow"}}, "GetObject")

    client.get_object = broken
    with caplog.at_level(logging.WARNING, logger="talktoben"):
        refresh_once(store, client, bucket="b")
    assert store.current is before
    assert "content check failed" in caplog.text


def test_refresh_keeps_last_good_when_new_revision_is_invalid(caplog: pytest.LogCaptureFixture):
    """A broken sync never replaces a working bundle."""
    client = ManifestS3(revision="r1")
    store = ContentStore(initial_bundle(client))
    before = store.current
    client.set_revision("r2")
    client.objects["profile.json"] = b"{"

    with caplog.at_level(logging.ERROR, logger="talktoben"):
        refresh_once(store, client, bucket="b")
    assert store.current is before
    assert "content reload failed" in caplog.text


# --- watcher ---------------------------------------------------------------


async def test_watch_polls_then_stops_when_cancelled(monkeypatch: pytest.MonkeyPatch):
    """The watcher reloads on a changed manifest and exits on cancellation."""
    client = ManifestS3(revision="r1")
    store = ContentStore(initial_bundle(client))
    monkeypatch.setattr(store_module.boto3, "client", lambda *_a, **_k: client)

    sleeps: list[int] = []

    async def scripted_sleep(seconds: int) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            client.set_revision("r2")
            return
        raise asyncio.CancelledError

    monkeypatch.setattr(store_module.asyncio, "sleep", scripted_sleep)
    with pytest.raises(asyncio.CancelledError):
        await watch(store, bucket="b", region="us-east-2", interval_seconds=30)
    assert sleeps == [30, 30]
    assert store.current.revision == "r2"


def test_lifespan_watches_only_when_bucket_is_set(make_client, monkeypatch: pytest.MonkeyPatch):
    """The S3 watcher starts with the configured interval, and only for a bucket."""
    from app import main

    calls: list[dict] = []

    def fake_watch(_store, **kwargs):
        calls.append(kwargs)
        return asyncio.sleep(3600)

    monkeypatch.setattr(main, "watch", fake_watch)
    monkeypatch.setattr(
        s3_module, "load_s3", lambda *, bucket, region: initial_bundle(ManifestS3())
    )

    with make_client(CONTENT_S3_BUCKET="b", CONTENT_DIR="", CONTENT_POLL_SECONDS="30"):
        pass
    assert calls == [{"bucket": "b", "region": "us-east-2", "interval_seconds": 30}]

    with make_client(CONTENT_S3_BUCKET=""):
        pass
    assert len(calls) == 1


async def test_watch_defaults_blank_region(monkeypatch: pytest.MonkeyPatch):
    """A blank region falls back to us-east-2 when creating the client."""
    seen: dict = {}

    def fake_client(service: str, region_name: str):
        seen.update(service=service, region=region_name)
        return ManifestS3(revision="r1")

    async def stop(_seconds: int) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(store_module.boto3, "client", fake_client)
    monkeypatch.setattr(store_module.asyncio, "sleep", stop)
    store = ContentStore(Bundle(profile=None, knowledge=None, audiences={}, source="x"))
    with pytest.raises(asyncio.CancelledError):
        await watch(store, bucket="b", region="  ", interval_seconds=10)
    assert seen == {"service": "s3", "region": "us-east-2"}


async def test_watch_stops_quietly_when_client_cannot_be_built(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """A client that cannot be built logs once and returns instead of killing the task."""

    def broken_client(*_args, **_kwargs):
        raise ValueError("no credentials")

    async def never_sleeps(_seconds: int) -> None:
        raise AssertionError("watch should not poll without a client")

    monkeypatch.setattr(store_module.boto3, "client", broken_client)
    monkeypatch.setattr(store_module.asyncio, "sleep", never_sleeps)
    store = ContentStore(Bundle(profile=None, knowledge=None, audiences={}, source="x"))
    with caplog.at_level(logging.ERROR, logger="talktoben"):
        await watch(store, bucket="b", region="us-east-2", interval_seconds=10)
    assert "content watch stopped; S3 client failed" in caplog.text
    assert store.current.source == "x"
