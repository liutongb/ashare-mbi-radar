# -*- coding: utf-8 -*-
"""四模块数据状态与日期对齐面板 — 只读快照构建器（隔离预览，不写生产）。

读取妙法生产缓存的 4 个模块 JSON 与基准日线末日，计算 SHA256 与元数据，
生成自包含单文件 alignment_panel.html（内嵌 alignment_core.js + 真实快照 +
演示场景），并输出 alignment_data.json 供验收脚本核对。

严禁：修改 data/*.json、调用重建、写入生产 web/、重启 8899。
"""
import argparse
import datetime
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MIAOFA = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
DATA = os.path.join(MIAOFA, "data")
BENCH_DAY = r"C:/new_tdx_mock/vipdoc/sh/lday/sh000300.day"

MODULES = [
    ("rrg_a", "RRG A", "rrg_a_000300.json", "/api/rrg?mode=a&bench=000300"),
    ("rrg_b", "RRG B", "rrg_b_880008.json", "/api/rrg?mode=b&bench=880008"),
    ("sector_breadth", "行业广度", "sector_breadth.json", "/api/sector/breadth"),
    ("industry_leadership", "行业领导力", "industry_leadership.json", "/api/industry/leadership?read_only=1"),
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_last_trade_date(path):
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        f.seek(max(0, os.path.getsize(path) - 32))
        rec = f.read(32)
    if len(rec) < 4:
        return ""
    return str(struct.unpack_from("<I", rec, 0)[0])


def age_text(gen):
    if not gen:
        return "--"
    try:
        t = datetime.datetime.strptime(str(gen)[:19], "%Y-%m-%d %H:%M:%S")
        sec = max(0, int((datetime.datetime.now() - t).total_seconds()))
    except Exception:
        return "--"
    if sec < 90:
        return "%d 秒" % sec
    if sec < 5400:
        return "%.1f 分钟" % (sec / 60.0)
    if sec < 129600:
        return "%.1f 小时" % (sec / 3600.0)
    return "%.1f 天" % (sec / 86400.0)


def preview_items(key, d):
    """每个模块的独立预览摘要（仅取快照已有字段，不造指标）。"""
    if key in ("rrg_a", "rrg_b"):
        items = d.get("items") or []
        top = sorted(items, key=lambda x: (x.get("rr") or 0), reverse=True)[:5]
        return {
            "columns": ["板块", "组", "RR", "RM", "象限"],
            "rows": [[x.get("name"), x.get("group") or "--", x.get("rr"), x.get("rm"), x.get("quad_cn")]
                     for x in top],
            "stats": d.get("stats") or {},
            "extra": {
                "基准": d.get("bench"),
                "板块数": d.get("n"),
                "缓存版本": d.get("cache_version"),
                "缓存命中": d.get("cached"),
                "轮动进入/退出": (d.get("rotation") or {}),
            },
        }
    if key == "sector_breadth":
        rows = d.get("rows") or []
        # 只取可判定的行业/概念行，展示前 5 个（按 adv-dec 排序，非结论）
        cand = [r for r in rows if r.get("cat") not in ("other", "geo") and r.get("verdict") == "ok"]
        cand = sorted(cand, key=lambda x: ((x.get("adv") or 0) - (x.get("dec") or 0)), reverse=True)[:5]
        return {
            "columns": ["板块", "涨/跌", "RPS20", "Stage2占比", "判定"],
            "rows": [[r.get("name"), "%s / %s" % (r.get("adv"), r.get("dec")),
                      r.get("rps20"), r.get("s2_ratio"), r.get("verdict")] for r in cand],
            "stats": d.get("verdict_counts") or {},
            "extra": {
                "来源": d.get("source"),
                "报价源": d.get("quote_source"),
                "股票总数": d.get("stocks_total"),
                "有效报价": d.get("stocks_quote"),
                "陈旧报价": d.get("stocks_stale"),
                "行业/概念数": "%s / %s" % (d.get("n_industry"), d.get("n_concept")),
                "本地日 / TQ日 / 行业RPS日": "%s / %s / %s" % (
                    d.get("date_local"), d.get("date_tq"), d.get("sector_rps_date")),
            },
        }
    # industry_leadership
    items = d.get("items") or []
    top = sorted(items, key=lambda x: (x.get("rank") or 999), reverse=False)[:5]
    return {
        "columns": ["板块", "排名", "RR", "RM", "象限", "矩阵"],
        "rows": [[x.get("name"), x.get("rank"), x.get("rr"), x.get("rm"),
                  x.get("quad_cn"), x.get("matrix_label")] for x in top],
        "stats": {},
        "extra": {
            "基准": d.get("bench"),
            "板块数": d.get("n"),
            "目标日 / Qbars日 / RRG日 / 广度日": "%s / %s / %s / %s" % (
                d.get("target_date"), d.get("qbars_date"), d.get("rrg_date"), d.get("breadth_date")),
            "内部 date_aligned": d.get("date_aligned"),
            "成分股总数/有效/停牌/缺失": "%s / %s / %s / %s" % (
                d.get("stocks_total"), d.get("stocks_valid"),
                d.get("stocks_suspended"), d.get("stocks_missing")),
            "引擎版本": d.get("engine_version"),
        },
    }


def build_payload():
    before = {fn: sha256(os.path.join(DATA, fn)) for _, _, fn, _ in MODULES}
    modules = []
    for key, label, fn, api in MODULES:
        p = os.path.join(DATA, fn)
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        modules.append({
            "key": key,
            "name": label,
            "file": "data/" + fn,
            "api": api,
            "ok": d.get("ok") is True,
            "date": str(d.get("date") or ""),
            "generated_at": d.get("generated_at") or "",
            "age_text": age_text(d.get("generated_at")),
            "sha256": before[fn],
            "mtime": datetime.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M:%S"),
            "preview": preview_items(key, d),
        })
    after = {fn: sha256(os.path.join(DATA, fn)) for _, _, fn, _ in MODULES}
    assert before == after, "production cache changed during read"
    ref = read_last_trade_date(BENCH_DAY)
    return {
        "schema": "four_module_alignment_preview_v1",
        "isolated": True,
        "production_written": False,
        "built_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "reference_trade_date": ref,
        "reference_source": "C:/new_tdx_mock/vipdoc/sh/lday/sh000300.day 最后一根日线",
        "reference_note": "参考交易日来自基准指数日线末日；模块落后该日即标 STALE，模块间日期不同即标 MISALIGNED。",
        "modules": modules,
        "read_only_sha256": before,
    }


def make_html(payload, core_js):
    data_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    core_js = core_js.replace("</script>", "<\\/script>")
    return r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>四模块数据状态与日期对齐面板 · 隔离预览</title>
<style>
/* 单一色源：状态仅用蓝/琥珀/紫/灰，红绿保留给价格涨跌方向（A股红涨绿跌） */
:root{
  --bg:#0a111c; --panel:#101926; --panel-2:#0d1623; --border:#223044;
  --text:#d6e1ec; --strong:#eef5fb; --muted:#94a3b8; --dim:#64748b;
  --aligned:#38bdf8; --aligned-bg:rgba(56,189,248,.13); --aligned-bd:rgba(56,189,248,.42);
  --misaligned:#fbbf24; --misaligned-bg:rgba(251,191,36,.13); --misaligned-bd:rgba(251,191,36,.42);
  --stale:#a78bfa; --stale-bg:rgba(167,139,250,.13); --stale-bd:rgba(167,139,250,.42);
  --up:#f87171; --down:#4ade80;
  --mono:ui-monospace,SFMono-Regular,Consolas,"Liberation Mono",monospace;
}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 15% -10%,#16263c 0%,var(--bg) 58%);
  color:var(--text);font:13px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;padding:22px}
.wrap{max-width:1280px;margin:0 auto}
.top{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin-bottom:16px;padding-bottom:14px;border-bottom:1px solid var(--border)}
.title{font-size:20px;font-weight:700;letter-spacing:.4px;color:var(--strong)}
.sub{color:var(--muted);font-size:12px;width:100%}
.badge{display:inline-flex;align-items:center;gap:6px;padding:3px 11px;border-radius:999px;font-size:11px;font-weight:700;letter-spacing:.4px;border:1px solid;white-space:nowrap}
.badge.ALIGNED{color:var(--aligned);background:var(--aligned-bg);border-color:var(--aligned-bd)}
.badge.MISALIGNED{color:var(--misaligned);background:var(--misaligned-bg);border-color:var(--misaligned-bd)}
.badge.STALE{color:var(--stale);background:var(--stale-bg);border-color:var(--stale-bd)}
.badge.iso{color:var(--muted);border-color:var(--border);background:rgba(51,65,85,.35);font-weight:600}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor;display:inline-block}
.spacer{flex:1}
.scen{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.scen button{background:var(--panel-2);color:var(--muted);border:1px solid var(--border);border-radius:6px;
  padding:5px 10px;font-size:11px;cursor:pointer;transition:.15s}
.scen button:hover{border-color:var(--aligned-bd);color:var(--strong)}
.scen button.on{background:var(--aligned-bg);border-color:var(--aligned-bd);color:var(--aligned);font-weight:600}
.gate{display:flex;gap:14px;align-items:flex-start;padding:14px 16px;border-radius:10px;margin-bottom:16px;
  background:var(--panel);border:1px solid var(--border);border-left:4px solid var(--misaligned)}
.gate.open{border-left-color:var(--aligned)}
.gate .icon{font-size:20px;line-height:1.2;color:var(--misaligned)}
.gate.open .icon{color:var(--aligned)}
.gate h2{margin:0 0 4px;font-size:15px;color:var(--strong)}
.gate p{margin:0;color:var(--muted);font-size:12px}
.gate .tag{margin-left:auto;color:var(--dim);font:11px var(--mono);white-space:nowrap}
.section-title{display:flex;align-items:baseline;gap:10px;margin:18px 0 10px}
.section-title b{font-size:14px;color:var(--strong)}
.section-title span{font-size:11px;color:var(--muted)}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.card{background:linear-gradient(180deg,var(--panel) 0%,var(--panel-2) 100%);border:1px solid var(--border);
  border-radius:10px;padding:13px 14px;position:relative;overflow:hidden}
.card:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--aligned)}
.card.MISALIGNED:before{background:var(--misaligned)}
.card.STALE:before{background:var(--stale)}
.card-head{display:flex;align-items:center;gap:8px;margin-bottom:10px}
.card-name{font-size:14px;font-weight:700;color:var(--strong)}
.card-key{font:10px var(--mono);color:var(--dim)}
.card-date{display:flex;align-items:baseline;gap:8px;margin:6px 0 2px}
.card-date .d{font:600 22px/1.2 var(--mono);color:var(--strong);letter-spacing:.5px}
.card-date .u{color:var(--muted);font-size:11px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:3px 8px;font-size:11px;margin:9px 0;color:var(--muted)}
.kv b{color:var(--text);font-weight:500;font-variant-numeric:tabular-nums;word-break:break-all}
.reason{margin:8px 0 10px;padding:6px 8px;border-radius:6px;font-size:11px;background:rgba(15,23,42,.7);
  border:1px solid var(--border);color:var(--muted)}
.card-foot{display:flex;align-items:center;gap:8px;margin-top:10px;padding-top:9px;border-top:1px solid var(--border)}
.view-btn{background:transparent;color:var(--aligned);border:1px solid var(--aligned-bd);border-radius:5px;
  padding:3px 9px;font-size:11px;cursor:pointer}
.view-btn:hover{background:var(--aligned-bg)}
.sha{font:10px var(--mono);color:var(--dim);margin-left:auto}
.strip{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:13px 16px}
.strip-axis{display:flex;align-items:center;gap:14px;margin-bottom:10px;font-size:11px;color:var(--muted)}
.strip-axis .ref{color:var(--strong);font-weight:600;font-family:var(--mono)}
.track{display:flex;align-items:center;gap:0;position:relative;min-height:40px}
.pill-row{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.pill{font:11px var(--mono);padding:3px 8px;border-radius:5px;border:1px solid var(--border);background:var(--panel-2);color:var(--text)}
.pill.ALIGNED{border-color:var(--aligned-bd);color:var(--aligned);background:var(--aligned-bg)}
.pill.MISALIGNED{border-color:var(--misaligned-bd);color:var(--misaligned);background:var(--misaligned-bg)}
.pill.STALE{border-color:var(--stale-bd);color:var(--stale);background:var(--stale-bg)}
.timeline{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-top:8px}
.tl-col{border:1px solid var(--border);border-radius:8px;padding:9px 11px;background:var(--panel-2)}
.tl-col .tl-d{font:600 13px var(--mono);color:var(--strong);display:flex;align-items:center;gap:6px}
.tl-col .tl-lag{font-size:10px;color:var(--dim);margin-left:auto}
.tl-col .tl-mods{margin-top:6px;display:flex;flex-wrap:wrap;gap:5px}
.tl-mod{font-size:11px;padding:2px 7px;border-radius:4px;border:1px solid var(--border);color:var(--text)}
.cond-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-top:10px}
.cond{background:var(--panel-2);border:1px solid var(--border);border-radius:8px;padding:10px 12px}
.cond .c-top{display:flex;align-items:center;gap:7px;font-size:12px;font-weight:600;color:var(--strong)}
.cond .c-mark{font:11px var(--mono);padding:1px 6px;border-radius:4px;border:1px solid}
.cond.pass .c-mark{color:var(--aligned);border-color:var(--aligned-bd);background:var(--aligned-bg)}
.cond.fail .c-mark{color:var(--misaligned);border-color:var(--misaligned-bd);background:var(--misaligned-bg)}
.cond .c-detail{font-size:11px;color:var(--muted);margin-top:5px;word-break:break-all}
.conclusion{margin-top:12px;padding:16px;border-radius:9px;border:1px dashed var(--border);background:rgba(15,23,42,.5);color:var(--muted)}
.conclusion.open{border-style:solid;border-color:var(--aligned-bd);background:var(--aligned-bg)}
.conclusion h3{margin:0 0 6px;font-size:14px;color:var(--strong)}
.conclusion.open h3{color:var(--aligned)}
.foot{margin-top:20px;padding-top:12px;border-top:1px solid var(--border);font-size:11px;color:var(--dim)}
.foot code{font-family:var(--mono);color:var(--muted)}
.modal-mask{position:fixed;inset:0;background:rgba(3,8,16,.75);display:none;align-items:center;justify-content:center;padding:20px;z-index:50}
.modal-mask.show{display:flex}
.modal{width:min(760px,100%);max-height:86vh;overflow:auto;background:var(--panel);border:1px solid var(--border);
  border-radius:12px;padding:18px 20px;box-shadow:0 24px 70px rgba(0,0,0,.55)}
.modal-head{display:flex;align-items:center;gap:10px;margin-bottom:12px}
.modal-head h3{margin:0;font-size:16px;color:var(--strong)}
.modal-head .x{margin-left:auto;background:transparent;border:1px solid var(--border);color:var(--muted);
  border-radius:5px;padding:2px 9px;cursor:pointer}
table{width:100%;border-collapse:collapse;font-size:11px;font-variant-numeric:tabular-nums;margin-top:10px}
th,td{padding:6px 8px;text-align:left;border-bottom:1px solid var(--border);white-space:nowrap}
th{color:var(--muted);font-weight:600;background:rgba(30,41,59,.5)}
.note{padding:8px 10px;border-radius:6px;background:rgba(30,41,59,.45);border:1px solid var(--border);
  font-size:11px;color:var(--muted);margin-top:10px}
.up{color:var(--up)} .down{color:var(--down)}
@media (max-width:1050px){.cards,.cond-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:620px){.cards,.cond-grid{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div class="title">四模块数据状态与日期对齐面板</div>
    <span id="globalBadge" class="badge">--</span>
    <span class="badge iso">隔离预览 · 未接入生产</span>
    <div class="spacer"></div>
    <div class="scen" id="scenBar">
      <button data-scen="real" class="on">真实快照</button>
      <button data-scen="aligned">演示：全部对齐</button>
      <button data-scen="stale">演示：全部过期</button>
      <button data-scen="partial">演示：单模块缺失</button>
    </div>
    <div class="sub" id="subline">--</div>
  </div>

  <div class="gate" id="gateBox">
    <div class="icon" id="gateIcon">!</div>
    <div><h2 id="gateTitle">--</h2><p id="gateReason">--</p></div>
    <div class="tag" id="gateTag">GATE: --</div>
  </div>

  <div class="section-title"><b>模块数据状态</b><span>每模块独立展示数据日、状态、更新时间；单模块异常不阻断其余模块独立查看</span></div>
  <div class="cards" id="cards"></div>

  <div class="section-title"><b>日期对齐轨道</b><span>同一数据日的模块归组；日期分歧一目了然</span></div>
  <div class="strip" id="strip"></div>

  <div class="section-title"><b>综合行业结论闸门</b><span>四条件全部通过才允许放行综合结论；其余模块仍可独立使用</span></div>
  <div class="cond-grid" id="conds"></div>
  <div class="conclusion" id="conclusion"></div>

  <div class="foot">
    <div id="footSrc">--</div>
    <div style="margin-top:4px">状态语义：<code>ALIGNED</code> 四模块数据日一致且等于参考交易日 ·
      <code>MISALIGNED</code> 模块间日期错位 · <code>STALE</code> 落后参考交易日或快照不可用。
      状态徽章仅用蓝/琥珀/紫，红绿仅保留给价格涨跌方向（A股红涨绿跌）。</div>
    <div style="margin-top:4px">生产接入映射（只读说明，未启用）：<code id="apiMap"></code></div>
  </div>
</div>

<div class="modal-mask" id="modalMask">
  <div class="modal">
    <div class="modal-head"><h3 id="mTitle">--</h3><span id="mBadge" class="badge">--</span>
      <button type="button" class="x" id="mClose">关闭</button></div>
    <div id="mBody"></div>
  </div>
</div>

<script>
/* ==== AlignmentCore (inline) ==== */
__CORE_JS__
/* ==== Payload ==== */
var PAYLOAD = __PAYLOAD_JSON__;
</script>
<script>
(function(){
  'use strict';
  var C = window.AlignmentCore;
  var S = 'real';
  function $(id){ return document.getElementById(id); }
  function esc(v){ return String(v==null?'':v).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function fmtNum(v){
    if(v==null||v===''||typeof v==='boolean') return '--';
    var n=Number(v); if(!isFinite(n)) return String(v);
    return (n>0?'+':'')+n.toFixed(2);
  }
  function scenarioPayload(name){
    var p = JSON.parse(JSON.stringify(PAYLOAD));
    if(name==='aligned'){
      var d = p.reference_trade_date;
      p.modules.forEach(function(m){ m.date=d; m.generated_at=p.built_at+' (演示)'; });
    } else if(name==='stale'){
      p.modules.forEach(function(m){ m.date='20261222'; });
    } else if(name==='partial'){
      p.modules[2].ok=false; p.modules[2].date=''; p.modules[2].generated_at='';
    }
    return p;
  }
  function render(){
    var p = scenarioPayload(S);
    var r = C.compute(p);
    window.__ALIGNMENT_RESULT__ = r;
    var demo = S!=='real';
    $('globalBadge').className = 'badge '+r.global_status;
    $('globalBadge').innerHTML = '<span class="dot"></span>'+r.global_status+' · '+r.global_status_cn;
    $('subline').textContent = '参考交易日 '+r.reference_trade_date+'（'+p.reference_source+'） · 构建于 '+p.built_at+
      ' · 四模块数据日 '+r.distinct_dates.join(' / ')+
      (demo?' · 当前为演示场景，非真实生产快照':' · 真实只读快照');
    var open = r.gate_open;
    $('gateBox').className = 'gate'+(open?' open':'');
    $('gateIcon').textContent = open?'✓':'!';
    $('gateTitle').textContent = open?'四模块对齐 · 综合行业结论已解锁':'综合结论暂不可用';
    $('gateReason').textContent = r.gate_reason;
    $('gateTag').textContent = 'GATE: '+(open?'OPEN':'LOCKED')+' / '+r.global_status;

    $('cards').innerHTML = r.modules.map(function(m){
      var d = m.norm_date ? m.norm_date.slice(0,4)+'-'+m.norm_date.slice(4,6)+'-'+m.norm_date.slice(6,8) : '--';
      var lag = m.days_behind_ref!=null ? ('落后参考日 '+m.days_behind_ref+' 个交易日') : '无法计算';
      return '<div class="card '+m.status+'" data-key="'+esc(m.key)+'">' +
        '<div class="card-head"><span class="card-name">'+esc(m.name)+'</span>' +
        '<span class="card-key">'+esc(m.key)+'</span>' +
        '<span class="badge '+m.status+'" style="margin-left:auto"><span class="dot"></span>'+m.status+'</span></div>' +
        '<div class="card-date"><span class="d">'+esc(d)+'</span><span class="u">数据日</span></div>' +
        '<div class="kv"><span>更新时间</span><b>'+esc(m.generated_at||'--')+'</b>' +
        '<span>快照年龄</span><b>'+esc(m.age_text||'--')+'</b>' +
        '<span>参考日差</span><b>'+esc(lag)+'</b>' +
        '<span>缓存文件</span><b>'+esc(m.file)+'</b></div>' +
        '<div class="reason">'+esc(m.reason)+'</div>' +
        '<div class="card-foot"><button type="button" class="view-btn" data-view="'+esc(m.key)+'">独立查看</button>' +
        '<span class="sha">sha '+esc((m.sha256||'').slice(0,10))+'</span></div></div>';
    }).join('');

    // 日期轨道
    var groups = {};
    r.modules.forEach(function(m){
      var k = m.norm_date || 'MISSING';
      if(!groups[k]) groups[k]=[];
      groups[k].push(m);
    });
    var keys = Object.keys(groups).sort(function(a,b){
      if(a==='MISSING') return 1; if(b==='MISSING') return -1; return a<b?1:-1;
    });
    $('strip').innerHTML = '<div class="strip-axis"><span>参考交易日</span><span class="ref">'+esc(r.reference_trade_date)+
      '</span><span>四模块最大数据日</span><span class="ref">'+esc(r.max_date||'--')+
      '</span><span>不同日期数</span><span class="ref">'+r.distinct_dates.length+'</span>'+
      (demo?'<span style="margin-left:auto;color:var(--misaligned)">演示场景</span>':'')+'</div>'+
      '<div class="timeline">'+keys.map(function(k){
        var ms = groups[k];
        var lag = k==='MISSING' ? '不可用' : (C.tradeDaysBetween(k,r.reference_trade_date)==null?'':('落后参考日 '+C.tradeDaysBetween(k,r.reference_trade_date)+' 日'));
        return '<div class="tl-col"><div class="tl-d">'+esc(k==='MISSING'?'日期缺失':k)+
          '<span class="tl-lag">'+esc(lag)+'</span></div><div class="tl-mods">'+
          ms.map(function(m){return '<span class="tl-mod '+m.status+'">'+esc(m.name)+'</span>';}).join('')+
          '</div></div>';
      }).join('')+'</div>';

    $('conds').innerHTML = r.conditions.map(function(c){
      return '<div class="cond '+(c.pass?'pass':'fail')+'"><div class="c-top"><span>'+esc(c.label)+
        '</span><span class="c-mark" style="margin-left:auto">'+(c.pass?'PASS':'FAIL')+'</span></div>'+
        '<div class="c-detail">'+esc(c.detail)+'</div></div>';
    }).join('');

    $('conclusion').className = 'conclusion'+(open?' open':'');
    $('conclusion').innerHTML = open
      ? '<h3>综合行业结论 · 允许展示</h3><div>四模块数据日已全部对齐至 '+esc(r.reference_trade_date)+
        '，且均通过 ok / 日期一致性 / 新鲜度条件。此处可接入行业综合结论视图（本隔离面板不生成交易结论）。</div>'
      : '<h3>综合行业结论 · 暂不可用（硬闸门已锁定）</h3><div>禁止把 '+
        esc(r.distinct_dates.length ? r.distinct_dates.join(' / ') : '--')+
        ' 的不同数据日模块合并成看似完整的行业综合结论。四个模块仍可分别点击「独立查看」使用各自快照。</div>';

    $('footSrc').textContent = '只读来源：'+p.modules.map(function(m){return m.file;}).join(' · ');
    $('apiMap').textContent = p.modules.map(function(m){return m.name+' → '+m.api;}).join(' | ');
  }
  function openModal(key){
    var p = scenarioPayload(S);
    var m = p.modules.filter(function(x){return x.key===key;})[0];
    if(!m) return;
    var ev = C.compute(p).modules.filter(function(x){return x.key===key;})[0];
    $('mTitle').textContent = m.name+' · 独立快照查看';
    $('mBadge').className = 'badge '+ev.status;
    $('mBadge').textContent = ev.status+' · '+ev.status_cn;
    var pv = m.preview||{};
    var h = '<div class="note">数据日 '+esc(ev.norm_date||'--')+' · 更新时间 '+esc(m.generated_at||'--')+
      ' · 文件 '+esc(m.file)+' · 相对状态：'+esc(ev.reason)+
      (S!=='real'?'（演示场景，非真实生产数据）':'')+'</div>';
    h += '<div class="kv" style="grid-template-columns:repeat(2,auto 1fr);gap:6px 10px;margin-top:10px">'+
      Object.keys(pv.extra||{}).map(function(k){return '<span>'+esc(k)+'</span><b>'+esc(pv.extra[k])+'</b>';}).join('')+'</div>';
    if(pv.stats && Object.keys(pv.stats).length){
      h += '<div class="note">快照内统计：'+Object.keys(pv.stats).map(function(k){
        return esc(k)+' <b>'+esc(typeof pv.stats[k]==='object'?JSON.stringify(pv.stats[k]):pv.stats[k])+'</b>';
      }).join(' · ')+'</div>';
    }
    if((pv.rows||[]).length){
      h += '<table><thead><tr>'+(pv.columns||[]).map(function(c){return '<th>'+esc(c)+'</th>';}).join('')+
        '</tr></thead><tbody>'+pv.rows.map(function(row){
          return '<tr>'+row.map(function(v){
            var cls = (typeof v==='number' && v!==0)?(v>0?'up':'down'):'';
            return '<td class="'+cls+'">'+esc(typeof v==='number'?fmtNum(v):v)+'</td>';
          }).join('')+'</tr>';
        }).join('')+'</tbody></table>';
      h += '<div class="note">上表仅取该模块快照已有字段做示例展示，不代表跨模块综合结论；数值颜色按 A 股红涨绿跌。</div>';
    }
    $('mBody').innerHTML = h;
    $('modalMask').classList.add('show');
  }
  $('scenBar').addEventListener('click',function(e){
    var b = e.target.closest?e.target.closest('button[data-scen]'):null;
    if(!b) return;
    S = b.getAttribute('data-scen');
    Array.prototype.forEach.call($('scenBar').querySelectorAll('button'),function(x){
      x.className = x===b?'on':'';
    });
    render();
  });
  $('cards').addEventListener('click',function(e){
    var b = e.target.closest?e.target.closest('button[data-view]'):null;
    if(b) openModal(b.getAttribute('data-view'));
  });
  $('mClose').addEventListener('click',function(){ $('modalMask').classList.remove('show'); });
  $('modalMask').addEventListener('click',function(e){ if(e.target===$('modalMask')) $('modalMask').classList.remove('show'); });
  render();
})();
</script>
</body>
</html>
""".replace("__CORE_JS__", core_js).replace("__PAYLOAD_JSON__", data_json)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "alignment_panel.html"))
    args = ap.parse_args()
    payload = build_payload()
    with open(os.path.join(HERE, "alignment_data.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    with open(os.path.join(HERE, "alignment_core.js"), "r", encoding="utf-8") as f:
        core_js = f.read()
    html = make_html(payload, core_js)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)
    print("BUILT", args.out, len(html), "bytes")
    print("REF", payload["reference_trade_date"])
    for m in payload["modules"]:
        print(" ", m["key"], m["ok"], m["date"], m["generated_at"], m["sha256"][:12])


if __name__ == "__main__":
    main()
