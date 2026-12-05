"""承诺登记与裁决账的约束测试。

每个测试对应规格里一条 MUST NOT —— 证明坏数据写不进去。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from fd_commitment_registry import registry as R


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(R.SCHEMA)
    yield c
    c.close()


def _crit(conn, cid="c1", kind="report-landed"):
    return R.register_criterion(
        conn, criterion_id=cid, kind=kind, body="报数落槽",
        counter_case="报数槽位为空或键名与模板不一致",
        author="tester", upstreams=["wenshu_db"], red_evidence="fixture: 空槽位判红",
    )


def _commit(conn, **over):
    v = _crit(conn)
    base = dict(
        commitment_id="cm1", deliver=["一份报告"], refuse=["不写生产"],
        criteria=[{"criterion": "c1", "version": v}],
        executor_kind="human-with-agents", at_risk=100.0,
        deadline="2026-12-31T00:00:00Z",
    )
    base.update(over)
    return R.create_commitment(conn, **base)


# ── 判据册 ────────────────────────────────────────────────────────────────

def test_unsupported_kind_rejected(conn):
    with pytest.raises(R.Rejected) as e:
        R.register_criterion(conn, criterion_id="x", kind="大体完成", body="b",
                             counter_case="c", author="a", red_evidence="r")
    assert e.value.code == "kind_unsupported"


def test_criterion_without_counter_case_rejected(conn):
    with pytest.raises(R.Rejected) as e:
        R.register_criterion(conn, criterion_id="x", kind="llm-judged", body="b",
                             counter_case="  ", author="a", red_evidence="r")
    assert e.value.code == "counter_case_missing"


def test_criterion_without_red_evidence_rejected(conn):
    """没有反例的判据不是判据（规格：能红才算数）。"""
    with pytest.raises(R.Rejected) as e:
        R.register_criterion(conn, criterion_id="x", kind="llm-judged", body="b",
                             counter_case="某个坏设计", author="a")
    assert e.value.code == "red_evidence_missing"


def test_criterion_version_increments(conn):
    assert _crit(conn) == 1
    assert _crit(conn) == 2


# ── 承诺 ──────────────────────────────────────────────────────────────────

def test_empty_refuse_rejected(conn):
    _crit(conn)
    with pytest.raises(R.Rejected) as e:
        R.create_commitment(conn, commitment_id="c", deliver=["x"], refuse=[],
                            criteria=[{"criterion": "c1", "version": 1}],
                            executor_kind="human-with-agents", at_risk=1,
                            deadline="2026-12-31T00:00:00Z")
    assert e.value.code == "refuse_empty"


def test_agent_class_without_holder_rejected(conn):
    _crit(conn)
    with pytest.raises(R.Rejected) as e:
        R.create_commitment(conn, commitment_id="c", deliver=["x"], refuse=["y"],
                            criteria=[{"criterion": "c1", "version": 1}],
                            executor_kind="agent", at_risk=1,
                            deadline="2026-12-31T00:00:00Z", liability={})
    assert e.value.code == "liability_holder_missing"


def test_unregistered_criterion_rejected(conn):
    with pytest.raises(R.Rejected) as e:
        R.create_commitment(conn, commitment_id="c", deliver=["x"], refuse=["y"],
                            criteria=[{"criterion": "nope", "version": 1}],
                            executor_kind="human-with-agents", at_risk=1,
                            deadline="2026-12-31T00:00:00Z")
    assert e.value.code == "criterion_unregistered"


def test_unpinned_criterion_rejected(conn):
    _crit(conn)
    with pytest.raises(R.Rejected) as e:
        R.create_commitment(conn, commitment_id="c", deliver=["x"], refuse=["y"],
                            criteria=[{"criterion": "c1"}],
                            executor_kind="human-with-agents", at_risk=1,
                            deadline="2026-12-31T00:00:00Z")
    assert e.value.code == "criterion_unpinned"


def test_duplicate_commitment_rejected(conn):
    _commit(conn)
    with pytest.raises(R.Rejected) as e:
        _commit(conn)
    assert e.value.code == "duplicate_id"


def test_valid_commitment_roundtrip(conn):
    r = _commit(conn, commitment_id="cm2")
    assert r["criteria"] == [{"criterion": "c1", "version": 1, "kind": "report-landed"}]
    got = R.get_commitment(conn, "cm2")
    assert got["deliver"] == ["一份报告"]
    assert got["refuse"] == ["不写生产"]


# ── 裁决 ──────────────────────────────────────────────────────────────────

def test_self_certification_rejected(conn):
    _commit(conn, commitment_id="cm1")
    with pytest.raises(R.Rejected) as e:
        R.record_verdict(conn, verdict_id="v1", commitment_id="cm1", state="pass",
                         evidence=[{"rerun": "bash x.sh"}], verdict_by="cm1",
                         expires_at="2027-01-01T00:00:00Z")
    assert e.value.code == "self_certification"


def test_undecided_requires_missing_list(conn):
    _commit(conn, commitment_id="cm1")
    with pytest.raises(R.Rejected) as e:
        R.record_verdict(conn, verdict_id="v1", commitment_id="cm1", state="undecided",
                         evidence=[], verdict_by="judge", expires_at="2027-01-01T00:00:00Z")
    assert e.value.code == "missing_manifest_absent"


def test_evidence_must_be_rerunnable(conn):
    _commit(conn, commitment_id="cm1")
    with pytest.raises(R.Rejected) as e:
        R.record_verdict(conn, verdict_id="v1", commitment_id="cm1", state="pass",
                         evidence=[{"note": "截图"}], verdict_by="judge",
                         expires_at="2027-01-01T00:00:00Z")
    assert e.value.code == "evidence_not_rerunnable"


def test_fail_state_is_not_pass(conn):
    _commit(conn, commitment_id="cm1")
    R.record_verdict(conn, verdict_id="v1", commitment_id="cm1", state="fail",
                     evidence=[{"rerun": "bash x.sh"}], verdict_by="judge",
                     expires_at="2027-01-01T00:00:00Z")
    assert R.get_verdict(conn, "v1")["state"] == "fail"


# ── 陈旧 ──────────────────────────────────────────────────────────────────

def _verdict(conn, vid="v1", exp="2099-01-01T00:00:00Z", upstream=None):
    _commit(conn, commitment_id="cm1") if R.get_commitment(conn, "cm1") is None else None
    R.record_verdict(conn, verdict_id=vid, commitment_id="cm1", state="pass",
                     evidence=[{"rerun": "bash x.sh"}], verdict_by="judge",
                     expires_at=exp, upstream_versions=upstream or {"wenshu_db": "2024-06"})


def test_criterion_bump_marks_stale(conn):
    _verdict(conn)
    _crit(conn)  # v1 -> v2
    newly = R.mark_stale(conn, now=datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert [n["id"] for n in newly] == ["v1"]
    assert "criterion_bumped" in newly[0]["reasons"][0]
    assert R.get_verdict(conn, "v1")["state"] == "pass"  # 原始结论不改写


def test_upstream_change_marks_stale(conn):
    _verdict(conn)
    newly = R.mark_stale(conn, now=datetime(2026, 12, 5, tzinfo=timezone.utc),
                         upstream_versions={"wenshu_db": "2025-01"})
    assert len(newly) == 1 and "upstream_changed" in newly[0]["reasons"][0]


def test_expiry_marks_stale(conn):
    _verdict(conn, exp="2026-01-01T00:00:00Z")
    newly = R.mark_stale(conn, now=datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert "expired" in newly[0]["reasons"]


def test_fresh_verdict_not_marked(conn):
    _verdict(conn)
    assert R.mark_stale(conn, now=datetime(2026, 12, 5, tzinfo=timezone.utc)) == []


def test_stale_is_idempotent(conn):
    _verdict(conn, exp="2026-01-01T00:00:00Z")
    now = datetime(2026, 12, 5, tzinfo=timezone.utc)
    first = R.mark_stale(conn, now=now)
    second = R.mark_stale(conn, now=now)
    assert len(first) == 1 and second == []