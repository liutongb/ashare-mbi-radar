# -*- coding: utf-8 -*-
"""A2.0 历史回放与阈值标定（只读、隔离、不写生产）。

输入：生产 radar 目录的 arr.npy / ext.npy / raw_close.npy / meta.json，
      以及 v95.3 三日验收的 day_N_data_quality.json（只读证据）。
输出：仅写本目录 a2_0_replay_results.json。

严格边界：
- 不 import 任何生产脚本；仅 import 隔离的 a1_data_integrity/a1_quality_contract.py。
- 不修改、不覆盖、不回写生产数组或线上文件；生产数组以 mmap_mode='r' 打开。
- 不插值、不补数、不把 NaN 当 0；任何“示意估计”均显式标注为敏感性代理，禁止用于回填。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "a1_data_integrity"))
import a1_quality_contract as QC  # noqa: E402

PROD = Path("C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar")
EVID = ROOT / "artifacts/production_validation/v95.3"
OUT = HERE / "a2_0_replay_results.json"

COMPLETE_GRID = (99.5, 99.0, 98.5, 98.0, 97.5, 97.0, 96.0, 95.0, 92.0, 90.0)
PARTIAL_GRID = (97.0, 95.0, 92.0, 90.0, 88.0, 85.0, 80.0)
SAMPLE_GRID = (0.90, 0.85, 0.80, 0.75)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pct(n: float, d: float) -> float:
    return round(100.0 * n / max(1, d), 3)


def quantile_stats(values):
    a = np.asarray(values, dtype=np.float64)
    if a.size == 0:
        return {}
    return {
        "min": round(float(a.min()), 3),
        "p05": round(float(np.percentile(a, 5)), 3),
        "p25": round(float(np.percentile(a, 25)), 3),
        "median": round(float(np.percentile(a, 50)), 3),
        "p75": round(float(np.percentile(a, 75)), 3),
        "p95": round(float(np.percentile(a, 95)), 3),
        "max": round(float(a.max()), 3),
        "mean": round(float(a.mean()), 3),
    }


def grade_counts(grades):
    out = {g: 0 for g in QC.GRADES}
    for g in grades:
        out[g] += 1
    return out


def field_ok_matrices(arr, ext, raw, j):
    """按 A1 契约 v0.1 的字段口径计算当日各字段有效布尔向量。"""
    return {
        "close": QC._finite_pos(arr[:, j, 3]),
        "raw_close": QC._finite_pos(raw[:, j]),
        "amount": QC._finite_nonneg(ext[:, j, 0]),
        "volume": QC._finite_nonneg(ext[:, j, 1]),
        "turn": QC._finite_nonneg(ext[:, j, 2]),
        "prec": QC._finite_pos(ext[:, j, 3]),
    }


def evaluate_patched(ok_by_day, n, t, reqs, axis, daily):
    """在逐日字段有效布尔向量上，对修正 D1 后的契约精确重算等级（不触碰生产）。"""
    coverage = {m: [] for m in reqs}
    grades = {m: [] for m in reqs}
    overall = []
    day_rows = []
    for j in range(t):
        row_cov = {}
        row_grade = {}
        for m, req in reqs.items():
            ok = np.ones(n, dtype=bool)
            for f in req["fields"]:
                ok &= ok_by_day[j][f]
            cov_pct = pct(int(ok.sum()), n)
            g = QC._grade_for(cov_pct, int(ok.sum()), req, n)
            coverage[m].append(cov_pct)
            grades[m].append(g)
            row_cov[m] = cov_pct
            row_grade[m] = g
        og = QC.worst_grade(list(row_grade.values()))
        overall.append(og)
        day_rows.append({
            "index": j, "date": axis[j], "grade": og,
            "metric_grades": row_grade, "coverage_pct": row_cov,
        })
    return coverage, grades, overall, day_rows


def summarize(coverage, grades, overall, reqs, t, n):
    distribution = {
        m: {
            "coverage_pct": quantile_stats(coverage[m]),
            "grade_counts": grade_counts(grades[m]),
            "complete_min_pct_initial": reqs[m]["complete_min_pct"],
            "partial_min_pct_initial": reqs[m]["partial_min_pct"],
            "min_effective_sample_ratio_initial": reqs[m]["min_effective_sample_ratio"],
        }
        for m in reqs
    }
    threshold_scan = {}
    for m, req in reqs.items():
        cov = np.asarray(coverage[m], dtype=np.float64)
        eff = np.round(cov / 100.0 * n).astype(int)
        grid_size = 0
        by_complete = {}
        for c in COMPLETE_GRID:
            g_at_p95 = []
            for k in range(t):
                if eff[k] < int(round(n * 0.90)):
                    g_at_p95.append(QC.GRADE_INCOMPLETE)
                elif cov[k] >= c:
                    g_at_p95.append(QC.GRADE_COMPLETE)
                elif cov[k] >= 95.0:
                    g_at_p95.append(QC.GRADE_PARTIAL)
                else:
                    g_at_p95.append(QC.GRADE_INCOMPLETE)
            by_complete[str(c)] = grade_counts(g_at_p95)
        for c in COMPLETE_GRID:
            for p in PARTIAL_GRID:
                if p >= c:
                    continue
                grid_size += len(SAMPLE_GRID)
        representative = []
        for c, p, s in ((99.0, 95.0, 0.90), (98.0, 95.0, 0.90), (98.0, 92.0, 0.90),
                        (97.0, 92.0, 0.90), (95.0, 90.0, 0.85), (90.0, 85.0, 0.80)):
            gc = []
            for k in range(t):
                if eff[k] < int(round(n * s)):
                    gc.append(QC.GRADE_INCOMPLETE)
                elif cov[k] >= c:
                    gc.append(QC.GRADE_COMPLETE)
                elif cov[k] >= p:
                    gc.append(QC.GRADE_PARTIAL)
                else:
                    gc.append(QC.GRADE_INCOMPLETE)
            representative.append({
                "complete_min_pct": c, "partial_min_pct": p,
                "min_effective_sample_ratio": s, "grade_counts": grade_counts(gc),
            })
        threshold_scan[m] = {
            "grid_size": grid_size,
            "representative": representative,
            "by_complete_at_partial95_sample090": by_complete,
        }
    return {"overall_grade_counts": grade_counts(overall),
            "metric_distribution": distribution,
            "threshold_scan": threshold_scan}


def main():
    meta = json.loads((PROD / "meta.json").read_text(encoding="utf-8"))
    axis = meta["axis"]
    arr = np.load(PROD / "arr.npy", mmap_mode="r")
    ext = np.load(PROD / "ext.npy", mmap_mode="r")
    raw = np.load(PROD / "raw_close.npy", mmap_mode="r")
    n, t, _ = arr.shape
    assert t == len(axis) and ext.shape[:2] == (n, t) and raw.shape == (n, t)

    input_sha = {
        name: sha256_file(PROD / name)
        for name in ("arr.npy", "ext.npy", "raw_close.npy", "meta.json")
    }

    reqs_v01 = QC.METRIC_REQUIREMENTS
    # D1 修正假设：prec 全 NaN 且 v95.2.1 已有 _prev_ref_matrix 回退，故从必需字段移除，单独观测
    reqs_patched = {k: dict(v) for k, v in reqs_v01.items()}
    reqs_patched["limit_and_raw_price"] = dict(reqs_v01["limit_and_raw_price"], fields=("raw_close",))
    reqs_patched["portfolio_simulation"] = dict(reqs_v01["portfolio_simulation"],
                                                fields=("amount", "raw_close"))

    field_cov = {f: [] for f in ("close", "raw_close", "amount", "volume", "turn", "prec")}
    ok_by_day = []
    daily = []
    cov_v01 = {m: [] for m in reqs_v01}
    grades_v01 = {m: [] for m in reqs_v01}
    overall_v01 = []

    for j in range(t):
        ok = field_ok_matrices(arr, ext, raw, j)
        ok_by_day.append(ok)
        for f, vec in ok.items():
            field_cov[f].append(pct(int(vec.sum()), n))
        res = QC.evaluate_contract(arr, ext, raw, day_index=j)
        amt_frac = 1.0 - res["metric_details"]["amount_breadth"]["coverage_pct"] / 100.0
        for m in reqs_v01:
            cov_v01[m].append(res["metric_details"][m]["coverage_pct"])
            grades_v01[m].append(res["metric_grades"][m])
        overall_v01.append(res["grade"])
        daily.append({
            "index": j, "date": axis[j], "grade_as_is_v01": res["grade"],
            "metric_grades_as_is_v01": res["metric_grades"],
            "coverage_pct": {m: res["metric_details"][m]["coverage_pct"] for m in reqs_v01},
            "missing_class_counts": res["missing_class_counts"],
            "legacy_need_days": QC.legacy_need_days(amt_frac),
        })

    as_is = summarize(cov_v01, grades_v01, overall_v01, reqs_v01, t, n)
    cov_p, grades_p, overall_p, daily_p = evaluate_patched(ok_by_day, n, t, reqs_patched, axis, daily)
    patched = summarize(cov_p, grades_p, overall_p, reqs_patched, t, n)
    for j, row in enumerate(daily_p):
        daily[j]["grade_patched_d1"] = row["grade"]
        daily[j]["metric_grades_patched_d1"] = row["metric_grades"]

    # --- 指标敏感性/失真代理 ---
    distortion = {}
    for m, field in (("amount_breadth", "amount"),
                     ("price_ma_breadth", "close"),
                     ("limit_and_raw_price", "raw_close")):
        vals = []
        for j in range(t):
            cov = field_cov[field][j]
            miss = n - int(round(cov / 100.0 * n))
            valid = n - miss
            vals.append({
                "date": axis[j], "coverage_pct": cov, "missing_count": miss,
                "aggregate_underestimate_proxy_pct": round(100.0 * miss / max(1, valid), 3),
            })
        distortion[m] = {
            "field": field,
            "proxy_definition": "missing_count / valid_count（假设缺失单元格与有效单元格同分布，仅作敏感性示意，禁止用于回填）",
            "distribution_pct": quantile_stats([x["aggregate_underestimate_proxy_pct"] for x in vals]),
            "worst_5_days": sorted(vals, key=lambda x: -x["aggregate_underestimate_proxy_pct"])[:5],
        }

    # --- 契约诊断 ---
    prec_valid_total = sum(int(round(v / 100.0 * n)) for v in field_cov["prec"])
    assert prec_valid_total == 0, "prec 全轴应为 0，需重新审查"
    defects = [
        {
            "id": "D1_PREC_REQUIRED_BUT_ALL_NAN", "severity": "P0_contract_defect",
            "fact": "ext[:,:,3] prec 全轴有效值=0/%d，但契约字段列表包含 prec" % (n * t),
            "affected_metrics": [m for m in reqs_v01 if "prec" in reqs_v01[m]["fields"]],
            "consequence": "按契约 v0.1 原样，387/387 个交易日恒为 INCOMPLETE，任何阈值都无法产出 COMPLETE；契约文档声称 prec 可降级与实现不一致",
            "recommendation": "A2.1 将 prec 从必需字段移出，作为独立可选降级指标报告；prec 恢复采集单列排查（不混入 A1 主线）",
        },
        {
            "id": "D2_NO_EXPLICIT_ATTRIBUTION_STATUS", "severity": "P0_contract_defect",
            "fact": "未提供外部停牌标记与源不提供标记，契约仅把 notes 写为提示，未输出显式 attribution_status",
            "affected_days_count": sum(1 for d in daily if d["grade_patched_d1"] == QC.GRADE_COMPLETE
                                       and (d["missing_class_counts"]["RAW_BAR_MISSING"]
                                            + d["missing_class_counts"]["AMOUNT_FIELDS_MISSING"]
                                            + d["missing_class_counts"]["FIELD_PARTIAL_MISSING"]
                                            + d["missing_class_counts"]["PRICE_MISSING_ONLY"]
                                            + d["missing_class_counts"]["RAW_CLOSE_MISSING"]) > 0),
            "consequence": "未归因的缺失可与 COMPLETE 并存，下游可能误读为‘缺失原因已查清’；现有做法未臆断为停牌，但缺少 fail-closed 的归因状态字段",
            "recommendation": "A2.1 新增 attribution_status=UNKNOWN（无外部证据时）及发布约束：未归因缺失不得自动升级为 COMPLETE 发布",
        },
        {
            "id": "D3_LONG_WINDOW_250D_NOT_WINDOWED", "severity": "P1_contract_doc_mismatch",
            "fact": "long_window_250d 声明依赖 250 日 close 窗口，evaluate_contract 实际只检查当日 close",
            "consequence": "历史 250 日窗口内 NaN 不计入评级，文档与实现不一致",
            "recommendation": "A2.1 明确口径：实现 250 日窗口有效样本率，或改名并注明仅报告预热样本",
        },
        {
            "id": "D4_NO_FROZEN_DAILY_SNAPSHOT", "severity": "P0_evidence_gap",
            "fact": "生产缓存会被次日 12 根 K 线窗口静默回填；12/28、12/29 验证日质量状态在当前缓存中已被覆盖",
            "consequence": "当前缓存回放只能反映‘回填后视角’，无法完整重建历史当日真实质量等级",
            "recommendation": "A2.1 新增每日只读质量快照冻结（逐指标覆盖率+缺失分类+输入 SHA），保证历史审计可复现",
        },
    ]

    # --- 旧 need_days 漏判对照（以 patched 等级评估） ---
    legacy_missed = [
        {"date": d["date"], "grade_patched_d1": d["grade_patched_d1"],
         "amount_coverage_pct": d["coverage_pct"]["amount_breadth"],
         "raw_close_coverage_pct": d["coverage_pct"]["limit_and_raw_price"]}
        for d in daily
        if not d["legacy_need_days"]
        and d["grade_patched_d1"] in (QC.GRADE_INCOMPLETE, QC.GRADE_PARTIAL)
    ]
    legacy_comparison = {
        "legacy_rule": "radar_update_v2.py:131 amount_nan_fraction > 0.5",
        "days_total": t,
        "days_legacy_would_fetch": sum(1 for d in daily if d["legacy_need_days"]),
        "days_missed_by_legacy": len(legacy_missed),
        "missed_samples": legacy_missed[:15],
    }

    # --- 验证日证据对照 ---
    vday = []
    for i, date in enumerate(("2026-12-28", "2026-12-29", "2026-12-30"), start=1):
        ev = json.loads((EVID / f"day_{i}_data_quality.json").read_text(encoding="utf-8"))
        now = next(d for d in daily if d["date"] == date)
        ev_close = ev["close"]["valid_positive"]
        ev_raw = ev["raw_close"]["valid_positive"]
        ev_amt = ev["amount"]["coverage"]
        lo = min(ev_close, ev_raw, ev_amt)
        partial_evidence_grade = (
            QC.GRADE_INCOMPLETE if lo < int(round(n * 0.90))
            else (QC.GRADE_COMPLETE if lo >= 0.98 * n else QC.GRADE_PARTIAL)
        )
        vday.append({
            "date": date,
            "verification_day_evidence": {
                "close_valid": ev_close, "raw_close_valid": ev_raw, "amount_valid": ev_amt,
                "amount_coverage_pct": ev["amount"]["coverage_pct"],
                "input_version_id": ev["input_version_id"],
                "partial_evidence_grade": partial_evidence_grade,
                "note": "仅基于验证日 JSON 汇总字段的保守下界；缺少逐股数组快照，缺失分类=UNKNOWN，不可视为完整契约评级",
            },
            "current_cache_replay_patched_d1": {
                "grade": now["grade_patched_d1"],
                "coverage_pct": now["coverage_pct"],
                "missing_class_counts": now["missing_class_counts"],
                "note": "当前缓存已含次日 12 根 K 线窗口的无意回填，与验证日当时数据不同",
            },
        })

    # --- 合成压力回放（按验证日缺失数量反演，非历史证据） ---
    stress = []
    for date, miss_amount, miss_raw in (("2026-12-28", 1233, 1140), ("2026-12-29", 1381, 1290)):
        j = next(d["index"] for d in daily if d["date"] == date)
        a = np.array(arr[:, j, :], dtype=np.float64)
        e = np.array(ext[:, j, :], dtype=np.float64)
        r = np.array(raw[:, j], dtype=np.float64)
        rng = np.random.default_rng(20261230)
        idx_amt = rng.choice(n, size=miss_amount, replace=False)
        e[idx_amt, 0] = np.nan
        e[idx_amt, 1] = np.nan
        e[idx_amt, 2] = np.nan
        idx_raw = rng.choice(n, size=miss_raw, replace=False)
        r[idx_raw] = np.nan
        idx_close = rng.choice(n, size=(18 if date.endswith("28") else 17), replace=False)
        a[idx_close, 3] = np.nan
        res = QC.evaluate_contract(a[:, None, :], e[:, None, :], r[:, None], day_index=0)
        ok_s = field_ok_matrices(a[:, None, :], e[:, None, :], r[:, None], 0)
        patched_cov = {}
        patched_grade = {}
        for m, req in reqs_patched.items():
            ok = np.ones(n, dtype=bool)
            for f in req["fields"]:
                ok &= ok_s[f]
            patched_cov[m] = pct(int(ok.sum()), n)
            patched_grade[m] = QC._grade_for(patched_cov[m], int(ok.sum()), req, n)
        stress.append({
            "date": date,
            "injected": {"amount_nan": miss_amount, "raw_close_nan": miss_raw,
                         "close_nan": 18 if date.endswith("28") else 17},
            "synthetic_grade_as_is_v01": res["grade"],
            "synthetic_grade_patched_d1": QC.worst_grade(list(patched_grade.values())),
            "synthetic_metric_grades_patched_d1": patched_grade,
            "synthetic_coverage_pct_patched_d1": patched_cov,
            "synthetic_metric_grades_as_is_v01": res["metric_grades"],
            "synthetic_coverage_pct_as_is_v01": {k: v["coverage_pct"] for k, v in res["metric_details"].items()},
            "note": "固定种子合成注入，仅用于验证契约能否拦住验证日量级的缺失，不构成历史重建证据",
        })

    result = {
        "phase": "A2.0-historical-replay-and-threshold-calibration",
        "readonly": True,
        "production_written": False,
        "contract_version_evaluated": "A1-data-quality-contract/0.1-proposed",
        "input_sha256": input_sha,
        "pool_size": n,
        "trading_days": t,
        "date_range": [axis[0], axis[-1]],
        "field_coverage_pct": field_cov,
        "as_is_v01": as_is,
        "patched_d1_removed": patched,
        "distortion_proxy": distortion,
        "contract_defects": defects,
        "legacy_need_days_comparison": legacy_comparison,
        "validation_day_evidence_comparison": vday,
        "synthetic_stress_replay": stress,
        "daily_summary": daily,
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("A2.0 replay done:", t, "days")
    print("as_is_v01 grades:", as_is["overall_grade_counts"])
    print("patched_d1 grades:", patched["overall_grade_counts"])
    print("patched metric distributions:", {m: patched["metric_distribution"][m]["grade_counts"]
                                             for m in reqs_patched})
    print("legacy missed days:", len(legacy_missed))
    print("output:", OUT)


if __name__ == "__main__":
    main()
