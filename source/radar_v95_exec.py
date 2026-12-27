# -*- coding: utf-8 -*-
"""v95 P0-1：A股真实成交约束模拟（执行价改用未复权价）。

与 v94 的差异：
  1) 买入价 = 未复权开盘价（由 qfq open × 同日 raw_close/qfq_close 还原），
     卖出价 = 未复权收盘价（raw_close.npy）；qfq 仅用于信号。
  2) 跌停/停牌无法卖出时不再“5 日后强制平仓”；超过延迟窗口仍无法卖出，
     标记 UNRESOLVED_EXIT，继续按未复权收盘逐日盯市至数据末端。
  3) 明确区分 filled / partial / unfilled_buy / unresolved_exit 四种状态。
  4) 所有 NAV 路径按逐日盯市计算，输出未解决持仓数量、占比与持续天数。
"""
import os
import json
import io
import numpy as np

A, V, TURN, PREC, RESV, TRAD = 0, 1, 2, 3, 4, 5
SCENARIOS = ("ideal", "with_fees", "limit_suspension", "liquidity_impact", "full_realistic")
MAX_SELL_DELAY = 5          # 跌停/停牌后最多尝试 5 个交易日，仍失败则 UNRESOLVED_EXIT
FUND = 1e8                  # 单批次组合规模
PARTICIPATION = 0.01        # 单股成交额参与上限
BASE_COST = 0.001           # 单边基础成本 10bp
STAMP_DUTY = 0.0005         # 卖出印花税 5bp
IMPACT_COEF = 0.001         # 参与率 1% 时单边冲击 10bp


def round2(x):
    """交易所价格最小变动单位 0.01 元的四舍五入（非银行家舍入）。"""
    return np.floor(np.asarray(x, dtype=np.float64) * 100.0 + 0.5) / 100.0


def _board(code):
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


def _base_limit(code):
    if code.startswith("bj"):
        return 0.30
    if code.startswith("sh688") or code.startswith("sz30"):
        return 0.20
    return 0.10


def _limit_pct(code, name):
    b = _base_limit(code)
    if name and ("ST" in str(name).upper()):
        return 0.05 if b == 0.10 else b
    return b


def build_execution_constraints(d, h, R_dir=None):
    """返回五档情景 × 持有期的真实成交约束统计。"""
    base_dir = R_dir or r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar"
    arr_p = os.path.join(base_dir, "arr.npy")
    raw_p = os.path.join(base_dir, "raw_close.npy")
    ext_p = os.path.join(base_dir, "ext.npy")
    meta_p = os.path.join(base_dir, "meta.json")
    names_p = os.path.join(base_dir, "names.json")
    if not all(os.path.isfile(p) for p in (arr_p, raw_p, ext_p, meta_p)):
        return {"available": False, "reason": "缺少个股缓存 arr/raw_close/ext/meta"}

    arr = np.load(arr_p, mmap_mode="r")
    raw = np.load(raw_p, mmap_mode="r")
    ext = np.load(ext_p, mmap_mode="r")
    meta = json.load(io.open(meta_p, encoding="utf-8"))
    names = json.load(io.open(names_p, encoding="utf-8")) if os.path.isfile(names_p) else {}
    codes = meta["codes"]
    axis = meta["axis"]
    N, T = int(arr.shape[0]), int(arr.shape[1])

    o = np.array(arr[:, :, 0], dtype=np.float64)
    c = np.array(arr[:, :, 3], dtype=np.float64)
    hi = np.array(arr[:, :, 1], dtype=np.float64)
    rawc = np.array(raw, dtype=np.float64)
    amt = np.array(ext[:, :, 0], dtype=np.float64)
    valid = ~np.isnan(c)

    with np.errstate(all="ignore"):
        # 同日复权因子 raw/qfq；qfq open × 因子 = 未复权 open
        fac = np.where((c > 0) & np.isfinite(c) & np.isfinite(rawc), rawc / c, np.nan)
        open_raw = o * fac

    lim = np.array([_limit_pct(codes[i], names.get(codes[i])) for i in range(N)], dtype=np.float64)
    ax_pos = {dd: i for i, dd in enumerate(axis)}
    dates = h["dates"]
    pos = np.array([ax_pos.get(dd, -1) for dd in dates], dtype=int)
    P = (d.get("v90", {}) or {}).get("tunable", {}).get("portfolio") or {}
    holds = P.get("holds") or [5, 20, 60]
    maxN = int(P.get("maxN", 300))

    sm_cache = {}

    def strong_mask(j):
        if j in sm_cache:
            return sm_cache[j]
        lo = max(0, j - 249)
        cnt = valid[:, lo:j + 1].sum(axis=1)
        with np.errstate(all="ignore"):
            hhv = np.nanmax(np.where(valid[:, lo:j + 1], hi[:, lo:j + 1], np.nan), axis=1)
            sm = (c[:, j] / np.where(hhv > 0, hhv, np.nan) >= 0.9) & (cnt >= 250) & valid[:, j]
        sm_cache[j] = sm
        return sm

    def _prev_close(j):
        """j 日的前收盘（未复权）；优先 ext.prec，其次 rawc[j-1]。"""
        prev = np.full(N, np.nan, dtype=np.float64)
        if j <= 0:
            return prev
        p_ext = np.array(ext[:, j, PREC], dtype=np.float64)
        prev = np.where(np.isfinite(p_ext) & (p_ext > 0), p_ext, prev)
        prev = np.where(np.isfinite(prev), prev, rawc[:, j - 1])
        return prev

    def _lot_positions(idx, wt, buy_ok, exit_j, unresolved, buy_cost, sell_cost, imp, je):
        """把单批次拆成个股持仓路径（weight, entry_j, exit_j, ret_path, unresolved）。
        ret_path[0] 为入场日 open_raw→rawc 收益并扣买入成本/冲击；中间日为 raw 收盘→收盘；
        已解决持仓在 exit_j 日扣卖出成本/印花税/冲击；UNRESOLVED_EXIT 不扣卖出费用，
        继续按未复权收盘逐日盯市至数据末端。"""
        pos = []
        for k in np.where(buy_ok)[0]:
            path = []
            with np.errstate(all="ignore"):
                r0 = rawc[idx[k], je] / open_raw[idx[k], je] - 1.0
            r0 = float(r0) if np.isfinite(r0) else 0.0
            path.append(r0 - buy_cost - float(imp[k]))
            ex = int(exit_j[k])
            for j in range(je + 1, ex + 1):
                p0, p1 = rawc[idx[k], j - 1], rawc[idx[k], j]
                r = (p1 / p0 - 1.0) if (np.isfinite(p0) and p0 > 0 and np.isfinite(p1)) else 0.0
                if j == ex and not bool(unresolved[k]):
                    r -= (sell_cost + float(imp[k]))
                path.append(float(r))
            pos.append({"w": float(wt[k]), "entry_j": int(je), "exit_j": ex,
                        "ret": path, "unresolved": bool(unresolved[k])})
        return pos

    res = {
        "available": True,
        "holds": {},
        "assumptions": {
            "fundPerLot": FUND,
            "participationCap": PARTICIPATION,
            "baseCostOneSide": BASE_COST,
            "stampDutySell": STAMP_DUTY,
            "impactModel": "sqrt(参与率/1%) × 10bp 单边；买入与卖出均计",
            "tPlus1": "买入 t+1 未复权开盘、最早卖出 t+1+w 未复权收盘（w≥5），逐笔满足 T+1",
            "limitUpBuy": "未复权开盘价 ≥ round(前收×(1+涨跌幅限制),2) 时无法买入",
            "limitDownSell": "卖出日未复权收盘 ≤ 跌停价时无法卖出；最多顺延 %d 个交易日，仍无法卖出则标记 UNRESOLVED_EXIT" % MAX_SELL_DELAY,
            "unresolvedExit": "UNRESOLVED_EXIT 不虚构卖出价，继续按未复权收盘逐日盯市至数据末端；不扣卖出费用",
            "suspension": "未复权收盘缺失或成交额≤0 视为停牌，禁止买入/卖出",
            "executionPrice": "买入=未复权 open（qfq_open × 同日 raw_close/qfq_close）；卖出=raw_close.npy 未复权收盘；qfq 仅用于信号",
            "priceReturnBasis": "成交与持仓收益按未复权价格计算，不含现金分红再投资；严格总收益口径仍待接入",
            "mddBasis": "逐日盯市 NAV（现金+在持批次市值；每批按 1/w 净值分配，最多 w 笔常规重叠；未解决持仓继续在持）",
            "sourceLimitation": "历史 ST/涨跌停状态用当前名称与板块规则近似，缺少逐日历史 ST/停牌/板块变更记录；成交率为模型估算值",
        },
        "statusDefinitions": {
            "filled": "全额买入并成功卖出（含跌停/停牌延迟后卖出）",
            "partial": "受成交额参与上限约束仅部分成交，且已成功卖出",
            "unfilled_buy": "涨停/停牌/无有效价格导致未建仓",
            "unresolved_exit": "已买入但超过最大延迟窗口仍无法卖出，继续盯市（可含部分成交）",
        },
        "priceRoles": {
            "signal_price": "qfq 前复权（arr.npy）",
            "adjusted_price": "qfq 前复权（arr.npy）",
            "execution_price": "未复权（open_raw 推导；raw_close.npy 收盘）",
            "total_return_price": "未接入（qfq 仅近似；现金分红再投资未计）",
        },
    }

    for w in holds:
        stats = {s: [] for s in SCENARIOS}
        fill = {s: [0, 0] for s in SCENARIOS}
        state = {s: {"filled": 0, "partial": 0, "unfilled_buy": 0,
                     "unresolved_exit": 0, "delayed_filled": 0, "targets": 0} for s in SCENARIOS}
        turnover = {s: [] for s in SCENARIOS}
        impact_bp = {s: [] for s in SCENARIOS}
        avg_stocks = {s: [] for s in SCENARIOS}
        unresolved_vals = {s: [] for s in SCENARIOS}
        unresolved_days = {s: [] for s in SCENARIOS}
        delay_days = {s: [] for s in SCENARIOS}
        t1_viol = {s: 0 for s in SCENARIOS}
        pos_by_scen = {s: {} for s in SCENARIOS}

        for i, dd in enumerate(dates):
            j0 = int(pos[i])
            if j0 < 0 or j0 + 1 + w >= T:
                continue
            sm = strong_mask(j0)
            if sm is None:
                continue
            idx = np.where(sm)[0][:maxN]
            n_idx = len(idx)
            if n_idx == 0:
                continue
            je = j0 + 1
            jx = j0 + 1 + w
            prev_buy = _prev_close(je)[idx]
            with np.errstate(all="ignore"):
                up_px = round2(prev_buy * (1.0 + lim[idx]))

            buy_valid = np.isfinite(open_raw[idx, je]) & (open_raw[idx, je] > 0) & \
                        np.isfinite(rawc[idx, je]) & np.isfinite(rawc[idx, je])
            tradable_buy = buy_valid & np.isfinite(amt[idx, je]) & (amt[idx, je] > 0)
            limit_up = np.isfinite(up_px) & (open_raw[idx, je] >= up_px - 1e-6)
            buy_clean = tradable_buy & (~limit_up)
            target_amt = FUND / float(max(1, n_idx))
            amt_buy = np.nan_to_num(amt[idx, je], nan=0.0, posinf=0.0, neginf=0.0)
            cap_amt = PARTICIPATION * amt_buy
            buyable_amt = np.minimum(target_amt, cap_amt)
            with np.errstate(all="ignore"):
                part_rate = np.where(amt_buy > 0, np.minimum(target_amt, cap_amt) / np.where(amt_buy > 0, amt_buy, 1.0), 0.0)
            imp = IMPACT_COEF * np.sqrt(np.maximum(np.nan_to_num(part_rate, nan=0.0), 0.0) / PARTICIPATION)

            for s in SCENARIOS:
                fees = s != "ideal"
                use_limits = s in ("limit_suspension", "full_realistic")
                use_liq = s in ("liquidity_impact", "full_realistic")
                if s == "ideal":
                    buy_ok = buy_valid
                elif use_limits:
                    buy_ok = buy_clean
                else:
                    buy_ok = tradable_buy if fees else buy_valid

                if use_liq:
                    wt = np.where(buy_ok, buyable_amt / FUND, 0.0)
                    partial = buy_ok & (buyable_amt < target_amt - 1e-9)
                else:
                    wt = np.where(buy_ok, 1.0 / float(max(1, int(buy_ok.sum()))), 0.0)
                    partial = np.zeros(n_idx, dtype=bool)

                # 卖出：从 jx 起尝试，最多顺延 MAX_SELL_DELAY 日
                sell_j = np.full(n_idx, -1, dtype=int)
                sell_px = np.full(n_idx, np.nan, dtype=np.float64)
                for k in range(0, MAX_SELL_DELAY + 1):
                    j = jx + k
                    if j >= T:
                        break
                    cand = buy_ok & (sell_j < 0) & np.isfinite(rawc[idx, j]) & \
                           np.isfinite(amt[idx, j]) & (amt[idx, j] > 0)
                    if use_limits:
                        prev_j = _prev_close(j)
                        with np.errstate(all="ignore"):
                            dn = round2(prev_j[idx] * (1.0 - lim[idx]))
                        ld = np.isfinite(dn) & (rawc[idx, j] <= dn + 1e-6)
                        cand = cand & (~ld)
                    if k == 0:
                        first_ok = cand.copy()
                    if cand.any():
                        sell_j[cand] = j
                        sell_px[cand] = rawc[idx[cand], j]
                bought = buy_ok
                resolved = bought & (sell_j >= 0)
                unresolved = bought & (sell_j < 0)
                exit_j = np.where(resolved, sell_j, T - 1).astype(int)
                delayed = resolved & (sell_j > jx)
                for arr_j in (exit_j[bought],):
                    if (arr_j <= je).any():
                        t1_viol[s] += int((arr_j <= je).sum())

                imp_use = imp if use_liq else np.zeros(n_idx, dtype=np.float64)
                buy_cost = BASE_COST
                sell_cost = BASE_COST + (STAMP_DUTY if fees else 0.0)
                positions = _lot_positions(
                    idx, wt, buy_ok, exit_j, unresolved,
                    buy_cost, sell_cost, imp_use, je)
                pos_by_scen[s].setdefault(je, []).append(positions)

                # 该信号日等权组合的买入持有收益（现金部分收益 0）
                invested = sum(p["w"] for p in positions)
                lot_ret = (1.0 - invested) + sum(
                    p["w"] * float(np.prod([1.0 + x for x in p["ret"]])) for p in positions)
                lot_ret -= 1.0
                stats[s].append(float(lot_ret))
                unres_val = sum(
                    p["w"] * float(np.prod([1.0 + x for x in p["ret"]]))
                    for p in positions if p["unresolved"])
                state[s]["targets"] += n_idx
                state[s]["filled"] += int((resolved & ~partial).sum())
                state[s]["partial"] += int((resolved & partial).sum())
                state[s]["unfilled_buy"] += int((~buy_ok).sum())
                state[s]["unresolved_exit"] += int(unresolved.sum())
                state[s]["delayed_filled"] += int(delayed.sum())
                fill[s][0] += int(bought.sum())
                fill[s][1] += n_idx
                turnover[s].append(float(np.nansum(wt) * 2.0))
                impact_bp[s].append(float(np.nansum(wt * imp_use)) * 1e4)
                avg_stocks[s].append(float(bought.sum()))
                unresolved_vals[s].append(unres_val)
                if unresolved.any():
                    unresolved_days[s].append(int(T - 1 - jx))
                for k in np.where(delayed)[0]:
                    delay_days[s].append(int(sell_j[k] - jx))

        blk = {}
        for s in SCENARIOS:
            if not stats[s]:
                blk[s] = {"n": 0}
                continue
            a = np.array(stats[s], dtype=np.float64) * 100.0
            sim = _simulate_overlap_nav_v95(pos_by_scen[s], w, n_days=T)
            st = state[s]
            bought_n = fill[s][0]
            blk[s] = {
                "n": int(len(a)),
                "meanPct": round(float(a.mean()), 2),
                "winPct": round(float((a > 0).mean() * 100.0), 2),
                "mddPct": round(float(sim["mdd"]), 2),
                "navTotalRetPct": round(float(sim["totalRet"]), 2),
                "turnoverX": round(float(np.mean(turnover[s])), 2),
                "fillRatePct": round(100.0 * bought_n / max(1, fill[s][1]), 2),
                "filledRatePct": round(100.0 * st["filled"] / max(1, st["targets"]), 2),
                "partialRatePct": round(100.0 * st["partial"] / max(1, st["targets"]), 2),
                "unfilledRatePct": round(100.0 * (1.0 - bought_n / max(1, fill[s][1])), 2),
                "unresolvedExitPct": round(100.0 * st["unresolved_exit"] / max(1, st["targets"]), 2),
                "unresolvedExitCount": int(st["unresolved_exit"]),
                "unresolvedAvgDays": round(float(np.mean(unresolved_days[s])) if unresolved_days[s] else 0.0, 1),
                "unresolvedValuePct": round(100.0 * float(np.mean(unresolved_vals[s])) if unresolved_vals[s] else 0.0, 3),
                "delayedFillPct": round(100.0 * st["delayed_filled"] / max(1, st["targets"]), 2),
                "avgExitDelayDays": round(float(np.mean(delay_days[s])) if delay_days[s] else 0.0, 2),
                "avgImpactBp": round(float(np.mean(impact_bp[s])), 2),
                "avgStocks": round(float(np.mean(avg_stocks[s])), 1),
                "statusCounts": {k: int(st[k]) for k in
                                 ("filled", "partial", "unfilled_buy", "unresolved_exit", "delayed_filled", "targets")},
                "tPlus1Violations": int(t1_viol[s]),
            }
        res["holds"][str(w)] = blk
    return res


def _simulate_overlap_nav_v95(lots, w, n_days=None):
    """逐日盯市 NAV，允许 lot 自带 exit_j（用于 UNRESOLVED_EXIT 延长持有）。"""
    cash = 1.0
    active = []
    E_prev = 1.0
    nav = [1.0]
    daily_ret = []
    if not lots:
        return {"nav": nav, "daily_ret": daily_ret, "mdd": 0.0, "totalRet": 0.0}
    start = min(lots.keys())
    end = n_days if n_days is not None else (max(lots.keys()) + w + 1)
    end = max(end, start + 1)
    for je in range(start, end):
        # 1) 已有持仓逐日盯市并按 exit_j 释放现金（个股级，未解决持仓只锁定自身市值）
        keep = []
        for p in active:
            k = je - p["entry_j"]
            v0 = p["value"]
            r = p["ret"][k] if 0 <= k < len(p["ret"]) else 0.0
            v1 = v0 * (1.0 + r)
            if je >= p["exit_j"]:
                cash += v1
            else:
                keep.append({"entry_j": p["entry_j"], "exit_j": p["exit_j"],
                             "value": v1, "ret": p["ret"]})
        active = keep
        # 2) 当日新信号批次：分配 min(现金, 上日净值 / w)，按个股权重建仓
        for lot_positions in lots.get(je, []):
            alloc = min(cash, E_prev / max(1, w))
            if alloc <= 0 or not lot_positions:
                continue
            invested = sum(p["w"] for p in lot_positions)
            cash -= alloc * invested
            for p in lot_positions:
                v = alloc * p["w"] * (1.0 + p["ret"][0])
                active.append({"entry_j": je, "exit_j": p["exit_j"],
                               "value": v, "ret": p["ret"]})
        E_now = cash + sum(p["value"] for p in active)
        daily_ret.append(E_now / E_prev - 1.0 if E_prev > 0 else 0.0)
        nav.append(E_now)
        E_prev = E_now
        if not active and cash <= 1e-15:
            break
    peak = 1.0
    mdd = 0.0
    for x in nav:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1.0)
    return {"nav": nav, "daily_ret": daily_ret, "mdd": mdd * 100.0,
            "totalRet": (nav[-1] - 1.0) * 100.0}
