"""法定节假日拉取：数据来自国务院放假通知的 JSON 镜像 holiday-cn。

数据源：https://github.com/NateScarlet/holiday-cn
结构：{"year": 2026, "days": [{"name": "春节", "date": "2026-02-15", "isOffDay": true}, ...]}
只导入 isOffDay=true 的休息日；isOffDay=false 是调休补班日，本来就是工作日，不入库。
"""
from __future__ import annotations

from datetime import date
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.exam.src.index import Holiday
from app.port.exceptions import BusinessException
from app.services.holiday import holiday_matches

# 主源 + 备源；备源只是不同的 CDN 边缘，内容一致
HOLIDAY_SOURCES = (
    "https://cdn.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
    "https://fastly.jsdelivr.net/gh/NateScarlet/holiday-cn@master/{year}.json",
)
FETCH_TIMEOUT = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)
FETCH_HEADERS = {"User-Agent": "wemini-backend/1.0 (holiday-import)"}


def _parse_payload(payload: Any, year: int) -> list[dict[str, Any]] | None:
    """解析年度 JSON；结构不符返回 None，年份不符视为无效。"""
    if not isinstance(payload, dict) or payload.get("year") != year:
        return None
    days = payload.get("days")
    if not isinstance(days, list):
        return None
    result: list[dict[str, Any]] = []
    seen: set[date] = set()
    for item in days:
        if not isinstance(item, dict) or item.get("isOffDay") is not True:
            continue
        name, raw_date = item.get("name"), item.get("date")
        if not isinstance(name, str) or not name.strip() or not isinstance(raw_date, str):
            continue
        try:
            holiday_date = date.fromisoformat(raw_date)
        except ValueError:
            continue
        if holiday_date.year != year or holiday_date in seen:
            continue
        seen.add(holiday_date)
        result.append({"name": name.strip(), "date": holiday_date})
    return result


async def fetch_year_holidays(year: int) -> list[dict[str, Any]]:
    """按年份拉取法定节假日休息日；主源失败自动换备源。"""
    missing = False
    async with httpx.AsyncClient(
        timeout=FETCH_TIMEOUT, headers=FETCH_HEADERS, follow_redirects=True
    ) as client:
        for template in HOLIDAY_SOURCES:
            url = template.format(year=year)
            try:
                response = await client.get(url)
            except httpx.HTTPError:
                continue
            if response.status_code == 404:
                missing = True
                continue
            if response.status_code != 200:
                continue
            try:
                payload = response.json()
            except ValueError:
                continue
            parsed = _parse_payload(payload, year)
            if parsed is not None:
                return parsed
    if missing:
        raise BusinessException("该年份还没有官方放假安排")
    raise BusinessException("节假日数据拉取失败，请稍后重试或手动添加")


async def import_year_holidays(db: AsyncSession, year: int) -> dict[str, int]:
    """拉取并写入指定年份的法定节假日；已存在的日期（含每年重复命中）跳过。"""
    days = await fetch_year_holidays(year)
    existing = list((await db.execute(select(Holiday))).scalars().all())
    added = skipped = 0
    for item in days:
        if any(holiday_matches(holiday, item["date"]) for holiday in existing):
            skipped += 1
            continue
        db.add(Holiday(name=item["name"], holiday_date=item["date"], is_annual=False))
        added += 1
    if added:
        await db.commit()
    return {"added": added, "skipped": skipped}
