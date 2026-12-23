from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class AdminLoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128, repr=False)


class AdminInfo(BaseModel):
    id: int
    username: str
    display_name: str
    role: Literal[
        "super_admin", "quiz_admin", "cert_admin", "course_admin", "teacher", "operations_admin"
    ]
    is_active: bool
    must_change_password: bool
    locked_until: datetime | None = None
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AdminChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128, repr=False)
    new_password: str = Field(..., min_length=12, max_length=128, repr=False)
    confirm_password: str = Field(..., min_length=12, max_length=128, repr=False)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_confirmation(self) -> "AdminChangePasswordRequest":
        if self.new_password != self.confirm_password:
            raise ValueError("两次输入的新密码不一致")
        return self


class AdminReauthRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=128, repr=False)

    model_config = {"extra": "forbid"}


class AdminReauthResponse(BaseModel):
    reauth_token: str = Field(..., repr=False)
    expires_in: int = 600

class DashboardTrendPoint(BaseModel):
    """看板趋势图单点"""
    date: str
    value: int


class DashboardPieItem(BaseModel):
    """看板饼图单项"""
    name: str | None = None
    value: int


class DashboardResponse(BaseModel):
    """管理后台数据看板响应"""
    total_users: int
    total_orders: int
    recent_orders_30d: int
    paid_orders: int
    refunded_orders: int = 0
    revenue_fen: int
    recent_revenue_30d_fen: int
    conversion_rate: float
    # 支付质量
    payment_success_rate: float = 0
    # AI 客服
    ai_conversations_total: int = 0
    ai_conversations_30d: int = 0
    tickets_total: int = 0
    tickets_waiting_manual: int = 0
    manual_transfer_rate: float = 0
    # Quiz
    quiz_questions_total: int = 0
    quiz_questions_inventory_total: int = 0
    quiz_questions_practicable_total: int = 0
    quiz_libraries_total: int = 0
    quiz_attempts_today: int = 0
    quiz_attempts_30d: int = 0
    # Certification
    h3c_pending_review: int = 0
    h3c_approved: int = 0
    nisp_pending_review: int = 0
    nisp_approved: int = 0
    # Course
    courses_total: int = 0
    # Competition
    competitions_active: int = 0
    competition_registrations: int = 0
    # Classroom
    classrooms_active: int = 0
    # Trends & distributions
    revenue_trend: list[DashboardTrendPoint] = Field(default_factory=list)
    user_trend: list[DashboardTrendPoint] = Field(default_factory=list)
    quiz_trend: list[DashboardTrendPoint] = Field(default_factory=list)
    order_type_distribution: list[DashboardPieItem] = Field(default_factory=list)
    cert_status: dict[str, dict[str, int]] = Field(default_factory=dict)

    model_config = {"from_attributes": True}


class AdminLoginResponse(BaseModel):
    access_token: str = Field(..., repr=False)
    expires_in: int
    admin: AdminInfo
    # Deliberately required: omitting the role-derived permission set must
    # fail response construction instead of silently granting legacy defaults.
    permissions: list[str]
    quiz_library_scope: Literal["all", "independent", "course", "none"] = "all"
    session_mode: Literal["normal", "restricted"]
    must_change_password: bool


class AdminMeResponse(BaseModel):
    admin: AdminInfo
    permissions: list[str]
    # 题库数据范围：all / independent / course / none（前端据此隐藏跨库页面）
    quiz_library_scope: Literal["all", "independent", "course", "none"] = "all"
    session_mode: Literal["normal", "restricted"]
    must_change_password: bool


# ── User management ──


class AdminUserFilter(BaseModel):
    user_id: int | None = None
    openid: str | None = None
    phone: str | None = None
    created_at_start: datetime | None = None
    created_at_end: datetime | None = None
    identity_status: str | None = None
    student_status: str | None = None
    review_status: Literal["pending", "approved", "rejected"] | None = None


class AdminUserListItem(BaseModel):
    id: int
    openid: str
    phone: str | None = Field(None, description="手机号（管理端明文显示）")
    nickname: str | None = None
    is_active: bool
    created_at: datetime
    identity_status: str | None = None
    student_status: str | None = None

    model_config = {"from_attributes": True}


class AdminUserReviewSummaryItem(BaseModel):
    user_id: int
    openid: str
    phone: str | None = None
    is_active: bool
    created_at: datetime
    identity_status: str | None = None
    student_status: str | None = None
    identity_updated_at: datetime | None = None
    student_updated_at: datetime | None = None
    latest_review_at: datetime


class AdminUserReviewSummary(BaseModel):
    identity_pending_count: int
    student_pending_count: int
    latest_pending: list[AdminUserReviewSummaryItem]

class AdminUserStatusToggle(BaseModel):
    is_active: bool


class AdminPointsAdjust(BaseModel):
    """手工调分：正数发放、负数扣减；扣减不允许扣至负余额（防误操作）。

    缴费返积分退款追扣场景的负余额由系统自动处理，不走此入口。
    """

    amount: int = Field(..., description="调整积分，正数发放、负数扣减，不能为 0")
    reason: str = Field(..., min_length=2, max_length=200, description="调整原因，写入积分流水")


class AdminPointsAdjustResponse(BaseModel):
    balance: int = Field(..., description="调整后积分余额")


class AdminProfileUpdate(BaseModel):
    """管理端只可编辑非认证基础资料。

    实名和学生资料必须由用户提交，再通过专用人工审核接口处理；这里显式
    禁止额外字段，避免旧客户端绕过资料锁和审核状态机。
    """

    nickname: str | None = Field(None, max_length=64, description="昵称")
    email: str | None = Field(None, max_length=128, description="邮箱")
    phone: str | None = Field(None, min_length=11, max_length=11, description="手机号")
    province: str | None = Field(None, max_length=32, description="省份")
    city: str | None = Field(None, max_length=32, description="城市")
    address: str | None = Field(None, max_length=256, description="详细地址")

    model_config = {"extra": "forbid"}


class AdminIdentityReview(BaseModel):
    status: Literal["verified", "rejected"] = Field(
        ..., description="审核结果: verified / rejected"
    )
    comment: str | None = Field(None, max_length=256, description="审核备注")


class AdminOrderReview(BaseModel):
    action: Literal["approve", "reject_registration", "reject_and_refund"] = Field(
        ..., description="审核动作: approve / reject_registration / reject_and_refund"
    )
    comment: str | None = Field(None, max_length=256, description="审核备注（驳回时必填）")


class AdminUserOrderBrief(BaseModel):
    """管理端用户订单摘要（用户详情页子资源）"""
    id: int
    order_kind: str
    product_type: str
    out_trade_no: str | None = None
    candidate_name: str | None = None
    price: int
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class AdminConversationMessage(BaseModel):
    """单条对话消息（user / assistant 原文）"""
    role: str
    content: str


class AdminUserConversationBrief(BaseModel):
    """管理端用户对话摘要（用户详情页子资源）

    messages 为该会话的完整多轮问答原文（按时间顺序），供管理员排查
    用户与 AI 的对话内容；message_count 为消息条数，便于前端展示轮数。
    """
    id: int
    session_id: str
    backend_type: str
    message_count: int = 0
    messages: list[AdminConversationMessage] = Field(default_factory=list)
    created_at: datetime

    model_config = {"from_attributes": True}


class AdminBatchDeleteRequest(BaseModel):
    ids: list[int] = Field(..., min_length=1)
