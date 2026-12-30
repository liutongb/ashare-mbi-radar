# A1 历史日期定向补抓设计（隔离实现 v0.1，待独立审查）

## 1. 设计目标

替代 `radar_update_v2.py:126-133` 的 `need_days()`「缺失率 >50% 才抓」与 `n=12` 顺带回填，建立**可追溯、只补缺失、不覆盖有效值、不插值、有审计**的定向补抓机制。

## 2. 触发条件

- 仅当 `data_complete` 评估为 `PARTIAL` 或 `INCOMPLETE`，且缺失分类属于可补抓类别（`RAW_BAR_MISSING` / `PRICE_MISSING_ONLY` / `RAW_CLOSE_MISSING` / `AMOUNT_FIELDS_MISSING` / `FIELD_PARTIAL_MISSING`）时触发。
- 补抓范围 = `data_complete` 判定的具体交易日 + 具体股票 + 具体字段，而不是"最近 12 根 K 线全量覆盖"。
- `TRUE_ZERO_VOLUME` / `SUSPENDED` / `SOURCE_NOT_PROVIDED` 不进入补抓计划。

## 3. 计划与执行流程

```text
1. plan_backfill(ext, raw_close, axis, target_day, codes, fields, suspension_flags)
   → 逐 (交易日, 股票, 字段) 列出缺失单元格
   → 记录 pre_ext_sha256 / pre_raw_close_sha256 / target_cell_count / is_history

2. 数据源只拉取 plan 中涉及的股票与目标日字段
   → fetched = {code: {field: value|None}}
   → 未返回/None/非法值（负、Inf、NaN、raw_close<=0）一律保持 NaN

3. apply_backfill(ext, raw_close, plan, fetched)  # 在副本上执行，不原地改生产数组
   → 已有有效值：绝不覆盖；若 fetched 返回不同值，记 prevented_overwrites
   → 缺失且 fetched 有效：写入，记 before/after 单元格变化
   → 缺失且 fetched 无效/缺失：保持 NaN，记 still_missing
   → 计算 post_ext_sha256 / post_raw_close_sha256，输出 backfill_audit.jsonl
```

## 4. 关键不变量

| 不变量 | 实现保障 | 对应测试 |
|---|---|---|
| 只补缺失、不覆盖已有有效值 | `apply_backfill` 写入前二次检查 `_cells_valid`，即使计划生成后单元格被其他流程补齐也拒绝覆盖 | T10 |
| 不使用插值/虚构成交额 | 只接受 `fetched` 提供的真实值；拒绝 None/非数值/负/Inf | T07、T11、T13 |
| 可追溯到具体日期/股票/字段 | `plan.targets` 与 `audit.changes` 逐单元格记录 | T07、T08 |
| 补抓前后 SHA 与字段变化记录 | `pre/post_ext_sha256`、`pre/post_raw_close_sha256`、`changes` | T08 |
| 补抓失败保留缺失状态 | `fetched={}` 时 `changed=0`、SHA 不变、NaN 保留 | T11 |
| 重复补抓幂等 | 第二次 `plan` 目标数为 0，`apply` 变更 0、SHA 不变 | T09 |
| 历史变化必须审计 | `is_history=True` 且 SHA 变化时 `history_change_affects_published=True`，并记录 `published_snapshot_sha256` | T08 |

## 5. 历史回填与已发布结果的隔离

发现的历史缺失补抓（`is_history=True`）**不得静默修改已发布页面**：
1. 审计记录必须写明目标交易日、变更单元格、变更前后 SHA、当时线上发布快照 SHA。
2. 与已通过验收基线（如 `acceptance_baseline/`）交叉核对；若变更日期落在已验收区间内，生成 `history_change_audit` 并请求人工确认是否重算/重发，禁止自动覆盖历史审计证据。
3. 已发布 `radar_data.js` 的重新生成需要独立授权；本阶段不触发任何发布。

## 6. 与生产采集流程的衔接建议（需另行授权）

- 用 `data_complete` 接在 `radar_update_v2.py` 之后、`radar_ind_v2.py` 之前；`INCOMPLETE` → 定向补抓 → 重评 → 仍不达标则阻断 `radar_ind_v2.py` / `radar_v90_stats.py` / `push_radar.py`。
- `ext_fetch_log.txt` 改为 append-only 或按日归档，记录逐日缺失名单与补抓前后 SHA。
- 接入外部停牌日历与数据源字段声明，使 `SUSPENDED` / `SOURCE_NOT_PROVIDED` 从"未提供"升级为"可判定"。
- 上述均为下一阶段提案，**本阶段未修改生产代码**。

## 7. 隔离实现与验证

- `a1_data_integrity/a1_backfill.py`：`plan_backfill()`、`apply_backfill()`、`sha256_array()`。
- `a1_data_integrity/a1_backfill_audit.jsonl`：T07/T08 演示审计记录（仅隔离测试数据）。
- `A1_test_report.json`：14/14 故障注入通过，覆盖全部 10 类必测场景与 4 类扩展场景。
