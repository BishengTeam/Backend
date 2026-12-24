from sqlalchemy import Boolean, Integer, String
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.adapter.database import Base, RecycleBinMixin, TimestampMixin


class CertProduct(Base, TimestampMixin, RecycleBinMixin):
    __tablename__ = "cert_product"

    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    renshe_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    catalog_id: Mapped[int | None] = mapped_column(
        ForeignKey("cert_product_catalog.id", ondelete="SET NULL"), nullable=True
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    chinese_name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(512))
    # 首页认证专区通栏大图（1404×640）；空则小程序回退厂商渐变占位
    home_cover_url: Mapped[str | None] = mapped_column(String(512))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # H3C 多产品改造：产品级三档价（H3C 必填，其他产品可 NULL）
    coupon_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    student_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    full_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
