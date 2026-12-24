"""The client's 25-column import contract, independent of degree eligibility."""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.port.exceptions import BusinessException, ConflictException

CONTRACT_VERSION = 2
DEGREE_CONDITION = "取得本专业或相关专业的技工院校或中等及以上职业院校、专科及以上普通高等学校毕业证书（含在读应届毕业生）。"
OCCUPATIONS = ["在校学生", "应届毕业生", "职工", "失业人员", "其他"]
EDUCATIONS = {
    "doctorate": "博士",
    "master": "硕士",
    "bachelor": "大学",
    "associate": "大专",
    "secondary_vocational": "中专",
    "vocational_high": "职高",
    "technical_school": "技校",
    "senior_high": "高中",
    "junior_high": "初中",
    "primary": "小学",
}
EDUCATION_LABELS = {
    **EDUCATIONS,
    "higher_vocational": "大专",
    "other": "其他",
}
ALL_EDUCATION_CODES = frozenset(EDUCATION_LABELS)


def education_label(value: str | None) -> str | None:
    if not value:
        return None
    return EDUCATION_LABELS.get(value, value)
POLITICS = [
    "中共党员",
    "中共预备党员",
    "共青团员",
    "民革会员",
    "民盟盟员",
    "民建会员",
    "群众",
    "农工党党员",
    "致公党党员",
    "九三学社社员",
    "台盟盟员",
    "无党派民主人士",
    "民进会员",
]
ETHNICITIES = "汉族 蒙古族 回族 藏族 维吾尔族 苗族 彝族 壮族 布依族 朝鲜族 满族 侗族 瑶族 白族 土家族 哈尼族 哈萨克族 傣族 黎族 傈僳族 佤族 畲族 高山族 拉祜族 水族 东乡族 纳西族 景颇族 柯尔克孜族 土族 达斡尔族 仫佬族 羌族 布朗族 撒拉族 毛南族 仡佬族 锡伯族 阿昌族 普米族 塔吉克族 怒族 乌孜别克族 俄罗斯族 鄂温克族 德昂族 保安族 裕固族 京族 塔塔尔族 独龙族 鄂伦春族 赫哲族 门巴族 珞巴族 基诺族 其他".split()
HEADERS = [
    "姓名",
    "性别",
    "出生日期",
    "证件类型",
    "证件号码",
    "考生来源",
    "文化程度",
    "民族",
    "政治面貌",
    "联系电话",
    "通讯地址",
    "工作单位",
    "从事职业",
    "职业（工种）名称",
    "职业（工种）等级",
    "职称专业名称",
    "职称等级",
    "参加工作日期（入学日期）",
    "职业年限",
    "职业",
    "申报条件",
    "申报类型",
    "考试类型",
    "社保参保单位",
    "电子邮箱",
]
REPORT_FIELDS = {
    "occupation_status",
    "ethnicity",
    "political_status",
    "has_work_experience",
    "work_start_date",
    "enrollment_date",
    "occupation_years",
    "work_unit",
    "social_insurance_unit",
    "candidate_source",
    "social_security_type",
    "appraisal_type",
}
OCCUPATION_CODE = "4-04-04-02-网络与信息安全管理员-信息安全管理员-中级工"


def education_config(frozen: dict) -> dict:
    result = dict(frozen)
    if not is_v2(frozen.get("reporting_policy", {})):
        equivalent = {
            "technical_school": "secondary_vocational",
            "vocational_high": "secondary_vocational",
            "higher_vocational": "associate",
        }
        allowed = {
            equivalent.get(key, key) for key in frozen["education_levels"]
        }
    else:
        allowed = {
            "associate" if key == "higher_vocational" else key
            for key in frozen["education_levels"]
        }
    result["education_levels"] = [key for key in EDUCATIONS if key in allowed]
    return result


def is_v2(policy: dict) -> bool:
    return policy.get("contract_version") == CONTRACT_VERSION


def default_policy() -> dict:
    # Kept for old JSON readers; export settings are maintained in code.
    return {"contract_version": CONTRACT_VERSION}


def validate_reporting(info: dict | None, policy: dict, *, config: dict | None = None) -> dict:
    from app.schemas.renshe import RensheReportingInfo

    try:
        model = RensheReportingInfo.model_validate(info or {})
    except ValueError as exc:
        raise BusinessException(
            "请完整填写从事职业、民族、政治面貌及真实工作经历；日期不得晚于今天"
        ) from exc
    if (
        model.occupation_status not in OCCUPATIONS
        or model.ethnicity not in ETHNICITIES
        or model.political_status not in POLITICS
    ):
        raise BusinessException("从事职业、民族或政治面貌不在模板允许选项中")
    if not model.has_work_experience and model.work_start_date is not None:
        raise BusinessException("未参加过工作时不能填写参加工作日期")
    from app.services.renshe_export_definition import employment_rules

    rules = employment_rules(config)
    if rules["work_date_required"] and model.has_work_experience and model.work_start_date is None:
        raise BusinessException("请填写真实参加工作日期")
    if not model.has_work_experience and model.occupation_years not in (
        None,
        Decimal(0),
    ):
        raise BusinessException("未参加过工作时职业年限不能大于零")
    report_date(model.model_dump(mode="json"), rules)
    if rules["years_rule"] == "required" and model.occupation_years is None:
        raise BusinessException(
            "本批次报送要求填写实际职业年限，不以工龄作为学历型报考门槛"
        )
    if model.occupation_years == 0 and not rules["allow_zero_years"]:
        raise BusinessException(
            "本批次尚不接受零年限报送，请联系管理员核实；不要填写虚假年限"
        )
    return model.model_dump(mode="json")


def report_date(info: dict, rules: dict | None = None) -> str | None:
    from app.services.renshe_export_definition import work_date

    return work_date(info, required=(rules or {}).get("work_date_required", True))


async def resolve_contract(db, plan, config_id: int | None = None) -> dict:
    """Use the current project commitment file; preserve batch admission."""
    from app.models.cert_product import CertProduct
    from app.models.renshe_project import RensheProjectConfig
    from app.services.renshe_graduated import (
        is_self_reported,
        commitment_policy,
    )
    from app.services.renshe_project import batch_configuration

    if config_id is not None:
        row = await db.get(RensheProjectConfig, config_id)
        if row is None:
            raise ConflictException("项目配置版本不存在，请联系管理员")
        frozen = row.config
    else:
        row = None
        frozen = batch_configuration(plan)
    if not is_self_reported(frozen):
        return {
            "config_id": config_id or plan.renshe_config_id,
            "config": {**frozen, "reporting_policy": {"commitment_template": None}},
        }
    product = await db.get(CertProduct, row.product_id) if row is not None else await db.scalar(
        select(CertProduct).where(
            CertProduct.code == plan.product_type, CertProduct.type == "renshe"
        )
    )
    if product is None:
        raise ConflictException("承诺书配置缺少项目归属")
    row = row or await db.scalar(
        select(RensheProjectConfig)
        .where(RensheProjectConfig.product_id == product.id)
        .order_by(
            RensheProjectConfig.version.desc(),
            RensheProjectConfig.id.asc(),
        )
        .limit(1)
    )
    if row is None:
        raise ConflictException("项目尚未配置报考规则，请联系管理员")
    policy = commitment_policy(row.config)
    return {"config_id": row.id, "config": {**row.config, "reporting_policy": policy}}


def public_options(contract: dict, frozen: dict) -> dict:
    from app.services.renshe_export_definition import employment_rules

    config = education_config(frozen)
    policy = contract["config"]["reporting_policy"]
    return {
        "config_id": contract["config_id"],
        "education_levels": config["education_levels"],
        "education_labels": EDUCATION_LABELS,
        "institution_types": config.get("institution_types", []),
        "rule_profile": frozen.get("rule_profile", {}),
        "occupations": OCCUPATIONS,
        "ethnicities": ETHNICITIES,
        "political_statuses": POLITICS,
        "candidate_sources": ["院校学生", "企业职工", "社会人员"],
        "candidate_source": "社会人员",
        "social_security_types": ["城乡居民", "企业职工", "机关事业单位"],
        "appraisal_types": ["初次鉴定", "晋级", "免考"],
        "acquired_occupation_levels": ["学徒工", "五级", "四级", "三级", "二级", "一级", "特级技师", "首席技师"],
        "acquired_title_levels": ["初级职称", "中级职称", "高级职称"],
        "application_condition": (frozen.get("rule_profile", {}).get("source_conditions") or [DEGREE_CONDITION])[0],
        "employment_reporting": employment_rules(frozen),
        "commitment_template": policy["commitment_template"],
    }


def validate_row(values: list, info: dict, policy: dict, *, config: dict | None = None) -> None:
    """Always run before new jobs, including historical versions being retried."""
    required = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 13, 14, 19, 20, 21, 22, 24]
    missing = [
        HEADERS[index]
        for index in required
        if values[index] is None or (isinstance(values[index], str) and not values[index].strip())
    ]
    if missing:
        raise ConflictException("模板必填字段缺失：" + "、".join(missing))
    if (
        values[1] not in {"男", "女"}
        or values[3] != "居民身份证"
        or values[5] not in {"院校学生", "企业职工", "社会人员"}
        or values[6] not in EDUCATION_LABELS.values()
        or values[7] not in ETHNICITIES
        or values[8] not in POLITICS
        or values[12] not in OCCUPATIONS
        or values[14] != (config["export_skill_level"] if config else "四级")
        or values[19] != (config["occupation_code"] if config else OCCUPATION_CODE)
        or values[20] != (config["application_condition"] if config else DEGREE_CONDITION)
        or values[21] not in (config["application_types"] if config else ["学历型"])
        or values[22] not in {"新考", "补考"}
    ):
        raise ConflictException("导出值不符合报名模板的下拉字典")
    try:
        date.fromisoformat(str(values[2]))
        validate_reporting(info, policy, config=config)
    except ValueError as exc:
        raise ConflictException("模板出生日期格式不正确") from exc


async def validate_snapshot(db, plan, form: dict, *, config: dict | None = None) -> dict:
    # Current exports read material snapshots, never historical export policies.
    if not isinstance(form.get("reporting_info"), dict):
        raise ConflictException("该报名版本缺少模板填报信息，请补正后重新初审并导出")
    from app.services.renshe_employment import is_employment
    from app.services.renshe_project import batch_configuration
    from app.services.renshe_graduated import validate_admission
    config = batch_configuration(plan) if config is None else config
    validate_reporting(form["reporting_info"], {}, config=config)
    if is_employment(config):
        try:
            as_of = date.fromisoformat(form["eligibility_snapshot"]["as_of"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ConflictException("该报名缺少提交时的工龄核算快照，请补正后重新审核") from exc
        from app.services.renshe_employment import is_level_five
        age_context = {}
        if is_level_five(config):
            try:
                age_context = {"verified_birth_date": form["eligibility_snapshot"]["birth_date"], "age_as_of": date.fromisoformat(form["eligibility_snapshot"]["age_as_of"])}
            except (KeyError, TypeError, ValueError) as exc:
                raise ConflictException("该报名缺少首次提交的实名年龄核算快照，请补正后重新审核") from exc
        validate_admission(form, config, as_of=as_of, **age_context)
    return {}


def assert_template(workbook) -> None:
    """Validate the actual client workbook, not only the number of columns."""
    if workbook.sheetnames != ["Sheet1", "模板示例", "模板说明", "申报条件"]:
        raise ValueError("报名模板工作表结构不匹配")
    sheet = workbook["Sheet1"]
    if [sheet.cell(1, index).value for index in range(1, 26)] != HEADERS:
        raise ValueError("报名模板25列标题不匹配")
    expected = {
        "B": {"男", "女"},
        "D": {"居民身份证"},
        "F": {"社会人员"},
        "G": set(EDUCATIONS.values()),
        "I": set(POLITICS),
        "M": set(OCCUPATIONS),
        "O": {"四级"},
        "T": {OCCUPATION_CODE},
        "V": {"学历型"},
        "W": {"新考", "补考"},
    }
    for column, choices in expected.items():
        cell = f"{column}2"
        rules = [
            rule
            for rule in sheet.data_validations.dataValidation
            if cell in rule.sqref and rule.type == "list"
        ]
        def allowed_values(rule):
            formula = rule.formula1 or ""
            if formula.startswith('"'):
                return set(formula.strip('"').split(","))
            name = workbook.defined_names.get(formula.lstrip("="))
            if name is None:
                return set()
            values = set()
            for sheet_name, cells in name.destinations:
                if sheet_name in workbook.sheetnames:
                    values.update(cell.value for row in workbook[sheet_name][cells] for cell in row)
            return values

        if not any(choices <= allowed_values(rule) for rule in rules):
            raise ValueError(f"模板{column}列下拉字典不匹配")
    condition = workbook["申报条件"]
    if not any(
        row[0] == OCCUPATION_CODE and row[1] == DEGREE_CONDITION
        for row in condition.iter_rows(values_only=True)
    ):
        raise ValueError("模板缺少本期完整学历型申报条件")
    if not any(
        "U2" in rule.sqref
        and rule.type == "list"
        and "申报条件!" in (rule.formula1 or "")
        for rule in sheet.data_validations.dataValidation
    ):
        raise ValueError("申报条件与职业的联动字典不匹配")
