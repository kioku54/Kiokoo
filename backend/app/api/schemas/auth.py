import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)
    totp: str | None = Field(default=None, max_length=16, description="6-digit code if enabled")
    device_name: str | None = Field(default=None, max_length=128, examples=["Pixel 8"])
    install_id: str | None = Field(
        default=None,
        min_length=8,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        description=(
            "Stable id of this app installation (e.g. a UUID kept in app storage). Logging in "
            "again from the same installation reuses its device instead of adding one."
        ),
        examples=["3f2b8c1e-6a4d-4f7e-9c2a-1b5d8e7f0a12"],
    )


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=256)


class TokenPairResponse(BaseModel):
    device_id: uuid.UUID
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="Access token lifetime in seconds")
    refresh_token: str
    refresh_expires_at: datetime
