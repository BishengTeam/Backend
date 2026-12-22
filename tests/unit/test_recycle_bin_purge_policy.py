"""回收站到期清理：题库模块/知识点必须按 tombstone 策略处理。

回归：quiz_module / quiz_knowledge_point 曾配成 physical，到期后直接 DELETE
撞上外键 RESTRICT（生产 PG 日志：fk_quiz_knowledge_point_module_library），
导致每小时清理整体回滚、永远清不掉。
"""

from types import SimpleNamespace

import pytest

from app.services import recycle_bin as rb


def test_quiz_module_and_knowledge_point_use_tombstone_policy():
    for key in ("quiz_module", "quiz_knowledge_point"):
        spec = rb.TRASH_MODULES[key]
        assert spec.purge_policy == "tombstone", key
        assert spec.tombstone_fields.get("name") == rb.TOMBSTONE_TEXT, key
        assert spec.tombstone_fields.get("name_reserved") is False, key


@pytest.mark.asyncio
async def test_referenced_quiz_module_is_tombstoned_not_deleted(monkeypatch):
    spec = rb.TRASH_MODULES["quiz_module"]
    module = SimpleNamespace(
        id=2, name="H3C题库", name_reserved=True, restore_until="2026-09-03"
    )

    async def has_refs(_db, _module_id):
        return True

    monkeypatch.setattr(rb, "_quiz_module_has_refs", has_refs)

    deleted = []

    class FakeDb:
        async def delete(self, obj):
            deleted.append(obj)

    action = await rb._purge_generic(FakeDb(), spec, module)

    assert action == "tombstone"
    assert module.name == rb.TOMBSTONE_TEXT
    assert module.name_reserved is False
    assert module.restore_until is None
    assert deleted == []


@pytest.mark.asyncio
async def test_unreferenced_quiz_module_is_physically_deleted(monkeypatch):
    spec = rb.TRASH_MODULES["quiz_module"]
    module = SimpleNamespace(id=2, name="H3C题库", restore_until="2026-09-03")

    async def has_refs(_db, _module_id):
        return False

    monkeypatch.setattr(rb, "_quiz_module_has_refs", has_refs)

    deleted = []

    class FakeDb:
        async def delete(self, obj):
            deleted.append(obj)

    action = await rb._purge_generic(FakeDb(), spec, module)

    assert action == "physical"
    assert deleted == [module]
