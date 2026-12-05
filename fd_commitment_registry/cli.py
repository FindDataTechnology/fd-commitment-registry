"""承诺登记与裁决账的 CLI（与 MCP 面同一层）。

    commitment-registry criterion   --id c1 --kind report-landed --body ... --counter-case ...
                                    --author ... --red-evidence ...
    commitment-registry commit      --id cm1 --deliver a --deliver b --refuse x
                                    --criterion c1 --executor human-with-agents
                                    --at-risk 100 --deadline 2026-12-31T00:00:00Z
    commitment-registry verdict     --id v1 --commitment cm1 --state pass
                                    --rerun 'bash x.sh' --verdict-by judge
                                    --expires 2027-01-01T00:00:00Z
    commitment-registry show        --commitment cm1 | --verdict v1
    commitment-registry stale       [--upstream wenshu_db=2025-01]

统一从 `COMMITMENT_REGISTRY_DB` 取库路径。退出码：0 成功 / 2 被拒或参数错。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from . import registry as R


def _db():
    return os.environ.get("COMMITMENT_REGISTRY_DB", "commitment-registry.db")


def _fail(e: R.Rejected) -> int:
    print(json.dumps({"status": "rejected", "code": e.code, "detail": e.detail},
                     ensure_ascii=False), file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="commitment-registry")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("criterion")
    c.add_argument("--id", required=True)
    c.add_argument("--kind", required=True)
    c.add_argument("--body", required=True)
    c.add_argument("--counter-case", required=True)
    c.add_argument("--author", required=True)
    c.add_argument("--red-evidence", required=True)
    c.add_argument("--upstream", action="append", default=[])

    m = sub.add_parser("commit")
    m.add_argument("--id", required=True)
    m.add_argument("--deliver", action="append", required=True)
    m.add_argument("--refuse", action="append", required=True)
    m.add_argument("--criterion", action="append", required=True,
                   help="criterion_id@version，例如 c1@1")
    m.add_argument("--executor", required=True, choices=R.EXECUTOR_KINDS)
    m.add_argument("--at-risk", type=float, required=True)
    m.add_argument("--deadline", required=True)
    m.add_argument("--holder", help="agent 类承诺的人类责任人")

    v = sub.add_parser("verdict")
    v.add_argument("--id", required=True)
    v.add_argument("--commitment", required=True)
    v.add_argument("--state", required=True, choices=R.VERDICT_STATES)
    v.add_argument("--rerun", action="append", default=[])
    v.add_argument("--verdict-by", required=True)
    v.add_argument("--expires", required=True)
    v.add_argument("--missing", action="append", default=[])
    v.add_argument("--upstream", action="append", default=[], help="k=v")

    s = sub.add_parser("show")
    s.add_argument("--commitment")
    s.add_argument("--verdict")

    st = sub.add_parser("stale")
    st.add_argument("--upstream", action="append", default=[], help="k=v")

    a = ap.parse_args(argv)
    conn = R.connect(_db())
    try:
        if a.cmd == "criterion":
            ver = R.register_criterion(
                conn, criterion_id=a.id, kind=a.kind, body=a.body,
                counter_case=a.counter_case, author=a.author,
                upstreams=a.upstream, red_evidence=a.red_evidence)
            print(json.dumps({"status": "ok", "criterion": a.id, "version": ver},
                             ensure_ascii=False))
        elif a.cmd == "commit":
            crit = []
            for spec in a.criterion:
                cid, _, ver = spec.partition("@")
                crit.append({"criterion": cid, "version": int(ver) if ver else None})
            liab = {"holder": a.holder} if a.holder else {}
            out = R.create_commitment(
                conn, commitment_id=a.id, deliver=a.deliver, refuse=a.refuse,
                criteria=crit, executor_kind=a.executor, at_risk=a.at_risk,
                deadline=a.deadline, liability=liab)
            print(json.dumps({"status": "ok", **out}, ensure_ascii=False))
        elif a.cmd == "verdict":
            ev = [{"rerun": r} for r in a.rerun]
            up = dict(kv.split("=", 1) for kv in a.upstream)
            out = R.record_verdict(
                conn, verdict_id=a.id, commitment_id=a.commitment, state=a.state,
                evidence=ev, verdict_by=a.verdict_by, expires_at=a.expires,
                missing=a.missing, upstream_versions=up)
            print(json.dumps({"status": "ok", **out}, ensure_ascii=False))
        elif a.cmd == "show":
            if a.commitment:
                print(json.dumps(R.get_commitment(conn, a.commitment), ensure_ascii=False, indent=1))
            elif a.verdict:
                print(json.dumps(R.get_verdict(conn, a.verdict), ensure_ascii=False, indent=1))
            else:
                print("need --commitment or --verdict", file=sys.stderr)
                return 2
        elif a.cmd == "stale":
            up = dict(kv.split("=", 1) for kv in a.upstream)
            newly = R.mark_stale(conn, now=datetime.now(timezone.utc), upstream_versions=up)
            print(json.dumps({"status": "ok", "newlyStale": newly, "count": len(newly)},
                             ensure_ascii=False))
        return 0
    except R.Rejected as e:
        return _fail(e)
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())