# -*- coding: utf-8 -*-
"""M2 只读核查：RRG 方案 A/B 与行业广度/领导力日期对齐的静态证据采集。

只读扫描文件日期、缓存元数据、源码入口与调度清单；绝不调用 /api、不重建缓存、不重启服务。
输出：仅写本隔离目录 m2_date_alignment.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
MF = Path("C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47")
DATA = MF / "data"
TDX = Path("C:/new_tdx_mock/vipdoc")
OUT = HERE / "m2_date_alignment.json"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mtime_iso(p: Path) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")


def json_summary(p: Path) -> dict:
    d = json.loads(p.read_text(encoding="utf-8"))
    keys = ("date", "generated_at", "target_date", "qbars_date", "rrg_date", "breadth_date",
            "date_aligned", "cached", "cache_version", "mode", "bench", "n", "stocks_total",
            "stocks_valid", "stocks_suspended", "stocks_missing")
    return {"path": str(p.relative_to(MF)).replace("\\", "/"),
            "sha256": sha256(p), "mtime": mtime_iso(p),
            "meta": {k: d[k] for k in keys if k in d}}


def day_last_date(p: Path) -> dict:
    raw = p.read_bytes()
    n = len(raw) // 32
    d = struct.unpack_from("<I", raw, (n - 1) * 32)[0]
    return {"path": str(p), "rows": n, "last_date": int(d), "sha256": sha256(p)[:16]}


def main():
    caches = [
        "rrg_a_000300.json", "rrg_b_880008.json", "sector_breadth.json",
        "industry_leadership.json",
        "history/daily/20261229/rrg.json",
        "history/daily/20261229/industry_breadth.json",
        "history/daily/20261229/industry_leadership.json",
        "history/daily/20261225/rrg.json",
        "history/daily/20261225/industry_breadth.json",
    ]
    result = {
        "phase": "M2-readonly-date-alignment",
        "readonly": True,
        "production_written": False,
        "cache_snapshots": [json_summary(DATA / f) for f in caches],
        "benchmark_day_files": [
            day_last_date(TDX / "sh/lday/sh000300.day"),
            day_last_date(TDX / "sh/lday/sh880008.day"),
        ],
        "source_evidence": {
            "close_pipeline_stages": [
                "wait_calendar", "market_breadth.py --auto", "scan_market.py",
                "regime_check", "market_breadth_intel.py --auto",
            ],
            "close_pipeline_covers_rrg_or_sector_breadth": False,
            "rrg_load": "python/rrg.py:861 load(mode, bench, refresh=False) -> _cache_valid (cache_version + bench last_date + input_fingerprints)",
            "rrg_api": "python/serve.py:827 _api_rrg -> rrg.load(mode, bench, refresh=refresh), refresh default 0",
            "sector_breadth_load": "python/sector_breadth.py:1710 load(refresh=False, max_age_s=600) -> age<=600 and sig==_sig()",
            "sector_breadth_api": "python/serve.py:940 _api_sector_breadth -> sector_breadth.load(...), refresh default 0",
            "industry_leadership_load": "python/industry_leadership.py:761 load(refresh=False, max_age_s=600)",
            "industry_leadership_api": "python/serve.py:844 _api_industry_leadership -> load_readonly(600) or load(600)",
            "frontend_guards": [
                "web/rrg.js:168 显示数据日 d.date",
                "web/industry.js:265,284-285 显示数据日与 RRG/广度日期警告",
                "web/c3_rrg_deck.js:120-165 日期不一致时不标 VERIFIED",
                "web/c3_industry_breadth.js:161-216 广度日期与扫描日期不一致时标未验证",
                "web/env.js:84-98 列出各模块 asof 日期",
            ],
        },
    }
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    for x in result["cache_snapshots"]:
        print(x["path"], x["meta"].get("date"), x["meta"].get("generated_at"))
    print("benchmarks:", result["benchmark_day_files"])
    print("output:", OUT)


if __name__ == "__main__":
    main()
