"""Content loading from CONTENT_DIR fixtures and S3 (mocked)."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from app.content import load_content
from app.content import s3 as s3_module
from app.content.loader import (
    RULES,
    Bundle,
    load_audiences_map,
    load_dir,
    load_knowledge_map,
    with_audience_guidance,
)
from app.models import KNOWLEDGE_ORDER, Audience
from tests.helpers import audience_doc, knowledge_files, profile_doc


def audience_bytes(**overrides) -> bytes:
    """Serialize an audience document."""
    return json.dumps(audience_doc(**overrides)).encode()


# --- knowledge map ---------------------------------------------------------


def test_knowledge_map_orders_documents():
    """Documents come back in canonical order with trimmed content."""
    files = {name: f"  {name} body  " for name in reversed(KNOWLEDGE_ORDER)}
    bundle = load_knowledge_map(files)
    assert [name for name, _ in bundle.documents] == KNOWLEDGE_ORDER
    assert bundle.documents[0][1] == "persona.md body"


def test_knowledge_map_missing_file():
    """A missing knowledge file is an error."""
    files = knowledge_files()
    del files["skills.md"]
    with pytest.raises(ValueError, match=r"knowledge/skills\.md is missing"):
        load_knowledge_map(files)


def test_knowledge_map_empty_file():
    """A blank knowledge file is an error."""
    files = knowledge_files()
    files["site.md"] = "  \n"
    with pytest.raises(ValueError, match=r"knowledge/site\.md is empty"):
        load_knowledge_map(files)


def test_knowledge_map_unexpected_file():
    """Extra knowledge files are rejected."""
    files = knowledge_files()
    files["extra.md"] = "x"
    with pytest.raises(ValueError, match="unexpected knowledge files"):
        load_knowledge_map(files)


def test_system_prompt_includes_rules_and_notes():
    """The system prompt embeds the rules and every document."""
    prompt = load_knowledge_map(knowledge_files()).system_prompt()
    assert prompt.startswith(RULES)
    assert "# Approved public knowledge" in prompt
    for name in KNOWLEDGE_ORDER:
        assert f"## {name}" in prompt


# --- audiences -------------------------------------------------------------


def test_audiences_map_ok():
    """Valid audience files are keyed by id."""
    result = load_audiences_map({"example.json": audience_bytes()})
    assert set(result) == {"example"}


def test_audiences_map_empty():
    """No audience files yields an empty map."""
    assert load_audiences_map({}) == {}


def test_audiences_map_filename_mismatch():
    """The file name must match the audience id."""
    with pytest.raises(ValueError, match=r"must be named example\.json"):
        load_audiences_map({"other.json": audience_bytes()})


def test_audiences_map_invalid_document():
    """Invalid audience content bubbles up."""
    with pytest.raises(ValueError, match="audience missing required fields"):
        load_audiences_map({"example.json": audience_bytes(guidance=" ")})


def test_lookup_audience(content_dir: Path):
    """Audience lookup handles None, blanks, unknown, and trimmed ids."""
    bundle = load_dir(content_dir)
    assert bundle.lookup_audience(None) is None
    assert bundle.lookup_audience("") is None
    assert bundle.lookup_audience("nobody") is None
    found = bundle.lookup_audience(" example ")
    assert found is not None
    assert found.id == "example"


def test_with_audience_guidance():
    """The overlay names the company and appends trimmed guidance."""
    audience = Audience.model_validate(audience_doc(guidance="  Focus on APIs.  "))
    prompt = with_audience_guidance("base prompt\n", audience)
    assert prompt.startswith("base prompt\n\n# Audience overlay")
    assert "Example Co (Example recruiter)" in prompt
    assert "Focus on APIs." in prompt
    assert "Do not give the unscoped site-wide version of a career answer." in prompt
    assert prompt.rstrip().endswith("do not make the side project the main story.")


# --- directory loader ------------------------------------------------------


def test_load_dir(content_dir: Path):
    """A complete directory loads into a bundle."""
    bundle = load_dir(content_dir)
    assert bundle.profile.displayName == "Ben"
    assert len(bundle.knowledge.documents) == len(KNOWLEDGE_ORDER)
    assert set(bundle.audiences) == {"example"}
    assert bundle.source == str(content_dir.resolve())


def test_load_dir_ignores_non_matching_files(content_dir: Path):
    """Only *.md knowledge and *.json audience files are read."""
    (content_dir / "knowledge" / "notes.txt").write_text("ignored", encoding="utf-8")
    (content_dir / "audiences" / "readme.txt").write_text("ignored", encoding="utf-8")
    assert load_dir(content_dir).audiences.keys() == {"example"}


def test_load_dir_missing_profile(content_dir: Path):
    """A missing profile.json is an error."""
    (content_dir / "profile.json").unlink()
    with pytest.raises(FileNotFoundError):
        load_dir(content_dir)


def test_load_dir_invalid_profile(content_dir: Path):
    """An incomplete profile is rejected."""
    (content_dir / "profile.json").write_text(
        json.dumps(profile_doc(focusAreas=[])), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="no focus areas"):
        load_dir(content_dir)


def test_load_content_requires_a_source():
    """Neither bucket nor dir is a configuration error."""
    with pytest.raises(ValueError, match="set CONTENT_S3_BUCKET or CONTENT_DIR"):
        load_content(bucket=" ", region="us-east-2", content_dir=" ")


def test_load_content_from_dir(content_dir: Path):
    """CONTENT_DIR is used when no bucket is configured."""
    bundle = load_content(bucket="", region="us-east-2", content_dir=f" {content_dir} ")
    assert isinstance(bundle, Bundle)
    assert bundle.source == str(content_dir.resolve())


def test_load_content_prefers_s3(monkeypatch: pytest.MonkeyPatch, content_dir: Path):
    """A bucket takes precedence over the local directory."""
    seen: dict = {}

    def fake_load_s3(*, bucket: str, region: str) -> Bundle:
        seen.update(bucket=bucket, region=region)
        bundle = load_dir(content_dir)
        bundle.source = f"s3://{bucket}"  # same source load_s3_with sets
        return bundle

    monkeypatch.setattr(s3_module, "load_s3", fake_load_s3)
    bundle = load_content(bucket=" my-bucket ", region="eu-west-1", content_dir=str(content_dir))
    assert seen == {"bucket": "my-bucket", "region": "eu-west-1"}
    assert bundle.source == "s3://my-bucket"


# --- S3 loader (mocked client) ---------------------------------------------


class FakeS3:
    """In-memory stand-in for the boto3 S3 client with pagination."""

    def __init__(self, objects: dict[str, bytes], page_size: int = 100) -> None:
        self.objects = objects
        self.page_size = page_size
        self.list_calls: list[dict] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict:
        """Return the object body for `Key`, or raise NoSuchKey like boto3."""
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "missing"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, **kwargs) -> dict:
        """Return one page of keys under the requested prefix."""
        self.list_calls.append(kwargs)
        keys = sorted(k for k in self.objects if k.startswith(kwargs["Prefix"]))
        start = int(kwargs.get("ContinuationToken", 0))
        chunk = keys[start : start + self.page_size]
        page: dict = {"Contents": [{"Key": k} for k in chunk]}
        if start + self.page_size < len(keys):
            page["IsTruncated"] = True
            page["NextContinuationToken"] = str(start + self.page_size)
        return page


def s3_objects() -> dict[str, bytes]:
    """Synthetic S3 layout mirroring the knowledge bucket."""
    objects = {"profile.json": json.dumps(profile_doc()).encode()}
    for name, content in knowledge_files().items():
        objects[f"knowledge/{name}"] = content.encode()
    objects["knowledge/"] = b""
    objects["knowledge/notes.txt"] = b"ignored"
    objects["audiences/example.json"] = audience_bytes()
    objects["audiences/readme.txt"] = b"ignored"
    return objects


def test_load_s3(monkeypatch: pytest.MonkeyPatch):
    """The S3 loader pages through keys and skips non-content objects."""
    fake = FakeS3(s3_objects(), page_size=4)
    created: dict = {}

    def fake_client(service: str, region_name: str) -> FakeS3:
        created.update(service=service, region=region_name)
        return fake

    monkeypatch.setattr(s3_module.boto3, "client", fake_client)
    bundle = s3_module.load_s3(bucket="b", region="  ")
    assert created == {"service": "s3", "region": "us-east-2"}
    assert bundle.source == "s3://b"
    assert set(bundle.audiences) == {"example"}
    assert len(bundle.knowledge.documents) == len(KNOWLEDGE_ORDER)
    knowledge_calls = [c for c in fake.list_calls if c["Prefix"] == "knowledge/"]
    assert len(knowledge_calls) > 1
    assert "ContinuationToken" in knowledge_calls[-1]


def test_load_s3_uses_region(monkeypatch: pytest.MonkeyPatch):
    """An explicit region is passed through to boto3."""
    created: dict = {}

    def fake_client(service: str, region_name: str) -> FakeS3:
        created["region"] = region_name
        return FakeS3(s3_objects())

    monkeypatch.setattr(s3_module.boto3, "client", fake_client)
    s3_module.load_s3(bucket="b", region="eu-west-1")
    assert created["region"] == "eu-west-1"
