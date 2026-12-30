# M1 只读核查：1332 条疑似 TQ 前值填充交叉验证

- 日期：2026-12-30
- 边界：**只读源码与原始数据；未调用 TQ 会话、未改妙法生产代码/数据/缓存、未重启 8899**
- 配套证据：`m1_cross_validate.py`、`m1_cross_validation.json`、`M1_M2_readonly_test_report.json`

---

## 1. 结论先行

1. **启发式方向正确，未把真实成交误标为填充。** 在 `_mbi_raw.npz`（全市场 5228 只 × 850 日）上以 `_mark_duplicate_fill_rows` 的同一判据回放，260 日窗口（20251203~20261229）得到 **1836 条疑似行 / 442 只股票**（4301 成分股集合的超集）；逐条对照通达信本地 `.day` 独立未复权源，**1836/1836 = 100% 对应「目标日无 `.day` bar（停牌）」**，0 条与真实成交矛盾，0 条 UNKNOWN。
2. **口径必须澄清：1332 条是 260 日窗口累计「行」，涉及 322 只股票，不是 20261229 当日 1332 只股票。** 当日 `industry_leadership.json` 明确为 `stocks_total=4301 / valid=4276 / flat_traded=15 / suspended=5 / stale=0 / missing=20`；当日按停牌语义排除的是 **5 只**。
3. **「确认」仍为 0 是代码路径事实，不是数据错误事实。** `fill_audit.confirmed_count=0`、`verification_source="none"`、`audit_status="suspected_only_not_cross_validated"` 的根因是生产从未调用 `_confirm_fill_rows()`，且 `fill_audit` 明细未落盘；本轮已用独立源给出强证据，但没有改写生产任何确认状态。

---

## 2. 源码链路证据

| 位置 | 事实 |
|---|---|
| `python/sector_breadth.py:420-477` `_tq_daily_matrix` | `get_market_data(fields=["Close","High","Low","Amount"], period="1d", count=260, dividend_type="front", fill_data=True)`，每批 800 只；构造 `rec{d,h,l,c,a}` 后调用 `_mark_duplicate_fill_rows(rec)` |
| `sector_breadth.py:280-330` `_mark_duplicate_fill_rows` | 判据 `a[i] > 0 且 a[i]==a[i-1] 且 c/h/l[i]==c/h/l[i-1]` → 将 `a[i]=0`，并写 `fill_audit`：`duplicate_fill_suspected=True, duplicate_fill_confirmed=False, original_amount, adjusted_amount=0, detection_reason="ohlc_and_amount_equal_prev_row", detection_method="tq_fill_data_true_heuristic", verification_source=None` |
| `sector_breadth.py:333-346` `_confirm_fill_rows` | 设计为用独立源（如 `fill_data=False`）确认，仅置 `confirmed=True` 与 `verification_source`，不改原始/修正成交额；**生产未调用** |
| `sector_breadth.py:356-417` `summarize_fill_audit` | 汇总 `suspected/confirmed/unconfirmed/excluded/affected_codes`，`confirmed==0` 时固定输出 `suspected_only_not_cross_validated` |
| `python/industry_leadership.py:204-220` `_get_qbars` | `count=260` 调 `_tq_daily_matrix`；`:529` 调 `summarize_fill_audit(qbars, dates=None, audit_asof=target_date)` —— **统计整个 260 日窗口，不是当日** |
| `python/industry_leadership.py:66-128` `_classify_stock_dates` | 当日 `amount<=0` 归 `suspended`（注释含「TQ 停牌日/前值填充日」）；`amount>0` 且 OHLC 全同归 `flat_traded` 且计入参与度分母，不误判停牌 |
| `tools/_probe_tq_fill.py` / `_probe_tq_fill_report.md` | 2026-12-26 仅测 4 只标的，`fill_data=True/False` 完全一致、0 疑似；与 `sector_breadth.py:283` 注释「800 只/批出现整根复制（000524.SZ 20260625~0707）」存在样本范围差异，不能据此否定批量路径的填充现象 |

## 3. 原始数据证据

- `data/industry_leadership.json`（20261229 22:07:03）：`date=20261229`，`fill_audit`：`suspected=1332 / confirmed=0 / unconfirmed=1332 / excluded=1332 / affected_codes=322 / recognition_basis=tq_fill_data_true_heuristic / verification_source=none / audit_status=suspected_only_not_cross_validated`。
- `data/_mbi_raw.npz`（850 日 × 5228 只，20230629~20261229，TQ 前复权面板，保留 NaN）：260 日窗口回放得 1836 条 / 442 只；全 850 日回放得 5186 条 / 863 只。
- 成分股子集核对：只读 `rrg._load_hy_map()` / `tdxzs.cfg` / `POOL_A` 得到 2421 只 tdxhy 成分（缓存记录 2420），对应 778 条 / 185 只；余下约 554 条 / 137 只来自 7 个概念板块成分，与 1332 / 322 的量级与结构一致。
- 独立源 `C:\new_tdx_mock\vipdoc\{sh,sz}\lday\*.day`（未复权、32B/bar）：逐条核对 1836 条，全部为目标日无 `.day` bar；`20261229` 当日面板与 `.day` 对照为 5225 一致 / 3 双缺 / 0 分歧。

## 4. 已证实 / 尚未证实 / 建议修复

**已证实**
- 1836 条全市场疑似行（含 1332 条成分股口径的同源超集）在通达信独立源中均为停牌无 bar，因此 `_mark_duplicate_fill_rows` 将 `amount` 置 0 并排除出参与度分母的方向正确。
- 0 条与真实成交矛盾；`flat_traded` 与 `suspended` 的当日分类口径未受启发式误伤。

**尚未证实**
- 1332 条原始 `fill_audit` 逐条明细未落盘，无法做到「逐条 ID 精确对齐 1332 条」；本轮采用全市场 1836 条超集逐条验证 + 成分股子集结构核对。
- 生产 `duplicate_fill_confirmed` 仍为 0；本轮未调用 `_confirm_fill_rows()`、未改生产确认状态。
- 未在同一 800 只批次上直接对照 TQ `fill_data=True/False`（需占 TQ 单例锁，触碰只读边界），因此「整根复制由 `fill_data=True` 参数引起」仍属源码注释推断；可证实的是「停牌日无真实成交、TQ 批量路径返回了前值副本」。

**最小修复建议（本轮未实施）**
1. 在 `_tq_daily_matrix` / `build()` 落盘时把 `fill_audit` 明细（code/date/original_amount/adjusted_amount/verification_source）写入独立审计文件，使 1332 条可逐条复核。
2. 以通达信 `.day` 独立源（或同批 `fill_data=False`）对疑似行批量交叉确认，再调用 `_confirm_fill_rows()` 将 `audit_status` 升级为 `all_confirmed`；确认后仍保留审计记录，不删除、不覆盖原始成交额。
3. 报告与文档统一表述：「1332 条为 260 日窗口累计疑似行、涉及 322 只；当日停牌排除 5 只」，避免误解为当日 1332 只股票。
4. 保留 `flat_traded` 计入参与度分母、`stale` fail-closed 的现有红线，不改 RRG 计算模型。
