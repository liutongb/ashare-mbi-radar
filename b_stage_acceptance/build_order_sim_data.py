# -*- coding: utf-8 -*-
"""Radar v95 订单模拟隔离面板构建器（只读）

输入：C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar/v95_2_trade_samples.json
输出：本目录 order_sim_data.json + 自包含 order_sim_panel.html
不修改 radar_v95_exec.py / 生产数据 / 缓存 / 妙法任何文件；不重算策略结论。
"""
from __future__ import annotations

import collections
import datetime
import hashlib
import io
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar\v95_2_trade_samples.json"
OUT_JSON = os.path.join(HERE, "order_sim_data.json")
OUT_HTML = os.path.join(HERE, "order_sim_panel.html")
CORE_JS = os.path.join(HERE, "order_sim_core.js")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    raw = io.open(SRC, "rb").read()
    src_sha = hashlib.sha256(raw).hexdigest()
    d = json.loads(raw.decode("utf-8"))
    # 已有 order_sim_data.json 时沿用其 built_at，保证只更新 HTML 文案/内核时数据快照字节不变
    built_at = None
    if os.path.isfile(OUT_JSON):
        try:
            built_at = (json.loads(io.open(OUT_JSON, encoding="utf-8").read()).get("meta") or {}).get("built_at")
        except Exception:
            built_at = None

    # 合并四类逐笔样本并去重（同一订单可能出现在多个抽样类别）
    merged = {}
    counts_by_bucket = {}
    for bucket in ("buySamples", "sellSamples", "unresolvedSamples", "dataEndOpenSamples"):
        rows = d.get(bucket) or []
        counts_by_bucket[bucket] = len(rows)
        for o in rows:
            key = (o.get("hold"), o.get("code"), o.get("entryDate"), o.get("status"), o.get("exitStartDate"))
            if key in merged:
                merged[key]["_source_buckets"].append(bucket)
            else:
                item = dict(o)
                item["_source_buckets"] = [bucket]
                merged[key] = item
    samples = sorted(merged.values(), key=lambda x: (str(x.get("entryDate") or ""), str(x.get("code") or ""), int(x.get("hold") or 0)))

    sample_status = dict(collections.Counter(x.get("status") for x in samples))
    sample_blocked = dict(collections.Counter(x.get("buy_blocked") for x in samples if x.get("buy_blocked")))
    multi_sell = sum(1 for x in samples if len(x.get("sell_days") or []) > 1)

    data_gaps = [
        {
            "field": "逐日 NAV 序列（dayNav / nav）",
            "status": "NOT_AVAILABLE_IN_SOURCE",
            "detail": "v95_2_trade_samples.json 只落盘 orderReconciliation.navReconciliation 汇总（137 日、残差 0、最低现金），未落盘逐日 NAV 数值数组。",
            "impact": "第一版不绘制逐日 NAV 曲线，仅展示真实汇总勾稽结果；不得插值或推算曲线。"
        },
        {
            "field": "逐日现金与持仓市值序列（dayCash / dayPos）",
            "status": "NOT_AVAILABLE_IN_SOURCE",
            "detail": "逐日现金/持仓数组存在于 simulate_orders() 内存返回，未落盘到只读 JSON 产物。",
            "impact": "第一版不绘制逐日现金/持仓变化图，仅展示逐笔订单的资金流与期末市值字段。"
        },
        {
            "field": "全量 40,212 笔逐笔订单明细",
            "status": "NOT_AVAILABLE_IN_SOURCE",
            "detail": "源文件仅含全量 status 计数与 105 行抽样（去重后 %d 条）。" % len(samples),
            "impact": "逐笔明细表只作为真实抽样展示，不得包装为全量订单查询。"
        },
        {
            "field": "全量未成交原因分布",
            "status": "NOT_AVAILABLE_IN_SOURCE",
            "detail": "源文件未落盘全量 1,084 笔 unfilled_buy 的 buy_blocked 分组统计；抽样中可见 below_one_lot=%d 条。" % sample_blocked.get("below_one_lot", 0),
            "impact": "原因分布仅标注为样本口径，不外推全量；capitalBlockedBatches=0 如实显示。"
        }
    ]

    payload = {
        "meta": {
            "panel_version": "B-stage/1.0",
            "built_at": built_at or datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "source_path": SRC,
            "source_sha256": src_sha,
            "source_bytes": len(raw),
            "source_note": "Radar v95.2.1 只读落盘产物；全量统计 + 逐笔样本，不含逐日 NAV/现金/持仓序列。",
            "scope_separation": "全量统计 40,212 笔与逐笔抽样 %d 条严格分离展示。" % len(samples),
            "production_boundary": "隔离预览；未修改 radar_v95_exec.py / index_v90.html / 生产数据 / 8899 / 妙法任何文件。"
        },
        "scope": d.get("scope", {}),
        "order_reconciliation": d.get("orderReconciliation", {}),
        "capital_blocked_batches": d.get("capitalBlockedBatches", []),
        "samples": samples,
        "sample_stats": {
            "bucket_rows": counts_by_bucket,
            "raw_rows": sum(counts_by_bucket.values()),
            "unique_orders": len(samples),
            "by_status": sample_status,
            "blocked_reasons": sample_blocked,
            "multi_sell_days": multi_sell
        },
        "data_gaps": data_gaps
    }

    out_text = json.dumps(payload, ensure_ascii=False, indent=2)
    out_bytes = out_text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    if not (os.path.isfile(OUT_JSON) and io.open(OUT_JSON, "rb").read() == out_bytes):
        with io.open(OUT_JSON, "w", encoding="utf-8", newline="\r\n") as f:
            f.write(out_text)
        print("BUILT_JSON", OUT_JSON, os.path.getsize(OUT_JSON), "bytes", "samples", len(samples))
    else:
        print("JSON_UNCHANGED", OUT_JSON, os.path.getsize(OUT_JSON), "bytes", "samples", len(samples))

    core_js = io.open(CORE_JS, encoding="utf-8").read()
    payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__CORE_JS__", core_js).replace("__PAYLOAD_JSON__", payload_json)
    with io.open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    print("BUILT_HTML", OUT_HTML, os.path.getsize(OUT_HTML), "bytes")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Radar v95 订单模拟与资金分配可解释面板 · 隔离预览</title>
<style>
:root{
  --bg:#0a0f18; --card:#121b2a; --card2:#172235; --line:#26354c; --line2:#1d2a3e;
  --text:#e8eef8; --muted:#93a5bf; --dim:#6d809c;
  --blue:#5aa9ff; --amber:#f0b35a; --purple:#a78bfa; --slate:#8ea3c0;
  --up:#f06565; --down:#3ec98a; --flat:#8b98ae;
  --radius:12px;
}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font:14px/1.55 "Segoe UI","Microsoft YaHei",system-ui,sans-serif;padding:22px 26px 48px;max-width:1440px;margin:0 auto}
.mono{font-variant-numeric:tabular-nums;font-family:"SFMono-Regular",Consolas,monospace}
h1{font-size:22px;font-weight:700;letter-spacing:.2px}
h2{font-size:15px;font-weight:650;margin-bottom:12px;display:flex;align-items:center;gap:8px}
h2::before{content:"";width:3px;height:15px;border-radius:2px;background:var(--blue)}
.sub{color:var(--muted);font-size:12.5px;margin-top:4px}
.banner{background:linear-gradient(90deg,#12213a,#121b2a);border:1px solid var(--line);border-radius:var(--radius);padding:16px 20px;margin-bottom:16px;display:flex;justify-content:space-between;align-items:flex-start;gap:18px;flex-wrap:wrap}
.tag{display:inline-block;font-size:11px;padding:2px 9px;border-radius:999px;border:1px solid var(--line);color:var(--blue);background:rgba(90,169,255,.1);margin-right:6px}
.tag.warn{color:var(--amber);border-color:rgba(240,179,90,.45);background:rgba(240,179,90,.1)}
.tag.purple{color:var(--purple);border-color:rgba(167,139,250,.45);background:rgba(167,139,250,.1)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:10px;margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:12px 14px}
.kpi .lbl{font-size:11.5px;color:var(--muted)}
.kpi .val{font-size:22px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums}
.kpi .hint{font-size:11px;color:var(--dim);margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px 18px;margin-bottom:14px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:960px){.grid2{grid-template-columns:1fr}}
.notice{border-left:3px solid var(--amber);background:rgba(240,179,90,.07);padding:11px 14px;border-radius:0 8px 8px 0;color:var(--text);font-size:13px;margin-top:10px}
.notice.blue{border-left-color:var(--blue);background:rgba(90,169,255,.07)}
.bar-row{display:grid;grid-template-columns:120px 1fr 92px;align-items:center;gap:10px;margin:7px 0;font-size:12.5px}
.bar-track{height:10px;background:var(--card2);border-radius:999px;overflow:hidden}
.bar-fill{height:100%;border-radius:999px}
.bar-num{text-align:right;color:var(--muted)}
.chip{font-size:11px;padding:1px 7px;border-radius:6px;border:1px solid var(--line);color:var(--muted)}
.chip.b{color:var(--blue);border-color:rgba(90,169,255,.4);background:rgba(90,169,255,.08)}
.chip.a{color:var(--amber);border-color:rgba(240,179,90,.4);background:rgba(240,179,90,.08)}
.chip.p{color:var(--purple);border-color:rgba(167,139,250,.4);background:rgba(167,139,250,.08)}
.chip.s{color:var(--slate);border-color:rgba(142,163,192,.4);background:rgba(142,163,192,.08)}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{padding:8px 9px;border-bottom:1px solid var(--line2);text-align:right;white-space:nowrap}
th{color:var(--muted);font-weight:600;background:var(--card2);position:sticky;top:0}
th:first-child,td:first-child{text-align:left}
tbody tr{cursor:pointer}
tbody tr:hover{background:rgba(90,169,255,.06)}
.controls{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
select,button{background:var(--card2);color:var(--text);border:1px solid var(--line);border-radius:7px;padding:5px 10px;font-size:12.5px;cursor:pointer}
button.on{border-color:var(--blue);color:var(--blue)}
.drawer{position:fixed;right:0;top:0;bottom:0;width:min(520px,94vw);background:#0e1725;border-left:1px solid var(--line);box-shadow:-16px 0 48px rgba(0,0,0,.5);padding:20px 22px;overflow-y:auto;display:none;z-index:20}
.drawer.open{display:block}
.drawer h3{font-size:17px;margin-bottom:4px}
.close{float:right;background:transparent;border:1px solid var(--line);border-radius:7px;padding:3px 9px;color:var(--muted)}
.kv{display:grid;grid-template-columns:130px 1fr;gap:7px 10px;margin-top:14px;font-size:12.5px}
.kv .k{color:var(--muted)}
.kv .v{text-align:right;word-break:break-word}
.explain{background:var(--card2);border:1px solid var(--line);border-radius:9px;padding:12px;margin-top:14px;font-size:12.5px;line-height:1.7}
.check{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid var(--line2);padding:7px 0;font-size:12.5px}
.check .ok{color:var(--blue);font-weight:650}
.check .bad{color:var(--up);font-weight:650}
.gap{border:1px dashed var(--line);border-radius:9px;padding:10px 12px;margin-bottom:8px;background:var(--card2)}
.gap .g-h{display:flex;justify-content:space-between;gap:10px;align-items:center}
.gap .g-b{color:var(--muted);font-size:12px;margin-top:5px}
footer{color:var(--dim);font-size:11.5px;margin-top:18px;border-top:1px solid var(--line2);padding-top:12px;word-break:break-all}
</style>
</head>
<body>
<div class="banner">
  <div>
    <h1>Radar v95 订单模拟与资金分配可解释面板 <span class="tag">隔离预览</span><span class="tag purple">只读真实数据</span></h1>
    <div class="sub" id="subLine"></div>
  </div>
  <div style="font-size:12px;color:var(--muted);text-align:right">
    <div id="srcLine"></div>
    <div id="checkLine" style="margin-top:4px"></div>
  </div>
</div>

<div class="kpis" id="kpis"></div>

<div class="card">
  <h2>口径声明：全量统计 ≠ 逐笔明细</h2>
  <div id="scopeNotice"></div>
  <div class="notice blue" id="navNotice"></div>
</div>

<div class="grid2">
  <div class="card">
    <h2>全量订单状态分布（40,212 笔 · 五类计数合计）</h2>
    <div id="statusBars"></div>
  </div>
  <div class="card">
    <h2>逐笔样本成交阻断原因（仅样本口径）</h2>
    <div id="reasonBars"></div>
    <div class="notice" id="capitalNotice"></div>
  </div>
</div>

<div class="card">
  <h2>逐笔订单明细 · 真实抽样（点击任一行查看完整解释与续挂过程）</h2>
  <div class="controls">
    <label>持有期 <select id="fHold"><option value="">全部</option><option value="5">5 日</option><option value="20">20 日</option></select></label>
    <label>状态 <select id="fStatus"><option value="">全部</option></select></label>
    <label>原因 <select id="fReason"><option value="">全部</option></select></label>
    <span class="chip" id="rowCount"></span>
  </div>
  <div style="overflow:auto;max-height:460px">
    <table>
      <thead><tr><th>代码 / 名称</th><th>持有</th><th>状态</th><th>入场日</th><th>目标金额</th><th>实际买入</th><th>未分配金额</th><th>买入成交率</th><th>阻断原因</th><th>卖出天数</th><th>期末市值</th></tr></thead>
      <tbody id="rows"></tbody>
    </table>
  </div>
</div>

<div class="grid2">
  <div class="card">
    <h2>订单对账与逐日 NAV 勾稽汇总</h2>
    <div id="reconBox"></div>
  </div>
  <div class="card">
    <h2>内核自检（9 项 · 证据来源分级）</h2>
    <div id="checkBox"></div>
  </div>
</div>

<div class="card">
  <h2>源数据未落盘字段（不得伪造）</h2>
  <div id="gapBox"></div>
</div>

<footer id="footer"></footer>

<div class="drawer" id="drawer">
  <button class="close" id="closeDrawer">关闭</button>
  <h3 id="dTitle"></h3>
  <div class="sub" id="dSub"></div>
  <div class="explain" id="dExplain"></div>
  <div class="explain" id="dCarry"></div>
  <div class="kv" id="dKV"></div>
</div>

<script>
__CORE_JS__
</script>
<script>
var PAYLOAD = __PAYLOAD_JSON__;
var ORIGINAL_PAYLOAD_JSON = JSON.stringify(PAYLOAD);
var R = OS.compute(PAYLOAD);
var S = PAYLOAD.samples || [];
function $(id){return document.getElementById(id)}
function esc(s){return String(s==null?'--':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;')}
function statusChip(st){
  var m={filled:['b','chip b'],partial:['a','chip a'],unfilled_buy:['p','chip p'],unresolved_exit:['a','chip a'],data_end_open:['s','chip s']};
  var x=m[st]||['s','chip s'];return '<span class="'+x[1]+'">'+esc(OS.STATUS_LABEL[st]||st)+'</span>';
}
function colorOf(st){
  return {filled:'var(--blue)',partial:'var(--amber)',unfilled_buy:'var(--purple)',unresolved_exit:'var(--amber)',data_end_open:'var(--slate)'}[st]||'var(--slate)';
}
var sc = R.status_counts || {}, total = R.total_orders;
var kpis = [
  ['总订单数（全量）', OS.int(total), 'holds 5 / 20 · full_realistic'],
  ['完全成交 filled', OS.int(sc.filled), OS.pct(100*sc.filled/total)],
  ['部分成交 partial', OS.int(sc.partial), OS.pct(100*sc.partial/total)],
  ['未成交买单 unfilled_buy', OS.int(sc.unfilled_buy), OS.pct(100*sc.unfilled_buy/total)],
  ['未解决卖出 unresolved_exit', OS.int(sc.unresolved_exit), OS.pct(100*sc.unresolved_exit/total)],
  ['数据末日仍持仓', OS.int(sc.data_end_open), 'pending_exit ' + OS.int(PAYLOAD.scope.pending_exit_count)],
  ['资金受限批次', OS.int(PAYLOAD.scope.capital_blocked_batches), '真实为 0 · 不编造'],
  ['订单对账', PAYLOAD.order_reconciliation.allPass?'PASS':'FAIL', '上游已落盘 '+OS.int(PAYLOAD.order_reconciliation.orders_checked)+' 笔全检']
];
$('kpis').innerHTML = kpis.map(function(k){
  return '<div class="kpi"><div class="lbl">'+esc(k[0])+'</div><div class="val mono">'+esc(k[1])+'</div><div class="hint">'+esc(k[2])+'</div></div>';
}).join('');
$('subLine').textContent = '数据日口径：radar_v95_exec.py v95.2.1 逐笔订单状态机 · 全量统计 ' + OS.int(total) +
  ' 笔 / 逐笔抽样 ' + R.sample_count + ' 条（原始 ' + PAYLOAD.sample_stats.raw_rows + ' 行去重）';
$('srcLine').textContent = '来源：' + PAYLOAD.meta.source_path;
$('checkLine').textContent = '内核自检 ' + R.checks_pass + '/' + R.checks_total + ' PASS · 源 SHA256 ' + PAYLOAD.meta.source_sha256.slice(0,16) + '…';

$('scopeNotice').innerHTML = '<div class="notice">源文件 <b>只落盘全量状态计数与逐笔抽样</b>：' +
  OS.int(total) + ' 笔为全量统计；逐笔明细表为 <b>' + R.sample_count + ' 条真实抽样（' +
  PAYLOAD.sample_stats.raw_rows + ' 行按「样本去重键」(hold, code, entryDate, status, exitStartDate) 去重）</b>，' +
  '<b>不可作为全量订单查询</b>；该键为样本去重键，非源数据全局唯一订单 ID。所有汇总数值均可追溯至源文件，未作插值或重算。</div>';
var navR = (PAYLOAD.order_reconciliation && PAYLOAD.order_reconciliation.navReconciliation) || {};
$('navNotice').innerHTML = '<b>逐日 NAV / 现金 / 持仓变化：源数据未落盘（NOT_AVAILABLE_IN_SOURCE）</b>，因此本页不绘制逐日曲线。' +
  '真实勾稽汇总：' + Object.keys(navR).map(function(h){
    var x=navR[h];return '持有 '+h+' 日：'+OS.int(x.nDays)+' 个交易日，NAV=现金+持仓 '+(x.navEqualsCashPlusPos?'成立':'不成立')+
    '，最大残差 '+x.maxNavResidual+'，最低现金 '+OS.money(x.minCash)+'，现金非负 '+(x.cashNonNegative?'是':'否');
  }).join('；') + '。';

$('statusBars').innerHTML = ['filled','partial','unfilled_buy','unresolved_exit','data_end_open'].map(function(k){
  var n=sc[k]||0,p=total?100*n/total:0;
  return '<div class="bar-row"><span>'+esc(OS.STATUS_LABEL[k])+'</span><div class="bar-track"><div class="bar-fill" style="width:'+p.toFixed(3)+'%;background:'+colorOf(k)+'"></div></div><span class="bar-num mono">'+OS.int(n)+' · '+OS.pct(p)+'</span></div>';
}).join('') + '<div class="sub" style="margin-top:10px">按持有期：' +
  Object.keys(PAYLOAD.scope.counts_by_hold||{}).map(function(h){
    var ch=PAYLOAD.scope.counts_by_hold[h];return 'hold='+h+'（filled '+OS.int(ch.filled)+' / partial '+OS.int(ch.partial)+' / unfilled_buy '+OS.int(ch.unfilled_buy)+' / unresolved_exit '+OS.int(ch.unresolved_exit)+' / data_end_open '+OS.int(ch.data_end_open)+'）';
  }).join('；') + '</div>';

var rb = R.sample_blocked_reasons || {};
var rkeys = Object.keys(rb);
$('reasonBars').innerHTML = (rkeys.length ? rkeys.map(function(k){
  var n=rb[k],p=R.sample_count?100*n/R.sample_count:0;
  return '<div class="bar-row"><span style="font-size:12px">'+esc(k)+'</span><div class="bar-track"><div class="bar-fill" style="width:'+p.toFixed(2)+'%;background:var(--purple)"></div></div><span class="bar-num mono">'+n+' 条样本</span></div>' +
    '<div class="sub" style="margin:0 0 8px 130px">'+esc(OS.BLOCK_TEXT[k]||k)+'</div>';
}).join('') : '<div class="sub">样本中无阻断原因记录</div>') +
  '<div class="sub" style="margin-top:8px">样本部分成交 ' + (R.sample_by_status.partial||0) + ' 条，其中多日卖出续挂 ' + R.multi_sell_days + ' 条；未成交买单样本 ' + (R.sample_by_status.unfilled_buy||0) + ' 条，全部有真实阻断原因。</div>';
$('capitalNotice').innerHTML = '<b>资金受限批次：' + OS.int(PAYLOAD.scope.capital_blocked_batches) + '</b>（capitalBlockedBatches 数组长度 ' +
  PAYLOAD.capital_blocked_batches.length + '）。真实数据中无资金不足案例，页面不虚构资金约束订单。';

var fHold=$('fHold'), fStatus=$('fStatus'), fReason=$('fReason');
Object.keys(OS.STATUS_LABEL).forEach(function(k){var o=document.createElement('option');o.value=k;o.textContent=OS.STATUS_LABEL[k];fStatus.appendChild(o)});
Object.keys(rb).forEach(function(k){var o=document.createElement('option');o.value=k;o.textContent=k;fReason.appendChild(o)});

function unallocated(o){
  var t=Number(o.target_amount||0), b=Number(o.buy_amount||0);
  return (t>b?t-b:0);
}
function renderRows(){
  var h=fHold.value, st=fStatus.value, rs=fReason.value;
  var list=S.filter(function(o){
    return (!h||String(o.hold)===h)&&(!st||o.status===st)&&(!rs||o.buy_blocked===rs);
  });
  $('rowCount').textContent='显示 '+list.length+' / '+S.length+' 条真实抽样';
  $('rows').innerHTML=list.map(function(o,i){
    var mv=(o.unresolved_market_value||0)+(o.data_end_open_market_value||0);
    return '<tr data-i="'+i+'"><td class="mono">'+esc(o.code)+' '+esc(o.name)+'</td><td>'+o.hold+'日</td><td>'+statusChip(o.status)+'</td>'+
      '<td class="mono">'+esc(o.entryDate||'--')+'</td><td class="mono">'+OS.money(o.target_amount)+'</td>'+
      '<td class="mono">'+OS.money(o.buy_amount)+'</td><td class="mono">'+OS.money(unallocated(o))+'</td>'+
      '<td class="mono">'+OS.pct(Number(o.buy_fill_ratio||0)*100)+'</td><td>'+(o.buy_blocked?'<span class="chip p">'+esc(o.buy_blocked)+'</span>':'<span class="chip s">—</span>')+'</td>'+
      '<td class="mono">'+((o.sell_days||[]).length)+'</td><td class="mono">'+(mv>0?OS.money(mv):'--')+'</td></tr>';
  }).join('');
  Array.prototype.forEach.call($('rows').querySelectorAll('tr'),function(tr){
    tr.onclick=function(){openDrawer(list[Number(tr.getAttribute('data-i'))])};
  });
}
function openDrawer(o){
  $('dTitle').textContent=o.code+' · '+o.name;
  $('dSub').textContent='持有 '+o.hold+' 日 · '+OS.STATUS_LABEL[o.status]+' · '+esc(o.board||'')+' · 入场 '+esc(o.entryDate||'--');
  $('dExplain').innerHTML='<b>为什么成交 / 未成交</b><br>'+esc(OS.reasonText(o))+
    '<br><br><b>资金分配</b>：目标 '+OS.money(o.target_amount)+'（'+OS.int(o.target_shares)+' 股）→ 实际买入 '+OS.money(o.buy_amount)+
    '（'+OS.int(o.filled_buy_shares)+' 股 @ '+OS.money(o.buy_price)+'）→ 未分配 '+OS.money(unallocated(o))+
    '；买入成交率 '+OS.pct(Number(o.buy_fill_ratio||0)*100)+'；T+1 校验 '+(o.tPlus1Ok?'通过':'未通过');
  $('dCarry').innerHTML='<b>卖出续挂过程</b><br>'+esc(OS.sellCarry(o))+
    '<br>卖出金额 '+OS.money(o.sell_amount)+' · 已卖 '+OS.int(o.filled_sell_shares)+' 股 · 剩余 '+OS.int(o.remaining_shares)+' 股';
  var kv=[['计划退出日',o.exitStartDate],['实际退出日',o.exitDate],['卖出成交率',OS.pct(Number(o.sell_fill_ratio||0)*100)],
    ['未解决股数/市值',OS.int(o.unresolved_shares)+' / '+OS.money(o.unresolved_market_value)],
    ['未解决天数',o.unresolved_days],['持仓阶段',o.open_phase],['数据末日股数/市值',OS.int(o.data_end_open_shares)+' / '+OS.money(o.data_end_open_market_value)],
    ['持仓天数 / 待退出天数',o.open_position_days+' / '+o.pending_exit_days],['期末盯市价',OS.money(o.mark_price_end)],
    ['样本来源类别',(o._source_buckets||[]).join(', ')]];
  $('dKV').innerHTML=kv.map(function(p){return '<div class="k">'+esc(p[0])+'</div><div class="v mono">'+esc(p[1])+'</div>'}).join('');
  $('drawer').classList.add('open');
}
[fHold,fStatus,fReason].forEach(function(el){el.onchange=renderRows});
$('closeDrawer').onclick=function(){$('drawer').classList.remove('open')};
renderRows();

var recon=PAYLOAD.order_reconciliation||{};
var vio=recon.violations||{};
$('reconBox').innerHTML='<div class="sub" style="margin-bottom:10px">上游已落盘验证结果（非本面板逐笔复算）：核对 '+OS.int(recon.orders_checked)+' 笔 · 容差 ±'+recon.tolerance_abs+' 元 · allPass = <b>'+(recon.allPass?'true':'false')+'</b></div>'+
  Object.keys(vio).map(function(k){
    return '<div class="check"><span class="mono">'+esc(k)+'</span><span class="'+(vio[k]===0?'ok':'bad')+'">'+vio[k]+'</span></div>';
  }).join('')+'<div class="sub" style="margin-top:10px">规则：'+esc((recon.rules||[]).join(' ｜ '))+'</div>';

$('checkBox').innerHTML='<div class="sub" style="margin-bottom:10px"><b>证据来源区分：</b>' +
  'C01–C06、C09 为<b>本面板独立验证</b>（基于落盘快照的计数、整手、金额勾稽、样本原因与续挂记录）；' +
  'C07、C08 为<b>上游已落盘验证结果</b>（核对 radar_v95_exec.py 落盘的全量对账摘要与逐日 NAV 勾稽汇总）。' +
  '本面板不持有全量逐笔订单与逐日 NAV 数组，故不构成全量逐笔独立复算或净值曲线还原；1% 参与率亦沿用上游规则，未逐笔独立复算。</div>' +
  R.checks.map(function(c){
  return '<div class="check"><span>'+esc(c.id+' · '+c.label)+'</span><span class="'+(c.pass?'ok':'bad')+'">'+(c.pass?'PASS':'FAIL')+'</span></div>'+
    '<div class="sub" style="margin:-4px 0 6px">'+esc(c.detail)+'</div>';
}).join('');

$('gapBox').innerHTML=R.data_gaps.map(function(g){
  return '<div class="gap"><div class="g-h"><b>'+esc(g.field)+'</b><span class="chip a">'+esc(g.status)+'</span></div>'+
    '<div class="g-b">'+esc(g.detail)+'<br><b>页面处理：</b>'+esc(g.impact)+'</div></div>';
}).join('');

$('footer').innerHTML='真实数据来源：'+esc(PAYLOAD.meta.source_path)+'<br>SHA256：'+esc(PAYLOAD.meta.source_sha256)+
  '<br>文件大小：'+OS.int(PAYLOAD.meta.source_bytes)+' bytes · 构建于 '+esc(PAYLOAD.meta.built_at)+
  '<br>边界：'+esc(PAYLOAD.meta.production_boundary)+
  '<br>本页仅呈现「生产运行/订单模拟稳定性与勾稽」，<b>不代表策略收益有效性验证</b>。';
window.__RADAR_ORDER_SIM__={R:R,sourceSha:PAYLOAD.meta.source_sha256,payloadIntact:(JSON.stringify(PAYLOAD)===ORIGINAL_PAYLOAD_JSON)};
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
