# M2 只读核查：RRG 与行业广度日期对齐（20261229 vs 20261225）

- 日期：2026-12-30
- 边界：**只读源码与缓存元数据；未调用 /api、未重建缓存、未重启 8899、未部署页面**
- 配套证据：`m2_date_alignment.py`、`m2_date_alignment.json`、`M1_M2_readonly_test_report.json`

---

## 1. 结论先行

**根因是调度缺口（按需懒加载 + 收盘闭环未覆盖），不是缓存键失效，也不是 RRG 模型计算错误。**

- `close_pipeline.py` 的收盘闭环只编排 5 个阶段（`wait_calendar → market_breadth.py --auto → scan_market.py → regime_check → market_breadth_intel.py --auto`），**完全没有调用 RRG 方案 A/B、`sector_breadth.py`、`industry_leadership.py`**。
- RRG / 行业广度 / 领导力均为「请求或 CLI 触发时才校验指纹并重建」：`/api/rrg` 与 `/api/industry/leadership`、`/api/sector/breadth` 默认 `refresh=0`。因此没有人访问或没有定时重建时，缓存会停留在上次触发的交易日。
- 12/29 22:06~22:07 有一次外部触发，仅重建了方案 A 与 `industry_leadership.json`（二者与 TQ 广度同为 20261229、`date_aligned=true`），**未重建方案 B 与 `sector_breadth.json`**，故这两者停留在 12/27 13:00/13:02 生成的 20261225。
- 今日 12/30 基准 `.day`（`sh000300.day`、`sh880008.day`）末根已到 `20261230`，但四个缓存仍为 12/29 或 12/25 —— 再次印证无自动重建。

---

## 2. 原始数据证据（缓存日期与 mtime）

| 缓存 | 日期 | 生成时间 | 说明 |
|---|---|---|---|
| `data/rrg_a_000300.json` | **20261229** | 2026-12-29 22:06:31 | 22:06 被重建 |
| `data/industry_leadership.json` | **20261229** | 2026-12-29 22:07:03 | `rrg_date=20261229, breadth_date=20261229, date_aligned=true` |
| `data/rrg_b_880008.json` | **20261225** | 2026-12-27 13:00:52 | 未随 12/29 重建 |
| `data/sector_breadth.json` | **20261225** | 2026-12-27 13:02:14 | 未随 12/29 重建 |
| `history/daily/20261229/rrg.json` | 20261225 | 2026-12-27 17:11:33 | 21:40 快照冻结于 22:06 更新前 |
| `history/daily/20261229/industry_breadth.json` | 20261225 | 2026-12-27 13:02:14 | 同上 |
| `history/daily/20261229/industry_leadership.json` | 20261225 | 2026-12-27 23:36:19 | 同上 |
| `sh000300.day` / `sh880008.day` | **20261230** | 16:00 写盘 | 基准 `.day` 已就绪，缓存未重建 |

## 3. 源码与缓存键证据

| 入口 | 缓存失效机制 | 是否自动随收盘运行 |
|---|---|---|
| `python/rrg.py:89-102,861-884` `load(mode, bench, refresh=False)` | `CACHE_VERSION="1.16.1-input-sha256"` + 基准 `.day` 末根日期 + 全部 `input_codes` 文件内容 SHA 指纹；变了才 `_build` | 否；仅 `/api/rrg` 或 `python rrg.py <mode>` 触发 |
| `python/serve.py:827-842` `_api_rrg` | 默认 `refresh=0`，命中有效缓存直接返回 | 否（被动） |
| `python/sector_breadth.py:1710-1776` `load(refresh=False, max_age_s=600)` | 10 分钟 TTL + `_sig()`（源文件与 vipdoc 目录 mtime） | 否；`/api/sector/breadth` 被动触发 |
| `python/industry_leadership.py:761-820` `load(max_age_s=600)` | 10 分钟 TTL + TQ 广度重建；`load_readonly` 纯快照只读 | 否；`/api/industry/leadership` 被动触发 |
| `python/close_pipeline.py:164-251` `run_pipeline` | 5 阶段闭环，只含 `market_breadth.py --auto` / `scan_market.py` / `regime_check` / `market_breadth_intel.py --auto` | **是，但不覆盖 RRG 与行业广度** |

缓存键本身设计有效（指纹+基准日+TTL 均能识别陈旧），问题在于**没有稳定的收盘触发者**。`industry_leadership.json` 的 `date_aligned=true` 只校验其内部的 RRG A 与 TQ 广度同为 20261229，**不校验 `rrg_b_880008.json` 与 `sector_breadth.json` 的新鲜度**。

## 4. 页面是否可能混合展示不同交易日数据？

- **展示层：可能。** `web/rrg.js:168` 与 `web/industry.js:265` 各自显示所读缓存的 `数据日`；RRG 二级页切换方案 A（12/29）与方案 B（12/25）时，仅显示各自日期，没有跨方案日期一致性提示；用户在同一页面会话中会看到不同交易日的轮动结果。
- **结论层：已有保护，不会静默输出确定性结论。** `web/c3_rrg_deck.js:120-165`、`web/c3_industry_breadth.js:161-216`、`web/env.js:84-98` 对 RRG/广度/扫描/快照日期做一致性校验，不一致时标「未验证」并列出风险原因。

因此这是**数据新鲜度与展示一致性问题**，而非 RRG 模型计算错误。

## 5. 最小修复设计（本轮未实施）

1. **收盘闭环补齐触发（最小且隔离）**：在 `close_pipeline.py` 既有 5 阶段通过后，新增独立阶段依次调用 `rrg.load("a", refresh=True)`、`rrg.load("b", refresh=True)`、`sector_breadth.load(refresh=True)`、`industry_leadership.load(refresh=True)`；失败仅告警，不阻断既有扫描/regime 闭环，不新增数据源、不重启 8899、不改计划任务触发时间。
2. **统一日期一致性元信息**：在 `/api/rrg` 与 `/api/industry/leadership` 响应中补齐四模块 `asof`（rrg_a / rrg_b / breadth / leadership）与 `date_alignment`；`web/rrg.js` 在 A/B 切换时显示跨方案日期不一致提示。
3. **快照冻结闸门**：`daily_snapshot.py` 写入 `history/daily/YYYYMMDD/` 前校验四模块日期，不一致则标注 `aligned=false` 或拒绝把跨日缓存冻结为当日快照。
4. **明确不改**：`rrg.py` 的 `_cache_valid` 指纹逻辑、RRG 模型与四象限页面、50:50 / 70:30 / 30:70 权重联动、TQ 单例锁策略。
