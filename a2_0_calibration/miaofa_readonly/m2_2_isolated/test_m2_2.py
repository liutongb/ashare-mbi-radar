# -*- coding: utf-8 -*-
"""M2.2 真实模块隔离集成测试（非生产部署）。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import real_module_adapters as AD
import m2_2_orchestrator as O
import close_pipeline_industry as CPI

sys.path.insert(0, os.path.join(AD.MIAOFA, "python"))
import close_pipeline as CP

DATE = "20261229"
GOLD = os.path.join(HERE, "golden_cache")
BASE = os.path.join(HERE, "scenarios")
TESTS = []


def check(name, cond, detail):
    TESTS.append({"name": name, "pass": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + " :: " + str(detail)[:220], flush=True)


def fresh_cache(name):
    """覆写而不删除：避免重复删除触发安全限制，同时保证每个场景输入确定。"""
    d = os.path.join(BASE, name)
    os.makedirs(d, exist_ok=True)
    shutil.copyfile(os.path.join(GOLD, "sector_rs.json"), os.path.join(d, "sector_rs.json"))
    return d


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


def main():
    os.makedirs(BASE, exist_ok=True)
    os.makedirs(GOLD, exist_ok=True)
    shutil.copyfile(os.path.join(AD.ISOLATED_CACHE, "sector_rs.json"),
                    os.path.join(GOLD, "sector_rs.json"))

    # S1: 四个真实模块全部成功 + 原生指纹/缓存校验
    d1 = fresh_cache("s1_all_real")
    AD.redirect_paths(d1)
    AD.clear_module_caches()
    b = AD.make_builders(d1)
    r1 = O.run_industry_stages_v2(DATE, d1, b, force=True,
                                  journal_path=os.path.join(d1, "journal.jsonl"))
    succ = [s for s in r1["stages"] if s["status"] == "SUCCESS"]
    check("S1_four_real_modules_built_aligned",
          r1["ok"] and len(succ) == 4 and r1["date_alignment"]["aligned"]
          and all(s["native_fingerprint_ok"] is True for s in succ)
          and all(s["persisted_by_module"] for s in succ),
          {s["module"]: (s["actual_data_date"], s["native_entry"], s["native_fingerprint_ok"])
           for s in r1["stages"]})
    check("S1_real_payloads_nonempty",
          json.load(open(os.path.join(d1, "rrg_a_000300.json"), encoding="utf-8"))["n"] == 26
          and json.load(open(os.path.join(d1, "rrg_b_880008.json"), encoding="utf-8"))["n"] == 20
          and len(json.load(open(os.path.join(d1, "sector_breadth.json"), encoding="utf-8"))["rows"]) >= 50
          and json.load(open(os.path.join(d1, "industry_leadership.json"), encoding="utf-8"))["date_aligned"] is True,
          "RRG A=26 / RRG B=20 / sector_breadth rows>=50 / leadership date_aligned=True")

    # S2: 原生缓存复用与指纹机制未被绕过
    reuse = AD.native_cache_reuse_check(d1)
    check("S2_native_cache_reuse_preserved",
          reuse["rrg_a"]["cached"] and reuse["rrg_a"]["mtime_unchanged"]
          and reuse["rrg_b"]["cached"] and reuse["rrg_b"]["mtime_unchanged"]
          and reuse["sector_breadth"]["mtime_unchanged"]
          and reuse["sector_breadth"]["sig_popped"]
          and reuse["industry_leadership"]["status"] == "VERIFIED"
          and reuse["industry_leadership"]["build_called"] is False,
          reuse)

    # S3: 重复执行幂等（同日缓存复用，SHA 不变）
    shas0 = {m: CPI.sha256_file(os.path.join(d1, CPI.CACHE_FILES[m])) for m in CPI.MODULES}
    AD.redirect_paths(d1)
    AD.clear_module_caches()
    r3 = O.run_industry_stages_v2(DATE, d1, AD.make_builders(d1))
    shas1 = {m: CPI.sha256_file(os.path.join(d1, CPI.CACHE_FILES[m])) for m in CPI.MODULES}
    check("S3_idempotent_reuse",
          r3["ok"] and all(s["result"] == "reused" for s in r3["stages"]) and shas0 == shas1,
          {"results": [s["result"] for s in r3["stages"]], "sha_equal": shas0 == shas1})

    # S4: 单模块失败注入（rrg_b）→ WARN 不阻断
    d4 = fresh_cache("s4_single_fail")
    shutil.copyfile(os.path.join(d1, "sector_rs.json"), os.path.join(d4, "sector_rs.json"))
    for m in CPI.MODULES:
        shutil.copyfile(os.path.join(d1, CPI.CACHE_FILES[m]), os.path.join(d4, CPI.CACHE_FILES[m]))
    AD.redirect_paths(d4)
    AD.clear_module_caches()
    r4 = O.run_industry_stages_v2(DATE, d4, AD.make_builders(d4, fail_modules=("rrg_b",)), force=True)
    sb4 = {s["module"]: s for s in r4["stages"]}
    check("S4_single_module_failure_warn_only",
          sb4["rrg_b"]["status"] == "WARN" and all(sb4[m]["status"] == "SUCCESS"
                                                   for m in ("rrg_a", "sector_breadth", "industry_leadership"))
          and r4["core_pipeline_blocked"] is False
          and r4["date_alignment"]["composite_conclusion_allowed"] is False,
          {"rrg_b": sb4["rrg_b"]["error"], "alignment": r4["date_alignment"]["status"]})

    # S5: 两模块日期不一致（旧缓存注入）→ MISALIGNED
    d5 = fresh_cache("s5_two_stale")
    shutil.copyfile(os.path.join(d1, "sector_rs.json"), os.path.join(d5, "sector_rs.json"))
    for m in CPI.MODULES:
        shutil.copyfile(os.path.join(d1, CPI.CACHE_FILES[m]), os.path.join(d5, CPI.CACHE_FILES[m]))
    AD.redirect_paths(d5)
    AD.clear_module_caches()
    r5 = O.run_industry_stages_v2(DATE, d5,
                                  AD.make_builders(d5, stale_modules=("rrg_b", "sector_breadth")),
                                  force=True)
    check("S5_two_modules_date_mismatch",
          r5["date_alignment"]["status"] == "MISALIGNED"
          and r5["date_alignment"]["composite_conclusion_allowed"] is False
          and set(r5["date_alignment"]["stale"]) == {"rrg_b", "sector_breadth"}
          and r5["core_pipeline_blocked"] is False,
          r5["date_alignment"]["module_asof"])

    # S6: 缓存仍是旧交易日（计划日 20261230，真实数据仍 20261229）
    d6 = fresh_cache("s6_old_cache_next_day")
    shutil.copyfile(os.path.join(d1, "sector_rs.json"), os.path.join(d6, "sector_rs.json"))
    for m in CPI.MODULES:
        shutil.copyfile(os.path.join(d1, CPI.CACHE_FILES[m]), os.path.join(d6, CPI.CACHE_FILES[m]))
    AD.redirect_paths(d6)
    AD.clear_module_caches()
    r6 = O.run_industry_stages_v2("20261230", d6, AD.make_builders(d6))
    check("S6_old_trading_day_cache_detected",
          r6["date_alignment"]["status"] == "MISALIGNED"
          and r6["date_alignment"]["composite_conclusion_allowed"] is False
          and set(r6["date_alignment"]["stale"]) == set(CPI.MODULES)
          and r6["core_pipeline_blocked"] is False,
          r6["date_alignment"]["display_banner"][:180])

    # S7: TQ 锁被占用（隔离 tq_mutex 真实撞锁）
    d7 = fresh_cache("s7_tq_lock_busy")
    shutil.copyfile(os.path.join(d1, "sector_rs.json"), os.path.join(d7, "sector_rs.json"))
    AD.redirect_paths(d7)
    AD.clear_module_caches()
    b7 = AD.make_builders(d7, squeeze_tq_lock=True)
    try:
        r7 = O.run_industry_stages_v2(DATE, d7, b7)
    finally:
        b7["_release_lock_holder"]()
    s7 = {s["module"]: s for s in r7["stages"]}
    sb7 = json.load(open(os.path.join(d7, "sector_breadth.json"), encoding="utf-8")) \
        if s7["sector_breadth"]["status"] == "SUCCESS" else {}
    check("S7_tq_lock_busy_degrades_without_blocking",
          s7["rrg_a"]["status"] == "SUCCESS" and s7["rrg_b"]["status"] == "SUCCESS"
          and sb7.get("quote_source") == "local_day" and sb7.get("stocks_quote") == 0
          and s7["industry_leadership"]["status"] == "WARN"
          and "TQ" in (s7["industry_leadership"]["error"] or "")
          and r7["core_pipeline_blocked"] is False
          and r7["date_alignment"]["composite_conclusion_allowed"] is False,
          {"sector_breadth": (s7["sector_breadth"]["status"], sb7.get("quote_source"),
                              sb7.get("stocks_quote")),
           "industry_leadership": s7["industry_leadership"]["error"]})

    # S8: 收盘编排器不因行业模块失败而阻断扫描和 Regime
    core = CP.run_pipeline(
        now=time.strptime("2026-12-29 16:00:00", "%Y-%m-%d %H:%M:%S"),
        calendar_fn=lambda: [DATE], log_fn=lambda s: None,
        runner=lambda name, cmd: {"code": 0, "data": {"date": DATE, "status": "built"}},
        read_latest_fn=lambda: {"date": DATE, "regime": {"m_freshness": {
            "status": "FRESH", "score_date": DATE, "scan_date": DATE}}},
        verify_regime_fn=lambda d: {"ok": True, "asof": "2026-12-29", "expected": "2026-12-29",
                                    "data_valid": True})
    d8 = fresh_cache("s8_core_not_blocked")
    shutil.copyfile(os.path.join(d1, "sector_rs.json"), os.path.join(d8, "sector_rs.json"))
    for m in CPI.MODULES:
        shutil.copyfile(os.path.join(d1, CPI.CACHE_FILES[m]), os.path.join(d8, CPI.CACHE_FILES[m]))
    AD.redirect_paths(d8)
    AD.clear_module_caches()
    r8 = O.run_industry_stages_v2(DATE, d8,
                                  AD.make_builders(d8, fail_modules=("rrg_a", "industry_leadership")),
                                  force=True)
    sok = [x for x in core["stages"] if x["stage"] == "scan"][0]["ok"]
    rok = [x for x in core["stages"] if x["stage"] == "regime_check"][0]["ok"]
    check("S8_core_scan_and_regime_not_blocked",
          core["ok"] is True and sok and rok and r8["ok"] is False
          and r8["core_pipeline_blocked"] is False
          and r8["date_alignment"]["composite_conclusion_allowed"] is False,
          {"core_ok": core["ok"], "sok": sok, "rok": rok,
           "industry_warn": [s["module"] for s in r8["stages"] if s["status"] == "WARN"]})

    # S9: 进程锁互斥 + 活 PID 临时文件归属保护
    d9 = fresh_cache("s9_lock_and_tmp")
    O.safe_cleanup_orphan_tmp(d9)  # 清除上一轮遗留的隔离 .tmp（无活跃 owner）
    fh, owner = O._acquire_stage_lock(d9)
    live_tmp = os.path.join(d9, "sector_breadth.json.tmp.%d" % os.getpid())
    dead_tmp = os.path.join(d9, "sector_breadth.json.tmp.999999")
    with open(live_tmp, "w", encoding="utf-8") as f:
        f.write("live")
    with open(dead_tmp, "w", encoding="utf-8") as f:
        f.write("dead")
    busy = O.run_industry_stages_v2(DATE, d9, AD.make_builders(d9))
    removed = O.safe_cleanup_orphan_tmp(d9)
    O._release_stage_lock(d9, fh)
    check("S9_stage_lock_and_tmp_ownership",
          busy.get("error") == "stage_lock_busy"
          and len(removed) == 0  # 仍有活跃 stage owner 时一律不删
          and os.path.exists(live_tmp),
          {"busy_error": busy.get("error"), "removed_while_locked": removed})
    removed_after = O.safe_cleanup_orphan_tmp(d9)
    check("S9_only_dead_pid_tmp_removed",
          len(removed_after) == 1 and removed_after[0]["pid"] == 999999
          and os.path.exists(live_tmp) and not os.path.exists(dead_tmp),
          {"removed": removed_after})

    # S10: 页面/后台日期一致性闸门
    disp = CPI.evaluate_display_consistency(
        {m: DATE for m in CPI.MODULES},
        {m: DATE for m in CPI.MODULES}, DATE, DATE, "VERIFIED")
    disp_bad = CPI.evaluate_display_consistency(
        {m: DATE for m in CPI.MODULES},
        {"rrg_a": DATE, "rrg_b": "20261225", "sector_breadth": DATE,
         "industry_leadership": DATE}, DATE, DATE, "VERIFIED")
    check("S10_display_date_consistency_gate",
          disp["composite_conclusion_allowed"] is True
          and disp_bad["status"] == "STALE"
          and disp_bad["composite_conclusion_allowed"] is False
          and "不下跨模块综合结论" in disp_bad["banner"],
          {"good": disp["status"], "bad": disp_bad["status"]})

    # S11: 妙法生产文件 SHA 前后不变
    after = production_fingerprints()
    check("S11_miaofa_production_unchanged", BEFORE == after,
          {"files_checked": len(after), "diff": [k for k in after if after[k] != BEFORE.get(k)]})

    out = {
        "stage": "M2.2 real module isolated integration",
        "target_date": DATE,
        "tests": TESTS,
        "pass": sum(1 for t in TESTS if t["pass"]),
        "fail": sum(1 for t in TESTS if not t["pass"]),
        "scenario_summaries": {
            "s1_stages": r1["stages"], "s2_native_reuse": reuse,
            "s3_results": [s["result"] for s in r3["stages"]],
            "s4_alignment": r4["date_alignment"],
            "s5_alignment": r5["date_alignment"],
            "s6_alignment": r6["date_alignment"],
            "s7_stages": r7["stages"],
            "s8_core_stages": core["stages"],
            "s8_industry_stages": r8["stages"],
            "s10_bad_banner": disp_bad["banner"],
        },
        "production_fingerprints": after,
    }
    with open(os.path.join(HERE, "M2_2_test_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("TOTAL %d PASS / %d FAIL" % (out["pass"], out["fail"]), flush=True)
    return out


if __name__ == "__main__":
    r = main()
    sys.exit(0 if r["fail"] == 0 else 1)
