# -*- coding: utf-8 -*-
"""v95 自动化验收：真实成交价 / PIT 与对账 / Bootstrap 原始样本 / 复权分层 / 报告一致性。
所有断言打印实际值；回归 v93/v94 核心项。
"""
import io
import json
import re
import sys
import numpy as np

RADAR = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar"
DATA = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar_data.js"
V2 = r"C:\Users\Jerry\WorkBuddy\2026-12-24-19-15-46\radar_v2"
HTML = V2 + r"\index_v90.html"
PDF = V2 + r"\A股量化择时雷达监控_2026-12-25_v90.pdf"
BUNDLE = V2 + r"\upload_bundle"
AUDIT = RADAR + r"\v95_audit_report.json"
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

# ---------- 版本 ----------
vi = V["versionInfo"]
check("版本 v95 / v90(7) / v95.1",
      vi["programVersion"] == "v95" and vi["reportVersion"] == "v90(7)"
      and vi["metricSpecVersion"] == "v95.1" and "版本与口径（v95 P1-4）" in html,
      "%s / %s / %s" % (vi["programVersion"], vi["reportVersion"], vi["metricSpecVersion"]))
check("五个时间字段 ISO8601 Asia/Shanghai",
      vi["timezone"] == "Asia/Shanghai"
      and all(re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$", vi[k])
              for k in ("market_last_update_at", "report_generated_at", "summary_exported_at"))
      and vi["data_as_of"] == d["as_of"],
      str({k: vi[k] for k in ("data_as_of", "market_last_update_at", "report_generated_at")}))

# ---------- P0-2 PIT + P1-2 对账 ----------
pit = audit["pit"]
daily = pit["daily"]
req = {"date", "universe_total", "universe_traded", "universe_live", "universe_eligible_250d",
       "universe_eligible_250d_cumulative", "excluded_not_yet_listed",
       "excluded_suspended_or_missing", "excluded_warmup_lt_250d"}
check("PIT 384日逐日审计字段齐全", len(daily) == 384 and all(req <= set(x) for x in daily),
      "days=%d first=%s last=%s" % (len(daily), daily[0]["date"], daily[-1]["date"]))
check("PIT 三互斥类之和 = universe_total",
      all(x["universe_total"] == x["excluded_not_yet_listed"] + x["excluded_suspended_or_missing"]
          + x["universe_traded"] for x in daily))
check("PIT traded = eligible(滚动250) + warmup",
      all(x["universe_traded"] == x["universe_eligible_250d"] + x["excluded_warmup_lt_250d"] for x in daily))
check("PIT 20个抽查日", len(pit["checkpoints"]) == 20 and pit["checkpoint_count"] == 20)
check("PIT 仍标记 SURVIVORSHIP_BIAS_NOT_RESOLVED",
      pit["status"] == "SURVIVORSHIP_BIAS_NOT_RESOLVED"
      and "SURVIVORSHIP_BIAS_NOT_RESOLVED" in V["dataIntegrity"]["flags"]
      and "SURVIVORSHIP_BIAS_NOT_RESOLVED" in html)
check("PIT 数据源研究/候选源已披露",
      len(pit["source_research"]["candidate_sources"]) >= 3 and pit["source_research"]["next_step"],
      str([x["source"] for x in pit["source_research"]["candidate_sources"]]))
rec = audit["reconciliation"]
c = rec["counts"]
check("MA250/PIT 逐股对账恒等式",
      c["ma250_valid"] == c["both_valid"] + c["ma250_valid_pit_invalid"]
      and c["pit_valid"] == c["both_valid"] + c["ma250_invalid_pit_valid"]
      and c["universe_total"] == c["both_valid"] + c["ma250_valid_pit_invalid"]
      + c["ma250_invalid_pit_valid"] + c["both_invalid"]
      and all(rec["identity_checks"].values()),
      json.dumps(c, ensure_ascii=False))
check("对账结果 4717 / 3514 / 1203 且 3822-3514=308",
      c["ma250_valid"] == 4717 and c["pit_valid"] == 3514 and c["pit_cum_valid"] == 3822
      and c["ma250_valid_pit_invalid"] == 1203 and c["pit_cum_valid"] - c["pit_valid"] == 308
      and rec["ma250_only_breakdown"]["no_amount_or_suspended"] == 1203,
      "ma250=%d pit=%d cum=%d gap=%d" % (c["ma250_valid"], c["pit_valid"], c["pit_cum_valid"],
                                        c["pit_cum_valid"] - c["pit_valid"]))
check("对账解释与对账表进入 HTML",
      "v95ReconTbl" in html and "MA250 与 PIT 有效样本逐股对账" in html
      and "v95 P0-2" in html and "v95 P1-2" in html)

# ---------- P1-3 复权分层 ----------
adj = audit["adjustment"]
check("复权样本按板块×幅度分层（36只，三档各12，四板块各9）",
      adj["sample_stocks"] == 36 and len(adj["samples"]) == 36
      and adj["samples_by_severity"] == {"small": 12, "medium": 12, "large": 12}
      and all(v == 9 for v in adj["samples_by_board"].values()),
      "%s | %s" % (adj["samples_by_severity"], adj["samples_by_board"]))
check("复权样本含 qfq/raw 的 MA、HHV250、RS126 对比",
      all(all(k in s["qfq"] and k in s["raw"] for k in ("ma20", "ma250", "hhv250", "r126_pct", "ret20_pct"))
          for s in adj["samples"]))
diff126 = adj["cross_section_return_diff_pct"]["ret126"]
check("全样本 ret126 差异分布（mean/median/p90/p95/max）",
      all(k in diff126 for k in ("n", "mean", "median", "p90", "p95", "max"))
      and diff126["n"] > 4000 and diff126["max"] > 40,
      json.dumps(diff126, ensure_ascii=False))
check("复权口径披露：qfq 代理总收益、成交未复权",
      "未复权" in adj["price_roles_in_source"]["execution_price"]
      and "未接入" in adj["price_roles_in_source"]["total_return_price"]
      and "CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED" in V["dataIntegrity"]["flags"])

# ---------- P0-1 真实成交价 / 未解决退出 ----------
ec = V["executionConstraints"]
SC = ("ideal", "with_fees", "limit_suspension", "liquidity_impact", "full_realistic")
check("五档情景 × 三持有期齐全",
      ec["available"] and set(ec["holds"]) == {"5", "20", "60"}
      and all(set(v) == set(SC) for v in ec["holds"].values()))
check("成交价明确为未复权（买入 open_raw / 卖出 raw_close）",
      "未复权" in ec["assumptions"]["executionPrice"]
      and "raw_close" in ec["assumptions"]["executionPrice"]
      and "未复权" in ec["priceRoles"]["execution_price"]
      and "qfq 仅用于信号" in ec["assumptions"]["executionPrice"])
check("跌停不再强制平仓，UNRESOLVED_EXIT 显式披露",
      "UNRESOLVED_EXIT" in ec["assumptions"]["limitDownSell"]
      and "不虚构卖出价" in ec["assumptions"]["unresolvedExit"]
      and "强制平仓" not in ec["assumptions"]["limitDownSell"])
check("T+1 逐笔无违规", all(v[s]["tPlus1Violations"] == 0 for v in ec["holds"].values() for s in SC),
      str({w: {s: v[s]["tPlus1Violations"] for s in SC} for w, v in ec["holds"].items()}))
check("四状态互斥，计数之和 = targets",
      all(v[s]["statusCounts"]["filled"] + v[s]["statusCounts"]["partial"]
          + v[s]["statusCounts"]["unfilled_buy"] + v[s]["statusCounts"]["unresolved_exit"]
          == v[s]["statusCounts"]["targets"]
          for v in ec["holds"].values() for s in SC),
      str(ec["holds"]["20"]["full_realistic"]["statusCounts"]))
check("20日全约束存在 UNRESOLVED_EXIT 且记录持续天数/市值",
      ec["holds"]["20"]["full_realistic"]["unresolvedExitCount"] > 0
      and ec["holds"]["20"]["full_realistic"]["unresolvedAvgDays"] > 0
      and ec["holds"]["20"]["full_realistic"]["unresolvedValuePct"] > 0,
      str({k: ec["holds"]["20"]["full_realistic"][k] for k in
           ("unresolvedExitCount", "unresolvedAvgDays", "unresolvedValuePct")}))
check("逐日盯市 MDD 位于合理区间（未再出现 -99% 累乘错误）",
      all(-70 < v[s]["mddPct"] <= 0 for v in ec["holds"].values() for s in SC),
      {w: {s: v[s]["mddPct"] for s in ("ideal", "full_realistic")} for w, v in ec["holds"].items()})
check("成交率/未成交率互补",
      all(abs(v[s]["fillRatePct"] + v[s]["unfilledRatePct"] - 100) < 0.02
          for v in ec["holds"].values() for s in SC))
check("PDF 展示成交约束表（15行）", "v94ExecutionRows" in io.open(
    V2 + r"\pdf_src\to_pdf_v90.js", encoding="utf-8").read())

# ---------- P1-1 Bootstrap 原始样本 ----------
sa = V["leader"]["strongPortfolio"]["sampleAudit"]
check("独立组合逐笔样本数 = effectiveClusterN（7/6/2）",
      all(len(sa[w]["independentSamples"]) == sa[w]["effectiveClusterN"]
          and sa[w]["effectiveClusterN"] == {"5": 7, "20": 6, "60": 2}[w]
          for w in ("5", "20", "60")),
      {w: sa[w]["effectiveClusterN"] for w in sa})
check("逐笔样本含起止日期/收益/Regime",
      all(all(k in x for k in ("index", "entryDate", "exitDate", "retPct", "regime"))
          for w in sa for x in sa[w]["independentSamples"]))
check("披露 min/max/std 与原始收益数组",
      all(sa[w]["independentMin"] is not None and sa[w]["independentMax"] is not None
          and sa[w]["independentStd"] is not None
          and len(sa[w]["bootstrapAudit"]["originalIndependentReturnsPct"]) == sa[w]["effectiveClusterN"]
          for w in sa))
check("独立/滚动 Bootstrap 分离且 N≤10 标探索性",
      all(sa[w]["independentCi95"]["exploratory"] and sa[w]["bootstrapAudit"]["exploratory"]
          and sa[w]["independentCi95"]["samplingUnit"] != sa[w]["rollingClusterCi95"]["method"]
          for w in sa),
      {w: (sa[w]["independentCi95"]["ci95Low"], sa[w]["independentCi95"]["ci95High"]) for w in sa})
check("Walk-forward 样本外已输出",
      all(sa[w]["walkForward"]["testSignals"] > 0 and sa[w]["walkForward"]["testMeanPct"] is not None
          for w in sa),
      {w: sa[w]["walkForward"]["testSignals"] for w in sa})
pos = S.independent_sample_positions(100, 20)
check("高度重叠信号不虚增独立样本量", pos == [0, 20, 40, 60, 80], str(pos))

# ---------- P1-4 报告一致性 ----------
cons = json.load(io.open(BUNDLE + r"\v95_consistency_report.json", encoding="utf-8"))
check("交付包一致性校验全部通过", cons["allPass"] and cons["nPass"] == cons["nTotal"],
      "%d/%d" % (cons["nPass"], cons["nTotal"]))
readme = io.open(BUNDLE + r"\README.md", encoding="utf-8").read()
e20i = ec["holds"]["20"]["ideal"]
e20f = ec["holds"]["20"]["full_realistic"]
check("README 正确区分理想与全约束 MDD",
      ("NAV MDD %.2f%%" % e20f["mddPct"]) in readme
      and ("%.2f%%" % e20i["mddPct"]) in readme
      and "**NAV MDD %.2f%%**" % e20f["mddPct"] in readme,
      "ideal=%.2f%% full=%.2f%%" % (e20i["mddPct"], e20f["mddPct"]))
check("README 由 JSON 自动生成并含 v95 源码/审计清单",
      "v95_consistency_report.json" in readme and "source/" in readme
      and "自动生成" in readme and "4717" in readme.replace(",", ""))
check("PDF 含 v95 / MA250 对账 / 未解决退出 / 版本口径",
      all(x in "".join(__import__("pymupdf").open(PDF)[i].get_text() for i in range(len(__import__("pymupdf").open(PDF))))
          for x in ("程序版本 v95", "MA250 与 PIT", "未解决退出", "版本与口径（v95 P1-4）")))

# ---------- v93/v94 回归 ----------
ld = V["leader"]
check("回归：四象限数量与比例恒等式",
      ld["quadNMature"] + ld["quadNEarly"] == ld["quadNRsHigh"]
      and ld["quadNMature"] + ld["quadNSlow"] == ld["quadNSt2High"]
      and abs(ld["quadRsHigh"] - 100.0 * ld["quadNRsHigh"] / ld["quadNOk"]) < 0.01)
bt = V["riskSafetyCap"]["boundaryTests"]
check("回归：Risk Safety 边界测试全通过", bt["nCases"] == 7 and bt["allPass"])
fdr = V["divergenceReliability"]["fdr"]
check("回归：背离 FDR 17组 q≤0.05 为0", fdr["nTests"] == 17 and fdr["nSignificant"] == 0,
      str(fdr))
dc = V["thrust"]["decoupled"]
check("回归：Swing Timing 三模块解耦", set(dc.keys()) >= {"resonance", "swingRecovery", "confirmedThrust"})
check("回归：Chart.js 动画关闭", "Chart.defaults.animation = false" in html)

print("\nRESULT %d PASS / %d FAIL" % (len(PASS), len(FAIL)))
if FAIL:
    for n, dt in FAIL:
        print("  FAILED:", n, dt)
    sys.exit(1)
