# F4.2 数据合同与 fail-closed 闸门修复报告

> 基线：F4.1 commit `0ee0c2e0ac0cd876ee5f6f223447b088f42aa834`（保留不覆盖）。
> 范围：仅修复判定合同、审计信息与边界测试；不美化页面、不重做 M2.3、不接生产 API、不挂载 `scan.html`、不写生产缓存、不重启 8899。
> 合同版本：`four_module_alignment_contract_v2`。

## 1. 五项审查问题的逐项修复

| 审查问题 | 级别 | F4.2 修复 |
|---|---|---|
| ① 内部子日期未进闸门（`sector_rps_date=20261227` vs `date=20261225`） | P0 | 构建器逐模块提取 `sub_dates`（行业广度 3 项、行业领导力 8 项），生成 `internal_date_consistent` 与 `internal_date_mismatches`；内核**独立重算**子日期一致性，并检查 `date_aligned_field`；不一致即 `MISALIGNED` 且闸门关闭。T04 证明即使四模块主日期全等于参考日、其余合同全 clean，仅 `sector_rps_date` 错位仍锁定闸门。 |
| ② 未来日期可能被标 `ALIGNED` | P0 | 新增 `dateValidity`：`VALID / MISSING / INVALID / FUTURE`；`d > ref` 一律 `FUTURE` → `STALE` 且理由标注「未来日期，非法」，永不进入 `ALIGNED`。T05 覆盖。 |
| ③ 缓存过期与质量降级未进判定 | P0 | 新增 `freshness`（24h 窗口、`generated_at`、`age_seconds`、`max_age_seconds`、`status`）与 `quality`（`VERIFIED / DEGRADED / FAILED`、`date_aligned_field`、`basis`、`reasons`），以及 `samples` 维度（`stocks_stale`、`stocks_missing`、`coverage_pct`、`fill_audit.unconfirmed_count`）、`degradation_reasons`、完整 64 位 `sha256`、`contract_version`。内核逐项重算，任一不满足即 fail-closed。T07/T09 覆盖六类质量降级维度。 |
| ④ 独立查看非完整审计入口 | P1 | 升级为 7 段「完整数据审计」抽屉：主日期与判定（`date_validity`/`ok`/完整理由）、内部子日期逐项 MATCH/MISMATCH 与 `date_aligned`、质量状态/判定依据/全部降级原因/快照 warnings、新鲜度与来源结构化字段、实际样本数与覆盖率（含 `fill_audit`、`verdict_counts`）、**完整 64 位 SHA256**、快照示例行。T13 覆盖。 |
| ⑤ 边界测试不足 | P0 | 由 9 项展示测试扩展为 **14 项 fail-closed 边界验收**：内部子日期错位、未来日期、非法/缺失日期、缓存年龄超限、`ok=false` 有效日期、六类质量降级、模块缺失/重复/未知、组合失败、演示数据隔离、审计完整度、自包含与配色契约。 |

## 2. 真实快照数据合同（参考交易日 20261230）

| 模块 | 主日期 | `internal_date_consistent` | 新鲜度 | 质量状态 | 关键降级/缺失原因 |
|---|---|---|---|---|---|
| RRG A | 20261229 | `true`（无子日期字段） | `FRESH` (21.9h) | `VERIFIED` | 主日期落后参考交易日 1 日 |
| RRG B | 20261225 | `true`（无子日期字段） | `EXPIRED` (79.0h) | `DEGRADED` | 缓存新鲜度 EXPIRED；主日期落后 3 日 |
| 行业广度 | 20261225 | **`false`** | `EXPIRED` (79.0h) | `FAILED` | `sector_rps_date=20261227≠20261225`；缓存 EXPIRED；`stocks_stale=15` |
| 行业领导力 | 20261229 | `true`（8 项子日期全一致） | `FRESH` (21.9h) | `DEGRADED` | `stocks_missing=20`；TQ 疑似填充 1332 条未交叉验证；`alerts.quality_warning=true` |

全局状态 `MISALIGNED`，六条件闸门 `LOCKED`，页面明确显示「综合结论暂不可用（fail-closed 硬闸门已锁定）」。
所有样本数/覆盖率/降级原因均来自真实快照原字段，未作插值或推算；无对应字段记为 `--`。

## 3. 六条件闸门（全部通过才放行）

1. 四模块集合完整且 `ok=true`（无缺失/重复/未知模块）
2. 主数据日合法且四模块完全一致（`VALID`，排除 `MISSING / INVALID / FUTURE`）
3. 主数据日等于参考交易日
4. 内部子日期一致（含 RPS / qbars / breadth / `date_aligned`）
5. 缓存新鲜度在允许窗口内（24h，隔离预览口径）
6. 数据质量无降级（样本、覆盖率、未确认疑似填充、降级原因）

`gate_open` 还额外要求 `global_status === ALIGNED`、四模块 `status === ALIGNED` 且 `contract_ok === true`——任意条件不满足一律 fail-closed。

## 4. 演示数据隔离

前端 `scenarioPayload()` 从 `ORIGINAL_PAYLOAD_SNAPSHOT` 深克隆，不修改 `PAYLOAD`；`window.__PAYLOAD_ISOLATED__` 实时校验。
T12 验证：30 轮边界变换后原始 `ORIGINAL` SHA256 不变，HTML 内嵌 `PAYLOAD` 与 `alignment_data.json` 语义一致，6 个演示场景按钮齐全且真实快照文本原样保留。

## 5. 验收结果：14 PASS / 0 FAIL

详见 `F4_2_acceptance.json`。另：内联 JS 语法校验通过；4 个生产缓存 SHA 与 M2 审计基线 `m2_date_alignment.json` **4/4 完全一致**，构建前后不变。

## 6. 交付文件

- `alignment_core.js` — F4.2 fail-closed 判定内核（浏览器 / Node 双用）
- `build_panel.py` — 扩展数据合同只读构建器
- `alignment_data.json` — 真实合同快照（含子日期/质量/新鲜度/样本/完整 SHA256）
- `alignment_panel.html` — 自包含隔离预览（7 段完整审计抽屉 + 6 个演示场景）
- `test_alignment_panel.js` — 14 项边界验收脚本
- `F4_2_acceptance.json` / `F4_2_acceptance_report.md` — 验收结果与本报告
- F4.1 原文件 `F4_alignment_panel_acceptance.json` / `F4_alignment_panel_report.md` 原样保留，对应历史提交 `0ee0c2e0...`

## 7. 未授权 / 未执行

F4.3 接入 `scan.html`、生产页面验收、生产 API 调用、生产数据写入、8899 重启、真实 TQ 与全市场 5200 只规模验证**均未执行，需单独授权**。
