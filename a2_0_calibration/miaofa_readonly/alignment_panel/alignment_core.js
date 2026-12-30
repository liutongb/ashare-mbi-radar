/* F4.2 四模块数据状态与日期对齐面板 — 严格 fail-closed 判定内核（浏览器 / Node 双用）
 * 隔离预览专用：不写生产缓存、不触发重建、不重启 8899。
 *
 * 数据合同（four_module_alignment_contract_v2）：
 *   ok / 主日期 date / 子日期 sub_dates + internal_date_consistent /
 *   freshness(generated_at, age_seconds, max_age_seconds, status) /
 *   quality(status, date_aligned_field, basis, reasons) / samples(覆盖率、缺失、陈旧、未确认填充) /
 *   sources / sha256(64 hex) / contract_version
 *
 * 三态（与红涨绿跌隔离，不使用红/绿）：
 *   ALIGNED    : 主日期合法且等于参考交易日、四模块一致、子日期/新鲜度/质量全部通过
 *   MISALIGNED : 主日期分歧，或内部子日期/date_aligned 不一致
 *   STALE      : 落后参考日 / 未来日 / 非法或缺失日 / 缓存过期 / 质量降级 / ok=false / 合同不完整
 * 任何模块非法、未来日期、合同缺字段、新鲜度或质量不满足，闸门一律 fail-closed。
 */
(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.AlignmentCore = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var MODULE_KEYS = ['rrg_a', 'rrg_b', 'sector_breadth', 'industry_leadership'];
  var STATUS = { ALIGNED: 'ALIGNED', MISALIGNED: 'MISALIGNED', STALE: 'STALE' };
  var STATUS_CN = { ALIGNED: '已对齐', MISALIGNED: '日期错位', STALE: '过期/降级/不可用' };
  var DATE_VALIDITY = { VALID: 'VALID', MISSING: 'MISSING', INVALID: 'INVALID', FUTURE: 'FUTURE' };
  var CONTRACT_VERSION = 'four_module_alignment_contract_v2';

  function normDate(v) {
    if (v === null || v === undefined || typeof v === 'boolean') return '';
    var s = String(v).trim().replace(/-/g, '').replace(/\//g, '');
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
    var days = 0, cur = ta;
    while (cur < tb) {
      cur += 86400000;
      var dow = new Date(cur).getUTCDay();
      if (dow !== 0 && dow !== 6) days++;
    }
    return days;
  }

  function dateValidity(d, ref, raw) {
    var r = raw === undefined ? d : raw;
    if (r === null || r === undefined || (typeof r === 'string' && r.trim() === '')) return DATE_VALIDITY.MISSING;
    if (!d || !isFinite(dateToUtcMs(d))) return DATE_VALIDITY.INVALID;
    if (ref && isFinite(dateToUtcMs(ref)) && d > ref) return DATE_VALIDITY.FUTURE;
    return DATE_VALIDITY.VALID;
  }

  function parseGenTs(s) {
    if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}/.test(s)) return NaN;
    return Date.parse(s.slice(0, 19).replace(' ', 'T') + '+08:00');
  }

  function deriveInternal(m, primary) {
    var bad = [];
    if (!Array.isArray(m.sub_dates)) {
      bad.push('sub_dates 字段缺失');
    } else {
      m.sub_dates.forEach(function (x) {
        if (!x || typeof x !== 'object') { bad.push('子日期项非法'); return; }
        var nd = normDate(x.norm_date === undefined ? x.raw : x.norm_date);
        if (!nd || !isFinite(dateToUtcMs(nd))) bad.push((x.field || '?') + '=非法日期');
        else if (!primary || nd !== primary) bad.push((x.field || '?') + '=' + nd + '≠' + (primary || '--'));
        else if (x.matches_primary === false || x.valid === false) bad.push((x.field || '?') + '=标记不一致');
      });
    }
    if (m.internal_date_consistent !== true) bad.push('internal_date_consistent 非 true');
    var da = m.quality && m.quality.date_aligned_field;
    if (da === false) bad.push('模块内部 date_aligned=false');
    return { consistent: bad.length === 0, reasons: bad };
  }

  function deriveFreshness(m) {
    var f = m.freshness || {};
    var reasons = [];
    if (f.status !== 'FRESH') reasons.push('freshness.status=' + (f.status || '缺失'));
    if (!(f.max_age_seconds > 0)) reasons.push('max_age_seconds 缺失或非法');
    var gt = parseGenTs(f.generated_at || m.generated_at);
    if (!isFinite(gt)) reasons.push('generated_at 缺失或非法');
    var age = f.age_seconds;
    if (typeof age !== 'number' || !isFinite(age) || age < 0) reasons.push('age_seconds 非法');
    else if (f.max_age_seconds > 0 && age > f.max_age_seconds) reasons.push('快照年龄超过窗口');
    return { ok: reasons.length === 0, reasons: reasons };
  }

  function deriveQuality(m) {
    var q = m.quality || {};
    var s = m.samples || {};
    var reasons = [];
    if (q.status !== 'VERIFIED') reasons.push('quality.status=' + (q.status || '缺失'));
    if (!Array.isArray(m.degradation_reasons) || m.degradation_reasons.length > 0) {
      reasons.push('存在降级原因');
    }
    if (typeof s.coverage_pct === 'number' && s.coverage_pct < 99) reasons.push('有效覆盖率<99%');
    if (typeof s.stocks_stale === 'number' && s.stocks_stale > 0) reasons.push('stocks_stale>0');
    if (typeof s.stocks_missing === 'number' && s.stocks_missing > 0) reasons.push('stocks_missing>0');
    if (s.fill_audit && s.fill_audit.unconfirmed_count > 0) reasons.push('未确认疑似填充>0');
    return { ok: reasons.length === 0, reasons: reasons };
  }

  function compute(payload) {
    var p = payload || {};
    var ref = normDate(p.reference_trade_date);
    var mods = Array.isArray(p.modules) ? p.modules : [];

    // 模块集合完整性：缺失、重复、未知模块一律 fail-closed
    var seen = {}, dup = [], unknown = [];
    mods.forEach(function (m) {
      var k = m && m.key;
      if (MODULE_KEYS.indexOf(k) < 0) { unknown.push(String(k)); return; }
      if (seen[k]) dup.push(k);
      seen[k] = true;
    });
    var missing = MODULE_KEYS.filter(function (k) { return !seen[k]; });
    var setOk = missing.length === 0 && dup.length === 0 && unknown.length === 0 && mods.length === MODULE_KEYS.length;

    var validDates = mods.map(function (m) { return normDate(m && m.date); })
      .filter(function (d) { return !!d && isFinite(dateToUtcMs(d)); });
    var maxDate = validDates.length ? validDates.reduce(function (a, b) { return a > b ? a : b; }) : '';
    var minDate = validDates.length ? validDates.reduce(function (a, b) { return a < b ? a : b; }) : '';

    var evaluated = mods.map(function (m) {
      m = m || {};
      var d = normDate(m.date);
      var dv = dateValidity(d, ref, m.date);
      var internal = deriveInternal(m, d);
      var fresh = deriveFreshness(m);
      var qual = deriveQuality(m);
      var shaOk = typeof m.sha256 === 'string' && /^[0-9a-f]{64}$/.test(m.sha256);
      var contractVersionOk = m.contract_version === CONTRACT_VERSION;
      var contractOk = m.ok === true && dv === DATE_VALIDITY.VALID &&
        internal.consistent && fresh.ok && qual.ok && shaOk && contractVersionOk;

      var status, reason;
      if (m.ok !== true) {
        status = STATUS.STALE;
        reason = 'ok 非 true，快照不可用';
      } else if (dv !== DATE_VALIDITY.VALID) {
        status = STATUS.STALE;
        reason = dv === DATE_VALIDITY.FUTURE
          ? ('数据日 ' + d + ' 晚于参考交易日 ' + ref + '（未来日期，非法）')
          : (dv === DATE_VALIDITY.MISSING ? '主数据日缺失' : ('主数据日 ' + d + ' 非法'));
      } else if (!internal.consistent) {
        status = STATUS.MISALIGNED;
        reason = '内部子数据日期不一致：' + internal.reasons.join('；');
      } else if (maxDate && d < maxDate) {
        status = STATUS.MISALIGNED;
        reason = '落后模块最大数据日 ' + maxDate;
      } else if (!fresh.ok || !qual.ok || !shaOk || !contractVersionOk) {
        status = STATUS.STALE;
        reason = '缓存新鲜度/质量/合同不满足：' +
          fresh.reasons.concat(qual.reasons).concat(
            shaOk ? [] : ['sha256 非 64 位 hex'],
            contractVersionOk ? [] : ['contract_version 不符']).join('；');
      } else if (ref && d < ref) {
        status = STATUS.STALE;
        reason = '落后参考交易日 ' + ref;
      } else {
        status = STATUS.ALIGNED;
        reason = '数据日与参考交易日一致，子日期/新鲜度/质量全部通过';
      }

      var out = {};
      Object.keys(m).forEach(function (k) { out[k] = m[k]; });
      out.norm_date = d;
      out.date_validity = dv;
      out.internal_date_consistent = internal.consistent;
      out.internal_reasons = internal.reasons;
      out.freshness_ok = fresh.ok;
      out.freshness_reasons = fresh.reasons;
      out.quality_ok = qual.ok;
      out.quality_reasons = qual.reasons;
      out.contract_ok = contractOk;
      out.status = status;
      out.status_cn = STATUS_CN[status];
      out.reason = reason;
      out.days_behind_ref = (dv === DATE_VALIDITY.VALID && ref) ? tradeDaysBetween(d, ref) : null;
      out.days_behind_max = (dv === DATE_VALIDITY.VALID && maxDate) ? tradeDaysBetween(d, maxDate) : null;
      return out;
    });

    var distinctDates = validDates.filter(function (v, i, arr) { return arr.indexOf(v) === i; });
    var allOk = setOk && evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.ok === true; });
    var allValidDates = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.date_validity === DATE_VALIDITY.VALID; });
    var allSameDate = distinctDates.length === 1 && allValidDates;
    var sameAsRef = !!(ref && distinctDates.length === 1 && distinctDates[0] === ref && allValidDates);
    var allInternal = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.internal_date_consistent; });
    var allFresh = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.freshness_ok; });
    var allQuality = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.quality_ok; });
    var allContract = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.contract_ok; });
    var allAligned = evaluated.length === MODULE_KEYS.length &&
      evaluated.every(function (x) { return x.status === STATUS.ALIGNED; });

    var globalStatus;
    if (!setOk || evaluated.some(function (x) { return x.date_validity !== DATE_VALIDITY.VALID; })) {
      globalStatus = STATUS.STALE;
    } else if (distinctDates.length > 1 || !allInternal) {
      globalStatus = STATUS.MISALIGNED;
    } else if (!allOk || !allFresh || !allQuality || !allContract || !sameAsRef) {
      globalStatus = STATUS.STALE;
    } else {
      globalStatus = STATUS.ALIGNED;
    }

    var conditions = [
      { key: 'complete', label: '四模块集合完整且 ok=true', pass: allOk,
        detail: setOk ? ('ok=' + evaluated.filter(function (x) { return x.ok; }).length + '/4') :
          ('模块异常：missing=' + missing.join(',') + ' dup=' + dup.join(',') + ' unknown=' + unknown.join(',')) },
      { key: 'valid_same_date', label: '主数据日合法且四模块完全一致', pass: allSameDate,
        detail: '日期=' + (distinctDates.length ? distinctDates.join(' / ') : '无有效日期') +
          ' · 非法/未来/缺失=' + evaluated.filter(function (x) { return x.date_validity !== DATE_VALIDITY.VALID; })
            .map(function (x) { return x.key + ':' + x.date_validity; }).join(',') },
      { key: 'ref_date', label: '主数据日等于参考交易日', pass: sameAsRef,
        detail: '参考 ' + (ref || '--') + ' · 实际 ' + (distinctDates.length ? distinctDates.join('/') : '--') },
      { key: 'internal_dates', label: '内部子日期一致（含 RPS/qbars/breadth/date_aligned）', pass: allInternal,
        detail: allInternal ? '4/4 一致' : evaluated.filter(function (x) { return !x.internal_date_consistent; })
          .map(function (x) { return x.key + '=' + x.internal_reasons.join('+'); }).join('；') },
      { key: 'freshness', label: '缓存新鲜度在允许窗口内', pass: allFresh,
        detail: allFresh ? '4/4 FRESH (≤24h)' : evaluated.filter(function (x) { return !x.freshness_ok; })
          .map(function (x) { return x.key + '=' + x.freshness_reasons.join('+'); }).join('；') },
      { key: 'quality', label: '数据质量无降级（样本/覆盖率/未确认填充）', pass: allQuality,
        detail: allQuality ? '4/4 VERIFIED' : evaluated.filter(function (x) { return !x.quality_ok; })
          .map(function (x) { return x.key + '=' + x.quality_reasons.join('+'); }).join('；') }
    ];

    var gateOpen = conditions.every(function (c) { return c.pass; }) &&
      globalStatus === STATUS.ALIGNED && allAligned && allContract;
    var failKeys = conditions.filter(function (c) { return !c.pass; }).map(function (c) { return c.key; });
    var gateReason = gateOpen
      ? '四模块完整数据合同全部通过且数据日对齐至参考交易日 ' + ref + '，允许展示综合行业结论。'
      : '综合结论暂不可用（fail-closed）：未通过 ' + failKeys.join(', ') +
        '；全局状态 ' + globalStatus + '，禁止合并输出行业综合结论。';

    return {
      contract_version: CONTRACT_VERSION,
      reference_trade_date: ref,
      max_date: maxDate,
      min_date: minDate,
      distinct_dates: distinctDates,
      set_ok: setOk,
      set_issues: { missing: missing, duplicate: dup, unknown: unknown },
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
    DATE_VALIDITY: DATE_VALIDITY,
    CONTRACT_VERSION: CONTRACT_VERSION,
    normDate: normDate,
    dateToUtcMs: dateToUtcMs,
    tradeDaysBetween: tradeDaysBetween,
    dateValidity: dateValidity,
    compute: compute
  };
});
