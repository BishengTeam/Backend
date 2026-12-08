"""审核服务"""

from datetime import date, datetime, timezone

from sqlalchemy import and_, func, or_, select

from app.adapter.database import get_db_ctx
from app.port.exceptions import BusinessException, ConflictException, NotFoundException
from app.domain.review.src.index import Review
from app.domain.renshe.src.index import RensheAuditLog
from app.domain.user.src.index import AdminUser, User, UserRealname, UserStudent
from app.policy.quiz_scope import current_admin_display_name
from app.domain.order.src.index import Order
from app.schemas.common import PaginatedData
from app.schemas.review import ReviewCreate, ReviewFilter, ReviewResponse
from app.services.review_callbacks import REVIEW_CALLBACKS


# target_type → (model, id_attr_name, status_attr)
TARGET_CONFIG = {
    "identity":   (UserRealname,    "user_id", "status"),
    "student":    (UserStudent,     "user_id", "status"),
    "order":      (Order,           "id",      "status"),
}


class ReviewService:

    @staticmethod
    def _mask_phone(value: str | None) -> str | None:
        """列表默认脱敏口径，与用户管理列表保持一致。"""

        if not value or len(value) < 7:
            return value
        return f"{value[:3]}****{value[-4:]}"

    async def create_review(
        self, reviewer_id: int, data: ReviewCreate
    ) -> ReviewResponse:
        if data.target_type in {"identity", "student"}:
            return await self._create_profile_review(reviewer_id, data)

        # 1. 校验 target 存在性
        config = TARGET_CONFIG.get(data.target_type)
        if config is None:
            raise BusinessException(f"不支持的审核类型: {data.target_type}")

        model, id_attr, _status_attr = config
        async with get_db_ctx() as db:
            target = (await db.execute(
                select(model).where(getattr(model, id_attr) == data.target_id)
            )).scalar_one_or_none()
            if target is None:
                raise NotFoundException(f"{data.target_type} 对象")
            if data.target_type == "order" and target.application_id is not None:
                raise ConflictException("人社订单必须使用专用报名审核和退款流程")

            # 2. 写入 Review 记录
            review = Review(
                target_type=data.target_type,
                target_id=data.target_id,
                reviewer_id=reviewer_id,
                action=data.action,
                comment=data.comment,
            )
            db.add(review)
            await db.flush()
            # Keep the human-resources audit trail beside the legacy generic
            # review row.  Do not copy the free-form comment: it may contain
            # names, phone numbers or identity details and is already stored
            # in the dedicated review table.
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=reviewer_id,
                    action=f"verification.{data.target_type}.{data.action}",
                    object_type=data.target_type,
                    object_id=data.target_id,
                    result="succeeded",
                    summary={
                        "review_id": review.id,
                        "status": target.status,
                        "comment_provided": bool(data.comment),
                    },
                )
            )
            await db.commit()
            await db.refresh(review)
            reviewer_name = current_admin_display_name(reviewer_id)

        # 3. 查回调并执行
        callback = REVIEW_CALLBACKS.get((data.target_type, data.action))
        if callback is not None:
            await callback(data.target_id, data.comment)

        response = ReviewResponse.model_validate(review)
        response.reviewer_name = reviewer_name
        return response

    async def _create_profile_review(
        self, reviewer_id: int, data: ReviewCreate
    ) -> ReviewResponse:
        model, id_attr, _status_attr = TARGET_CONFIG[data.target_type]
        async with get_db_ctx() as db:
            target = (
                await db.execute(
                    select(model)
                    .where(getattr(model, id_attr) == data.target_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if target is None:
                raise NotFoundException(f"{data.target_type} 对象")
            if target.status != "pending":
                raise ConflictException("只有待审核的认证资料可以登记审核结果")

            if data.action == "reject" and target.snapshot:
                for key, value in target.snapshot.items():
                    if (
                        data.target_type == "student"
                        and key == "enrollment_date"
                        and isinstance(value, str)
                    ):
                        value = date.fromisoformat(value)
                    setattr(target, key, value)
                target.snapshot = None

            target.status = "verified" if data.action == "approve" else "rejected"
            if data.action == "approve":
                target.verified_at = datetime.now(timezone.utc).isoformat()
                target.snapshot = None
            else:
                target.verified_at = None
                if data.target_type == "identity":
                    # A rejected identity is not an active reservation.  Keep
                    # the irreversible historical hash, but release the
                    # unique live-identity slot so another account can submit
                    # the same document and this user can correct/re-submit.
                    target.active_id_card_hash = None

            review = Review(
                target_type=data.target_type,
                target_id=data.target_id,
                reviewer_id=reviewer_id,
                action=data.action,
                comment=data.comment,
            )
            db.add(review)
            # The dedicated human-resources audit row must be committed in the
            # same transaction as the profile status transition.  Do not copy
            # the free-form comment: it can contain PII and remains in the
            # review table, while the audit summary is intentionally minimal.
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=reviewer_id,
                    action=f"verification.{data.target_type}.{data.action}",
                    object_type=data.target_type,
                    object_id=data.target_id,
                    result="succeeded",
                    summary={
                        "status": target.status,
                        "comment_provided": bool(data.comment),
                    },
                )
            )
            await db.commit()
            await db.refresh(review)
            reviewer_name = current_admin_display_name(reviewer_id)
            response = ReviewResponse.model_validate(review)
            response.reviewer_name = reviewer_name
            return response

    async def list_reviews(
        self, filters: ReviewFilter | None, page: int, page_size: int
    ) -> PaginatedData[ReviewResponse]:
        async with get_db_ctx() as db:
            base = select(Review)
            if filters:
                if filters.target_type:
                    base = base.where(Review.target_type == filters.target_type)
                if filters.target_id:
                    base = base.where(Review.target_id == filters.target_id)
                if filters.action is not None:
                    base = base.where(Review.action == filters.action)
                if filters.created_at_start is not None:
                    base = base.where(Review.created_at >= filters.created_at_start)
                if filters.created_at_end is not None:
                    base = base.where(Review.created_at <= filters.created_at_end)
                if filters.reviewer_keyword:
                    keyword = f"%{filters.reviewer_keyword.strip()}%"
                    base = base.where(
                        Review.reviewer_id.in_(
                            select(AdminUser.id).where(
                                AdminUser.display_name.ilike(keyword)
                            )
                        )
                    )
                if filters.keyword:
                    keyword = f"%{filters.keyword.strip()}%"
                    user_ids = (
                        select(User.id)
                        .outerjoin(UserRealname, UserRealname.user_id == User.id)
                        .where(
                            or_(
                                User.phone.ilike(keyword),
                                UserRealname.real_name.ilike(keyword),
                            )
                        )
                    )
                    order_ids = select(Order.id).where(
                        Order.out_trade_no.ilike(keyword)
                    )
                    base = base.where(
                        or_(
                            and_(
                                Review.target_type.in_(("identity", "student")),
                                Review.target_id.in_(user_ids),
                            ),
                            and_(
                                Review.target_type == "order",
                                Review.target_id.in_(order_ids),
                            ),
                        )
                    )
            count_stmt = select(func.count()).select_from(base.subquery())
            total = (await db.execute(count_stmt)).scalar() or 0
            stmt = base.order_by(Review.id.desc()).offset(
                (page - 1) * page_size
            ).limit(page_size)
            result = await db.execute(stmt)
            reviews = result.scalars().all()
            reviewer_ids = {review.reviewer_id for review in reviews}
            names: dict[int, str] = {}
            if reviewer_ids:
                rows = (
                    await db.execute(
                        select(AdminUser.id, AdminUser.display_name).where(
                            AdminUser.id.in_(reviewer_ids)
                        )
                    )
                ).all()
                names = {admin_id: display_name for admin_id, display_name in rows}

            # 对象展示名：用户（实名姓名 + 脱敏手机号）/ 订单号，避免列表只有裸 ID
            user_ids = {
                review.target_id
                for review in reviews
                if review.target_type in ("identity", "student")
            }
            order_ids = {
                review.target_id for review in reviews if review.target_type == "order"
            }
            user_labels: dict[int, str] = {}
            if user_ids:
                rows = (
                    await db.execute(
                        select(User.id, User.phone, UserRealname.real_name)
                        .outerjoin(UserRealname, UserRealname.user_id == User.id)
                        .where(User.id.in_(user_ids))
                    )
                ).all()
                for user_id, phone, real_name in rows:
                    parts = [
                        part
                        for part in (real_name, self._mask_phone(phone))
                        if part
                    ]
                    user_labels[user_id] = " ".join(parts) or f"#{user_id}"
            order_labels: dict[int, str] = {}
            if order_ids:
                rows = (
                    await db.execute(
                        select(Order.id, Order.out_trade_no).where(
                            Order.id.in_(order_ids)
                        )
                    )
                ).all()
                order_labels = {
                    order_id: out_trade_no or f"#{order_id}"
                    for order_id, out_trade_no in rows
                }

            items = []
            for review in reviews:
                item = ReviewResponse.model_validate(review)
                item.reviewer_name = names.get(review.reviewer_id)
                if review.target_type == "order":
                    item.target_label = order_labels.get(review.target_id)
                else:
                    item.target_label = user_labels.get(review.target_id)
                items.append(item)
            return PaginatedData[ReviewResponse](
                items=items,
                total=total,
                page=page,
                page_size=page_size,
            )
