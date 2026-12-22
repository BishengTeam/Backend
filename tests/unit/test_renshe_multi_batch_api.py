from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.schemas.plan import PlanCreate
from app.schemas.renshe_project import RensheProjectWrite
from app.api.admin.plans import MultiProjectUpdate
from app.services.certification_journey import CertificationJourneyService
from app.services.plan import PlanService
from app.services.renshe_project import RensheProjectService
from tests.unit.test_renshe_projects import isolated as _isolated, project_data


@pytest.fixture
def isolated(_isolated):
    return _isolated


def test_plan_create_accepts_zero_price_for_multi_batches():
    payload = PlanCreate(name="多项目批次", price_cents=0)
    assert payload.price_cents == 0


def test_multi_project_update_rejects_zero_price():
    with pytest.raises(ValidationError):
        MultiProjectUpdate(price_cents=0)


@pytest.mark.asyncio
async def test_multi_project_batch_returns_valid_project_rows(isolated):
    service = RensheProjectService()
    first = await service.save(project_data("项目一"), admin_id=1)
    second = await service.save(project_data("项目二"), admin_id=1)
    now = datetime.now(timezone.utc)

    batch = await PlanService().create_renshe_multi_batch(
        PlanCreate(
            name="多项目批次",
            apply_start=now,
            apply_end=now + timedelta(days=10),
            exam_date=now + timedelta(days=20),
            capacity=50,
            projects=[
                {"product_id": first.id, "price_cents": 10000, "sort_order": 0},
                {"product_id": second.id, "price_cents": 20000, "sort_order": 1},
            ],
        ),
        admin_id=1,
    )

    assert [item.product_id for item in batch.projects] == [first.id, second.id]
    assert all(item.updated_at is not None for item in batch.projects)


@pytest.mark.asyncio
async def test_admin_list_keeps_batch_when_all_projects_are_disabled(isolated):
    project = await RensheProjectService().save(
        project_data("唯一项目"), admin_id=1
    )
    now = datetime.now(timezone.utc)
    batch = await PlanService().create_renshe_multi_batch(
        PlanCreate(
            name="停用项目批次",
            apply_start=now,
            apply_end=now + timedelta(days=10),
            capacity=50,
            projects=[
                {"product_id": project.id, "price_cents": 10000, "sort_order": 0}
            ],
        ),
        admin_id=1,
    )

    await PlanService().update_multi_project(
        batch.id, batch.projects[0].id, is_active=False, admin_id=1
    )

    rows = await PlanService().list_renshe_plans()
    assert batch.id in {item.id for item in rows}


@pytest.mark.asyncio
async def test_batch_expands_all_project_options_and_catalog_exposes_candidate_choice(isolated):
    now = datetime.now(timezone.utc)
    project = await RensheProjectService().save(
        RensheProjectWrite(
            chinese_name="信息安全管理员四级",
            selection_ids=[
                "information_security:4:工龄型",
                "information_security:4:复合型",
                "information_security:4:学历型",
            ],
            status="available",
        ),
        admin_id=1,
    )
    batch = await PlanService().create_renshe_multi_batch(
        PlanCreate(
            name="信息安全四级批次",
            apply_start=now,
            apply_end=now + timedelta(days=10),
            exam_date=now + timedelta(days=20),
            capacity=50,
            confirm_holiday=True,
            exam_location="测试考点",
            description="测试报名说明",
            contact_name="老师",
            contact_phone="13800138000",
            projects=[
                {"product_id": project.id, "price_cents": 18000, "sort_order": 0}
            ],
        ),
        admin_id=1,
    )
    assert len(batch.projects) == 3
    assert {item.skill_level for item in batch.projects} == {"中级工"}
    assert {item.application_type for item in batch.projects} == {
        "工龄型",
        "复合型",
        "学历型",
    }
    assert {item.config_id for item in batch.projects} == {
        item.config_id for item in project.options
    }
    assert {item.price_cents for item in batch.projects} == {18000}

    await PlanService().publish_plan(batch.id, None, admin_id=1, multi_only=True)
    async with isolated.db() as db:
        catalog = await CertificationJourneyService().catalog_in_db(db, "renshe")
    entries = [
        item for item in catalog["batches"] if item["plan_id"] == batch.id
    ]
    assert len(entries) == 3
    assert {item["application_type"] for item in entries} == {
        "工龄型",
        "复合型",
        "学历型",
    }
    assert len({item["batch_project_id"] for item in entries}) == 3
    assert all(item["can_apply"] for item in entries)
    # 考生看到的是该等级下的具体申报条件；每个条件保留服务端判定的类型与报考组合。
    conditions = entries[0]["conditions"]
    assert len(conditions) == 3
    assert {item["application_type"] for item in conditions} == {"工龄型", "复合型", "学历型"}
    assert {item["batch_project_id"] for item in conditions} == {item["batch_project_id"] for item in entries}
    assert all(item["short_label"] and item["condition"] for item in conditions)
    assert all(item["conditions"] == conditions for item in entries)
