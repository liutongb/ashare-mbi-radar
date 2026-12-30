# A股量化择时雷达监控 · v90(9) / 程序 v95.2.1（DATA_END_OPEN 时间口径与分配完成率修复）

本目录用于外部审查（例如 GPT）。v95.2 修复订单状态机三个边界（资金受限信号、停牌/除权复牌参考价、DATA_END_OPEN 拆分）；
**v95.2.1 只修 DATA_END_OPEN 持仓天数口径（P0）并补金额加权分配完成率（P1）**，不重写订单模拟器，不改选股信号、
买卖规则、持有期、成交额参与率与冲击成本参数。**本轮不重出 PDF，不推送线上页面**，仓库内 PDF 保留为 v95 基线。

## 版本口径
- 程序版本：v95.2.1
- 报告版本：v90(9)
- 指标口径：v95.3
- 数据截至（data_as_of）：2026-12-25
- 报告生成（report_generated_at）：2026-12-27T23:39:41+08:00
- 时区：Asia/Shanghai（ISO 8601）
- 数据可信度标记：SURVIVORSHIP_BIAS_NOT_RESOLVED / CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED

## 文件清单
1. `README.md`：本文件（全部数字由 summary JSON 自动生成）
2. `v95_2_report.md`：v95.2.1 统计全文（由 JSON 自动生成，替代本轮 PDF）
3. `v90_summary.json`：后端关键统计截面 + `v95_2_metrics`（含 v95.2.1 新增天数与分配完成率字段）
4. `v95_audit_report.json`：PIT 逐日审计 + 有效价格审计 + MA250/PIT 对账 + 复权分层（目的性+随机）
5. `v95_1_pit_diff.csv`：MA250/PIT 逐股差异清单（1203 行，审计数据未变）
6. `v95_2_trade_samples.json`：逐笔买入/卖出/未解决退出/数据末端持仓样本 + 资金受限批次 + 逐笔勾稽（w=5/20 full_realistic）
7. `v95_2_consistency_report.json`：README/Markdown/JSON/CSV 关键数字自动一致性校验
8. `source/`：本轮完整源码与测试（radar_v95_exec.py / _v95_audit.py / radar_v90_stats.py / radar_ind_v2.py / radar_update*.py / test_v95_1_orders.py / test_v95_2_orders.py / test_v95.py）
9. `A股量化择时雷达监控_2026-12-25_v90.pdf`：**v95 基线 PDF，本轮未重出**（v95.2.1 数字以 JSON/Markdown 为准）

## v95.2.1 核心结果（自动生成，勿手工改数）
- **P0-1 资金受限信号**：无可用现金时不再静默丢弃，记录 capital_blocked（signal/entry 日、target_stocks、available_cash、intended_allocation、blocked_allocation、blocked_stock_count、reason）。
  20 日全约束：原始信号 18,288 = 可执行 18,288 + 资金受限 0；信号执行覆盖率 100.00%；资金受限分配额 0.00 元。
  现金被部分占用（分配额按可用现金缩减）批次：5日 114/129（缩减 322,540,209.41 元）、20日 10/114（缩减 3,353,635.30 元）、60日 0/74。
  退出窗口超出数据末端而剔除的信号批次：5日 6、20日 21、60日 61。
  **v95.2.1 P1 金额加权分配完成率**：20日计划分配额 477,000,977.98 元 / 实际分配额 473,647,342.67 元 / 缩减 3,353,635.30 元 → 完成率 99.30%（比率 0.992969）；5日完成率 84.78%（缩减 322,540,209.41 元）；60日 100.00%。actual_allocation 为按资金约束后实际分配到批次的金额，不等同于成交金额；100% 信号执行覆盖率不代表 100% 资金分配完成。
- **P0-2 涨跌停参考价**：最近有效未复权收盘前向填充（跨停牌）+ 除权除息日 qfq_prev×复权因子 + prec 优先；无可靠参考价标记 LIMIT_REFERENCE_UNAVAILABLE 并保守不成交。
  20 日全约束：参考价不可用拒绝买入 0 次、卖出跳过 0 次。
- **P0-3 状态拆分与 v95.2.1 P0 天数口径**：20 日全约束状态计数 filled=17444 / partial=0 / unfilled_buy=787 / unresolved_exit=14 / data_end_open=43 / targets=18288；UNRESOLVED_EXIT 14 只（平均 21.4 日，市值占批次 0.08%）；DATA_END_OPEN 43 只（pending_exit 43 / open_position 0，open_position 平均 0.0 日 [末日-买入日]、pending_exit 平均 0.0 日 [末日-计划退出日]、合并平均 0.0 日，全部非负）。三个分母分开：订单数占比 0.24%、逐批市值占比 0.299%、占期末 NAV 1.684%（不得混用）。数据末端持仓不虚构卖出价/卖出日、不计入未解决退出率；unresolvedDaysList / openPositionDaysList / pendingExitDaysList 均逐笔记录。
- **六项成交率（20 日全约束，各自分母不同，必须看分母）**：买入订单数量 95.70% / 买入金额 91.27% / 卖出订单数量 99.67% / 卖出数量 99.54% / 完整平仓 99.67% / 未解决退出 0.08%；数据末端持仓率 0.24%。
  成交率分母明细：买入订单数量分子 17501.0 / 分母 18288.0；买入金额分子 432314844.2352 / 分母 473647342.6706；卖出订单分子 17444.0 / 分母 17501.0；卖出数量分子 35849100.0 / 分母 36013900.0；完整平仓分子 17444.0 / 分母 17501.0（excluded_count=57）；未解决退出分子 14.0 / 分母 18288.0（excluded_count=43）。旧 fillRatePct 95.70% 仅作对照。
- **逐笔勾稽与逐日 NAV**：订单勾稽 39,178 笔，违规 {"shares_identity": 0, "negative_remaining": 0, "buy_amount": 0, "sell_amount": 0, "unresolved_mv": 0, "data_end_open_mv": 0, "negative_open_position_days": 0, "negative_pending_exit_days": 0, "negative_data_end_open_days": 0}，allPass=True；20 日全约束 NAV=现金+持仓 True（134 个交易日，最大残差 0.0，最小现金 3,093,288.41，现金非负=True）。
- **情景结果（20 日）**：理想成交信号均值 -4.26%、NAV MDD -26.57%；全约束信号均值 -4.51%、NAV 总收益 -24.40%、**NAV MDD -27.22%**（两者不得混用）；5 日全约束 MDD -36.34%、60 日 -8.93%。
- **确定性边界单测**：`test_v95_2_orders.py` 31 项断言（P0-1 六场景 / P0-2 七场景 / P0-3 状态与逐笔天数含 OPEN_POSITION+PENDING_EXIT 并存 / 逐笔与逐日勾稽 / v95.2.1 分配完成率三场景）；`test_v95_1_orders.py` 回归 18 项（场景 8 随状态拆分更新为 DATA_END_OPEN）。
- **P1 有效价格**：统一 `isfinite & >0`；缓存 qfq 收盘 NaN 21915 / Inf 0 / 零 0 / 负 0。
- **MA250/PIT 对账**：MA250 有效 4,717 只，PIT 有效 3,514 只，差异 1,203 只 = 成交额缺失且未复权收盘存在 832 只 + 成交额缺失且未复权收盘亦缺失 371 只 + 成交额=0 0 只 + 其他 0 只；旧累计口径多算 308 只。逐股清单见 `v95_1_pit_diff.csv`。
- **独立样本**：日期驱动选择（建仓日严格晚于上一笔退出日，且信号间隔≥max(20,w)）；N=7/6/2（5/20/60 日），重叠违规 0/0/0；5 日 CI [-6.84%, 4.11%]，20 日 CI [-4.53%, 0.79%]，N≤10 全标记探索性。
- **口径改名**：原 walk-forward 改称「时间顺序样本外观察」（isFullWalkForward=false），明确非完整策略 Walk-forward 验证。
- **复权审计**：目的性样本 36 只（固定格）与分层随机样本 36 只（seed=20261227，缺失 5 只）分开披露；随机样本 ret126 绝对差均值 1.0128%；全样本 ret126 绝对差 mean 0.6554%、P95 3.0823%、max 42.963%；复权事件类型未经真实公司行为数据验证（company_action_verified=false）。

## 已知限制（如实披露）
- `SURVIVORSHIP_BIAS_NOT_RESOLVED`：股票池仅当前在市 5,220 只；384 日逐日审计不等于完整历史 PIT Universe；退市股与历史逐日 ST/板块/停牌缺失。
- `CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED`：成交与持仓按未复权价，现金分红再投资与逐笔公司行为现金未入账。
- 跌停不可卖为「日线跌停不可卖代理」，非真实盘口排队；买入未复权开盘价为推导值（qfq_open×raw_close/qfq_close），需与数据源原始 open 抽样核对。
- 涨跌停参考价在停牌/除权场景为价格代理（qfq_prev×因子），除权除息、送转、配股的精确类型未经真实公司行为数据验证；LIMIT_REFERENCE_UNAVAILABLE 保守不成交。
- 成交率为模型估算值，不是真实历史成交率；独立样本 N=7/6/2 统计能力有限，Bootstrap 重采样不增加独立信息量。
- 组合回测仅覆盖 2026-06 ~ 2026-12（本地缓存 384 日、250 日预热），短样本研究，不能外推完整牛熊周期。

## v95.3：三交易日自动化生产验证（第一阶段审查版本，未启用）

- 目标冻结版本仍为 `v95.2.1`（main `a9961fa78c183afdfd3a8bfca9bf9b487a68772d`），**未修改任何交易策略核心代码**。
- `artifacts/production_validation/v95.3/preflight_report.json`：环境审查留证；因线上页面仍为 v95 基线（未同步 v95.2.1 且无 Git SHA 绑定），按任务书 `STOP_AND_REPORT`，**不自动覆盖生产版本**。
- `artifacts/production_validation/v95.3/implementation_plan.md`：持久化状态机 / 交易日历 / 执行锁 / 心跳与补偿调度 / 权限边界 / 批准事项。
- `artifacts/production_validation/v95.3/v95_3_consistency_report.json`：12/12 一致性通过。
- `source/v95_3_verify/`：独立编排模块与 31 项确定性故障注入测试（31 PASS / 0 FAIL）。状态机当前 `PRECHECK`、`0/3` 通过、`verification_completed=false`；须批准后才从 2026-12-28 起自动验证三个实际交易日。

## v95.3：第二阶段启用与启动前最终安全检查（2026-12-28，0/3）

- 线上页面已按批准从 v95 基线同步至冻结版本 `v95.2.1 / v90(9) / v95.3 指标口径`，旧版完整备份于 `backup_online_v95/`；线上已发布 `radar_data.js` 与本地冻结基线字节一致（SHA256 `800f4e2a043dc328f07840d50e44a815b4af62bbb3624d8ccaf27a835edd4e99`），绑定 Git SHA `a9961fa78c183afdfd3a8bfca9bf9b487a68772d`。验收见 `online_sync_manifest.json` 与 `online_sync/online_verification.json`。
- 两个持久化自动化已启用（共用 `v95_3_verify.py --run-once`、state.json、verify.lock、心跳与幂等）：`16:17` 主触发（`f45fb6b0-6e54-4bf0-a1fc-5eba6e9a58e3`）、`17:23` 漏触发补偿（`024f0ba9-f76a-4fe0-a5db-3b24daa4db0f`，带 `--compensation`）；配置见 `automations_config.json`。目标交易日 2026-12-28 / 12-29 / 12-30 已写入状态机，当前 `WAITING_FOR_TRADING_DAY`、`0/3`。
- 每日 `data_ready` 闸门：本地缓存/summary/radar_data.js 日期与版本 + 线上已发布数据日期与版本 + 成交额覆盖 + 冻结源码 SHA256；未就绪时有界等待（3 次×180 秒）不计算不判通过，补偿超过最终截止 17:23 仍不就绪则 `DAY_FAILED + PAUSED`，不盲目重算。
- 每日独立 `runtime_manifest.json`：记录 `trading_date`、`generator_git_sha`、`generator_version`、`metric_version`、`config_sha256`、9 个核心源码 SHA256、`input_data_sha256`、`output_data_sha256`、`online_published_sha256`、`execution_timestamp`，其 SHA256 绑定进当日 `day_N_manifest.json`；不依赖线上 JSON 的 `frozenGitSha` 单字段判版本。
- `pre_activation_safety_report.json`：TIMEZONE_CHECK / DATA_READY_CHECK / RUNTIME_VERSION_CHECK / LEGACY_AUTOMATION_CONFLICT_CHECK 四项通过、0 个 P0；旧任务 `MBI_PIT_3Day_Verify_Temp` 为 `PAUSED` 且目录/状态/锁/发布入口完全隔离（状态漂移列 P1 观察）。
- `test_v95_3_verify.py` 扩展至 **36 PASS / 0 FAIL**（新增 F.1~F.5：线上日期闸门、主触发等待、补偿截止、runtime_manifest、生成器源码漂移）。未修改 v95.2.1 核心交易策略、Regime/Swing 阈值与 16:00 生产采集配置；未重出 PDF。

## v95.3：三交易日验收归档与两项只读调查（2026-12-30，3/3 COMPLETED）

- 三个实际交易日 **2026-12-28 / 12-29 / 12-30 全部 `DAY_PASSED`、一次通过 0 重试、P0=0、阻断性 P1=0**；状态机 `COMPLETED`；冻结 Git SHA `a9961fa78c183afdfd3a8bfca9bf9b487a68772d`；三日 combined SHA256 `sha256:12010ebf0a8f4cdc49236b0e77bf11bc2d3bbdd7eed9910baee3bfaa983a545d`。工程链路通过，**不代表策略预测能力或实盘收益已验证**。
- `acceptance_baseline/`：不可覆盖验收基线，含 `acceptance_baseline_manifest.json` 与 27 份只读证据副本（逐日 manifest / runtime_manifest SHA / data_quality / validation / diff / runtime.log / 三日汇总 / 异常清单 / combined SHA / 自动化配置）。
- 两个本轮自动化（16:17 主触发、17:23 补偿）在 `COMPLETED` 下改为 `PAUSED` 停止本轮调度，任务定义与历史完整保留、未删除；实测重复 `--run-once` 直接返回 `completed` 且不写任何文件。
- `amount_coverage_root_cause_report.md`：调查 A。验证当日覆盖率 76.379% / 73.544% / 98.736% 源自 12/28、12/29 上游行情源对约 1200~1400 只股票未返回当日 bar（amount/volume/turn 与 raw_close 同步 NaN），次日增量采集 12~17 日窗口顺带回填（当前缓存分别升至 99.310% / 99.291%）；12/29→12/30 表观 +25.192pp 主要来自 12/29 历史回填 +1344 只，不接受插值填充，12/30 不应视为永久标准。
- `industry_module_gap_report.md`：调查 B。判定为完全未实现（无行业分类映射、无计算、无页面 UI），当前 `INDUSTRY_MODULE_ABSENT` 为 `NA_DOCUMENTED` 非阻断 P1；给出 MVP 方案、PIT 与数据依赖风险，**未开展 RRG 扩展**。

## A1：行情采集完整性与历史缺失回填（隔离设计与测试，待独立审查）

- 根因：`radar_update_v2.py` 的 `need_days()` 仅以 `amount` 缺失率 >50% 触发抓取，导致 12/28（23.62%）、12/29（26.46%）缺失被漏判；上游 `day` 接口部分返回 + 次日 `n=12` 窗口无意回填 + `np.nansum` 把 NaN 当 0 + 全链路无完整性闸门，使 `data_ready` 通过而 `data_complete` 不合格。v95.3 读到的均为完整落盘文件，不存在读取竞态。
- 隔离设计：`a1_data_integrity/` 下 `a1_quality_contract.py`（COMPLETE / PARTIAL / INCOMPLETE / UNKNOWN 四级、9 类缺失分类、6 组指标独立覆盖率与有效样本建议初值）与 `a1_backfill.py`（只补缺失、不覆盖已有有效值、不插值、补抓前后 SHA 与历史变更审计）。
- 测试：`A1_test_report.json` **14 PASS / 0 FAIL**，覆盖全部 10 类必测故障注入 + 4 类扩展场景。
- 五份交付：`A1_root_cause_report.md`、`A1_data_quality_contract.md`、`A1_backfill_design.md`、`A1_test_report.json`、`A1_impact_assessment.md`。
- 边界：**未修改生产采集流程、未覆盖生产数据、未部署页面、未改动 v95.2.1 核心策略、未启动行业模块 B 或 RRG**；等待下一次授权。

## A1 跨项目只读核查：妙法现有 RRG 数据链路（2026-12-30）

- 上方调查 B 的「完全未实现」仅指 **radar 项目内**；跨项目核查确认妙法主项目（`2026-10-28-18-17-47`，v1.17.2.3.8.3.1）已有完整 RRG 模型、四象限页面、B/R 50:50 / 70:30 / 30:70 权重联动与个股筛选通道，**不重新开发 RRG，不复制四象限页面**。
- `A1_RRG_cross_project_audit.md` / `.json`：妙法 RRG 读通达信本地 `.day` + `tdxzs.cfg`（方案 A 26 板块 / 基准 000300，方案 B Top20 概念 / 基准 880008），行业广度走 TQ 前复权成分股日线，**与 radar A1 的腾讯缓存链路相互独立**。
- 行业映射已存在且可复用：`C:\new_tdx_mock\T0002\hq_cache\tdxhy.cfg`（5597 条当期个股→行业码）+ `tdxzs.cfg`，与 radar 5220 股票池 6 位代码归一化后重合 **5212 / 5220 = 99.85%**；radar 缺的是「未接入」这一数据适配层。
- 历史 PIT 成分两边共同缺失：妙法 `pit_membership.py` + `pit_membership.sqlite` 已建 PIT 契约但仅 2 条当期口径观察、`events_ingested=0`，`membership_audit.json` 判定 `history_pit_ready=false`、面板内历史 PIT 覆盖率 0%、D 级探索性。
- RRG 相对强度/动量计算已经过 `test_rrg.py`(38)、`test_rrg_p1.py`(15)、`test_rrg_cache.py`(8)、`test_industry_leadership.py`(32)、`test_pit_membership.py`(95) 等测试覆盖；本轮仅只读审查，未执行会写缓存的测试。
- 结论：仅接口缺失（当期静态映射适配、`check_industry` 切换）；真正需新增的是权威历史 PIT 成分源、映射版本冻结审计与行业口径数据质量分级；**不与 A1 混合开发**。

## A2.0：历史回放与阈值标定（只读归档，未批准生产接入）

- 完整交付位于 `a2_0_calibration/`（7 个文件）：`A2_0_archival_notes.md`、`A2_0_threshold_calibration_report.md`、`A2_0_task_spec.md`、`A2_0_test_report.json`、`a2_0_replay_results.json`、`replay_history.py`、`verify_a2_0.py`。
- 对 387 个交易日（2025-06-03 ~ 2026-12-30，5220 股）只读回放 A1 契约 v0.1：原样口径 **387/387 `INCOMPLETE`**，根因是 **P0 阻断项 D1**（`prec` 全轴 0 有效值却被列为必需字段）。`patched_d1_removed` 仅为隔离对照，不代表 D1 已修复。
- 剔除 D1 后的对照分布为 334 `COMPLETE` / 53 `PARTIAL`，旧 `need_days()` 50% 阈值漏判全部 53 天 `PARTIAL`；99.0% 阈值过严（182/387 COMPLETE）、97.0% 过松（387/387 COMPLETE），**98.0% / 95.0% / 0.90 仅为候选初值，不是生产批准阈值**。
- 另有 D2（无外部标记时缺少显式 `attribution_status`）、D3（`long_window_250d` 名义 250 日窗口、实现仅单日）、D4（无每日冻结快照，历史当日质量不可复现）三项缺陷，连同 D1 均为 A2.1 必修项。
- 自检 `A2_0_test_report.json` **10 PASS / 0 FAIL**；T02 校验 v95.3 第 3 日冻结的 12 个生产输入 SHA 未变。**A2.0 不代表 A2.1 或生产接入已经通过**，v95.3 验收基线不变。

## 妙法只读数据质量核查 M1 / M2（2026-12-30，待评审）

- 交付位于 `a2_0_calibration/miaofa_readonly/`（8 个文件 + 汇总报告），自检 `M1_M2_readonly_test_report.json` **8 PASS / 0 FAIL**，妙法生产文件 SHA 全程未变；未调用 TQ 会话、未改缓存、未重启 8899、未部署页面、未启动 PIT / RRG 重写 / Radar 行业映射 / A2.1。
- **M1（1332 条疑似 TQ 前值填充）**：已证实 1332 条是 260 日窗口累计行（322 只），非 12/29 当日 1332 只；当日按停牌语义排除 5 只。全市场 5228 只回放同判据得 1836 条 / 442 只（超集），逐条对照通达信本地 `.day` 独立源 **1836/1836 全部为停牌无 bar、0 条与真实成交矛盾、0 UNKNOWN**，启发式置 `amount=0` 方向正确。尚未证实：1332 条原始明细未落盘无法逐条 ID 对齐；生产 `confirmed_count=0` 未变；未做同批 TQ `fill_data=True/False` 对照。建议最小修复：落盘 `fill_audit` 明细 + 独立源批量确认后调用 `_confirm_fill_rows()` + 统一窗口口径表述。
- **M2（RRG 与行业广度日期对齐）**：已证实根因是**调度缺口**而非缓存键失效或模型错误。`close_pipeline.py` 5 阶段闭环未覆盖 RRG A/B、`sector_breadth.py`、`industry_leadership.py`，四模块均按需懒重建；12/29 22:06~22:07 仅重建 A 与 leadership（20261229），B 与 sector_breadth 停留 20261225；基准 `sh000300.day`/`sh880008.day` 已到 20261230 仍未触发。展示层二级页可混看不同日期，C3 结论层有日期硬闸门标「未验证」。建议最小修复：收盘闭环末尾补齐四个重建阶段（失败仅告警）+ 统一四模块 asof 与前端提示 + 快照冻结前日期校验。

## 妙法 M2.1 隔离修复 + M1.1 审计证据补全（2026-12-30，待评审，未部署）

- 交付位于 `a2_0_calibration/miaofa_readonly/m2_1_isolated/`（5 个文件）与 `m1_1_isolated/`（6 个文件）；**均为隔离实现与测试，未改妙法生产代码/缓存/8899/前端，未启动 PIT、Radar 行业映射、A2.1 或生产接入**；与 Radar 严格分离。
- **M2.1**：`close_pipeline_industry.py` 在隔离目录中实现 `rrg_a → rrg_b → sector_breadth → industry_leadership` 四阶段串行重建、逐阶段六要素审计（计划日/实际数据日/起止时间/结果/文件 SHA/失败原因）、append-only journal、原子写与幂等复用、单模块失败仅 WARN 不阻断核心扫描、统一日期闸门与页面展示一致性闸门。`test_m2_1.py` **21 PASS / 0 FAIL**（覆盖全成功、单模块失败、两模块日期不一致、旧缓存、重复执行、中途退出恢复、下一交易日恢复、页面/后台日期不一致及 C3 源码硬闸门）。
- **M1.1**：原 1332 条 `fill_audit` 明细从未落盘，无法逐条 ID 精确对应；`m1_1_audit.py` 直接复用生产 `_mark_duplicate_fill_rows()` 在 `_mbi_raw.npz` 260 日窗口确定性重生成 **1836 条 / 442 只**逐条清单（`M1_1_audit_records.jsonl`，含代码/日期/字段/依据/源文件 SHA/独立 `.day` 文件 SHA），逐条精确匹配独立 `.day`：**1836/1836 目标日无 bar、0 条真实成交、0 UNKNOWN**。按「不得仅凭无 `.day` 记录认定停牌」严格分类为 `无行情记录但原因未确认 = 1836`、**`确认停牌 = 0`**，生产 `confirmed_count=0` / `audit_status=suspected_only_not_cross_validated` 未改（对 M1 报告中「停牌无 bar」表述的证据边界收口）。`verify_m1_1.py` **8 PASS / 0 FAIL**。
- 保留项：Radar A2 的 **D1（`prec` 全轴无有效值却列必需字段）仍为未解 P0 阻断项**；A2.0 的 **98%/95%/0.90 仅为候选阈值，非生产批准标准**。

## 妙法 M2.2 真实模块隔离集成 + M1.2 后缀修正（2026-12-30，待评审，未部署）

- 交付位于 `a2_0_calibration/miaofa_readonly/m2_2_isolated/` 与 `m1_2_isolated/`，以及更新后的 `m1_1_isolated/m1_1_audit.py`。**隔离验证通过不等于生产部署授权**；妙法生产代码/缓存/8899/前端未改，未连接真实 TQ 会话、未触碰生产 `.tq.lock`，Radar 与妙法严格分离、未合并。
- **M2.2**：在隔离 TDX（322 指数 + 500 个股 `.day`，截断至 20261229）与 TQ 前复权 fixture（来自真实 `_mbi_raw.npz`）上，通过 `real_module_adapters.py` 直接调用 `rrg.load`、`sector_breadth.load`、`industry_leadership.load` 三个真实模块的全部构建入口；保留 `CACHE_VERSION=1.16.1-input-sha256` + `input_fingerprints`、`_sig()+TTL`、`schema_version+load_readonly()` 与隔离 `tq_mutex` 锁；`m2_2_orchestrator.py` 补齐进程锁/临时文件 PID 归属判断并避免双写。`test_m2_2.py` **13 PASS / 0 FAIL**（真实全成功 26/20/100/16 且四模块对齐、原生缓存复用、重复执行幂等、单模块失败、两模块日期不一致、旧交易日缓存、TQ 锁被占用降级、真实 `close_pipeline.run_pipeline` 核心扫描+Regime 不被行业失败阻断、进程锁与孤儿 tmp、页面日期闸门、18 个生产文件 SHA 不变）。
- **M1.2**：`static_tdxhy_pool()` 改为统一调用 `symbol_norm.normalize_stock_symbol()`，修正 `920xxx` 被 `9→.SH` 误归类；实测 362 条 `920xxx.SH → .BJ`，1836 条逐条清单与分类（无行情记录但原因未确认=1836、确认停牌=0）不变，M1.1 归档证据未改写；`test_m1_2.py` **4 PASS / 0 FAIL**。
- **独立源码验收边界（2026-12-30）**：M1.2 有条件通过；M2.2 隔离验证通过但**收盘流水线集成未通过**——S8 系先单独调用 `close_pipeline.run_pipeline()`、再单独调用 `O.run_industry_stages_v2()`，未证明 MBI 后自动调用行业编排器；真实 TQ 会话与全市场规模亦未验证。生产接入未授权。

## 妙法 M2.3 真实调用链集成 + P2 收口（2026-12-30，待评审，未部署）

- 交付位于 `a2_0_calibration/miaofa_readonly/m2_3_isolated/`。**隔离实现与测试，不修改妙法生产代码/缓存/8899/前端，不连接真实 TQ，不部署页面**；与 Radar 严格分离，隔离测试通过不等于生产部署授权。
- **P1 收口**：`close_pipeline_with_industry.py` 只读加载生产 `close_pipeline.py` 源码，做 3 处可审计精确注入（每处断言命中 1 次）并 `exec` 到隔离模块，`run_pipeline()` 在 MBI 后自动调用可注入 `industry_stage_fn(today, result)`；异常仅 WARN，`ok/sok/rok` 不变；隔离 `LOG/LATEST` 兜底。T01 证实 stage 顺序 `wait_calendar → breadth → scan → regime_check → mbi → industry_stages` 且四真实模块全部对齐 20261229；T02 证实模块失败与 hook 异常两种场景下核心五阶段与无 hook 基线完全一致。
- **P2 收口**：`m2_3_orchestrator.py` 为 stage lock owner 增加 `uuid4` token 与原子写，释放时须在 OS 锁仍由本进程持有期间核对 token+pid 才清理 owner（T04）；死 PID + OS 锁空闲判定为崩溃残留并恢复，活 PID `.tmp` 与活跃持锁期间一律保留（T05）；`industry_leadership` 缓存复用补齐 `il.load_readonly()` 完整只读校验，篡改 `schema_version` 会拒绝复用并触发真实重建（T03）。
- `test_m2_3.py` **8 PASS / 0 FAIL**；18 个妙法生产文件 SHA 与生产四缓存状态前后不变，`redirect_paths()` 全部路径与隔离 `LOG/LATEST` 均不含生产 data 目录（T07）。
- 保留项：真实 TQ 会话、全市场约 5200 只 × 260 根耗时与真实锁争用、前端四模块数据日提示与页面验收仍未验证；Radar A2 的 **D1（`prec` 全轴无有效值却列必需字段）仍为未解 P0 阻断项**；A2.0 的 **98%/95%/0.90 仅为候选阈值，非生产批准标准**。

## 妙法 M2.3.1 锁恢复与孤儿清理最小修正（2026-12-30，待评审，未部署）

- 仅修复 M2.3 独立验收的两个 P2 缺陷，新增 `a2_0_calibration/miaofa_readonly/m2_3_isolated/m2_3_1_orchestrator.py` / `test_m2_3_1.py` / `M2_3_1_test_report.json` / `M2_3_1_fix_report.md`；M2.3 原始提交与报告原样保留，未覆盖。
- **缺陷 A（崩溃 owner 恢复竞争）**：`_recover_stale_owner()` 全程在 OS 锁保护下完成读 owner → 复核 PID+token → `os_replace` 原子移出旧 owner → 删除隔离副本，不再「先释放探测锁再无条件删除」。T09 修复前复现 B 新 token 被误删，修复后 B 接管被 OS 锁挡住且旧 token 条件删除被拒绝。
- **缺陷 B（正常编排跳过孤儿清理）**：`run_industry_stages_v3_1()` 持锁期间改用 `_cleanup_under_held_lock()`，显式区分自身 owner 与外来 owner；T10 从真实入口验证死 PID `.tmp` 被清理、活 PID `.tmp` 保留；T11 真实子进程持锁时 owner 与全部临时文件均不被清理、编排器返回 `stage_lock_busy`。
- `test_m2_3_1.py` **4 PASS / 0 FAIL**（T09/T10/T11/T12），18 个妙法生产文件 SHA 与生产四缓存状态不变；同进程内多线程并发、PID 复用、`.recovering.<token>` 残留等边界已在报告中如实登记。仍不代表生产接入授权。

## 妙法 M2.3.1.1 T09 测试契约与报告订正（2026-12-30，待最终关闭验收，未部署）

- 仅修订 T09 调用方式与报告字段，新增 `a2_0_calibration/miaofa_readonly/m2_3_isolated/test_m2_3_1_1_t09.py` / `M2_3_1_1_T09_report.json` / `M2_3_1_1_revision_notes.md`；**不修改 `m2_3_1_orchestrator.py` 实现，不重跑 T10/T11/T12 或 M2.2/M2.3 全量测试**；原 M2.3.1 提交与报告完整保留。
- 调用契约订正：先 `_acquire_stage_lock()` 合法持锁，再在锁保护下写入 B 的新 owner 并调用 `_remove_owner_if_matches()`，验证返回 `False` 且 B 的新 owner 在持锁期间与锁释放后均存活；保留 M2.3 修复前竞争复现证据（`before_fix_deleted_B=true`）。
- 字段语义统一：`stale_delete_returned_false=true` 与 `new_owner_survived=true`（`tests[0].detail` 与 `audit.t09` 同名字段同语义）；`test_m2_3_1_1_t09.py` **1 PASS / 0 FAIL**。隔离工程阶段可据此关闭；生产接入、真实 TQ/全市场/前端日期展示仍需单独授权与受控验证。
