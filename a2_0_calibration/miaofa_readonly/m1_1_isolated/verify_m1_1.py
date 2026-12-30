# -*- coding: utf-8 -*-
"""M1.1 隔离自检：逐条清单完整性、确定性、独立源精确匹配与生产边界。"""
from __future__ import annotations

import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import m1_1_audit as A

RESULTS = []


def ck(name, cond, detail=""):
    RESULTS.append({"name": name, "pass": bool(cond), "detail": str(detail)})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail) if detail else ""))


def main():
    rec_path = os.path.join(HERE, "M1_1_audit_records.jsonl")
    sum_path = os.path.join(HERE, "M1_1_audit_summary.json")
    lead_before = A.sha256_file(A.LEAD_PATH)
    raw_before = A.sha256_file(A.RAW_PATH)

    records = [json.loads(x) for x in open(rec_path, encoding="utf-8")]
    summary = json.load(open(sum_path, encoding="utf-8"))
    ck("V01 逐条清单与汇总一致",
       len(records) == summary["regenerated_records"] == 1836
       and len(set(r["code"] for r in records)) == summary["regenerated_affected_codes"] == 442)

    required = ("code", "trade_date", "field", "detection_reason", "original_amount",
                "adjusted_amount", "source_file", "source_sha256",
                "independent_file_sha256", "independent_bar_present", "classification",
                "confirmed_suspension")
    ck("V02 每条记录字段齐全（代码/日期/字段/依据/源文件 SHA）",
       all(all(k in r for k in required) for r in records))
    ck("V03 全部记录均完成独立 .day 精确匹配",
       all(bool(r["independent_file_sha256"]) for r in records)
       and all(r["independent_bar_present"] is False for r in records)
       and all(r["classification"] == "无行情记录但原因未确认" for r in records),
       summary["classification_counts"])
    ck("V04 未凭无 .day 记录认定停牌，确认停牌=0",
       summary["confirmed_suspension_count"] == 0
       and all(r["confirmed_suspension"] is False for r in records))
    ck("V05 生产 confirmed_count / audit_status 未改",
       summary["production_summary"]["confirmed_count"] == 0
       and summary["production_summary"]["audit_status"] == "suspected_only_not_cross_validated"
       and summary["production_summary"]["suspected_count"] == 1332)
    ck("V06 判据直接复用生产函数且无 TQ 会话调用",
       summary["heuristic_source_sha256"] == A.sha256_file(
           os.path.join(A.MIAOFA, "python", "sector_breadth.py"))
       and "tq_feed" not in open(os.path.abspath(A.__file__), encoding="utf-8").read())

    regen, regen_sum = A.build_audit()
    h1 = hashlib.sha256(open(rec_path, "rb").read()).hexdigest()
    h2 = hashlib.sha256(json.dumps(
        regen, ensure_ascii=False, separators=(",", ":")).join(["", ""]).encode("utf-8")).hexdigest()
    ck("V07 重建确定性（同输入同输出）",
       regen == records and regen_sum == summary,
       {"file_sha256": h1, "regen_sha256": h2})

    ck("V08 生产输入 SHA 前后不变",
       A.sha256_file(A.LEAD_PATH) == lead_before
       and A.sha256_file(A.RAW_PATH) == raw_before,
       {"industry_leadership.json": lead_before[:16], "_mbi_raw.npz": raw_before[:16]})

    report = {
        "stage": "M1.1 isolated",
        "pass": sum(1 for x in RESULTS if x["pass"]),
        "fail": sum(1 for x in RESULTS if not x["pass"]),
        "cases": RESULTS,
        "audit_records_sha256": h1,
        "production_summary": summary["production_summary"],
    }
    with open(os.path.join(HERE, "M1_1_test_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\nSUMMARY %d PASS / %d FAIL" % (report["pass"], report["fail"]))
    return 0 if report["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
