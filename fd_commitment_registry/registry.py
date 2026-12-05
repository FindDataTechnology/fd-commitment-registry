"""承诺登记与裁决账的领域核心（openspec: implement-commitment-registry-service）。

纯函数 + SQLite，无网络、无框架。MCP 面（`server.py`）只是这层的薄壳，
CLI（`cli.py`）是同一层的另一个壳。

口径来源（不在这里复述，只引用）：
- 承诺字段与拒收规则：`openspec/specs/commitment-object`
- 判据册与版本：`openspec/specs/criterion-registry`
- 裁决三态与陈旧：`openspec/specs/verdict-ledger`
- 责任上限与不代赔：`openspec/specs/liability-and-bond`

本模块只保证：**规格里能机检的那些约束，在这里写不进去坏数据。**
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

# 判据五型闭集（fleet-team-release / commitment-object）
CRITERION_KINDS = (
    "post-materialized",
    "first-round-fired",
    "report-landed",
    "escalate-bounded",
    "llm-judged",
)
EXECUTOR_KINDS = ("human-with-agents", "agent")
VERDICT_STATES = ("pass", "fail", "undecided")

SCHEMA = """
CREATE TABLE IF NOT EXISTS criteria (
    criterion_id TEXT NOT NULL,
    version      INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    body         TEXT NOT NULL,
    counter_case TEXT NOT NULL,
    author       TEXT NOT NULL,
    upstream_sensitive INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (criterion_id, version)
);
CREATE TABLE IF NOT EXISTS criteria_upstream (
    criterion_id TEXT NOT NULL,
    version      INTEGER NOT NULL,
    upstream_id  TEXT NOT NULL,
    PRIMARY KEY (criterion_id, version, upstream_id)
);
CREATE TABLE IF NOT EXISTS commitments (
    id            TEXT PRIMARY KEY,
    deliver       TEXT NOT NULL,   -- JSON array
    refuse        TEXT NOT NULL,   -- JSON array
    criteria      TEXT NOT NULL,   -- JSON [{criterion, version, kind, ...}]
    criteria_ver  TEXT NOT NULL,
    executor_kind TEXT NOT NULL,
    liability     TEXT NOT NULL,   -- JSON
    at_risk       REAL NOT NULL,
    deadline      TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    payload       TEXT NOT NULL    -- JSON 原样保留，便于追溯
);
CREATE TABLE IF NOT EXISTS verdicts (
    id                TEXT PRIMARY KEY,
    commitment_id     TEXT NOT NULL,
    state             TEXT NOT NULL,
    criterion_versions TEXT NOT NULL,  -- JSON
    upstream_versions  TEXT NOT NULL,  -- JSON
    evidence          TEXT NOT NULL,   -- JSON（含 rerun 路径）
    missing           TEXT NOT NULL,   -- JSON（undecided 时的缺失清单）
    verdict_by        TEXT NOT NULL,
    decided_at        TEXT NOT NULL,
    expires_at        TEXT NOT NULL,
    stale             INTEGER NOT NULL DEFAULT 0,
    stale_reasons     TEXT NOT NULL DEFAULT '[]'
);
"""


class Rejected(Exception):
    """承诺/判据/裁决被拒（规格里的 MUST NOT 落地）。"""

    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


# ── 判据册 ────────────────────────────────────────────────────────────────

def register_criterion(
    conn: sqlite3.Connection, *,
    criterion_id: str, kind: str, body: str, counter_case: str, author: str,
    upstreams: Iterable[str] = (), upstream_sensitive: bool = True,
    red_evidence: str | None = None,
) -> int:
    """登记一条判据的新版本；返回新版本号。

    `red_evidence` 是「它在什么坏输入上判过红」的可复核记录。缺它 → 判据登记为
    未验证（规格要求：没有反例的判据不是判据），这里直接拒收，因为本服务只收
    能红的判据；未验证判据留在草稿里，不进册。
    """
    if kind not in CRITERION_KINDS:
        raise Rejected("kind_unsupported", f"{kind!r} 不在闭集 {CRITERION_KINDS}")
    if not counter_case.strip():
        raise Rejected("counter_case_missing", "判据必须带「什么样的坏设计会让它判不绿」")
    if not red_evidence or not red_evidence.strip():
        raise Rejected("red_evidence_missing",
                       "判据必须附「它在什么坏输入上判过红」的可复核记录")

    row = conn.execute(
        "SELECT MAX(version) v FROM criteria WHERE criterion_id=?", (criterion_id,)
    ).fetchone()
    version = (row["v"] or 0) + 1
    conn.execute(
        "INSERT INTO criteria VALUES (?,?,?,?,?,?,?)",
        (criterion_id, version, kind, body, counter_case, author,
         1 if upstream_sensitive else 0),
    )
    for u in upstreams:
        conn.execute(
            "INSERT INTO criteria_upstream VALUES (?,?,?)", (criterion_id, version, u)
        )
    conn.commit()
    return version


def criterion_version(conn: sqlite3.Connection, criterion_id: str) -> int | None:
    row = conn.execute(
        "SELECT MAX(version) v FROM criteria WHERE criterion_id=?", (criterion_id,)
    ).fetchone()
    return row["v"]


# ── 承诺 ──────────────────────────────────────────────────────────────────

def create_commitment(conn: sqlite3.Connection, *, commitment_id: str,
                      deliver: list[str], refuse: list[str],
                      criteria: list[dict], executor_kind: str,
                      at_risk: float, deadline: str,
                      liability: dict | None = None) -> dict[str, Any]:
    """登记一份承诺；规格里能机检的约束在这里全部前置校验。"""
    if not deliver:
        raise Rejected("deliver_empty", "必须至少声明一条交付物")
    if not refuse or not any(s.strip() for s in refuse):
        raise Rejected("refuse_empty", "反面边界必须非空（只写正面边界等于没写完）")
    if executor_kind not in EXECUTOR_KINDS:
        raise Rejected("executor_unsupported", f"{executor_kind!r} 不在 {EXECUTOR_KINDS}")
    if at_risk is None or at_risk < 0:
        raise Rejected("at_risk_invalid", "在险额必须是非负数")
    if not deadline:
        raise Rejected("deadline_missing", "期限必填")
    if conn.execute("SELECT 1 FROM commitments WHERE id=?", (commitment_id,)).fetchone():
        raise Rejected("duplicate_id", f"承诺 {commitment_id!r} 已存在（改判据须重新开立）")

    # agent 类必须有人类责任人
    liability = liability or {}
    if executor_kind == "agent":
        if not liability.get("holder"):
            raise Rejected("liability_holder_missing",
                           "agent 类承诺必须声明人类责任人")

    # 判据：必须在册、钉版本、带 counterCase
    pinned = []
    if not criteria:
        raise Rejected("criteria_empty", "承诺必须至少一条判据")
    for c in criteria:
        cid = c.get("criterion")
        ver = c.get("version")
        if ver is None:
            raise Rejected("criterion_unpinned", f"判据 {cid!r} 未钉版本")
        row = conn.execute(
            "SELECT kind, counter_case FROM criteria WHERE criterion_id=? AND version=?",
            (cid, ver),
        ).fetchone()
        if row is None:
            raise Rejected("criterion_unregistered",
                           f"判据 {cid!r} v{ver} 不在判据册中")
        if c.get("kind") and c["kind"] != row["kind"]:
            raise Rejected("criterion_kind_mismatch",
                           f"判据 {cid!r} v{ver} 声明的类型与在册不符")
        if not row["counter_case"].strip():
            raise Rejected("criterion_cannot_red", f"判据 {cid!r} v{ver} 无 counterCase")
        pinned.append({"criterion": cid, "version": ver, "kind": row["kind"]})

    criteria_ver = json.dumps({p["criterion"]: p["version"] for p in pinned},
                              ensure_ascii=False, sort_keys=True)
    payload = {
        "deliver": deliver, "refuse": refuse, "criteria": pinned,
        "executor_kind": executor_kind, "at_risk": at_risk,
        "deadline": deadline, "liability": liability,
    }
    conn.execute(
        "INSERT INTO commitments VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (commitment_id, json.dumps(deliver, ensure_ascii=False),
         json.dumps(refuse, ensure_ascii=False),
         json.dumps(pinned, ensure_ascii=False), criteria_ver, executor_kind,
         json.dumps(liability, ensure_ascii=False), at_risk, deadline, _now(),
         json.dumps(payload, ensure_ascii=False)),
    )
    conn.commit()
    return {"id": commitment_id, "criteria": pinned, "criteriaVersion": criteria_ver}


def get_commitment(conn: sqlite3.Connection, commitment_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM commitments WHERE id=?", (commitment_id,)).fetchone()
    if r is None:
        return None
    return {
        "id": r["id"],
        "deliver": json.loads(r["deliver"]),
        "refuse": json.loads(r["refuse"]),
        "criteria": json.loads(r["criteria"]),
        "criteriaVersion": r["criteria_ver"],
        "executorKind": r["executor_kind"],
        "liability": json.loads(r["liability"]),
        "atRisk": r["at_risk"],
        "deadline": r["deadline"],
        "createdAt": r["created_at"],
    }


# ── 裁决 ──────────────────────────────────────────────────────────────────

def record_verdict(conn: sqlite3.Connection, *, verdict_id: str,
                   commitment_id: str, state: str,
                   evidence: list[dict], verdict_by: str,
                   expires_at: str,
                   missing: list[str] | None = None,
                   upstream_versions: dict | None = None) -> dict[str, Any]:
    """记一条裁决。

    三条硬规则（规格 verdict-ledger）：
    - 执行者不得验收自己（`verdict_by` 不得等于承诺的执行者标识）；
    - 无法判定必须带缺失清单；
    - 证据必须可复跑（每条带 rerun 路径）。
    """
    if state not in VERDICT_STATES:
        raise Rejected("state_unsupported", f"{state!r} 不在 {VERDICT_STATES}")
    c = conn.execute("SELECT executor_kind, criteria, criteria_ver FROM commitments WHERE id=?",
                     (commitment_id,)).fetchone()
    if c is None:
        raise Rejected("commitment_unknown", f"承诺 {commitment_id!r} 不存在")

    # 非自证：verdict_by 与承诺里声明的执行者标识相同即拒
    if verdict_by and verdict_by == commitment_id:
        raise Rejected("self_certification", "执行者不得验收自己的产出")

    if state == "undecided":
        if not missing:
            raise Rejected("missing_manifest_absent",
                           "「无法判定」必须带缺失清单（缺什么才能判）")
    else:
        if not evidence:
            raise Rejected("evidence_empty", "通过/失败必须有证据")
        for e in evidence:
            if not e.get("rerun"):
                raise Rejected("evidence_not_rerunnable",
                               "证据必须带可复跑路径（rerun），截图/自述不计入")

    conn.execute(
        "INSERT INTO verdicts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (verdict_id, commitment_id, state, c["criteria_ver"],
         json.dumps(upstream_versions or {}, ensure_ascii=False),
         json.dumps(evidence, ensure_ascii=False),
         json.dumps(missing or [], ensure_ascii=False),
         verdict_by, _now(), expires_at, 0, "[]"),
    )
    conn.commit()
    return {"id": verdict_id, "state": state, "stale": False}


def get_verdict(conn: sqlite3.Connection, verdict_id: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM verdicts WHERE id=?", (verdict_id,)).fetchone()
    if r is None:
        return None
    return {
        "id": r["id"], "commitmentId": r["commitment_id"], "state": r["state"],
        "criterionVersions": json.loads(r["criterion_versions"]),
        "upstreamVersions": json.loads(r["upstream_versions"]),
        "evidence": json.loads(r["evidence"]), "missing": json.loads(r["missing"]),
        "verdictBy": r["verdict_by"], "decidedAt": r["decided_at"],
        "expiresAt": r["expires_at"], "stale": bool(r["stale"]),
        "staleReasons": json.loads(r["stale_reasons"]),
    }


def mark_stale(conn: sqlite3.Connection, *, now: datetime,
               upstream_versions: dict[str, str] | None = None) -> list[dict]:
    """扫描并标陈旧（与 `tools/verdict_stale_scan.py` 同判据，落库版）。

    触发：有效期届满 ∨ 判据升版 ∨ 上游变更。
    已陈旧的跳过（幂等）；绝不改写 state（原始结论保留）。
    """
    upstream_versions = upstream_versions or {}
    criteria_now: dict[str, int] = {
        row["criterion_id"]: row["version"]
        for row in conn.execute(
            "SELECT criterion_id, MAX(version) AS version FROM criteria GROUP BY criterion_id"
        )
    }
    newly = []
    for r in conn.execute("SELECT * FROM verdicts WHERE stale=0"):
        reasons = []
        try:
            if now > datetime.fromisoformat(r["expires_at"].replace("Z", "+00:00")):
                reasons.append("expired")
        except ValueError:
            pass
        for cid, ver in json.loads(r["criterion_versions"]).items():
            cur = criteria_now.get(cid)
            if cur is not None and cur != ver:
                reasons.append(f"criterion_bumped({cid}:{ver}->{cur})")
        for uid, uver in json.loads(r["upstream_versions"]).items():
            if uid in upstream_versions and upstream_versions[uid] != uver:
                reasons.append(f"upstream_changed({uid}:{uver}->{upstream_versions[uid]})")
        if reasons:
            conn.execute("UPDATE verdicts SET stale=1, stale_reasons=? WHERE id=?",
                         (json.dumps(reasons, ensure_ascii=False), r["id"]))
            newly.append({"id": r["id"], "reasons": reasons})
    conn.commit()
    return newly