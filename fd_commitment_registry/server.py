"""承诺登记与裁决账的 MCP 工具面。

工具命名一律 `动词_名词`（本仓 tool-surface 约定）。六个工具：
- `register_criterion`     判据登记（新版本）
- `create_commitment`      立承诺
- `get_commitment`         读承诺
- `record_verdict`         记裁决
- `get_verdict`            读裁决
- `mark_stale_verdicts`    扫陈旧

数据库路径由 `COMMITMENT_REGISTRY_DB` 指定（缺省 `commitment-registry.db`）。
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from . import registry as R


def _conn():
    return R.connect(os.environ.get("COMMITMENT_REGISTRY_DB", "commitment-registry.db"))


def _wrap(fn):
    """把 Rejected 转成结构化拒绝，而不是抛栈。"""
    try:
        return fn()
    except R.Rejected as e:
        return {"status": "rejected", "code": e.code, "detail": e.detail}


def register_criterion(criterion_id: str, kind: str, body: str, counter_case: str,
                       author: str, upstreams: list[str] | None = None,
                       red_evidence: str | None = None) -> dict[str, Any]:
    """登记判据的一个新版本。缺反例 / 缺红证据都会被拒不登记。"""
    def go():
        c = _conn()
        try:
            v = R.register_criterion(
                c, criterion_id=criterion_id, kind=kind, body=body,
                counter_case=counter_case, author=author,
                upstreams=upstreams or [], red_evidence=red_evidence)
            return {"status": "ok", "criterion": criterion_id, "version": v}
        finally:
            c.close()
    return _wrap(go)


def create_commitment(commitment_id: str, deliver: list[str], refuse: list[str],
                      criteria: list[dict], executor_kind: str, at_risk: float,
                      deadline: str, liability: dict | None = None) -> dict[str, Any]:
    """立一份承诺。边界正反两面必填、判据须在册且钉版本、agent 类须有人类责任人。"""
    def go():
        c = _conn()
        try:
            return {"status": "ok", **R.create_commitment(
                c, commitment_id=commitment_id, deliver=deliver, refuse=refuse,
                criteria=criteria, executor_kind=executor_kind, at_risk=at_risk,
                deadline=deadline, liability=liability)}
        finally:
            c.close()
    return _wrap(go)


def get_commitment(commitment_id: str) -> dict[str, Any]:
    """读一份承诺。"""
    c = _conn()
    try:
        got = R.get_commitment(c, commitment_id)
        return {"status": "ok", "commitment": got} if got else \
               {"status": "not_found", "commitmentId": commitment_id}
    finally:
        c.close()


def record_verdict(verdict_id: str, commitment_id: str, state: str,
                   evidence: list[dict], verdict_by: str, expires_at: str,
                   missing: list[str] | None = None,
                   upstream_versions: dict | None = None) -> dict[str, Any]:
    """记一条裁决。执行者不得自证；无法判定须带缺失清单；证据须可复跑。"""
    def go():
        c = _conn()
        try:
            return {"status": "ok", **R.record_verdict(
                c, verdict_id=verdict_id, commitment_id=commitment_id, state=state,
                evidence=evidence, verdict_by=verdict_by, expires_at=expires_at,
                missing=missing, upstream_versions=upstream_versions)}
        finally:
            c.close()
    return _wrap(go)


def get_verdict(verdict_id: str) -> dict[str, Any]:
    """读一条裁决（含陈旧标记与原始结论）。"""
    c = _conn()
    try:
        got = R.get_verdict(c, verdict_id)
        return {"status": "ok", "verdict": got} if got else \
               {"status": "not_found", "verdictId": verdict_id}
    finally:
        c.close()


def mark_stale_verdicts(upstream_versions: dict | None = None) -> dict[str, Any]:
    """按「过期 ∨ 判据升版 ∨ 上游变更」标陈旧；返回新标列表。"""
    c = _conn()
    try:
        newly = R.mark_stale(c, now=datetime.now(timezone.utc),
                             upstream_versions=upstream_versions or {})
        return {"status": "ok", "newlyStale": newly, "count": len(newly)}
    finally:
        c.close()


def build_mcp():
    from fastmcp import FastMCP
    mcp = FastMCP("commitment-registry")
    for fn in (register_criterion, create_commitment, get_commitment,
               record_verdict, get_verdict, mark_stale_verdicts):
        mcp.tool()(fn)
    return mcp


def main(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8330) -> None:
    mcp = build_mcp()
    if transport == "stdio":
        mcp.run()
        return

    # 共享 bearer 门：只有 MCP_BEARER_TOKEN 非空才挂——未配时与接入前逐字节一致。
    # /health 永远豁免（探针）；数据面 /mcp 不在豁免里。
    from . import auth

    middleware = None
    if auth.gate_enabled():
        from starlette.middleware import Middleware

        middleware = [Middleware(auth.BearerAuthMiddleware)]

    app = mcp.http_app(path="/mcp", middleware=middleware, transport="http")

    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level="info")


def serve_cli(argv: list[str] | None = None) -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--transport", default="stdio", choices=["stdio", "http"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8330)
    a = ap.parse_args(argv)
    main(a.transport, a.host, a.port)