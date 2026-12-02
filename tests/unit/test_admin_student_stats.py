"""学生练习+考试汇总：口径、姓名来源与 CSV 导出。"""

from contextlib import asynccontextmanager
from csv import reader
from datetime import datetime, timezone
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.admin_quiz_contract import AdminQuizStudentStatsQuery
from app.services import admin_quiz as service_module
from app.services.admin_quiz import AdminQuizService


class _Result:
    def __init__(self, rows=None, scalars=None):
        self._rows = rows or []
        self._scalars = scalars or []

    def all(self):
        return self._rows

    def scalars(self):
        return self._scalars


class _SequenceDB:
    """execute 按入队顺序返回：练习聚合 → 考试聚合 → 用户 → 资料 → 实名。"""

    def __init__(self, results: list[_Result]):
        self._results = results
        self.statements: list[object] = []

    async def execute(self, statement):
        self.statements.append(statement)
        return self._results.pop(0)


def _run_with(monkeypatch, db: _SequenceDB) -> None:
    @asynccontextmanager
    async def _context():
        yield db

    monkeypatch.setattr(service_module, "get_db_ctx", _context)


def _query(**overrides) -> AdminQuizStudentStatsQuery:
    payload = {"library_id": 11}
    payload.update(overrides)
    return AdminQuizStudentStatsQuery(**payload)


def test_date_range_must_be_paired() -> None:
    with pytest.raises(ValidationError):
        AdminQuizStudentStatsQuery.model_validate(
            {"library_id": 11, "date_from": "2026-11-01"}
        )
    with pytest.raises(ValidationError):
        AdminQuizStudentStatsQuery.model_validate(
            {
                "library_id": 11,
                "date_from": "2025-01-01",
                "date_to": "2026-11-01",
            }
        )


@pytest.mark.asyncio
async def test_csv_export_merges_practice_and_exam_with_name_sources(
    monkeypatch,
) -> None:
    practice_rows = [
        # user_id, total, distinct questions, first attempts, first correct, days, last
        (1, 30, 12, 12, 5, 6, datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)),
        (2, 4, 4, 4, 4, 1, datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc)),
    ]
    exam_rows = [
        # user_id, count, avg, high, low, pass count, last
        (1, 2, Decimal("50.0"), Decimal("70.0"), Decimal("30.0"), 1,
         datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)),
        (3, 0, None, None, None, 0, None),
    ]
    users = [
        SimpleNamespace(id=1, phone="13800000001"),
        SimpleNamespace(id=2, phone=None),
        SimpleNamespace(id=3, phone="13900000003"),
    ]
    profiles = [
        SimpleNamespace(user_id=1, declared_name="张三", phone=None),
        SimpleNamespace(user_id=2, declared_name=None, phone=None),
    ]
    identities = [
        SimpleNamespace(user_id=2, real_name="李四", status="verified"),
        SimpleNamespace(user_id=3, real_name="王五", status="pending"),
    ]
    db = _SequenceDB(
        [
            _Result(rows=practice_rows),
            _Result(rows=exam_rows),
            _Result(scalars=users),
            _Result(scalars=profiles),
            _Result(scalars=identities),
        ]
    )
    _run_with(monkeypatch, db)

    content = await AdminQuizService().export_student_stats_csv(_query())
    rows = list(reader(StringIO(content.lstrip("\ufeff"))))
    body = rows[1:]

    header = rows[0]
    assert header[:6] == ["序号", "姓名", "姓名来源", "用户ID", "手机号", "累计作答"]
    assert "及格比" in header
    assert "最近考试时间" in header

    by_id = {row[3]: row for row in body}
    assert len(body) == 3

    # 排序：累计作答降序（30 → 4 → 0）
    assert [row[3] for row in body] == ["1", "2", "3"]

    first = by_id["1"]
    assert first[1] == "张三"
    assert first[2] == "自填"
    assert first[4] == "13800000001"
    assert first[5] == "30"
    assert first[6] == "12"
    assert first[7] == "5"
    assert first[8] == "41.7"
    assert first[12] == "2"
    assert first[13] == "50.0"
    assert first[14] == "70.0"
    assert first[15] == "30.0"
    assert first[16] == "1"
    assert first[17] == "50.0"

    second = by_id["2"]
    assert second[1] == "李四"
    assert second[2] == "实名"
    assert second[8] == "100.0"
    assert second[17] == ""

    third = by_id["3"]
    assert third[1] == ""
    assert third[2] == "未填写"
    assert third[5] == "0"
    assert third[12] == "0"
    assert third[17] == ""


@pytest.mark.asyncio
async def test_export_ignores_unverified_realname(monkeypatch) -> None:
    identities = [
        SimpleNamespace(user_id=1, real_name="王五", status="pending"),
    ]
    db = _SequenceDB(
        [
            _Result(rows=[(1, 2, 2, 2, 1, 1, None)]),
            _Result(rows=[]),
            _Result(scalars=[SimpleNamespace(id=1, phone=None)]),
            _Result(scalars=[SimpleNamespace(user_id=1, declared_name=None, phone=None)]),
            _Result(scalars=identities),
        ]
    )
    _run_with(monkeypatch, db)

    content = await AdminQuizService().export_student_stats_csv(_query())
    rows = list(reader(StringIO(content.lstrip("\ufeff"))))
    assert rows[1][1] == ""
    assert rows[1][2] == "未填写"


def test_batch_note_and_note_is_null_are_mutually_exclusive() -> None:
    with pytest.raises(ValidationError):
        AdminQuizStudentStatsQuery.model_validate(
            {"library_id": 11, "note": "某批", "note_is_null": True}
        )


@pytest.mark.asyncio
async def test_batch_filter_returns_roster_with_zero_activity_students(
    monkeypatch,
) -> None:
    """选批次 = 名册式：该批已兑换的人全出现，一次没练的显示 0 并带激活码。"""

    redeemed_at = datetime(2026, 11, 20, 9, 30, tzinfo=timezone.utc)
    db = _SequenceDB(
        [
            # 1) 该批已兑换的码（用户 5 随机码、用户 9 自定义码）
            _Result(
                rows=[
                    (5, "ABCD1234EFGH5678", False, redeemed_at),
                    (9, "SCSA2026", True, redeemed_at),
                ]
            ),
            # 2) 练习聚合：只有用户 5 有记录
            _Result(rows=[(5, 12, 8, 8, 6, 3, redeemed_at)]),
            # 3) 考试聚合：无
            _Result(rows=[]),
            # 4) 用户 → 5) 资料 → 6) 实名
            _Result(
                scalars=[
                    SimpleNamespace(id=5, phone=None),
                    SimpleNamespace(id=9, phone=None),
                ]
            ),
            _Result(scalars=[]),
            _Result(scalars=[]),
        ]
    )
    _run_with(monkeypatch, db)

    page = await AdminQuizService().list_student_stats(
        _query(note="26 全国 AI 安全竞赛-成都工业职业技术学院")
    )

    assert page.total == 2
    by_id = {item.user_id: item for item in page.items}
    # 有练习的排前面，0 作答的沉底
    assert [item.user_id for item in page.items] == [5, 9]
    assert by_id[5].practice_total_attempts == 12
    assert by_id[5].activation_code == "ABCD-1234-EFGH-5678"
    assert by_id[5].redeemed_at == redeemed_at
    assert by_id[9].practice_total_attempts == 0
    assert by_id[9].practice_first_accuracy == Decimal("0.0")
    assert by_id[9].activation_code == "SCSA2026"


@pytest.mark.asyncio
async def test_batch_filter_without_redeemed_codes_returns_empty_page(
    monkeypatch,
) -> None:
    """批次里没有任何已兑换的码时直接返回空，不再扫练习/考试表。"""

    db = _SequenceDB([_Result(rows=[])])
    _run_with(monkeypatch, db)

    page = await AdminQuizService().list_student_stats(_query(note="还没人兑换的批次"))

    assert page.total == 0
    assert page.items == []


@pytest.mark.asyncio
async def test_batch_csv_adds_activation_code_columns(monkeypatch) -> None:
    redeemed_at = datetime(2026, 11, 20, 9, 30, tzinfo=timezone.utc)
    db = _SequenceDB(
        [
            _Result(rows=[(9, "SCSA2026", True, redeemed_at)]),
            _Result(rows=[]),
            _Result(rows=[]),
            _Result(scalars=[SimpleNamespace(id=9, phone=None)]),
            _Result(scalars=[]),
            _Result(scalars=[]),
        ]
    )
    _run_with(monkeypatch, db)

    content = await AdminQuizService().export_student_stats_csv(_query(note="某批"))
    rows = list(reader(StringIO(content.lstrip("\ufeff"))))

    assert rows[0][:7] == ["序号", "姓名", "姓名来源", "用户ID", "手机号", "激活码", "兑换时间"]
    assert rows[1][3] == "9"
    assert rows[1][5] == "SCSA2026"
    assert rows[1][6].startswith("2026-11-20")
    # 未选批次时 CSV 列形不变（老表头兼容）
    unbatched = list(
        reader(StringIO((await _unbatched_csv(monkeypatch)).lstrip("\ufeff")))
    )
    assert unbatched[0][:6] == ["序号", "姓名", "姓名来源", "用户ID", "手机号", "累计作答"]


async def _unbatched_csv(monkeypatch) -> str:
    db = _SequenceDB(
        [
            _Result(rows=[(1, 3, 3, 3, 2, 1, None)]),
            _Result(rows=[]),
            _Result(scalars=[SimpleNamespace(id=1, phone=None)]),
            _Result(scalars=[]),
            _Result(scalars=[]),
        ]
    )
    _run_with(monkeypatch, db)
    return await AdminQuizService().export_student_stats_csv(_query())


class _BatchDB:
    """激活码批次汇总用的最小假 DB：get(题库) + execute(分组聚合)。"""

    def __init__(self, groups):
        self._groups = groups
        self.statements: list[object] = []

    async def get(self, model, key):
        return SimpleNamespace(id=key, access_mode="activation_code")

    async def execute(self, statement):
        self.statements.append(statement)
        return _Result(rows=self._groups)


@pytest.mark.asyncio
async def test_list_batches_groups_codes_by_note(monkeypatch) -> None:
    from app.services import quiz_activation as activation_module

    created_a = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    created_b = datetime(2026, 11, 18, 8, 0, tzinfo=timezone.utc)
    db = _BatchDB(
        [
            ("26 全国 AI 安全竞赛-成都工业职业技术学院", 50, 43, 0, created_a),
            (None, 6, 1, 2, created_b),
        ]
    )

    @asynccontextmanager
    async def _context():
        yield db

    monkeypatch.setattr(activation_module, "get_db_ctx", _context)

    batches = await activation_module.QuizActivationCodeService().list_batches(11)

    assert [(item.note, item.code_count, item.redeemed_count, item.revoked_count) for item in batches] == [
        ("26 全国 AI 安全竞赛-成都工业职业技术学院", 50, 43, 0),
        (None, 6, 1, 2),
    ]


@pytest.mark.asyncio
async def test_paginated_endpoint_keeps_display_phone_masked(monkeypatch) -> None:
    db = _SequenceDB(
        [
            _Result(rows=[(7, 9, 5, 5, 3, 2, None)]),
            _Result(rows=[]),
            _Result(scalars=[SimpleNamespace(id=7, phone="13800000007")]),
            _Result(scalars=[SimpleNamespace(user_id=7, declared_name="赵六", phone=None)]),
            _Result(scalars=[]),
        ]
    )
    _run_with(monkeypatch, db)

    page = await AdminQuizService().list_student_stats(_query(page=1, page_size=20))

    assert page.total == 1
    item = page.items[0]
    assert item.phone_masked == "138****0007"
    assert item.name == "赵六"
    assert item.practice_first_accuracy == Decimal("60.0")
    assert item.exam_pass_rate is None
