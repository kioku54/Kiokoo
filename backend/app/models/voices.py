"""Voices (architecture §5)."""

import uuid
from typing import Any

from sqlalchemy import false, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import UUID_PK_DEFAULT, Base, StrEnumText, enum_check
from app.models.enums import VoiceKind


class Voice(Base):
    __tablename__ = "voices"
    __table_args__ = (enum_check("kind", VoiceKind),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=UUID_PK_DEFAULT)
    name: Mapped[str]
    kind: Mapped[VoiceKind] = mapped_column(StrEnumText(VoiceKind))
    engine: Mapped[str]
    ref_audio_key: Mapped[str | None]  # voices/{id}/ref.wav, for cloned voices
    ref_transcript: Mapped[str | None]
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    consent_confirmed: Mapped[bool] = mapped_column(server_default=false())
