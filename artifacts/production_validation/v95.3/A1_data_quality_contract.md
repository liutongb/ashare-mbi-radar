# A1 数据质量契约（隔离设计 v0.1，待独立审查）

> 本文件定义 **data_complete** 层，与 v95.3 已通过的 **data_ready** 层分离。
> 所有门槛均为**建议初值**，须经指标敏感性标定与独立审查后方可进入生产；本阶段未改动生产采集流程、未覆盖生产数据。

## 1. 四级质量分级

| 等级 | 定义 | 发布策略（建议） |
|---|---|---|
| `COMPLETE` | 全部启用指标均达到对应完整覆盖率与有效样本要求，且无未知来源字段 | 允许正式计算与发布 |
| `PARTIAL` | 存在缺失，但影响范围明确、逐指标可标注，且不低于各指标 PARTIAL 下限 | 仅在页面与简报显著标注 `PARTIAL` 及逐指标覆盖率后有条件发布，并生成审计记录 |
| `INCOMPLETE` | 缺失影响核心指标可信度，或有效样本低于下限 | **禁止发布**；触发定向补抓；补抓失败保留缺失并暂停（DAY_FAILED + PAUSED） |
| `UNKNOWN` | 输入文件缺失/不可读、数组形状不一致、无外部停牌或"源不提供"标记导致无法确认完整性 | **禁止发布**；按 fail-closed 处理，不得推断为 COMPLETE |

整体等级 = 各启用指标等级中的**最差等级**（`UNKNOWN` 优先覆盖）。

## 2. 缺失分类（不得混同）

| 分类 | 判定条件 | 是否缺失 | 允许补抓 |
|---|---|---|---|
| `RAW_BAR_MISSING` | qfq close、raw_close、amount、volume 同步无效 | 是 | 是 |
| `PRICE_MISSING_ONLY` | 仅 qfq close 无效 | 是 | 是 |
| `RAW_CLOSE_MISSING` | qfq close 有效，raw_close 无效 | 是 | 是 |
| `AMOUNT_FIELDS_MISSING` | amount / volume / turn 同时无效，close 有效 | 是 | 是 |
| `FIELD_PARTIAL_MISSING` | amount / volume / turn 部分无效 | 是 | 是 |
| `TRUE_ZERO_VOLUME` | amount=0 且 volume=0 且 close 有效 | **否（真实零成交）** | 否 |
| `SUSPENDED` | 外部停牌标记明确给出 | **否（停牌）** | 否 |
| `SOURCE_NOT_PROVIDED` | 数据源明确声明不提供该字段 | **否（已知原因缺字段）** | 否 |
| `VALID` | 全部所需字段有效 | 否 | 否 |

**关键约束**：在未接入外部停牌日历与数据源字段声明前，不得把 `RAW_BAR_MISSING` 自动归因于"停牌"或"数据源明确不提供"；契约会显式标记 `suspension_flags_provided=false`、`source_not_provided_flags_provided=false`，并保留原始缺失分类。

## 3. 分指标覆盖率与有效样本要求（建议初值）

单设全局 99% 阈值会误伤对单日缺失容忍度不同的指标；以下按敏感性独立设定：

| 指标族 | 依赖字段 | COMPLETE 下限 | PARTIAL 下限 | 有效样本比例下限（5220 池） | 敏感性依据 |
|---|---|---|---|---|---|
| `price_ma_breadth`（MA5/20/50/120/250） | qfq close | 98.0% | 95.0% | 90%（≈4698） | 分母=价格有效股数；整根价格缺失直接改变分子分母 |
| `amount_breadth`（upAmt/dnAmt/totAmt/UDVR/upShare） | amount | 98.0% | 95.0% | 90%（≈4698） | `np.nansum` 把 NaN 当 0，金额被系统性低估，比例扭曲 |
| `volume_turn` | volume、turn | 98.0% | 95.0% | 90%（≈4698） | 与 amount 同源同步缺失，影响流动性/涨跌停统计 |
| `limit_and_raw_price`（zt/dt/zb、参考价） | raw_close（主）、prec（可选降级） | 98.0% | 95.0% | 90%（≈4698） | `fac=raw_close/qfq_close`、`open_raw` 与涨跌停价依赖；当前缓存 `ext[:,:,3]` prec 全 NaN，v95.2.1 已有 `_prev_ref_matrix` / `LIMIT_REFERENCE_UNAVAILABLE` 回退，故 prec 缺失按"降级可观测"记录，不把整个指标判 UNKNOWN |
| `long_window_250d`（NH/NL、strong、Stage2） | 250 日 close 窗口 | 95.0% | 90.0% | 85%（≈4437） | 已有 `cnt>=250` 预热；单日缺失容忍度略高，但须报有效样本 |
| `portfolio_simulation`（simulate_orders） | amount、raw_close、prec | 98.0% | 95.0% | 90%（≈4698） | 1% 参与约束与 `LIMIT_REFERENCE_UNAVAILABLE` 判定依赖 |

有效样本比例下限与覆盖率门槛**相互独立**：覆盖率控制缺失比例等级，有效样本下限防止在极小样本上给出看似正常的百分比。

## 4. 与 data_ready 的关系

```text
data_ready  （v95.3 已有）
  ├─ 缓存文件齐全、axis/summary/radar_data/线上已发布日期一致
  ├─ 版本与冻结源码 SHA 一致
  └─ amount 有效股数 > 0  ← 仅证明"非空"
        ↓ 通过后
data_complete（A1 新增，本阶段仅隔离设计）
  ├─ 逐股 9 类缺失分类统计（含真实零成交/停牌/源不提供区分）
  ├─ 逐指标覆盖率与有效样本判定
  ├─ 四级质量 grade + 逐指标等级明细
  └─ 发布策略：COMPLETE/PARTIAL/INCOMPLETE/UNKNOWN
```

`data_ready=True` 且 `data_complete=INCOMPLETE` 时：不得计算/发布，应先执行定向补抓；补抓后重评；超过最终截止仍不达标则 `DAY_FAILED + PAUSED`，保留现场。

## 5. 明确禁止项

- 禁止插值、前向填充、用行业/同板块均值或历史均值替代成交额。
- 禁止把 `np.nansum` 的 NaN→0 结果当作"完整成交额"。
- 禁止用当日 `amount_coverage > 0` 代替分指标完整性判定。
- 禁止仅因文件已生成或子进程返回码为 0 而判定数据合格。
- 禁止在未获授权情况下修改生产采集流程或上线新门槛。

## 6. 隔离实现与验证

- `a1_data_integrity/a1_quality_contract.py`：`classify_cells()`、`evaluate_contract()`、`legacy_need_days()`（仅对比用）。
- `A1_test_report.json`：14/14 故障注入通过，覆盖 T01/T02/T03/T04/T05/T06/T12/T14 等契约场景。
