# -*- coding: utf-8 -*-
"""M2.2 隔离数据夹具：只读生产源 → 生成隔离 .day / 配置 / TQ 前复权 fixture。

【边界】只读 C:/new_tdx_mock、妙法 data/ 与 rrg/sector_breadth 源码；
只写 m2_2_isolated/ 下的隔离目录，绝不写妙法生产目录、绝不连接真实 TQ 会话。
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MIAOFA = r"C:/Users/Jerry/WorkBuddy/2026-10-28-18-17-47"
TDX = r"C:/new_tdx_mock"
sys.path.insert(0, os.path.join(MIAOFA, "python"))
import rrg   # 只读：读取 POOL_A / load_sector_map，不触发任何写入

TARGET_DATE = 20261229
BARS = 320
N_STOCKS = 500
ISOLATED_TDX = os.path.join(HERE, "isolated_tdx")
ISOLATED_CACHE = os.path.join(HERE, "isolated_cache")
ISOLATED_FIXTURE = os.path.join(HERE, "tq_fixture.json")


def sha256_file(p: str) -> str:
    try:
        with open(p, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


def read_day_tail(path: str, bars: int = BARS, max_date: int = TARGET_DATE):
    """只读尾部 bars 根并截断到 max_date，返回 32 字节记录列表。"""
    if not os.path.isfile(path):
        return []
    sz = os.path.getsize(path)
    n = sz // 32
    start = max(0, n - bars) * 32
    with open(path, "rb") as f:
        f.seek(start)
        buf = f.read()
    recs = []
    for i in range(len(buf) // 32):
        row = buf[i * 32:(i + 1) * 32]
        dt = struct.unpack_from("<I", row, 0)[0]
        if 19900101 <= dt <= max_date:
            recs.append(row)
    return recs


def write_day(path: str, recs) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        for r in recs:
            f.write(r)


def main() -> dict:
    os.makedirs(ISOLATED_CACHE, exist_ok=True)
    mp = rrg.load_sector_map()
    idx_codes = sorted(set(
        [c for c, v in mp.items() if v["level"] in ("3", "4")]
        + [c for _, c in rrg.POOL_A] + ["000300", "880008"]))
    src_lday = os.path.join(TDX, "vipdoc", "sh", "lday")

    # ① 指数 .day（RRG A/B 真实输入，截断到 20261229）
    idx_written = []
    for c in idx_codes:
        recs = read_day_tail(os.path.join(src_lday, "sh" + c + ".day"))
        if recs:
            write_day(os.path.join(ISOLATED_TDX, "vipdoc", "sh", "lday",
                                   "sh" + c + ".day"), recs)
            idx_written.append(c)

    # ② 从 _mbi_raw.npz 选 500 只完整 260 根沪深成分股，复制其 .day 尾部
    import numpy as np
    z = np.load(os.path.join(MIAOFA, "data", "_mbi_raw.npz"), allow_pickle=True)
    dates = [int(x) for x in z["dates"]]
    codes = [str(x) for x in z["codes"]]
    close = z["close"].astype(float)
    valid = (~np.isnan(close[-260:])).sum(axis=0)
    cand = [(int(valid[j]), codes[j]) for j in range(len(codes))
            if "." in codes[j] and not codes[j].endswith(".BJ")]
    cand.sort(key=lambda x: (-x[0], x[1]))
    chosen = [c for _, c in cand[:N_STOCKS]]
    stock_dates = dates[-260:]
    assert stock_dates[-1] == TARGET_DATE, "面板末日不是目标日"

    stock_written = []
    for code in chosen:
        c6, mk = code.split(".")
        d = mk.lower()
        src = os.path.join(TDX, "vipdoc", d, "lday", "%s%s.day" % (d, c6))
        recs = read_day_tail(src)
        if recs:
            write_day(os.path.join(ISOLATED_TDX, "vipdoc", d, "lday",
                                   "%s%s.day" % (d, c6)), recs)
            stock_written.append(code)

    # ③ 配置文件只读复制到隔离 TDX 根
    for name in ("tdxzs.cfg", "tdxhy.cfg"):
        src = os.path.join(TDX, "T0002", "hq_cache", name)
        dst = os.path.join(ISOLATED_TDX, "T0002", "hq_cache", name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(src, "rb") as f:
            blob = f.read()
        with open(dst, "wb") as f:
            f.write(blob)

    # ④ sector_rs.json 复制到隔离 cache（load_members / _sig 只读输入）
    for name in ("sector_rs.json",):
        src = os.path.join(MIAOFA, "data", name)
        with open(src, "rb") as f:
            blob = f.read()
        with open(os.path.join(ISOLATED_CACHE, name), "wb") as f:
            f.write(blob)

    # ⑤ 生成 TQ 前复权 fixture（来自 _mbi_raw.npz 真实前复权面板）
    pos = {c: j for j, c in enumerate(codes)}
    sel = [c for c in stock_written if c in pos]
    jdx = [pos[c] for c in sel]
    fixture = {
        "target_date": TARGET_DATE,
        "dates": [str(d) for d in stock_dates],
        "stock_codes": sel,
        "close": np.round(close[-260:][:, jdx], 6).tolist(),
        "high": np.round(z["high"].astype(float)[-260:][:, jdx], 6).tolist(),
        "low": np.round(z["low"].astype(float)[-260:][:, jdx], 6).tolist(),
        "amount": np.round(np.nan_to_num(z["amt"].astype(float)[-260:][:, jdx]), 2).tolist(),
        "index_bars": {},
    }
    for c in idx_written:
        recs = read_day_tail(os.path.join(ISOLATED_TDX, "vipdoc", "sh", "lday", "sh" + c + ".day"))
        rows = []
        for r in recs:
            dt, _o, _h, _l, cl, _a, _v, _rs = struct.unpack("<IIIIIfII", r)
            rows.append([dt, round(cl / 100.0, 4)])
        fixture["index_bars"][c] = rows
    with open(ISOLATED_FIXTURE, "w", encoding="utf-8") as f:
        json.dump(fixture, f, ensure_ascii=False, separators=(",", ":"))

    out = {
        "target_date": TARGET_DATE,
        "bars_per_day": BARS,
        "isolated_tdx": ISOLATED_TDX,
        "isolated_cache": ISOLATED_CACHE,
        "fixture_sha256": sha256_file(ISOLATED_FIXTURE),
        "index_day_files": len(idx_written),
        "stock_day_files": len(stock_written),
        "tq_front_stock_codes": len(sel),
        "tq_front_bars": len(stock_dates),
        "cfg_sha256": {n: sha256_file(os.path.join(ISOLATED_TDX, "T0002", "hq_cache", n))
                       for n in ("tdxzs.cfg", "tdxhy.cfg")},
    }
    with open(os.path.join(HERE, "fixture_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return out


if __name__ == "__main__":
    main()
