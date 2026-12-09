from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.adapter.database import Base, RecycleBinMixin, TimestampMixin


class Competition(Base, RecycleBinMixin, TimestampMixin):
    """赛事（一场比赛，含多条赛道）"""

    __tablename__ = "competition"

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    cover_url: Mapped[str | None] = mapped_column(String(512))
    # 详情页长图海报（完整展示不裁切）；空则详情页回退 cover_url
    poster_url: Mapped[str | None] = mapped_column(String(512))
    # 在线查阅附件（PDF 转页图）：[{"title": str, "pages": ["/api/media/..."]}]
    attachments: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list, server_default="[]")
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registration_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # 详情页展示开关：关闭后小程序不渲染对应区块（时间仍参与截止判断；报名接口同步拒绝）
    show_schedule: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    show_signup: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # 详情页「我要换证」入口开关：开启后小程序底栏展示外部换证登记表入口
    show_cert_exchange: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # 换证登记表链接（腾讯文档/金数据等）；空则小程序回退内置默认链接
    cert_exchange_url: Mapped[str | None] = mapped_column(String(512))
    custom_fields: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=list, server_default="[]")
    # 绑定的练习题库（quiz_library.id）：小程序赛事详情页据此透出「前往题库练习」入口
    quiz_library_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("quiz_library.id", ondelete="RESTRICT"), index=True
    )


class CompetitionTrack(Base, TimestampMixin):
    """赛道（隶属赛事，独立限额）"""

    __tablename__ = "competition_track"

    competition_id: Mapped[int] = mapped_column(
        ForeignKey("competition.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    max_participants: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class CompetitionReg(Base, TimestampMixin):
    __tablename__ = "competition_reg"

    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("user.id"), nullable=False, index=True)
    competition_name: Mapped[str] = mapped_column(String(128), nullable=False)
    school: Mapped[str] = mapped_column(String(128), nullable=False)
    track: Mapped[str | None] = mapped_column(String(64))
    # ── 赛事化报名扩展 ──
    track_id: Mapped[int | None] = mapped_column(
        ForeignKey("competition_track.id", ondelete="SET NULL")
    )
    real_name: Mapped[str | None] = mapped_column(String(64))
    phone: Mapped[str | None] = mapped_column(String(20))
    custom_field_values: Mapped[dict | None] = mapped_column(JSONB, nullable=True, default=dict, server_default="{}")
