import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class DeviceOut(BaseModel):
    id: uuid.UUID
    name: str | None
    last_seen_at: datetime | None
    has_push_token: bool
    is_current: bool


class PushTokenRequest(BaseModel):
    push_token: str | None = Field(
        max_length=4096, description="FCM registration token; null stops pushes to this device"
    )
