from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ReviewCreate(BaseModel):
    target_type: Literal["identity", "student", "order"] = Field(
        ..., description="审核对象类型"
    )
    target_id: int = Field(..., ge=1, description="审核对象 ID（user_id 或 order_id）")
    action: Literal["approve", "reject"] = Field(
        ..., description="审核动作"
    )
    comment: str | None = Field(None, max_length=1024, description="审核备注 / 驳回理由")

    @model_validator(mode="after")
    def require_rejection_comment(self) -> "ReviewCreate":
        if self.action == "reject" and (not self.comment or not self.comment.strip()):
            raise ValueError("驳回必须填写原因")
        if self.comment is not None:
            self.comment = self.comment.strip() or None
        return self


class ReviewResponse(BaseModel):
    id: int
    target_type: str
    target_id: int
    reviewer_id: int
    reviewer_name: str | None = None
    action: str
    comment: str | None
    created_at: datetime
# 审核对象的人话标识：用户为手机号+实名姓名（管理端明文），订单为订单号
    target_label: str | None = None

    model_config = {"from_attributes": True}


class ReviewFilter(BaseModel):
    target_type: str | None = Field(None, description="按审核对象类型筛选")
    target_id: int | None = Field(None, ge=1, description="按审核对象 ID 筛选")
    action: Literal["approve", "reject"] | None = Field(None, description="按审核结果筛选")
    reviewer_keyword: str | None = Field(None, max_length=64, description="审核人姓名关键词")
    created_at_start: datetime | None = Field(None, description="审核时间起")
    created_at_end: datetime | None = Field(None, description="审核时间止")
    keyword: str | None = Field(None, max_length=64, description="对象关键词：手机号 / 姓名 / 订单号")
