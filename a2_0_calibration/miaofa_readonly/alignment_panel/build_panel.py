# -*- coding: utf-8 -*-
"""F4.2 四模块数据合同与日期对齐面板 — 只读快照构建器（隔离预览，不写生产）。

从妙法生产缓存只读提取 4 个模块 JSON，构建完整数据合同：
  主日期 / 子日期与 internal_date_consistent / 新鲜度 / 质量状态与降级原因 /
  数据源与报价源 / 实际样本数与覆盖率 / 完整 SHA256。
生成自包含单文件 alignment_panel.html（内嵌 alignment_core.js + 真实快照 +
演示场景 + 完整审计抽屉），并输出 alignment_data.json 供独立验收。

严禁：修改 data/*.json、调用重建、写入生产 web/、重启 8899。
"""
import argparse
import datetime
import hashlib
import json
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
MIAOFA = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
DATA = os.path.join(MIAOFA, "data")
BENCH_DAY = r"C:/new_tdx_mock/vipdoc/sh/lday/sh000300.day"
CONTRACT_VERSION = "four_module_alignment_contract_v2"
MAX_AGE_SECONDS = 86400  # 24h 快照新鲜度窗口（隔离预览口径；非生产 600s 内存缓存 TTL）

MODULES = [
    ("rrg_a", "RRG A", "rrg_a_000300.json", "/api/rrg?mode=a&bench=000300"),
    ("rrg_b", "RRG B", "rrg_b_880008.json", "/api/rrg?mode=b&bench=880008"),
    ("sector_breadth", "行业广度", "sector_breadth.json", "/api/sector/breadth"),
    ("industry_leadership", "行业领导力", "industry_leadership.json", "/api/industry/leadership?read_only=1"),
]

SUB_DATE_FIELDS = {
    "rrg_a": [],
    "rrg_b": [],
    "sector_breadth": [
        ("date_local", "本地数据日"),
        ("date_tq", "TQ 行情日"),
        ("sector_rps_date", "行业 RPS 日"),
    ],
    "industry_leadership": [
        ("target_date", "目标日"),
        ("qbars_date", "Qbars 日"),
        ("rrg_date", "RRG 日"),
        ("breadth_date", "广度日"),
        ("data_quality.date", "质量块日期"),
        ("data_quality.rrg_date", "质量块 RRG 日"),
        ("data_quality.breadth_date", "质量块广度日"),
        ("fill_audit.audit_asof", "填充审计日"),
    ],
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dig(d, dotted):
    cur = d
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def norm_date(v):
    if v is None or isinstance(v, bool):
        return ""
    s = str(v).strip().replace("-", "").replace("/", "")
    return s if len(s) == 8 and s.isdigit() else ""


def read_last_trade_date(path):
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        f.seek(max(0, os.path.getsize(path) - 32))
        rec = f.read(32)
    return str(struct.unpack_from("<I", rec, 0)[0]) if len(rec) >= 4 else ""


def parse_ts(s):
    try:
        return datetime.datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def age_text(sec):
    if sec is None:
        return "--"
    s = abs(float(sec))
    if s < 90:
        return "%d 秒" % round(s)
    if s < 5400:
        return "%.1f 分钟" % (s / 60.0)
    if s < 129600:
        return "%.1f 小时" % (s / 3600.0)
    return "%.1f 天" % (s / 86400.0)


def build_contract(key, label, fn, api, d, built_at):
    primary = norm_date(d.get("date"))
    sub_dates = []
    for field, cn in SUB_DATE_FIELDS[key]:
        raw = dig(d, field)
        if raw is None:
            continue
        nd = norm_date(raw)
        sub_dates.append({
            "field": field, "label": cn, "raw": raw,
            "norm_date": nd, "valid": bool(nd),
            "matches_primary": bool(nd and primary and nd == primary),
        })

    dq = d.get("data_quality") or {}
    fa = d.get("fill_audit") or {}
    alerts = d.get("alerts") or {}
    internal_date_consistent = bool(primary) and all(x["valid"] and x["matches_primary"] for x in sub_dates)
    internal_date_mismatches = [x for x in sub_dates if not x["valid"] or not x["matches_primary"]]
    date_aligned_field = d.get("date_aligned", dq.get("date_aligned", None))

    # 样本与覆盖率（仅取真实字段，缺失记 None，绝不推算）
    stocks_total = d.get("stocks_total")
    stocks_valid = d.get("stocks_valid")
    stocks_quote = d.get("stocks_quote")
    stocks_stale = d.get("stocks_stale")
    stocks_suspended = d.get("stocks_suspended")
    stocks_missing = d.get("stocks_missing")
    flat_traded = dq.get("stocks_flat_traded")
    coverage_pct = None
    if isinstance(stocks_valid, (int, float)) and isinstance(stocks_total, (int, float)) and stocks_total > 0:
        coverage_pct = round(100.0 * stocks_valid / stocks_total, 2)
    elif isinstance(stocks_quote, (int, float)) and isinstance(stocks_total, (int, float)) and stocks_total > 0:
        coverage_pct = round(100.0 * stocks_quote / stocks_total, 2)

    samples = {
        "stocks_total": stocks_total, "stocks_valid": stocks_valid,
        "stocks_quote": stocks_quote, "stocks_stale": stocks_stale,
        "stocks_suspended": stocks_suspended, "stocks_missing": stocks_missing,
        "stocks_flat_traded": flat_traded,
        "pool_n": d.get("n"),
        "coverage_pct": coverage_pct,
        "coverage_basis": ("stocks_valid/stocks_total" if isinstance(stocks_valid, (int, float))
                           else ("stocks_quote/stocks_total" if isinstance(stocks_quote, (int, float)) else None)),
        "verdict_counts": d.get("verdict_counts"),
        "fill_audit": {
            "suspected_count": fa.get("suspected_count"),
            "confirmed_count": fa.get("confirmed_count"),
            "unconfirmed_count": fa.get("unconfirmed_count"),
            "excluded_count": fa.get("excluded_count"),
            "affected_codes": fa.get("affected_codes"),
            "recognition_basis": fa.get("recognition_basis"),
            "verification_source": fa.get("verification_source"),
            "audit_status": fa.get("audit_status"),
        } if fa else None,
    }

    sources = {
        "source": d.get("source"), "quote_source": d.get("quote_source"),
        "bench": d.get("bench"), "bench_name": d.get("bench_name"),
        "cache_version": d.get("cache_version"), "cached": d.get("cached"),
        "schema_version": d.get("schema_version"), "source_version": d.get("source_version"),
        "engine_version": d.get("engine_version"), "mode": d.get("mode_name") or d.get("mode"),
        "date_local": d.get("date_local"), "date_tq": d.get("date_tq"),
        "sector_rps_date": d.get("sector_rps_date"),
    }

    gen = d.get("generated_at")
    gt = parse_ts(gen)
    age_sec = None if gt is None else (built_at - gt).total_seconds()
    if gt is None:
        freshness_status = "INVALID"
    elif age_sec < -1:
        freshness_status = "FUTURE"
    elif age_sec > MAX_AGE_SECONDS:
        freshness_status = "EXPIRED"
    else:
        freshness_status = "FRESH"
    freshness = {
        "generated_at": gen, "built_at": built_at.strftime("%Y-%m-%d %H:%M:%S"),
        "age_seconds": None if age_sec is None else round(age_sec, 1),
        "age_text": age_text(age_sec),
        "max_age_seconds": MAX_AGE_SECONDS,
        "status": freshness_status,
        "policy": "隔离预览快照新鲜度窗口 24h；主闸门仍要求数据日等于参考交易日",
    }

    reasons = []
    if d.get("ok") is not True:
        reasons.append("ok 非 true")
    if not primary:
        reasons.append("主数据日缺失或非法")
    if not internal_date_consistent:
        reasons.append("内部子数据日期与主日期不一致：" + "、".join(
            "%s=%s" % (x["field"], x["raw"]) for x in internal_date_mismatches))
    if date_aligned_field is False:
        reasons.append("模块内部 date_aligned=false")
    if freshness_status != "FRESH":
        reasons.append("缓存新鲜度=" + freshness_status + "（" + str(freshness["age_text"]) + " > 24h 或时间非法）")
    if isinstance(stocks_stale, (int, float)) and stocks_stale > 0:
        reasons.append("存在 %s 条陈旧报价 stocks_stale>0" % stocks_stale)
    if isinstance(stocks_missing, (int, float)) and stocks_missing > 0:
        reasons.append("存在 %s 条缺失样本 stocks_missing>0" % stocks_missing)
    if coverage_pct is not None and coverage_pct < 99.0:
        reasons.append("有效样本覆盖率 %.2f%% < 99%%" % coverage_pct)
    if fa.get("unconfirmed_count"):
        reasons.append("TQ 前值填充疑似 %s 条未交叉验证（audit_status=%s）" % (
            fa.get("unconfirmed_count"), fa.get("audit_status")))
    if alerts.get("quality_warning"):
        reasons.append("alerts.quality_warning 为真")
    if isinstance((d.get("verdict_counts") or {}).get("unknown"), (int, float)) and (d.get("verdict_counts") or {}).get("unknown") > 0:
        reasons.append("verdict_counts.unknown>0")

    if d.get("ok") is not True or not primary or date_aligned_field is False or not internal_date_consistent:
        quality_status = "FAILED"
    elif reasons:
        quality_status = "DEGRADED"
    else:
        quality_status = "VERIFIED"

    quality = {
        "status": quality_status,
        "basis": [
            "ok=true", "主日期合法", "全部子日期与主日期一致",
            "date_aligned 非 false", "缓存新鲜度 FRESH", "无陈旧报价/缺失样本/覆盖率<99%/未确认疑似填充/质量告警",
        ],
        "reasons": reasons,
        "date_aligned_field": date_aligned_field,
        "warnings": d.get("warnings") or [],
    }

    p = os.path.join(DATA, fn)
    return {
        "key": key, "name": label, "file": "data/" + fn, "api": api,
        "ok": d.get("ok") is True,
        "date": primary,
        "generated_at": gen,
        "age_text": freshness["age_text"],
        "mtime": datetime.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M:%S"),
        "sha256": sha256(p),
        "contract_version": CONTRACT_VERSION,
        "sub_dates": sub_dates,
        "internal_date_consistent": internal_date_consistent,
        "internal_date_mismatches": internal_date_mismatches,
        "freshness": freshness,
        "quality": quality,
        "sources": sources,
        "samples": samples,
        "degradation_reasons": reasons,
        "preview": preview_items(key, d),
    }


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
        }
    if key == "sector_breadth":
        rows = d.get("rows") or []
        cand = [r for r in rows if r.get("cat") not in ("other", "geo") and r.get("verdict") == "ok"]
        cand = sorted(cand, key=lambda x: ((x.get("adv") or 0) - (x.get("dec") or 0)), reverse=True)[:5]
        return {
            "columns": ["板块", "涨/跌", "RPS20", "Stage2占比", "判定"],
            "rows": [[r.get("name"), "%s / %s" % (r.get("adv"), r.get("dec")),
                      r.get("rps20"), r.get("s2_ratio"), r.get("verdict")] for r in cand],
            "stats": d.get("verdict_counts") or {},
        }
    items = d.get("items") or []
    top = sorted(items, key=lambda x: (x.get("rank") or 999))[:5]
    return {
        "columns": ["板块", "排名", "RR", "RM", "象限", "矩阵"],
        "rows": [[x.get("name"), x.get("rank"), x.get("rr"), x.get("rm"),
                  x.get("quad_cn"), x.get("matrix_label")] for x in top],
        "stats": {},
    }


def build_payload():
    before = {fn: sha256(os.path.join(DATA, fn)) for _, _, fn, _ in MODULES}
    built_at = datetime.datetime.now().replace(microsecond=0)
    modules = []
    for key, label, fn, api in MODULES:
        with open(os.path.join(DATA, fn), "r", encoding="utf-8") as f:
            d = json.load(f)
        modules.append(build_contract(key, label, fn, api, d, built_at))
    after = {fn: sha256(os.path.join(DATA, fn)) for _, _, fn, _ in MODULES}
    assert before == after, "production cache changed during read"
    ref = read_last_trade_date(BENCH_DAY)
    return {
        "schema": "four_module_alignment_preview_v2",
        "contract_version": CONTRACT_VERSION,
        "freshness_policy": {"max_age_seconds": MAX_AGE_SECONDS,
                             "note": "隔离预览快照新鲜度窗口 24h，不替代生产 API 600s 内存缓存 TTL"},
        "isolated": True,
        "production_written": False,
        "built_at": built_at.strftime("%Y-%m-%d %H:%M:%S"),
        "reference_trade_date": ref,
        "reference_source": "C:/new_tdx_mock/vipdoc/sh/lday/sh000300.day 最后一根日线",
        "reference_note": "参考交易日来自基准指数日线末日；模块落后或晚于参考日、内部子日期不一致、缓存过期或质量降级均 fail-closed。",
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
<title>四模块数据状态与日期对齐面板 · F4.2 隔离预览</title>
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
.timeline{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-top:8px}
.tl-col{border:1px solid var(--border);border-radius:8px;padding:9px 11px;background:var(--panel-2)}
.tl-col .tl-d{font:600 13px var(--mono);color:var(--strong);display:flex;align-items:center;gap:6px}
.tl-col .tl-lag{font-size:10px;color:var(--dim);margin-left:auto}
.tl-col .tl-mods{margin-top:6px;display:flex;flex-wrap:wrap;gap:5px}
.tl-mod{font-size:11px;padding:2px 7px;border-radius:4px;border:1px solid var(--border);color:var(--text)}
.cond-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:10px}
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
.modal-mask{position:fixed;inset:0;background:rgba(3,8,16,.78);display:none;align-items:center;justify-content:center;padding:20px;z-index:50}
.modal-mask.show{display:flex}
.modal{width:min(900px,100%);max-height:88vh;overflow:auto;background:var(--panel);border:1px solid var(--border);
  border-radius:12px;padding:18px 20px;box-shadow:0 24px 70px rgba(0,0,0,.55)}
.modal-head{display:flex;align-items:center;gap:10px;margin-bottom:12px}
.modal-head h3{margin:0;font-size:16px;color:var(--strong)}
.modal-head .x{margin-left:auto;background:transparent;border:1px solid var(--border);color:var(--muted);
  border-radius:5px;padding:2px 9px;cursor:pointer}
.audit-sec{margin-top:14px;border-top:1px solid var(--border);padding-top:10px}
.audit-sec h4{margin:0 0 7px;font-size:12px;color:var(--strong)}
.audit-kv{display:grid;grid-template-columns:repeat(2,auto 1fr);gap:5px 10px;font-size:11px}
.audit-kv span{color:var(--muted)} .audit-kv b{color:var(--text);font-weight:500;word-break:break-all;font-variant-numeric:tabular-nums}
.audit-sha{font:10px var(--mono);color:var(--muted);background:var(--panel-2);border:1px solid var(--border);
  border-radius:6px;padding:7px 9px;word-break:break-all}
.subdate-row{display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px solid rgba(148,163,184,.1);font-size:11px}
.subdate-row .f{font-family:var(--mono);color:var(--muted);min-width:190px}
.subdate-row .v{font-family:var(--mono);color:var(--strong)}
.subdate-row .m{margin-left:auto;font-size:10px;font-family:var(--mono)}
.subdate-row .m.ok{color:var(--aligned)} .subdate-row .m.bad{color:var(--misaligned)}
.reason-list{margin:6px 0 0;padding-left:18px;font-size:11px;color:var(--muted)}
.reason-list li{margin:2px 0}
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
    <span class="badge iso">F4.2 隔离预览 · 未接入生产</span>
    <div class="spacer"></div>
    <div class="scen" id="scenBar">
      <button data-scen="real" class="on">真实快照</button>
      <button data-scen="aligned">演示：全部对齐</button>
      <button data-scen="stale">演示：全部过期</button>
      <button data-scen="partial">演示：单模块缺失</button>
      <button data-scen="internal">演示：内部子日期错位</button>
      <button data-scen="future">演示：未来日期</button>
    </div>
    <div class="sub" id="subline">--</div>
  </div>

  <div class="gate" id="gateBox">
    <div class="icon" id="gateIcon">!</div>
    <div><h2 id="gateTitle">--</h2><p id="gateReason">--</p></div>
    <div class="tag" id="gateTag">GATE: --</div>
  </div>

  <div class="section-title"><b>模块数据状态</b><span>主日期 / 内部一致性 / 新鲜度 / 质量状态逐项判定；单模块异常不阻断其余模块独立审计</span></div>
  <div class="cards" id="cards"></div>

  <div class="section-title"><b>日期对齐轨道</b><span>同一数据日的模块归组；日期分歧一目了然</span></div>
  <div class="strip" id="strip"></div>

  <div class="section-title"><b>综合行业结论闸门（fail-closed）</b><span>六项数据合同全部通过才放行；否则仅保留各模块独立查看</span></div>
  <div class="cond-grid" id="conds"></div>
  <div class="conclusion" id="conclusion"></div>

  <div class="foot">
    <div id="footSrc">--</div>
    <div style="margin-top:4px">状态语义：<code>ALIGNED</code> 主日期合法且等于参考交易日、子日期/新鲜度/质量全通过 ·
      <code>MISALIGNED</code> 主日期分歧或内部子日期不一致 · <code>STALE</code> 落后参考日/未来日/非法日/缓存过期/质量降级/ok=false。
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
/* ==== AlignmentCore (inline, F4.2) ==== */
__CORE_JS__
/* ==== Payload ==== */
var PAYLOAD = __PAYLOAD_JSON__;
var ORIGINAL_PAYLOAD_SNAPSHOT = JSON.stringify(PAYLOAD);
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
  function show(v){ return v===null||v===undefined||v===''?'--':String(v); }
  function scenarioPayload(name){
    var p = JSON.parse(ORIGINAL_PAYLOAD_SNAPSHOT);
    if(name==='aligned'){
      var d = p.reference_trade_date;
      p.modules.forEach(function(m){
        m.date=d; m.ok=true; m.generated_at=p.built_at+' (演示)';
        m.freshness.generated_at=m.generated_at; m.freshness.age_seconds=0; m.freshness.status='FRESH';
        m.sub_dates.forEach(function(x){ x.raw=d; x.norm_date=d; x.valid=true; x.matches_primary=true; });
        m.internal_date_consistent=true; m.internal_date_mismatches=[];
        m.quality.status='VERIFIED'; m.quality.reasons=[];
        m.degradation_reasons=[];
        if(m.samples.stocks_stale!=null) m.samples.stocks_stale=0;
        if(m.samples.stocks_missing!=null) m.samples.stocks_missing=0;
        if(m.samples.fill_audit) m.samples.fill_audit.unconfirmed_count=0;
      });
    } else if(name==='stale'){
      p.modules.forEach(function(m){ m.date='20261222'; });
    } else if(name==='partial'){
      p.modules[2].ok=false; p.modules[2].date=''; p.modules[2].generated_at='';
    } else if(name==='internal'){
      p.modules.forEach(function(m){ m.date=p.reference_trade_date; });
      p.modules[2].sub_dates.forEach(function(x){ if(x.field==='sector_rps_date'){ x.raw='20261227'; x.norm_date='20261227'; x.valid=true; x.matches_primary=false; } });
      p.modules[2].internal_date_consistent=false;
      p.modules[2].internal_date_mismatches=[p.modules[2].sub_dates.filter(function(x){return x.field==='sector_rps_date';})[0]];
    } else if(name==='future'){
      p.modules.forEach(function(m){ m.date=p.reference_trade_date; });
      p.modules[1].date='20261231';
    }
    return p;
  }
  function render(){
    var p = scenarioPayload(S);
    var r = C.compute(p);
    window.__ALIGNMENT_RESULT__ = r;
    window.__PAYLOAD_ISOLATED__ = (JSON.stringify(PAYLOAD)===ORIGINAL_PAYLOAD_SNAPSHOT);
    var demo = S!=='real';
    $('globalBadge').className = 'badge '+r.global_status;
    $('globalBadge').innerHTML = '<span class="dot"></span>'+r.global_status+' · '+r.global_status_cn;
    $('subline').textContent = '参考交易日 '+r.reference_trade_date+'（'+p.reference_source+'） · 构建于 '+p.built_at+
      ' · 合同 '+p.contract_version+' · 新鲜度窗口 '+p.freshness_policy.max_age_seconds+'s'+
      (demo?' · 当前为演示场景（内存克隆，真实快照未改动）':' · 真实只读快照');
    var open = r.gate_open;
    $('gateBox').className = 'gate'+(open?' open':'');
    $('gateIcon').textContent = open?'✓':'!';
    $('gateTitle').textContent = open?'四模块数据合同全通过 · 综合行业结论已解锁':'综合结论暂不可用';
    $('gateReason').textContent = r.gate_reason;
    $('gateTag').textContent = 'GATE: '+(open?'OPEN':'LOCKED')+' / '+r.global_status;

    $('cards').innerHTML = r.modules.map(function(m){
      var d = m.norm_date ? m.norm_date.slice(0,4)+'-'+m.norm_date.slice(4,6)+'-'+m.norm_date.slice(6,8) : '--';
      var lag = m.days_behind_ref!=null ? ('落后参考日 '+m.days_behind_ref+' 个交易日') : '无法计算';
      return '<div class="card '+m.status+'" data-key="'+esc(m.key)+'">' +
        '<div class="card-head"><span class="card-name">'+esc(m.name)+'</span>' +
        '<span class="card-key">'+esc(m.key)+'</span>' +
        '<span class="badge '+m.status+'" style="margin-left:auto"><span class="dot"></span>'+m.status+'</span></div>' +
        '<div class="card-date"><span class="d">'+esc(d)+'</span><span class="u">数据日 · '+esc(m.date_validity)+'</span></div>' +
        '<div class="kv"><span>更新日期</span><b>'+esc(m.generated_at||'--')+'</b>' +
        '<span>新鲜度</span><b>'+esc(m.freshness&&m.freshness.status||'--')+' · '+esc(m.age_text||'--')+'</b>' +
        '<span>内部子日期</span><b>'+esc(m.internal_date_consistent?'一致':'不一致')+'</b>' +
        '<span>质量状态</span><b>'+esc(m.quality&&m.quality.status||'--')+'</b>' +
        '<span>参考日差</span><b>'+esc(lag)+'</b></div>' +
        '<div class="reason">'+esc(m.reason)+'</div>' +
        '<div class="card-foot"><button type="button" class="view-btn" data-view="'+esc(m.key)+'">独立审计</button>' +
        '<span class="sha">sha '+esc((m.sha256||'').slice(0,10))+'</span></div></div>';
    }).join('');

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
      ? '<h3>综合行业结论 · 允许展示</h3><div>四模块完整数据合同已全部通过且数据日对齐至 '+esc(r.reference_trade_date)+
        '，允许接入综合结论视图（本隔离面板不生成交易结论）。</div>'
      : '<h3>综合行业结论 · 暂不可用（fail-closed 硬闸门已锁定）</h3><div>禁止把 '+
        esc(r.distinct_dates.length ? r.distinct_dates.join(' / ') : '--')+
        ' 的不同数据日或内部口径不一致的模块合并成看似完整的行业综合结论。四个模块仍可分别点击「独立审计」查看真实数据。</div>';

    $('footSrc').textContent = '只读来源：'+p.modules.map(function(m){return m.file;}).join(' · ');
    $('apiMap').textContent = p.modules.map(function(m){return m.name+' → '+m.api;}).join(' | ');
  }

  function kvRows(obj){
    return Object.keys(obj||{}).map(function(k){
      return '<span>'+esc(k)+'</span><b>'+esc(show(obj[k]))+'</b>';
    }).join('');
  }
  function openModal(key){
    var p = scenarioPayload(S);
    var m = p.modules.filter(function(x){return x.key===key;})[0];
    if(!m) return;
    var ev = C.compute(p).modules.filter(function(x){return x.key===key;})[0];
    $('mTitle').textContent = m.name+' · 完整数据审计';
    $('mBadge').className = 'badge '+ev.status;
    $('mBadge').textContent = ev.status+' · '+ev.status_cn;
    var h = '<div class="audit-sec" style="border-top:none;padding-top:0;margin-top:0"><h4>1. 主日期与判定</h4>'+
      '<div class="audit-kv"><span>主数据日期</span><b>'+esc(ev.norm_date||'--')+'</b>'+
      '<span>日期合法性</span><b>'+esc(ev.date_validity)+'</b>'+
      '<span>ok</span><b>'+esc(m.ok)+'</b>'+
      '<span>模块状态 / 理由</span><b>'+esc(ev.status)+' · '+esc(ev.reason)+'</b>'+
      '<span>参考交易日</span><b>'+esc(p.reference_trade_date)+'</b>'+
      '<span>缓存文件</span><b>'+esc(m.file)+'</b></div></div>';

    h += '<div class="audit-sec"><h4>2. 内部子日期 · internal_date_consistent = '+esc(ev.internal_date_consistent)+'</h4>'+
      ((m.sub_dates||[]).length ? m.sub_dates.map(function(x){
        return '<div class="subdate-row"><span class="f">'+esc(x.field)+' ('+esc(x.label)+')</span>'+
          '<span class="v">'+esc(show(x.raw))+'</span>'+
          '<span class="m '+(x.valid&&x.matches_primary?'ok':'bad')+'">'+
          (x.valid?(x.matches_primary?'MATCH':'MISMATCH'):'INVALID')+'</span></div>';
      }).join('') : '<div class="note">该模块快照无独立子日期字段（仅顶层 date）。</div>')+
      '<div class="audit-kv" style="margin-top:8px"><span>date_aligned 字段</span><b>'+esc(show(m.quality&&m.quality.date_aligned_field))+'</b></div></div>';

    h += '<div class="audit-sec"><h4>3. 质量状态与降级原因（'+esc(m.quality&&m.quality.status||'--')+'）</h4>'+
      '<div class="audit-kv"><span>判定依据</span><b>'+esc((m.quality&&m.quality.basis||[]).join('；'))+'</b></div>'+
      '<ul class="reason-list">'+(m.degradation_reasons||[]).length
        ? (m.degradation_reasons||[]).map(function(r){return '<li>'+esc(r)+'</li>';}).join('')
        : '<li>无质量降级原因</li>'+'</ul>'+
      ((m.quality&&m.quality.warnings||[]).length
        ? '<div class="note">快照自带 warnings：<ul class="reason-list">'+
          m.quality.warnings.map(function(w){return '<li>'+esc(w)+'</li>';}).join('')+'</ul></div>' : '')+
      '</div>';

    h += '<div class="audit-sec"><h4>4. 新鲜度与来源</h4><div class="audit-kv">'+
      kvRows(m.freshness)+kvRows(m.sources)+'</div></div>';

    h += '<div class="audit-sec"><h4>5. 实际样本数与覆盖率</h4><div class="audit-kv">'+
      Object.keys(m.samples||{}).filter(function(k){return k!=='fill_audit'&&k!=='verdict_counts';})
        .map(function(k){return '<span>'+esc(k)+'</span><b>'+esc(show(m.samples[k]))+'</b>';}).join('')+
      '</div>'+
      (m.samples&&m.samples.fill_audit ? '<div class="note">fill_audit：'+
        Object.keys(m.samples.fill_audit).map(function(k){return esc(k)+'='+esc(show(m.samples.fill_audit[k]));}).join(' · ')+'</div>' : '')+
      (m.samples&&m.samples.verdict_counts ? '<div class="note">verdict_counts：'+
        Object.keys(m.samples.verdict_counts).map(function(k){return esc(k)+'='+esc(show(m.samples.verdict_counts[k]));}).join(' · ')+'</div>' : '')+
      '</div>';

    h += '<div class="audit-sec"><h4>6. 缓存文件完整 SHA256</h4><div class="audit-sha">'+esc(m.sha256||'--')+'</div></div>';

    var pv = m.preview||{};
    if((pv.rows||[]).length){
      h += '<div class="audit-sec"><h4>7. 快照示例行（只读，不构成综合结论）</h4>'+
        '<table><thead><tr>'+(pv.columns||[]).map(function(c){return '<th>'+esc(c)+'</th>';}).join('')+
        '</tr></thead><tbody>'+pv.rows.map(function(row){
          return '<tr>'+row.map(function(v){
            var cls = (typeof v==='number' && v!==0)?(v>0?'up':'down'):'';
            return '<td class="'+cls+'">'+esc(typeof v==='number'?fmtNum(v):v)+'</td>';
          }).join('')+'</tr>';
        }).join('')+'</tbody></table>'+
        '<div class="note">数值颜色按 A 股红涨绿跌；仅取该模块快照已有字段。</div></div>';
    }
    if(S!=='real') h += '<div class="note">当前为演示场景（'+esc(S)+'），以上日期/质量字段为内存克隆，非真实生产数据；完整 SHA256 仍是原始只读快照的 SHA。</div>';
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
    print("BUILT", args.out, len(html), "bytes", "CONTRACT", CONTRACT_VERSION)
    for m in payload["modules"]:
        print(" ", m["key"], m["date"], "sub_ok=", m["internal_date_consistent"],
              "fresh=", m["freshness"]["status"], "quality=", m["quality"]["status"],
              "reasons=", len(m["degradation_reasons"]))


if __name__ == "__main__":
    main()
