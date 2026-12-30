# -*- coding: utf-8 -*-
"""M2.3 隔离扩展点：在不改动生产 close_pipeline.py 的前提下，加载其真实源码并
注入一个可注入的行业阶段扩展点 industry_stage_fn。

【为什么这样做】
- 生产 close_pipeline.py 的 run_pipeline() 是真实五阶段收盘闭环；
- 本模块从生产文件读取源码，仅做 3 处精确文本替换（每处断言命中 1 次），
  再把编译结果 exec 到隔离命名空间，因此执行的是**真实 run_pipeline 主体**，
  而不是重写或复制的简化版；
- 额外把 ns['LOG'] / ns['LATEST'] 重定向到隔离目录，避免任何默认日志/读取
  落到妙法生产 data/；
- 生产源码文件本身只读，SHA 前后不变。

【扩展点语义】
- 在 MBI 阶段之后、result['ok'] 汇总之前调用 industry_stage_fn(today, result)；
- 行业阶段任何普通异常只写 WARN 并追加 stage 记录，绝不改变 ok / sok / rok；
- KeyboardInterrupt / SystemExit 继续向上抛出，不吞进程退出信号。
"""
from __future__ import annotations

import hashlib
import json
import os
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PROD_ROOT = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
PROD_PY = os.path.join(PROD_ROOT, "python", "close_pipeline.py")

PATCH_SIG_OLD = (
    "                 verify_regime_fn=None, log_fn=None,\n"
    "                 holiday_fn=None) -> dict:"
)
PATCH_SIG_NEW = (
    "                 verify_regime_fn=None, log_fn=None,\n"
    "                 holiday_fn=None, industry_stage_fn=None) -> dict:"
)

PATCH_BODY_OLD = (
    '    result["ok"] = bool(sok and rok)\n'
)
PATCH_BODY_NEW = (
    "    # 5) 行业四模块扩展点（M2.3 隔离注入；失败仅 WARN，不改变 ok/sok/rok）\n"
    "    if industry_stage_fn is not None:\n"
    "        try:\n"
    "            ind = industry_stage_fn(today, result)\n"
    "            if not isinstance(ind, dict):\n"
    "                raise TypeError('industry_stage_fn 必须返回 dict')\n"
    "            entry = {'stage': 'industry_stages', 'status': 'SUCCESS'}\n"
    "            entry.update(ind)\n"
    "            result['stages'].append(entry)\n"
    "            _log(\"stage=industry_stages status=%s aligned=%s\" % (\n"
    "                'ok' if entry.get('ok') else 'warn',\n"
    "                (entry.get('date_alignment') or {}).get('aligned')), log_fn)\n"
    "        except BaseException as e:\n"
    "            if isinstance(e, (KeyboardInterrupt, SystemExit)):\n"
    "                raise\n"
    "            result['stages'].append({\n"
    "                'stage': 'industry_stages', 'status': 'WARN', 'ok': False,\n"
    "                'core_pipeline_blocked': False,\n"
    "                'error': '%s: %s' % (type(e).__name__, e),\n"
    "            })\n"
    "            _log(\"stage=industry_stages status=warn error=%s\" % e, log_fn)\n"
    "\n"
    '    result["ok"] = bool(sok and rok)\n'
)

PATCH_ORDER_OLD = (
    '"order": ["wait_calendar", "breadth", "scan", "regime_check", "mbi"]'
)
PATCH_ORDER_NEW = (
    '"order": ["wait_calendar", "breadth", "scan", "regime_check", "mbi", '
    '"industry_stages"]'
)

PATCHES = (
    ("signature", PATCH_SIG_OLD, PATCH_SIG_NEW),
    ("industry_stage_hook_after_mbi", PATCH_BODY_OLD, PATCH_BODY_NEW),
    ("dry_run_order", PATCH_ORDER_OLD, PATCH_ORDER_NEW),
)


def sha256_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load_injected() -> tuple:
    """返回 (隔离命名空间 module dict, 注入审计信息 dict)。"""
    with open(PROD_PY, "rb") as f:
        raw = f.read()
    src = raw.decode("utf-8")
    prod_sha = hashlib.sha256(raw).hexdigest()
    patched = src
    applied = []
    for name, old, new in PATCHES:
        n = patched.count(old)
        assert n == 1, "注入点 %s 命中 %d 次（应为 1）" % (name, n)
        patched = patched.replace(old, new, 1)
        applied.append({"patch": name, "old_bytes": len(old.encode("utf-8")),
                        "new_bytes": len(new.encode("utf-8")), "matches": n})
    ns = {"__name__": "close_pipeline_m23", "__file__": PROD_PY}
    exec(compile(patched, PROD_PY + " [M2.3 isolated injection]", "exec"), ns)
    # 路径隔离兜底：即便调用方漏传 log_fn / read_latest_fn，也只落隔离目录
    ns["LOG"] = os.path.join(HERE, "close_pipeline.log")
    ns["LATEST"] = os.path.join(HERE, "latest.json")
    mod = types.ModuleType("close_pipeline_m23")
    mod.__dict__.update(ns)
    audit = {
        "production_source": PROD_PY,
        "production_source_sha256": prod_sha,
        "injected_source_sha256": hashlib.sha256(patched.encode("utf-8")).hexdigest(),
        "patches": applied,
        "isolated_LOG": mod.LOG,
        "isolated_LATEST": mod.LATEST,
        "run_pipeline_has_hook": "industry_stage_fn" in (
            mod.run_pipeline.__code__.co_varnames),
    }
    return mod, audit


CP23, INJECTION_AUDIT = load_injected()

if __name__ == "__main__":
    assert INJECTION_AUDIT["run_pipeline_has_hook"]
    print(json.dumps(INJECTION_AUDIT, ensure_ascii=False, indent=2))
