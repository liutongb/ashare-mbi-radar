# M2.2：四个真实模块的收盘隔离集成验证报告

> **验收状态**：隔离真实模块集成通过（13 PASS / 0 FAIL）。**未授权、未实施任何妙法生产变更**；未改生产代码/缓存/8899/前端，未连接真实 TQ 会话，未触碰生产 `.tq.lock`。

## 一、真实构建入口与副作用核查（源码 + 运行时双向确认）

| 模块 | 真实入口（参数） | 返回值 | 缓存写入副作用 | 原生指纹 / 锁 / 缓存机制 |
|---|---|---|---|---|
| RRG 方案 A | `rrg.load("a", "000300", refresh=True)` | dict，`date/cache_version/input_codes/input_fingerprints/items(26)` | `_save_json` → `rrg_a_000300.json` | `CACHE_VERSION=1.16.1-input-sha256` + `last_date_of(bench)` + 全部输入 `.day` 内容 SHA；`_gen_lock` 进程内双检锁 |
| RRG 方案 B | `rrg.load("b", "880008", refresh=True)` | dict，`date/cache_version/input_fingerprints/items(20)` | `_save_json` → `rrg_b_880008.json` | 同上；`_select_b` 扫描 269 个 level-4 概念 |
| 行业广度 | `sector_breadth.load(refresh=True, intraday=False, verbose=False)` | dict，`date/rows(100)/quote_source/...` | `SNAP` + `.tmp` 原子替换；`_save_name_cache` → `sector_names.json` | `_sig()`（SECTOR_RS + CFG_PATH + LDAY mtime）+ `max_age_s=600`；TQ 经 `tq_feed.connect()` → `tq_mutex` 跨进程锁 |
| 行业领导力 | `industry_leadership.load(refresh=True, bench="000300")` | dict，`date/breadth_date/date_aligned/schema_version/items(16)` | `SNAP + ".tmp"` 原子替换；依赖 `rrg.load("a")`（会触发同文件写入） | `schema_version` + `load_readonly()` VERIFIED 闸门；`_get_qbars` → TQ 260 日前复权矩阵 + `MATRIX_CACHE` |

**关键依赖顺序**：`industry_leadership.build()` 内部再次调用 `rrg.load("a", bench, refresh)`，因此 RRG A 必须先于（或至少同日一致于）行业领导力；两个 TQ 消费方（`sector_breadth`、`industry_leadership`）必须串行，避免争抢 `tq_mutex`。

## 二、隔离环境构造（真实算法 + 隔离数据）

- `build_fixture.py` 只读生产源，生成 `isolated_tdx/`（322 个指数 `.day` + 500 只个股 `.day`，均截断至 20261229、每文件 320 根；`tdxzs.cfg`/`tdxhy.cfg` 只读复制）与 `tq_fixture.json`（来自真实 `_mbi_raw.npz` 前复权面板 500 只 × 260 根）。
- `real_module_adapters.py` 在**进程内**重定向 `MF_TDX_ROOT`、`MF_TQ_LOCK_DIR` 与 `rrg.DATA / sb.SNAP / sb.SECTOR_RS / sb.NAME_CACHE / il.SNAP / il.SNAP_HIST`；注入 `sys.modules["tq_feed"] = tq_feed_stub`。`tq_feed_stub` 使用**真实隔离 `tq_mutex` 文件锁**，不连接真实 TQ 会话。
- 因此：真实构建函数、真实 JdK/z-score、真实宽度与 Stage 计算、真实指纹与缓存、真实 TQ 锁语义全部经过验证；**真实 TQ 客户端会话与实时行情未调用**，这是明确的证据边界。

## 三、M2.1 两个具体风险的落地处理

1. **指纹校验**：`m2_2_orchestrator.run_industry_stages_v2` 默认 `fingerprint_fn = real_module_adapters.real_fingerprint_fn`，对 `rrg_a/rrg_b` 直接调用 `rrg._cache_valid(payload, bench)`，对 `sector_breadth` 比对 `_sig()` 快照，对 `industry_leadership` 校验 `schema_version`。同时 builder 调用真实 `load(refresh=True)`，不绕过模块自身缓存/指纹。
2. **临时文件归属**：新增 `.industry_stage.lock`（OS 文件锁）+ `.industry_stage.owner.json`；`safe_cleanup_orphan_tmp()` 仅清理「PID 已死 + 无活跃 stage owner」的 `.json.tmp.<pid>`，活 PID 或活跃 owner 一律跳过。
3. **避免双写**：真实模块已原子写自己的缓存，builder 返回 `(payload, {"persist": False})`，编排器只做审计与日期校验，不再二次覆盖同一文件。

## 四、13 项隔离测试结果（13 PASS / 0 FAIL）

| 场景 | 结论 |
|---|---|
| S1 四真实模块全成功 | 四模块全部 `built`、数据日 20261229、`native_fingerprint_ok=True`、实际产物 RRG A=26 / RRG B=20 / breadth rows=100 / leadership items=16 且 `date_aligned=True` |
| S2 原生缓存复用 | `rrg.load(refresh=False)` 命中 `cached=True` 且 mtime 不变；`sb.load(refresh=False)` `_sig` 命中且 mtime 不变；`il.load_readonly()` `VERIFIED` / `build_called=False` |
| S3 重复执行幂等 | 四模块均 `reused`，四份缓存 SHA 完全不变 |
| S4 单模块失败 | 注入 rrg_b 失败 → `WARN`，其余三模块成功，`core_pipeline_blocked=False`，综合结论禁止 |
| S5 两模块日期不一致 | 注入 `rrg_b=20261225 / sector_breadth=20261225` → `MISALIGNED`，禁止综合结论 |
| S6 缓存仍是旧交易日 | 计划日 20261230、四模块真实数据仍 20261229 → `MISALIGNED`，`composite_conclusion_allowed=False` |
| S7 TQ 锁被占用 | 独立线程真实持有隔离 `tq_mutex`：RRG A/B 不受影响；`sector_breadth` 降级为 `quote_source=local_day / stocks_quote=0`（不伪造前复权指标）；`industry_leadership` `WARN`（TQ 不可用）；核心不阻断 |
| S8 收盘编排器不阻断 | 真实 `close_pipeline.run_pipeline()` 注入 runner 得 `core_ok=True / sok=True / rok=True`；随后注入 `rrg_a`、`industry_leadership` 失败，核心结果不变、`core_pipeline_blocked=False` |
| S9 进程锁与 tmp 归属 | 持锁时二次运行返回 `stage_lock_busy` 且活 PID `.tmp` 不删；释放后仅删除死 PID `.tmp.999999` |
| S10 页面日期一致性 | 四模块同日 → `VERIFIED`；RRG B 展示 20261225 其余 20261229 → `STALE` +「不下跨模块综合结论」 |
| S11 生产不变 | 18 个妙法生产源码/缓存/数据文件 SHA 前后完全一致 |

## 五、生产接入评审清单（本轮不实施）

1. 将 `run_industry_stages_v2` 与四个真实适配器合入 `close_pipeline.py` 的 `mbi` 之后，核心五阶段与 `result["ok"] = sok and rok` 保持不变；行业阶段异常只记 `WARN`。
2. 生产环境不再注入 `tq_feed_stub`；改为直接调用真实 `tq_feed.connect()`，由 `tq_mutex` 跨进程锁保护；需实测真实 TQ 全市场 5200 只 × 260 根（约 15~25 秒）在收盘窗口内的稳定性。
3. 生产 `MF_TDX_ROOT` 保持默认，`.day` 落盘完成由既有 `wait_calendar_ready` 保障；若当日 `.day` 与 TQ 不同日，日期闸门自动禁止综合结论。
4. 前端维持现有 C3 日期硬闸门，补充 RRG A/B 切换时的跨方案日期提示与四模块 `asof` 展示（本轮未改前端）。
5. 保留 Radar A2 的 D1（`prec` 全轴无有效值却列必需字段）P0 阻断项与 A2.0 候选阈值冻结状态；本轮不涉及 Radar。

## 六、证据与边界
- 测试与报告：`m2_2_isolated/`（含 `build_fixture.py`、`tq_feed_stub.py`、`real_module_adapters.py`、`m2_2_orchestrator.py`、`test_m2_2.py`、`M2_2_test_report.json`、`fixture_manifest.json`、`scenarios/` 隔离缓存）。
- 与 M2.1 的关系：M2.1 归档文件未改动；M2.2 是独立的隔离集成验证层，不替代生产部署授权。
