# -*- coding: utf-8 -*-
"""A2.0 只读回放自检（不触碰生产）。输出 A2_0_test_report.json。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROD = Path("C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar")
EVID = ROOT / "artifacts/production_validation/v95.3"


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    d = json.loads((HERE / "a2_0_replay_results.json").read_text(encoding="utf-8"))
    ev3 = json.loads((EVID / "day_3_data_quality.json").read_text(encoding="utf-8"))
    tests = []

    def add(tid, name, ok, detail):
        tests.append({"id": tid, "name": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    # T01 生产输入 SHA 与回放记录一致
    same_input = all(sha256_file(PROD / k) == v for k, v in d["input_sha256"].items())
    add("T01", "replay_input_sha256_matches_production", same_input, d["input_sha256"])

    # T02 验收基线冻结的全部生产输入 SHA 未被 A2.0 改动
    frozen = ev3["input_files"]
    diffs = {k: {"recorded": v["sha256"], "now": sha256_file(Path(v["path"]))}
             for k, v in frozen.items() if sha256_file(Path(v["path"])) != v["sha256"]}
    add("T02", "v95_3_day3_frozen_production_inputs_unchanged", not diffs, {"changed": diffs, "checked_files": len(frozen)})

    # T03 契约 v0.1 原样 D1 恒阻断
    as_is = d["as_is_v01"]["overall_grade_counts"]
    add("T03", "contract_v01_prec_defect_detected", as_is["INCOMPLETE"] == d["trading_days"],
        {"grade_counts": as_is, "prec_valid_total": d["contract_defects"][0]["fact"]})

    # T04 修正 D1 后等级分布
    p = d["patched_d1_removed"]["overall_grade_counts"]
    add("T04", "patched_d1_grade_distribution", p["COMPLETE"] == 334 and p["PARTIAL"] == 53
        and p["INCOMPLETE"] == 0 and p["UNKNOWN"] == 0, p)

    # T05 旧 need_days 漏判
    lc = d["legacy_need_days_comparison"]
    add("T05", "legacy_need_days_missed_partial_days", lc["days_missed_by_legacy"] == 53
        and lc["days_legacy_would_fetch"] == 0, lc)

    # T06 阈值单调性
    mono = True
    for m, scan in d["patched_d1_removed"]["threshold_scan"].items():
        seq = [scan["by_complete_at_partial95_sample090"][str(c)]["COMPLETE"]
               for c in (99.5, 99.0, 98.5, 98.0, 97.5, 97.0, 96.0, 95.0, 92.0, 90.0)]
        if any(seq[i] > seq[i + 1] for i in range(len(seq) - 1)):
            mono = False
    add("T06", "threshold_monotonicity", mono, "complete 阈值升序时 COMPLETE 天数单调不增")

    # T07 99% 门槛过严
    c99 = d["patched_d1_removed"]["threshold_scan"]["amount_breadth"]["by_complete_at_partial95_sample090"]["99.0"]["COMPLETE"]
    add("T07", "global_99pct_rejected_by_history_distribution", c99 < d["trading_days"] * 0.5,
        {"complete_days_at_99pct": c99, "total_days": d["trading_days"]})

    # T08 合成压力回放拦住验证日量级缺失
    stress = d["synthetic_stress_replay"]
    ok_stress = all(
        x["synthetic_grade_patched_d1"] == "INCOMPLETE"
        and all(x["synthetic_metric_grades_patched_d1"][m] == "INCOMPLETE"
                for m in ("amount_breadth", "volume_turn", "limit_and_raw_price", "portfolio_simulation"))
        for x in stress
    )
    add("T08", "synthetic_stress_blocks_validation_day_scale_missing", ok_stress,
        [{k: x[k] for k in ("date", "synthetic_grade_patched_d1", "synthetic_coverage_pct_patched_d1")}
         for x in stress])

    # T09 验证日证据与当前缓存回填差异
    vd = d["validation_day_evidence_comparison"]
    ok_vd = (vd[0]["verification_day_evidence"]["partial_evidence_grade"] == "INCOMPLETE"
             and vd[1]["verification_day_evidence"]["partial_evidence_grade"] == "INCOMPLETE"
             and vd[0]["current_cache_replay_patched_d1"]["grade"] == "COMPLETE"
             and vd[1]["current_cache_replay_patched_d1"]["grade"] == "COMPLETE"
             and vd[2]["verification_day_evidence"]["partial_evidence_grade"] == "COMPLETE")
    add("T09", "validation_day_vs_backfilled_cache_distinction", ok_vd,
        [{"date": x["date"],
          "partial_evidence_grade": x["verification_day_evidence"]["partial_evidence_grade"],
          "current_cache_grade": x["current_cache_replay_patched_d1"]["grade"]}
         for x in vd])

    # T10 缺陷清单完整
    ids = {x["id"] for x in d["contract_defects"]}
    add("T10", "contract_defect_register_complete",
        ids == {"D1_PREC_REQUIRED_BUT_ALL_NAN", "D2_NO_EXPLICIT_ATTRIBUTION_STATUS",
                "D3_LONG_WINDOW_250D_NOT_WINDOWED", "D4_NO_FROZEN_DAILY_SNAPSHOT"},
        sorted(ids))

    passed = sum(1 for t in tests if t["status"] == "PASS")
    report = {
        "phase": "A2.0", "readonly": True, "production_written": False,
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "total": len(tests), "passed": passed, "failed": len(tests) - passed,
        "tests": tests,
    }
    out = HERE / "A2_0_test_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("A2.0 self-check:", passed, "PASS /", len(tests) - passed, "FAIL")
    for t in tests:
        if t["status"] != "PASS":
            print("  FAIL", t["id"], t["name"], t["detail"])


if __name__ == "__main__":
    main()
