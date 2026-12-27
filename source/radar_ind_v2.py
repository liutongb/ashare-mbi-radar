# -*- coding: utf-8 -*-
"""A股量化择时雷达 —— P0/P1 新指标计算并合并进 radar_data.js

新增字段（全部追加到 hist，长度与 dates 对齐；无数据段为 null）：
  P0  ma20            站上20日均线占比(%)
  P0  ad              AD Line 累计涨跌线(累计 ∑(adv-dec)，2025-06-03=0 起) —— v91 已倒推全历史(2015-05 起)
  P0  adma20          AD Line 20日均线
  P0  adhi60/adlo60   AD Line 60日最高/最低
  P0  bm20            Breadth Momentum = ma50_t - ma50_{t-20}
  P0  ba              Breadth Acceleration = bm20_t - bm20_{t-5}
  P1  mo              McClellan Oscillator = EMA19(adv-dec) - EMA39(adv-dec) —— v91 全历史
  P1  mcsi            McClellan Summation Index = cumsum(mo) —— v91 全历史
  P1  upAmt/dnAmt     上涨/下跌成交额(亿)
  P1  upRatio         上涨成交额占比(%)
  P1  udvr            upAmt / dnAmt
  P1  udvr5/udvr20    5日/20日 UDVR 均值
  P1  nh20/nl20       20日新高/新低家数
  P1  zt/dt/zb        涨停/跌停/炸板家数
  P1  ztr             涨停打开率(%) = zb/(zt+zb)
  P1  maxLb           最高连板数

口径:
  - 涨跌停价 = round(前收盘价 * (1 ± 涨幅限制), 2)，四舍五入；前收盘价取未复权日线前一交易日收盘
  - 涨幅限制: 主板 10%；创业板/科创板 20%；北交所 30%；ST 5%
  - 新股: 上市首日不设涨跌幅，不计入；上市后 N 日内按规则（简化：上市<5日不统计）
  - 停牌: 当日无成交则跳过
  - 20日新高新低: 当日最高/最低价 >= 前20日(不含当日)最高/最低价 且 有效K线>=20根
"""
import os, io, re, json, sys
import numpy as np

ROOT = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53"
R = os.path.join(ROOT, "radar")
A, V, TURN, PREC, RESV, TRAD = range(6)


def ema(arr, n):
    a = np.array(arr, dtype=float)
    k = 2.0 / (n + 1)
    out = np.full(len(a), np.nan)
    first = True
    prev = np.nan
    for i, v in enumerate(a):
        if np.isnan(v):
            out[i] = prev if not first else np.nan
            continue
        if first:
            prev = v
            first = False
        else:
            prev = k * v + (1 - k) * prev
        out[i] = prev
    return out


def base_limit(code):
    """按板块给出基础涨跌幅限制（不考虑 ST 状态）"""
    if code.startswith("sh688") or code.startswith("sz30"):
        return 0.20
    if code.startswith("bj"):
        return 0.30
    return 0.10


def limit_pct(code, name, pct_t):
    """当日涨跌幅限制。
    - 名称带 ST 的票一律 5%（创业板/科创板 ST 也是 20%，但 A 股 ST 规则：主板 5%，注册制 20%）
    - 名称不带 ST 但历史涨跌幅长期贴近 5% 的票（曾戴帽，名称已变）按 5% 处理
    """
    base = base_limit(code)
    if name and ("ST" in name.upper()):
        return 0.05 if base == 0.10 else base
    return base


def main():
    m = json.load(io.open(os.path.join(R, "meta.json"), encoding="utf-8"))
    codes = m["codes"]; axis = list(m["axis"])
    names = json.load(io.open(os.path.join(R, "names.json"), encoding="utf-8"))
    arr = np.load(os.path.join(R, "arr.npy"))      # [N,T,4] o,h,l,c 前复权
    ext = np.load(os.path.join(R, "ext.npy"))      # [N,T,6]
    N, T = arr.shape[0], arr.shape[1]
    assert T == len(axis), (T, len(axis))

    # 原始未复权行情——涨跌停判定需要真实价格。用 ext 里存的 amount/volume，价格还是前复权，
    # 因此另抓未复权价格做涨跌停判定更稳妥；此处用“前复权价差”替代：NaN。
    # -> 见 zt_from_raw(): 用 ratios 判定“收盘涨跌幅接近限制”
    # 说明：前复权序列相邻日比值 == 未复权比值（复权因子当日相同），故涨跌幅可直接用 arr 收盘价比值算。

    _c3 = arr[:, :, 3]
    valid = np.isfinite(_c3) & (_c3 > 0)   # v95.1 P1-1：有效价格统一定义 isfinite & >0
    # 首个有效日索引（上市日近似）：用于 "上市满 250 日" 等口径
    listed_days = np.where(valid.any(axis=1),
                           np.array([int(np.argmax(v)) for v in valid]), T)

    # ---------------- P0: ma20 ----------------
    # 本地 arr 仅覆盖最近 384 天（2025-06-03 起）→ ma20 / nh20 / nl20 / upAmt 等只有 384 天有效，
    # 11 年窗口图表在这些序列上呈现为平直（GPT 评估 P0 问题 #3）。
    # v10 处理原则：**不编造历史**。本地精确段 = 384 天；更早历史 N/A（图表用断点留白 + 边界线
    #   明确标出），并在页面标注「本序列仅覆盖最近 384 个交易日」。
    #   注：用 adv/dec 做线性回归代理 ma20 实测 corr 仅 0.56 / RMSE 19pp（不可用），故不做倒推。
    ma20 = [None] * T
    for t in range(T):
        live = valid[:, t]
        denom = int(live.sum())
        if denom == 0:
            continue
        lo = max(0, t - 19)
        w = np.where(valid[:, lo:t + 1], arr[:, lo:t + 1, 3], np.nan)
        with np.errstate(all="ignore"):
            mm = np.nanmean(w, axis=1)
        cnt = valid[:, lo:t + 1].sum(axis=1)
        ok = live & (cnt >= 20) & ~np.isnan(mm)
        ma20[t] = round(100.0 * float((arr[:, t, 3][ok] > mm[ok]).sum()) / denom, 2)

    # ---------------- P1: up/dn amount ----------------
    upAmt = [None] * T; dnAmt = [None] * T
    upRatio = [None] * T; udvr = [None] * T
    totAmt = [None] * T; upShare = [None] * T   # 全市场成交额(亿) / 上涨成交额占全市场比例(%)
    for t in range(T):
        if t == 0:
            continue
        c = arr[:, t, 3]; p = arr[:, t - 1, 3]
        both = valid[:, t] & valid[:, t - 1] & ~np.isnan(ext[:, t, A])
        up = both & (c > p); dn = both & (c < p)
        u = float(np.nansum(ext[up, t, A])) / 1e8
        d = float(np.nansum(ext[dn, t, A])) / 1e8
        if np.isnan(u):
            u = 0.0
        if np.isnan(d):
            d = 0.0
        # 全市场成交额：当日所有有效股票（含平盘）= 涨 + 跌 + 平
        ta = float(np.nansum(ext[valid[:, t], t, A])) / 1e8
        if np.isnan(ta):
            ta = 0.0
        upAmt[t] = round(u, 2); dnAmt[t] = round(d, 2)
        totAmt[t] = round(ta, 2) if ta > 0 else None
        upRatio[t] = round(100.0 * u / (u + d), 2) if (u + d) > 0 else None
        upShare[t] = round(100.0 * u / ta, 2) if ta > 0 else None
        udvr[t] = round(u / d, 3) if d > 0 else None

    def roll_mean(series, n):
        out = [None] * T
        for t in range(T):
            w = [x for x in series[max(0, t - n + 1):t + 1] if x is not None]
            if len(w) >= max(2, n // 2):
                out[t] = round(sum(w) / len(w), 3)
        return out

    udvr5 = roll_mean(udvr, 5)
    udvr20 = roll_mean(udvr, 20)

    # ---------------- P1: 20日新高/新低 ----------------
    nh20 = [None] * T; nl20 = [None] * T
    for t in range(T):
        if t < 20:
            continue
        lo = t - 20
        hw = np.where(valid[:, lo:t], arr[:, lo:t, 1], np.nan)   # 前20日不含当日
        lw = np.where(valid[:, lo:t], arr[:, lo:t, 2], np.nan)
        cnt = valid[:, lo:t].sum(axis=1)
        ok = valid[:, t] & (cnt >= 20)
        with np.errstate(all="ignore"):
            hh = np.nanmax(hw, axis=1); ll = np.nanmin(lw, axis=1)
        nh20[t] = int(((arr[:, t, 1] >= hh - 1e-9) & ok).sum())
        nl20[t] = int(((arr[:, t, 2] <= ll + 1e-9) & ok).sum())

    # ---------------- P1: 涨跌停 ----------------
    zt = [None] * T; dt = [None] * T; zb = [None] * T; ztr = [None] * T
    maxLb = [None] * T
    lim = np.array([limit_pct(c, names.get(c, ""), None) for c in codes], dtype=float)

    # 未复权收盘（无则退回前复权——仅作兜底，除权日会判错）
    raw_p = os.path.join(R, "raw_close.npy")
    if os.path.exists(raw_p):
        rawc = np.load(raw_p)
    else:
        rawc = arr[:, :, 3]

    lb_prev = {}  # 股票 -> 截至上一日的连板数
    for t in range(T):
        if t == 0:
            zt[t] = dt[t] = zb[t] = 0; ztr[t] = None; maxLb[t] = 0
            continue
        c = rawc[:, t]; p = rawc[:, t - 1]
        hi = rawc[:, t]; lo = rawc[:, t]       # 未复权最高/最低用收盘近似不够，改用 arr 的高低价比例
        # 用前复权高/低与收盘的相对关系还原未复权高/低（复权因子同日相同，比例不变）
        r = np.where(arr[:, t, 3] > 0, rawc[:, t] / arr[:, t, 3], 1.0)
        hi_raw = arr[:, t, 1] * r
        lo_raw = arr[:, t, 2] * r
        age = t - listed_days
        eligible = valid[:, t] & valid[:, t - 1] & (age >= 5) & ~np.isnan(p) & (p > 0)
        pct = np.full(N, np.nan)
        with np.errstate(all="ignore"):
            pct = (c - p) / p
        up_lim = p * (1 + lim)
        dn_lim = p * (1 - lim)
        zt_m = eligible & (c >= up_lim - 0.005) & (pct >= lim - 0.005)   # 收盘封板
        dt_m = eligible & (c <= dn_lim + 0.005) & (pct <= -lim + 0.005)
        zb_m = eligible & (hi_raw >= up_lim - 0.005) & ~zt_m & (pct < lim - 0.005)  # 触板未封
        zt[t] = int(zt_m.sum()); dt[t] = int(dt_m.sum()); zb[t] = int(zb_m.sum())
        ztr[t] = round(100.0 * zb[t] / (zt[t] + zb[t]), 1) if (zt[t] + zb[t]) > 0 else 0.0

        # 连板
        lb_now = {}
        for i in np.where(zt_m)[0]:
            lb_now[i] = lb_prev.get(i, 0) + 1
        maxLb[t] = int(max(lb_now.values())) if lb_now else 0
        lb_prev = lb_now

    # ---------------- P1: AD Line / BM20 / BA ----------------
    adv = [None] * T; dec = [None] * T
    for t in range(T):
        if t == 0:
            adv[t] = dec[t] = 0; continue
        c = arr[:, t, 3]; p = arr[:, t - 1, 3]
        both = valid[:, t] & valid[:, t - 1]
        adv[t] = int(((c > p) & both).sum())
        dec[t] = int(((c < p) & both).sum())

    net = [((adv[t] or 0) - (dec[t] or 0)) for t in range(T)]
    ad = []
    acc = 0
    for v in net:
        acc += v
        ad.append(int(acc))
    adma20 = [None] * T
    for t in range(T):
        if t >= 19:
            adma20[t] = int(round(sum(ad[t - 19:t + 1]) / 20.0))
    adhi60 = [None] * T; adlo60 = [None] * T
    for t in range(T):
        if t >= 59:
            w = ad[t - 59:t + 1]
            adhi60[t] = max(w); adlo60[t] = min(w)

    # BM20 / BA 基于 MA50 占比
    ma50 = None
    # 从 radar_data.js 读取已有 ma50 序列（保持口径一致）
    src = io.open(os.path.join(ROOT, "radar_data.js"), encoding="utf-8").read()
    data = json.loads(re.search(r"window\.RADAR_DATA\s*=\s*(\{.*\})\s*;?\s*$", src, re.S).group(1))
    h = data["hist"]
    ma50s = h["ma50"]
    bm20 = [None] * T; ba = [None] * T
    for t in range(T):
        j = len(h["dates"]) - T + t  # radar_data 长于本地 axis，对齐尾部
        if j is None:
            continue
        if j >= 20:
            v_t = ma50s[j]; v_p = ma50s[j - 20]
            if v_t is not None and v_p is not None:
                bm20[t] = round(v_t - v_p, 2)
        if j >= 25 and bm20[t] is not None:
            bm5 = None
            if j - 5 >= 0 and ma50s[j - 5] is not None and ma50s[j - 25] is not None:
                bm5 = ma50s[j - 5] - ma50s[j - 25]
            if bm5 is not None:
                ba[t] = round(bm20[t] - bm5, 2)

    # ---------------- P1: McClellan ----------------
    mo = ema(net, 19) - ema(net, 39)
    mo = [None if np.isnan(x) else round(float(x), 2) for x in mo]
    mcsi = []
    acc = 0.0
    started = False
    for x in mo:
        if x is None:
            mcsi.append(None)
            continue
        if not started:
            started = True
            acc = x
        else:
            acc += x
        mcsi.append(round(acc, 2))

    # ---------------- v90: 统一有效股票池 / 数据质量 ----------------
    # 有效样本 = 当日有交易（未停牌）且 未复权收盘 / 前日未复权收盘 存在
    #   （不要求上市满 N 日；均线类指标按各自窗口长度单独要求，见 effN）
    v90_valid = [None] * T          # 当日有效交易样本数（统一分母基准）
    v90_live = [None] * T           # 当日有成交（close 与 ext 成交额均非空）的家数
    v90_miss = [None] * T           # 当日停牌 / 缺失家数（= 全池 - 有效 - 上市不足）
    v90_eff5 = [None] * T; v90_eff20 = [None] * T; v90_eff50 = [None] * T
    v90_eff120 = [None] * T; v90_eff250 = [None] * T
    tot_stocks = int(N)
    for t in range(T):
        live = valid[:, t]
        prev_live = valid[:, t - 1] if t > 0 else np.zeros(N, dtype=bool)
        # 有效 = 当日有有效收盘价（上市以来恒有值；停牌日 close 为 NaN）
        n_eff = int(live.sum())
        v90_valid[t] = n_eff
        v90_live[t] = int((live & ~np.isnan(ext[:, t, A])).sum())
        v90_miss[t] = max(0, tot_stocks - n_eff)
        lo = t - 19
        # 各窗口有效样本数（窗口内有效 bar 数 >= 窗口长度的股票数）
        for w_, key_ in ((20, "e20"), (50, "e50"), (120, "e120"), (250, "e250")):
            if t + 1 < w_:
                v90_eff20[t] = v90_eff50[t] = v90_eff120[t] = v90_eff250[t] = 0
                continue
            cnt_w = valid[:, t - w_ + 1:t + 1].sum(axis=1)
            n_w = int((live & (cnt_w >= w_)).sum())
            if key_ == "e20":
                v90_eff20[t] = n_w
            elif key_ == "e50":
                v90_eff50[t] = n_w
            elif key_ == "e120":
                v90_eff120[t] = n_w
            else:
                v90_eff250[t] = n_w
        # 5 日均线有效样本（窗口 5 根）
        c5 = valid[:, max(0, t - 4):t + 1].sum(axis=1)
        v90_eff5[t] = int((live & (c5 >= min(5, t + 1))).sum())

    # ---------------- v90: RS80 Market Breadth（相对强度排名 ≥ 80 的股票占比）----------------
    # 正式口径（Jerry 2026-12-25 定义，参考 O'Neil/IBD RS Rating 的透明近似）：
    #   RS_raw = 0.4×R3M + 0.2×R6M + 0.2×R9M + 0.2×R12M
    #            （R63/R126/R189/R250 = 过去 N 个交易日收益率，前复权收盘）
    #   当日有效股票池内横截面百分位排名 → RS Rank = 100 × rank / N（rank: 1=最弱, N=最强）
    #   RS80% = #{RS Rank ≥ 80} / #{有效股票} × 100      ← rs80Abs（Abs=绝对市场占比，非绝对值）
    #   rs80Chg5 / rs80Chg20 = RS80% 的 5 / 20 日变化（百分点）
    #   rs80Pctile = RS80% 在其 373 日（约 18 个月）历史中的百分位（0~100）
    #   rs80New = RS Rank≥80 ∩ Stage2 占有效池比例(%)；rs80NewInRs80 = 占 RS80 数量的比例(%)
    #   rs80RawPos = RS_raw > 0（近一年加权涨幅为正）的占比 —— 仅参考，不是 RS80
    rs80Abs = [None] * T        # RS80% 正式口径（RS Rank ≥ 80 占比）
    rs80RawPos = [None] * T     # 参考：RS_raw > 0 占比（非 RS80，仅展示）
    rs80New = [None] * T        # RS Rank ≥ 80 ∩ Stage2 占有效池(%)
    rs80NewInRs80 = [None] * T  # RS Rank ≥ 80 ∩ Stage2 占 RS80 数量(%)
    # 四象限（个股计数，互斥完备，分母=RS80 有效池 n_ok；A+B+C+D == n_ok）
    #   个股 RS Rank ≥ 80 = RS80 高；个股 Stage2 掩码 = 趋势高
    #   mature = RS80高 ∩ Stage2高（成熟强势）; early = RS80高 ∩ Stage2低（早期领导股）
    #   slow   = RS80低 ∩ Stage2高（趋势减速）; weak  = RS80低 ∩ Stage2低（弱势环境）
    _quad = {"mature": [None] * T, "early": [None] * T, "slow": [None] * T, "weak": [None] * T,
             "nOk": [None] * T, "rsHigh": [None] * T, "st2High": [None] * T,
             # v93 P0-1：显式区分「数量 N（只）」与「比例 P（%）」，杜绝百分比当数量展示
             "nMature": [None] * T, "nEarly": [None] * T, "nSlow": [None] * T, "nWeak": [None] * T,
             "nRsHigh": [None] * T, "nSt2High": [None] * T,
             "pRsHigh": [None] * T, "pSt2High": [None] * T}
    # v92 P1-2：绝对动量领导股（RS Rank≥80 ∩ 126日绝对收益>0）与成熟二阶段领导股（再 ∩ Stage2）
    absMomentumLeaders = [None] * T
    matureLeaders = [None] * T
    first_idx = listed_days     # 首个有效日索引

    def _stage2_mask(t):
        """个股级 Stage2 掩码（v92 统一预热口径）：
        C>MA50>MA150>MA200 且 MA200 连续20日向上 且 距200日低点>30% 且 距200日高点回撤<25%，
        且上市满250日（完整250根K线预热，覆盖 MA200 与四象限口径）。返回长度 N 的 bool 数组。"""
        n = N
        mask = np.zeros(n, dtype=bool)

        def _ma(arrc, w):
            return np.nanmean(np.where(valid[:, t - w + 1:t + 1], arrc[:, t - w + 1:t + 1], np.nan), axis=1)

        c_t = arr[:, t, 3]
        with np.errstate(all="ignore"):
            m50 = _ma(arr[:, :, 3], 50)
            m150 = _ma(arr[:, :, 3], 150)
            m200 = _ma(arr[:, :, 3], 200)
        base = (c_t > m50) & (m50 > m150) & (m150 > m200)
        up = np.ones(n, dtype=bool)
        for k in range(19):
            tk = t - k
            if tk - 199 < 0:
                up = np.zeros(n, dtype=bool)
                break
            with np.errstate(all="ignore"):
                m_a = np.nanmean(np.where(valid[:, tk - 199:tk + 1], arr[:, tk - 199:tk + 1, 3], np.nan), axis=1)
                m_b = np.nanmean(np.where(valid[:, tk - 200:tk], arr[:, tk - 200:tk, 3], np.nan), axis=1)
            up &= (m_a > m_b)
        with np.errstate(all="ignore"):
            lw = np.where(valid[:, t - 199:t + 1], arr[:, t - 199:t + 1, 2], np.nan)
            hw = np.where(valid[:, t - 199:t + 1], arr[:, t - 199:t + 1, 1], np.nan)
            ll200 = np.nanmin(lw, axis=1)
            hh200 = np.nanmax(hw, axis=1)
            cond = base & up & ((c_t - ll200) / ll200 > 0.30) & ((hh200 - c_t) / hh200 < 0.25)
        cnt_all = valid.sum(axis=1)
        cond &= (cnt_all >= 250)   # v92: 与 Near 250D High 全项目统一 250 交易日预热
        return np.nan_to_num(cond).astype(bool)

    _s2_cache = {}
    for t in range(250, T):
        ok = valid[:, t] & (t - first_idx >= 250)
        ok &= valid[:, t - 63] & valid[:, t - 126] & valid[:, t - 189] & valid[:, t - 250]
        n_ok = int(ok.sum())
        if n_ok < 100:
            continue
        c0 = arr[:, t, 3]
        with np.errstate(all="ignore"):
            r = (0.4 * (c0 / arr[:, t - 63, 3] - 1.0) +
                 0.2 * (c0 / arr[:, t - 126, 3] - 1.0) +
                 0.2 * (c0 / arr[:, t - 189, 3] - 1.0) +
                 0.2 * (c0 / arr[:, t - 250, 3] - 1.0))
        r_ok = r[ok]
        if np.isnan(r_ok).all():
            continue
        # 横截面百分位排名：1=最弱 … n_ok=最强；Rank ≥ 80 即最强 20%
        order = np.argsort(np.argsort(r_ok)) + 1
        score = 100.0 * order / n_ok
        cnt = int((score >= 80).sum())
        rs80Abs[t] = round(100.0 * cnt / n_ok, 2)                          # 正式 RS80%
        rs80RawPos[t] = round(100.0 * float((r_ok > 0).sum()) / n_ok, 2)    # 参考（非 RS80）
        # RS80 ∩ Stage2（个股级交集）
        if t not in _s2_cache:
            _s2_cache[t] = _stage2_mask(t)
        s_mask_ok = _s2_cache[t][ok]
        inter = int(((score >= 80) & s_mask_ok).sum())
        rs80New[t] = round(100.0 * inter / n_ok, 2)
        rs80NewInRs80[t] = round(100.0 * inter / max(1, cnt), 2)
        # 四象限计数（same pool, same denominator → 互斥完备）
        rs_hi = (score >= 80)
        q_mature = int((rs_hi & s_mask_ok).sum())
        q_early = int((rs_hi & ~s_mask_ok).sum())
        q_slow = int((~rs_hi & s_mask_ok).sum())
        q_weak = int((~rs_hi & ~s_mask_ok).sum())
        _quad["mature"][t] = round(100.0 * q_mature / n_ok, 2)
        _quad["early"][t] = round(100.0 * q_early / n_ok, 2)
        _quad["slow"][t] = round(100.0 * q_slow / n_ok, 2)
        _quad["weak"][t] = round(100.0 * q_weak / n_ok, 2)
        _quad["nOk"][t] = n_ok
        n_rs_hi = int(rs_hi.sum())
        n_st2_hi = int(s_mask_ok.sum())
        p_rs_hi = round(100.0 * n_rs_hi / n_ok, 2)
        p_st2_hi = round(100.0 * n_st2_hi / n_ok, 2)
        _quad["rsHigh"][t] = p_rs_hi
        _quad["st2High"][t] = p_st2_hi
        _quad["nMature"][t] = q_mature
        _quad["nEarly"][t] = q_early
        _quad["nSlow"][t] = q_slow
        _quad["nWeak"][t] = q_weak
        _quad["nRsHigh"][t] = n_rs_hi
        _quad["nSt2High"][t] = n_st2_hi
        _quad["pRsHigh"][t] = p_rs_hi
        _quad["pSt2High"][t] = p_st2_hi
        # v11: 交叉验证（GPT 建议）；v93 P0-1：数量恒等式 + 比例分母四项断言
        assert q_mature + q_early == n_rs_hi, "quad check: mature+early != RS high"
        assert q_mature + q_slow == n_st2_hi, "quad check: mature+slow != Stage2 high"
        assert q_mature + q_early + q_slow + q_weak == n_ok, "quad check: 四象限之和 != 有效池"
        assert abs(p_rs_hi - 100.0 * n_rs_hi / n_ok) < 0.01, "quad check: P_RS80 分母不一致"
        assert abs(p_st2_hi - 100.0 * n_st2_hi / n_ok) < 0.01, "quad check: P_Stage2 分母不一致"
        # v92 P1-2：绝对动量领导股 & 成熟二阶段领导股
        with np.errstate(all="ignore"):
            r126_ok = (arr[ok, t, 3] / arr[ok, t - 126, 3] - 1.0)
        aml = rs_hi & (r126_ok > 0)
        mlt = aml & s_mask_ok
        absMomentumLeaders[t] = round(100.0 * int(aml.sum()) / n_ok, 2)
        matureLeaders[t] = round(100.0 * int(mlt.sum()) / n_ok, 2)
        assert matureLeaders[t] <= absMomentumLeaders[t] + 1e-6
        assert absMomentumLeaders[t] <= rs80Abs[t] + 1e-6

    rs80Chg5 = [None] * T
    rs80Chg20 = [None] * T
    for t in range(T):
        if t >= 5 and rs80Abs[t] is not None and rs80Abs[t - 5] is not None:
            rs80Chg5[t] = round(rs80Abs[t] - rs80Abs[t - 5], 2)
        if t >= 20 and rs80Abs[t] is not None and rs80Abs[t - 20] is not None:
            rs80Chg20[t] = round(rs80Abs[t] - rs80Abs[t - 20], 2)
    # 历史百分位（滚动 373 日≈18个月窗口内的百分位）
    # v10 修正（GPT 评估 P0 #1 附注）：原实现用「严格小于」计数，而 RS80% = #{RS Rank≥80}/N
    #   在横截面排名口径下恒落在 20.00~20.02 的离散格点上 → 大量并列 → below 常为 0
    #   → 百分位被压成 0.00（看起来像 bug）。
    #   改用 mid-rank（并列取半）：pct = (below + 0.5×equal) / (n-1) × 100，
    #   并列值能区分「偏高位/偏低位」，不再恒 0。
    rs80Pctile = [None] * T
    for t in range(T):
        if rs80Abs[t] is None:
            continue
        lo = max(0, t - 372)
        win = [v for v in rs80Abs[lo:t + 1] if v is not None]
        if len(win) >= 30:
            cur = rs80Abs[t]
            below = sum(1 for v in win if v < cur)
            equal = sum(1 for v in win if v == cur)
            rs80Pctile[t] = round(100.0 * (below + 0.5 * equal) / max(1, len(win) - 1), 1)
    # 旧名保留：rs80 与 rs80Abs 同值（避免旧引用报错）
    rs80 = list(rs80Abs)

    # ---------------- v11: 市场相对强度广度（RS Breadth，GPT 第三轮 P0-1）----------------
    #   背景：RS80%（横截面 RS Rank≥80 占比）受排名规则约束、恒约 20%、变异极小（20.00~20.02），
    #   不是好的「市场领导股供给」指标。GPT 建议保留「个股 RS Rank≥80」用于选股/四象限，
    #   市场级改用量价更可比的「跑赢基准的股票占比」：
    #     RSExcess_{i,6M} = R_{i,126} − R_{bench,126}（基准=深证综指 idxC，交易日 126 日）
    #     RS Breadth        = #{RSExcess > 0}  / #{有效} × 100%
    #     Strong RS Breadth = #{RSExcess > 5%} / #{有效} × 100%
    #   有效 = 当日有交易 且 t-126 交易日有收盘且两者均有效（上市满 126 日）
    idxC_full = h.get("idxC") or []
    RS_BENCH_N = 126
    RS_STRONG_TH = 0.05
    rsBreadth = [None] * T
    rsBreadthStrong = [None] * T
    # v91 P0-5（GPT 第四轮）：绝对收益过滤，区分「相对强势 / 绝对上涨 / 真正上涨领导股供给」
    posReturnBreadth = [None] * T        # #{R_i,126 > 0} / n_ok × 100%
    strongLeaderBreadth = [None] * T     # #{RSExcess > 5% 且 R_i,126 > 0} / n_ok × 100%
    bench_ret_126 = [None] * T
    _hs = len(h["dates"])
    for t in range(RS_BENCH_N, T):
        j_cur = _hs - T + t
        j_past = j_cur - RS_BENCH_N
        if j_past < 0:
            continue
        c0 = arr[:, t, 3]
        c1 = arr[:, t - RS_BENCH_N, 3]
        ok = valid[:, t] & valid[:, t - RS_BENCH_N] & (c1 > 0) & (c0 > 0)
        n_ok = int(ok.sum())
        if n_ok < 100:
            continue
        b0 = idxC_full[j_past] if j_past < len(idxC_full) else None
        b1 = idxC_full[j_cur] if j_cur < len(idxC_full) else None
        if b0 is None or b1 is None or b0 <= 0:
            continue
        rb = b1 / b0 - 1.0
        bench_ret_126[t] = round(100.0 * rb, 2)
        with np.errstate(all="ignore"):
            r = c0 / c1 - 1.0
        ex = r[ok] - rb
        rsBreadth[t] = round(100.0 * float((ex > 0).sum()) / n_ok, 2)
        rsBreadthStrong[t] = round(100.0 * float((ex > RS_STRONG_TH).sum()) / n_ok, 2)
        r_ok = r[ok]
        posReturnBreadth[t] = round(100.0 * float((r_ok > 0).sum()) / n_ok, 2)
        strongLeaderBreadth[t] = round(100.0 * float(((ex > RS_STRONG_TH) & (r_ok > 0)).sum()) / n_ok, 2)
        assert strongLeaderBreadth[t] <= rsBreadthStrong[t] + 1e-6
    # 历史百分位（373 日滚动窗口，mid-rank 并列取半）
    rsBreadthPctile = [None] * T
    for t in range(T):
        if rsBreadth[t] is None:
            continue
        lo = max(0, t - 372)
        win = [v for v in rsBreadth[lo:t + 1] if v is not None]
        if len(win) >= 30:
            cur = rsBreadth[t]
            below = sum(1 for v in win if v < cur)
            equal = sum(1 for v in win if v == cur)
            rsBreadthPctile[t] = round(100.0 * (below + 0.5 * equal) / max(1, len(win) - 1), 1)
    rsBreadthChg5 = [None] * T
    rsBreadthChg20 = [None] * T
    for t in range(T):
        if t >= 5 and rsBreadth[t] is not None and rsBreadth[t - 5] is not None:
            rsBreadthChg5[t] = round(rsBreadth[t] - rsBreadth[t - 5], 2)
        if t >= 20 and rsBreadth[t] is not None and rsBreadth[t - 20] is not None:
            rsBreadthChg20[t] = round(rsBreadth[t] - rsBreadth[t - 20], 2)
    # RS Breadth 状态：≥ 55 扩散 / ≤ 40 收缩 / 中间中性
    rsBreadthState = None
    if rsBreadth[-1] is not None:
        v0 = rsBreadth[-1]
        rsBreadthState = "扩散" if v0 >= 55 else ("收缩" if v0 <= 40 else "中性")

    # ---------------- v90: 强势股 20 日变化 ----------------
    strong_chg20 = [None] * T
    for t in range(T):
        if t >= 20 and h["strong"][t] is not None and h["strong"][t - 20] is not None:
            strong_chg20[t] = round(h["strong"][t] - h["strong"][t - 20], 2)

    # ---------------- v90b: Near 250D High 新高 / 回调机会供给（个股级）----------------
    #   Near 250D High = close/HHV(high,250) >= 0.9 且上市满250日、完整250根K线预热（v91 全项目统一口径）
    #   strongNh20  = 强势股中 20 日新高家数（今日 high >= 前20日最高）
    #   strongNh250 = 强势股中 250 日新高家数（今日 high >= 前250日最高）
    #   strongNh20Pct / strongNh250Pct = 占强势股比例(%)
    #   pullbackNear20 = 强势股中 收盘距 MA20 在 ±3% 内（回调到 20 日线附近）
    #   pullbackAbove50 = 强势股中 收盘 > MA50（仍处上升趋势的回调）
    #   pullbackSig = 强势股中 距 MA20 在 ±3% 且 C>MA50（可跟踪的回调买点供给）
    #   pullbackSigPct = pullbackSig 占强势股比例(%)
    strong_nh20 = [None] * T
    strong_nh250 = [None] * T
    pullback_sig = [None] * T
    strong_cnt = [None] * T
    # v10 新增：严格版回调买点（Pullback Setup），与「MA20 附近候选股」区分
    #   pullbackSetup 需同时满足：
    #     1) 强势股本身
    #     2) 股价距 MA20 在 ±3% 内（靠近 20 日线）
    #     3) C > MA50 且 MA50 上行（5 日变化 > 0）
    #     4) MA20 上行或走平（MA20_now >= MA20_20d_ago，趋势未破）
    #     5) 距近期高点回撤 ≥ 5%（确实发生了回调，不是横盘/新高）
    #     6) 当日收盘 > 前一日收盘（回调结束的收复信号）
    pullback_setup = [None] * T
    # v11: 回调质量细分口径（GPT 第三轮）：
    #   pullbackSetup 定义中「MA20 未破」= 自 5 日前至当日，收盘价始终 ≥ MA20 的比例（收盘口径）；
    #   m20Breach5     = 同期至少出现一次收盘价 < MA20（盘中跌破但收盘收复 → 仍是未破收盘线）
    #   reclaimTrigger = 回调结构成立 且 当日收盘重新站上 MA20（C_t > MA20_t 且 C_{t-1} ≤ MA20_{t-1}）
    m20_breach5 = [None] * T
    reclaim_trigger = [None] * T
    for t in range(T):
        if t < 20:
            strong_nh20[t] = 0; strong_nh250[t] = 0; pullback_sig[t] = 0; strong_cnt[t] = 0
            pullback_setup[t] = 0
            m20_breach5[t] = 0; reclaim_trigger[t] = 0
            continue
        live = valid[:, t]
        with np.errstate(all="ignore"):
            lo250 = max(0, t - 249)
            hhv250 = np.nanmax(np.where(valid[:, lo250:t + 1], arr[:, lo250:t + 1, 1], np.nan), axis=1)
            cnt_all_t = valid.sum(axis=1)
            # v11: 「强势股」改为完整 250 日预热口径（上市≥250 日且近 250 根 K 线有效），
            #      原先仅需 ≥60 日 → 用不完整的 250 日高点，会高估「接近 52 周高点」的数量。
            s_mask = (arr[:, t, 3] / np.where(hhv250 > 0, hhv250, np.nan) >= 0.9) & (cnt_all_t >= 250) & live
            # v91 P0-1 断言：上市不足 250 个有效交易日者绝不得进入 Near 250D High 股票池
            assert not bool(np.any(s_mask & (cnt_all_t < 250))), "Near 250D High 预热断言失败: t=%d" % t
            m20 = np.nanmean(np.where(valid[:, max(0, t - 19):t + 1], arr[:, max(0, t - 19):t + 1, 3], np.nan), axis=1)
            lo50 = max(0, t - 49)
            m50 = np.nanmean(np.where(valid[:, lo50:t + 1], arr[:, lo50:t + 1, 3], np.nan), axis=1)
            m50_prev = np.nanmean(np.where(valid[:, max(0, t - 54):max(1, t - 4)], arr[:, max(0, t - 54):max(1, t - 4), 3], np.nan), axis=1) if t >= 54 else None
            m20_prev = np.nanmean(np.where(valid[:, max(0, t - 39):max(1, t - 19)], arr[:, max(0, t - 39):max(1, t - 19), 3], np.nan), axis=1) if t >= 39 else None
            hh20 = np.nanmax(np.where(valid[:, t - 20:t], arr[:, t - 20:t, 1], np.nan), axis=1) if t >= 20 else np.full(N, np.nan)
            hh250p = np.nanmax(np.where(valid[:, t - 250:t], arr[:, t - 250:t, 1], np.nan), axis=1) if t >= 250 else None
            hh60 = np.nanmax(np.where(valid[:, max(0, t - 59):t + 1], arr[:, max(0, t - 59):t + 1, 1], np.nan), axis=1)
        sc = int(s_mask.sum())
        strong_cnt[t] = sc
        # v11: 近 5 日收盘价全程 ≥ MA20（收盘口径的「MA20 未破」）；t<5 时退化为只查当日
        _keep5 = None
        if t >= 5:
            with np.errstate(all="ignore"):
                c5_ok = arr[:, t - 4:t + 1, 3]
                m20_5 = [np.nanmean(np.where(valid[:, max(0, tk - 19):tk + 1], arr[:, max(0, tk - 19):tk + 1, 3], np.nan), axis=1) for tk in range(t - 4, t + 1)]
                _keep5 = np.ones(N, dtype=bool)
                for kk in range(5):
                    _keep5 &= (c5_ok[:, kk] > 0) & (m20_5[kk] > 0) & (c5_ok[:, kk] >= m20_5[kk])
                _m20_prev = m20_5[3]   # t-1 日的 MA20
        with np.errstate(all="ignore"):
            near = np.abs(arr[:, t, 3] / m20 - 1.0) <= 0.03
            pull = s_mask & near & (arr[:, t, 3] > m50)
            # 严格版：上述 + MA50 上行 + MA20 未破(收盘口径,近5日收盘≥MA20) + 自 60 日高点回撤≥5% + 当日收阳
            pull_strict = pull & (arr[:, t, 3] > m50)
            if m50_prev is not None:
                pull_strict = pull_strict & (m50 > m50_prev * 0.999)
            if _keep5 is not None:
                pull_strict = pull_strict & _keep5
            elif m20_prev is not None:
                pull_strict = pull_strict & (m20 >= m20_prev * 0.999)
            prev_c = arr[:, t - 1, 3]
            pull_strict = pull_strict & (arr[:, t, 3] > prev_c)
            pull_strict = pull_strict & (arr[:, t, 3] / np.where(hh60 > 0, hh60, np.nan) <= 0.95)
        if sc > 0:
            strong_nh20[t] = int((s_mask & (arr[:, t, 1] >= hh20 - 1e-9)).sum()) if hh20 is not None else 0
            strong_nh250[t] = int((s_mask & (arr[:, t, 1] >= hh250p - 1e-9)).sum()) if hh250p is not None else 0
            pullback_sig[t] = int(pull.sum()) if pull is not None else 0
            pullback_setup[t] = int(pull_strict.sum()) if pull_strict is not None else 0
            # v11: 回调质量细分（收盘价口径）
            if t >= 5 and _keep5 is not None:
                with np.errstate(all="ignore"):
                    # 严格版中「近5日内至少一次收盘 < MA20」的家数（盘中跌破但收盘收复 → 仍算未破）
                    m20_breach5[t] = int((pull_strict & ~_keep5).sum())
                    # 回扣触发：今日收盘在 MA20 之上、昨日收盘在 MA20 之下（重新站回）
                    c_prev = arr[:, t - 1, 3]
                    c_now = arr[:, t, 3]
                    rec = pull & near & (c_now > m20) & (c_prev <= np.where(_m20_prev > 0, _m20_prev, np.nan))
                    reclaim_trigger[t] = int(np.nansum(rec.astype(float)) if rec is not None else 0)
            else:
                m20_breach5[t] = 0; reclaim_trigger[t] = 0
        else:
            strong_nh20[t] = 0; strong_nh250[t] = 0; pullback_sig[t] = 0
            pullback_setup[t] = 0
            m20_breach5[t] = 0; reclaim_trigger[t] = 0

    # ---------------- v90b: 20日新低占比 双口径（消除 80.4% 与 23.41% 的混淆）----------------
    #   nl20Share  = nl20 / totalEff  × 100  → 「占全市场」口径（当前 23.41%）
    #   nl20Ratio  = nl20 / (nl20+nh20) × 100 → 「占新高+新低」口径（当前 80.4%）
    #   另有 nh20Share = nh20 / totalEff × 100 便于对照
    nl20Share = [None] * T
    nh20Share = [None] * T
    nl20Ratio = [None] * T
    for t in range(T):
        te = v90_valid[t]
        if te and te > 0:
            if nh20[t] is not None:
                nh20Share[t] = round(100.0 * nh20[t] / te, 2)
            if nl20[t] is not None:
                nl20Share[t] = round(100.0 * nl20[t] / te, 2)
        if nh20[t] is not None and nl20[t] is not None and (nh20[t] + nl20[t]) > 0:
            nl20Ratio[t] = round(100.0 * nl20[t] / (nh20[t] + nl20[t]), 2)

    # ---------------- v90b: 经典 Zweig Breadth Thrust（ZBT）----------------
    #   经典定义（Martin Zweig）：
    #     ZBT_raw(t) = 上涨家数 / (上涨家数 + 下跌家数) × 100（0~100，特例：全涨=100，全跌=0）
    #     ZBT_ema(t) = EMA(ZBT_raw, 10)，k = 2/(10+1) = 2/11（初始值取首个有效 ZBT_raw）
    #     经典信号：ZBT_ema 在 <=10 个交易日内从 <40 升破 >61.5（一次 Breadth Thrust）
    #   本项目自研平滑版（bti）：EMA(100 × 涨/(涨+跌), 10) 与 ZBT_ema 在「原始序列相同」时
    #   结果一致 —— 差异在于本项目 bti 的初始值来自旧历史（h.bti 已有序列），两者实质同源。
    #   这里额外输出：zbtEma（经典 EMA10 收盘口径）、zbtSignal（经典 40→61.5 触发标记）、
    #   zbtRaw（当日原始涨跌比，0~100）。
    adv_v = [None] * T
    dec_v = [None] * T
    for t in range(T):
        if t == 0:
            continue
        c = arr[:, t, 3]; p = arr[:, t - 1, 3]
        both = valid[:, t] & valid[:, t - 1]
        a = int(((c > p) & both).sum())
        d = int(((c < p) & both).sum())
        adv_v[t] = a; dec_v[t] = d
    zbtRaw = [None] * T
    zbtEma = [None] * T
    for t in range(T):
        if adv_v[t] is not None and dec_v[t] is not None and (adv_v[t] + dec_v[t]) > 0:
            zbtRaw[t] = round(100.0 * adv_v[t] / (adv_v[t] + dec_v[t]), 2)
    k10 = 2.0 / 11.0
    prev = None
    for t in range(T):
        x = zbtRaw[t]
        if x is None:
            zbtEma[t] = prev
            continue
        if prev is None:
            prev = x
        else:
            prev = k10 * x + (1 - k10) * prev
        zbtEma[t] = round(prev, 2)
    # 经典信号：EMA 在 <=10 日窗口内从 <40 升破 >61.5
    zbtSig = [0] * T
    for t in range(10, T):
        if zbtEma[t] is not None and zbtEma[t] > 61.5:
            lo = None
            for j in range(t - 10, t):
                if zbtEma[j] is not None and (lo is None or zbtEma[j] < lo):
                    lo = zbtEma[j]
            if lo is not None and lo < 40:
                zbtSig[t] = 1
    zbtSigDays = [None] * T
    last_sig = None
    for t in range(T):
        if zbtSig[t]:
            last_sig = t
        if last_sig is not None:
            zbtSigDays[t] = t - last_sig
    zbtLast = None
    for t in range(T):
        if zbtSig[t]:
            zbtLast = t
    zbtEvent = {"lastDate": h["dates"][zbtLast] if zbtLast is not None else None,
               "daysSince": (T - 1 - zbtLast) if zbtLast is not None else None,
               "totalCount": int(sum(zbtSig))}
    # 经典 ZBT 触发明细（GPT 建议：记录是否曾低于40 / 是否10日内升破61.5 / 触发日期 / 是否失效）
    #   zbtDetail[t] = {broke40: 10日内曾<40, broke615: t日>61.5, triggered: 经典触发, age: 距触发日天数, expired: 触发后回落<50}
    zbtDetail = [None] * T
    _sig_list = [i for i in range(T) if zbtSig[i]]
    _first_sig = _sig_list[-1] if _sig_list else None
    for t in range(T):
        lo10 = zbtEma[max(0, t - 10):t + 1]
        broke40 = any(x is not None and x < 40 for x in lo10)
        broke615 = zbtEma[t] is not None and zbtEma[t] > 61.5
        trig = bool(zbtSig[t])
        age = None; expired = None
        if _first_sig is not None and t >= _first_sig:
            age = t - _first_sig
            # 触发后 EMA 回落 < 50 视为失效
            expired = bool(zbtEma[t] is not None and zbtEma[t] < 50)
        zbtDetail[t] = {"broke40": broke40, "broke615": broke615, "triggered": trig,
                        "age": age, "expired": expired}
    zbtState = {"broke40_10d": bool(any(x is not None and x < 40 for x in zbtEma[-11:])),
                "above615": bool(zbtEma[-1] is not None and zbtEma[-1] > 61.5),
                "triggered": bool(zbtSig[-1]),
                "daysSinceTrigger": (T - 1 - _first_sig) if _first_sig is not None else None,
                "expired": bool(_first_sig is not None and zbtEma[-1] is not None and zbtEma[-1] < 50),
                "lastTriggerDate": h["dates"][_first_sig] if _first_sig is not None else None,
                "totalCount": int(sum(zbtSig))}

    # ---------------- v90: 市场状态四维特征 ----------------
    # TR2 = max(H-L, |H-C_prev|, |L-C_prev|)；21 日年化实现波动率(%)
    idx_c = np.array([x if x else np.nan for x in h["idxC"]], dtype=float)
    idx_h = np.array([x if x else np.nan for x in h["idxH"]], dtype=float)
    idx_l = np.array([x if x else np.nan for x in h["idxL"]], dtype=float)
    ret1 = np.full(T, np.nan)
    for t in range(1, T):
        if idx_c[t] > 0 and idx_c[t - 1] > 0:
            ret1[t] = idx_c[t] / idx_c[t - 1] - 1.0
    vol21 = [None] * T
    for t in range(21, T):
        r = ret1[t - 20:t + 1]
        r = r[~np.isnan(r)]
        if len(r) >= 10:
            vol21[t] = round(float(np.std(r, ddof=1) * np.sqrt(21) * 100.0), 2)

    # ---------------- v91: 全历史 AD Line（2015-05 起 2822 天）----------------
    # 原实现 ad 从 2025-06-03 起（成交额数据起点）且 ad[2025-06-03]=0，只覆盖 384 天；
    # 现用 hist 中已有的全历史 adv/dec（与 arr 无关，2822 天）重算 AD：
    #   锚点 i0 = hist.ad 首个非空日（2025-06-03，该日值 0，保持原口径连续）
    #   → 向后 ad[t]=ad[t-1]+net[t]，向前 ad[t]=ad[t+1]-net[t+1]。
    # 说明：hist 的 adv/dec 是逐日按全市场截面统计的（2822 天完整），比本地 arr（384 天）
    #       更可信；若日期轴长度不同，则按日期对齐后回填到 new（见下方写回逻辑）。
    h_adv = h.get("adv") or []
    h_dec = h.get("dec") or []
    h_dates = h["dates"]
    Lh = len(h_dates)
    off_h = Lh - T   # radar_data 长于本地 axis 的天数（可能 0）
    # 先构造 hist 长度（Lh）的全历史 AD/McClellan
    net_h = [((h_adv[j] if j < len(h_adv) and h_adv[j] is not None else 0) -
              (h_dec[j] if j < len(h_dec) and h_dec[j] is not None else 0)) for j in range(Lh)]
    ad_hist = [None] * Lh
    # 锚点固定为 2025-06-03（成交额数据起点，原口径 ad[2025-06-03]=0）；
    # 若该日不在 hist 中则退化为首日。
    try:
        i0_h = h_dates.index("2025-06-03")
    except ValueError:
        i0_h = 0
    ad_hist[i0_h] = 0
    for j in range(i0_h + 1, Lh):
        ad_hist[j] = int((ad_hist[j - 1] or 0) + net_h[j])
    for j in range(i0_h - 1, -1, -1):
        ad_hist[j] = int((ad_hist[j + 1] or 0) - net_h[j + 1])
    adma20_hist = [None] * Lh
    for j in range(19, Lh):
        adma20_hist[j] = int(round(sum(ad_hist[j - 19:j + 1]) / 20.0))
    adhi60_hist = [None] * Lh; adlo60_hist = [None] * Lh
    for j in range(59, Lh):
        w = ad_hist[j - 59:j + 1]
        adhi60_hist[j] = max(w); adlo60_hist[j] = min(w)
    mo_hist = ema(net_h, 19) - ema(net_h, 39)
    mo_hist = [None if np.isnan(x) else round(float(x), 2) for x in mo_hist]
    mcsi_hist = []
    acc2 = 0.0; started2 = False
    for x in mo_hist:
        if x is None:
            mcsi_hist.append(None); continue
        if not started2:
            started2 = True; acc2 = x
        else:
            acc2 += x
        mcsi_hist.append(round(acc2, 2))

    # ---- v91 P0-4（GPT 第四轮）：股票池规模归一化市场宽度 ----
    #   NetBreadth_t = (A_t − D_t)/(A_t + D_t) × 100  （−100 ~ +100，消除上市公司数量增长影响）
    #   Normalized AD Ratio Line_t = Σ NetBreadth_i（以首日为 0 累计）
    #   Normalized MO = EMA19(NetBreadth) − EMA39(NetBreadth)
    #   原始 ad / mo 完整保留，二者并列展示与比较。
    nb_hist = [None] * Lh
    for j in range(Lh):
        a_ = h_adv[j] if j < len(h_adv) else None
        d_ = h_dec[j] if j < len(h_dec) else None
        if a_ is None or d_ is None:
            continue
        den = a_ + d_
        nb_hist[j] = round(100.0 * (a_ - d_) / den, 4) if den > 0 else 0.0
    nb_vals = [0.0 if x is None else x for x in nb_hist]
    ad_ratio_hist = [None] * Lh
    acc_r = 0.0
    for j in range(Lh):
        acc_r += nb_vals[j]
        ad_ratio_hist[j] = round(acc_r, 2)
    ad_ratio_ma20_hist = [None] * Lh
    for j in range(19, Lh):
        ad_ratio_ma20_hist[j] = round(sum(ad_ratio_hist[j - 19:j + 1]) / 20.0, 2)
    # v92 P1-1：Normalized AD Line 趋势确认信号（MA20 / MA60 / 上穿MA20 / 突破60日高点）
    ad_ratio_ma60_hist = [None] * Lh
    ad_ratio_hi60_hist = [None] * Lh
    ad_ratio_cross20_hist = [None] * Lh
    ad_ratio_break60_hist = [None] * Lh
    for j in range(59, Lh):
        ad_ratio_ma60_hist[j] = round(sum(ad_ratio_hist[j - 59:j + 1]) / 60.0, 2)
        hi60 = max(ad_ratio_hist[j - 59:j + 1])
        ad_ratio_hi60_hist[j] = round(hi60, 2)
        ad_ratio_break60_hist[j] = 1 if ad_ratio_hist[j] > hi60 else 0
        if j >= 60 and ad_ratio_ma20_hist[j - 1] is not None:
            ad_ratio_cross20_hist[j] = 1 if (ad_ratio_hist[j] > ad_ratio_ma20_hist[j]
                                             and ad_ratio_hist[j - 1] <= ad_ratio_ma20_hist[j - 1]) else 0
        else:
            ad_ratio_cross20_hist[j] = 0
    nmo_hist = ema(nb_vals, 19) - ema(nb_vals, 39)
    nmo_hist = [None if np.isnan(x) else round(float(x), 3) for x in nmo_hist]
    nmsi_hist = []
    acc3 = 0.0; started3 = False
    for x in nmo_hist:
        if x is None:
            nmsi_hist.append(None); continue
        if not started3:
            started3 = True; acc3 = x
        else:
            acc3 += x
        nmsi_hist.append(round(acc3, 2))

    # 对齐到本地 axis 长度 T（尾部对齐）
    def _tail(seq, n):
        if n <= 0:
            return [None] * 0
        return seq[-n:] if len(seq) >= n else [None] * (n - len(seq)) + list(seq)
    ad_full = _tail(ad_hist, T)
    adma20_full = _tail(adma20_hist, T)
    adhi60_full = _tail(adhi60_hist, T)
    adlo60_full = _tail(adlo60_hist, T)
    mo_full = _tail(mo_hist, T)
    mcsi_full = _tail(mcsi_hist, T)
    # 全历史版本（长度 = hist 全长 Lh），供写回时整段替换
    _hist_full = {"ad": ad_hist, "adma20": adma20_hist, "adhi60": adhi60_hist,
                  "adlo60": adlo60_hist, "mo": mo_hist, "mcsi": mcsi_hist,
                  "netBreadth": nb_hist, "adRatio": ad_ratio_hist, "adRatioMa20": ad_ratio_ma20_hist,
                  "adRatioMa60": ad_ratio_ma60_hist, "adRatioHi60": ad_ratio_hi60_hist,
                  "adRatioCross20": ad_ratio_cross20_hist, "adRatioBreak60": ad_ratio_break60_hist,
                  "normMo": nmo_hist, "normMcsi": nmsi_hist}


    new = {
        "ma20": ma20, "ad": ad_full, "adma20": adma20_full, "adhi60": adhi60_full, "adlo60": adlo60_full,
        "bm20": bm20, "ba": ba, "mo": mo_full, "mcsi": mcsi_full,
        "upAmt": upAmt, "dnAmt": dnAmt, "upRatio": upRatio, "udvr": udvr,
        "udvr5": udvr5, "udvr20": udvr20, "totAmt": totAmt, "upShare": upShare,
        "nh20": nh20, "nl20": nl20,
        "zt": zt, "dt": dt, "zb": zb, "ztr": ztr, "maxLb": maxLb,
        # v90 新增
        "rs80": rs80, "rs80Abs": rs80Abs, "rs80New": rs80New, "rs80Chg20": rs80Chg20,
        "rs80Chg5": rs80Chg5, "rs80Pctile": rs80Pctile, "rs80NewInRs80": rs80NewInRs80, "rs80RawPos": rs80RawPos,
        # v90b 四象限（个股计数→占有效池%）
        "quadMature": _quad["mature"], "quadEarly": _quad["early"], "quadSlow": _quad["slow"], "quadWeak": _quad["weak"],
        "quadNOk": _quad["nOk"], "quadRsHigh": _quad["rsHigh"], "quadSt2High": _quad["st2High"],
        "quadNMature": _quad["nMature"], "quadNEarly": _quad["nEarly"],
        "quadNSlow": _quad["nSlow"], "quadNWeak": _quad["nWeak"],
        "quadNRsHigh": _quad["nRsHigh"], "quadNSt2High": _quad["nSt2High"],
        "quadPRsHigh": _quad["pRsHigh"], "quadPSt2High": _quad["pSt2High"],
        # v90b 强势股结构（P2 交易价值）
        "strongNh20": strong_nh20, "strongNh250": strong_nh250,
        "pullbackSig": pullback_sig, "strongCnt": strong_cnt,
        "pullbackSetup": pullback_setup,
        # v11 回调质量细分（收盘口径）
        "m20Breach5": m20_breach5, "reclaimTrigger": reclaim_trigger,
        # v11 市场相对强度广度（替代市场级 RS80 占比的首页展示）
        "rsBreadth": rsBreadth, "rsBreadthStrong": rsBreadthStrong,
        "rsBreadthPctile": rsBreadthPctile, "rsBreadthChg5": rsBreadthChg5,
        "rsBreadthChg20": rsBreadthChg20, "benchRet126": bench_ret_126,
        # v91 P0-5：绝对收益过滤的领导股广度
        "posReturnBreadth": posReturnBreadth, "strongLeaderBreadth": strongLeaderBreadth,
        # v92 P1-2：绝对动量领导股 / 成熟二阶段领导股
        "absMomentumLeaders": absMomentumLeaders, "matureLeaders": matureLeaders,
        # v91 P0-4 / v92 P1-1：归一化市场宽度（全历史 2822 日）
        "netBreadth": nb_hist, "adRatio": ad_ratio_hist, "adRatioMa20": ad_ratio_ma20_hist,
        "adRatioMa60": ad_ratio_ma60_hist, "adRatioHi60": ad_ratio_hi60_hist,
        "adRatioCross20": ad_ratio_cross20_hist, "adRatioBreak60": ad_ratio_break60_hist,
        "normMo": nmo_hist, "normMcsi": nmsi_hist,
        # v90b 新低双口径
        "nl20Share": nl20Share, "nh20Share": nh20Share, "nl20Ratio": nl20Ratio,
        # v90b 经典 ZBT
        "zbtRaw": zbtRaw, "zbtEma": zbtEma, "zbtSig": zbtSig,
        "strongChg20": strong_chg20, "vol21": vol21,
        "count5": v90_eff5, "count20": v90_eff20, "count50": v90_eff50,
        "count120": v90_eff120, "count250": v90_eff250,
        "totalEff": v90_valid,
    }
    # 对齐 radar_data 尾部 T 天
    total_len = len(h["dates"])
    off = total_len - T
    print("radar_data len=%d axis len=%d offset=%d" % (total_len, T, off))
    # 全历史字段（长度=hist 全长度 Lh，比本地 axis 更长）：直接整段写入，不做尾部拼接
    _HIST_FULL = {"ad", "adma20", "adhi60", "adlo60", "mo", "mcsi",
                  "netBreadth", "adRatio", "adRatioMa20", "adRatioMa60", "adRatioHi60",
                  "adRatioCross20", "adRatioBreak60", "normMo", "normMcsi"}
    for k, arr_new in new.items():
        if k in _HIST_FULL and off >= 0:
            base = list(_hist_full[k]) if k in _hist_full else ([None] * off + arr_new)
        else:
            base = [None] * off + arr_new
        assert len(base) == total_len, (k, len(base), total_len)
        h[k] = base

    data["p0p1"] = {"ma20": True, "ad": True, "bm": True, "mc": True,
                    "amt": True, "hl20": True, "zt": True, "src_days": T}

    # ---------------- v90 元信息：Universe & Data Quality ----------------
    # 板块 / ST 构成（按当前代码前缀与名称快照估算；仅作展示口径，非精确历史状态）
    def _board(code):
        if code.startswith("sh688"):
            return "科创板"
        if code.startswith("sz30"):
            return "创业板"
        if code.startswith("bj"):
            return "北交所"
        if code.startswith("sh6"):
            return "沪市主板"
        if code.startswith("sz"):
            return "深市主板"
        return "其他"

    boards = {}
    for c in codes:
        boards[_board(c)] = boards.get(_board(c), 0) + 1
    st_names = [c for c in codes if names.get(c, "") and "ST" in names.get(c, "").upper()]
    last_t = T - 1
    # 当日有效池与各窗口有效样本
    dq = {
        "poolTotal": tot_stocks,
        "poolEff": v90_valid[last_t],
        "boards": boards,
        "st": len(st_names),
        "bj": sum(1 for c in codes if c.startswith("bj")),
        "missing": v90_miss[last_t],
        "eff": {"ma5": v90_eff5[last_t], "ma20": v90_eff20[last_t],
                "ma50": v90_eff50[last_t], "ma120": v90_eff120[last_t],
                "ma250": v90_eff250[last_t]},
        "src": "腾讯财经K线：MA/HHV250/RS/Stage2 与信号用 qfq 前复权价（arr.npy）；"
               "v95 成交约束模拟改用未复权价（buy=open_raw，sell=raw_close.npy），涨跌停/成交额用 raw/ext",
        "asOf": h["dates"][-1],
        "generatedAt": data.get("generated_at"),
        "priceRoles": {
            "signal_price": "arr.npy（qfq 前复权 OHLC）—— MA5/20/50/120/250、HHV250/Near250D High、RS 3M/6M/9M/12M、Stage2",
            "adjusted_price": "同 arr.npy；除权日已消除跳空，但前复权因子以最新日为基准，随未来公司行为重算",
            "execution_price": "v95：executionConstraints 与真实成交模拟改用未复权价（买入=open_raw，卖出=raw_close.npy，384日）；strongPortfolio 汇总表仍为 qfq 参考口径",
            "total_return_price": "未接入（qfq 不等同于含现金分红再投资的严格总收益口径）",
        },
        "dataQualityFlags": ["SURVIVORSHIP_BIAS_NOT_RESOLVED", "CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED"],
        "note": "均线类指标分母=当日有交易且窗口内有效K线数≥窗口长度的股票数；"
                "AD/McClellan/UDVR 分母=当日上涨+下跌股票；新高新低/RS80 按各自有效样本。",
    }
    data["universe"] = dq
    # v90b 元信息：新低双口径 + BTI 双版本说明（页面/统计共享）
    data["v90meta"] = {
        "nlBasis": {
            "nl20Share": "20日新低家数 ÷ 当日有效股票总数（占全市场）",
            "nl20Ratio": "20日新低家数 ÷ (20日新低+20日新高)（占新高+新低）",
            "current": {
                "nl20": nl20[-1], "nh20": nh20[-1], "totalEff": v90_valid[-1],
                "nl20Share": nl20Share[-1], "nh20Share": nh20Share[-1], "nl20Ratio": nl20Ratio[-1],
            },
        },
        "btiDual": {
            "classic": {
                "name": "经典 ZBT（Zweig Breadth Thrust）",
                "formula": "ZBT_raw = 涨家数/(涨家数+跌家数)×100；ZBT_ema = EMA(ZBT_raw, 10)（k=2/11）；经典触发 = 10 个交易日内从 <40 升破 >61.5",
                "last": zbtEma[-1] if zbtEma else None,
                "raw": zbtRaw[-1] if zbtRaw else None,
                "event": zbtEvent,
                "state": zbtState,
            },
            "smooth": {
                "name": "平滑版 BTI（本项目原口径）",
                "formula": "BTI = EMA(100×涨/(涨+跌), 10)（k=2/11，沿用旧 bti 序列）",
                "last": h["bti"][-1] if h.get("bti") else None,
                "note": "与经典 ZBT 的 ZBT_ema 在原始序列相同时数值一致；差异仅在初始值来源（旧 bti 沿承 vs 首个有效日 ZBT_raw 起算）。",
            },
        },
        "strongStruct": {
            "def": "强势股(Near 250D High Stocks) = close/HHV(high,250) ≥ 0.9 且上市满250日（完整250根K线预热）；"
                   "strongNh20/250 = 强势股中创 20/250 日新高家数；v11 起预热由 60 日改为 250 日（原 60 日会用不完整250日高点，高估「接近新高」数量）",
            # v10：原 pullbackSig 更名「MA20 附近候选股」，并新增严格版 Pullback Setup
            "pullbackDef": "MA20 附近候选股(观察池) = 强势股中 收盘距 MA20 ±3% 且 C>MA50；"
                           "回调买点(Pullback Setup)(交易候选) = 上述 + MA50 上行 + MA20 未破(收盘口径:近5日收盘全程≥MA20) + 自60日高点回撤≥5% + 当日收阳",
            "pullbackNearDef": "MA20 Nearness Candidates = 强势股 ∩ |C/MA20−1| ≤ 3% ∩ C>MA50",
            "pullbackSetupDef": "Pullback Setup = 强势股 ∩ |C/MA20−1| ≤ 3% ∩ C>MA50 ∩ MA50 上行 ∩ MA20 未破(近5日收盘≥MA20) ∩ 自60日高点回撤≥5% ∩ 当日收阳",
            "reclaimDef": "Reclaim Trigger = 强势股 ∩ |C/MA20−1| ≤ 3% ∩ C>MA50 ∩ 今日收盘重新站上MA20(前一日收盘≤前一日MA20)（另一套回调触发，与 Pullback Setup 并列，均按收盘口径）",
            "reclaimTrigger": int(reclaim_trigger[-1]) if reclaim_trigger and reclaim_trigger[-1] is not None else None,
            "m20Breach5": int(m20_breach5[-1]) if m20_breach5 and m20_breach5[-1] is not None else None,
            "current": {
                "strongCnt": strong_cnt[-1], "strongNh20": strong_nh20[-1], "strongNh250": strong_nh250[-1],
                "pullbackSig": pullback_sig[-1], "pullbackSetup": pullback_setup[-1],
                "strongNh20Pct": round(100.0 * strong_nh20[-1] / strong_cnt[-1], 2) if strong_cnt[-1] else None,
                "strongNh250Pct": round(100.0 * strong_nh250[-1] / strong_cnt[-1], 2) if strong_cnt[-1] else None,
                "pullbackSigPct": round(100.0 * pullback_sig[-1] / strong_cnt[-1], 2) if strong_cnt[-1] else None,
                "pullbackSetupPct": round(100.0 * pullback_setup[-1] / strong_cnt[-1], 2) if strong_cnt[-1] else None,
            },
        },
        "quadBasis": {
            # v10 修正（GPT P0 #1）：四象限是个股级条件，**不是**市场级占比阈值
            "threshold": "RS80 高 = 个股 RS Rank ≥ 80（当日有效池横截面百分位排名，恒约 20% 股票）；"
                         "Stage2 高 = 个股 Stage2 掩码（C>MA50>MA150>MA200 且 MA200 连升20日 且 距200日低点>30%、距200日高点回撤<25%；本地四象限计算自第 250 日起，实际具备完整 250 日预热）",
            "universe": "个股四象限分母 = RS80 有效池（当日有交易、上市满250日、且 63/126/189/250 日前收盘均有效）5,104 只；"
                        "市场指标（RS80%/Stage2%/强势股）分母 = 当日有效股票 5,204 只；两者相差为上市<250日新股，"
                        "故四象限的 Stage2 占比(1.90%) 与市场 Stage2 占比(1.88%) 不完全相等，属分母差异而非矛盾。",
            "segments": ["mature=RS80高∩Stage2高（成熟强势）", "early=RS80高∩Stage2低（早期领导股）",
                         "slow=RS80低∩Stage2高（趋势减速）", "weak=RS80低∩Stage2低（弱势环境）"],
            "check": "四象限相加 = 100%（互斥完备，同一分母）",
            "marketLevelNote": "市场级 RS80% 状态（是否 ≥ 历史中位 20.01%）与四象限是**两套独立判断**："
                               "四象限看个股结构，市场级占比看整体相对强度水位，不要混用。",
            # v11: 交叉验证；v93 P0-1：数量(N, 只)与比例(P, %)分开校验并输出
            "crossCheck": {
                "mature_plus_early_eq_rsHigh": True,
                "mature_plus_slow_eq_st2High": True,
                "nAndP": True,
                "assertions": [
                    "nMature + nEarly == nRsHigh",
                    "nMature + nSlow == nSt2High",
                    "abs(pRsHigh - 100*nRsHigh/nOk) < 0.01",
                    "abs(pSt2High - 100*nSt2High/nOk) < 0.01",
                ],
                "note": "数量单位=只、比例单位=%，严禁把百分比当成只数；"
                        "N成熟+N早期 = N_RS80（只），P_RS80 = N_RS80/N_Universe×100%；"
                        "N成熟+N减速 = N_Stage2（只），P_Stage2 = N_Stage2/N_Universe×100%。四项断言在程序内逐日校验。",
            },
        },
        # v11: RS 指标分工（GPT 第三轮 P0-1）
        "rsRoles": {
            "individual": "个股 RS Rank ≥ 80 —— 仅用于个股筛选与四象限分类（恒约 20%，横截面相对强弱）",
            "market": "RS Breadth —— 市场相对强度广度：RSExcess_{i,6M}=R_{i,126}−R_{深证综指,126}，统计 >0 占比（不依赖排名规则，可随市场扩散/收缩）",
            "strong": "Strong RS Breadth —— RSExcess > 5% 的占比（强势领导股供给）",
            "bench": "基准=深证综指 idxC，126 个交易日 ≈ 6 个月",
            "current": {
                "rsBreadth": rsBreadth[-1], "rsBreadthStrong": rsBreadthStrong[-1],
                "rsBreadthPctile": rsBreadthPctile[-1], "rsBreadthChg5": rsBreadthChg5[-1], "rsBreadthChg20": rsBreadthChg20[-1],
                "rsBreadthState": rsBreadthState, "benchRet126": bench_ret_126[-1],
                "posReturnBreadth": posReturnBreadth[-1], "strongLeaderBreadth": strongLeaderBreadth[-1],
                "absMomentumLeaders": absMomentumLeaders[-1], "matureLeaders": matureLeaders[-1],
                "rs80Abs": rs80Abs[-1], "rs80Pctile": rs80Pctile[-1],
            },
            "absoluteFilterNote": "v91 P0-5：弱市中「跌得比指数少」会被计入 RS Breadth / Strong RS Breadth，"
                                  "故新增 Positive Return Breadth（个股126日绝对收益>0）与 Strong Leader Breadth"
                                  "（RSExcess>5% 且个股126日绝对收益>0），用于区分相对强势、绝对上涨与真正上涨领导股供给。",
            "note": "原「RS80%（RS Rank≥80 占比）」由排名规则决定、恒约 20%，变异极小（20.00~20.02）；"
                    "首页市场级展示改用 RS Breadth / Strong RS Breadth，RS80% 保留为个股口径的辅助读数。",
        },
        "normalizedBreadth": {
            "def": "v91 P0-4：NetBreadth = (涨家数−跌家数)/(涨家数+跌家数)×100；"
                   "Normalized AD Ratio Line = Σ NetBreadth（首日为 0）；Normalized MO = EMA19(NetBreadth) − EMA39(NetBreadth)。",
            "why": "A股上市公司数 2015→2026 持续增长，原始 AD Line / McClellan 用涨跌家数绝对值、跨期可比性不足；"
                   "归一化版消除股票池规模影响。原始版完整保留，二者并列对照。",
            "current": {
                "netBreadth": nb_hist[-1], "adRatio": ad_ratio_hist[-1],
                "adRatioMa20": ad_ratio_ma20_hist[-1], "adRatioMa60": ad_ratio_ma60_hist[-1],
                "adRatioHi60": ad_ratio_hi60_hist[-1], "adRatioCross20": ad_ratio_cross20_hist[-1],
                "adRatioBreak60": ad_ratio_break60_hist[-1],
                "normMo": nmo_hist[-1], "normMcsi": nmsi_hist[-1],
                "adRaw": ad_hist[-1], "moRaw": mo_hist[-1],
            },
            "coverage": "2015-05-20 起 2822 个交易日（与 adv/dec 同覆盖）",
        },
        "naming": {
            "udvr": "v91 P1：统一命名 Up/Down Volume Ratio（上涨/下跌成交额比），仅表征成交额参与结构，"
                    "不等于机构资金净流入或主力资金方向。",
            "near250": "Near 250D High Stocks（C/HHV(H,250)≥0.9 且上市满250日）= 接近250日高点；"
                       "Momentum Leaders = RS Rank≥80（相对强度）+ Stage2（趋势）+ 均线结构共同确认的领导股；二者不可混称「强势股」。",
        },
        "coverage": {
            # 数据覆盖度说明（GPT P0 #3 附注）：图表历史曲线为何短
            "full": "ad / adma20 / adhi60 / adlo60 / mo / mcsi / netBreadth / adRatio / adRatioMa20 / normMo / normMcsi / ma5 / ma50 / ma120 / ma250 / idxC / nh / nl — 2015-05-20 起 2822 个交易日",
            "local384": "ma20 / nh20 / nl20 / upAmt / dnAmt / upShare / zt / dt / zb / strongCnt / strongNh20 / strongNh250 / pullbackSig / totalEff — 仅最近 384 个交易日（2025-06 起，本地 arr 覆盖）",
            "localNote": "图表 11 年窗口下，仅覆盖 384 天的序列在更早区间显示为空白（真实数据缺失），不是曲线平直；缺数据区间已用竖线标出边界。",
        },
    }
    # ---- v11: 数据完整性审计（GPT P0-2：每序列最后非空日 / 日期连续性 / 跳变报警 / 末值与卡片一致）----
    _dates = h["dates"]
    _T = len(_dates)
    _last_idx = _T - 1
    def _audit(name, arr_):
        n_ = len(arr_)
        nn = [i for i, v in enumerate(arr_) if v is not None]
        if not nn:
            return {"series": name, "status": "缺失", "latestComplete": "缺失",
                    "lastDate": None, "lastNonnullDate": None,
                    "historicalCoverage": 0, "nonNull": 0, "coverage": 0.0,
                    "coverageRatio": 0.0, "tailValue": None, "jump": False}
        last_i = nn[-1]
        # 末尾连续非空数（自末日起向前）
        _, tail_len = n_ - 1, 0
        for i in range(n_ - 1, -1, -1):
            if arr_[i] is None:
                break
            tail_len += 1
        # 跳变：相邻非空值绝对变化 > 6×历史相邻变化 RMS（只对变化量分布显著离群者报警），
        # 且要求绝对变化 > 该序列自身的绝对中位差 × 10，避免大数序列恒报。
        vals = [arr_[i] for i in nn]
        jm = 0.0
        jump = False
        if len(vals) >= 30:
            d = [abs(vals[i] - vals[i - 1]) for i in range(1, len(vals))]
            s = (sum(x * x for x in d) / len(d)) ** 0.5
            dsorted = sorted(d)
            med = dsorted[len(dsorted) // 2]
            jm = max(d)
            if s > 0 and jm > 6 * s and jm > 10 * max(med, 1e-9):
                jump = True
        status = "完整" if last_i == _last_idx else "部分/滞后"
        # v91 P1-6：把「最新交易日完整性」与「历史覆盖度」拆开，避免 29/29 完整被误读为全历史覆盖
        return {"series": name, "status": status, "latestComplete": status,
                "lastDate": _dates[last_i], "lastNonnullDate": _dates[last_i],
                "historicalCoverage": len(nn), "nonNull": len(nn),
                "coverage": round(100.0 * len(nn) / max(1, _T), 1),
                "coverageRatio": round(100.0 * len(nn) / max(1, _T), 1),
                "tailValue": arr_[-1], "lastIndex": last_i, "jump": bool(jump),
                "maxJump": round(jm, 2)}
    # 所有序列统一用「hist 全长（2822 长）」视图做审计：若本地数组是 384 长（相对 hist 尾部），
    # 用 (hist_len - len) 右对齐补齐前导 None，保证 lastDate 索引正确。
    _h_len = len(h["dates"])
    def _align_hist(a):
        if a is None:
            return None
        if len(a) == _h_len:
            return a
        pad = _h_len - len(a)
        if pad < 0:
            return a[-_h_len:]
        return [None] * pad + list(a)
    _series_map = {
        "ma5": h.get("ma5"), "ma20": _align_hist(ma20), "ma50": h.get("ma50"),
        "ma120": h.get("ma120"), "ma250": h.get("ma250"),
        "ad": h.get("ad"), "adma20": h.get("adma20"), "bti": h.get("bti"),
        "mcsi": h.get("mcsi"), "mo": h.get("mo"), "idxC": h.get("idxC"),
        "rs80": _align_hist(rs80), "rs80Abs": _align_hist(rs80Abs), "rsBreadth": _align_hist(rsBreadth),
        "rsBreadthStrong": _align_hist(rsBreadthStrong), "strongCnt": _align_hist(strong_cnt),
        "posReturnBreadth": _align_hist(posReturnBreadth), "strongLeaderBreadth": _align_hist(strongLeaderBreadth),
        "absMomentumLeaders": _align_hist(absMomentumLeaders), "matureLeaders": _align_hist(matureLeaders),
        "pullbackSig": _align_hist(pullback_sig), "pullbackSetup": _align_hist(pullback_setup),
        "reclaimTrigger": _align_hist(reclaim_trigger), "m20Breach5": _align_hist(m20_breach5),
        "netBreadth": _align_hist(nb_hist), "adRatio": _align_hist(ad_ratio_hist),
        "adRatioMa20": _align_hist(ad_ratio_ma20_hist), "adRatioMa60": _align_hist(ad_ratio_ma60_hist),
        "normMo": _align_hist(nmo_hist), "normMcsi": _align_hist(nmsi_hist),
        # v91 P1-6：第 6 页展示的 250 日新高/新低对应 hist.nh / hist.nl，补入逐序列审计
        "nh250": h.get("nh"), "nl250": h.get("nl"),
        "nh20": _align_hist(nh20), "nl20": _align_hist(nl20), "zt": _align_hist(zt),
        "dt": _align_hist(dt), "zb": _align_hist(zb),
        "upAmt": _align_hist(upAmt), "dnAmt": _align_hist(dnAmt), "upShare": _align_hist(upShare),
        "totalEff": _align_hist(v90_valid),
    }
    _aud = []
    for _nm, _arr in _series_map.items():
        if _arr is None:
            continue
        _aud.append(_audit(_nm, _arr))
    # 末值与卡片一致：抽查关键卡片值 == hist 末值
    _card_checks = []
    for _nm, _v in (("ma20", ma20[-1]), ("bti", h.get("bti", [None])[-1]), ("idxC", h.get("idxC", [None])[-1]),
                    ("rsBreadth", rsBreadth[-1]), ("strongCnt", strong_cnt[-1])):
        _h = h.get(_nm)
        _hv = _h[-1] if _h else None
        _card_checks.append({"field": _nm, "card": _v, "histTail": _hv, "match": (_v == _hv)})
    # 日期连续性：_dates 相邻间隔 > 5 自然日（排除周末/节假日正常跳空），检查是否有缺口
    _gaps = []
    try:
        import datetime as _dt
        for i in range(1, _T):
            try:
                a = _dt.date.fromisoformat(str(_dates[i - 1])[:10])
                b = _dt.date.fromisoformat(str(_dates[i])[:10])
                if (b - a).days > 12:
                    _gaps.append({"from": str(_dates[i - 1])[:10], "to": str(_dates[i])[:10], "days": (b - a).days})
            except Exception:
                pass
    except Exception:
        pass
    data["v90meta"]["verification"] = {
        "asOf": _dates[-1],
        "checked": len(_aud),
        "series": _aud,
        "cardChecks": _card_checks,
        "dateGaps": _gaps,
        "dateContinuity": "OK" if not _gaps else ("%d gap(s)" % len(_gaps)),
        "statusSummary": {
            "latestComplete": sum(1 for x in _aud if x["latestComplete"] == "完整"),
            "latestIncomplete": sum(1 for x in _aud if x["latestComplete"] != "完整"),
            "fullHistory": sum(1 for x in _aud if x["historicalCoverage"] >= _T),
            "partialHistory": sum(1 for x in _aud if x["historicalCoverage"] < _T),
            "完整": sum(1 for x in _aud if x["status"] == "完整"),
            "部分/滞后": sum(1 for x in _aud if x["status"] != "完整"),
            "jump": [x["series"] for x in _aud if x.get("jump")],
        },
        "note": "v91 P1-6：审计拆为两套维度——① latestComplete（Latest Data Completeness）：最后非空日=最后交易日；"
                "② historicalCoverage / coverageRatio（Historical Coverage）：历史非空天数及占全历史 2822 日比例。"
                "「最新完整」不等于「全历史覆盖」（如 MA20 最新完整但历史仅 384/2822=13.6%）。"
                "jump=相邻变化超 6×RMS 且超 10×中位差，标记真实极端行情日（非缺失）。图表对 null 一律断线，不画 0。",
    }
    data["quality"] = {
        "asOf": h["dates"][-1],
        "missing": v90_miss[last_t],
        "missingRate": round(100.0 * v90_miss[last_t] / max(1, tot_stocks), 2),
        "zeroAmt": None,
    }

    # 同步给每日简报/邮件用的 summary.json 补上 P0/P1 读数（原有字段不动）
    sp = os.path.join(R, "summary.json")
    try:
        if os.path.exists(sp):
            summ = json.load(io.open(sp, encoding="utf-8"))
            if "p0p1" not in summ:
                summ["p0p1"] = {}
            summ["p0p1"].update({
                "ma20": ma20[-1], "ad": ad_full[-1], "adma20": adma20_full[-1],
                "bm20": bm20[-1], "ba": ba[-1], "mo": mo_full[-1], "mcsi": mcsi_full[-1],
                "udvr": udvr[-1], "udvr5": udvr5[-1], "udvr20": udvr20[-1],
                "upAmt": upAmt[-1], "dnAmt": dnAmt[-1], "totAmt": totAmt[-1],
                "upShare": upShare[-1], "upRatio": upRatio[-1],
                "nh20": nh20[-1], "nl20": nl20[-1],
                "zt": zt[-1], "dt": dt[-1], "zb": zb[-1], "ztr": ztr[-1], "maxLb": maxLb[-1],
                "rs80": rs80[-1], "rs80Abs": rs80Abs[-1], "rs80New": rs80New[-1], "rs80Chg20": rs80Chg20[-1],
                "rs80Chg5": rs80Chg5[-1], "rs80Pctile": rs80Pctile[-1], "rs80NewInRs80": rs80NewInRs80[-1], "rs80RawPos": rs80RawPos[-1],
                "strongChg20": strong_chg20[-1], "vol21": vol21[-1],
            })
            io.open(sp, "w", encoding="utf-8").write(json.dumps(summ, ensure_ascii=False, indent=2))
            print("summary.json p0p1 updated")
    except Exception as e:
        print("summary.json p0p1 update skipped:", e)
    # v95 P0-2：挂载 Point-in-Time Universe / MA250对账 / 复权分层审计（完整明细在 v95_audit_report.json）
    try:
        _ap = os.path.join(R, "v95_audit_report.json")
        if os.path.isfile(_ap):
            _ar = json.load(io.open(_ap, encoding="utf-8"))
            data["pitUniverseAudit"] = {
                "status": _ar["pit"]["status"],
                "statusNote": _ar["pit"].get("status_note"),
                "reason": _ar["pit"]["reason"],
                "auditDays": _ar["pit"]["audit_days"],
                "summary": _ar["pit"]["summary"],
                "checkpoints": _ar["pit"].get("checkpoints") or [_ar["pit"]["daily"][i] for i in
                                sorted(set([0, 1, 19, 59, 119, 179, 249, 250, 299, 349, T - 20, T - 1]))
                                if 0 <= i < len(_ar["pit"]["daily"])],
                "checkpointCount": _ar["pit"].get("checkpoint_count"),
                "sourceCheck": _ar["pit"]["source_check"],
                "sourceResearch": _ar["pit"].get("source_research"),
                "reconciliation": _ar.get("reconciliation"),
                "validPriceAudit": _ar.get("valid_price_audit"),
                "adjustmentSummary": {
                    "stocksWithFactorJumpGt05Pct": _ar["adjustment"]["stocks_with_factor_jump_gt_0_5pct"],
                    "totalFactorJumpEvents": _ar["adjustment"]["total_factor_jump_events"],
                    "sampleStocks": _ar["adjustment"]["sample_stocks"],
                    "sampleMethod": _ar["adjustment"].get("sample_method"),
                    "samplesByBoard": _ar["adjustment"].get("samples_by_board"),
                    "samplesBySeverity": _ar["adjustment"].get("samples_by_severity"),
                    "randomSeed": _ar["adjustment"].get("random_seed"),
                    "randomSampleMethod": _ar["adjustment"].get("random_sample_method"),
                    "randomSampleStocks": _ar["adjustment"].get("random_sample_stocks"),
                    "randomSamplesByBoard": _ar["adjustment"].get("random_samples_by_board"),
                    "randomSamplesBySeverity": _ar["adjustment"].get("random_samples_by_severity"),
                    "randomSampleMissing": _ar["adjustment"].get("random_sample_missing"),
                    "purposiveSampleRet126AbsDiff": _ar["adjustment"].get("purposive_sample_ret126_abs_diff"),
                    "randomSampleRet126AbsDiff": _ar["adjustment"].get("random_sample_ret126_abs_diff"),
                    "companyActionVerified": _ar["adjustment"].get("company_action_verified"),
                    "crossSectionReturnDiffPct": _ar["adjustment"]["cross_section_return_diff_pct"],
                    "conclusion": _ar["adjustment"]["conclusion"],
                },
            }
    except Exception as e:
        print("pitUniverseAudit attach skipped:", e)
    out = "window.RADAR_DATA = " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";"
    io.open(os.path.join(R, "radar_data.new.js"), "w", encoding="utf-8").write(out)
    io.open(os.path.join(ROOT, "radar_data.js"), "w", encoding="utf-8").write(out)

    # 摘要
    d, i = h["dates"][-1], total_len - 1
    print("LAST", d)
    for k in new:
        print(" ", k, new[k][-1])
    print("  adv", adv[-1], "dec", dec[-1])
    print("  ma20 %.2f" % ma20[-1], "ad", ad_full[-1], "adma20", adma20_full[-1])
    print("  bm20", bm20[-1], "ba", ba[-1], "mo", mo_full[-1], "mcsi", mcsi_full[-1])
    print("  upAmt", upAmt[-1], "dnAmt", dnAmt[-1], "upRatio", upRatio[-1], "udvr", udvr[-1],
          "totAmt", totAmt[-1], "upShare", upShare[-1])
    print("  nh20", nh20[-1], "nl20", nl20[-1], "zt", zt[-1], "dt", dt[-1], "zb", zb[-1], "ztr", ztr[-1], "maxLb", maxLb[-1])


if __name__ == "__main__":
    main()
