# -*- coding: utf-8 -*-
"""v95.1 P0-3：逐笔订单状态机确定性测试（合成数据，不依赖真实市场缓存）。

覆盖 10 个场景：正常买卖 / 买卖双边部分成交 / 涨停无法买入 / 跌停连续无法卖出 /
跌停打开恢复卖出 / 停牌后复牌 / 连续停牌超过延迟窗口 / 数据末端未解决 /
部分卖出后剩余股数继续挂单 / T+1 与退出日边界（含现金时点无前视）。
每个场景校验实际股数、现金、持仓市值、订单状态与 NAV。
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
LIM = np.array([0.10])
IDX = np.array([0])


def run(op, raw, am, w=5, entries=None, fees=False, limits=False, liq=False, fund=FUND, **kw):
    if entries is None:
        entries = [(1, IDX)]
    return E.simulate_orders(op, raw, am, LIM, entries, w, fees=fees, limits=limits, liq=liq,
                             fund=fund, collect_orders=True, **kw)


# ---------------- 场景 1：正常买入、正常卖出 ----------------
op, raw, am = make()
raw[0, 6:] = 11.0
r = run(op, raw, am, fees=False, limits=False, liq=False)
o = r["orders"][0]
alloc1 = FUND / 5.0
sh1 = 20000
check("1 正常买入：目标=整手满额，成交股数/金额/现金正确",
      o["status"] == "filled" and o["filled_buy_shares"] == sh1 and o["target_shares"] == sh1
      and near(o["buy_amount"], alloc1) and near(o["buy_price"], 10.0)
      and near(r["dayNav"][1], FUND - alloc1 + sh1 * 10.0),
      "shares=%s buy=%.2f nav@1=%.2f" % (o["filled_buy_shares"], o["buy_amount"], r["dayNav"][1]))
check("1 正常卖出：第 je+w=6 日按收盘价卖出全部，NAV/收益闭环",
      o["filled_sell_shares"] == sh1 and o["remaining_shares"] == 0 and o["exitDay"] == 6
      and near(o["sell_amount"], sh1 * 11.0) and near(r["dayNav"][6], FUND - alloc1 + sh1 * 11.0)
      and near(r["totalRetPct"], 2.0) and r["tPlus1Violations"] == 0,
      "sell=%.2f exit=%s nav@6=%.2f total=%.2f%%" % (o["sell_amount"], o["exitDay"], r["dayNav"][6], r["totalRetPct"]))

# ---------------- 场景 2：买入部分成交、卖出部分成交 ----------------
op, raw, am = make()
raw[0, 6:] = 11.0
am[0, 1] = 5e6          # 买入日成交额 500 万 → 1% = 5 万
am[0, 6] = 300000.0     # 卖出日 6 成交额 30 万 → 1% = 3000 元
am[0, 7:] = 1e9
r = run(op, raw, am, fees=True, limits=False, liq=True)
o = r["orders"][0]
tgt = (FUND / 5.0) / (1.0 + E.BASE_COST)
cap_buy = E.PARTICIPATION * 5e6
imp_b = E.IMPACT_COEF * np.sqrt(cap_buy / 5e6 / E.PARTICIPATION)
px_b = 10.0 * (1.0 + imp_b)
exp_sh = int(np.floor(cap_buy / (px_b * E.LOT) + 1e-9)) * E.LOT
check("2 买入部分成交：受买入日 1% 成交额上限截断，剩余分配额退回现金",
      o["status"] == "partial" and o["filled_buy_shares"] == exp_sh and o["filled_buy_shares"] < o["target_shares"]
      and near(o["buy_amount"], exp_sh * px_b, 0.05) and near(o["buy_fill_ratio"], o["buy_amount"] / tgt, 1e-4)
      and near(o["buy_fee"], o["buy_amount"] * E.BASE_COST, 0.01)
      and near(r["dayNav"][1], FUND - o["buy_amount"] - o["buy_fee"] + o["filled_buy_shares"] * 10.0, 1.0),
      "shares=%d exp=%d ratio=%.4f" % (o["filled_buy_shares"], exp_sh, o["buy_fill_ratio"]))
check("2 卖出部分成交：第 6 日只卖掉可卖部分，第 7 日续卖完毕（不得当成一次平仓）",
      o["n_sell_days"] == 2 and o["sell_days"][0]["day"] == 6 and o["sell_days"][0]["shares"] == 200
      and o["sell_days"][0]["shares"] < o["filled_buy_shares"]
      and o["sell_days"][1]["shares"] == o["filled_buy_shares"] - 200
      and o["filled_sell_shares"] == o["filled_buy_shares"] and o["remaining_shares"] == 0
      and o["exitDay"] == 7 and near(o["sell_fill_ratio"], 1.0),
      "sell_days=%s exit=%s" % ([(x["day"], x["shares"]) for x in o["sell_days"]], o["exitDay"]))
check("2 卖出现金逐笔闭环：卖出金额=各日成交额之和，NAV=现金",
      near(o["sell_amount"], sum(x["amount"] for x in o["sell_days"]), 0.05)
      and near(r["dayNav"][7], r["nav"][-1], 0.02),
      "sell=%.2f nav=%s" % (o["sell_amount"], r["nav"][-1]))

# ---------------- 场景 3：买入遇涨停无法成交 ----------------
op, raw, am = make()
op[0, 1] = 11.0        # 前收 10 → 涨停价 11.0，开盘即涨停
r = run(op, raw, am, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("3 涨停开盘不可买：0 股成交、状态 unfilled_buy、现金未动用",
      o["status"] == "unfilled_buy" and o["filled_buy_shares"] == 0 and o["sell_amount"] == 0
      and o["buy_blocked"] == "limit_up_open" and near(r["dayNav"][1], FUND, 0.01)
      and near(r["totalRetPct"], 0.0, 1e-6),
      "blocked=%s nav=%.2f" % (o["buy_blocked"], r["dayNav"][1]))

# ---------------- 场景 4：卖出遇跌停连续无法成交 → UNRESOLVED_EXIT ----------------
op, raw, am = make()
for j, p in zip(range(6, 12), (9.0, 8.1, 7.29, 6.56, 5.9, 5.31)):
    raw[0, j] = p
raw[0, 12:] = 5.31
r = run(op, raw, am, fees=True, limits=True, liq=False)
o = r["orders"][0]
sh_b = o["filled_buy_shares"]
check("4 连续跌停卖不出：延迟窗口内 0 股成交，剩余股数进入 UNRESOLVED_EXIT",
      o["status"] == "unresolved_exit" and o["filled_sell_shares"] == 0 and o["n_sell_days"] == 0
      and o["remaining_shares"] == sh_b and o["unresolved_shares"] == sh_b and o["exitDay"] is None
      and o["sell_fill_ratio"] == 0.0,
      "shares=%d remaining=%d status=%s" % (sh_b, o["remaining_shares"], o["status"]))
check("4 未解决持仓不虚构卖出价：按未复权收盘盯市，市值=股数×期末价，NAV=现金+市值",
      near(o["unresolved_market_value"], sh_b * 5.31, 0.05)
      and near(r["dayNav"][19], (FUND - o["buy_amount"] - r["orders"][0].get("buy_fee", 0.0)) + sh_b * 5.31, 1.0)
      and r["unresolvedDaysList"] == [19 - 6],
      "mv=%.2f nav19=%.2f" % (o["unresolved_market_value"], r["dayNav"][19]))
check("4 跌停日线为保守代理：窗口最后一日（je+w+5=11）仍无法卖出才转未解决",
      r["orders"][0]["sell_days"] == [] and r["agg"]["unresolved_exit_cnt"] == 1,
      "unresolved_cnt=%d" % r["agg"]["unresolved_exit_cnt"])

# ---------------- 场景 5：跌停打开后恢复卖出 ----------------
op, raw, am = make()
raw[0, 6] = 9.0        # 第 6 日跌停
raw[0, 7:] = 9.5       # 第 7 日打开（前收 9.0 → 跌停价 8.1，9.5 可卖）
r = run(op, raw, am, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("5 跌停打开后恢复成交：第 7 日一次性卖出全部（延迟 1 日）",
      o["status"] == "filled" and o["n_sell_days"] == 1 and o["sell_days"][0]["day"] == 7
      and near(o["sell_days"][0]["price"], 9.5) and o["filled_sell_shares"] == o["filled_buy_shares"]
      and o["remaining_shares"] == 0 and o["exitDay"] == 7 and r["tPlus1Violations"] == 0,
      "sell_day=%s price=%.2f exit=%s" % ([x["day"] for x in o["sell_days"]], o["sell_days"][0]["price"], o["exitDay"]))

# ---------------- 场景 6：停牌后复牌 ----------------
op, raw, am = make()
raw[0, 6] = np.nan
op[0, 6] = np.nan
am[0, 6] = np.nan
raw[0, 7:] = 11.0
r = run(op, raw, am, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("6 停牌日不可卖、按最近收盘盯市；复牌日按 11 元卖出",
      o["status"] == "filled" and o["n_sell_days"] == 1 and o["sell_days"][0]["day"] == 7
      and near(o["sell_days"][0]["price"], 11.0) and o["remaining_shares"] == 0,
      "sell_day=%s" % [x["day"] for x in o["sell_days"]])
# 精确校验停牌日 NAV：现金=买入后余额，持仓按 ffill 10 元
buy_total = o["buy_amount"]
fee_buy = round(buy_total * E.BASE_COST, 2) if False else buy_total * E.BASE_COST
check("6 停牌日 NAV = 买入后现金 + 股数×最近有效收盘（前向填充）",
      near(r["dayNav"][6], FUND - (buy_total + buy_total * E.BASE_COST) + o["filled_buy_shares"] * 10.0, 1.0),
      "nav@6=%.2f" % r["dayNav"][6])

# ---------------- 场景 7：连续停牌超过延迟窗口 ----------------
op, raw, am = make()
for j in range(6, 12):
    raw[0, j] = np.nan
    op[0, j] = np.nan
    am[0, j] = np.nan
raw[0, 12:] = 10.0
r = run(op, raw, am, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("7 连续停牌超过延迟窗口：0 股卖出 → UNRESOLVED_EXIT，期末按复牌价盯市",
      o["status"] == "unresolved_exit" and o["filled_sell_shares"] == 0 and o["n_sell_days"] == 0
      and o["unresolved_shares"] == o["filled_buy_shares"]
      and near(o["unresolved_market_value"], o["filled_buy_shares"] * 10.0, 0.05)
      and o["exitDay"] is None,
      "unres_shares=%d mv=%.2f" % (o["unresolved_shares"], o["unresolved_market_value"]))

# ---------------- 场景 8：数据集结束仍未解决 ----------------
op, raw, am = make(T=10)
for j in range(6, 10):
    raw[0, j] = np.nan
    op[0, j] = np.nan
    am[0, j] = np.nan
r = run(op, raw, am, fees=True, limits=True, liq=False)
o = r["orders"][0]
check("8 数据末端窗口未走完仍持股：v95.2 标记 DATA_END_OPEN（pending_exit）并按期末盯市，不虚构平仓",
      o["status"] == "data_end_open" and o["open_phase"] == "pending_exit"
      and o["exitDay"] is None and o["remaining_shares"] == o["filled_buy_shares"]
      and o["unresolved_shares"] == 0 and o["data_end_open_shares"] == o["filled_buy_shares"]
      and near(o["data_end_open_market_value"], o["filled_buy_shares"] * 10.0, 0.05)
      and r["unresolvedDaysList"] == [] and r["dataEndOpenDaysList"] == [9 - 6]
      and near(r["nav"][-1], FUND - o["buy_amount"] - o["buy_amount"] * E.BASE_COST
               + o["filled_buy_shares"] * 10.0, 1.0),
      "status=%s/%s mv=%.2f nav_end=%.2f" % (o["status"], o["open_phase"], o["data_end_open_market_value"], r["nav"][-1]))

# ---------------- 场景 9：部分卖出后剩余股数继续挂单 ----------------
op, raw, am = make()
am[0, 6] = 400000.0     # cap 4000 元 → 约 400 股
am[0, 7] = 800000.0     # cap 8000 元 → 约 800 股
am[0, 8:] = 1e9
r = run(op, raw, am, fees=True, limits=False, liq=True)
o = r["orders"][0]
sdays = [(x["day"], x["shares"]) for x in o["sell_days"]]
check("9 剩余股数逐日续挂：第 6/7/8 日分别卖出 400/800/剩余，跨 3 个卖出日",
      o["n_sell_days"] == 3 and sdays[0] == (6, 400) and sdays[1] == (7, 800)
      and sdays[2][0] == 8 and sdays[2][1] == o["filled_buy_shares"] - 1200
      and o["status"] == "filled" and o["remaining_shares"] == 0 and o["exitDay"] == 8,
      "sell_days=%s exit=%s status=%s" % (sdays, o["exitDay"], o["status"]))
cum = np.cumsum([s for _, s in sdays])
check("9 每日卖出股数不超过当日 1% 成交额可卖上限，累计卖出=买入股数",
      all(s <= 400 for _, s in sdays[:1]) and all(s <= 800 for _, s in sdays[1:2])
      and int(cum[-1]) == o["filled_buy_shares"] and o["remaining_shares"] == 0,
      "cum=%s" % cum.tolist())

# ---------------- 场景 10：T+1 与退出日边界（含现金时点无前视） ----------------
op, raw, am = make()
r = run(op, raw, am, w=5, fees=False, limits=False, liq=False)
o = r["orders"][0]
check("10 退出日边界：资金无前视",
      o["exitDay"] == 1 + 5 and o["holdingDays"] == 5 and o["tPlus1Ok"] and r["tPlus1Violations"] == 0
      and all(x["day"] >= o["exitStartDay"] for x in o["sell_days"]),
      "je=1 exit=%s exitStart=%s" % (o["exitDay"], o["exitStartDay"]))
op, raw, am = make()
r2 = run(op, raw, am, w=1, entries=[(1, IDX), (2, IDX)], fees=False, limits=False, liq=False)
check("10 现金时点无前视：w=1 满仓后次日开盘无可用现金（不用当日收盘卖出所得），第 2 日批次不生成订单",
      len(r2["cohorts"]) == 1 and len(r2["orders"]) == 1
      and r2["orders"][0]["exitDay"] == 2 and r2["orders"][0]["tPlus1Ok"]
      and r2["tPlus1Violations"] == 0,
      "cohorts=%d exits=%s" % (len(r2["cohorts"]), [x["exitDay"] for x in r2["orders"]]))

print("\nORDER TESTS: %d PASS / %d FAIL" % (len(PASS), len(FAIL)))
if FAIL:
    for n, d in FAIL:
        print("  FAILED:", n, d)
    sys.exit(1)
