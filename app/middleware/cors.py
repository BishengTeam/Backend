"""跨域配置：显式白名单（CORS_ORIGINS）+ 自有入口正则兜底。

2026-12-10 事故：B7 收编后视频站前端直接跨域调 api.ztyyx.cn，白名单只列了
admin / learn 两条域名。用备用 IP 入口 http://8.156.64.81:20303/videoweb/ 打开
页面时预检被拒（浏览器只报 "Failed to fetch"，服务端只留一条 OPTIONS 400），
整站请求全部失效。域名侧因此不再逐个枚举：只要来源是同属主域名或固定 IP 入口，
就放行；确实需要收窄时用 CORS_ORIGIN_REGEX 整体覆盖即可。

放行的是"能读响应"，不是"已授权"：接口仍要 Bearer token，且用 localStorage
存 token（不依赖 cookie），所以放宽来源不构成越权或 CSRF 面。
"""

from fastapi.middleware.cors import CORSMiddleware
from fastapi import FastAPI

from app.port.config import settings

# 同属主域名（ztyyx.cn 及其子域，任意端口）+ 视频站固定 IP 入口。
# 新增固定入口时在这里补一条，或在 CORS_ORIGINS 里显式列出。
FIRST_PARTY_ORIGIN_REGEX = (
    r"^https?://(?:[a-z0-9-]+\.)*ztyyx\.cn(?::\d{1,5})?$"
    r"|^https?://8\.156\.64\.81:20303$"
)


def setup_cors(app: FastAPI) -> None:
    if settings.APP_ENV == "development":
        allow_origins = [
            "http://localhost:3000",
            "http://localhost:5173",
            "http://localhost:8080",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:8080",
        ]
    else:
        allow_origins = settings.CORS_ORIGINS

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_origin_regex=settings.CORS_ORIGIN_REGEX or FIRST_PARTY_ORIGIN_REGEX,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
