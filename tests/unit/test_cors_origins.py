"""自有入口的跨域放行：域名侧不再逐个枚举，IP 备用入口必须能过预检。

回归 2026-12-10：视频站用 IP 入口打开时，浏览器对 api.ztyyx.cn 的预检被拒，
控制台只显示 "Failed to fetch"，用户看到的是"登录码无法登录"。
"""

from __future__ import annotations

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.middleware.cors import FIRST_PARTY_ORIGIN_REGEX, setup_cors
from app.port.config import settings

# 线上真实出现过的来源：learn 域名与视频站备用 IP 入口。
ALLOWED_ORIGINS = [
    "https://learn.ztyyx.cn",
    "https://admin.ztyyx.cn",
    "https://learn.ztyyx.cn:20303",
    "http://8.156.64.81:20303",
]

# 非自家来源、以及自家域名的仿冒/错端口，都不能放行。
REJECTED_ORIGINS = [
    "https://evil.example.com",
    "https://ztyyx.cn.evil.example.com",
    "https://notztyyx.cn",
    "https://www.ztyyx.cn.evil.cn",
    "http://8.156.64.81:20304",
    "http://8.156.64.82:20303",
    "null",
]


def _client() -> TestClient:
    app = FastAPI()
    setup_cors(app)
    return TestClient(app)


def _preflight(origin: str):
    return _client().options(
        "/probe",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,authorization",
        },
    )


@pytest.mark.parametrize("origin", ALLOWED_ORIGINS)
def test_first_party_preflight_is_allowed(origin: str) -> None:
    response = _preflight(origin)

    assert response.status_code == 200
    # allow_credentials=True 时必须回显具体来源，不能是 "*"。
    assert response.headers["access-control-allow-origin"] == origin


@pytest.mark.parametrize("origin", REJECTED_ORIGINS)
def test_foreign_preflight_is_rejected(origin: str) -> None:
    response = _preflight(origin)

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_ip_entry_from_incident_is_covered() -> None:
    """锁定事故来源：http://8.156.64.81:20303 必须被放行。"""
    assert re.fullmatch(FIRST_PARTY_ORIGIN_REGEX, "http://8.156.64.81:20303")


def test_configured_regex_replaces_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "CORS_ORIGIN_REGEX", r"^https?://only\.example\.com$")

    assert _preflight("https://only.example.com").status_code == 200
    # 默认正则被整体覆盖后，原先放行的自有域名也不再放行（除非在 CORS_ORIGINS 里）。
    assert _preflight("https://learn.ztyyx.cn").status_code == 400
