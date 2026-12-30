# -*- coding: utf-8 -*-
"""A1 故障注入测试（隔离，不接生产、不写生产目录）"""
from __future__ import annotations

import json
import os
import sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import a1_quality_contract as QC
import a1_backfill as BF

OUT = "C:/Users/Jerry/WorkBuddy/2026-12-24-19-15-46/artifacts/production_validation/v95.3/A1_test_report.json"
AUDIT = os.path.join(HERE, "a1_backfill_audit.jsonl")
N, T = 1000, 3
AXIS = ["2026-12-28", "2026-12-29", "2026-12-30"]
CODES = ["sh%06d" % (600000 + i) for i in range(N)]
CASES = []


def case(cid, name, ok, detail):
    CASES.append({"id": cid, "name": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    if not ok:
        raise AssertionError("%s %s FAILED: %s" % (cid, name, detail))


def base():
    arr = np.zeros((N, T, 4), dtype=np.float64)
    ext = np.zeros((N, T, 6), dtype=np.float64)
    raw = np.zeros((N, T), dtype=np.float64)
    arr[:, :, 0:4] = 10.0
    ext[:, :, 0] = 1e8
    ext[:, :, 1] = 1e4
    ext[:, :, 2] = 1.0
    ext[:, :, 3] = 9.9
    raw[:, :] = 10.0
    return arr, ext, raw


def nan_amt(ext, idx, j=2):
    ext[idx, j, 0:3] = np.nan


# T01 缺失率低于 50% 但影响核心指标
arr, ext, raw = base()
nan_amt(ext, np.arange(250))
ev = QC.evaluate_contract(arr, ext, raw)
case("T01", "缺失率25%(<50%)但核心指标不可信",
     (QC.legacy_need_days(0.25) is False) and
     ev["metric_grades"]["amount_breadth"] == QC.GRADE_INCOMPLETE and
     ev["grade"] == QC.GRADE_INCOMPLETE and
     ev["publish_policy"] == QC.PUBLISH_POLICY[QC.GRADE_INCOMPLETE],
     {"legacy_need_days_25pct": False, "overall_grade": ev["grade"],
      "amount_breadth_grade": ev["metric_grades"]["amount_breadth"],
      "amount_coverage_pct": ev["metric_details"]["amount_breadth"]["coverage_pct"]})

# T02 整根 raw bar 缺失
arr, ext, raw = base()
idx = np.arange(10)
arr[idx, 2, :] = np.nan
ext[idx, 2, 0:3] = np.nan
raw[idx, 2] = np.nan
ev = QC.evaluate_contract(arr, ext, raw)
case("T02", "整根 raw bar 缺失与停牌不可混同",
     ev["missing_class_counts"]["RAW_BAR_MISSING"] == 10 and
     ev["metric_grades"]["price_ma_breadth"] == QC.GRADE_COMPLETE and
     "未提供外部停牌标记" in " ".join(ev["notes"]),
     {"RAW_BAR_MISSING": ev["missing_class_counts"]["RAW_BAR_MISSING"],
      "price_ma_breadth": ev["metric_grades"]["price_ma_breadth"]})

# T03 raw_close 缺失但 qfq close 存在
arr, ext, raw = base()
raw[np.arange(30), 2] = np.nan
ev = QC.evaluate_contract(arr, ext, raw)
case("T03", "raw_close 缺失但 qfq close 存在（影响涨跌停/参考价）",
     ev["missing_class_counts"]["RAW_CLOSE_MISSING"] == 30 and
     ev["metric_grades"]["price_ma_breadth"] == QC.GRADE_COMPLETE and
     ev["metric_grades"]["limit_and_raw_price"] == QC.GRADE_PARTIAL,
     {"RAW_CLOSE_MISSING": ev["missing_class_counts"]["RAW_CLOSE_MISSING"],
      "limit_and_raw_price": ev["metric_grades"]["limit_and_raw_price"],
      "coverage_pct": ev["metric_details"]["limit_and_raw_price"]["coverage_pct"]})

# T04 amount/volume/turn 同时缺失
arr, ext, raw = base()
nan_amt(ext, np.arange(35))
ev = QC.evaluate_contract(arr, ext, raw)
case("T04", "amount/volume/turn 同时缺失",
     ev["missing_class_counts"]["AMOUNT_FIELDS_MISSING"] == 35 and
     ev["metric_grades"]["amount_breadth"] == QC.GRADE_PARTIAL and
     ev["metric_grades"]["price_ma_breadth"] == QC.GRADE_COMPLETE,
     {"AMOUNT_FIELDS_MISSING": ev["missing_class_counts"]["AMOUNT_FIELDS_MISSING"],
      "amount_breadth": ev["metric_grades"]["amount_breadth"]})

# T05 真实零成交不等于缺失
arr, ext, raw = base()
idx = np.arange(5)
ext[idx, 2, 0] = 0.0
ext[idx, 2, 1] = 0.0
ext[idx, 2, 2] = 0.0
ev = QC.evaluate_contract(arr, ext, raw)
pl = BF.plan_backfill(ext, raw, AXIS, "2026-12-30", codes=CODES)
case("T05", "真实零成交非缺失且不进入补抓计划",
     ev["missing_class_counts"]["TRUE_ZERO_VOLUME"] == 5 and
     ev["metric_details"]["amount_breadth"]["coverage_pct"] == 100.0 and
     pl["target_cell_count"] == 0,
     {"TRUE_ZERO_VOLUME": ev["missing_class_counts"]["TRUE_ZERO_VOLUME"],
      "plan_targets": pl["target_cell_count"]})

# T06 停牌显式标记
arr, ext, raw = base()
idx = np.arange(4)
arr[idx, 2, :] = np.nan
ext[idx, 2, 0:3] = np.nan
raw[idx, 2] = np.nan
flags = np.zeros(N, dtype=bool)
flags[idx] = True
ev = QC.evaluate_contract(arr, ext, raw, suspension_flags=flags)
pl = BF.plan_backfill(ext, raw, AXIS, "2026-12-30", codes=CODES, suspension_flags=flags)
case("T06", "外部停牌标记与缺失分离",
     ev["missing_class_counts"]["SUSPENDED"] == 4 and
     ev["missing_class_counts"]["RAW_BAR_MISSING"] == 0 and
     pl["target_cell_count"] == 0,
     {"SUSPENDED": ev["missing_class_counts"]["SUSPENDED"], "plan_targets": pl["target_cell_count"]})

# T07 数据源部分返回 + T08 历史回填审计
arr, ext, raw = base()
nan_amt(ext, np.arange(10), j=1)
plan = BF.plan_backfill(ext, raw, AXIS, "2026-12-29", codes=CODES,
                        fields=("amount", "volume", "turn"))
fetched = {CODES[i]: {"amount": 2e8, "volume": 2e4, "turn": 1.5} for i in range(6)}
e2, r2, au = BF.apply_backfill(ext, raw, plan, fetched,
                               published_snapshot_sha="sha256:published_day2",
                               audit_path=AUDIT)
still_nan_after = int(np.isnan(e2[6:10, 1, 0]).sum())
case("T07", "数据源部分返回：只补返回部分，其余保留 NaN",
     au["changed_cell_count"] == 18 and au["still_missing_count"] == 12 and
     still_nan_after == 4 and au["ext_sha_changed"] and not au["no_imputation"] is False,
     {"changed": au["changed_cell_count"], "still_missing": au["still_missing_count"],
      "remaining_nan_amount": still_nan_after})

case("T08", "历史回填前后 SHA 与审计记录",
     plan["is_history"] is True and au["is_history"] is True and
     au["history_change_affects_published"] is True and
     au["pre_ext_sha256"] != au["post_ext_sha256"] and
     au["published_snapshot_sha256"] == "sha256:published_day2" and
     os.path.exists(AUDIT),
     {"pre_ext_sha256": au["pre_ext_sha256"][:16], "post_ext_sha256": au["post_ext_sha256"][:16],
      "history_change_affects_published": au["history_change_affects_published"],
      "audit_records": sum(1 for _ in open(AUDIT, encoding="utf-8"))})

# T09 重复补抓幂等
plan2 = BF.plan_backfill(e2, r2, AXIS, "2026-12-29", codes=CODES,
                         fields=("amount", "volume", "turn"))
e3, r3, au3 = BF.apply_backfill(e2, r2, plan2, fetched)
case("T09", "重复补抓幂等（0 变更、SHA 不变）",
     au3["changed_cell_count"] == 0 and
     au3["post_ext_sha256"] == BF.sha256_array(e2),
     {"changed": au3["changed_cell_count"], "sha_unchanged": au3["post_ext_sha256"] == BF.sha256_array(e2)})

# T10 已有有效数据被意外覆盖的防护（计划后该单元格已被其他流程补齐）
arr, ext, raw = base()
nan_amt(ext, np.arange(5), j=2)
plan = BF.plan_backfill(ext, raw, AXIS, "2026-12-30", codes=CODES,
                        fields=("amount", "volume", "turn"))
ext_t10 = ext.copy()
ext_t10[0, 2, 0] = 1e8  # 模拟计划生成后、补抓写入前已有有效值
evil_fetched = {CODES[i]: {"amount": 9e8, "volume": 9e4, "turn": 9.0} for i in range(5)}
e4, r4, au4 = BF.apply_backfill(ext_t10, raw, plan, evil_fetched)
case("T10", "已有有效数据不被补抓覆盖",
     au4["prevented_overwrite_count"] == 1 and
     e4[0, 2, 0] == 1e8 and
     au4["pre_ext_sha256"] != au4["post_ext_sha256"] and
     au4["preserved_existing_count"] == 1,
     {"prevented_overwrites": au4["prevented_overwrite_count"],
      "existing_amount_preserved": float(e4[0, 2, 0]),
      "other_missing_still_filled": au4["changed_cell_count"]})

# T11 补抓失败保留缺失状态
e5, r5, au5 = BF.apply_backfill(ext, raw, plan, {})
case("T11", "补抓失败保留缺失状态（不插值）",
     au5["changed_cell_count"] == 0 and au5["still_missing_count"] == 15 and
     au5["pre_ext_sha256"] == au5["post_ext_sha256"] and
     bool(np.isnan(e5[0:5, 2, 0]).all()),
     {"changed": au5["changed_cell_count"], "still_missing": au5["still_missing_count"],
      "sha_unchanged": au5["pre_ext_sha256"] == au5["post_ext_sha256"]})

# T12 UNKNOWN 状态
ev_u = QC.evaluate_contract(arr, None, raw)
case("T12", "输入不可读判 UNKNOWN 并 fail-closed",
     ev_u["grade"] == QC.GRADE_UNKNOWN and
     ev_u["publish_policy"] == QC.PUBLISH_POLICY[QC.GRADE_UNKNOWN] and
     ev_u["unavailable_inputs"] == ["ext.npy"],
     {"grade": ev_u["grade"], "unavailable": ev_u["unavailable_inputs"]})

# T13 非法补抓值拒绝（负/Inf）
bad = {CODES[i]: {"amount": -5.0, "volume": float("inf"), "turn": 1.0} for i in range(5)}
e6, r6, au6 = BF.apply_backfill(ext, raw, plan, bad)
case("T13", "拒绝负值/Inf 且不伪造成交额",
     au6["rejected_count"] >= 10 and
     au6["changed_cell_count"] == 5 and  # 仅 turn 合法
     bool(np.isnan(e6[0:5, 2, 0]).all()) and bool(np.isnan(e6[0:5, 2, 1]).all()),
     {"rejected": au6["rejected_count"], "changed_only_valid_turn": au6["changed_cell_count"]})

# T14 分指标独立门槛
arr, ext, raw = base()
nan_amt(ext, np.arange(30))  # 3% 成交额字段缺失
ev_a = QC.evaluate_contract(arr, ext, raw)
arr2, ext2, raw2 = base()
arr2[np.arange(60), 2, 3] = np.nan  # 6% 仅 qfq close 缺失，成交额仍有效
ev_p = QC.evaluate_contract(arr2, ext2, raw2)
case("T14", "分指标独立评级（成交额缺失 vs 价格缺失）",
     ev_a["metric_grades"]["amount_breadth"] == QC.GRADE_PARTIAL and
     ev_a["metric_grades"]["price_ma_breadth"] == QC.GRADE_COMPLETE and
     ev_p["metric_grades"]["price_ma_breadth"] == QC.GRADE_INCOMPLETE and
     ev_p["metric_grades"]["amount_breadth"] == QC.GRADE_COMPLETE,
     {"amount_only": {k: v for k, v in ev_a["metric_grades"].items() if k in ("amount_breadth", "price_ma_breadth")},
      "bar_missing": {k: v for k, v in ev_p["metric_grades"].items() if k in ("amount_breadth", "price_ma_breadth")}})

report = {
    "report_version": "A1-test-report/1",
    "scope": "隔离故障注入测试；未触碰生产采集流程、生产缓存与线上发布",
    "module_versions": ["A1-data-quality-contract/0.1-proposed", "A1-targeted-backfill/0.1-proposed"],
    "test_count": len(CASES),
    "pass_count": sum(1 for c in CASES if c["status"] == "PASS"),
    "fail_count": sum(1 for c in CASES if c["status"] == "FAIL"),
    "no_imputation": True,
    "cases": CASES,
    "required_scenarios_coverage": {
        "缺失率低于50%但影响核心指标": "T01",
        "整根 raw bar 缺失": "T02",
        "raw_close 缺失但 qfq close 存在": "T03",
        "amount/volume/turn 同时缺失": "T04",
        "真实零成交": "T05",
        "停牌": "T06",
        "数据源部分返回": "T07",
        "历史回填": "T08",
        "重复补抓": "T09",
        "补抓后已有有效数据被意外覆盖": "T10",
        "补抓失败保留缺失状态": "T11",
        "UNKNOWN 状态": "T12",
        "非法值拒绝/不插值": "T13",
        "分指标独立门槛": "T14",
    },
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8", newline="\n") as f:
    json.dump(report, f, ensure_ascii=False, indent=2)
print(json.dumps({"tests": report["test_count"], "pass": report["pass_count"], "fail": report["fail_count"]}, ensure_ascii=False))
