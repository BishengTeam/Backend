"""Shared presentation and notice snapshots; dedicated registration rules stay authoritative."""
import hashlib
import json
from datetime import datetime, timezone

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.adapter.database import get_db_ctx
from app.domain.plan.src.index import Plan
from app.domain.order.src.index import Order
from app.domain.h3c.src.index import H3cExamBatch
from app.domain.nisp.src.index import NispExamBatch
from app.models.cert_product import CertProduct
from app.models.certification_journey import CertificationJourneyContent
from app.port.exceptions import BusinessException, ConflictException, NotFoundException
from app.schemas.certification_journey import JourneyContent

LABELS = {"h3c": "H3C认证", "nisp": "NISP认证", "renshe": "职业技能等级认证", "sangfor": "深信服认证"}
DEFAULT_TEXT = {
    "h3c": "请使用本人实名资料报名，并根据所选科目及报名方式准备材料。学生报名须选择学信网验证码或学院盖章学籍证明核验方式；考券报名须提供考券号及证明。",
    "nisp": "请核对报考级别并使用本人实名资料报名。准备身份证双面PDF、二寸蓝底JPG照片；二级另需学籍报告PDF及二级申请表PDF。",
    "renshe": "请按所选职业、等级及申报类型如实填写资格信息，核对对应材料。承诺书须本人亲笔签名并按手印后上传。资格由管理员审核。",
    "sangfor": "请核对报考方向、姓名、身份证及拼音信息，报名时必须填写有效券码。请按批次安排参加考试。",
}


def utc(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


CONDITION_LABELS = {
    "work_10": "累计工作满10年",
    "skill_4_work_4": "四级证书后工作满4年",
    "title_work_1": "初级职称后工作满1年",
    "skill_4_degree": "四级证书 + 专科及以上毕业",
    "technical_senior": "技工院校高级工班及以上毕业",
    "evaluated_college": "经评估论证院校专科及以上毕业",
}


def _short_condition_label(path_id, application_type, condition):
    if path_id in CONDITION_LABELS:
        return CONDITION_LABELS[path_id]
    condition = condition or ""
    if application_type == "工龄型":
        if "年满16周岁" in condition:
            return "年满16周岁并从事相关工作"
        for years in (10, 5, 4, 3, 1):
            if f"工作满{years}年" in condition:
                return f"累计工作满{years}年"
    if application_type == "复合型":
        if "五级" in condition:
            return "五级证书后工作满3年"
        if "初级职称" in condition:
            return "初级职称后工作满1年"
        if "四级" in condition and "学历" not in condition:
            return "四级证书相关条件"
        if "四级" in condition:
            return "四级证书 + 学历"
    if application_type == "学历型":
        if "高级工班" in condition:
            return "技工院校高级工班及以上毕业"
        if "评估论证" in condition:
            return "经评估论证院校毕业"
        return "相关专业毕业（含在读应届）"
    return application_type or "申报条件"


def _renshe_conditions(entries, configs):
    """Build the concrete-condition choices for one subject + skill level.

    Each choice keeps the server-resolved application type and batch project so the
    candidate chooses a real admission condition instead of guessing a type label.
    """
    choices = {}
    for item in entries:
        batch_project_id = item.get("batch_project_id")
        config = configs.get((item["id"], batch_project_id or 0), {}) if item["id"] else {}
        profile = config.get("rule_profile") or {}
        paths = profile.get("admission_paths") or []
        if paths:
            for branch in paths:
                path_id = branch.get("id")
                key = f"{batch_project_id}:{path_id}"
                choices[key] = {
                    "id": key,
                    "path_id": path_id,
                    "short_label": _short_condition_label(path_id, branch.get("type") or item.get("application_type"), branch.get("condition")),
                    "condition": branch.get("condition") or "",
                    "application_type": branch.get("type") or item.get("application_type"),
                    "batch_project_id": batch_project_id,
                }
            continue
        conditions = profile.get("source_conditions") or []
        application_type = item.get("application_type")
        if not conditions:
            # Historical/unadapted entries still expose a single confirmable option.
            conditions = [application_type or "符合本批次报考条件"]
        for index, condition in enumerate(conditions):
            key = f"{batch_project_id}:{application_type or 'default'}:{index}"
            choices[key] = {
                "id": key,
                "path_id": None,
                "short_label": _short_condition_label(None, application_type, condition),
                "condition": condition,
                "application_type": application_type,
                "batch_project_id": batch_project_id,
            }
    return list(choices.values())


def content_scope(vendor, plan_id=None):
    return f"{vendor}:{plan_id}" if plan_id else vendor


def default_content(vendor, *, batch=False):
    return JourneyContent(blocks=[] if batch else [
        {"type": "text", "text": DEFAULT_TEXT[vendor]},
        {"type": "text", "text": "提交报名后，请按订单要求完成线下转账并申报凭证；核账通过后进入报名审核。报名须知确认不替代信息处理授权协议。"},
    ]).model_dump()


def notice_digest(snapshot):
    return hashlib.sha256(json.dumps(jsonable_encoder(snapshot), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def content_record(db, vendor, plan_id=None, *, lock=False):
    query = select(CertificationJourneyContent).where(CertificationJourneyContent.scope == content_scope(vendor, plan_id))
    return await db.scalar(query.with_for_update() if lock else query)


class CertificationJourneyService:
    async def catalog(self, vendor, *, admin=False):
        async with get_db_ctx() as db:
            return await self.catalog_in_db(db, vendor, admin=admin)

    async def catalog_in_db(self, db, vendor, *, admin=False):
        products = list((await db.scalars(
            select(CertProduct)
            .where(
                CertProduct.type == vendor,
                CertProduct.deleted_at.is_(None),
            )
            .order_by(CertProduct.sort_order.desc(), CertProduct.id)
        )).all())
        if not admin:
            products = [item for item in products if item.is_active and (vendor != "renshe" or item.renshe_status == "available")]
        codes = [item.code for item in products]
        from sqlalchemy import or_
        _plan_conditions = [Plan.product_type.in_(codes)]
        # v2 多产品：H3C 批次 product_type=None，经 h3c_exam_batch→h3c_batch_product 关联
        if vendor == "h3c":
            from app.domain.h3c.src.index import H3cExamBatch, H3cBatchProduct
            _h3c_multi_plan_ids = select(H3cExamBatch.plan_id).where(
                H3cExamBatch.id.in_(select(H3cBatchProduct.batch_id))
            )
            _plan_conditions.append(Plan.id.in_(_h3c_multi_plan_ids))
        if vendor == "renshe":
            from app.domain.renshe.src.index import RensheBatchProject

            _plan_conditions.append(Plan.id.in_(
                select(RensheBatchProject.plan_id).where(
                    RensheBatchProject.is_active.is_(True)
                )
            ))
        plans = list((await db.scalars(select(Plan).where(or_(*_plan_conditions)).order_by(Plan.sort_order.desc(), Plan.id.desc()))).all()) if codes else []
        if not admin:
            plans = [plan for plan in plans if plan.status in {"published", "registration_closed", "finalized"}]
        ids = [plan.id for plan in plans]
        occupied = dict((await db.execute(select(Order.plan_id, func.count()).where(Order.plan_id.in_(ids), Order.status.in_(("pending", "paid", "completed"))).group_by(Order.plan_id))).all()) if ids else {}
        h3c = {item.plan_id: item for item in (await db.scalars(select(H3cExamBatch).where(H3cExamBatch.plan_id.in_(ids)))).all()} if vendor == "h3c" and ids else {}
        nisp = {item.plan_id: item for item in (await db.scalars(select(NispExamBatch).where(NispExamBatch.plan_id.in_(ids)))).all()} if vendor == "nisp" and ids else {}
        result = []
        renshe_entry_configs = {}
        for plan in plans:
            batch = h3c.get(plan.id) if vendor == "h3c" else nisp.get(plan.id) if vendor == "nisp" else None
            if vendor in {"h3c", "nisp"} and batch is None:
                continue
            if vendor == "renshe" and plan.product_type is None:
                from app.domain.renshe.src.index import RensheBatchProject
                from app.models.renshe_project import RensheProjectConfig

                projects = (await db.execute(
                    select(RensheBatchProject, CertProduct)
                    .join(CertProduct, CertProduct.id == RensheBatchProject.product_id)
                    .where(
                        RensheBatchProject.plan_id == plan.id,
                        RensheBatchProject.is_active.is_(True),
                        CertProduct.type == "renshe",
                        CertProduct.deleted_at.is_(None),
                        *([] if admin else [
                            CertProduct.is_active.is_(True),
                            CertProduct.renshe_status == "available",
                        ]),
                    )
                    .order_by(RensheBatchProject.sort_order, RensheBatchProject.id)
                )).all()
                remaining = max(0, plan.capacity - occupied.get(plan.id, 0)) if plan.capacity else -1
                now_ts, start_ts, end_ts = datetime.now(timezone.utc), utc(plan.apply_start), utc(plan.apply_end)
                for bp, prod in projects:
                    config = await db.get(RensheProjectConfig, bp.config_id) if bp.config_id else None
                    config_data = (config.config if config else {}) or {}
                    renshe_entry_configs[(plan.id, bp.id)] = config_data
                    supported = config_data.get("qualification_rule") in {
                        "related_major_graduated_degree_v1",
                        "documented_employment_v1",
                        "level_five_employment_v1",
                        "level_three_v1",
                    } and config_data.get("reporting_policy", {}).get("contract_version") == 2
                    product_available = prod.is_active and prod.renshe_status == "available"
                    result.append({
                        "id": plan.id,
                        "plan_id": plan.id,
                        "batch_project_id": bp.id,
                        "subject_id": prod.code,
                        "name": plan.name,
                        "status": plan.status,
                        "apply_start": plan.apply_start,
                        "apply_end": plan.apply_end,
                        "exam_date": plan.exam_date,
                        "exam_location": plan.exam_location,
                        "remaining_count": remaining,
                        "capacity": plan.capacity,
                        "can_apply": bool(supported and product_available and plan.status == "published" and start_ts and end_ts and start_ts <= now_ts < end_ts and remaining != 0),
                        "skill_level": bp.skill_level,
                        "application_type": (config_data.get("application_types") or [None])[0],
                        "prices": [{
                            "value": "default",
                            "label": prod.chinese_name or prod.name,
                            "price_cents": bp.price_cents,
                        }],
                    })
                continue
            # v2 多产品：H3C 批次按科目展开
            if vendor == "h3c" and plan.product_type is None and batch is not None:
                from app.domain.h3c.src.index import H3cBatchProduct
                remaining = max(0, plan.capacity - occupied.get(plan.id, 0)) if plan.capacity else -1
                batch_products = (await db.execute(
                    select(H3cBatchProduct, CertProduct)
                    .join(CertProduct, CertProduct.id == H3cBatchProduct.product_id)
                    .where(
                        H3cBatchProduct.batch_id == batch.id,
                        CertProduct.deleted_at.is_(None),
                    )
                    .order_by(H3cBatchProduct.id)
                )).all()
                now_ts, start_ts, end_ts = datetime.now(timezone.utc), utc(plan.apply_start), utc(plan.apply_end)
                for bp, prod in batch_products:
                    result.append({
                        "id": batch.id, "plan_id": plan.id, "batch_product_id": bp.id, "subject_id": prod.code, "name": plan.name,
                        "status": plan.status, "apply_start": plan.apply_start, "apply_end": plan.apply_end,
                        "exam_date": plan.exam_date,
                        "exam_location": None if vendor == "h3c" else plan.exam_location,
                        "remaining_count": remaining if plan.capacity else -1, "capacity": plan.capacity,
                        "can_apply": bool(plan.status == "published" and start_ts and end_ts and start_ts <= now_ts < end_ts and (remaining != 0 if plan.capacity else True)),
                        "prices": [
                            {"value": "coupon", "label": "考券报名", "price_cents": prod.coupon_price_cents or 0},
                            {"value": "student", "label": "学生报名", "price_cents": prod.student_price_cents or 0},
                            {"value": "full", "label": "全额报名", "price_cents": prod.full_price_cents or 0},
                        ],
                    })
                continue
            if vendor == "sangfor":
                from app.services.sangfor_catalog import DIRECTIONS
                if not admin and plan.product_type not in DIRECTIONS:
                    continue
            remaining = max(0, plan.capacity - occupied.get(plan.id, 0)) if plan.capacity else -1
            now, start, end = datetime.now(timezone.utc), utc(plan.apply_start), utc(plan.apply_end)
            supported = True
            if vendor == "renshe":
                config = plan.renshe_config or {}
                renshe_entry_configs[(plan.id, 0)] = config
                supported = config.get("qualification_rule") in {"related_major_graduated_degree_v1", "documented_employment_v1", "level_five_employment_v1", "level_three_v1"} and config.get("reporting_policy", {}).get("contract_version") == 2
            # v2: H3C 统一从产品级读取（批次级三列已废弃同步）
            # 用已加载的 products 列表按 code 匹配，匹配不到 fallback 批次级
            _prod = next((item for item in products if item.code == plan.product_type), None) if plan.product_type else None
            prices = [{"value": "coupon", "label": "考券报名", "price_cents": (_prod.coupon_price_cents if _prod else 0) or 0}, {"value": "student", "label": "学生报名", "price_cents": (_prod.student_price_cents if _prod else 0) or 0}, {"value": "full", "label": "全额报名", "price_cents": (_prod.full_price_cents if _prod else 0) or 0}] if vendor == "h3c" else [{"value": batch.level if vendor == "nisp" else "default", "label": f"NISP{batch.level}级" if vendor == "nisp" else plan.application_type if vendor == "renshe" else "报名费", "price_cents": (batch.level1_price_cents if batch.level == "1" else batch.level2_price_cents) if vendor == "nisp" else plan.price_cents}]
            result.append({"id": batch.id if batch else plan.id, "plan_id": plan.id, "subject_id": plan.product_type, "name": plan.name,
                "status": plan.status, "apply_start": plan.apply_start, "apply_end": plan.apply_end, "exam_date": plan.exam_date,
                "exam_location": None if vendor == "h3c" else plan.exam_location,
                "remaining_count": remaining, "capacity": plan.capacity,
                "can_apply": bool(supported and plan.status == "published" and start and end and start <= now < end and remaining != 0),
                "level": batch.level if vendor == "nisp" else None, "skill_level": plan.skill_level if vendor == "renshe" else None,
                "application_type": plan.application_type if vendor == "renshe" else None, "prices": prices})
        if vendor == "renshe":
            groups = {}
            for item in result:
                key = (item["id"], item["subject_id"], item.get("skill_level") or "")
                groups.setdefault(key, []).append(item)
            for entries in groups.values():
                conditions = _renshe_conditions(entries, renshe_entry_configs)
                for item in entries:
                    item["conditions"] = conditions
        return {"vendor": vendor, "title": LABELS[vendor], "introduction": DEFAULT_TEXT[vendor],
            "subjects": [{"id": item.code, "name": item.chinese_name or item.name, "description": item.description} for item in products], "batches": jsonable_encoder(result)}

    async def get_content(self, vendor, plan_id=None):
        async with get_db_ctx() as db:
            await self._check_plan(db, vendor, plan_id)
            row = await content_record(db, vendor, plan_id)
            return {**(row.content if row else default_content(vendor, batch=bool(plan_id))), "version": row.version if row else 0}

    @staticmethod
    async def _check_plan(db, vendor, plan_id):
        if plan_id is not None:
            plan = await db.get(Plan, plan_id)
            product = None
            if plan is not None and plan.product_type is None and vendor == "h3c":
                from app.domain.h3c.src.index import H3cBatchProduct

                product = await db.scalar(
                    select(CertProduct)
                    .join(H3cBatchProduct, H3cBatchProduct.product_id == CertProduct.id)
                    .join(H3cExamBatch, H3cExamBatch.id == H3cBatchProduct.batch_id)
                    .where(
                        H3cExamBatch.plan_id == plan.id,
                        CertProduct.type == vendor,
                        CertProduct.deleted_at.is_(None),
                    )
                    .limit(1)
                )
            elif plan is not None:
                product = await db.scalar(
                    select(CertProduct).where(
                        CertProduct.code == plan.product_type,
                        CertProduct.type == vendor,
                        CertProduct.deleted_at.is_(None),
                    )
                )
            if product is None:
                raise NotFoundException("该认证的批次")

    async def update_content(self, vendor, data, admin_id, plan_id=None):
        try:
            async with get_db_ctx() as db:
                async with db.begin():
                    await self._check_plan(db, vendor, plan_id)
                    # Serialize creation and updates across the same vendor, including empty scopes.
                    await db.execute(select(CertProduct.id).where(CertProduct.type == vendor).order_by(CertProduct.id).with_for_update())
                    row = await content_record(db, vendor, plan_id, lock=True)
                    if data.version != (row.version if row else 0):
                        raise ConflictException("须知配置已更新，请刷新并核对后保存")
                    content = JourneyContent.model_validate(data.model_dump(exclude={"version"})).model_dump()
                    for block in content["blocks"]:
                        if block["type"] != "image":
                            continue
                        # The editor only binds uploaded images; do not fetch arbitrary remote URLs.
                        from app.services.upload import UploadService
                        from PIL import Image
                        prefix = "/api/media/"
                        if not block["url"].startswith(prefix):
                            raise BusinessException("须知图片请通过上传入口选择JPG或PNG文件")
                        path = UploadService.get_file_path(block["url"][len(prefix):])
                        try:
                            if path.stat().st_size > 5 * 1024 * 1024:
                                raise BusinessException("须知图片不能超过5MB")
                            with Image.open(path) as image:
                                if image.format not in {"JPEG", "PNG"}:
                                    raise BusinessException("须知图片仅支持JPG、PNG实际文件")
                                image.verify()
                        except (OSError, ValueError, Image.DecompressionBombError) as error:
                            raise BusinessException("须知图片不存在或内容损坏，请重新上传") from error
                    if row is None:
                        row = CertificationJourneyContent(scope=content_scope(vendor, plan_id), vendor=vendor, plan_id=plan_id, content=content, version=1, updated_by=admin_id)
                        db.add(row)
                    else:
                        row.content, row.version, row.updated_by = content, row.version + 1, admin_id
                    await db.flush()
                    return {**content, "version": row.version}
        except IntegrityError as error:
            raise ConflictException("须知配置已更新，请刷新并核对后保存") from error

    async def notice(self, vendor, batch_id, registration_type=None, batch_project_id=None):
        async with get_db_ctx() as db:
            return await self.notice_in_db(
                db, vendor, batch_id, registration_type,
                batch_project_id=batch_project_id,
            )

    async def notice_in_db(
        self, db, vendor, batch_id, registration_type=None, batch_project_id=None
    ):
        catalog = await self.catalog_in_db(db, vendor)
        batch = next((
            item for item in catalog["batches"]
            if item["id"] == batch_id
            and (
                batch_project_id is None
                or item.get("batch_project_id") == batch_project_id
            )
        ), None)
        if not batch or not batch["can_apply"]:
            raise BusinessException("该批次已截止、下架、名额已满或暂不可报名，请重新选择")
        price = next((item for item in batch["prices"] if item["value"] == registration_type), None)
        if price is None and registration_type is None and len(batch["prices"]) == 1:
            price = batch["prices"][0]
        if price is None:
            raise BusinessException("请先选择本批次的报名方式")
        plan = await db.get(Plan, batch["plan_id"])
        requirements_config = plan.renshe_config
        project_config_id = None
        if vendor == "renshe":
            if batch.get("batch_project_id"):
                from app.domain.renshe.src.index import RensheBatchProject

                project = await db.get(
                    RensheBatchProject, batch["batch_project_id"]
                )
                project_config_id = project.config_id if project else None
            from app.services.renshe_reporting import resolve_contract
            requirements_config = (
                await resolve_contract(db, plan, project_config_id)
            )["config"]
        general = await content_record(db, vendor)
        supplement = await content_record(db, vendor, plan.id)
        subject = next(item for item in catalog["subjects"] if item["id"] == batch["subject_id"])
        # Dynamic occupancy must not invalidate every user's confirmation; capacity/window/rules must.
        fixed_batch = {key: value for key, value in batch.items() if key not in {"remaining_count", "can_apply"}}
        material_limits = {}
        batch_model = {"h3c": H3cExamBatch, "nisp": NispExamBatch}.get(vendor)
        if batch_model:
            domain_batch = await db.scalar(select(batch_model).where(batch_model.plan_id == plan.id))
            material_limits = {"max_material_bytes": domain_batch.max_material_bytes}
        snapshot = {"vendor": vendor, "subject": subject, "batch": fixed_batch, "price": price,
            "notice": general.content if general else default_content(vendor),
            "supplement": supplement.content if supplement else default_content(vendor, batch=True),
            "batch_description": plan.description or "",
            "registration_notice": plan.registration_notice or "",
            "batch_project_id": batch.get("batch_project_id"),
            "exam_org_name": plan.exam_org_name or "",
            "exam_org_code": plan.exam_org_code or "",
            "exam_date_note": plan.exam_date_note or "",
            "requirements": requirements_config if vendor == "renshe" else material_limits}
        # Internal Renshe export/storage rules are hashed, never exposed to anonymous readers.
        digest = notice_digest(snapshot)
        public = {key: value for key, value in snapshot.items() if key != "requirements"}
        for key in ("notice", "supplement"):
            public[key] = {field: snapshot[key][field] for field in ("title", "blocks")}
        requirements = []
        if vendor == "renshe":
            config = requirements_config or {}
            profile = config.get("rule_profile") or {}
            requirements = [*profile.get("source_conditions", []), *profile.get("project_limits", [])]
            requirements.extend(f"{item.get('name', item['kind'])}：{'必交' if item.get('required') else '按申报情况提供'}" for item in config.get("materials", []))
        elif vendor == "h3c":
            requirements = [{"coupon": "考券报名：填写考券号，上传对应考券证明图片。", "student": "学生报名：有学信网验证码时，填写验证码并上传身份证人像面；无验证码时，上传学院盖章的学籍证图片。", "full": "全额报名：无需考券或学生资格证明。"}[price["value"]]]
        return {**jsonable_encoder(public), "requirements_summary": requirements, "notice_hash": digest, "_snapshot": jsonable_encoder(snapshot)}


async def confirmed_notice(
    db, *, vendor, batch_id, notice_hash, registration_type=None, batch_project_id=None
):
    current = await CertificationJourneyService().notice_in_db(
        db, vendor, batch_id, registration_type, batch_project_id=batch_project_id
    )
    if notice_hash != current["notice_hash"]:
        raise ConflictException("报名须知、费用或批次要求已变化，请重新阅读并确认；已填资料仍保留")
    return {**current["_snapshot"], "notice_hash": notice_hash, "confirmed_at": datetime.now(timezone.utc).isoformat()}


STAGE_WORD_BY_VENDOR = {"h3c": "终审", "nisp": "终审", "sangfor": "外审", "renshe": "外审"}
SANGFOR_REVIEW_LABELS = {
    "approve": "初审通过",
    "return": "初审退回补正",
    "final_approve": "外审通过",
    "final_return": "外审退回补正",
}


def journey_stages(vendor: str) -> list[str]:
    return ["已提交", "核账", "初审", STAGE_WORD_BY_VENDOR.get(vendor, "终审"), "办理完成"]


def progress_state(status, *, order_status, offline_status=None, payment_channel="bank_transfer", refunded=False, frozen=False, vendor="h3c"):
    """No percentages; exceptions take priority over normal stage completion."""
    if refunded or order_status == "refunded" or status == "refunded_closed":
        return {"stage": None, "exception": True, "label": "已退款", "description": "本次报名已退款，正常审核流程已停止。", "action": "contact"}
    if frozen or status in {"refund_processing", "pending_refund_confirmation"}:
        return {"stage": None, "exception": True, "label": "退款处理中", "description": "请查看退款进展或联系管理员，正常审核流程已暂停。", "action": "payment"}
    if offline_status == "exception":
        return {"stage": None, "exception": True, "label": "资金异常", "description": "当前收款存在异常，请查看付款详情并联系管理员。", "action": "payment"}
    if status in {"cancelled", "closed"} or order_status == "closed":
        return {"stage": None, "exception": True, "label": "已关闭", "description": "本次报名已关闭，不再继续审核。", "action": "contact"}
    if order_status not in {"paid", "completed"}:
        if payment_channel == "free":
            return {"stage": 0, "exception": False, "label": "报名已提交，请确认零元报名", "description": "本次报名无需转账，请在订单中确认零元报名后进入审核。", "action": "payment"}
        if payment_channel != "bank_transfer":
            return {"stage": 0, "exception": False, "label": "报名已提交，待付款核验", "description": "原支付渠道订单请在付款详情核对，请勿重复转账。", "action": "payment"}
        if offline_status == "returned":
            return {"stage": 1, "exception": True, "label": "转账凭证待补交", "description": "请按退回原因补交转账凭证，并留意转账凭证提交截止。", "action": "payment"}
        if offline_status == "under_review":
            return {"stage": 1, "exception": False, "label": "等待核账", "description": "转账凭证已提交，请等待管理员确认到账。", "action": "payment"}
        return {"stage": 0, "exception": False, "label": "报名已提交，请完成线下转账申报", "description": "请查看收款账户，完成转账并提交转账信息与凭证。", "action": "payment"}
    if status in {"initial_rejected", "external_rejected", "returned", "rejected_awaiting_resubmission"}:
        return {"stage": 3 if status == "external_rejected" else 2, "exception": True, "label": "报名资料待补正", "description": "请按审核原因修改对应资料，补正后重新审核，无需重复付款。", "action": "correct"}
    if status in {"external_approved", "final_approved"}:
        return {"stage": 4, "exception": False, "label": "报名审核通过", "description": "本次报名审核已通过，请留意批次后续安排。", "action": "none"}
    if status in {"approved", "pending_external_review"}:
        stage_word = STAGE_WORD_BY_VENDOR.get(vendor, "终审")
        return {"stage": 3, "exception": False, "label": f"等待后续报送／{stage_word}", "description": "初审已通过，后续报送与审核由管理员办理。", "action": "none"}
    return {"stage": 2, "exception": False, "label": "等待初审", "description": "付款已确认，请等待管理员审核报名资料。", "action": "none"}


async def registration_context(db, vendor, registration_id, user_id):
    from app.domain.h3c.src.index import H3cRegistration
    from app.domain.nisp.src.index import NispRegistration
    from app.domain.renshe.src.index import RensheApplication
    if vendor == "sangfor":
        from app.services.sangfor import registration_status
        order = await db.scalar(select(Order).where(Order.id == registration_id, Order.user_id == user_id))
        if not order or (order.extra_data or {}).get("business_type") != "sangfor":
            raise NotFoundException("报名记录")
        return order, order, registration_status(order)
    model = {"h3c": H3cRegistration, "nisp": NispRegistration, "renshe": RensheApplication}[vendor]
    record = await db.scalar(select(model).where(model.id == registration_id, model.user_id == user_id))
    if record is None:
        raise NotFoundException("报名记录")
    order = await db.scalar(select(Order).where(Order.application_id == record.id, Order.user_id == user_id).order_by(Order.id.desc()).limit(1)) if vendor == "renshe" else await db.get(Order, record.order_id)
    if order is None or order.user_id != user_id:
        raise NotFoundException("已提交报名")
    return record, order, record.status


async def user_journey(vendor, registration_id, user_id):
    from app.models.offline_payment import OfflinePayment, OfflinePaymentAudit, OfflinePaymentSubmission
    from app.services.consultation_group import ConsultationGroupService
    from app.domain.h3c.src.index import H3cReview, H3cFinalReview
    from app.domain.nisp.src.index import NispReview, NispFinalReview
    from app.domain.renshe.src.index import RensheReview
    async with get_db_ctx() as db:
        record, order, status = await registration_context(db, vendor, registration_id, user_id)
        plan = await db.get(Plan, order.plan_id)
        if plan is None:
            raise NotFoundException("认证批次")
        product = None
        if vendor == "h3c" and getattr(record, "batch_product_id", None) is not None:
            from app.domain.h3c.src.index import H3cBatchProduct

            batch_product = await db.get(
                H3cBatchProduct, getattr(record, "batch_product_id")
            )
            if batch_product is not None:
                product = await db.get(CertProduct, batch_product.product_id)
        if vendor == "renshe" and getattr(record, "batch_project_id", None) is not None:
            from app.domain.renshe.src.index import RensheBatchProject

            batch_project = await db.get(
                RensheBatchProject, record.batch_project_id
            )
            if batch_project is not None:
                product = await db.get(CertProduct, batch_project.product_id)
        if product is None:
            product = await db.scalar(
                select(CertProduct).where(CertProduct.code == plan.product_type)
            )
        offline = await db.scalar(select(OfflinePayment).where(OfflinePayment.order_id == order.id))
        submission = await db.scalar(select(OfflinePaymentSubmission).where(OfflinePaymentSubmission.order_id == order.id).order_by(OfflinePaymentSubmission.version.desc()).limit(1))
        refund_approved = await db.scalar(select(OfflinePaymentAudit.id).where(OfflinePaymentAudit.order_id == order.id, OfflinePaymentAudit.action == "admin.generic_refund_approved").limit(1))
        refund_info = None
        if vendor == "h3c":
            from app.domain.h3c.src.index import H3cRefundRequest

            refund = await db.scalar(
                select(H3cRefundRequest)
                .where(H3cRefundRequest.registration_id == registration_id)
                .order_by(H3cRefundRequest.id.desc())
                .limit(1)
            )
            if refund is not None:
                refund_info = {
                    "status": refund.status,
                    "requested_at": refund.requested_at,
                    "approved_at": refund.approved_at,
                    "due_at": None,
                    "rejection_reason": refund.rejection_reason,
                }
        elif vendor == "nisp":
            from app.domain.nisp.src import NispRefundRequest

            refund = await db.scalar(
                select(NispRefundRequest)
                .where(NispRefundRequest.registration_id == registration_id)
                .order_by(NispRefundRequest.id.desc())
                .limit(1)
            )
            if refund is not None:
                refund_info = {
                    "status": refund.status,
                    "requested_at": refund.requested_at,
                    "approved_at": refund.approved_at,
                    "due_at": None,
                    "rejection_reason": refund.rejection_reason,
                }
        elif vendor == "renshe":
            from app.domain.renshe.src.index import RensheRefundRequest

            refund = await db.scalar(
                select(RensheRefundRequest)
                .where(RensheRefundRequest.application_id == registration_id)
                .order_by(RensheRefundRequest.id.desc())
                .limit(1)
            )
            if refund is not None:
                refund_info = {
                    "status": refund.status,
                    "requested_at": refund.requested_at,
                    "approved_at": refund.decided_at,
                    "due_at": refund.due_at,
                    "rejection_reason": refund.rejection_reason,
                }
        state = progress_state(status, vendor=vendor, order_status=order.status, offline_status=order.offline_status, payment_channel=order.payment_channel, frozen=bool(getattr(record, "frozen_at", None) or (refund_approved and order.status in {"paid", "completed"})))
        general, supplement = await content_record(db, vendor), await content_record(db, vendor, plan.id)
        contacts = {}
        account = offline.account_snapshot if offline else {}
        for field in ("contact_name", "contact_phone", "contact_wechat", "service_hours"):
            contacts[field] = ((supplement.content if supplement else {}).get(field) or (general.content if general else {}).get(field) or getattr(plan, field, None) or account.get(field) or "")
        group = None
        if order.status in {"paid", "completed"} and order.offline_status != "exception":
            group_status = {"final_approved": "approved", "returned": "rejected_awaiting_resubmission"}.get(status, status)
            group = await ConsultationGroupService.get_user_group(db, plan=plan, registration_status=group_status)
            if group is None and vendor == "nisp":
                batch = await db.get(NispExamBatch, record.batch_id)
                group = ConsultationGroupService.legacy_nisp_group(batch=batch, plan=plan, registration_status=status) if batch else None
        events = [{"at": order.created_at, "label": "已创建报名"}]
        if order.offline_submitted_at:
            events.append({"at": order.offline_submitted_at, "label": "已提交转账凭证"})
        if order.paid_at:
            events.append({"at": order.paid_at, "label": "付款已确认" if order.price else "零元报名，无需付款"})
        reason = submission.reason if order.offline_status == "returned" and submission else None
        if order.offline_status == "exception" and offline:
            reason = offline.message
        due = offline.deadline if offline and order.status == "pending" else None
        correction_due = getattr(record, "correction_due_at", None) or getattr(record, "resubmission_due_at", None)
        if vendor == "sangfor":
            extra = order.extra_data or {}
            correction_due = extra.get("correction_due_at")
            for review in extra.get("reviews", []):
                label = SANGFOR_REVIEW_LABELS.get(review["action"])
                if label:
                    events.append({"at": review["created_at"], "label": label, "reason": review.get("reason")})
            if status == "returned" and extra.get("reviews"):
                reason = extra["reviews"][-1].get("reason")
        else:
            model = {"h3c": H3cReview, "nisp": NispReview, "renshe": RensheReview}[vendor]
            owner = model.application_id if vendor == "renshe" else model.registration_id
            reviews = list((await db.scalars(select(model).where(owner == registration_id).order_by(model.id))).all())
            for review in reviews:
                stage = "外审" if getattr(review, "stage", None) == "external" else "初审"
                review_reason = getattr(review, "reason", None) or getattr(review, "reason_detail", None)
                events.append({"at": review.reviewed_at, "label": stage + ("通过" if review.decision == "approved" else "退回"), "reason": review_reason})
                if review.decision != "approved" and state["action"] == "correct":
                    reason = review_reason
            if vendor in {"h3c", "nisp"}:
                final_model = H3cFinalReview if vendor == "h3c" else NispFinalReview
                finals = list((await db.scalars(select(final_model).where(final_model.registration_id == registration_id).order_by(final_model.id))).all())
                for review in finals:
                    events.append({"at": review.reviewed_at, "label": "终审通过" if review.decision == "approved" else "终审退回", "reason": getattr(review, "reason_detail", None)})
        if status == "external_rejected":
            state["description"] = "外审退回，请按原因补正资料；补正后需重新初审及报送。"
        if vendor == "renshe" and state["stage"] == 3 and not state["exception"]:
            state["label"] = "等待后续报送／外审"
        events = sorted(jsonable_encoder(events), key=lambda item: item["at"])
        extra_data = order.extra_data or {}
        batch_snapshot: dict = {}
        if vendor == "renshe" and getattr(record, "current_version_id", None):
            from app.domain.renshe.src.index import RensheApplicationVersion

            version = await db.get(
                RensheApplicationVersion, record.current_version_id
            )
            batch_snapshot = (version.batch_snapshot if version else {}) or {}
        def snapshot_value(key: str, fallback):
            if key in batch_snapshot:
                value = batch_snapshot[key]
                return "" if value is None else value
            return fallback or ""

        exam_org_name = snapshot_value("exam_org_name", plan.exam_org_name)
        exam_org_code = snapshot_value("exam_org_code", plan.exam_org_code)
        exam_date_note = snapshot_value("exam_date_note", plan.exam_date_note)
        code_revoked = bool(extra_data.get("sangfor_registration_code_revoked_at"))
        code_value = None if code_revoked else extra_data.get("sangfor_registration_code")
        registration_code = (
            code_value if vendor == "sangfor" else None
        )
        from app.port.config import settings
        registration_code_info = None
        if vendor == "sangfor":
            registration_code_info = {
                "code": code_value,
                "generated_at": extra_data.get("sangfor_registration_code_generated_at"),
                "revoked": code_revoked,
                "activation_url": (settings.SANGFOR_ACTIVATION_URL or None),
                "instructions": [
                    "复制报名码",
                    "前往深信服官网激活页面",
                    "按官网提示完成激活",
                ],
            }
        registered_exam_date = None
        registered_exam_location = None
        latest_exam_date = None
        latest_exam_location = None
        if vendor == "nisp":
            snapshot = getattr(record, "candidate_snapshot", {}) or {}
            registered_exam_date = snapshot.get("exam_date")
            registered_exam_location = snapshot.get("exam_location")
            latest_exam_date = plan.exam_date
            latest_exam_location = plan.exam_location
        return jsonable_encoder({"vendor": vendor, "registration_id": registration_id, "registration_no": getattr(record, "registration_no", None) or order.out_trade_no,
            "registration_code": registration_code,
            "registration_code_info": registration_code_info,
            "registration_notice": plan.registration_notice or "",
            "exam_org_name": exam_org_name,
            "exam_org_code": exam_org_code,
            "exam_date_note": exam_date_note,
            "registered_exam_date": registered_exam_date,
            "registered_exam_location": registered_exam_location,
            "latest_exam_date": latest_exam_date,
            "latest_exam_location": latest_exam_location,
            "order_id": order.id, "subject": product.chinese_name if product else plan.project_name or plan.product_type, "batch_name": plan.name,
            "stages": journey_stages(vendor), "progress": state,
            "refund": refund_info,
            "reason": reason, "apply_end": plan.apply_end, "proof_due_at": due, "correction_due_at": correction_due,
            "events": events, "contact": contacts, "consultation_group": group, "group_message": "负责老师微信在报名资格核验通过后展示；暂不可查看时可联系管理员。"})
