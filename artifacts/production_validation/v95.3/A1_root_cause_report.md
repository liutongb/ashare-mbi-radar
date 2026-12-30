# A1 行情采集完整性与历史缺失回填 —— 只读根因审查报告

- 阶段：A1 第一阶段（只读审查）
- 范围：`radar_update.py`、`radar_update_v2.py`、`radar_ind_v2.py`、`radar_v90_stats.py`、`push_radar.py`、16:00 生产自动化、`ext_fetch_log.txt`、v95.3 三日验证落盘证据
- 边界：**只读审查，未修改任何生产代码、生产缓存或线上页面**
- 结论先行：12/28、12/29 的低覆盖率不是 v95.3 读取竞态数据，而是 **`need_days()` 50% 阈值漏判 + 上游源当日部分返回 + 全链路无逐日完整性闸门 + 次日 12 根 K 线窗口无意回填** 的组合结果。`data_ready` 通过不等于 `data_complete`。

---

## 1. `need_days()` 的实际判断与 20%~30% 缺失漏判

`radar_update_v2.py:126-133`：

```python
def need_days():
    if a.backfill:
        return [i for i in range(T)]
    miss = []
    for j in range(T):
        if np.isnan(ext[:, j, A]).mean() > 0.5:  # 当日多数没额 -> 需抓
            miss.append(j)
    return miss
```

- 判断对象是**全历史轴每一日**的 `amount` 缺失率，唯一门槛是 `> 0.5`（50%）；不区分当日与历史日，不区分核心指标字段（amount / volume / turn / raw_close / close）。
- 12/28 验证日 `amt_nan=1233/5220 = 23.62%`，12/29 `amt_nan=1381/5220 = 26.46%`，均远低于 50% → 在次日执行时**不会被 `need_days()` 选为需要补抓的日期**，只返回最新一日。
- `radar_update_v2.py:142` 据此决定拉取窗口：`n = max(12, len(days)+5)`（当 `days` 为空时 `n=12`）。即每次常规更新只对每只股票拉最近 12 根 K 线，**不存在针对 12/28、12/29 的定向补抓**。
- 12/28、12/29 覆盖率之所以在次日升至 ~99.3%，不是 50% 阈值发挥作用，而是「拉最近 12 根 K 线」窗口恰好覆盖前两日，把上游源次日补全的 bar 顺带写回 `ext.npy` / `raw_close.npy`（无意回填）。

## 2. `ext_fetch_log.txt` 中的历史回填行为

当前日志（16:09:39 落盘，覆盖写模式，见 `radar_update_v2.py:217` 的 `"w"`）：

```text
padded ext.npy -> (5220, 387, 6)
fetch days 1 (2026-12-30..2026-12-30)
...
amount coverage: min=5091 max=5212 last=5154
  2026-12-24 cov=5201/5220 sumAmt=1.2万亿
  2026-12-25 cov=5204/5220 sumAmt=1.2万亿
  2026-12-28 cov=5184/5220 sumAmt=1.1万亿
  2026-12-29 cov=5183/5220 sumAmt=1.2万亿
  2026-12-30 cov=5154/5220 sumAmt=1.2万亿
```

关键事实：
1. `fetch days 1 (2026-12-30..2026-12-30)` 说明旧闸门只识别出**1 个**需抓日期，与前一日 23%~26% 缺失被漏判一致。
2. 但 12/28 已由验证日 `3987` 回填至 `5184`（+1197 只，+22.931pp），12/29 由 `3839` 回填至 `5183`（+1344 只，+25.747pp）；12/30 当日仍 `5154`（66 只缺）。
3. 日志仅在末尾打印**聚合覆盖率**，无逐日逐股缺失名单、无补抓前后 SHA、无字段变化审计；且每次运行都会以 `"w"` 覆盖旧日志，**历史运行轨迹不可回溯**。
4. 写入是**无条件全量覆盖式赋值**：`ext[i, j, A] = v[6] * 10000.0`、`ext[i, j, V] = v[4]`、`raw[i, j] = v[3]`（`radar_update_v2.py:164-167, 200`）。对返回了 bar 的股票会把新值覆盖到已有有效单元格；对未返回 bar 的股票保持 NaN。因此**历史回填会改变已发布结果所对应的底层数据，但没有任何记录证明它是否改变了当时已发布的 `radar_data.js`**。

## 3. `ext.npy` / `radar_data.js` 的生成、写入与发布顺序

16:00 生产自动化 `A股择时雷达·收盘更新与推送`（`99d84ce2-...`）顺序：

1. `radar_update.py` 拉取 `arr.npy` → 写 `radar_data.new.js` 与根目录 `radar_data.js`（P0/P1 扩展字段先补 `None` 占位）→ 写 `summary.json` → 写 `update_log.txt`；
2. 末尾 `subprocess.call` 串行调用 `radar_update_v2.py`（写 `ext.npy`、`raw_close.npy`、`ext_fetch_log.txt`）→ `radar_ind_v2.py`（重算 P0/P1 并覆盖 `radar_data.new.js` 与 `radar_data.js`）→ `radar_v90_stats.py`（追加 `v90` 块并再次覆盖两个 js）；
3. 自动化第 3 步调用 `push_radar.py --file radar_data.new.js` 发布到线上页面。

三日 `day_N_manifest.json` 的真实 mtime 链条（证明**不存在读取半写入文件的竞态**）：

| 日期 | arr.npy | ext.npy | raw_close.npy | summary.json | radar_data.js | v95.3 验证时间 |
|---|---|---|---|---|---|---|
| 12/28 | 16:01:27 | 16:05:06 | 16:06:48 | 16:07:26 | 16:07:34 | 16:20:11 |
| 12/29 | 16:01:41 | 16:05:10 | 16:06:55 | 16:07:29 | 16:07:37 | 16:18:27 |
| 12/30 | 16:02:31 | 16:07:11 | 16:09:39 | 16:10:25 | 16:10:33 | 16:19:17 |

结论：**文件写入顺序正确，v95.3 读到的都是完整落盘的数据；问题在于这份"完整落盘"的数据本身不完整。**

## 4. 当前存在"生成成功但完整性不合格仍发布"的路径

共 4 处无完整性闸门：
- `radar_update_v2.py:206-210` 仅打印覆盖率，不判定、不报错、不触发定向补抓；`finally` 覆写日志。
- `radar_update.py:271-276` 只检查子进程返回码 `rc1/rc2/rc3 == 0`，不看覆盖率与字段缺失；`except` 只捕获异常。
- `push_radar.py:77-102` 直接把传入文件上传并发布，**完全没有数据质量校验**；16:00 自动化提示词也没有覆盖率门槛，只要求"无新交易日则不推送"。
- v95.3 `v95_3_checks.py` 的 `data_ready` 闸门中，`amount_coverage_positive = cov > 0`（第 487 行），`check_data_quality` 仅把「较前日覆盖率下降 >10pp」列为非阻断 P1（第 191-193 行）。因此 76.379%、73.544% 均判 PASS。

**`data_ready` 与 `data_complete` 的分离**：前者只证明"文件已生成、日期已到达、字段非空"，后者要求"按各指标敏感性达到可信覆盖率与有效样本数"。v95.3 通过的是前者。

## 5. 缺失结构（验证日 vs 当前缓存）与指标敏感性

| 日期 | 验证日 close 有效 | 验证日 raw_close 有效 | 验证日 amount 有效 | 当前缓存 amount 有效 | 滞后回填 |
|---|---|---|---|---|---|
| 12/28 | 5202 (99.655%) | 4080 (78.161%，缺 1140) | 3987 (76.379%，缺 1233) | 5184 (99.310%) | +1197 只 (+22.931pp) |
| 12/29 | 5203 (99.674%) | 3930 (75.287%，缺 1290) | 3839 (73.544%，缺 1381) | 5183 (99.291%) | +1344 只 (+25.747pp) |
| 12/30 | 5204 (99.693%) | 5204 (99.693%，缺 16) | 5154 (98.736%，缺 66) | 5154 (98.736%) | 0 |

字段共现结构（当前缓存，用于推断缺失类型，非逐股还原）：
- 12/30 剩余 66 只 `amount` NaN 中，16 只同时 `raw_close` NaN（整根 bar 缺），50 只 `raw_close` 有效但 `amount/volume/turn` 同步 NaN；连续集中在 `sh600160~sh600186` 区间（12 段），属源端批次缺返回，而非字段解析失败或真实零成交（`amt_zero=0`）。
- 12/28、12/29 `raw_close` 缺失（1140、1290）远大于 `qfq close` 缺失（18、17），说明主要是**未复权 `day` 接口缺行**，而 `qfqday` 接口仍有价格。

分指标敏感性：
| 指标族 | 依赖字段 | 缺失影响机制 | 敏感度 |
|---|---|---|---|
| MA5/20/50/120/250 广度 | `arr` qfq close | 分母=当日价格有效股数（`radar_update.py:106-118`）；整根价格缺失直接改变分子分母 | 对价格整根缺失高敏感；对 amount 缺失不直接敏感 |
| 成交额结构（upAmt/dnAmt/totAmt/UDVR/upShare） | `ext[:,:,0]` amount | `radar_ind_v2.py:126-139` 用 `np.nansum`，**NaN 当 0 处理**，总成交额与涨跌额被系统性低估，比例被扭曲 | **最高敏感；20%~30% 缺失不可接受** |
| 涨跌停 / 炸板 / 连板、参考价 | `raw_close`、`prec` | `radar_v90_stats.py:1255-1259` 用 `prec` 算涨跌停价、用 `raw_close / qfq close` 还原 `open_raw`；raw_close NaN → fac/open_raw NaN | 高敏感；12/28、12/29 分别影响 1140、1290 只 |
| 250日新高新低 / 强势股 / Stage2 | 250 日 close 窗口 | 已有 `cnt>=250` 预热过滤；验证日 ma250 universe_eff≈4717/5220 (90.36%) | 中等敏感；需报告有效样本数 |
| 组合模拟 `simulate_orders` | amount、raw_close/open_raw、lim | 1% 成交额参与约束、参考价、冲击成本依赖上述字段；缺失触发 `LIMIT_REFERENCE_UNAVAILABLE` | 高敏感 |

## 6. 若按 A1 建议契约回看三日验证日（只读估算）

| 日期 | 成交额覆盖率 | raw_close 覆盖率 | 拟定契约下等级 | v95.3 实际结论 |
|---|---|---|---|---|
| 12/28 | 76.379% | 78.161% | **INCOMPLETE**（amount_breadth / limit_and_raw_price / portfolio_simulation 均不达标） | PASS |
| 12/29 | 73.544% | 75.287% | **INCOMPLETE** | PASS |
| 12/30 | 98.736% | 99.693% | COMPLETE（按建议初值 98% 门槛） | PASS |

这说明 v95.3 三日 PASS 的结论是**工程链路验收通过**，而不是数据完整性验收通过；A1 正是补齐 `data_complete` 这一层。

## 7. 根因归纳（按因果链）

1. **上游源**：腾讯 `newfqkline/get` 的 `day`（未复权）与 `qfqday` 在当日仅对部分股票返回 bar（12/28 约 1200~1400 只整行缺失；12/30 另有 50 只 amount/volume/turn 字段缺失）。
2. **采集策略**：`need_days()` 50% 阈值漏判 20%~30% 缺失；`n=12` 窗口只做常规增量，无定向补抓；`ext_fetch_log.txt` 覆盖写且仅记聚合值。
3. **计算链路**：`np.nansum` 把 NaN 当 0；`raw_close` 缺失导致参考价/未复权开盘价不可用；产生"看起来正常但分母与金额被扭曲"的指标。
4. **发布链路**：`radar_update.py` 只查返回码、`push_radar.py` 无质量闸门、16:00 自动化无覆盖率要求 → 不完整数据被正常发布。
5. **验收链路**：v95.3 `data_ready` 只要求 `cov > 0`，把 73%~76% 视为合格 → 三日 PASS 掩盖了数据完整性短板。
6. **次日无意回填**：12 根 K 线窗口把前两日补全，造成表观 +25.192pp 跳升，却没有任何历史变更审计。

---
*证据索引：`day_1..3_data_quality.json`、`day_1..3_manifest.json`、`day_1..3_validation.json`、`three_day_summary.json`、`radar/ext_fetch_log.txt`、`radar/radar_update.py`、`radar/radar_update_v2.py`、`radar/radar_ind_v2.py`、`radar/radar_v90_stats.py`、`radar/push_radar.py`、`amount_coverage_root_cause_report.md`。*
