/* 四模块对齐面板 — 前端逻辑验收（Node 执行，不重跑任何隔离引擎测试） */
'use strict';
const fs = require('fs');
const path = require('path');
const C = require('./alignment_core.js');
const HERE = __dirname;
const payload = JSON.parse(fs.readFileSync(path.join(HERE, 'alignment_data.json'), 'utf8'));
const html = fs.readFileSync(path.join(HERE, 'alignment_panel.html'), 'utf8');

function scen(name) {
  const p = JSON.parse(JSON.stringify(payload));
  if (name === 'aligned') {
    p.modules.forEach(m => { m.date = p.reference_trade_date; });
  } else if (name === 'stale') {
    p.modules.forEach(m => { m.date = '20261222'; });
  } else if (name === 'partial') {
    p.modules[2].ok = false; p.modules[2].date = '';
  }
  return p;
}

const results = [];
function check(id, name, cond, detail) {
  results.push({ id, name, pass: !!cond, detail: detail || '' });
}

// T01 真实快照全局状态与闸门
const r0 = C.compute(payload);
check('T01', '真实快照 = MISALIGNED 且闸门锁定',
  r0.global_status === 'MISALIGNED' && r0.gate_open === false &&
  r0.gate_reason.indexOf('综合结论暂不可用') === 0,
  'global=' + r0.global_status + ' gate=' + r0.gate_open + ' dates=' + r0.distinct_dates.join('/'));

// T02 真实快照四模块状态
const st = {};
r0.modules.forEach(m => { st[m.key] = m.status; });
check('T02', '四模块状态逐项正确',
  st.rrg_a === 'STALE' && st.industry_leadership === 'STALE' &&
  st.rrg_b === 'MISALIGNED' && st.sector_breadth === 'MISALIGNED',
  JSON.stringify(st));

// T03 真实快照日期集合与参考日
check('T03', '参考交易日与四模块数据日来自真实快照',
  r0.reference_trade_date === '20261230' &&
  r0.distinct_dates.length === 2 &&
  r0.distinct_dates.indexOf('20261229') >= 0 &&
  r0.distinct_dates.indexOf('20261225') >= 0,
  'ref=' + r0.reference_trade_date + ' dates=' + r0.distinct_dates.join('/'));

// T04 全部对齐演示 → 解锁
const r1 = C.compute(scen('aligned'));
check('T04', '全部对齐 → ALIGNED 且四条件全 PASS 且闸门放行',
  r1.global_status === 'ALIGNED' && r1.gate_open === true &&
  r1.conditions.every(c => c.pass) &&
  r1.modules.every(m => m.status === 'ALIGNED'),
  'global=' + r1.global_status + ' gate=' + r1.gate_open);

// T05 全部过期演示 → 锁定
const r2 = C.compute(scen('stale'));
check('T05', '全部过期 → STALE 且闸门锁定',
  r2.global_status === 'STALE' && r2.gate_open === false &&
  r2.modules.every(m => m.status === 'STALE'),
  'global=' + r2.global_status + ' gate=' + r2.gate_open);

// T06 单模块缺失 → 其余模块仍可独立评估
const r3 = C.compute(scen('partial'));
check('T06', '单模块缺失 → 闸门锁定且其余三模块独立可用',
  r3.gate_open === false && r3.modules.length === 4 &&
  r3.modules.filter(m => m.key === 'sector_breadth')[0].status === 'STALE' &&
  r3.modules.filter(m => m.key !== 'sector_breadth').every(m => !!m.norm_date && !!m.preview),
  'gate=' + r3.gate_open + ' failed=' + r3.modules.filter(m => m.status === 'STALE').map(m => m.key).join(','));

// T07 面板 HTML 结构完整 & 自包含
check('T07', 'HTML 自包含（无外链脚本）且含四模块与三态文案',
  !/<script[^>]+src=/i.test(html) && !/<link[^>]+stylesheet/i.test(html) &&
  html.indexOf('AlignmentCore') >= 0 && html.indexOf('综合结论暂不可用') >= 0 &&
  html.indexOf('data-scen="aligned"') >= 0 &&
  payload.modules.every(m => html.indexOf(m.name) >= 0),
  'bytes=' + html.length);

// T08 配色契约：状态色不使用红绿，红绿仅用于价格涨跌
const rootBlock = html.slice(html.indexOf(':root{'), html.indexOf('}')) || html.slice(html.indexOf(':root{'), html.indexOf('*,'));
check('T08', '状态徽章配色无红绿（红绿仅保留给价格涨跌）',
  /--aligned:#38bdf8/.test(html) && /--misaligned:#fbbf24/.test(html) &&
  /--stale:#a78bfa/.test(html) && /--up:#f87171/.test(html) && /--down:#4ade80/.test(html) &&
  /\.badge\.ALIGNED\{color:var\(--aligned\)/.test(html),
  'status=cyan/amber/purple; price=red/green');

// T09 独立查看按钮与真实预览数据存在
check('T09', '四模块均有独立查看数据与演示场景切换',
  payload.modules.every(m => m.preview && Array.isArray(m.preview.rows) && m.preview.rows.length > 0) &&
  ['real', 'aligned', 'stale', 'partial'].every(s => html.indexOf('data-scen="' + s + '"') >= 0),
  'preview rows=' + payload.modules.map(m => m.key + ':' + m.preview.rows.length).join(','));

const pass = results.filter(r => r.pass).length;
const out = { phase: 'F4-alignment-panel-frontend-acceptance', total: results.length, pass, fail: results.length - pass,
  results, real_snapshot: { global_status: r0.global_status, gate_open: r0.gate_open,
    distinct_dates: r0.distinct_dates, reference_trade_date: r0.reference_trade_date, conditions: r0.conditions } };
fs.writeFileSync(path.join(HERE, 'F4_alignment_panel_acceptance.json'), JSON.stringify(out, null, 2), 'utf8');
results.forEach(r => console.log((r.pass ? 'PASS' : 'FAIL') + ' ' + r.id + ' ' + r.name + ' | ' + r.detail));
console.log('SUMMARY ' + pass + '/' + results.length);
process.exit(pass === results.length ? 0 : 1);
