"""Pydantic models for the shared OpenAPI contract and content documents."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

AudienceID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")

KNOWLEDGE_ORDER = [
    "persona.md",
    "summary.md",
    "site.md",
    "personal.md",
    "employment.md",
    "skills.md",
    "projects.md",
    "engineering.md",
    "interview.md",
    "interests.md",
]


class FocusArea(BaseModel):
    """A titled focus area shown on the profile."""

    title: str
    detail: str


class Project(BaseModel):
    """A public site the chat may render as a card."""

    id: str
    name: str
    url: str
    summary: str


class Links(BaseModel):
    """Public contact and social links."""

    email: str = ""
    linkedin: str = ""
    github: str = ""
    phone: str = ""
    website: str = ""


class AudienceMeta(BaseModel):
    """Public summary of the active audience overlay."""

    id: str
    label: str
    company: str


class Profile(BaseModel):
    """Public profile document returned by `/api/profile`."""

    name: str
    displayName: str
    headline: str
    location: str
    summary: str
    photoUrl: str
    disclosure: str
    placeholder: bool
    focusAreas: list[FocusArea]
    skills: list[str]
    starters: list[str] = Field(default_factory=list)
    openingMessage: str
    links: Links = Field(default_factory=Links)
    projects: list[Project] = Field(default_factory=list)
    audience: AudienceMeta | None = None

    def validate_document(self) -> None:
        """Raise `ValueError` when the profile is incomplete or has stray placeholders."""
        required = [
            self.name,
            self.displayName,
            self.headline,
            self.location,
            self.summary,
            self.photoUrl,
            self.disclosure,
            self.openingMessage,
        ]
        if any(not str(v).strip() for v in required):
            raise ValueError("profile has empty required fields")
        if not self.focusAreas:
            raise ValueError("profile has no focus areas")
        for area in self.focusAreas:
            if not area.title.strip() or not area.detail.strip():
                raise ValueError("profile focus area is incomplete")
        if not self.skills or any(not s.strip() for s in self.skills):
            raise ValueError("profile skills are incomplete")
        if any(not s.strip() for s in self.starters):
            raise ValueError("profile starter is empty")
        self._validate_projects()
        text = "\n".join(
            [
                self.name,
                self.displayName,
                self.headline,
                self.location,
                self.summary,
                self.disclosure,
                self.openingMessage,
                *[f"{a.title}\n{a.detail}" for a in self.focusAreas],
                *self.skills,
                *self.starters,
                *[
                    f"{project.id}\n{project.name}\n{project.url}\n{project.summary}"
                    for project in self.projects
                ],
            ]
        )
        if not self.placeholder and "[Placeholder]" in text:
            raise ValueError("profile is marked final but still contains placeholder text")

    def _validate_projects(self) -> None:
        """Raise `ValueError` when a project card is incomplete or repeated."""
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        for index, project in enumerate(self.projects):
            project_id = project.id.strip()
            name = project.name.strip()
            raw_url = project.url.strip()
            summary = project.summary.strip()
            if not project_id or not name or not raw_url or not summary:
                raise ValueError(f"profile project {index} is incomplete")
            if project_id in seen_ids:
                raise ValueError(f"profile project {index} duplicates an id")
            seen_ids.add(project_id)
            try:
                canonical = canonical_project_url(raw_url)
            except ValueError:
                raise ValueError(f"profile project {index} url must be https") from None
            if canonical in seen_urls:
                raise ValueError(f"profile project {index} duplicates a url")
            seen_urls.add(canonical)


def canonical_project_url(raw: str) -> str:
    """Return the lowercase host (with port) and path, without a trailing slash."""
    parsed = urlsplit(raw.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("url must be https")
    host = parsed.hostname.lower()
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return host + parsed.path.rstrip("/")


class Audience(BaseModel):
    """Audience overlay that tailors the profile and chat prompt."""

    id: str
    label: str
    company: str
    headline: str = ""
    summary: str = ""
    openingMessage: str
    starters: list[str] = Field(default_factory=list)
    guidance: str

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        """Ensure the audience id is a safe slug."""
        if not AudienceID.match(value):
            raise ValueError("invalid audience id")
        return value

    def validate_document(self) -> None:
        """Raise `ValueError` when required audience fields are blank."""
        if not self.label.strip() or not self.company.strip() or not self.guidance.strip():
            raise ValueError("audience missing required fields")
        if not self.openingMessage.strip():
            raise ValueError("audience openingMessage is empty")
        if any(not s.strip() for s in self.starters):
            raise ValueError("audience starter is empty")

    def meta(self) -> AudienceMeta:
        """Return the public audience summary."""
        return AudienceMeta(id=self.id, label=self.label, company=self.company)

    def apply_to_profile(self, profile: Profile) -> Profile:
        """Return a copy of `profile` with this audience's overrides applied."""
        data = profile.model_dump()
        if self.headline.strip():
            data["headline"] = self.headline
        if self.summary.strip():
            data["summary"] = self.summary
        if self.openingMessage.strip():
            data["openingMessage"] = self.openingMessage
        if self.starters:
            data["starters"] = list(self.starters)
        return Profile.model_validate(data)


class ChatMessage(BaseModel):
    """A single chat turn from the user or assistant."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    """Body for `POST /api/chat`."""

    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage]
    audience: str = ""


class AskBenRequest(BaseModel):
    """Body for `POST /api/ask-ben`."""

    model_config = ConfigDict(extra="forbid")

    question: str
    reply: str = ""


class AskBenResponse(BaseModel):
    """Response for `POST /api/ask-ben`."""

    id: str
    message: str


class Health(BaseModel):
    """Response for `GET /health`."""

    status: str = "ok"


class ErrorBody(BaseModel):
    """JSON error envelope."""

    error: str
