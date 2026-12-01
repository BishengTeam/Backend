from datetime import date

import httpx
import pytest

from app.domain.exam.src.index import Holiday
from app.port.exceptions import BusinessException
from app.services import holiday_import
from app.services.holiday_import import (
    _parse_payload,
    fetch_year_holidays,
    import_year_holidays,
)


class FakeDb:
    def __init__(self, existing=None):
        self.existing = list(existing or [])
        self.added: list[Holiday] = []
        self.commits = 0

    async def execute(self, statement):
        rows = self.existing

        class Result:
            def scalars(self):
                return self

            def all(self):
                return rows

        return Result()

    def add(self, obj: Holiday) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1


class FakeResponse:
    def __init__(self, status_code: int, payload=None, *, invalid_json: bool = False):
        self.status_code = status_code
        self._payload = payload
        self._invalid_json = invalid_json

    def json(self):
        if self._invalid_json:
            raise ValueError("invalid json")
        return self._payload


class FakeClient:
    queue: list = []
    calls: list[str] = []

    def __init__(self, responses):
        FakeClient.queue = list(responses)
        FakeClient.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url: str):
        FakeClient.calls.append(url)
        item = FakeClient.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _payload(year: int, days: list[tuple[str, str, bool]]) -> dict:
    return {
        "year": year,
        "days": [{"name": name, "date": d, "isOffDay": off} for name, d, off in days],
    }


def test_parse_payload_keeps_off_days_and_ignores_make_up_workdays():
    parsed = _parse_payload(
        _payload(2026, [
            ("元旦", "2026-01-01", True),
            ("元旦", "2026-01-04", False),
            ("春节", "2026-02-15", True),
            ("春节", "2026-02-15", True),
        ]),
        2026,
    )
    assert parsed == [
        {"name": "元旦", "date": date(2026, 1, 1)},
        {"name": "春节", "date": date(2026, 2, 15)},
    ]


def test_parse_payload_rejects_mismatched_year_or_structure():
    assert _parse_payload(_payload(2026, [("元旦", "2026-01-01", True)]), 2027) is None
    assert _parse_payload({"year": 2026}, 2026) is None
    assert _parse_payload(["not", "a", "dict"], 2026) is None


async def test_fetch_falls_back_to_second_source(monkeypatch):
    monkeypatch.setattr(
        holiday_import.httpx,
        "AsyncClient",
        lambda **kwargs: FakeClient([
            FakeResponse(500),
            FakeResponse(200, _payload(2026, [("元旦", "2026-01-01", True)])),
        ]),
    )
    days = await fetch_year_holidays(2026)
    assert days == [{"name": "元旦", "date": date(2026, 1, 1)}]
    assert len(FakeClient.calls) == 2


async def test_fetch_reports_unpublished_year(monkeypatch):
    monkeypatch.setattr(
        holiday_import.httpx,
        "AsyncClient",
        lambda **kwargs: FakeClient([FakeResponse(404), FakeResponse(404)]),
    )
    with pytest.raises(BusinessException, match="还没有官方放假安排"):
        await fetch_year_holidays(2099)


async def test_fetch_reports_network_failure(monkeypatch):
    monkeypatch.setattr(
        holiday_import.httpx,
        "AsyncClient",
        lambda **kwargs: FakeClient([
            httpx.ConnectError("boom"),
            FakeResponse(200, {"year": 2026, "days": []}, invalid_json=True),
        ]),
    )
    with pytest.raises(BusinessException, match="拉取失败"):
        await fetch_year_holidays(2026)


async def test_import_adds_off_days_as_single_occurrence(monkeypatch):
    async def fake_fetch(year: int):
        assert year == 2026
        return [
            {"name": "元旦", "date": date(2026, 1, 1)},
            {"name": "春节", "date": date(2026, 2, 15)},
        ]

    monkeypatch.setattr(holiday_import, "fetch_year_holidays", fake_fetch)
    db = FakeDb()
    result = await import_year_holidays(db, 2026)

    assert result == {"added": 2, "skipped": 0}
    assert [(h.name, h.holiday_date, h.is_annual) for h in db.added] == [
        ("元旦", date(2026, 1, 1), False),
        ("春节", date(2026, 2, 15), False),
    ]
    assert db.commits == 1


async def test_import_skips_existing_dates_and_annual_matches(monkeypatch):
    async def fake_fetch(year: int):
        return [
            {"name": "元旦", "date": date(2026, 1, 1)},
            {"name": "春节", "date": date(2026, 2, 15)},
            {"name": "国庆节", "date": date(2026, 10, 1)},
        ]

    monkeypatch.setattr(holiday_import, "fetch_year_holidays", fake_fetch)
    db = FakeDb([
        Holiday(name="元旦", holiday_date=date(2026, 1, 1), is_annual=False),
        # 每年重复的老记录：月-日命中即视为已存在，不再重复写入
        Holiday(name="春节", holiday_date=date(2020, 2, 15), is_annual=True),
    ])
    result = await import_year_holidays(db, 2026)

    assert result == {"added": 1, "skipped": 2}
    assert [h.holiday_date for h in db.added] == [date(2026, 10, 1)]


async def test_import_writes_nothing_when_fetch_fails(monkeypatch):
    async def failing_fetch(year: int):
        raise BusinessException("节假日数据拉取失败，请稍后重试或手动添加")

    monkeypatch.setattr(holiday_import, "fetch_year_holidays", failing_fetch)
    db = FakeDb()
    with pytest.raises(BusinessException, match="拉取失败"):
        await import_year_holidays(db, 2026)
    assert db.added == []
    assert db.commits == 0


async def test_import_with_all_duplicates_skips_commit(monkeypatch):
    async def fake_fetch(year: int):
        return [{"name": "元旦", "date": date(2026, 1, 1)}]

    monkeypatch.setattr(holiday_import, "fetch_year_holidays", fake_fetch)
    db = FakeDb([Holiday(name="元旦", holiday_date=date(2026, 1, 1), is_annual=False)])
    result = await import_year_holidays(db, 2026)

    assert result == {"added": 0, "skipped": 1}
    assert db.commits == 0
