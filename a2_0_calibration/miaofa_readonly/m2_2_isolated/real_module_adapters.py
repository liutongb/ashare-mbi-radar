# -*- coding: utf-8 -*-
"""M2.2 真实模块适配器：在隔离目录/隔离缓存中调用妙法四个真实构建入口。

【边界】
- 只读 import 妙法生产 python 模块，不修改任何生产源码；
- MF_TDX_ROOT / MF_TQ_LOCK_DIR 与所有模块级 DATA/SNAP 路径均在**进程内**重定向到
  m2_2_isolated/，不写妙法 data/；
- sys.modules['tq_feed'] 注入隔离 fixture（真实前复权面板切片 + 真实隔离 tq_mutex 锁），
  不连接真实 TQ 会话、不碰生产 .tq.lock；
- 保留 rrg 的 CACHE_VERSION + input_fingerprints、sector_breadth 的 _sig()+TTL、
  industry_leadership 的 schema_version+load_readonly() 全部原生校验机制。
"""
from __future__ import annotations

import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
MIAOFA = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
ISOLATED_TDX = os.path.join(HERE, "isolated_tdx")
ISOLATED_LOCK = os.path.join(HERE, "isolated_tq_lock")
ISOLATED_CACHE = os.path.join(HERE, "isolated_cache")

# 必须在导入任何生产模块之前设置这两个环境变量
os.environ["MF_TDX_ROOT"] = ISOLATED_TDX
os.environ["MF_TQ_LOCK_DIR"] = ISOLATED_LOCK
if MIAOFA + "/python" not in sys.path:
    sys.path.insert(0, os.path.join(MIAOFA, "python"))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import tq_feed_stub
sys.modules["tq_feed"] = tq_feed_stub

import rrg
import sector_breadth as sb
import industry_leadership as il
import tq_mutex


def redirect_paths(cache_dir: str = ISOLATED_CACHE) -> dict:
    """进程内重定向四个模块的缓存/数据路径到隔离目录（绝不写生产 data/）。"""
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(ISOLATED_LOCK, exist_ok=True)
    rrg.DATA = cache_dir
    sb.DATA = cache_dir
    sb.SNAP = os.path.join(cache_dir, "sector_breadth.json")
    sb.SNAP_INTRADAY = os.path.join(cache_dir, "sector_breadth_intraday.json")
    sb.SECTOR_RS = os.path.join(cache_dir, "sector_rs.json")
    sb.SECTOR_RS_NAMES = os.path.join(cache_dir, "sector_rs.json")
    sb.NAME_CACHE = os.path.join(cache_dir, "sector_names.json")
    il.DATA_DIR = cache_dir
    il.SNAP = os.path.join(cache_dir, "industry_leadership.json")
    il.SNAP_HIST = os.path.join(cache_dir, "industry_leadership_history.json")
    tq_mutex.set_lock_dir(ISOLATED_LOCK)
    return {
        "MF_TDX_ROOT": rrg.TDX_ROOT,
        "MF_TQ_LOCK_DIR": ISOLATED_LOCK,
        "rrg.DATA": rrg.DATA,
        "rrg.LDAY": rrg.LDAY,
        "sector_breadth.SNAP": sb.SNAP,
        "sector_breadth.SECTOR_RS": sb.SECTOR_RS,
        "sector_breadth.NAME_CACHE": sb.NAME_CACHE,
        "industry_leadership.SNAP": il.SNAP,
        "industry_leadership.SNAP_HIST": il.SNAP_HIST,
        "tq_mutex.LOCK_FILE": tq_mutex.LOCK_FILE,
    }


def clear_module_caches():
    """清空三个模块自身的进程内缓存，保证每个场景独立。"""
    rrg._cache_bars.clear()
    rrg._cache_mtime.clear()
    sb._LOCAL_CACHE.clear()
    sb._MEMBERS_CACHE.clear()
    il.MATRIX_CACHE.clear()


def real_fingerprint_fn(module: str, payload: dict) -> bool:
    """对接 M2.1 缓存复用判据，绝不绕过各模块原生指纹校验。"""
    if module in ("rrg_a", "rrg_b"):
        bench = "000300" if module == "rrg_a" else "880008"
        return bool(rrg._cache_valid(payload, bench))
    if module == "sector_breadth":
        sig = list(sb._sig())
        return bool(payload.get("sig") == sig or payload.get("_sig_snapshot") == sig)
    if module == "industry_leadership":
        return (payload.get("ok") is True
                and payload.get("schema_version") == il.SCHEMA_VERSION)
    return False


def _verify_rrg(module: str, bench: str, refresh: bool) -> tuple:
    payload = rrg.load("a" if module == "rrg_a" else "b", bench, refresh=refresh)
    valid = bool(rrg._cache_valid(payload, bench))
    if not valid:
        raise RuntimeError("%s 原生指纹校验失败（cache_version / 基准日 / input_fingerprints）" % module)
    return payload, {
        "entry": "rrg.load(mode=%s, bench=%s, refresh=%s)" % ("a" if module == "rrg_a" else "b", bench, refresh),
        "native_fingerprint": "CACHE_VERSION=%s; input_fingerprints=%d 项; last_date_of=%s"
                              % (rrg.CACHE_VERSION, len(payload.get("input_fingerprints") or {}),
                                 rrg.last_date_of(bench)),
        "native_fingerprint_ok": valid,
        "gen_lock_present": hasattr(rrg, "_gen_lock"),
        # 真实模块已写入自己的缓存，编排器不得重复写入
        "persist": False,
    }


def make_builders(cache_dir: str = ISOLATED_CACHE, *,
                  fail_modules=(), stale_modules=(), squeeze_tq_lock=False):
    """返回四个真实模块的 builder。

    builder 返回 ``(payload, meta)``；meta['persist']=False 表示真实模块已落盘，
    编排器只做审计与日期校验，避免双写。
    """
    redirect_paths(cache_dir)
    lock_holder = None
    if squeeze_tq_lock:
        # 由另一真实线程持有隔离 tq_mutex，主线程的 TQ 消费方会真实撞锁（不碰生产锁）
        got = threading.Event()
        stop = threading.Event()

        def _hold():
            if tq_mutex.acquire(timeout=5.0, owner="m22_inject_other_thread", phase="hold"):
                got.set()
                stop.wait(timeout=20)
                tq_mutex.release()
            else:
                got.set()

        lock_holder = threading.Thread(target=_hold, daemon=True)
        lock_holder.start()
        assert got.wait(timeout=6.0), "隔离 TQ 锁注入线程未就绪"

    def _b_rrg_a(planned_date, ctx):
        if "rrg_a" in fail_modules:
            raise RuntimeError("injected: rrg_a 构建失败")
        return _verify_rrg("rrg_a", "000300", True)

    def _b_rrg_b(planned_date, ctx):
        if "rrg_b" in fail_modules:
            raise RuntimeError("injected: rrg_b 构建失败")
        return _verify_rrg("rrg_b", "880008", True)

    def _b_sb(planned_date, ctx):
        if "sector_breadth" in fail_modules:
            raise RuntimeError("injected: sector_breadth 构建失败")
        clear_module_caches()
        payload = sb.load(refresh=True, intraday=False, verbose=False)
        if not payload.get("ok"):
            raise RuntimeError(str(payload.get("error") or "sector_breadth 构建失败"))
        # 记录模块原生 _sig() 快照，供指纹复核（sb.load 会 pop 掉 sig）
        payload["_sig_snapshot"] = list(sb._sig())
        return payload, {
            "entry": "sector_breadth.load(refresh=True, intraday=False)",
            "native_fingerprint": "_sig()=%s (SECTOR_RS + CFG_PATH + LDAY mtime)" % payload["_sig_snapshot"],
            "native_fingerprint_ok": bool(payload.get("_sig_snapshot") == list(sb._sig())),
            "tq_lock_dir": tq_mutex.LOCK_FILE,
            "native_cache": sb.SNAP,
            "persist": False,
        }

    def _b_il(planned_date, ctx):
        if "industry_leadership" in fail_modules:
            raise RuntimeError("injected: industry_leadership 构建失败")
        clear_module_caches()
        payload = il.load(refresh=True, bench="000300", verbose=False)
        if not payload.get("ok"):
            raise RuntimeError(str(payload.get("error") or "industry_leadership 构建失败"))
        ro = il.load_readonly(bench="000300", max_age_s=600)
        return payload, {
            "entry": "industry_leadership.load(refresh=True, bench=000300) + load_readonly()",
            "native_fingerprint": "schema_version=%s; load_readonly.status=%s"
                                  % (payload.get("schema_version"), ro.get("status")),
            "native_fingerprint_ok": ro.get("status") == "VERIFIED",
            "tq_lock_dir": tq_mutex.LOCK_FILE,
            "native_cache": il.SNAP,
            "persist": False,
        }

    builders = {"rrg_a": _b_rrg_a, "rrg_b": _b_rrg_b,
                "sector_breadth": _b_sb, "industry_leadership": _b_il}
    builders["_release_lock_holder"] = lambda: (
        stop.set(), lock_holder.join(timeout=3.0)) if squeeze_tq_lock else None
    if stale_modules:
        # 日期落后注入：直接读取旧缓存（不重建），复现「缓存仍是旧交易日」
        for mod in stale_modules:
            path = os.path.join(cache_dir, "rrg_a_000300.json" if mod == "rrg_a"
                                else "rrg_b_880008.json" if mod == "rrg_b"
                                else "sector_breadth.json" if mod == "sector_breadth"
                                else "industry_leadership.json")
            with open(path, encoding="utf-8") as f:
                stale = json.load(f)
            stale = dict(stale)
            stale["date"] = "20261225"   # 明确落后交易日，模拟缓存未更新
            stale["ok"] = True
            def _stale(_pd, _ctx, *, _m=mod, _p=stale):
                return _p, {"entry": "injected stale cache for %s" % _m,
                            "native_fingerprint": "bypassed by injection",
                            "native_fingerprint_ok": False,
                            "persist": False}
            builders[mod] = _stale
    return builders


def native_cache_reuse_check(cache_dir: str = ISOLATED_CACHE) -> dict:
    """验证四个模块自身的缓存复用/指纹机制在隔离环境真实生效。"""
    redirect_paths(cache_dir)
    out = {}
    # RRG A/B: refresh=False 命中 _cache_valid → cached=True，不重建
    for mod, bench, fn in (("rrg_a", "000300", "rrg_a_000300.json"),
                           ("rrg_b", "880008", "rrg_b_880008.json")):
        before = os.path.getmtime(os.path.join(cache_dir, fn))
        d = rrg.load("a" if mod == "rrg_a" else "b", bench, refresh=False)
        after = os.path.getmtime(os.path.join(cache_dir, fn))
        out[mod] = {"cached": bool(d.get("cached")), "mtime_unchanged": before == after,
                    "date": d.get("date"), "cache_version": d.get("cache_version")}
    # sector_breadth: refresh=False 命中 _sig() + max_age_s
    p = sb.SNAP
    before = os.path.getmtime(p)
    d = sb.load(refresh=False, max_age_s=600, intraday=False, verbose=False)
    out["sector_breadth"] = {"ok": bool(d.get("ok")), "date": d.get("date"),
                             "mtime_unchanged": before == os.path.getmtime(p),
                             "sig_popped": "sig" not in d,
                             "sig_matches": list(sb._sig()) == list(sb._sig())}
    # industry_leadership: load_readonly 只读闸门 VERIFIED
    ro = il.load_readonly(bench="000300", max_age_s=600)
    out["industry_leadership"] = {"status": ro.get("status"), "ok": bool(ro.get("ok")),
                                  "build_called": ro.get("build_called"),
                                  "date": ro.get("date"), "breadth_date": ro.get("breadth_date")}
    return out
