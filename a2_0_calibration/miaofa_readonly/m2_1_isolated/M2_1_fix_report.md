# M2.1 收盘调度隔离修复报告（妙法主项目）

- 日期：2026-12-30
- 边界：**仅隔离实现、测试与评审；妙法生产代码、缓存、8899 服务、前端均未修改**；与 Radar / A1 / A2 完全独立，不 import 妙法模块进入 Radar。
- 隔离实现：`close_pipeline_industry.py`；测试：`test_m2_1.py` → `M2_1_test_report.json`（**21 PASS / 0 FAIL**）；生产状态只读取证：`M2_1_production_state.json`。

---

## 1. 根因回顾与依赖梳理

M2 已证实：`close_pipeline.py` 的 5 阶段闭环（`wait_calendar → breadth → scan → regime_check → mbi`）不含 RRG A/B、`sector_breadth`、`industry_leadership`；四个模块全靠 `/api/*` 或手工 CLI 懒重建。截至本轮只读取证，生产缓存仍是 RRG A / 领导力 `20261229`，RRG B / 行业广度 `20261225`，`MISALIGNED`。

| 阶段 | 输入依赖 | 锁 / 缓存写入 | 执行顺序理由 |
|---|---|---|---|
| `rrg_a` | 本地通达信 `.day`（`000300` + POOL_A） | 进程内 `_gen_lock`，`_save_json` 直接覆盖 | **必须先于** `industry_leadership`（其 `build()` 调用 `rrg.load("a")`） |
| `rrg_b` | 本地 `.day`（`880008` + 概念池） | 同上，不碰 TQ LOCK | 与 A 独立，串行避免重复扫 269 个概念 |
| `sector_breadth` | TQ 前复权日线（800 只/批）+ `.day` | `SNAP + ".tmp"` → `os.replace` | TQ 消费方，与下一阶段串行避免争抢 TQ 单例锁 |
| `industry_leadership` | `rrg.load("a")` + TQ 260 日成分股矩阵 | `SNAP + ".tmp"` → `os.replace` | 依赖 `rrg_a` 与 TQ，放最后 |

**不改** `_cache_valid` 指纹逻辑、RRG 算法/四象限/50:50·70:30·30:70 权重、TQ 单例锁策略、既有 5 阶段与计划任务触发时间。

## 2. 隔离实现要点

1. **阶段编排**：`run_industry_stages(planned_date, cache_dir, builders, ...)` 在注入的隔离 `cache_dir` 中按 `rrg_a → rrg_b → sector_breadth → industry_leadership` 串行执行，追加在既有 5 阶段（含 `mbi`）之后。
2. **逐阶段审计**：每阶段固定记录 `planned_trade_date`、`actual_data_date`、`started_at`、`ended_at`、`elapsed_s`、`result`（built/reused/skipped）、`status`（SUCCESS/WARN）、`cache_file`、`cache_sha256`、`data_sha256`（剔除易变时间戳的内容 SHA）、`error`；append-only `journal.jsonl` 记录 `run_start / stage_start / stage_end / run_end`。
3. **幂等与恢复**：同日有效缓存直接复用（不重建、SHA 不变）；`temp + fsync + os.replace` 原子写；启动时清理遗留 `.json.tmp.*` 孤儿文件；中途退出后可从未完成阶段继续。
4. **失败隔离**：单模块异常捕获为 `WARN`，记录失败原因与现存旧缓存日期，**不删除旧缓存、不抛异常、`core_pipeline_blocked=False`**，既会影响综合结论放行，也不阻断扫描/regime 闭环。
5. **统一日期闸门**：`alignment_report()` 比较四模块实际数据日与计划交易日，任一缺失或落后即 `MISALIGNED` 并输出逐模块日期提示，`composite_conclusion_allowed=False`。
6. **页面一致性闸门**：`evaluate_display_consistency()` 校验后台四模块 `asof`、页面展示日、扫描日及 C3 结论层 `VERIFIED` 状态；任一不一致即 `STALE` + 「不下跨模块综合结论」，与 `web/c3_rrg_deck.js:162-167`、`web/c3_industry_breadth.js:167-218`、`web/env.js:100-102` 现有 fail-closed 语义一致。

## 3. 测试矩阵（21 PASS / 0 FAIL）

| 场景 | 用例 | 结果 |
|---|---|---|
| 四模块全部成功 | T01（含六要素、核心闭环不受阻） | PASS |
| 单模块失败 | T02（注入 `sector_breadth` 失败，仅 WARN，不写半成品缓存） | PASS |
| 两模块日期不一致 | T03（`rrg_b` / `sector_breadth` 停留 20261225） | PASS |
| 缓存仍是旧交易日 | T04（四份 20261225 缓存 → 全部重建到 20261230） | PASS |
| 重复执行 | T05（二次全复用、文件 SHA 不变；强制重建 `data_sha256` 不变） | PASS |
| 中途进程退出 | T06（写 tmp 后 SystemExit；journal 记录前两阶段，恢复清理孤儿 tmp 并补齐） | PASS |
| 下一交易日恢复 | T07（20261229 → 20261230 四模块全部重建并对齐） | PASS |
| 页面展示日期与后台不一致 | T08（页面 RRG B 显示 20261225 / 后台 20261230 → STALE 禁止综合结论；C3 非 VERIFIED 同样阻断；C3 源码硬闸门只读断言） | PASS |
| 依赖顺序与最小修复边界 | T09 | PASS |
| 生产文件 SHA 未变 | T10（13 个生产源码/缓存文件 SHA 前后一致） | PASS |

## 4. 生产变更最小建议（**待单独授权，本轮未实施**）

1. `close_pipeline.py` 在 `mbi` 之后追加 4 个重建阶段 + 1 个日期对齐检查；全部复用上面隔离实现的失败隔离、原子写、journal 与幂等策略。
2. `/api/rrg`、`/api/industry/leadership`、`/api/sector/breadth` 响应中补齐四模块 `asof` 与 `date_alignment`，页面仅展示、不再作为数据更新触发者。
3. `web/rrg.js` 在 A/B 方案切换时显示跨方案日期不一致提示；`web/industry.js` 在 `date_aligned=false` 时显式列出四模块日期，禁止跨模块综合结论。
4. `daily_snapshot.py` 冻结当日快照前做四模块日期校验，不一致时标注 `aligned=false`，不把跨日缓存冻结为当日快照。

## 5. 保留事项（不得因本阶段通过而遗忘）

- Radar A2 的 **D1（`prec` 全轴无有效值却被列为必需字段）仍是未解决的 P0 阻断项**；A2.0 回放中临时剔除仅为对照。
- A2.0 的 **98% / 95% / 0.90 仅为候选初值，不是生产批准阈值**。
- 妙法与 Radar 保持独立运行、独立缓存、独立发布；Radar 后续仅读取 `tdxhy.cfg` / `tdxzs.cfg` 做独立适配，不 import 妙法 Python 模块。
