"""管理员权限策略：大类授权（勾选）+ 细粒度权限（内部校验）。

- ``PERMISSION_GRANTS`` 是大类权限 → 内部细粒度权限的展开表：后台勾选只
  暴露大类（如「深信服认证审核」），鉴权仍使用原有的细粒度字面量；
- ``ROLE_PERMISSIONS`` 是角色预设模板（代码即真源，后台不可编辑），同样
  只写大类；
- ``admin_user.permissions`` 列（JSONB）存按人覆盖：NULL = 跟随角色预设，
  非 NULL 列表 = 该管理员的授权大类（见 ``resolve_granted_permissions``）；
- ``PERMISSION_CATALOG`` 是后台勾选 UI 的唯一清单（大类 + 中文名）；
- ``ALL_PERMISSIONS`` 是服务端白名单：大类 ∪ 历史细粒度，用于兼容存量覆盖；
- ``super_admin`` 恒为 ``["*"]``，不走覆盖。
"""

from __future__ import annotations


VENDORS: tuple[str, ...] = ("h3c", "nisp", "renshe", "sangfor")
INFO_REVIEW_GRANTS: tuple[str, ...] = tuple(
    f"{vendor}:info_review" for vendor in VENDORS
)
PAYMENT_REVIEW_GRANTS: tuple[str, ...] = tuple(
    f"{vendor}:payment_review" for vendor in VENDORS
)
# 兼容旧导入名：认证管理员预设现在只挂信息审核。
VENDOR_PERMISSIONS: tuple[str, ...] = INFO_REVIEW_GRANTS

# 题库两组授权共用同一批细粒度权限；区别只在数据范围（见 policy/quiz_scope.py）。
QUIZ_FINE_PERMISSIONS: tuple[str, ...] = (
    "quiz:list",
    "quiz:write",
    "quiz:import",
    "quiz_content_edit",
    "quiz_content_publish",
    "quiz_library_manage",
    "quiz_review",
    "course_quiz_bind",
)

# 大类权限 → 内部细粒度权限。新增细粒度鉴权点时，必须同时挂到这里。
PERMISSION_GRANTS: dict[str, tuple[str, ...]] = {
    "dashboard:view": ("dashboard:view",),
    "user:manage": (
        "user:list",
        "user:write",
        "user:delete",
    ),
    "order:manage": (
        "order:list",
        "order:write",
    ),
    "content:manage": (
        "content:read",
        "content:list",
        "content:write",
        "document:read",
        "document:write",
    ),
    "homepage:manage": (
        "homepage:list",
        "homepage:write",
    ),
    "quiz:manage": QUIZ_FINE_PERMISSIONS,
    "quiz:course": QUIZ_FINE_PERMISSIONS,
    "course:manage": (
        "course:read",
        "course:write",
        "course:publish",
    ),
    "classroom:manage": ("classroom:manage",),
    # 信息审核：包含本 grant 与既有内部鉴权点的别名，便于存量路由平滑过渡。
    "h3c:info_review": (
        "h3c:info_review",
        "cert:h3c",
        "h3c:batch_manage",
        "h3c:review",
        "h3c:export",
        "h3c:order_close",
        "h3c:final_review",
    ),
    "nisp:info_review": (
        "nisp:info_review",
        "cert:nisp",
        "nisp:batch_manage",
        "nisp:review",
        "nisp:export",
        "nisp:final_review",
    ),
    "renshe:info_review": (
        "renshe:info_review",
        "cert:renshe",
        "renshe:review",
        "renshe:export",
    ),
    "sangfor:info_review": (
        "sangfor:info_review",
        "cert:sangfor",
        "sangfor:review",
        "sangfor:export",
    ),
    # 流水/退款审核：只包含资金侧权限，绝不包含 info/cert 别名。
    "h3c:payment_review": (
        "h3c:payment_review",
        "h3c:refund",
        "offline:view",
        "offline:confirm",
        "offline:return",
        "offline:refund",
    ),
    "nisp:payment_review": (
        "nisp:payment_review",
        "nisp:refund",
        "offline:view",
        "offline:confirm",
        "offline:return",
        "offline:refund",
    ),
    "renshe:payment_review": (
        "renshe:payment_review",
        "offline:view",
        "offline:confirm",
        "offline:return",
        "offline:refund",
    ),
    "sangfor:payment_review": (
        "sangfor:payment_review",
        "sangfor:refund",
        "offline:view",
        "offline:confirm",
        "offline:return",
        "offline:refund",
    ),
    "competition:manage": (
        "competition:list",
        "competition:write",
        "activity:list",
        "activity:write",
    ),
    "training:manage": (
        "training:list",
        "training:write",
        "job:list",
        "job:write",
    ),
    "points:manage": ("points:manage",),
    # 内部只读 grant：不进入后台勾选目录，仅供「运营管理员」等预设使用。
    "course:view": ("course:read",),
    "quiz:view": ("quiz:list",),
    "order:view": ("order:list",),
}

# 仅供角色预设使用的内部授权，不在勾选目录中展示。
INTERNAL_GRANTS: frozenset[str] = frozenset(
    {"course:view", "quiz:view", "order:view"}
)

# 历史认证权限 → 新 grant。映射为空元组表示上线后主动降权/删除。
LEGACY_PERMISSION_MAP: dict[str, tuple[str, ...]] = {
    **{f"cert:{vendor}": (f"{vendor}:info_review",) for vendor in VENDORS},
    **{
        f"{vendor}:{suffix}": (f"{vendor}:info_review",)
        for vendor in ("h3c", "nisp")
        for suffix in ("review", "export", "batch_manage", "final_review")
    },
    "h3c:order_close": ("h3c:info_review",),
    **{
        f"{vendor}:{suffix}": (f"{vendor}:info_review",)
        for vendor in ("renshe", "sangfor")
        for suffix in ("review", "export")
    },
    **{f"{vendor}:refund": () for vendor in VENDORS},
    **{
        "offline:manage": (),
        "offline:view": (),
        "offline:confirm": (),
        "offline:return": (),
        "offline:refund": (),
        "offline:settings": (),
    },
}

# 通用模块的存量细粒度键仍归一到大类；认证/支付键使用上面的显式映射。
for _grant, _permissions in PERMISSION_GRANTS.items():
    for _permission in _permissions:
        if _permission != _grant and _permission not in PERMISSION_GRANTS:
            LEGACY_PERMISSION_MAP.setdefault(_permission, (_grant,))

# 兼容旧导入名：个别调用方只需要一个代表 grant。
LEGACY_PERMISSION_GRANTS: dict[str, str] = {
    key: values[0]
    for key, values in LEGACY_PERMISSION_MAP.items()
    if values
}


ROLE_PERMISSIONS: dict[str, list[str]] = {
    "super_admin": ["*"],
    "quiz_admin": ["quiz:manage"],
    "cert_admin": [
        "content:manage",
        "user:manage",
        # 认证管理员只读订单（批次订单/审核记录），不授予 order:write。
        "order:view",
        *VENDOR_PERMISSIONS,
    ],
    "course_admin": ["course:manage", "quiz:course"],
    "teacher": ["classroom:manage"],
    "operations_admin": [
        "points:manage",
        "homepage:manage",
        "competition:manage",
        "training:manage",
        "content:manage",
        "course:view",
        "quiz:view",
    ],
}

# 分组勾选目录：(大类权限, 中文名)。组顺序即 UI 呈现顺序。
PERMISSION_CATALOG: list[dict[str, object]] = [
    {
        "key": "dashboard",
        "label": "数据看板",
        "permissions": [
            ("dashboard:view", "查看数据看板"),
        ],
    },
    {
        "key": "user_order",
        "label": "用户与订单",
        "permissions": [
            ("user:manage", "用户管理"),
            ("order:manage", "订单管理"),
        ],
    },
    {
        "key": "content",
        "label": "内容与文档",
        "permissions": [
            ("content:manage", "内容与文档管理"),
        ],
    },
    {
        "key": "homepage",
        "label": "首页运营",
        "permissions": [
            ("homepage:manage", "首页运营管理"),
        ],
    },
    {
        "key": "quiz",
        "label": "题库与考试",
        "permissions": [
            ("quiz:manage", "独立题库"),
            ("quiz:course", "课程题库"),
        ],
    },
    {
        "key": "course",
        "label": "课程",
        "permissions": [
            ("course:manage", "课程商品"),
            ("classroom:manage", "教学课堂"),
        ],
    },
    {
        "key": "cert_review",
        "label": "认证审核",
        "permissions": [
            ("h3c:info_review", "H3C 认证 · 信息审核"),
            ("h3c:payment_review", "H3C 认证 · 流水审核"),
            ("nisp:info_review", "NISP 认证 · 信息审核"),
            ("nisp:payment_review", "NISP 认证 · 流水审核"),
            ("renshe:info_review", "职业技能等级认证 · 信息审核"),
            ("renshe:payment_review", "职业技能等级认证 · 流水审核"),
            ("sangfor:info_review", "深信服认证 · 信息审核"),
            ("sangfor:payment_review", "深信服认证 · 流水审核"),
        ],
    },
    {
        "key": "competition",
        "label": "赛事与活动",
        "permissions": [
            ("competition:manage", "赛事与活动管理"),
        ],
    },
    {
        "key": "training_job",
        "label": "培训与招聘",
        "permissions": [
            ("training:manage", "培训与招聘管理"),
        ],
    },
    {
        "key": "points_mall",
        "label": "积分商城",
        "permissions": [
            ("points:manage", "积分商城管理"),
        ],
    },
]

GRANT_PERMISSIONS: frozenset[str] = frozenset(PERMISSION_GRANTS)
LEGACY_PERMISSIONS: frozenset[str] = frozenset(LEGACY_PERMISSION_MAP)
EXPANDED_PERMISSIONS: frozenset[str] = frozenset(
    permission
    for permissions in PERMISSION_GRANTS.values()
    for permission in permissions
)
ALL_PERMISSIONS: frozenset[str] = (
    GRANT_PERMISSIONS | LEGACY_PERMISSIONS | EXPANDED_PERMISSIONS
)


def normalize_grants(values: list[str] | tuple[str, ...]) -> list[str]:
    """把混合了历史细粒度 key 的授权列表归一化为大类，去重保序。"""

    normalized: list[str] = []
    for value in values:
        if value == "*":
            if "*" not in normalized:
                normalized.append("*")
            continue
        grants = (
            (value,)
            if value in PERMISSION_GRANTS
            else LEGACY_PERMISSION_MAP.get(value, ())
        )
        for grant in grants:
            if grant not in normalized:
                normalized.append(grant)
    return normalized


def resolve_granted_permissions(admin) -> list[str]:
    """解析管理员的大类授权（后台勾选/展示口径）。

    super_admin 恒为通配；覆盖优先（含存量细粒度归一化），未覆盖回退角色预设。
    """

    if admin.role == "super_admin":
        return ["*"]
    overrides = getattr(admin, "permissions", None)
    if isinstance(overrides, (list, tuple)):
        return normalize_grants(overrides)
    return list(ROLE_PERMISSIONS.get(admin.role, []))


def resolve_admin_permissions(admin) -> list[str]:
    """解析管理员的最终权限集（鉴权口径，细粒度）。

    super_admin 恒为通配；否则把大类授权展开成内部细粒度权限。所有权限
    判定点（require_permission、/me、回收站页签等）必须统一走本函数，
    禁止直接读 ``ROLE_PERMISSIONS``。
    """

    if admin.role == "super_admin":
        return ["*"]
    resolved: list[str] = []
    grants = resolve_granted_permissions(admin)
    if "*" in grants:
        return ["*"]
    for grant in grants:
        for permission in PERMISSION_GRANTS.get(grant, ()):
            if permission not in resolved:
                resolved.append(permission)
    return resolved


def admin_has_permission(admin, permission: str) -> bool:
    """判断管理员是否持有某个权限（大类或细粒度均可）。"""

    if admin.role == "super_admin":
        return True
    for grant in resolve_granted_permissions(admin):
        if grant == "*" or grant == permission:
            return True
        if permission in PERMISSION_GRANTS.get(grant, ()):
            return True
    return False


def admin_has_any_permission(admin, permissions) -> bool:
    return any(admin_has_permission(admin, permission) for permission in permissions)
