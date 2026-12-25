import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models import VoiceKind


class VoiceOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: VoiceKind
    engine: str
    params: dict[str, Any]
    consent_confirmed: bool


class VoiceCreate(BaseModel):
    """MVP: ``kind=preset`` only; cloned voices (reference audio + consent) come in Phase 3."""

    kind: Literal["preset", "cloned"] = "preset"
    name: str = Field(min_length=1, max_length=200)
    engine: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


class VoicePreviewRequested(BaseModel):
    queued: bool = Field(description="false when a preview job was already queued or running")


class VoicePreviewUrl(BaseModel):
    url: str
    expires_at: datetime
