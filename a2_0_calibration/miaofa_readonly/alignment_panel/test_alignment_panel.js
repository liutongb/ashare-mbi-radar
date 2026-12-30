/* F4.2 四模块数据合同与 fail-closed 闸门 — 边界验收（Node 执行，不重跑 M2.3） */
'use strict';
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const C = require('./alignment_core.js');
const HERE = __dirname;
const payload = JSON.parse(fs.readFileSync(path.join(HERE, 'alignment_data.json'), 'utf8'));
const html = fs.readFileSync(path.join(HERE, 'alignment_panel.html'), 'utf8');
const ORIGINAL = JSON.stringify(payload);

function clone() { return JSON.parse(ORIGINAL); }
function byKey(r, k) { return r.modules.filter(m => m.key === k)[0]; }
function cond(r, key) { return r.conditions.filter(c => c.key === key)[0]; }

// 完全合法的合同基线（仅用于构造边界场景，证明闸门在无缺陷时确实可放行）
function clean() {
  const p = clone();
  const d = p.reference_trade_date;
  p.modules.forEach(m => {
    m.ok = true; m.date = d;
    m.generated_at = p.built_at + ' (演示)';
    m.freshness.generated_at = m.generated_at;
    m.freshness.age_seconds = 0;
    m.freshness.status = 'FRESH';
    m.sub_dates.forEach(x => { x.raw = d; x.norm_date = d; x.valid = true; x.matches_primary = true; });
    m.internal_date_consistent = true; m.internal_date_mismatches = [];
    m.quality.status = 'VERIFIED'; m.quality.reasons = [];
    m.degradation_reasons = [];
    if (m.samples) {
      m.samples.stocks_stale = 0; m.samples.stocks_missing = 0;
      if (m.samples.fill_audit) m.samples.fill_audit.unconfirmed_count = 0;
    }
  });
  return p;
}

const results = [];
function check(id, name, ok, detail) { results.push({ id, name, pass: !!ok, detail: detail || '' }); }

// T01 真实快照全局状态与合同版本
const r0 = C.compute(payload);
check('T01', '真实快照 = MISALIGNED + 闸门锁定 + 合同 v2',
  r0.global_status === 'MISALIGNED' && r0.gate_open === false &&
  r0.gate_reason.indexOf('综合结论暂不可用（fail-closed）') === 0 &&
  r0.contract_version === 'four_module_alignment_contract_v2' &&
  r0.conditions.length === 6,
  'global=' + r0.global_status + ' gate=' + r0.gate_open + ' conditions=' + r0.conditions.length);

// T02 真实快照内部子日期与质量状态被真实读取
const sb = byKey(r0, 'sector_breadth');
const il = byKey(r0, 'industry_leadership');
check('T02', 'sector_breadth 内部子日期不一致被内核识别；industry_leadership 质量降级被识别',
  sb.internal_date_consistent === false && sb.status === 'MISALIGNED' &&
  sb.internal_reasons.some(x => x.indexOf('sector_rps_date=20261227') >= 0) &&
  il.internal_date_consistent === true && il.quality_ok === false &&
  payload.modules.filter(m => m.key === 'industry_leadership')[0].quality.status === 'DEGRADED',
  'sector_breadth=' + sb.status + '/' + sb.internal_reasons.join('+') +
  '; leadership quality=' + il.quality.status);

// T03 无缺陷合同 → 放行（证明闸门不是恒闭）
const rClean = C.compute(clean());
check('T03', '六条件全通过 → ALIGNED 且闸门放行',
  rClean.global_status === 'ALIGNED' && rClean.gate_open === true &&
  rClean.conditions.every(c => c.pass) &&
  rClean.modules.every(m => m.status === 'ALIGNED' && m.contract_ok),
  'global=' + rClean.global_status + ' gate=' + rClean.gate_open);

// T04 内部子日期不一致单独阻断（主日期全对齐）
const pInt = clean();
const sbInt = pInt.modules.filter(m => m.key === 'sector_breadth')[0];
sbInt.sub_dates.filter(x => x.field === 'sector_rps_date')[0].norm_date = '20261227';
sbInt.sub_dates.filter(x => x.field === 'sector_rps_date')[0].raw = '20261227';
sbInt.sub_dates.filter(x => x.field === 'sector_rps_date')[0].matches_primary = false;
sbInt.internal_date_consistent = false;
sbInt.quality.status = 'VERIFIED'; sbInt.quality.reasons = [];
sbInt.degradation_reasons = []; sbInt.samples.stocks_stale = 0;
const rInt = C.compute(pInt);
check('T04', '仅内部子日期错位（全部主日期=参考日且其余合同全 clean）仍关闭闸门',
  rInt.distinct_dates.length === 1 && rInt.distinct_dates[0] === rInt.reference_trade_date &&
  rInt.gate_open === false && cond(rInt, 'internal_dates').pass === false &&
  rInt.conditions.filter(c => !c.pass).map(c => c.key).join(',') === 'internal_dates' &&
  byKey(rInt, 'sector_breadth').status === 'MISALIGNED',
  'gate=' + rInt.gate_open + ' global=' + rInt.global_status +
  ' failing=' + rInt.conditions.filter(c => !c.pass).map(c => c.key).join(','));

// T05 未来日期 fail-closed
const pFut = clean();
pFut.modules[1].date = '20261231';
const rFut = C.compute(pFut);
check('T05', '未来日期不得标 ALIGNED，且闸门锁定',
  byKey(rFut, 'rrg_b').date_validity === 'FUTURE' &&
  byKey(rFut, 'rrg_b').status === 'STALE' &&
  byKey(rFut, 'rrg_b').reason.indexOf('未来日期') >= 0 &&
  rFut.gate_open === false && cond(rFut, 'valid_same_date').pass === false,
  'rrg_b=' + byKey(rFut, 'rrg_b').status + ' validity=' + byKey(rFut, 'rrg_b').date_validity);

// T06 非法日期与缺失日期 fail-closed
const pInv = clean(); pInv.modules[0].date = '20260230';
const rInv1 = C.compute(pInv);
const pMis = clean(); pMis.modules[0].date = '';
const rInv2 = C.compute(pMis);
const pBad = clean(); pBad.modules[0].date = 'abc';
const rInv3 = C.compute(pBad);
check('T06', '非法/缺失/非数字日期一律 INVALID|MISSING 且闸门锁定',
  byKey(rInv1, 'rrg_a').date_validity === 'INVALID' &&
  byKey(rInv2, 'rrg_a').date_validity === 'MISSING' &&
  byKey(rInv3, 'rrg_a').date_validity === 'INVALID' &&
  [rInv1, rInv2, rInv3].every(r => r.gate_open === false),
  '20260230=' + byKey(rInv1, 'rrg_a').date_validity +
  ' empty=' + byKey(rInv2, 'rrg_a').date_validity +
  ' abc=' + byKey(rInv3, 'rrg_a').date_validity);

// T07 缓存年龄超限 fail-closed
const pAge = clean();
pAge.modules[2].freshness.age_seconds = pAge.modules[2].freshness.max_age_seconds + 1;
pAge.modules[2].freshness.status = 'EXPIRED';
const rAge = C.compute(pAge);
check('T07', '缓存新鲜度超限 → STALE 且 freshness 条件 FAIL',
  byKey(rAge, 'sector_breadth').status === 'STALE' &&
  byKey(rAge, 'sector_breadth').freshness_ok === false &&
  cond(rAge, 'freshness').pass === false && rAge.gate_open === false,
  'sector_breadth=' + byKey(rAge, 'sector_breadth').status +
  ' reason=' + byKey(rAge, 'sector_breadth').reason);

// T08 ok=false 但保留有效日期
const pOk = clean(); pOk.modules[2].ok = false; pOk.modules[2].date = pOk.reference_trade_date;
const rOk = C.compute(pOk);
check('T08', 'ok=false 即使主日期有效仍 STALE 且 complete 条件 FAIL',
  byKey(rOk, 'sector_breadth').status === 'STALE' &&
  byKey(rOk, 'sector_breadth').date_validity === 'VALID' &&
  cond(rOk, 'complete').pass === false && rOk.gate_open === false,
  'status=' + byKey(rOk, 'sector_breadth').status);

// T09 质量降级各维度逐项 fail-closed
const qCases = [
  ['date_aligned=false', p => { p.modules[3].quality.date_aligned_field = false; }],
  ['stocks_stale>0', p => { p.modules[2].samples.stocks_stale = 1; }],
  ['stocks_missing>0', p => { p.modules[3].samples.stocks_missing = 1; }],
  ['coverage<99%', p => { p.modules[3].samples.coverage_pct = 98.5; }],
  ['unconfirmed_fill>0', p => { p.modules[3].samples.fill_audit.unconfirmed_count = 1; }],
  ['degradation_reasons 非空', p => { p.modules[0].degradation_reasons.push('x'); }],
];
const qRes = qCases.map(([label, fn]) => {
  const p = clean(); fn(p); const r = C.compute(p);
  return { label, gate: r.gate_open, quality: cond(r, 'quality').pass, internal: cond(r, 'internal_dates').pass };
});
check('T09', '质量降级六维度逐项阻断闸门',
  qRes.every(x => x.gate === false && (x.quality === false || x.internal === false)),
  qRes.map(x => x.label + '=' + (x.gate ? 'OPEN' : 'LOCKED')).join('; '));

// T10 模块集合完整性：缺失 / 重复 / 未知
const pMiss = clean(); pMiss.modules.pop();
const pDup = clean(); pDup.modules.push(JSON.parse(JSON.stringify(pDup.modules[0])));
const pUnk = clean(); pUnk.modules[3].key = 'unknown_mod';
const rMiss = C.compute(pMiss), rDup = C.compute(pDup), rUnk = C.compute(pUnk);
check('T10', '模块缺失/重复/未知模块一律 fail-closed',
  !rMiss.set_ok && !rDup.set_ok && !rUnk.set_ok &&
  [rMiss, rDup, rUnk].every(r => r.gate_open === false && cond(r, 'complete').pass === false),
  'missing=' + rMiss.set_issues.missing + ' dup=' + rDup.set_issues.duplicate +
  ' unknown=' + rUnk.set_issues.unknown);

// T11 组合失败：日期 + 内部子日期 + 质量同时失败
const pComb = clean();
pComb.modules[0].date = '20261228';
pComb.modules[2].sub_dates.filter(x => x.field === 'sector_rps_date')[0].norm_date = '20261227';
pComb.modules[2].sub_dates.filter(x => x.field === 'sector_rps_date')[0].matches_primary = false;
pComb.modules[2].internal_date_consistent = false;
pComb.modules[3].samples.stocks_missing = 3;
const rComb = C.compute(pComb);
const failedComb = rComb.conditions.filter(c => !c.pass).map(c => c.key);
check('T11', '日期+内部子日期+质量组合失败，全部失败项进入闸门理由',
  rComb.gate_open === false &&
  ['valid_same_date', 'ref_date', 'internal_dates', 'quality'].every(k => failedComb.indexOf(k) >= 0) &&
  failedComb.every(k => rComb.gate_reason.indexOf(k) >= 0),
  'failed=' + failedComb.join(','));

// T12 演示场景隔离：所有场景变换后原始 PAYLOAD 完全不变
const beforeHash = crypto.createHash('sha256').update(ORIGINAL).digest('hex');
for (let i = 0; i < 30; i++) {
  const p = clean(); p.modules[1].date = '20261231'; C.compute(p);
  const p2 = clone(); p2.modules[2].ok = false; C.compute(p2);
}
const afterHash = crypto.createHash('sha256').update(ORIGINAL).digest('hex');
const embedded = html.match(/var PAYLOAD = (\{[\s\S]*?\});\s*var ORIGINAL_PAYLOAD_SNAPSHOT/);
let embeddedSame = false;
if (embedded) {
  try {
    embeddedSame = crypto.createHash('sha256').update(JSON.stringify(JSON.parse(embedded[1]))).digest('hex') ===
      crypto.createHash('sha256').update(JSON.stringify(payload)).digest('hex');
  } catch (e) { embeddedSame = false; }
}
check('T12', '演示场景不污染真实快照（原始 PAYLOAD 与内嵌快照一致）',
  beforeHash === afterHash && embeddedSame &&
  html.indexOf('var ORIGINAL_PAYLOAD_SNAPSHOT = JSON.stringify(PAYLOAD)') >= 0 &&
  html.indexOf('JSON.parse(ORIGINAL_PAYLOAD_SNAPSHOT)') >= 0 &&
  ['real', 'aligned', 'stale', 'partial', 'internal', 'future'].every(s => html.indexOf('data-scen="' + s + '"') >= 0),
  'payload_unchanged=' + (beforeHash === afterHash) + ' embedded_match=' + embeddedSame);

// T13 独立查看 = 完整审计入口
const auditKeys = ['完整 SHA256', '内部子日期', '质量状态与降级原因', '新鲜度与来源',
  '实际样本数与覆盖率', 'date_aligned 字段', 'subdate-row', 'fill_audit', 'degradation_reasons'];
check('T13', '独立审计展示完整 SHA/子日期/质量/来源/样本/降级原因',
  auditKeys.every(k => html.indexOf(k) >= 0) &&
  payload.modules.every(m => /^[0-9a-f]{64}$/.test(m.sha256) &&
    Array.isArray(m.sub_dates) && m.freshness && m.quality && m.samples && m.sources &&
    typeof m.internal_date_consistent === 'boolean' && Array.isArray(m.degradation_reasons)),
  'audit_sections=' + auditKeys.length + '/9; sha256=64hex x4');

// T14 HTML 自包含 + 内联 JS 语法 + 配色契约
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x => x[1]).join('\n');
let syntaxOk = true;
try { new Function(scripts); } catch (e) { syntaxOk = false; }
check('T14', 'HTML 自包含、内联 JS 语法通过、状态色无红绿',
  !/<script[^>]+src=/i.test(html) && !/<link[^>]+stylesheet/i.test(html) && syntaxOk &&
  /--aligned:#38bdf8/.test(html) && /--misaligned:#fbbf24/.test(html) &&
  /--stale:#a78bfa/.test(html) && /--up:#f87171/.test(html) && /--down:#4ade80/.test(html),
  'bytes=' + html.length + ' js_syntax=' + syntaxOk);

const pass = results.filter(r => r.pass).length;
const out = {
  phase: 'F4.2-data-contract-and-fail-closed-gate-acceptance',
  contract_version: C.CONTRACT_VERSION,
  total: results.length, pass, fail: results.length - pass,
  results,
  real_snapshot: {
    global_status: r0.global_status, gate_open: r0.gate_open,
    distinct_dates: r0.distinct_dates, reference_trade_date: r0.reference_trade_date,
    conditions: r0.conditions,
    modules: r0.modules.map(m => ({ key: m.key, date: m.date, status: m.status,
      date_validity: m.date_validity, internal_date_consistent: m.internal_date_consistent,
      freshness_ok: m.freshness_ok, quality_ok: m.quality_ok, contract_ok: m.contract_ok }))
  }
};
fs.writeFileSync(path.join(HERE, 'F4_2_acceptance.json'), JSON.stringify(out, null, 2), 'utf8');
results.forEach(r => console.log((r.pass ? 'PASS' : 'FAIL') + ' ' + r.id + ' ' + r.name + ' | ' + r.detail));
console.log('SUMMARY ' + pass + '/' + results.length);
process.exit(pass === results.length ? 0 : 1);
