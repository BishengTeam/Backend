from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


# ── 用户端（小程序） ──────────────────────────────────────────

class CompetitionAttachment(BaseModel):
    """在线查阅附件（PDF 转页图，仅可见不可下载）"""

    title: str
    pages: list[str] = Field(default_factory=list)


class CompetitionTrackBrief(BaseModel):
    """赛道（含报名余量）"""

    id: int
    name: str
    max_participants: int
    enrolled: int
    remaining: int | None = None  # None = 不限
    sort_order: int


class CompetitionListItem(BaseModel):
    """赛事列表项（小程序 + 管理端共用）"""

    id: int
    name: str
    description: str | None = None
    cover_url: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    registration_deadline: datetime | None = None
    is_active: bool = True
    # 详情页展示开关（关闭后小程序不渲染对应区块）
    show_schedule: bool = True
    show_signup: bool = True
    # 「我要换证」入口开关（开启后详情页展示外部换证登记表入口）
    show_cert_exchange: bool = False
    # 换证登记表链接；空则小程序回退内置默认链接
    cert_exchange_url: str | None = None
    tracks: list[CompetitionTrackBrief] = Field(default_factory=list)
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
    custom_fields: list[dict] | None = None


class CompetitionQuizLibraryBrief(BaseModel):
    """赛事绑定的练习题库（详情页底部练习入口）"""

    id: int
    name: str
    cover_url: str | None = None
    access_mode: str = "free"
    vendor_tag: str = "none"


class CompetitionDetail(BaseModel):
    """赛事详情（小程序详情页专用，列表接口不携带附件页图）"""

    id: int
    name: str
    description: str | None = None
    cover_url: str | None = None
    poster_url: str | None = None
    start_time: datetime | None = None
    end_time: datetime | None = None
    registration_deadline: datetime | None = None
    is_active: bool = True
    # 详情页展示开关（关闭后小程序不渲染对应区块）
    show_schedule: bool = True
    show_signup: bool = True
    # 「我要换证」入口开关（开启后详情页展示外部换证登记表入口）
    show_cert_exchange: bool = False
    # 换证登记表链接；空则小程序回退内置默认链接
    cert_exchange_url: str | None = None
    custom_fields: list[dict] | None = None
    attachments: list[CompetitionAttachment] = Field(default_factory=list)
    tracks: list[CompetitionTrackBrief] = Field(default_factory=list)
    # 绑定的练习题库（仅已发布且开启 V2 用户入口的题库透出）
    quiz_library: CompetitionQuizLibraryBrief | None = None
    created_at: datetime


class CompetitionSignupRequest(BaseModel):
    track_id: int = Field(..., ge=1, description="赛道 ID")
    school: str = Field(..., min_length=1, max_length=128, description="学校")
    real_name: str = Field(..., min_length=1, max_length=64, description="真实姓名")
    phone: str = Field(..., min_length=1, max_length=20, description="联系电话")
    custom_field_values: dict | None = Field(None, description="自定义字段值")


class CompetitionRegistrationUpdateRequest(BaseModel):
    """用户修改自己的竞赛报名（报名截止前）"""

    school: str = Field(..., min_length=1, max_length=128, description="学校")
    real_name: str = Field(..., min_length=1, max_length=64, description="真实姓名")
    phone: str = Field(..., min_length=1, max_length=20, description="联系电话")
    custom_field_values: dict | None = Field(None, description="自定义字段值")


class CompetitionMyRegistrationItem(BaseModel):
    """我的竞赛报名（含赛事表单配置与可编辑状态）"""

    id: int
    competition_id: int | None = None
    competition_name: str
    track_id: int | None = None
    track: str | None = None
    school: str
    real_name: str | None = None
    phone: str | None = None
    custom_field_values: dict | None = None
    registration_deadline: datetime | None = None
    end_time: datetime | None = None
    custom_fields: list[dict] | None = None
    editable: bool = False
    created_at: datetime | None = None


class CompetitionRegResponse(BaseModel):
    id: int
    competition_name: str
    school: str
    track: str | None = None
    real_name: str | None = None
    phone: str | None = None
    custom_field_values: dict | None = None
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)
