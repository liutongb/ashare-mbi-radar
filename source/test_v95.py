# -*- coding: utf-8 -*-
"""v95.2.1 自动化验收：订单状态机边界（资金受限信号 / 复牌参考价 / DATA_END_OPEN 拆分 /
DATA_END_OPEN 天数口径修复 / 金额加权分配完成率）/
六项成交率分母明细 / 逐笔与逐日勾稽 / PIT 与有效价 / 日期驱动独立样本 / 复权随机样本 / 交付一致性。
所有断言打印实际值；回归 v93/v94/v95/v95.1 核心项。"""
import io
import json
import os
import re
import subprocess
import sys
import numpy as np

RADAR = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar"
DATA = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar_data.js"
V2 = r"C:\Users\Jerry\WorkBuddy\2026-12-24-19-15-46\radar_v2"
HTML = V2 + r"\index_v90.html"
BUNDLE = V2 + r"\upload_bundle"
AUDIT = RADAR + r"\v95_audit_report.json"
SAMPLES = RADAR + r"\v95_2_trade_samples.json"
sys.path.insert(0, RADAR)
import radar_v95_exec as E
import radar_v90_stats as S

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append((name, detail))
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail) if detail else ""))


d = json.loads(io.open(DATA, encoding="utf-8").read().split("window.RADAR_DATA = ", 1)[1].rstrip(";"))
h, V = d["hist"], d["v90"]
html = io.open(HTML, encoding="utf-8").read()
audit = json.load(io.open(AUDIT, encoding="utf-8"))
samples = json.load(io.open(SAMPLES, encoding="utf-8"))

# ---------- 版本 ----------
vi = V["versionInfo"]
check("版本 v95.2.1 / v90(9) / v95.3",
      vi["programVersion"] == "v95.2.1" and vi["reportVersion"] == "v90(9)"
      and vi["metricSpecVersion"] == "v95.3" and "版本与口径（v95.2.1）" in html,
      "%s / %s / %s" % (vi["programVersion"], vi["reportVersion"], vi["metricSpecVersion"]))
check("五个时间字段 ISO8601 Asia/Shanghai",
      vi["timezone"] == "Asia/Shanghai"
      and all(re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$", vi[k])
              for k in ("market_last_update_at", "report_generated_at", "summary_exported_at"))
      and vi["data_as_of"] == d["as_of"],
      str({k: vi[k] for k in ("data_as_of", "market_last_update_at", "report_generated_at")}))

# ---------- 确定性订单状态机测试（v95.1 回归 + v95.2 新增） ----------
for _fn, _tag, _cnt in (("test_v95_1_orders.py", "v95.1 回归 10 场景（18 断言）", 18),
                        ("test_v95_2_orders.py", "v95.2/v95.2.1 边界 31 断言（P0-1/P0-2/P0-3/P1 勾稽/天数口径/分配完成率）", 31)):
    _r = subprocess.run([sys.executable, os.path.join(RADAR, _fn)],
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    _out = _r.stdout.decode("utf-8", "replace")
    _last = _out.strip().splitlines()[-1] if _out.strip() else "no output"
    check("确定性订单状态机测试：" + _tag, _r.returncode == 0 and "0 FAIL" in _out and ("%d PASS" % _cnt) in _out, _last)

# ---------- 执行约束 ----------
ec = V["executionConstraints"]
SC = ("ideal", "with_fees", "limit_suspension", "liquidity_impact", "full_realistic")
M6 = ("buy_order_fill_rate", "buy_amount_fill_rate", "sell_order_fill_rate",
      "sell_amount_fill_rate", "full_exit_rate", "unresolved_exit_rate")
SK = ("filled", "partial", "unfilled_buy", "unresolved_exit", "data_end_open")
check("五档情景 × 三持有期齐全且为 v95.2.1 订单状态机",
      ec["available"] and set(ec["holds"]) == {"5", "20", "60"}
      and all(set(v) == set(SC) for v in ec["holds"].values())
      and ec.get("simulatorVersion") == "v95.2.1-order-state-machine")
check("六项成交率字段齐全且数值合法（0~100，含卖出端）",
      all(all(k in v[s] and 0 <= v[s][k] <= 100 for k in M6) for v in ec["holds"].values() for s in SC)
      and all("unfilledRatePct" not in v[s] for v in ec["holds"].values() for s in SC),
      {k: ec["holds"]["20"]["full_realistic"][k] for k in M6})
check("成交率口径定义与旧口径对照已披露",
      all(k in ec["metricDefinitions"] for k in M6 + ("legacyFillRatePct",))
      and ec["legacyComparison"]["rows"]["20"]["full_realistic"]["legacyFillRatePct"]
      == ec["holds"]["20"]["full_realistic"]["legacyFillRatePct"],
      ec["metricDefinitions"]["legacyFillRatePct"][:60])
check("买卖双边参与上限/逐日冲击/部分卖出续挂口径写入 assumptions",
      "1% 计算可卖股数" in ec["assumptions"]["sellConstraint"]
      and "部分卖出" in ec["assumptions"]["sellConstraint"] and "逐日重算" in ec["assumptions"]["sellConstraint"]
      and "买入端" in ec["assumptions"]["impactModel"] and "卖出端" in ec["assumptions"]["impactModel"]
      and ec["assumptions"]["participationCapSell"] == ec["assumptions"]["participationCap"] == 0.01
      and "推导的未复权 open" in ec["assumptions"]["executionPrice"]
      and "不是真实历史成交率" in ec["assumptions"]["sourceLimitation"],
      ec["assumptions"]["sellConstraint"][:50])
check("卖出端确实接通成交额约束（5日全约束存在卖出未完成订单）",
      ec["holds"]["5"]["full_realistic"]["sell_amount_fill_rate"] < 100.0
      and ec["holds"]["5"]["full_realistic"]["full_exit_rate"] < 100.0
      and "sell_amount_fill_rate" in ec["holds"]["60"]["full_realistic"],
      "5d sell_fill=%.2f full_exit=%.2f" % (ec["holds"]["5"]["full_realistic"]["sell_amount_fill_rate"],
                                             ec["holds"]["5"]["full_realistic"]["full_exit_rate"]))
check("T+1 逐笔无违规", all(v[s]["tPlus1Violations"] == 0 for v in ec["holds"].values() for s in SC),
      str({w: {s: v[s]["tPlus1Violations"] for s in SC} for w, v in ec["holds"].items()}))

# ---------- P0-1 资金受限信号 ----------
check("P0-1 信号守恒：所有情景 raw_signal_count = executable + capital_blocked = targets",
      all(v[s]["raw_signal_count"] == v[s]["executable_signal_count"] + v[s]["capital_blocked_signal_count"]
          and v[s]["raw_signal_count"] == v[s]["statusCounts"]["targets"]
          and v[s]["signal_execution_coverage"] >= 0
          for v in ec["holds"].values() for s in SC)
      and all(abs(v[s]["signal_execution_coverage"]
                  - 100.0 * v[s]["executable_signal_count"] / max(1, v[s]["raw_signal_count"])) < 0.02
              for v in ec["holds"].values() for s in SC),
      {w: {k: v["full_realistic"][k] for k in ("raw_signal_count", "executable_signal_count",
                                                "capital_blocked_signal_count", "signal_execution_coverage",
                                                "cash_capped_batch_count", "allocation_shortfall")}
       for w, v in ec["holds"].items()})
check("P0-1 资金受限口径写入 assumptions + 页面覆盖率/分配缩减字段",
      "capital_blocked" in ec["assumptions"]["capitalBlocked"]
      and "signal_execution_coverage" in ec["assumptions"]["capitalBlocked"]
      and "allocation_shortfall" in ec["assumptions"]["capitalBlocked"]
      and "signal_execution_coverage" in ec["metricDefinitions"]
      and "信号执行覆盖率" in html and "fillRateDetails" in html,
      ec["assumptions"]["capitalBlocked"][:60])
check("P0-1 样本文件含资金受限批次字段（raw/exec/blocked 逐笔可追溯）",
      "capitalBlockedBatches" in samples and isinstance(samples["capitalBlockedBatches"], list)
      and samples["scope"]["capital_blocked_batches"] == len(samples["capitalBlockedBatches"]),
      "blocked_batches=%d" % len(samples["capitalBlockedBatches"]))
check("P0-1 现金被部分占用时记录缩减批次与缩减额",
      all(v[s]["cash_capped_batch_count"] <= v[s]["raw_signal_batch_count"]
          and v[s]["allocation_shortfall"] >= 0 for v in ec["holds"].values() for s in SC)
      and ec["holds"]["5"]["full_realistic"]["cash_capped_batch_count"] > 0
      and ec["holds"]["5"]["full_realistic"]["allocation_shortfall"] > 0,
      "5d capped=%d shortfall=%.2f | 20d capped=%d shortfall=%.2f" % (
          ec["holds"]["5"]["full_realistic"]["cash_capped_batch_count"],
          ec["holds"]["5"]["full_realistic"]["allocation_shortfall"],
          ec["holds"]["20"]["full_realistic"]["cash_capped_batch_count"],
          ec["holds"]["20"]["full_realistic"]["allocation_shortfall"]))
check("v95.2.1 P1 金额加权分配完成率：分子分母可追溯、与信号覆盖率并列展示且定义明确",
      all(abs(v[s]["intended_allocation_total"] - v[s]["actual_allocation_total"] - v[s]["allocation_shortfall"]) < 0.05
          and abs(v[s]["allocation_completion_rate"]
                  - v[s]["actual_allocation_total"] / v[s]["intended_allocation_total"]) < 1e-6
          and abs(v[s]["allocation_completion_pct"]
                  - round(100.0 * v[s]["actual_allocation_total"] / v[s]["intended_allocation_total"], 2)) < 0.011
          for v in ec["holds"].values() for s in SC)
      and "金额加权" in ec["assumptions"]["allocationCompletion"]
      and "不等同于实际成交金额" in ec["assumptions"]["allocationCompletion"]
      and "分配完成率" in html and "信号执行覆盖率" in html
      and ec["holds"]["20"]["full_realistic"]["allocation_completion_pct"] < 100.0
      and ec["holds"]["5"]["full_realistic"]["allocation_completion_pct"] < ec["holds"]["20"]["full_realistic"]["allocation_completion_pct"],
      {w: {"cov": v["full_realistic"]["signal_execution_coverage"],
           "alloc_pct": v["full_realistic"]["allocation_completion_pct"],
           "shortfall": v["full_realistic"]["allocation_shortfall"]} for w, v in ec["holds"].items()})

# ---------- P0-2 涨跌停参考价 ----------
check("P0-2 参考价口径（prec / 最近有效未复权收盘 / 除权日 qfq×因子 / 不可用标记）写入 assumptions",
      "prec" in ec["assumptions"]["prevCloseReference"]
      and "前向填充" in ec["assumptions"]["prevCloseReference"]
      and "复权因子" in ec["assumptions"]["exRightsReference"]
      and "LIMIT_REFERENCE_UNAVAILABLE" in ec["assumptions"]["limitReferenceUnavailable"]
      and "不得静默放行" in ec["assumptions"]["limitReferenceUnavailable"]
      and all(k in ec["assumptions"]["limitReferenceUnavailable"] for k in ("prec", "raw_ffill", "qfq_adj"))
      and "limit_ref_unavailable_buy" in ec["holds"]["20"]["full_realistic"],
      ec["assumptions"]["limitReferenceUnavailable"][:70])
check("P0-2 涨跌停代理限制未被夸大（仍声明日线代理/非真实排队）",
      "代理" in ec["assumptions"]["limitDownSell"] and "非真实盘口排队" in ec["assumptions"]["limitDownSell"]
      and "未经真实公司行为数据验证" in ec["assumptions"]["exRightsReference"])

# ---------- P0-3 状态拆分 ----------
check("P0-3 五状态互斥，计数之和 = targets；未解决退出率仅含 unresolved_exit",
      all(sum(v[s]["statusCounts"][k] for k in SK) == v[s]["statusCounts"]["targets"]
          and abs(v[s]["unresolved_exit_rate"] - 100.0 * v[s]["statusCounts"]["unresolved_exit"]
                  / v[s]["statusCounts"]["targets"]) < 0.02
          for v in ec["holds"].values() for s in SC),
      str(ec["holds"]["20"]["full_realistic"]["statusCounts"]))
check("P0-3 DATA_END_OPEN 与 UNRESOLVED_EXIT 分开：pending/open 计数相加=末端持仓，市值/天数各自独立",
      all(v[s]["dataEndOpenCount"] == v[s]["statusCounts"]["data_end_open"]
          and v[s]["unresolvedExitCount"] == v[s]["statusCounts"]["unresolved_exit"]
          and v[s]["pending_exit_count"] + v[s]["open_position_count"] == v[s]["dataEndOpenCount"]
          for v in ec["holds"].values() for s in SC)
      and ec["holds"]["20"]["full_realistic"]["dataEndOpenCount"] > 0
      and ec["holds"]["20"]["full_realistic"]["unresolvedExitCount"] > 0
      and "DATA_END_OPEN" in ec["assumptions"]["dataEndOpen"]
      and "不虚构卖出价" in ec["assumptions"]["dataEndOpen"],
      {k: ec["holds"]["20"]["full_realistic"][k] for k in
       ("unresolvedExitCount", "unresolvedAvgDays", "unresolvedValuePct", "unresolved_exit_rate",
        "dataEndOpenCount", "dataEndOpenAvgDays", "dataEndOpenValuePct", "data_end_open_rate",
        "pending_exit_count", "open_position_count")})
check("v95.2.1 P0 DATA_END_OPEN 天数非负且按 OPEN_POSITION(末日-买入日)/PENDING_EXIT(末日-退出起点) 分列",
      all(min(v[s]["openPositionAvgDays"], v[s]["pendingExitAvgDays"], v[s]["dataEndOpenAvgDays"]) >= 0
          and "合并均值" in v[s]["dataEndOpenAvgDaysScope"]
          and "分母" in v[s]["dataEndOpenValuePctDenominator"]
          and v[s]["dataEndOpenMarketValuePctOfNav"] >= 0
          and v[s]["endingNav"] > 0 for v in ec["holds"].values() for s in SC)
      and "OPEN_POSITION 持续天数=数据末日-买入日" in ec["assumptions"]["dataEndOpenDays"]
      and "PENDING_EXIT 等待天数=数据末日-计划退出日" in ec["assumptions"]["dataEndOpenDays"]
      and (ec.get("orderReconciliation") or {}).get("violations", {}).get("negative_open_position_days") == 0
      and (ec.get("orderReconciliation") or {}).get("violations", {}).get("negative_pending_exit_days") == 0
      and (ec.get("orderReconciliation") or {}).get("violations", {}).get("negative_data_end_open_days") == 0
      and "openPositionAvgDays" in html and "pendingExitAvgDays" in html
      and "open_position 平均" in html and "pending_exit 平均" in html,
      {w: {"op": v["full_realistic"]["openPositionAvgDays"],
           "pe": v["full_realistic"]["pendingExitAvgDays"],
           "deo": v["full_realistic"]["dataEndOpenAvgDays"],
           "navPct": v["full_realistic"]["dataEndOpenMarketValuePctOfNav"]} for w, v in ec["holds"].items()})
check("P0-3 状态定义含 OPEN_POSITION/PENDING_EXIT/UNRESOLVED_EXIT/DATA_END_OPEN/FILLED/PARTIAL/UNFILLED_BUY",
      set(("OPEN_POSITION", "PENDING_EXIT", "UNRESOLVED_EXIT", "DATA_END_OPEN",
           "FILLED", "PARTIAL", "UNFILLED_BUY")) <= set(ec["statusDefinitions"].keys())
      and "DATA_END_OPEN" in html and "数据末端持仓率" in html)
check("20日全约束 UNRESOLVED_EXIT 非零且记录市值/持续天数",
      ec["holds"]["20"]["full_realistic"]["unresolvedExitCount"] > 0
      and ec["holds"]["20"]["full_realistic"]["unresolvedAvgDays"] > 0
      and ec["holds"]["20"]["full_realistic"]["unresolvedValuePct"] > 0,
      str({k: ec["holds"]["20"]["full_realistic"][k] for k in
           ("unresolvedExitCount", "unresolvedAvgDays", "unresolvedValuePct", "unresolved_exit_rate")}))
check("逐日盯市 MDD 位于合理区间（-70~0）",
      all(-70 < v[s]["mddPct"] <= 0 for v in ec["holds"].values() for s in SC),
      {w: {s: v[s]["mddPct"] for s in ("ideal", "full_realistic")} for w, v in ec["holds"].items()})
check("成交价明确为未复权（推导 open / raw_close）且跌停为代理口径",
      "未复权" in ec["assumptions"]["executionPrice"] and "raw_close" in ec["assumptions"]["executionPrice"]
      and "代理" in ec["assumptions"]["limitDownSell"]
      and "不虚构卖出价" in ec["assumptions"]["unresolvedExit"],
      ec["assumptions"]["limitDownSell"][:50])

# ---------- P1 分母明细 + 勾稽 ----------
fr = ec["holds"]["20"]["full_realistic"]
check("P1 六项成交率每项均给出 numerator/denominator/denominator_definition/excluded_count 且与百分比一致",
      all(all(k in fr["fillRateDetails"][m] for k in ("pct", "numerator", "denominator",
                                                      "denominator_definition", "excluded_count"))
          and abs(fr["fillRateDetails"][m]["pct"] - fr[m]) < 0.011 for m in M6)
      and fr["fillRateDetails"]["unresolved_exit_rate"]["excluded_count"] == fr["statusCounts"]["data_end_open"]
      and fr["fillRateDetails"]["full_exit_rate"]["excluded_count"]
      == fr["statusCounts"]["unresolved_exit"] + fr["statusCounts"]["data_end_open"],
      {m: "%s/%s excl=%s" % (fr["fillRateDetails"][m]["numerator"], fr["fillRateDetails"][m]["denominator"],
                             fr["fillRateDetails"][m]["excluded_count"]) for m in M6})
check("P1 逐日勾稽：NAV=现金+持仓、现金非负（全部情景与持有期）",
      all(v[s]["recon"]["navEqualsCashPlusPos"] and v[s]["recon"]["cashNonNegative"]
          and v[s]["recon"]["maxNavResidual"] < 1e-4 and v[s]["recon"]["minCash"] >= -1e-6
          for v in ec["holds"].values() for s in SC),
      {w: {k: v["full_realistic"]["recon"][k] for k in ("nDays", "maxNavResidual", "minCash",
                                                        "navEqualsCashPlusPos", "cashNonNegative")}
       for w, v in ec["holds"].items()})
orec = ec.get("orderReconciliation") or {}
check("P1 逐笔订单勾稽：股数/买入金额/卖出金额/未解决市值/末端持仓市值 违规全为 0",
      orec.get("allPass") is True and orec.get("orders_checked", 0) == samples["scope"]["total_orders"]
      and all(v == 0 for v in orec.get("violations", {}).values())
      and "navReconciliation" in orec
      and all(x["navEqualsCashPlusPos"] and x["cashNonNegative"] for x in orec["navReconciliation"].values()),
      "orders=%d violations=%s" % (orec.get("orders_checked"), orec.get("violations")))

# ---------- 逐笔样本 ----------
check("逐笔成交样本文件含买入/卖出/未解决退出/数据末端持仓样本与部分成交样本",
      len(samples["buySamples"]) > 0 and len(samples["sellSamples"]) > 0
      and len(samples["unresolvedSamples"]) > 0 and len(samples.get("dataEndOpenSamples", [])) > 0
      and any(x["status"] == "partial" for x in samples["buySamples"])
      and any(x["status"] == "unresolved_exit" for x in samples["unresolvedSamples"])
      and samples["scope"]["counts_by_status"]["partial"] > 0
      and sum(samples["scope"]["counts_by_status"].values()) == samples["scope"]["total_orders"]
      and samples["scope"]["sell_days_multi_count"] > 0,
      "orders=%d partial=%d multi_sell=%d unresolved=%d deo=%d" % (
          samples["scope"]["total_orders"], samples["scope"]["counts_by_status"]["partial"],
          samples["scope"]["sell_days_multi_count"], len(samples["unresolvedSamples"]),
          len(samples.get("dataEndOpenSamples", []))))
check("逐笔样本字段齐全（股数/金额/剩余/未解决与末端持仓市值/卖出日明细/期末盯市价）",
      all(all(k in x for k in ("target_shares", "filled_buy_shares", "remaining_shares", "filled_sell_shares",
                               "remaining_sell_shares", "buy_amount", "sell_amount", "buy_fill_ratio",
                               "sell_fill_ratio", "unresolved_shares", "unresolved_market_value",
                               "data_end_open_shares", "data_end_open_market_value", "open_phase",
                               "open_position_days", "pending_exit_days", "data_end_open_days",
                               "mark_price_end", "sell_days"))
          for x in (samples["buySamples"] + samples["sellSamples"] + samples["unresolvedSamples"]
                    + samples["dataEndOpenSamples"])))
check("逐笔样本内部勾稽：股数=买入-卖出，未解决/末端持仓股数与市值=剩余×期末价，卖出金额=各日之和",
      all(x["remaining_shares"] == x["filled_buy_shares"] - x["filled_sell_shares"]
          and x["remaining_shares"] >= 0
          and x["unresolved_shares"] == (x["remaining_shares"] if x["status"] == "unresolved_exit" else 0)
          and x["data_end_open_shares"] == (x["remaining_shares"] if x["status"] == "data_end_open" else 0)
          and abs(x["unresolved_market_value"] - x["unresolved_shares"] * x["mark_price_end"]) < 0.02
          and abs(x["data_end_open_market_value"] - x["data_end_open_shares"] * x["mark_price_end"]) < 0.02
          and abs(x["sell_amount"] - sum(y["amount"] for y in x["sell_days"])) < 0.02
          for x in (samples["buySamples"] + samples["sellSamples"] + samples["unresolvedSamples"]
                    + samples["dataEndOpenSamples"])))
check("逐笔样本状态与 open_phase 一致（unresolved 不混入 data_end_open）",
      all(x["status"] == "unresolved_exit" and x["open_phase"] is None for x in samples["unresolvedSamples"])
      and all(x["status"] == "data_end_open" and x["open_phase"] in ("open_position", "pending_exit")
              for x in samples["dataEndOpenSamples"])
      and all(x["status"] in ("filled", "partial", "unfilled_buy") for x in samples["buySamples"]),
      "deo_phases=%s" % sorted(set(x["open_phase"] for x in samples["dataEndOpenSamples"])))

# ---------- P1-1/P1-2 有效价与对账 ----------
vpa = audit["valid_price_audit"]
check("有效价格定义 isfinite&>0 且缓存非法价格分类完备",
      vpa["definition"].startswith("valid_price(x) := np.isfinite") and all(vpa["consistency_assertions"].values())
      and set(vpa["cache_counts"]["qfq_close"]) >= {"nan", "inf", "zero", "negative", "valid_positive"},
      json.dumps(vpa["cache_counts"]["qfq_close"], ensure_ascii=False))
check("五大模块有效价定义对齐声明齐全",
      len(vpa["modules"]) >= 5 and all(m["aligned"] for m in vpa["modules"].values()),
      list(vpa["modules"].keys()))
pit = audit["pit"]
daily = pit["daily"]
req = {"date", "universe_total", "universe_traded", "universe_live", "universe_eligible_250d",
       "universe_eligible_250d_cumulative", "excluded_not_yet_listed",
       "excluded_suspended_or_missing", "excluded_warmup_lt_250d"}
check("PIT 384日逐日审计字段齐全且恒等式成立",
      len(daily) == 384 and all(req <= set(x) for x in daily)
      and all(x["universe_total"] == x["excluded_not_yet_listed"] + x["excluded_suspended_or_missing"]
              + x["universe_traded"] for x in daily)
      and all(x["universe_traded"] == x["universe_eligible_250d"] + x["excluded_warmup_lt_250d"] for x in daily),
      "days=%d" % len(daily))
check("PIT 仍标记 SURVIVORSHIP_BIAS_NOT_RESOLVED 且不作完整历史 PIT 表述",
      pit["status"] == "SURVIVORSHIP_BIAS_NOT_RESOLVED" and "不等于完整历史 PIT Universe" in pit["summary"]["scope_warning"]
      and "SURVIVORSHIP_BIAS_NOT_RESOLVED" in V["dataIntegrity"]["flags"] and "SURVIVORSHIP_BIAS_NOT_RESOLVED" in html)
rec = audit["reconciliation"]
c = rec["counts"]
bk = rec["ma250_only_breakdown"]
check("MA250/PIT 对账恒等式与 1203 分解成立",
      all(rec["identity_checks"].values()) and rec["identity_checks"]["breakdown_sums_to_diff"]
      and c["ma250_valid"] == 4717 and c["pit_valid"] == 3514 and c["pit_cum_valid"] == 3822
      and c["ma250_valid_pit_invalid"] == 1203 and c["pit_cum_valid"] - c["pit_valid"] == 308
      and bk["turnover_missing_raw_present"] == 832 and bk["turnover_missing_raw_missing"] == 371
      and bk["turnover_zero"] == 0 and bk["invalid_price_or_bad_data"] == 0,
      "832? %d 371? %d" % (bk["turnover_missing_raw_present"], bk["turnover_missing_raw_missing"]))
check("1203 只差异逐股 CSV 清单齐全且分类计数一致",
      os.path.isfile(os.path.join(RADAR, "v95_1_pit_diff.csv"))
      and rec["diff_list_rows"] == 1203 and rec["diff_list_written"]
      and sum(rec["diff_by_board"].values()) == 1203,
      rec["diff_by_board"])

# ---------- P1-6 复权分层 ----------
adj = audit["adjustment"]
check("复权目的性样本 36 只（三档各12、四板块各9）",
      adj["sample_stocks"] == 36 and len(adj["samples"]) == 36
      and adj["samples_by_severity"] == {"small": 12, "medium": 12, "large": 12}
      and all(v == 9 for v in adj["samples_by_board"].values()),
      "%s | %s" % (adj["samples_by_severity"], adj["samples_by_board"]))
check("复权分层随机样本 36 只（固定种子 20261227，与目的性样本分开）",
      adj["random_seed"] == 20261227 and adj["random_sample_stocks"] == 36 and len(adj["random_samples"]) == 36
      and adj["random_samples_by_severity"] == {"small": 12, "medium": 12, "large": 12}
      and all(v == 9 for v in adj["random_samples_by_board"].values())
      and set(x["code"] for x in adj["random_samples"]) != set(x["code"] for x in adj["samples"]),
      "seed=%s n=%s missing=%s diff=%s" % (adj["random_seed"], adj["random_sample_stocks"],
                                           adj["random_sample_missing"], adj["random_sample_ret126_abs_diff"]))
check("复权审计声明代理性质（未经真实公司行为验证）",
      adj["company_action_verified"] is False and "未经真实公司行为数据" in adj["company_action_proxy_note"]
      and "随机" in adj["random_sample_method"] and "固定种子" in adj["random_sample_method"]
      and "复权事件类型未经真实公司行为数据" in adj["company_action_proxy_note"],
      adj["company_action_verified"])
diff126 = adj["cross_section_return_diff_pct"]["ret126"]
check("全样本 ret126 差异分布（mean/median/p90/p95/max）",
      all(k in diff126 for k in ("n", "mean", "median", "p90", "p95", "max")) and diff126["n"] > 4000,
      json.dumps(diff126, ensure_ascii=False))

# ---------- P1-4/P1-5 独立样本 ----------
sa = V["leader"]["strongPortfolio"]["sampleAudit"]
check("独立样本按日期驱动：N=7/6/2 且逐笔字段齐全",
      all(len(sa[w]["independentSamples"]) == sa[w]["effectiveClusterN"] == {"5": 7, "20": 6, "60": 2}[w]
          for w in ("5", "20", "60"))
      and all(all(k in x for k in ("signal_date", "entry_date", "exit_date", "return_pct", "regime",
                                   "holding_days", "overlap_check"))
              for w in sa for x in sa[w]["independentSamples"]),
      {w: sa[w]["effectiveClusterN"] for w in sa})
check("独立样本区间无重叠：overlap_check 全为 no_overlap 且 violations=0",
      all(sa[w]["overlapChecks"]["allNonOverlapping"] and sa[w]["overlapChecks"]["violations"] == 0
          and all(x["overlap_check"] == "no_overlap" for x in sa[w]["independentSamples"])
          for w in sa),
      {w: sa[w]["overlapChecks"]["violations"] for w in sa})
check("独立样本 entry_date 严格晚于上一笔 exit_date",
      all(all(sa[w]["independentSamples"][k + 1]["entryIdx"] > sa[w]["independentSamples"][k]["exitIdx"]
              for k in range(len(sa[w]["independentSamples"]) - 1)) for w in sa))
check("日期驱动选择函数单测：重叠区间被拒绝",
      S.independent_sample_positions_dated([0, 20], 20) == [0]
      and S.independent_sample_positions_dated([0, 21, 42], 20) == [0, 1, 2]
      and S.independent_sample_positions_dated([0, 20, 40], 5) == [0, 1, 2],
      str(S.independent_sample_positions_dated([0, 21, 42], 20)))
check("独立/滚动 Bootstrap 分离且 N≤10 标探索性",
      all(sa[w]["independentCi95"]["exploratory"] and sa[w]["bootstrapAudit"]["exploratory"]
          for w in sa),
      {w: (sa[w]["independentCi95"]["ci95Low"], sa[w]["independentCi95"]["ci95High"]) for w in sa})
check("已改称「时间顺序样本外观察」且显式标注非完整 Walk-forward",
      all(sa[w]["timeOrderedOos"]["label"] == "时间顺序样本外观察"
          and sa[w]["timeOrderedOos"]["isFullWalkForward"] is False
          and "walkForward" not in sa[w] for w in sa)
      and all(sa[w]["timeOrderedOos"]["testSignals"] > 0 for w in sa),
      {w: sa[w]["timeOrderedOos"]["label"] for w in sa})

# ---------- 交付一致性 ----------
cons = json.load(io.open(BUNDLE + r"\v95_2_consistency_report.json", encoding="utf-8"))
check("交付包一致性校验全部通过", cons["allPass"] and cons["nPass"] == cons["nTotal"] and cons["nTotal"] >= 20
      and cons["version"] == "v95.2.1",
      "%d/%d" % (cons["nPass"], cons["nTotal"]))
readme = io.open(BUNDLE + r"\README.md", encoding="utf-8").read()
mdtext = io.open(BUNDLE + r"\v95_2_report.md", encoding="utf-8").read()
check("README 由 JSON 自动生成且区分理想与全约束 MDD",
      "自动生成" in readme and ("**NAV MDD %.2f%%**" % ec["holds"]["20"]["full_realistic"]["mddPct"]) in readme
      and ("%.2f%%" % ec["holds"]["20"]["ideal"]["mddPct"]) in readme
      and "v95_1_pit_diff.csv" in readme and "source/" in readme
      and "信号执行覆盖率" in readme and "分配完成率" in readme and "DATA_END_OPEN" in readme
      and "open_position 平均" in readme and "全部非负" in readme
      and "LIMIT_REFERENCE_UNAVAILABLE" in readme,
      "ideal=%.2f%% full=%.2f%%" % (ec["holds"]["20"]["ideal"]["mddPct"], ec["holds"]["20"]["full_realistic"]["mddPct"]))
check("Markdown 全文自动生成且含六项成交率/分母明细/状态拆分/对账/独立样本",
      "v95.2.1 统计全文" in mdtext and "买入订单数量成交率" in mdtext and "未解决退出率" in mdtext
      and "分配完成率" in mdtext and "OPEN_POSITION = 数据末日 - 买入日" in mdtext
      and "分母定义" in mdtext and "DATA_END_OPEN" in mdtext and "LIMIT_REFERENCE_UNAVAILABLE" in mdtext
      and "832" in mdtext and "时间顺序样本外观察" in mdtext and "seed=20261227" in mdtext,
      "md_len=%d" % len(mdtext))
check("交付包源码清单含 v95.2.1 订单模拟器与两套订单单测",
      all(os.path.isfile(os.path.join(BUNDLE, "source", fn)) for fn in
          ("radar_v95_exec.py", "radar_v90_stats.py", "radar_ind_v2.py", "_v95_audit.py",
           "test_v95_1_orders.py", "test_v95_2_orders.py", "test_v95.py")),
      sorted(os.listdir(os.path.join(BUNDLE, "source"))))

# ---------- v93/v94/v95 回归 ----------
ld = V["leader"]
check("回归：四象限数量与比例恒等式",
      ld["quadNMature"] + ld["quadNEarly"] == ld["quadNRsHigh"]
      and ld["quadNMature"] + ld["quadNSlow"] == ld["quadNSt2High"]
      and abs(ld["quadRsHigh"] - 100.0 * ld["quadNRsHigh"] / ld["quadNOk"]) < 0.01)
bt = V["riskSafetyCap"]["boundaryTests"]
check("回归：Risk Safety 边界测试全通过", bt["nCases"] == 7 and bt["allPass"])
fdr = V["divergenceReliability"]["fdr"]
check("回归：背离 FDR 17组 q≤0.05 为0", fdr["nTests"] == 17 and fdr["nSignificant"] == 0)
dc = V["thrust"]["decoupled"]
check("回归：Swing Timing 三模块解耦", set(dc.keys()) >= {"resonance", "swingRecovery", "confirmedThrust"})
check("回归：Chart.js 动画关闭", "Chart.defaults.animation = false" in html)
check("回归：HTML 含 v95.2.1 新表字段与口径（六项成交率分母/覆盖率/分配完成率/状态拆分/参考价/重叠检查）",
      "买入订单数量成交率" in html and "overlap_check" in html and "时间顺序样本外观察" in html
      and "v95ReconTbl" in html and "数据末端持仓率" in html and "信号执行覆盖率" in html
      and "分配完成率" in html and "分母明细" in html and "LIMIT_REFERENCE_UNAVAILABLE" in html)

print("\nRESULT %d PASS / %d FAIL" % (len(PASS), len(FAIL)))
if FAIL:
    for n, dt in FAIL:
        print("  FAILED:", n, dt)
    sys.exit(1)
