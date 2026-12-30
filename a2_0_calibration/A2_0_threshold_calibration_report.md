# A2.0 历史数据回放与阈值标定报告

- 阶段：A2.0（只读回放与阈值标定，**未批准生产接入**）
- 日期：2026-12-30
- 输入：生产 `arr.npy` / `ext.npy` / `raw_close.npy` / `meta.json`（`mmap_mode='r'`）+ v95.3 三日验收 `day_1..3_data_quality.json`
- 边界：**不修改生产采集、不回写生产数据、不改发布链路、不触碰 v95.3 验收基线、不启动 PIT / 不重做 RRG / 不接入妙法行业数据**
- 自检：`A2_0_test_report.json` — **10 PASS / 0 FAIL**，其中 T02 校验 v95.3 第 3 日冻结的 12 个生产输入 SHA 全部未变

---

## 1. 结论先行

1. **A1 契约 v0.1 若原样接入生产，387/387 个交易日恒为 `INCOMPLETE`，发布链路将永远阻断。** 根因是 D1：`ext[:,:,3] prec` 全轴 0 个有效值，却被 `limit_and_raw_price` 与 `portfolio_simulation` 列为必需字段；这与契约文档中「prec 可选降级」的口径直接冲突。
2. **修正 D1 后，当前缓存 387 天回放为 334 `COMPLETE` / 53 `PARTIAL` / 0 `INCOMPLETE` / 0 `UNKNOWN`。** 53 天 `PARTIAL` 集中在 2025-06 ~ 2025-09 的 `raw_close` 覆盖率 97.49%~98.0% 区间，全部被旧 `need_days()` 的 50% 阈值漏判（旧规则应抓天数 = 0）。
3. **99% 不能直接搬来当生产硬门槛。** 以 99.0%/95.0%/0.90 回放，`amount_breadth` 仅 182/387 天 `COMPLETE`（47.0%）、`limit_and_raw_price` 177/387（45.7%），会把近一半正常交易日判为需要标注的 `PARTIAL`；而它对 73%~76% 缺失的拦截能力与 98% 相同。**保留 98.0% / 95.0% / 0.90 作为分指标初值（待 A2.1 隔离验证），并坚持按指标分化，不用总覆盖率掩盖单项失真。**
4. **当前缓存回放不能重建历史当日质量。** 12/28、12/29 验证日证据显示 `INCOMPLETE`，但当前缓存已被次日 12 根 K 线窗口回填为 `COMPLETE`（D4）。历史当日真实等级必须依赖每日冻结快照才能审计，这是 A2.1 的前置条件。
5. **契约仍有 4 项必须先修的缺陷**（D1~D4，见第 5 节），因此 A2.0 结论支持「接受 A1 作为根因审查与隔离设计」，但**不支持批准 A2 直接接入生产**。

---

## 2. 回放口径与输入指纹

| 项 | 值 |
|---|---|
| 交易日数 | 387（2025-06-03 ~ 2026-12-30） |
| 股票池 | 5220 |
| `arr.npy` SHA256 | `122b99d304540eb77b9644bf39ad5b6cc3dae7cb38a982c98fd74fc61fe45c35` |
| `ext.npy` / `raw_close.npy` / `meta.json` SHA256 | `b96f9c1c…` / `895ffe04…` / `244a82bf…`（完整值见 `a2_0_replay_results.json:input_sha256`） |
| 逐日评估 | `QC.evaluate_contract(arr, ext, raw, day_index=j)`，逐股 9 类缺失分类，不插值、不补数 |
| 双口径 | `as_is_v01`（A1 契约原样）与 `patched_d1_removed`（仅移除 prec 必需约束的对照假设） |

逐字段覆盖率历史分布（%）：

| 字段 | min | p05 | median | max |
|---|---|---|---|---|
| `close` / `amount` / `volume` / `turn` | 97.529 | 97.854 | 98.946 | 99.847 |
| `raw_close` | 97.490 | 97.816 | 98.889 | 99.828 |
| `prec` | 0.0 | 0.0 | 0.0 | 0.0 |

---

## 3. 历史等级分布与阈值敏感性

### 3.1 双口径整体等级

| 口径 | COMPLETE | PARTIAL | INCOMPLETE | UNKNOWN |
|---|---|---|---|---|
| `as_is_v01` | 0 | 0 | **387** | 0 |
| `patched_d1_removed` | **334** | **53** | 0 | 0 |

`patched_d1` 分指标等级（初值 98.0/95.0/0.90；`long_window_250d` 为 95.0/90.0/0.85）：

| 指标族 | COMPLETE | PARTIAL | INCOMPLETE |
|---|---|---|---|
| `price_ma_breadth` | 345 | 42 | 0 |
| `amount_breadth` | 345 | 42 | 0 |
| `volume_turn` | 345 | 42 | 0 |
| `limit_and_raw_price`（仅 raw_close） | 334 | 53 | 0 |
| `long_window_250d`（仅当日 close，见 D3） | 387 | 0 | 0 |
| `portfolio_simulation`（amount + raw_close） | 334 | 53 | 0 |

### 3.2 阈值扫描（COMPLETE 阈值变化，`partial=95.0 / sample=0.90`）

| COMPLETE 下限 | `amount_breadth` COMPLETE/PARTIAL | `limit_and_raw_price` COMPLETE/PARTIAL | 解读 |
|---|---|---|---|
| 99.0% | 182 / 205 | 177 / 210 | 过严，近半正常交易日被标 PARTIAL |
| **98.0%** | **345 / 42** | **334 / 53** | 与历史分布吻合，保留为初值 |
| 97.0% | 387 / 0 | 387 / 0 | 掩盖 2025-06~09 真实缺失，过松 |
| 95.0% / 90.0% | 387 / 0 | 387 / 0 | 过松，仅作 PARTIAL 下限候选 |

有效样本比例下限 0.90（≈4698 股）在当前历史区间未独立触发（最低实际有效样本 97.49%×5220≈5089），但在 73%~76% 缺失量级会与覆盖率门槛共同构成 fail-closed 防线，应独立保留。单调性校验（T06）通过。

### 3.3 指标失真敏感性（非补数，仅代理）

定义 `aggregate_underestimate_proxy_pct = missing_count / valid_count × 100`（假设缺失与有效同分布，仅示意 `np.nansum` 把 NaN 当 0 的总额低估幅度，**禁止用于回填**）：

- 当前缓存 387 天：中位数 1.065%、p95 2.193%、最大 2.534%。
- 验证日量级：12/28 缺 1233/5220（低估代理≈30.95%）、12/29 缺 1381/5220（≈35.97%）。这与 A1「成交额结构对 amount 缺失最高敏感」一致，说明 20%~30% 缺失绝不可接受。

---

## 4. 验证日对照、旧闸门漏判与合成压力回放

### 4.1 验证日证据 vs 当前缓存

| 日期 | 验证日 `close`/`raw_close`/`amount` 有效 | 部分证据等级（保守下界） | 当前缓存 `patched_d1` 等级 |
|---|---|---|---|
| 2026-12-28 | 5202 / 4080 / 3987（76.379%） | **INCOMPLETE** | COMPLETE（已回填 +1197 只） |
| 2026-12-29 | 5203 / 3930 / 3839（73.544%） | **INCOMPLETE** | COMPLETE（已回填 +1344 只） |
| 2026-12-30 | 5204 / 5204 / 5154（98.736%） | COMPLETE | COMPLETE |

验证日 JSON 仅有汇总计数，无逐股数组快照，故缺失分类保持 `UNKNOWN`，不伪造完整契约评级。**v95.3 三日 PASS 仍只作为工程稳定性证据，不解释为三日数据质量合格。**

### 4.2 旧 `need_days()` 漏判

`amount_nan_fraction > 0.5` 在当前缓存应抓天数 = 0，却漏判 53 个 `PARTIAL` 交易日；这解释了 A1 根因「20%~30% 缺失漏判」在历史轴上的普遍性。

### 4.3 合成压力回放（固定种子，非历史证据）

按 12/28、12/29 验证日真实缺失数量在内存副本注入 NaN（不写文件）：

| 日期 | 注入 amount / raw_close / close NaN | `patched_d1` 等级 | 分指标结果 |
|---|---|---|---|
| 12/28 | 1233 / 1140 / 18 | **INCOMPLETE** | `amount_breadth` 75.881%、`volume_turn` 75.881%、`limit_and_raw_price` 与 `portfolio_simulation` 均 INCOMPLETE；`price_ma_breadth` 99.31% COMPLETE |
| 12/29 | 1381 / 1290 / 17 | **INCOMPLETE** | `amount_breadth` 73.046%、`volume_turn` 73.046%，同样四项 INCOMPLETE；`price_ma_breadth` 99.349% COMPLETE |

这印证了**同一天不同指标可信度可以不同**：价格广度仍可用，但成交额与模拟交易不可信。因此不能用一个总覆盖率掩盖单项失真。

---

## 5. 契约缺陷登记（A2.1 必须修复）

| ID | 级别 | 事实 | 建议 |
|---|---|---|---|
| D1 | P0 | `prec` 全轴 0 有效，却在必需字段中，导致 387/387 INCOMPLETE | 移出必需字段，作为独立可选降级指标；`prec` 恢复采集另案排查，不混入 A1 主线 |
| D2 | P0 | 无外部停牌/源不提供标记时，契约仅写 notes，未输出显式 `attribution_status`，未归因缺失可与 `COMPLETE` 并存 | 新增 `attribution_status=UNKNOWN`（无证据时），未归因缺失不得自动升级为 `COMPLETE` 发布；不臆断为停牌 |
| D3 | P1 | `long_window_250d` 声明 250 日窗口，实现仅检查当日 close | 实现真实 250 日窗口有效样本率，或改名并注明仅报告预热样本，重做该项标定 |
| D4 | P0 | 生产缓存次日静默回填，历史当日质量不可复现 | A2.1 新增每日只读质量快照冻结（逐指标覆盖率+缺失分类+输入 SHA） |

---

## 6. 标定结论与边界

- **阈值建议（待 A2.1 隔离验证，不作为生产硬门槛）**：高敏指标族维持 `COMPLETE 98.0% / PARTIAL 95.0% / 有效样本比例 0.90`；`long_window_250d` 维持 `95.0 / 90.0 / 0.85` 但须先修 D3；拒绝直接采用 99%。
- **发布策略**：按指标独立评级与发布控制，`INCOMPLETE` / `UNKNOWN` 阻断对应指标，禁止把 NaN 当 0；`PARTIAL` 必须显式标注覆盖率并留审计记录。
- **可见性**：页面质量状态展示属于 A2.2 后的独立改进，不在 A2.0 / A2.1 提前部署。
- **与 v95.3 基线关系**：27 份证据副本、三日 combined SHA `sha256:12010ebf0a8f4cdc49236b0e77bf11bc2d3bbdd7eed9910baee3bfaa983a545d` 与基线清单 SHA `28fdeee1…` 保持不变；A2.0 为独立版本与验收记录。
- **三条独立线（本轮均未启动）**：① 妙法 1332 条疑似 TQ 前值填充交叉验证与 RRG/行业广度日期对齐（第一优先，只读、不改妙法生产）；② Radar 只读适配 `tdxhy.cfg`/`tdxzs.cfg` 当期静态映射（第二优先，不复制 RRG、不 import 妙法模块）；③ 权威历史 PIT 行业分类（后续阶段，本轮不启动）。

*证据索引：`a2_0_replay_results.json`、`A2_0_test_report.json`、`replay_history.py`、`verify_a2_0.py`、`A2_0_task_spec.md`。*
