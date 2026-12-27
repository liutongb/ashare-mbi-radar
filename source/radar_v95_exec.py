# -*- coding: utf-8 -*-
"""v95.1 P0-1/P0-2：A股逐笔订单级成交约束模拟（股数 / 现金 / 持仓 / NAV 闭环）。

相对 v95 的变化：
  1) 买入与卖出双向均受「单日成交额 × 1%」参与上限约束：卖出按卖出日成交额计算可卖股数，
     卖不完的剩余股数保留，后续交易日继续挂单，每个交易日重新计算卖出端冲击成本。
  2) 超过延迟窗口（MAX_SELL_DELAY 个交易日）仍有剩余股数 → UNRESOLVED_EXIT，冻结卖出、
     不虚构卖出价，剩余股数按未复权收盘逐日盯市至数据末端；部分卖出不再被当成全部平仓。
  3) 全流程以「股数」记账：目标股数、买入成交股数、卖出成交股数、剩余股数、买入金额、
     卖出金额、现金、逐日 NAV 全部逐笔闭环（100 股整数手）。
  4) 成交率拆分为六个独立指标（禁止再用「买入订单数量成交率」冒充整体真实成交率）：
       buy_order_fill_rate / buy_amount_fill_rate / sell_order_fill_rate /
       sell_amount_fill_rate / full_exit_rate / unresolved_exit_rate
  5) 资金时点：每日先在开盘用「上日收盘后的可用现金」买入，再在收盘卖出到期持仓，
     不再用当日收盘卖出所得资金去支付当日开盘买入（消除 v95 的日内前视）。
  6) 有效价格统一为 isfinite(x) & (x > 0)。
"""
import os
import io
import json
import numpy as np

A, V, TURN, PREC, RESV, TRAD = 0, 1, 2, 3, 4, 5
SCENARIOS = ("ideal", "with_fees", "limit_suspension", "liquidity_impact", "full_realistic")
MAX_SELL_DELAY = 5          # 跌停/停牌/卖不完后最多再顺延 5 个交易日，仍卖不完则 UNRESOLVED_EXIT
FUND = 1e8                  # 单批次组合规模（1 亿元）
PARTICIPATION = 0.01        # 单股单日成交额参与上限 1%（买入与卖出对称）
BASE_COST = 0.001           # 单边基础成本 10bp
STAMP_DUTY = 0.0005         # 卖出印花税 5bp
IMPACT_COEF = 0.001         # 参与率 1% 时单边冲击 10bp（sqrt 模型）
LOT = 100                   # A 股 1 手 = 100 股


def _json_default(o):
    """numpy 标量 → Python 原生类型（供 JSON 序列化）。"""
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError("not serializable: %r" % (type(o),))


def round2(x):
    """交易所价格最小变动单位 0.01 元的四舍五入（非银行家舍入）。"""
    return np.floor(np.asarray(x, dtype=np.float64) * 100.0 + 0.5) / 100.0


def valid_price(x):
    """v95.1 P1-1 统一有效价格定义：有限且严格为正。"""
    a = np.asarray(x, dtype=np.float64)
    return np.isfinite(a) & (a > 0)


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


def _ffill_price(x):
    """沿时间前向填充有效价格（停牌日按最近有效收盘盯市）。"""
    m = np.array(x, dtype=np.float64, copy=True)
    ok = valid_price(m)
    for j in range(1, m.shape[1]):
        need = ~ok[:, j]
        m[need, j] = m[need, j - 1]
        ok[:, j] |= ok[:, j - 1]
    return m


def _prev_close_at(rawc, prec, j):
    """j 日的前收盘（未复权）：优先 ext.prec（实际全 NaN），否则 rawc[:, j-1]。"""
    n = rawc.shape[0]
    prev = np.full(n, np.nan, dtype=np.float64)
    if prec is not None:
        pe = np.asarray(prec[:, j], dtype=np.float64)
        prev = np.where(np.isfinite(pe) & (pe > 0), pe, prev)
    if j > 0:
        rb = np.asarray(rawc[:, j - 1], dtype=np.float64)
        prev = np.where(np.isfinite(prev), prev, rb)
    return prev


def _fill_prices(open_raw, rawc, amt, lim, prec, j):
    """买入日 j 的成交价/目标股数相关输入（未复权）。"""
    return _prev_close_at(rawc, prec, j)


def simulate_orders(open_raw, rawc, amt, lim, entries, w, *,
                    fees=False, limits=False, liq=False,
                    fund=FUND, participation=PARTICIPATION, base_cost=BASE_COST,
                    stamp_duty=STAMP_DUTY, impact_coef=IMPACT_COEF,
                    max_sell_delay=MAX_SELL_DELAY, lot=LOT, prec=None,
                    collect_orders=False):
    """逐笔订单状态机（纯函数，可脱离真实缓存用合成数据做确定性单测）。

    参数
    ----
    open_raw : (N,T) 未复权开盘价（由 qfq_open × raw_close/qfq_close 推导）
    rawc     : (N,T) 未复权收盘价
    amt      : (N,T) 当日成交额（元）
    lim      : (N,)  涨跌幅限制（0.10/0.20/0.30/0.05）
    entries  : [(entry_day_j, idx_array), ...] 已排序的信号批次；idx 为候选股票索引
    w        : 持有交易日数（买入日 je 开盘买，je+w 收盘起卖）
    fees/limits/liq : 成本 / 涨跌停停牌 / 成交额参与上限与冲击 三组约束开关

    返回
    ----
    dict: nav(逐日, 起点 fund 归一化见 totalRetPct/mddPct), cohorts(逐批次), agg(汇总量), orders
    """
    N, T = rawc.shape
    open_raw = np.asarray(open_raw, dtype=np.float64)
    rawc = np.asarray(rawc, dtype=np.float64)
    amt = np.asarray(amt, dtype=np.float64)
    lim = np.asarray(lim, dtype=np.float64)
    lot = int(lot)
    mark = _ffill_price(rawc)
    by_day = {}
    for je, idx in entries:
        by_day.setdefault(int(je), []).append(np.asarray(idx, dtype=int))

    cash = float(fund)
    E_prev = float(fund)
    cohorts = []
    active = []
    nav = []
    t1_viol = 0
    day_nav = {}

    j_start = min(by_day.keys()) if by_day else None
    for j in range(j_start if j_start is not None else 0, T):
        # ---------------- 1) 开盘：新批次买入（只用上日收盘后的现金） ----------------
        for idx in by_day.get(j, []):
            n_idx = len(idx)
            alloc = min(cash, E_prev / float(max(1, w)))
            if alloc <= 1e-9 or n_idx == 0:
                # 开盘买入只能用上日收盘后的现金；无可用资金则当日不生成订单（不使用当日收盘卖出所得，避免前视）
                continue
            cash -= alloc
            tgt_amt = alloc / max(1, n_idx) / (1.0 + (base_cost if fees else 0.0))
            c = {
                "je": int(j), "exit_start": int(j + w), "idx": idx, "m": n_idx,
                "alloc": float(alloc),
                "target_amt": np.full(n_idx, tgt_amt, dtype=np.float64),
                "target_shares": np.zeros(n_idx, dtype=np.int64),
                "buy_shares": np.zeros(n_idx, dtype=np.int64),
                "buy_amount": np.zeros(n_idx, dtype=np.float64),
                "buy_fee": np.zeros(n_idx, dtype=np.float64),
                "buy_price": np.zeros(n_idx, dtype=np.float64),
                "buy_imp": np.zeros(n_idx, dtype=np.float64),
                "partial_buy": np.zeros(n_idx, dtype=bool),
                "buy_blocked": np.full(n_idx, "no_cash_allocation", dtype=object),   # 未成交原因
                "shares": np.zeros(n_idx, dtype=np.int64),
                "sell_shares": np.zeros(n_idx, dtype=np.int64),
                "sell_amount": np.zeros(n_idx, dtype=np.float64),
                "sell_fee": np.zeros(n_idx, dtype=np.float64),
                "sell_imp_total": np.zeros(n_idx, dtype=np.float64),
                "sell_days": ([[] for _ in range(n_idx)] if collect_orders else None),
                "first_sell_j": np.full(n_idx, -1, dtype=np.int64),
                "last_sell_j": np.full(n_idx, -1, dtype=np.int64),
                "exit_day": np.full(n_idx, -1, dtype=np.int64),
                "resolved": np.zeros(n_idx, dtype=bool),
                "unresolved": np.zeros(n_idx, dtype=bool),
                "returned": 0.0,
                "proceeds": 0.0,
            }
            if alloc > 0 and n_idx > 0:
                op = open_raw[idx, j]
                rc = rawc[idx, j]
                aa = amt[idx, j]
                pv = _fill_prices(open_raw, rawc, amt, lim, prec, j)[idx]
                v_open = valid_price(op) & valid_price(rc)
                tradable = v_open & np.isfinite(aa) & (aa > 0)
                if not (fees or limits or liq):
                    buy_ok = v_open.copy()
                else:
                    buy_ok = tradable.copy()
                blocked = np.full(n_idx, "", dtype=object)
                blocked[~v_open] = "no_valid_price"
                blocked[v_open & ~tradable] = "suspended_or_no_turnover"
                if limits:
                    with np.errstate(all="ignore"):
                        up_px = round2(pv * (1.0 + lim[idx]))
                    lim_up = valid_price(up_px) & v_open & (op >= up_px - 1e-6)
                    buy_ok &= ~lim_up
                    blocked[lim_up & (blocked == "")] = "limit_up_open"
                c["buy_blocked"] = blocked
                # 目标股数（按未复权开盘价、整手）
                with np.errstate(all="ignore"):
                    ts = np.where(v_open, np.floor(np.where(v_open, tgt_amt, 0.0) / np.where(v_open, op, 1.0) / lot + 1e-9), 0.0) * lot
                c["target_shares"] = np.where(v_open, ts, 0.0).astype(np.int64)
                if buy_ok.any():
                    tgt = tgt_amt
                    if liq:
                        cap = participation * np.where(np.isfinite(aa) & (aa > 0), aa, 0.0)
                        planned = np.minimum(tgt, cap)
                        with np.errstate(all="ignore"):
                            part_rate = np.where(aa > 0, planned / np.where(aa > 0, aa, 1.0), 0.0)
                        imp = impact_coef * np.sqrt(np.maximum(part_rate, 0.0) / participation)
                        exec_px = np.where(v_open, op, 0.0) * (1.0 + imp)
                        shares = np.floor(np.where(buy_ok, planned, 0.0) / np.where(buy_ok, exec_px, 1.0) / lot + 1e-9) * lot
                        partial = buy_ok & (tgt > cap + 1e-9)
                    else:
                        imp = np.zeros(n_idx, dtype=np.float64)
                        exec_px = np.where(v_open, op, 0.0)
                        shares = np.floor(np.where(buy_ok, tgt, 0.0) / np.where(buy_ok, exec_px, 1.0) / lot + 1e-9) * lot
                        partial = np.zeros(n_idx, dtype=bool)
                    shares = shares.astype(np.int64)
                    spend = shares * exec_px
                    fee = spend * (base_cost if fees else 0.0)
                    total = spend + fee
                    # 现金硬约束：合计花费不得超过本批次分配额 alloc（费用/整手舍入导致的小幅超额按大手数递减）
                    excess = float(total.sum() - alloc)
                    if excess > 1e-6:
                        order = np.argsort(-total)
                        for k in order:
                            if excess <= 1e-6:
                                break
                            if shares[k] <= 0:
                                continue
                            px_k = float(exec_px[k])
                            one_lot_cost = px_k * lot * (1.0 + (base_cost if fees else 0.0))
                            need_lots = int(np.ceil(excess / one_lot_cost))
                            cut = min(int(shares[k] // lot), max(0, need_lots))
                            if cut <= 0:
                                continue
                            shares[k] -= cut * lot
                            excess -= cut * one_lot_cost
                        spend = shares * exec_px
                        fee = spend * (base_cost if fees else 0.0)
                        total = spend + fee
                    c["buy_shares"] = shares
                    c["buy_amount"] = spend
                    c["buy_fee"] = fee
                    c["buy_price"] = np.where(shares > 0, exec_px, 0.0)
                    c["buy_imp"] = np.where(shares > 0, imp, 0.0)
                    c["partial_buy"] = partial & (shares > 0)
                    c["shares"] = shares.copy()
                    blocked[shares <= 0] = "below_one_lot"
                    spent = float(total.sum())
                    cash += float(alloc) - spent     # 未用完的分配额当日退回现金池
                    c["returned"] = float(alloc) - spent
                else:
                    c["returned"] = float(alloc)
                    cash += float(alloc)
            else:
                c["returned"] = float(alloc)
                cash += float(alloc)
            cohorts.append(c)
            if c["shares"].sum() > 0:
                active.append(c)

        # ---------------- 2) 收盘：到期持仓卖出（双向参与上限 / 部分卖出 / 逐日重算冲击） ----------------
        for c in active:
            if j < c["exit_start"] or j > c["exit_start"] + max_sell_delay:
                continue
            rem = c["shares"]
            mask = (rem > 0) & (~c["unresolved"]) & (~c["resolved"])
            if mask.any():
                sub = np.where(mask)[0]
                ii = c["idx"][sub]
                px = rawc[ii, j]
                aa = amt[ii, j]
                tradable = valid_price(px) & np.isfinite(aa) & (aa > 0)
                if limits:
                    pv = _prev_close_at(rawc, prec, j)[ii]
                    with np.errstate(all="ignore"):
                        dn = round2(pv * (1.0 - lim[ii]))
                    ld = valid_price(dn) & valid_price(px) & (px <= dn + 1e-6)
                    tradable &= ~ld
                sellable_pos = sub[tradable]
                if len(sellable_pos) > 0:
                    sh = rem[sellable_pos].astype(np.float64)
                    p = px[tradable]
                    a_ok = aa[tradable]
                    if liq:
                        cap = participation * a_ok
                        desired = sh * p
                        with np.errstate(all="ignore"):
                            part_rate = np.minimum(desired, cap) / a_ok
                        imp = impact_coef * np.sqrt(np.maximum(part_rate, 0.0) / participation)
                        exec_px = p * (1.0 - imp)
                        cap_sh = np.floor(cap / (exec_px * lot) + 1e-9) * lot
                        sell_sh = np.minimum(sh, cap_sh)
                    else:
                        imp = np.zeros(len(sellable_pos), dtype=np.float64)
                        exec_px = p
                        sell_sh = sh
                    sold = sell_sh > 0
                    if sold.any():
                        sp = sellable_pos[sold]
                        ss = sell_sh[sold]
                        ep = exec_px[sold]
                        im = imp[sold]
                        gross = ss * ep
                        fee = gross * ((base_cost + stamp_duty) if fees else 0.0)
                        c["shares"][sp] -= ss.astype(np.int64)
                        c["sell_shares"][sp] += ss.astype(np.int64)
                        c["sell_amount"][sp] += gross
                        c["sell_fee"][sp] += fee
                        c["sell_imp_total"][sp] += gross * im
                        first = c["first_sell_j"][sp] < 0
                        c["first_sell_j"][sp[first]] = j
                        c["last_sell_j"][sp] = j
                        net = float((gross - fee).sum())
                        cash += net
                        c["proceeds"] += net
                        now_zero = sp[c["shares"][sp] == 0]
                        c["resolved"][now_zero] = True
                        c["exit_day"][now_zero] = j
                        if collect_orders:
                            for q, s_q, px_q, im_q, gr_q in zip(sp, ss, ep, im, gross):
                                c["sell_days"][int(q)].append({
                                    "day": int(j), "shares": int(s_q), "price": float(px_q),
                                    "impactBp": float(im_q * 1e4), "amount": float(gr_q),
                                })
            # 延迟窗口最后一日：仍有剩余股数 → UNRESOLVED_EXIT（冻结卖出，继续盯市）
            if j == c["exit_start"] + max_sell_delay:
                still = (c["shares"] > 0) & (~c["resolved"])
                if still.any():
                    c["unresolved"] |= still

        # ---------------- 3) 逐日盯市 NAV = 现金 + Σ 剩余股数 × 未复权收盘 ----------------
        pos_val = 0.0
        for c in active:
            if c["shares"].sum() > 0:
                pos_val += float((c["shares"] * mark[c["idx"], j]).sum())
        E_now = cash + pos_val
        nav.append(E_now)
        day_nav[j] = E_now
        E_prev = E_now

    # ---------------- 汇总 ----------------
    base_nav = float(fund)
    nav_arr = np.array(nav, dtype=np.float64) if nav else np.array([base_nav])
    peak = base_nav
    mdd = 0.0
    for x in nav_arr:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1.0)
    total_ret = (nav_arr[-1] / base_nav - 1.0) * 100.0

    agg = {
        "targets": 0, "target_amount": 0.0,
        "bought_orders": 0, "buy_amount": 0.0, "buy_fee": 0.0,
        "filled_buy_shares": 0, "sell_orders": 0, "filled_sell_shares": 0,
        "sell_amount": 0.0, "sell_fee": 0.0,
        "fully_exited_orders": 0, "unresolved_orders": 0,
        "filled_cnt": 0, "partial_cnt": 0, "unfilled_buy_cnt": 0, "unresolved_exit_cnt": 0,
        "delayed_filled_cnt": 0,
        "status_targets": 0,
    }
    cohorts_out = []
    orders_out = []
    unres_days = []
    delay_days = []
    impact_bp_list = []
    turnover_list = []
    avg_stocks_list = []
    unres_val_list = []
    lot_rets = []
    for c in cohorts:
        idx = c["idx"]
        m = c["m"]
        alloc = c["alloc"]
        bought = c["buy_shares"] > 0
        remaining = c["shares"]
        resolved = c["resolved"] & bought
        unresolved = (remaining > 0)
        delayed = resolved & (c["exit_day"] > c["exit_start"])
        # 状态：互斥四分
        st_filled = bought & (remaining == 0) & (~c["partial_buy"])
        st_partial = bought & (remaining == 0) & c["partial_buy"]
        st_unfilled = ~bought
        st_unres = unresolved
        mv_end = remaining * mark[idx, T - 1] if m > 0 else np.zeros(0)
        unresolved_mv = float(mv_end.sum())
        proceeds_total = c["returned"] + c["proceeds"] + unresolved_mv
        lot_ret = (proceeds_total / alloc - 1.0) if alloc > 0 else 0.0
        if alloc > 0:
            lot_rets.append(lot_ret)
        agg["targets"] += m
        agg["status_targets"] += m
        agg["target_amount"] += float(alloc)
        agg["bought_orders"] += int(bought.sum())
        agg["buy_amount"] += float(c["buy_amount"].sum())
        agg["buy_fee"] += float(c["buy_fee"].sum())
        agg["filled_buy_shares"] += int(c["buy_shares"].sum())
        agg["sell_orders"] += int((c["sell_shares"] > 0).sum())
        agg["filled_sell_shares"] += int(c["sell_shares"].sum())
        agg["sell_amount"] += float(c["sell_amount"].sum())
        agg["sell_fee"] += float(c["sell_fee"].sum())
        agg["fully_exited_orders"] += int((bought & (remaining == 0)).sum())
        agg["unresolved_orders"] += int(unresolved.sum())
        agg["filled_cnt"] += int(st_filled.sum())
        agg["partial_cnt"] += int(st_partial.sum())
        agg["unfilled_buy_cnt"] += int(st_unfilled.sum())
        agg["unresolved_exit_cnt"] += int(st_unres.sum())
        agg["delayed_filled_cnt"] += int(delayed.sum())
        for k in np.where(unresolved)[0]:
            unres_days.append(int(T - 1 - c["exit_start"]))
            break
        for k in np.where(delayed)[0]:
            delay_days.append(int(c["exit_day"][k] - c["exit_start"]))
        # 冲击成本（占分配资金 bp）：买入冲击 + 卖出冲击
        imp_cost = float((c["buy_amount"] * c["buy_imp"]).sum() + c["sell_imp_total"].sum())
        impact_bp_list.append((imp_cost / alloc * 1e4) if alloc > 0 else 0.0)
        turnover_list.append((float(c["buy_amount"].sum() + c["sell_amount"].sum()) / FUND) if alloc > 0 else 0.0)
        avg_stocks_list.append(float(bought.sum()))
        unres_val_list.append((unresolved_mv / alloc * 100.0) if alloc > 0 else 0.0)
        cohorts_out.append({
            "je": c["je"], "exit_start": c["exit_start"], "alloc": round(alloc, 2),
            "n": m, "lot_ret_pct": round(lot_ret * 100.0, 4),
            "buy_amount": round(float(c["buy_amount"].sum()), 2),
            "sell_amount": round(float(c["sell_amount"].sum()), 2),
            "unresolved_mv": round(unresolved_mv, 2),
        })
        if collect_orders:
            for k in range(m):
                i = int(idx[k])
                bs = int(c["buy_shares"][k])
                ss = int(c["sell_shares"][k])
                rem_k = int(remaining[k])
                if bs == 0:
                    status = "unfilled_buy"
                elif rem_k > 0:
                    status = "unresolved_exit"
                elif bool(c["partial_buy"][k]):
                    status = "partial"
                else:
                    status = "filled"
                orders_out.append({
                    "stockIndex": i,
                    "entryDay": c["je"],
                    "exitStartDay": c["exit_start"],
                    "exitDay": int(c["exit_day"][k]) if c["exit_day"][k] >= 0 else None,
                    "status": status,
                    "target_amount": round(float(c["target_amt"][k]), 2),
                    "target_shares": int(c["target_shares"][k]),
                    "filled_buy_shares": bs,
                    "remaining_shares": rem_k,
                    "filled_sell_shares": ss,
                    "remaining_sell_shares": rem_k,
                    "buy_price": round(float(c["buy_price"][k]), 4) if bs > 0 else None,
                    "buy_amount": round(float(c["buy_amount"][k]), 2),
                    "buy_fee": round(float(c["buy_fee"][k]), 2),
                    "buy_fill_ratio": round(float(c["buy_amount"][k] / c["target_amt"][k]), 6) if c["target_amt"][k] > 0 else 0.0,
                    "sell_amount": round(float(c["sell_amount"][k]), 2),
                    "sell_fee": round(float(c["sell_fee"][k]), 2),
                    "sell_fill_ratio": round(float(ss / bs), 6) if bs > 0 else 0.0,
                    "unresolved_shares": int(rem_k if status == "unresolved_exit" else 0),
                    "unresolved_market_value": round(float(mv_end[k]), 2) if status == "unresolved_exit" else 0.0,
                    "n_sell_days": int(len(c["sell_days"][k])) if c["sell_days"] is not None else 0,
                    "sell_days": c["sell_days"][k] if c["sell_days"] is not None else [],
                    "buy_blocked": c["buy_blocked"][k] if c["buy_blocked"] is not None else "",
                    "holdingDays": int(c["exit_day"][k] - c["je"]) if c["exit_day"][k] >= 0 else None,
                    "tPlus1Ok": bool(c["exit_day"][k] > c["je"]) if c["exit_day"][k] >= 0 else True,
                })
                if c["exit_day"][k] >= 0 and c["exit_day"][k] <= c["je"]:
                    t1_viol += 1

    tgt = max(1, agg["targets"])
    bought_n = agg["bought_orders"]
    tot_buy_sh = agg["filled_buy_shares"]
    out = {
        "nav": nav_arr,
        "dayNav": day_nav,
        "mddPct": mdd * 100.0,
        "totalRetPct": total_ret,
        "cohorts": cohorts_out,
        "orders": orders_out,
        "lotRets": lot_rets,
        "agg": agg,
        "tPlus1Violations": int(t1_viol),
        "unresolvedDaysList": unres_days,
        "delayDaysList": delay_days,
        "impactBpList": impact_bp_list,
        "turnoverList": turnover_list,
        "avgStocksList": avg_stocks_list,
        "unresolvedValueList": unres_val_list,
    }
    return out


def summarize_orders(res):
    """把 simulate_orders 的结果压成报告级指标（严格按六项成交率口径命名）。"""
    agg = res["agg"]
    tgt = max(1, agg["targets"])
    bought_n = agg["bought_orders"]
    tot_buy_sh = agg["filled_buy_shares"]
    tot_sell_sh = agg["filled_sell_shares"]
    lot_rets = np.array(res["lotRets"], dtype=np.float64) * 100.0 if res["lotRets"] else np.zeros(0)
    n = int(len(lot_rets))
    sc = {
        "filled": int(agg["filled_cnt"]), "partial": int(agg["partial_cnt"]),
        "unfilled_buy": int(agg["unfilled_buy_cnt"]), "unresolved_exit": int(agg["unresolved_exit_cnt"]),
        "delayed_filled": int(agg["delayed_filled_cnt"]), "targets": int(agg["targets"]),
    }
    return {
        "n": n,
        "meanPct": round(float(lot_rets.mean()), 2) if n else None,
        "winPct": round(float((lot_rets > 0).mean() * 100.0), 2) if n else None,
        "mddPct": round(float(res["mddPct"]), 2),
        "navTotalRetPct": round(float(res["totalRetPct"]), 2),
        "turnoverX": round(float(np.mean(res["turnoverList"])) if res["turnoverList"] else 0.0, 2),
        # ---- v95.1 P0-2：六项成交率（新口径，禁止互相替代） ----
        "buy_order_fill_rate": round(100.0 * bought_n / tgt, 2),
        "buy_amount_fill_rate": round(100.0 * agg["buy_amount"] / max(1e-9, agg["target_amount"]), 2),
        "sell_order_fill_rate": round(100.0 * agg["sell_orders"] / max(1, bought_n), 2),
        "sell_amount_fill_rate": round(100.0 * tot_sell_sh / max(1, tot_buy_sh), 2),
        "full_exit_rate": round(100.0 * agg["fully_exited_orders"] / max(1, bought_n), 2),
        "unresolved_exit_rate": round(100.0 * agg["unresolved_orders"] / tgt, 2),
        # 辅助
        "unresolved_exit_rate_of_bought": round(100.0 * agg["unresolved_orders"] / max(1, bought_n), 2),
        "unfilled_rate": round(100.0 * (tgt - bought_n) / tgt, 2),
        "unresolvedExitPct": round(100.0 * sc["unresolved_exit"] / tgt, 2),
        "unresolvedExitCount": int(sc["unresolved_exit"]),
        "unresolvedAvgDays": round(float(np.mean(res["unresolvedDaysList"])) if res["unresolvedDaysList"] else 0.0, 1),
        "unresolvedValuePct": round(float(np.mean(res["unresolvedValueList"])) if res["unresolvedValueList"] else 0.0, 3),
        "delayedFillPct": round(100.0 * sc["delayed_filled"] / tgt, 2),
        "avgExitDelayDays": round(float(np.mean(res["delayDaysList"])) if res["delayDaysList"] else 0.0, 2),
        "avgImpactBp": round(float(np.mean(res["impactBpList"])) if res["impactBpList"] else 0.0, 2),
        "avgStocks": round(float(np.mean(res["avgStocksList"])) if res["avgStocksList"] else 0.0, 1),
        "statusCounts": sc,
        "tPlus1Violations": int(res["tPlus1Violations"]),
        "amounts": {
            "target_amount": round(float(agg["target_amount"]), 2),
            "buy_amount": round(float(agg["buy_amount"]), 2),
            "buy_fee": round(float(agg["buy_fee"]), 2),
            "sell_amount": round(float(agg["sell_amount"]), 2),
            "sell_fee": round(float(agg["sell_fee"]), 2),
            "filled_buy_shares": int(tot_buy_sh),
            "filled_sell_shares": int(tot_sell_sh),
            "unresolved_orders": int(agg["unresolved_orders"]),
        },
        # 旧口径对照（v95 的 fillRatePct 实际是「买入订单数量成交率」，不得当整体成交率用）
        "legacyFillRatePct": round(100.0 * bought_n / tgt, 2),
    }


def build_execution_constraints(d, h, R_dir=None):
    """返回五档情景 × 持有期的逐笔订单级成交约束统计，并写 v95_1_trade_samples.json。"""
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
    prec = np.array(ext[:, :, PREC], dtype=np.float64)
    valid = valid_price(c)
    valid_raw = valid_price(rawc)

    with np.errstate(all="ignore"):
        # 同日复权因子 raw/qfq；qfq open × 因子 = 推导的未复权 open
        fac = np.where(valid & valid_raw, rawc / c, np.nan)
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
            sm = valid_price(c[:, j] / np.where(hhv > 0, hhv, np.nan) >= 0.9) & (cnt >= 250) & valid[:, j]
        sm_cache[j] = sm
        return sm

    res = {
        "available": True,
        "simulatorVersion": "v95.1-order-state-machine",
        "holds": {},
        "metricDefinitions": {
            "buy_order_fill_rate": "买入订单数量成交率 = 有任一买入成交的订单数 / 目标订单数",
            "buy_amount_fill_rate": "买入金额成交率 = 实际买入金额合计 / 目标买入金额合计",
            "sell_order_fill_rate": "卖出订单数量成交率 = 有任一卖出成交的已建仓订单数 / 已建仓订单数",
            "sell_amount_fill_rate": "卖出数量成交率 = 已卖出股数 / 已买入股数（股数口径；应卖金额随卖出日价格与延迟天数变化，非稳定分母）",
            "full_exit_rate": "完整平仓率 = 已全部卖出（剩余股数=0）的已建仓订单数 / 已建仓订单数",
            "unresolved_exit_rate": "未解决退出率 = 期末仍有剩余股数的订单数 / 目标订单数",
            "legacyFillRatePct": "v95 旧 fillRatePct，实为买入订单数量成交率（fillRatePct = bought_n/targets），仅作新旧对照，禁止称为整体成交率",
            "buy_fill_ratio_order": "单笔：买入金额 / 该笔目标买入金额",
            "sell_fill_ratio_order": "单笔：已卖出股数 / 已买入股数",
        },
        "assumptions": {
            "fundPerLot": FUND,
            "participationCap": PARTICIPATION,
            "participationCapSell": PARTICIPATION,
            "lotSize": LOT,
            "baseCostOneSide": BASE_COST,
            "stampDutySell": STAMP_DUTY,
            "impactModel": "sqrt(参与率/1%) × 10bp 单边；买入端按买入日成交额、卖出端按每个卖出日成交额分别重算",
            "cashTiming": "每日先用上日收盘后的可用现金在开盘买入，再于收盘卖出到期持仓；同日收盘卖出所得不得用于当日开盘买入",
            "tPlus1": "买入 je 日未复权开盘、最早卖出 je+w 未复权收盘（w≥5），逐笔满足 T+1",
            "limitUpBuy": "未复权开盘价 ≥ round(前收×(1+涨跌幅限制),2) 时无法买入（日线代理）",
            "limitDownSell": "卖出日未复权收盘 ≤ 跌停价时无法卖出（日线跌停不可卖代理，非真实盘口排队）；最多顺延 %d 个交易日，仍卖不完则剩余股数标记 UNRESOLVED_EXIT" % MAX_SELL_DELAY,
            "sellConstraint": "卖出按卖出日成交额 × 1% 计算可卖股数；部分卖出后剩余股数后续交易日继续挂单并逐日重算冲击成本；部分卖出不得视为全部平仓",
            "unresolvedExit": "UNRESOLVED_EXIT 冻结卖出、不虚构卖出价，剩余股数按未复权收盘逐日盯市至数据末端；不扣卖出费用",
            "suspension": "未复权收盘缺失或成交额≤0 视为停牌（无成交），禁止买入/卖出；卖出延迟窗口按交易日历顺延",
            "executionPrice": "买入=推导的未复权 open（qfq_open × 同日 raw_close/qfq_close，非交易所原始 open，除权日需抽样核对）；卖出=raw_close.npy 未复权收盘；qfq 仅用于信号",
            "priceReturnBasis": "成交与持仓收益按未复权价格计算，不含现金分红再投资；严格总收益口径仍待接入",
            "mddBasis": "逐日盯市 NAV（现金 + Σ 剩余股数 × 未复权收盘；每批分配 min(可用现金, 上日NAV/w)）",
            "sourceLimitation": "历史 ST/涨跌停状态用当前名称与板块规则近似；缺逐日历史 ST/停牌/板块变更；日线无法还原跌停卖单队列与盘中开板；成交率为模型估算值，不是真实历史成交率",
        },
        "statusDefinitions": {
            "filled": "全额买入（未受参与上限截断）且剩余股数=0（含跌停/停牌/卖不完延迟后卖出）",
            "partial": "买入受成交额参与上限截断（部分成交），且剩余股数=0",
            "unfilled_buy": "涨停/停牌/无有效价格/不足一手导致未建仓",
            "unresolved_exit": "已建仓但延迟窗口结束时仍有剩余股数（可含部分卖出），剩余股数继续盯市",
        },
        "priceRoles": {
            "signal_price": "qfq 前复权（arr.npy）",
            "adjusted_price": "qfq 前复权（arr.npy）",
            "execution_price": "未复权（买入=推导的未复权 open_raw；卖出=raw_close.npy）",
            "total_return_price": "未接入（qfq 仅近似；现金分红再投资未计）",
        },
    }

    # 预先构造各 w 的信号批次（日期 → 买入日 je 与候选股票）
    entries_by_w = {}
    for w in holds:
        ent = []
        for i, dd in enumerate(dates):
            j0 = int(pos[i])
            if j0 < 0 or j0 + 1 + w >= T:
                continue
            sm = strong_mask(j0)
            if sm is None:
                continue
            idx = np.where(sm)[0][:maxN]
            if len(idx) == 0:
                continue
            ent.append((j0 + 1, idx))
        entries_by_w[w] = ent

    samples_store = {}
    import warnings as _warnings
    for w in holds:
        blk = {}
        for s in SCENARIOS:
            fees = s != "ideal"
            limits = s in ("limit_suspension", "full_realistic")
            liq = s in ("liquidity_impact", "full_realistic")
            collect = (str(w) in ("5", "20") and s == "full_realistic")
            with _warnings.catch_warnings():
                _warnings.simplefilter("ignore", category=RuntimeWarning)
                sim = simulate_orders(
                    open_raw, rawc, amt, lim, entries_by_w[w], w,
                    fees=fees, limits=limits, liq=liq, prec=prec, collect_orders=collect)
            blk[s] = summarize_orders(sim)
            if collect:
                samples_store[str(w)] = sim["orders"]
        res["holds"][str(w)] = blk

    res["legacyComparison"] = {
        "note": "v95 fillRatePct = bought_n/targets（买入订单数量成交率）；v95.1 拆分为六项，原 fillRatePct 不再作为整体成交率。",
        "rows": {w: {s: {"legacyFillRatePct": res["holds"][w][s]["legacyFillRatePct"],
                         "buy_order_fill_rate": res["holds"][w][s]["buy_order_fill_rate"],
                         "buy_amount_fill_rate": res["holds"][w][s]["buy_amount_fill_rate"],
                         "sell_order_fill_rate": res["holds"][w][s]["sell_order_fill_rate"],
                         "sell_amount_fill_rate": res["holds"][w][s]["sell_amount_fill_rate"],
                         "full_exit_rate": res["holds"][w][s]["full_exit_rate"],
                         "unresolved_exit_rate": res["holds"][w][s]["unresolved_exit_rate"]}
                     for s in SCENARIOS} for w in res["holds"]},
    }

    # ---- 逐笔成交样本（w=5/20 full_realistic 合并），写独立 JSON 供交付审阅 ----
    if samples_store:
        orders = []
        for wkey in ("5", "20"):
            for od in samples_store.get(wkey, []):
                i = od["stockIndex"]
                od["hold"] = int(wkey)
                od["code"] = codes[i]
                od["name"] = names.get(codes[i], "")
                od["board"] = _board(codes[i])
                od["entryDate"] = str(axis[od["entryDay"]])
                od["exitStartDate"] = str(axis[min(T - 1, od["exitStartDay"])])
                od["exitDate"] = (str(axis[od["exitDay"]]) if od["exitDay"] is not None else None)
                od["sell_days"] = [dict(x, date=str(axis[min(T - 1, x["day"])])) for x in od.get("sell_days", [])]
                orders.append(od)

        def pick(pred, k):
            sel = [o for o in orders if pred(o)]
            if len(sel) <= k:
                return sel
            step = max(1, len(sel) // k)
            return sel[::step][:k]

        def pick_uniq(pred, k):
            out, seen, rest = [], set(), []
            for o in orders:
                if not pred(o):
                    continue
                if o["code"] in seen:
                    rest.append(o)
                    continue
                seen.add(o["code"])
                out.append(o)
                if len(out) >= k:
                    return out
            for o in rest:
                if len(out) >= k:
                    break
                out.append(o)
            return out

        multi = [o for o in orders if o["n_sell_days"] >= 2]
        buy_samples = (pick(lambda o: o["status"] == "partial", 12) +
                       pick(lambda o: o["status"] == "filled", 12) +
                       pick(lambda o: o["status"] == "unfilled_buy", 10))
        sell_samples = (pick_uniq(lambda o: o["n_sell_days"] >= 2, 15) +
                        pick(lambda o: o["status"] == "unresolved_exit" and o["filled_sell_shares"] > 0, 8) +
                        pick(lambda o: o["status"] == "filled" and o["n_sell_days"] == 1 and o["exitDay"] is not None
                             and o["exitDay"] > o["exitStartDay"], 10) +
                        pick(lambda o: o["status"] == "filled" and o["n_sell_days"] == 1, 8))
        unres_samples = [o for o in orders if o["status"] == "unresolved_exit"]
        unres_samples = unres_samples[:120]
        fields = ("hold", "code", "name", "board", "status", "entryDate", "exitStartDate", "exitDate",
                  "target_amount", "target_shares", "filled_buy_shares", "buy_price", "buy_amount",
                  "buy_fill_ratio", "buy_blocked", "sell_amount", "filled_sell_shares",
                  "remaining_shares", "remaining_sell_shares", "sell_fill_ratio", "sell_days",
                  "unresolved_shares", "unresolved_market_value", "holdingDays", "tPlus1Ok")

        def slim(o):
            return {k: o.get(k) for k in fields}

        samples_out = {
            "scope": {"holds": [5, 20], "scenario": "full_realistic", "total_orders": len(orders),
                      "counts_by_status": {st: sum(1 for o in orders if o["status"] == st)
                                           for st in ("filled", "partial", "unfilled_buy", "unresolved_exit")},
                      "counts_by_hold": {wkey: {st: sum(1 for o in samples_store[wkey] if o["status"] == st)
                                                for st in ("filled", "partial", "unfilled_buy", "unresolved_exit")}
                                         for wkey in samples_store},
                      "sell_days_multi_count": len(multi),
                      "partial_sell_orders": sum(1 for o in orders if 0 < o["filled_sell_shares"] < o["filled_buy_shares"]),
                      "note": "逐笔样本取自 v95.1 逐笔订单状态机（整手、双向1%参与上限、逐日冲击成本）；"
                              "卖出日价格=未复权收盘×(1-冲击)，买入价=推导未复权开盘价×(1+冲击)"},
            "buySamples": [slim(o) for o in buy_samples],
            "sellSamples": [slim(o) for o in sell_samples],
            "unresolvedSamples": [slim(o) for o in unres_samples],
        }
        sp = os.path.join(base_dir, "v95_1_trade_samples.json")
        io.open(sp, "w", encoding="utf-8").write(json.dumps(samples_out, ensure_ascii=False, indent=2, default=_json_default))
        res["tradeSampleFile"] = "v95_1_trade_samples.json"
        res["tradeSampleCounts"] = samples_out["scope"]["counts_by_status"]
        res["tradeSampleScope"] = samples_out["scope"]
    return res
