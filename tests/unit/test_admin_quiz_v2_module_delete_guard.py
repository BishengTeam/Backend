"""模块删除闸门：带未删除题目的模块不可删除（页面/手册口径：为空才可删）。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.port.exceptions import BusinessException
from app.schemas.admin_quiz_contract import AdminQuizVersionRequest
from app.services import admin_quiz_v2 as service_module
from app.services.admin_quiz_v2 import AdminQuizV2Service


class _Result:
    def __init__(self, *, scalar=None, one=None):
        self._scalar = scalar
        self._one = one

    def scalar(self):
        return self._scalar

    def scalar_one_or_none(self):
        return self._one


class _FakeDb:
    """delete_module 只用到：锁定模块（第 1 次 execute）、知识点计数、题目计数。"""

    def __init__(self, module, counts):
        self._module = module
        self._counts = list(counts)
        self._first = True
        self.added = []
        self.committed = False

    async def execute(self, stmt):
        if self._first:
            self._first = False
            return _Result(one=self._module)
        return _Result(scalar=self._counts.pop(0))

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.committed = True


def _module():
    return SimpleNamespace(
        id=7,
        library_id=3,
        name="基础题目",
        description=None,
        status="disabled",
        system_kind="none",
        sort_order=0,
        lock_version=1,
    )


def _service_with(monkeypatch, db):
    @asynccontextmanager
    async def _ctx():
        yield db

    monkeypatch.setattr(service_module, "get_db_ctx", _ctx)
    return AdminQuizV2Service()


@pytest.mark.asyncio
async def test_delete_module_rejects_questions_still_in_module(monkeypatch) -> None:
    module = _module()
    db = _FakeDb(module, [0, 2])  # 无未删除知识点，仍有 2 道未删除题目
    service = _service_with(monkeypatch, db)
    with pytest.raises(BusinessException, match="2 道题目"):
        await service.delete_module(
            7, AdminQuizVersionRequest(lock_version=1), admin_id=1
        )
    assert module.status == "disabled"
    assert db.committed is False


@pytest.mark.asyncio
async def test_delete_module_allows_empty_disabled_module(monkeypatch) -> None:
    module = _module()
    db = _FakeDb(module, [0, 0])
    service = _service_with(monkeypatch, db)
    await service.delete_module(7, AdminQuizVersionRequest(lock_version=1), admin_id=1)
    assert module.status == "deleted"
    assert db.committed is True
