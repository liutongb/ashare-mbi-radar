# A2.0 / A2.1 开发Agent任务书（可直接派发）

- 版本：`A2.0-task-spec/1.0`（2026-12-30）
- 授权状态：**A2.0 已执行完成（只读回放与阈值标定，10 PASS/0 FAIL）；A2.1 隔离接入尚未授权，待 A2.0 评审通过后单独派发；A2.2 生产接入评审未启动**
- 项目：`ashare-mbi-radar`（生产目录 `C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar`）
- 隔离工作区：`C:/Users/Jerry/WorkBuddy/2026-12-24-19-15-46/a2_0_calibration/`

---

## 1. 目标与验收条件

### A2.0（本轮已完成）

用已有历史样本（387 交易日 × 5220 股）只读回放 A1 数据质量契约，确认逐日四级评级、分析分指标阈值敏感性、识别契约缺陷，形成可审计的阈值标定结论。

### A2.1（待授权，隔离环境接入）

将标定后的质量契约接入**隔离版**采集与发布链路，验证：
1. 数据完整性与工程运行状态分别报告，禁止用 `data_ready` 代替 `data_complete`；
2. 每个指标有独立有效样本数、覆盖率、评级和缺失原因；
3. 关键指标不合格时阻断相关指标发布，禁止把 NaN 当 0；
4. 历史补抓保留前后 SHA 与逐股逐字段变更记录，不覆盖已有有效值；
5. `UNKNOWN` 不得自动升级为 `COMPLETE`；
6. 旧版 v95.3 验收基线保持不变，新契约产生独立版本与验收记录。

---

## 2. 文件范围

### 允许只读

| 路径 | 用途 |
|---|---|
| `C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar/{arr,ext,raw_close}.npy`、`meta.json` | 历史回放输入（`mmap_mode='r'`） |
| `C:/Users/Jerry/WorkBuddy/2026-12-24-19-15-46/artifacts/production_validation/v95.3/day_1..3_data_quality.json`、`acceptance_baseline/` | 验证日证据与基线核对 |
| `C:/Users/Jerry/WorkBuddy/2026-12-24-19-15-46/a1_data_integrity/a1_quality_contract.py`、`a1_backfill.py` | 隔离契约与补抓设计 |
| 生产源码（仅静态审查） | 厘清字段语义与闸门位置，不修改 |

### 允许写入（仅隔离工作区）

- `a2_0_calibration/replay_history.py`、`verify_a2_0.py`
- `a2_0_calibration/a2_0_replay_results.json`、`A2_0_test_report.json`
- `a2_0_calibration/A2_0_threshold_calibration_report.md`、`A2_0_task_spec.md`
- A2.1 授权后：隔离目录内新增 `a2_1/` 子目录，存放契约 v0.2、隔离采集副本、快照冻结、审计日志与测试报告

### 禁止触碰的生产边界（硬性）

- 生产缓存：`arr.npy`、`ext.npy`、`raw_close.npy`、`meta.json`、`names.json`、`summary.json`、`radar_data.js`、`radar_data.new.js`
- 生产代码：`radar_update.py`、`radar_update_v2.py`、`radar_ind_v2.py`、`radar_v90_stats.py`、`radar_v95_exec.py`、`push_radar.py`、`v95_3_verify/*`
- 生产自动化：16:00 收盘更新、v95.3 16:17 主触发 / 17:23 补偿触发（当前均为 PAUSED，保持不动）
- 验收证据：`artifacts/production_validation/v95.3/acceptance_baseline/` 及 `day_1..3_*`、`three_day_*`、`runtime_manifest.json`、`state.json`、`events.jsonl`
- 线上页面与 GitHub 生产发布

---

## 3. 可复现命令

```bash
PY="C:/Users/Jerry/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
BASE="C:/Users/Jerry/WorkBuddy/2026-12-24-19-15-46/a2_0_calibration"
"$PY" "$BASE/replay_history.py"   # 只读回放，写 a2_0_replay_results.json
"$PY" "$BASE/verify_a2_0.py"      # 只读自检，写 A2_0_test_report.json
```

---

## 4. 测试矩阵

### A2.0 已执行（10 PASS / 0 FAIL）

| ID | 场景 | 断言 |
|---|---|---|
| T01 | 输入指纹 | 回放输入 4 个文件 SHA 与生产一致 |
| T02 | 只读性 | v95.3 第 3 日冻结的 12 个生产输入 SHA 全部未变 |
| T03 | D1 检出 | 契约 v0.1 原样 387/387 `INCOMPLETE` |
| T04 | 修正对照 | 移除 prec 必需约束后 334 `COMPLETE` / 53 `PARTIAL` |
| T05 | 旧闸门漏判 | `need_days()` 应抓 0 天、漏判 53 天 `PARTIAL` |
| T06 | 阈值单调性 | COMPLETE 阈值升高时 COMPLETE 天数单调不增 |
| T07 | 拒绝 99% | 99.0% 下 `amount_breadth` 仅 182/387 COMPLETE |
| T08 | 合成压力 | 12/28、12/29 验证日量级注入后判 `INCOMPLETE`，四项高敏指标同步 INCOMPLETE |
| T09 | 证据分层 | 验证日部分证据 `INCOMPLETE` vs 当前缓存回填后 `COMPLETE` |
| T10 | 缺陷登记 | D1/D2/D3/D4 齐全且附修复建议 |

### A2.1 待执行（隔离环境）

| ID | 场景 | 断言 |
|---|---|---|
| T11 | D1 修复 | `prec` 独立观测，不阻塞整体评级；全 NaN 时明确标注降级 |
| T12 | D2 归因 | 无外部停牌/源不提供标记时 `attribution_status=UNKNOWN`，不得升为 COMPLETE |
| T13 | D3 窗口 | 250 日窗口真实有效样本率或改名重标，文档实现一致 |
| T14 | D4 快照 | 每日质量快照冻结，输入 SHA + 逐指标覆盖率 + 缺失分类可复现 |
| T15 | 发布阻断 | `INCOMPLETE`/`UNKNOWN` 阻断对应指标发布，无 NaN→0 暗转换 |
| T16 | PARTIAL 标注 | `PARTIAL` 输出逐指标覆盖率与审计记录 |
| T17 | 补抓幂等 | 重复执行、部分失败、进程中断后目标数/变更数/SHA 一致且无覆盖有效值 |
| T18 | 补抓审计 | 前后 SHA、逐股逐字段变更、历史影响标记齐全 |
| T19 | 基线独立 | v95.3 验收基线 SHA 不变，新契约独立版本与验收记录 |
| T20 | 页面可见性 | **不在 A2.1 部署**，留待 A2.2 后独立改进 |

---

## 5. 交付物清单

**A2.0（已完成）**
1. `A2_0_threshold_calibration_report.md` — 回放与阈值标定报告
2. `a2_0_replay_results.json` — 387 日逐日评级、分布、阈值扫描、失真代理、缺陷、压力回放
3. `A2_0_test_report.json` — 10 PASS/0 FAIL 只读自检
4. `replay_history.py` / `verify_a2_0.py` — 可复现隔离脚本
5. `A2_0_task_spec.md` — 本任务书

**A2.1（待授权）**：契约 v0.2 源码与单测、隔离采集副本、每日质量快照样例、发布阻断与补抓幂等性测试报告、隔离验收清单。

---

## 6. 独立工作线交接（本轮均未启动）

1. **第一优先：妙法自身数据质量核查（只读、不改妙法生产）**
   - 交叉验证 4301 只中排除的 1332 条疑似 TQ 前值填充行（322 只），核实 TQ 行情是否真正更新，`audit_status=suspected_only_not_cross_validated` 不得直接认定错误或删除。
   - 对齐 RRG 方案 A / 行业领导力（2026-12-29）与 RRG 方案 B / 行业广度（2026-12-25）的交易日期，区分调度新鲜度问题与模型计算问题。
2. **第二优先：Radar 当期静态行业映射只读适配**
   - 仅读 `tdxhy.cfg` / `tdxzs.cfg`，6 位代码归一化 + 最长前缀匹配，输出行业代码/名称、未映射清单（8 只）、映射 SHA 与版本；不复制妙法 RRG、不 import 妙法内部模块。
3. **后续阶段：历史 PIT 行业分类**
   - 暂不启动；须先确认权威来源与生效日/公告日/可得日三日期，历史覆盖不足明确降级，不制造历史数据。

*项目方向：妙法继续作为行业与市场结构分析平台，Radar 继续作为独立择时与交易研究平台，两者仅通过稳定、可审计的数据接口共享映射与必要结果，计算、缓存、运行环境与生产发布保持独立。*
