# 妙法 MBI v95.3：三交易日自动化生产验证 · 第一阶段审查与实施计划

> 目标冻结版本：`v95.2.1`（GitHub main `a9961fa78c183afdfd3a8bfca9bf9b487a68772d`）
> 验证版本：`v95.3`（仅增加编排、监控、审计与报告，**不改交易策略核心**）
> 当前状态：**PRECHECK / STOP_AND_REPORT，未启用三日验证调度，未完成三个交易日验证**

## 1. 第一阶段环境审查结论（`preflight_report.json`）

| 审查项 | 实际结果 |
|---|---|
| 检查时间 / 时区 | 2026-12-27T23:48~23:52+08:00 / Asia/Shanghai |
| 冻结版本与 Git SHA | GitHub main = `a9961fa78c183afdfd3a8bfca9bf9b487a68772d`（v95.2.1 / v90(9) / v95.3 指标口径）；本地 9 个核心源码 blob SHA **全部匹配** |
| 本地仓库形态 | 生产目录不是 Git 仓库；版本一致性通过 GitHub blob SHA 逐文件比对保证 |
| 线上页面 | `https://workbuddy.link/p/vS5MfRso7c5HvIYSNBbfwx` HTTP 200；最后推送 2026-12-25 16:09（1829787 bytes，v95 基线），**未同步 v95.2.1，未绑定 Git SHA** |
| 生产采集任务 | WorkBuddy 自动化 `A股择时雷达·收盘更新与推送`（ACTIVE，周一至周五 16:00，运行 `radar_update.py` + `push_radar.py`） |
| 历史同类先例 | `MBI_PIT_3Day_Verify_Temp`（PAUSED，15:10，含持久化状态机 `pit_three_day_verify.py`），证明本环境具备持久化调度能力 |
| 服务/端口 | 无独立雷达 API/Dashboard 进程；线上为 WorkBuddy Library 静态数据页；8001/3782 为 DeepTutor、14571/17709 为通达信客户端 |
| 数据与缓存 | `arr.npy (5220,384,4)`、`ext.npy (5220,384,6)`、`raw_close.npy (5220,384)`、`meta.json` 更新于 2026-12-25 16:03~16:08；`data_as_of=2026-12-25`；有效样本 5204/5220；2026-12-25 成交额覆盖率 3888/5220（74.483%，与前四日 ~5201/5220 存在已知缺口） |
| 当前正式输出 | `summary.json` / `radar_data.js`（v95.2.1，Regime `Bear / Deterioration`，Swing `Oversold`）；只读冒烟检查 **0 个 P0**，1 个 P1（`INDUSTRY_MODULE_ABSENT`） |
| 交易日历 | 历史权威日历 `sh000300.day` 末日 `20261225`；按周末 + 沪深交易所 2027 公告（上证函〔2026〕4229号），未来三个实际交易日 = **2026-12-28、12-29、12-30** |

**阻断项（按任务书必须停止并报告，不得自行覆盖生产版本）：**
1. `BLOCKER-1`：线上页面仍为 v95 基线，与冻结版本 v95.2.1 不一致，且线上产物无 Git SHA 绑定。
2. `BLOCKER-2`：三日验证调度尚未获批启用（本轮只提交审查证据、状态机与测试结果）。

## 2. 自动化架构与调度方式

独立目录 `artifacts/production_validation/v95.3/`，源码位于 `source/v95_3_verify/`，与交易策略核心完全隔离。

```
WorkBuddy recurring automation（非整点 16:17 主触发 / 17:23 漏触发补偿）
        │  每次仅调用 v95_3_verify.py --run-once
        ▼
FileLock（OS 级互斥 + PID/心跳 + 过期归档恢复）
        ▼
StateStore（state.json 原子写 + events.jsonl append-only）
        ▼
v95_3_calendar（历史 sh000300.day 权威日历 + 2027 交易所公告节假日；覆盖不足 fail-closed）
        ▼
五步只读检查 check_data_quality / check_breadth / check_regime_swing / check_industry / check_output_service
        ▼
day_N_data_quality.json · day_N_validation.json · day_N_diff.json · day_N_manifest.json · day_N_runtime.log
        ▼
DAY_PASSED（不可覆盖）→ 3/3 且无 DAY_FAILED → COMPLETED → 四类最终报告
```

- **状态定义**：`PRECHECK / WAITING_FOR_TRADING_DAY / COLLECTING / COMPUTING / VALIDATING / DAY_PASSED / DAY_FAILED / PAUSED / COMPLETED`，状态迁移受显式白名单约束。
- **交易日历**：周末、法定节假日与临时休市不计入；收盘后闸门 16:17（非整点），数据源未就绪不得提前判通过；权威历史日历不可用或超出 2027 公告覆盖范围时 fail-closed。
- **持久化与恢复**：每次运行读 `state.json`，心跳更新；进程/Agent 重启后在途状态转 `PAUSED` 并保留证据，绝不重复计算；过期锁须心跳超时且 PID 不存在方可 `--recover` 归档恢复。
- **重试与停止**：数据源最多 3 次、计算最多 2 次；全部失败 → `DAY_FAILED + PAUSED`，需人工修复后重验受影响日，禁止跳过或强行标记成功。
- **权限边界**：自动执行只读检查、采集/计算编排、有限重试、审计留证；**禁止**改核心算法/阈值、删原始缓存、覆盖已通过日结果、切生产版本、推代码到生产；日志与报告统一脱敏（Token / API Key 不落盘）。
- **不依赖单一 GitHub Actions cron**：使用 WorkBuddy 持久化 recurring automation + 持久化状态机 + 17:23 补偿检查 + `--recover` 手动恢复入口。

## 3. 自动化测试证据

`test_v95_3_verify.py`：**31 PASS / 0 FAIL**（合成交易日历 + 故障注入，不触碰生产数据）

- A 日历 5 项：12/28~30 三日识别、周末/2027 元旦休市、16:17 闸门、超覆盖 fail-closed、历史日历缺失 fail-closed
- B 状态机 6 项：非法跃迁拒绝、DAY_PASSED 不可覆盖、未达三日不 COMPLETED、三日完成、事件流落盘、崩溃恢复保留已通过日
- C 执行锁与脱敏 5 项：并发互斥、新鲜锁不可恢复、释放后可重入、过期锁归档恢复、Token/API Key 脱敏
- D 全流程与故障注入 13 项：preflight 阻断、数据源未就绪 3 次重试恢复、五类证据文件、行业模块显式 `NA_DOCUMENTED`、manifest 可追溯、幂等重跑不覆盖、Inf 价格触发 DAY_FAILED+PAUSED、失败不计入通过、修复后重验、三日完成与最终报告、逐日 diff 与 11 章报告、COMPLETED 后幂等
- E 计数闸门 2 项：周末不计数、闸门未到不提前通过

既有核心回归：`test_v95_1_orders.py` 18 PASS / 0 FAIL；`test_v95_2_orders.py` 31 PASS / 0 FAIL；`test_v95.py` 57 PASS / 0 FAIL。

真实生产数据只读冒烟（`2026-12-25`）：`passed=True`，P0=0，P1=`INDUSTRY_MODULE_ABSENT`（覆盖范围限制）；Regime `Bear / Deterioration`、Swing `Oversold`、成交额覆盖率 74.483%、有效样本 5204/5220。

## 4. 启用前的批准事项（不自动执行）

1. 是否批准把线上页面数据同步到冻结版本 `v95.2.1`，并将线上产物与 Git SHA `a9961fa...` 绑定？（当前 `BLOCKER-1`）
2. 是否批准注册以下持久化自动化（非整点、带补偿检查）：
   - 主任务：`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=16;BYMINUTE=17`，`--run-once`
   - 补偿：`FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=17;BYMINUTE=23`，`--run-once`（仅补漏/核对，不覆盖已通过日）
3. 确认目标交易日 `20261228,20261229,20261230`（由 `--set-targets` 写入状态机）。

**只有上述批准后，Agent 才会从 2026-12-28 起自动完成三个实际交易日的验证，并输出 `three_day_summary.json`、`three_day_validation_report.md`、`three_day_anomalies.json`、`three_day_manifest.json`。**

## 5. 明确声明

本轮**未**运行三日真实验证，**未**启用生产调度，**未**修改生产核心代码，**未**重出 PDF，**未**推送线上页面。当前 `state.json` 状态为 `PRECHECK`、`passing_days=0`、`verification_completed=false`。任何“三交易日已通过”的结论只能在三天实际运行后由持久化状态机与最终报告给出。
