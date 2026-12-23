"""Admin-managed occupation/trade catalog and per-path admission configuration."""

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from app.adapter.database import Base, TimestampMixin


class RensheOccupation(Base, TimestampMixin):
    __tablename__ = "renshe_occupation"

    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    occupation_title: Mapped[str] = mapped_column(String(128), nullable=False)
    occupation_name: Mapped[str] = mapped_column(String(128), nullable=False)
    official_code: Mapped[str] = mapped_column(String(64), nullable=False)
    related_majors: Mapped[str] = mapped_column(Text, nullable=False, default="")
    related_occupations: Mapped[str] = mapped_column(Text, nullable=False, default="")
    institution_types: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    ever_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class RensheOccupationPath(Base, TimestampMixin):
    __tablename__ = "renshe_occupation_path"
    __table_args__ = (
        UniqueConstraint("occupation_id", "grade", "path_key", name="uq_renshe_occupation_path"),
    )

    occupation_id: Mapped[int] = mapped_column(
        ForeignKey("renshe_occupation.id", ondelete="CASCADE"), nullable=False, index=True
    )
    grade: Mapped[int] = mapped_column(Integer, nullable=False)
    application_type: Mapped[str] = mapped_column(String(16), nullable=False)
    path_key: Mapped[str] = mapped_column(String(32), nullable=False)
    condition_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    export_condition_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    materials: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    review_checks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
