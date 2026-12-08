"""换证中心请求/响应模型。"""

import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Phone = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^1[3-9]\d{9}$")]
PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]

BATCH_STATUSES = ("draft", "open", "closed")

AccountText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]

_QQ_RE = re.compile(r"^[1-9]\d{4,11}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CONTACT_PHONE_RE = re.compile(r"^[0-9+\-() ]{5,32}$")


def check_qq(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if not _QQ_RE.fullmatch(text):
        raise ValueError("QQ 号应为 5~12 位数字")
    return text


def check_email(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if not _EMAIL_RE.fullmatch(text):
        raise ValueError("邮箱格式不正确")
    return text


def check_contact_phone(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if not _CONTACT_PHONE_RE.fullmatch(text):
        raise ValueError("联系电话只能包含数字、空格、+、-、括号")
    return text


class BankAccountInput(BaseModel):
    """换证批次自定义收款账户；缺省字段沿用全局配置。"""

    model_config = ConfigDict(extra="forbid")

    account_name: AccountText
    bank_name: AccountText
    account_number: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{8,40}$")
    ]
    transfer_note: str | None = Field(None, max_length=500)


class BatchCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    direction_code: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)
    ] = "SCSA-T"
    cert_product_id: int | None = Field(
        None, ge=1, description="绑定认证产品（cert_product.id）；空=按深信服处理"
    )
    pass_score: int = Field(600, ge=0, le=5000)
    fee_cents: int = Field(0, ge=0, le=100_000_000)
    notice: str | None = Field(None, max_length=5000)
    wechat_id: str | None = Field(None, max_length=64)
    contact_qq: str | None = Field(None, max_length=32)
    contact_phone: str | None = Field(None, max_length=32)
    contact_email: str | None = Field(None, max_length=128)
    qr_image_url: str | None = Field(None, max_length=512)
    bank_account: BankAccountInput | None = None
    open_at: datetime | None = None
    close_at: datetime | None = None
    status: Literal["draft", "open", "closed"] = "draft"

    @field_validator("close_at")
    @classmethod
    def _check_window(cls, value, info):
        start = info.data.get("open_at")
        if value and start and value <= start:
            raise ValueError("关闭时间必须晚于开放时间")
        return value

    @field_validator("contact_qq")
    @classmethod
    def _check_qq(cls, value):
        return check_qq(value)

    @field_validator("contact_phone")
    @classmethod
    def _check_phone(cls, value):
        return check_contact_phone(value)

    @field_validator("contact_email")
    @classmethod
    def _check_email(cls, value):
        return check_email(value)

    @field_validator("qr_image_url")
    @classmethod
    def _check_qr(cls, value):
        if value and not value.startswith("/api/media/"):
            raise ValueError("二维码必须来自本站上传接口")
        return value


class BatchUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ] | None = None
    direction_code: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16)
    ] | None = None
    cert_product_id: int | None = Field(None, ge=1, description="绑定认证产品（cert_product.id）；null=解绑")
    pass_score: int | None = Field(None, ge=0, le=5000)
    fee_cents: int | None = Field(None, ge=0, le=100_000_000)
    notice: str | None = Field(None, max_length=5000)
    wechat_id: str | None = Field(None, max_length=64)
    contact_qq: str | None = Field(None, max_length=32)
    contact_phone: str | None = Field(None, max_length=32)
    contact_email: str | None = Field(None, max_length=128)
    qr_image_url: str | None = Field(None, max_length=512)
    bank_account: BankAccountInput | None = None
    open_at: datetime | None = None
    close_at: datetime | None = None
    status: Literal["draft", "open", "closed"] | None = None

    @field_validator("contact_qq")
    @classmethod
    def _check_qq(cls, value):
        return check_qq(value)

    @field_validator("contact_phone")
    @classmethod
    def _check_phone(cls, value):
        return check_contact_phone(value)

    @field_validator("contact_email")
    @classmethod
    def _check_email(cls, value):
        return check_email(value)

    @field_validator("qr_image_url")
    @classmethod
    def _check_qr(cls, value):
        if value and not value.startswith("/api/media/"):
            raise ValueError("二维码必须来自本站上传接口")
        return value


class QueryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: int = Field(..., ge=1)
    name: PersonName
    phone: Phone


class OrderInput(QueryInput):
    """建单入参与查询一致：服务端会重新比对名单，不信任前端结果。"""
