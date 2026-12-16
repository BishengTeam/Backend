from datetime import datetime

from pydantic import BaseModel


class AdminNotificationItem(BaseModel):
    id: int
    kind: str
    title: str
    content: str | None = None
    ticket_id: int | None = None
    read_at: datetime | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class AdminNotificationUnreadCount(BaseModel):
    count: int


class AdminNotificationReadAllResult(BaseModel):
    updated: int
