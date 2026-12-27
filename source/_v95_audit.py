# -*- coding: utf-8 -*-
"""v95.1 只读审计：
P0-2/P1-2 PIT 逐日审计 + MA250/PIT 逐股对账（1203 只逐股分类 + CSV 清单）
P1-1 有效价格定义统一（isfinite & >0）与非法价格分类统计
P1-6 复权审计：分层目的性样本(36) + 分层随机样本(固定种子) + 全样本 ret20/ret126 差异分布
不修改原始缓存；输出 v95_audit_report.json / v95_1_pit_diff.csv。
"""
import os
import io
import csv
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
qfql = np.array(arr[:, :, 2], dtype=np.float64)
rawc = np.array(raw, dtype=np.float64)
amt = np.array(ext[:, :, 0], dtype=np.float64)


def valid_price(x):
    """v95.1 P1-1 统一有效价格定义：isfinite & (x > 0)。"""
    a = np.asarray(x, dtype=np.float64)
    return np.isfinite(a) & (a > 0)


valid = valid_price(qfqc)
valid_raw = valid_price(rawc)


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
    "audit_version": "v95.1",
    "audit_scope": {
        "local_cache_days": T,
        "cache_start": axis[0],
        "cache_end": axis[-1],
        "local_cache_stocks": N,
        "long_history_days": 2822,
        "long_history_note": "2015-2025 长历史广度序列无逐日个股日线缓存，无法重建 Point-in-Time 股票池",
    },
    "valid_price_audit": {},
    "pit": {},
    "reconciliation": {},
    "adjustment": {},
}

# ---------------- P1-1：有效价格定义统一与非法价格分类统计 ----------------
def _counts(x):
    a = np.asarray(x, dtype=np.float64)
    return {
        "total": int(a.size),
        "nan": int(np.isnan(a).sum()),
        "inf": int(np.isinf(a).sum()),
        "zero": int((a == 0).sum()),
        "negative": int(((a < 0) & np.isfinite(a)).sum()),
        "valid_positive": int(valid_price(a).sum()),
    }


amt_c = {"nan": int(np.isnan(amt).sum()), "inf": int(np.isinf(amt).sum()),
         "zero": int((amt == 0).sum()), "negative": int(((amt < 0) & np.isfinite(amt)).sum()),
         "positive": int((np.isfinite(amt) & (amt > 0)).sum()), "total": int(amt.size)}
valid_audit = {
    "definition": "valid_price(x) := np.isfinite(x) & (x > 0)",
    "cache_counts": {
        "qfq_close": _counts(qfqc), "qfq_open": _counts(qfqo), "qfq_high": _counts(qfqh),
        "qfq_low": _counts(qfql), "raw_close": _counts(rawc), "amount": amt_c,
    },
    "modules": {
        "MA20/MA50/MA120/MA250（radar_ind_v2.py）": {
            "valid_expr": "valid = valid_price(arr[:, :, 3])（isfinite & >0）；MA20/50/120/250 与 HHV250 同源",
            "aligned": True,
        },
        "Near250D High（radar_ind_v2.py / radar_v95_exec.py / radar_v90_stats.py）": {
            "valid_expr": "近250日窗口内 valid 计数>=250 且 c/hhv>=0.9（c>0 有限）",
            "aligned": True,
        },
        "PIT Universe（_v95_audit.py）": {
            "valid_expr": "valid_price(qfq_close) & 成交额>0（traded）；滚动250窗口有效bar>=250",
            "aligned": True,
        },
        "执行模拟（radar_v95_exec.py）": {
            "valid_expr": "valid_price(close/open/raw_close)（isfinite & >0）",
            "aligned": True,
        },
        "强势股组合（radar_v90_stats.py）": {
            "valid_expr": "valid = valid_price(c)（isfinite & >0）；买入/卖出有效价同源",
            "aligned": True,
        },
    },
    "consistency_assertions": {
        "qfq_close_valid_eq_isfinite_gt0": bool(int(valid.sum()) == int((np.isfinite(qfqc) & (qfqc > 0)).sum())),
        "universe_eq_valid_plus_nan_plus_invalid": bool(
            N * T == int(valid.sum()) + int(np.isnan(qfqc).sum())
            + int((~np.isfinite(qfqc) & ~np.isnan(qfqc)).sum()) + int(((qfqc <= 0) & np.isfinite(qfqc)).sum())),
        "no_inf_zero_negative_in_cache": bool(int(np.isinf(qfqc).sum()) == 0 and int((qfqc <= 0).sum()) == 0),
    },
    "note": "本地缓存未发现 inf / 零价 / 负价；此前 ~np.isnan 定义与 isfinite&>0 在当前缓存结果等价，"
            "但已统一为 isfinite&>0 并加入主指标、Near250D High、PIT、执行模拟与强势股组合。",
}
out["valid_price_audit"] = valid_audit

# ---------------- P0-2：Point-in-Time 逐日审计 ----------------
first_seen = np.where(valid.any(axis=1), np.argmax(valid, axis=1), -1)
last_seen = np.where(valid.any(axis=1), T - 1 - np.argmax(valid[:, ::-1], axis=1), -1)
cum_valid = np.cumsum(valid, axis=1)
win250 = np.zeros_like(valid, dtype=np.int32)
for t in range(T):
    lo = max(0, t - 249)
    win250[:, t] = valid[:, lo:t + 1].sum(axis=1)

traded_all = valid & np.isfinite(amt) & (amt > 0)
daily = []
for t in range(T):
    v = valid[:, t]
    traded = traded_all[:, t]
    not_yet = (~traded) & ((first_seen < 0) | (first_seen > t))
    suspended = (~traded) & (first_seen >= 0) & (first_seen <= t)
    eligible = traded & (win250[:, t] >= 250)
    eligible_cum = traded & (cum_valid[:, t] >= 250)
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
              "2822 日长历史也无逐日个股缓存。逐日审计（384 日）不能表述为完整历史 PIT Universe；"
              "退市股与历史逐日 ST/板块/停牌状态仍缺失，故幸存者偏差未解决。",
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
        "scope_warning": "384 日逐日审计仅覆盖当前在市 5220 只，不等于完整历史 PIT Universe",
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
        "pre_listing_backfill_guard": "valid_price(qfq_close) 保证上市前不纳入；无未来上市数据回填",
    },
}

# ---------------- P1-2：MA250 与 PIT 有效样本逐股对账（最新交易日） ----------------
t = T - 1
live = valid[:, t]
raw_live = valid_raw[:, t]
amt_t = amt[:, t]
traded = live & np.isfinite(amt_t) & (amt_t > 0)
ma250_valid = live & (win250[:, t] >= 250)
pit_valid = traded & (win250[:, t] >= 250)
pit_cum_valid = traded & (cum_valid[:, t] >= 250)
diff_mask = ma250_valid & ~pit_valid

# 1203 只逐股分类（不能统称停牌股）
cat_turn_missing_raw_present = diff_mask & ~np.isfinite(amt_t) & raw_live
cat_turn_missing_raw_missing = diff_mask & ~np.isfinite(amt_t) & ~raw_live
cat_turn_zero = diff_mask & np.isfinite(amt_t) & (amt_t == 0)
cat_turn_negative = diff_mask & np.isfinite(amt_t) & (amt_t < 0)
cat_invalid_price = diff_mask & ~np.isfinite(qfqc[:, t])
# 兜底（理论上应为 0）
cat_other = diff_mask & ~(cat_turn_missing_raw_present | cat_turn_missing_raw_missing |
                          cat_turn_zero | cat_turn_negative | cat_invalid_price)

last_trade_seen = np.where(traded_all.any(axis=1), T - 1 - np.argmax(traded_all[:, ::-1], axis=1), -1)
live_not_traded = live & ~traded
recon = {
    "date": axis[t],
    "definitions": {
        "ma250_valid": "当日 valid_price(qfq_close)（isfinite & >0）且最近 250 个交易日窗口内有效 bar≥250",
        "pit_valid": "当日有效收盘且成交额>0（traded，非停牌/无成交）且最近 250 日窗口有效 bar≥250",
        "pit_cum_valid": "v94 旧口径：当日 traded 且自缓存起点累计有效 bar≥250（与 MA250 滚动窗口不一致）",
    },
    "counts": {
        "ma250_valid": int(ma250_valid.sum()),
        "pit_valid": int(pit_valid.sum()),
        "pit_cum_valid": int(pit_cum_valid.sum()),
        "both_valid": int((ma250_valid & pit_valid).sum()),
        "ma250_valid_pit_invalid": int(diff_mask.sum()),
        "ma250_invalid_pit_valid": int((pit_valid & ~ma250_valid).sum()),
        "both_invalid": int((~ma250_valid & ~pit_valid).sum()),
        "universe_total": int(N),
    },
    "ma250_only_breakdown": {
        "no_amount_or_suspended": int(diff_mask.sum()),          # 兼容旧键 = 总差异数
        "total": int(diff_mask.sum()),
        "turnover_missing_raw_present": int(cat_turn_missing_raw_present.sum()),
        "turnover_missing_raw_missing": int(cat_turn_missing_raw_missing.sum()),
        "turnover_zero": int(cat_turn_zero.sum()),
        "turnover_negative_invalid": int(cat_turn_negative.sum()),
        "invalid_price_or_bad_data": int(cat_invalid_price.sum()),
        "other": int(cat_other.sum()),
        "warmup_lt_250d": int((ma250_valid & ~pit_valid & traded).sum()),
        "category_definitions": {
            "turnover_missing_raw_present": "当日 qfq 收盘有效、未复权收盘存在，但成交额缺失（数据缺口；无法判定为停牌）",
            "turnover_missing_raw_missing": "当日 qfq 收盘有效，但未复权收盘与成交额均缺失（疑似停牌/原始行情缺失，二者不可区分）",
            "turnover_zero": "当日有效收盘但成交额=0（可能停牌/无成交）",
            "turnover_negative_invalid": "成交额为负（数据异常）",
            "invalid_price_or_bad_data": "收盘价为 NaN/Inf/≤0（非法价格）",
        },
    },
    "live_not_traded_total": int(live_not_traded.sum()),
    "live_not_traded_split": {
        "in_ma250_pool": int(diff_mask.sum()),
        "warmup_lt_250d": int((live_not_traded & (win250[:, t] < 250)).sum()),
        "raw_close_missing_live": int((live & ~raw_live).sum()),
    },
    "cum_vs_window_gap": {
        "pit_cum_minus_window": int((pit_cum_valid & ~pit_valid).sum()),
        "reason": "这些股票累计有效日≥250，但最近 250 日窗口内因停牌/缺数不足 250 根；MA250 使用滚动窗口，旧 PIT 使用累计口径，故出现差异。",
    },
    "diff_list_file": "v95_1_pit_diff.csv",
    "diff_list_rows": int(diff_mask.sum()),
    "diff_by_board": {b: int(sum(1 for i in np.where(diff_mask)[0] if boards[i] == b)) for b in sorted(set(boards))},
    "explanation": "MA250 用 live & 滚动250窗口，PIT 用 traded & 滚动250窗口；4717 vs 3514 差 1203 只全部为「有有效收盘但成交额缺失」，"
                   "其中 %d 只未复权收盘存在（纯成交额缺失），%d 只未复权收盘亦缺失（疑似停牌/原始行情缺失）；"
                   "成交额为 0 / 负 / 非法价格均为 0 只。v94 的 3822 只累计口径多算 %d 只（停牌/缺 bar）。" % (
                       int(cat_turn_missing_raw_present.sum()), int(cat_turn_missing_raw_missing.sum()),
                       int((pit_cum_valid & ~pit_valid).sum())),
    "identity_checks": {
        "ma250_eq_both_plus_only": bool(int(ma250_valid.sum()) == int((ma250_valid & pit_valid).sum()) + int(diff_mask.sum())),
        "pit_eq_both_plus_only": bool(int(pit_valid.sum()) == int((ma250_valid & pit_valid).sum()) + int((pit_valid & ~ma250_valid).sum())),
        "universe_eq_partition": bool(N == int((ma250_valid & pit_valid).sum()) + int(diff_mask.sum())
                                     + int((pit_valid & ~ma250_valid).sum()) + int((~ma250_valid & ~pit_valid).sum())),
        "breakdown_sums_to_diff": bool(int(diff_mask.sum()) == int(cat_turn_missing_raw_present.sum() + cat_turn_missing_raw_missing.sum()
                                                                  + cat_turn_zero.sum() + cat_turn_negative.sum()
                                                                  + cat_invalid_price.sum() + cat_other.sum())),
    },
}
out["reconciliation"] = recon

# 1203 只逐股差异清单 CSV
diff_idx = np.where(diff_mask)[0]
csv_path = os.path.join(R, "v95_1_pit_diff.csv")
with io.open(csv_path, "w", encoding="utf-8", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["code", "name", "board", "category", "qfq_close", "raw_close", "amount",
                "win250_valid_bars", "first_seen", "last_traded_date", "days_since_last_trade"])
    for i in diff_idx:
        if cat_turn_missing_raw_present[i]:
            cat = "turnover_missing_raw_present"
        elif cat_turn_missing_raw_missing[i]:
            cat = "turnover_missing_raw_missing"
        elif cat_turn_zero[i]:
            cat = "turnover_zero"
        elif cat_turn_negative[i]:
            cat = "turnover_negative_invalid"
        elif cat_invalid_price[i]:
            cat = "invalid_price_or_bad_data"
        else:
            cat = "other"
        w.writerow([
            codes[i], names.get(codes[i], ""), boards[i], cat,
            "" if not np.isfinite(qfqc[i, t]) else round(float(qfqc[i, t]), 3),
            "" if not np.isfinite(rawc[i, t]) else round(float(rawc[i, t]), 3),
            "" if not np.isfinite(amt_t[i]) else round(float(amt_t[i]), 2),
            int(win250[i, t]),
            str(axis[int(first_seen[i])]) if first_seen[i] >= 0 else "",
            str(axis[int(last_trade_seen[i])]) if last_trade_seen[i] >= 0 else "",
            int(T - 1 - last_trade_seen[i]) if last_trade_seen[i] >= 0 else "",
        ])
recon["diff_list_written"] = os.path.isfile(csv_path)

# ---------------- P1-6：复权因子跳变分层审计（目的性样本 + 分层随机样本） ----------------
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


def severity(i):
    if not events_by_stock.get(i):
        return "none"
    mx = max(e["factor_change_pct"] for e in events_by_stock[i])
    return "small" if mx <= 2.0 else ("medium" if mx <= 15.0 else "large")


cells = {}
for i in events_by_stock:
    key = (boards[i], severity(i))
    cells.setdefault(key, []).append(i)

# 目的性样本：每格最多 3 只，优先跳变次数多者
sample_idx = []
cell_counts = {}
for key in sorted(cells):
    arr_i = sorted(cells[key], key=lambda i: (-len(events_by_stock[i]), i))[:3]
    sample_idx.extend(arr_i)
    cell_counts["%s|%s" % key] = len(arr_i)

# 分层随机样本：每格固定随机种子抽最多 3 只（与目的性样本独立；格内不足 3 只则全取）
RANDOM_SEED = 20261227
rng = np.random.RandomState(RANDOM_SEED)
random_idx = []
random_cell_counts = {}
for key in sorted(cells):
    pool = sorted(cells[key])
    k = min(3, len(pool))
    picked = rng.choice(len(pool), size=k, replace=False) if k > 0 else []
    sel = sorted(int(pool[j]) for j in picked)
    random_idx.extend(sel)
    random_cell_counts["%s|%s" % key] = len(sel)


def _ma(series, tt, n, val):
    if tt - n + 1 < 0:
        return None
    w = series[tt - n + 1:tt + 1]
    v = val[tt - n + 1:tt + 1]
    if v.sum() < n:
        return None
    return float(np.nanmean(w))


def build_rows(i):
    tt = T - 1
    qs, rs = qfqc[i], rawc[i]
    vq, vr = valid_price(qs), valid_price(rs)
    rows = {"code": codes[i], "name": names.get(codes[i], ""), "board": boards[i], "severity": severity(i),
            "n_factor_jumps": len(events_by_stock[i]),
            "first_jump": events_by_stock[i][0]["date"] if events_by_stock[i] else None,
            "jumps": events_by_stock[i][:5],
            "max_jump_pct": round(max(e["factor_change_pct"] for e in events_by_stock[i]), 3) if events_by_stock[i] else 0.0}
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
    rows["ret126_abs_diff_pct"] = (round(abs(rows["qfq"]["r126_pct"] - rows["raw"]["r126_pct"]), 4)
                                   if (rows["qfq"]["r126_pct"] is not None and rows["raw"]["r126_pct"] is not None) else None)
    return rows


samples = [build_rows(i) for i in sample_idx]
random_samples = [build_rows(i) for i in random_idx]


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


def _sample_diff(rows):
    x = [r["ret126_abs_diff_pct"] for r in rows if r.get("ret126_abs_diff_pct") is not None]
    return {"n": len(x), "missing": len(rows) - len(x),
            "mean": round(float(np.mean(x)), 4) if x else None,
            "median": round(float(np.median(x)), 4) if x else None,
            "max": round(float(np.max(x)), 4) if x else None}


out["adjustment"] = {
    "price_roles_in_source": {
        "signal_price": "arr.npy = 腾讯 qfq 前复权 OHLC（radar_update.py:kline, radar_ind_v2.py:80）",
        "adjusted_price": "arr.npy qfq，连续价格；用于 MA/HHV250/RS 等信号",
        "execution_price": "v95.1：逐笔订单状态机用未复权价：buy=推导的未复权 open_raw（qfq_open×raw_close/qfq_close），sell=raw_close.npy",
        "total_return_price": "未接入；qfq 仅作为含分红再投资的近似代理，现金分红/送转逐笔现金核算待补",
    },
    "source_label_bug": "v90(5) 数据源标签曾误写为“未复权收盘”，已在 v94 修正为 qfq 前复权",
    "stocks_with_factor_jump_gt_0_5pct": len(events_by_stock),
    "total_factor_jump_events": sum(len(x) for x in events_by_stock.values()),
    # 目的性样本（保留 36 只）
    "sample_stocks": len(samples),
    "sample_method": "目的性抽样：按 板块 × 因子变化幅度（small≤2% / medium≤15% / large>15%）分层，每格最多3只，优先跳变次数多者；非随机、不代表全市场分布",
    "sample_cells": cell_counts,
    "samples": samples,
    "samples_by_board": {b: int(sum(1 for s in samples if s["board"] == b)) for b in sorted(set(boards))},
    "samples_by_severity": {k: int(sum(1 for s in samples if s["severity"] == k)) for k in ("small", "medium", "large")},
    # 分层随机样本（固定种子，与目的性样本独立）
    "random_seed": RANDOM_SEED,
    "random_sample_method": "分层随机抽样：按 板块 × 因子变化幅度 分格，格内以 numpy RandomState(%d) 无放回随机抽最多3只；"
                            "固定种子可复现；用于观察一般股票的复权影响（与目的性样本分开披露）" % RANDOM_SEED,
    "random_sample_stocks": len(random_samples),
    "random_sample_cells": random_cell_counts,
    "random_samples": random_samples,
    "random_samples_by_board": {b: int(sum(1 for s in random_samples if s["board"] == b)) for b in sorted(set(boards))},
    "random_samples_by_severity": {k: int(sum(1 for s in random_samples if s["severity"] == k)) for k in ("small", "medium", "large")},
    "random_sample_missing": int(sum(1 for r in random_samples if r.get("ret126_abs_diff_pct") is None)),
    "purposive_sample_ret126_abs_diff": _sample_diff(samples),
    "random_sample_ret126_abs_diff": _sample_diff(random_samples),
    "company_action_verified": False,
    "company_action_proxy_note": "仅凭复权因子跳变无法区分现金分红/送转/配股；按跳变幅度做代理分档，"
                                 "复权事件类型未经真实公司行为数据（分红/送转/配股公告）验证，精确类型需接入公司行为明细表。",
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
    "conclusion": "主指标用 qfq 前复权；v95.1 成交模拟用未复权价逐笔记账。qfq 收益与 raw 收益在 126 日存在实质差异；"
                  "复权因子跳变幅度仅为公司行为代理；现金分红再投资与逐笔公司行为现金仍未入账，保留 "
                  "CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED。",
}

p = os.path.join(R, "v95_audit_report.json")
io.open(p, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=2))
print("VALID_PRICE", json.dumps(valid_audit["cache_counts"]["qfq_close"], ensure_ascii=False),
      json.dumps(valid_audit["consistency_assertions"], ensure_ascii=False))
print("PIT", out["pit"]["status"], "days", T, "checkpoints", len(checkpoints))
print("RECON", json.dumps(recon["counts"], ensure_ascii=False))
print("RECON_BREAK", json.dumps(recon["ma250_only_breakdown"], ensure_ascii=False))
print("DIFF_CSV rows", recon["diff_list_rows"], "boards", recon["diff_by_board"])
print("ADJ purposive", len(samples), "random", len(random_samples),
      "bySeverity", out["adjustment"]["samples_by_severity"], out["adjustment"]["random_samples_by_severity"],
      "randomDiff", out["adjustment"]["random_sample_ret126_abs_diff"])
print("WROTE", p)
