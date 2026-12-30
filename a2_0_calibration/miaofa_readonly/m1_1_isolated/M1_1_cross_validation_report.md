# M1.1 逐条审计清单与独立源交叉验证报告（妙法主项目）

- 日期：2026-12-30
- 边界：**只读**妙法 `data/_mbi_raw.npz`、`data/industry_leadership.json`、`python/sector_breadth.py` 与通达信本地 `.day`；**未调用 TQ 会话、未改生产 `confirmed_count` / `audit_status` / `amount`、未写妙法目录**。
- 交付：`M1_1_audit_records.jsonl`（逐条清单，SHA256 `aa92ac33…`）、`M1_1_audit_summary.json`、`m1_1_audit.py`、`verify_m1_1.py` → `M1_1_test_report.json`（**8 PASS / 0 FAIL**）。

---

## 1. 结论先行

1. **原始 1332 条明细无法逐条精确「恢复」**：生产 `fill_audit` 明细只存在于 20261229 的 `qbars` 进程内存中，从未落盘（已全项目检索确认）。因此 M1.1 采用任务书允许的「重新生成」路径。
2. **确定性重生成 1836 条 / 442 只**：直接复用生产 `sector_breadth._mark_duplicate_fill_rows()`（SHA `23de166d…`），在 `_mbi_raw.npz`（SHA `b6affc65…`，850 日 × 5228 只）最近 260 日窗口 `20251203~20261229` 上逐股重建，得 **1836 条 / 442 只**；静态 POOL_A 行业成分子集 **774 条 / 185 只**。两次重建结果完全一致（V07 PASS）。
3. **逐条精确匹配独立 `.day`：1836/1836 目标日无 `.day` bar，0 条与真实成交矛盾，0 条 `UNKNOWN`**；每条均保留 `.day` 文件 SHA256。
4. **分类严格遵守证据边界**：`确认停牌 = 0`，`无行情记录但原因未确认 = 1836`，`真实成交 = 0`，`源数据缺失 = 0`，`UNKNOWN = 0`。**没有 `.day` bar ≠ 确认停牌**，缺少权威停牌/公告来源时不升级确认状态；生产仍为 `suspected=1332 / confirmed=0 / audit_status=suspected_only_not_cross_validated`。

## 2. 逐条清单字段

每行一条 JSON，包含：`code`、`trade_date`、`field`（固定 `amount`）、`detection_reason`、`detection_method`、`original_amount`、`adjusted_amount`、`prev_bar_date`、`in_static_tdxhy_pool`、`in_pool_a_tdxhy`、`source_file`、`source_sha256`、`heuristic_source_sha256`、`leadership_summary_sha256`、`independent_source`、`independent_file`、`independent_file_sha256`、`independent_bar_present`、`independent_bar_volume`、`classification`、`evidence`、`confirmed_suspension`。

样例（真实记录）：
`000008.SZ / 20260707 / prev_bar_date=20260706 / original_amount=47128300.0 → adjusted_amount=0.0 / sz/lday/sz000008.day (SHA a6f65d9a…) / 目标日无 bar / 无行情记录但原因未确认`。

## 3. 与 1332 条的口径对账

| 口径 | 条数 / 只数 | 说明 |
|---|---|---|
| 生产 `industry_leadership.json` 汇总 | 1332 / 322 | 260 日窗口累计疑似行，仅汇总、无明细 |
| 静态 POOL_A 行业成分（2421 只）在面板内重生成 | 774 / 185 | 与 19 个 8803xx/8804xx 行业板块最长前缀一致 |
| 全沪深面板（5228 只）重生成 | **1836 / 442** | 本清单交付范围，含上述子集，为同源超集 |
| 覆盖缺口 | 253 只 `.BJ` + 1 只 `.SH` + 7 个概念板块成分 | 不在 `_mbi_raw.npz` 沪深面板；概念板块成分清单需 TQ 会话，本轮只读边界未调用 |

因此**不能宣称逐条 ID 精确对应 1332 条**，也不能把 1836 条直接写回生产 `confirmed_count`。

## 4. 最小修复建议（待评审，本轮未实施）

1. 在 `_tq_daily_matrix` / `build()` 落盘时把 `rec["fill_audit"]` 明细写入独立审计文件（例如 `data/fill_audit_detail_YYYYMMDD.jsonl`），字段沿用本清单；保留汇总 SHA 与明细 SHA 绑定。
2. 独立源批量核对后，仅在「权威停牌/交易状态来源」确认时调用 `_confirm_fill_rows()` 升级状态；无权威来源时维持 `suspected_only_not_cross_validated`。
3. 不重写 `_mark_duplicate_fill_rows()`，不改 `amount=0` 的现有排除语义，保留 `flat_traded` 计入参与度分母、`stale` fail-closed 的红线。

## 5. 保留事项

- Radar A2 的 **D1（`prec` 全轴无有效值却列必需字段）仍是未解 P0 阻断项**；A2.0 **98%/95%/0.90 仅为候选阈值**。
- 妙法与 Radar 独立；本轮未启动 PIT、Radar 行业映射、A2.1 或任何生产部署。
