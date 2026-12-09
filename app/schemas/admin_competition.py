from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.competition import CompetitionAttachment, CompetitionTrackBrief
from app.schemas.competition_form import FormFieldConfig


class AdminCompetitionTrackInput(BaseModel):
    """赛道输入；更新时携带 id 表示沿用原赛道（保留报名关联）。"""

    id: int | None = Field(None, ge=1)
    name: str = Field(..., min_length=1, max_length=64)
    max_participants: int = Field(0, ge=0)
    sort_order: int = Field(0, ge=0)


class AdminCompetitionCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: str | None = None
    cover_url: str | None = Field(None, max_length=512)
    poster_url: str | None = Field(None, max_length=512)
    start_time: datetime | None = None
    end_time: datetime | None = None
    registration_deadline: datetime | None = None
    is_active: bool = True
    # 详情页展示开关（关闭后小程序不渲染对应区块）
    show_schedule: bool = True
    show_signup: bool = True
    # 「我要换证」入口开关（默认关闭，按赛事开启）
    show_cert_exchange: bool = False
    # 换证登记表链接；空则小程序回退内置默认链接
    cert_exchange_url: str | None = Field(None, max_length=512)
    tracks: list[AdminCompetitionTrackInput] = Field(default_factory=list)
    custom_fields: list[FormFieldConfig] | None = None
    attachments: list[CompetitionAttachment] | None = None
    # 绑定的练习题库（None=不绑定）
    quiz_library_id: int | None = Field(None, ge=1)


class AdminCompetitionUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=128)
    description: str | None = None
    cover_url: str | None = Field(None, max_length=512)
    poster_url: str | None = Field(None, max_length=512)
    start_time: datetime | None = None
    end_time: datetime | None = None
    custom_fields: list[FormFieldConfig] | None = None
    registration_deadline: datetime | None = None
    is_active: bool | None = None
    show_schedule: bool | None = None
    show_signup: bool | None = None
    show_cert_exchange: bool | None = None
    cert_exchange_url: str | None = Field(None, max_length=512)
    tracks: list[AdminCompetitionTrackInput] | None = None
    attachments: list[CompetitionAttachment] | None = None
    # 绑定的练习题库（None=解绑）
    quiz_library_id: int | None = Field(None, ge=1)


class AdminCompetitionListItem(BaseModel):
    id: int
    name: str
    description: str | None = None
    cover_url: str | None = None
    poster_url: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    registration_deadline: datetime | None = None
    is_active: bool
    show_schedule: bool = True
    show_signup: bool = True
    show_cert_exchange: bool = False
    cert_exchange_url: str | None = None
    tracks: list[CompetitionTrackBrief] = Field(default_factory=list)
    total_enrolled: int = 0
    created_at: datetime
    custom_fields: list[dict] | None = None
    attachments: list[CompetitionAttachment] = Field(default_factory=list)
    # 绑定的练习题库（id + 名称供列表展示）
    quiz_library_id: int | None = None
    quiz_library_name: str | None = None


class AdminCompetitionRegistrationItem(BaseModel):
    id: int
    user_id: int
    competition_name: str
    track: str | None = None
    track_id: int | None = None
    school: str
    real_name: str | None = None
    phone: str | None = None
    custom_field_values: dict[str, Any] | None = None
    created_at: datetime | None = None

    model_config = {"from_attributes": True}


class AdminCompetitionSchoolStatItem(BaseModel):
    school: str
    count: int
