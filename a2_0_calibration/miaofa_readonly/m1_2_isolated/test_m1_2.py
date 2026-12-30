# -*- coding: utf-8 -*-
"""M1.2 边界测试：920 市场后缀判断顺序修正（不扩大调查、不重写 M1.1 结果）。"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
M11 = os.path.dirname(HERE) + "/m1_1_isolated"
sys.path.insert(0, M11)
import m1_1_audit as A   # 已修正 static_tdxhy_pool：统一走 symbol_norm


def run() -> dict:
    tests = []

    def check(name, cond, detail):
        tests.append({"name": name, "pass": bool(cond), "detail": detail})

    # T01: 920xxx 归 .BJ 而非 .SH（原缺陷）
    pool = A.static_tdxhy_pool()
    check("T01_920_not_SH",
          "920139.BJ" in pool and "920139.SH" not in pool,
          "symbol_norm -> 920139.BJ；920139.SH 不在映射集合")

    # T02: 沪市 / 深市 / 北交所边界组合
    cases = {
        "600519": "600519.SH", "688981": "688981.SH", "900901": "900901.SH",
        "000001": "000001.SZ", "300750": "300750.SZ", "002594": "002594.SZ",
        "430047": "430047.BJ", "830799": "830799.BJ", "873169": "873169.BJ",
        "920139": "920139.BJ", "920000": "920000.BJ",
    }
    bad = {k: (v, A.symbol_norm.normalize_stock_symbol(k))
           for k, v in cases.items()
           if A.symbol_norm.normalize_stock_symbol(k) != v}
    check("T02_exchange_boundaries", not bad, "bad=%s" % json.dumps(bad, ensure_ascii=False))

    # T03: 静态映射集合与 1836 条审计重算的一致性（分类与条数不得改变）
    records, summary = A.build_audit()
    archived = json.load(open(os.path.join(M11, "M1_1_audit_summary.json"), encoding="utf-8"))
    same_core = (len(records) == archived["regenerated_records"] == 1836
                 and summary["classification_counts"] == archived["classification_counts"]
                 and summary["regenerated_affected_codes"] == archived["regenerated_affected_codes"])
    check("T03_1836_classification_unchanged", same_core,
          "records=%d, classification=%s" % (len(records), summary["classification_counts"]))

    # T04: 362 个 920xxx 由 .SH 纠正为 .BJ；1836 条沪深面板注解不变（可解释）
    def _old_pool():
        codes = set()
        with open(A.HY_CFG, "r", encoding="gbk", errors="replace") as f:
            for line in f:
                parts = line.strip().split("|")
                if len(parts) >= 3 and parts[1].strip().isdigit():
                    codes.add(parts[1].strip().zfill(6))
        out = set()
        for c6 in codes:
            if c6.startswith(("6", "9")):
                out.add(c6 + ".SH")
            elif c6.startswith(("0", "2", "3")):
                out.add(c6 + ".SZ")
            elif c6.startswith(("4", "8", "920")):
                out.add(c6 + ".BJ")
        return out

    old_pool = _old_pool()
    removed_sh = sorted(x for x in (old_pool - pool) if x.startswith("920") and x.endswith(".SH"))
    added_bj = sorted(x for x in (pool - old_pool) if x.startswith("920") and x.endswith(".BJ"))
    delta_rows = (summary["regenerated_in_static_tdxhy_pool"]
                  - archived["regenerated_in_static_tdxhy_pool"])
    check("T04_920_reclassified_and_1836_unchanged",
          len(removed_sh) == 362 and len(added_bj) == 362
          and len(old_pool - pool) == 362 and len(pool - old_pool) == 362
          and delta_rows == 0,
          "920xxx.SH->.BJ %d 条；总集合 %d->%d；1836 条沪深面板 in_pool 注解差 %d"
          % (len(added_bj), len(old_pool), len(pool), delta_rows))

    out = {
        "stage": "M1.2 isolated boundary test",
        "fix": "static_tdxhy_pool() 由手工前缀顺序判断改为 symbol_norm.normalize_stock_symbol()",
        "archived_m1_1_evidence_untouched": True,
        "tests": tests,
        "pass": sum(1 for t in tests if t["pass"]),
        "fail": sum(1 for t in tests if not t["pass"]),
        "corrected_coverage": {
            "static_tdxhy_pool_codes_before": archived["static_tdxhy_pool_codes"],
            "static_tdxhy_pool_codes_after": summary["static_tdxhy_pool_codes"],
            "reclassified_920_sh_to_bj": len(added_bj),
            "regenerated_in_static_tdxhy_pool_before": archived["regenerated_in_static_tdxhy_pool"],
            "regenerated_in_static_tdxhy_pool_after": summary["regenerated_in_static_tdxhy_pool"],
            "regenerated_records": summary["regenerated_records"],
            "classification_counts": summary["classification_counts"],
            "confirmed_suspension_count": summary["confirmed_suspension_count"],
        },
    }
    p = os.path.join(HERE, "M1_2_test_report.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


if __name__ == "__main__":
    r = run()
    sys.exit(0 if r["fail"] == 0 else 1)
