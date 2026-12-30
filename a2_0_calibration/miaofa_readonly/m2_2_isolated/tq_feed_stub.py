# -*- coding: utf-8 -*-
"""M2.2 隔离 TQ fixture 提供者（注入 sys.modules['tq_feed']）。

不连接真实 tqcenter 会话、不触碰生产 .tq.lock；但**真实调用隔离目录的
tq_mutex 跨进程文件锁**，使「TQ 锁被占用」场景能验证真实锁语义。
数据来自 build_fixture.py 生成的真实前复权面板切片与本地 .day 指数切片。
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "tq_fixture.json")
MIAOFA = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
if os.path.join(MIAOFA, "python") not in sys.path:
    sys.path.insert(0, os.path.join(MIAOFA, "python"))
import tq_mutex   # 由 MF_TQ_LOCK_DIR 指向隔离锁目录

_CACHE = None


class TQFeedError(RuntimeError):
    def __init__(self, msg, kind="unknown", hint="", detail=None):
        super().__init__(msg)
        self.kind, self.hint, self.detail = kind, hint, detail


def _fixture():
    global _CACHE
    if _CACHE is None:
        with open(FIXTURE, encoding="utf-8") as f:
            _CACHE = json.load(f)
    return _CACHE


def _df(series_by_col, dates):
    """构造最小 pandas DataFrame 接口，兼容 sector_breadth 的 cc[c].dropna() 等用法。"""
    import pandas as pd
    idx = [d[:4] + "-" + d[4:6] + "-" + d[6:8] for d in dates]
    return pd.DataFrame(series_by_col, index=idx)


class _StubTQ:
    def get_market_data(self, field_list, stock_list, period="1d",
                        start_time="", end_time="", count=260,
                        dividend_type="front", fill_data=True):
        if not tq_mutex.acquire(timeout=0.2, owner="m22_fixture", phase="get_market_data"):
            st = tq_mutex.status()
            raise TQFeedError("TQ 取数忙：%s" % (st.get("owner") or "未知持有者"),
                              kind="busy", detail={"lock": st})
        try:
            fx = _fixture()
            dates = fx["dates"]
            n = min(int(count or 260), len(dates))
            dsub = dates[-n:]
            sidx = {c: j for j, c in enumerate(fx["stock_codes"])}
            idxbars = fx["index_bars"]
            cols = {}
            for full in stock_list:
                c6 = str(full).split(".")[0]
                if c6 in idxbars:
                    rows = idxbars[c6][-n:]
                    if len(rows) < n:
                        rows = [idxbars[c6][0]] * (n - len(rows)) + rows
                    cols[full] = {"Close": [r[1] for r in rows]}
                    d_used = dsub
                elif full in sidx:
                    j = sidx[full]
                    off = len(fx["close"]) - n
                    cols[full] = {
                        "Close": [fx["close"][off + k][j] for k in range(n)],
                        "High": [fx["high"][off + k][j] for k in range(n)],
                        "Low": [fx["low"][off + k][j] for k in range(n)],
                        "Amount": [fx["amount"][off + k][j] for k in range(n)],
                        "Open": [fx["close"][off + k][j] for k in range(n)],
                    }
                    d_used = dsub
                else:
                    continue
                for fld in field_list:
                    if fld not in cols[full]:
                        cols[full][fld] = cols[full].get("Close", [0.0] * len(d_used))
            out = {}
            for fld in field_list:
                out[fld] = _df({c: cols[c][fld] for c in stock_list if c in cols}, dsub)
            return out
        finally:
            tq_mutex.release()

    def get_sector_list(self):
        return []

    def get_stock_list_in_sector(self, code, block_type=0):
        return []

    def get_stock_info(self, code):
        return {}


_TQ = _StubTQ()


def connect():
    return _TQ
