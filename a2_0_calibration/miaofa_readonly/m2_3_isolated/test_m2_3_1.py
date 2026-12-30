# -*- coding: utf-8 -*-
"""M2.3.1 针对性测试：T09 并发恢复竞争 / T10 真实编排清理 / T11 持锁保护。

同时给出 M2.3 修复前与 M2.3.1 修复后的行为对照；不重跑 M2.2 全量测试或 M2.3 八项测试。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import m2_3_1_orchestrator as M31
import m2_3_orchestrator as O3
import real_module_adapters as AD
import close_pipeline_industry as CPI

DATE = "20261229"
GOLD = os.path.join(os.path.dirname(HERE), "m2_2_isolated", "scenarios", "s1_all_real")
BASE = os.path.join(HERE, "scenarios", "m2_3_1")
TESTS = []
AUDIT = {}

CHILD_CODE = r"""
import json, os, sys, time
d, sentinel = sys.argv[1], sys.argv[2]
lp = os.path.join(d, '.industry_stage.lock')
op = os.path.join(d, '.industry_stage.owner.json')
fh = open(lp, 'a+b')
if os.name == 'nt':
    import msvcrt
    fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
else:
    import fcntl
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
with open(op, 'w', encoding='utf-8') as f:
    json.dump({'pid': 999999, 'token': 'child_holder_token', 'owner': 'child_holder'}, f)
sys.stdout.write('READY\n'); sys.stdout.flush()
while not os.path.exists(sentinel):
    time.sleep(0.05)
"""


def check(name, cond, detail):
    TESTS.append({"name": name, "pass": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + " :: " + str(detail)[:400], flush=True)


def fresh_cache(name):
    d = os.path.join(BASE, name)
    os.makedirs(d, exist_ok=True)
    for fn in ("sector_rs.json", "rrg_a_000300.json", "rrg_b_880008.json",
               "sector_breadth.json", "industry_leadership.json",
               "industry_leadership_history.json", "rrg_b_pool.json", "rrg_b_history.json"):
        src = os.path.join(GOLD, fn)
        if os.path.exists(src):
            shutil.copyfile(src, os.path.join(d, fn))
    return d


def make_tmp(d, pid, tag="sector_breadth.json"):
    p = os.path.join(d, "%s.tmp.%d" % (tag, pid))
    with open(p, "w", encoding="utf-8") as f:
        f.write("half-written")
    return p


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

    # ---------- 修复前行为对照：M2.3 的两个缺陷可复现 ----------
    d_before_a = fresh_cache("before_a_race")
    with open(os.path.join(d_before_a, O3.OWNER_NAME), "w", encoding="utf-8") as f:
        json.dump({"pid": 999999, "token": "crashed_A", "owner": "close_pipeline_industry"}, f)
    owner_path = os.path.join(d_before_a, O3.OWNER_NAME)
    orig_remove = os.remove
    race_swaps = {"count": 0}

    def racing_remove(path):
        # 模拟 A 探测锁空闲并释放后、os.remove 前，B 接管写入新 token
        if os.path.abspath(path) == os.path.abspath(owner_path) and race_swaps["count"] == 0:
            race_swaps["count"] += 1
            with open(owner_path, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "token": "B_new_token",
                           "owner": "close_pipeline_industry"}, f)
        return orig_remove(path)

    os.remove = racing_remove
    try:
        O3._owner_active(d_before_a)
    finally:
        os.remove = orig_remove
    before_race_deleted_b = O3._read_owner(d_before_a) is None

    d_before_b = fresh_cache("before_b_cleanup")
    dead_tmp_b = make_tmp(d_before_b, 999999)
    live_tmp_b = make_tmp(d_before_b, os.getpid())
    b_old = O3.run_industry_stages_v3(DATE, d_before_b, AD.make_builders(d_before_b), force=True)
    before_cleanup_skipped = (b_old["orphan_tmp_removed"] == []
                              and os.path.exists(dead_tmp_b)
                              and os.path.exists(live_tmp_b))
    AUDIT["before_fix"] = {
        "race_deleted_B_new_owner": before_race_deleted_b,
        "cleanup_skipped_in_normal_run": before_cleanup_skipped,
        "m2_3_orphan_tmp_removed": b_old["orphan_tmp_removed"],
    }

    # ---------- T09：并发恢复竞争，新 token 不得被删除 ----------
    d9 = fresh_cache("t09_concurrent_recovery")
    with open(os.path.join(d9, M31.OWNER_NAME), "w", encoding="utf-8") as f:
        json.dump({"pid": 999999, "token": "crashed_A",
                   "owner": "close_pipeline_industry"}, f)
    ev9 = []
    orig_acquire = M31._os_lock_acquire
    b_probe = {"attempted": False, "blocked": None}

    def acquire_with_b_takeover(path):
        fh = orig_acquire(path)
        if (fh is not None and os.path.basename(path) == M31.LOCK_NAME
                and not b_probe["attempted"]):
            b_probe["attempted"] = True
            fh_b, _ = O3._acquire_stage_lock(d9)
            b_probe["blocked"] = fh_b is None
            if fh_b is not None:
                O3._release_stage_lock(d9, fh_b, {"pid": os.getpid(), "token": "probe"})
        return fh

    M31._os_lock_acquire = acquire_with_b_takeover
    try:
        active9 = M31._owner_active(d9, lambda e: ev9.append(e))
    finally:
        M31._os_lock_acquire = orig_acquire
    stale_gone = M31._read_owner(d9) is None
    # B 在 A 释放锁后接管，写入新 token；A 的旧 stale token 条件删除必须拒绝
    fh_b, owner_b = O3._acquire_stage_lock(d9)
    b_after = None
    if fh_b is not None:
        O3._atomic_write_owner(os.path.join(d9, M31.OWNER_NAME), owner_b)
        O3._os_lock_release(fh_b)
        b_after = dict(owner_b)
    active_with_b = M31._owner_active(d9)
    reject_stale_delete = M31._remove_owner_if_matches(d9, 999999, "crashed_A")
    b_survived = M31._read_owner(d9) == b_after
    check("T09_concurrent_recovery_cannot_delete_new_token",
          before_race_deleted_b is True
          and active9 is False and b_probe["attempted"] is True and b_probe["blocked"] is True
          and stale_gone and any(e.get("event") == "stale_owner_recovered" for e in ev9)
          and b_after is not None and active_with_b is True
          and reject_stale_delete is False and b_survived is True,
          {"before_fix_deleted_B": before_race_deleted_b, "b_probe": b_probe,
           "events": ev9, "b_after": b_after, "active_with_b": active_with_b,
           "stale_delete_rejected": reject_stale_delete is False})
    AUDIT["t09"] = {"before_fix_deleted_B": before_race_deleted_b,
                    "b_probe": b_probe, "events": ev9,
                    "b_owner": b_after, "stale_delete_rejected": reject_stale_delete}
    if os.path.exists(os.path.join(d9, M31.OWNER_NAME)):
        os.remove(os.path.join(d9, M31.OWNER_NAME))

    # ---------- T10：真实 run_industry_stages_v3_1 入口清理死 PID .tmp，保留活 PID ----------
    d10 = fresh_cache("t10_real_entry_cleanup")
    dead_tmp = make_tmp(d10, 999999)
    live_tmp = make_tmp(d10, os.getpid())
    with open(os.path.join(d10, M31.OWNER_NAME), "w", encoding="utf-8") as f:
        json.dump({"pid": 999999, "token": "crashed_before_entry",
                   "owner": "close_pipeline_industry"}, f)
    j10 = os.path.join(d10, "journal.jsonl")
    AD.redirect_paths(d10)
    AD.clear_module_caches()
    r10 = M31.run_industry_stages_v3_1(DATE, d10, AD.make_builders(d10),
                                       force=True, journal_path=j10)
    ev10 = [json.loads(x) for x in open(j10, encoding="utf-8")]
    removed_names = [x["file"] for x in r10["orphan_tmp_removed"]]
    check("T10_real_orchestrator_cleans_dead_tmp_keeps_live_tmp",
          before_cleanup_skipped is True
          and r10["ok"] is True and r10["core_pipeline_blocked"] is False
          and r10["date_alignment"]["aligned"] is True
          and r10["cleanup_status"] == "cleaned"
          and os.path.basename(dead_tmp) in removed_names
          and not os.path.exists(dead_tmp) and os.path.exists(live_tmp)
          and any(e.get("event") == "orphan_tmp_removed"
                  and e.get("file") == os.path.basename(dead_tmp) for e in ev10)
          and any(e.get("event") == "run_start"
                  and e.get("cleanup_status") == "cleaned" for e in ev10)
          and M31._read_owner(d10) is None,
          {"before_fix_skipped": before_cleanup_skipped,
           "cleanup_status": r10["cleanup_status"],
           "removed": removed_names,
           "dead_exists": os.path.exists(dead_tmp),
           "live_exists": os.path.exists(live_tmp),
           "alignment": r10["date_alignment"]["module_asof"]})
    AUDIT["t10"] = {"removed": removed_names, "before_fix_skipped": before_cleanup_skipped,
                    "cleanup_status": r10["cleanup_status"]}
    os.remove(live_tmp)

    # ---------- T11：另一活跃进程持锁时，owner 与全部临时文件不被清理 ----------
    d11 = fresh_cache("t11_foreign_lock_guard")
    dead_tmp11 = make_tmp(d11, 999999)
    live_tmp11 = make_tmp(d11, os.getpid())
    sentinel = os.path.join(d11, "release.sentinel")
    if os.path.exists(sentinel):
        os.remove(sentinel)
    child = subprocess.Popen([sys.executable, "-c", CHILD_CODE, d11, sentinel],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8")
    try:
        ready = child.stdout.readline().strip()
        assert ready == "READY", "child failed: %r" % (child.stderr.read(),)
        ev11 = []
        active11 = M31._owner_active(d11, lambda e: ev11.append(e))
        removed11 = M31.safe_cleanup_orphan_tmp(d11, lambda e: ev11.append(e))
        busy_run = M31.run_industry_stages_v3_1(DATE, d11, AD.make_builders(d11), force=True)
        owner11 = M31._read_owner(d11)
        check("T11_foreign_process_lock_guard",
              active11 is True and removed11 == []
              and busy_run.get("error") == "stage_lock_busy"
              and busy_run.get("orphan_tmp_removed", []) == []
              and isinstance(owner11, dict)
              and owner11.get("token") == "child_holder_token"
              and owner11.get("pid") == 999999
              and os.path.exists(dead_tmp11) and os.path.exists(live_tmp11)
              and not any(e.get("event") in ("stale_owner_recovered", "orphan_tmp_removed")
                          for e in ev11),
              {"active": active11, "removed": removed11,
               "busy_run_error": busy_run.get("error"),
               "owner": owner11, "dead_exists": os.path.exists(dead_tmp11),
               "live_exists": os.path.exists(live_tmp11), "events": ev11})
        AUDIT["t11"] = {"owner": owner11, "removed": removed11,
                        "busy_run_error": busy_run.get("error"), "events": ev11}
    finally:
        with open(sentinel, "w", encoding="utf-8") as f:
            f.write("release")
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
        child.stdout.close()
        child.stderr.close()
    for p in (dead_tmp11, live_tmp11, sentinel, os.path.join(d11, M31.OWNER_NAME)):
        if os.path.exists(p):
            os.remove(p)

    # ---------- 生产边界不变 ----------
    after = production_fingerprints()
    prod_state_after = CPI.inspect_production_state()
    check("T12_production_untouched",
          BEFORE == after and PROD_STATE_BEFORE == prod_state_after,
          {"files_checked": len(after),
           "file_diff": [k for k in after if after[k] != BEFORE.get(k)],
           "prod_cache_diff": [k for k in prod_state_after["modules"]
                               if prod_state_after["modules"][k] != PROD_STATE_BEFORE["modules"][k]]})

    out = {
        "stage": "M2.3.1 minimal lock-recovery and orphan-tmp cleanup fix",
        "target_date": DATE,
        "tests": TESTS,
        "pass": sum(1 for t in TESTS if t["pass"]),
        "fail": sum(1 for t in TESTS if not t["pass"]),
        "audit": AUDIT,
        "production_fingerprints": after,
        "production_state": prod_state_after,
    }
    with open(os.path.join(HERE, "M2_3_1_test_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("TOTAL %d PASS / %d FAIL" % (out["pass"], out["fail"]), flush=True)
    return out


if __name__ == "__main__":
    r = main()
    sys.exit(0 if r["fail"] == 0 else 1)
