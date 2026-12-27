# -*- coding: utf-8 -*-
"""A股量化择时雷达 —— 数据增量更新

用法:
  python radar_update.py                 # 拉取最新K线 -> 计算缺失交易日 -> 生成 radar_data.js
  python radar_update.py --since 2026-09-09   # 强制从指定日期重算
  python radar_update.py --no-fetch      # 只用现有缓存计算（调试）
口径（与源页面一致）:
  maN   = 收盘价 > N日简单均线 的占比(%), 分母=当日有成交股票数
  bti   = EMA(100*adv/(adv+dec), 10)
  nh/nl = 创250日最高/最低价(含当日) 家数;  diff = nh - nl
  strong= close/HHV(high,250) >= 0.9 且上市满60日
  stage2= C>MA50>MA150>MA200 且 MA200连续20日向上 且 距200日低点>30% 且 距200日高点回撤<25%
  *Avg  = 对应序列最近250日均值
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
def L(*a):
    s = " ".join(str(x) for x in a); LOG.append(s); print(s, flush=True)


def kline(sym, n=320):
    u = "%s?param=%s,day,,,%d,qfq" % (PROXY, sym, n)
    for _ in range(3):
        try:
            r = requests.get(u, headers=HDR, timeout=25)
            node = r.json()["data"][sym]
            arr = node.get("qfqday") or node.get("day")
            if not arr:
                return None
            return {row[0]: (float(row[1]), float(row[3]), float(row[4]), float(row[2]))
                    for row in arr}   # o,h,l,c
        except Exception:
            time.sleep(0.5)
    return None


def ffill(a):
    idx = np.where(~np.isnan(a), np.arange(a.shape[1]), 0)
    np.maximum.accumulate(idx, axis=1, out=idx)
    return a[np.arange(a.shape[0])[:, None], idx]


class Store:
    def __init__(self):
        self.arr = np.load(os.path.join(R, "arr.npy"))
        m = json.load(io.open(os.path.join(R, "meta.json"), encoding="utf-8"))
        self.codes = m["codes"]; self.axis = list(m["axis"])
        self.pos = {d: i for i, d in enumerate(self.axis)}

    def save(self):
        np.save(os.path.join(R, "arr.npy"), self.arr)
        io.open(os.path.join(R, "meta.json"), "w", encoding="utf-8").write(
            json.dumps({"codes": self.codes, "axis": self.axis}))

    def fetch_latest(self, tail=12):
        """增量拉取最近 tail 根K线，必要时扩展日期轴"""
        idxk = kline(IDX, tail)
        new_dates = [d for d in sorted(idxk.keys()) if d not in self.pos]
        if not new_dates:
            L("no new trading day from index (last=%s)" % self.axis[-1])
        else:
            L("new days: %s" % new_dates)
            self.axis.extend(new_dates)
            self.pos = {d: i for i, d in enumerate(self.axis)}
            pad = np.full((self.arr.shape[0], len(new_dates), 4), np.nan, dtype=np.float32)
            self.arr = np.concatenate([self.arr, pad], axis=1)
        # 指数自身入库（作为第0行之外的独立数据）
        self.idxk = idxk
        t0 = time.time()
        n = len(self.codes)
        done = [0]

        def work(i):
            return i, kline(self.codes[i], tail)

        with ThreadPoolExecutor(max_workers=24) as ex:
            for f in as_completed([ex.submit(work, i) for i in range(n)]):
                i, kd = f.result()
                done[0] += 1
                if done[0] % 1000 == 0:
                    L("  fetched %d/%d %.0fs" % (done[0], n, time.time() - t0))
                if not kd:
                    continue
                for d, v in kd.items():
                    j = self.pos.get(d)
                    if j is not None:
                        self.arr[i, j] = v
        L("fetch done %.0fs" % (time.time() - t0))

    def compute(self, t):
        """计算日期轴位置 t 的指标"""
        O = ffill(self.arr[:, :t + 1, 0]); Hh = ffill(self.arr[:, :t + 1, 1])
        Ll = ffill(self.arr[:, :t + 1, 2]); C = ffill(self.arr[:, :t + 1, 3])
        valid = ~np.isnan(self.arr[:, :t + 1, 3])
        c_t = C[:, t]
        live = valid[:, t]
        denom = int(live.sum())

        def ma(n, at=None):
            at = t if at is None else at
            w = np.where(valid[:, at - n + 1:at + 1], C[:, at - n + 1:at + 1], np.nan)
            with np.errstate(invalid="ignore", all="ignore"):
                return np.nanmean(w, axis=1)

        res = {"total": denom}
        for n in (5, 50, 120, 250):
            m = ma(n)
            res["ma%d" % n] = round(100.0 * float(((c_t > m) & live).sum()) / denom, 2)

        hw = np.where(valid[:, t - 249:t + 1], Hh[:, t - 249:t + 1], np.nan)
        lw = np.where(valid[:, t - 249:t + 1], Ll[:, t - 249:t + 1], np.nan)
        with np.errstate(all="ignore"):
            hhv = np.nanmax(hw, axis=1); llv = np.nanmin(lw, axis=1)
        cntw = valid[:, t - 249:t + 1].sum(axis=1)
        selw = (cntw >= 250) & live   # v92: 全项目统一 250 交易日预热
        res["nh"] = int(((Hh[:, t] >= hhv - 1e-9) & selw).sum())
        res["nl"] = int(((Ll[:, t] <= llv + 1e-9) & selw).sum())
        res["diff"] = res["nh"] - res["nl"]

        cnt_all = valid.sum(axis=1)
        strong = ((c_t / hhv) >= 0.9) & (cnt_all >= 250) & live   # v92: Near 250D High 统一 250 日预热
        res["strong"] = round(100.0 * float(strong.sum()) / denom, 2)

        m50, m150, m200 = ma(50), ma(150), ma(200)
        base = (c_t > m50) & (m50 > m150) & (m150 > m200)
        up = np.ones(len(self.codes), dtype=bool)
        for k in range(19):
            up &= (ma(200, t - k) > ma(200, t - k - 1))
        ll200 = np.nanmin(np.where(valid[:, t - 199:t + 1], Ll[:, t - 199:t + 1], np.nan), axis=1)
        hh200 = np.nanmax(np.where(valid[:, t - 199:t + 1], Hh[:, t - 199:t + 1], np.nan), axis=1)
        with np.errstate(all="ignore", invalid="ignore"):
            cond = base & up & ((c_t - ll200) / ll200 > 0.30) & ((hh200 - c_t) / hh200 < 0.25)
        cond &= (cnt_all >= 250)   # v92: Stage2 统一 250 日预热（与四象限/近250日高点一致）
        res["stage2"] = round(100.0 * float(np.nan_to_num(cond).astype(bool).sum()) / denom, 2)

        prev = C[:, t - 1]
        both = live & valid[:, t - 1]
        res["adv"] = int(((c_t > prev) & both).sum())
        res["dec"] = int(((c_t < prev) & both).sum())
        return res


def signal(short, long_):
    d = short - long_
    if short >= 70 and d >= 25: return "短线过热"
    if short >= 55 and long_ < 40 and d >= 25: return "短热长冷"
    if short >= 55 and long_ >= 50: return "双线共振"
    if long_ < 25: return "长线低位"
    return "震荡中性"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--since", default="")
    a = ap.parse_args()

    src_path = os.path.join(ROOT, "radar_data.js")
    txt = io.open(src_path, encoding="utf-8").read()
    data = json.loads(re.search(r"window\.RADAR_DATA\s*=\s*(\{.*\})\s*;?\s*$", txt, re.S).group(1))
    h = data["hist"]
    last = h["dates"][-1]
    L("existing data as_of=%s last=%s len=%d" % (data["as_of"], last, len(h["dates"])))

    st = Store()
    if not a.no_fetch:
        st.fetch_latest(tail=12)
        st.save()

    start_i = st.pos[last] + 1 if last in st.pos else (len(st.axis) - 1)
    if a.since and a.since in st.pos:
        start_i = st.pos[a.since]
    todo = st.axis[start_i:]
    L("to compute: %s" % todo)
    if not todo:
        L("already up to date")
        return 0

    idxk = getattr(st, "idxk", None) or kline(IDX, 12)
    bti = float(h["bti"][-1])
    k = 2.0 / 11.0
    added = []
    for d in todo:
        t = st.pos[d]
        r = st.compute(t)
        x = 100.0 * r["adv"] / max(1, r["adv"] + r["dec"])
        bti = k * x + (1 - k) * bti
        r["bti"] = round(bti, 2)
        ik = idxk.get(d) or kline(IDX, 12).get(d)
        r["idx"] = ik
        added.append((d, r))
        L("  %s %s" % (d, {kk: r[kk] for kk in ("ma5", "ma50", "ma120", "ma250", "bti", "nh", "nl", "strong", "stage2", "adv", "dec", "total")}))

    # 追加
    for d, r in added:
        h["dates"].append(d)
        for key in ("ma5", "ma50", "ma120", "ma250"):
            h[key].append(r[key])
        h["bti"].append(r["bti"])
        h["nh"].append(r["nh"]); h["nl"].append(r["nl"]); h["diff"].append(r["diff"])
        h["strong"].append(r["strong"]); h["stage2"].append(r["stage2"])
        h["adv"].append(r["adv"]); h["dec"].append(r["dec"])
        o, hi, lo, c = r["idx"]
        h["idxO"].append(round(o, 2)); h["idxH"].append(round(hi, 2))
        h["idxL"].append(round(lo, 2)); h["idxC"].append(round(c, 2))
    # 均值（250日窗口，含新数据）
    for key, avg in (("strong", "strongAvg"), ("stage2", "stage2Avg")):
        s = h[key]
        base_n = len(h["dates"]) - len(added)
        for j in range(base_n, len(h["dates"])):
            w = s[max(0, j - 249):j + 1]
            h[avg].append(round(sum(w) / len(w), 2))
    # P0/P1 扩展字段（ma20/ad/bm20/mo/zt/totAmt/rs80/count*/totalEff/...）：由 radar_ind_v2.py 重算，此处先补 None 占位
    # 通用补齐：任何非 dates 字段若短于 dates（说明是扩展指标），按差值补 None，避免新增字段漏登记导致 AssertionError
    for kk in list(h.keys()):
        if kk == "dates":
            continue
        gap = len(h["dates"]) - len(h[kk])
        if gap > 0:
            h[kk].extend([None] * gap)
    # 修正：确保长度一致
    for kk in h:
        assert len(h[kk]) == len(h["dates"]), (kk, len(h[kk]), len(h["dates"]))

    data["as_of"] = h["dates"][-1]
    data["generated_at"] = time.strftime("%Y/%m/%d %H:%M:%S")
    data["total_stocks"] = added[-1][1]["total"]

    out = "window.RADAR_DATA = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";"
    io.open(os.path.join(R, "radar_data.new.js"), "w", encoding="utf-8").write(out)
    L("written radar_data.new.js as_of=%s len=%d" % (data["as_of"], len(out)))

    # 摘要
    d, r = added[-1]
    short = (r["ma5"] + r["ma50"]) / 2
    long_ = (r["ma120"] + r["ma250"]) / 2
    sig = signal(short, long_)
    prev_c = h["idxC"][-2] if len(h["idxC"]) > 1 else r["idx"][3]
    chg = 100.0 * (r["idx"][3] - prev_c) / prev_c
    summ = {
        "date": d, "signal": sig, "short": round(short, 2), "long": round(long_, 2),
        "ma5": r["ma5"], "ma50": r["ma50"], "ma120": r["ma120"], "ma250": r["ma250"],
        "bti": r["bti"], "nh": r["nh"], "nl": r["nl"], "diff": r["diff"],
        "strong": r["strong"], "stage2": r["stage2"], "strongAvg": h["strongAvg"][-1],
        "stage2Avg": h["stage2Avg"][-1], "adv": r["adv"], "dec": r["dec"],
        "idx_close": round(r["idx"][3], 2), "idx_chg": round(chg, 2),
        "total": r["total"], "added_days": [x[0] for x in added],
    }
    io.open(os.path.join(R, "summary.json"), "w", encoding="utf-8").write(
        json.dumps(summ, ensure_ascii=False, indent=2))
    L("SUMMARY " + json.dumps(summ, ensure_ascii=False))

    io.open(os.path.join(R, "update_log.txt"), "w", encoding="utf-8").write("\n".join(LOG))
    io.open(os.path.join(ROOT, "radar_data.js"), "w", encoding="utf-8").write(out)
    L("local radar_data.js updated")

    # ---- P0/P1 扩展：增量补成交额/未复权价缓存 + 重算新指标，写回 radar_data.new.js / radar_data.js ----
    if added:
        try:
            import subprocess
            rc1 = subprocess.call([sys.executable, os.path.join(R, "radar_update_v2.py")])
            rc2 = subprocess.call([sys.executable, os.path.join(R, "radar_ind_v2.py")]) if rc1 == 0 else -1
            rc3 = subprocess.call([sys.executable, os.path.join(R, "radar_v90_stats.py")]) if rc2 == 0 else -1
            L("P0/P1 ext update rc: fetch=%s ind=%s v90=%s" % (rc1, rc2, rc3))
        except Exception as e:
            L("P0/P1 ext update FAILED (old indicators still produced): %s" % e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
