# -*- coding: utf-8 -*-
"""M2.3.1.1 T09 测试契约与报告字段订正（仅运行 T09）。

修订点：
1. 原 T09 末尾直接调用要求「调用方已持有 OS 锁」的 `_remove_owner_if_matches()`，
   未先取得 OS 锁，属于非法调用契约。本修订改为先 `_acquire_stage_lock()` 取得
   OS 锁，在合法持锁保护范围内写入 B 的新 owner 后再调用该函数，验证旧 token
   条件删除被拒绝且新 owner 存活；释放锁时同样校验 token 保护。
2. 统一报告字段语义：`stale_delete_returned_false`（True=函数返回 False，即拒绝删除）
   与 `new_owner_survived`（True=B 的新 owner 存活），消除原 T09 中同一字段名在
   tests[0].detail 与 audit.t09 取值相反的误读。
3. 保留修复前竞争复现证据（M2.3 `_owner_active()` 误删 B 的新 token）。

不修改 `m2_3_1_orchestrator.py`，不运行 T10/T11/T12，不重跑 M2.2/M2.3 全量测试，
不触碰妙法生产代码、缓存、锁、前端，不连接真实 TQ。
"""
from __future__ import annotations

import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import m2_3_1_orchestrator as M31
import m2_3_orchestrator as O3

GOLD = os.path.join(os.path.dirname(HERE), "m2_2_isolated", "scenarios", "s1_all_real")
BASE = os.path.join(HERE, "scenarios", "m2_3_1_1")
NAME = "T09_concurrent_recovery_cannot_delete_new_token_v3_1_1"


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


def main():
    os.makedirs(BASE, exist_ok=True)
    detail = {}

    # ---------- 1) 修复前竞争复现证据（保留） ----------
    d_before = fresh_cache("before_fix_race")
    owner_path = os.path.join(d_before, O3.OWNER_NAME)
    with open(owner_path, "w", encoding="utf-8") as f:
        json.dump({"pid": 999999, "token": "crashed_A",
                   "owner": "close_pipeline_industry"}, f)
    orig_remove = os.remove
    swaps = {"count": 0}

    def racing_remove(path):
        if os.path.abspath(path) == os.path.abspath(owner_path) and swaps["count"] == 0:
            swaps["count"] += 1
            with open(owner_path, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "token": "B_new_token",
                           "owner": "close_pipeline_industry"}, f)
        return orig_remove(path)

    os.remove = racing_remove
    try:
        O3._owner_active(d_before)
    finally:
        os.remove = orig_remove
    before_fix_deleted_B = O3._read_owner(d_before) is None
    detail["before_fix_deleted_B"] = before_fix_deleted_B

    # ---------- 2) 修复后：A 持锁恢复期间 B 接管被 OS 锁挡住 ----------
    d9 = fresh_cache("t09_contract_fixed")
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
    detail["b_probe"] = b_probe
    detail["events"] = ev9
    detail["stale_owner_recovered"] = any(
        e.get("event") == "stale_owner_recovered" and e.get("token") == "crashed_A"
        for e in ev9)

    # ---------- 3) 合法持锁契约验证：在 OS 锁保护下调用 _remove_owner_if_matches ----------
    fh_holder, owner_holder = O3._acquire_stage_lock(d9)
    assert fh_holder is not None, "无法取得隔离 stage 锁"
    b_legal_owner = {"pid": os.getpid(), "token": "B_legal_token",
                     "started_at": "2026-12-30 19:00:00",
                     "owner": "close_pipeline_industry"}
    try:
        # 当前进程已持有 OS stage 锁，合法写入 B 的新 owner 后按旧 token 条件删除
        O3._atomic_write_owner(os.path.join(d9, M31.OWNER_NAME), b_legal_owner)
        stale_delete_returned_false = (
            M31._remove_owner_if_matches(d9, 999999, "crashed_A") is False)
        new_owner_survived_inside_lock = M31._read_owner(d9) == b_legal_owner
    finally:
        # holder 的 token 与 B 的 owner 不同，释放路径亦不得删除 B 的 owner
        O3._release_stage_lock(d9, fh_holder, owner_holder)
    new_owner_survived_after_release = M31._read_owner(d9) == b_legal_owner
    active_with_b = M31._owner_active(d9)
    new_owner_survived = (new_owner_survived_inside_lock
                          and new_owner_survived_after_release
                          and M31._read_owner(d9) == b_legal_owner)

    detail["legal_lock_contract"] = {
        "os_lock_held_before_call": True,
        "stale_delete_returned_false": stale_delete_returned_false,
        "new_owner_survived_inside_lock": new_owner_survived_inside_lock,
        "new_owner_survived_after_release": new_owner_survived_after_release,
        "active_with_b": active_with_b,
    }
    detail["stale_delete_returned_false"] = stale_delete_returned_false
    detail["new_owner_survived"] = new_owner_survived

    passed = (before_fix_deleted_B is True
              and active9 is False and b_probe["attempted"] is True
              and b_probe["blocked"] is True and stale_gone is True
              and detail["stale_owner_recovered"] is True
              and stale_delete_returned_false is True
              and new_owner_survived is True
              and active_with_b is True)
    test = {"name": NAME, "pass": passed, "detail": detail}
    print(("PASS " if passed else "FAIL ") + NAME + " :: "
          + json.dumps(detail, ensure_ascii=False)[:700], flush=True)

    # 清理测试 owner
    p = os.path.join(d9, M31.OWNER_NAME)
    if os.path.exists(p):
        os.remove(p)

    out = {
        "stage": "M2.3.1.1 T09 test contract and report field correction",
        "scope": "T09 only; T10/T11/T12 and M2.2/M2.3 full suites not rerun",
        "target_date": "20261229",
        "tests": [test],
        "pass": 1 if passed else 0,
        "fail": 0 if passed else 1,
        "audit": {
            "t09": {
                "before_fix_deleted_B": before_fix_deleted_B,
                "b_probe": b_probe,
                "events": ev9,
                "b_owner": b_legal_owner,
                "legal_lock_contract": detail["legal_lock_contract"],
                "stale_delete_returned_false": stale_delete_returned_false,
                "new_owner_survived": new_owner_survived,
            }
        },
    }
    with open(os.path.join(HERE, "M2_3_1_1_T09_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("TOTAL %d PASS / %d FAIL" % (out["pass"], out["fail"]), flush=True)
    return out


if __name__ == "__main__":
    r = main()
    sys.exit(0 if r["fail"] == 0 else 1)
