"""Admin-managed occupation catalog: defaults, validation and project selections.

The static catalog in ``renshe_catalog`` remains the immutable source used to
seed existing occupations and to validate historical (pre-catalog) project
configurations.  Everything configured after this feature is snapshotted into
``RensheProjectConfig.config`` at project save time, so later catalog edits
never rewrite existing projects, batches or application versions.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import re
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.adapter import database as database_module
from app.domain.renshe.src.index import MATERIAL_SPECS, RensheAuditLog
from app.models.renshe_occupation import RensheOccupation, RensheOccupationPath
from app.port.exceptions import BusinessException, NotFoundException
from app.services.renshe_catalog import (
    ADAPTED_DEGREE_OCCUPATIONS,
    CONDITIONS,
    LEVELS,
    OCCUPATIONS,
    RELATED,
    combinations,
)
from app.services.renshe_graduated import INSTITUTION_TYPES
from app.services.renshe_level_three import PATHS as LEVEL_THREE_PATHS

APPLICATION_ORDER = ("工龄型", "复合型", "学历型")
OPEN_GRADES = (5, 4, 3)
CODE_PATTERN = re.compile(r"^\d+(?:-\d+)+$")

# Fixed rule templates: thresholds and validation logic stay in code.  Admin
# only chooses which paths are offered and edits text, materials and checks.
PATH_TEMPLATES: list[dict] = [
    {"grade": 5, "application_type": "工龄型", "path_key": "level5_work",
     "label": "五级工龄型", "qualification_rule": "level_five_employment_v1",
     "years": 0},
    {"grade": 4, "application_type": "工龄型", "path_key": "grade4_work",
     "label": "四级工龄型（满5年）", "qualification_rule": "documented_employment_v1",
     "years": 5, "work": True},
    {"grade": 4, "application_type": "复合型", "path_key": "grade4_composite",
     "label": "四级复合型（五级证书后满3年）", "qualification_rule": "documented_employment_v1",
     "years": 3, "work": True, "skill": True},
    {"grade": 4, "application_type": "学历型", "path_key": "grade4_degree",
     "label": "四级学历型", "qualification_rule": "related_major_graduated_degree_v1",
     "years": 0, "education": True},
] + [
    {"grade": 3, "application_type": spec["type"], "path_key": key,
     "label": label, "qualification_rule": "level_three_v1",
     "years": spec.get("years", 0),
     **{flag: True for flag in ("work", "skill", "title", "education") if spec.get(flag)}}
    for key, spec in LEVEL_THREE_PATHS.items()
    for label in [{
        "work_10": "三级：累计相关工作满10年",
        "skill_4_work_4": "三级：四级证书后满4年",
        "title_work_1": "三级：初级职称后满1年",
        "skill_4_degree": "三级：四级证书加毕业学历",
        "technical_senior": "三级：高级工班及以上毕业",
        "evaluated_college": "三级：经评估论证院校毕业",
    }.get(key, key)]
]
PATH_TEMPLATE_BY_KEY = {item["path_key"]: item for item in PATH_TEMPLATES}
PATH_TEMPLATE_BY_GRADE_TYPE = {
    (item["grade"], item["application_type"]): item for item in PATH_TEMPLATES
}
TEMPLATE_ORDER = {item["path_key"]: index for index, item in enumerate(PATH_TEMPLATES)}
CHECK_LABELS = {
    "identity": "身份一致", "age": "年满16周岁", "occupation": "职业及专业相关性", "employment": "工作年限",
    "work_proof": "工龄证明", "social_security": "社保证明", "photo": "照片规格", "commitment": "签字及手印",
    "certificate": "技能证书及网查", "title": "职称证书及网查", "path": "申报路径一致",
    "graduated": "已取得毕业证", "education": "院校及学历", "major": "专业相关性", "report": "学历核验材料",
    "training": "培养层次", "institution_evaluation": "院校评估论证依据",
}
MATERIAL_LABELS = {
    "id_card_front": "身份证正面", "id_card_back": "身份证背面",
    "registration_portrait": "一寸白底近期证件照（≤500 KB）",
    "work_proof": "工龄证明（单位鲜章、编号、手写内容及经办人信息）",
    "social_security_proof": "社保缴费证明（单位一致、验证码完整且有效）",
    "commitment_letter": "承诺书（本人亲笔签名并按手印）",
    "vocational_qualification_certificate": "职业资格证书及网查截图（合并为同一份JPEG材料）",
    "professional_title_certificate": "初级职称证书及网查截图（合并为同一份JPEG材料）",
    "graduation_certificate": "毕业证书",
    "education_report": "学历核验材料（证书与学历路径为学信网备案表，其他学历路径为学历网查截图PDF）",
}


def templates_payload() -> dict:
    return {
        "grades": [{"value": grade, "label": f"{LEVELS[grade][0]}／{LEVELS[grade][1]}"} for grade in OPEN_GRADES],
        "application_types": list(APPLICATION_ORDER),
        "paths": [
            {**item, **_cached_defaults(item)}
            for item in PATH_TEMPLATES
        ],
        "material_specs": [
            {"kind": kind, "name": MATERIAL_LABELS.get(kind, kind), "extensions": sorted(spec.extensions),
             "max_bytes": spec.max_bytes}
            for kind, spec in MATERIAL_SPECS.items() if kind in MATERIAL_LABELS
        ],
        "institution_types": [{"value": key, "label": label} for key, label in INSTITUTION_TYPES.items()],
    }


def _legacy_config(template: dict) -> tuple[dict, str | None]:
    """Build the legacy canonical config for an adapted information-security path."""
    from app.services.renshe_project import selection_configuration
    from app.services.renshe_catalog import find_selection

    grade, application_type = template["grade"], template["application_type"]
    selection = find_selection(f"information_security:{grade}:{application_type}")
    if selection is None:
        # 五级 only exists for adapted occupations; defaults reuse the same rules.
        selection = next(
            (item for item in combinations()
             if item["grade"] == grade and item["application_type"] == application_type and item["adapted"]),
            None,
        )
    if selection is None:
        raise BusinessException("默认申报规则不存在：" + template["path_key"])
    if grade == 3:
        # Legacy grade-three selections map one application type to six paths,
        # so the canonical config is generated for the application type only.
        selection = {**selection, "adapted": True}
    config = selection_configuration(selection)
    return config, template["path_key"] if grade == 3 else None


@lru_cache(maxsize=None)
def _template_defaults(template_key: str) -> dict:
    template = PATH_TEMPLATE_BY_KEY[template_key]
    return {
        "condition_text": _default_condition(template),
        "materials": _default_materials(template),
        "review_checks": _default_checks(template),
    }


def _cached_defaults(template: dict) -> dict:
    return deepcopy(_template_defaults(template["path_key"]))


def _default_condition(template: dict) -> str:
    grade, application_type = template["grade"], template["application_type"]
    if grade == 3:
        return {
            "work_10": CONDITIONS[3]["工龄型"][0],
            "skill_4_work_4": CONDITIONS[3]["复合型"][0],
            "title_work_1": CONDITIONS[3]["复合型"][1],
            "skill_4_degree": CONDITIONS[3]["复合型"][2],
            "technical_senior": CONDITIONS[3]["学历型"][0],
            "evaluated_college": CONDITIONS[3]["学历型"][1],
        }[template["path_key"]]
    if grade == 4:
        return CONDITIONS[4][application_type][0]
    return CONDITIONS[5][application_type][0]


def _default_materials(template: dict) -> list[dict]:
    config, path_key = _legacy_config(template)
    if path_key:
        from app.services.renshe_level_three import material_requirements
        entries = material_requirements(config, {"qualification_info": {"admission_path": path_key}})
    else:
        entries = config["materials"]
    result = []
    for item in entries:
        spec = MATERIAL_SPECS[item["kind"]]
        result.append({
            "kind": item["kind"], "name": item.get("name") or MATERIAL_LABELS.get(item["kind"], item["kind"]),
            "required": bool(item.get("required", True)),
            "extensions": sorted(spec.extensions),
            "max_bytes": spec.max_bytes, "max_count": 1,
        })
    return result


def _default_checks(template: dict) -> list[dict]:
    from app.services.renshe_graduated import review_checks
    config, path_key = _legacy_config(template)
    checks = review_checks(config, form_data={"qualification_info": {"admission_path": path_key}}) if path_key else review_checks(config)
    return [{"key": key, "label": CHECK_LABELS.get(key, "资格核验"), "description": value}
            for key, value in checks.items()]


def _grade_application_paths(publication: dict) -> list[dict]:
    return [item for item in publication["paths"] if item["grade"] in OPEN_GRADES and item["grade"] != 2]


def validate_material_entry(item: dict) -> None:
    kind = item.get("kind")
    spec = MATERIAL_SPECS.get(kind)
    if spec is None:
        raise BusinessException(f"不支持的材料类型：{kind}")
    extensions = item.get("extensions") or []
    if not extensions or not set(extensions) <= set(spec.extensions):
        raise BusinessException(f"材料「{item.get('name') or kind}」的格式必须来自系统支持的格式")
    max_bytes = item.get("max_bytes")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0 or max_bytes > spec.max_bytes:
        raise BusinessException(f"材料「{item.get('name') or kind}」的大小不能超过系统上限 {spec.max_bytes} 字节")
    if int(item.get("max_count") or 1) != 1:
        raise BusinessException("每类材料当前仅支持上传一份")
    if not str(item.get("name") or "").strip():
        raise BusinessException("材料名称不能为空")


def validate_path_payload(payload: dict, *, require_complete: bool) -> None:
    template = PATH_TEMPLATE_BY_KEY.get(payload.get("path_key"))
    if template is None:
        raise BusinessException("不支持的申报路径")
    if int(payload.get("grade") or 0) != template["grade"] or payload.get("application_type") != template["application_type"]:
        raise BusinessException("申报路径与等级或申报类型不匹配")
    path_key = template["path_key"]
    condition = str(payload.get("condition_text") or "").strip()
    if require_complete and not condition:
        raise BusinessException("请填写申报条件文案")
    materials = payload.get("materials") or []
    seen: set[str] = set()
    for item in materials:
        validate_material_entry(item)
        if item["kind"] in seen:
            raise BusinessException("材料类型不能重复")
        seen.add(item["kind"])
    checks = payload.get("review_checks") or []
    keys: set[str] = set()
    for item in checks:
        key = str(item.get("key") or "").strip()
        if not key or key in keys:
            raise BusinessException("审核检查项的标识不能为空且不能重复")
        if not str(item.get("label") or "").strip() or not str(item.get("description") or "").strip():
            raise BusinessException("审核检查项的名称和说明不能为空")
        keys.add(key)
    if require_complete and not materials:
        raise BusinessException(f"路径「{template['label']}」至少配置一项材料")
    if require_complete and not checks:
        raise BusinessException(f"路径「{template['label']}」至少配置一项审核检查")


def _validate_occupation_payload(payload: dict) -> None:
    for key, label in (("occupation_title", "职业名称"), ("occupation_name", "工种名称"),
                       ("official_code", "职业编码")):
        if not str(payload.get(key) or "").strip():
            raise BusinessException(f"请填写{label}")
    if not CODE_PATTERN.fullmatch(str(payload["official_code"]).strip()):
        raise BusinessException("职业编码格式不正确，应形如 4-04-04-02")
    if len(str(payload["occupation_title"])) > 128 or len(str(payload["occupation_name"])) > 128:
        raise BusinessException("职业或工种名称过长")
    institution_types = payload.get("institution_types") or []
    if not set(institution_types) <= set(INSTITUTION_TYPES):
        raise BusinessException("院校类型不在支持范围内")
    paths = payload.get("paths") or []
    seen: set[tuple[int, str]] = set()
    for item in paths:
        template = PATH_TEMPLATE_BY_KEY.get(item.get("path_key"))
        if template is None:
            raise BusinessException("不支持的申报路径")
        identity = (template["grade"], template["path_key"])
        if identity in seen:
            raise BusinessException("同一路径不能重复配置")
        seen.add(identity)
        validate_path_payload(item, require_complete=bool(item.get("enabled", True)))
    if payload.get("status") == "available":
        enabled = [item for item in paths if item.get("enabled", True)]
        if not enabled:
            raise BusinessException("启用职业工种前至少配置一条启用中的申报路径")
        templates = [PATH_TEMPLATE_BY_KEY[item["path_key"]] for item in enabled]
        if any(item.get("education") for item in templates) and not str(payload.get("related_majors") or "").strip():
            raise BusinessException("存在学历型路径时，必须填写相关专业范围")
        if any(item.get("work") or item.get("skill") or item.get("title") for item in templates) and not str(payload.get("related_occupations") or "").strip():
            raise BusinessException("存在工龄、证书或职称路径时，必须填写相关职业")
        if any(item.get("education") for item in templates) and not institution_types:
            raise BusinessException("存在学历型路径时，必须选择允许的院校类型")


def _default_paths(publication: dict) -> list[dict]:
    return [{
        **deepcopy(template),
        **_cached_defaults(template),
        "export_condition_text": None,
        "enabled": True,
    } for template in PATH_TEMPLATES]


async def ensure_seeded(db) -> None:
    count = await db.scalar(select(func.count(RensheOccupation.id)))
    if count:
        return
    for index, (key, title, trade, code, grades, majors) in enumerate(OCCUPATIONS):
        adapted = key in ADAPTED_DEGREE_OCCUPATIONS
        occupation = RensheOccupation(
            key=key, occupation_title=title, occupation_name=trade, official_code=code,
            related_majors=majors,
            related_occupations=RELATED.get(
                key, RELATED["information_security"] if key in {"network_security", "internet_review"} else "相关职业细则待补齐，不套用其他职业。"
            ),
            institution_types=["technical", "vocational"] + ([] if key == "ai_trainer" else ["general_higher"]),
            status="available" if adapted else "draft", ever_available=adapted, sort_order=index,
        )
        db.add(occupation)
        await db.flush()
        for template in PATH_TEMPLATES:
            if template["grade"] == 5 and 5 not in grades:
                continue
            if template["grade"] in {3, 4} and template["grade"] not in grades:
                continue
            defaults = _cached_defaults(template)
            db.add(RensheOccupationPath(
                occupation_id=occupation.id, grade=template["grade"],
                application_type=template["application_type"], path_key=template["path_key"],
                condition_text=defaults["condition_text"], export_condition_text=None,
                materials=defaults["materials"], review_checks=defaults["review_checks"],
                enabled=True, sort_order=TEMPLATE_ORDER[template["path_key"]],
            ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()


def _path_dict(row: RensheOccupationPath) -> dict:
    template = PATH_TEMPLATE_BY_KEY.get(row.path_key, {})
    return {
        "id": row.id, "grade": row.grade, "application_type": row.application_type,
        "path_key": row.path_key, "label": template.get("label", row.path_key),
        "qualification_rule": template.get("qualification_rule"),
        "condition_text": row.condition_text or "",
        "export_condition_text": row.export_condition_text,
        "materials": deepcopy(row.materials or []),
        "review_checks": deepcopy(row.review_checks or []),
        "enabled": bool(row.enabled), "sort_order": row.sort_order,
    }


def serialize_occupation(occupation: RensheOccupation, paths: list[RensheOccupationPath]) -> dict:
    ordered = sorted(paths, key=lambda row: (TEMPLATE_ORDER.get(row.path_key, 999), row.id))
    return {
        "id": occupation.id, "key": occupation.key,
        "occupation_title": occupation.occupation_title, "occupation_name": occupation.occupation_name,
        "official_code": occupation.official_code,
        "related_majors": occupation.related_majors or "",
        "related_occupations": occupation.related_occupations or "",
        "institution_types": list(occupation.institution_types or []),
        "status": occupation.status, "ever_available": bool(occupation.ever_available),
        "identity_locked": bool(occupation.ever_available),
        "sort_order": occupation.sort_order,
        "paths": [_path_dict(row) for row in ordered],
    }


def _ordered_paths(rows: list[RensheOccupationPath]) -> list[RensheOccupationPath]:
    return sorted(rows, key=lambda row: (TEMPLATE_ORDER.get(row.path_key, 999), row.id))


async def load_combinations(db) -> list[dict]:
    """Translate stored catalog rows into the existing selection contract."""
    await ensure_seeded(db)
    occupations = list((await db.scalars(
        select(RensheOccupation).order_by(RensheOccupation.sort_order, RensheOccupation.id)
    )).all())
    all_paths = list((await db.scalars(
        select(RensheOccupationPath).order_by(RensheOccupationPath.sort_order, RensheOccupationPath.id)
    )).all())
    by_occupation: dict[int, list[RensheOccupationPath]] = {}
    for row in all_paths:
        by_occupation.setdefault(row.occupation_id, []).append(row)
    result: list[dict] = []
    for occupation in occupations:
        rows = by_occupation.get(occupation.id, [])
        for grade in OPEN_GRADES:
            for application_type in APPLICATION_ORDER:
                enabled = [
                    row for row in rows
                    if row.grade == grade and row.application_type == application_type and row.enabled
                    and PATH_TEMPLATE_BY_KEY.get(row.path_key, {}).get("grade") == grade
                    and PATH_TEMPLATE_BY_KEY.get(row.path_key, {}).get("application_type") == application_type
                ]
                if not enabled:
                    continue
                result.append(build_selection(occupation, grade, application_type, _ordered_paths(enabled)))
    # Grades two and one are not configurable/open yet.  Keep their legacy
    # draft-only combinations visible exactly as before.
    known = {item["selection_id"] for item in result}
    for item in combinations():
        if item["selection_id"] not in known:
            result.append(item)
    return result


def _path_materials(row: RensheOccupationPath) -> list[dict]:
    result = []
    for item in row.materials or []:
        spec = MATERIAL_SPECS.get(item.get("kind"))
        if spec is None:
            continue
        result.append({
            "kind": item["kind"], "name": item.get("name") or MATERIAL_LABELS.get(item["kind"], item["kind"]),
            "required": bool(item.get("required", True)),
            "extensions": sorted(item.get("extensions") or spec.extensions),
            "max_bytes": int(item.get("max_bytes") or spec.max_bytes), "max_count": 1,
        })
    return result


def _path_checks(row: RensheOccupationPath) -> list[dict]:
    return [{"key": str(item.get("key")), "label": str(item.get("label") or "资格核验"),
             "description": str(item.get("description") or "")}
            for item in (row.review_checks or []) if item.get("key")]


def build_selection(occupation: RensheOccupation, grade: int, application_type: str,
                    rows: list[RensheOccupationPath]) -> dict:
    export_level, skill_level = LEVELS[grade]
    official = occupation.official_code
    title, trade = occupation.occupation_title, occupation.occupation_name
    occupation_code = f"{official}-{title}-{trade}-{skill_level}" if title != trade else f"{official}-{trade}-{skill_level}"
    templates = [PATH_TEMPLATE_BY_KEY[row.path_key] for row in rows]
    qualification_rule = templates[0]["qualification_rule"]
    source_conditions: list[str] = []
    for row in rows:
        condition = (row.condition_text or "").strip()
        if condition and condition not in source_conditions:
            source_conditions.append(condition)
    adapted = occupation.status == "available" and bool(rows)
    missing: list[str] = []
    if occupation.status == "disabled":
        missing.append("该职业／工种已停用")
    elif occupation.status == "draft":
        missing.append("该职业／工种为草稿，尚未启用")
    for row in rows:
        condition = (row.condition_text or "").strip()
        if not condition:
            adapted = False
            missing.append("申报条件文案缺失")
        if not _path_materials(row):
            adapted = False
            missing.append("材料清单为空")
        if not _path_checks(row):
            adapted = False
            missing.append("审核检查项为空")
    missing = list(dict.fromkeys(missing))
    degree_like = grade == 3 and any(t.get("education") for t in templates) or grade == 4 and application_type == "学历型"
    selection = {
        "selection_id": f"{occupation.key}:{grade}:{application_type}",
        "occupation_key": occupation.key,
        "occupation_title": title, "occupation_name": trade,
        "official_code": official, "grade": grade,
        "skill_level": skill_level, "export_skill_level": export_level,
        "level_label": f"{export_level}／{skill_level}",
        "occupation_code": occupation_code,
        "application_type": application_type,
        "adapted": adapted, "implementation_ready": adapted, "reporting_confirmed": adapted,
        "status": "已适配" if adapted else "未启用",
        "adaptation_status": "已适配" if adapted else ("已停用" if occupation.status == "disabled" else "草稿待启用"),
        "missing": missing,
        "configured": True,
        "qualification_rule": qualification_rule,
        "institution_types": list(occupation.institution_types or []) if degree_like else [],
        "source_conditions": source_conditions,
        "sources": [
            "职业技能等级认定职业工种申报条件.pdf，第1页",
            "职业技能等级认定申报条件相关解答.pdf，第1—9页",
            "后台职业工种目录配置",
        ],
        "references": [],
        "related_majors": occupation.related_majors or "",
        "related_occupations": occupation.related_occupations or "",
        "project_limits": [
            "工作经历须为本职业或资料列明相关职业，重叠时间不重复累计",
            "工龄证明单独提交；证书与网查截图合并在同一份JPEG材料中",
            "申报条件、材料与审核检查项来自后台配置的本工种规则",
        ] if adapted else ["仅可保存草稿，禁止启用、发布及新报名"],
    }
    if grade == 3:
        paths = []
        for row in rows:
            template = PATH_TEMPLATE_BY_KEY[row.path_key]
            materials = _path_materials(row)
            export_condition = (row.export_condition_text or "").strip() or (row.condition_text or "").strip()
            paths.append({
                "id": row.path_key, "type": template["application_type"],
                "years": template.get("years", 0),
                **{flag: True for flag in ("work", "skill", "title", "education") if template.get(flag)},
                "condition": (row.condition_text or "").strip(),
                "export_condition": export_condition,
                "material_kinds": [item["kind"] for item in materials],
                "materials": materials,
                "review_checks": _path_checks(row),
                "check_labels": {item["key"]: item["label"] for item in _path_checks(row)},
                "configured": True,
            })
        selection["admission_paths"] = paths
        # Union (deduplicated) for upload permission and general display.
        union: dict[str, dict] = {}
        for path in paths:
            for item in path["materials"]:
                current = union.get(item["kind"])
                if current is None:
                    union[item["kind"]] = {**item, "required": item.get("required", True)}
                else:
                    current["required"] = current["required"] and item.get("required", True)
        selection["materials"] = list(union.values())
        selection["review_checks"] = _merge_checks([path["review_checks"] for path in paths])
    else:
        row = rows[0]
        selection["materials"] = _path_materials(row)
        selection["review_checks"] = _path_checks(row)
        selection["export_condition"] = (row.export_condition_text or "").strip() or (row.condition_text or "").strip()
    return selection


def _merge_checks(groups: list[list[dict]]) -> list[dict]:
    merged: dict[str, dict] = {}
    for group in groups:
        for item in group:
            merged.setdefault(item["key"], item)
    return list(merged.values())


class RensheOccupationService:
    async def templates(self) -> dict:
        return templates_payload()

    async def list(self) -> list[dict]:
        async with database_module.get_db_ctx() as db:
            await ensure_seeded(db)
            occupations = list((await db.scalars(
                select(RensheOccupation).order_by(RensheOccupation.sort_order, RensheOccupation.id)
            )).all())
            paths = list((await db.scalars(select(RensheOccupationPath))).all())
            grouped: dict[int, list[RensheOccupationPath]] = {}
            for row in paths:
                grouped.setdefault(row.occupation_id, []).append(row)
            return [serialize_occupation(item, grouped.get(item.id, [])) for item in occupations]

    async def get(self, occupation_id: int) -> dict:
        async with database_module.get_db_ctx() as db:
            await ensure_seeded(db)
            occupation = await db.get(RensheOccupation, occupation_id)
            if occupation is None:
                raise NotFoundException("职业／工种")
            paths = list((await db.scalars(
                select(RensheOccupationPath).where(RensheOccupationPath.occupation_id == occupation.id)
            )).all())
            return serialize_occupation(occupation, paths)

    async def create(self, payload: dict, *, admin_id: int) -> dict:
        payload = {**payload, "status": payload.get("status") or "draft"}
        payload["paths"] = payload.get("paths") or _default_paths(payload)
        _validate_occupation_payload(payload)
        async with database_module.get_db_ctx() as db:
            await ensure_seeded(db)
            last = await db.scalar(select(func.max(RensheOccupation.sort_order)))
            occupation = RensheOccupation(
                key="occ_" + uuid4().hex[:12],
                occupation_title=payload["occupation_title"].strip(),
                occupation_name=payload["occupation_name"].strip(),
                official_code=payload["official_code"].strip(),
                related_majors=payload.get("related_majors") or "",
                related_occupations=payload.get("related_occupations") or "",
                institution_types=list(payload.get("institution_types") or []),
                status=payload["status"], ever_available=payload["status"] == "available",
                sort_order=(last or 0) + 1,
            )
            db.add(occupation)
            await db.flush()
            self._write_paths(db, occupation, payload["paths"])
            db.add(RensheAuditLog(
                actor_type="admin", actor_id=admin_id, action="occupation.create",
                object_type="renshe_occupation", object_id=occupation.id, result="succeeded",
                summary={"key": occupation.key, "name": occupation.occupation_name,
                         "status": occupation.status},
            ))
            await db.commit()
            await db.refresh(occupation)
            paths = list((await db.scalars(
                select(RensheOccupationPath).where(RensheOccupationPath.occupation_id == occupation.id)
            )).all())
            return serialize_occupation(occupation, paths)

    def _write_paths(self, db, occupation: RensheOccupation, payload_paths: list[dict]) -> None:
        for index, item in enumerate(payload_paths):
            template = PATH_TEMPLATE_BY_KEY[item["path_key"]]
            materials = []
            for material in item.get("materials") or []:
                materials.append({
                    "kind": material["kind"],
                    "name": str(material.get("name") or MATERIAL_LABELS.get(material["kind"], material["kind"])),
                    "required": bool(material.get("required", True)),
                    "extensions": sorted(str(ext).lower() for ext in material.get("extensions") or []),
                    "max_bytes": int(material.get("max_bytes") or MATERIAL_SPECS[material["kind"]].max_bytes),
                    "max_count": 1,
                })
            checks = [{
                "key": str(item_check["key"]), "label": str(item_check["label"]).strip(),
                "description": str(item_check["description"]).strip(),
            } for item_check in item.get("review_checks") or []]
            db.add(RensheOccupationPath(
                occupation_id=occupation.id, grade=template["grade"],
                application_type=template["application_type"], path_key=template["path_key"],
                condition_text=str(item.get("condition_text") or "").strip(),
                export_condition_text=(str(item.get("export_condition_text")).strip()
                                       if item.get("export_condition_text") else None),
                materials=materials, review_checks=checks,
                enabled=bool(item.get("enabled", True)),
                sort_order=TEMPLATE_ORDER[template["path_key"]],
            ))

    async def update(self, occupation_id: int, payload: dict, *, admin_id: int) -> dict:
        async with database_module.get_db_ctx() as db:
            await ensure_seeded(db)
            occupation = await db.scalar(
                select(RensheOccupation).where(RensheOccupation.id == occupation_id).with_for_update()
            )
            if occupation is None:
                raise NotFoundException("职业／工种")
            existing_paths = list((await db.scalars(
                select(RensheOccupationPath).where(RensheOccupationPath.occupation_id == occupation.id)
            )).all())
            if occupation.ever_available:
                for key in ("occupation_title", "occupation_name", "official_code"):
                    if str(payload.get(key) or "").strip() != getattr(occupation, key):
                        raise BusinessException("该职业／工种已启用过，名称和职业编码不能修改；请新建职业／工种")
            payload = {**payload, "status": payload.get("status") or occupation.status}
            if payload["status"] == "draft" and occupation.ever_available:
                raise BusinessException("已启用过的职业／工种不能退回草稿，可停用")
            if payload.get("paths") is None:
                payload["paths"] = [_path_dict(row) for row in existing_paths]
            _validate_occupation_payload(payload)
            occupation.occupation_title = payload["occupation_title"].strip()
            occupation.occupation_name = payload["occupation_name"].strip()
            occupation.official_code = payload["official_code"].strip()
            occupation.related_majors = payload.get("related_majors") or ""
            occupation.related_occupations = payload.get("related_occupations") or ""
            occupation.institution_types = list(payload.get("institution_types") or [])
            occupation.status = payload["status"]
            if occupation.status == "available":
                occupation.ever_available = True
            for row in existing_paths:
                await db.delete(row)
            await db.flush()
            self._write_paths(db, occupation, payload["paths"])
            db.add(RensheAuditLog(
                actor_type="admin", actor_id=admin_id, action="occupation.update",
                object_type="renshe_occupation", object_id=occupation.id, result="succeeded",
                summary={"key": occupation.key, "name": occupation.occupation_name,
                         "status": occupation.status},
            ))
            await db.commit()
            await db.refresh(occupation)
            paths = list((await db.scalars(
                select(RensheOccupationPath).where(RensheOccupationPath.occupation_id == occupation.id)
            )).all())
            return serialize_occupation(occupation, paths)

    async def delete_draft(self, occupation_id: int, *, admin_id: int) -> None:
        async with database_module.get_db_ctx() as db:
            occupation = await db.scalar(
                select(RensheOccupation).where(RensheOccupation.id == occupation_id).with_for_update()
            )
            if occupation is None:
                raise NotFoundException("职业／工种")
            if occupation.ever_available or occupation.status != "draft":
                raise BusinessException("仅尚未启用过的草稿职业／工种可以删除")
            await db.delete(occupation)
            db.add(RensheAuditLog(
                actor_type="admin", actor_id=admin_id, action="occupation.delete",
                object_type="renshe_occupation", object_id=occupation_id, result="succeeded",
                summary={"key": occupation.key, "name": occupation.occupation_name},
            ))
            await db.commit()


async def catalog_names(db) -> set[str]:
    await ensure_seeded(db)
    return {row for row in (await db.scalars(select(RensheOccupation.occupation_name))).all()}


async def catalog_for_selection(db, selection_id: str | None) -> dict | None:
    if not selection_id:
        return None
    return next((item for item in await load_combinations(db) if item["selection_id"] == selection_id), None)
