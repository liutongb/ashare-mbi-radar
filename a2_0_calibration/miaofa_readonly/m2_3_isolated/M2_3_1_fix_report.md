# M2.3.1 锁恢复与孤儿临时文件清理最小修正报告

- 范围：仅修复 M2.3 独立验收指出的两个 P2 缺陷，不扩大功能范围，不重跑 M2.2 全量测试或 M2.3 八项测试。
- 边界：仅新增 `a2_0_calibration/miaofa_readonly/m2_3_isolated/` 下隔离文件；妙法生产代码、缓存、锁、数据库、前端、8899 服务均未修改；未连接真实 TQ；未部署、未合并、未启动生产接入。
- 历史证据：M2.3 原始提交 `6888e8fb73c64db80a32d2293477dbd424786beb` 及本地 `m2_3_orchestrator.py`、`test_m2_3.py`、`M2_3_integration_report.md`、`M2_3_test_report.json` 全部原样保留，未覆盖。

## 一、缺陷与修复对照

### 缺陷 A：崩溃 owner 恢复存在竞争窗口

| 项目 | M2.3（修复前） | M2.3.1（修复后） |
|---|---|---|
| 代码位置 | `m2_3_orchestrator.py:128-148` `_owner_active()` | `m2_3_1_orchestrator.py` `_recover_stale_owner()` / `_recover_stale_owner_under_lock()` / `_remove_owner_if_matches()` |
| 保护方式 | 探测 OS 锁空闲 → **释放探测锁** → 无条件 `os.remove(owner)` | 获取探测 OS 锁 → **持锁期间**再次读 owner 并核对 PID+token → `os.replace` 原子移出旧 owner → 删除隔离副本 → `finally` 释放锁 |
| 竞争结果 | A 释放探测锁后、删除前，B 可写入新 token，被 A 误删 | B 的 `_acquire_stage_lock()` 在 A 持锁期间被 OS 锁挡住；即使 owner 内容发生变化，删除前 PID+token 复核也会拒绝 |

关键不变量：`_remove_owner_if_matches()` 在删除前再次核对 PID+token，且用 `os.replace` 把旧 owner 原子移出规范路径；规范路径若出现新 owner，则不触碰新 owner。

### 缺陷 B：正常编排入口跳过孤儿 `.tmp` 清理

| 项目 | M2.3（修复前） | M2.3.1（修复后） |
|---|---|---|
| 调用顺序 | `_acquire_stage_lock()` 写自身 owner → `safe_cleanup_orphan_tmp()` | `_acquire_stage_lock()` 写自身 owner → `_cleanup_under_held_lock(cache_dir, owner, _journal)` |
| owner 判定 | `_owner_active()` 把当前进程 PID 判为活跃 owner，`has_active_owner=True` → 跳过全部清理 | 显式区分「与当前 owner 的 pid+token 完全一致（本编排器自己）」与「其他进程 owner」；仅自身 owner 时继续清理 |
| 清理范围 | 正常编排下 `orphan_tmp_removed=[]` | 在已持有的 OS 锁保护下清理死 PID 的 `.json.tmp.<pid>`；活 PID 与本进程 `.tmp` 一律保留；发现外来 owner 立即停止清理 |

`run_industry_stages_v3_1()` 与 M2.3 `run_industry_stages_v3()` 除这一处调用外行为一致：四模块真实构建、单模块失败仅 WARN、`core_pipeline_blocked=False`、日期闸门、`persist=False`、原生指纹与 `load_readonly()` 复用校验均保持不变。

## 二、修复前后行为对照（由 `test_m2_3_1.py` 实测）

| 场景 | M2.3 修复前 | M2.3.1 修复后 |
|---|---|---|
| 旧 owner 恢复期间 B 接管 | 通过 `os.remove` 竞争注入复现：**B 的新 token 被 A 删除**（`before_fix_deleted_B=True`） | B 在 A 持锁期间 `_acquire_stage_lock()` 返回 `blocked=True`；stale owner 恢复并写 `stale_owner_recovered`；A 释放后 B 接管成功，A 的旧 token 条件删除被拒绝，B 的 owner 保留 |
| 正常编排清理孤儿文件 | `orphan_tmp_removed=[]`，死 PID `.tmp` 残留（`before_cleanup_skipped=True`） | `cleanup_status=cleaned`，`sector_breadth.json.tmp.999999` 被清理，活 PID `.tmp` 保留，四模块日期全部对齐 `20261229` |
| 另一进程持锁 | 未单独测试 | 真实子进程持锁：探测锁返回 `False`，`_owner_active=True`、`safe_cleanup_orphan_tmp=[]`、`run_industry_stages_v3_1` 返回 `stage_lock_busy`，owner 与死/活 PID `.tmp` 全部保留 |

## 三、测试结果（4 PASS / 0 FAIL）

详见 `M2_3_1_test_report.json`：

- **T09** `T09_concurrent_recovery_cannot_delete_new_token`：修复前竞争可复现 + 修复后 B 接管被 OS 锁挡住 + 旧 token 条件删除被拒绝 + B 的新 owner 存活。
- **T10** `T10_real_orchestrator_cleans_dead_tmp_keeps_live_tmp`：从真实 `run_industry_stages_v3_1()` 入口验证死 PID `.tmp` 被清理、活 PID `.tmp` 保留、journal 记录 `orphan_tmp_removed` 与 `run_start.cleanup_status=cleaned`、四模块真实构建对齐 `20261229`。
- **T11** `T11_foreign_process_lock_guard`：真实独立子进程持有 stage 锁且 owner 为死 PID，验证不删 owner、不清理临时文件、编排器返回 `stage_lock_busy`。
- **T12** `T12_production_untouched`：18 个妙法生产文件 SHA 与生产四缓存状态前后完全一致。

## 四、仍存在的锁竞争边界（如实说明）

1. **同进程内多线程并发不在 OS 锁保护范围内**：Windows `msvcrt.locking` / POSIX `fcntl.flock` 的跨进程互斥已由 T11 真实验证；但同一进程内不同文件句柄的锁在 Windows 上属于进程级，若同一进程内并发调用两次 `run_industry_stages_v3_1()`，仍可能产生 owner 覆盖。生产编排器当前为单进程串行调度，需保持「单进程单实例」约束；若未来引入进程内并发，需要额外的进程内 `threading.Lock`。
2. **PID 复用**：`_pid_alive()` 仅以 `os.kill(pid, 0)` 判断，崩溃 owner 的 PID 若被操作系统复用给新进程，会被误判为活跃 owner 而不恢复；token 可防止误删，但不能消除该判定局限。
3. **恢复隔离副本残留**：`os.replace(owner_path, owner_path + ".recovering.<token>")` 与随后 `os.remove(q)` 之间若进程崩溃，会留下 `.recovering.<token>` 文件；该文件不匹配 `.json.tmp.` 清理规则，不影响锁语义与正常执行，属于无害残留，可在后续维护规则中 swept。
4. 上一轮已登记边界不变：真实 TQ 会话、全市场约 5200 只 × 260 根取数耗时与真实锁争用、前端四模块数据日提示与真实页面验收**仍未验证**；生产 `close_pipeline.py` 扩展点尚未合并。

## 五、结论

M2.3.1 以最小改动收口了 M2.3 独立验收的两个 P2 缺陷，T09/T10/T11 与生产边界检查全部通过；隔离工程阶段可按评审意见进入收尾。**本轮不代表生产接入授权**，生产变更需单独评审与授权。
