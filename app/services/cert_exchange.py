"""AI 安全竞赛换证中心。

业务链路：批次 → 成绩名单 → 姓名/手机号比对 → 达标后建对公转账订单。

约定（2026-12-07 定案）：
- 不强制实名，但必须是小程序登录用户；
- 不收集换证材料，材料线下由客服收；
- 换证订单复用 ``order`` 表（``business_type=cert_exchange``），
  因此不经过 ``OrderService.create_order`` 的实名/价格/认证产品耦合；
- 成绩表只有三列：姓名、手机号、成绩。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from io import BytesIO
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from sqlalchemy import delete, func, select

from app.adapter.database import get_db_ctx
from app.domain.certification.src.model.competition import Competition
from app.domain.order.src.index import Order, apply_order_status_transition
from app.models.cert_exchange import (
    CertExchangeBatch,
    CertExchangeCandidate,
    CertExchangeQueryLog,
)
from app.models.cert_product import CertProduct
from app.port.exceptions import BusinessException, NotFoundException
from app.schemas.cert_exchange import BatchCreateInput, BatchUpdateInput, QueryInput
from app.services.offline_payment import OfflinePaymentService
from app.utils.payment import generate_out_trade_no
from app.utils.pii import lookup_hash
from app.utils.validators import validate_id_card

BUSINESS_TYPE = "cert_exchange"
ACTIVE_ORDER_STATUSES = ("pending", "paid", "completed")
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 20000

_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
_HEADER_ALIASES = {
    "score": ("竞赛分数", "成绩", "分数", "得分", "竞赛成绩"),
    "name": ("姓名", "名字", "学生姓名", "考生姓名"),
    "phone": ("联系方式", "手机号", "手机号码", "手机", "电话", "联系电话"),
    "qq": ("常用QQ号", "QQ号", "QQ"),
    "id_card": ("身份证号", "身份证号码", "身份证"),
    "school": ("学校", "院校", "就读学校", "所在学校"),
}
REQUIRED_COLUMNS = ("name", "phone", "score")
COLUMN_LABELS = {
    "name": "姓名",
    "phone": "联系方式",
    "score": "竞赛分数",
    "qq": "常用QQ号",
    "id_card": "身份证号",
    "school": "学校",
}


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def normalize_name(value: object) -> str:
    text = str(value or "").strip()
    # 表格里常见全角空格与内部空格（"张 三"），统一去掉内部空白再比对。
    return re.sub(r"\s+", "", text)


def normalize_phone(value: object) -> str:
    text = str(value or "").strip().replace(" ", "").replace("-", "")
    if text.startswith("+86"):
        text = text[3:]
    elif text.startswith("86") and len(text) == 13:
        text = text[2:]
    return text


def normalize_text(value: object) -> str | None:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text or None


def normalize_id_card(value: object) -> str | None:
    text = re.sub(r"\s+", "", str(value or "").strip()).upper()
    return text or None


def parse_score(value: object) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return None
        return int(number) if number.is_integer() else None


def _find_columns(header_row: tuple) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for index, cell in enumerate(header_row):
        label = re.sub(r"\s+", "", str(cell or "")).lower()
        for key, aliases in _HEADER_ALIASES.items():
            if key not in mapping and label in {alias.lower() for alias in aliases}:
                mapping[key] = index
    return mapping


def parse_candidate_sheet(content: bytes) -> list[dict]:
    """解析学生填报表（后台导入表）。

    列：竞赛分数 / 姓名 / 联系方式 / 常用QQ号 / 身份证号 / 学校。
    姓名、联系方式、竞赛分数三列必需；QQ、身份证、学校存在时才校验。
    逐行返回结果但不写库，``status`` 为 ok / error，调用方据此决定是否导入。
    """

    if len(content) > MAX_IMPORT_BYTES:
        raise BusinessException("成绩表超过 5MB，请拆分后再上传")
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl 抛出多种解析异常
        raise BusinessException("成绩表无法解析，请上传 xlsx 文件") from exc
    try:
        worksheet = workbook.worksheets[0]
        rows = worksheet.iter_rows(values_only=True)
        header = next(rows, None)
        if header is None:
            raise BusinessException("成绩表是空的")
        columns = _find_columns(header)
        missing = [key for key in REQUIRED_COLUMNS if key not in columns]
        if missing:
            raise BusinessException(
                "成绩表缺少列：" + "、".join(COLUMN_LABELS[key] for key in missing)
            )

        parsed: list[dict] = []
        seen_phones: dict[str, int] = {}
        for offset, row in enumerate(rows, start=2):
            if offset - 1 > MAX_IMPORT_ROWS:
                raise BusinessException(f"成绩表超过 {MAX_IMPORT_ROWS} 行，请拆分后再上传")
            cells = tuple(row)
            if not any(str(cell or "").strip() for cell in cells):
                continue

            def get(key: str):
                index = columns.get(key)
                if index is None or index >= len(cells):
                    return None
                return cells[index]

            name = normalize_name(get("name"))
            phone = normalize_phone(get("phone"))
            score = parse_score(get("score"))
            qq = normalize_text(get("qq"))
            id_card = normalize_id_card(get("id_card"))
            school = normalize_text(get("school"))

            message = ""
            if not name:
                message = "姓名为空"
            elif not phone:
                message = "联系方式为空"
            elif not _PHONE_RE.match(phone):
                message = "联系方式不是有效的手机号"
            elif score is None:
                message = "竞赛分数必须是整数"
            elif score < 0 or score > 100000:
                message = "竞赛分数超出合理范围"
            elif id_card is not None and validate_id_card(id_card):
                message = "身份证号格式不正确"
            elif phone in seen_phones:
                message = f"联系方式与第 {seen_phones[phone]} 行重复"
            if not message:
                seen_phones[phone] = offset
            parsed.append(
                {
                    "row": offset,
                    "name": name,
                    "phone": phone,
                    "score": score,
                    "qq": qq,
                    "id_card": id_card,
                    "school": school,
                    "status": "error" if message else "ok",
                    "message": message,
                }
            )
        if not parsed:
            raise BusinessException("成绩表没有数据行")
        return parsed
    finally:
        workbook.close()


class CertExchangeService:
    # ── 小程序端 ────────────────────────────────────────────────────────────
    @staticmethod
    def public_batch(
        batch: CertExchangeBatch, *, competition_title: str | None = None
    ) -> dict:
        return {
            "id": batch.id,
            "title": batch.title,
            "competition_id": batch.competition_id,
            "competition_title": competition_title,
            "direction_code": batch.direction_code,
            "pass_score": batch.pass_score,
            "fee_cents": batch.fee_cents,
            "fee_yuan": f"{batch.fee_cents / 100:.2f}",
            "notice": batch.notice or "",
            "wechat_id": batch.wechat_id or "",
            "contact_qq": batch.contact_qq or "",
            "contact_phone": batch.contact_phone or "",
            "contact_email": batch.contact_email or "",
            "qr_image_url": batch.qr_image_url or "",
            "cover_url": batch.cover_url or "",
            "status": batch.status,
            "open_at": batch.open_at,
            "close_at": batch.close_at,
            "is_open": CertExchangeService._is_open(batch),
        }

    @staticmethod
    def _is_open(batch: CertExchangeBatch) -> bool:
        if batch.status != "open":
            return False
        current = now()
        start = aware(batch.open_at)
        end = aware(batch.close_at)
        if start and current < start:
            return False
        if end and current >= end:
            return False
        return True

    @staticmethod
    def _assert_queryable(batch: CertExchangeBatch) -> None:
        if batch.deleted_at is not None:
            raise BusinessException("该批次已删除")
        if batch.status == "archived":
            raise BusinessException("该批次已归档")
        if batch.status == "draft":
            raise BusinessException("换证通道尚未开放")
        start = aware(batch.open_at)
        if start and now() < start:
            raise BusinessException("换证通道尚未开放")

    @staticmethod
    async def _competition_title(db, competition_id: int | None) -> str | None:
        if not competition_id:
            return None
        competition = await db.get(Competition, competition_id)
        return competition.name if competition else None

    async def current_batch(self, competition_id: int | None = None) -> dict | None:
        async with get_db_ctx() as db:
            if competition_id is not None:
                # 竞赛详情页按「对应竞赛」取批次：不再校验开放状态（是否展示由后台赛事开关决定），
                # 只要批次未归档、未删除就返回，供「我要换证」未配置外链时跳转。
                batch = await db.scalar(
                    select(CertExchangeBatch)
                    .where(
                        CertExchangeBatch.competition_id == competition_id,
                        CertExchangeBatch.status != "archived",
                        CertExchangeBatch.deleted_at.is_(None),
                    )
                    .order_by(CertExchangeBatch.id.desc())
                    .limit(1)
                )
                if batch is None:
                    return None
                return self.public_batch(
                    batch,
                    competition_title=await self._competition_title(db, competition_id),
                )
            batch = await db.scalar(
                select(CertExchangeBatch)
                .where(
                    CertExchangeBatch.status == "open",
                    CertExchangeBatch.deleted_at.is_(None),
                )
                .order_by(CertExchangeBatch.id.desc())
                .limit(1)
            )
            if batch is None or not self._is_open(batch):
                return None
            return self.public_batch(
                batch,
                competition_title=await self._competition_title(db, batch.competition_id),
            )

    async def get_batch(self, batch_id: int) -> dict:
        async with get_db_ctx() as db:
            batch = await db.get(CertExchangeBatch, batch_id)
            if batch is None or batch.status == "archived" or batch.deleted_at is not None:
                raise NotFoundException("换证批次")
            return self.public_batch(
                batch,
                competition_title=await self._competition_title(db, batch.competition_id),
            )

    async def query(
        self,
        user_id: int,
        data: QueryInput,
        *,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> dict:
        name = normalize_name(data.name)
        phone = normalize_phone(data.phone)
        if not name:
            raise BusinessException("请输入姓名")
        if not _PHONE_RE.match(phone):
            raise BusinessException("手机号格式不正确")

        async with get_db_ctx() as db:
            async with db.begin():
                batch = await db.get(CertExchangeBatch, data.batch_id)
                if batch is None:
                    raise NotFoundException("换证批次")
                self._assert_queryable(batch)
                candidate = await db.scalar(
                    select(CertExchangeCandidate).where(
                        CertExchangeCandidate.batch_id == batch.id,
                        CertExchangeCandidate.phone == phone,
                        CertExchangeCandidate.name == name,
                    )
                )
                db.add(
                    CertExchangeQueryLog(
                        user_id=user_id,
                        batch_id=batch.id,
                        candidate_id=candidate.id if candidate else None,
                        name_hash=lookup_hash("cert_exchange_name", name),
                        phone_hash=lookup_hash("cert_exchange_phone", phone),
                        matched=candidate is not None,
                        result_score=candidate.score if candidate else None,
                        ip=(ip or "")[:64] or None,
                        user_agent=(user_agent or "")[:512] or None,
                    )
                )
                order = await self._active_order(db, user_id, batch.id)
                payload = {
                    "matched": candidate is not None,
                    "score": candidate.score if candidate else None,
                    "passed": bool(
                        candidate and candidate.score >= batch.pass_score
                    ),
                    "batch": self.public_batch(batch),
                    "order": self._order_summary(order) if order else None,
                }
                return payload

    async def create_order(self, user_id: int, data: QueryInput) -> dict:
        name = normalize_name(data.name)
        phone = normalize_phone(data.phone)
        if not name or not _PHONE_RE.match(phone):
            raise BusinessException("姓名或手机号格式不正确")

        async with get_db_ctx() as db:
            async with db.begin():
                batch = await db.get(CertExchangeBatch, data.batch_id)
                if batch is None:
                    raise NotFoundException("换证批次")
                if not self._is_open(batch):
                    raise BusinessException("换证通道未开放或已结束")

                candidate = await db.scalar(
                    select(CertExchangeCandidate).where(
                        CertExchangeCandidate.batch_id == batch.id,
                        CertExchangeCandidate.phone == phone,
                        CertExchangeCandidate.name == name,
                    )
                )
                if candidate is None:
                    raise BusinessException("未查询到匹配的成绩记录，请核对姓名与手机号")
                if candidate.score < batch.pass_score:
                    raise BusinessException("成绩未达到换证分数线")

                existing = await self._active_order(db, user_id, batch.id)
                if existing is not None:
                    return self._order_summary(existing)

                # 批次绑定的认证产品决定订单归属厂商（收款/退款审核权限）
                product = (
                    await db.get(CertProduct, batch.cert_product_id)
                    if batch.cert_product_id
                    else None
                )
                order = Order(
                    user_id=user_id,
                    order_kind="certification",
                    product_type=batch.direction_code,
                    plan_id=None,
                    candidate_name=candidate.name,
                    candidate_phone=candidate.phone,
                    price=batch.fee_cents,
                    status="pending",
                    out_trade_no=generate_out_trade_no("CEX"),
                    extra_data={
                        "business_type": BUSINESS_TYPE,
                        "batch_id": batch.id,
                        "batch_title": batch.title,
                        "candidate_id": candidate.id,
                        "score_snapshot": candidate.score,
                        "pass_score_snapshot": batch.pass_score,
                        "vendor": product.type if product else "sangfor",
                        "cert_product_id": product.id if product else None,
                        "cert_product_name": product.chinese_name if product else None,
                    },
                )
                db.add(order)
                await db.flush()
                await OfflinePaymentService.initialize(
                    db, order, account_override=batch.bank_account
                )
                if order.price == 0:
                    apply_order_status_transition(order, "paid")
                    order.paid_at = now()
                    order.expires_at = None
                await db.flush()
                await db.refresh(order)
                return self._order_summary(order)

    @staticmethod
    def _order_summary(order: Order) -> dict:
        return {
            "id": order.id,
            "status": order.status,
            "price_cents": order.price,
            "price_yuan": f"{order.price / 100:.2f}",
            "payment_channel": order.payment_channel,
            "offline_status": order.offline_status,
            "created_at": order.created_at,
        }

    @staticmethod
    async def _active_order(db, user_id: int, batch_id: int) -> Order | None:
        return await db.scalar(
            select(Order)
            .where(
                Order.user_id == user_id,
                Order.status.in_(ACTIVE_ORDER_STATUSES),
                Order.extra_data["business_type"].as_string() == BUSINESS_TYPE,
                Order.extra_data["batch_id"].as_integer() == batch_id,
            )
            .order_by(Order.id.desc())
            .limit(1)
        )

    # ── 管理端：批次 ────────────────────────────────────────────────────────
    async def admin_batches(self) -> list[dict]:
        async with get_db_ctx() as db:
            batches = list(
                (
                    await db.scalars(
                        select(CertExchangeBatch)
                        .where(
                            CertExchangeBatch.status != "archived",
                            CertExchangeBatch.deleted_at.is_(None),
                        )
                        .order_by(CertExchangeBatch.id.desc())
                    )
                ).all()
            )
            if not batches:
                return []
            ids = [batch.id for batch in batches]
            candidate_counts = dict(
                (
                    await db.execute(
                        select(CertExchangeCandidate.batch_id, func.count())
                        .where(CertExchangeCandidate.batch_id.in_(ids))
                        .group_by(CertExchangeCandidate.batch_id)
                    )
                ).all()
            )
            query_counts = dict(
                (
                    await db.execute(
                        select(CertExchangeQueryLog.batch_id, func.count())
                        .where(CertExchangeQueryLog.batch_id.in_(ids))
                        .group_by(CertExchangeQueryLog.batch_id)
                    )
                ).all()
            )
            orders = list(
                (
                    await db.scalars(
                        select(Order).where(
                            Order.extra_data["business_type"].as_string() == BUSINESS_TYPE,
                            Order.extra_data["batch_id"].as_integer().in_(ids),
                        )
                    )
                ).all()
            )
            order_counts: dict[int, int] = {}
            paid_counts: dict[int, int] = {}
            for order in orders:
                batch_id = int((order.extra_data or {}).get("batch_id") or 0)
                order_counts[batch_id] = order_counts.get(batch_id, 0) + 1
                if order.status in ("paid", "completed"):
                    paid_counts[batch_id] = paid_counts.get(batch_id, 0) + 1
            product_ids = {
                batch.cert_product_id for batch in batches if batch.cert_product_id
            }
            products = (
                {
                    product.id: product
                    for product in (
                        await db.scalars(
                            select(CertProduct).where(CertProduct.id.in_(product_ids))
                        )
                    ).all()
                }
                if product_ids
                else {}
            )

            def _product_fields(batch: CertExchangeBatch) -> dict:
                product = products.get(batch.cert_product_id) if batch.cert_product_id else None
                return {
                    "cert_product_id": batch.cert_product_id,
                    "cert_product_name": product.chinese_name if product else None,
                    "vendor": product.type if product else "sangfor",
                }

            competition_ids = {
                batch.competition_id for batch in batches if batch.competition_id
            }
            competitions = (
                {
                    competition.id: competition
                    for competition in (
                        await db.scalars(
                            select(Competition).where(
                                Competition.id.in_(competition_ids)
                            )
                        )
                    ).all()
                }
                if competition_ids
                else {}
            )

            return [
                {
                    **self.public_batch(batch),
                    **_product_fields(batch),
                    "competition_title": (
                        competitions[batch.competition_id].name
                        if batch.competition_id in competitions
                        else None
                    ),
                    "bank_account": batch.bank_account,
                    "candidate_count": candidate_counts.get(batch.id, 0),
                    "query_count": query_counts.get(batch.id, 0),
                    "order_count": order_counts.get(batch.id, 0),
                    "paid_count": paid_counts.get(batch.id, 0),
                    "created_at": batch.created_at,
                    "updated_at": batch.updated_at,
                }
                for batch in batches
            ]

    @staticmethod
    async def _require_product(db, cert_product_id: int) -> None:
        product = await db.get(CertProduct, cert_product_id)
        if product is None or getattr(product, "deleted_at", None) is not None:
            raise NotFoundException("认证产品")

    @staticmethod
    async def _require_competition(db, competition_id: int) -> None:
        if await db.get(Competition, competition_id) is None:
            raise NotFoundException("竞赛")

    async def admin_create_batch(self, data: BatchCreateInput, admin_id: int) -> dict:
        async with get_db_ctx() as db:
            async with db.begin():
                if data.cert_product_id is not None:
                    await self._require_product(db, data.cert_product_id)
                if data.competition_id is not None:
                    await self._require_competition(db, data.competition_id)
                batch = CertExchangeBatch(
                    **_batch_fields(data, partial=False), created_by=admin_id
                )
                db.add(batch)
                await db.flush()
                await db.refresh(batch)
                return self.public_batch(
                    batch,
                    competition_title=await self._competition_title(
                        db, batch.competition_id
                    ),
                )

    async def admin_update_batch(
        self, batch_id: int, data: BatchUpdateInput
    ) -> dict:
        async with get_db_ctx() as db:
            async with db.begin():
                batch = await db.get(CertExchangeBatch, batch_id)
                if batch is None:
                    raise NotFoundException("换证批次")
                payload = _batch_fields(data, partial=True)
                if payload.get("cert_product_id") is not None:
                    await self._require_product(db, payload["cert_product_id"])
                if payload.get("competition_id") is not None:
                    await self._require_competition(db, payload["competition_id"])
                for key, value in payload.items():
                    setattr(batch, key, value)
                start = aware(batch.open_at)
                end = aware(batch.close_at)
                if start and end and end <= start:
                    raise BusinessException("关闭时间必须晚于开放时间")
                await db.flush()
                await db.refresh(batch)
                return self.public_batch(
                    batch,
                    competition_title=await self._competition_title(
                        db, batch.competition_id
                    ),
                )

    async def admin_archive_batch(self, batch_id: int) -> dict:
        """归档批次：从小程序与批次列表收起，进入回收站的「已归档」页签。"""

        async with get_db_ctx() as db:
            async with db.begin():
                batch = await db.get(CertExchangeBatch, batch_id)
                if batch is None or batch.deleted_at is not None:
                    raise NotFoundException("换证批次")
                batch.status = "archived"
                await db.flush()
                await db.refresh(batch)
                return self.public_batch(
                    batch,
                    competition_title=await self._competition_title(
                        db, batch.competition_id
                    ),
                )

    # ── 管理端：名单 ────────────────────────────────────────────────────────
    async def admin_preview_import(
        self, batch_id: int, content: bytes, *, mode: str = "append"
    ) -> dict:
        if mode not in {"append", "replace"}:
            raise BusinessException("导入模式不正确")
        rows = parse_candidate_sheet(content)
        async with get_db_ctx() as db:
            batch = await db.get(CertExchangeBatch, batch_id)
            if batch is None:
                raise NotFoundException("换证批次")
            existing: set[str] = set()
            if mode == "append":
                existing = set(
                    (
                        await db.scalars(
                            select(CertExchangeCandidate.phone).where(
                                CertExchangeCandidate.batch_id == batch_id
                            )
                        )
                    ).all()
                )
        for row in rows:
            if row["status"] == "ok" and row["phone"] in existing:
                row["status"] = "error"
                row["message"] = "该手机号已在本批次名单中"
        errors = [row for row in rows if row["status"] != "ok"]
        return {
            "rows": rows[:200],
            "total": len(rows),
            "valid": len(rows) - len(errors),
            "invalid": len(errors),
            "first_error": errors[0] if errors else None,
        }

    async def admin_import(
        self, batch_id: int, content: bytes, *, mode: str, admin_id: int
    ) -> dict:
        if mode not in {"append", "replace"}:
            raise BusinessException("导入模式不正确")
        rows = parse_candidate_sheet(content)
        errors = [row for row in rows if row["status"] != "ok"]
        if errors:
            first = errors[0]
            raise BusinessException(
                f"第 {first['row']} 行{first['message']}，共 {len(errors)} 行不合法，请修正后重试"
            )
        import_id = uuid4().hex
        async with get_db_ctx() as db:
            async with db.begin():
                batch = await db.get(CertExchangeBatch, batch_id)
                if batch is None:
                    raise NotFoundException("换证批次")
                existing = set(
                    (
                        await db.scalars(
                            select(CertExchangeCandidate.phone).where(
                                CertExchangeCandidate.batch_id == batch_id
                            )
                        )
                    ).all()
                )
                if mode == "append":
                    duplicated = [row for row in rows if row["phone"] in existing]
                    if duplicated:
                        raise BusinessException(
                            f"第 {duplicated[0]['row']} 行手机号已存在，共 {len(duplicated)} 行重复"
                        )
                else:
                    await db.execute(
                        delete(CertExchangeCandidate).where(
                            CertExchangeCandidate.batch_id == batch_id
                        )
                    )
                db.add_all(
                    [
                        CertExchangeCandidate(
                            batch_id=batch_id,
                            name=row["name"],
                            phone=row["phone"],
                            score=row["score"],
                            qq=row["qq"],
                            id_card=row["id_card"],
                            school=row["school"],
                            import_id=import_id,
                            source_row=row["row"],
                        )
                        for row in rows
                    ]
                )
        return {
            "imported": len(rows),
            "mode": mode,
            "import_id": import_id,
            "operator": admin_id,
        }

    async def admin_candidates(
        self, batch_id: int, *, keyword: str | None, page: int, page_size: int
    ) -> dict:
        async with get_db_ctx() as db:
            query = select(CertExchangeCandidate).where(
                CertExchangeCandidate.batch_id == batch_id
            )
            if keyword:
                like = f"%{keyword.strip()}%"
                query = query.where(
                    CertExchangeCandidate.name.ilike(like)
                    | CertExchangeCandidate.phone.ilike(like)
                )
            total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
            rows = list(
                (
                    await db.scalars(
                        query.order_by(CertExchangeCandidate.score.desc(), CertExchangeCandidate.id)
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                ).all()
            )
            return {
                "items": [
                    {
                        "id": row.id,
                        "name": row.name,
                        "phone": row.phone,
                        "score": row.score,
                        "qq": row.qq or "",
                        "id_card": row.id_card or "",
                        "school": row.school or "",
                        "source_row": row.source_row,
                        "created_at": row.created_at,
                    }
                    for row in rows
                ],
                "total": total,
                "page": page,
                "page_size": page_size,
            }

    @staticmethod
    async def _ordered_candidate_ids(db, batch_id: int) -> set[int]:
        """已建换证订单（待支付/已支付/已完成）的名单 id，禁止从名单里删掉。"""

        rows = await db.execute(
            select(Order.extra_data["candidate_id"].as_integer()).where(
                Order.status.in_(ACTIVE_ORDER_STATUSES),
                Order.extra_data["business_type"].as_string() == BUSINESS_TYPE,
                Order.extra_data["batch_id"].as_integer() == batch_id,
            )
        )
        return {value for (value,) in rows.all() if value}

    async def admin_delete_candidate(self, batch_id: int, candidate_id: int) -> dict:
        async with get_db_ctx() as db:
            async with db.begin():
                candidate = await db.get(CertExchangeCandidate, candidate_id)
                if candidate is None or candidate.batch_id != batch_id:
                    raise NotFoundException("成绩名单")
                if candidate_id in await self._ordered_candidate_ids(db, batch_id):
                    raise BusinessException("该学生已有换证订单，不能从名单中删除")
                await db.delete(candidate)
        return {"deleted": 1}

    async def admin_clear_candidates(self, batch_id: int) -> dict:
        async with get_db_ctx() as db:
            async with db.begin():
                if await db.get(CertExchangeBatch, batch_id) is None:
                    raise NotFoundException("换证批次")
                protected = await self._ordered_candidate_ids(db, batch_id)
                skipped = 0
                if protected:
                    skipped = (
                        await db.scalar(
                            select(func.count())
                            .select_from(CertExchangeCandidate)
                            .where(
                                CertExchangeCandidate.batch_id == batch_id,
                                CertExchangeCandidate.id.in_(protected),
                            )
                        )
                        or 0
                    )
                conditions = [CertExchangeCandidate.batch_id == batch_id]
                if protected:
                    conditions.append(CertExchangeCandidate.id.not_in(protected))
                result = await db.execute(
                    delete(CertExchangeCandidate).where(*conditions)
                )
                deleted = result.rowcount or 0
        return {"deleted": deleted, "skipped": skipped}

    async def admin_queries(        self, batch_id: int | None, *, page: int, page_size: int
    ) -> dict:
        async with get_db_ctx() as db:
            query = select(CertExchangeQueryLog)
            if batch_id:
                query = query.where(CertExchangeQueryLog.batch_id == batch_id)
            total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
            rows = list(
                (
                    await db.scalars(
                        query.order_by(CertExchangeQueryLog.id.desc())
                        .offset((page - 1) * page_size)
                        .limit(page_size)
                    )
                ).all()
            )
            return {
                "items": [
                    {
                        "id": row.id,
                        "batch_id": row.batch_id,
                        "user_id": row.user_id,
                        "matched": row.matched,
                        "result_score": row.result_score,
                        "ip": row.ip,
                        "created_at": row.created_at,
                    }
                    for row in rows
                ],
                "total": total,
                "page": page,
                "page_size": page_size,
            }

    async def admin_export(self, batch_id: int) -> bytes:
        async with get_db_ctx() as db:
            batch = await db.get(CertExchangeBatch, batch_id)
            if batch is None:
                raise NotFoundException("换证批次")
            candidates = list(
                (
                    await db.scalars(
                        select(CertExchangeCandidate)
                        .where(CertExchangeCandidate.batch_id == batch_id)
                        .order_by(CertExchangeCandidate.score.desc(), CertExchangeCandidate.id)
                    )
                ).all()
            )
            orders = list(
                (
                    await db.scalars(
                        select(Order)
                        .where(
                            Order.extra_data["business_type"].as_string() == BUSINESS_TYPE,
                            Order.extra_data["batch_id"].as_integer() == batch_id,
                        )
                        .order_by(Order.id)
                    )
                ).all()
            )

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "换证名单"
        # 列顺序与学生填报表一致，方便甲方直接对照原始数据。
        sheet.append(["竞赛分数", "姓名", "联系方式", "常用QQ号", "身份证号", "学校", "是否达标"])
        for candidate in candidates:
            sheet.append(
                [
                    candidate.score,
                    candidate.name,
                    candidate.phone,
                    candidate.qq or "",
                    candidate.id_card or "",
                    candidate.school or "",
                    "是" if candidate.score >= batch.pass_score else "否",
                ]
            )

        order_sheet = workbook.create_sheet("换证订单")
        order_sheet.append(
            ["订单号", "姓名", "联系方式", "竞赛分数", "金额(元)", "订单状态", "转账状态", "创建时间", "支付时间"]
        )
        for order in orders:
            extra = order.extra_data or {}
            order_sheet.append(
                [
                    order.out_trade_no or order.id,
                    order.candidate_name or "",
                    order.candidate_phone or "",
                    extra.get("score_snapshot"),
                    f"{order.price / 100:.2f}",
                    order.status,
                    order.offline_status or "",
                    order.created_at.isoformat() if order.created_at else "",
                    order.paid_at.isoformat() if order.paid_at else "",
                ]
            )
        buffer = BytesIO()
        workbook.save(buffer)
        workbook.close()
        return buffer.getvalue()


def _batch_fields(
    data: BatchCreateInput | BatchUpdateInput, *, partial: bool
) -> dict:
    payload = (
        data.model_dump(exclude_unset=True) if partial else data.model_dump()
    )
    if "bank_account" in payload:
        account = payload["bank_account"]
        if isinstance(account, dict):
            payload["bank_account"] = {
                key: value for key, value in account.items() if value
            }
        else:
            payload["bank_account"] = None
    return payload
