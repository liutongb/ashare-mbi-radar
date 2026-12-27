# -*- coding: utf-8 -*-
"""v95.2.1：A股逐笔订单级成交约束模拟（股数 / 现金 / 持仓 / NAV 闭环）。

v95.2.1 小修复（不改写买卖规则/持有期/参与率/冲击成本）：
  P0 DATA_END_OPEN 持仓天数口径：OPEN_POSITION 用「数据末日 - 买入日」，
       PENDING_EXIT 用「数据末日 - 计划退出日」，UNRESOLVED_EXIT 保持独立统计；
       分别输出 openPositionDaysList / pendingExitDaysList 与对应平均天数，
       dataEndOpenAvgDays 保留为两子状态合并均值，全部天数 >=0。
  P1 金额加权分配完成率：intended_allocation_total / actual_allocation_total /
       allocation_shortfall / allocation_completion_rate（比率）与
       allocation_completion_pct（百分比）；actual_allocation 指按资金约束后
       实际分配到批次的金额，不等同于实际成交金额。

相对 v95.1 的变化（GPT 第二轮审查任务书 P0-1/P0-2/P0-3）：
  P0-1 资金受限信号不再静默丢弃：无可用现金时记录 capital_blocked（signal/entry 日、
       目标股数、可用现金、计划分配额、被挡分配额、被挡股数、原因），并单列
       raw_signal_count / executable_signal_count / capital_blocked_signal_count /
       signal_execution_coverage / capital_blocked_allocation；六项成交率给出
       numerator / denominator / denominator_definition / excluded_count。
  P0-2 涨跌停参考价：维护逐股最近有效「未复权」收盘（前一日停牌可跨停牌取到），
       除权除息日改用「前一有效 qfq 收盘 × 当日复权因子」得到交易所参考价；
       无可靠参考价时标记 LIMIT_REFERENCE_UNAVAILABLE 并保守不成交（不得静默放行）。
  P0-3 状态机拆分：未到退出日 OPEN_POSITION / 到期待卖 PENDING_EXIT / 超顺延窗口
       UNRESOLVED_EXIT / 数据末端窗口未走完 DATA_END_OPEN；DATA_END_OPEN 不虚构卖出价、
       不混入未解决退出率；unresolvedDaysList 改为逐笔订单记录。
  另：逐日输出 cash / pos / NAV，每笔订单输出 mark_price_end 与勾稽字段，便于逐日勾稽。

保留 v95.1 已通过的设计：买卖双向 1% 成交额参与上限、部分卖出后剩余股数续挂并逐日
重算冲击成本、开盘只用上日收盘后现金（无日内前视）、有效价格 isfinite & >0。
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
EX_RIGHTS_THRESH = 0.005    # 复权因子跳变阈值（>0.5% 视为除权除息日）
REF_SRC_CODES = {0: "none", 1: "prec", 2: "raw_ffill", 3: "qfq_adj"}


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


def _shift_right(a):
    """沿时间轴右移 1 日（列 0 填 NaN）。"""
    out = np.full_like(a, np.nan, dtype=np.float64)
    if a.shape[1] > 1:
        out[:, 1:] = a[:, :-1]
    return out


def _prev_ref_matrix(rawc, qfq_c=None, prec=None, ex_thresh=EX_RIGHTS_THRESH):
    """v95.2 P0-2 逐日涨跌停参考价（未复权口径）+ 来源编码。

    返回 (ref, src)，均为 (N,T)：
      src=1 prec       : 数据源给出的前收盘（priority 最高）
      src=2 raw_ffill  : 该股最近一个有效未复权收盘（跨停牌前向填充；复牌日也能取到）
      src=3 qfq_adj    : 除权除息日参考价 = 前一有效 qfq 收盘 × 当日复权因子（raw/qfq），
                         即把前收盘折算到除权后价格口径，而非直接沿用旧未复权收盘
      src=0 none       : 无可靠参考价 → 调用方必须标记 LIMIT_REFERENCE_UNAVAILABLE，不得静默放行
    """
    rawc = np.asarray(rawc, dtype=np.float64)
    N, T = rawc.shape
    rv = valid_price(rawc)
    raw_ff = _ffill_price(rawc)
    ref = _shift_right(raw_ff)
    src = np.where(valid_price(ref), 2, 0).astype(np.int8)
    if qfq_c is not None and T > 0:
        qfq_c = np.asarray(qfq_c, dtype=np.float64)
        qv = valid_price(qfq_c)
        with np.errstate(all="ignore"):
            fac = np.where(rv & qv, rawc / qfq_c, np.nan)
        fac_prev = _shift_right(_ffill_price(fac))
        qfq_prev = _shift_right(_ffill_price(qfq_c))
        with np.errstate(all="ignore"):
            jump = valid_price(fac) & valid_price(fac_prev) & (np.abs(fac / fac_prev - 1.0) > ex_thresh)
            alt = qfq_prev * fac
        use_ex = jump & valid_price(alt)
        ref = np.where(use_ex, alt, ref)
        src = np.where(use_ex, 3, src).astype(np.int8)
    if prec is not None:
        pe = np.asarray(prec, dtype=np.float64)
        pv = valid_price(pe)
        ref = np.where(pv, pe, ref)
        src = np.where(pv, 1, src).astype(np.int8)
    return ref, src


def _prev_close_at(rawc, prec, j, qfq_c=None):
    """兼容接口：返回第 j 日参考收盘价（未复权口径，含停牌前向填充与除权调整）。"""
    ref, _ = _prev_ref_matrix(rawc, qfq_c, prec)
    return np.asarray(ref[:, j], dtype=np.float64)


def _fill_prices(open_raw, rawc, amt, lim, prec, j):
    """兼容接口：买入日 j 的参考价输入（未复权）。"""
    return _prev_close_at(rawc, prec, j)


def simulate_orders(open_raw, rawc, amt, lim, entries, w, *,
                    fees=False, limits=False, liq=False,
                    fund=FUND, participation=PARTICIPATION, base_cost=BASE_COST,
                    stamp_duty=STAMP_DUTY, impact_coef=IMPACT_COEF,
                    max_sell_delay=MAX_SELL_DELAY, lot=LOT, prec=None,
                    qfq_c=None, ref_pack=None, collect_orders=False):
    """逐笔订单状态机（纯函数，可脱离真实缓存用合成数据做确定性单测）。

    参数
    ----
    open_raw : (N,T) 未复权开盘价（由 qfq_open × raw_close/qfq_close 推导）
    rawc     : (N,T) 未复权收盘价
    amt      : (N,T) 当日成交额（元）
    lim      : (N,)  涨跌幅限制（0.10/0.20/0.30/0.05）
    entries  : [(entry_day_j, idx_array), ...] 已排序的信号批次；idx 为候选股票索引
    w        : 持有交易日数（买入日 je 开盘买，je+w 收盘起卖）
    qfq_c    : (N,T) 前复权收盘（用于除权除息日参考价换算；可为 None）
    ref_pack : 预计算的 (ref, src)（批量模拟时避免重复计算）
    fees/limits/liq : 成本 / 涨跌停停牌 / 成交额参与上限与冲击 三组约束开关

    返回
    ----
    dict: nav(逐日, 起点 fund 归一化见 totalRetPct/mddPct), dayNav, cohorts, agg, orders,
          dayList/dayCash/dayPos(逐日勾稽), capitalBlocked(资金受限信号), recon(勾稽自检)
    """
    open_raw = np.asarray(open_raw, dtype=np.float64)
    rawc = np.asarray(rawc, dtype=np.float64)
    amt = np.asarray(amt, dtype=np.float64)
    lim = np.asarray(lim, dtype=np.float64)
    lot = int(lot)
    N, T = rawc.shape
    if ref_pack is not None:
        ref, ref_src = ref_pack
    else:
        ref, ref_src = _prev_ref_matrix(rawc, qfq_c, prec)
    mark = _ffill_price(rawc)
    by_day = {}
    for je, idx in entries:
        by_day.setdefault(int(je), []).append(np.asarray(idx, dtype=int))

    cash = float(fund)
    E_prev = float(fund)
    cohorts = []
    active = []
    nav = []
    day_list, day_cash, day_pos = [], [], []
    t1_viol = 0
    day_nav = {}
    capital_blocked = []
    raw_sig_n = raw_sig_b = 0
    exec_sig_n = exec_b = 0
    blk_sig_n = blk_b = 0
    cash_capped_b = 0
    intended_alloc_total = 0.0   # v95.2.1 P1：所有原始信号批次的计划分配额合计（金额加权分母）
    actual_alloc_total = 0.0     # v95.2.1 P1：资金约束后实际分配到批次的金额合计（非实际成交金额）
    blk_alloc = 0.0
    ref_bad_buy = 0
    ref_bad_sell = 0

    j_start = min(by_day.keys()) if by_day else None
    for j in range(j_start if j_start is not None else 0, T):
        # ---------------- 1) 开盘：新批次买入（只用上日收盘后的现金） ----------------
        for idx in by_day.get(j, []):
            n_idx = len(idx)
            if n_idx == 0:
                continue
            intended = E_prev / float(max(1, w))          # 按上日 NAV / w 的计划分配额
            alloc = min(cash, intended)                    # 现金硬约束
            intended_alloc_total += float(intended)
            if alloc > 1e-9:
                actual_alloc_total += float(alloc)
            raw_sig_n += n_idx
            raw_sig_b += 1
            if alloc <= 1e-9:
                # v95.2 P0-1：无可用现金不得静默丢弃信号 → 记录 capital_blocked 并进入信号统计
                capital_blocked.append({
                    "signal_day": int(j - 1),
                    "entry_day": int(j),
                    "target_stocks": int(n_idx),
                    "available_cash": round(float(cash), 2),
                    "intended_allocation": round(float(intended), 2),
                    "blocked_allocation": round(float(intended), 2),
                    "blocked_stock_count": int(n_idx),
                    "reason": "no_available_cash",
                })
                blk_sig_n += n_idx
                blk_b += 1
                blk_alloc += float(intended)
                continue
            exec_sig_n += n_idx
            exec_b += 1
            if alloc < intended - 1e-9:
                cash_capped_b += 1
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
                pv = ref[idx, j]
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
                    # v95.2 P0-2：参考价缺失 → LIMIT_REFERENCE_UNAVAILABLE，保守不成交
                    ref_av = valid_price(pv)
                    bad_ref = v_open & tradable & (~ref_av) & (blocked == "")
                    blocked[bad_ref] = "limit_reference_unavailable"
                    buy_ok &= ~bad_ref
                    ref_bad_buy += int(bad_ref.sum())
                    with np.errstate(all="ignore"):
                        up_px = round2(pv * (1.0 + lim[idx]))
                    lim_up = ref_av & v_open & valid_price(up_px) & (op >= up_px - 1e-6)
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
                    pv = ref[ii, j]
                    ref_av = valid_price(pv)
                    with np.errstate(all="ignore"):
                        dn = round2(pv * (1.0 - lim[ii]))
                    bad_ref_s = valid_price(px) & np.isfinite(aa) & (aa > 0) & (~ref_av)
                    ref_bad_sell += int(bad_ref_s.sum())
                    ld = ref_av & valid_price(px) & (px <= dn + 1e-6)
                    tradable &= ~ld
                    tradable &= ref_av       # 无参考价不能判断跌停 → 当日不卖（保守，不静默放行）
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
        day_list.append(int(j))
        day_cash.append(float(cash))
        day_pos.append(float(pos_val))
        E_prev = E_now

    # ---------------- 汇总 ----------------
    base_nav = float(fund)
    nav_arr = np.array(nav, dtype=np.float64) if nav else np.array([base_nav])
    peak = base_nav
    mdd = 0.0
    if base_nav > 0:
        for x in nav_arr:
            peak = max(peak, x)
            if peak > 0:
                mdd = min(mdd, x / peak - 1.0)
        total_ret = (nav_arr[-1] / base_nav - 1.0) * 100.0
    else:
        total_ret = 0.0

    agg = {
        "targets": 0, "target_amount": 0.0,
        "bought_orders": 0, "buy_amount": 0.0, "buy_fee": 0.0,
        "filled_buy_shares": 0, "sell_orders": 0, "filled_sell_shares": 0,
        "sell_amount": 0.0, "sell_fee": 0.0,
        "fully_exited_orders": 0, "unresolved_orders": 0, "data_end_open_orders": 0,
        "filled_cnt": 0, "partial_cnt": 0, "unfilled_buy_cnt": 0,
        "unresolved_exit_cnt": 0, "data_end_open_cnt": 0,
        "open_position_cnt": 0, "pending_exit_cnt": 0,
        "delayed_filled_cnt": 0,
        "status_targets": 0,
        "unresolved_market_value": 0.0, "data_end_open_market_value": 0.0,
        "raw_signal_count": int(raw_sig_n), "executable_signal_count": int(exec_sig_n),
        "capital_blocked_signal_count": int(blk_sig_n),
        "raw_signal_batch_count": int(raw_sig_b), "executable_batch_count": int(exec_b),
        "capital_blocked_batch_count": int(blk_b),
        "capital_blocked_allocation": float(blk_alloc),
        "cash_capped_batch_count": int(cash_capped_b),
        "intended_allocation_total": float(intended_alloc_total),
        "actual_allocation_total": float(actual_alloc_total),
        "allocation_shortfall": float(max(0.0, intended_alloc_total - actual_alloc_total)),
        "allocation_completion_rate": float(actual_alloc_total / intended_alloc_total) if intended_alloc_total > 0 else 0.0,
        "limit_ref_unavailable_buy": int(ref_bad_buy),
        "limit_ref_unavailable_sell": int(ref_bad_sell),
    }
    cohorts_out = []
    orders_out = []
    unres_days = []
    deo_days = []
    op_days = []       # v95.2.1 P0：OPEN_POSITION 持仓天数（数据末日 - 买入日）
    pe_days = []       # v95.2.1 P0：PENDING_EXIT 等待天数（数据末日 - 计划退出日）
    delay_days = []
    impact_bp_list = []
    turnover_list = []
    avg_stocks_list = []
    unres_val_list = []
    deo_val_list = []
    lot_rets = []
    for c in cohorts:
        idx = c["idx"]
        m = c["m"]
        alloc = c["alloc"]
        bought = c["buy_shares"] > 0
        remaining = c["shares"]
        resolved = (remaining == 0) & bought
        unres = (remaining > 0) & c["unresolved"]
        de_open = (remaining > 0) & (~c["unresolved"])
        delayed = resolved & (c["exit_day"] > c["exit_start"])
        # 状态：互斥（买入端未成交 / 已平仓 filled|partial / 未解决退出 / 数据末端持仓）
        st_filled = resolved & (~c["partial_buy"])
        st_partial = resolved & c["partial_buy"]
        st_unfilled = ~bought
        mv_end = remaining * mark[idx, T - 1] if m > 0 else np.zeros(0)
        unresolved_mv = float(mv_end[unres].sum())
        deo_mv = float(mv_end[de_open].sum())
        proceeds_total = c["returned"] + c["proceeds"] + float(mv_end.sum())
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
        agg["fully_exited_orders"] += int(resolved.sum())
        agg["unresolved_orders"] += int(unres.sum())
        agg["data_end_open_orders"] += int(de_open.sum())
        agg["filled_cnt"] += int(st_filled.sum())
        agg["partial_cnt"] += int(st_partial.sum())
        agg["unfilled_buy_cnt"] += int(st_unfilled.sum())
        agg["unresolved_exit_cnt"] += int(unres.sum())
        agg["data_end_open_cnt"] += int(de_open.sum())
        agg["open_position_cnt"] += int((de_open & (np.full(m, T - 1) < c["exit_start"])).sum())
        agg["pending_exit_cnt"] += int((de_open & (np.full(m, T - 1) >= c["exit_start"])).sum())
        agg["delayed_filled_cnt"] += int(delayed.sum())
        agg["unresolved_market_value"] += unresolved_mv
        agg["data_end_open_market_value"] += deo_mv
        # v95.2 P1：逐笔记录未解决 / 数据末端持仓天数（不再每批次只记一次）
        for k in np.where(unres)[0]:
            unres_days.append(int(T - 1 - c["exit_start"]))
        for k in np.where(de_open)[0]:
            # v95.2.1 P0：按子状态分别计时，OPEN_POSITION 不得使用未来计划退出日，所有天数 >=0
            if T - 1 < c["exit_start"]:
                d_op = int(T - 1 - c["je"])
                op_days.append(d_op)
                deo_days.append(d_op)
            else:
                d_pe = int(T - 1 - c["exit_start"])
                pe_days.append(d_pe)
                deo_days.append(d_pe)
        for k in np.where(delayed)[0]:
            delay_days.append(int(c["exit_day"][k] - c["exit_start"]))
        # 冲击成本（占分配资金 bp）：买入冲击 + 卖出冲击
        imp_cost = float((c["buy_amount"] * c["buy_imp"]).sum() + c["sell_imp_total"].sum())
        impact_bp_list.append((imp_cost / alloc * 1e4) if alloc > 0 else 0.0)
        turnover_list.append((float(c["buy_amount"].sum() + c["sell_amount"].sum()) / FUND) if alloc > 0 else 0.0)
        avg_stocks_list.append(float(bought.sum()))
        unres_val_list.append((unresolved_mv / alloc * 100.0) if alloc > 0 else 0.0)
        deo_val_list.append((deo_mv / alloc * 100.0) if alloc > 0 else 0.0)
        cohorts_out.append({
            "je": c["je"], "exit_start": c["exit_start"], "alloc": round(alloc, 2),
            "n": m, "lot_ret_pct": round(lot_ret * 100.0, 4),
            "buy_amount": round(float(c["buy_amount"].sum()), 2),
            "sell_amount": round(float(c["sell_amount"].sum()), 2),
            "unresolved_mv": round(unresolved_mv, 2),
            "data_end_open_mv": round(deo_mv, 2),
        })
        if collect_orders:
            for k in range(m):
                i = int(idx[k])
                bs = int(c["buy_shares"][k])
                ss = int(c["sell_shares"][k])
                rem_k = int(remaining[k])
                phase = None
                if bs == 0:
                    status = "unfilled_buy"
                elif rem_k == 0:
                    status = "partial" if bool(c["partial_buy"][k]) else "filled"
                elif bool(c["unresolved"][k]):
                    status = "unresolved_exit"
                else:
                    status = "data_end_open"
                    phase = "open_position" if (T - 1 < c["exit_start"]) else "pending_exit"
                mark_end = float(mark[i, T - 1])
                orders_out.append({
                    "stockIndex": i,
                    "entryDay": c["je"],
                    "exitStartDay": c["exit_start"],
                    "exitDay": int(c["exit_day"][k]) if c["exit_day"][k] >= 0 else None,
                    "status": status,
                    "open_phase": phase,
                    "target_amount": round(float(c["target_amt"][k]), 2),
                    "target_shares": int(c["target_shares"][k]),
                    "filled_buy_shares": bs,
                    "remaining_shares": rem_k,
                    "filled_sell_shares": ss,
                    "remaining_sell_shares": rem_k,
                    "buy_price": float(c["buy_price"][k]) if bs > 0 else None,
                    "buy_amount": round(float(c["buy_amount"][k]), 2),
                    "buy_fee": round(float(c["buy_fee"][k]), 2),
                    "buy_fill_ratio": round(float(c["buy_amount"][k] / c["target_amt"][k]), 6) if c["target_amt"][k] > 0 else 0.0,
                    "sell_amount": round(float(c["sell_amount"][k]), 2),
                    "sell_fee": round(float(c["sell_fee"][k]), 2),
                    "sell_fill_ratio": round(float(ss / bs), 6) if bs > 0 else 0.0,
                    "unresolved_shares": int(rem_k if status == "unresolved_exit" else 0),
                    "unresolved_market_value": round(float(mv_end[k]), 2) if status == "unresolved_exit" else 0.0,
                    "unresolved_days": int(T - 1 - c["exit_start"]) if status == "unresolved_exit" else None,
                    "data_end_open_shares": int(rem_k if status == "data_end_open" else 0),
                    "data_end_open_market_value": round(float(mv_end[k]), 2) if status == "data_end_open" else 0.0,
                    "data_end_open_days": (
                        int(T - 1 - c["je"]) if phase == "open_position" else int(T - 1 - c["exit_start"])
                    ) if status == "data_end_open" else None,
                    "open_position_days": int(T - 1 - c["je"]) if phase == "open_position" else None,
                    "pending_exit_days": int(T - 1 - c["exit_start"]) if phase == "pending_exit" else None,
                    "mark_price_end": mark_end,
                    "n_sell_days": int(len(c["sell_days"][k])) if c["sell_days"] is not None else 0,
                    "sell_days": c["sell_days"][k] if c["sell_days"] is not None else [],
                    "buy_blocked": c["buy_blocked"][k] if c["buy_blocked"] is not None else "",
                    "holdingDays": int(c["exit_day"][k] - c["je"]) if c["exit_day"][k] >= 0 else None,
                    "tPlus1Ok": bool(c["exit_day"][k] > c["je"]) if c["exit_day"][k] >= 0 else True,
                })
                if c["exit_day"][k] >= 0 and c["exit_day"][k] <= c["je"]:
                    t1_viol += 1

    # 逐日勾稽自检：NAV = 现金 + 持仓市值；现金不得为负
    resid = 0.0
    for k in range(len(day_list)):
        resid = max(resid, abs(nav[k] - (day_cash[k] + day_pos[k])))
    recon = {
        "nDays": len(day_list),
        "navEqualsCashPlusPos": bool(resid < 1e-4),
        "maxNavResidual": float(resid),
        "minCash": float(min(day_cash)) if day_cash else float(cash),
        "cashNonNegative": bool((not day_cash) or min(day_cash) >= -1e-6),
        "finalCash": float(day_cash[-1]) if day_cash else float(cash),
        "finalPosValue": float(day_pos[-1]) if day_pos else 0.0,
        "finalNav": float(nav[-1]) if nav else float(fund),
    }
    # 参考价来源统计（交易日在 [j_start, T-1] 区间）
    _lo = j_start if j_start is not None else 0
    _rv = valid_price(rawc[:, _lo:]) if T > 0 else np.zeros((N, 0), dtype=bool)
    _src_slice = ref_src[:, _lo:] if T > 0 else np.zeros((N, 0), dtype=np.int8)
    ref_src_counts = {"trading_days": {}, "all_days": {}}
    for code, nm in REF_SRC_CODES.items():
        m_src = (_src_slice == code)
        ref_src_counts["trading_days"][nm] = int((m_src & _rv).sum())
        ref_src_counts["all_days"][nm] = int(m_src.sum())

    out = {
        "nav": nav_arr,
        "dayNav": day_nav,
        "dayList": day_list,
        "dayCash": day_cash,
        "dayPos": day_pos,
        "recon": recon,
        "mddPct": mdd * 100.0,
        "totalRetPct": total_ret,
        "cohorts": cohorts_out,
        "orders": orders_out,
        "lotRets": lot_rets,
        "agg": agg,
        "tPlus1Violations": int(t1_viol),
        "unresolvedDaysList": unres_days,
        "dataEndOpenDaysList": deo_days,
        "openPositionDaysList": op_days,
        "pendingExitDaysList": pe_days,
        "delayDaysList": delay_days,
        "impactBpList": impact_bp_list,
        "turnoverList": turnover_list,
        "avgStocksList": avg_stocks_list,
        "unresolvedValueList": unres_val_list,
        "dataEndOpenValueList": deo_val_list,
        "capitalBlocked": capital_blocked,
        "limitRef": {
            "buy_blocked_limit_reference_unavailable": int(ref_bad_buy),
            "sell_blocked_limit_reference_unavailable": int(ref_bad_sell),
            "source_counts": ref_src_counts,
        },
    }
    return out


def summarize_orders(res):
    """把 simulate_orders 的结果压成报告级指标（六项成交率 + 分母明细 + 状态拆分）。"""
    agg = res["agg"]
    tgt = max(1, agg["targets"])
    bought_n = agg["bought_orders"]
    tot_buy_sh = agg["filled_buy_shares"]
    tot_sell_sh = agg["filled_sell_shares"]
    lot_rets = np.array(res["lotRets"], dtype=np.float64) * 100.0 if res["lotRets"] else np.zeros(0)
    n = int(len(lot_rets))
    unres_cnt = int(agg["unresolved_exit_cnt"])
    deo_cnt = int(agg["data_end_open_cnt"])
    blk_sig = int(agg["capital_blocked_signal_count"])
    raw_sig = int(agg["raw_signal_count"])
    exec_sig = int(agg["executable_signal_count"])
    sc = {
        "filled": int(agg["filled_cnt"]), "partial": int(agg["partial_cnt"]),
        "unfilled_buy": int(agg["unfilled_buy_cnt"]),
        "unresolved_exit": unres_cnt, "data_end_open": deo_cnt,
        "open_position": int(agg["open_position_cnt"]), "pending_exit": int(agg["pending_exit_cnt"]),
        "delayed_filled": int(agg["delayed_filled_cnt"]), "targets": int(agg["targets"]),
    }

    def rate_pct(num, den):
        return round(100.0 * num / max(1e-9, den), 2) if den else 0.0

    def detail(num, den, den_def, excluded, note):
        return {
            "pct": rate_pct(num, den), "numerator": round(float(num), 4), "denominator": round(float(den), 4),
            "denominator_definition": den_def, "excluded_count": int(excluded), "note": note,
        }

    m_buy_order = rate_pct(bought_n, tgt)
    m_buy_amt = rate_pct(agg["buy_amount"], agg["target_amount"])
    m_sell_order = rate_pct(agg["sell_orders"], bought_n)
    m_sell_amt = rate_pct(tot_sell_sh, tot_buy_sh)
    m_full = rate_pct(agg["fully_exited_orders"], bought_n)
    m_unres = rate_pct(unres_cnt, tgt)
    fill_details = {
        "buy_order_fill_rate": detail(
            bought_n, tgt, "已创建买入订单数 targets（不含因无可用现金而未创建订单的资金受限信号）",
            blk_sig, "资金受限信号不计入本分母，另见 signal_execution_coverage"),
        "buy_amount_fill_rate": detail(
            float(agg["buy_amount"]), float(agg["target_amount"]),
            "已创建订单的目标买入金额合计（= 当日实际可用现金分配额，非理论全仓额）",
            0, "无可用现金的批次不进入本分母"),
        "sell_order_fill_rate": detail(
            agg["sell_orders"], bought_n, "已建仓（买入股数>0）订单数",
            int(agg["unfilled_buy_cnt"]), "未建仓订单不进入本分母"),
        "sell_amount_fill_rate": detail(
            tot_sell_sh, tot_buy_sh, "已买入股数（股数口径）", 0,
            "应按卖金额随卖出日价格/延迟天数变化，非稳定分母，故用股数口径"),
        "full_exit_rate": detail(
            agg["fully_exited_orders"], bought_n, "已建仓订单数",
            unres_cnt + deo_cnt, "未解决退出与数据末端持仓不计入分子，excluded_count=两者之和"),
        "unresolved_exit_rate": detail(
            unres_cnt, tgt, "已创建买入订单数 targets",
            deo_cnt, "仅统计超过最大顺延窗口仍未卖完的订单；数据末端持仓单列 data_end_open_rate，不计入本分子"),
    }
    return {
        "n": n,
        "meanPct": round(float(lot_rets.mean()), 2) if n else None,
        "winPct": round(float((lot_rets > 0).mean() * 100.0), 2) if n else None,
        "mddPct": round(float(res["mddPct"]), 2),
        "navTotalRetPct": round(float(res["totalRetPct"]), 2),
        "turnoverX": round(float(np.mean(res["turnoverList"])) if res["turnoverList"] else 0.0, 2),
        # ---- v95.1 P0-2：六项成交率（新口径，禁止互相替代） ----
        "buy_order_fill_rate": m_buy_order,
        "buy_amount_fill_rate": m_buy_amt,
        "sell_order_fill_rate": m_sell_order,
        "sell_amount_fill_rate": m_sell_amt,
        "full_exit_rate": m_full,
        "unresolved_exit_rate": m_unres,
        "fillRateDetails": fill_details,
        # ---- v95.2 P0-1：信号覆盖率（资金受限信号不得静默丢弃） ----
        "raw_signal_count": raw_sig,
        "executable_signal_count": exec_sig,
        "capital_blocked_signal_count": blk_sig,
        "signal_execution_coverage": rate_pct(exec_sig, raw_sig),
        "capital_blocked_allocation": round(float(agg["capital_blocked_allocation"]), 2),
        "raw_signal_batch_count": int(agg["raw_signal_batch_count"]),
        "executable_batch_count": int(agg["executable_batch_count"]),
        "capital_blocked_batch_count": int(agg["capital_blocked_batch_count"]),
        "cash_capped_batch_count": int(agg["cash_capped_batch_count"]),
        "allocation_shortfall": round(float(agg["allocation_shortfall"]), 2),
        # ---- v95.2.1 P1：金额加权分配完成率（实际分配金额 / 计划分配金额，非批次百分比简单平均） ----
        "intended_allocation_total": round(float(agg["intended_allocation_total"]), 2),
        "actual_allocation_total": round(float(agg["actual_allocation_total"]), 2),
        "allocation_completion_rate": round(float(agg["allocation_completion_rate"]), 6),
        "allocation_completion_pct": rate_pct(agg["actual_allocation_total"], agg["intended_allocation_total"]),
        # ---- 辅助 ----
        "unresolved_exit_rate_of_bought": rate_pct(unres_cnt, bought_n),
        "data_end_open_rate": rate_pct(deo_cnt, tgt),
        "unfilled_rate": round(100.0 * (tgt - bought_n) / tgt, 2),
        "unresolvedExitPct": rate_pct(unres_cnt, tgt),
        "unresolvedExitCount": unres_cnt,
        "unresolvedAvgDays": round(float(np.mean(res["unresolvedDaysList"])) if res["unresolvedDaysList"] else 0.0, 1),
        "unresolvedValuePct": round(float(np.mean(res["unresolvedValueList"])) if res["unresolvedValueList"] else 0.0, 3),
        "unresolvedMarketValue": round(float(agg["unresolved_market_value"]), 2),
        # ---- v95.2 P0-3：数据末端持仓（不混入未解决退出） ----
        "dataEndOpenCount": deo_cnt,
        "pending_exit_count": int(agg["pending_exit_cnt"]),
        "open_position_count": int(agg["open_position_cnt"]),
        # v95.2.1 P0：OPEN_POSITION 与 PENDING_EXIT 分开计时，全部 >=0；合并均值注明范围
        "openPositionAvgDays": round(float(np.mean(res["openPositionDaysList"])) if res["openPositionDaysList"] else 0.0, 1),
        "pendingExitAvgDays": round(float(np.mean(res["pendingExitDaysList"])) if res["pendingExitDaysList"] else 0.0, 1),
        "dataEndOpenAvgDays": round(float(np.mean(res["dataEndOpenDaysList"])) if res["dataEndOpenDaysList"] else 0.0, 1),
        "dataEndOpenAvgDaysScope": "open_position（数据末日-买入日）与 pending_exit（数据末日-计划退出日）两子状态合并均值，均非负",
        "dataEndOpenValuePct": round(float(np.mean(res["dataEndOpenValueList"])) if res["dataEndOpenValueList"] else 0.0, 3),
        "dataEndOpenValuePctDenominator": "逐批「末端持仓市值 / 该批实际分配额」的均值（与 data_end_open_rate 的订单数分母、dataEndOpenMarketValuePctOfNav 的期末 NAV 分母不同，不得混用）",
        "dataEndOpenMarketValue": round(float(agg["data_end_open_market_value"]), 2),
        "dataEndOpenMarketValuePctOfNav": round(
            100.0 * float(agg["data_end_open_market_value"]) / max(1e-9, float(res["nav"][-1])), 3),
        "unresolvedMarketValuePctOfNav": round(
            100.0 * float(agg["unresolved_market_value"]) / max(1e-9, float(res["nav"][-1])), 3),
        "endingNav": round(float(res["nav"][-1]), 2),
        # ---- v95.2 P0-2：涨跌停参考价 ----
        "limit_ref_unavailable_buy": int(agg["limit_ref_unavailable_buy"]),
        "limit_ref_unavailable_sell": int(agg["limit_ref_unavailable_sell"]),
        # ---- 逐日勾稽 ----
        "recon": res["recon"],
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
            "unresolved_orders": unres_cnt,
            "data_end_open_orders": deo_cnt,
        },
        # 旧口径对照（v95 的 fillRatePct 实际是「买入订单数量成交率」，不得当整体成交率用）
        "legacyFillRatePct": m_buy_order,
    }


def _order_reconciliation(orders):
    """v95.2 P1：逐笔订单勾稽报告（股数 / 金额 / 未解决市值 / 数据末端持仓市值）。"""
    tol = 0.02
    viol = {"shares_identity": 0, "negative_remaining": 0, "buy_amount": 0,
            "sell_amount": 0, "unresolved_mv": 0, "data_end_open_mv": 0,
            "negative_open_position_days": 0, "negative_pending_exit_days": 0,
            "negative_data_end_open_days": 0}
    for o in orders:
        bs, ss, rem = o["filled_buy_shares"], o["filled_sell_shares"], o["remaining_shares"]
        if bs - ss != rem:
            viol["shares_identity"] += 1
        if rem < 0:
            viol["negative_remaining"] += 1
        if bs > 0 and o.get("buy_price") is not None:
            if abs(o["buy_amount"] - bs * o["buy_price"]) > max(tol, 2e-4 * max(1.0, o["buy_amount"])):
                viol["buy_amount"] += 1
        sell_amt_days = sum(d["shares"] * d["price"] for d in o.get("sell_days", []))
        if abs(o["sell_amount"] - sell_amt_days) > max(tol, 2e-4 * max(1.0, o["sell_amount"])):
            viol["sell_amount"] += 1
        if abs(o["unresolved_market_value"] - o["unresolved_shares"] * o["mark_price_end"]) > tol:
            viol["unresolved_mv"] += 1
        if abs(o["data_end_open_market_value"] - o["data_end_open_shares"] * o["mark_price_end"]) > tol:
            viol["data_end_open_mv"] += 1
        # v95.2.1 P0：持仓天数非负（OPEN_POSITION / PENDING_EXIT 分开口径）
        if o.get("open_position_days") is not None and o["open_position_days"] < 0:
            viol["negative_open_position_days"] += 1
        if o.get("pending_exit_days") is not None and o["pending_exit_days"] < 0:
            viol["negative_pending_exit_days"] += 1
        if o.get("data_end_open_days") is not None and o["data_end_open_days"] < 0:
            viol["negative_data_end_open_days"] += 1
    return {
        "orders_checked": len(orders),
        "tolerance_abs": tol,
        "violations": viol,
        "allPass": all(v == 0 for v in viol.values()),
        "rules": [
            "filled_buy_shares - filled_sell_shares = remaining_shares",
            "remaining_shares >= 0",
            "buy_amount = filled_buy_shares × 实际买入成交价（含买入冲击）",
            "sell_amount = Σ 每个卖出日 成交股数 × 实际卖出成交价（含卖出冲击）",
            "unresolved_market_value = unresolved_shares × 期末盯市价（未复权收盘前向填充）",
            "data_end_open_market_value = data_end_open_shares × 期末盯市价",
            "open_position_days >= 0（数据末日-买入日）、pending_exit_days >= 0（数据末日-计划退出日）、data_end_open_days >= 0",
        ],
    }


def build_execution_constraints(d, h, R_dir=None):
    """返回五档情景 × 持有期的逐笔订单级成交约束统计，并写 v95_2_trade_samples.json。"""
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

    # v95.2 P0-2：一次性构造涨跌停参考价矩阵（最近有效未复权收盘 + 除权除息参考价）
    ref_pack = _prev_ref_matrix(rawc, c, prec)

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
        "simulatorVersion": "v95.2.1-order-state-machine",
        "holds": {},
        "metricDefinitions": {
            "buy_order_fill_rate": "买入订单数量成交率 = 有任一买入成交的订单数 / 已创建买入订单数 targets（不含无现金未创建订单的信号）",
            "buy_amount_fill_rate": "买入金额成交率 = 实际买入金额合计 / 目标买入金额合计（目标额=当日可用现金分配额）",
            "sell_order_fill_rate": "卖出订单数量成交率 = 有任一卖出成交的已建仓订单数 / 已建仓订单数",
            "sell_amount_fill_rate": "卖出数量成交率 = 已卖出股数 / 已买入股数（股数口径；应卖金额随卖出日价格与延迟天数变化，非稳定分母）",
            "full_exit_rate": "完整平仓率 = 已全部卖出（剩余股数=0）的已建仓订单数 / 已建仓订单数（未解决退出与数据末端持仓不计入分子）",
            "unresolved_exit_rate": "未解决退出率 = 超过最大顺延窗口仍未卖完的订单数 / 已创建买入订单数 targets（数据末端持仓单列，不计入分子）",
            "data_end_open_rate": "数据末端持仓率 = 数据结束时仍有剩余股数但未超顺延窗口的订单数 / targets（非流动性失败，不计入未解决退出）",
            "signal_execution_coverage": "信号执行覆盖率 = 已创建订单的信号数 / 原始信号数（原始信号 = 已创建 + 资金受限）",
            "legacyFillRatePct": "v95 旧 fillRatePct，实为买入订单数量成交率（fillRatePct = bought_n/targets），仅作新旧对照，禁止称为整体成交率",
            "buy_fill_ratio_order": "单笔：买入金额 / 该笔目标买入金额",
            "sell_fill_ratio_order": "单笔：已卖出股数 / 已买入股数",
        },
        "fillRateFields": {
            "note": "六项成交率各自分母不同，页面/报告必须同时展示 numerator / denominator / denominator_definition / excluded_count；禁止只给百分比互相替代",
            "fields": ["buy_order_fill_rate", "buy_amount_fill_rate", "sell_order_fill_rate",
                       "sell_amount_fill_rate", "full_exit_rate", "unresolved_exit_rate"],
            "details_location": "holds[*][scenario].fillRateDetails",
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
            "capitalBlocked": "无可用现金（alloc<=0）时不再静默丢弃信号：记录 capital_blocked（signal/entry 日、target_stocks、available_cash、intended_allocation、blocked_allocation、blocked_stock_count、reason），"
                              "单列 raw_signal_count / executable_signal_count / capital_blocked_signal_count / signal_execution_coverage / capital_blocked_allocation；"
                              "资金受限信号不进入六项成交率分母，单独以信号执行覆盖率披露；现金被部分占用时按可用现金缩减分配额并记录 allocation_shortfall",
            "allocationCompletion": "v95.2.1 P1：按金额加权计算 allocation_completion_rate = actual_allocation_total / intended_allocation_total（百分比见 allocation_completion_pct），"
                                    "intended_allocation_total 为全部原始信号批次的计划分配额合计（含完全资金受限批次），actual_allocation_total 为按资金约束后实际分配到批次的金额合计（=Σalloc），"
                                    "不等同于实际成交金额 buy_amount；allocation_shortfall = intended - actual；与 signal_execution_coverage（订单数覆盖率）并列披露，不得把 100% 信号覆盖误读为 100% 资金分配完成",
            "tPlus1": "买入 je 日未复权开盘、最早卖出 je+w 未复权收盘（w≥5），逐笔满足 T+1",
            "limitUpBuy": "未复权开盘价 ≥ round(参考价×(1+涨跌幅限制),2) 时无法买入（日线代理）",
            "limitDownSell": "卖出日未复权收盘 ≤ 跌停价时无法卖出（日线跌停不可卖代理，非真实盘口排队）；最多顺延 %d 个交易日，仍卖不完则剩余股数标记 UNRESOLVED_EXIT" % MAX_SELL_DELAY,
            "prevCloseReference": "涨跌停参考价（未复权口径）优先 prec（数据源前收盘），否则取该股最近一个有效未复权收盘（前一日停牌/连续停牌则跨停牌前向填充，复牌日可取得参考价）",
            "exRightsReference": "除权除息日（复权因子 raw/qfq 跳变 >0.5%）不直接沿用旧未复权收盘，改用「前一有效 qfq 收盘 × 当日复权因子」折算到除权后价格口径作为参考价；"
                                 "除权除息、配股、送转的精确公司行为类型未经真实公司行为数据验证，仅为价格代理",
            "limitReferenceUnavailable": "无可靠参考价（LIMIT_REFERENCE_UNAVAILABLE）时不得静默放行：在启用涨跌停约束的情景下保守不成交，"
                                         "买入记 buy_blocked=limit_reference_unavailable，卖出当日跳过并计入 limit_ref_unavailable_sell；"
                                         "并输出逐日参考价来源计数（prec/raw_ffill/qfq_adj/none）",
            "sellConstraint": "卖出按卖出日成交额 × 1% 计算可卖股数；部分卖出后剩余股数后续交易日继续挂单并逐日重算冲击成本；部分卖出不得视为全部平仓",
            "unresolvedExit": "UNRESOLVED_EXIT 冻结卖出、不虚构卖出价，剩余股数按未复权收盘逐日盯市至数据末端；不扣卖出费用；"
                              "仅指已到退出日且超过最大顺延窗口仍未卖完的订单",
            "dataEndOpen": "DATA_END_OPEN = 数据结束时仍持有、但尚未超过最大顺延窗口（细分 open_position 尚未到退出日 / pending_exit 已到期仍在顺延窗口内）；"
                           "不虚构卖出价、期末按有效未复权收盘盯市，不计入 UNRESOLVED_EXIT，不混入未解决退出率",
            "dataEndOpenDays": "v95.2.1 P0：OPEN_POSITION 持续天数=数据末日-买入日，PENDING_EXIT 等待天数=数据末日-计划退出日，UNRESOLVED_EXIT 独立按数据末日-计划退出日统计；"
                               "分别输出 openPositionDaysList/openPositionAvgDays 与 pendingExitDaysList/pendingExitAvgDays，dataEndOpenAvgDays 为两子状态合并均值（均非负，不使用未来退出日计算 OPEN_POSITION 天数）；"
                               "数据末端持仓数量/市值占比（dataEndOpenValuePct 为批次分配额分母、dataEndOpenMarketValuePctOfNav 为期末 NAV 分母、data_end_open_rate 为订单数分母）分开披露不得混用",
            "suspension": "未复权收盘缺失或成交额≤0 视为停牌（无成交），禁止买入/卖出；卖出延迟窗口按交易日历顺延",
            "executionPrice": "买入=推导的未复权 open（qfq_open × 同日 raw_close/qfq_close，非交易所原始 open，除权日需抽样核对）；卖出=raw_close.npy 未复权收盘；qfq 仅用于信号",
            "priceReturnBasis": "成交与持仓收益按未复权价格计算，不含现金分红再投资；严格总收益口径仍待接入",
            "mddBasis": "逐日盯市 NAV（现金 + Σ 剩余股数 × 未复权收盘；每批分配 min(可用现金, 上日NAV/w)）",
            "sourceLimitation": "历史 ST/涨跌停状态用当前名称与板块规则近似；缺逐日历史 ST/停牌/板块变更；日线无法还原跌停卖单队列与盘中开板；成交率为模型估算值，不是真实历史成交率",
        },
        "statusDefinitions": {
            "OPEN_POSITION": "尚未到计划退出日（je+w）仍持有；属中间状态，数据末端仍处此状态时归入 DATA_END_OPEN 的 open_position 细分",
            "PENDING_EXIT": "已到退出日，仍在最大顺延窗口内正常卖出（可能已部分卖出）；数据末端仍处此状态时归入 DATA_END_OPEN 的 pending_exit 细分",
            "UNRESOLVED_EXIT": "已超过最大顺延窗口（exit_start+%d）仍有剩余股数（可含部分卖出），冻结卖出、继续盯市" % MAX_SELL_DELAY,
            "DATA_END_OPEN": "数据结束时仍持有、退出窗口尚未走完，无法完成观察；不虚构卖出价，与 UNRESOLVED_EXIT 分开统计",
            "FILLED": "全额买入（未受参与上限截断）且已全部卖出（剩余股数=0，含延迟后卖出）",
            "PARTIAL": "买入受成交额参与上限截断（部分成交），且已全部卖出（剩余股数=0）；买入端截断标记与退出状态正交，仅在完全平仓时单独列示",
            "UNFILLED_BUY": "涨停/停牌/无有效价格/参考价不可用/不足一手导致未建仓（目标订单仍进入分母）",
        },
        "priceRoles": {
            "signal_price": "qfq 前复权（arr.npy）",
            "adjusted_price": "qfq 前复权（arr.npy）",
            "execution_price": "未复权（买入=推导的未复权 open_raw；卖出=raw_close.npy）",
            "limit_reference": "未复权（prec / 最近有效 raw close ffill / 除权日 qfq_prev×factor）",
            "total_return_price": "未接入（qfq 仅近似；现金分红再投资未计）",
        },
    }

    # 预先构造各 w 的信号批次（日期 → 买入日 je 与候选股票）；统计因退出窗口超出数据末端而剔除的批次
    entries_by_w = {}
    window_excl = {}
    for w in holds:
        ent = []
        ex_b = 0
        for i, dd in enumerate(dates):
            j0 = int(pos[i])
            if j0 < 0:
                continue
            if j0 + 1 + w >= T:
                ex_b += 1
                continue
            sm = strong_mask(j0)
            if sm is None:
                continue
            idx = np.where(sm)[0][:maxN]
            if len(idx) == 0:
                continue
            ent.append((j0 + 1, idx))
        entries_by_w[w] = ent
        window_excl[str(w)] = {
            "batches_excluded_exit_window_beyond_data_end": int(ex_b),
            "batches_included": len(ent),
            "note": "原始信号口径 = 已创建订单的信号 + 资金受限信号（均限定退出窗口落在数据内的批次）；"
                    "退出窗口超出数据末端的批次单独计数，不混入成交率分母",
        }
    res["signalWindowExclusion"] = window_excl

    samples_store = {}
    cb_store = {}
    recon_store = {}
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
                    fees=fees, limits=limits, liq=liq, prec=prec, qfq_c=c,
                    ref_pack=ref_pack, collect_orders=collect)
            blk[s] = summarize_orders(sim)
            if collect:
                samples_store[str(w)] = sim["orders"]
                cb_store[str(w)] = sim["capitalBlocked"]
                recon_store[str(w)] = sim["recon"]
        res["holds"][str(w)] = blk

    res["legacyComparison"] = {
        "note": "v95 fillRatePct = bought_n/targets（买入订单数量成交率）；v95.1 起拆分为六项，原 fillRatePct 不再作为整体成交率。",
        "rows": {w: {s: {"legacyFillRatePct": res["holds"][w][s]["legacyFillRatePct"],
                         "buy_order_fill_rate": res["holds"][w][s]["buy_order_fill_rate"],
                         "buy_amount_fill_rate": res["holds"][w][s]["buy_amount_fill_rate"],
                         "sell_order_fill_rate": res["holds"][w][s]["sell_order_fill_rate"],
                         "sell_amount_fill_rate": res["holds"][w][s]["sell_amount_fill_rate"],
                         "full_exit_rate": res["holds"][w][s]["full_exit_rate"],
                         "unresolved_exit_rate": res["holds"][w][s]["unresolved_exit_rate"],
                         "signal_execution_coverage": res["holds"][w][s]["signal_execution_coverage"]}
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
        unres_samples = [o for o in orders if o["status"] == "unresolved_exit"][:120]
        deo_samples = [o for o in orders if o["status"] == "data_end_open"][:120]
        fields = ("hold", "code", "name", "board", "status", "open_phase", "entryDate", "exitStartDate", "exitDate",
                  "target_amount", "target_shares", "filled_buy_shares", "buy_price", "buy_amount",
                  "buy_fill_ratio", "buy_blocked", "sell_amount", "filled_sell_shares",
                  "remaining_shares", "remaining_sell_shares", "sell_fill_ratio", "sell_days",
                  "unresolved_shares", "unresolved_market_value", "unresolved_days",
                  "data_end_open_shares", "data_end_open_market_value", "data_end_open_days",
                  "open_position_days", "pending_exit_days",
                  "mark_price_end", "holdingDays", "tPlus1Ok")

        def slim(o):
            return {k: o.get(k) for k in fields}

        cb_rows = []
        for wkey in ("5", "20"):
            for rec in cb_store.get(wkey, []):
                sd = int(rec["signal_day"])
                ed = int(rec["entry_day"])
                cb_rows.append({
                    "hold": int(wkey),
                    "signalDate": str(axis[sd]) if 0 <= sd < T else None,
                    "entryDate": str(axis[ed]) if 0 <= ed < T else None,
                    "signal_day": sd, "entry_day": ed,
                    "target_stocks": rec["target_stocks"],
                    "available_cash": rec["available_cash"],
                    "intended_allocation": rec["intended_allocation"],
                    "blocked_allocation": rec["blocked_allocation"],
                    "blocked_stock_count": rec["blocked_stock_count"],
                    "reason": rec["reason"],
                })
        order_recon = _order_reconciliation(orders)
        order_recon["navReconciliation"] = {
            wkey: {
                "nDays": recon_store[wkey]["nDays"],
                "navEqualsCashPlusPos": recon_store[wkey]["navEqualsCashPlusPos"],
                "maxNavResidual": recon_store[wkey]["maxNavResidual"],
                "minCash": recon_store[wkey]["minCash"],
                "cashNonNegative": recon_store[wkey]["cashNonNegative"],
            } for wkey in recon_store
        }
        status_keys = ("filled", "partial", "unfilled_buy", "unresolved_exit", "data_end_open")
        samples_out = {
            "scope": {"holds": [5, 20], "scenario": "full_realistic", "total_orders": len(orders),
                      "counts_by_status": {st: sum(1 for o in orders if o["status"] == st) for st in status_keys},
                      "counts_by_hold": {wkey: {st: sum(1 for o in samples_store[wkey] if o["status"] == st)
                                                for st in status_keys}
                                         for wkey in samples_store},
                      "pending_exit_count": sum(1 for o in orders if o["status"] == "data_end_open" and o["open_phase"] == "pending_exit"),
                      "open_position_count": sum(1 for o in orders if o["status"] == "data_end_open" and o["open_phase"] == "open_position"),
                      "sell_days_multi_count": len(multi),
                      "partial_sell_orders": sum(1 for o in orders if 0 < o["filled_sell_shares"] < o["filled_buy_shares"]),
                      "capital_blocked_batches": len(cb_rows),
                      "note": "逐笔样本取自 v95.2.1 逐笔订单状态机（整手、双向1%参与上限、逐日冲击成本、停牌/除权参考价、资金受限信号记录）；"
                              "卖出日价格=未复权收盘×(1-冲击)，买入价=推导未复权开盘价×(1+冲击)；DATA_END_OPEN 与 UNRESOLVED_EXIT 分开，"
                              "open_position_days=数据末日-买入日、pending_exit_days=数据末日-计划退出日，均无负数"},
            "buySamples": [slim(o) for o in buy_samples],
            "sellSamples": [slim(o) for o in sell_samples],
            "unresolvedSamples": [slim(o) for o in unres_samples],
            "dataEndOpenSamples": [slim(o) for o in deo_samples],
            "capitalBlockedBatches": cb_rows[:200],
            "orderReconciliation": order_recon,
        }
        sp = os.path.join(base_dir, "v95_2_trade_samples.json")
        io.open(sp, "w", encoding="utf-8").write(json.dumps(samples_out, ensure_ascii=False, indent=2, default=_json_default))
        res["tradeSampleFile"] = "v95_2_trade_samples.json"
        res["tradeSampleCounts"] = samples_out["scope"]["counts_by_status"]
        res["tradeSampleScope"] = samples_out["scope"]
        res["orderReconciliation"] = order_recon
    return res
