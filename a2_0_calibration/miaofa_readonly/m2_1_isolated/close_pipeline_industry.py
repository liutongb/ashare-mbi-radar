# -*- coding: utf-8 -*-
"""M2.1 隔离实现：妙法收盘编排器四模块重建阶段 + 统一日期闸门。

【边界】本文件仅用于隔离测试与生产变更评审，**不修改、不导入并调用、不重启**
妙法生产代码 / 缓存 / 8899 服务。所有缓存读写都发生在注入的 ``cache_dir``
（默认指向本隔离目录的 sandbox），绝不指向妙法 ``data/``。

依赖关系（来自 M2 源码核查）：
  RRG A (000300, 本地 .day)  ─┐
  RRG B (880008, 本地 .day)  ─┼─ 无 TQ 锁；各自进程内 _gen_lock
  sector_breadth (TQ + .day) ─┤  TQ 前复权日线，按 800 只/批
  industry_leadership ────────┘  依赖 RRG A 结果 + TQ 260 日成分股矩阵

执行顺序：rrg_a → rrg_b → sector_breadth → industry_leadership，串行执行
（避免两个 TQ 消费方并发争抢 TQ 单例锁；rrg_a 必须先于 industry_leadership）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime

MODULES = ("rrg_a", "rrg_b", "sector_breadth", "industry_leadership")
CACHE_FILES = {
    "rrg_a": "rrg_a_000300.json",
    "rrg_b": "rrg_b_880008.json",
    "sector_breadth": "sector_breadth.json",
    "industry_leadership": "industry_leadership.json",
}
DATE_KEYS = {
    "rrg_a": "date",
    "rrg_b": "date",
    "sector_breadth": "date",
    "industry_leadership": "date",
}
# 生产 load() 的 TTL（秒）；rrg 模块按指纹校验，不使用 TTL
MAX_AGE_S = {"rrg_a": None, "rrg_b": None,
             "sector_breadth": 600, "industry_leadership": 600}
VOLATILE_KEYS = frozenset(("generated_at", "cached", "elapsed", "sig",
                           "started_at", "ended_at", "elapsed_s"))

PROD_ROOT = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
PROD_DATA = os.path.join(PROD_ROOT, "data")


def sha256_file(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def canonical_data_sha(payload: dict) -> str:
    """剔除易变时间戳后的数据内容 SHA，用于证明强制重建不改变数据语义。"""
    clean = {k: v for k, v in payload.items() if k not in VOLATILE_KEYS}
    blob = json.dumps(clean, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _now_str(clock_fn=None):
    t = (clock_fn or time.time)()
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write_json(path: str, payload: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _cleanup_orphan_tmp(cache_dir: str, journal_fn=None) -> int:
    """中途进程退出后清理遗留 .tmp.<pid>；不触碰任何正式缓存文件。"""
    n = 0
    if not os.path.isdir(cache_dir):
        return 0
    for name in sorted(os.listdir(cache_dir)):
        if ".json.tmp." in name:
            p = os.path.join(cache_dir, name)
            try:
                os.remove(p)
                n += 1
                if journal_fn:
                    journal_fn({"event": "orphan_tmp_removed", "file": name})
            except OSError:
                pass
    return n


def _read_cache(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _cache_valid(module: str, path: str, planned_date: str,
                 clock_fn=None, fingerprint_fn=None, max_age_s=None) -> bool:
    d = _read_cache(path)
    if not isinstance(d, dict) or d.get("ok") is not True:
        return False
    if str(d.get(DATE_KEYS[module]) or "") != str(planned_date):
        return False
    ttl = MAX_AGE_S[module] if max_age_s is None else max_age_s
    if ttl is not None:
        try:
            age = (clock_fn or time.time)() - os.path.getmtime(path)
        except OSError:
            return False
        if age > ttl:
            return False
    if fingerprint_fn is not None:
        try:
            if not fingerprint_fn(module, d):
                return False
        except Exception:
            return False
    return True


def alignment_report(module_asof: dict, planned_date: str) -> dict:
    """四模块统一日期检查：任何一个 != planned_date 即禁止跨模块综合结论。"""
    dates = {m: (str(module_asof.get(m)) if module_asof.get(m) else None)
             for m in MODULES}
    missing = [m for m in MODULES if dates[m] is None]
    stale = [m for m in MODULES if dates[m] is not None and dates[m] != str(planned_date)]
    aligned = not missing and not stale
    distinct = sorted(set(d for d in dates.values() if d))
    if aligned:
        banner = "四模块数据日均为 %s（RRG A / RRG B / 行业广度 / 行业领导力一致）" % planned_date
    else:
        banner = ("数据日不一致：计划交易日 %s；实际 %s；"
                  "禁止跨模块包装为同一交易日的综合结论"
                  % (planned_date, " / ".join("%s=%s" % (m, dates[m] or "无")
                                              for m in MODULES)))
    return {
        "planned_trade_date": str(planned_date),
        "module_asof": dates,
        "aligned": aligned,
        "aligned_with_plan": aligned,
        "missing": missing,
        "stale": stale,
        "distinct_dates": distinct,
        "composite_conclusion_allowed": aligned,
        "display_banner": banner,
        "status": "ALIGNED" if aligned else "MISALIGNED",
    }


def run_industry_stages(planned_date: str, cache_dir: str, builders: dict,
                        *, force=False, clock_fn=None, journal_path=None,
                        fingerprint_fn=None, max_age_s=None,
                        on_stage_start=None, log_fn=None) -> dict:
    """在隔离 cache_dir 中串行重建/复用四模块，单模块失败只告警不阻断。

    builders: {module: callable(planned_date, context) -> payload dict}
    on_stage_start: 可选钩子(module, stage_index)；用于测试「中途进程退出」。
    """
    planned_date = str(planned_date)
    clock_fn = clock_fn or time.time
    t0 = clock_fn()
    log_fn = log_fn or (lambda s: None)
    os.makedirs(cache_dir, exist_ok=True)

    def _journal(ev: dict):
        if not journal_path:
            return
        ev = dict(ev)
        ev["ts"] = _now_str(clock_fn)
        with open(journal_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    orphan = _cleanup_orphan_tmp(cache_dir, _journal)
    _journal({"event": "run_start", "planned_trade_date": planned_date,
              "force": bool(force), "orphan_tmp_removed": orphan})

    stages = []
    context = {"planned_trade_date": planned_date, "cache_dir": cache_dir,
               "previous": {}, "alignment": None}
    for i, mod in enumerate(MODULES):
        path = os.path.join(cache_dir, CACHE_FILES[mod])
        start_t = clock_fn()
        started = _now_str(clock_fn)
        rec = {
            "module": mod,
            "stage_index": i + 1,
            "planned_trade_date": planned_date,
            "actual_data_date": None,
            "started_at": started,
            "ended_at": None,
            "elapsed_s": 0.0,
            "result": "skipped",
            "status": "WARN",
            "cache_file": os.path.basename(path),
            "cache_sha256": "",
            "data_sha256": "",
            "error": None,
        }
        _journal({"event": "stage_start", "module": mod, "started_at": started})
        if on_stage_start is not None:
            on_stage_start(mod, i + 1)
        try:
            ttl = (max_age_s or {}).get(mod)
            valid = (not force) and _cache_valid(mod, path, planned_date,
                                                 clock_fn=clock_fn,
                                                 fingerprint_fn=fingerprint_fn,
                                                 max_age_s=ttl)
            if valid:
                payload = _read_cache(path)
                rec["result"] = "reused"
                rec["status"] = "SUCCESS"
            else:
                builder = builders.get(mod)
                if builder is None:
                    raise ValueError("未注入 %s 的重建器" % mod)
                payload = builder(planned_date, context)
                if not isinstance(payload, dict):
                    raise TypeError("builder(%s) 必须返回 dict" % mod)
                if payload.get("ok") is False:
                    raise RuntimeError(str(payload.get("error") or "builder 返回 ok=False"))
                _atomic_write_json(path, payload)
                rec["result"] = "built"
                rec["status"] = "SUCCESS"
            rec["actual_data_date"] = (str(payload.get(DATE_KEYS[mod]))
                                       if payload.get(DATE_KEYS[mod]) is not None else None)
            rec["cache_sha256"] = sha256_file(path)
            rec["data_sha256"] = canonical_data_sha(payload)
            if rec["status"] == "SUCCESS":
                context["previous"][mod] = payload
        except Exception as e:
            rec["status"] = "WARN"
            rec["error"] = "%s: %s" % (type(e).__name__, e)
            # 失败时仍记录现存缓存的实际数据日（不伪造、不删除旧缓存）
            old = _read_cache(path)
            if isinstance(old, dict) and old.get(DATE_KEYS[mod]) is not None:
                rec["actual_data_date"] = str(old.get(DATE_KEYS[mod]))
                rec["cache_sha256"] = sha256_file(path)
                rec["data_sha256"] = canonical_data_sha(old)
            log_fn("stage=%s status=WARN error=%s" % (mod, rec["error"]))
        rec["ended_at"] = _now_str(clock_fn)
        rec["elapsed_s"] = round(max(0.0, clock_fn() - start_t), 6)
        stages.append(rec)
        _journal({"event": "stage_end", "module": mod, "status": rec["status"],
                  "result": rec["result"],
                  "actual_data_date": rec["actual_data_date"],
                  "cache_sha256": rec["cache_sha256"], "error": rec["error"]})
        log_fn("stage=%s status=%s result=%s date=%s" %
               (mod, rec["status"], rec["result"], rec["actual_data_date"] or "无"))

    asof = {s["module"]: s["actual_data_date"] for s in stages if s["status"] == "SUCCESS"}
    align = alignment_report(asof, planned_date)
    context["alignment"] = align
    out = {
        "ok": all(s["status"] == "SUCCESS" for s in stages),
        "planned_trade_date": planned_date,
        "core_pipeline_blocked": False,
        "stages": stages,
        "date_alignment": align,
        "orphan_tmp_removed": orphan,
        "started_at": _now_str(clock_fn),
        "ended_at": _now_str(clock_fn),
        "elapsed_s": round(max(0.0, clock_fn() - t0), 6),
        "reason": ("四模块数据日全部对齐 %s" % planned_date if align["aligned"]
                   else "四模块存在失败或日期不一致，仅告警，不阻断扫描闭环，不下综合结论"),
    }
    _journal({"event": "run_end", "ok": out["ok"],
              "status": align["status"],
              "composite_conclusion_allowed": align["composite_conclusion_allowed"]})
    return out


def evaluate_display_consistency(backend_asof: dict, page_display_dates: dict,
                                 planned_date: str, scan_date: str,
                                 c3_declared_status: str = "VERIFIED") -> dict:
    """前端展示日期 vs 后台数据日期一致性闸门（与 web/c3_*.js fail-closed 语义一致）。

    page_display_dates: 页面各模块实际展示的数据日（如 RRG A/B 切换时的展示日）。
    c3_declared_status: C3 结论层给定的状态（VERIFIED/STALE/MISSING/INVALID）。
    只有「后台四模块全对齐计划日」「页面展示日与后台完全一致」「扫描日一致」
    「C3 状态为 VERIFIED」同时成立，才允许输出同一交易日的综合结论。
    """
    b = alignment_report(backend_asof, planned_date)
    bad_pages = []
    for mod in MODULES:
        shown = page_display_dates.get(mod)
        actual = b["module_asof"].get(mod)
        if shown is None or str(shown) != str(actual):
            bad_pages.append({"module": mod, "page_date": shown, "backend_date": actual})
    scan_ok = (scan_date is not None and str(scan_date) == str(planned_date))
    allowed = (b["aligned"] and not bad_pages and scan_ok
               and c3_declared_status == "VERIFIED")
    reasons = []
    if not b["aligned"]:
        reasons.append("后台四模块日期不一致：" + b["display_banner"])
    if bad_pages:
        reasons.append("页面展示日期与后台数据日期不符：" + json.dumps(
            bad_pages, ensure_ascii=False))
    if not scan_ok:
        reasons.append("扫描日 %s 与计划交易日 %s 不一致" % (scan_date, planned_date))
    if c3_declared_status != "VERIFIED":
        reasons.append("C3 结论层状态为 %s（非 VERIFIED）" % c3_declared_status)
    return {
        "status": "VERIFIED" if allowed else "STALE",
        "composite_conclusion_allowed": allowed,
        "backend_alignment": b,
        "page_backend_mismatches": bad_pages,
        "scan_date_consistent": scan_ok,
        "banner": ("数据日 %s 已对齐，允许展示综合结论" % planned_date
                   if allowed else
                   "数据日未验证 · " + "；".join(reasons) + " · 不下跨模块综合结论"),
    }


def inspect_production_state(data_dir=PROD_DATA) -> dict:
    """只读采集生产四个缓存的日期与 SHA（供评审取证，不写任何文件）。"""
    out = {"data_dir": data_dir, "modules": {}}
    for mod, fname in CACHE_FILES.items():
        p = os.path.join(data_dir, fname)
        d = _read_cache(p)
        out["modules"][mod] = {
            "file": fname,
            "exists": os.path.exists(p),
            "date": (str(d.get(DATE_KEYS[mod])) if isinstance(d, dict)
                     and d.get(DATE_KEYS[mod]) is not None else None),
            "ok": bool(isinstance(d, dict) and d.get("ok")),
            "sha256": sha256_file(p),
            "mtime": (datetime.fromtimestamp(os.path.getmtime(p)).strftime(
                "%Y-%m-%d %H:%M:%S") if os.path.exists(p) else None),
        }
    dates = {m: v["date"] for m, v in out["modules"].items()}
    out["alignment"] = alignment_report(dates, max((d for d in dates.values() if d), default=""))
    return out


def proposed_close_pipeline_order() -> dict:
    """供生产变更评审的最小编排方案（本轮不写入生产文件）。"""
    return {
        "existing_5_stages": ["wait_calendar", "breadth", "scan", "regime_check", "mbi"],
        "new_stages_after_mbi": ["rrg_a", "rrg_b", "sector_breadth",
                                 "industry_leadership", "industry_date_alignment"],
        "execution": "串行；rrg_a 必须早于 industry_leadership；四模块失败仅 WARN",
        "core_pipeline_unchanged": True,
        "failure_policy": "单模块失败仅 WARN（异常捕获并写告警），return code 与 sok/rok 不受影响",
        "cache_write": "temp + fsync + os.replace 原子写；复用同日有效缓存避免副作用",
        "alignment_gate": "四模块实际数据日全部等于计划交易日才允许 composite_conclusion_allowed=True",
        "frontend_min_change": "页面展示各自 asof；跨方案/跨模块日期不一致时显式提示并禁止综合结论",
    }


if __name__ == "__main__":
    print(json.dumps(inspect_production_state(), ensure_ascii=False, indent=2))
