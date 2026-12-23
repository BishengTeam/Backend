"""Admin-configurable occupation catalog and per-path rule snapshots."""

import pytest

from app.port.exceptions import BusinessException
from app.schemas.renshe_project import RensheProjectWrite
from app.services.renshe_graduated import review_checks
from app.services.renshe_occupation import RensheOccupationService, load_combinations
from app.services.renshe_project import RensheProjectService, batch_configuration, configuration_errors
from tests.unit.test_renshe_projects import create_batch, isolated as _isolated

isolated = _isolated


def material(kind: str, *, required: bool = True, max_bytes: int | None = None) -> dict:
    item = {"kind": kind, "name": kind, "required": required, "extensions": [".jpg", ".jpeg"], "max_count": 1}
    if max_bytes is not None:
        item["max_bytes"] = max_bytes
    return item


def new_occupation() -> dict:
    return {
        "occupation_title": "测试新职业",
        "occupation_name": "测试新工种",
        "official_code": "9-99-99-99",
        "related_majors": "计算机相关专业",
        "related_occupations": "测试相关职业",
        "institution_types": ["technical", "vocational", "general_higher"],
        "status": "draft",
    }


@pytest.mark.asyncio
async def test_catalog_seeds_existing_occupations_and_stays_selectable(isolated):
    async with isolated.db() as db:
        items = await load_combinations(db)
    assert sum(item["adapted"] for item in items) == 45
    saved = await RensheProjectService().save(RensheProjectWrite(
        chinese_name="默认目录选择", selection_id="information_security:4:学历型", status="draft",
    ), admin_id=1)
    assert saved.config.qualification_rule == "related_major_graduated_degree_v1"
    assert saved.config.rule_profile["configured"] is True


@pytest.mark.asyncio
async def test_new_occupation_state_text_materials_checks_and_snapshot(isolated):
    service = RensheOccupationService()
    draft = await service.create(new_occupation(), admin_id=1)
    assert draft["status"] == "draft"
    async with isolated.db() as db:
        draft_items = [item for item in await load_combinations(db) if item["occupation_key"] == draft["key"]]
    assert draft_items and not any(item["adapted"] for item in draft_items)
    with pytest.raises(BusinessException, match="尚未启用"):
        await RensheProjectService().save(RensheProjectWrite(
            chinese_name="草稿不可启用", selection_ids=["{}:4:工龄型".format(draft["key"])], status="available",
        ), admin_id=1)

    paths = {path["path_key"]: {**path} for path in draft["paths"]}
    work = paths["grade4_work"]
    work["condition_text"] = "新职业累计相关工作满5年（后台配置）"
    work["export_condition_text"] = "新职业四级工龄型申报条件"
    work["materials"] = [
        {"kind": "id_card_front", "name": "身份证正面", "required": True, "extensions": [".jpg"], "max_bytes": 1024 * 1024, "max_count": 1},
        {"kind": "id_card_back", "name": "身份证背面", "required": True, "extensions": [".jpg"], "max_bytes": 1024 * 1024, "max_count": 1},
    ]
    work["review_checks"] = [
        {"key": "identity", "label": "身份一致", "description": "核对本人身份证"},
        {"key": "extra", "label": "新工种专项", "description": "按后台配置核对专项要求"},
    ]
    draft["paths"] = list(paths.values())
    enabled = await service.update(draft["id"], {**new_occupation(), "status": "available", "paths": draft["paths"]}, admin_id=1)
    assert enabled["status"] == "available" and enabled["ever_available"] is True

    project = await RensheProjectService().save(RensheProjectWrite(
        chinese_name="新工种四级工龄", selection_id=f"{draft['key']}:4:工龄型", status="available",
    ), admin_id=1)
    config = project.config.model_dump()
    assert config["occupation_name"] == "测试新工种"
    assert config["materials"][0]["max_bytes"] == 1024 * 1024
    assert config["materials"][0]["extensions"] == [".jpg"]
    assert [item["kind"] for item in config["materials"]] == ["id_card_front", "id_card_back"]
    assert config["rule_profile"]["export_condition"] == "新职业四级工龄型申报条件"
    assert list(review_checks(config)) == ["identity", "extra"]
    assert config["rule_profile"]["review_checks"]["extra"] == "按后台配置核对专项要求"
    assert configuration_errors(config) == []
    batch = await create_batch(project)
    assert batch_configuration(batch)["occupation_name"] == "测试新工种"

    # Later catalog edits never rewrite existing project/batch snapshots.
    work["condition_text"] = "修改后的条件"
    await service.update(enabled["id"], {**new_occupation(), "status": "available", "paths": list(paths.values())}, admin_id=1)
    assert batch_configuration(batch)["rule_profile"]["export_condition"] == "新职业四级工龄型申报条件"
    with pytest.raises(BusinessException, match="名称和职业编码不能修改"):
        await service.update(enabled["id"], {**new_occupation(), "occupation_name": "改名", "status": "available"}, admin_id=1)
