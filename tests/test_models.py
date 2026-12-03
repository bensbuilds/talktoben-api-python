"""Model validation for profile and audience documents."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models import Audience, Profile
from tests.helpers import audience_doc, profile_doc


def test_profile_valid():
    """A well-formed profile passes validation."""
    Profile.model_validate(profile_doc()).validate_document()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"headline": "  "}, "empty required fields"),
        ({"focusAreas": []}, "no focus areas"),
        ({"focusAreas": [{"title": "", "detail": "x"}]}, "focus area is incomplete"),
        ({"focusAreas": [{"title": "x", "detail": " "}]}, "focus area is incomplete"),
        ({"skills": []}, "skills are incomplete"),
        ({"skills": ["Go", " "]}, "skills are incomplete"),
        ({"starters": ["ok", ""]}, "starter is empty"),
        (
            {"placeholder": False, "summary": "[Placeholder] text"},
            "marked final but still contains placeholder",
        ),
        (
            {
                "placeholder": False,
                "projects": [
                    {
                        "id": "site",
                        "name": "Site",
                        "url": "https://example.invalid",
                        "summary": "[Placeholder]",
                    }
                ],
            },
            "marked final but still contains placeholder",
        ),
        (
            {
                "projects": [
                    {
                        "id": "site",
                        "name": " ",
                        "url": "https://example.invalid",
                        "summary": "Summary",
                    }
                ]
            },
            "project 0 is incomplete",
        ),
        (
            {
                "projects": [
                    {
                        "id": "site",
                        "name": "Site",
                        "url": "http://example.invalid",
                        "summary": "Summary",
                    }
                ]
            },
            "project 0 url must be https",
        ),
        (
            {
                "projects": [
                    {
                        "id": "site",
                        "name": "Site",
                        "url": "https://user@example.invalid",
                        "summary": "Summary",
                    }
                ]
            },
            "project 0 url must be https",
        ),
        (
            {
                "projects": [
                    {
                        "id": "site",
                        "name": "Site",
                        "url": "https://:secret@example.invalid",
                        "summary": "Summary",
                    }
                ]
            },
            "project 0 url must be https",
        ),
        (
            {"projects": [{"id": "site", "name": "Site", "url": "https://", "summary": "Summary"}]},
            "project 0 url must be https",
        ),
        (
            {
                "projects": [
                    {
                        "id": "site",
                        "name": "Site",
                        "url": "https://example.invalid",
                        "summary": "Summary",
                    },
                    {
                        "id": "site",
                        "name": "Other",
                        "url": "https://other.example.invalid",
                        "summary": "Other",
                    },
                ]
            },
            "project 1 duplicates an id",
        ),
        (
            {
                "projects": [
                    {
                        "id": "site",
                        "name": "Site",
                        "url": "https://Example.invalid/docs/",
                        "summary": "Summary",
                    },
                    {
                        "id": "other",
                        "name": "Other",
                        "url": "https://example.invalid/docs",
                        "summary": "Other",
                    },
                ]
            },
            "project 1 duplicates a url",
        ),
    ],
)
def test_profile_invalid(overrides, message):
    """Incomplete or inconsistent profiles raise ValueError."""
    profile = Profile.model_validate(profile_doc(**overrides))
    with pytest.raises(ValueError, match=message):
        profile.validate_document()


def test_profile_keeps_project_with_port():
    """A https project URL with a port is accepted."""
    profile = Profile.model_validate(
        profile_doc(
            projects=[
                {
                    "id": "site",
                    "name": "Site",
                    "url": "https://example.invalid:8443/docs/",
                    "summary": "Summary",
                }
            ]
        )
    )
    profile.validate_document()
    assert profile.projects[0].id == "site"


def test_apply_to_profile_keeps_projects():
    """Audience overrides leave project cards on the base profile."""
    profile = Profile.model_validate(
        profile_doc(
            projects=[
                {
                    "id": "site",
                    "name": "Site",
                    "url": "https://example.invalid",
                    "summary": "Summary",
                }
            ]
        )
    )
    merged = Audience.model_validate(audience_doc()).apply_to_profile(profile)
    assert merged.projects[0].url == "https://example.invalid"
    assert profile.projects[0].url == "https://example.invalid"


def test_profile_placeholder_allowed_when_flagged():
    """Placeholder text is fine while `placeholder` is true."""
    Profile.model_validate(profile_doc(summary="[Placeholder]")).validate_document()


def test_audience_valid_and_meta():
    """Audience validates and exposes public meta."""
    audience = Audience.model_validate(audience_doc())
    audience.validate_document()
    assert audience.meta().model_dump() == {
        "id": "example",
        "label": "Example recruiter",
        "company": "Example Co",
    }


@pytest.mark.parametrize("bad_id", ["", "Upper", "1abc", "has space", "a" * 64])
def test_audience_invalid_id(bad_id):
    """Audience ids must be lowercase slugs."""
    with pytest.raises(ValidationError, match="invalid audience id"):
        Audience.model_validate(audience_doc(id=bad_id))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"label": " "}, "missing required fields"),
        ({"company": ""}, "missing required fields"),
        ({"guidance": " "}, "missing required fields"),
        ({"openingMessage": " "}, "openingMessage is empty"),
        ({"starters": ["ok", " "]}, "starter is empty"),
    ],
)
def test_audience_invalid(overrides, message):
    """Audience documents with blank fields are rejected."""
    audience = Audience.model_validate(audience_doc(**overrides))
    with pytest.raises(ValueError, match=message):
        audience.validate_document()


def test_apply_to_profile_overrides_all_fields():
    """Non-empty audience fields override the profile."""
    profile = Profile.model_validate(profile_doc())
    merged = Audience.model_validate(audience_doc()).apply_to_profile(profile)
    assert merged.headline == "Tailored headline"
    assert merged.summary == "Tailored summary"
    assert merged.openingMessage == "Hello for Example Co"
    assert merged.starters == ["Why Example Co?"]
    assert profile.headline == "Engineer"


def test_apply_to_profile_keeps_base_when_overrides_blank():
    """Blank audience overrides leave the profile untouched."""
    profile = Profile.model_validate(profile_doc())
    audience = Audience.model_validate(
        audience_doc(headline="", summary=" ", openingMessage=" ", starters=[])
    )
    merged = audience.apply_to_profile(profile)
    assert merged.headline == profile.headline
    assert merged.summary == profile.summary
    assert merged.openingMessage == profile.openingMessage
    assert merged.starters == profile.starters
