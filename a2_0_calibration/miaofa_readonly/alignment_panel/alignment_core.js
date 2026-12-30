/* 四模块数据状态与日期对齐面板 — 纯判定内核（浏览器 / Node 双用）
 * 隔离预览专用：不写生产缓存、不触发重建、不重启 8899。
 * 状态口径（三态，与红涨绿跌完全隔离，不使用红/绿）：
 *   ALIGNED    : 模块 ok=true，数据日 == 四模块最大数据日 == 参考交易日
 *   MISALIGNED : 模块数据日 < 四模块最大数据日（模块间日期错位）
 *   STALE      : 与四模块最大数据日一致，但落后参考交易日；或 ok=false / 日期缺失
 * 全局状态优先级：MISALIGNED（存在日期分歧） > STALE（落后参考日或不可用） > ALIGNED
 * 综合结论闸门：仅当四模块全部 ALIGNED 且四条件全通过时才允许放行。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.AlignmentCore = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var MODULE_KEYS = ['rrg_a', 'rrg_b', 'sector_breadth', 'industry_leadership'];
  var STATUS = { ALIGNED: 'ALIGNED', MISALIGNED: 'MISALIGNED', STALE: 'STALE' };
  var STATUS_CN = { ALIGNED: '已对齐', MISALIGNED: '日期错位', STALE: '过期/不可用' };

  function normDate(v) {
    if (v === null || v === undefined || typeof v === 'boolean') return '';
    var s = String(v).trim().replace(/[-/]/g, '');
    return /^\d{8}$/.test(s) ? s : '';
  }

  function dateToUtcMs(d) {
    if (!/^\d{8}$/.test(d)) return NaN;
    var y = +d.slice(0, 4), m = +d.slice(4, 6), day = +d.slice(6, 8);
    var t = Date.UTC(y, m - 1, day);
    var dt = new Date(t);
    if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== day) return NaN;
    return t;
  }

  function tradeDaysBetween(a, b) {
    var ta = dateToUtcMs(a), tb = dateToUtcMs(b);
    if (!isFinite(ta) || !isFinite(tb) || tb < ta) return null;
    // 日历日粗算用于展示（仅周末过滤，不含节假日表）；闸门判定不依赖此值。
    var days = 0, cur = ta;
    while (cur < tb) {
      cur += 86400000;
      var dow = new Date(cur).getUTCDay();
      if (dow !== 0 && dow !== 6) days++;
    }
    return days;
  }

  function compute(payload) {
    var p = payload || {};
    var ref = normDate(p.reference_trade_date);
    var mods = Array.isArray(p.modules) ? p.modules : [];
    var byKey = {};
    mods.forEach(function (m) { byKey[m.key] = m; });

    var validDates = mods.map(function (m) { return normDate(m.date); })
      .filter(function (d) { return !!d && isFinite(dateToUtcMs(d)); });
    var maxDate = validDates.length ? validDates.reduce(function (a, b) { return a > b ? a : b; }) : '';
    var minDate = validDates.length ? validDates.reduce(function (a, b) { return a < b ? a : b; }) : '';

    var evaluated = mods.map(function (m) {
      var d = normDate(m.date);
      var ok = m.ok === true && !!d && isFinite(dateToUtcMs(d));
      var status;
      var reason;
      if (!ok) {
        status = STATUS.STALE;
        reason = m.ok === false ? '模块 ok=false，快照不可用' : '模块数据日缺失或非法';
      } else if (maxDate && d < maxDate) {
        status = STATUS.MISALIGNED;
        reason = '落后模块最新数据日 ' + maxDate;
      } else if (ref && d < ref) {
        status = STATUS.STALE;
        reason = '落后参考交易日 ' + ref;
      } else {
        status = STATUS.ALIGNED;
        reason = '数据日与参考交易日一致';
      }
      var out = {};
      Object.keys(m).forEach(function (k) { out[k] = m[k]; });
      out.norm_date = d;
      out.status = status;
      out.status_cn = STATUS_CN[status];
      out.reason = reason;
      out.days_behind_ref = (ok && ref) ? tradeDaysBetween(d, ref) : null;
      out.days_behind_max = (ok && maxDate) ? tradeDaysBetween(d, maxDate) : null;
      return out;
    });

    var distinctDates = validDates.filter(function (v, i, arr) { return arr.indexOf(v) === i; });
    var allOk = evaluated.length === MODULE_KEYS.length &&
      MODULE_KEYS.every(function (k) { return byKey[k] && byKey[k].ok === true; });
    var allAligned = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.status === STATUS.ALIGNED; });
    var allSameDate = distinctDates.length === 1;
    var sameAsRef = !!(ref && distinctDates.length === 1 && distinctDates[0] === ref);

    var globalStatus;
    if (distinctDates.length > 1) globalStatus = STATUS.MISALIGNED;
    else if (!allOk || !sameAsRef || !ref) globalStatus = STATUS.STALE;
    else globalStatus = STATUS.ALIGNED;

    var conditions = [
      { key: 'complete', label: '四模块数据齐全且 ok=true', pass: allOk,
        detail: allOk ? '4/4 可用' : '存在不可用模块' },
      { key: 'same_date', label: '四模块数据日完全一致', pass: allSameDate,
        detail: distinctDates.length ? distinctDates.join(' / ') : '无有效日期' },
      { key: 'ref_date', label: '数据日等于参考交易日', pass: sameAsRef,
        detail: '参考 ' + (ref || '--') + ' · 实际 ' + (distinctDates.length ? distinctDates.join('/') : '--') },
      { key: 'no_stale', label: '无模块处于 MISALIGNED / STALE', pass: allAligned,
        detail: allAligned ? '全部 ALIGNED' : evaluated.filter(function (x) { return x.status !== STATUS.ALIGNED; })
          .map(function (x) { return x.name + '=' + x.status; }).join('；') }
    ];
    var gateOpen = globalStatus === STATUS.ALIGNED && allOk && allAligned && conditions.every(function (c) { return c.pass; });
    var gateReason = gateOpen
      ? '四模块数据日全部对齐至参考交易日，允许展示综合行业结论。'
      : '综合结论暂不可用：' + (globalStatus === STATUS.MISALIGNED
        ? '四模块数据日不一致（' + distinctDates.join(' / ') + '），禁止合并输出行业综合结论。'
        : '模块数据落后参考交易日或不可用，禁止合并输出行业综合结论。');

    return {
      reference_trade_date: ref,
      max_date: maxDate,
      min_date: minDate,
      distinct_dates: distinctDates,
      global_status: globalStatus,
      global_status_cn: STATUS_CN[globalStatus],
      gate_open: gateOpen,
      gate_reason: gateReason,
      conditions: conditions,
      modules: evaluated
    };
  }

  return {
    MODULE_KEYS: MODULE_KEYS,
    STATUS: STATUS,
    STATUS_CN: STATUS_CN,
    normDate: normDate,
    dateToUtcMs: dateToUtcMs,
    tradeDaysBetween: tradeDaysBetween,
    compute: compute
  };
});
