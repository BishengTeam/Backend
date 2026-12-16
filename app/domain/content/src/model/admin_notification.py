from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.adapter.database import Base, TimestampMixin


class AdminNotification(Base, TimestampMixin):
    """管理员站内通知；当前只承载题目反馈/客服工单的指派提醒。"""

    __tablename__ = "admin_notification"

    admin_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("admin_user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    content: Mapped[str | None] = mapped_column(Text)
    ticket_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ticket.id", ondelete="SET NULL"), index=True
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
