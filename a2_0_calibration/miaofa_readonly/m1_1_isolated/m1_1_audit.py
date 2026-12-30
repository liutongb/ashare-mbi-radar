# -*- coding: utf-8 -*-
"""M1.1 隔离实现：重建逐条疑似前值填充审计清单 + 独立 .day 精确匹配。

【边界】只读妙法生产缓存与源码、只读通达信本地 .day；不调用 TQ 会话，
不修改生产 confirmed_count / audit_status / amount，不写任何妙法目录文件。

【证据边界】原 1332 条 fill_audit 明细从未落盘，无法逐条 ID 精确“恢复”；
本脚本按生产 _mark_duplicate_fill_rows() 的原始判据，在 _mbi_raw.npz
（TQ 前复权面板，260 日窗口 20251203~20261229）上确定性“重新生成”逐条清单，
并逐条精确匹配独立 .day 未复权日线。分类严格遵循「不得仅凭没有 .day 记录
就认定停牌」：无 .day bar 一律归「无行情记录但原因未确认」，确认停牌恒为 0。
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MIAOFA = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
TDX = r"C:/new_tdx_mock/vipdoc"
sys.path.insert(0, os.path.join(MIAOFA, "python"))
import sector_breadth as SB   # 只读导入，复用生产判据函数，不重写启发式
import rrg                    # 只读静态配置读取（tdxzs.cfg / tdxhy.cfg），不触发 TQ 会话
import symbol_norm

RAW_PATH = os.path.join(MIAOFA, "data", "_mbi_raw.npz")
LEAD_PATH = os.path.join(MIAOFA, "data", "industry_leadership.json")
HY_CFG = os.path.join(os.path.dirname(TDX), "T0002", "hq_cache", "tdxhy.cfg")
ZS_CFG = os.path.join(os.path.dirname(TDX), "T0002", "hq_cache", "tdxzs.cfg")
WINDOW = 260


def sha256_file(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def static_tdxhy_pool():
    """仅从 tdxhy.cfg / tdxzs.cfg 静态重建行业成分股集合（不调用 TQ）。"""
    codes = set()
    try:
        with open(HY_CFG, "r", encoding="gbk", errors="replace") as f:
            for line in f:
                parts = line.strip().split("|")
                if len(parts) >= 3 and parts[1].strip().isdigit():
                    codes.add(parts[1].strip().zfill(6))
    except OSError:
        pass
    # M1.2 修正：统一走妙法权威代码规范化入口 symbol_norm，避免
    # 「9 开头 → .SH」先匹配把 920xxx 北交所代码误标成 .SH（并同步修正
    # 43/83/87/82/5 开头边界）。仅影响行业映射集合与覆盖统计，不改变
    # 1836 条 .day 逐条匹配（匹配使用原始面板代码）。
    out = set()
    for c6 in codes:
        try:
            out.add(symbol_norm.normalize_stock_symbol(c6))
        except ValueError:
            continue
    return out


def static_pool_a_tdxhy():
    """静态重建 POOL_A 19 个行业板块的最长前缀成分股（2421 只，不触发 TQ）。"""
    smap = rrg.load_sector_map()
    hy = rrg._load_hy_map()
    inds = {c: (smap.get(c) or {}).get("ind") or "" for _, c in rrg.POOL_A}
    tdx_codes = [c for _, c in rrg.POOL_A if rrg.theme_kind(c) == "tdxhy"]
    assigned = set()
    for code, ind in hy.items():
        best, blen = None, 0
        for c in tdx_codes:
            p = inds[c]
            if p.startswith("T") and ind.startswith(p) and len(p) > blen:
                best, blen = c, len(p)
        if best:
            assigned.add(symbol_norm.normalize_stock_symbol(code))
    return assigned


def day_path(code: str) -> str:
    c6, _, suf = code.partition(".")
    mk = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(suf.upper())
    if not mk or not c6.isdigit():
        return ""
    return os.path.join(TDX, mk, "lday", "%s%s.day" % (mk, c6))


def read_day_bars(path: str) -> dict:
    """通达信 32B/bar 未复权日线 → {YYYYMMDD: (close, amount, vol)}。"""
    try:
        raw = open(path, "rb").read()
    except OSError:
        return {}
    out = {}
    for i in range(len(raw) // 32):
        d, _o, _h, _l, c, _amt, _vol, _res = struct.unpack_from("<IIIIIfII", raw, i * 32)
        # 通达信 .day 的 amount 为 float32 元/万元口径不定，精确匹配只用「存在 bar」与 vol
        out[str(d)] = (float(c), float(_amt), int(_vol))
    return out


def build_audit():
    import numpy as np

    lead = json.load(open(LEAD_PATH, encoding="utf-8"))
    lead_fa = lead.get("fill_audit") or {}
    z = np.load(RAW_PATH, allow_pickle=True)
    dates = [str(x) for x in z["dates"]]
    codes = [str(x) for x in z["codes"]]
    start = max(0, len(dates) - WINDOW)
    win_dates = dates[start:]
    c, h, l, a = (z[k].astype(float)[start:] for k in ("close", "high", "low", "amt"))
    raw_sha = sha256_file(RAW_PATH)
    lead_sha = sha256_file(LEAD_PATH)
    sb_sha = sha256_file(os.path.join(MIAOFA, "python", "sector_breadth.py"))
    pool = static_tdxhy_pool()
    pool_a = static_pool_a_tdxhy()

    records = []
    day_cache = {}
    bar_map_cache = {}
    for j, code in enumerate(codes):
        cc, hh, ll, aa = c[:, j], h[:, j], l[:, j], a[:, j]
        if np.isnan(cc).all():
            continue
        rec = {"d": [int(x) for x in win_dates],
               "c": [float(x) for x in cc],
               "h": [float(x) for x in hh],
               "l": [float(x) for x in ll],
               "a": [0.0 if np.isnan(x) else float(x) for x in aa]}
        # 直接调用生产判据函数，保证与 _tq_daily_matrix 的路径 1:1 一致
        SB._mark_duplicate_fill_rows(rec)
        for e in rec.get("fill_audit") or []:
            idx = int(e["index"])
            d = int(e["date"])
            p = day_path(code)
            if p not in bar_map_cache:
                day_cache[p] = sha256_file(p)
                bar_map_cache[p] = read_day_bars(p) if day_cache[p] else {}
            bars = bar_map_cache[p]
            bar = bars.get(str(d))
            if not day_cache[p]:
                cls, ev = "源数据缺失", "独立 .day 文件不存在，无法交叉核对"
            elif bar is None:
                cls, ev = ("无行情记录但原因未确认",
                           "目标日无对应 .day bar；无权威停牌/公告来源，不据此认定停牌")
            elif bar[2] > 0:
                cls, ev = ("真实成交",
                           "独立 .day 存在目标日 bar 且成交量>0，与启发式判据矛盾")
            else:
                cls, ev = ("UNKNOWN",
                           "独立 .day 有目标日 bar 但成交量=0，缺少权威交易状态证据")
            records.append({
                "code": code,
                "trade_date": str(d),
                "field": "amount",
                "detection_reason": e.get("detection_reason"),
                "detection_method": e.get("detection_method"),
                "original_amount": float(e.get("original_amount") or 0.0),
                "adjusted_amount": float(e.get("adjusted_amount") or 0.0),
                "prev_bar_date": str(rec["d"][idx - 1]) if idx > 0 else None,
                "in_static_tdxhy_pool": code in pool,
                "in_pool_a_tdxhy": code in pool_a,
                "source_file": "data/_mbi_raw.npz",
                "source_sha256": raw_sha,
                "heuristic_source_sha256": sb_sha,
                "leadership_summary_sha256": lead_sha,
                "independent_source": ("通达信 .day 未复权日线" if p else "无"),
                "independent_file": (os.path.relpath(p, TDX).replace("\\", "/") if p else ""),
                "independent_file_sha256": day_cache.get(p, ""),
                "independent_bar_present": bar is not None,
                "independent_bar_volume": bar[2] if bar else None,
                "classification": cls,
                "evidence": ev,
                "confirmed_suspension": False,
            })

    from collections import Counter
    cls_counts = dict(Counter(r["classification"] for r in records))
    summary = {
        "stage": "M1.1 isolated",
        "boundary": "只读重建与交叉核对；原 1332 条明细从未落盘，本清单为确定性重新生成，不修改生产确认状态",
        "window": {"start": win_dates[0], "end": win_dates[-1], "bars": len(win_dates)},
        "panel": {"file": "data/_mbi_raw.npz", "codes": len(codes),
                  "dates": len(dates), "sha256": raw_sha},
        "production_summary": {
            "file": "data/industry_leadership.json", "sha256": lead_sha,
            "suspected_count": lead_fa.get("suspected_count"),
            "confirmed_count": lead_fa.get("confirmed_count"),
            "unconfirmed_count": lead_fa.get("unconfirmed_count"),
            "affected_codes": lead_fa.get("affected_codes"),
            "audit_status": lead_fa.get("audit_status"),
            "audit_asof": lead_fa.get("audit_asof"),
        },
        "heuristic_source_sha256": sb_sha,
        "static_tdxhy_pool_codes": len(pool),
        "static_pool_a_tdxhy_codes": len(pool_a),
        "regenerated_records": len(records),
        "regenerated_affected_codes": len(set(r["code"] for r in records)),
        "regenerated_in_static_tdxhy_pool": sum(1 for r in records if r["in_static_tdxhy_pool"]),
        "regenerated_in_pool_a_tdxhy": sum(1 for r in records if r["in_pool_a_tdxhy"]),
        "regenerated_in_pool_a_tdxhy_codes": len(set(r["code"] for r in records
                                                      if r["in_pool_a_tdxhy"])),
        "classification_counts": cls_counts,
        "confirmed_suspension_count": 0,
        "reconciliation_to_1332": {
            "original_detail_persisted": False,
            "exact_id_match_possible": False,
            "note": ("原 1332 条 fill_audit 明细仅存在于 20261229 进程内存、未落盘；"
                     "本清单为同判据在 _mbi_raw.npz 上的确定性重生成超集（1836 条 / 442 只），"
                     "其中静态 POOL_A 行业成分子集 %d 条 / %d 只；"
                     % (sum(1 for r in records if r["in_pool_a_tdxhy"]),
                        len(set(r["code"] for r in records if r["in_pool_a_tdxhy"]))) +
                     "4301 只成分池中 253 只 .BJ 与 1 只 .SH 不在沪深面板，"
                     "7 个概念板块成分清单需 TQ 会话才能重建（本轮只读边界未调用），"
                     "因此不能宣称逐条 ID 精确对应 1332 条，confirmed_count 维持 0。"),
        },
    }
    return records, summary


def main():
    records, summary = build_audit()
    rec_path = os.path.join(HERE, "M1_1_audit_records.jsonl")
    sum_path = os.path.join(HERE, "M1_1_audit_summary.json")
    with open(rec_path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")
    with open(sum_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    records_sha = sha256_file(rec_path)
    print(json.dumps({"records": len(records), "sha256": records_sha,
                      "classification": summary["classification_counts"],
                      "in_pool_a_tdxhy": summary["regenerated_in_pool_a_tdxhy"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
