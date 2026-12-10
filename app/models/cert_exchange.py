"""AI 安全竞赛换证中心 — 批次、成绩名单、查询审计。

换证订单不单独建表，复用 ``order`` + ``extra_data.business_type=cert_exchange``，
详见 ``app.services.cert_exchange`` 的建单说明。
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.adapter.database import Base, RecycleBinMixin, TimestampMixin


class CertExchangeBatch(Base, TimestampMixin, RecycleBinMixin):
    __tablename__ = "cert_exchange_batch"

    title: Mapped[str] = mapped_column(String(128), nullable=False)
    direction_code: Mapped[str] = mapped_column(
        String(16), nullable=False, default="SCSA-T", server_default="SCSA-T"
    )
    # 批次绑定的认证产品：决定订单归属厂商（收款/退款审核权限）与产品名称；
    # 历史批次为空时按深信服（SCSA-T）处理。
    cert_product_id: Mapped[int | None] = mapped_column(
        ForeignKey("cert_product.id", ondelete="SET NULL"), index=True
    )
    # 对应竞赛：竞赛详情页「我要换证」未配置外链时，跳转该竞赛绑定的换证批次；
    # 小程序换证页据此展示「对应竞赛」并可回跳竞赛详情。
    competition_id: Mapped[int | None] = mapped_column(
        ForeignKey("competition.id", ondelete="SET NULL"), index=True
    )
    pass_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=600, server_default="600"
    )
    fee_cents: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    notice: Mapped[str | None] = mapped_column(Text)
    wechat_id: Mapped[str | None] = mapped_column(String(64))
    # 未达标咨询方式：微信号 / QQ / 电话 / 邮箱四选多，空表示不展示。
    contact_qq: Mapped[str | None] = mapped_column(String(32))
    contact_phone: Mapped[str | None] = mapped_column(String(32))
    contact_email: Mapped[str | None] = mapped_column(String(128))
    qr_image_url: Mapped[str | None] = mapped_column(String(512))
    # 活动子 tab 入口卡封面（1404×640，与活动卡同规格）；空表示入口卡不显示封面。
    cover_url: Mapped[str | None] = mapped_column(String(512))
    # null 表示沿用全局银行收款账户；非 null 时覆盖户名/开户行/卡号/转账备注。
    bank_account: Mapped[dict | None] = mapped_column(JSON)
    open_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft", index=True
    )
    created_by: Mapped[int | None] = mapped_column(Integer)


class CertExchangeCandidate(Base, TimestampMixin):
    __tablename__ = "cert_exchange_candidate"
    __table_args__ = (
        UniqueConstraint(
            "batch_id", "phone", name="uq_cert_exchange_candidate_batch_phone"
        ),
        Index(
            "ix_cert_exchange_candidate_lookup", "batch_id", "name", "phone"
        ),
    )

    batch_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cert_exchange_batch.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    phone: Mapped[str] = mapped_column(String(11), nullable=False)
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    # 学生填报表单的其余字段：后台原样保存，列表与导出直接给甲方使用。
    qq: Mapped[str | None] = mapped_column(String(32))
    id_card: Mapped[str | None] = mapped_column(String(32))
    school: Mapped[str | None] = mapped_column(String(128))
    import_id: Mapped[str | None] = mapped_column(String(36))
    source_row: Mapped[int | None] = mapped_column(Integer)


class CertExchangeQueryLog(Base, TimestampMixin):
    __tablename__ = "cert_exchange_query_log"
    __table_args__ = (
        Index("ix_cert_exchange_query_log_batch_created", "batch_id", "created_at"),
    )

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    batch_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("cert_exchange_batch.id", ondelete="CASCADE"), nullable=False
    )
    candidate_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("cert_exchange_candidate.id", ondelete="SET NULL")
    )
    # 输入值只落 keyed hash，日志里不出现姓名/手机号明文。
    name_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    phone_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    matched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    result_score: Mapped[int | None] = mapped_column(Integer)
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))
