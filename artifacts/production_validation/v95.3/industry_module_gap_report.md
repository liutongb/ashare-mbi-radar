# 调查 B：行业模块缺失差距报告（只读）

- 报告日期：2026-12-30
- 调查对象：连续三日 `INDUSTRY_MODULE_ABSENT`
- 边界：只读检查生产数据结构、代码与页面；只给最小可行方案与风险，**未开发、未扩展 RRG**

## 1. 判定：完全未实现（数据未接入 + 计算未实现 + 页面未展示）

不是"数据已有但页面未展示"，也不是"模块已实现但某日数据缺失"。三日 `INDUSTRY_MODULE_ABSENT`（`NA_DOCUMENTED`，非阻断 P1）准确反映了当前覆盖范围。

| 层次 | 检查结果 | 证据 |
|---|---|---|
| 数据缓存 | `meta.json` 仅 `axis`、`codes`；`names.json` 仅 `code → 名称`（5220 条）；无行业分类字段 | `radar/meta.json`、`radar/names.json` |
| 生产数据产物 | `radar_data.js` 顶层 12 键：`as_of, generated_at, hist, index, p0p1, pitUniverseAudit, quality, stocks_external, total_stocks, universe, v90, v90meta`，**无 `industry` / `industryBreadth`**；`radar_stocks.js` 亦无行业字段 | 线上备份 `backup_online_v95/publish/` |
| 生产代码 | `radar_v90_stats.py:839-840` 明确注释：`sectorNote` —「板块集中度 = 交易板块（沪市主板/深市主板/创业板/科创板/北交所），**非证监会行业（本地无行业映射）**；行业集中度/行业HHI 需另接行业数据，本版未做」；其余生产 Python 无行业计算 | `radar/radar_v90_stats.py`、生产目录 `*.py` 全量检索 |
| 页面 | 线上 `index.html` 仅 4 处行业相关文本，全为上述「局限说明」，无行业广度 UI | `backup_online_v95/publish/index.html` |
| 验证层 | `v95_3_checks.py:266-282` `check_industry` 期待 `radar_data.industry` 或 `industryBreadth` 含 `date/asOf` 与 `rows`；当前返回 `NA_DOCUMENTED` + P1 `INDUSTRY_MODULE_ABSENT` | `day_1..3_validation.json`、`three_day_anomalies.json` |

生产目录检索 `*industry* / *行业* / *sector* / *sw*` 无任何行业分类映射文件。现有「板块集中度」是交易板块口径，不能冒充行业广度。

## 2. 最小可行实现方案（MVP，仅方案，待批准）

目标：在**不改动 v95.2.1 核心策略与 Regime/Swing 阈值**的前提下，新增独立只读行业广度模块并在前端可见。

1. **数据依赖（关键前置）**
   - 新增静态映射 `industry_map.json`：`code → 一级行业代码/名称`。建议申万一级（31 个）或中信一级，需明确来源、授权与更新频率。
   - **PIT 一致性**：行业分类变更需带生效日期，禁止用当前分类回填历史（与 v94 `SURVIVORSHIP_BIAS_NOT_RESOLVED` / PIT 审计纪律一致）；无法取得历史分类时，只展示当日截面广度，不用于历史回测。
   - 映射覆盖 5220 只股票，未映射股票单列 `unmapped_count`，**不插值、不归入"其他行业"掩盖**。

2. **独立计算模块（新增文件，不触碰冻结源码）**
   - 输入：`meta.json`（codes/axis）、`arr.npy`（qfq OHLC）、`ext.npy`（amount/volume/turn）、`industry_map.json`。
   - 输出：在 `radar_data.js` 顶层新增 `industry` 对象：
     `{"asOf": "YYYY-MM-DD", "status": "CHECKED", "industryScheme": "SW-1", "coverage": {...}, "unmapped_count": N, "rows": [{"code","name","count","ma5Pct","ma20Pct","ma50Pct","advancePct","amountYuan","amountPct","breadthPct"}]}`。
   - 口径按**合并口径**（行业内有效股票数加权），不用按票平均；成交额列沿用 `ext[:,:,0]`，并显式披露成交额缺失股票数（参见调查 A，避免覆盖率波动被行业模块继承）。

3. **页面展示（最小）**
   - 新增一张行业广度表（行业名、股票数、MA20 上方占比、涨跌家数、成交额占比），按行业广度排序；仅展示当日截面。
   - 配色遵循 Jerry 铁律：涨跌方向用红涨绿跌并带 `+/-` 与箭头冗余；强度条、状态徽章、选中态用中性蓝/琥珀/灰，不占用红绿。展示 `asOf` 与映射覆盖率、`unmapped_count`。

4. **验证层衔接**
   - `check_industry` 从 `NA_DOCUMENTED` 切换为 `CHECKED`：`industry.date/asOf == 期望交易日`、行业数 > 0、`sum(rows.count) + unmapped_count == 5220`、`amountPct` 汇总勾稽、禁止 NaN/Inf 作为有效值通过。

## 3. 数据依赖与风险

| 风险 | 说明 | 缓解 |
|---|---|---|
| 行业分类来源与授权 | 本地无映射；申万/中信分类通常需要授权或稳定公开源 | 先确认可用源与更新频率，再立项；不抓不可靠网页临时拼凑 |
| PIT 历史一致性 | 用当前行业分类计算历史行业广度会引入前视偏差 | 仅在有生效日期的映射下支持历史；否则限定当日截面并明确标注 |
| 覆盖率继承 | 12/28~12/30 成交额覆盖率 73%~99% 波动会传导到行业成交额占比 | 先完成调查 A 的数据就绪改进，行业模块披露缺失股数与覆盖率 |
| 验收基线变更 | 新增 `radar_data.js` 字段会改变产物 SHA 与验收基线 | 另立新版本基线，旧 `v95.3-acceptance-baseline/1` 保持不可覆盖 |
| 与 RRG 的关系 | 行业广度是 RRG 的必要前置，但不等于 RRG | 本轮不做 RRG；待行业广度稳定验证并单独批准后评估 |

## 4. 建议决策顺序

1. 先批准调查 A 的采集/覆盖率改进（提高数据可信度）；
2. 确认行业分类数据源与授权，再批准行业模块 MVP 开发；
3. 行业广度在真实交易日稳定通过 `CHECKED` 后，另行评估 RRG 联动。

任何生产核心代码修改、页面部署或策略口径变更均需再次批准；本轮未执行任何开发。
