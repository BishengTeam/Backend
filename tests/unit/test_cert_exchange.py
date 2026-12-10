"""换证中心：成绩表解析、查分与建单、批次收款账户覆盖。"""

from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.adapter.database import Base
from app.domain.h3c.src.index import H3cRegistration
from app.domain.nisp.src.index import NispRegistration
from app.domain.order.src.index import Order
from app.models.cert_exchange import (
    CertExchangeBatch,
    CertExchangeCandidate,
    CertExchangeQueryLog,
)
from app.models.cert_product import CertProduct
from app.models.offline_payment import (
    OfflineBankEntry,
    OfflinePayment,
    OfflinePaymentAudit,
    OfflinePaymentMaterial,
    OfflinePaymentSettings,
    OfflinePaymentSubmission,
)
from app.port.exceptions import BusinessException, NotFoundException
from app.schemas.cert_exchange import BatchCreateInput, QueryInput
from app.services.cert_exchange import (
    CertExchangeService,
    normalize_name,
    normalize_phone,
    parse_candidate_sheet,
    parse_score,
)


def sheet(rows: list[list], header: list[str] | None = None) -> bytes:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(header or ["姓名", "手机号", "成绩"])
    for row in rows:
        worksheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    return buffer.getvalue()


def test_parse_accepts_three_columns_and_normalizes_cells():
    content = sheet([[" 张三 ", 13800138000, 642]])
    rows = parse_candidate_sheet(content)

    assert len(rows) == 1
    assert rows[0] == {
        "row": 2,
        "name": "张三",
        "phone": "13800138000",
        "score": 642,
        "qq": None,
        "id_card": None,
        "school": None,
        "status": "ok",
        "message": "",
    }


def test_parse_reads_the_six_column_student_form():
    content = sheet(
        [
            [
                642,
                "张三",
                "13800138000",
                "12345678",
                "110101199003077774",
                "成都工业职业技术学院",
            ]
        ],
        header=["竞赛分数", "姓名", "联系方式", "常用QQ号", "身份证号", "学校"],
    )
    rows = parse_candidate_sheet(content)

    assert rows[0]["name"] == "张三"
    assert rows[0]["phone"] == "13800138000"
    assert rows[0]["score"] == 642
    assert rows[0]["qq"] == "12345678"
    assert rows[0]["id_card"] == "110101199003077774"
    assert rows[0]["school"] == "成都工业职业技术学院"
    assert rows[0]["status"] == "ok"


def test_parse_rejects_bad_id_card_checksum():
    content = sheet(
        [[642, "张三", "13800138000", "", "110101199003077777", ""]],
        header=["竞赛分数", "姓名", "联系方式", "常用QQ号", "身份证号", "学校"],
    )
    rows = parse_candidate_sheet(content)

    assert rows[0]["status"] == "error"
    assert rows[0]["message"] == "身份证号格式不正确"


def test_parse_accepts_reordered_header():
    content = sheet(
        [[642, "张三", "13800138000"], [500, "李四", "13900139000"]],
        header=["成绩", "姓名", "手机号"],
    )
    rows = parse_candidate_sheet(content)

    assert [row["name"] for row in rows] == ["张三", "李四"]
    assert [row["score"] for row in rows] == [642, 500]


def test_parse_reports_bad_phone_score_and_duplicates():
    content = sheet(
        [
            ["张三", "1380013800", 600],
            ["李四", "13900139000", "六百"],
            ["王五", "13700137000", 610],
            ["王五", "13700137000", 620],
        ]
    )
    rows = parse_candidate_sheet(content)

    assert rows[0]["message"] == "联系方式不是有效的手机号"
    assert rows[1]["message"] == "竞赛分数必须是整数"
    assert rows[2]["status"] == "ok"
    assert rows[3]["message"] == "联系方式与第 4 行重复"


def test_parse_rejects_missing_columns_and_empty_sheet():
    with pytest.raises(BusinessException, match="缺少列"):
        parse_candidate_sheet(sheet([["张三", 13800138000]], header=["姓名", "手机号"]))

    workbook = Workbook()
    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    with pytest.raises(BusinessException, match="空的"):
        parse_candidate_sheet(buffer.getvalue())


def test_normalizers_tolerate_paste_artifacts():
    assert normalize_name(" 张 三 ") == "张三"
    assert normalize_phone("+86 138-0013-8000") == "13800138000"
    assert normalize_phone("8613800138000") == "13800138000"
    assert parse_score("642.0") == 642
    assert parse_score("642.5") is None


def test_contact_fields_validate_and_survive_public_projection():
    from pydantic import ValidationError

    from app.schemas.cert_exchange import BatchCreateInput

    data = BatchCreateInput(
        title="换证批次",
        contact_qq="12345678",
        contact_phone="028-88886666",
        contact_email="teacher@example.com",
    )
    batch = CertExchangeBatch(id=1, **data.model_dump())
    payload = CertExchangeService.public_batch(batch)

    assert payload["contact_qq"] == "12345678"
    assert payload["contact_phone"] == "028-88886666"
    assert payload["contact_email"] == "teacher@example.com"

    with pytest.raises(ValidationError):
        BatchCreateInput(title="换证批次", contact_qq="abc")
    with pytest.raises(ValidationError):
        BatchCreateInput(title="换证批次", contact_email="not-an-email")


def test_entry_cover_accepts_only_uploaded_media():
    from pydantic import ValidationError

    data = BatchCreateInput(title="换证批次", cover_url="/api/media/2026/12/entry-cover.jpg")
    batch = CertExchangeBatch(id=1, **data.model_dump())
    payload = CertExchangeService.public_batch(batch)

    assert payload["cover_url"] == "/api/media/2026/12/entry-cover.jpg"

    with pytest.raises(ValidationError):
        BatchCreateInput(title="换证批次", cover_url="https://cdn.example.com/cover.jpg")


def test_batch_projection_carries_the_bound_competition():
    from app.schemas.cert_exchange import BatchCreateInput

    data = BatchCreateInput(title="换证批次", competition_id=7)
    batch = CertExchangeBatch(id=1, **data.model_dump())
    payload = CertExchangeService.public_batch(
        batch, competition_title="2026 年 AI 安全竞赛"
    )

    assert payload["competition_id"] == 7
    assert payload["competition_title"] == "2026 年 AI 安全竞赛"

    # 未关联竞赛时两个字段都为空，小程序端据此不展示「对应竞赛」
    plain = CertExchangeService.public_batch(
        CertExchangeBatch(id=2, title="未关联竞赛的批次", fee_cents=0)
    )
    assert plain["competition_id"] is None
    assert plain["competition_title"] is None


@pytest.fixture
async def exchange(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(
                lambda db: Base.metadata.create_all(
                    db,
                    tables=[
                        CertExchangeBatch.__table__,
                        CertExchangeCandidate.__table__,
                        CertExchangeQueryLog.__table__,
                        CertProduct.__table__,
                        Order.__table__,
                        H3cRegistration.__table__,
                        NispRegistration.__table__,
                        OfflinePayment.__table__,
                        OfflinePaymentSettings.__table__,
                        OfflinePaymentSubmission.__table__,
                        OfflinePaymentMaterial.__table__,
                        OfflineBankEntry.__table__,
                        OfflinePaymentAudit.__table__,
                    ],
                )
            )
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def context():
            async with factory() as db:
                yield db

        monkeypatch.setattr("app.services.cert_exchange.get_db_ctx", context)
        monkeypatch.setattr("app.services.offline_payment.get_db_ctx", context)
        async with factory() as db, db.begin():
            db.add(
                OfflinePaymentSettings(
                    id=1,
                    version=1,
                    data={
                        "account_name": "全局户名",
                        "bank_name": "工商银行",
                        "account_number": "1234567890123456",
                        "transfer_note": "转账请备注订单号",
                        "contact_name": "王老师",
                        "contact_phone": "13800000000",
                        "contact_wechat": "wx-teacher",
                        "service_hours": "",
                        "submit_hours": 24,
                        "correction_hours": 48,
                    },
                )
            )
            db.add(
                CertProduct(
                    id=10,
                    type="renshe",
                    code="RS-ZY",
                    name="rs_zy",
                    chinese_name="信息安全管理员",
                )
            )
            db.add(
                CertExchangeBatch(
                    id=1,
                    title="2026 全国 AI 安全竞赛 · 测试批次",
                    pass_score=600,
                    fee_cents=38000,
                    status="open",
                    notice="换证须知",
                    wechat_id="cex-wechat",
                    bank_account={
                        "account_name": "换证专用户名",
                        "bank_name": "建设银行",
                        "account_number": "6222021234567890",
                    },
                )
            )
            db.add(
                CertExchangeBatch(
                    id=2,
                    title="绑定认证产品的批次",
                    direction_code="SCSA-S",
                    cert_product_id=10,
                    pass_score=600,
                    fee_cents=38000,
                    status="open",
                )
            )
            db.add_all(
                [
                    CertExchangeCandidate(
                        batch_id=1, name="张三", phone="13800138000", score=642, source_row=2
                    ),
                    CertExchangeCandidate(
                        batch_id=1, name="李四", phone="13900139000", score=500, source_row=3
                    ),
                    CertExchangeCandidate(
                        batch_id=2, name="王五", phone="13700137000", score=700, source_row=2
                    ),
                ]
            )
        yield CertExchangeService(), factory
    finally:
        await engine.dispose()


async def test_query_returns_score_and_logs_both_outcomes(exchange):
    service, factory = exchange

    hit = await service.query(7, QueryInput(batch_id=1, name="张三", phone="13800138000"))
    miss = await service.query(7, QueryInput(batch_id=1, name="张三", phone="13899999999"))

    assert hit["matched"] is True
    assert hit["score"] == 642
    assert hit["passed"] is True
    assert miss["matched"] is False
    assert miss["score"] is None

    async with factory() as db:
        logs = list(
            await db.scalars(select(CertExchangeQueryLog).order_by(CertExchangeQueryLog.id))
        )
    assert [log.matched for log in logs] == [True, False]
    assert all(len(log.name_hash) == 64 for log in logs)
    # 审计表不落明文
    assert "13800138000" not in "".join(
        f"{log.name_hash}{log.phone_hash}" for log in logs
    )


async def test_create_order_applies_batch_account_override(exchange):
    service, factory = exchange

    summary = await service.create_order(
        7, QueryInput(batch_id=1, name="张三", phone="13800138000")
    )

    assert summary["price_cents"] == 38000
    assert summary["payment_channel"] == "bank_transfer"
    async with factory() as db:
        order = await db.get(Order, summary["id"])
        assert order.extra_data["business_type"] == "cert_exchange"
        assert order.extra_data["batch_id"] == 1
        assert order.extra_data["score_snapshot"] == 642
        assert order.candidate_name == "张三"
        assert order.product_type == "SCSA-T"
        payment = await db.scalar(select(OfflinePayment).where(OfflinePayment.order_id == order.id))
        assert payment.account_snapshot["account_name"] == "换证专用户名"
        assert payment.account_snapshot["bank_name"] == "建设银行"
        assert payment.account_snapshot["contact_wechat"] == "wx-teacher"


async def test_create_order_is_idempotent_per_user_and_batch(exchange):
    service, _ = exchange
    first = await service.create_order(
        7, QueryInput(batch_id=1, name="张三", phone="13800138000")
    )
    second = await service.create_order(
        7, QueryInput(batch_id=1, name="张三", phone="13800138000")
    )

    assert first["id"] == second["id"]


async def test_below_pass_score_cannot_order(exchange):
    service, _ = exchange

    with pytest.raises(BusinessException, match="未达到"):
        await service.create_order(
            8, QueryInput(batch_id=1, name="李四", phone="13900139000")
        )


async def test_closed_batch_rejects_query_and_order(exchange):
    service, factory = exchange
    async with factory() as db, db.begin():
        batch = await db.get(CertExchangeBatch, 1)
        batch.status = "closed"

    with pytest.raises(BusinessException, match="未开放"):
        await service.create_order(
            7, QueryInput(batch_id=1, name="张三", phone="13800138000")
        )
    # 关闭只禁止建单，历史成绩仍可查
    payload = await service.query(7, QueryInput(batch_id=1, name="张三", phone="13800138000"))
    assert payload["score"] == 642


async def test_import_rejects_whole_file_when_a_row_is_invalid(exchange):
    service, factory = exchange
    content = sheet([["王五", "13700137000", 610], ["赵六", "1370013", 620]])

    with pytest.raises(BusinessException, match="第 3 行"):
        await service.admin_import(1, content, mode="append", admin_id=1)

    async with factory() as db:
        count = len(
            list(await db.scalars(select(CertExchangeCandidate).where(CertExchangeCandidate.batch_id == 1)))
        )
    assert count == 2


async def test_archive_hides_batch_from_admin_and_public(exchange):
    service, _ = exchange
    await service.admin_archive_batch(1)

    ids = [row["id"] for row in await service.admin_batches()]
    assert 1 not in ids
    with pytest.raises(NotFoundException):
        await service.get_batch(1)
    with pytest.raises(BusinessException, match="已归档"):
        await service.query(7, QueryInput(batch_id=1, name="张三", phone="13800138000"))


async def test_archived_batch_restores_and_moves_into_recycle_bin(exchange, monkeypatch):
    from contextlib import asynccontextmanager

    import app.services.recycle_bin as recycle

    service, factory = exchange

    @asynccontextmanager
    async def ctx():
        async with factory() as db:
            yield db

    monkeypatch.setattr("app.services.recycle_bin.get_db_ctx", ctx)
    recycle_service = recycle.RecycleBinService()

    await service.admin_archive_batch(1)
    assert await recycle_service.restore_archived(
        "cert_exchange", [1], admin_id=1, is_super_admin=True
    ) == 1

    await service.admin_archive_batch(1)
    assert await recycle_service.delete_archived("cert_exchange", [1], admin_id=1) == 1

    async with factory() as db:
        batch = await db.get(CertExchangeBatch, 1)
        assert batch.status == "closed"
        assert batch.deleted_at is not None
        assert batch.restore_until is not None


async def test_delete_candidate_blocks_ordered_students_and_clear_skips_them(exchange):
    service, factory = exchange
    # 张三达标并建单 → 受保护；李四未达标、无订单 → 可删
    await service.create_order(7, QueryInput(batch_id=1, name="张三", phone="13800138000"))

    with pytest.raises(BusinessException, match="已有换证订单"):
        await service.admin_delete_candidate(1, 1)

    assert await service.admin_delete_candidate(1, 2) == {"deleted": 1}

    cleared = await service.admin_clear_candidates(1)
    assert cleared == {"deleted": 0, "skipped": 1}

    async with factory() as db:
        rows = list(
            await db.scalars(
                select(CertExchangeCandidate).where(CertExchangeCandidate.batch_id == 1)
            )
        )
    assert [row.name for row in rows] == ["张三"]


async def test_clear_candidates_removes_everything_without_orders(exchange):
    service, factory = exchange

    cleared = await service.admin_clear_candidates(1)

    assert cleared == {"deleted": 2, "skipped": 0}
    async with factory() as db:
        assert (
            await db.scalar(
                select(CertExchangeCandidate)
                .where(CertExchangeCandidate.batch_id == 1)
                .limit(1)
            )
            is None
        )


async def test_preview_treats_existing_phone_as_conflict_only_in_append_mode(exchange):
    service, _ = exchange
    content = sheet([["张三", "13800138000", 642]])

    append = await service.admin_preview_import(1, content, mode="append")
    replace = await service.admin_preview_import(1, content, mode="replace")

    assert append["invalid"] == 1
    assert append["first_error"]["message"] == "该手机号已在本批次名单中"
    assert replace["invalid"] == 0


async def test_create_order_records_bound_product_vendor(exchange):
    service, factory = exchange

    summary = await service.create_order(
        9, QueryInput(batch_id=2, name="王五", phone="13700137000")
    )

    async with factory() as db:
        order = await db.get(Order, summary["id"])
    assert order.extra_data["vendor"] == "renshe"
    assert order.extra_data["cert_product_id"] == 10
    assert order.extra_data["cert_product_name"] == "信息安全管理员"
    # 订单类型仍用报考方向，供订单列表/小程序展示
    assert order.product_type == "SCSA-S"


async def test_offline_payment_detail_exposes_bound_vendor(exchange):
    from app.services.offline_payment import OfflinePaymentService

    service, _ = exchange
    summary = await service.create_order(
        9, QueryInput(batch_id=2, name="王五", phone="13700137000")
    )

    detail = await OfflinePaymentService().detail(summary["id"])

    # 后台线下收款区块据此判断该单归属厂商，决定谁能确认到账/退款
    assert detail["business_link"]["vendor"] == "renshe"
    assert detail["refund_business"] == "order"


async def test_admin_batches_exposes_bound_product(exchange):
    service, _ = exchange
    batches = {item["id"]: item for item in await service.admin_batches()}

    assert batches[2]["cert_product_id"] == 10
    assert batches[2]["cert_product_name"] == "信息安全管理员"
    assert batches[2]["vendor"] == "renshe"
    # 未绑定产品的历史批次仍按深信服处理
    assert batches[1]["vendor"] == "sangfor"
    assert batches[1]["cert_product_name"] is None


async def test_admin_create_batch_rejects_unknown_product(exchange):
    service, _ = exchange

    with pytest.raises(NotFoundException, match="认证产品"):
        await service.admin_create_batch(
            BatchCreateInput(title="绑定不存在的产品", cert_product_id=999),
            admin_id=1,
        )


class _FakeBatchDB:
    """resolve_order_vendor 只需要取批次与产品，用桩避免建全部业务表。"""

    def __init__(self, batch=None, product=None):
        self.batch = batch
        self.product = product

    async def scalar(self, _stmt):
        return None

    async def get(self, model, _pk):
        if model is CertExchangeBatch:
            return self.batch
        if model is CertProduct:
            return self.product
        return None


async def test_resolve_order_vendor_follows_batch_product():
    from types import SimpleNamespace

    from app.services.order_vendor import resolve_order_vendor

    order = SimpleNamespace(
        id=1,
        application_id=None,
        extra_data={"business_type": "cert_exchange", "batch_id": 2},
    )
    db = _FakeBatchDB(
        batch=SimpleNamespace(cert_product_id=10),
        product=SimpleNamespace(type="renshe"),
    )
    assert await resolve_order_vendor(db, order) == "renshe"

    explicit = SimpleNamespace(
        id=1,
        application_id=None,
        extra_data={"business_type": "cert_exchange", "vendor": "nisp"},
    )
    assert await resolve_order_vendor(db, explicit) == "nisp"

    legacy = SimpleNamespace(
        id=1,
        application_id=None,
        extra_data={"business_type": "cert_exchange", "batch_id": 1},
    )
    assert await resolve_order_vendor(_FakeBatchDB(), legacy) == "sangfor"
