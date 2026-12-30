# M2.3 隔离集成修复报告：真实 `close_pipeline.run_pipeline()` 行业扩展点 + P2 收口

> 阶段：妙法 M2.3 隔离实现与测试。**不修改妙法生产代码、缓存、8899 服务或前端，不连接真实 TQ，不部署页面。** 本轮只收口独立源码验收指出的 P1 集成缺口与两项 P2 可靠性细节，不重跑 M2.2 的 13 项测试、不重新调查 1332/1836 条记录、不启动 PIT / Radar 行业映射 / A2.1。

## 一、验收缺口逐项对照

| 验收项 | M2.2 状态 | M2.3 处理 | 证据 |
|---|---|---|---|
| P1 收盘流水线未真正接入行业编排器 | S8 分别调用 `CP.run_pipeline()` 与 `O.run_industry_stages_v2()` | `close_pipeline_with_industry.py` 从生产 `close_pipeline.py` 源码做 3 处精确注入（每处断言命中 1 次），`exec` 到隔离模块；`run_pipeline()` 在 MBI 后自动调用可注入 `industry_stage_fn(today, result)` | T01 / T08 |
| P2 `industry_leadership` 缓存复用只查 `ok`+`schema_version` | 复用分支未调用 `load_readonly()` | `real_fingerprint_fn_v3()` 在复用分支补齐 `il.load_readonly(bench="000300", max_age_s=600)` 完整只读校验，要求 `status=VERIFIED` 且 `build_called=False`；篡改 `schema_version` 时拒绝复用并触发真实重建 | T03 |
| P2 `_release_stage_lock()` 先解锁再删 owner，交接竞态 | owner 无 token | owner 增加 `uuid4().hex` token 并原子写（`tmp + fsync + os.replace`）；释放时**在 OS 锁仍由本进程持有期间**核对 `token + pid`，匹配才删 owner，否则绝不删除新进程标记 | T04 |
| P2 崩溃残留 owner 导致孤儿 `.tmp` 永不清理 | 有 owner 文件即视为活跃 | `_owner_active()` 判定死 PID + OS 锁空闲 = 崩溃残留，记录 `stale_owner_recovered` 并清理过期 owner，再清理孤儿 `.tmp`；活 PID 的 `.tmp` 与活跃持锁期间一律保留 | T05 |

## 二、扩展点实现（可审计的最小源码注入）

`close_pipeline_with_industry.py` 读取生产 `close_pipeline.py` 的原始字节（SHA `d6caf43ec71dd57b1292834297576e8d82dc577912a8d74393f485cd4a920f7e`），做 3 处替换并断言 `count == 1`：

1. `run_pipeline` 签名追加 `industry_stage_fn=None`；
2. 在 `# 4) MBI 保持原流程` 之后、`result["ok"] = bool(sok and rok)` 之前插入第 5 阶段：捕获普通异常写 `WARN` + `core_pipeline_blocked=False`，`KeyboardInterrupt/SystemExit` 继续抛出；`ok/sok/rok` 完全不受行业阶段影响；
3. `main()` 的 `--dry-run` `order` 追加 `industry_stages`。

同时把隔离模块的 `LOG`、`LATEST` 重定向到 `m2_3_isolated/`，即便调用方漏传 `log_fn` / `read_latest_fn` 也不会写读妙法生产 `data/`。生产 `close_pipeline.py` 文件本身只读，SHA 前后不变。注入后源码 SHA `1b73ee979ff3aba96e848a106584a18a598e59a5...`（完整值见 `M2_3_test_report.json:audit.injection`）。

## 三、测试结果（8 PASS / 0 FAIL）

| 用例 | 验证内容 | 关键结果 |
|---|---|---|
| T01 | 真实 `run_pipeline()` 在 MBI 后自动执行行业四模块 | stage 顺序 `wait_calendar → breadth → scan → regime_check → mbi → industry_stages`；hook 收到含 `mbi` 的 `result`；四模块 `rrg_a/rrg_b/sector_breadth/industry_leadership` 全部 `20261229`、`persisted_by_module=True`、`native_fingerprint_ok=True`；`core_pipeline_blocked=False`；耗时 3.94s |
| T02 | 行业阶段失败不影响核心五阶段 | 模块级失败（`rrg_a`、`industry_leadership` WARN）与 hook 整体抛异常两种场景，核心五阶段及 `ok=True` 与无 hook 基线**完全一致** |
| T03 | leadership 复用补齐只读校验 | 正常缓存 `load_readonly()=VERIFIED / build_called=False`；篡改 `schema_version` → `SKIPPED_BASIC` → 编排器走真实 `built` 而非静默复用 |
| T04 | owner token 交接竞态 | 旧进程释放时 owner 已被新进程（token `new_process_token`）接管，旧进程未删除新 owner |
| T05 | 崩溃残留 owner 恢复 | 死 PID owner 被识别并清理，死 PID `.tmp.999999` 被删，活 PID `.tmp` 保留；活跃持锁期间 `.tmp` 一律不删；正常释放后 owner 清理 |
| T06 | 行业日期不一致闸门 | `rrg_b=20261225` 其余 `20261229` → `MISALIGNED`、`composite_conclusion_allowed=False`、页面/后台一致性闸门 `STALE`；核心 `ok=True` 不变 |
| T07 | 生产边界与路径隔离 | 18 个妙法生产文件 SHA、生产四缓存状态前后不变；`redirect_paths()` 全部路径与 `CP23.LOG/LATEST` 均在隔离目录（不含 `2026-10-28-18-17-47`） |
| T08 | 注入可审计 | 生产源码 SHA 与注入审计一致；3 处补丁命中数均为 1；`run_pipeline` 含 `industry_stage_fn` 参数 |

## 四、证据边界与未决项

- **真实 TQ 会话、全市场约 5200 只 × 260 根取数耗时、真实锁争用仍未验证**：本轮沿用 M2.2 的隔离 fixture（322 指数 `.day`、500 个股 `.day`、注入 `tq_feed_stub`），不连接真实 TQ。
- **前端页面四模块数据日提示与真实页面验收未做**，本轮不改 `web/`。
- **P1 的"隔离注入"不等于生产变更**：生产 `close_pipeline.py` 需单独授权后才能加入扩展点；`m2_3_orchestrator.py` 也仅在隔离目录运行。
- **Radar A2 的 D1（`prec` 全轴无有效值却列必需字段）仍是未解决 P0 阻断项**；A2.0 的 98%/95%/0.90 仅为候选阈值，非生产批准标准。
- M1.2 920 后缀修正已由独立验收通过，本轮未改动；1332/1836 条记录仍维持 `无行情记录但原因未确认=1836`、`确认停牌=0`。

## 五、交付文件

`m2_3_isolated/`：`close_pipeline_with_industry.py`、`m2_3_orchestrator.py`、`test_m2_3.py`、`M2_3_test_report.json`、`M2_3_integration_report.md`、`scenarios/`（隔离测试数据）。

**隔离测试通过不等于生产部署授权；M2.3 通过后仍须单独讨论生产接入。**
