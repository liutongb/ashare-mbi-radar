# -*- coding: utf-8 -*-
"""A股量化择时雷达 —— P0/P1 扩展数据增量更新

在 radar_update.py 的 OHLC 缓存之外，增加：
  amount  成交额(元)          —— 上涨/下跌成交额、UDVR、占比
  volume  成交量(手)
  turn    换手率(%)
  prec    前收盘价(未复权)     -> 用于涨跌停判定
  tradable 是否计入涨跌停统计  -> 涨停/跌停/炸板/连板

用法:
  python radar_update_v2.py            # 增量：只补最新若干天
  python radar_update_v2.py --backfill # 全量回填 383 个交易日
  python radar_update_v2.py --no-fetch # 只用本地缓存重算指标（调试）

缓存文件（与 arr.npy 同目录）:
  ext.npy  float32 [N, T, 6]  列: amount(元), volume(手), turn(%), prec, (保留), tradable(0/1)
"""
import os, io, re, json, time, sys, argparse
import numpy as np
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53"
R = os.path.join(ROOT, "radar")
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
PROXY = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
IDX = "sz399106"
LOG = []

A, V, TURN, PREC, RESV, TRAD = 0, 1, 2, 3, 4, 5


def L(*a):
    s = " ".join(str(x) for x in a); LOG.append(s); print(s, flush=True)


def kline_full(sym, n):
    """返回 {date: (o,h,l,c, vol手, turn%, amt元)}（前复权）"""
    u = "%s?param=%s,day,,,%d,qfq" % (PROXY, sym, n)
    for _ in range(3):
        try:
            r = requests.get(u, headers=HDR, timeout=25)
            node = r.json()["data"][sym]
            arr = node.get("qfqday") or node.get("day")
            if not arr:
                return None
            out = {}
            for row in arr:
                d = row[0]
                try:
                    o, c, h, l = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                    vol = float(row[5]) if row[5] not in ("", None) else 0.0
                    turn = float(row[7]) if len(row) > 7 and row[7] not in ("", None) else None
                    amt = float(row[8]) if len(row) > 8 and row[8] not in ("", None) else None
                except (ValueError, IndexError):
                    continue
                out[d] = (o, h, l, c, vol, turn, amt)
            return out
        except Exception:
            time.sleep(0.4)
    return None


def kline_raw(sym, n):
    """未复权日线（用于涨跌停判定与真实成交额），返回 {date: (o,h,l,c,vol手,amt元)}"""
    u = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param=%s,day,,,%d," % (sym, n)
    for _ in range(3):
        try:
            r = requests.get(u, headers=HDR, timeout=25)
            node = r.json()["data"][sym]
            arr = node.get("day")
            if not arr:
                return None
            out = {}
            for row in arr:
                try:
                    o, c, h, l = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                    vol = float(row[5]) if row[5] not in ("", None) else 0.0
                    amt = float(row[8]) if len(row) > 8 and row[8] not in ("", None) else None
                except (ValueError, IndexError):
                    continue
                out[row[0]] = (o, h, l, c, vol, amt)
            return out
        except Exception:
            time.sleep(0.4)
    return None


class Meta:
    def __init__(self):
        m = json.load(io.open(os.path.join(R, "meta.json"), encoding="utf-8"))
        self.codes = m["codes"]
        self.axis = list(m["axis"])
        self.pos = {d: i for i, d in enumerate(self.axis)}
        self.names = json.load(io.open(os.path.join(R, "names.json"), encoding="utf-8"))
        self.N = len(self.codes)
        self.T = len(self.axis)


def load_ext():
    p = os.path.join(R, "ext.npy")
    if os.path.exists(p):
        return np.load(p)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--days", type=int, default=0, help="只补最近N天(默认全部缺失)")
    a = ap.parse_args()

    mt = Meta()
    N, T = mt.N, mt.T
    ext = load_ext()
    if ext is not None and ext.shape[0] == N and ext.shape[1] < T:
        pad = np.full((N, T - ext.shape[1], 6), np.nan, dtype=np.float32)
        ext = np.concatenate([ext, pad], axis=1)
        L("padded ext.npy ->", ext.shape)
    if ext is None or ext.shape[0] != N or ext.shape[1] != T:
        ext = np.full((N, T, 6), np.nan, dtype=np.float32)
        L("init ext.npy shape", ext.shape)

    def need_days():
        if a.backfill:
            return [i for i in range(T)]
        miss = []
        for j in range(T):
            if np.isnan(ext[:, j, A]).mean() > 0.5:  # 当日多数没额 -> 需抓
                miss.append(j)
        return miss

    if a.no_fetch:
        L("skip fetch")
    else:
        days = need_days()
        if days:
            L("fetch days %d (%s..%s)" % (len(days), mt.axis[days[0]], mt.axis[days[-1]]))
        # 增量只补最近几天：不需要每次拉全量 320 根（每日自动化耗时从 ~5min 降到 ~1min）
        n = (max(12, len(days) + 5) if len(days) <= 20 else max(320, len(days) + 5)) if days else 12
        t0 = time.time()

        def work(i):
            return i, kline_full(mt.codes[i], n), kline_raw(mt.codes[i], n)

        done = [0]
        pend = np.full((N, T, 2), np.nan, dtype=np.float32)  # amt, vol
        with ThreadPoolExecutor(max_workers=28) as ex:
            futs = [ex.submit(work, i) for i in range(N)]
            for f in as_completed(futs):
                i, kf, kr = f.result()
                done[0] += 1
                if done[0] % 800 == 0:
                    L("  fetched %d/%d %.0fs" % (done[0], N, time.time() - t0))
                if kf:
                    for d, v in kf.items():
                        j = mt.pos.get(d)
                        if j is None:
                            continue
                        # amt(万元) -> 元
                        if v[6] is not None:
                            ext[i, j, A] = v[6] * 10000.0
                        ext[i, j, V] = v[4]
                        if v[5] is not None:
                            ext[i, j, TURN] = v[5]
        L("fetch done %.0fs" % (time.time() - t0))
        np.save(os.path.join(R, "ext.npy"), ext)
        L("saved ext.npy")

    # ---- 用未复权日线填充 prec(前收) + 真实涨跌停判定所需的原始价 ----
    # 说明：arr.npy 是前复权价，除权日会出现价格跳变，不能直接用于涨跌停判定。
    # 这里另拉一份未复权日线，把 "未复权收盘 / 前收" 关系写入 ext 的 PREC 列（未复权前收），
    # 并把未复权收盘价存到 cache_raw.npy，供 radar_ind_v2 判定涨跌停。
    if not a.no_fetch:
        raw_p = os.path.join(R, "raw_close.npy")
        raw = np.load(raw_p) if os.path.exists(raw_p) else np.full((N, T), np.nan, dtype=np.float32)
        if raw.shape[0] == N and raw.shape[1] < T:
            raw = np.concatenate([raw, np.full((N, T - raw.shape[1]), np.nan, dtype=np.float32)], axis=1)
        if raw.shape != (N, T):
            raw = np.full((N, T), np.nan, dtype=np.float32)
        t0 = time.time()

        def work_raw(i):
            return i, kline_raw(mt.codes[i], n)

        done = [0]
        with ThreadPoolExecutor(max_workers=28) as ex:
            futs = [ex.submit(work_raw, i) for i in range(N)]
            for f in as_completed(futs):
                i, kr = f.result()
                done[0] += 1
                if done[0] % 800 == 0:
                    L("  raw fetched %d/%d %.0fs" % (done[0], N, time.time() - t0))
                if kr:
                    for d, v in kr.items():
                        j = mt.pos.get(d)
                        if j is not None:
                            raw[i, j] = v[3]  # 未复权收盘
        L("raw fetch done %.0fs" % (time.time() - t0))
        np.save(raw_p, raw)
        L("saved raw_close.npy")

    # ---- 报告覆盖率 ----
    cov = (~np.isnan(ext[:, :, A])).sum(axis=0)
    L("amount coverage: min=%d max=%d last=%d" % (cov.min(), cov.max(), cov[-1]))
    for j in range(max(0, T - 5), T):
        L("  %s cov=%d/%d sumAmt=%.1f万亿" % (mt.axis[j], cov[j], N,
          np.nansum(ext[:, j, A]) / 1e12))


if __name__ == "__main__":
    try:
        main()
    finally:
        io.open(os.path.join(R, "ext_fetch_log.txt"), "w", encoding="utf-8").write("\n".join(LOG))
