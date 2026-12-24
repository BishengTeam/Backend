# Backend — FastAPI 后端服务

智优学平台后端服务，为 Platform 小程序和 Admin 管理后台提供 REST API。

## 技术栈

Python 3.11+ / FastAPI + Uvicorn / SQLAlchemy 2.0 async / PostgreSQL (asyncpg) / Redis 7+ / Alembic / slowapi / PyJWT

## 公开能力

- **用户端** — `GET/POST/PUT/DELETE /api/*`（认证、用户、课程、订单、支付、积分、答题、聊天、活动等业务模块）
- **管理端** — `/admin/*`
- **健康检查** — `GET /health`（DB/Redis/OSS/微信依赖诊断）、`GET /ready`（未就绪返回 503）

## 上游依赖

| 依赖       | 用途                 |
| ---------- | -------------------- |
| PostgreSQL | 主数据存储            |
| Redis      | 缓存 / 令牌黑名单     |
| 微信 API   | 小程序登录、微信支付   |
| 私有 OSS   | 人社认证材料、题库导入与课程文档 |
| Dify       | AI 对话引擎           |

## 下游影响

- **Admin 管理后台** — 运营管理界面，消费 `/admin/*` API
- **Platform 小程序前端** — 用户端，消费 `/api/*` API

## 快速开始

```bash
cp .env.example .env
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload
```

人社生产环境必须配置私有阿里云 OSS，并将外部官方模板目录挂载到
`RENSHE_TEMPLATE_DIR`。首次超级管理员只允许显式执行
`python scripts/init_super_admin.py`，所需开关、用户名和强密码见
`.env.example`；应用启动和种子脚本都不会自动创建管理员。

## 测试与质量检查

- 测试规范见 [docs/TESTING_STANDARDS.md](docs/TESTING_STANDARDS.md)；
- 本地质量门禁、数据库集成测试与迁移检查命令见 [docs/质量命令.md](docs/质量命令.md)。

## 文档入口

### 开发规范与接口规范

| 文档 | 说明 |
| --- | --- |
| [docs/DEVELOPMENT_STANDARDS.md](docs/DEVELOPMENT_STANDARDS.md) | 后端开发规范 |
| [docs/TESTING_STANDARDS.md](docs/TESTING_STANDARDS.md) | 测试标准与测试边界 |
| [docs/质量命令.md](docs/质量命令.md) | 单元测试、集成测试、迁移检查与三端质量门禁 |
| [docs/接口文档规范.md](docs/接口文档规范.md) | API 文档约定 |
| [docs/接口审计标准.md](docs/接口审计标准.md) | 接口设计审计标准 |
| [docs/接口列表.md](docs/接口列表.md) | 接口清单 |
| [docs/后台接口文档.md](docs/后台接口文档.md) | 管理后台接口说明 |

### 业务流程与模块

| 文档 | 说明 |
| --- | --- |
| [docs/认证业务流程.md](docs/认证业务流程.md) | 认证报名业务流程 |
| [docs/认证统一报名通道.md](docs/认证统一报名通道.md) | H3C、NISP、人社、深信服统一报名通道 |
| [docs/深信服认证业务.md](docs/深信服认证业务.md) | 深信服认证业务 |
| [docs/h3c/H3C认证业务流设计.md](docs/h3c/H3C认证业务流设计.md) | H3C 认证业务流设计 |
| [docs/h3c/H3C报名需求确认.md](docs/h3c/H3C报名需求确认.md) | H3C 报名需求确认 |
| [docs/nisp/审核页批次查询.md](docs/nisp/审核页批次查询.md) | NISP 审核页批次查询 |
| [docs/在线课程业务流程.md](docs/在线课程业务流程.md) | 在线课程业务流程 |
| [docs/课程混合内容与PDF.md](docs/课程混合内容与PDF.md) | 课程视频与 PDF 章节 |
| [docs/题库导入与发布工作台.md](docs/题库导入与发布工作台.md) | 题库导入与发布工作台 |
| [docs/银行转账上线与验收.md](docs/银行转账上线与验收.md) | 银行转账订单上线与验收 |
| [docs/人社审核要求与部署.md](docs/人社审核要求与部署.md) | 人社审核要求与部署 |

### 领域细化文档

- 题库：`docs/quiz/` — [OpenAPI 契约](docs/quiz/OpenAPI契约.md)、[数据字典与状态机](docs/quiz/数据字典与状态机.md)、[V2 固定层级与课程权益设计](docs/quiz/题库V2固定层级与课程权益实施设计.md)、[三端联合发布门禁](docs/quiz/三端联合发布门禁.md)、备份恢复 / 监控告警 / 黄金数据运行手册。
- 人社：`docs/renshe/` — [接口契约与错误码](docs/renshe/接口契约与错误码.md)、[数据字典与状态机](docs/renshe/数据字典与状态机.md)、[环境配置矩阵](docs/renshe/环境配置矩阵.md)、[多报考项目实施说明](docs/renshe/多报考项目实施说明.md)、[组合目录与资料依据](docs/renshe/组合目录与资料依据.md)、申报模板与官方参考资料 `docs/renshe/references/`。
- 认证模板与资料：`docs/h3c/`、`docs/nisp/` 下的报名表、模板与查询指引。

### 部署与运维

- `docs/deployment/` — [在线更新与回滚运行手册](docs/deployment/在线更新与回滚运行手册.md)、[网页初始化 API 与错误码契约](docs/deployment/网页初始化API与错误码契约.md)、[网页初始化与跨服务器部署设计](docs/deployment/网页初始化与跨服务器部署设计.md)、[预构建镜像发布与生产机恢复](docs/deployment/预构建镜像发布与生产机恢复.md)。
- `docs/admin-management/` — [管理员后台网络边界与应急恢复运行手册](docs/admin-management/管理员后台网络边界与应急恢复运行手册.md)。
- [docs/生产服务配置清单.md](docs/生产服务配置清单.md) — 生产统一功能配置项与检查命令（只记录配置项名称，不含密钥）。
