# 妙法 MBI v95.3 验收归档报告

- 归档版本：`v95.3-acceptance-baseline/1`
- 归档时间：2026-12-30（Asia/Shanghai）
- 验收结论：**COMPLETED**（3/3 交易日通过，P0=0，阻断性 P1=0）
- 冻结基线：**v95.2.1 / 报告 v90(9) / 指标口径 v95.3**
- 冻结 Git SHA：`a9961fa78c183afdfd3a8bfca9bf9b487a68772d`
- 配置 SHA：`sha256:4bf3e858d54881500d8a8be10c4928c839a9e435e0987276122f7da41dda91d9`
- 三日 combined SHA256：`sha256:12010ebf0a8f4cdc49236b0e77bf11bc2d3bbdd7eed9910baee3bfaa983a545d`
- 证据集 SHA256：`sha256:0dbd9614f5fe5199fa2aa3877889462fa7b31b4ed46d41041ac465f4e30bd9bc`（27 个文件）
- 基线清单 SHA256：`28fdeee1e376a32f0b7170ad511901652bef35b28c4d99dbcadd69149cb84f20`

> 范围声明：本归档只固化**工程生产运行验收**证据。三日稳定运行不构成市场宽度指标预测能力或回测收益实盘复现的证明。

## 1. 不可覆盖验收基线

目录：`artifacts/production_validation/v95.3/acceptance_baseline/`

- `acceptance_baseline_manifest.json`：基线清单，含冻结 SHA、三日 combined SHA、27 个证据文件的逐文件 SHA256 与证据集 SHA256、逐日审计链、自动化生命周期结论；写一次后禁止覆盖。
- `evidence/`：27 个只读证据副本，覆盖 `day_1..3_{data_quality,validation,diff,manifest}.json`、`day_1..3_runtime.log`、`three_day_summary.json`、`three_day_validation_report.md`、`three_day_anomalies.json`、`three_day_manifest.json`、`state.json`、`events.jsonl`、`runtime_manifest.json`、`preflight_report.json`、`pre_activation_safety_report.json`、`phase2_activation_report.json`、`online_sync_manifest.json`、`automations_config.json`。

## 2. 自动化状态、交易日结果与审计证据关联

| 日序 | 交易日 | 状态 | 尝试/重试 | 通过时间 | manifest SHA256 | 成交额覆盖率 |
|---|---|---|---|---|---|---|
| 1 | 2026-12-28 | DAY_PASSED | 1/0 | 16:20:09 | `c62c4095…d3b4` | 76.379% |
| 2 | 2026-12-29 | DAY_PASSED | 1/0 | 16:18:25 | `d0f52c4f…cc487` | 73.544% |
| 3 | 2026-12-30 | DAY_PASSED | 1/0 | 16:19:11 | `deb62e8f…282e` | 98.736% |

逐日关联链：`state.json.days[YYYYMMDD]` → `day_N_manifest.json`（`artifacts.manifest` SHA256 与 `input_version_id` 输入快照）→ `day_N_data_quality.json` / `day_N_validation.json` / `day_N_diff.json` / `day_N_runtime.log` → `runtime_manifest_sha256` → `three_day_manifest.json.combined_sha256` → `events.jsonl`（`collecting_start` / `computing_start` / `validating_start` / `day_passed` / `three_day_completed`）。

每日版本清单记录 `generator_git_sha`、`generator_version`、`metric_version`、`config_sha256`、9 个核心生产源码 SHA256、`input_data_sha256`、`output_data_sha256`、`online_published_sha256`、`execution_timestamp`；三日 `source_matches_frozen=true`、`online_matches_local_output=true`。

## 3. 自动化生命周期整理

| 自动化 | ID | 计划 | 最终状态 |
|---|---|---|---|
| 16:17 主触发 | `f45fb6b0-6e54-4bf0-a1fc-5eba6e9a58e3` | 周一至周五 16:17 | **PAUSED**（本轮完成，定义与历史保留） |
| 17:23 漏触发补偿 | `024f0ba9-f76a-4fe0-a5db-3b24daa4db0f` | 周一至周五 17:23 | **PAUSED**（本轮完成，定义与历史保留） |

- 重复执行检查：`v95_3_verify.py --run-once` 在 `COMPLETED` 状态直接返回 `{"status":"completed","state":"COMPLETED"}`；实测复跑后 `state.json.updated_at` 仍为 `2026-12-30T16:19:11+08:00`，未写 `events.jsonl`，未重算或覆盖任何已通过交易日。
- 处置：即使代码层幂等，为避免每个交易日继续触发无意义的 Agent 调度，已将两个自动化改为 `PAUSED`；**未删除**任何自动化定义、计划或执行历史。若后续开展新一轮验证，须另行批准启用。

## 4. 归档保真度观察与未变更项

- `runtime_manifest.json` 为单文件路径，每日通过日覆盖写入；day_1/day_2 完整正文未逐日另存，但其 SHA256 已绑定在 `day_1_manifest.json` / `day_2_manifest.json` 的 `runtime_manifest_sha256` 字段；归档完整保留 day_3 正文。此项不影响三日工程的通过结论，作为下一轮审计改进项记录，本轮不改动已通过结果。
- 未修改 v95.2.1 核心策略、Regime/Swing 阈值、16:00 生产采集配置或历史审计证据；未重跑/覆盖三日结果；未删除自动化；未做 RRG 扩展。
- 已知覆盖限制：连续三日 `INDUSTRY_MODULE_ABSENT`（非阻断 P1，`NA_DOCUMENTED`）；成交额覆盖率存在 73%~99% 波动（见专项调查 A 报告）。
