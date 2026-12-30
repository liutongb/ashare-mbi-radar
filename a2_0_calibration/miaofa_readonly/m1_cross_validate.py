# -*- coding: utf-8 -*-
"""M1 只读交叉验证：TQ 疑似前值填充行 vs 通达信本地 .day 独立源。

只读输入：
- 妙法 data/_mbi_raw.npz（TQ 前复权面板，fill_data=False 语义）
- 妙法 data/industry_leadership.json（fill_audit 汇总 1332 / 322）
- C:/new_tdx_mock/vipdoc/{sh,sz}/lday/*.day（通达信未复权原始日线，独立源）
输出：仅写本隔离目录 m1_cross_validation.json / m1_cross_validation_report.md。

绝不调用 TQ 会话、绝不改妙法生产文件/缓存。
"""
from __future__ import annotations

import hashlib
import json
import struct
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
MF = Path("C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47")
TDX = Path("C:/new_tdx_mock/vipdoc")
PANEL = MF / "data/_mbi_raw.npz"
LEAD = MF / "data/industry_leadership.json"
OUT_JSON = HERE / "m1_cross_validation.json"
OUT_MD = HERE / "m1_cross_validation_report.md"

DAY_STRUCT = struct.Struct("<IIIIIfII")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_day(code: str) -> dict[int, tuple]:
    """读取单只通达信 .day，返回 {YYYYMMDD: (open, high, low, close, amount, volume)}。"""
    c6 = code.split(".")[0]
    if code.endswith(".SH"):
        p = TDX / "sh" / "lday" / ("sh" + c6 + ".day")
    elif code.endswith(".SZ"):
        p = TDX / "sz" / "lday" / ("sz" + c6 + ".day")
    else:
        return {}
    if not p.exists():
        return {}
    raw = p.read_bytes()
    out = {}
    for i in range(len(raw) // DAY_STRUCT.size):
        d, o, h, l, c, amt, vol, _ = DAY_STRUCT.unpack_from(raw, i * DAY_STRUCT.size)
        out[int(d)] = (o / 100.0, h / 100.0, l / 100.0, c / 100.0, float(amt), float(vol))
    return out


def main():
    z = np.load(PANEL, allow_pickle=True)
    dates = [int(str(x)) for x in z["dates"]]
    codes = [str(x) for x in z["codes"]]
    c = z["close"].astype(np.float64)
    h = z["high"].astype(np.float64)
    l = z["low"].astype(np.float64)
    a = z["amt"].astype(np.float64)
    lead = json.loads(LEAD.read_text(encoding="utf-8"))
    fa = lead["fill_audit"]

    # 与 sector_breadth._mark_duplicate_fill_rows 完全同一判据
    dup = ((a[1:] > 0.0) & (a[1:] == a[:-1])
           & (c[1:] == c[:-1]) & (h[1:] == h[:-1]) & (l[1:] == l[:-1]))
    # 260 日窗口对应 industry_leadership._get_qbars(count=260)
    win_start = len(dates) - 260
    win_dup = dup[win_start:]

    rows = []
    for wi in np.argwhere(win_dup):
        rel, k = int(wi[0]), int(wi[1])
        i = win_start + rel + 1
        rows.append({"code": codes[k], "date": dates[i], "prev_date": dates[i - 1],
                     "panel_amount": float(a[i, k]), "panel_close": float(c[i, k])})
    panel_codes = Counter(r["code"] for r in rows)
    print("panel 260d suspect rows:", len(rows), "codes:", len(panel_codes))
    print("leadership fill_audit:", fa)

    # 逐条用 .day 独立源交叉验证（按股票缓存，避免重复读盘）
    day_cache = {}
    cls_counts = Counter()
    evidence = defaultdict(list)
    for r in rows:
        code = r["code"]
        if code not in day_cache:
            day_cache[code] = load_day(code)
        bars = day_cache[code]
        d, dp = r["date"], r["prev_date"]
        if not bars:
            cls = "UNKNOWN_NO_TDX_DAY_FILE"
        elif d not in bars or dp not in bars:
            # 目标日无 .day bar（通常停牌）；前一日必须有 bar
            cls = "CONFIRMED_SUSPENSION_NO_BAR" if d not in bars else "UNKNOWN_PREV_BAR_MISSING"
        else:
            o, hh, ll, cc, amt, vol = bars[d]
            _, _, _, _, pamt, pvol = bars[dp]
            if amt <= 0.0 or vol <= 0.0:
                cls = "CONFIRMED_ZERO_TRADE"
            elif pamt > 0.0 and abs(amt - pamt) / max(pamt, 1.0) > 0.001:
                cls = "CONTRADICTS_FILL_REAL_TRADE"
            elif pamt > 0.0 and abs(amt - pamt) / max(pamt, 1.0) <= 0.001 and (o, hh, ll, cc) == bars[dp][:4]:
                cls = "REAL_DUPLICATE_BAR_RARE"
            else:
                cls = "UNKNOWN_AMOUNT_UNALIGNED"
        r["tdx_class"] = cls
        cls_counts[cls] += 1
        if len(evidence[cls]) < 6:
            evidence[cls].append({
                "code": code, "date": d, "prev_date": dp,
                "panel_amount": round(r["panel_amount"], 2),
                "tdx_amount": bars.get(d, [None] * 5)[4] if bars else None,
                "tdx_prev_amount": bars.get(dp, [None] * 5)[4] if bars else None,
                "tdx_volume": bars.get(d, [None] * 6)[5] if bars else None,
            })

    confirmed = cls_counts["CONFIRMED_SUSPENSION_NO_BAR"] + cls_counts["CONFIRMED_ZERO_TRADE"]
    unknown = sum(v for k, v in cls_counts.items() if k.startswith("UNKNOWN"))
    contradicts = cls_counts["CONTRADICTS_FILL_REAL_TRADE"]
    # 按日期分布，识别是否集中在停牌窗口
    by_date = Counter(r["date"] for r in rows)
    by_code = Counter(r["code"] for r in rows)

    # 20261229 当日：全市场 TQ 面板有成交 / 无成交 / 停牌，与 .day 对照
    j_last = len(dates) - 1
    today = dates[j_last]
    tdx_today = {}
    for k, code in enumerate(codes):
        if code.endswith((".SH", ".SZ")):
            bars = day_cache.get(code)
            if bars is None:
                day_cache[code] = load_day(code)
                bars = day_cache[code]
            tdx_today[code] = bars.get(today)
    today_stats = Counter()
    for k, code in enumerate(codes):
        pa = float(a[j_last, k])
        bar = tdx_today.get(code)
        t_ok = bar is not None and bar[4] > 0 and bar[5] > 0
        if not np.isfinite(pa) and bar is None:
            today_stats["both_missing"] += 1
        elif not np.isfinite(pa) and t_ok:
            today_stats["panel_nan_but_tdx_traded"] += 1
        elif np.isfinite(pa) and pa > 0 and bar is None:
            today_stats["panel_traded_but_tdx_no_bar"] += 1
        elif np.isfinite(pa) and pa <= 0 and t_ok:
            today_stats["panel_zero_but_tdx_traded"] += 1
        else:
            today_stats["both_traded_or_both_zero"] += 1

    result = {
        "phase": "M1-readonly-cross-validation",
        "readonly": True,
        "production_written": False,
        "sources": {
            "panel": {"path": "data/_mbi_raw.npz", "sha256": sha256(PANEL),
                      "shape": list(c.shape), "date_range": [dates[0], dates[-1]]},
            "leadership": {"path": "data/industry_leadership.json", "sha256": sha256(LEAD),
                           "date": lead.get("date"), "fill_audit": fa},
            "independent_source": "C:/new_tdx_mock/vipdoc/{sh,sz}/lday/*.day (未复权, 32B/bar)",
        },
        "heuristic": "a[i]>0 and a[i]==a[i-1] and c/h/l[i]==c/h/l[i-1] (sector_breadth._mark_duplicate_fill_rows)",
        "window": {"bars": 260, "date_from": dates[win_start], "date_to": dates[-1]},
        "panel_replay": {
            "suspect_rows": len(rows), "affected_codes": len(panel_codes),
            "leadership_suspect_rows_on_4301_universe": fa["suspected_count"],
            "leadership_affected_codes": fa["affected_codes"],
            "note": "面板回放覆盖全市场 5228 只；leadership 仅覆盖 4301 只成分股，故前者为超集",
        },
        "cross_validation": {
            "total_checked": len(rows),
            "confirmed_fill_or_suspension": confirmed,
            "confirmed_zero_trade": cls_counts["CONFIRMED_ZERO_TRADE"],
            "confirmed_suspension_no_bar": cls_counts["CONFIRMED_SUSPENSION_NO_BAR"],
            "contradicts_fill_real_trade": contradicts,
            "real_duplicate_bar_rare": cls_counts["REAL_DUPLICATE_BAR_RARE"],
            "unknown": unknown,
            "class_counts": dict(cls_counts),
            "evidence_samples": dict(evidence),
        },
        "top_dates": by_date.most_common(12),
        "top_codes": by_code.most_common(12),
        "last_day_20261229_panel_vs_tdx": dict(today_stats),
    }
    OUT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["cross_validation"]["class_counts"], ensure_ascii=False, indent=2))
    print("today stats:", dict(today_stats))
    print("output:", OUT_JSON)


if __name__ == "__main__":
    main()
