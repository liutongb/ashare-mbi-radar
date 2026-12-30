# -*- coding: utf-8 -*-
"""M2.3 隔离测试：真实 close_pipeline.run_pipeline() 行业阶段集成 + 两个 P2 收口。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from close_pipeline_with_industry import CP23, INJECTION_AUDIT
import m2_3_orchestrator as O3
import real_module_adapters as AD
import close_pipeline_industry as CPI

DATE = "20261229"
NOW = time.strptime("2026-12-29 16:00:00", "%Y-%m-%d %H:%M:%S")
GOLD = os.path.join(os.path.dirname(HERE), "m2_2_isolated", "scenarios", "s1_all_real")
BASE = os.path.join(HERE, "scenarios")
TESTS = []
AUDIT = {}


def check(name, cond, detail):
    TESTS.append({"name": name, "pass": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + " :: " + str(detail)[:260], flush=True)


def fresh_cache(name):
    """从 M2.2 已验证的四模块产物复制（刷新 mtime），绝不写生产。"""
    d = os.path.join(BASE, name)
    os.makedirs(d, exist_ok=True)
    for fn in ("sector_rs.json", "rrg_a_000300.json", "rrg_b_880008.json",
               "sector_breadth.json", "industry_leadership.json",
               "industry_leadership_history.json", "rrg_b_pool.json", "rrg_b_history.json"):
        src = os.path.join(GOLD, fn)
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(d, fn))
    return d


def core_kwargs():
    return {
        "now": NOW,
        "clock_fn": lambda: 0.0,
        "calendar_fn": lambda: [DATE],
        "log_fn": lambda s: None,
        "runner": lambda name, cmd: {"code": 0, "data": {"date": DATE, "status": "built"}},
        "read_latest_fn": lambda: {"date": DATE, "regime": {"m_freshness": {
            "status": "FRESH", "score_date": DATE, "scan_date": DATE}}},
        "verify_regime_fn": lambda d: {"ok": True, "asof": "2026-12-29",
                                       "expected": "2026-12-29", "data_valid": True},
    }


def production_fingerprints():
    files = [os.path.join(CPI.PROD_DATA, CPI.CACHE_FILES[m]) for m in CPI.MODULES]
    files += [os.path.join(CPI.PROD_ROOT, "python", f) for f in
              ("close_pipeline.py", "rrg.py", "sector_breadth.py",
               "industry_leadership.py", "serve.py", "tq_feed.py", "tq_mutex.py")]
    files += [os.path.join(CPI.PROD_ROOT, "web", f) for f in
              ("rrg.js", "industry.js", "c3_rrg_deck.js", "c3_industry_breadth.js", "env.js")]
    files += [os.path.join(CPI.PROD_ROOT, "data", f) for f in
              ("sector_rs.json", "_mbi_raw.npz", "industry_leadership.json")]
    return {os.path.relpath(p, CPI.PROD_ROOT): CPI.sha256_file(p) for p in files}


BEFORE = production_fingerprints()
PROD_STATE_BEFORE = CPI.inspect_production_state()


def main():
    os.makedirs(BASE, exist_ok=True)

    # T01: 真实 run_pipeline 在 MBI 后自动执行行业四模块（端到端调用链）
    d1 = fresh_cache("t01_e2e")
    AD.redirect_paths(d1)
    AD.clear_module_caches()
    seen = {"mbi_before_industry": None, "call_count": 0}

    def hook_e2e(today, result):
        seen["call_count"] += 1
        seen["mbi_before_industry"] = any(x.get("stage") == "mbi" for x in result["stages"])
        return O3.run_industry_stages_v3(
            today, d1, AD.make_builders(d1), force=True,
            journal_path=os.path.join(d1, "journal.jsonl"))

    t0 = time.time()
    r1 = CP23.run_pipeline(industry_stage_fn=hook_e2e, **core_kwargs())
    elapsed = round(time.time() - t0, 2)
    stages1 = [x["stage"] for x in r1["stages"]]
    ind1 = [x for x in r1["stages"] if x["stage"] == "industry_stages"][0]
    s1 = {x["module"]: x for x in ind1["stages"]}
    check("T01_real_run_pipeline_auto_industry_after_mbi",
          stages1 == ["wait_calendar", "breadth", "scan", "regime_check", "mbi", "industry_stages"]
          and seen["call_count"] == 1 and seen["mbi_before_industry"] is True
          and r1["ok"] is True and ind1["ok"] is True
          and ind1["core_pipeline_blocked"] is False
          and ind1["date_alignment"]["aligned"] is True
          and all(s1[m]["status"] == "SUCCESS" and s1[m]["persisted_by_module"]
                  and s1[m]["native_fingerprint_ok"] is True for m in CPI.MODULES),
          {"stages": stages1, "elapsed_s": elapsed,
           "module_dates": {m: s1[m]["actual_data_date"] for m in CPI.MODULES},
           "native_entries": {m: s1[m]["native_entry"] for m in CPI.MODULES}})
    AUDIT["t01_e2e"] = {"stages": stages1, "elapsed_s": elapsed,
                        "industry_stages": ind1["stages"],
                        "date_alignment": ind1["date_alignment"]}

    # T02: 行业阶段失败（模块级失败 / hook 整体异常）不改变核心五阶段结果
    base = CP23.run_pipeline(**core_kwargs())
    d2 = fresh_cache("t02_module_fail")
    AD.redirect_paths(d2)
    AD.clear_module_caches()

    def hook_fail(today, result):
        return O3.run_industry_stages_v3(
            today, d2, AD.make_builders(d2, fail_modules=("rrg_a", "industry_leadership")),
            force=True)

    def hook_raise(today, result):
        raise RuntimeError("injected: industry hook crashed")

    r2a = CP23.run_pipeline(industry_stage_fn=hook_fail, **core_kwargs())
    r2b = CP23.run_pipeline(industry_stage_fn=hook_raise, **core_kwargs())
    ind2a = [x for x in r2a["stages"] if x["stage"] == "industry_stages"][0]
    ind2b = [x for x in r2b["stages"] if x["stage"] == "industry_stages"][0]
    same_core = (base["stages"] == r2a["stages"][:len(base["stages"])]
                 == r2b["stages"][:len(base["stages"])]
                 and base["ok"] == r2a["ok"] == r2b["ok"] is True)
    check("T02_industry_failure_never_blocks_core_five_stages",
          same_core and ind2a["ok"] is False and ind2a["core_pipeline_blocked"] is False
          and ind2b["status"] == "WARN" and ind2b["core_pipeline_blocked"] is False
          and "injected" in (ind2b.get("error") or ""),
          {"core_ok": base["ok"], "same_core_stages": same_core,
           "hook_a_warn": [s["module"] for s in ind2a["stages"] if s["status"] == "WARN"],
           "hook_b_error": ind2b.get("error")})
    AUDIT["t02_core_stages"] = base["stages"]

    # T03: industry_leadership 缓存复用补齐 load_readonly() 完整只读校验
    d3 = fresh_cache("t03_readonly_reuse")
    AD.redirect_paths(d3)
    AD.clear_module_caches()
    O3.RO_AUDIT.clear()
    good = CPI._read_cache(os.path.join(d3, "industry_leadership.json"))
    fp_ok = O3.real_fingerprint_fn_v3("industry_leadership", good)
    ro_ok = list(O3.RO_AUDIT)
    # 篡改 schema_version 与 items：不得静默复用
    bad = dict(good)
    bad["schema_version"] = "broken_schema"
    bad_path = os.path.join(d3, "industry_leadership.json")
    with open(bad_path, "w", encoding="utf-8") as f:
        json.dump(bad, f, ensure_ascii=False)
    O3.RO_AUDIT.clear()
    fp_bad = O3.real_fingerprint_fn_v3("industry_leadership", bad)
    ro_bad = list(O3.RO_AUDIT)
    # 编排器坏缓存场景：应触发真实重建而非复用
    r3 = O3.run_industry_stages_v3(DATE, d3, AD.make_builders(d3), force=False)
    s3il = [s for s in r3["stages"] if s["module"] == "industry_leadership"][0]
    check("T03_leadership_reuse_calls_load_readonly",
          fp_ok is True and len(ro_ok) == 1 and ro_ok[0]["status"] == "VERIFIED"
          and ro_ok[0]["build_called"] is False
          and fp_bad is False and ro_bad[0]["status"] == "SKIPPED_BASIC"
          and s3il["result"] == "built" and s3il["status"] == "SUCCESS"
          and s3il["native_fingerprint_ok"] is True,
          {"good": ro_ok, "bad": ro_bad, "rebuild_after_tamper": s3il["result"]})
    AUDIT["t03_readonly_audit"] = {"good": ro_ok, "bad": ro_bad}

    # T04: stage lock owner token 交接竞态
    d4 = fresh_cache("t04_owner_handoff")
    fh4, owner4 = O3._acquire_stage_lock(d4)
    new_owner = {"pid": 999998, "token": "new_process_token", "owner": "close_pipeline_industry"}
    with open(os.path.join(d4, O3.OWNER_NAME), "w", encoding="utf-8") as f:
        json.dump(new_owner, f, ensure_ascii=False)
    O3._release_stage_lock(d4, fh4, owner4)
    cur4 = O3._read_owner(d4)
    check("T04_stage_lock_owner_handoff_no_delete",
          isinstance(cur4, dict) and cur4.get("token") == "new_process_token"
          and cur4.get("pid") == 999998,
          {"owner_after_old_release": cur4})
    os.remove(os.path.join(d4, O3.OWNER_NAME))

    # T05: 崩溃残留 owner 恢复 + 活 PID tmp 保护
    d5 = fresh_cache("t05_crash_owner")
    with open(os.path.join(d5, O3.OWNER_NAME), "w", encoding="utf-8") as f:
        json.dump({"pid": 999999, "token": "crashed_token", "owner": "close_pipeline_industry"},
                  f, ensure_ascii=False)
    dead_tmp = os.path.join(d5, "sector_breadth.json.tmp.999999")
    live_tmp = os.path.join(d5, "sector_breadth.json.tmp.%d" % os.getpid())
    for p in (dead_tmp, live_tmp):
        with open(p, "w", encoding="utf-8") as f:
            f.write("payload")
    ev5 = []
    active5 = O3._owner_active(d5, lambda e: ev5.append(e))
    removed5 = O3.safe_cleanup_orphan_tmp(d5, lambda e: ev5.append(e))
    fh5, owner5 = O3._acquire_stage_lock(d5)
    removed_while_locked = O3.safe_cleanup_orphan_tmp(d5)
    O3._release_stage_lock(d5, fh5, owner5)
    check("T05_crash_owner_recovery_and_live_tmp_guard",
          active5 is False and len(removed5) == 1 and removed5[0]["pid"] == 999999
          and not os.path.exists(dead_tmp) and os.path.exists(live_tmp)
          and any(e.get("event") == "stale_owner_recovered" for e in ev5)
          and len(removed_while_locked) == 0 and os.path.exists(live_tmp)
          and O3._read_owner(d5) is None,
          {"events": ev5, "removed": removed5, "removed_while_locked": removed_while_locked})
    os.remove(live_tmp)

    # T06: 行业四模块日期不一致 → 核心 ok 不变，禁止跨模块综合结论
    d6 = fresh_cache("t06_misaligned")
    AD.redirect_paths(d6)
    AD.clear_module_caches()

    def hook_misaligned(today, result):
        return O3.run_industry_stages_v3(
            today, d6, AD.make_builders(d6, stale_modules=("rrg_b",)), force=True)

    r6 = CP23.run_pipeline(industry_stage_fn=hook_misaligned, **core_kwargs())
    ind6 = [x for x in r6["stages"] if x["stage"] == "industry_stages"][0]
    disp6 = CPI.evaluate_display_consistency(
        ind6["date_alignment"]["module_asof"],
        {m: DATE for m in CPI.MODULES}, DATE, DATE, "VERIFIED")
    check("T06_core_ok_with_industry_misaligned_gate",
          r6["ok"] is True and ind6["date_alignment"]["status"] == "MISALIGNED"
          and ind6["date_alignment"]["composite_conclusion_allowed"] is False
          and set(ind6["date_alignment"]["stale"]) == {"rrg_b"}
          and disp6["status"] == "STALE"
          and disp6["composite_conclusion_allowed"] is False
          and "不下跨模块综合结论" in disp6["banner"],
          {"core_ok": r6["ok"], "alignment": ind6["date_alignment"]["module_asof"],
           "display_gate": disp6["status"]})

    # T07: 生产边界 + 路径隔离兜底
    after = production_fingerprints()
    prod_state_after = CPI.inspect_production_state()
    paths = AD.redirect_paths(d1)
    all_isolated = all("2026-10-28-18-17-47" not in str(v) for v in paths.values())
    cp_isolated = (CP23.LOG.startswith(HERE) and CP23.LATEST.startswith(HERE))
    check("T07_production_unchanged_and_paths_isolated",
          BEFORE == after and PROD_STATE_BEFORE == prod_state_after
          and all_isolated and cp_isolated,
          {"files_checked": len(after),
           "file_diff": [k for k in after if after[k] != BEFORE.get(k)],
           "prod_cache_diff": [k for k in prod_state_after["modules"]
                               if prod_state_after["modules"][k] != PROD_STATE_BEFORE["modules"][k]],
           "all_isolated": all_isolated, "cp_isolated": cp_isolated,
           "redirected_paths": paths})
    AUDIT["redirected_paths"] = paths

    # T08: 真实 run_pipeline 注入点可审计
    inj = INJECTION_AUDIT
    src_ok = (inj["production_source_sha256"] == CPI.sha256_file(inj["production_source"])
              and len(inj["patches"]) == 3 and all(p["matches"] == 1 for p in inj["patches"])
              and inj["run_pipeline_has_hook"] is True)
    check("T08_injection_audit_exact_and_readonly",
          src_ok, inj)
    AUDIT["injection"] = inj

    out = {
        "stage": "M2.3 real close_pipeline integration + P2 reliability fixes",
        "target_date": DATE,
        "tests": TESTS,
        "pass": sum(1 for t in TESTS if t["pass"]),
        "fail": sum(1 for t in TESTS if not t["pass"]),
        "audit": AUDIT,
        "production_fingerprints": after,
        "production_state": prod_state_after,
    }
    with open(os.path.join(HERE, "M2_3_test_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("TOTAL %d PASS / %d FAIL" % (out["pass"], out["fail"]), flush=True)
    return out


if __name__ == "__main__":
    r = main()
    sys.exit(0 if r["fail"] == 0 else 1)
