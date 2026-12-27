# -*- coding: utf-8 -*-
"""v95.3 每日五步只读检查与审计（不改生产代码、不改指标定义）。

Step1 行情数据质量 / Step2 市场宽度 / Step3 Regime+Swing Timing /
Step4 行业数据 / Step5 输出与服务一致性；并生成每日 diff 与 manifest。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request

import numpy as np

from v95_3_calendar import iso_day, iso_now, normalize_day
from v95_3_state import sha256_file

FROZEN_VERSION = "v95.2.1"
FROZEN_REPORT_VERSION = "v90(9)"
FROZEN_METRIC_VERSION = "v95.3"
FROZEN_GIT_SHA = "a9961fa78c183afdfd3a8bfca9bf9b487a68772d"
ONLINE_PAGE = "https://workbuddy.link/p/vS5MfRso7c5HvIYSNBbfwx"
ONLINE_NODE_ID = "vS5MfRso7c5HvIYSNBbfwx"
ONLINE_STATIC_BASE = "https://workbuddy-space-static.codebuddy.work/page/" + ONLINE_NODE_ID
DATA_READY_DEADLINE_HHMM = "17:23"
CACHE_FILES = ("arr.npy", "ext.npy", "raw_close.npy", "meta.json", "names.json",
               "summary.json", "update_log.txt", "ext_fetch_log.txt", "radar_data.js",
               "radar_data.new.js")
GENERATOR_SOURCE_FILES = (
    "_v95_audit.py", "radar_ind_v2.py", "radar_update.py", "radar_update_v2.py",
    "radar_v90_stats.py", "radar_v95_exec.py", "test_v95.py",
    "test_v95_1_orders.py", "test_v95_2_orders.py",
)
REGIME_ENUM = {"Bull Expansion", "Narrow Leadership", "Bear / Deterioration",
               "Early Recovery", "Bear", "Deterioration", "Bull"}
SWING_ENUM = {"Oversold", "Breadth Recovery", "Confirmed Thrust"}
REQUIRED_OUTPUT_KEYS = ("generated_at", "as_of", "total_stocks", "index", "hist",
                        "p0p1", "universe", "quality", "v90", "v90meta")
WIDTH_FIELDS = ("ma5", "ma20", "ma50", "ma120", "ma250", "bti", "nh", "nl",
                "strong", "stage2", "adv", "dec", "total")
P0P1_FIELDS = ("ma20", "ad", "bm", "mc", "amt", "hl20", "zt")


def _finite(x):
    try:
        v = float(x)
        return math.isfinite(v)
    except Exception:
        return False


def _sha_map(root, files, overrides=None):
    overrides = overrides or {}
    out = {}
    for f in files:
        p = overrides.get(f) or os.path.join(root, f)
        if os.path.exists(p):
            st = os.stat(p)
            out[f] = {"path": p, "sha256": sha256_file(p), "size": st.st_size,
                      "mtime": iso_now(_dt_from_ts(st.st_mtime))}
        else:
            out[f] = None
    return out


def _dt_from_ts(ts):
    import datetime as _dt
    from v95_3_calendar import TZ_CST
    return _dt.datetime.fromtimestamp(ts, TZ_CST)


def load_inputs(root, data_js_path=None):
    """只读加载生产产物；radar_data.js 兼容生产父目录布局；缺失交由检查项判定 P0。"""
    p_js = data_js_path or os.path.join(root, "radar_data.js")
    if not os.path.exists(p_js):
        p_js = os.path.join(os.path.dirname(os.path.abspath(root)), "radar_data.js")
    out = {"root": root, "data_js_path": p_js,
           "files": _sha_map(root, CACHE_FILES, {"radar_data.js": p_js})}
    try:
        m = json.load(open(os.path.join(root, "meta.json"), encoding="utf-8"))
        out["meta"] = m
        out["codes"] = m.get("codes", [])
        out["axis"] = m.get("axis", [])
    except Exception as e:
        out["meta"] = None; out["codes"] = []; out["axis"] = []
        out["meta_error"] = str(e)
    for name in ("arr.npy", "ext.npy", "raw_close.npy"):
        p = os.path.join(root, name)
        try:
            out[name] = np.load(p, mmap_mode="r")
        except Exception as e:
            out[name] = None
            out[name + "_error"] = str(e)
    try:
        out["summary"] = json.load(open(os.path.join(root, "summary.json"), encoding="utf-8"))
    except Exception as e:
        out["summary"] = None; out["summary_error"] = str(e)
    try:
        txt = open(out["data_js_path"], encoding="utf-8").read()
        out["radar_data"] = json.loads(txt.split("window.RADAR_DATA = ", 1)[1].rstrip(";"))
    except Exception as e:
        out["radar_data"] = None; out["radar_data_error"] = str(e)
    for name in ("update_log.txt", "ext_fetch_log.txt"):
        try:
            out[name] = open(os.path.join(root, name), encoding="utf-8", errors="replace").read()
        except Exception:
            out[name] = ""
    blob = json.dumps({k: v["sha256"] if v else None for k, v in out["files"].items()},
                      sort_keys=True).encode("utf-8")
    out["input_version_id"] = "sha256:" + hashlib.sha256(blob).hexdigest()
    return out


def check_data_quality(expected_day, inp, prev_manifest=None):
    """Step1：行情采集数据质量；输出 daily_data_quality.json。"""
    d = normalize_day(expected_day)
    axis = [normalize_day(x) for x in inp.get("axis", [])]
    codes = inp.get("codes", [])
    arr, ext, rawc = inp.get("arr.npy"), inp.get("ext.npy"), inp.get("raw_close.npy")
    last = axis[-1] if axis else None
    prev = axis[-2] if len(axis) > 1 else None
    p0, p1 = [], []
    missing_files = [k for k, v in inp["files"].items() if v is None]
    if missing_files:
        p0.append({"code": "CACHE_INCOMPLETE", "detail": missing_files})
    if last != d:
        p0.append({"code": "DATA_DATE_MISMATCH", "expected": iso_day(d), "actual": iso_day(last)})
    if prev and last and last < prev:
        p0.append({"code": "DATA_ROLLBACK", "prev": iso_day(prev), "last": iso_day(last)})
    if len(codes) != len(set(codes)):
        p0.append({"code": "DUPLICATE_CODES",
                   "count": len(codes) - len(set(codes))})
    if arr is None or not hasattr(arr, "shape") or arr.ndim != 3 or arr.shape[0] != len(codes):
        p0.append({"code": "ARR_SHAPE_INVALID", "shape": None if arr is None else list(arr.shape)})
    logs = (inp.get("update_log.txt", "") + "\n" + inp.get("ext_fetch_log.txt", ""))
    if re.search(r"traceback|exception|fetch failed|update failed", logs, re.I):
        p0.append({"code": "PARTIAL_SOURCE_FAILURE", "detail": "error marker in update/ext_fetch logs"})

    q = {
        "expected_date": iso_day(d), "actual_date": iso_day(last),
        "previous_date": iso_day(prev), "stock_count": len(codes),
        "unique_code_count": len(set(codes)),
        "duplicate_records": len(codes) - len(set(codes)),
        "shapes": {k: list(inp[k].shape) if inp.get(k) is not None else None
                   for k in ("arr.npy", "ext.npy", "raw_close.npy")},
        "missing_files": missing_files,
    }
    if arr is not None and axis and arr.shape[1] >= 1:
        j = arr.shape[1] - 1
        close = np.asarray(arr[:, j, 3], dtype=np.float64)  # qfq close（生产 arr 第 4 列）
        p_raw = np.asarray(rawc[:, j], dtype=np.float64) if rawc is not None else None
        amt = np.asarray(ext[:, j, 0], dtype=np.float64) if ext is not None else None  # ext[:,:,0] 成交额
        valid = np.isfinite(close) & (close > 0)
        q["close"] = {
            "nan": int(np.isnan(close).sum()), "inf": int(np.isinf(close).sum()),
            "zero": int((close == 0).sum()), "negative": int((close < 0).sum()),
            "valid_positive": int(valid.sum()),
            "suspended_or_invalid_pct": float(round(100.0 * (len(close) - valid.sum()) / max(1, len(close)), 3)),
        }
        if np.isinf(close).any() or (close < 0).any():
            p0.append({"code": "INVALID_PRICE_INF_OR_NEGATIVE", "detail": q["close"]})
        if (1 - valid.mean()) > 0.30:
            p0.append({"code": "SUSPENSION_SPIKE", "pct": q["close"]["suspended_or_invalid_pct"]})
        q["raw_close"] = (None if p_raw is None else {
            "nan": int(np.isnan(p_raw).sum()), "inf": int(np.isinf(p_raw).sum()),
            "zero": int((p_raw == 0).sum()), "negative": int((p_raw < 0).sum()),
            "valid_positive": int((np.isfinite(p_raw) & (p_raw > 0)).sum())})
        if amt is not None:
            q["amount"] = {
                "nan": int(np.isnan(amt).sum()), "inf": int(np.isinf(amt).sum()),
                "zero": int((amt == 0).sum()), "negative": int((amt < 0).sum()),
                "coverage": int((np.isfinite(amt) & (amt > 0)).sum()),
                "coverage_pct": float(round(100.0 * (np.isfinite(amt) & (amt > 0)).mean(), 3)),
            }
            if np.isinf(amt).any() or (amt < 0).any():
                p0.append({"code": "INVALID_AMOUNT_INF_OR_NEGATIVE", "detail": q["amount"]})
        q["suspended_count"] = int((~valid).sum())
        q["missing_count"] = int((~valid).sum())
    if prev_manifest and prev_manifest.get("data_quality"):
        pq = prev_manifest["data_quality"]
        dq_pool = q["stock_count"] - pq.get("stock_count", q["stock_count"])
        q["pool_change_vs_prev"] = dq_pool
        if abs(dq_pool) > 50:
            p1.append({"code": "POOL_CHANGE", "delta": dq_pool})
        if "amount" in q and "amount" in pq:
            dcov = q["amount"]["coverage_pct"] - pq["amount"]["coverage_pct"]
            q["amount_coverage_change_pp"] = round(dcov, 3)
            if dcov < -10.0:
                p1.append({"code": "AMOUNT_COVERAGE_DROP", "delta_pp": round(dcov, 3),
                           "note": "须记录原因；已知 2026-12-25 基线 3888/5220（1203 只 MA250/PIT 差异）"})
    q.update({"checks": {"p0": p0, "p1": p1},
              "input_version_id": inp["input_version_id"],
              "input_files": inp["files"],
              "checked_at": iso_now()})
    return q


def check_breadth(expected_day, inp, q, prev_manifest=None):
    """Step2：市场宽度计算（只读现有正式输出，不改任何指标定义）。"""
    s = inp.get("summary") or {}
    rd = inp.get("radar_data") or {}
    v90 = rd.get("v90") or {}
    p0p1 = rd.get("p0p1") or {}
    p0, p1, values = [], [], {}
    d_iso = iso_day(expected_day)
    if s.get("date") != d_iso:
        p0.append({"code": "SUMMARY_DATE_MISMATCH", "expected": d_iso, "actual": s.get("date")})
    for k in WIDTH_FIELDS:
        v = s.get(k)
        if v is None and k == "ma20":
            v = (s.get("p0p1") or {}).get("ma20")  # 生产 summary.json 的 MA20 位于 p0p1 子块
        values[k] = v
        if not _finite(v):
            p0.append({"code": "BREADTH_FIELD_MISSING_OR_NONFINITE", "field": k, "value": v})
        elif k in ("ma5", "ma20", "ma50", "ma120", "ma250", "bti", "strong", "stage2") and not (0 <= float(v) <= 100):
            p0.append({"code": "BREADTH_OUT_OF_RANGE", "field": k, "value": v})
    for k in P0P1_FIELDS:
        if p0p1.get(k) is not True:
            p0.append({"code": "P0P1_EXTENSION_MISSING", "field": k, "value": p0p1.get(k)})
    uni = rd.get("universe") or {}
    eff = uni.get("eff") or {}
    for k in ("ma5", "ma20", "ma50", "ma120", "ma250"):
        if not isinstance(eff.get(k), int) or eff[k] <= 0:
            p0.append({"code": "UNIVERSE_EFF_INVALID", "field": k, "value": eff.get(k)})
    sma20 = (s.get("p0p1") or {}).get("ma20")
    if sma20 is not None:
        values["ma20"] = sma20
    if prev_manifest and prev_manifest.get("breadth"):
        pb = prev_manifest["breadth"]["values"]
        for k in ("ma5", "ma20", "ma50", "ma120", "ma250", "bti"):
            if k in values and k in pb and _finite(pb[k]) and _finite(values[k]):
                dv = float(values[k]) - float(pb[k])
                if abs(dv) > 15.0:
                    p1.append({"code": "BREADTH_JUMP", "field": k, "delta": round(dv, 3)})
    return {"date": d_iso, "values": values, "universe_eff": eff,
            "p0p1_flags": p0p1, "checks": {"p0": p0, "p1": p1}, "checked_at": iso_now()}


def check_regime_swing(expected_day, inp):
    """Step3：Regime 与 Swing Timing（只读核验，不改阈值/规则）。"""
    v90 = (inp.get("radar_data") or {}).get("v90") or {}
    reg = (v90.get("regime") or {}).get("current") or {}
    thr = (v90.get("thrust") or {}).get("current") or {}
    rec = (v90.get("breadthRecovery") or {})
    d_iso = iso_day(expected_day)
    p0, p1 = [], []
    if reg.get("state") not in REGIME_ENUM:
        p0.append({"code": "REGIME_INVALID_ENUM", "state": reg.get("state")})
    if reg.get("asOf") != d_iso or reg.get("stale") is not False:
        p0.append({"code": "REGIME_DATE_OR_STALE", "asOf": reg.get("asOf"), "stale": reg.get("stale")})
    if thr.get("phase") not in SWING_ENUM:
        p0.append({"code": "SWING_INVALID_ENUM", "phase": thr.get("phase")})
    if thr.get("asOf") != d_iso or thr.get("incomplete") is True:
        p0.append({"code": "SWING_DATE_OR_INCOMPLETE", "asOf": thr.get("asOf"),
                   "incomplete": thr.get("incomplete")})
    if rec.get("date") != d_iso:
        p1.append({"code": "BREADTH_RECOVERY_DATE_MISMATCH", "date": rec.get("date")})
    return {"regime": reg, "swing": {k: thr.get(k) for k in ("phase", "startDate", "daysInPhase", "asOf", "incomplete")},
            "breadth_recovery_date": rec.get("date"),
            "checks": {"p0": p0, "p1": p1}, "checked_at": iso_now()}


def check_industry(expected_day, inp):
    """Step4：行业数据检查。当前生产链路无独立行业模块，显式标注 NA_DOCUMENTED，不静默放行。"""
    rd = inp.get("radar_data") or {}
    p0, p1 = [], []
    has_industry = ("industry" in rd) or ("industryBreadth" in rd)
    if not has_industry:
        p1.append({"code": "INDUSTRY_MODULE_ABSENT",
                   "detail": "当前生产 radar_data.js 无独立 industry/industryBreadth 模块；本轮不新增开发，记录为已知覆盖范围限制"})
        return {"status": "NA_DOCUMENTED", "industry_date": None,
                "industry_count": None, "checks": {"p0": p0, "p1": p1}, "checked_at": iso_now()}
    ind = rd.get("industry") or rd.get("industryBreadth") or {}
    date_val = ind.get("date") or ind.get("asOf")
    if date_val and normalize_day(date_val) != normalize_day(expected_day):
        p0.append({"code": "INDUSTRY_DATE_MISMATCH", "date": date_val})
    return {"status": "CHECKED", "industry_date": date_val,
            "industry_count": len(ind.get("rows", [])) if isinstance(ind, dict) else None,
            "checks": {"p0": p0, "p1": p1}, "checked_at": iso_now()}


def check_output_service(expected_day, inp, page_status=None, probe=None):
    """Step5：输出与服务检查（页面可达性可注入，便于离线确定性测试）。"""
    rd = inp.get("radar_data")
    d_iso = iso_day(expected_day)
    p0, p1 = [], []
    if not isinstance(rd, dict):
        p0.append({"code": "OUTPUT_JSON_UNPARSEABLE", "detail": inp.get("radar_data_error")})
        return {"status": "FAIL", "checks": {"p0": p0, "p1": p1}}
    miss = [k for k in REQUIRED_OUTPUT_KEYS if k not in rd]
    if miss:
        p0.append({"code": "OUTPUT_MISSING_KEYS", "keys": miss})
    vi = rd.get("v90", {}).get("versionInfo", {})
    if vi.get("programVersion") != FROZEN_VERSION:
        p0.append({"code": "VERSION_MISMATCH", "expected": FROZEN_VERSION,
                   "actual": vi.get("programVersion")})
    if vi.get("dataAsOf") != d_iso or rd.get("as_of") != d_iso:
        p0.append({"code": "OUTPUT_DATE_MISMATCH", "expected": d_iso,
                   "actual": vi.get("dataAsOf"), "root_as_of": rd.get("as_of")})
    if not vi.get("generatedAt") or not vi.get("dataGeneratedAt"):
        p0.append({"code": "OUTPUT_TIMESTAMP_MISSING", "versionInfo": vi})
    # 旧缓存覆盖检测：本地 radar_data.js 的版本号/日期必须不落后于 radar_data.new.js
    new_txt = ""
    try:
        new_txt = open(os.path.join(inp["root"], "radar_data.new.js"), encoding="utf-8").read()
        new_d = json.loads(new_txt.split("window.RADAR_DATA = ", 1)[1].rstrip(";"))
        if new_d.get("as_of") and normalize_day(new_d["as_of"]) > normalize_day(expected_day):
            p0.append({"code": "STALE_OUTPUT_CACHE", "new_js_as_of": new_d["as_of"]})
    except Exception:
        pass
    if page_status is None:
        try:
            fn = probe or (lambda: urllib.request.urlopen(
                urllib.request.Request(ONLINE_PAGE, headers={"User-Agent": "mbi-v95.3-verify"}),
                timeout=20).status)
            page_status = fn()
        except Exception as e:
            page_status = "ERROR:" + type(e).__name__
    if page_status != 200:
        p0.append({"code": "PAGE_HEALTH_FAIL", "status": page_status})
    return {"status": "OK" if not p0 else "FAIL", "page_status": page_status,
            "version": vi, "required_keys_missing": miss,
            "checks": {"p0": p0, "p1": p1}, "checked_at": iso_now()}


def build_diff(current, prev_manifest):
    if not prev_manifest:
        return {"has_previous": False, "note": "首日无前一交易日对照"}
    pq = prev_manifest.get("data_quality", {})
    pb = prev_manifest.get("breadth", {}).get("values", {})
    pr = (prev_manifest.get("regime_swing", {}).get("regime") or {}).get("state")
    cq = current["data_quality"]; cb = current["breadth"]["values"]
    cr = (current["regime_swing"]["regime"] or {}).get("state")
    return {
        "has_previous": True,
        "prev_date": prev_manifest.get("expected_date"),
        "current_date": current["expected_date"],
        "pool_delta": cq.get("stock_count", 0) - pq.get("stock_count", 0),
        "missing_delta": cq.get("missing_count", 0) - pq.get("missing_count", 0),
        "amount_coverage_delta_pp": cq.get("amount_coverage_change_pp"),
        "breadth_delta": {k: round(float(cb[k]) - float(pb[k]), 3)
                          for k in ("ma5", "ma20", "ma50", "ma120", "ma250", "bti")
                          if k in cb and k in pb and _finite(cb[k]) and _finite(pb[k])},
        "regime_state_change": {"from": pr, "to": cr, "changed": pr != cr},
        "industry_status": current["industry"]["status"],
        "checked_at": iso_now(),
    }


def evaluate_day(expected_day, inp, prev_manifest=None, page_status=None):
    """执行 Step1~5 并组装当日验收结论（含 P0/P1 清单）。"""
    dq = check_data_quality(expected_day, inp, prev_manifest)
    br = check_breadth(expected_day, inp, dq, prev_manifest)
    rs = check_regime_swing(expected_day, inp)
    ind = check_industry(expected_day, inp)
    out = check_output_service(expected_day, inp, page_status=page_status)
    diff = build_diff({"expected_date": iso_day(expected_day), "data_quality": dq,
                       "breadth": br, "regime_swing": rs, "industry": ind}, prev_manifest)
    p0 = ([dict(x, step=1) for x in dq["checks"]["p0"]]
          + [dict(x, step=2) for x in br["checks"]["p0"]]
          + [dict(x, step=3) for x in rs["checks"]["p0"]]
          + [dict(x, step=4) for x in ind["checks"]["p0"]]
          + [dict(x, step=5) for x in out["checks"]["p0"]])
    p1 = ([dict(x, step=1) for x in dq["checks"]["p1"]]
          + [dict(x, step=2) for x in br["checks"]["p1"]]
          + [dict(x, step=3) for x in rs["checks"]["p1"]]
          + [dict(x, step=4) for x in ind["checks"]["p1"]]
          + [dict(x, step=5) for x in out["checks"]["p1"]])
    blocking = [x for x in p1 if x["code"] in ("AMOUNT_COVERAGE_DROP", "POOL_CHANGE",
                                               "BREADTH_JUMP", "INDUSTRY_DATE_MISMATCH")]
    passed = (len(p0) == 0 and len(blocking) == 0)
    return {
        "expected_date": iso_day(expected_day),
        "data_quality": dq, "breadth": br, "regime_swing": rs,
        "industry": ind, "output_service": out, "diff": diff,
        "p0": p0, "p1": p1, "blocking_p1": blocking, "passed": passed,
        "checked_at": iso_now(),
    }


def _parse_data_js_text(txt):
    return json.loads(txt.split("window.RADAR_DATA = ", 1)[1].rstrip(";"))


def probe_online_published(node_id=ONLINE_NODE_ID, timeout=25):
    """读取线上已发布版本的 radar_data.js（按 contentVersion 直链），不修改线上内容。"""
    import glob
    import subprocess
    import sys
    from v95_3_state import sha256_file  # noqa: F401  (保留导入一致性)

    candidates = sorted(glob.glob(
        r"C:\Users\Jerry\AppData\Local\Programs\WorkBuddy\versions\*\resources"
        r"\app.asar.unpacked\resources\plugins\workbuddy-builtin\skills\library\space_api.py"),
        reverse=True)
    api = os.environ.get("WORKBUDDY_LIBRARY_SPACE_API", candidates[0] if candidates else "")
    out = {"probe_ok": False, "http_status": None, "as_of": None,
           "programVersion": None, "reportVersion": None, "metricSpecVersion": None,
           "frozenGitSha": None, "content_version": None, "sha256": None,
           "checked_at": iso_now()}
    try:
        if not api or not os.path.isfile(api):
            raise RuntimeError("space_api_unavailable")
        p = subprocess.run([sys.executable, api, "space.workspace.node-info", "--node-id", node_id],
                           capture_output=True, text=True, timeout=timeout)
        info = json.loads(p.stdout.strip().splitlines()[0])
        ver = info.get("data", {}).get("contentVersion")
        if ver:
            out["content_version"] = str(ver)
    except Exception as e:
        out["node_info_error"] = type(e).__name__
    try:
        ver = out["content_version"] or os.environ.get("WORKBUDDY_ONLINE_CONTENT_VERSION")
        if not ver:
            raise RuntimeError("content_version_unavailable")
        url = ONLINE_STATIC_BASE + "/" + str(ver) + "/radar_data.js"
        req = urllib.request.Request(url, headers={
            "User-Agent": "mbi-v95.3-verify", "Referer": ONLINE_PAGE})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            out["http_status"] = r.status
        d = _parse_data_js_text(raw.decode("utf-8"))
        vi = d.get("v90", {}).get("versionInfo", {})
        out.update({
            "probe_ok": True, "as_of": d.get("as_of"),
            "programVersion": vi.get("programVersion"),
            "reportVersion": vi.get("reportVersion"),
            "metricSpecVersion": vi.get("metricSpecVersion"),
            "frozenGitSha": vi.get("frozenGitSha"),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw), "checked_at": iso_now(),
        })
    except Exception as e:
        out["fetch_error"] = type(e).__name__
    return out


def source_files_sha256(root):
    """每日实际参与生成数据的核心源码 SHA256（不含元数据文件）。"""
    return {f: sha256_file(os.path.join(root, f))
            if os.path.isfile(os.path.join(root, f)) else None
            for f in GENERATOR_SOURCE_FILES}


def check_data_ready(expected_day, inp, online=None, frozen_source_sha=None):
    """明确的 data_ready 闸门：本地缓存 + 当日正式输出 + 线上发布 + 冻结源码一致。

    任一不满足则 data_ready=False，禁止进入计算或判定 DAY_PASSED。
    """
    d = normalize_day(expected_day)
    d_iso = iso_day(d)
    local, online_chk, reasons = {}, {}, []
    missing = [k for k, v in inp.get("files", {}).items() if v is None]
    local["cache_files_complete"] = (len(missing) == 0)
    if missing:
        reasons.append("CACHE_INCOMPLETE:" + ",".join(missing))
    axis = [normalize_day(x) for x in inp.get("axis", [])]
    last = axis[-1] if axis else None
    local["axis_last"] = iso_day(last)
    local["axis_date_matches"] = (last == d)
    if last != d:
        reasons.append("DATA_DATE_MISMATCH:%s" % (iso_day(last),))
    s = inp.get("summary") or {}
    local["summary_date_matches"] = (s.get("date") == d_iso)
    if s.get("date") != d_iso:
        reasons.append("SUMMARY_DATE_MISMATCH:%s" % (s.get("date"),))
    rd = inp.get("radar_data") or {}
    vi = (rd.get("v90") or {}).get("versionInfo", {})
    local["output_as_of_matches"] = (rd.get("as_of") == d_iso and vi.get("dataAsOf") == d_iso)
    if not local["output_as_of_matches"]:
        reasons.append("OUTPUT_DATE_MISMATCH:%s/%s" % (rd.get("as_of"), vi.get("dataAsOf")))
    local["output_version_matches"] = (
        vi.get("programVersion") == FROZEN_VERSION
        and vi.get("reportVersion") == FROZEN_REPORT_VERSION
        and vi.get("metricSpecVersion") == FROZEN_METRIC_VERSION)
    if not local["output_version_matches"]:
        reasons.append("OUTPUT_VERSION_MISMATCH:%s/%s/%s" % (
            vi.get("programVersion"), vi.get("reportVersion"), vi.get("metricSpecVersion")))
    arr, ext = inp.get("arr.npy"), inp.get("ext.npy")
    if ext is not None and hasattr(ext, "shape") and ext.shape[0] >= 1:
        amt = np.asarray(ext[:, ext.shape[1] - 1, 0], dtype=np.float64)
        cov = int((np.isfinite(amt) & (amt > 0)).sum())
        local["amount_coverage"] = cov
        local["amount_coverage_positive"] = cov > 0
        if cov <= 0:
            reasons.append("AMOUNT_COVERAGE_ZERO")
    else:
        local["amount_coverage_positive"] = False
        reasons.append("EXT_MATRIX_UNAVAILABLE")
    codes = inp.get("codes", [])
    local["codes_unique"] = (len(codes) == len(set(codes)))
    if not local["codes_unique"]:
        reasons.append("DUPLICATE_CODES")
    q = check_data_quality(d, inp)
    blocking_p0 = [x["code"] for x in q["checks"]["p0"]]
    retryable_codes = ("DATA_DATE_MISMATCH", "VERSION_MISMATCH", "OUTPUT_DATE_MISMATCH",
                       "CACHE_INCOMPLETE", "DUPLICATE_CODES", "DATA_ROLLBACK",
                       "SUMMARY_DATE_MISMATCH", "OUTPUT_VERSION_MISMATCH",
                       "AMOUNT_COVERAGE_ZERO", "EXT_MATRIX_UNAVAILABLE")
    retryable_p0 = [c for c in blocking_p0 if c in retryable_codes]
    fatal_p0 = [c for c in blocking_p0 if c not in retryable_codes]
    local["blocking_p0"] = blocking_p0
    local["retryable_p0"] = retryable_p0
    local["fatal_p0"] = fatal_p0
    if blocking_p0:
        reasons.extend("P0:" + c for c in blocking_p0)
    src = source_files_sha256(inp["root"])
    local["source_files_sha256"] = src
    local["frozen_source_sha256"] = frozen_source_sha or {}
    if frozen_source_sha:
        drift = [f for f, h in frozen_source_sha.items() if src.get(f) != h]
        local["generator_source_matches_frozen"] = (len(drift) == 0)
        local["generator_source_drift"] = drift
        if drift:
            reasons.append("GENERATOR_SOURCE_DRIFT:" + ",".join(drift))
    else:
        local["generator_source_matches_frozen"] = None
        local["generator_source_drift"] = []
    local_ready = all(v is not False for k, v in local.items()
                      if k in ("cache_files_complete", "axis_date_matches", "summary_date_matches",
                               "output_as_of_matches", "output_version_matches",
                               "amount_coverage_positive", "codes_unique")
                      ) and not blocking_p0 and local.get("generator_source_matches_frozen") is not False
    if online is not None:
        online_chk = dict(online)
        online_chk["http_ok"] = (online.get("http_status") == 200 and online.get("probe_ok") is True)
        online_chk["date_matches"] = (online.get("as_of") == d_iso)
        online_chk["version_matches"] = (
            online.get("programVersion") == FROZEN_VERSION
            and online.get("reportVersion") == FROZEN_REPORT_VERSION
            and online.get("metricSpecVersion") == FROZEN_METRIC_VERSION)
        if not online_chk["http_ok"]:
            reasons.append("ONLINE_PROBE_FAIL")
        if not online_chk["date_matches"]:
            reasons.append("ONLINE_DATE_MISMATCH:%s" % (online.get("as_of"),))
        if not online_chk["version_matches"]:
            reasons.append("ONLINE_VERSION_MISMATCH:%s/%s/%s" % (
                online.get("programVersion"), online.get("reportVersion"),
                online.get("metricSpecVersion")))
        online_ready = bool(online_chk["http_ok"] and online_chk["date_matches"] and online_chk["version_matches"])
    else:
        online_ready = None
    fatal = bool(fatal_p0 or local.get("generator_source_matches_frozen") is False)
    return {
        "trading_date": d_iso,
        "data_ready": bool(local_ready and (online_ready is not False) and not fatal),
        "fatal": fatal,
        "fatal_reasons": (["P0:" + c for c in fatal_p0]
                          + (["GENERATOR_SOURCE_DRIFT"] if local.get("generator_source_matches_frozen") is False else [])),
        "local_ready": local_ready,
        "online_ready": online_ready,
        "local_checks": local,
        "online_checks": online_chk,
        "reasons": reasons,
        "checked_at": iso_now(),
    }


def build_runtime_manifest(expected_day, inp, frozen_sha, config_sha,
                           data_ready_report=None, online=None, now_fn=None):
    """每日独立运行时版本清单：证明当天实际运行代码/输入/输出与冻结基线一致。"""
    now_fn = now_fn or iso_now
    d_iso = iso_day(expected_day)
    src = source_files_sha256(inp["root"])
    frozen_src = ((data_ready_report or {}).get("local_checks") or {}).get("frozen_source_sha256") or {}
    drift = [f for f, h in frozen_src.items() if src.get(f) != h] if frozen_src else []
    data_js = inp.get("data_js_path")
    out_sha = sha256_file(data_js) if data_js and os.path.isfile(data_js) else None
    online_sha = (online or {}).get("sha256")
    return {
        "trading_date": d_iso,
        "generator_git_sha": frozen_sha,
        "generator_version": FROZEN_VERSION,
        "metric_version": FROZEN_METRIC_VERSION,
        "config_sha256": config_sha,
        "source_files_sha256": src,
        "source_matches_frozen": (len(drift) == 0) if frozen_src else None,
        "source_drift_files": drift,
        "input_data_sha256": inp.get("input_version_id"),
        "output_data_sha256": out_sha,
        "online_published_sha256": online_sha,
        "online_matches_local_output": (online_sha == out_sha) if (online_sha and out_sha) else None,
        "online_frozen_git_sha_field": (online or {}).get("frozenGitSha"),
        "data_ready": (data_ready_report or {}).get("data_ready"),
        "execution_timestamp": now_fn(),
        "note": "SHA 绑定以冻结源码与 config_sha256 为准；线上 JSON frozenGitSha 元数据可能被 16:00 生产刷新覆盖，不作为唯一判据",
    }
