# M1 / M2 只读核查交付汇总（2026-12-30）

- 自检：`M1_M2_readonly_test_report.json` **8 PASS / 0 FAIL**（含妙法生产文件 SHA 未变校验）
- 边界：只读源码与原始数据；未改妙法生产代码/数据/缓存、未调用 TQ 会话、未重启 8899、未部署页面、未启动 PIT / RRG 重写 / Radar 行业映射 / A2.1 / A2 生产接入；v95.3 验收基线与 A2.0 归档证据不变。

## 交付映射

| 要求 | M1 | M2 |
|---|---|---|
| 源码与原始数据证据 | `m1_cross_validation.json`（输入 SHA、逐类证据样本、12/29 面板 vs `.day` 对照） | `m2_date_alignment.json`（9 份缓存日期/SHA/mtime、基准 `.day`、源码入口清单） |
| 根因报告 | `M1_root_cause_report.md` | `M2_root_cause_report.md` |
| 统计结果与可复现脚本 | `m1_cross_validate.py` + `m1_cross_validation.json` | `m2_date_alignment.py` + `m2_date_alignment.json` |
| 隔离测试报告 | `M1_M2_readonly_test_report.json` | 同左 |
| 最小修复建议 | `M1_root_cause_report.md` 第 4 节 | `M2_root_cause_report.md` 第 5 节 |
| 自检脚本 | `verify_m1_m2.py` | 同左 |

## 三分法

**已证实**
- M1：1332 条为 260 日窗口累计疑似行（322 只），非 12/29 当日；当日停牌排除 5 只。全市场同判据 1836 条逐条对照通达信 `.day`，100% 为停牌无 bar、0 条与真实成交矛盾、0 UNKNOWN；12/29 面板与 `.day` 零分歧。
- M2：日期不一致（A/leadership 12/29 vs B/breadth 12/25）根因是收盘闭环未覆盖四模块 + 按需懒加载；缓存键与 RRG 模型本身有效；C3 结论层有日期硬闸门，展示层二级页可混看不同日期。

**尚未证实**
- M1：1332 条原始 `fill_audit` 明细未落盘，无法逐条 ID 精确对齐；生产 `confirmed_count=0`、`audit_status=suspected_only_not_cross_validated` 未改；未做同批 TQ `fill_data=True/False` 直接对照（只读边界）。
- M2：12/29 22:06 触发 A 与 leadership 的具体调用者（外部/手动脚本）未从日志中定位；不影响「调度缺口」根因判定。

**建议修复项（待授权，本轮未实施）**
- M1：落盘 `fill_audit` 明细 + 独立源批量确认后调用 `_confirm_fill_rows()` + 统一口径表述；保留 `flat_traded` 与 `stale` 红线。
- M2：`close_pipeline.py` 末尾补齐 rrg A/B、sector_breadth、industry_leadership 重建阶段（失败仅告警）+ 统一四模块 asof 与前端跨方案日期提示 + 快照冻结前日期校验；不改 `_cache_valid` 与 RRG 模型。
