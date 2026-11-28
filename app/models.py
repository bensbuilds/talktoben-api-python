from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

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
    title: str
    detail: str


class Links(BaseModel):
    email: str = ""
    linkedin: str = ""
    github: str = ""
    phone: str = ""
    website: str = ""


class AudienceMeta(BaseModel):
    id: str
    label: str
    company: str


class Profile(BaseModel):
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
    audience: AudienceMeta | None = None

    def validate_document(self) -> None:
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
            ]
        )
        if not self.placeholder and "[Placeholder]" in text:
            raise ValueError("profile is marked final but still contains placeholder text")


class Audience(BaseModel):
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
        if not AudienceID.match(value):
            raise ValueError("invalid audience id")
        return value

    def validate_document(self) -> None:
        if not self.label.strip() or not self.company.strip() or not self.guidance.strip():
            raise ValueError("audience missing required fields")
        if not self.openingMessage.strip():
            raise ValueError("audience openingMessage is empty")
        if any(not s.strip() for s in self.starters):
            raise ValueError("audience starter is empty")

    def meta(self) -> AudienceMeta:
        return AudienceMeta(id=self.id, label=self.label, company=self.company)

    def apply_to_profile(self, profile: Profile) -> Profile:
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
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]
    audience: str | None = None


class AskBenRequest(BaseModel):
    question: str
    reply: str = ""
    audience: str | None = None


class Health(BaseModel):
    status: str = "ok"


class ErrorBody(BaseModel):
    error: str
