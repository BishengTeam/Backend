from sqlalchemy import String, Integer, Text, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.adapter.database import Base, TimestampMixin


class Ticket(Base, TimestampMixin):
    __tablename__ = "ticket"

    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("user.id"), nullable=False, index=True)
    teacher_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("user.id"))
    # 题目反馈按题目上传人自动指派到这里；后台可改派或清空为未分配。
    assigned_admin_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("admin_user.id", ondelete="SET NULL"), index=True
    )
    content: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="waiting_manual", server_default="waiting_manual")
