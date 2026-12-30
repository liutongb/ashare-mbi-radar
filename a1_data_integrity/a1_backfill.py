# -*- coding: utf-8 -*-
"""A1 历史日期定向补抓设计（隔离实现，不接生产、不自动发布）

约束：
- 追溯到具体交易日、股票、字段；只补缺失单元格，绝不覆盖已有有效值。
- 不使用插值/前向填充/虚构成交额；补抓失败保留 NaN。
- 记录补抓前后 SHA256、逐单元格变化、已有有效值被意外覆盖的阻止记录。
- 历史日期变化生成审计记录，需人工/独立流程确认是否影响已发布结果。
"""
from __future__ import annotations

import hashlib
import json
import os
import numpy as np

FIELD_MAP = {
    "amount": ("ext", 0),
    "volume": ("ext", 1),
    "turn": ("ext", 2),
    "raw_close": ("raw", None),
}


def sha256_array(a):
    return hashlib.sha256(np.ascontiguousarray(np.asarray(a)).tobytes()).hexdigest()


def _cell_is_missing(kind, value):
    v = float(value)
    if kind == "raw_close":
        return not (np.isfinite(v) and v > 0)
    return not (np.isfinite(v) and v >= 0)


def _cells_valid(kind, value):
    return not _cell_is_missing(kind, value)


def plan_backfill(ext, raw_close, axis, target_day, *, codes=None,
                  fields=("amount", "volume", "turn", "raw_close"),
                  suspension_flags=None):
    """生成定向补抓计划；返回不可直接写生产的 plan 字典（含前后 SHA 基线）。"""
    j = axis.index(target_day)
    n = ext.shape[0]
    codes = list(codes) if codes is not None else list(range(n))
    susp = set() if suspension_flags is None else {int(i) for i, f in enumerate(suspension_flags) if f}
    targets = []
    for i in range(n):
        if i in susp:
            continue
        for f in fields:
            arr_name, col = FIELD_MAP[f]
            arr = ext if arr_name == "ext" else raw_close
            val = arr[i, j, col] if col is not None else arr[i, j]
            if _cell_is_missing(f, val):
                targets.append({
                    "index": int(i),
                    "code": str(codes[i]) if codes is not None and i < len(codes) else str(i),
                    "field": f,
                    "current": None if not np.isfinite(float(val)) else float(val),
                })
    return {
        "plan_version": "A1-targeted-backfill/0.1-proposed",
        "trading_date": target_day,
        "day_index": j,
        "is_history": (j < len(axis) - 1),
        "fields": list(fields),
        "pre_ext_sha256": sha256_array(ext),
        "pre_raw_close_sha256": sha256_array(raw_close),
        "target_cell_count": len(targets),
        "targets": targets,
        "no_imputation": True,
    }


def apply_backfill(ext, raw_close, plan, fetched, *, published_snapshot_sha=None,
                   audit_path=None):
    """在副本上应用补抓；返回 (new_ext, new_raw, audit)。

    fetched: {code: {field: float|None}}，仅允许来自数据源的真实值；缺项/None 保持 NaN。
    """
    e = np.array(ext, copy=True)
    r = np.array(raw_close, copy=True)
    j = plan["day_index"]
    changes = []
    preserved = []
    prevented_overwrites = []
    still_missing = []
    rejected = []
    for t in plan["targets"]:
        i, code, field = t["index"], t["code"], t["field"]
        arr_name, col = FIELD_MAP[field]
        arr = e if arr_name == "ext" else r
        cur = arr[i, j, col] if col is not None else arr[i, j]
        provided = (fetched or {}).get(code, {}).get(field)
        if _cells_valid(field, cur):
            # 已有有效值：绝不覆盖，即使补抓源返回不同值
            preserved.append({"code": code, "field": field, "existing": float(cur)})
            if provided is not None and float(provided) != float(cur):
                prevented_overwrites.append({
                    "code": code, "field": field,
                    "existing": float(cur), "rejected_incoming": float(provided),
                })
            continue
        if provided is None:
            still_missing.append({"code": code, "field": field, "reason": "source_absent"})
            continue
        try:
            val = float(provided)
        except (TypeError, ValueError):
            rejected.append({"code": code, "field": field, "reason": "non_numeric"})
            still_missing.append({"code": code, "field": field, "reason": "non_numeric"})
            continue
        if not _cells_valid(field, val):
            rejected.append({"code": code, "field": field, "reason": "invalid_nonfinite_or_out_of_range", "value": val})
            still_missing.append({"code": code, "field": field, "reason": "invalid_source_value"})
            continue
        old = None if not np.isfinite(float(cur)) else float(cur)
        if col is not None:
            arr[i, j, col] = val
        else:
            arr[i, j] = val
        changes.append({"code": code, "field": field, "before": old, "after": val})
    post_e, post_r = sha256_array(e), sha256_array(r)
    audit = {
        "audit_version": "A1-backfill-audit/0.1-proposed",
        "trading_date": plan["trading_date"],
        "day_index": j,
        "is_history": plan["is_history"],
        "fields": plan["fields"],
        "target_cell_count": plan["target_cell_count"],
        "changed_cell_count": len(changes),
        "preserved_existing_count": len(preserved),
        "prevented_overwrite_count": len(prevented_overwrites),
        "still_missing_count": len(still_missing),
        "rejected_count": len(rejected),
        "pre_ext_sha256": plan["pre_ext_sha256"],
        "post_ext_sha256": post_e,
        "pre_raw_close_sha256": plan["pre_raw_close_sha256"],
        "post_raw_close_sha256": post_r,
        "ext_sha_changed": post_e != plan["pre_ext_sha256"],
        "raw_close_sha_changed": post_r != plan["pre_raw_close_sha256"],
        "published_snapshot_sha256": published_snapshot_sha,
        "history_change_affects_published": bool(plan["is_history"] and (post_e != plan["pre_ext_sha256"] or post_r != plan["pre_raw_close_sha256"])),
        "no_imputation": True,
        "changes": changes,
        "prevented_overwrites": prevented_overwrites,
        "still_missing": still_missing,
        "rejected": rejected,
    }
    if audit_path:
        os.makedirs(os.path.dirname(audit_path), exist_ok=True)
        with open(audit_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(audit, ensure_ascii=False) + "\n")
    return e, r, audit
