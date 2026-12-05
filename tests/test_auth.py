"""bearer 门的双向断言（规格：上牌不改「摘掉网关后仍只对持钥匙者开放」）。

1. 未配 MCP_BEARER_TOKEN 时门**不存在**——任何请求直通（本地/stdio 语义不变）；
2. 配了之后：无头 / 错钥匙 → 401；正确钥匙 → 直通；
3. /health 永远豁免（否则探针被打死）。
"""
from __future__ import annotations

import asyncio
import os

from fd_commitment_registry import auth


def _run(mw, path, headers):
    """跑一次 ASGI 调用，返回 (status, body)。"""
    seen = {}

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    wrapped = mw(app)
    scope = {"type": "http", "path": path,
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}

    async def receive():
        return {"type": "http.request"}

    async def send(msg):
        if msg["type"] == "http.response.start":
            seen["status"] = msg["status"]
            seen["headers"] = dict(msg.get("headers") or [])
        elif msg["type"] == "http.response.body":
            seen["body"] = msg["body"]

    asyncio.run(wrapped(scope, receive, send))
    return seen.get("status"), seen.get("body")


def test_gate_absent_when_no_token(monkeypatch):
    monkeypatch.delenv(auth.ENV_TOKEN, raising=False)
    assert auth.gate_enabled() is False
    # 门存在时才会拦；这里断言"配了 token 与否"决定是否挂中间件
    mw = auth.BearerAuthMiddleware
    status, body = _run(mw, "/mcp", {})
    assert status == 200, "无 token 配置时中间件应放行（因为 configured_token 为空）"


def test_gate_rejects_missing_token(monkeypatch):
    monkeypatch.setenv(auth.ENV_TOKEN, "s3cret")
    status, body = _run(auth.BearerAuthMiddleware, "/mcp", {})
    assert status == 401
    assert b"unauthorized" in body


def test_gate_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv(auth.ENV_TOKEN, "s3cret")
    status, _ = _run(auth.BearerAuthMiddleware, "/mcp", {"Authorization": "Bearer wrong"})
    assert status == 401


def test_gate_allows_correct_token(monkeypatch):
    monkeypatch.setenv(auth.ENV_TOKEN, "s3cret")
    status, body = _run(auth.BearerAuthMiddleware, "/mcp",
                        {"Authorization": "Bearer s3cret"})
    assert status == 200 and body == b"ok"


def test_health_is_exempt(monkeypatch):
    monkeypatch.setenv(auth.ENV_TOKEN, "s3cret")
    status, body = _run(auth.BearerAuthMiddleware, "/health", {})
    assert status == 200, "/health 必须豁免，否则探针被打死"


def test_lifespan_passes_through(monkeypatch):
    """非 http scope（lifespan）必须放行，否则应用起不来。"""
    monkeypatch.setenv(auth.ENV_TOKEN, "s3cret")
    called = {}

    async def app(scope, receive, send):
        called["ok"] = True

    asyncio.run(auth.BearerAuthMiddleware(app)({"type": "lifespan"}, None, None))
    assert called.get("ok") is True