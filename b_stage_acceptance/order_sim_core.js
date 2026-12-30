/* Radar v95 订单模拟隔离面板 · 只读判定与校验内核（浏览器 / Node 双用）
 * 原则：只使用 order_sim_data.json 中的真实落盘字段；缺失数据一律标注 NOT_AVAILABLE_IN_SOURCE，
 * 不插值、不推算、不把逐笔样本包装成全量订单。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.OS = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  var STATUS_LABEL = {
    filled: "完全成交",
    partial: "部分成交",
    unfilled_buy: "未成交买单",
    unresolved_exit: "未解决卖出",
    data_end_open: "数据末日仍持仓"
  };
  var BLOCK_TEXT = {
    below_one_lot: "分配股数不足 1 手（100 股），按整手约束不成交",
    no_valid_price: "开盘价无效或缺失，保守不成交",
    suspended_or_no_turnover: "停牌或无成交额，不可交易",
    limit_reference_unavailable: "涨跌停参考价缺失（LIMIT_REFERENCE_UNAVAILABLE），保守不成交",
    limit_up_open: "开盘涨停无法买入",
    no_cash_allocation: "无可用现金分配，未获得资金",
    "": "无买入阻断"
  };

  function money(x) {
    if (x === null || x === undefined || x === "" || !isFinite(Number(x))) return "--";
    var n = Number(x);
    return "¥" + n.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function pct(x, digits) {
    if (x === null || x === undefined || !isFinite(Number(x))) return "--";
    return Number(x).toFixed(digits === undefined ? 2 : digits) + "%";
  }
  function int(x) {
    if (x === null || x === undefined || !isFinite(Number(x))) return "--";
    return Math.round(Number(x)).toLocaleString("zh-CN");
  }
  function reasonText(o) {
    var parts = [];
    if (o.buy_blocked) parts.push(BLOCK_TEXT[o.buy_blocked] || ("未知买入阻断：" + o.buy_blocked));
    if (o.status === "partial") parts.push("买入部分成交，剩余按后续交易日逐日续挂卖出（见 sell_days）");
    if (o.status === "unresolved_exit") {
      parts.push("卖出计划已触发但未完成；剩余 " + int(o.unresolved_shares) + " 股以期末盯市价计入未解决市值 " + money(o.unresolved_market_value));
    }
    if (o.status === "data_end_open") {
      var ph = o.open_phase === "pending_exit" ? "已进入待退出阶段" : "仍处持仓阶段";
      parts.push("数据末日尚未平仓（" + ph + "），期末市值 " + money(o.data_end_open_market_value) +
        "，等待天数 " + (o.pending_exit_days === null || o.pending_exit_days === undefined ? "--" : o.pending_exit_days));
    }
    if (o.status === "filled" && !o.buy_blocked) parts.push("开盘价有效、未触发涨跌停与停牌约束，资金分配后按整手与 1% 参与率成交");
    return parts.join("；");
  }
  function sellCarry(o) {
    var days = o.sell_days || [];
    if (!days.length) return "无逐日卖出记录";
    return days.map(function (s) {
      return (s.date || ("day#" + s.day)) + " 卖出 " + int(s.shares) + " 股 @ " + money(s.price) +
        "（冲击 " + (s.impactBp === undefined || s.impactBp === null ? "--" : Number(s.impactBp).toFixed(2)) + "bp）";
    }).join(" → ");
  }

  function compute(payload) {
    var scope = payload.scope || {};
    var c = scope.counts_by_status || {};
    var total = Number(scope.total_orders || 0);
    var sum = 0, keys = Object.keys(c);
    for (var i = 0; i < keys.length; i++) sum += Number(c[keys[i]] || 0);

    var samples = payload.samples || [];
    var byStatus = {};
    samples.forEach(function (o) { byStatus[o.status] = (byStatus[o.status] || 0) + 1; });
    var blocked = {};
    samples.forEach(function (o) {
      if (o.buy_blocked) blocked[o.buy_blocked] = (blocked[o.buy_blocked] || 0) + 1;
    });
    var multiSell = samples.filter(function (o) { return (o.sell_days || []).length > 1; }).length;

    var recon = payload.order_reconciliation || {};
    var violations = recon.violations || {};
    var violationSum = 0;
    Object.keys(violations).forEach(function (k) { violationSum += Number(violations[k] || 0); });
    var navR = recon.navReconciliation || {};

    var checks = [];
    function add(id, label, pass, detail) {
      checks.push({ id: id, label: label, pass: !!pass, detail: detail || "" });
    }
    add("C01", "全量状态计数合计等于 total_orders", keys.length === 5 && sum === total,
      "status 合计 " + int(sum) + " / total_orders " + int(total) + "（仅校验加总，不证明原始订单层面互斥）");

    var byHoldOK = true, byHoldDetail = [];
    var holdKeys = Object.keys(scope.counts_by_hold || {});
    var holdSum = 0, holdStatusSum = {};
    holdKeys.forEach(function (h) {
      var ch = scope.counts_by_hold[h], s = 0;
      keys.forEach(function (k) {
        var v = Number(ch[k] || 0);
        s += v;
        holdSum += v;
        holdStatusSum[k] = (holdStatusSum[k] || 0) + v;
      });
      Object.keys(ch).forEach(function (k) {
        if (keys.indexOf(k) < 0 && Number(ch[k] || 0) !== 0) byHoldOK = false;
      });
      byHoldDetail.push("hold=" + h + " 合计 " + int(s));
    });
    keys.forEach(function (k) {
      if (Number(holdStatusSum[k] || 0) !== Number(c[k] || 0)) byHoldOK = false;
    });
    if (holdKeys.length === 0 || holdSum !== total) byHoldOK = false;
    add("C02", "分持有期逐状态计数与全量一致且两档合计等于 total_orders", byHoldOK,
      byHoldDetail.join("；") + "；两档合计 " + int(holdSum) + " / " + int(total));

    var lotBad = samples.filter(function (o) {
      return [o.target_shares, o.filled_buy_shares, o.filled_sell_shares].some(function (x) {
        return x !== null && x !== undefined && x !== "" && (Number(x) % 100 !== 0);
      });
    }).length;
    add("C03", "逐笔样本整手约束（100 股）", lotBad === 0, "违规 " + lotBad + " / " + samples.length + " 条样本");

    var cashBad = samples.filter(function (o) {
      if (!o.filled_buy_shares || !o.buy_price || !o.buy_amount) return false;
      return Math.abs(Number(o.buy_amount) - Number(o.filled_buy_shares) * Number(o.buy_price)) > 0.02;
    }).length;
    add("C04", "逐笔买入金额勾稽（股数 × 成交价，容差 ¥0.02）", cashBad === 0, "违规 " + cashBad + " / " + samples.length + " 条样本");

    var unfilledNoReason = samples.filter(function (o) { return o.status === "unfilled_buy" && !o.buy_blocked; }).length;
    add("C05", "未成交买单均有真实阻断原因", unfilledNoReason === 0, "缺原因 " + unfilledNoReason + " 条");

    var partialNoSell = samples.filter(function (o) { return o.status === "partial" && !(o.sell_days || []).length; }).length;
    add("C06", "部分成交样本保留卖出续挂记录", partialNoSell === 0,
      "缺续挂记录 " + partialNoSell + " 条；多日卖出样本 " + multiSell + " 条");

    add("C07", "上游全量订单对账摘要完整且无违规", recon.allPass === true && violationSum === 0 && recon.orders_checked === total,
      "上游已落盘摘要核对 " + int(recon.orders_checked || 0) + " 笔，违规合计 " + violationSum + "（非本面板逐笔复算）");

    var navOK = Object.keys(navR).length === 2 && Object.keys(navR).every(function (h) {
      var x = navR[h];
      return x.navEqualsCashPlusPos === true && x.cashNonNegative === true && x.maxNavResidual < 1e-4;
    });
    add("C08", "逐日 NAV 勾稽汇总（NAV=现金+持仓、现金非负）", navOK,
      Object.keys(navR).map(function (h) {
        return "hold=" + h + " " + int(navR[h].nDays) + " 日，残差 " + navR[h].maxNavResidual + "，最低现金 " + money(navR[h].minCash);
      }).join("；"));

    add("C09", "资金受限批次如实为 0（不编造）", Number(scope.capital_blocked_batches || 0) === 0 &&
      (payload.capital_blocked_batches || []).length === 0,
      "capitalBlockedBatches=" + int(scope.capital_blocked_batches));

    return {
      status_counts: c,
      status_sum: sum,
      total_orders: total,
      sample_count: samples.length,
      sample_by_status: byStatus,
      sample_blocked_reasons: blocked,
      multi_sell_days: multiSell,
      checks: checks,
      checks_pass: checks.filter(function (x) { return x.pass; }).length,
      checks_total: checks.length,
      all_pass: checks.every(function (x) { return x.pass; }),
      data_gaps: payload.data_gaps || []
    };
  }

  return {
    STATUS_LABEL: STATUS_LABEL,
    BLOCK_TEXT: BLOCK_TEXT,
    money: money,
    pct: pct,
    int: int,
    reasonText: reasonText,
    sellCarry: sellCarry,
    compute: compute
  };
});
