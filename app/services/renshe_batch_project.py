"""人社多项目批次：统一解析报名/订单/导出所需项目属性。"""
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select
from sqlalchemy import delete

from app.domain.renshe.src.index import RensheApplication, RensheBatchProject
from app.models.cert_product import CertProduct
from app.models.renshe_project import RensheProjectConfig
from app.port.exceptions import BusinessException
from app.port.exceptions import ConflictException


@dataclass(frozen=True)
class RensheProjectResolution:
    batch_project: RensheBatchProject | None
    config_id: int | None
    product_code: str | None
    occupation_name: str | None
    occupation_code: str | None
    skill_level: str | None
    price_cents: int
    is_active: bool | None

    @property
    def batch_project_id(self) -> int | None:
        return self.batch_project.id if self.batch_project else None


async def resolve_batch_project_id(
    db: AsyncSession, plan_id: int, batch_project_id: int | None
) -> RensheBatchProject | None:
    if not batch_project_id:
        return None
    project = await db.get(RensheBatchProject, batch_project_id)
    if project is None:
        raise BusinessException("报考项目不存在")
    if project.plan_id != plan_id:
        raise BusinessException("报考项目不属于当前批次")
    return project


async def resolve_project(
    db: AsyncSession,
    plan,
    *,
    batch_project_id: int | None = None,
    require_active: bool = False,
) -> RensheProjectResolution:
    project = await resolve_batch_project_id(db, plan.id, batch_project_id)
    if require_active and project is not None and not project.is_active:
        raise BusinessException("报考项目已停用")
    product_code = plan.product_type
    if project is not None:
        product = await db.get(CertProduct, project.product_id)
        product_code = product.code if product else product_code
    return RensheProjectResolution(
        batch_project=project,
        config_id=project.config_id if project else plan.renshe_config_id,
        product_code=product_code,
        occupation_name=(
            project.occupation_name if project else plan.occupation_name
        ),
        occupation_code=(
            project.occupation_code if project else plan.occupation_code
        ),
        skill_level=project.skill_level if project else plan.skill_level,
        price_cents=project.price_cents if project else plan.price_cents,
        is_active=project.is_active if project else None,
    )


async def resolve_application_project(db: AsyncSession, application, plan):
    return await resolve_project(
        db, plan, batch_project_id=getattr(application, "batch_project_id", None)
    )


async def active_applications_for_project(
    db: AsyncSession,
    *,
    user_id: int,
    plan_id: int,
    batch_project_id: int | None,
    include_legacy: bool = False,
) -> list[RensheApplication]:
    """只取目标项目维度的活跃报名，避免同人报同批次不同项目时互相拦截。"""
    from sqlalchemy import or_

    stmt = select(RensheApplication).where(
        RensheApplication.user_id == user_id,
        RensheApplication.plan_id == plan_id,
        RensheApplication.status != "closed",
    )
    if batch_project_id is None:
        stmt = stmt.where(RensheApplication.batch_project_id.is_(None))
    else:
        conditions = [RensheApplication.batch_project_id == batch_project_id]
        if include_legacy:
            conditions.append(RensheApplication.batch_project_id.is_(None))
        stmt = stmt.where(or_(*conditions))
    return list((await db.scalars(stmt.with_for_update())).all())


async def active_applications_for_plan(
    db: AsyncSession, *, user_id: int, plan_id: int
) -> list[RensheApplication]:
    """整个批次维度的活跃报名；仅在无法从项目推断时兜底历史补正。"""
    stmt = select(RensheApplication).where(
        RensheApplication.user_id == user_id,
        RensheApplication.plan_id == plan_id,
        RensheApplication.status != "closed",
    ).with_for_update()
    return list((await db.scalars(stmt)).all())


async def resolve_existing_project(db: AsyncSession, application, plan):
    """历史报名/审核/导出：允许已停用项目。"""
    return await resolve_application_project(db, application, plan)


async def resolve_enrollable_project(
    db: AsyncSession, plan, batch_project_id: int | None
) -> RensheProjectResolution:
    """新报名：项目必须存在、属于当前批次且处于启用状态。"""
    all_projects = list((await db.scalars(
        select(RensheBatchProject).where(
            RensheBatchProject.plan_id == plan.id,
        )
    )).all())
    if not all_projects and (
        getattr(plan, "product_type", None) is None
        or getattr(plan, "renshe_config_id", None) is None
    ):
        raise BusinessException("本批次尚未配置报考项目")
    active_projects = [item for item in all_projects if item.is_active]
    if all_projects and not active_projects and batch_project_id is None:
        raise BusinessException("当前批次暂无可用报考项目")
    if active_projects and batch_project_id is None:
        if len(active_projects) > 1:
            raise BusinessException("请选择报考项目")
        batch_project_id = active_projects[0].id

    resolved = await resolve_project(
        db, plan, batch_project_id=batch_project_id, require_active=True
    )
    project = resolved.batch_project
    if project is None:
        return resolved

    product = await db.get(CertProduct, project.product_id)
    if product is None or product.type != "renshe":
        raise BusinessException("报考项目对应的认证产品无效")
    if not product.is_active:
        raise BusinessException("报考项目对应产品已下架")
    if getattr(product, "renshe_status", None) not in {None, "available"}:
        raise BusinessException("报考项目当前不可报名")
    if project.config_id is not None:
        config = await db.get(RensheProjectConfig, project.config_id)
        if config is None or config.product_id != project.product_id:
            raise BusinessException("报考项目配置不属于该项目")
    return resolved


async def _validated_project_rows(db: AsyncSession, inputs) -> list[dict]:
    seen: set[int] = set()
    rows: list[dict] = []
    for item in inputs:
        if item.product_id in seen:
            raise BusinessException("同一报考项目不能重复添加")
        seen.add(item.product_id)
        product = await db.get(CertProduct, item.product_id)
        if product is None or product.type != "renshe":
            raise BusinessException("仅可选择职业技能等级认证项目")
        if not product.is_active:
            raise BusinessException(f"项目已下架：{product.chinese_name}")
        if getattr(product, "renshe_status", None) != "available":
            raise BusinessException(f"项目尚未启用报名：{product.chinese_name}")
        version = await db.scalar(
            select(func.max(RensheProjectConfig.version)).where(
                RensheProjectConfig.product_id == product.id
            )
        )
        configs = list(
            (
                await db.scalars(
                    select(RensheProjectConfig)
                    .where(
                        RensheProjectConfig.product_id == product.id,
                        RensheProjectConfig.version == version,
                    )
                    .order_by(RensheProjectConfig.id)
                )
            ).all()
        ) if version is not None else []
        if not configs:
            raise BusinessException(f"项目尚未配置规则：{product.chinese_name}")
        for config in configs:
            payload = config.config or {}
            rows.append({
                "product": product,
                "config": config,
                "price_cents": item.price_cents,
                "sort_order": item.sort_order,
                "occupation_name": payload.get("occupation_name"),
                "occupation_code": payload.get("occupation_code"),
                "skill_level": payload.get("skill_level"),
            })
    return rows


async def replace_projects(db: AsyncSession, plan, inputs) -> list[RensheBatchProject]:
    if not inputs:
        raise BusinessException("多项目批次至少选择一个报考项目")
    rows = await _validated_project_rows(db, inputs)
    await db.execute(delete(RensheBatchProject).where(RensheBatchProject.plan_id == plan.id))
    projects = []
    for row in rows:
        project = RensheBatchProject(
            plan_id=plan.id,
            product_id=row["product"].id,
            config_id=row["config"].id,
            price_cents=row["price_cents"],
            occupation_name=row["occupation_name"],
            occupation_code=row["occupation_code"],
            skill_level=row["skill_level"],
            sort_order=row["sort_order"],
        )
        db.add(project)
        projects.append(project)
    await db.flush()
    return projects


async def list_projects(db: AsyncSession, plan_id: int) -> list[RensheBatchProject]:
    return list((await db.scalars(
        select(RensheBatchProject)
        .where(RensheBatchProject.plan_id == plan_id)
        .order_by(RensheBatchProject.sort_order, RensheBatchProject.id)
    )).all())


async def project_response_rows(db: AsyncSession, plan_id: int) -> list[dict]:
    projects = await list_projects(db, plan_id)
    result = []
    for project in projects:
        product = await db.get(CertProduct, project.product_id)
        config = (
            await db.get(RensheProjectConfig, project.config_id)
            if project.config_id
            else None
        )
        result.append({
            "id": project.id,
            "product_id": project.product_id,
            "product_code": product.code if product else "",
            "product_name": product.chinese_name if product else "",
            "product_is_active": bool(product.is_active) if product else False,
            "product_renshe_status": (
                getattr(product, "renshe_status", None) if product else None
            ),
            "skill_level": project.skill_level,
            "application_type": (
                (config.config.get("application_types") or [None])[0]
                if config and config.config
                else None
            ),
            "config_id": project.config_id,
            "config": config.config if config else None,
            "price_cents": project.price_cents,
            "sort_order": project.sort_order,
            "is_active": project.is_active,
            "updated_at": project.updated_at,
        })
    return result


async def update_project(
    db: AsyncSession,
    plan_id: int,
    project_id: int,
    *,
    price_cents: int | None = None,
    is_active: bool | None = None,
) -> RensheBatchProject:
    project = await db.get(RensheBatchProject, project_id)
    if project is None or project.plan_id != plan_id:
        raise BusinessException("报考项目不存在")
    if price_cents is not None:
        if price_cents <= 0:
            raise BusinessException("项目价格必须大于 0 分")
        project.price_cents = price_cents
    if is_active is not None:
        project.is_active = is_active
    await db.flush()
    return project


def select_write_application(
    applications: list,
    *,
    explicit_project_id: int | None,
    resolved_project_id: int | None,
):
    """为新报名选择应复用的活跃报名；返回 (application, 是否补写 legacy 项目)。"""
    if len(applications) > 1:
        raise ConflictException("存在多条活跃报名，请联系管理员整理后再报名")
    if applications:
        application = applications[0]
        if application.batch_project_id is None:
            if explicit_project_id is not None:
                raise ConflictException(
                    "该批次存在未关联项目的历史报名，请联系管理员处理"
                )
            if resolved_project_id is not None:
                return application, True
            return application, False
        if (
            resolved_project_id is not None
            and application.batch_project_id != resolved_project_id
        ):
            raise ConflictException("该批次已有其他项目的报名，不能重复报名")
        return application, False
    return None, False


def resolve_upload_project_id(applications: list, provided_project_id: int | None):
    """材料上传：已有报名以报名项目为准，否则使用传入项目。"""
    if len(applications) > 1:
        raise ConflictException("存在多条活跃报名，请联系管理员整理后再上传材料")
    if applications:
        registered = applications[0].batch_project_id
        if provided_project_id is not None and registered is not None and provided_project_id != registered:
            raise ConflictException("上传材料与报名项目不一致")
        return registered if registered is not None else provided_project_id
    return provided_project_id
