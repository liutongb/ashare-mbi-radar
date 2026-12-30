# 跨项目只读调查：妙法现有 RRG 数据链路与 `ashare-mbi-radar` 行业数据缺口

- 调查日期：2026-12-30
- 性质：**只读调查**，未修改任何生产代码、页面、数据或自动化，未开发/复制 RRG 模型或四象限页面，未执行会写缓存的测试
- 调查范围：妙法主项目 `C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47`（VERSION `1.17.2.3.8.3.1`）、`C:/new_tdx_mock`、`ashare-mbi-radar`（生产目录 `C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar`）

## 总判断

**不重新开发 RRG。** 妙法已有完整 RRG 模型、四象限页面、B/R 权重联动与个股筛选通道；`ashare-mbi-radar` 缺的是**行业数据接入层**（当期静态映射可直接复用，历史 PIT 成分两边都缺）。真正需要新增的只有数据层能力，而不是 RRG 功能。

---

## 问题 1：妙法现有 RRG 实际读取什么数据？

| 层次 | 文件 / 接口 | 实际数据源 | 最新落盘 |
|---|---|---|---|
| RRG 引擎 | `python/rrg.py` | 通达信本地 `.day`（`C:\new_tdx_mock\vipdoc\{sh,sz}\lday\*.day`，32 字节/条），板块定义 `tdxzs.cfg`；**不走 TQ 会话、不占 LOCK** | `data/rrg_a_000300.json` date=20261229（26 板块）；`data/rrg_b_880008.json` date=20261225（20 概念） |
| 行业广度 / 领导力 | `python/industry_leadership.py`、`python/sector_breadth.py` | 成分股 **TQ 前复权日线**（`_tq_daily_matrix`，count=260）+ 复用 `rrg.load("a")` | `data/industry_leadership.json` date=20261229（26 板块，engine `1.17.2.2`）；`data/sector_breadth.json` date=20261225 |
| 历史行业回测面板 | `python/industry_backtest.py` | TQ 前复权成分股 800 根 + 本地 `.day` 板块指数/基准；`data/industry_backtest_cache.npz` | `data/industry_backtest_meta.json`：N=3999、T=800、20230905~20261225 |
| 服务层 | `python/serve.py` | `/api/rrg`、`/api/industry/leadership`、`/api/industry/backtest` | 前端 `web/rrg.js`（四象限）、`web/industry.js` + `industry.html`（B/R 权重）、`web/industry_bt.js` |

**计算口径**（`rrg.py:416-527`）：RS = 板块收盘 / 基准收盘，EMA(5) 平滑；`RS-Ratio = 100 + z(RS, 50) * 10`；`RS-Momentum = 100 + z(ROC(RS,10), 50) * 10`；另有 `RS-Accel`（二阶动能）、`amt_r20`/`amt_t60`（指数成交额口径）、四象限按 100 十字划分。方案 A 基准 `000300`（沪深300，26 板块 = 19 个 880xxx 通达信 2 级行业 + 7 个概念）；方案 B 基准 `880008`（全A，Top20 概念）。缓存按 `CACHE_VERSION=1.16.1-input-sha256` + 基准日 + 全部输入 `.day` 文件 SHA256 指纹失效。

**权重联动确实已存在**：`web/industry.html:180-182` 提供 `50:50 基准`（data-w=0.5）、`偏广度 70:30`（0.7）、`偏 RRG 30:70`（0.3）；`web/industry.js` 用 `S.w * breadth_score + (1-S.w) * rrg_score` 重算排序，同时保留 `breadth_score` / `rrg_score` / `gap` 独立展示；`web/rrg.js` 仅消费 `/api/rrg` 的 `rr/rm/accel/quad/trail/ret20/excess20/amt_r20/amt_t60` 等字段。个股筛选方向走 `rrg.py:265-378`（`rrg_theme` / `theme_members` / `theme_lookup`）与 `scan_market.py`。

**与 radar 的数据源关系：完全独立。** 妙法 RRG 读通达信本地 `.day` + TQ 前复权；`ashare-mbi-radar` 读腾讯 `qfqday/day` 生成的 `arr.npy / ext.npy / raw_close.npy / radar_data.js`。因此 A1 查出的 `ext.npy` 成交额覆盖率波动**不直接传导**到妙法现有 RRG 指数计算；但未来若 radar 复用 TQ 成分股广度链路，会继承同类数据完整性风险。

---

## 问题 2：行业分类映射是否已经存在？

**存在，且当前快照可直接复用；历史 PIT 映射缺失。**

1. **本地映射文件**（与 radar 共享同一 `C:\new_tdx_mock`）：
   - `T0002/hq_cache/tdxhy.cfg`：5597 条「个股 → 通达信行业码」，150818 bytes，mtime 2026-12-24 07:23:47，**当前快照，无历史版本 / 无生效日 / 无公告日**。
   - `T0002/hq_cache/tdxzs.cfg`：18272 bytes，板块代码 → `ind` 行业码前缀；`rrg.py:208-235` 用「个股行业码以板块 ind 开头」的最长前缀匹配（已修复早期截 4 位把铜 T020201 误判钢铁 T0201 的 P0）。
   - 概念板块 7 个走 TQ `get_stock_list_in_sector()` 当前成分。

2. **与 radar 股票池重合度（只读实测）**：radar `meta.json` 5220 只（sh/sz 前缀），归一化 6 位代码后与 `tdxhy.cfg` 命中 **5212 只 = 99.85%**，仅 8 只未映射。说明 radar 的行业缺口是**未接入**，不是无源可用。

3. **PIT 基础设施已建、历史数据未接入**：
   - `python/pit_membership.py`（1541 行）+ `data/pit/pit_membership.sqlite`（2.2 MB）：append-only 的 `observations` / `events_ingested` 原始证据表与派生表，字段含 `symbol / industry_id / valid_from / valid_to / announced_at / available_at / source / source_hash / change_type`，生效日与可得日严格分列，历史缺失 `unknown` fail-closed。
   - 数据库实际仅有 2 条观察：`obs_date=20261225`（`available_at=20261227`）、`obs_date=20261228`（`available_at=20261228T07:49:56Z`），均源自「当前口径快照」；`events_ingested=0`。
   - `research/pit_v1171/membership_audit.json` 明确：`history_pit_ready=false`、`pit_history_coverage.mode_B_known_pct=0.0`（548 日面板窗口内）、`research_grade=unverified`，原因是外部权威历史成分源 `exists=false`；1.17.0 行业回测面板用当前成分回填全历史，带前视/幸存者偏差，结论仅 D 级探索性。

---

## 问题 3：RRG 的相对强度和动量计算是否已经经过测试？

**是，测试覆盖较完整**（本轮只读审查测试文件，未执行测试以避免写 `data/rrg_*.json` 缓存）。

| 测试文件 | 断言点 | 关键覆盖 |
|---|---|---|
| `tools/test_rrg.py` | 38 | `.day` 保留 high/low、真实振幅、z-score 窗口含 None 不填 0、象限 100 十字、A/B 基准、分组最强 n>=2、缓存命中、前端四象限不占红绿 |
| `tools/test_rrg_p1.py` | 15 | `pct_rank` 缺失按 50 中性、缓存指纹失效、早期轮动确认 |
| `tools/test_rrg_cache.py` | 8 | 陈旧缓存根因（mtime+size+内容哈希失效、日推进重读） |
| `tools/test_industry_leadership.py` | 32 | 50:50 综合分、19 tdxhy + 7 sector、601899 归有色金属 / 600019 归钢铁、八宫格与连续性和告警 |
| `tools/test_industry_leadership_p0.py` | 25 | 停牌/一字板/陈旧/缺失分类与 fail-closed |
| `tools/test_pit_membership.py` | 95 | 多对多成员、available_at 约束、valid_to 排他边界、时区与幂等 |
| `tools/test_industry_backtest.py` / `_p1.py` | — | 历史面板与增量校验 |
| 前端验证 | — | `_verify_rrg_a.js`、`_verify_rrg_b.js`、`_verify_industry_dashboard.js`、`_verify_v1151~1154.js` |

---

## 问题 4：`ashare-mbi-radar` 是否可以复用妙法已有的行业数据结构？

| 对象 | 可复用性 | 说明 |
|---|---|---|
| 当期静态行业映射（`tdxhy.cfg` + `tdxzs.cfg`） | **可直接复用** | 同一 `C:\new_tdx_mock` 路径，99.85% 代码重合；radar 侧只需只读适配层（6 位代码归一化 + 最长前缀匹配），输出 `industry_code / industry_name`，记录 `unmapped_count=8` 与 `mapping_source_sha256` |
| `meta.json` / `names.json` 代码表 | 复用映射键即可 | radar 代码带 `sh/sz` 前缀，映射前须归一化；无需改 `names.json` |
| PIT 行业成分库查询契约 | **应复用设计，不复用数据** | 引用 `pit_membership.py` 的 `available_at / observed_sectors / unknown` 语义，避免把当前行业回填历史；但库内历史 PIT 覆盖为 0 |
| `industry_leadership.py` / `sector_breadth.py` 计算模块 | **仅借鉴，不直接 import** | 绑定 TQ 单例会话与妙法 `data/` 目录，直接复用会造成跨项目耦合和锁/会话冲突；且历史面板当前为 D 级 |
| RRG 模型与四象限页面 | **不复用、不重写** | 用户已明确保留妙法现有成果 |

---

## 问题 5：哪些只是数据接口缺失，哪些是真正需要新增的功能？

**仅数据接口缺失（适配层，不是新功能）：**
1. radar 未接入 `tdxhy.cfg` / `tdxzs.cfg`；`meta.json` 仅 `codes/axis`，`names.json` 仅 5220 个名称，`radar_data.js` 12 个顶层键无 `industry` / `industryBreadth`。
2. 缺少 6 位代码归一化 + 最长前缀映射 + `unmapped_count` 审计字段。
3. `v95_3_checks.py` 的 `check_industry` 仍为 `INDUSTRY_MODULE_ABSENT` / `NA_DOCUMENTED`，可在接口接入后切换为 `CHECKED` 并做股票数勾稽。

**真正需要新增（数据层，不涉及 RRG）：**
1. 权威历史 PIT 行业成分源（申万/中证/交易所公告，带 `valid_from/valid_to/announced_at/available_at/source_hash`）与 `ingest` 通道——妙法 `pit_membership.py` 已预留接口，但 `events_ingested=0`，两项目共同缺口。
2. 行业映射版本冻结与审计（映射 SHA、生效日、unmapped 名单），防止当前快照变化静默改写历史结果。
3. 行业口径的数据质量分级落地：与 A1 契约一致，区分整根行情缺失、成交额字段缺失、真实零成交、停牌、TQ 疑似填充行，禁止插值掩盖。

**明确不需要新增：** RRG 计算模型、RRG 四象限页面、50:50 / 70:30 / 30:70 权重模式、市场宽度与 RRG 联动、行业及个股筛选方向。

---

## 与本轮 A1 的衔接与数据质量观察

1. 两个项目的数据链路相互独立，A1 的 `ext.npy` 成交额覆盖率问题不会直接污染妙法 RRG 指数计算；但两边都暴露同一类"缓存/填充行未充分交叉验证"的问题：
   - `data/industry_leadership.json`（20261229）：`stocks_total=4301`、`valid=4276`、`missing=20`、`suspended=5`，`fill_audit` 有 **1332 条疑似 TQ 前值填充行**（322 只，已排除），`audit_status=suspected_only_not_cross_validated`。
   - `data/industry_backtest_meta.json`（20261225）：`fill_audit` 有 **3824 条疑似填充行**（644 只），同样 `suspected_only_not_cross_validated`。
2. 快照日期不同步：`rrg_a_000300.json` 与 `industry_leadership.json` 为 20261229，`rrg_b_880008.json` 与 `sector_breadth.json` 仍为 20261225（2026-12-30 收盘后尚未刷新，属调度观察，非程序错误）。
3. 建议顺序：**A1 行情采集完整性修复优先**；行业侧先只做"当期静态映射只读适配 + 映射审计"，历史 PIT 与行业广度在权威成分源确认后再评估，不与 A1 混合开发。

## 边界声明

本轮仅做只读文件读取、JSON/SQLite 查询与代码静态审查；未修改 `v95.2.1` 核心策略、未改妙法任何代码或产物、未覆盖三日验收基线、未部署页面、未启动行业模块开发或 RRG 扩展。
