# -*- coding: utf-8 -*-
"""v95 只读审计：P0-2 PIT Universe 继续建设 + P1-2 MA250/PIT 对账 + P1-3 复权分层审计。
不修改原始缓存；输出 v95_audit_report.json。"""
import os
import io
import json
import numpy as np

R = os.path.dirname(os.path.abspath(__file__))
m = json.load(io.open(os.path.join(R, "meta.json"), encoding="utf-8"))
codes = m["codes"]
axis = m["axis"]
N, T = len(codes), len(axis)
arr = np.load(os.path.join(R, "arr.npy"), mmap_mode="r")
raw = np.load(os.path.join(R, "raw_close.npy"), mmap_mode="r")
ext = np.load(os.path.join(R, "ext.npy"), mmap_mode="r")
names = json.load(io.open(os.path.join(R, "names.json"), encoding="utf-8")) if os.path.isfile(os.path.join(R, "names.json")) else {}

qfqc = np.array(arr[:, :, 3], dtype=np.float64)
qfqo = np.array(arr[:, :, 0], dtype=np.float64)
qfqh = np.array(arr[:, :, 1], dtype=np.float64)
rawc = np.array(raw, dtype=np.float64)
amt = np.array(ext[:, :, 0], dtype=np.float64)
valid = ~np.isnan(qfqc)


def board(code):
    if code.startswith("bj"):
        return "北交所"
    if code.startswith("sh688"):
        return "科创板"
    if code.startswith("sz30"):
        return "创业板"
    if code.startswith("sh6"):
        return "沪市主板"
    if code.startswith("sz"):
        return "深市主板"
    return "其他"


boards = [board(c) for c in codes]
is_st_current = [bool(names.get(c) and "ST" in str(names[c]).upper()) for c in codes]

out = {
    "audit_version": "v95",
    "audit_scope": {
        "local_cache_days": T,
        "cache_start": axis[0],
        "cache_end": axis[-1],
        "local_cache_stocks": N,
        "long_history_days": 2822,
        "long_history_note": "2015-2025 长历史广度序列无逐日个股日线缓存，无法重建 Point-in-Time 股票池",
    },
    "pit": {},
    "reconciliation": {},
    "adjustment": {},
}

# ---------------- P0-2：Point-in-Time 逐日审计 ----------------
first_seen = np.where(valid.any(axis=1), np.argmax(valid, axis=1), -1)
last_seen = np.where(valid.any(axis=1), T - 1 - np.argmax(valid[:, ::-1], axis=1), -1)
cum_valid = np.cumsum(valid, axis=1)
# 与 MA250 完全一致的“滚动 250 个交易日窗口内有效 bar 数”
win250 = np.zeros_like(valid, dtype=np.int32)
for t in range(T):
    lo = max(0, t - 249)
    win250[:, t] = valid[:, lo:t + 1].sum(axis=1)

daily = []
for t in range(T):
    v = valid[:, t]
    traded = v & np.isfinite(amt[:, t]) & (amt[:, t] > 0)
    not_yet = (~traded) & ((first_seen < 0) | (first_seen > t))
    suspended = (~traded) & (first_seen >= 0) & (first_seen <= t)
    eligible = traded & (win250[:, t] >= 250)          # 与 MA250 同口径：滚动 250 窗口
    eligible_cum = traded & (cum_valid[:, t] >= 250)   # v94 旧口径：累计有效日
    warmup = traded & (~eligible)
    daily.append({
        "date": axis[t],
        "universe_total": int(N),
        "universe_seen_ever": int(((first_seen >= 0) & (first_seen <= t)).sum()),
        "universe_traded": int(traded.sum()),
        "universe_live": int(v.sum()),
        "universe_eligible_250d": int(eligible.sum()),
        "universe_eligible_250d_cumulative": int(eligible_cum.sum()),
        "excluded_not_yet_listed": int(not_yet.sum()),
        "excluded_suspended_or_missing": int(suspended.sum()),
        "excluded_warmup_lt_250d": int(warmup.sum()),
    })

checkpoints_idx = sorted(set([min(T - 1, int(round(i * (T - 1) / 19.0))) for i in range(20)]))
checkpoints = [daily[i] for i in checkpoints_idx]

out["pit"] = {
    "status": "SURVIVORSHIP_BIAS_NOT_RESOLVED",
    "reason": "meta.json 的 codes 仅含 2026-12-25 抓取时在市股票（5220 只）；384 日窗口内已退市股票无法从现有缓存补回，"
              "2822 日长历史也无逐日个股缓存。本轮已将 PIT 250日有效口径改为与 MA250 一致的滚动窗口，并输出逐日/抽查表，"
              "但退市股与历史逐日 ST/板块/停牌状态仍缺失，故幸存者偏差未解决。",
    "status_note": "PIT_READY_PARTIAL / SURVIVORSHIP_BIAS_NOT_RESOLVED",
    "audit_days": T,
    "daily": daily,
    "checkpoints": checkpoints,
    "checkpoint_count": len(checkpoints),
    "summary": {
        "first_day": daily[0],
        "last_day": daily[-1],
        "stocks_first_seen_after_window_start": int((first_seen > 0).sum()),
        "stocks_never_seen": int((first_seen < 0).sum()),
        "stocks_missing_on_last_day": int((~valid[:, -1]).sum()),
        "min_traded": min(x["universe_traded"] for x in daily),
        "max_traded": max(x["universe_traded"] for x in daily),
        "min_eligible_250d": min(x["universe_eligible_250d"] for x in daily),
        "max_eligible_250d": max(x["universe_eligible_250d"] for x in daily),
        "first_seen_is_cache_start_proxy": True,
    },
    "source_research": {
        "current_source": "腾讯财经 qfq/raw 日线 + meta.json codes（当前在市 5220 只）",
        "missing_fields": ["listing_date", "delisting_date", "historical_st_status",
                           "historical_board", "historical_suspension"],
        "candidate_sources": [
            {"source": "Tushare Pro", "api": "stock_basic(list_status='D'/'L'/'P') + daily",
             "covers": "退市股、上市/退市日期、历史 ST 名称变更", "status": "未接入（需 token，当前离线环境不可用）"},
            {"source": "Wind", "api": "get_stock_basicinfo / 退市股票列表",
             "covers": "上市/退市日、历史 ST、板块、停牌", "status": "连接器 connected，但批量历史个股回补成本高，未在本轮接入"},
            {"source": "东方财富", "api": "clist（含退市板块）+ 历史日线",
             "covers": "退市股清单与日线", "status": "当前离线代理不可达，未接入"},
        ],
        "next_step": "接入上述任一数据源，回补 2015-2025 退市股与逐日状态，再重建 2822 日个股缓存；在完成前保留 SURVIVORSHIP_BIAS_NOT_RESOLVED。",
    },
    "source_check": {
        "listing_date_field_present": False,
        "delisting_date_field_present": False,
        "historical_st_status_present": False,
        "historical_board_status_present": False,
        "current_st_approx_count": int(sum(is_st_current)),
        "current_board_distribution": {b: int(sum(1 for x in boards if x == b)) for b in sorted(set(boards))},
        "listing_date_proxy": "first_seen（384日缓存内首次有效日）；窗口首日已存在者无法区分真实上市日与缓存起点",
        "pre_listing_backfill_guard": "valid = ~isnan(arr[:,t,3]) 保证上市前不纳入；无未来上市数据回填",
    },
}

# ---------------- P1-2：MA250 与 PIT 有效样本逐股对账（最新交易日） ----------------
t = T - 1
live = valid[:, t]
traded = live & np.isfinite(amt[:, t]) & (amt[:, t] > 0)
ma250_valid = live & (win250[:, t] >= 250)
pit_valid = traded & (win250[:, t] >= 250)
pit_cum_valid = traded & (cum_valid[:, t] >= 250)
recon = {
    "date": axis[t],
    "definitions": {
        "ma250_valid": "当日有有效 qfq 收盘（live）且最近 250 个交易日窗口内有效 bar≥250",
        "pit_valid": "当日有有效收盘且成交额>0（traded，非停牌）且最近 250 日窗口有效 bar≥250",
        "pit_cum_valid": "v94 旧口径：当日 traded 且自缓存起点累计有效 bar≥250（与 MA250 滚动窗口不一致）",
    },
    "counts": {
        "ma250_valid": int(ma250_valid.sum()),
        "pit_valid": int(pit_valid.sum()),
        "pit_cum_valid": int(pit_cum_valid.sum()),
        "both_valid": int((ma250_valid & pit_valid).sum()),
        "ma250_valid_pit_invalid": int((ma250_valid & ~pit_valid).sum()),
        "ma250_invalid_pit_valid": int((pit_valid & ~ma250_valid).sum()),
        "both_invalid": int((~ma250_valid & ~pit_valid).sum()),
        "universe_total": int(N),
    },
    "ma250_only_breakdown": {
        "no_amount_or_suspended": int((ma250_valid & ~pit_valid & ~traded).sum()),
        "warmup_lt_250d": int((ma250_valid & ~pit_valid & traded).sum()),
    },
    "cum_vs_window_gap": {
        "pit_cum_minus_window": int((pit_cum_valid & ~pit_valid).sum()),
        "reason": "这些股票累计有效日≥250，但最近 250 日窗口内因停牌/缺数不足 250 根；MA250 使用滚动窗口，旧 PIT 使用累计口径，故出现差异。",
    },
    "explanation": "v94 报告的 4717 vs 3822（差 895）来自两个口径差异：MA250 用 live & 滚动250窗口，v94 PIT 用 traded & 累计250日。"
                   "统一为滚动窗口后，MA250=4717、PIT=3514，差 1203，全部为“有收盘但无成交额/停牌”的 live 非 traded 股票；"
                   "v94 的 3822 与 3514 差 308 是累计口径多算的停牌/缺 bar 股票。",
    "identity_checks": {
        "ma250_eq_both_plus_only": bool(int(ma250_valid.sum()) == int((ma250_valid & pit_valid).sum()) + int((ma250_valid & ~pit_valid).sum())),
        "pit_eq_both_plus_only": bool(int(pit_valid.sum()) == int((ma250_valid & pit_valid).sum()) + int((pit_valid & ~ma250_valid).sum())),
        "universe_eq_partition": bool(N == int((ma250_valid & pit_valid).sum()) + int((ma250_valid & ~pit_valid).sum())
                                     + int((pit_valid & ~ma250_valid).sum()) + int((~ma250_valid & ~pit_valid).sum())),
    },
}
out["reconciliation"] = recon

# ---------------- P1-3：复权因子跳变分层审计 ----------------
with np.errstate(divide="ignore", invalid="ignore"):
    ratio = np.where((rawc > 0) & np.isfinite(rawc), qfqc / rawc, np.nan)
with np.errstate(invalid="ignore"):
    jump = np.abs(np.diff(ratio, axis=1)) / np.where(np.isfinite(ratio[:, :-1]) & (ratio[:, :-1] > 0), ratio[:, :-1], np.nan)
ev_i, ev_t = np.where(np.isfinite(jump) & (jump > 0.005))
events_by_stock = {}
for i, tt in zip(ev_i, ev_t):
    events_by_stock.setdefault(int(i), []).append({
        "date": axis[tt + 1],
        "factor_change_pct": round(float(jump[i, tt] * 100), 3),
        "proxy_type": ("现金分红/小额除息代理" if jump[i, tt] <= 0.02 else
                       ("送转/中等除权代理" if jump[i, tt] <= 0.15 else "大比例送转/配股代理")),
    })

# 分层：板块 × 因子变化幅度；每格最多 3 只（优先跳变次数多/幅度大），保证覆盖四板块与三档
def severity(i):
    if not events_by_stock.get(i):
        return "none"
    m = max(e["factor_change_pct"] for e in events_by_stock[i])
    return "small" if m <= 2.0 else ("medium" if m <= 15.0 else "large")

cells = {}
for i in events_by_stock:
    key = (boards[i], severity(i))
    cells.setdefault(key, []).append(i)
sample_idx = []
cell_counts = {}
for key in sorted(cells):
    arr_i = sorted(cells[key], key=lambda i: (-len(events_by_stock[i]), i))[:3]
    sample_idx.extend(arr_i)
    cell_counts["%s|%s" % key] = len(arr_i)


def _ma(series, tt, n, val):
    if tt - n + 1 < 0:
        return None
    w = series[tt - n + 1:tt + 1]
    v = val[tt - n + 1:tt + 1]
    if v.sum() < n:
        return None
    return float(np.nanmean(w))


samples = []
for i in sample_idx:
    tt = T - 1
    qs, rs = qfqc[i], rawc[i]
    vq, vr = ~np.isnan(qs), ~np.isnan(rs)
    rows = {"code": codes[i], "board": boards[i], "severity": severity(i),
            "n_factor_jumps": len(events_by_stock[i]),
            "first_jump": events_by_stock[i][0]["date"],
            "jumps": events_by_stock[i][:5],
            "max_jump_pct": round(max(e["factor_change_pct"] for e in events_by_stock[i]), 3)}
    for nm, s, v in (("qfq", qs, vq), ("raw", rs, vr)):
        c = s[tt]
        ma20, ma250 = _ma(s, tt, 20, v), _ma(s, tt, 250, v)
        hi250 = float(np.nanmax(s[tt - 249:tt + 1])) if (tt >= 249 and v[tt - 249:tt + 1].sum() >= 250) else None
        r126 = float(s[tt] / s[tt - 126] - 1) * 100 if (tt >= 126 and v[tt] and v[tt - 126]) else None
        ret20 = float(s[tt] / s[tt - 20] - 1) * 100 if (tt >= 20 and v[tt] and v[tt - 20]) else None
        rows[nm] = {"close": None if not np.isfinite(c) else round(float(c), 3),
                    "ma20": None if ma20 is None else round(ma20, 3),
                    "ma250": None if ma250 is None else round(ma250, 3),
                    "hhv250": None if hi250 is None else round(hi250, 3),
                    "r126_pct": None if r126 is None else round(r126, 3),
                    "ret20_pct": None if ret20 is None else round(ret20, 3),
                    "near250_pct": None if (hi250 is None or not np.isfinite(c)) else round(float(c / hi250 * 100), 3)}
    samples.append(rows)


def _cross_ret(s, n):
    a, b = s[:, -1], s[:, -1 - n]
    ok = np.isfinite(a) & np.isfinite(b) & (b > 0)
    return np.where(ok, (a / np.where(ok, b, 1) - 1) * 100, np.nan)


def _dist(d):
    x = d[np.isfinite(d)]
    if len(x) == 0:
        return {"n": 0}
    return {"n": int(len(x)),
            "mean": round(float(np.mean(x)), 4),
            "median": round(float(np.median(x)), 4),
            "p90": round(float(np.percentile(x, 90)), 4),
            "p95": round(float(np.percentile(x, 95)), 4),
            "max": round(float(np.max(x)), 4)}


diff20 = np.abs(_cross_ret(qfqc, 20) - _cross_ret(rawc, 20))
diff126 = np.abs(_cross_ret(qfqc, 126) - _cross_ret(rawc, 126))
ratio_last = ratio[:, -1]
out["adjustment"] = {
    "price_roles_in_source": {
        "signal_price": "arr.npy = 腾讯 qfq 前复权 OHLC（radar_update.py:kline, radar_ind_v2.py:80）",
        "adjusted_price": "arr.npy qfq，连续价格；用于 MA/HHV250/RS 等信号",
        "execution_price": "v95 起组合成交模拟改用未复权价：buy=open_raw（qfq_open×raw_close/qfq_close），sell=raw_close.npy",
        "total_return_price": "未接入；qfq 仅作为含分红再投资的近似代理，现金分红/送转逐笔现金核算待补",
    },
    "source_label_bug": "v90(5) 数据源标签曾误写为“未复权收盘”，已在 v94 修正为 qfq 前复权",
    "stocks_with_factor_jump_gt_0_5pct": len(events_by_stock),
    "total_factor_jump_events": sum(len(x) for x in events_by_stock.values()),
    "sample_stocks": len(samples),
    "sample_method": "按 板块 × 因子变化幅度（small≤2% / medium≤15% / large>15%）分层，每格最多3只，优先跳变次数多者；非全样本推断",
    "sample_cells": cell_counts,
    "samples": samples,
    "samples_by_board": {b: int(sum(1 for s in samples if s["board"] == b)) for b in sorted(set(boards))},
    "samples_by_severity": {k: int(sum(1 for s in samples if s["severity"] == k)) for k in ("small", "medium", "large")},
    "company_action_proxy_note": "仅凭复权因子跳变无法区分现金分红/送转/配股；按跳变幅度做代理分档，精确类型需接入公司行为明细表。",
    "cross_section_return_diff_pct": {
        "ret20": _dist(diff20),
        "ret126": _dist(diff126),
        "qfq_factor_at_last_day_min": round(float(np.nanmin(ratio_last)), 4),
        "qfq_factor_at_last_day_max": round(float(np.nanmax(ratio_last)), 4),
        "valid_stocks_ret20": int(np.isfinite(diff20).sum()),
        "valid_stocks_ret126": int(np.isfinite(diff126).sum()),
        "missing_stocks_ret20": int((~np.isfinite(diff20)).sum()),
        "missing_stocks_ret126": int((~np.isfinite(diff126)).sum()),
    },
    "conclusion": "主指标用 qfq 前复权；v95 成交模拟已切换未复权买卖价。qfq 收益与 raw 收益在 126 日存在实质差异，"
                  "说明公司行为对长周期收益有影响；但现金分红再投资与逐笔公司行为现金仍未入账，保留 "
                  "CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED。",
}

p = os.path.join(R, "v95_audit_report.json")
io.open(p, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=2))
print("PIT", out["pit"]["status"], "days", T, "checkpoints", len(checkpoints))
print("PIT_LAST", json.dumps(out["pit"]["summary"]["last_day"], ensure_ascii=False))
print("RECON", json.dumps(recon["counts"], ensure_ascii=False))
print("RECON_BREAK", json.dumps(recon["ma250_only_breakdown"], ensure_ascii=False),
      json.dumps(recon["cum_vs_window_gap"], ensure_ascii=False))
print("ADJ", out["adjustment"]["stocks_with_factor_jump_gt_0_5pct"],
      out["adjustment"]["total_factor_jump_events"], "samples", len(samples),
      "bySeverity", out["adjustment"]["samples_by_severity"])
print("WROTE", p)
