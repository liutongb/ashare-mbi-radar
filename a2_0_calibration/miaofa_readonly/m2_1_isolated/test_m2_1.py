# -*- coding: utf-8 -*-
"""M2.1 隔离测试：覆盖任务书要求的 8 类场景 + 依赖顺序与生产边界自检。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import close_pipeline_industry as CPI

RESULTS = []


def ck(name, cond, detail=""):
    RESULTS.append({"name": name, "pass": bool(cond), "detail": str(detail)})
    print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail) if detail else ""))


def make_builders(dates=None, fail=(), clock_fn=None, tag="isolated-1.0"):
    dates = dates or {}
    fail = set(fail or ())
    clock_fn = clock_fn or (lambda: 1700000000.0)

    def _b(mod):
        def _build(planned_date, context):
            if mod in fail:
                raise RuntimeError("注入故障：%s 重建失败" % mod)
            actual = str(dates.get(mod, planned_date))
            payload = {
                "ok": True, "module": mod, "date": actual,
                "generated_at": CPI._now_str(clock_fn),
                "version": tag, "items": [{"code": "T0201", "rr": 100.0}],
            }
            if mod == "industry_leadership":
                payload.update({
                    "rrg_date": str(dates.get("rrg_a", planned_date)),
                    "breadth_date": str(dates.get("sector_breadth", planned_date)),
                    "date_aligned": (str(dates.get("rrg_a", planned_date)) == actual
                                     == str(dates.get("sector_breadth", planned_date))),
                })
            return payload
        return _build
    return {m: _b(m) for m in CPI.MODULES}


def sandbox():
    d = tempfile.mkdtemp(prefix="m2_1_", dir=HERE)
    return d


def seed_cache(cache_dir, mod, date_, ts=None):
    path = os.path.join(cache_dir, CPI.CACHE_FILES[mod])
    payload = {"ok": True, "module": mod, "date": date_, "generated_at": "seed",
               "version": "seed", "items": [{"code": "T0201", "rr": 1.0}]}
    CPI._atomic_write_json(path, payload)
    if ts is not None:
        os.utime(path, (ts, ts))
    return path


def production_fingerprints():
    files = [os.path.join(CPI.PROD_DATA, CPI.CACHE_FILES[m]) for m in CPI.MODULES]
    files += [os.path.join(CPI.PROD_ROOT, "python", f) for f in
              ("close_pipeline.py", "rrg.py", "sector_breadth.py", "industry_leadership.py", "serve.py")]
    files += [os.path.join(CPI.PROD_ROOT, "web", f) for f in
              ("rrg.js", "industry.js", "c3_rrg_deck.js", "c3_industry_breadth.js", "env.js")]
    return {os.path.relpath(p, CPI.PROD_ROOT): CPI.sha256_file(p) for p in files}


BEFORE_PROD = production_fingerprints()
CLOCK = [1700000000.0]


def clock():
    return CLOCK[0]


def main():
    # T01 四模块全部成功
    d = sandbox()
    r = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                clock_fn=clock, journal_path=os.path.join(d, "j.jsonl"))
    ck("T01 四模块全部成功且日期对齐",
       r["ok"] and r["date_alignment"]["status"] == "ALIGNED"
       and r["date_alignment"]["composite_conclusion_allowed"]
       and all(s["result"] == "built" and s["status"] == "SUCCESS" for s in r["stages"]),
       [(s["module"], s["result"], s["actual_data_date"], s["cache_sha256"][:8])
        for s in r["stages"]])
    ck("T01 阶段记录六要素齐全",
       all(all(s.get(k) for k in ("planned_trade_date", "actual_data_date",
                                  "started_at", "ended_at", "cache_sha256", "status"))
           and "error" in s for s in r["stages"]))
    ck("T01 不阻断核心扫描闭环", r["core_pipeline_blocked"] is False)

    # T02 单模块失败只告警
    d = sandbox()
    r = CPI.run_industry_stages("20261230", d,
                                make_builders(fail=("sector_breadth",), clock_fn=clock),
                                clock_fn=clock)
    s = {x["module"]: x for x in r["stages"]}
    ck("T02 单模块失败仅 WARN 且记录原因",
       s["sector_breadth"]["status"] == "WARN"
       and "注入故障" in (s["sector_breadth"]["error"] or "")
       and not os.path.exists(os.path.join(d, CPI.CACHE_FILES["sector_breadth"])))
    ck("T02 其余三模块成功且核心闭环不受阻",
       not r["ok"] and r["core_pipeline_blocked"] is False
       and all(s[m]["status"] == "SUCCESS" for m in ("rrg_a", "rrg_b", "industry_leadership")))
    ck("T02 日期不一致时禁止综合结论",
       not r["date_alignment"]["composite_conclusion_allowed"]
       and "sector_breadth" in r["date_alignment"]["missing"])

    # T03 两个模块日期不一致
    d = sandbox()
    r = CPI.run_industry_stages("20261230", d,
                                make_builders(dates={"rrg_b": "20261225",
                                                     "sector_breadth": "20261225"},
                                              clock_fn=clock),
                                clock_fn=clock)
    ck("T03 两模块日期不一致被显式识别",
       r["date_alignment"]["status"] == "MISALIGNED"
       and set(r["date_alignment"]["stale"]) == {"rrg_b", "sector_breadth"}
       and not r["date_alignment"]["composite_conclusion_allowed"]
       and r["date_alignment"]["distinct_dates"] == ["20261225", "20261230"])
    ck("T03 提示逐一列出各模块日期",
       all(m in r["date_alignment"]["display_banner"] for m in CPI.MODULES))

    # T04 缓存仍是旧交易日
    d = sandbox()
    for m in CPI.MODULES:
        seed_cache(d, m, "20261225", ts=clock() - 10)
    r = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                clock_fn=clock)
    ck("T04 旧交易日缓存全部触发重建",
       all(s["result"] == "built" and s["actual_data_date"] == "20261230"
           for s in r["stages"])
       and r["date_alignment"]["status"] == "ALIGNED")

    # T05 重复执行幂等
    d = sandbox()
    r1 = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                 clock_fn=clock, journal_path=os.path.join(d, "j.jsonl"))
    h1 = {s["module"]: s["cache_sha256"] for s in r1["stages"]}
    CLOCK[0] += 1.0
    r2 = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                 clock_fn=clock, journal_path=os.path.join(d, "j.jsonl"))
    h2 = {s["module"]: s["cache_sha256"] for s in r2["stages"]}
    ck("T05 重复执行全部复用、缓存 SHA 不变",
       h1 == h2 and all(s["result"] == "reused" for s in r2["stages"])
       and r2["orphan_tmp_removed"] == 0)
    CLOCK[0] += 1.0
    r3 = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                 clock_fn=clock, force=True)
    ck("T05 强制重建数据内容 SHA 不变（仅易变时间戳变化）",
       all(a["data_sha256"] == b["data_sha256"]
           for a, b in zip(r1["stages"], r3["stages"])))

    # T06 中途进程退出 + 恢复
    d = sandbox()
    orphan = os.path.join(d, CPI.CACHE_FILES["sector_breadth"] + ".tmp.99999")
    journal = os.path.join(d, "j.jsonl")

    def _crash(mod, idx):
        if mod == "sector_breadth":
            # 模拟「写 tmp 后进程退出」，检验下一次运行能清理孤儿 tmp
            with open(orphan, "w", encoding="utf-8") as f:
                f.write("{half-written")
            raise SystemExit(99)

    try:
        CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                clock_fn=clock, journal_path=journal,
                                on_stage_start=_crash)
    except SystemExit:
        pass
    jl = [json.loads(x) for x in open(journal, encoding="utf-8")]
    done_before = [x["module"] for x in jl if x["event"] == "stage_end"]
    ck("T06 中途退出前已完成阶段有 journal 记录",
       done_before == ["rrg_a", "rrg_b"], done_before)
    CLOCK[0] += 1.0
    r = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                clock_fn=clock, journal_path=journal)
    ck("T06 恢复执行清理孤儿 tmp、复用已完成、补齐剩余",
       r["orphan_tmp_removed"] == 1 and not os.path.exists(orphan)
       and [s["result"] for s in r["stages"]] == ["reused", "reused", "built", "built"]
       and r["date_alignment"]["status"] == "ALIGNED")

    # T07 下一交易日恢复
    d = sandbox()
    r1 = CPI.run_industry_stages("20261229", d, make_builders(clock_fn=clock),
                                 clock_fn=clock)
    h1 = {s["module"]: s["cache_sha256"] for s in r1["stages"]}
    CLOCK[0] += 1.0
    r2 = CPI.run_industry_stages("20261230", d, make_builders(clock_fn=clock),
                                 clock_fn=clock)
    h2 = {s["module"]: s["cache_sha256"] for s in r2["stages"]}
    ck("T07 下一交易日四模块全部重建并对齐",
       all(s["result"] == "built" and s["actual_data_date"] == "20261230"
           for s in r2["stages"])
       and all(h1[m] != h2[m] for m in CPI.MODULES)
       and r2["date_alignment"]["status"] == "ALIGNED")

    # T08 页面展示日期 vs 后台数据日期不一致
    backend = {m: "20261230" for m in CPI.MODULES}
    mismatch = CPI.evaluate_display_consistency(
        backend, {"rrg_a": "20261230", "rrg_b": "20261225",
                  "sector_breadth": "20261230", "industry_leadership": "20261230"},
        "20261230", "20261230")
    ck("T08 页面展示日与后台不一致时禁止综合结论",
       mismatch["status"] == "STALE"
       and not mismatch["composite_conclusion_allowed"]
       and mismatch["page_backend_mismatches"][0]["module"] == "rrg_b"
       and "不下跨模块综合结论" in mismatch["banner"])
    good = CPI.evaluate_display_consistency(backend, backend, "20261230", "20261230")
    ck("T08 四模块与页面/扫描全对齐才允许综合结论",
       good["status"] == "VERIFIED" and good["composite_conclusion_allowed"])
    c3_bad = CPI.evaluate_display_consistency(backend, backend, "20261230", "20261230",
                                              c3_declared_status="STALE")
    ck("T08 C3 结论层非 VERIFIED 时阻断",
       not c3_bad["composite_conclusion_allowed"])

    # C3 前端静态闸门源码证据（只读）
    rr = open(os.path.join(CPI.PROD_ROOT, "web", "c3_rrg_deck.js"), encoding="utf-8").read()
    ib = open(os.path.join(CPI.PROD_ROOT, "web", "c3_industry_breadth.js"), encoding="utf-8").read()
    ev = open(os.path.join(CPI.PROD_ROOT, "web", "env.js"), encoding="utf-8").read()
    ck("T08 C3 源码含日期硬闸门（未修改生产）",
       ("d.date_aligned !== true" in rr and "不输出确定性轮动结论" in rr
        and "dateOK" in ib and "不下结论" in ib
        and "不拼接可执行决策" in ev))

    # T09 依赖顺序与最小修复方案
    prop = CPI.proposed_close_pipeline_order()
    ck("T09 依赖顺序 rrg_a 早于 industry_leadership",
       CPI.MODULES.index("rrg_a") < CPI.MODULES.index("industry_leadership")
       and prop["new_stages_after_mbi"][0] == "rrg_a"
       and prop["new_stages_after_mbi"][-2] == "industry_leadership")
    ck("T09 最小修复不改变既有 5 阶段与失败隔离",
       prop["existing_5_stages"] == ["wait_calendar", "breadth", "scan",
                                     "regime_check", "mbi"]
       and prop["core_pipeline_unchanged"] and "仅 WARN" in prop["failure_policy"])

    # T10 生产文件 SHA 未变
    after = production_fingerprints()
    diff = {k: (BEFORE_PROD.get(k), after.get(k)) for k in after
            if BEFORE_PROD.get(k) != after.get(k)}
    ck("T10 全部妙法生产源码与缓存 SHA 不变", not diff, diff or "13 files unchanged")

    report = {
        "stage": "M2.1 isolated",
        "pass": sum(1 for x in RESULTS if x["pass"]),
        "fail": sum(1 for x in RESULTS if not x["pass"]),
        "cases": RESULTS,
        "production_sha256": after,
        "proposed_order": prop,
    }
    with open(os.path.join(HERE, "M2_1_test_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("\nSUMMARY %d PASS / %d FAIL" % (report["pass"], report["fail"]))
    return 0 if report["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
