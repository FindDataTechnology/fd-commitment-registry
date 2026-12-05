"""HTTP 层共享 bearer 门（照 `fd-erp-ledger-mcp/auth.py` 的家族形制）。

门只在 ``MCP_BEARER_TOKEN`` 非空时**存在**：未配置时一个中间件都不挂（本地/stdio 与
接入前逐字节一致）；配置后每个 http 请求必须带 ``Authorization: Bearer <token>``，
恒时比较，否则在进入 MCP 处理之前就 401。

**豁免面**：``/health``（探针）。数据面 ``/mcp`` 刻意不在其中。

为什么这个门是必须的（2026-12-06）：NodePort 31500 直连不经网关，若无名门，
任何能连到 mesh 的人都能读写承诺账本。上牌到网关**不**替代本门——网关是外侧门，
本门保证「摘掉网关后本服务仍只对持钥匙者开放」。
"""
from __future__ import annotations

import hmac
import os

ENV_TOKEN = "MCP_BEARER_TOKEN"

#: 免门路径：只有探针。数据面 /mcp 不在其中。
EXEMPT_PATHS = ("/health", "/healthz")


def configured_token() -> str:
    """每请求重读：改旗/轮换不需要重启进程。"""
    return os.environ.get(ENV_TOKEN, "").strip()


def gate_enabled() -> bool:
    return bool(configured_token())


class BearerAuthMiddleware:
    """ASGI 中间件：配了共享钥匙就设门，未配则不设门。

    只拦 ``http`` scope——lifespan 必须放过去，否则应用起不来；豁免面按
    ``EXEMPT_PATHS``，否则探针会被 401 打死。
    """

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return self.asgi_app(scope, receive, send)

        shared = configured_token()
        if not shared:
            return self.asgi_app(scope, receive, send)
        if (scope.get("path") or "") in EXEMPT_PATHS:
            return self.asgi_app(scope, receive, send)

        headers = dict(scope.get("headers") or [])
        provided = headers.get(b"authorization", b"")
        expected = ("Bearer " + shared).encode("utf-8", "surrogateescape")
        if hmac.compare_digest(provided, expected):
            return self.asgi_app(scope, receive, send)

        async def _reject(receive, send):
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b'{"error": "unauthorized"}'})

        return _reject(receive, send)