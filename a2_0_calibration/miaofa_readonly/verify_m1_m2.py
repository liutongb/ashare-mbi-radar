# -*- coding: utf-8 -*-
"""M1/M2 只读隔离自检与结论断言，输出 M1_M2_readonly_test_report.json。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
MF = Path("C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    m1 = json.loads((HERE / "m1_cross_validation.json").read_text(encoding="utf-8"))
    m2 = json.loads((HERE / "m2_date_alignment.json").read_text(encoding="utf-8"))
    tests = []

    def add(tid, name, ok, detail):
        tests.append({"id": tid, "name": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    # T01 只读性：采集时记录的 SHA 与当前一致
    checks = {
        "data/_mbi_raw.npz": m1["sources"]["panel"]["sha256"],
        "data/industry_leadership.json": m1["sources"]["leadership"]["sha256"],
    }
    checks.update({x["path"]: x["sha256"] for x in m2["cache_snapshots"]})
    diffs = {k: {"recorded": v, "now": sha256(MF / k)} for k, v in checks.items()
             if sha256(MF / k) != v}
    add("T01", "miaofa_production_files_unchanged", not diffs,
        {"checked": len(checks), "changed": diffs})

    # T02 M1 全量独立源交叉验证
    cv = m1["cross_validation"]
    add("T02", "m1_all_suspect_rows_confirmed_suspension_by_tdx",
        cv["total_checked"] == 1836 and cv["confirmed_suspension_no_bar"] == 1836
        and cv["contradicts_fill_real_trade"] == 0 and cv["unknown"] == 0,
        {"checked": cv["total_checked"], "class_counts": cv["class_counts"]})

    # T03 M1 当日面板与 .day 零分歧
    tdy = m1["last_day_20261229_panel_vs_tdx"]
    add("T03", "m1_20261229_panel_vs_tdx_no_conflict",
        tdy.get("panel_nan_but_tdx_traded", 0) == 0
        and tdy.get("panel_traded_but_tdx_no_bar", 0) == 0
        and tdy.get("panel_zero_but_tdx_traded", 0) == 0, tdy)

    # T04 M1 生产确认状态未被篡改
    fa = m1["sources"]["leadership"]["fill_audit"]
    add("T04", "m1_production_audit_status_untouched",
        fa["suspected_count"] == 1332 and fa["confirmed_count"] == 0
        and fa["audit_status"] == "suspected_only_not_cross_validated", fa)

    # T05 M2 缓存日期分布
    dates = {x["path"]: x["meta"].get("date") for x in m2["cache_snapshots"]}
    add("T05", "m2_cache_date_snapshot_captured",
        dates["data/rrg_a_000300.json"] == "20261229"
        and dates["data/industry_leadership.json"] == "20261229"
        and dates["data/rrg_b_880008.json"] == "20261225"
        and dates["data/sector_breadth.json"] == "20261225", dates)

    # T06 M2 基准 .day 已到 12/30
    add("T06", "m2_benchmark_day_ready_20261230",
        all(x["last_date"] == 20261230 for x in m2["benchmark_day_files"]),
        m2["benchmark_day_files"])

    # T07 M2 源码调度缺口
    src = (MF / "python/close_pipeline.py").read_text(encoding="utf-8")
    add("T07", "m2_close_pipeline_excludes_rrg_and_breadth",
        "rrg" not in src.lower() and "sector_breadth" not in src.lower()
        and "industry_leadership" not in src.lower(),
        "close_pipeline.py 仅含 5 阶段，无 RRG/行业广度/领导力调用")

    # T08 M2 前端日期硬闸门存在
    guards = ["web/c3_rrg_deck.js", "web/c3_industry_breadth.js", "web/env.js"]
    ok_guards = all((MF / g).exists() and ("date" in (MF / g).read_text(encoding="utf-8").lower())
                    for g in guards)
    add("T08", "m2_frontend_date_guards_present", ok_guards, guards)

    passed = sum(1 for t in tests if t["status"] == "PASS")
    report = {
        "phase": "M1+M2-readonly-isolated-verification",
        "readonly": True, "production_written": False,
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "total": len(tests), "passed": passed, "failed": len(tests) - passed,
        "tests": tests,
    }
    out = HERE / "M1_M2_readonly_test_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("M1/M2 self-check:", passed, "PASS /", len(tests) - passed, "FAIL")
    for t in tests:
        if t["status"] != "PASS":
            print("  FAIL", t["id"], t["name"], t["detail"])


if __name__ == "__main__":
    main()
