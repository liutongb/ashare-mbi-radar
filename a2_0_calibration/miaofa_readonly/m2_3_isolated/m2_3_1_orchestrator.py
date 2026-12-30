# -*- coding: utf-8 -*-
"""M2.3.1 隔离编排器：仅修复 M2.3 独立验收发现的两个 P2 锁恢复缺陷。

缺陷 A（崩溃 owner 恢复竞争窗口）：
    M2.3 `_owner_active()` 先释放探测 OS 锁，再无条件 os.remove(owner)，
    新进程可能在窗口内接管并写入新 token，导致新 owner 被误删。
    修正：整个「读 owner → 复核 PID+token → 删除 → 清理孤儿 .tmp」必须在
    持有 OS 锁的同一临界区内完成；删除前再次核对 PID+token，且使用
    os.replace 隔离旧 owner，绝不先释放保护锁再无条件删除。

缺陷 B（正常编排入口跳过孤儿 .tmp 清理）：
    M2.3 `run_industry_stages_v3()` 先 `_acquire_stage_lock()` 写入自身 owner，
    再调用 `safe_cleanup_orphan_tmp()`，该函数把当前进程识别为活跃 owner，
    于是 has_active_owner=True 跳过所有清理。
    修正：编排器持锁期间改用 `_cleanup_under_held_lock()`，显式区分
    「本编排器自己的 owner」与「其他进程 owner」，在已持有的 OS 锁保护下
    清理死 PID 的孤儿 .tmp；活 PID 的 .tmp 一律保留；发现非自身 owner 立即停止清理。

本文件仅位于隔离目录，复用 M2.3 已通过验收的指纹/只读校验与正常 owner 交接实现；
不修改妙法生产代码、缓存、锁或服务，不连接真实 TQ。
"""
from __future__ import annotations

import json
import os
import time

import m2_3_orchestrator as O3
import close_pipeline_industry as CPI

LOCK_NAME = O3.LOCK_NAME
OWNER_NAME = O3.OWNER_NAME
LOCK_PATH_NAME = LOCK_NAME

_pid_alive = O3._pid_alive
_os_lock_acquire = O3._os_lock_acquire
_os_lock_release = O3._os_lock_release
_atomic_write_owner = O3._atomic_write_owner
_read_owner = O3._read_owner
_acquire_stage_lock = O3._acquire_stage_lock
_release_stage_lock = O3._release_stage_lock
real_fingerprint_fn_v3 = O3.real_fingerprint_fn_v3
RO_AUDIT = O3.RO_AUDIT


def _same_owner(a: dict, b: dict) -> bool:
    return (isinstance(a, dict) and isinstance(b, dict)
            and a.get("pid") == b.get("pid")
            and a.get("token") == b.get("token")
            and a.get("token") is not None)


def _remove_owner_if_matches(cache_dir: str, pid: int, token: str) -> bool:
    """在已持有 OS 锁的临界区内，按 PID+token 条件原子移除 owner。

    先再次读取并核对 PID+token；用 os.replace 将旧 owner 原子移出规范路径，
    再删除隔离副本。若核对失败或新 owner 已出现，绝不触碰规范路径。
    """
    cur = _read_owner(cache_dir)
    if not _same_owner(cur, {"pid": pid, "token": token}):
        return False
    p = os.path.join(cache_dir, OWNER_NAME)
    q = "%s.recovering.%s" % (p, token)
    try:
        os.replace(p, q)
    except OSError:
        return False
    try:
        # 原子移出后，规范路径若出现新 owner，说明有并发接管，保留新 owner
        if _read_owner(cache_dir) is not None:
            return False
        os.remove(q)
        return True
    except OSError:
        return False


def _recover_stale_owner_under_lock(cache_dir: str, journal_fn=None) -> dict:
    """调用方必须已持有 OS stage 锁。返回 status ∈ {clean, active, recovered}。"""
    owner = _read_owner(cache_dir)
    if owner is None:
        return {"status": "clean", "recovered": None}
    pid, token = owner.get("pid"), owner.get("token")
    if pid == os.getpid() or _pid_alive(pid):
        return {"status": "active", "owner": owner, "recovered": None}
    # 删除前再次核对 PID+token，防止删除另一进程刚写入的新 owner
    if _remove_owner_if_matches(cache_dir, pid, token):
        ev = {"event": "stale_owner_recovered", "pid": pid, "token": token}
        if journal_fn:
            journal_fn(ev)
        return {"status": "recovered", "recovered": ev}
    return {"status": "active", "owner": _read_owner(cache_dir), "recovered": None}


def _cleanup_orphans_under_lock(cache_dir: str, journal_fn=None) -> list:
    """调用方必须已持有 OS stage 锁，且已确认无其他活跃 owner。"""
    removed = []
    if not os.path.isdir(cache_dir):
        return removed
    for name in sorted(os.listdir(cache_dir)):
        if ".json.tmp." not in name:
            continue
        p = os.path.join(cache_dir, name)
        try:
            pid = int(name.rsplit(".", 1)[-1])
        except ValueError:
            continue
        if pid == os.getpid() or _pid_alive(pid):
            continue
        try:
            os.remove(p)
            removed.append({"file": name, "pid": pid})
            if journal_fn:
                journal_fn({"event": "orphan_tmp_removed", "file": name, "pid": pid})
        except OSError:
            pass
    return removed


def _recover_stale_owner(cache_dir: str, journal_fn=None) -> dict:
    """在 OS 锁保护范围内完成崩溃 owner 恢复；绝不先释放保护锁再删除 owner。"""
    probe = _os_lock_acquire(os.path.join(cache_dir, LOCK_NAME))
    if probe is None:
        return {"status": "locked", "recovered": None,
                "reason": "另一进程持有 stage 锁，停止恢复与清理"}
    try:
        return _recover_stale_owner_under_lock(cache_dir, journal_fn)
    finally:
        _os_lock_release(probe)


def _owner_active(cache_dir: str, journal_fn=None) -> bool:
    """owner 是否存在活跃持有者；锁被占用或活跃 owner 返回 True，恢复/clean 返回 False。"""
    return _recover_stale_owner(cache_dir, journal_fn)["status"] in ("active", "locked")


def _cleanup_orphans_locked(cache_dir: str, *, current_owner=None, journal_fn=None) -> dict:
    """独立入口：在 OS 锁保护下完成 stale owner 恢复 + 孤儿 .tmp 清理。"""
    probe = _os_lock_acquire(os.path.join(cache_dir, LOCK_NAME))
    if probe is None:
        return {"status": "locked", "removed": [],
                "recovered": None, "reason": "另一进程持有 stage 锁，停止恢复与清理"}
    try:
        owner = _read_owner(cache_dir)
        recovered = None
        if owner is not None and not _same_owner(owner, current_owner):
            res = _recover_stale_owner_under_lock(cache_dir, journal_fn)
            if res["status"] == "active":
                return {"status": "active_owner", "removed": [],
                        "recovered": None, "owner": res["owner"]}
            recovered = res["recovered"]
        removed = _cleanup_orphans_under_lock(cache_dir, journal_fn)
        return {"status": "cleaned", "removed": removed, "recovered": recovered}
    finally:
        _os_lock_release(probe)


def safe_cleanup_orphan_tmp(cache_dir: str, journal_fn=None) -> list:
    """对外兼容接口：锁保护下恢复 stale owner 并清理死 PID 孤儿 .tmp。"""
    return _cleanup_orphans_locked(cache_dir, journal_fn=journal_fn)["removed"]


def _cleanup_under_held_lock(cache_dir: str, current_owner: dict, journal_fn=None) -> dict:
    """编排器已持有 OS 锁与自身 owner 时使用；区分自身 owner 与外来 owner。"""
    owner = _read_owner(cache_dir)
    if owner is not None and not _same_owner(owner, current_owner):
        return {"status": "foreign_owner", "removed": [], "owner": owner,
                "reason": "发现非本编排器 owner，停止清理"}
    return {"status": "cleaned",
            "removed": _cleanup_orphans_under_lock(cache_dir, journal_fn),
            "recovered": None}


def run_industry_stages_v3_1(planned_date: str, cache_dir: str, builders: dict,
                             *, force=False, clock_fn=None, journal_path=None,
                             fingerprint_fn=None, max_age_s=None,
                             log_fn=None, stage_guard=None) -> dict:
    """与 M2.3 run_industry_stages_v3 行为一致，仅修复持锁期间的孤儿清理调用。"""
    planned_date = str(planned_date)
    clock_fn = clock_fn or time.time
    log_fn = log_fn or (lambda s: None)
    t0 = clock_fn()
    os.makedirs(cache_dir, exist_ok=True)
    fingerprint_fn = fingerprint_fn or real_fingerprint_fn_v3

    def _journal(ev: dict):
        if not journal_path:
            return
        ev = dict(ev)
        ev["ts"] = CPI._now_str(clock_fn)
        with open(journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    fh, owner = _acquire_stage_lock(cache_dir)
    if fh is None:
        return {"ok": False, "core_pipeline_blocked": False,
                "error": "stage_lock_busy", "stages": [],
                "planned_trade_date": planned_date,
                "reason": "另一进程持有行业阶段锁，本轮跳过；核心扫描闭环不受影响"}
    try:
        cleanup = _cleanup_under_held_lock(cache_dir, owner, _journal)
        orphans = cleanup["removed"]
        _journal({"event": "run_start", "planned_trade_date": planned_date,
                  "force": bool(force), "lock_owner_pid": owner["pid"],
                  "lock_owner_token": owner["token"],
                  "cleanup_status": cleanup["status"],
                  "orphan_tmp_removed": orphans})
        stages = []
        context = {"planned_trade_date": planned_date, "cache_dir": cache_dir,
                   "previous": {}, "alignment": None}
        for i, mod in enumerate(CPI.MODULES):
            path = os.path.join(cache_dir, CPI.CACHE_FILES[mod])
            start_t, started = clock_fn(), CPI._now_str(clock_fn)
            rec = {
                "module": mod, "stage_index": i + 1,
                "planned_trade_date": planned_date, "actual_data_date": None,
                "started_at": started, "ended_at": None, "elapsed_s": 0.0,
                "result": "skipped", "status": "WARN",
                "cache_file": os.path.basename(path), "cache_sha256": "",
                "data_sha256": "", "error": None,
                "native_entry": None, "native_fingerprint_ok": None,
                "persisted_by_module": False, "native_reuse_check": None,
            }
            _journal({"event": "stage_start", "module": mod, "started_at": started})
            try:
                if stage_guard is not None:
                    stage_guard(mod, i + 1)
                ttl = (max_age_s or {}).get(mod)
                valid = (not force) and CPI._cache_valid(
                    mod, path, planned_date, clock_fn=clock_fn,
                    fingerprint_fn=fingerprint_fn, max_age_s=ttl)
                if valid:
                    payload = CPI._read_cache(path)
                    rec["result"] = "reused"
                    rec["status"] = "SUCCESS"
                    rec["native_fingerprint_ok"] = True
                    rec["native_reuse_check"] = ("load_readonly()" if
                                                 mod == "industry_leadership"
                                                 else "module_native_fingerprint")
                else:
                    builder = builders.get(mod)
                    if builder is None:
                        raise ValueError("未注入 %s 的真实重建器" % mod)
                    ret = builder(planned_date, context)
                    payload, meta = ret if isinstance(ret, tuple) else (ret, {})
                    if not isinstance(payload, dict):
                        raise TypeError("builder(%s) 必须返回 dict" % mod)
                    if payload.get("ok") is False:
                        raise RuntimeError(str(payload.get("error") or "builder 返回 ok=False"))
                    if not meta.get("persist", True):
                        rec["persisted_by_module"] = True
                    else:
                        CPI._atomic_write_json(path, payload)
                    rec["result"] = "built"
                    rec["status"] = "SUCCESS"
                    rec["native_entry"] = meta.get("entry")
                    rec["native_fingerprint_ok"] = meta.get("native_fingerprint_ok")
                rec["actual_data_date"] = (str(payload.get(CPI.DATE_KEYS[mod]))
                                           if payload.get(CPI.DATE_KEYS[mod]) is not None else None)
                rec["cache_sha256"] = CPI.sha256_file(path)
                rec["data_sha256"] = CPI.canonical_data_sha(payload)
                if rec["status"] == "SUCCESS":
                    context["previous"][mod] = payload
            except BaseException as e:
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                rec["status"] = "WARN"
                rec["error"] = "%s: %s" % (type(e).__name__, e)
                old = CPI._read_cache(path)
                if isinstance(old, dict) and old.get(CPI.DATE_KEYS[mod]) is not None:
                    rec["actual_data_date"] = str(old.get(CPI.DATE_KEYS[mod]))
                    rec["cache_sha256"] = CPI.sha256_file(path)
                    rec["data_sha256"] = CPI.canonical_data_sha(old)
                log_fn("stage=%s status=WARN error=%s" % (mod, rec["error"]))
            rec["ended_at"] = CPI._now_str(clock_fn)
            rec["elapsed_s"] = round(max(0.0, clock_fn() - start_t), 6)
            stages.append(rec)
            _journal({"event": "stage_end", "module": mod, "status": rec["status"],
                      "result": rec["result"],
                      "actual_data_date": rec["actual_data_date"],
                      "cache_sha256": rec["cache_sha256"],
                      "native_fingerprint_ok": rec["native_fingerprint_ok"],
                      "native_reuse_check": rec["native_reuse_check"],
                      "error": rec["error"]})
            log_fn("stage=%s status=%s result=%s date=%s" %
                   (mod, rec["status"], rec["result"], rec["actual_data_date"] or "无"))

        asof = {s["module"]: s["actual_data_date"] for s in stages if s["status"] == "SUCCESS"}
        align = CPI.alignment_report(asof, planned_date)
        context["alignment"] = align
        out = {
            "ok": all(s["status"] == "SUCCESS" for s in stages),
            "planned_trade_date": planned_date,
            "core_pipeline_blocked": False,
            "stages": stages,
            "date_alignment": align,
            "orphan_tmp_removed": orphans,
            "cleanup_status": cleanup["status"],
            "stage_lock_owner_pid": owner["pid"],
            "stage_lock_owner_token": owner["token"],
            "started_at": CPI._now_str(clock_fn),
            "ended_at": CPI._now_str(clock_fn),
            "elapsed_s": round(max(0.0, clock_fn() - t0), 6),
            "reason": ("四模块真实构建全部对齐 %s" % planned_date if align["aligned"]
                       else "四模块存在失败或日期不一致，仅告警，不阻断扫描闭环，不下综合结论"),
        }
        _journal({"event": "run_end", "ok": out["ok"], "status": align["status"],
                  "composite_conclusion_allowed": align["composite_conclusion_allowed"]})
        return out
    finally:
        _release_stage_lock(cache_dir, fh, owner)
