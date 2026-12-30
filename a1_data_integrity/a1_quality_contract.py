# -*- coding: utf-8 -*-
"""A1 数据质量契约（隔离设计，v0.1 待独立审查）

原则：
1. 不插值、不填充、不把 NaN 当 0；真实零成交与缺失严格区分。
2. data_ready（文件生成/日期到达）与 data_complete（指标可可信计算）分离。
3. 四级质量：COMPLETE / PARTIAL / INCOMPLETE / UNKNOWN。
4. 分指标独立覆盖率与有效样本要求，不设单一全局阈值；门槛为“建议初值”，
   须经指标敏感性标定后再决定是否进入生产，本模块不触碰生产流程。
"""
from __future__ import annotations

import hashlib
import math
import numpy as np

GRADE_COMPLETE = "COMPLETE"
GRADE_PARTIAL = "PARTIAL"
GRADE_INCOMPLETE = "INCOMPLETE"
GRADE_UNKNOWN = "UNKNOWN"
GRADES = (GRADE_COMPLETE, GRADE_PARTIAL, GRADE_INCOMPLETE, GRADE_UNKNOWN)
# 信任度从高到低；整体等级取最差指标等级
GRADE_TRUST = {GRADE_COMPLETE: 3, GRADE_PARTIAL: 2, GRADE_INCOMPLETE: 1, GRADE_UNKNOWN: 0}

MISSING_CLASSES = (
    "RAW_BAR_MISSING",           # 整根行情未返回：close/raw_close/amount 同步无效
    "PRICE_MISSING_ONLY",        # 仅 qfq close 无效
    "RAW_CLOSE_MISSING",         # qfq close 有效，未复权 close 缺失（影响涨跌停/参考价）
    "AMOUNT_FIELDS_MISSING",     # amount/volume/turn 同时缺失（close 有效）
    "FIELD_PARTIAL_MISSING",     # amount/volume/turn 部分缺失
    "TRUE_ZERO_VOLUME",          # 真实零成交：amount=0 且 volume=0，非缺失
    "SUSPENDED",                 # 外部停牌标记明确给出，非缺失
    "SOURCE_NOT_PROVIDED",       # 数据源明确声明不提供该字段，非缺失但需标注
    "VALID",                     # 全部所需字段有效
)

# 分指标要求（建议初值，非生产硬编码；partial_min_pct 为 PARTIAL 下限）
METRIC_REQUIREMENTS = {
    "price_ma_breadth": {
        "fields": ("close",),
        "complete_min_pct": 98.0,
        "partial_min_pct": 95.0,
        "min_effective_sample_ratio": 0.90,  # 有效样本下限，独立于覆盖率门槛
        "sensitivity": "MA5/20/50/120/250 分母=当日价格有效股数；价格整根缺失直接改变分母与分子，"
                       "对 20%~30% 价格缺失高敏感；对 amount 缺失不直接敏感。",
    },
    "amount_breadth": {
        "fields": ("amount",),
        "complete_min_pct": 98.0,
        "partial_min_pct": 95.0,
        "min_effective_sample_ratio": 0.90,  # 5220 股票池 ≈ 5116
        "sensitivity": "radar_ind_v2.py:126-139 用 np.nansum 汇总 upAmt/dnAmt/totAmt，"
                       "NaN 被当作 0，系统性低估成交额并扭曲 UDVR/upRatio/upShare；"
                       "对 20%~30% 缺失高敏感，须最严格门槛。",
    },
    "volume_turn": {
        "fields": ("volume", "turn"),
        "complete_min_pct": 98.0,
        "partial_min_pct": 95.0,
        "min_effective_sample_ratio": 0.90,
        "sensitivity": "成交量/换手率与成交额同源同步缺失；影响涨跌停/流动性过滤与参与率约束代理。",
    },
    "limit_and_raw_price": {
        "fields": ("raw_close", "prec"),
        "complete_min_pct": 98.0,
        "partial_min_pct": 95.0,
        "min_effective_sample_ratio": 0.90,
        "sensitivity": "raw_close 缺失会令 radar_v90_stats.py:1258 的复权因子 fac=NaN、"
                       "open_raw=NaN、prec 参考价不可用，并影响 zt/dt/zb 与逐笔订单模拟；"
                       "12/28、12/29 验证日分别缺 1140/1290 只，属核心指标风险。",
    },
    "long_window_250d": {
        "fields": ("close",),
        "complete_min_pct": 95.0,
        "partial_min_pct": 90.0,
        "min_effective_sample_ratio": 0.85,  # 5220 股票池 ≈ 4437
        "sensitivity": "nh/nl/strong/stage2 已有 cnt>=250 预热过滤，对单日缺失容忍度略高，"
                       "但仍需报告有效样本数（验证日 ma250 universe_eff≈4717/5220）。",
    },
    "portfolio_simulation": {
        "fields": ("amount", "raw_close", "prec"),
        "complete_min_pct": 98.0,
        "partial_min_pct": 95.0,
        "min_effective_sample_ratio": 0.90,
        "sensitivity": "simulate_orders 依赖 amount 计算 1% 成交额参与约束、依赖 raw_close 推导开盘价；"
                       "缺失会造成 LIMIT_REFERENCE_UNAVAILABLE 与成交率口径偏移。",
    },
}

PUBLISH_POLICY = {
    GRADE_COMPLETE: "允许正式发布与指标计算",
    GRADE_PARTIAL: "仅在页面/简报显著标注 PARTIAL 及逐指标覆盖率后有条件发布，须生成审计记录",
    GRADE_INCOMPLETE: "禁止发布；触发历史日期定向补抓；补抓失败保留缺失并暂停",
    GRADE_UNKNOWN: "禁止发布；无法确认完整性，按 fail-closed 处理",
}


def worst_grade(grades):
    if not grades:
        return GRADE_UNKNOWN
    return min(grades, key=lambda g: GRADE_TRUST[g])


def _finite_pos(x):
    a = np.asarray(x, dtype=np.float64)
    return np.isfinite(a) & (a > 0)


def _finite_nonneg(x):
    a = np.asarray(x, dtype=np.float64)
    return np.isfinite(a) & (a >= 0)


def classify_cells(close, raw_close, amount, volume, turn, *,
                   suspension_flags=None, source_not_provided_flags=None):
    """逐股分类，不插值。flag 为按股票索引的 bool 序列（None=未提供，不可臆断）。"""
    n = len(close)
    c = np.asarray(close, dtype=np.float64)
    r = np.asarray(raw_close, dtype=np.float64)
    a = np.asarray(amount, dtype=np.float64)
    v = np.asarray(volume, dtype=np.float64)
    t = np.asarray(turn, dtype=np.float64)
    susp = np.zeros(n, dtype=bool) if suspension_flags is None else np.asarray(suspension_flags, dtype=bool)
    snp = np.zeros(n, dtype=bool) if source_not_provided_flags is None else np.asarray(source_not_provided_flags, dtype=bool)
    c_ok, r_ok = _finite_pos(c), _finite_pos(r)
    a_ok, v_ok, t_ok = _finite_nonneg(a), _finite_nonneg(v), _finite_nonneg(t)
    out = np.empty(n, dtype=object)
    for i in range(n):
        if susp[i]:
            out[i] = "SUSPENDED"
        elif snp[i]:
            out[i] = "SOURCE_NOT_PROVIDED"
        elif a_ok[i] and v_ok[i] and a[i] == 0.0 and v[i] == 0.0 and c_ok[i]:
            out[i] = "TRUE_ZERO_VOLUME"
        elif not c_ok[i] and not r_ok[i] and not a_ok[i] and not v_ok[i]:
            out[i] = "RAW_BAR_MISSING"
        elif not c_ok[i]:
            out[i] = "PRICE_MISSING_ONLY"
        elif not r_ok[i]:
            out[i] = "RAW_CLOSE_MISSING"
        elif not (a_ok[i] and v_ok[i] and t_ok[i]):
            out[i] = "AMOUNT_FIELDS_MISSING" if (not a_ok[i] and not v_ok[i] and not t_ok[i]) else "FIELD_PARTIAL_MISSING"
        else:
            out[i] = "VALID"
    return out


def _grade_for(coverage_pct, effective_samples, req, pool_size):
    min_samples = int(round(pool_size * req["min_effective_sample_ratio"]))
    if effective_samples < min_samples:
        return GRADE_INCOMPLETE
    if coverage_pct >= req["complete_min_pct"]:
        return GRADE_COMPLETE
    if coverage_pct >= req["partial_min_pct"]:
        return GRADE_PARTIAL
    return GRADE_INCOMPLETE


def evaluate_contract(arr=None, ext=None, raw_close=None, *, codes=None,
                      requirements=None, suspension_flags=None,
                      source_not_provided_flags=None, day_index=-1):
    """按分指标契约评估单日数据质量等级；输入缺失/不可读一律 UNKNOWN。"""
    reqs = requirements or METRIC_REQUIREMENTS
    arrays = {"arr.npy": arr, "ext.npy": ext, "raw_close.npy": raw_close}
    unavailable = [k for k, v in arrays.items() if v is None or not hasattr(v, "shape")]
    result = {
        "contract_version": "A1-data-quality-contract/0.1-proposed",
        "no_imputation": True,
        "grade": GRADE_UNKNOWN,
        "publish_policy": PUBLISH_POLICY[GRADE_UNKNOWN],
        "unavailable_inputs": unavailable,
        "metric_grades": {},
        "metric_details": {},
        "missing_class_counts": {},
        "suspension_flags_provided": suspension_flags is not None,
        "source_not_provided_flags_provided": source_not_provided_flags is not None,
        "notes": [],
    }
    if unavailable:
        result["notes"].append("缺少必要数组，按 fail-closed 判 UNKNOWN，不臆断数据完整")
        return result
    a3 = np.asarray(arr, dtype=np.float64)
    e3 = np.asarray(ext, dtype=np.float64)
    r2 = np.asarray(raw_close, dtype=np.float64)
    j = day_index if day_index >= 0 else a3.shape[1] - 1
    n = a3.shape[0]
    if e3.ndim != 3 or e3.shape[0] != n or j >= a3.shape[1] or j >= e3.shape[1] or j >= r2.shape[1]:
        result["notes"].append("数组形状/日期索引不一致，判 UNKNOWN")
        return result
    close = a3[:, j, 3]
    rawc = r2[:, j]
    amount = e3[:, j, 0]
    volume = e3[:, j, 1]
    turn = e3[:, j, 2]
    prec = e3[:, j, 3]
    classes = classify_cells(close, rawc, amount, volume, turn,
                             suspension_flags=suspension_flags,
                             source_not_provided_flags=source_not_provided_flags)
    counts = {k: 0 for k in MISSING_CLASSES}
    for x in classes:
        counts[str(x)] += 1
    result["missing_class_counts"] = counts
    result["stock_count"] = n
    result["day_index"] = j
    if suspension_flags is None:
        result["notes"].append("未提供外部停牌标记：close/bar 缺失不得自动归因停牌，保留 RAW_BAR_MISSING/PRICE_MISSING_ONLY")
    if source_not_provided_flags is None:
        result["notes"].append("未提供数据源'明确不提供'标记：不臆造 SOURCE_NOT_PROVIDED 分类")

    field_ok = {
        "close": _finite_pos(close),
        # 真实零成交（amount=0 且 volume=0）是有效观测值，不是缺失；单独在 missing_class_counts 中列为 TRUE_ZERO_VOLUME
        "amount": _finite_nonneg(amount),
        "volume": _finite_nonneg(volume),
        "turn": _finite_nonneg(turn),
        "raw_close": _finite_pos(rawc),
        "prec": _finite_pos(prec),
    }
    for name, req in reqs.items():
        fields = req["fields"]
        ok = np.ones(n, dtype=bool)
        for f in fields:
            ok &= field_ok[f]
        cov = int(ok.sum())
        cov_pct = round(100.0 * cov / max(1, n), 3)
        min_samples = int(round(n * req["min_effective_sample_ratio"]))
        g = _grade_for(cov_pct, cov, req, n)
        result["metric_grades"][name] = g
        result["metric_details"][name] = {
            "fields": list(fields),
            "coverage": cov,
            "coverage_pct": cov_pct,
            "complete_min_pct": req["complete_min_pct"],
            "partial_min_pct": req["partial_min_pct"],
            "min_effective_sample_ratio": req["min_effective_sample_ratio"],
            "min_effective_samples": min_samples,
            "sensitivity": req["sensitivity"],
        }
    grade = worst_grade(list(result["metric_grades"].values()))
    result["grade"] = grade
    result["publish_policy"] = PUBLISH_POLICY[grade]
    return result


def legacy_need_days(amount_nan_fraction):
    """复刻 radar_update_v2.py:131 的旧判断，仅用于对比审查，不供生产调用。"""
    return bool(amount_nan_fraction > 0.5)
