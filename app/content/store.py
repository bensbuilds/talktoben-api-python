"""Hot-swappable content store with a background manifest watcher."""

from __future__ import annotations

import asyncio
import logging

import boto3

from app.config import DEFAULT_AWS_REGION
from app.content.loader import Bundle
from app.content.s3 import load_s3_with, read_revision

logger = logging.getLogger("talktoben")


class ContentStore:
    """Holds the bundle the API serves. Readers take `current` on every request."""

    def __init__(self, bundle: Bundle) -> None:
        """Start serving `bundle`."""
        self._bundle = bundle

    @property
    def current(self) -> Bundle:
        """The bundle in use right now."""
        return self._bundle

    def swap(self, bundle: Bundle) -> None:
        """Replace the bundle that readers see from now on."""
        self._bundle = bundle


def refresh_once(store: ContentStore, client, *, bucket: str) -> None:
    """Reload from S3 when the manifest revision differs from the one served.

    A failed check or load keeps the last good bundle and logs the error.
    """
    served = store.current.revision
    try:
        revision = read_revision(client, bucket=bucket)
    except Exception as exc:
        logger.warning(
            "content check failed; serving last good revision err=%s revision=%s", exc, served
        )
        return
    if revision == served:
        return
    try:
        bundle = load_s3_with(client, bucket=bucket)
    except Exception as exc:
        logger.error(
            "content reload failed; serving last good revision err=%s revision=%s", exc, served
        )
        return
    store.swap(bundle)
    logger.info("content reloaded revision=%s previous_revision=%s", bundle.revision, served)


async def watch(store: ContentStore, *, bucket: str, region: str, interval_seconds: int) -> None:
    """Check the manifest every `interval_seconds` until the task is cancelled."""
    try:
        client = boto3.client("s3", region_name=region.strip() or DEFAULT_AWS_REGION)
    except Exception as exc:
        logger.error("content watch stopped; S3 client failed err=%s bucket=%s", exc, bucket)
        return
    while True:
        await asyncio.sleep(interval_seconds)
        await asyncio.to_thread(refresh_once, store, client, bucket=bucket)
