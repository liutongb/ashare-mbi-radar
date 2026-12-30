# -*- coding: utf-8 -*-
"""M2.3 隔离编排器：在 M2.2 真实模块集成基础上收口两个 P2 可靠性细节。

1. stage lock owner 交接竞态：owner 带唯一 token 且原子写；释放时必须在 OS 锁
   仍由本进程持有期间核对 token+pid，匹配才删 owner，避免删掉新进程刚写的标记。
2. 过期 owner 恢复：owner 的 pid 已死且 OS 锁可空闲获取时判定为崩溃残留，
   清理过期 owner 后再清理孤儿 .tmp；活 pid 的 .tmp 仍一律保留。
3. industry_leadership 缓存复用：不再只查 ok + schema_version，复用分支补齐
   il.load_readonly() 完整只读校验（VERIFIED / build_called=False）。

本文件只在隔离目录使用，不修改 M2.2 归档文件，不触碰妙法生产路径。
"""
from __future__ import annotations

import errno
import json
import os
import sys
import time
import uuid
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
M22 = os.path.dirname(HERE) + "/m2_2_isolated"
M21 = os.path.dirname(HERE) + "/m2_1_isolated"
for p in (M22, M21):
    if p not in sys.path:
        sys.path.insert(0, p)

import close_pipeline_industry as CPI
import real_module_adapters as AD

LOCK_NAME = ".industry_stage.lock"
OWNER_NAME = ".industry_stage.owner.json"
RO_AUDIT = []          # 记录 industry_leadership 复用分支的 load_readonly() 校验


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError as e:
        return e.errno == errno.EPERM


def _os_lock_acquire(path: str):
    """仅尝试获取 OS 文件锁，用于判定是否有活跃持锁进程。"""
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
        return None
    return fh


def _os_lock_release(fh) -> None:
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


def _atomic_write_owner(path: str, owner: dict) -> None:
    tmp = "%s.tmp.%d.%s" % (path, os.getpid(), owner["token"])
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(owner, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_owner(cache_dir: str):
    try:
        with open(os.path.join(cache_dir, OWNER_NAME), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _acquire_stage_lock(cache_dir: str):
    """OS 文件锁 + 带唯一 token 的原子 owner 标记；拿不到立即返回 (None, None)。"""
    os.makedirs(cache_dir, exist_ok=True)
    fh = _os_lock_acquire(os.path.join(cache_dir, LOCK_NAME))
    if fh is None:
        return None, None
    owner = {"pid": os.getpid(), "token": uuid.uuid4().hex,
             "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "owner": "close_pipeline_industry"}
    try:
        _atomic_write_owner(os.path.join(cache_dir, OWNER_NAME), owner)
    except BaseException:
        _os_lock_release(fh)
        raise
    return fh, owner


def _release_stage_lock(cache_dir: str, fh, owner: dict) -> None:
    """必须在 OS 锁仍由本进程持有期间，仅当 owner token+pid 仍属于本进程才清理。"""
    try:
        cur = _read_owner(cache_dir)
        if (isinstance(cur, dict) and isinstance(owner, dict)
                and cur.get("token") == owner.get("token")
                and cur.get("pid") == owner.get("pid")):
            try:
                os.remove(os.path.join(cache_dir, OWNER_NAME))
            except OSError:
                pass
    finally:
        _os_lock_release(fh)


def _owner_active(cache_dir: str, journal_fn=None) -> bool:
    """owner 文件是否存在活跃持有者；死 PID + 锁空闲 = 崩溃残留，可恢复。"""
    owner = _read_owner(cache_dir)
    if owner is None:
        return False
    pid = owner.get("pid")
    if pid == os.getpid() or _pid_alive(pid):
        return True
    probe = _os_lock_acquire(os.path.join(cache_dir, LOCK_NAME))
    if probe is None:
        # 另一进程已持有 OS 锁，视为活跃交接，不擅自删 owner
        return True
    _os_lock_release(probe)
    try:
        os.remove(os.path.join(cache_dir, OWNER_NAME))
        if journal_fn:
            journal_fn({"event": "stale_owner_recovered", "pid": pid,
                        "token": owner.get("token")})
    except OSError:
        pass
    return False


def safe_cleanup_orphan_tmp(cache_dir: str, journal_fn=None) -> list:
    """只清理「PID 已死 + 无活跃 stage owner」的孤儿 .tmp；支持崩溃残留 owner 恢复。"""
    removed = []
    if not os.path.isdir(cache_dir):
        return removed
    has_active_owner = _owner_active(cache_dir, journal_fn)
    for name in sorted(os.listdir(cache_dir)):
        if ".json.tmp." not in name:
            continue
        p = os.path.join(cache_dir, name)
        try:
            pid = int(name.rsplit(".", 1)[-1])
        except ValueError:
            continue
        if pid == os.getpid() or _pid_alive(pid) or has_active_owner:
            continue
        try:
            os.remove(p)
            removed.append({"file": name, "pid": pid})
            if journal_fn:
                journal_fn({"event": "orphan_tmp_removed", "file": name, "pid": pid})
        except OSError:
            pass
    return removed


def real_fingerprint_fn_v3(module: str, payload: dict) -> bool:
    """缓存复用前执行各模块原生校验；leadership 补齐 load_readonly() 完整只读闸门。"""
    if module in ("rrg_a", "rrg_b"):
        bench = "000300" if module == "rrg_a" else "880008"
        return bool(AD.rrg._cache_valid(payload, bench))
    if module == "sector_breadth":
        sig = list(AD.sb._sig())
        return bool(payload.get("sig") == sig or payload.get("_sig_snapshot") == sig)
    if module == "industry_leadership":
        if (payload.get("ok") is not True
                or payload.get("schema_version") != AD.il.SCHEMA_VERSION):
            RO_AUDIT.append({"status": "SKIPPED_BASIC", "build_called": False,
                             "reason": "ok/schema_version 基础检查未通过"})
            return False
        ro = AD.il.load_readonly(bench="000300", max_age_s=600)
        RO_AUDIT.append({"status": ro.get("status"), "ok": bool(ro.get("ok")),
                         "build_called": bool(ro.get("build_called")),
                         "error": ro.get("error")})
        return (ro.get("status") == "VERIFIED" and bool(ro.get("ok"))
                and ro.get("build_called") is False)
    return False


def run_industry_stages_v3(planned_date: str, cache_dir: str, builders: dict,
                           *, force=False, clock_fn=None, journal_path=None,
                           fingerprint_fn=None, max_age_s=None,
                           log_fn=None, stage_guard=None) -> dict:
    """在隔离 cache_dir 串行复用/重建四模块；单模块失败只 WARN，core_pipeline_blocked=False。"""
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
        orphans = safe_cleanup_orphan_tmp(cache_dir, _journal)
        _journal({"event": "run_start", "planned_trade_date": planned_date,
                  "force": bool(force), "lock_owner_pid": owner["pid"],
                  "lock_owner_token": owner["token"],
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
