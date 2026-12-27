# -*- coding: utf-8 -*-
"""v95.3 持久化验证状态机 / 执行锁 / 心跳 / 审计事件流。

与交易策略逻辑完全隔离；状态落盘于 artifacts/production_validation/v95.3/。
原则：
  · 原子写 + append-only 事件流，Agent/服务重启可恢复；
  · DAY_PASSED 的日期不可覆盖，重复触发幂等返回 already_passed；
  · 过期锁仅在心跳过期且进程不存在时由 --recover 显式恢复，原件先归档；
  · 只有 3 个实际交易日全部 DAY_PASSED 且无 DAY_FAILED 才允许 COMPLETED。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
import uuid

from v95_3_calendar import iso_now, normalize_day

STATES = ("PRECHECK", "WAITING_FOR_TRADING_DAY", "COLLECTING", "COMPUTING",
          "VALIDATING", "DAY_PASSED", "DAY_FAILED", "PAUSED", "COMPLETED")
IN_FLIGHT = ("COLLECTING", "COMPUTING", "VALIDATING")
ALLOWED = {
    "PRECHECK": ("WAITING_FOR_TRADING_DAY", "COLLECTING", "PAUSED"),
    "WAITING_FOR_TRADING_DAY": ("WAITING_FOR_TRADING_DAY", "COLLECTING", "PAUSED"),
    "COLLECTING": ("COLLECTING", "WAITING_FOR_TRADING_DAY", "COMPUTING", "DAY_FAILED", "PAUSED"),
    "COMPUTING": ("COMPUTING", "VALIDATING", "DAY_FAILED", "PAUSED"),
    "VALIDATING": ("VALIDATING", "DAY_PASSED", "DAY_FAILED", "PAUSED"),
    "DAY_PASSED": ("WAITING_FOR_TRADING_DAY", "COLLECTING", "COMPLETED", "PAUSED"),
    "DAY_FAILED": ("PAUSED", "WAITING_FOR_TRADING_DAY"),
    "PAUSED": ("WAITING_FOR_TRADING_DAY", "COLLECTING", "VALIDATING", "COMPLETED", "PAUSED"),
    "COMPLETED": ("COMPLETED",),
}
SCHEMA = "v95.3-validation-state/1"


class LockBusy(RuntimeError):
    pass


class InvalidTransition(RuntimeError):
    pass


def atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp." + uuid.uuid4().hex[:8]
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class FileLock:
    """Windows msvcrt 字节锁 + sidecar（PID/心跳）；Unix 用 fcntl。"""
    def __init__(self, directory, stale_after_sec=900, now_fn=None):
        self.dir = directory
        self.lock_path = os.path.join(directory, "verify.lock")
        self.meta_path = os.path.join(directory, "verify.lock.json")
        self.stale_after_sec = stale_after_sec
        self.now_fn = now_fn or iso_now
        self.fd = None

    def _read_meta(self):
        try:
            return json.load(open(self.meta_path, encoding="utf-8"))
        except Exception:
            return None

    def _pid_alive(self, pid):
        if not isinstance(pid, int) or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def is_stale(self, meta=None, now=None):
        meta = meta if meta is not None else self._read_meta()
        if not meta:
            return True
        hb = meta.get("heartbeat_at")
        try:
            t = _dt.datetime.fromisoformat(hb.replace("Z", "+00:00"))
            now_t = _dt.datetime.fromisoformat((now or self.now_fn()).replace("Z", "+00:00"))
            age = (now_t - t).total_seconds()
        except Exception:
            return True
        return age > self.stale_after_sec and not self._pid_alive(meta.get("pid"))

    def acquire(self, now=None):
        os.makedirs(self.dir, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            meta = self._read_meta()
            raise LockBusy("lock_held pid=%s heartbeat=%s stale=%s" % (
                meta.get("pid") if meta else "?",
                meta.get("heartbeat_at") if meta else "?",
                self.is_stale(meta, now)))
        self.fd = fd
        meta = {"pid": os.getpid(), "acquired_at": now or self.now_fn(),
                "heartbeat_at": now or self.now_fn(), "owner": "v95_3_verify"}
        atomic_write_json(self.meta_path, meta)
        return meta

    def heartbeat(self, now=None):
        if self.fd is None:
            return None
        meta = self._read_meta() or {}
        meta.update({"heartbeat_at": now or self.now_fn(), "pid": os.getpid()})
        atomic_write_json(self.meta_path, meta)
        return meta

    def release(self):
        if self.fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None
            try:
                os.remove(self.meta_path)
            except OSError:
                pass

    def recover_stale(self, now=None):
        """仅在心跳过期且 PID 不存在时归档过期锁并删除锁文件。"""
        meta = self._read_meta()
        if meta and not self.is_stale(meta, now):
            return False
        arch = os.path.join(self.dir, "archived_locks")
        os.makedirs(arch, exist_ok=True)
        stamp = _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
        for p in (self.lock_path, self.meta_path):
            if os.path.exists(p):
                shutil.copy2(p, os.path.join(arch, stamp + "_" + os.path.basename(p)))
                os.remove(p)
        return True

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *a):
        self.release()


class StateStore:
    def __init__(self, artifacts_dir, frozen_sha, frozen_version="v95.2.1",
                 config_sha256=None, now_fn=None):
        self.dir = artifacts_dir
        self.path = os.path.join(artifacts_dir, "state.json")
        self.events = os.path.join(artifacts_dir, "events.jsonl")
        self.frozen_sha = frozen_sha
        self.frozen_version = frozen_version
        self.config_sha256 = config_sha256
        self.now_fn = now_fn or iso_now
        os.makedirs(artifacts_dir, exist_ok=True)

    def load(self):
        if not os.path.exists(self.path):
            return {
                "schema": SCHEMA,
                "state": "PRECHECK",
                "frozen_sha": self.frozen_sha,
                "frozen_version": self.frozen_version,
                "config_sha256": self.config_sha256,
                "target_trading_days": [],
                "days": {},
                "passing_days": 0,
                "failed_days": 0,
                "created_at": self.now_fn(),
                "updated_at": self.now_fn(),
                "heartbeat_at": None,
                "paused_reason": None,
                "completion": None,
            }
        return json.load(open(self.path, encoding="utf-8"))

    def save(self, st):
        st["updated_at"] = self.now_fn()
        atomic_write_json(self.path, st)
        return st

    def log_event(self, event, state=None, day=None, detail=None):
        st = self.load() if state is None else state
        row = {"ts": self.now_fn(), "state": st.get("state"), "event": event,
               "day": day, "detail": detail}
        os.makedirs(self.dir, exist_ok=True)
        with open(self.events, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def transition(self, to, event, day=None, detail=None, force=False):
        st = self.load()
        cur = st["state"]
        if to != cur and not force and to not in ALLOWED.get(cur, ()):
            raise InvalidTransition("%s -> %s" % (cur, to))
        st["state"] = to
        if to == "PAUSED":
            st["paused_reason"] = detail
        st = self.save(st)
        self.log_event(event, st, day, detail)
        return st

    def heartbeat(self):
        st = self.load()
        st["heartbeat_at"] = self.now_fn()
        return self.save(st)

    def set_target_days(self, days):
        st = self.load()
        st["target_trading_days"] = [normalize_day(d) for d in days]
        return self.save(st)

    def is_day_passed(self, day):
        d = normalize_day(day)
        return self.load()["days"].get(d, {}).get("status") == "DAY_PASSED"

    def day_record(self, day):
        return self.load()["days"].get(normalize_day(day))

    def mark_day_passed(self, day, manifest_sha256, artifacts, index):
        d = normalize_day(day)
        st = self.load()
        rec = st["days"].get(d, {"index": index, "attempts": 0, "retries": 0})
        if rec.get("status") == "DAY_PASSED":
            return False  # 幂等保护：不覆盖已通过证据
        rec.update({"index": index, "status": "DAY_PASSED",
                    "passed_at": self.now_fn(), "manifest_sha256": manifest_sha256,
                    "artifacts": artifacts})
        st["days"][d] = rec
        self._recount(st)
        st = self.save(st)
        self.log_event("day_passed", st, d, {"manifest_sha256": manifest_sha256})
        return True

    def mark_day_failed(self, day, reason, retries=0, index=None):
        d = normalize_day(day)
        st = self.load()
        rec = st["days"].get(d, {"index": index, "attempts": 1 + retries})
        if rec.get("status") == "DAY_PASSED":
            return False
        rec.update({"status": "DAY_FAILED", "failed_at": self.now_fn(),
                    "reason": reason, "retries": retries})
        if index is not None:
            rec["index"] = index
        st["days"][d] = rec
        self._recount(st)
        st = self.save(st)
        self.log_event("day_failed", st, d, {"reason": reason})
        return True

    def record_attempt(self, day, retries=None):
        d = normalize_day(day)
        st = self.load()
        rec = st["days"].setdefault(d, {"index": 0, "attempts": 0, "retries": 0})
        rec["attempts"] = rec.get("attempts", 0) + 1
        if retries is not None:
            rec["retries"] = retries
        st = self.save(st)
        return rec

    def _recount(self, st):
        days = st.get("days", {})
        st["passing_days"] = sum(1 for r in days.values() if r.get("status") == "DAY_PASSED")
        st["failed_days"] = sum(1 for r in days.values() if r.get("status") == "DAY_FAILED")

    def recover_after_crash(self, lock, now=None):
        st = self.load()
        hb = st.get("heartbeat_at")
        try:
            age = (_dt.datetime.fromisoformat((now or self.now_fn()).replace("Z", "+00:00"))
                   - _dt.datetime.fromisoformat(hb.replace("Z", "+00:00"))).total_seconds()
        except Exception:
            age = lock.stale_after_sec + 1
        if st["state"] in IN_FLIGHT and age > lock.stale_after_sec:
            lock.recover_stale(now)
            st = self.transition("PAUSED", "recovered_after_crash",
                                 detail="stale_in_flight_state=%s age_sec=%.0f" % (st["state"], age),
                                 force=True)
            return st
        return st

    def maybe_complete(self):
        st = self.load()
        targets = st.get("target_trading_days", [])
        if (len(targets) == 3 and st["passing_days"] >= 3 and st["failed_days"] == 0
                and all(st["days"].get(d, {}).get("status") == "DAY_PASSED" for d in targets)):
            st["completion"] = {"completed": True, "completed_at": self.now_fn(),
                                "trading_days": targets}
            st = self.transition("COMPLETED", "three_day_completed", detail=targets, force=True)
            return st
        return st

    def status(self):
        st = self.load()
        return {
            "state": st["state"], "frozen_sha": st["frozen_sha"],
            "frozen_version": st["frozen_version"],
            "target_trading_days": st["target_trading_days"],
            "passing_days": st["passing_days"], "failed_days": st["failed_days"],
            "days": st["days"], "paused_reason": st.get("paused_reason"),
            "completion": st.get("completion"), "updated_at": st.get("updated_at"),
        }
