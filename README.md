# fd-commitment-registry

> **承诺市场板块的服务实现** — 让「通过」成为可复算、可过期、不可自证的记录。

承诺登记与裁决账的最小服务。它把 `establish-commitment-market-ability` 里那几条
「写不进去坏数据」的规格落到代码：边界正反两面、判据在册且钉版本、执行者不得自证、
无法判定须带缺失清单、证据须可复跑、通过有保质期。

**纯 SQLite，零外部依赖，零网络。** MCP 面与 CLI 是同一层的两个壳。

## 它保证的五件事（每条都有测试证明会拒）

| 规格 | 拒收码 |
|---|---|
| 反面边界为空 | `refuse_empty` |
| 判据类型不在五型闭集 | `kind_unsupported` |
| 判据无 `counterCase`（红不了） | `counter_case_missing` |
| 判据无「判过红」的可复核记录 | `red_evidence_missing` |
| 承诺引用未在册判据 | `criterion_unregistered` |
| 判据未钉版本 | `criterion_unpinned` |
| `agent` 类承诺无人类责任人 | `liability_holder_missing` |
| 执行者验收自己的产出 | `self_certification` |
| 「无法判定」缺缺失清单 | `missing_manifest_absent` |
| 证据没有可复跑路径 | `evidence_not_rerunnable` |

## 用 CLI

```bash
export COMMITMENT_REGISTRY_DB=/tmp/commitment.db

# 1. 登记判据（必须带反例与红证据，否则被拒）
commitment-registry criterion --id c-report --kind report-landed \
  --body "报数落槽" --counter-case "槽位为空或键名不符" \
  --author alice --red-evidence "fixture: 空槽位判红" --upstream wenshu_db

# 2. 立承诺（引用在册判据并钉版本）
commitment-registry commit --id cm-1 --deliver "一份报告" --refuse "不写生产" \
  --criterion c-report@1 --executor human-with-agents --at-risk 100 \
  --deadline 2026-12-31T00:00:00Z

# 3. 记裁决（non-self, 证据可复跑）
commitment-registry verdict --id v-1 --commitment cm-1 --state pass \
  --rerun 'bash verify.sh' --verdict-by judge --expires 2027-06-01T00:00:00Z \
  --upstream wenshu_db=2024-06

# 4. 扫陈旧（判据升版后，旧裁决自动标陈）
commitment-registry stale
```

## 用 MCP

```bash
COMMITMENT_REGISTRY_DB=/tmp/commitment.db commitment-registry-mcp \
  --transport http --host 127.0.0.1 --port 8330
```

六个工具：`register_criterion` / `create_commitment` / `get_commitment` /
`record_verdict` / `get_verdict` / `mark_stale_verdicts`。

## 测试

```bash
PYTHONPATH=. python3 tests/test_registry.py    # 或 pytest tests/
```

## 边界（如实）

- **不含**执行、调度、计费、门面。它只做登记与裁决。
- **不含**判据册的公地运营（竞争判据、作者组织）——那需要多租户，本服务是单库。
- 陈旧由本服务算，但**定时调度在别处**（`fd-infra-deploy` 的 CronJob，见 change 5.3）。

规格：`openspec/changes/implement-commitment-registry-service/` 与
`openspec/changes/establish-commitment-market-ability/specs/`。
