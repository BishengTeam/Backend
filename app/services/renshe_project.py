"""Project capabilities and frozen batch admission policy.

Admission stays frozen on each batch. Exports use the current code contract;
commitment downloads use the project's current uploaded file.
"""

from dataclasses import asdict
from copy import deepcopy
import re
from uuid import uuid4

from sqlalchemy import func, select

from app.adapter.database import get_db_ctx
from app.domain.plan.src.index import Plan
from app.domain.order.src.index import Order
from app.domain.renshe.src.index import (
    EDUCATION_LEVELS,
    MATERIAL_SPECS,
    RENSHE_DEFAULT_PROGRAM,
    RensheAuditLog,
    find_renshe_program,
)
from app.models.cert_product import CertProduct
from app.models.renshe_project import RensheProjectConfig
from app.port.exceptions import BusinessException, ConflictException, NotFoundException
from app.schemas.renshe_project import (
    RensheProjectConfiguration,
    RensheProjectOptionResponse,
    RensheProjectResponse,
    RensheProjectWrite,
)
from app.services.renshe_graduated import (
    RULE, INSTITUTION_TYPES, MATERIALS as GRADUATED_MATERIALS, REVIEW_CHECKS,
    LEGACY_MATERIALS, is_graduated, is_self_reported, policy_errors, activation_errors, review_checks,
)
from app.services.renshe_reporting import (
    ALL_EDUCATION_CODES,
    DEGREE_CONDITION,
    EDUCATIONS,
    EDUCATION_LABELS,
    ETHNICITIES,
    HEADERS,
    OCCUPATIONS,
    POLITICS,
    default_policy,
)
from app.services.renshe_catalog import CURRENT_SELECTION, combinations, find_selection

MATERIAL_NAMES = {
    "work_proof": "工龄证明",
    "id_card_front": "身份证正面",
    "id_card_back": "身份证背面",
    "portrait": "二寸免冠照片",
    "student_card": "学生证",
    "xuexin_registration": "学信网电子注册表",
    "education_proof": "学历证明",
    **LEGACY_MATERIALS,
    **GRADUATED_MATERIALS,
}
FORM_FIELDS = ["contact_phone", "mailing_address", "email"]


def admission_requirements(config: dict | None = None) -> dict:
    """Describe the selected or persisted admission contract, never a global substitute."""
    config = graduated_configuration() if config is None else config
    graduated = is_graduated(config)
    return {
        "rule_profile": config.get("rule_profile", {}),
        "review_checks": review_checks(config) if is_self_reported(config) else {},
        "scope": {
            "occupation_name": config["occupation_name"],
            "occupation_code": config["occupation_code"],
            "skill_level": config["skill_level"],
            "export_skill_level": config["export_skill_level"],
            "application_types": config["application_types"],
            "exam_types": config["exam_types"],
            "qualification_rule": config["qualification_rule"],
        },
        "form_sections": (["本人实名信息（年满16周岁）", "联系信息", "其他报名字段待适配"] if config.get("rule_profile", {}).get("grade") == 5 else []) if config.get("qualification_rule") == "unadapted" else ["本人实名信息", "三级具体申报路径、对应的证书、职称或毕业学历及工作经历" if config.get("qualification_rule") == "level_three_v1" else "毕业学历信息" if graduated else "文化程度、实际工作经历（无前置证书）" if config.get("qualification_rule") == "level_five_employment_v1" else "文化程度、工作经历及技能证书" if is_self_reported(config) else "学生资料", "联系信息", "报送模板要求的其他实际信息"],
        "education_options": [
            {"value": value, "label": EDUCATION_LABELS.get(value, value)}
            for value in config.get("education_levels", [])
        ],
        "institution_types": [
            {"value": value, "label": INSTITUTION_TYPES.get(value, value)}
            for value in config.get("institution_types", [])
        ],
        "materials": [
            {
                **item,
                "max_size_bytes": int(item.get("max_bytes") or MATERIAL_SPECS[item["kind"]].max_bytes) if item["kind"] in MATERIAL_SPECS else 0,
            }
            for item in config["materials"]
        ],
        "notes": [
            ("三级须按具体申报路径核验资格、材料及导出条件；涉及学历只接受已取得毕业证，技工院校培养层次及评估论证情况逐项初审核验。" if config.get("qualification_rule") == "level_three_v1" else "文化程度选项用于考生如实填报；资格由毕业证、院校类型、专业和初审共同判断。"
             if graduated or config.get("qualification_rule") == "level_three_v1" else "五级工龄型：年龄使用本人实名资料按首次正式提交日期核验；不设置最低工作年数或前置证书，报名及导出均使用工龄型。" if config.get("rule_profile", {}).get("grade") == 5 else "按实际工作经历及证书提交，职业关联、证明和社保由初审逐项核验。" if is_self_reported(config) else "该组合尚未适配，所需字段与材料不得借用其他组合。" if config.get("qualification_rule") == "unadapted" else "历史项目保留其实际学生资料及学历要求，不自动切换至新学历型规则。"),
            "新批次使用当前代码规则；已发布批次继续使用创建时冻结的报名要求。",
            "材料格式、大小、数量和必填性由服务端强制校验。",
        ],
    }


def default_configuration() -> dict:
    program = asdict(RENSHE_DEFAULT_PROGRAM)
    return {
        **{
            key: program[key]
            for key in (
                "occupation_name",
                "occupation_code",
                "skill_level",
                "export_skill_level",
                "qualification_rule",
            )
        },
        "exam_types": [program["exam_type"]],
        "application_types": [program["application_type"]],
        "education_levels": sorted(EDUCATION_LEVELS),
        "form_fields": list(FORM_FIELDS),
        "materials": [
            {
                "kind": kind,
                "name": MATERIAL_NAMES[kind],
                "required": True,
                "extensions": sorted(spec.extensions),
                "max_count": 1,
            }
            for kind, spec in MATERIAL_SPECS.items() if kind in {
                "id_card_front", "id_card_back", "portrait", "student_card", "xuexin_registration", "education_proof"
            }
        ],
        "export_template": "renshe_registration_v1",
        "field_mapping": {},
        "attachment_layout": "by_candidate",
    }


def graduated_configuration(selection: dict | None = None) -> dict:
    selection = find_selection(CURRENT_SELECTION) if selection is None else selection
    if not selection["adapted"] or selection["application_type"] != "学历型":
        raise BusinessException("该组合尚未适配，不能套用学历型规则")
    config = default_configuration()
    config.update(
        **{key: selection[key] for key in ("occupation_name", "occupation_code", "skill_level", "export_skill_level")},
        application_types=[selection["application_type"]],
        selection_id=selection["selection_id"],
        rule_profile=deepcopy(selection),
        qualification_rule=RULE,
        institution_types=list(selection["institution_types"]),
        reporting_policy=default_policy(),
        education_levels=list(EDUCATIONS),
        materials=[{
            "kind": kind, "name": name, "required": True,
            "extensions": sorted(MATERIAL_SPECS[kind].extensions), "max_count": 1,
        } for kind, name in LEGACY_MATERIALS.items()],
        export_template="renshe_graduated_v1",
        attachment_layout="flat",
    )
    return config


def _apply_configured_selection(selection: dict, config: dict) -> None:
    """Overlay admin-configured texts, materials and review checks on the fixed rules."""
    profile = config.setdefault("rule_profile", {})
    profile["configured"] = True
    if selection["grade"] == 3:
        paths = profile.get("admission_paths") or []
        for path in paths:
            path["configured"] = True
        union: dict[str, dict] = {}
        for path in paths:
            for item in path.get("materials") or []:
                union.setdefault(item["kind"], {**deepcopy(item), "required": True})
        for kind, entry in union.items():
            entry["required"] = all(
                any(m.get("kind") == kind and m.get("required", True) for m in (path.get("materials") or []))
                for path in paths
            )
        config["materials"] = list(union.values())
        labels = {item["key"]: item["label"] for path in paths for item in path.get("review_checks", [])}
        checks = {item["key"]: item["description"] for path in paths for item in path.get("review_checks", [])}
        profile["review_checks"] = checks
        profile["check_labels"] = labels
    else:
        config["materials"] = deepcopy(selection.get("materials") or [])
        profile["review_checks"] = {item["key"]: item["description"] for item in selection.get("review_checks") or []}
        profile["check_labels"] = {item["key"]: item["label"] for item in selection.get("review_checks") or []}
        if selection.get("export_condition"):
            profile["export_condition"] = selection["export_condition"]
    normalized: list[dict] = []
    for item in config["materials"]:
        spec = MATERIAL_SPECS[item["kind"]]
        entry = {**item, "required": bool(item.get("required", True)),
                 "extensions": sorted(item.get("extensions") or []),
                 "max_count": 1}
        limit = int(item.get("max_bytes") or spec.max_bytes)
        if limit != spec.max_bytes:
            entry["max_bytes"] = limit
        else:
            entry.pop("max_bytes", None)
        normalized.append(entry)
    config["materials"] = normalized


def selection_configuration(selection: dict) -> dict:
    if selection["grade"] == 3 and selection["adapted"]:
        from app.services.renshe_level_three import configuration
        config = configuration(selection)
    elif selection.get("implementation_ready") and selection["grade"] == 5:
        from app.services.renshe_employment import configuration
        config = configuration(selection)
    elif selection["adapted"]:
        if selection["application_type"] != "学历型":
            from app.services.renshe_employment import configuration
            config = configuration(selection)
        else:
            config = graduated_configuration(selection)
    else:
        # Deliberately empty technical rules: never borrow the default program.
        return RensheProjectConfiguration(
            selection_id=selection["selection_id"], rule_profile=selection,
            occupation_name=selection["occupation_name"], occupation_code=selection["occupation_code"],
            skill_level=selection["skill_level"], export_skill_level=selection["export_skill_level"],
            exam_types=["新考"], application_types=[selection["application_type"]],
            qualification_rule="unadapted", attachment_layout="flat",
        ).model_dump()
    if selection.get("configured"):
        _apply_configured_selection(selection, config)
    return config


def supported_programs(selection_list: list[dict] | None = None) -> list[dict]:
    """Only fully adapted admission/review/export combinations belong here."""
    selection_list = combinations() if selection_list is None else selection_list
    configs = [graduated_configuration()] + [selection_configuration(item) for item in selection_list if item["adapted"] and item["selection_id"] != CURRENT_SELECTION]
    return [
        {
            **{key: config[key] for key in (
                "occupation_name", "occupation_code", "skill_level", "export_skill_level"
            )},
            "config": config,
            "admission_requirements": admission_requirements(config),
        }
        for config in configs
    ]


def _configured_configuration_errors(config: dict) -> list[str]:
    from app.services.renshe_employment import is_employment
    errors: list[str] = []
    profile = config.get("rule_profile") or {}
    if profile.get("configured"):
        if not profile.get("adapted"):
            errors.append("该职业／工种尚未启用或已停用，仅可保存草稿")
        for key, label in (("occupation_name", "职业／工种"), ("occupation_code", "职业代码"),
                           ("skill_level", "技能等级"), ("export_skill_level", "等级导出值")):
            if not str(config.get(key) or "").strip():
                errors.append(f"请填写{label}")
        if not config.get("exam_types") or not set(config["exam_types"]) <= {"新考", "补考"}:
            errors.append("考试类型需要适配；当前支持新考、补考")
        allowed_types = {"工龄型", "复合型", "学历型"}
        if not config.get("application_types") or not set(config["application_types"]) <= allowed_types:
            errors.append("申报类型需要适配")
        if config.get("qualification_rule") not in {
            "related_major_graduated_degree_v1", "documented_employment_v1",
            "level_five_employment_v1", "level_three_v1",
        }:
            errors.append("资格规则尚未适配")
        materials = config.get("materials", [])
        kinds = [item["kind"] for item in materials]
        if not kinds:
            errors.append("请配置材料清单")
        if len(kinds) != len(set(kinds)):
            errors.append("材料类型不能重复")
        for item in materials:
            spec = MATERIAL_SPECS.get(item["kind"])
            limit = item.get("max_bytes")
            if spec is not None and limit is None:
                limit = spec.max_bytes
            if (
                spec is None
                or int(item.get("max_count") or 1) != 1
                or not item.get("extensions")
                or not set(item["extensions"]) <= spec.extensions
                or not isinstance(limit, int) or isinstance(limit, bool)
                or limit <= 0 or limit > spec.max_bytes
            ):
                errors.append(f"材料「{item['name']}」的类型、格式或大小需要适配")
        if config.get("institution_types") and not set(config["institution_types"]) <= set(INSTITUTION_TYPES):
            errors.append("请选择本期支持的院校类型")
        if config.get("qualification_rule") in {"related_major_graduated_degree_v1", "level_three_v1"}:
            if not config.get("institution_types"):
                errors.append("请选择本期支持的院校类型")
        levels = config.get("education_levels", [])
        if not levels or not set(levels) <= set(ALL_EDUCATION_CODES):
            errors.append("请选择已支持的学历范围")
        if set(config.get("form_fields", [])) != set(FORM_FIELDS):
            errors.append("报名字段需要适配；当前必须包含联系电话、通讯地址和邮箱")
        if is_employment(config):
            from app.services.renshe_graduated import commitment_policy
            errors.extend(policy_errors(commitment_policy(config)))
        return list(dict.fromkeys(errors))
    return []


def configuration_errors(config: dict) -> list[str]:
    errors = []
    if (config.get("rule_profile") or {}).get("configured"):
        return _configured_configuration_errors(config)
    if config.get("selection_id"):
        selection = find_selection(config["selection_id"])
        if selection is None or not selection["adapted"]:
            return ["该组合尚未适配，仅可保存草稿"] + (selection["missing"] if selection else ["未找到资料依据"])
        if any(config.get(key) != selection[key] for key in ("occupation_name", "occupation_code", "skill_level", "export_skill_level")) or config.get("application_types") != [selection["application_type"]]:
            return ["报考组合与系统匹配规则不一致，请使用所选职业、等级及申报类型对应的规则"]
        canonical = selection_configuration(selection)

        def _comparable_materials(values):
            return [
                {key: value for key, value in item.items() if not (key == "max_bytes" and value is None)}
                for item in values
            ]

        if any(
            (_comparable_materials(config.get(key)) != _comparable_materials(canonical.get(key))
             if key == "materials" else config.get(key) != canonical.get(key))
            for key in ("qualification_rule", "materials", "form_fields", "education_levels", "institution_types")
        ):
            return ["资格、材料及报名字段须使用服务端匹配规则，不能手工修改"]
    from app.services.renshe_employment import is_employment
    if is_employment(config):
        from app.services.renshe_graduated import commitment_policy
        if not config.get("selection_id"):
            return ["工龄及复合型必须由服务端匹配具体报考组合"]
        if config.get("exam_types") != ["新考"]:
            return ["工龄及复合型须使用已适配的新考批次"]
        return policy_errors(commitment_policy(config))
    for key, label in (
        ("occupation_name", "职业／工种"),
        ("occupation_code", "职业代码"),
        ("skill_level", "技能等级"),
        ("export_skill_level", "等级导出值"),
    ):
        if not str(config.get(key) or "").strip():
            errors.append(f"请填写{label}")
    if not config.get("exam_types") or not set(config["exam_types"]) <= {
        "新考",
        "补考",
    }:
        errors.append("考试类型需要适配；当前支持新考、补考")
    if config.get("application_types") != ["学历型"]:
        errors.append("申报类型需要适配；当前支持学历型")
    graduated = is_graduated(config)
    if not graduated and config.get("qualification_rule") != "related_major_current_graduating_student":
        errors.append("资格规则尚未适配")
    if graduated:
        if not any(all(config.get(key) == program[key] for key in (
            "occupation_name", "occupation_code", "skill_level", "export_skill_level"
        )) for program in supported_programs()):
            errors.append("该职业、等级与申报类型尚未完成适配")
        if not config.get("institution_types") or not set(config["institution_types"]) <= set(INSTITUTION_TYPES):
            errors.append("请选择本期支持的院校类型")
        from app.services.renshe_graduated import commitment_policy
        errors.extend(policy_errors(commitment_policy(config)))
    levels = config.get("education_levels", [])
    if not levels or not set(levels) <= (set(ALL_EDUCATION_CODES) if graduated else EDUCATION_LEVELS):
        errors.append("请选择已支持的学历范围")
    if set(config.get("form_fields", [])) != set(FORM_FIELDS):
        errors.append("报名字段需要适配；当前必须包含联系电话、通讯地址和邮箱")
    materials = config.get("materials", [])
    kinds = [item["kind"] for item in materials]
    if len(kinds) != len(set(kinds)):
        errors.append("材料类型不能重复")
    for item in materials:
        spec = MATERIAL_SPECS.get(item["kind"])
        if (
            spec is None
            or item.get("max_count") != 1
            or not item.get("extensions")
            or not set(item["extensions"]) <= spec.extensions
        ):
            errors.append(f"材料「{item['name']}」的类型、格式或数量需要适配")
    standard_graduated = graduated and set(kinds) == set(GRADUATED_MATERIALS)
    if graduated and not standard_graduated and set(kinds) != set(LEGACY_MATERIALS):
        errors.append("学历型材料清单需要适配")
    if not graduated and not set(kinds) <= {"id_card_front", "id_card_back", "portrait", "student_card", "xuexin_registration", "education_proof"}:
        errors.append("历史学生规则仅支持原六类材料")
    for kind in (
        GRADUATED_MATERIALS
        if standard_graduated
        else LEGACY_MATERIALS
        if graduated
        else ("id_card_front", "id_card_back", "portrait")
    ):
        if not any(item["kind"] == kind and item["required"] for item in materials):
            errors.append(f"{MATERIAL_NAMES[kind]}为必填材料")
    return errors


def _option_key(config: dict) -> str:
    return str(config.get("selection_id") or "legacy")


def name_review_notices(name: str, config: dict, configs: list[dict] | None = None,
                        occupation_names: set[str] | None = None) -> list[str]:
    """Flag explicit conflicting names for humans; never guess a product's identity."""
    configurations = configs or [config]
    own = config.get("occupation_name", "")
    names = occupation_names if occupation_names is not None else {
        item["occupation_name"] for item in combinations()
    }
    mentioned = {item for item in names
                 if item in name and item != own}
    notices = [f"名称包含「{item}」，实际工种为「{own}」，请人工核查，不自动改归属" for item in sorted(mentioned)]
    levels = set(re.findall(r"高级技师|中级工|初级工|高级工|技师|五级|四级|三级|二级|一级", name))
    expected = {
        value
        for item in configurations
        for value in (item.get("skill_level"), item.get("export_skill_level"))
        if value
    }
    if levels - expected:
        configured_levels = "、".join(
            dict.fromkeys(
                f"{item.get('export_skill_level', '')}／{item.get('skill_level', '')}"
                for item in configurations
            )
        )
        notices.append(f"名称等级与实际配置「{configured_levels}」可能不一致，请人工核查")
    types = {value for value in ("学历型", "工龄型", "复合型", "无类型") if value in name}
    expected_types = {
        value
        for item in configurations
        for value in item.get("application_types", [])
    }
    if types - expected_types:
        configured_types = "、".join(
            dict.fromkeys(
                value
                for item in configurations
                for value in item.get("application_types", [])
            )
        )
        notices.append(
            f"名称申报类型与实际配置「{configured_types}」可能不一致，请人工核查"
            if configured_types
            else "名称申报类型与实际配置可能不一致，请人工核查"
        )
    return notices


def batch_configuration(plan: Plan) -> dict:
    config = getattr(plan, "renshe_config", None)
    if config:
        errors = configuration_errors(config)
        if errors:
            raise ConflictException("批次配置不可用：" + "；".join(errors))
        if (
            plan.exam_type not in config["exam_types"]
            or plan.application_type not in config["application_types"]
            or any(
                getattr(plan, key) != config[key]
                for key in ("occupation_name", "occupation_code", "skill_level")
            )
        ):
            raise ConflictException("批次报考属性与固定配置不一致")
        return config
    # Only confirmed legacy combinations can use compatibility reads.
    if (
        plan.product_type == "RS-ZY"
        and all(
            getattr(plan, key, None)
            for key in (
                "occupation_name",
                "occupation_code",
                "skill_level",
                "exam_type",
                "application_type",
            )
        )
        and find_renshe_program(
            occupation_name=plan.occupation_name,
            occupation_code=plan.occupation_code,
            skill_level=plan.skill_level,
            exam_type=plan.exam_type,
            application_type=plan.application_type,
        )
        is not None
    ):
        return default_configuration()
    raise ConflictException("批次缺少有效项目配置，请核实历史归属")


async def is_renshe_plan(db, plan: Plan | None) -> bool:
    if plan is None:
        return False
    if plan.product_type is None:
        from app.domain.renshe.src.index import RensheBatchProject

        return await db.scalar(
            select(RensheBatchProject.id).where(
                RensheBatchProject.plan_id == plan.id
            ).limit(1)
        ) is not None
    product = await db.scalar(
        select(CertProduct).where(CertProduct.code == plan.product_type)
    )
    if product is not None and product.type == "renshe":
        config_id = getattr(plan, "renshe_config_id", None)
        if config_id is not None:
            version = await db.get(RensheProjectConfig, config_id)
            if (
                version is None
                or version.product_id != product.id
                or version.config != plan.renshe_config
            ):
                raise ConflictException("批次配置版本与项目关联不一致")
        return True
    return product is None and plan.product_type == "RS-ZY"


class RensheProjectService:
    @staticmethod
    def capabilities(selection_list: list[dict] | None = None) -> dict:
        from app.services.renshe_export_definition import export_instructions
        selection_list = combinations() if selection_list is None else selection_list
        return {
            "default_config": graduated_configuration(),
            "supported_programs": supported_programs(selection_list),
            "combinations": [
                {**item, "config": selection_configuration(item),
                 "export_instructions": export_instructions(selection_configuration(item)) if item["adapted"] or item.get("implementation_ready") else None,
                 "admission_requirements": admission_requirements(selection_configuration(item))}
                for item in selection_list
            ],
            "templates": {"current": {"label": "当前固定25列报名信息模板", "columns": HEADERS}},
            "material_names": MATERIAL_NAMES,
            "form_fields": FORM_FIELDS,
            "qualification_rules": {
                RULE: "已取得毕业证的本专业或相关专业（学历型，人工核验）",
                "documented_employment_v1": "四级工龄型或五级证书后相关工作满3年的复合型",
                "level_three_v1": "三级按具体申报路径核验工龄、四级证书、初级职称或毕业学历，条件与材料分别匹配",
                "level_five_employment_v1": "五级工龄型：年满16周岁、从事相关职业，不设最低年数，报名及导出均为工龄型",
                "related_major_current_graduating_student": "历史规则：在读应届学生（仅保留历史批次）",
            },
            "institution_types": INSTITUTION_TYPES,
            "review_checks": REVIEW_CHECKS,
            "reporting_contract": {"education_labels": EDUCATION_LABELS, "occupations": OCCUPATIONS, "ethnicities": ETHNICITIES, "political_statuses": POLITICS, "application_condition": DEGREE_CONDITION},
            "admission_requirements": admission_requirements(),
            "export_instructions": export_instructions(),
        }

    @staticmethod
    async def capabilities_async() -> dict:
        from app.services.renshe_occupation import load_combinations
        async with get_db_ctx() as db:
            return RensheProjectService.capabilities(await load_combinations(db))

    @staticmethod
    async def latest(db, product_id: int) -> RensheProjectConfig | None:
        rows = await RensheProjectService.latest_options(db, product_id)
        return rows[0] if rows else None

    @staticmethod
    async def latest_options(db, product_id: int) -> list[RensheProjectConfig]:
        version = await db.scalar(
            select(func.max(RensheProjectConfig.version)).where(
                RensheProjectConfig.product_id == product_id
            )
        )
        if version is None:
            return []
        return list(
            (
                await db.scalars(
                    select(RensheProjectConfig)
                    .where(
                        RensheProjectConfig.product_id == product_id,
                        RensheProjectConfig.version == version,
                    )
                    .order_by(RensheProjectConfig.id)
                )
            ).all()
        )

    @staticmethod
    async def _has_project_references(db, product: CertProduct) -> bool:
        from app.domain.renshe.src.index import RensheBatchProject

        if await db.scalar(
            select(Plan.id).where(Plan.product_type == product.code).limit(1)
        ):
            return True
        return (
            await db.scalar(
                select(RensheBatchProject.id)
                .where(RensheBatchProject.product_id == product.id)
                .limit(1)
            )
            is not None
        )

    async def _response(self, db, product: CertProduct, *, include_template_metadata: bool = True) -> RensheProjectResponse:
        from app.services.renshe_export_definition import export_instructions
        from app.domain.renshe.src.index import RensheBatchProject

        rows = await self.latest_options(db, product.id)
        configs = [row.config for row in rows]
        config = (
            configs[0]
            if configs
            else {**default_configuration(), "occupation_name": "", "skill_level": ""}
        )
        from app.services.renshe_graduated import commitment_policy, verified_template
        from app.services.renshe_occupation import catalog_names
        from app.port.exceptions import StorageUnavailableException
        occupation_names = await catalog_names(db)
        template = commitment_policy(config)["commitment_template"]
        template_error = None
        if template and include_template_metadata:
            try:
                template = verified_template(template)
            except (BusinessException, ConflictException, StorageUnavailableException) as exc:
                template_error = exc.message
        options = []
        validation_errors: list[str] = []
        for row in rows:
            item_config = row.config
            errors = configuration_errors(item_config)
            option = RensheProjectOptionResponse(
                config_id=row.id,
                selection_id=item_config.get("selection_id"),
                skill_level=item_config.get("skill_level", ""),
                export_skill_level=item_config.get("export_skill_level", ""),
                application_types=item_config.get("application_types", []),
                exam_types=item_config.get("exam_types", []),
                config=RensheProjectConfiguration.model_validate(item_config),
                admission_requirements=admission_requirements(item_config),
                export_instructions=(
                    None
                    if item_config.get("qualification_rule") == "unadapted"
                    else export_instructions(item_config)
                ),
                validation_errors=errors,
            )
            options.append(option)
            prefix = (
                f"{'/'.join(option.application_types) or option.skill_level}："
                if len(rows) > 1
                else ""
            )
            for error in errors:
                text = f"{prefix}{error}"
                if text not in validation_errors:
                    validation_errors.append(text)
        if not rows:
            validation_errors = configuration_errors(config)
        return RensheProjectResponse(
            id=product.id,
            code=product.code,
            chinese_name=product.chinese_name,
            description=product.description,
            home_cover_url=product.home_cover_url,
            status=product.renshe_status
            or ("available" if product.is_active and rows else "draft"),
            config_id=rows[0].id if rows else None,
            version=rows[0].version if rows else 0,
            config=RensheProjectConfiguration.model_validate(config),
            admission_requirements=admission_requirements(config),
            export_instructions=None if config.get("qualification_rule") == "unadapted" else export_instructions(config),
            validation_errors=validation_errors,
            batch_count=await db.scalar(
                select(func.count(func.distinct(Plan.id)))
                .select_from(Plan)
                .outerjoin(
                    RensheBatchProject,
                    RensheBatchProject.plan_id == Plan.id,
                )
                .where(
                    (Plan.product_type == product.code)
                    | (RensheBatchProject.product_id == product.id)
                )
            )
            or 0,
            review_notices=name_review_notices(
                product.chinese_name, config, configs=configs or None,
                occupation_names=occupation_names,
            ),
            commitment_template=template,
            commitment_template_error=template_error,
            options=options,
        )

    async def list_projects(
        self, *, public: bool = False
    ) -> list[RensheProjectResponse]:
        async with get_db_ctx() as db:
            stmt = (
                select(CertProduct)
                .where(
                    CertProduct.type == "renshe",
                    CertProduct.deleted_at.is_(None),
                )
                .order_by(CertProduct.sort_order, CertProduct.id)
            )
            if public:
                stmt = stmt.where(
                    CertProduct.is_active.is_(True),
                    CertProduct.renshe_status == "available",
                )
            else:
                stmt = stmt.where(func.coalesce(CertProduct.renshe_status, "") != "archived")
            products = (await db.execute(stmt)).scalars().all()
            return [await self._response(db, product, include_template_metadata=not public) for product in products]

    async def save_commitment_template(self, product_id: int, data, *, admin_id: int) -> RensheProjectResponse:
        from app.services.renshe_graduated import verified_template
        async with get_db_ctx() as db:
            product = await db.scalar(select(CertProduct).where(
                CertProduct.id == product_id,
                CertProduct.type == "renshe",
                CertProduct.deleted_at.is_(None),
            ).with_for_update())
            if product is None:
                raise NotFoundException("人社报考项目")
            latest_rows = await self.latest_options(db, product.id)
            if not latest_rows:
                raise ConflictException("请先完善并保存人社产品草稿")
            current_version = latest_rows[0].version
            if data.expected_version != current_version:
                raise ConflictException("产品配置已被其他管理员修改，请刷新后核对模板再保存")
            template = verified_template(data.commitment_template.model_dump(exclude_none=True))
            configs = [deepcopy(row.config) for row in latest_rows]
            for config in configs:
                config["commitment_template"] = template
            version_no = current_version
            if any(config != row.config for config, row in zip(configs, latest_rows)):
                version_no += 1
                for config in configs:
                    db.add(RensheProjectConfig(
                        product_id=product.id,
                        version=version_no,
                        option_key=_option_key(config),
                        config=config,
                    ))
            db.add(RensheAuditLog(actor_type="admin", actor_id=admin_id, action="project.commitment_template.update",
                object_type="cert_product", object_id=product.id, result="succeeded",
                summary={"version": version_no, "sha256": template["sha256"], "filename": template["filename"]}))
            await db.commit()
            return await self._response(db, product)

    async def save(
        self, data: RensheProjectWrite, *, product_id: int | None = None, admin_id: int
    ) -> RensheProjectResponse:
        from app.services.renshe_graduated import commitment_policy
        admission_keys = (
            "qualification_rule",
            "occupation_name",
            "occupation_code",
            "skill_level",
            "education_levels",
            "institution_types",
            "materials",
            "exam_types",
            "application_types",
        )
        async with get_db_ctx() as db:
            from app.services.renshe_occupation import load_combinations
            catalog = await load_combinations(db)
            product = None
            if product_id is not None:
                product = await db.scalar(
                    select(CertProduct)
                    .where(
                        CertProduct.id == product_id,
                        CertProduct.type == "renshe",
                        CertProduct.deleted_at.is_(None),
                    )
                    .with_for_update()
                )
                if product is None:
                    raise NotFoundException("人社报考项目")
            if product is None:
                code = "RS-" + uuid4().hex[:24].upper()
                product = CertProduct(
                    type="renshe",
                    code=code,
                    name=code.lower().replace("-", "_"),
                    chinese_name=data.chinese_name,
                )
                db.add(product)
            await db.flush()
            latest_rows = await self.latest_options(db, product.id)
            latest_configs = [deepcopy(row.config) for row in latest_rows]
            previous_template = (
                commitment_policy(latest_configs[0])["commitment_template"]
                if latest_configs
                else None
            )

            def carry_template(config: dict) -> dict:
                if previous_template is not None:
                    config["commitment_template"] = deepcopy(previous_template)
                return config

            selection_ids = (
                data.selection_ids
                if data.selection_ids is not None
                else ([data.selection_id] if data.selection_id is not None else None)
            )
            if selection_ids is not None:
                ids = list(dict.fromkeys(selection_ids))
                if not ids:
                    raise BusinessException("请选择职业／工种和技能等级")
                selections = []
                for selection_id in ids:
                    selection = next((item for item in catalog if item["selection_id"] == selection_id), None)
                    if selection is None:
                        raise BusinessException("未找到该报考组合的资料依据，请重新选择")
                    selections.append(selection)
                if len({item["occupation_key"] for item in selections}) != 1:
                    raise BusinessException("同一报考项目只能包含同一个职业／工种")
                configs: list[dict] = []
                for selection in selections:
                    config = selection_configuration(selection)
                    configs.append(carry_template(config))
            elif data.occupation_code is not None:
                selection_changed = not latest_configs or any(
                    latest_configs[0].get(key) != getattr(data, key)
                    for key in ("occupation_code", "skill_level")
                )
                if not selection_changed:
                    configs = latest_configs
                else:
                    import inspect
                    programs = (
                        supported_programs(catalog)
                        if len(inspect.signature(supported_programs).parameters) else supported_programs()
                    )
                    program = next(
                        (
                            item
                            for item in programs
                            if item["occupation_code"] == data.occupation_code
                            and item["skill_level"] == data.skill_level
                        ),
                        None,
                    )
                    if program is None:
                        raise BusinessException("该职业或等级尚未适配，请选择能力目录中的已适配组合")
                    configs = [carry_template(deepcopy(program["config"]))]
            elif data.config is not None:
                config = data.config.model_dump()
                if config.get("selection_id"):
                    from app.services.renshe_catalog import find_selection as legacy_find_selection
                    selected = legacy_find_selection(config["selection_id"])
                    if selected is not None:
                        # Historical full-config payloads keep the static rule
                        # profile they were authored against.
                        config["rule_profile"] = selected
                    else:
                        db_selected = next((item for item in catalog if item["selection_id"] == config["selection_id"]), None)
                        if db_selected is None:
                            raise BusinessException("未找到该报考组合的资料依据")
                        generated = selection_configuration(db_selected)
                        if config.get("commitment_template") is not None:
                            generated["commitment_template"] = config["commitment_template"]
                        config = generated
                config["commitment_template"] = commitment_policy(config)["commitment_template"]
                config.update(
                    export_template=(
                        "renshe_graduated_v1" if is_self_reported(config) else "renshe_registration_v1"
                    ),
                    field_mapping={},
                    attachment_layout="flat",
                )
                if is_self_reported(config):
                    config["reporting_policy"] = default_policy()
                else:
                    config.pop("institution_types", None)
                    config.pop("reporting_policy", None)
                configs = [config]
            elif latest_configs:
                configs = latest_configs
            else:
                raise BusinessException("请选择已适配的职业／工种和技能等级")
            if "commitment_template" in data.model_fields_set:
                for config in configs:
                    config["commitment_template"] = deepcopy(data.commitment_template)
            errors: list[str] = []
            for config in configs:
                for error in configuration_errors(config):
                    if error not in errors:
                        errors.append(error)
            if data.status == "available" and errors:
                raise BusinessException("项目配置不可用：" + "；".join(errors))
            admission_changed = not latest_configs or [
                {key: config.get(key) for key in admission_keys} for config in latest_configs
            ] != [
                {key: config.get(key) for key in admission_keys} for config in configs
            ]
            if data.status == "available" and (admission_changed or product.renshe_status != "available"):
                activation: list[str] = []
                for config in configs:
                    for error in activation_errors(config):
                        if error not in activation:
                            activation.append(error)
                if activation:
                    raise BusinessException("；".join(activation))
            elif data.status == "available":
                from app.services.renshe_graduated import template_path

                for config in configs:
                    if not is_self_reported(config):
                        continue
                    policy = commitment_policy(config)
                    if policy["commitment_template"]:
                        template_path(policy)
            latest_version = latest_rows[0].version if latest_rows else 0
            if latest_rows and data.expected_version != latest_version:
                raise ConflictException("项目配置已更新，请刷新后重试")
            if latest_configs and any(
                latest_configs[0].get(key) != configs[0].get(key)
                for key in ("occupation_name", "occupation_code", "skill_level")
            ):
                if await self._has_project_references(db, product):
                    raise BusinessException(
                        "已有关联批次的项目不能更换职业或等级，请新建项目"
                    )
            if not latest_configs or latest_configs != configs:
                version_no = latest_version + 1 if latest_configs else 1
                for config in configs:
                    db.add(RensheProjectConfig(
                        product_id=product.id,
                        version=version_no,
                        option_key=_option_key(config),
                        config=config,
                    ))
            else:
                version_no = latest_version
            changed_fields = (
                [
                    key
                    for key, value in configs[0].items()
                    if not latest_configs or latest_configs[0].get(key) != value
                ]
                if configs
                else []
            )
            product.chinese_name, product.description, product.home_cover_url = (
                data.chinese_name,
                data.description,
                data.home_cover_url,
            )
            product.renshe_status, product.is_active = (
                data.status,
                data.status == "available",
            )
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=admin_id,
                    action="project.save",
                    object_type="cert_product",
                    object_id=product.id,
                    result="succeeded",
                    summary={
                        "status": data.status,
                        "config": configs[0] if configs else None,
                        "changed_fields": changed_fields,
                        "version": version_no,
                    },
                )
            )
            await db.commit()
            return await self._response(db, product)

    async def delete(self, product_id: int, *, admin_id: int) -> None:
        from app.services.recycle_bin import soft_delete_row

        async with get_db_ctx() as db:
            product = await db.scalar(
                select(CertProduct)
                .where(
                    CertProduct.id == product_id,
                    CertProduct.type == "renshe",
                    CertProduct.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if product is None:
                raise NotFoundException("人社报考项目")
            has_references = await self._has_project_references(db, product)
            if not has_references:
                has_references = bool(
                    await db.scalar(
                        select(Order.id).where(Order.product_type == product.code).limit(1)
                    )
                )
            previous_status = product.renshe_status
            product.is_active = False
            if product.renshe_status in {"available", "archived"}:
                product.renshe_status = "disabled"
            soft_delete_row(product)
            db.add(
                RensheAuditLog(
                    actor_type="admin",
                    actor_id=admin_id,
                    action="project.delete",
                    object_type="cert_product",
                    object_id=product.id,
                    result="succeeded",
                    summary={
                        "name": product.chinese_name,
                        "had_references": has_references,
                        "previous_status": previous_status,
                        "recycle_bin": True,
                    },
                )
            )
            await db.commit()

    @classmethod
    async def bind(
        cls,
        db,
        plan: Plan,
        *,
        config_id: int | None = None,
        product_code: str | None = None,
        exam_type: str | None = None,
        application_type: str | None = None,
    ) -> None:
        code = product_code or plan.product_type
        product = await db.scalar(
            select(CertProduct).where(
                CertProduct.code == code,
                CertProduct.type == "renshe",
                CertProduct.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if product is None:
            raise NotFoundException("人社报考项目")
        if not product.is_active or product.renshe_status != "available":
            raise BusinessException("仅可用项目可以创建或更新批次配置")
        if config_id:
            version = await db.get(RensheProjectConfig, config_id)
        else:
            latest = await cls.latest_options(db, product.id)
            if len(latest) != 1:
                raise BusinessException("该项目包含多个申报类型，请选择具体报考组合")
            version = latest[0] if latest else None
        if version is None or version.product_id != product.id:
            raise BusinessException("项目配置版本归属不一致")
        errors = configuration_errors(version.config)
        if getattr(plan, "renshe_config_id", None) != version.id:
            errors.extend(activation_errors(version.config))
        if errors:
            raise BusinessException("项目配置不可用：" + "；".join(errors))
        config = version.config
        exam = exam_type or (
            config["exam_types"][0] if len(config["exam_types"]) == 1 else None
        )
        application = application_type or (
            config["application_types"][0]
            if len(config["application_types"]) == 1
            else None
        )
        if (
            exam not in config["exam_types"]
            or application not in config["application_types"]
        ):
            raise BusinessException("请选择项目支持的考试类型和申报类型")
        (
            plan.product_type,
            plan.renshe_config_id,
            plan.renshe_config,
            plan.project_name,
        ) = code, version.id, dict(config), product.chinese_name
        for key in ("occupation_name", "occupation_code", "skill_level"):
            setattr(plan, key, config[key])
        plan.exam_type, plan.application_type = exam, application
