# -*- coding: utf-8 -*-
"""v95.2 订单状态机边界确定性测试（合成数据，不依赖真实市场缓存）。

覆盖任务书三组 P0 与逐笔勾稽：
  P0-1 资金受限信号（6 场景）：现金充足 / 现金不足 / 现金为零 / 多批次同日 /
       前一日卖出后次日恢复现金 / 信号不得静默丢弃
  P0-2 涨跌停参考价（7 场景）：连续交易 / 停牌一天复牌 / 连续停牌复牌 / 复牌日涨停 /
       复牌日跌停 / 除权除息后复牌 / 缺少有效参考价（LIMIT_REFERENCE_UNAVAILABLE）
  P0-3 状态拆分：OPEN_POSITION / PENDING_EXIT / UNRESOLVED_EXIT / DATA_END_OPEN /
       FILLED / PARTIAL / UNFILLED_BUY + 逐笔 unresolvedDaysList + 期末市值
  P1   逐笔勾稽：股数恒等式、买入/卖出金额、未解决与数据末端市值、逐日 NAV=现金+持仓、
       现金不得为负（每个交易日）。
"""
import os
import sys
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import radar_v95_exec as E

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail) if detail else ""))


def near(a, b, tol=0.02):
    return abs(float(a) - float(b)) <= tol


def make(N=1, T=20, px=10.0, amt=1e9):
    raw = np.full((N, T), px, dtype=np.float64)
    op = raw.copy()
    am = np.full((N, T), amt, dtype=np.float64)
    return op, raw, am


FUND = 1_000_000.0
LIM1 = np.array([0.10])
IDX1 = np.array([0])


def run(op, raw, am, w=5, entries=None, fees=False, limits=False, liq=False, fund=FUND, lim=LIM1, **kw):
    if entries is None:
        entries = [(1, IDX1)]
    return E.simulate_orders(op, raw, am, lim, entries, w, fees=fees, limits=limits, liq=liq,
                             fund=fund, collect_orders=True, **kw)


# =====================================================================
# P0-1 资金受限信号
# =====================================================================
# 1 现金充足
op, raw, am = make()
r = run(op, raw, am, w=5, entries=[(1, IDX1), (2, IDX1)], fund=FUND)
a = r["agg"]
check("P0-1.1 现金充足：所有信号均创建订单，覆盖率=100%，无 capital_blocked",
      a["raw_signal_count"] == 2 and a["executable_signal_count"] == 2
      and a["capital_blocked_signal_count"] == 0 and r["capitalBlocked"] == []
      and len(r["cohorts"]) == 2 and a["targets"] == 2,
      "raw=%d exec=%d blocked=%d" % (a["raw_signal_count"], a["executable_signal_count"], a["capital_blocked_signal_count"]))

# 2 现金不足（w=1 满仓后次日开盘无现金）
op, raw, am = make()
r = run(op, raw, am, w=1, entries=[(1, IDX1), (2, IDX1)], fund=FUND)
cb = r["capitalBlocked"]
a = r["agg"]
check("P0-1.2 现金不足：第 2 批信号记录 capital_blocked 并进入信号统计（不创建订单）",
      len(cb) == 1 and cb[0]["reason"] == "no_available_cash" and cb[0]["signal_day"] == 1
      and cb[0]["entry_day"] == 2 and cb[0]["target_stocks"] == 1
      and near(cb[0]["available_cash"], 0.0) and near(cb[0]["intended_allocation"], FUND)
      and near(cb[0]["blocked_allocation"], FUND) and cb[0]["blocked_stock_count"] == 1
      and len(r["cohorts"]) == 1 and len(r["orders"]) == 1,
      str(cb[0]))
check("P0-1.2 信号覆盖：raw=2 exec=1 blocked=1，coverage=50%，orders 只含已创建批次",
      a["raw_signal_count"] == 2 and a["executable_signal_count"] == 1
      and a["capital_blocked_signal_count"] == 1 and a["targets"] == 1
      and near(a["capital_blocked_allocation"], FUND)
      and r["orders"][0]["entryDay"] == 1,
      "raw=%d exec=%d blocked=%d targets=%d" % (a["raw_signal_count"], a["executable_signal_count"],
                                                a["capital_blocked_signal_count"], a["targets"]))

# 3 现金为零
op, raw, am = make()
r = run(op, raw, am, w=5, entries=[(1, IDX1)], fund=0.0)
a = r["agg"]
check("P0-1.3 现金为零：信号记录 capital_blocked（available_cash=0），不创建订单、NAV 不产生 NaN",
      len(r["capitalBlocked"]) == 1 and near(r["capitalBlocked"][0]["available_cash"], 0.0)
      and a["raw_signal_count"] == 1 and a["executable_signal_count"] == 0
      and a["capital_blocked_signal_count"] == 1 and len(r["cohorts"]) == 0 and len(r["orders"]) == 0
      and np.isfinite(r["totalRetPct"]) and np.isfinite(r["mddPct"])
      and all(np.isfinite(x) for x in r["nav"]),
      "blocked=%d totalRet=%.4f" % (len(r["capitalBlocked"]), r["totalRetPct"]))

# 4 多个批次同时出现（同日两批，第一批用尽现金）
op, raw, am = make(N=2)
LIM2 = np.array([0.10, 0.10])
r = run(op, raw, am, w=1, entries=[(1, np.array([0])), (1, np.array([1]))], fund=FUND, lim=LIM2)
cb = r["capitalBlocked"]
a = r["agg"]
check("P0-1.4 同日多批次：第 1 批用尽现金后，第 2 批记录 capital_blocked（不丢失）",
      len(cb) == 1 and cb[0]["entry_day"] == 1 and cb[0]["target_stocks"] == 1
      and near(cb[0]["available_cash"], 0.0) and a["raw_signal_count"] == 2
      and a["executable_signal_count"] == 1 and a["capital_blocked_signal_count"] == 1
      and a["raw_signal_batch_count"] == 2 and a["executable_batch_count"] == 1
      and a["capital_blocked_batch_count"] == 1,
      "raw=%d exec=%d blocked=%d batches=%d/%d" % (a["raw_signal_count"], a["executable_signal_count"],
                                                   a["capital_blocked_signal_count"], a["executable_batch_count"],
                                                   a["capital_blocked_batch_count"]))

# 5 前一日卖出后下一日重新有现金
op, raw, am = make()
r = run(op, raw, am, w=1, entries=[(1, IDX1), (2, IDX1), (3, IDX1)], fund=FUND)
cb = r["capitalBlocked"]
a = r["agg"]
check("P0-1.5 前一日收盘卖出后下一日恢复现金：第 3 批重新可执行",
      len(cb) == 1 and cb[0]["entry_day"] == 2 and a["raw_signal_count"] == 3
      and a["executable_signal_count"] == 2 and a["capital_blocked_signal_count"] == 1
      and len(r["cohorts"]) == 2 and sorted(o["entryDay"] for o in r["orders"]) == [1, 3]
      and near(r["dayCash"][r["dayList"].index(2)], FUND, 0.01)
      and cb[0]["available_cash"] == 0.0,
      "entryDays=%s blocked_entry=%s dayCash@2=%.2f" % (
          [o["entryDay"] for o in r["orders"]], [x["entry_day"] for x in cb],
          r["dayCash"][r["dayList"].index(2)]))

# 6 资金不足后信号不得被静默丢弃
op, raw, am = make()
r = run(op, raw, am, w=1, entries=[(1, IDX1), (2, IDX1), (3, IDX1)], fund=FUND)
a = r["agg"]
rawsum = a["raw_signal_count"]
check("P0-1.6 信号守恒：raw_signal_count == executable_signal_count + capital_blocked_signal_count",
      rawsum == a["executable_signal_count"] + a["capital_blocked_signal_count"]
      and rawsum == 3 and a["targets"] == a["executable_signal_count"]
      and len(r["capitalBlocked"]) == a["capital_blocked_batch_count"] == 1
      and sum(c["n"] for c in r["cohorts"]) == a["executable_signal_count"]
      and r["capitalBlocked"][0]["target_stocks"] == r["capitalBlocked"][0]["blocked_stock_count"],
      "raw=%d = exec %d + blocked %d" % (rawsum, a["executable_signal_count"], a["capital_blocked_signal_count"]))

# =====================================================================
# P0-2 涨跌停参考价
# =====================================================================
# 1 正常连续交易（涨停买入被挡 / 跌停卖出被挡，参考价 = 前一日 raw 收盘）
op, raw, am = make()
op[0, 1] = 11.0
r = run(op, raw, am, w=5, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("P0-2.1 正常连续交易：前收 10 → 涨停价 11 → 开盘 11 不可买（limit_up_open）",
      o["status"] == "unfilled_buy" and o["buy_blocked"] == "limit_up_open"
      and r["limitRef"]["source_counts"]["trading_days"].get("raw_ffill", 0) > 0
      and r["agg"]["limit_ref_unavailable_buy"] == 0,
      "blocked=%s src=%s" % (o["buy_blocked"], r["limitRef"]["source_counts"]["trading_days"]))
op, raw, am = make()
raw[0, 6:] = 9.0
r = run(op, raw, am, w=5, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("P0-2.1 正常连续交易：卖出日跌停（前收 10 → 跌停价 9.0）当日不可卖",
      o["filled_sell_shares"] == 0 or all(x["day"] > 6 for x in o["sell_days"]),
      "sell_days=%s status=%s" % ([(x["day"], x["shares"]) for x in o["sell_days"]], o["status"]))

# 2 停牌一天后复牌：参考价跨停牌取最近有效未复权收盘
raw2 = np.full((1, 20), 10.0)
raw2[0, 5] = np.nan
op2 = raw2.copy()
am2 = np.full((1, 20), 1e9)
ref2, src2 = E._prev_ref_matrix(raw2, None, None)
check("P0-2.2 停牌一天后复牌：参考价矩阵跨停牌取到 10.0（raw_ffill，非 NaN）",
      near(ref2[0, 6], 10.0) and int(src2[0, 6]) == 2 and near(ref2[0, 5], 10.0),
      "ref@6=%.2f src=%d" % (ref2[0, 6], src2[0, 6]))

# 3 连续停牌后复牌
raw3 = np.full((1, 20), 10.0)
for j in range(4, 8):
    raw3[0, j] = np.nan
ref3, src3 = E._prev_ref_matrix(raw3, None, None)
check("P0-2.3 连续停牌 4 日后复牌：参考价矩阵取停牌前最后有效收盘 10.0",
      near(ref3[0, 8], 10.0) and int(src3[0, 8]) == 2 and np.all(np.isfinite(ref3[0, 4:9])),
      "ref@8=%.2f src=%d" % (ref3[0, 8], src3[0, 8]))

# 4 复牌日涨停（停牌后复牌开盘 11 = 10×1.1 → limit_up_open）
op4, raw4, am4 = make()
raw4[0, 5] = np.nan
op4[0, 5] = np.nan
am4[0, 5] = np.nan
raw4[0, 6:] = 11.0
op4[0, 6] = 11.0
op4[0, 7:] = 11.0
r = run(op4, raw4, am4, w=5, entries=[(6, IDX1)], fees=True, limits=True, liq=False)
o = r["orders"][0]
check("P0-2.4 复牌日涨停：停牌前收盘 10 → 复牌开盘 11 → 不可买（参考价未因停牌失效）",
      o["status"] == "unfilled_buy" and o["buy_blocked"] == "limit_up_open"
      and r["agg"]["limit_ref_unavailable_buy"] == 0,
      "blocked=%s" % o["buy_blocked"])

# 5 复牌日跌停：停牌后复牌收盘 9.0（跌停）当日不可卖，次日 9.5 可卖
op5, raw5, am5 = make()
for j in range(6, 8):
    raw5[0, j] = np.nan
    op5[0, j] = np.nan
    am5[0, j] = np.nan
raw5[0, 8] = 9.0        # 复牌日：参考价 = 停牌前 10 → 跌停价 9.0 → 不可卖
raw5[0, 9:] = 9.5
op5[0, 8:] = 9.0
r = run(op5, raw5, am5, w=5, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("P0-2.5 复牌日跌停：复牌日 9.0 不可卖，第 9 日 9.5 卖出（延迟 2 日）",
      o["status"] == "filled" and o["n_sell_days"] == 1 and o["sell_days"][0]["day"] == 9
      and near(o["sell_days"][0]["price"], 9.5) and o["exitDay"] == 9,
      "sell_days=%s" % [(x["day"], x["price"]) for x in o["sell_days"]])

# 6 除权除息后复牌：参考价 = 前一有效 qfq 收盘 × 当日复权因子（不是旧未复权收盘）
T6 = 20
raw6 = np.full((1, T6), 10.0)
raw6[0, 5:] = 5.0
raw6[0, 6:] = 5.2
qfq6 = np.full((1, T6), 10.0)
qfq6[0, 6:] = 10.4          # 因子：前 1.0，之后 5.2/10.4 = 0.5
op6 = raw6.copy()
op6[0, 5] = 5.5             # 除权日开盘 5.5 = 参考价 5.0 × 1.1 → 涨停
am6 = np.full((1, T6), 1e9)
ref6, src6 = E._prev_ref_matrix(raw6, qfq6, None)
check("P0-2.6 除权除息日参考价 = qfq_prev × 因子 = 10 × 0.5 = 5.0（src=qfq_adj=3）",
      near(ref6[0, 5], 5.0) and int(src6[0, 5]) == 3 and near(ref6[0, 6], 5.0) and int(src6[0, 6]) == 2,
      "ref@5=%.3f src=%d ref@6=%.3f src=%d" % (ref6[0, 5], src6[0, 5], ref6[0, 6], src6[0, 6]))
r6 = run(op6, raw6, am6, w=5, entries=[(5, IDX1)], fees=True, limits=True, liq=False, qfq_c=qfq6)
o6 = r6["orders"][0]
r6n = run(op6, raw6, am6, w=5, entries=[(5, IDX1)], fees=True, limits=True, liq=False, qfq_c=None)
check("P0-2.6 除权日涨停判定的差异：带 qfq 参考价 → limit_up_open；若误用旧未复权收盘 10（涨停价 11）会错误放行买入",
      o6["status"] == "unfilled_buy" and o6["buy_blocked"] == "limit_up_open"
      and r6n["orders"][0]["filled_buy_shares"] > 0,
      "with_qfq=%s/%s without_qfq_shares=%d" % (o6["status"], o6["buy_blocked"],
                                                 r6n["orders"][0]["filled_buy_shares"]))

# 7 缺少有效参考价 → LIMIT_REFERENCE_UNAVAILABLE，不得静默放行
op7, raw7, am7 = make()
for j in range(0, 5):
    raw7[0, j] = np.nan
    op7[0, j] = np.nan
    am7[0, j] = np.nan
ref7, src7 = E._prev_ref_matrix(raw7, None, None)
r7 = run(op7, raw7, am7, w=5, entries=[(5, IDX1)], fees=True, limits=True, liq=False)
o7 = r7["orders"][0]
check("P0-2.7 缺少有效参考价：src=0 且买入被保守拒绝，标记 LIMIT_REFERENCE_UNAVAILABLE",
      int(src7[0, 5]) == 0 and not np.isfinite(ref7[0, 5])
      and o7["status"] == "unfilled_buy" and o7["filled_buy_shares"] == 0
      and o7["buy_blocked"] == "limit_reference_unavailable"
      and r7["agg"]["limit_ref_unavailable_buy"] == 1
      and r7["limitRef"]["buy_blocked_limit_reference_unavailable"] == 1,
      "src=%d blocked=%s" % (src7[0, 5], o7["buy_blocked"]))

# =====================================================================
# P0-3 状态拆分与逐笔天数
# =====================================================================
# 全状态同测：FILLED / PARTIAL / UNFILLED_BUY / UNRESOLVED_EXIT / DATA_END_OPEN(open_position, pending_exit)
# (a) OPEN_POSITION 相：数据末端尚未到退出日（T=10，w=5，entry day 8 → exit_start=13 > T-1=9）
op, raw, am = make(T=10)
op[0, 8] = 11.0     # entry day 8 涨停 → 若想买入改成正常
op[0, 8] = 10.0
raw[0, 8:] = 10.0
r = run(op, raw, am, w=5, entries=[(8, IDX1)], fees=False, limits=False, liq=False)
o = r["orders"][0]
check("P0-3.1 数据末端尚未到退出日：DATA_END_OPEN / open_position，持仓天数=末日-买入日=1（非负，不使用未来退出日）",
      o["status"] == "data_end_open" and o["open_phase"] == "open_position"
      and o["data_end_open_shares"] == o["filled_buy_shares"] and o["unresolved_shares"] == 0
      and near(o["data_end_open_market_value"], o["filled_buy_shares"] * 10.0, 0.05)
      and o["open_position_days"] == 1 and o["pending_exit_days"] is None
      and o["data_end_open_days"] == 1 and o["exitDay"] is None
      and r["agg"]["open_position_cnt"] == 1 and r["agg"]["data_end_open_cnt"] == 1
      and r["agg"]["unresolved_exit_cnt"] == 0
      and r["openPositionDaysList"] == [1] and r["pendingExitDaysList"] == []
      and r["dataEndOpenDaysList"] == [1]
      and min(r["openPositionDaysList"] + r["pendingExitDaysList"] + r["dataEndOpenDaysList"]) >= 0,
      "status=%s/%s days=%s opDays=%s" % (o["status"], o["open_phase"], o["data_end_open_days"], r["openPositionDaysList"]))

# (b) PENDING_EXIT 相：已到退出日、在顺延窗口内、数据结束（T=11，w=5，exit_start=6，窗口 6..11，T-1=10）
op, raw, am = make(T=11)
for j in range(6, 11):
    raw[0, j] = np.nan
    op[0, j] = np.nan
    am[0, j] = np.nan
r = run(op, raw, am, w=5, entries=[(1, IDX1)], fees=False, limits=False, liq=False)
o = r["orders"][0]
check("P0-3.2 数据末端仍在顺延窗口：DATA_END_OPEN / pending_exit，不混入 UNRESOLVED_EXIT",
      o["status"] == "data_end_open" and o["open_phase"] == "pending_exit"
      and o["unresolved_shares"] == 0 and o["data_end_open_shares"] == o["filled_buy_shares"]
      and o["data_end_open_days"] == 10 - 6 and o["open_position_days"] is None
      and o["pending_exit_days"] == 10 - 6
      and r["agg"]["pending_exit_cnt"] == 1 and r["agg"]["unresolved_exit_cnt"] == 0
      and r["unresolvedDaysList"] == [] and r["pendingExitDaysList"] == [4]
      and r["openPositionDaysList"] == [] and r["dataEndOpenDaysList"] == [4],
      "status=%s/%s pending=%d unres=%d" % (o["status"], o["open_phase"],
                                            r["agg"]["pending_exit_cnt"], r["agg"]["unresolved_exit_cnt"]))

# (c) UNRESOLVED_EXIT：超过顺延窗口（T=20，窗口 6..11 全跌停 → 第 11 日冻结）
op, raw, am = make()
for j, p in zip(range(6, 12), (9.0, 8.1, 7.29, 6.56, 5.9, 5.31)):
    raw[0, j] = p
raw[0, 12:] = 5.31
r = run(op, raw, am, w=5, entries=[(1, IDX1)], fees=True, limits=True, liq=False)
o = r["orders"][0]
check("P0-3.3 超过最大顺延窗口：UNRESOLVED_EXIT（逐笔天数=期末-退出起点，非每批一次）",
      o["status"] == "unresolved_exit" and o["open_phase"] is None
      and o["unresolved_shares"] == o["filled_buy_shares"] and o["data_end_open_shares"] == 0
      and o["unresolved_days"] == 19 - 6 and r["unresolvedDaysList"] == [19 - 6]
      and r["agg"]["unresolved_exit_cnt"] == 1 and r["agg"]["data_end_open_cnt"] == 0
      and near(o["unresolved_market_value"], o["filled_buy_shares"] * 5.31, 0.05),
      "status=%s udays=%s" % (o["status"], r["unresolvedDaysList"]))

# (d) 逐笔 unresolvedDaysList：同批次 2 只，1 只跌停卡死、1 只正常卖出 → 只记 1 条；两只都卡死 → 2 条
opD, rawD, amD = make(N=2)
LIMD = np.array([0.10, 0.10])
# 股票 1 从第 6 日起每日 -10% 无限跌停；股票 0 正常 10 元
p = 10.0
for j in range(6, 20):
    p = round(p * 0.9, 2)
    rawD[1, j] = p
r = run(opD, rawD, amD, w=5, entries=[(1, np.array([0, 1]))], fees=True, limits=True, liq=False, lim=LIMD)
st = sorted(o["status"] for o in r["orders"])
one_stuck = (st == ["filled", "unresolved_exit"] and len(r["unresolvedDaysList"]) == 1
             and r["orders"][1]["unresolved_days"] == 19 - 6)
rawD2 = rawD.copy()
rawD2[0, 6:] = rawD[1, 6:]
r2 = run(opD, rawD2, amD, w=5, entries=[(1, np.array([0, 1]))], fees=True, limits=True, liq=False, lim=LIMD)
check("P0-3.4 unresolvedDaysList 逐笔统计：1 只未解决 → 长度 1；2 只均未解决 → 长度 2",
      one_stuck and r2["unresolvedDaysList"] == [19 - 6, 19 - 6]
      and r2["agg"]["unresolved_exit_cnt"] == 2,
      "one=%s two=%s" % (r["unresolvedDaysList"], r2["unresolvedDaysList"]))

# (e) 汇总指标：summarize_orders 状态计数、pending/open/unresolved/data_end 市值与平均天数
s = E.summarize_orders(r)
check("P0-3.5 summarize_orders：六状态计数之和=targets，unresolved 与 data_end_open 分开市值/天数/比率",
      s["statusCounts"]["filled"] + s["statusCounts"]["partial"] + s["statusCounts"]["unfilled_buy"]
      + s["statusCounts"]["unresolved_exit"] + s["statusCounts"]["data_end_open"] == s["statusCounts"]["targets"]
      and s["unresolvedExitCount"] == s["statusCounts"]["unresolved_exit"] == 1
      and s["dataEndOpenCount"] == s["statusCounts"]["data_end_open"] == 0
      and s["unresolvedAvgDays"] == 19 - 6 and s["unresolvedMarketValue"] > 0
      and s["dataEndOpenMarketValue"] == 0 and s["dataEndOpenAvgDays"] == 0
      and "data_end_open_rate" in s and "signal_execution_coverage" in s,
      "counts=%s unresDays=%.1f" % (s["statusCounts"], s["unresolvedAvgDays"]))

# (f) v95.2.1 P0：同一次模拟中同时存在 OPEN_POSITION 与 PENDING_EXIT（同批次内所有股票共享退出日，
#     故两子状态在不同批次并存），分别按各自起点计时，不得相互污染
opM, rawM, amM = make(T=10)
for j in range(7, 10):
    rawM[0, j] = np.nan
    opM[0, j] = np.nan
    amM[0, j] = np.nan
rM = run(opM, rawM, amM, w=5, entries=[(2, IDX1), (6, IDX1)], fees=False, limits=False, liq=False)
by_entry = {o["entryDay"]: o for o in rM["orders"]}
o_pe, o_op = by_entry[2], by_entry[6]
sm = E.summarize_orders(rM)
check("P0-3.6 同次模拟 OPEN_POSITION(末日-买入日=3) 与 PENDING_EXIT(末日-退出起点=2) 并存、互不污染",
      o_pe["status"] == "data_end_open" and o_pe["open_phase"] == "pending_exit" and o_pe["pending_exit_days"] == 2
      and o_op["status"] == "data_end_open" and o_op["open_phase"] == "open_position" and o_op["open_position_days"] == 3
      and rM["openPositionDaysList"] == [3] and rM["pendingExitDaysList"] == [2]
      and sorted(rM["dataEndOpenDaysList"]) == [2, 3]
      and min(rM["openPositionDaysList"] + rM["pendingExitDaysList"] + rM["dataEndOpenDaysList"]) >= 0,
      "opDays=%s peDays=%s deoDays=%s" % (rM["openPositionDaysList"], rM["pendingExitDaysList"], rM["dataEndOpenDaysList"]))
check("P0-3.7 summarize_orders 分开平均天数与市值占期末 NAV 比，口径说明齐全且无负数",
      sm["openPositionAvgDays"] == 3.0 and sm["pendingExitAvgDays"] == 2.0 and sm["dataEndOpenAvgDays"] == 2.5
      and sm["open_position_count"] == 1 and sm["pending_exit_count"] == 1 and sm["dataEndOpenCount"] == 2
      and sm["dataEndOpenMarketValue"] > 0 and 0 < sm["dataEndOpenMarketValuePctOfNav"] < 100
      and "合并均值" in sm["dataEndOpenAvgDaysScope"] and "分母" in sm["dataEndOpenValuePctDenominator"]
      and min(sm["openPositionAvgDays"], sm["pendingExitAvgDays"], sm["dataEndOpenAvgDays"]) >= 0,
      "op=%.1f pe=%.1f deo=%.1f navPct=%.3f" % (sm["openPositionAvgDays"], sm["pendingExitAvgDays"],
                                                sm["dataEndOpenAvgDays"], sm["dataEndOpenMarketValuePctOfNav"]))

# =====================================================================
# P1 逐笔勾稽（股数 / 金额 / 市值 / 逐日 NAV / 现金）
# =====================================================================
# 混合场景：N=2，股票 0 买入部分成交（参与上限）+ 多日卖出；股票 1 跌停卡死 → unresolved
op, raw, am = make(N=2)
LIM2 = np.array([0.10, 0.10])
am[0, 1] = 5e6        # 买入日股票 0 成交额 500 万 → 1% = 5 万
am[0, 6] = 400000.0   # 卖出日 cap 4000 元
am[0, 7] = 800000.0
am[0, 8:] = 1e9
p = 10.0
for j in range(6, 20):
    p = round(p * 0.9, 2)
    raw[1, j] = p
r = run(op, raw, am, w=5, entries=[(1, np.array([0, 1]))], fees=True, limits=True, liq=True, lim=LIM2)
ords = r["orders"]
ok_sh = ok_neg = ok_buy = ok_sell = ok_umv = ok_dmv = True
for o in ords:
    ok_sh &= (o["filled_buy_shares"] - o["filled_sell_shares"] == o["remaining_shares"])
    ok_neg &= (o["remaining_shares"] >= 0)
    if o["filled_buy_shares"] > 0:
        ok_buy &= near(o["buy_amount"], o["filled_buy_shares"] * o["buy_price"], 0.02)
    ok_sell &= near(o["sell_amount"], sum(ss["shares"] * ss["price"] for ss in o["sell_days"]), 0.02)
    ok_umv &= near(o["unresolved_market_value"], o["unresolved_shares"] * o["mark_price_end"], 0.02)
    ok_dmv &= near(o["data_end_open_market_value"], o["data_end_open_shares"] * o["mark_price_end"], 0.02)
check("P1.1 逐笔股数恒等式：filled_buy - filled_sell = remaining，且 remaining >= 0",
      ok_sh and ok_neg, "orders=%d" % len(ords))
check("P1.2 逐笔金额勾稽：buy_amount = 买入股数 × 买入成交价；sell_amount = Σ卖出股数×卖出价；未解决/末端市值=股数×期末盯市价",
      ok_buy and ok_sell and ok_umv and ok_dmv,
      "buy=%s sell=%s umv=%s dmv=%s" % (ok_buy, ok_sell, ok_umv, ok_dmv))

# 逐日 NAV = 现金 + 持仓市值；现金不得为负（每个交易日，而非仅期末）
day_ok = all(near(nav, c + p, 0.01) for nav, c, p in zip(r["nav"], r["dayCash"], r["dayPos"]))
min_cash = min(r["dayCash"])
check("P1.3 逐日勾稽：每个交易日 NAV = cash + Σ(remaining_shares × mark_price)，现金不为负",
      day_ok and min_cash >= -1e-6 and r["recon"]["navEqualsCashPlusPos"]
      and r["recon"]["cashNonNegative"] and r["recon"]["nDays"] == len(r["nav"]),
      "days=%d maxResid=%.6f minCash=%.2f" % (len(r["nav"]), r["recon"]["maxNavResidual"], min_cash))

# 期末 NAV = 最后一日现金 + 最后一日持仓市值
check("P1.4 期末 NAV 闭环：nav[-1] = finalCash + finalPosValue",
      near(r["nav"][-1], r["recon"]["finalCash"] + r["recon"]["finalPosValue"], 0.01)
      and near(r["recon"]["finalNav"], r["nav"][-1], 0.01),
      "nav=%.2f cash=%.2f pos=%.2f" % (r["nav"][-1], r["recon"]["finalCash"], r["recon"]["finalPosValue"]))

# 六项成交率分母明细：numerator / denominator / denominator_definition / excluded_count
d = s["fillRateDetails"]
check("P1.5 六项成交率均给出 numerator / denominator / denominator_definition / excluded_count",
      all(all(k in d[m] for k in ("numerator", "denominator", "denominator_definition", "excluded_count"))
          for m in ("buy_order_fill_rate", "buy_amount_fill_rate", "sell_order_fill_rate",
                    "sell_amount_fill_rate", "full_exit_rate", "unresolved_exit_rate"))
      and all(abs(d[m]["pct"] - s[m]) < 0.011 for m in d)
      and d["unresolved_exit_rate"]["excluded_count"] == s["statusCounts"]["data_end_open"]
      and d["full_exit_rate"]["excluded_count"] == s["statusCounts"]["unresolved_exit"] + s["statusCounts"]["data_end_open"],
      {m: "%s/%s excl=%s" % (d[m]["numerator"], d[m]["denominator"], d[m]["excluded_count"]) for m in d})

# =====================================================================
# v95.2.1 P1 金额加权分配完成率（分子分母可追溯、与信号覆盖率并列）
# =====================================================================
# 1 满额分配
op, raw, am = make()
r = run(op, raw, am, w=5, entries=[(1, IDX1)], fund=FUND)
s = E.summarize_orders(r)
check("P1.6 分配完成率（满额）：intended=actual=500000，shortfall=0，rate=1.0 / pct=100%",
      near(r["agg"]["intended_allocation_total"], 200000.0)
      and near(r["agg"]["actual_allocation_total"], 200000.0)
      and near(r["agg"]["allocation_shortfall"], 0.0)
      and near(s["intended_allocation_total"], 200000.0) and near(s["actual_allocation_total"], 200000.0)
      and near(s["allocation_completion_rate"], 1.0, 1e-6) and near(s["allocation_completion_pct"], 100.0)
      and near(s["allocation_shortfall"], 0.0) and near(s["signal_execution_coverage"], 100.0),
      "intended=%.2f actual=%.2f rate=%.6f" % (s["intended_allocation_total"], s["actual_allocation_total"],
                                                s["allocation_completion_rate"]))

# 2 100% 信号覆盖但分配额不足（按金额加权，非批次百分比简单平均）
# 第 1 日按 10 元建仓 500000 股数 50000；第 2 日起价格升至 11 元使 NAV 上升，
# 第 3 日计划分配额 E_prev/2 高于剩余现金 250000 → 部分现金受限
op, raw, am = make()
raw[0, 2:] = 11.0
op[0, 2:] = 11.0
r = run(op, raw, am, w=2, entries=[(1, IDX1), (2, IDX1), (3, IDX1)], fund=FUND)
s = E.summarize_orders(r)
intended_t = s["intended_allocation_total"]
actual_t = s["actual_allocation_total"]
check("P1.7 分配完成率（部分现金受限）：信号覆盖 100% 但分配完成率 <100%，金额加权且 shortfall 可追溯",
      s["signal_execution_coverage"] == 100.0 and s["capital_blocked_signal_count"] == 0
      and s["cash_capped_batch_count"] == 1
      and intended_t > actual_t > 0
      and near(s["allocation_shortfall"], intended_t - actual_t, 0.02)
      and near(s["allocation_completion_rate"], actual_t / intended_t, 1e-6)
      and near(s["allocation_completion_pct"], round(100.0 * actual_t / intended_t, 2))
      and 0.6 < s["allocation_completion_rate"] < 0.8
      and actual_t < s["amounts"]["target_amount"] + 1e-6,
      "intended=%.2f actual=%.2f shortfall=%.2f rate=%.6f pct=%.2f%%" % (
          intended_t, actual_t, s["allocation_shortfall"], s["allocation_completion_rate"],
          s["allocation_completion_pct"]))

# 3 完全资金受限批次计入分母（不得从分母剔除）
op, raw, am = make()
r = run(op, raw, am, w=1, entries=[(1, IDX1), (2, IDX1)], fund=FUND)
s = E.summarize_orders(r)
check("P1.8 分配完成率（含 capital_blocked 批次）：完全受限批次的计划分配额计入分母，shortfall 与之相符",
      s["capital_blocked_signal_count"] == 1 and s["cash_capped_batch_count"] == 0
      and s["allocation_completion_rate"] < 0.6
      and near(s["intended_allocation_total"], 2 * FUND, 1000.0)
      and near(s["actual_allocation_total"], FUND, 1.0)
      and near(s["allocation_shortfall"], s["intended_allocation_total"] - s["actual_allocation_total"], 0.02)
      and near(s["capital_blocked_allocation"], FUND, 1.0),
      "intended=%.2f actual=%.2f rate=%.6f" % (s["intended_allocation_total"], s["actual_allocation_total"],
                                                s["allocation_completion_rate"]))

print("\nV95.2.1 ORDER TESTS: %d PASS / %d FAIL" % (len(PASS), len(FAIL)))
if FAIL:
    for n, dd in FAIL:
        print("  FAILED:", n, dd)
    sys.exit(1)
