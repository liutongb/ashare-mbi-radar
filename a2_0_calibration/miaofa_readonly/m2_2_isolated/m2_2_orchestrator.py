# -*- coding: utf-8 -*-
"""M2.2 隔离编排器：在 M2.1 框架上补齐进程锁/临时文件归属判断，并接入真实模块。

本文件只在隔离目录使用；M2.1 归档文件未改动。
"""
from __future__ import annotations

import errno
import json
import os
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
M21 = os.path.dirname(HERE) + "/m2_1_isolated"
if M21 not in sys.path:
    sys.path.insert(0, M21)
import close_pipeline_industry as CPI

import real_module_adapters as AD

LOCK_NAME = ".industry_stage.lock"
OWNER_NAME = ".industry_stage.owner.json"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError as e:
        return e.errno == errno.EPERM


def _acquire_stage_lock(cache_dir: str):
    """OS 文件锁 + owner 标记；拿不到立即返回 False，不破坏其他进程。"""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, LOCK_NAME)
    fh = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None, None
    owner = {"pid": os.getpid(), "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "owner": "close_pipeline_industry"}
    with open(os.path.join(cache_dir, OWNER_NAME), "w", encoding="utf-8") as f:
        json.dump(owner, f, ensure_ascii=False)
    return fh, owner


def _release_stage_lock(cache_dir: str, fh):
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()
        try:
            os.remove(os.path.join(cache_dir, OWNER_NAME))
        except OSError:
            pass


def safe_cleanup_orphan_tmp(cache_dir: str, journal_fn=None) -> list:
    """只清理「PID 已死 + 无活跃 stage owner」的孤儿 .tmp，绝不误删在写文件。"""
    removed, skipped = [], []
    if not os.path.isdir(cache_dir):
        return removed
    owner_path = os.path.join(cache_dir, OWNER_NAME)
    has_active_owner = os.path.exists(owner_path)
    for name in sorted(os.listdir(cache_dir)):
        if ".json.tmp." not in name:
            continue
        p = os.path.join(cache_dir, name)
        try:
            pid = int(name.rsplit(".", 1)[-1])
        except ValueError:
            skipped.append({"file": name, "reason": "pid_unparsable"})
            continue
        if pid == os.getpid() or _pid_alive(pid) or has_active_owner:
            skipped.append({"file": name, "reason": "active_owner_or_pid_alive", "pid": pid})
            continue
        try:
            os.remove(p)
            removed.append({"file": name, "pid": pid})
            if journal_fn:
                journal_fn({"event": "orphan_tmp_removed", "file": name, "pid": pid})
        except OSError:
            skipped.append({"file": name, "reason": "remove_failed"})
    return removed


def run_industry_stages_v2(planned_date: str, cache_dir: str, builders: dict,
                           *, force=False, clock_fn=None, journal_path=None,
                           fingerprint_fn=None, max_age_s=None,
                           log_fn=None, stage_guard=None) -> dict:
    """M2.2 真实模块集成执行器；单模块失败只 WARN，core_pipeline_blocked 恒 False。"""
    planned_date = str(planned_date)
    clock_fn = clock_fn or time.time
    log_fn = log_fn or (lambda s: None)
    t0 = clock_fn()
    os.makedirs(cache_dir, exist_ok=True)
    fingerprint_fn = fingerprint_fn or AD.real_fingerprint_fn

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
        orphans = safe_cleanup_orphan_tmp(cache_dir, _journal)
        _journal({"event": "run_start", "planned_trade_date": planned_date,
                  "force": bool(force), "lock_owner_pid": owner["pid"],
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
                "persisted_by_module": False,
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
                else:
                    builder = builders.get(mod)
                    if builder is None:
                        raise ValueError("未注入 %s 的真实重建器" % mod)
                    ret = builder(planned_date, context)
                    if isinstance(ret, tuple):
                        payload, meta = ret
                    else:
                        payload, meta = ret, {}
                    if not isinstance(payload, dict):
                        raise TypeError("builder(%s) 必须返回 dict" % mod)
                    if payload.get("ok") is False:
                        raise RuntimeError(str(payload.get("error") or "builder 返回 ok=False"))
                    if not meta.get("persist", True):
                        # 真实模块已原子写自己的缓存；编排器避免双写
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
            "stage_lock_owner_pid": owner["pid"],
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
        _release_stage_lock(cache_dir, fh)
