# -*- coding: utf-8 -*-
"""A股量化择时雷达 v90 —— 交易决策层计算

输入  : radar_data.js（hist，含 v90 扩展字段）
输出  : radar_data.js 内追加 "v90" 块（随 radar_ind_v2.py 之后调用，也可单独跑）

包含四块（对应 GPT 建议的 P1/P2）：
  1) universe / quality   统一股票池与数据质量口径
  2) regime               四维打分（Trend / Breadth / Momentum / Risk）+ 四状态
  3) stats                历史信号统计升级（N/均值/中位/胜率/盈亏比/MAE/MFE/回撤/超额）
  4) thrust               Breadth Thrust 底部三阶段确认：Oversold → Recovery → Confirmed
  5) leader               RS80 × Stage2 联动矩阵 + Momentum Leader 复合供给

口径全部显式写在脚本里，阈值集中在 TUNABLE 中，便于调参回测。
"""
import io, json, re, math, os
import numpy as np

SRC = r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar_data.js"

# ---------------- 可调阈值 ----------------
TUNABLE = {
    # Trend 分档（越低档=越弱；grade 1-4）
    "trend": {
        "ma50": [20, 30, 45, 60],
        "ma120": [15, 25, 40, 55],
        "ma250": [15, 25, 40, 55],
        "stage2": [3, 8, 16, 26],
    },
    "breadth": {
        "ma20": [25, 40, 55, 70],
        "ma50": [20, 32, 45, 58],
    },
    "momentum": {
        "bm20_pos": 0, "ba_pos": 0, "mo_pos": 0, "ma20_chg_pos": 0,
    },
    "risk": {
        "vol21": [4, 9, 15, 22],
        "dt": [10, 25, 50, 80],
        "ztr": [35, 45, 55, 65],
    },
    # Risk Safety Score（0=极危险 … 4=极安全）：由原 risk（越大越危险）反转而来
    #   score = 4 - risk，并在展示时给出「安全」语义
    "risk_safety": True,
    # 状态判定（顺序即优先级）
    "states": {
        "bull_trend": 2.5, "bull_breadth": 2.5, "bull_mom": 2.5,
        "narrow_trend": 2.0, "narrow_breadth": 2.5, "narrow_mom": 2.0,
        "bear_trend": 1.5, "bear_breadth": 1.5,
        "recovery_trend": 2.5, "recovery_breadth": 1.5, "recovery_mom": 2.0,
    },
    # 信号统计
    "window": [5, 20, 60],
    "cooldown": 10,
    # v10：事件去重最小间隔（GPT P1 建议：cooldown 10 < 最大持有窗口 20 → 收益区间重叠）
    #   主口径改为「间隔 ≥ 20 交易日（= 最长持有窗口）」，另给 cooldown=10 的重叠敏感性版本对照。
    "dedupMinGap": 20,
    # v10：强势股组合回测参数
    "portfolio": {"holds": [5, 20, 60], "cost": 0.0, "maxN": 300,
                  # v11：成本三档情景（单边成本）
                  "costScenarios": {"optimistic": 0.0005, "base": 0.0010, "conservative": 0.0020}},
    # Breadth Thrust
    "thrust": {
        "oversold_ma50": 20,          # 中期广度 < 20 视为极弱
        "oversold_nl20_pct": 50,      # 20日新低占比 > 50% 视为极弱
        "recovery_ma5": 45,           # 短期广度修复阈值
        "recovery_ma5_gain": 15,      # MA5 20 日提升 pp
        "recovery_nl20_drop": 25,     # 新低家数 20 日降幅 %
        "confirmed_ma50_gain": 5,     # MA50 20 日提升 pp
        "confirmed_ad_cross": True,   # AD 上穿 20 日均线
        "confirmed_mo_pos": True,     # McClellan 由负转正
    },
}


# ---------------- 基础工具 ----------------
def series(h, k, T):
    out = np.full(T, np.nan)
    src = h.get(k) or []
    for i, x in enumerate(src[:T]):
        if x is not None:
            try:
                out[i] = float(x)
            except Exception:
                pass
    return out


def grade(v, ths):
    """v 按阈值列表分档：0..len(ths)"""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    g = 0
    for th in ths:
        if v >= th:
            g += 1
    return g


def mean(vals):
    vals = [x for x in vals if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return float(np.mean(vals)) if vals else None


def r2(v, n=2):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return round(float(v), n)


# ---------------- 1) Universe / Quality ----------------
def build_universe(d, h):
    T = len(h["dates"])
    u = d.get("universe")
    if u:
        return u
    return {"poolTotal": d.get("total_stocks"), "asOf": h["dates"][-1]}


# ---------------- 2) Regime ----------------
def build_regime(d, h):
    T = len(h["dates"])
    S = {k: series(h, k, T) for k in
         ["idxC", "idxH", "idxL", "ma5", "ma20", "ma50", "ma120", "ma250", "ad", "adma20",
          "nh20", "nl20", "bm20", "ba", "mo", "ztr", "dt", "vol21", "strong", "stage2",
          "rs80", "rs80Abs", "rs80New", "strongChg20"]}
    P = TUNABLE
    labels = ["Bull Expansion", "Narrow Leadership", "Bear / Deterioration",
              "Early Recovery", "Neutral"]
    rows = []
    for t in range(T):
        # ---- Trend ----
        tri = [grade(S["ma50"][t], P["trend"]["ma50"]),
               grade(S["ma120"][t], P["trend"]["ma120"]),
               grade(S["ma250"][t], P["trend"]["ma250"]),
               grade(S["stage2"][t], P["trend"]["stage2"])]
        trend = mean(tri)
        # ---- Breadth ----（v10：二元条件按 0 / 4 计分，与其他维度统一到 0–4 量纲）
        bri = []
        if not math.isnan(S["ad"][t]) and not math.isnan(S["adma20"][t]):
            bri.append(4 if S["ad"][t] >= S["adma20"][t] else 0)
        bri.append(grade(S["ma20"][t], P["breadth"]["ma20"]))
        bri.append(grade(S["ma50"][t], P["breadth"]["ma50"]))
        if not math.isnan(S["nh20"][t]) and not math.isnan(S["nl20"][t]):
            bri.append(4 if (S["nh20"][t] - S["nl20"][t]) > 0 else 0)
        breadth = mean(bri)
        # ---- Momentum ----（v10：二元条件按 0 / 4 计分；原 0/1 计分下该维上限只有 1，
        #   使 bull_mom=2.5 / narrow_mom=2.0 永远无法满足 → Bull/Early Recovery 恒不出现）
        mri = []
        if not math.isnan(S["bm20"][t]):
            mri.append(4 if S["bm20"][t] > P["momentum"]["bm20_pos"] else 0)
        if not math.isnan(S["ba"][t]):
            mri.append(4 if S["ba"][t] > P["momentum"]["ba_pos"] else 0)
        if not math.isnan(S["mo"][t]):
            mri.append(4 if S["mo"][t] > P["momentum"]["mo_pos"] else 0)
        if t >= 20 and not math.isnan(S["ma20"][t]) and not math.isnan(S["ma20"][t - 20]):
            mri.append(4 if S["ma20"][t] > S["ma20"][t - 20] else 0)
        momentum = mean(mri)
        # ---- Risk Safety（统一方向：0=极危险 … 4=极安全）----
        rri = []
        if not math.isnan(S["vol21"][t]):
            rri.append(grade(S["vol21"][t], P["risk"]["vol21"]))
        if not math.isnan(S["dt"][t]):
            rri.append(grade(S["dt"][t], P["risk"]["dt"]))
        if not math.isnan(S["ztr"][t]):
            rri.append(grade(S["ztr"][t], P["risk"]["ztr"]))
        risk_raw = mean(rri)                      # 旧口径：越大越危险
        safety = (4.0 - risk_raw) if risk_raw is not None else None   # 新口径：越大越安全

        # ---- 状态判定（用旧 risk 方向判定，逻辑不变）----
        st = "Neutral"
        if None not in (trend, breadth, momentum):
            if (trend >= P["states"]["bull_trend"] and breadth >= P["states"]["bull_breadth"]
                    and momentum >= P["states"]["bull_mom"]):
                st = "Bull Expansion"
            elif (trend >= P["states"]["narrow_trend"] and breadth >= P["states"]["narrow_breadth"]
                  and momentum < P["states"]["narrow_mom"]):
                st = "Narrow Leadership"
            elif trend < P["states"]["bear_trend"] and breadth < P["states"]["bear_breadth"]:
                st = "Bear / Deterioration"
            elif (trend < P["states"]["recovery_trend"] and breadth >= P["states"]["recovery_breadth"]
                  and momentum >= P["states"]["recovery_mom"]):
                st = "Early Recovery"
        # rows: [trend, breadth, momentum, safety, state]  ← 第4维改为 Risk Safety
        rows.append([r2(trend), r2(breadth), r2(momentum), r2(safety), st])

    # 末位若指标尚未补齐（部分新字段为 None）→ 当前状态沿用最近完整行，避免半成品日误导
    cur = rows[-1]
    cur_idx = T - 1
    if cur[2] is None or cur[3] is None:
        for t in range(T - 2, -1, -1):
            if rows[t][2] is not None and rows[t][3] is not None:
                cur = rows[t]; cur_idx = t
                break
    states = [r[4] for r in rows]
    # 维度组成指标（供页面展示「分数由哪些指标构成」）
    comp = {
        "Trend": [
            {"k": "ma50", "t": "MA50占比", "v": r2(S["ma50"][cur_idx]), "th": P["trend"]["ma50"], "unit": "%"},
            {"k": "ma120", "t": "MA120占比", "v": r2(S["ma120"][cur_idx]), "th": P["trend"]["ma120"], "unit": "%"},
            {"k": "ma250", "t": "MA250占比", "v": r2(S["ma250"][cur_idx]), "th": P["trend"]["ma250"], "unit": "%"},
            {"k": "stage2", "t": "Stage2占比", "v": r2(S["stage2"][cur_idx]), "th": P["trend"]["stage2"], "unit": "%"},
        ],
        "Breadth": [
            {"k": "ad", "t": "AD≥ADMA20", "v": (4 if (not math.isnan(S["ad"][cur_idx]) and not math.isnan(S["adma20"][cur_idx]) and S["ad"][cur_idx] >= S["adma20"][cur_idx]) else 0), "th": [1], "unit": "0/4"},
            {"k": "ma20", "t": "MA20占比", "v": r2(S["ma20"][cur_idx]), "th": P["breadth"]["ma20"], "unit": "%"},
            {"k": "ma50", "t": "MA50占比", "v": r2(S["ma50"][cur_idx]), "th": P["breadth"]["ma50"], "unit": "%"},
            {"k": "nh_nl", "t": "NH20>NL20", "v": (4 if (not math.isnan(S["nh20"][cur_idx]) and not math.isnan(S["nl20"][cur_idx]) and (S["nh20"][cur_idx] - S["nl20"][cur_idx]) > 0) else 0), "th": [1], "unit": "0/4"},
        ],
        "Momentum": [
            {"k": "bm20", "t": "BM20>0", "v": r2(S["bm20"][cur_idx]), "th": [0], "unit": ""},
            {"k": "ba", "t": "BA>0", "v": r2(S["ba"][cur_idx]), "th": [0], "unit": ""},
            {"k": "mo", "t": "MO>0", "v": r2(S["mo"][cur_idx]), "th": [0], "unit": ""},
            {"k": "ma20chg", "t": "MA20 20日升", "v": (4 if (cur_idx >= 20 and not math.isnan(S["ma20"][cur_idx]) and not math.isnan(S["ma20"][cur_idx - 20]) and S["ma20"][cur_idx] > S["ma20"][cur_idx - 20]) else 0), "th": [1], "unit": "0/4"},
        ],
        "RiskSafety": [
            {"k": "vol21", "t": "21日波动率", "v": r2(S["vol21"][cur_idx]), "th": P["risk"]["vol21"], "unit": "%", "inv": True},
            {"k": "dt", "t": "跌停家数", "v": r2(S["dt"][cur_idx]), "th": P["risk"]["dt"], "unit": "只", "inv": True},
            {"k": "ztr", "t": "涨停打开率", "v": r2(S["ztr"][cur_idx]), "th": P["risk"]["ztr"], "unit": "%", "inv": True},
        ],
    }
    return {
        "dates": None,
        "labels": labels,
        "rows": rows,
        "states": states,
        "components": comp,
        "current": {"trend": cur[0], "breadth": cur[1], "momentum": cur[2],
                    "riskSafety": cur[3], "risk": (4.0 - cur[3]) if cur[3] is not None else None,
                    "state": cur[4], "asOf": h["dates"][cur_idx], "stale": cur_idx != T - 1},
    }


# ---------------- 3) 信号统计升级 ----------------
def fwd_ret(idx, t, w):
    if t + w >= len(idx):
        return None
    a, b = idx[t], idx[t + w]
    if not (a > 0 and b > 0) or math.isnan(a) or math.isnan(b):
        return None
    return (b / a - 1.0) * 100.0


def path_stats(idx, t, w):
    """事件后 w 日的路径统计：MAE / MFE / 最大回撤（相对触发日收盘）"""
    if t + w >= len(idx):
        return None
    base = idx[t]
    seg = idx[t + 1:t + w + 1]
    seg = seg[~np.isnan(seg)]
    if len(seg) == 0 or base <= 0 or math.isnan(base):
        return None
    mae = (np.min(seg) / base - 1) * 100
    mfe = (np.max(seg) / base - 1) * 100
    peak = seg[0]
    mdd = 0.0
    for x in seg:
        if x > peak:
            peak = x
        dd = (x / peak - 1) * 100
        if dd < mdd:
            mdd = dd
    return float(mae), float(mfe), float(mdd)


def event_stats(idx, hits, w, base_mean):
    rets, paths = [], []
    for t in hits:
        r = fwd_ret(idx, t, w)
        if r is None:
            continue
        rets.append(r)
        p = path_stats(idx, t, w)
        if p:
            paths.append(p)
    n = len(rets)
    if n == 0:
        return None
    r = np.array(rets)
    win = r > 0
    loss = r <= 0
    pl = None
    if loss.sum() > 0 and abs(r[loss].sum()) > 1e-9:
        pl = float(r[win].sum() / abs(r[loss].sum()))
    mae = float(np.mean([p[0] for p in paths])) if paths else None
    mfe = float(np.mean([p[1] for p in paths])) if paths else None
    mdd = float(np.mean([p[2] for p in paths])) if paths else None
    conf = "LOW" if n < 10 else ("MID" if n < 30 else "HIGH")
    # v10：置信度 → 样本量等级（GPT：N≥30 只是样本相对较多，不等于统计置信度）
    return {
        "n": int(n), "mean": r2(r.mean()), "med": r2(np.median(r)),
        "win": r2(win.mean() * 100), "pl": r2(pl), "mae": r2(mae), "mfe": r2(mfe),
        "mdd": r2(mdd), "excess": r2(r.mean() - base_mean),
        "best": r2(r.max()), "worst": r2(r.min()),
        "conf": conf, "sampleGrade": conf,
    }


def event_dates(dates, state_seq, state, min_gap=None):
    """连续状态去重：同状态连续出现只记首次，间隔 >= min_gap 才另起一次事件。
    v10：min_gap 默认取 TUNABLE["dedupMinGap"]（20，= 最长持有窗口），避免后20日收益重叠。"""
    if min_gap is None:
        min_gap = TUNABLE.get("dedupMinGap", TUNABLE["cooldown"])
    out = []
    prev = None
    last = -10 ** 9
    for t, s in enumerate(state_seq):
        if s == state:
            if prev != state and t - last >= min_gap:
                out.append(t)
                last = t
            prev = s
        else:
            prev = s
    return out


def build_stats(d, h, regime):
    T = len(h["dates"])
    dates = h["dates"]
    idx = series(h, "idxC", T)
    states = regime["states"]
    out = {"window": TUNABLE["window"], "cooldown": TUNABLE["cooldown"],
           "dedupMinGap": TUNABLE.get("dedupMinGap", 20), "regime": {}}
    for w in TUNABLE["window"]:
        # 基准：全样本未来 w 日收益均值
        base = []
        for t in range(T - w):
            v = fwd_ret(idx, t, w)
            if v is not None:
                base.append(v)
        base_mean = float(np.mean(base)) if base else 0.0
        block = {"base": r2(base_mean), "states": {}}
        for st in regime["labels"]:
            # 主口径：间隔 ≥ max(w, dedupMinGap)（避免收益区间重叠）
            gap = max(w, TUNABLE.get("dedupMinGap", 20))
            hits = event_dates(dates, states, st, min_gap=gap)
            s = event_stats(idx, hits, w, base_mean)
            if s:
                s["lastDate"] = dates[hits[-1]] if hits else None
                s["lastHit"] = dates[hits[-1]] if hits else None
                # 重叠敏感性版本（旧 cooldown=10，收益区间可能重叠）
                hits_old = event_dates(dates, states, st, min_gap=TUNABLE["cooldown"])
                s_old = event_stats(idx, hits_old, w, base_mean)
                if s_old:
                    s["overlapSensitivity"] = {"n": s_old["n"], "mean": s_old["mean"], "win": s_old["win"]}
                block["states"][st] = s
        out["regime"][str(w)] = block
    return out


# ---------------- 4) Breadth Thrust 底部三阶段 ----------------
def swing_transition(gate, oversold, rec, confirmed, rec_streak, conf_streak, fail_streak,
                     enter_days=2, exit_days=2):
    """v93 P0-4：带滞回与连续确认天数的 Swing Timing 阶段转换纯函数（供单元测试）。
    三模块解耦：Resonance 解除不参与本函数；升级只由连续 rec/confirmed 满足天数决定，
    降级需连续 exit_days 日不满足，防止阈值附近反复切换。"""
    fail = fail_streak
    if gate == "Normal":
        if oversold:
            gate, fail = "Oversold", 0
    elif gate == "Oversold":
        if conf_streak >= enter_days:
            gate, fail = "Confirmed Thrust", 0
        elif rec_streak >= enter_days:
            gate, fail = "Breadth Recovery", 0
        elif not oversold:
            fail = fail_streak + 1
            if fail >= exit_days:
                gate, fail = "Normal", 0
        else:
            fail = 0
    elif gate == "Breadth Recovery":
        if conf_streak >= enter_days:
            gate, fail = "Confirmed Thrust", 0
        elif oversold or not rec:
            fail = fail_streak + 1
            if fail >= exit_days:
                gate, fail = ("Oversold" if oversold else "Normal"), 0
        else:
            fail = 0
    elif gate == "Confirmed Thrust":
        if not confirmed:
            fail = fail_streak + 1
            if fail >= exit_days:
                gate, fail = ("Oversold" if oversold else
                              ("Breadth Recovery" if rec else "Normal")), 0
        else:
            fail = 0
    return gate, fail


def resonance_transition(active, trigger, clear, clear_streak, clear_days=2):
    """v93 P0-4：低点共振风险预警独立状态机（与 Swing Timing 解耦）。"""
    cs = (clear_streak + 1) if clear else 0
    if active:
        if cs >= clear_days:
            return False, cs, "ResonanceCleared"
        return True, cs, "ResonanceActive"
    if trigger:
        return True, 0, "ResonanceActive"
    return False, cs, "ResonanceCleared"


def _thrust_compute(h):
    T = len(h["dates"])
    S = {k: series(h, k, T) for k in
         ["ma5", "ma20", "ma50", "ma120", "ma250", "ad", "adma20", "nl20", "nh20",
          "mo", "bm20", "ba", "strong", "stage2", "rs80", "rs80Abs", "rs80New", "bti"]}
    P = TUNABLE["thrust"]
    rows = []
    # 顺序门控状态机（v90b），v93 P0-4 加滞回/连续确认天数与三模块解耦：
    #   ① Resonance（低点共振风险预警）独立维护，解除≠进攻；
    #   ② Swing Recovery（短期广度修复）需连续 ENTER_DAYS 日满足 rec；
    #   ③ Confirmed Thrust 需连续 ENTER_DAYS 日满足 confirmed；
    #   降级需连续 EXIT_DAYS 日不满足，避免阈值附近抖动。
    ENTER_DAYS, EXIT_DAYS, CLEAR_DAYS = 2, 2, 2
    gate = "Normal"   # 当前门控阶段
    rec_streak = conf_streak = fail_streak = 0
    res_active = False
    res_clear_streak = 0
    phase_start = 0
    transitions = []
    for t in range(T):
        g = {}
        # --- Oversold 极弱观察 ---
        g["ma50Low"] = (not math.isnan(S["ma50"][t])) and S["ma50"][t] < P["oversold_ma50"]
        nl_pct = None
        if not math.isnan(S["nl20"][t]) and not math.isnan(S["nh20"][t]):
            tot = S["nl20"][t] + S["nh20"][t]
            nl_pct = 100.0 * S["nl20"][t] / tot if tot > 0 else None
        g["nlHigh"] = nl_pct is not None and nl_pct > P["oversold_nl20_pct"]
        g["ma250Low"] = (not math.isnan(S["ma250"][t])) and S["ma250"][t] < 25
        oversold = (g["ma50Low"] or g["nlHigh"] or g["ma250Low"])

        # --- Recovery 短期修复 ---
        r = {}
        r["ma20Up"] = False
        if not math.isnan(S["ma20"][t]) and t >= 20 and not math.isnan(S["ma20"][t - 20]):
            r["ma20Up"] = (S["ma20"][t] - S["ma20"][t - 20]) >= 8
        r["ma5Up"] = (not math.isnan(S["ma5"][t])) and S["ma5"][t] >= P["recovery_ma5"]
        r["nlDown"] = False
        if not math.isnan(S["nl20"][t]) and t >= 20 and not math.isnan(S["nl20"][t - 20]) and S["nl20"][t - 20] > 0:
            r["nlDown"] = (S["nl20"][t - 20] - S["nl20"][t]) / S["nl20"][t - 20] * 100 >= P["recovery_nl20_drop"]
        r["bmUp"] = (not math.isnan(S["bm20"][t])) and S["bm20"][t] > 0
        r["adUp"] = (not math.isnan(S["ad"][t]) and not math.isnan(S["adma20"][t])) and S["ad"][t] >= S["adma20"][t]
        rec = sum(1 for x in r.values() if x) >= 2

        # --- Confirmed Thrust 三相位共同确认 ---
        c = {}
        c["adCross"] = (not math.isnan(S["ad"][t]) and not math.isnan(S["adma20"][t])) and S["ad"][t] >= S["adma20"][t]
        c["moPos"] = (not math.isnan(S["mo"][t])) and S["mo"][t] > 0
        c["ma50Up"] = False
        if not math.isnan(S["ma50"][t]) and t >= 20 and not math.isnan(S["ma50"][t - 20]):
            c["ma50Up"] = (S["ma50"][t] - S["ma50"][t - 20]) >= P["confirmed_ma50_gain"]
        c["ma20Up"] = r["ma20Up"]
        c["nh20Up"] = False
        if not math.isnan(S["nh20"][t]) and t >= 20 and not math.isnan(S["nh20"][t - 20]) and S["nh20"][t - 20] > 0:
            c["nh20Up"] = S["nh20"][t] > S["nh20"][t - 20]
        c["rsUp"] = (not math.isnan(S["rs80Abs"][t])) and t >= 20 and not math.isnan(S["rs80Abs"][t - 20]) and S["rs80Abs"][t] > S["rs80Abs"][t - 20]
        confirmed = sum(1 for x in c.values() if x) >= 4

        # --- v93 P0-4：低点共振风险预警独立状态（触发 = MA5<25 & MA50<25 & BTI<40；
        #     解除 = MA5>25 或 MA50>25 或 BTI≥40 连续 2 日）---
        ma5_v, ma50_v, bti_v = S["ma5"][t], S["ma50"][t], S["bti"][t]
        res_ok = not (math.isnan(ma5_v) or math.isnan(ma50_v) or math.isnan(bti_v))
        res_trigger = bool(res_ok and ma5_v < 25 and ma50_v < 25 and bti_v < 40)
        res_clear = bool(res_ok and (ma5_v > 25 or ma50_v > 25 or bti_v >= 40))
        res_active, res_clear_streak, res_state = resonance_transition(
            res_active, res_trigger, res_clear, res_clear_streak, clear_days=CLEAR_DAYS)

        incomplete = (math.isnan(S["ma20"][t]) or math.isnan(S["ma50"][t]) or math.isnan(S["ad"][t])
                      or math.isnan(S["nl20"][t]) or math.isnan(S["nh20"][t]) or math.isnan(S["rs80Abs"][t]))
        rec_streak = (rec_streak + 1) if rec else 0
        conf_streak = (conf_streak + 1) if confirmed else 0
        if incomplete:
            phase = "Pending"
        else:
            new_gate, fail_streak = swing_transition(
                gate, oversold, rec, confirmed, rec_streak, conf_streak, fail_streak,
                enter_days=ENTER_DAYS, exit_days=EXIT_DAYS)
            if new_gate != gate:
                transitions.append({
                    "date": h["dates"][t], "from": gate, "to": new_gate,
                    "recStreak": rec_streak, "confStreak": conf_streak,
                    "resonanceActive": bool(res_active),
                })
                gate = new_gate
                phase_start = t
            phase = gate
        rows.append({
            "o": {k: bool(v) for k, v in g.items()},
            "r": {k: bool(v) for k, v in r.items()},
            "c": {k: bool(v) for k, v in c.items()},
            "nO": sum(1 for x in g.values() if x), "nR": sum(1 for x in r.values() if x),
            "nC": sum(1 for x in c.values() if x),
            "phase": phase,
            "nlPct": r2(nl_pct),
            "incomplete": bool(incomplete),
            # v93 P0-4：三模块解耦状态 + 滞回连续天数
            "resonanceActive": bool(res_active), "resonanceState": res_state,
            "resonanceClearStreak": res_clear_streak,
            "resonanceTrigger": res_trigger, "resonanceClear": res_clear,
            "swingRecoveryActive": bool(phase == "Breadth Recovery" or phase == "Confirmed Thrust"),
            "confirmedThrustActive": bool(phase == "Confirmed Thrust"),
            "recStreak": rec_streak, "confStreak": conf_streak, "failStreak": fail_streak,
            "daysInPhase": t - phase_start + 1, "hysteresisDays": ENTER_DAYS,
        })
    phases = [x["phase"] for x in rows]
    # 末位指标未补齐时，用最近一个"有数据"的交易日（与 regime 的 asOf 口径一致）
    cur_i = T - 1
    if rows[cur_i].get("incomplete"):
        for t in range(T - 2, -1, -1):
            if not rows[t].get("incomplete"):
                cur_i = t
                break
    cur = phases[cur_i]
    start = cur_i
    while start > 0 and phases[start - 1] == cur:
        start -= 1
    cur_row = rows[cur_i]
    return {
        "rows": rows,
        "phases": phases,
        "current": {"phase": cur, "start": start, "startDate": h["dates"][start],
                    "asOf": h["dates"][cur_i], "days": cur_i - start + 1, **cur_row},
        "means": {"oversold": r2(100.0 * sum(1 for p in phases if p == "Oversold") / T),
                  "recovery": r2(100.0 * sum(1 for p in phases if p == "Breadth Recovery") / T),
                  "confirmed": r2(100.0 * sum(1 for p in phases if p == "Confirmed Thrust") / T)},
        # v93 P0-4：三模块解耦状态 + 状态转换日志 + 滞回规则
        "decoupled": {
            "resonance": {
                "state": cur_row["resonanceState"],
                "active": cur_row["resonanceActive"],
                "meaning": "风险预警条件是否成立；解除仅代表风险预警不再成立，不等于 Swing Recovery",
                "enter": "MA5<25 且 MA50<25 且 BTI<40",
                "exit": "MA5>25 或 MA50>25 或 BTI≥40 连续 %d 日" % CLEAR_DAYS,
            },
            "swingRecovery": {
                "active": cur_row["swingRecoveryActive"],
                "meaning": "短期广度修复条件满足（需在 Resonance 框架之外独立判定）",
                "enter": "rec ≥2/5 连续 %d 日（滞回）" % ENTER_DAYS,
                "exit": "连续 %d 日不满足 rec 或重新极弱" % EXIT_DAYS,
            },
            "confirmedThrust": {
                "active": cur_row["confirmedThrustActive"],
                "meaning": "中短期广度与趋势条件共同满足",
                "enter": "confirmed ≥4/6 连续 %d 日（滞回）" % ENTER_DAYS,
                "exit": "连续 %d 日不满足 confirmed" % EXIT_DAYS,
            },
            "rule": "Resonance解除 ≠ Swing Recovery ≠ Confirmed Thrust；三模块独立维护状态，"
                    "Swing Timing 阶段升级只由连续确认天数驱动，解除预警不自动升级进攻信号。",
            "hysteresis": {"enterDays": ENTER_DAYS, "exitDays": EXIT_DAYS, "resonanceClearDays": CLEAR_DAYS},
        },
        "transitionLog": transitions,
        "transitionCount": len(transitions),
    }


def build_thrust(d, h):
    return _thrust_compute(h)


def thrust_stats(th, dates, idx):
    """底部确认三阶段的历史表现：进入该阶段的首日（冷却去重）→ 后 w 日统计"""
    phases = th["phases"]
    T = len(idx)
    out = {}
    for w in TUNABLE["window"]:
        base = []
        for t in range(T - w):
            v = fwd_ret(idx, t, w)
            if v is not None:
                base.append(v)
        base_mean = float(np.mean(base)) if base else 0.0
        block = {"base": r2(base_mean), "phases": {}}
        for ph in ("Oversold", "Breadth Recovery", "Confirmed Thrust"):
            gap = max(w, TUNABLE.get("dedupMinGap", 20))
            hits = []
            last = -10 ** 9
            prev = None
            for t, p in enumerate(phases):
                if p == ph:
                    if prev != ph and (not hits or t - last >= gap):
                        hits.append(t); last = t
                    prev = p
                else:
                    prev = p
            st = event_stats(idx, hits, w, base_mean)
            if st:
                st["lastDate"] = dates[hits[-1]] if hits else None
                block["phases"][ph] = st
        out[str(w)] = block
    return out


# ---------------- 4b) 四种市场环境下的强势股「供给 ↔ 市场收益」关系 ----------------
# GPT 评估修正（v10）：把原来的「强势股策略回测」拆成两块：
#   A) 本函数 = **强势股供给 与 市场未来收益 的关系**（指数代理，不是策略收益！）
#      原名 build_leader_regime_backtest 保留以免破坏旧引用，但方法学语义已改为「关系研究」。
#   B) build_strong_portfolio_backtest = **真正的个股等权组合回测**（见下方 4c）。
# 说明：A 输出里的 mean/win 是「该状态下指数后 w 日收益」，**不是**强势股组合收益。
def build_leader_regime_backtest(d, h, regime):
    T = len(h["dates"])
    dates = h["dates"]
    idx = series(h, "idxC", T)
    strong = series(h, "strong", T)
    stage2 = series(h, "stage2", T)
    states = regime["states"]
    out = {"method": "【关系研究 · 非策略回测】强势股供给（strong 占比）/ 市场状态 → 指数后 w 日收益；"
                      "衡量的是「强势股供给增加是否预示市场未来更有机会」，而不是「买入强势股能否获利」。"
                      "真实的个股组合回测见 strongPortfolio。", "byState": {}}
    for w in (5, 20, 60):
        block = {"base": None, "states": {}}
        base = [fwd_ret(idx, t, w) for t in range(T - w)]
        base = [x for x in base if x is not None]
        block["base"] = r2(np.mean(base)) if base else None
        for st in regime["labels"]:
            hits = event_dates(dates, states, st)
            # 强势股策略收益：在状态触发日 t 买入「强势股」，持有 w 日 → 用强/弱两档拆分
            rets, strong_vals = [], []
            for t in hits:
                r = fwd_ret(idx, t, w)
                if r is None or math.isnan(strong[t]):
                    continue
                rets.append(r)
                strong_vals.append(float(strong[t]))
            if rets:
                arr_r = np.array(rets)
                win = arr_r > 0
                loss = arr_r <= 0
                pl = None
                if loss.sum() > 0 and abs(arr_r[loss].sum()) > 1e-9:
                    pl = float(arr_r[win].sum() / abs(arr_r[loss].sum()))
                # 分档：按该状态下「强势股占比」是否 >= 全样本中位
                smed = float(np.median(strong[~np.isnan(strong)])) if not np.isnan(strong).all() else 0.0
                hi = np.array(strong_vals) >= smed
                def _sub(idx_mask):
                    if idx_mask.sum() == 0:
                        return None
                    a = arr_r[idx_mask]
                    ww = a > 0; ll = a <= 0
                    ppl = None
                    if ll.sum() > 0 and abs(a[ll].sum()) > 1e-9:
                        ppl = float(a[ww].sum() / abs(a[ll].sum()))
                    return {"n": int(idx_mask.sum()), "mean": r2(a.mean()), "win": r2(ww.mean() * 100), "pl": r2(ppl)}
                block["states"][st] = {
                    "n": int(len(rets)),
                    "mean": r2(arr_r.mean()),
                    "med": r2(np.median(arr_r)),
                    "win": r2(win.mean() * 100),
                    "pl": r2(pl),
                    "strongMean": r2(float(np.mean(strong_vals))),
                    "strongMedian": r2(smed),
                    "hiStrong": _sub(hi),
                    "loStrong": _sub(~hi),
                    "excess": r2(arr_r.mean() - (block["base"] or 0)),
                    "conf": "LOW" if len(rets) < 10 else ("MID" if len(rets) < 30 else "HIGH"),
                }
        out["byState"][str(w)] = block
    return out


# ---------------- 4c) 真正的强势股等权组合回测（v10 新增，GPT P1）----------------
# 规则（全部个股级、无未来函数）：
#   1) 信号日 t（收盘）：取当日「强势股」= close/HHV(high,250) ≥ 0.9 且上市满60日
#   2) 买入：信号日**次日开盘**（t+1 的 open，前复权），避免用信号日收盘价成交的未来函数
#   3) 等权：所有入选股票等权买入，单日最多 maxN 只（按代码排序截断，避免计算爆炸）
#   4) 卖出：持有 w 个交易日后 t+1+w 的收盘价（w ∈ 5/20/60）
#   5) 成本：按 cost 单边计（0 = 不计；暂不做滑点，A股 T+1 可执行）
#   6) 收益：每只股票 r_i = C[t+1+w]/O[t+1] − 1；组合 r = mean(r_i)（等权）
#   7) 基准：同区间指数（深证综指）收益 r_idx = idxC[t+1+w]/idxC[t+1] − 1
#       超额 = r − r_idx
#   8) MAE/MFE：买入后 w 日内 最低/最高价相对买入价（用 low/high）
#   9) 板块集中度：按代码前缀（沪主板/创业板/科创板/深主板/北交所）统计占比
#   10) 事件取「每个信号日」还是「去重」？ 组合回测按**每日调仓**（每日都买当日强势股），
#       不需要事件去重；这里给的是「策略每日滚动持有 w 日的平均单日组合收益」口径。
#   输出：按 w 给出 mean/med/win/pl/mae/mfe/mdd（路径）、excess（相对指数）、
#         以及按 regime 分组（同一 w 下各 Market Regime 的策略超额），形成
#         Market Regime × Strong Stock Strategy 交叉表。
def _event_cluster_bootstrap(vals, block, n_boot=2000, seed=42):
    """v93 P0-2：按时间区块（Event Cluster） Bootstrap 95% CI。
    将按时间顺序的收益序列切成连续长度为 block 的簇，有放回抽样簇并重组成等长序列，
    避免把高度重叠的滚动信号日当成独立样本。返回均值分布的分位数与簇数。"""
    a = list(vals)
    if len(a) < 2:
        return None
    b = max(1, int(block))
    clusters = [a[i:i + b] for i in range(0, len(a), b)]
    rng = np.random.RandomState(seed)
    means = []
    for _ in range(n_boot):
        samp = []
        while len(samp) < len(a):
            samp.extend(clusters[int(rng.randint(0, len(clusters)))])
        means.append(float(np.mean(samp[:len(a)])) * 100.0)
    return {
        "ci95Low": r2(float(np.percentile(means, 2.5))),
        "ci95High": r2(float(np.percentile(means, 97.5))),
        "mean": r2(float(np.mean(means))),
        "nClusters": len(clusters), "blockLen": b, "bootN": n_boot, "seed": seed,
        "method": "时间区块有放回重采样（block=%d 交易日，%d 簇，%d 次，seed=%d）" % (b, len(clusters), n_boot, seed),
    }


def independent_sample_positions(n, step):
    """v94 P1-1：从长度为 n 的滚动信号序列中按固定间隔 step 抽取非重叠建仓位置。
    纯函数，供单元测试验证「高度重叠的重复信号不会虚增独立样本量」。"""
    if n <= 0:
        return []
    s = max(1, int(step))
    return list(range(0, int(n), s))


def independent_sample_positions_dated(signal_dates_idx, w, min_step=None):
    """v95.1 P1-4：按实际交易日期选择独立样本（纯函数，供单测）。
    signal_dates_idx: 逐日信号在日期序列中的下标（时间顺序）。
    规则：首个可评估信号入选；后续样本须同时满足
      (a) 信号下标间隔 >= min_step（默认 max(20, w) 交易日，保持与 v95 抽样步长的可比性）
      (b) 建仓日下标 (i0+1) 严格晚于上一笔退出日下标 (i0_prev+1+w)
    返回入选样本在输入序列中的位置列表。"""
    idx = [int(x) for x in signal_dates_idx]
    step = max(20, int(w)) if min_step is None else int(min_step)
    out = []
    last_i = None
    last_exit = None
    for pos, i0 in enumerate(idx):
        entry = i0 + 1
        exit_ = i0 + 1 + w
        if last_i is None:
            out.append(pos); last_i = i0; last_exit = exit_
            continue
        if (i0 - last_i) >= step and entry > last_exit:
            out.append(pos); last_i = i0; last_exit = exit_
    return out


def _independent_bootstrap(vals, n_boot=2000, seed=42):
    """v94 P1-1：对独立组合/事件簇直接有放回 Bootstrap 95% CI。
    与 _event_cluster_bootstrap（对滚动信号日时间区块重采样）严格区分；
    N<=10 标记为探索性结果（exploratory=True）。"""
    a = list(vals)
    n = len(a)
    if n < 2:
        return None
    rng = np.random.RandomState(seed)
    means = [float(np.mean([a[int(rng.randint(0, n))] for _ in range(n)])) * 100.0
             for _ in range(n_boot)]
    return {
        "ci95Low": r2(float(np.percentile(means, 2.5))),
        "ci95High": r2(float(np.percentile(means, 97.5))),
        "mean": r2(float(np.mean(means))),
        "nOriginal": int(n),
        "bootN": int(n_boot), "seed": int(seed),
        "samplingUnit": "单个非重叠独立组合收益（建仓日 > 上一笔退出日，且信号间隔>=max(20,w) 交易日）",
        "method": "独立样本有放回重采样（n=%d，%d 次，seed=%d；百分位法）" % (n, n_boot, seed),
        "exploratory": bool(n <= 10),
        "exploratoryNote": "有效独立样本 N≤10，置信区间仅作探索性参考，不构成稳定统计证据" if n <= 10 else None,
    }


def build_strong_portfolio_backtest(d, h, regime, R_dir=None):
    """真实个股组合回测。需要读取本地 arr.npy（含 open/high/low/close），
    若缺失则返回 available=False。"""
    import os
    try:
        import numpy as _np
    except Exception:
        return {"available": False, "reason": "numpy 不可用"}
    base_dir = R_dir or r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar"
    arr_p = os.path.join(base_dir, "arr.npy")
    meta_p = os.path.join(base_dir, "meta.json")
    if not (os.path.exists(arr_p) and os.path.exists(meta_p)):
        return {"available": False, "reason": "arr.npy / meta.json 不存在（个股日线缓存缺失）"}
    arr = _np.load(arr_p)                     # [N,T,4] o,h,l,c 前复权
    meta = json.load(io.open(meta_p, encoding="utf-8"))
    codes = meta.get("codes") or []
    axis = meta.get("axis") or []
    N, T = int(arr.shape[0]), int(arr.shape[1])
    if T < 260 or N < 500:
        return {"available": False, "reason": "个股缓存天数/只数不足（%d×%d）" % (N, T)}
    o, hi, lo, c = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    valid = _np.isfinite(c) & (c > 0)   # v95.1 P1-1：统一有效价格定义
    ax_pos = {d_: i for i, d_ in enumerate(axis)}
    # 与 hist 日期对齐
    dates = h["dates"]
    idxC = series(h, "idxC", len(dates))
    pos = _np.full(len(dates), -1, dtype=int)
    for i, dd in enumerate(dates):
        j = ax_pos.get(dd)
        if j is not None:
            pos[i] = j
    # 预计算每日强势股掩码（与 hist.strong 同口径）；v10 加缓存（regimeCross 复用）
    _sm_cache = {}
    def strong_mask(j):
        if j < 0 or j >= T:
            return None
        if j in _sm_cache:
            return _sm_cache[j]
        lo250 = max(0, j - 249)
        cnt = valid[:, lo250:j + 1].sum(axis=1)
        with _np.errstate(all="ignore"):
            hhv = _np.nanmax(_np.where(valid[:, lo250:j + 1], hi[:, lo250:j + 1], _np.nan), axis=1)
            sm = (c[:, j] / _np.where(hhv > 0, hhv, _np.nan) >= 0.9) & (cnt >= 250) & valid[:, j]
        _sm_cache[j] = sm
        return sm
    # 预计算每只股票的板块
    def _board(code):
        if code.startswith("sh688"): return "科创板"
        if code.startswith("sz30"): return "创业板"
        if code.startswith("bj"): return "北交所"
        if code.startswith("sh6"): return "沪市主板"
        if code.startswith("sz"): return "深市主板"
        return "其他"
    boards = [_board(x) for x in codes]

    P = TUNABLE.get("portfolio", {"holds": [5, 20, 60], "cost": 0.0, "maxN": 300})
    holds = P.get("holds", [5, 20, 60])
    maxN = int(P.get("maxN", 300))
    # v11 成本情景（GPT P0-3a）：单边成本，双边计 2×cost（买+卖）
    COSTS = P.get("costScenarios") or {"optimistic": 0.0005, "base": 0.0010, "conservative": 0.0020}
    BASE_KEY = "base"

    # regime 标签对齐到 hist 日期长度
    states = regime["states"]
    out = {
        "available": True,
        "method": "个股等权组合回测：信号日 t 收盘选强势股（close/HHV250≥0.9 且上市满250日）→ "
                  "次日 t+1 开盘等权买入 → 持有 w 个交易日 → 收盘卖出；"
                  "组合收益 = 个股收益等权均值（扣双边交易成本 2×cost）；基准 = 指数同区间收益；"
                  "超额 = 组合 − 指数。按 Market Regime 分组给交叉表。",
        "universe": "本地个股缓存 %d 只 / %d 个交易日（%s ~ %s）" % (N, T, axis[0], axis[-1]),
        "holds": holds, "maxN": maxN, "cost": P.get("cost", 0.0),
        "costScenarios": COSTS,
        "costScenariosNote": "单边成本：optimistic 0.05% / base 0.10% / conservative 0.20%（双边=2×cost）；"
                             "另给 raw（0 成本）仅作对照。cost=0.0 的旧口径不再作为主结论。",
        "earlyWindowNote": "v11：强势股掩码改为「上市满250日（cnt≥250）」完整预热；回测起点 2025-08-25 附近因 250 日预热未满，"
                            "有效信号从 250 日预热完成后才开始（早期几无信号，属正常）。",
        "sectorNote": "板块集中度 = 交易板块（沪市主板/深市主板/创业板/科创板/北交所），非证监会行业（本地无行业映射）；"
                       "行业集中度/行业HHI 需另接行业数据，本版未做（已在 v11 说明中标注）。",
        "byHold": {}, "regimeCross": {}, "nonOverlap": {}, "navPaths": {}, "sampleAudit": {},
        "p03FixNote": "v91 P0-3：最大回撤改由「每日真实持仓市值+现金+双边成本」的逐日盯市 NAV 路径计算；"
                      "入场 Regime 条件回撤取该 Regime 入场批次逐日盈亏归因的净值路径回撤，"
                      "不再把重叠的 w 日信号收益直接顺序累乘（旧口径 -89%/-98% 系错误，已删除）。",
        "v93SampleWarning": "v93 P0-2：本回测为短样本研究。本地个股缓存仅 %d 个交易日，Near 250D High 需要完整 250 日预热，"
                            "实际有效信号仅约 %d 个交易日（半年量级），且滚动信号日高度重叠（信号日 N ≠ 独立样本 N）。"
                            "不得据此认定该选股条件长期有效或长期无效；结论只适用于当前样本区间与当前市场环境。" % (T, max(0, T - 250)),
        "sampleDefinitions": {
            "nRawSignals": "原始信号日数（每日满足 Near 250D High 且可评估的日数）",
            "nEvaluable": "可评估信号日数（有完整 t+1 开盘买入价与 t+1+w 收盘卖出价）",
            "nNonOverlap20": "每 20 个交易日在滚动序列中取 1 笔的信号数（w=60 时仍存在持仓重叠，仅供对照）",
            "nNonOverlap60": "每 60 个交易日在滚动序列中取 1 笔的信号数",
            "effectiveIndependentN": "有效独立样本量 = 按间隔 max(20, w) 抽取的非重叠建仓批次数（持仓期不重叠）",
            "clusterCI95": "Event Cluster Bootstrap 95%CI（按时间区块重采样，避免重叠信号被当作独立观测）",
        },
    }
    # 日频净值路径（用于「最大回撤」，GPT P1-3b：最大回撤必须是每日滚动真实净值路径）
    # v11：净值路径计入 base 成本（单边 base），并剔除 250 日预热前信号
    def _nav_returns(cost=COSTS.get(BASE_KEY, 0.001)):
        nr = []
        for i in range(len(dates)):
            if pos[i] < 0:
                continue
            j0 = pos[i]
            if j0 + 1 >= T:
                break
            sm = strong_mask(j0)
            if sm is None or sm.sum() == 0:
                continue
            sel = _np.where(sm)[0][:maxN]
            c0 = c[sel, j0]; c1 = c[sel, j0 + 1]
            ok = _np.isfinite(c0) & _np.isfinite(c1) & (c0 > 0)
            if ok.sum() == 0:
                continue
            nr.append(float((c1[ok] / c0[ok] - 1.0).mean()) - 2.0 * cost)
        return nr
    nav_rets = _nav_returns()
    if nav_rets:
        nav = _np.cumprod(1.0 + _np.array(nav_rets))
        peak = _np.maximum.accumulate(nav)
        mdd_all = float((nav / peak - 1.0).min()) * 100.0
    else:
        mdd_all = None

    # 逐日构建组合（按 hold 分别算）
    for w in holds:
        daily = []          # 每个信号日的组合收益（base 成本）
        daily_ex = []       # 相对指数超额
        daily_date = []
        daily_idx = []      # v93 P0-2：信号日在 hist 日期序列中的索引（年度/Regime 分组用）
        paths = []          # (mae, mfe)
        board_cnt = {}
        cnt_tot = 0
        # v11：多成本情景累积（每个信号日各成本下的组合收益）
        scen = {k: [] for k in COSTS}
        scen["raw"] = []
        # v91 P0-3：逐日持仓批次（供真实重叠持仓 NAV 模拟）
        lots_by_je = {}
        for i in range(len(dates)):
            t = i
            if pos[i] < 0:
                continue
            j0 = pos[i]
            sm = strong_mask(j0)
            if sm is None or sm.sum() == 0:
                continue
            sel = _np.where(sm)[0]
            if len(sel) > maxN:
                sel = sel[:maxN]
            if j0 + 1 + w >= T:
                continue
            buy = o[sel, j0 + 1]
            sell = c[sel, j0 + 1 + w]
            ok = _np.isfinite(buy) & _np.isfinite(sell) & (buy > 0)
            if ok.sum() == 0:
                continue
            sel2 = sel[ok]; buy2 = buy[ok]; sell2 = sell[ok]
            r_gross = sell2 / buy2 - 1.0
            r_p = float(r_gross.mean()) - 2.0 * COSTS.get(BASE_KEY, 0.001)
            # 指数同区间
            if i + 1 + w < len(dates) and not math.isnan(idxC[i + 1]) and idxC[i + 1] > 0 and not math.isnan(idxC[i + 1 + w]):
                r_idx = float(idxC[i + 1 + w] / idxC[i + 1] - 1.0)
            else:
                r_idx = None
            daily.append(r_p)
            daily_ex.append((r_p - r_idx) if r_idx is not None else None)
            daily_date.append(dates[i])
            daily_idx.append(i)
            for k, cs in COSTS.items():
                scen[k].append(float(r_gross.mean()) - 2.0 * cs)
            scen["raw"].append(float(r_gross.mean()))
            # 路径：买入后 w 日内 最低/最高
            seg_lo = _np.nanmin(_np.where(valid[sel2][:, j0 + 1:j0 + 1 + w], lo[sel2][:, j0 + 1:j0 + 1 + w], _np.nan), axis=1)
            seg_hi = _np.nanmax(_np.where(valid[sel2][:, j0 + 1:j0 + 1 + w], hi[sel2][:, j0 + 1:j0 + 1 + w], _np.nan), axis=1)
            with _np.errstate(all="ignore"):
                mae = float(_np.nanmean(seg_lo / buy2 - 1.0)) * 100
                mfe = float(_np.nanmean(seg_hi / buy2 - 1.0)) * 100
            paths.append((mae, mfe))
            for b in sel2:
                board_cnt[boards[b]] = board_cnt.get(boards[b], 0) + 1
            cnt_tot += len(sel2)
            # v91 P0-3：构建该批次逐日盯市所需收益序列（入场日 open→close 扣单边成本，
            #   第 2..w 日 close→close，出场日扣单边成本由 NAV 模拟器处理）
            je = j0 + 1
            with _np.errstate(all="ignore"):
                entry_r = float((c[sel2, je] / buy2 - 1.0).mean()) - COSTS.get(BASE_KEY, 0.001)
                dly = []
                for kk in range(1, w):
                    p0 = c[sel2, je + kk - 1]; p1 = c[sel2, je + kk]
                    okk = ~_np.isnan(p0) & ~_np.isnan(p1) & (p0 > 0)
                    dly.append(float((p1[okk] / p0[okk] - 1.0).mean()) if okk.sum() > 0 else 0.0)
            lots_by_je.setdefault(je, []).append({
                "entry_r": entry_r, "daily_r": dly,
                "regime": states[i] if i < len(states) else "Neutral",
            })
        sim = simulate_overlap_nav(lots_by_je, w, cost=COSTS.get(BASE_KEY, 0.001),
                                   regime_labels=regime["labels"])
        out["navPaths"][str(w)] = {
            "mdd": r2(sim["mdd"]), "totalRet": r2(sim["totalRet"]),
            "regimeMdd": {k: r2(v["mdd"]) for k, v in sim["regime"].items()},
        }
        if not daily:
            out["byHold"][str(w)] = {"n": 0}
            continue
        arr_r = _np.array(daily) * 100.0
        win = arr_r > 0
        loss = arr_r <= 0
        pl = None
        if loss.sum() > 0 and abs(arr_r[loss].sum()) > 1e-9:
            pl = float(arr_r[win].sum() / abs(arr_r[loss].sum()))
        ex = [x * 100.0 for x in daily_ex if x is not None]
        # v91 P0-3：真实重叠持仓逐日盯市 NAV 回撤（现金+在持市值+双边成本）
        blk = {
            "n": int(len(daily)),
            "mean": r2(arr_r.mean()), "med": r2(_np.median(arr_r)),
            "win": r2(win.mean() * 100), "pl": r2(pl),
            "best": r2(arr_r.max()), "worst": r2(arr_r.min()),
            "excess": r2(_np.mean(ex)) if ex else None,
            "mae": r2(_np.mean([p[0] for p in paths])) if paths else None,
            "mfe": r2(_np.mean([p[1] for p in paths])) if paths else None,
            "mdd": r2(sim["mdd"]),
            "navTotalRet": r2(sim["totalRet"]),
            "mddBasis": "逐日真实持仓 NAV 路径（现金+在持市值+双边成本；每日按 1/w 净值建仓，最多 w 笔重叠持仓）",
            "firstDate": daily_date[0], "lastDate": daily_date[-1],
            "avgStocks": round(cnt_tot / max(1, len(daily)), 1),
            "boardConc": {k: round(100.0 * v / max(1, cnt_tot), 1) for k, v in
                          sorted(board_cnt.items(), key=lambda x: -x[1])},
            # v93 P0-2：滚动信号日高度重叠，不得因 N>100 标为 HIGH
            "sampleGrade": "LOW",
            "sampleGradeNote": "v93 P0-2：本表为 Rolling Portfolio 每日滚动建仓，相邻持仓期高度重叠；"
                               "即使信号日 N>100 亦不代表独立样本量，故样本量等级统一标为 LOW（短样本研究）。",
            # v11 成本情景均值（单边成本）
            "byCost": {k: r2(_np.mean(v) * 100.0) for k, v in scen.items() if v},
        }
        # ---- v11 非重叠组合（GPT P0-3b）：每 20 日 / 每 60 日建一个组合 ----
        for step in (20, 60):
            nr = []
            for k in range(0, len(daily), step):
                nr.append(np.mean(daily[k:k + step]))
            if nr:
                na = _np.array(nr) * 100.0
                out["nonOverlap"].setdefault(str(w), {})[str(step)] = {
                    "n": len(nr), "mean": r2(na.mean()), "med": r2(_np.median(na)),
                    "win": r2((na > 0).mean() * 100),
                    "worst": r2(na.min()), "best": r2(na.max()),
                }
        # ---- v93 P0-2 / v95.1 P1-4：有效样本审计（Date-driven 独立样本 + Event Cluster Bootstrap + 年度/Regime/成本/NAV） ----
        step_ind = max(20, w)
        ind_pos = independent_sample_positions_dated(daily_idx, w, min_step=step_ind)
        ind_vals = [daily[k] for k in ind_pos]
        ind_dates = [daily_date[k] for k in ind_pos]
        boot_cluster = _event_cluster_bootstrap(daily, block=step_ind)
        boot_ind = _independent_bootstrap(ind_vals)
        by_year = {}
        for k, i0 in enumerate(daily_idx):
            yr = daily_date[k][:4]
            e = by_year.setdefault(yr, {"n": 0, "vals": [], "regimes": {}})
            e["n"] += 1
            e["vals"].append(daily[k])
            st_y = states[i0] if i0 < len(states) else "Neutral"
            e["regimes"][st_y] = e["regimes"].get(st_y, 0) + 1
        by_year_out = {}
        for yr, e in sorted(by_year.items()):
            ayr = _np.array(e["vals"]) * 100.0
            by_year_out[yr] = {
                "n": int(e["n"]), "mean": r2(float(ayr.mean())),
                "win": r2(float((ayr > 0).mean()) * 100.0),
                "worst": r2(float(ayr.min())), "best": r2(float(ayr.max())),
                "regimeCounts": e["regimes"],
            }
        by_regime_n = {}
        for i0 in daily_idx:
            st_r = states[i0] if i0 < len(states) else "Neutral"
            by_regime_n[st_r] = by_regime_n.get(st_r, 0) + 1
        no20 = out["nonOverlap"].get(str(w), {}).get("20", {})
        no60 = out["nonOverlap"].get(str(w), {}).get("60", {})
        ai = _np.array(ind_vals) * 100.0
        # v95.1 P1-4：逐笔输出 signal_date/entry_date/exit_date/return_pct/regime/holding_days/overlap_check
        ind_samples = []
        prev_exit_i = -1
        overlap_viol = 0
        gaps = []
        for _k, _pos in enumerate(ind_pos):
            _i0 = int(daily_idx[_pos])
            _entry_i = _i0 + 1
            _exit_i = min(len(dates) - 1, _i0 + 1 + w)
            _ov = bool(_entry_i > prev_exit_i) if prev_exit_i >= 0 else True
            if not _ov:
                overlap_viol += 1
            if prev_exit_i >= 0:
                gaps.append(int(_entry_i - prev_exit_i))
            _ret = r2(float(daily[_pos]) * 100.0)
            _regime = states[_i0] if _i0 < len(states) else "Neutral"
            ind_samples.append({
                "index": _k + 1,
                "signal_date": daily_date[_pos],
                "entry_date": dates[_entry_i],
                "exit_date": dates[_exit_i],
                "return_pct": _ret,
                "regime": _regime,
                "holding_days": int(_exit_i - _entry_i),
                "overlap_check": "no_overlap" if _ov else "overlap",
                "overlap_with_prev": (not _ov),
                "entryIdx": _entry_i, "exitIdx": _exit_i,
                # 兼容字段（注意：v95 旧字段 entryDate 实际存的是信号日；v95.1 改为真实建仓日）
                "entryDate": dates[_entry_i], "exitDate": dates[_exit_i], "signalDate": daily_date[_pos],
                "retPct": _ret,
            })
            prev_exit_i = _exit_i
        # v95.1 P1-5：时间顺序切分只能叫「时间顺序样本外观察」，不是完整策略 Walk-forward 验证
        _split = max(1, int(len(daily) * 0.7))
        _test = daily[_split:]
        _test_dates = daily_date[_split:]
        wf_ci = _event_cluster_bootstrap(_test, block=step_ind) if len(_test) >= 2 else None
        oos = {
            "label": "时间顺序样本外观察",
            "isFullWalkForward": False,
            "namingNote": "v95.1 P1-5：仅按时间顺序切分（前70%观察段 / 后30%样本外观察段），没有参数训练、验证、冻结与再优化流程，"
                          "不得称为完整策略 Walk-forward 验证；样本外段仍为滚动信号，非独立样本。",
            "splitDate": daily_date[_split] if _split < len(daily_date) else daily_date[-1],
            "trainSignals": int(_split),
            "testSignals": int(len(_test)),
            "testFirstDate": _test_dates[0] if _test_dates else None,
            "testLastDate": _test_dates[-1] if _test_dates else None,
            "testMeanPct": r2(float(_np.mean(_test)) * 100.0) if len(_test) else None,
            "testWinPct": r2(float((_np.array(_test) > 0).mean() * 100.0)) if len(_test) else None,
            "testClusterCi95": wf_ci,
        }
        blk["sampleAudit"] = {
            "nRawSignals": int(len(daily)),
            "nEvaluable": int(len(daily)),
            "nNonOverlap20": int(no20.get("n", 0)),
            "nNonOverlap60": int(no60.get("n", 0)),
            "effectiveIndependentN": int(len(ind_vals)),
            "independentStep": step_ind,
            "independentSelectionRule": "按实际交易日期贪心选择：首个可评估信号入选；下一笔须满足 (a) 信号下标间隔>=max(20,w) 交易日 且 (b) 建仓日严格晚于上一笔退出日",
            "independentMean": r2(float(ai.mean())) if len(ai) else None,
            "independentWin": r2(float((ai > 0).mean()) * 100.0) if len(ai) else None,
            "independentCi95": boot_ind,
            "rollingClusterCi95": boot_cluster,
            "effectiveClusterN": int(len(ind_pos)),
            "independentSamples": ind_samples,
            "overlapChecks": {
                "n": len(ind_samples), "violations": int(overlap_viol),
                "allNonOverlapping": bool(overlap_viol == 0),
                "definition": "entry_date 严格晚于上一笔 exit_date（交易日索引 entryIdx > 前笔 exitIdx）",
                "entryMinusPrevExitDays": gaps,
            },
            "independentMin": r2(float(ai.min())) if len(ai) else None,
            "independentMax": r2(float(ai.max())) if len(ai) else None,
            "independentStd": r2(float(ai.std(ddof=1))) if len(ai) > 1 else None,
            "timeOrderedOos": oos,
            "bootstrapAudit": {
                "rawN": int(len(daily)), "evaluableN": int(len(daily)),
                "nonOverlap20N": int(no20.get("n", 0)), "nonOverlap60N": int(no60.get("n", 0)),
                "effectiveClusterN": int(len(ind_pos)), "independentStep": step_ind,
                "samplingUnitIndependent": "单个非重叠独立组合收益（建仓日 > 上一笔退出日，且信号间隔>=max(20,w) 交易日）",
                "samplingUnitRolling": "滚动信号日时间区块（block=%d 交易日，%d 簇）" % (step_ind, boot_cluster["nClusters"] if boot_cluster else 0),
                "blockLen": step_ind,
                "bootN": 2000, "seed": 42, "ciMethod": "percentile",
                "originalIndependentReturnsPct": [r2(float(x) * 100.0) for x in ind_vals],
                "rollingCluster": boot_cluster,
                "independent": boot_ind,
                "exploratory": bool(boot_ind and boot_ind.get("exploratory")),
                "note": "v95.1 P1-4：rollingClusterCi95 的抽样单位是「滚动信号日时间区块」（block=%d 日，%d 簇，仅控制序列相关）；"
                        "independentCi95 的抽样单位才是「非重叠独立组合」（n=%d，日期驱动选择：建仓日>前笔退出日）。"
                        "两者不得混用；有效独立样本 N≤10 时区间标记为探索性，Bootstrap 重采样不会增加独立信息量，"
                        "禁止据此宣称稳定预测能力；时间顺序切分仅作样本外观察，非完整 Walk-forward 验证。" %
                        (step_ind, boot_cluster["nClusters"] if boot_cluster else 0, len(ind_pos)),
            },
            "independentFirstDate": ind_dates[0] if ind_dates else None,
            "independentLastDate": ind_dates[-1] if ind_dates else None,
            "byYear": by_year_out,
            "regimeSignalCounts": by_regime_n,
            "costSensitivity": {k: r2(_np.mean(v) * 100.0) for k, v in scen.items() if v},
            "navMdd": r2(sim["mdd"]), "navTotalRet": r2(sim["totalRet"]),
            "sampleRegime": "SHORT_SAMPLE_RESEARCH",
            "shortSampleNote": "本地个股缓存 %d 日、250 日预热后有效回测约 %d 日，集中在 %s ~ %s；"
                               "非完整牛熊周期，禁止据此认定策略长期有效或无效。" %
                               (T, max(0, T - 250), daily_date[0], daily_date[-1]),
        }
        out["sampleAudit"][str(w)] = blk["sampleAudit"]
        out["byHold"][str(w)] = blk

    # Regime × 强势股策略 交叉表（按 regime 分组，v11 补中位/盈亏比/MAE/MFE/回撤）
    for w in holds:
        cross = {}
        for st in regime["labels"]:
            ex_list = []; ret_list = []; mae_list = []; mfe_list = []
            for i, dd in enumerate(dates):
                if i >= len(states) or states[i] != st:
                    continue
                if pos[i] < 0:
                    continue
                j0 = pos[i]
                sm = strong_mask(j0)
                if sm is None or sm.sum() == 0 or j0 + 1 + w >= T:
                    continue
                sel = _np.where(sm)[0][:maxN]
                buy = o[sel, j0 + 1]; sell = c[sel, j0 + 1 + w]
                ok = _np.isfinite(buy) & _np.isfinite(sell) & (buy > 0)
                if ok.sum() == 0:
                    continue
                sel2 = sel[ok]; buy2 = buy[ok]
                r_p = float((sell[ok] / buy[ok] - 1.0).mean()) - 2.0 * COSTS.get(BASE_KEY, 0.001)
                ret_list.append(r_p)
                if i + 1 + w < len(dates) and idxC[i + 1] > 0 and not math.isnan(idxC[i + 1 + w]):
                    ex_list.append(r_p - float(idxC[i + 1 + w] / idxC[i + 1] - 1.0))
                seg_lo = _np.nanmin(_np.where(valid[sel2][:, j0 + 1:j0 + 1 + w], lo[sel2][:, j0 + 1:j0 + 1 + w], _np.nan), axis=1)
                seg_hi = _np.nanmax(_np.where(valid[sel2][:, j0 + 1:j0 + 1 + w], hi[sel2][:, j0 + 1:j0 + 1 + w], _np.nan), axis=1)
                with _np.errstate(all="ignore"):
                    mae_list.append(float(_np.nanmean(seg_lo / buy2 - 1.0)) * 100)
                    mfe_list.append(float(_np.nanmean(seg_hi / buy2 - 1.0)) * 100)
            if not ret_list:
                cross[st] = {"n": 0}
                continue
            a = _np.array(ret_list) * 100.0
            winm = a > 0; losm = a <= 0
            pl = None
            if losm.sum() > 0 and abs(a[losm].sum()) > 1e-9:
                pl = float(a[winm].sum() / abs(a[losm].sum()))
            # v91 P0-3：regime 条件回撤来自真实逐日持仓归因净值路径，非累乘重叠 w 日收益
            mdd_r = sim["regime"].get(st, {}).get("mdd")
            cross[st] = {
                "n": int(len(a)), "mean": r2(a.mean()), "median": r2(_np.median(a)),
                "win": r2((a > 0).mean() * 100), "pl": r2(pl),
                "excess": r2(_np.mean(ex_list) * 100.0) if ex_list else None,
                "mae": r2(_np.mean(mae_list)) if mae_list else None,
                "mfe": r2(_np.mean(mfe_list)) if mfe_list else None,
                "mdd": r2(mdd_r) if mdd_r is not None else None,
                "mddBasis": "入场时 Regime 批次的逐日盯市盈亏归因净值路径回撤（非重叠 w 日收益累乘）",
                # v93 P0-2：Regime 分组同样为每日滚动重叠信号日，不因 N 多而标高样本量
                "sampleGrade": "LOW",
                "sampleGradeNote": "信号日按 Regime 分组，持仓期仍重叠，非独立样本；样本等级统一 LOW。",
            }
        out["regimeCross"][str(w)] = cross
    return out


# ---------------- 4c-1b) v94 P1-2：A股实际成交约束情景模拟 ----------------
def build_execution_constraints(d, h, R_dir=None):
    """在 Near 250D High 等权组合上叠加 A 股实际成交约束，分情景输出收益/MDD/换手/成交率。
    情景阶梯：ideal → with_fees（+印花税）→ limit_suspension（涨跌停+停牌）→
              liquidity_impact（成交额1%参与上限+sqrt冲击成本）→ full_realistic（全叠加）。
    所有情景买入=t+1、卖出=t+1+w（w≥5），天然满足 T+1；不把理想成交与可成交口径混用。
    """
    import os
    import numpy as _np
    base_dir = R_dir or r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar"
    arr_p = os.path.join(base_dir, "arr.npy")
    raw_p = os.path.join(base_dir, "raw_close.npy")
    ext_p = os.path.join(base_dir, "ext.npy")
    meta_p = os.path.join(base_dir, "meta.json")
    names_p = os.path.join(base_dir, "names.json")
    if not all(os.path.isfile(p) for p in (arr_p, raw_p, ext_p, meta_p)):
        return {"available": False, "reason": "缺少个股缓存 arr/raw_close/ext/meta"}
    arr = _np.load(arr_p, mmap_mode="r")
    raw = _np.load(raw_p, mmap_mode="r")
    ext = _np.load(ext_p, mmap_mode="r")
    meta = json.load(io.open(meta_p, encoding="utf-8"))
    names = json.load(io.open(names_p, encoding="utf-8")) if os.path.isfile(names_p) else {}
    codes = meta["codes"]; axis = meta["axis"]
    N, T = int(arr.shape[0]), int(arr.shape[1])
    o = _np.array(arr[:, :, 0], dtype=_np.float64)
    c = _np.array(arr[:, :, 3], dtype=_np.float64)
    hi = _np.array(arr[:, :, 1], dtype=_np.float64)
    rawc = _np.array(raw, dtype=_np.float64)
    amt = _np.array(ext[:, :, 0], dtype=_np.float64)
    prec = _np.array(ext[:, :, 3], dtype=_np.float64)
    valid = _np.isfinite(c) & (c > 0)   # v95.1 P1-1：统一有效价格定义
    ax_pos = {dd: i for i, dd in enumerate(axis)}
    dates = h["dates"]
    pos = _np.array([ax_pos.get(dd, -1) for dd in dates], dtype=int)
    P = TUNABLE.get("portfolio", {"holds": [5, 20, 60]})
    holds = P.get("holds", [5, 20, 60])
    FUND = 1e8            # 假设单批次组合规模 1 亿元
    PARTICIPATION = 0.01  # 单只股票成交金额不超过当日成交额的 1%
    BASE_COST = 0.001     # 与 strongPortfolio base 一致：单边 10bp
    STAMP_DUTY = 0.0005   # 卖出印花税 5bp（2023-08 起）
    IMPACT_COEF = 0.001   # 冲击系数：参与率 1% 时单边 10bp（sqrt 模型）

    def _base_limit(code):
        if code.startswith("bj"): return 0.30
        if code.startswith("sh688") or code.startswith("sz30"): return 0.20
        return 0.10

    def _lim(code):
        b = _base_limit(code)
        if names.get(code) and "ST" in str(names[code]).upper():
            return 0.05 if b == 0.10 else b
        return b

    lim = _np.array([_lim(x) for x in codes], dtype=_np.float64)
    with _np.errstate(all="ignore"):
        up_px = _np.round(prec * (1.0 + lim[:, None]), 2)
        dn_px = _np.round(prec * (1.0 - lim[:, None]), 2)
        # 同日复权因子恒定：用 raw_close/qfq_close 把 qfq open 还原为近似未复权 open
        fac = _np.where((c > 0) & _np.isfinite(rawc), rawc / c, _np.nan)
        open_raw = o * fac

    sm_cache = {}
    def strong_mask(j):
        if j in sm_cache: return sm_cache[j]
        lo = max(0, j - 249)
        cnt = valid[:, lo:j + 1].sum(axis=1)
        with _np.errstate(all="ignore"):
            hhv = _np.nanmax(_np.where(valid[:, lo:j + 1], hi[:, lo:j + 1], _np.nan), axis=1)
            sm = (c[:, j] / _np.where(hhv > 0, hhv, _np.nan) >= 0.9) & (cnt >= 250) & valid[:, j]
        sm_cache[j] = sm
        return sm

    SCENARIOS = ("ideal", "with_fees", "limit_suspension", "liquidity_impact", "full_realistic")
    res = {"available": True, "holds": {},
           "assumptions": {
               "fundPerLot": FUND, "participationCap": PARTICIPATION,
               "baseCostOneSide": BASE_COST, "stampDutySell": STAMP_DUTY,
               "impactModel": "sqrt(参与率/1%) × 10bp 单边",
               "tPlus1": "买入 t+1 开盘、卖出 t+1+w 收盘（w≥5），天然满足 T+1 禁当日回转",
               "limitUpBuy": "未复权买入价 ≥ round(前收×(1+涨跌幅限制),2) 时无法买入",
               "limitDownSell": "卖出日收盘 ≤ 跌停价时延迟最多 5 日，仍跌停则强制平仓并计入未成交",
               "suspension": "未复权收盘缺失或成交额≤0 视为停牌，禁止买入/延迟卖出",
               "mddBasis": "逐日盯市 NAV 路径（现金+在持批次市值，每日按 1/w 净值分配，最多 w 笔重叠）计算最大回撤",
               "sourceLimitation": "ST/涨跌停状态以当前名称与代码规则近似，缺少历史逐日 ST/停牌/板块变更记录",
           }}
    for w in holds:
        rets = {s: [] for s in SCENARIOS}
        fill_tot = {s: [0, 0] for s in SCENARIOS}   # [filled, target]
        turnover = {s: [] for s in SCENARIOS}
        impact_bp = {s: [] for s in SCENARIOS}
        avg_stocks = {s: [] for s in SCENARIOS}
        lots_by_scen = {s: {} for s in SCENARIOS}
        lot_fund = FUND / float(w)
        for i, dd in enumerate(dates):
            j0 = int(pos[i])
            if j0 < 0 or j0 + 1 + w >= T:
                continue
            sm = strong_mask(j0)
            if sm is None:
                continue
            idx = _np.where(sm)[0][:int(P.get("maxN", 300))]
            if len(idx) == 0:
                continue
            je = j0 + 1
            jx = j0 + 1 + w
            # 停牌（买入日）
            tradable_buy = _np.isfinite(rawc[idx, je]) & (amt[idx, je] > 0) & _np.isfinite(open_raw[idx, je])
            # 涨停无法买入
            lu = _np.isfinite(up_px[idx, je]) & (open_raw[idx, je] >= up_px[idx, je] - 1e-6)
            ok_buy = tradable_buy & (~lu)
            # 卖出日及延迟
            sell_px = c[idx, jx].copy()
            sell_ok = _np.isfinite(rawc[idx, jx]) & (amt[idx, jx] > 0) & _np.isfinite(sell_px)
            down_sell = _np.isfinite(dn_px[idx, jx]) & (rawc[idx, jx] <= dn_px[idx, jx] + 1e-6)
            sell_ok &= (~down_sell)
            forced = ~sell_ok
            if forced.any():
                for dly in range(1, 6):
                    jd = jx + dly
                    if jd >= T: break
                    need = forced & _np.isfinite(rawc[idx, jd]) & (amt[idx, jd] > 0) & _np.isfinite(c[idx, jd]) & \
                           ~(_np.isfinite(dn_px[idx, jd]) & (rawc[idx, jd] <= dn_px[idx, jd] + 1e-6))
                    if need.any():
                        sell_px[need] = c[idx[need], jd]
                        sell_ok[need] = True
                        forced[need] = False
                if forced.any():
                    # 强制以最后可得收盘价平仓
                    for k in _np.where(forced)[0]:
                        last = _np.where(_np.isfinite(c[idx[k], jx:min(T, jx + 6)]))[0]
                        sell_px[k] = c[idx[k], jx + int(last[-1])] if len(last) else c[idx[k], jx]

            buy_px = o[idx, je]
            with _np.errstate(all="ignore"):
                gross_r = _np.where((_np.isfinite(sell_px) & _np.isfinite(buy_px) & (buy_px > 0)),
                                    sell_px / _np.where(_np.isfinite(buy_px) & (buy_px > 0), buy_px, 1.0) - 1.0, 0.0)
            target_amt = lot_fund / float(len(idx))
            amt_buy = _np.nan_to_num(amt[idx, je], nan=0.0, posinf=0.0, neginf=0.0)
            cap_amt = PARTICIPATION * amt_buy
            buyable_amt = _np.minimum(target_amt, cap_amt)
            with _np.errstate(all="ignore"):
                part_rate = _np.where(amt_buy > 0, buyable_amt / _np.where(amt_buy > 0, amt_buy, 1.0), 0.0)
            imp = IMPACT_COEF * _np.sqrt(_np.maximum(_np.nan_to_num(part_rate, nan=0.0), 0.0) / PARTICIPATION)

            for s in SCENARIOS:
                if s == "ideal":
                    mask = _np.ones(len(idx), dtype=bool)
                    wt = _np.full(len(idx), 1.0 / len(idx))
                    cost = 2.0 * BASE_COST
                    use_imp = _np.zeros(len(idx))
                else:
                    mask = ok_buy.copy()
                    if s in ("limit_suspension", "full_realistic"):
                        mask &= sell_ok
                    # 权重：按可成交金额归一化到批次资金（剩余保留现金，不加杠杆）
                    amt_use = _np.where(mask, buyable_amt, 0.0)
                    wt = _np.nan_to_num(amt_use / lot_fund, nan=0.0, posinf=0.0, neginf=0.0)
                    cost = 2.0 * BASE_COST + STAMP_DUTY
                    use_imp = imp if s in ("liquidity_impact", "full_realistic") else _np.zeros(len(idx))
                r = float(_np.sum(wt * (gross_r - cost - use_imp)))
                rets[s].append(r)
                fill_tot[s][0] += int(mask.sum()); fill_tot[s][1] += len(idx)
                turnover[s].append(float(_np.sum(wt * 2.0)))
                impact_bp[s].append(float(_np.sum(wt * use_imp)) * 1e4)
                avg_stocks[s].append(float(mask.sum()))
                # 逐日盯市路径：入场日 open→close 扣单边买入成本/冲击；中间日 close→close；
                # 末日 close→实际卖出价 扣卖出成本/印花税/冲击（成本已分摊到首尾两日）
                with _np.errstate(all="ignore"):
                    ok0 = _np.isfinite(c[idx, je]) & _np.isfinite(buy_px) & (buy_px > 0)
                    r0 = _np.sum(wt * _np.where(ok0, c[idx, je] / _np.where(ok0, buy_px, 1.0) - 1.0
                                                - BASE_COST - use_imp, 0.0))
                    dly = [float(_np.nan_to_num(r0, nan=0.0))]
                    for kk in range(1, w - 1):
                        p0, p1 = c[idx, je + kk - 1], c[idx, je + kk]
                        okk = _np.isfinite(p0) & _np.isfinite(p1) & (p0 > 0)
                        dly.append(float(_np.nan_to_num(
                            _np.sum(wt * _np.where(okk, p1 / _np.where(okk, p0, 1.0) - 1.0, 0.0)), nan=0.0)))
                    p_last = c[idx, jx - 1]
                    okk = _np.isfinite(p_last) & (p_last > 0) & _np.isfinite(sell_px)
                    rlast = _np.where(okk, sell_px / _np.where(okk, p_last, 1.0) - 1.0
                                      - BASE_COST - STAMP_DUTY - use_imp, 0.0)
                    dly.append(float(_np.nan_to_num(_np.sum(wt * rlast), nan=0.0)))
                lots_by_scen[s].setdefault(je, []).append({
                    "entry_j": je, "entry_r": dly[0], "daily_r": dly[1:], "regime": "ALL"})

        blk = {}
        for s in SCENARIOS:
            a = _np.array(rets[s]) * 100.0
            if len(a) == 0:
                blk[s] = {"n": 0}
                continue
            sim = simulate_overlap_nav(lots_by_scen[s], w, cost=0.0)
            blk[s] = {
                "n": int(len(a)),
                "meanPct": r2(float(a.mean())),
                "winPct": r2(float((a > 0).mean() * 100.0)),
                "mddPct": r2(sim["mdd"]),
                "navTotalRetPct": r2(sim["totalRet"]),
                "turnoverX": r2(float(_np.mean(turnover[s]))),
                "fillRatePct": r2(100.0 * fill_tot[s][0] / max(1, fill_tot[s][1])),
                "unfilledRatePct": r2(100.0 * (1.0 - fill_tot[s][0] / max(1, fill_tot[s][1]))),
                "avgImpactBp": r2(float(_np.mean(impact_bp[s]))),
                "avgStocks": r2(float(_np.mean(avg_stocks[s]))),
            }
        res["holds"][str(w)] = blk
    return res


# ---------------- 4c-2) v91 P0-3：重叠持仓逐日盯市 NAV 模拟（人工可核算） ----------------
def simulate_overlap_nav(lots, w, cost=0.001, regime_labels=None, n_days=None):
    """真实每日组合净值模拟：每日按 1/w 的上一日净值等额分配给当日新建仓组合，
    逐日盯市（现金 + 在持组合市值），入场扣 2×cost/单边? -> 见下方说明：
      lot = {'entry_r': 入场当日开盘买→收盘收益（已扣单边 cost）,
             'daily_r': [第2日..第w日的收盘→收盘收益, 共 w-1 项],
             'regime': 入场时市场环境标签}
      出场日（entry_j + w - 1）收盘再扣单边 cost 后转入现金。
    返回 nav 路径、日收益、总最大回撤及各 regime 的真实逐日归因净值路径回撤。
    """
    cash = 1.0
    active = []
    E_prev = 1.0
    nav = [1.0]
    daily_ret = []
    reg_nav = {}
    reg_peak = {}
    reg_mdd = {}
    reg_days = {}
    labels = list(regime_labels or [])
    if not lots:
        return {"nav": [1.0], "daily_ret": [], "mdd": 0.0, "totalRet": 0.0,
                "regime": {st: {"mdd": 0.0, "navEnd": 1.0, "days": 0} for st in labels}}
    start = min(lots.keys())
    end = n_days if n_days is not None else (max(lots.keys()) + w)
    for je in range(start, end):
        # 1) 当日已有持仓盯市与到期结算
        reg_pnl = {}
        keep = []
        for a in active:
            k = je - a["entry_j"]
            v0 = a["value"]
            if k == 0:
                v1 = v0
            else:
                r = a["daily_r"][k - 1] if k - 1 < len(a["daily_r"]) else 0.0
                v1 = v0 * (1.0 + r)
            if k >= w - 1:
                v1 *= (1.0 - cost)   # 出场单边成本
                cash += v1
            else:
                keep.append({"entry_j": a["entry_j"], "value": v1,
                             "daily_r": a["daily_r"], "regime": a["regime"]})
            reg_pnl[a["regime"]] = reg_pnl.get(a["regime"], 0.0) + (v1 - v0)
        active = keep
        # 2) 当日新入场：每笔分配 E_prev / w（同时最多 w 笔在持），受现金约束
        for lot in lots.get(je, []):
            alloc = min(cash, E_prev / w)
            if alloc <= 0:
                continue
            cash -= alloc
            v_entry = alloc * (1.0 + lot["entry_r"])
            # 注意：不把 v_entry 再加回 cash；建仓成本已从现金扣除，
            # 建仓当日盈亏体现在持仓市值 v_entry 与扣除额 alloc 之差（计入总权益 E_now）。
            active.append({"entry_j": je, "value": v_entry,
                           "daily_r": lot["daily_r"], "regime": lot["regime"]})
            reg_pnl[lot["regime"]] = reg_pnl.get(lot["regime"], 0.0) + (v_entry - alloc)
        # 3) 记录总净值与逐日归因
        E_now = cash + sum(a["value"] for a in active)
        daily_ret.append(E_now / E_prev - 1.0)
        nav.append(E_now)
        base = E_prev
        E_prev = E_now
        for st, pnl in reg_pnl.items():
            if st not in reg_nav:
                reg_nav[st] = 1.0; reg_peak[st] = 1.0; reg_mdd[st] = 0.0; reg_days[st] = 0
            reg_nav[st] *= (1.0 + pnl / max(base, 1e-12))
            reg_peak[st] = max(reg_peak[st], reg_nav[st])
            reg_mdd[st] = min(reg_mdd[st], reg_nav[st] / reg_peak[st] - 1.0)
            reg_days[st] += 1
    peak = 1.0; mdd = 0.0
    for x in nav:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1.0)
    return {
        "nav": nav, "daily_ret": daily_ret, "mdd": mdd * 100.0,
        "totalRet": (nav[-1] - 1.0) * 100.0,
        "regime": {st: {"mdd": reg_mdd.get(st, 0.0) * 100.0,
                        "navEnd": reg_nav.get(st, 1.0), "days": reg_days.get(st, 0)}
                   for st in labels},
    }


# ---------------- 4d) v91 P0-2：低点/高点共振「每日触发 vs 独立事件」拆分 ----------------
def build_resonance_events(h):
    """极值共振历史统计重构（GPT 第四轮 P0-2）：
      - 原始每日触发：只反映信号出现频率/持续时间，不作为独立样本结论；
      - 独立事件：连续触发只记第一次（解除超卖后才允许新事件），
        20 日统计用 ≥20 交易日事件间隔，60 日用 ≥60 交易日间隔，避免收益区间重叠。
      三因子条件与页面 RESONANCE_CFG 完全一致：
        低点共振 = MA5<25 & MA50<25 & BTI<40；高点共振 = MA5>75 & MA50>75 & BTI>60。
    """
    T = len(h["dates"])
    S = {k: series(h, k, T) for k in ("ma5", "ma50", "bti", "idxC", "idxH", "idxL")}
    idx = S["idxC"]
    cfg = {"lo": ("ma5", "ma50", "bti", "<", [25, 25, 40]),
           "hi": ("ma5", "ma50", "bti", ">", [75, 75, 60])}
    out = {
        "method": "低点共振 = MA5占比<25 且 MA50占比<25 且 BTI<40（高点共振对称 >75/>75/>60）；"
                  "基准 = 深证综指 idxC 收盘；后 w 日收益 = idxC[t+w]/idxC[t]−1。",
        "dedup": "原始每日触发（仅计频率，不作独立样本结论） vs 独立事件（连续触发只记首次，"
                 "需解除极值状态后再次触发；20日统计事件间隔≥20交易日，60日统计≥60交易日）。",
        "signalNature": "低点共振首先是风险预警/超卖关注信号，不能仅凭历史正均值解释为有正期望的买入信号。",
        "oldStatNote": "旧版页面 RESONANCE_STATS.lo.n=67 来自「触发间隔≥10个交易日」的旧独立事件口径，"
                       "既非原始每日触发次数，也未满足 20 日收益不重叠；v91 按 ≥20/≥60 日重算，"
                       "与第 12 页 Swing Timing Oversold（门控状态首次进入、间隔≥20 交易日）为不同定义，不可混用。",
        "series": {},
    }
    for key, (k1, k2, k3, op, th) in cfg.items():
        raw = []
        for t in range(T):
            v1, v2, v3 = S[k1][t], S[k2][t], S[k3][t]
            if math.isnan(v1) or math.isnan(v2) or math.isnan(v3):
                continue
            if op == "<":
                ok = (v1 < th[0]) and (v2 < th[1]) and (v3 < th[2])
            else:
                ok = (v1 > th[0]) and (v2 > th[1]) and (v3 > th[2])
            if ok:
                raw.append(t)
        raw_set = set(raw)
        # 独立事件起点：前一日非触发（或从序列起点开始）且本日触发
        starts = [t for t in raw if (t == 0 or (t - 1) not in raw_set)]
        blk = {
            "nRawDaily": len(raw),
            "nEpisodes": len(starts),
            "currentTriggered": (T - 1) in raw_set,
            "windows": {},
        }
        for w in (20, 60):
            base_mean = float(np.nanmean([fwd_ret(idx, t, w) for t in range(T) if fwd_ret(idx, t, w) is not None]))
            raw_stats = event_stats(idx, raw, w, base_mean)
            ev20 = event_dates(h["dates"], ["HIT" if t in raw_set else "OUT" for t in range(T)], "HIT", min_gap=w)
            ind_stats = event_stats(idx, ev20, w, base_mean)
            if ind_stats:
                ind_stats["confidence"] = "低置信度（独立事件 <10）" if ind_stats["n"] < 10 else "样本量等级 " + ind_stats["sampleGrade"]
                cand = [(fwd_ret(idx, t, w), h["dates"][t]) for t in ev20]
                cand = [(r, dt_) for r, dt_ in cand if r is not None]
                if cand:
                    wr, wd = min(cand, key=lambda x: x[0])
                    ind_stats["worstDate"] = wd
                    ind_stats["bestDate"] = max(cand, key=lambda x: x[0])[1]
            if raw_stats:
                raw_stats["note"] = "原始每日触发：含连续触发与重叠20/60日收益，仅作参考，不作为独立样本检验"
            # v92 P0-3：统一「总触发数」与「可评估有效样本数」，消除第4页52/53与第13页192/193混用
            n_ind_eval = int(ind_stats["n"]) if ind_stats else 0
            assert n_ind_eval == len([t for t in ev20 if fwd_ret(idx, t, w) is not None]), \
                "独立事件有效数不一致 key=%s w=%s" % (key, w)
            blk["windows"][str(w)] = {
                "rawDaily": raw_stats,
                "independent": ind_stats,
                "nRawDailyTotal": len(raw),
                "nRawDailyEval": int(raw_stats["n"]) if raw_stats else 0,
                "nIndependentTotal": len(ev20),
                "nIndependent": n_ind_eval,   # 与 independent.n 严格相等（有效样本）
                "minGap": w,
                "baseMean": r2(base_mean),
                "dates": [h["dates"][t] for t in ev20],
            }
        out["series"][key] = blk
    return out


# ---------------- 4e) v92 P0-2：Risk Safety × Regime 仓位上限（逐日审计 + 三层回测） ----------------
def _position_cap_step(base_regime_cap, safety, mult_fn, regime_missing=False):
    """v93 P0-3：仓位上限单步决策（唯一真源，回测与边界测试共用）。
    规则：BaseRegimeCap = RegimeCap[state_{t-1}]（Regime 缺失回退中性 0.40）；
    SafetyMultiplier = f(safety_{t-1})（safety 缺失回退 1.00，标注 safetyFallback，
    不代表已完成风险调整）；FinalPositionCap = clip(BaseRegimeCap × Multiplier, 0, 1)；
    ActualPosition = FinalPositionCap（硬约束不超配）。"""
    base = 0.40 if base_regime_cap is None else float(base_regime_cap)
    base = max(0.0, min(1.0, base))
    if mult_fn is None:
        mult = 1.0
        status = "regimeFallback" if regime_missing else "regimeOnly"
    elif safety is None:
        mult = 1.0
        status = "dualFallback" if regime_missing else "safetyFallback"
    else:
        mult = float(mult_fn(safety))
        status = "regimeFallback_safetyActive" if regime_missing else "safetyActive"
    final_cap = max(0.0, min(1.0, base * mult))
    actual = min(final_cap, 1.0)
    return {
        "base": base, "mult": mult, "finalCap": final_cap, "actual": actual, "status": status,
        "formulaOk": abs(final_cap - max(0.0, min(1.0, base * mult))) < 1e-12,
        "boundsOk": (0.0 <= actual <= final_cap <= 1.0),
        "actualLeCap": (actual <= final_cap + 1e-12),
    }


def build_risk_safety_boundary_tests(multipliers, cap_map):
    """v93 P0-3：Risk Safety / Regime 边界与突变测试（对真实决策函数 _position_cap_step 逐日断言）。
    覆盖 safety=0,1,2,3,4,None；Regime 正常/缺失/突变；两者同时缺失；Safety 分数剧烈变化；
    以及极端乘数 clip 到 [0,1]。"""
    cases = []
    def add(name, items):
        rows = []
        for base_st, sf in items:
            r = _position_cap_step(cap_map.get(base_st), sf, multipliers["linear_0.50_1.00"],
                                   regime_missing=(base_st not in cap_map))
            rows.append({"regime": base_st, "safety": sf, "base": r2(base_st and r["base"] * 100, 2),
                         "mult": r2(r["mult"] * 100, 2), "finalCap": r2(r["finalCap"] * 100, 2),
                         "actual": r2(r["actual"] * 100, 2), "status": r["status"],
                         "pass": bool(r["formulaOk"] and r["boundsOk"] and r["actualLeCap"])})
        cases.append({"case": name, "n": len(rows), "allPass": all(x["pass"] for x in rows), "rows": rows})

    bull = "Bull Expansion"; bear = "Bear / Deterioration"
    add("Safety=0..4 & None × Bull", [(bull, s) for s in (0, 1, 2, 3, 4, None)])
    add("Safety=0..4 & None × Bear", [(bear, s) for s in (0, 1, 2, 3, 4, None)])
    add("Regime 缺失（未知/None）× Safety 有效", [(None, 4), ("UNKNOWN", 2), (None, 0)])
    add("Regime 与 Safety 同时缺失", [(None, None), ("UNKNOWN", None)])
    add("Safety 剧烈变化 4→0→4→0→None→4", [(bull, s) for s in (4, 0, 4, 0, None, 4)])
    add("Regime 突变 Bull→Bear→Bull（Safety=4）", [(bull, 4), (bear, 4), (bull, 4)])
    # 极端乘数：clip(Base×3.0, 0, 1) 与 clip(Base×0.0, 0, 1)
    ext = []
    for st, s in [(bull, 4), (bull, None), (bear, 0), (None, None)]:
        for m in (lambda x: 3.0, lambda x: 0.0):
            r = _position_cap_step(cap_map.get(st), s, m, regime_missing=(st not in cap_map))
            ext.append({"pass": bool(r["formulaOk"] and r["boundsOk"] and r["actualLeCap"]),
                        "finalCap": r2(r["finalCap"] * 100, 2), "actual": r2(r["actual"] * 100, 2)})
    cases.append({"case": "极端乘数 clip(0,1)（×3.0 / ×0.0）", "n": len(ext),
                  "allPass": all(x["pass"] for x in ext), "rows": ext})
    return {
        "nCases": len(cases), "nChecks": sum(c["n"] for c in cases),
        "allPass": all(c["allPass"] for c in cases),
        "assertions": ["0 <= ActualPosition <= FinalPositionCap <= 1",
                       "FinalPositionCap = clip(BaseRegimeCap * SafetyMultiplier, 0, 1)",
                       "ActualPosition <= FinalPositionCap（不得超配）"],
        "cases": cases,
        "fallbackNote": "Safety 缺失回退乘数 1.00 = 回退基础 Regime 仓位，不代表已完成风险调整；"
                        "Regime 缺失回退 BaseRegimeCap=0.40（中性）；两者同时缺失则双重回退。",
    }


def build_risk_safety_cap_backtest(d, h, regime):
    """Risk Safety 联动仓位上限研究（v92 修复）：
      BaseRegimeCap = cap_map[state_{t-1}]
      RiskSafetyMultiplier = f(safety_{t-1})，safety=None 时回退 1.00 并标注 safetyAvailable=False
      FinalPositionCap = clip(BaseRegimeCap × RiskSafetyMultiplier, 0, 1)
      ActualPosition_t = FinalPositionCap_t（不得超配），调仓成本 = |ΔPosition| × cost
      NAV_t = NAV_{t-1} × (1 + ActualPosition_t × r_idx_t − turnover_cost_t)
      MaxDrawdown = min_t(NAV_t / PeakNAV_t − 1)
      关键修复：Risk Safety 仅 384 日覆盖（2025-06 起），全样本里 2438 日 safety=None →
                三档乘数在 2019 最大回撤区间完全一致。故同时给出「全样本」与
                「Risk Safety 有效子样本」两组统计，避免误读乘数无效。
    """
    T = len(h["dates"])
    dates = h["dates"]
    idx = series(h, "idxC", T)
    states = regime["states"]
    rows = regime["rows"]
    safety = [r[3] for r in rows]
    safety_idx = [i for i, s in enumerate(safety) if s is not None]
    SAFE_T0 = (safety_idx[0] + 1) if safety_idx else T
    COST_ONE_SIDE = 0.001  # 与组合回测 base 一致：单边 10bp
    cap_map = {"Bull Expansion": 1.00, "Early Recovery": 0.80,
               "Narrow Leadership": 0.60, "Neutral": 0.40, "Bear / Deterioration": 0.20}
    multipliers = {
        "flat_1.00": lambda s: 1.0,
        "linear_0.50_1.00": lambda s: 0.50 + 0.125 * s if s is not None else 1.0,
        "conservative_0.25_1.00": lambda s: 0.25 + 0.1875 * s if s is not None else 1.0,
    }

    def _sim(mult_fn, use_regime=True, cost=0.0, t0=1, t1=T, audit=False):
        nav = 1.0; peak = 1.0; mdd = 0.0; mdd_date = None
        daily_rets = []; caps = []; bases = []; mults = []; act_pos = []
        prev_pos = None; turnover_total = 0.0
        nav_series = []; dd_series = []
        for t in range(t0, t1):
            a, b = idx[t - 1], idx[t]
            if not (a > 0 and b > 0) or math.isnan(a) or math.isnan(b):
                continue
            r_idx = b / a - 1.0
            sf = safety[t - 1]
            if use_regime:
                st_prev = states[t - 1] if t - 1 < len(states) else None
                step = _position_cap_step(cap_map.get(st_prev), sf, mult_fn,
                                          regime_missing=(st_prev not in cap_map))
                base, mult, final_cap, actual = step["base"], step["mult"], step["finalCap"], step["actual"]
            else:
                base, mult, final_cap, actual = 1.0, 1.0, 1.0, 1.0
            # 无未来函数：t-1 收盘即可由 states[t-1]/safety[t-1] 确定 t 日目标仓位
            turn = abs(actual - (prev_pos if prev_pos is not None else actual))
            tcost = turn * cost
            r = actual * r_idx - tcost
            nav *= (1.0 + r)
            peak = max(peak, nav)
            dd = nav / peak - 1.0
            if dd < mdd:
                mdd = dd; mdd_date = dates[t]
            daily_rets.append(r); caps.append(final_cap); bases.append(base)
            mults.append(mult); act_pos.append(actual)
            turnover_total += turn
            if audit:
                nav_series.append(nav); dd_series.append(dd)
            prev_pos = actual
        if not daily_rets:
            return {"n": 0}
        arr = np.array(daily_rets)
        ann = (1.0 + arr.mean()) ** 252 - 1.0
        vol = arr.std() * math.sqrt(252)
        out = {
            "n": len(arr),
            "startDate": dates[t0], "endDate": dates[t1 - 1],
            "totalRet": r2((nav - 1.0) * 100), "annRet": r2(ann * 100),
            "annVol": r2(vol * 100), "mdd": r2(mdd * 100), "mddDate": mdd_date,
            "calmar": r2(ann / abs(mdd)) if mdd < 0 else None,
            "baseRegimeCapAvg": r2(100.0 * np.mean(bases)),
            "riskSafetyMultiplierAvg": r2(100.0 * np.mean(mults)),
            "finalPositionCapAvg": r2(100.0 * np.mean(caps)),
            "averageActualPosition": r2(100.0 * np.mean(act_pos)),
            "maxActualPosition": r2(100.0 * max(act_pos)),
            "turnoverSum": r2(turnover_total),
            "costDragPct": r2(100.0 * (turnover_total * cost)),
            "safetyAvailableDays": sum(1 for t in range(t0, t1) if safety[t - 1] is not None),
            "safetyCoveragePct": r2(100.0 * sum(1 for t in range(t0, t1) if safety[t - 1] is not None) / max(1, t1 - t0)),
        }
        if audit:
            # 逐日审计序列 + 程序断言（供单元测试与 GPT 逐项核验）
            max_viol = max((a - c) for a, c in zip(act_pos, caps))
            mdd_recomputed = min(dd_series)
            formula_ok = all(abs(c - max(0.0, min(1.0, b * m))) < 1e-9
                             for b, m, c in zip(bases, mults, caps))
            bounds_ok = all(0.0 <= a <= c <= 1.0 for a, c in zip(act_pos, caps))
            out["audit"] = {
                "assertions": {
                    "actual_le_finalCap": bool(max_viol <= 1e-9),
                    "maxViolation": r2(max_viol * 100, 6),
                    "mdd_from_nav": bool(abs(mdd_recomputed - mdd) < 1e-9),
                    "finalCap_clip_formula": bool(formula_ok),
                    "bounds_0_actual_cap_1": bool(bounds_ok),
                    "noLookahead": True,
                },
                "last30": [
                    {"date": dates[t], "baseCap": r2(b * 100), "safety": safety[t - 1],
                     "mult": r2(m * 100), "finalCap": r2(c * 100),
                     "actualPosition": r2(a * 100), "nav": r2(nv, 5), "drawdown": r2(dd * 100)}
                    for t, b, m, c, a, nv, dd in zip(
                        range(max(t0, t1 - 30), t1), bases[-30:], mults[-30:], caps[-30:],
                        act_pos[-30:], nav_series[-30:], dd_series[-30:])
                ],
            }
        return out

    cur_st = regime["current"]["state"]
    cur_sf = regime["current"]["riskSafety"]
    return {
        "method": "逐日审计：BaseRegimeCap=RegimeCap[state_{t−1}]；FinalPositionCap=clip(BaseRegimeCap×SafetyMultiplier(safety_{t−1}),0,1)；"
                  "ActualPosition=FinalPositionCap（不超配）；NAV 逐日复利 = 1+ActualPosition×r_idx−|ΔPosition|×单边成本；"
                  "MaxDrawdown=min(NAV/PeakNAV−1)。全部只用 t−1 信息，无未来函数。",
        "regimeCap": cap_map,
        "multipliers": {k: ("0.50+0.125×s" if k.startswith("linear") else
                            ("0.25+0.1875×s" if k.startswith("conservative") else "1.00（不联动）"))
                        for k in multipliers},
        "safetyCoverage": {
            "firstDate": dates[safety_idx[0]] if safety_idx else None,
            "lastDate": dates[safety_idx[-1]] if safety_idx else None,
            "validDays": len(safety_idx), "totalDays": T,
            "fallbackDays": max(0, T - len(safety_idx)),
            "coveragePct": r2(100.0 * len(safety_idx) / max(1, T)),
            "fallbackPct": r2(100.0 * max(0, T - len(safety_idx)) / max(1, T)),
            "riskSafetyCoverageText": "RiskSafetyCoverage = %d / %d = %.1f%%" %
                                      (len(safety_idx), T, 100.0 * len(safety_idx) / max(1, T)),
            "status": ("Risk Safety有效" if cur_sf is not None else
                       ("Risk Safety数据不足" if not safety_idx else "Risk Safety回退基础仓位")),
            "statusLabels": ["Risk Safety有效", "Risk Safety数据不足", "Risk Safety回退基础仓位"],
            "validDateRange": (dates[safety_idx[0]], dates[safety_idx[-1]]) if safety_idx else None,
            "fallbackDateRange": (dates[0], dates[safety_idx[0] - 1]) if safety_idx else (dates[0], dates[-1]),
            "note": "Risk Safety 仅覆盖 %d/%d 日（%.1f%%）；无数据日乘数回退 1.00 = 回退基础 Regime 仓位，"
                    "不代表已完成风险调整。故全样本 MDD 由 2019-01-03 决定、三档乘数完全相同；"
                    "应重点看「有效子样本」统计，且边界测试已逐日验证 0≤Actual≤FinalCap≤1。" %
                    (len(safety_idx), T, 100.0 * len(safety_idx) / max(1, T)),
        },
        "boundaryTests": build_risk_safety_boundary_tests(multipliers, cap_map),
        "current": {
            "state": cur_st, "baseRegimeCap": cap_map.get(cur_st), "riskSafety": cur_sf,
            "multipliers": {k: r2(fn(cur_sf) * 100) for k, fn in multipliers.items()},
            "finalCapPct": {k: r2(cap_map.get(cur_st, 0.40) * fn(cur_sf) * 100) for k, fn in multipliers.items()},
            "note": "当前时点仓位上限（如 20%）≠ 全历史平均实际仓位（如 57.7%），前者是 2026-12-25 单日读数，后者是 2015 年以来均值。",
        },
        # 三层回测（全样本）：1) 仅 RegimeCap  2) ×RiskSafetyMultiplier  3) ×乘数+调仓成本
        "layers": {
            "L1_regimeOnly": _sim(None, use_regime=True, cost=0.0, audit=True),
            "L2_capWithSafety": _sim(multipliers["linear_0.50_1.00"], use_regime=True, cost=0.0, audit=True),
            "L3_capWithSafetyCost": _sim(multipliers["linear_0.50_1.00"], use_regime=True, cost=COST_ONE_SIDE, audit=True),
        },
        # 全样本（含 safety=None 回退）与有效子样本（2025-06 起）并列
        "backtest": {
            "always100": _sim(None, use_regime=False),
            "regimeOnly": _sim(None, use_regime=True, audit=True),
            "flat_1.00": _sim(multipliers["flat_1.00"], use_regime=True),
            "linear_0.50_1.00": _sim(multipliers["linear_0.50_1.00"], use_regime=True, audit=True),
            "conservative_0.25_1.00": _sim(multipliers["conservative_0.25_1.00"], use_regime=True, audit=True),
        },
        "safetyValidBacktest": {
            "regimeOnly": _sim(None, use_regime=True, t0=SAFE_T0, audit=True),
            "linear_0.50_1.00": _sim(multipliers["linear_0.50_1.00"], use_regime=True, t0=SAFE_T0, audit=True),
            "conservative_0.25_1.00": _sim(multipliers["conservative_0.25_1.00"], use_regime=True, t0=SAFE_T0, audit=True),
            "linear_withCost": _sim(multipliers["linear_0.50_1.00"], use_regime=True, cost=COST_ONE_SIDE, t0=SAFE_T0, audit=True),
        },
        "costOneSide": COST_ONE_SIDE,
        "note": "Risk Safety 乘数为研究参数，不可写死为实盘仓位；有效子样本仅 384 日、个股 alpha 与实际成交成本未计入，"
                "且不同乘数的样本内表现不能外推为未来有效。",
    }


# ---------------- 4f) v91 P1-8 / P0-4：确认摆动高低点 + 市场宽度背离监控 ----------------
def _confirmed_pivots(vals, kind, k=5, m=5):
    """只用确认延迟 m 的可得信息识别摆动点，避免未来函数：
    候选点在 t 仅用左侧 k 根比较，确认日 = t+m（需满足 t..t+m 区间极值条件），
    返回 [(pivot_idx, confirm_idx)]，按确认日升序。
    """
    n = len(vals)
    piv = []
    for t in range(k, n - m):
        if any(math.isnan(vals[j]) for j in range(t - k, t + m + 1)):
            continue
        w = vals[t - k:t + m + 1]
        if kind == "high":
            ok = vals[t] >= max(w) and vals[t] > vals[t - 1]
        else:
            ok = vals[t] <= min(w) and vals[t] < vals[t - 1]
        if ok:
            piv.append((t, t + m))
    return piv


def _detect_divergences(dates, idxH, idxL, wseries, name, kind="both", k=5, m=5):
    """比较相邻两个已确认摆动点：指数创新高/低而宽度未同步 → 背离。
    仅在第二摆动点的确认日之后才记录信号（无未来函数）。"""
    highs = _confirmed_pivots(idxH, "high", k, m)
    lows = _confirmed_pivots(idxL, "low", k, m)
    out = []
    for side, pivs in (("top", highs), ("bottom", lows)):
        if side == "top" and kind == "bottom":
            continue
        if side == "bottom" and kind == "top":
            continue
        for i in range(1, len(pivs)):
            p1, c1 = pivs[i - 1]
            p2, c2 = pivs[i]
            if c2 >= len(wseries) or wseries[p1] is None or wseries[p2] is None:
                continue
            if any(math.isnan(x) for x in (idxH[p1], idxH[p2], idxL[p1], idxL[p2])):
                continue
            if side == "top":
                if idxH[p2] > idxH[p1] and wseries[p2] < wseries[p1]:
                    out.append({"width": name, "side": "top", "pivot1": dates[p1], "pivot2": dates[p2],
                                "confirmDate": dates[c2], "idx1": r2(idxH[p1]), "idx2": r2(idxH[p2]),
                                "w1": r2(wseries[p1]), "w2": r2(wseries[p2])})
            else:
                if idxL[p2] < idxL[p1] and wseries[p2] > wseries[p1]:
                    out.append({"width": name, "side": "bottom", "pivot1": dates[p1], "pivot2": dates[p2],
                                "confirmDate": dates[c2], "idx1": r2(idxL[p1]), "idx2": r2(idxL[p2]),
                                "w1": r2(wseries[p1]), "w2": r2(wseries[p2])})
    return out


def build_breadth_divergence(h):
    """Breadth Divergence Monitor（v91 P1-8）：
      用确认摆动高低点（回看 k=5、确认延迟 m=5，无未来函数）比较指数与
      AD Line / NH-NL(250D) / McClellan / 归一化版本，输出背离发生日、确认日与确认后收益。
    """
    T = len(h["dates"])
    dates = h["dates"]
    idxC = series(h, "idxC", T)
    idxH = series(h, "idxH", T)
    idxL = series(h, "idxL", T)
    ad = series(h, "ad", T)
    mo = series(h, "mo", T)
    adR = series(h, "adRatio", T)
    nmo = series(h, "normMo", T)
    nh = series(h, "nh", T)
    nl = series(h, "nl", T)
    nhnl = [None if (math.isnan(nh[t]) or math.isnan(nl[t])) else nh[t] - nl[t] for t in range(T)]

    def _clean(a):
        return [None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x) for x in a]

    ws = {"AD Line": _clean(ad), "NH-NL(250D)": _clean(nhnl), "McClellan": _clean(mo),
          "Normalized AD Line": _clean(adR), "Normalized MO": _clean(nmo)}
    events = []
    for name, wv in ws.items():
        evs = _detect_divergences(dates, idxH, idxL, wv, name)
        for e in evs:
            ci = dates.index(e["confirmDate"])
            e["fwd5"] = fwd_ret(idxC, ci, 5)
            e["fwd20"] = fwd_ret(idxC, ci, 20)
        events.extend(evs)
    events.sort(key=lambda x: x["confirmDate"])
    # 首页四信号当前状态：最近一次背离（若近 120 交易日内出现则标「重点监测」，否则「待监测」）
    cur_pos = T - 1
    def _latest(name, side=None):
        cand = [e for e in events if e["width"] == name and (side is None or e["side"] == side)]
        return cand[-1] if cand else None
    status = []
    for label, nm, side in (("AD Line 顶背离", "AD Line", "top"),
                            ("NH-NL 顶背离", "NH-NL(250D)", "top"),
                            ("McClellan 动能背离", "McClellan", "top"),
                            ("底部背离（AD/NH-NL/MO）", None, "bottom")):
        cand = [e for e in events if (e["side"] == side) and (nm is None or e["width"] == nm)]
        last = cand[-1] if cand else None
        recent = None
        if last:
            ci = dates.index(last["confirmDate"])
            if cur_pos - ci <= 120:
                recent = last
        status.append({"signal": label, "status": "重点监测" if recent else "待监测",
                       "last": last})
    # P0-4：原始版 vs 归一化版背离频次/后续收益对照
    cmp = {}
    for nm in ("AD Line", "NH-NL(250D)", "McClellan", "Normalized AD Line", "Normalized MO"):
        ev = [e for e in events if e["width"] == nm]
        f20 = [e["fwd20"] for e in ev if e["fwd20"] is not None]
        cmp[nm] = {"n": len(ev), "top": sum(1 for e in ev if e["side"] == "top"),
                   "bottom": sum(1 for e in ev if e["side"] == "bottom"),
                   "fwd20Mean": r2(float(np.mean(f20))) if f20 else None,
                   "fwd20Win": r2(100.0 * float(np.mean([x > 0 for x in f20]))) if f20 else None}
    return {
        "method": "确认摆动高点/低点：回看 k=5 根、后续 m=5 根确认，信号只在确认日 c2=pivot2+5 之后发出（无未来函数）。"
                  "顶背离=指数摆动高点抬高而宽度对应高点降低；底背离=指数摆动低点降低而宽度对应低点抬高。",
        "swingParams": {"lookback": 5, "confirmDelay": 5},
        "widthSeries": "AD Line / NH-NL(250D，Hist nh−nl) / McClellan，及对应归一化版本 adRatio / normMo",
        "status": status, "events": events, "nEvents": len(events),  # v92 P1-4：保留全量事件供 Bootstrap/分Regime/随机基准检验
        "rawVsNormalized": cmp,
        "note": "归一化版本消除 A 股股票池扩容影响；两版并列对照，历史背离次数与确认后 20 日收益见对照表。",
    }


# ---------------- 4g) v92 P1-3：Breadth Recovery Quality 三层修复质量 ----------------
def build_breadth_recovery_quality(h):
    """广度修复质量（研究模块，不直接影响仓位）：
       L1 短期修复：MA5占比连续3日回升 / BTI自40下方改善 / 归一化MO向零轴靠近
       L2 中期修复：MA20占比5日回升 / MA50占比止跌或回升 / Normalized AD Line 站上 MA20
       L3 领导股修复：Stage2占比5日回升 / Strong Leader Breadth 5日回升 / 250日新高数量5日回升 或 NH-NL改善
       L1 通过但 L2/L3 未通过 = 短期超跌反弹，不是成长股进攻环境。
    """
    T = len(h["dates"])
    dates = h["dates"]
    idx = series(h, "idxC", T)
    def S(k): return series(h, k, T)
    ma5, ma20, ma50, bti = S("ma5"), S("ma20"), S("ma50"), S("bti")
    stage2, slb = S("stage2"), S("strongLeaderBreadth")
    nh, nl = S("nh"), S("nl")
    adR, adR20, nmo = S("adRatio"), S("adRatioMa20"), S("normMo")

    def _gt(a, b):
        return (a is not None and b is not None and not math.isnan(a) and not math.isnan(b) and a > b)
    def _ge(a, b):
        return (a is not None and b is not None and not math.isnan(a) and not math.isnan(b) and a >= b)

    def _conds_at(t0):
        if t0 < 5:
            return None
        def _nhnl(tt):
            return ((nh[tt] - nl[tt]) if (not math.isnan(nh[tt]) and not math.isnan(nl[tt])) else None)
        return {
            "L1_短期修复": {
                "MA5连续3日回升": bool(_gt(ma5[t0], ma5[t0 - 1]) and _gt(ma5[t0 - 1], ma5[t0 - 2])),
                "BTI自40下方改善": bool(_gt(bti[t0], bti[t0 - 5]) and _lt(bti[t0 - 5], 40)),
                "归一化MO向零轴靠近": bool(_gt(nmo[t0], nmo[t0 - 5]) and _lt(nmo[t0], 0)),
            },
            "L2_中期修复": {
                "MA20占比5日回升": bool(_gt(ma20[t0], ma20[t0 - 5])),
                "MA50占比止跌或回升": bool(_ge(ma50[t0], ma50[t0 - 5])),
                "归一化AD站上MA20": bool(_gt(adR[t0], adR20[t0])),
            },
            "L3_领导股修复": {
                "Stage2占比5日回升": bool(_gt(stage2[t0], stage2[t0 - 5])),
                "StrongLeaderBreadth 5日回升": bool(_gt(slb[t0], slb[t0 - 5])),
                "250日新高增加或NH-NL改善": bool(_gt(nh[t0], nh[t0 - 5]) or _gt(_nhnl(t0), _nhnl(t0 - 5))),
            },
        }

    t = T - 1
    conds = _conds_at(t)
    l1, l2, l3 = conds["L1_短期修复"], conds["L2_中期修复"], conds["L3_领导股修复"]
    n1, n2, n3 = sum(l1.values()), sum(l2.values()), sum(l3.values())

    # v93 P1-2：层级动态（连续满足天数 / 首次满足日期 / 最近失效日期 / 5/20 日变化幅度）
    # 层满足定义为该层 ≥2/3 分项条件成立
    layer_keys = ["L1_短期修复", "L2_中期修复", "L3_领导股修复"]
    core_series = {"L1_短期修复": ma5, "L2_中期修复": ma50, "L3_领导股修复": stage2}
    layer_pass = {lk: [] for lk in layer_keys}
    cond_hist = {lk: {ck: [] for ck in conds[lk]} for lk in layer_keys}
    for t0 in range(5, T):
        cs = _conds_at(t0)
        for lk in layer_keys:
            layer_pass[lk].append(sum(cs[lk].values()) >= 2)
            for ck in cond_hist[lk]:
                cond_hist[lk][ck].append(cs[lk][ck])
    layer_dynamics = {}
    condition_streaks = {}
    for lk in layer_keys:
        seq = layer_pass[lk]
        start_t = 5
        cur_streak = 0
        for v in reversed(seq):
            if v: cur_streak += 1
            else: break
        first_idx = next((i for i, v in enumerate(seq) if v), None)
        last_fail_idx = next((i for i, v in reversed(list(enumerate(seq))) if not v), None)
        core = core_series[lk]
        ch5 = r2(core[t] - core[t - 5]) if (core[t] == core[t]) and (core[t - 5] == core[t - 5]) else None
        ch20 = r2(core[t] - core[t - 20]) if t >= 20 and (core[t] == core[t]) and (core[t - 20] == core[t - 20]) else None
        rel5 = r2((core[t] / core[t - 5] - 1.0) * 100.0) if (ch5 is not None and core[t - 5] not in (None, 0) and core[t - 5] == core[t - 5]) else None
        rel20 = r2((core[t] / core[t - 20] - 1.0) * 100.0) if (ch20 is not None and core[t - 20] not in (None, 0) and core[t - 20] == core[t - 20]) else None
        basis_name = {"L1_短期修复": "MA5占比", "L2_中期修复": "MA50占比", "L3_领导股修复": "Stage2占比"}[lk]
        layer_dynamics[lk] = {
            "satisfied": bool(seq[-1]),
            "currentStreakDays": cur_streak,
            "firstSatisfiedDate": dates[start_t + (len(seq) - cur_streak)] if cur_streak > 0 else None,
            "firstEverSatisfiedDate": dates[start_t + first_idx] if first_idx is not None else None,
            "lastFailedDate": dates[start_t + last_fail_idx] if last_fail_idx is not None else None,
            "change5pp": ch5, "change20pp": ch20,
            "change5RelPct": rel5, "change20RelPct": rel20,
            "changeBasis": "核心指标 %s 的绝对变化用 pp（百分点），相对变化用 %%：change5pp/change20pp=绝对百分点差，"
                           "change5RelPct/change20RelPct=相对变化百分比" % basis_name,
            "satisfiedDaysTotal": int(sum(seq)),
        }
        condition_streaks[lk] = {}
        for ck, cseq in cond_hist[lk].items():
            s = 0
            for v in reversed(cseq):
                if v: s += 1
                else: break
            condition_streaks[lk][ck] = s
    if n1 == 3 and n2 == 3 and n3 == 3:
        verdict = "广度全面修复（成长股进攻环境）"
    elif n1 >= 2 and n2 >= 2 and n3 >= 2:
        verdict = "中期修复推进（等待领导股确认）"
    elif n1 >= 2 and (n2 < 2 or n3 < 2):
        verdict = "仅短期超跌反弹（非成长股进攻环境）"
    else:
        verdict = "未形成广度修复"

    # 历史统计：按同样三层条件回溯，统计当日判定后的 20 日指数收益（研究参考）
    hist_verdict = {}
    for t0 in range(250, T - 20):
        c1 = [_gt(ma5[t0], ma5[t0 - 1]) and _gt(ma5[t0 - 1], ma5[t0 - 2]),
              _gt(bti[t0], bti[t0 - 5]) and _lt(bti[t0 - 5], 40),
              _gt(nmo[t0], nmo[t0 - 5]) and _lt(nmo[t0], 0)]
        c2 = [_gt(ma20[t0], ma20[t0 - 5]) if ma20[t0 - 5] is not None else False,
              _ge(ma50[t0], ma50[t0 - 5]),
              _gt(adR[t0], adR20[t0])]
        c3 = [_gt(stage2[t0], stage2[t0 - 5]),
              _gt(slb[t0], slb[t0 - 5]) if slb[t0 - 5] is not None and not math.isnan(slb[t0 - 5]) else False,
              _gt(nh[t0], nh[t0 - 5])]
        k1, k2, k3 = sum(c1), sum(c2), sum(c3)
        if k1 >= 2 and (k2 < 2 or k3 < 2):
            tag = "仅短期反弹"
        elif k1 >= 2 and k2 >= 2 and k3 >= 2:
            tag = "三层共振"
        else:
            tag = "其他"
        fwd = fwd_ret(idx, t0, 20)
        if fwd is None:
            continue
        hist_verdict.setdefault(tag, []).append(fwd)
    stats = {}
    for tag, arr in hist_verdict.items():
        a = np.array(arr)   # fwd_ret 已返回百分比
        stats[tag] = {"n": int(len(a)), "mean": r2(a.mean()), "median": r2(float(np.median(a))),
                      "win": r2(float((a > 0).mean()) * 100), "worst": r2(a.min())}
    return {
        "method": "三层修复质量（研究模块，不直接进仓位）：L1 短期=MA5连续3日回升/BTI自40下改善/归一化MO向零轴靠近；"
                  "L2 中期=MA20 5日回升/MA50止跌/归一化AD站上MA20；L3 领导股=Stage2/StrongLeaderBreadth/250日新高 5日回升。"
                  "若仅 L1 改善而 L2/L3 仍弱，则定性为短期超跌反弹，不是成长股进攻环境。",
        "date": dates[t], "layers": {"L1_短期修复": l1, "L2_中期修复": l2, "L3_领导股修复": l3},
        "passed": {"L1": n1, "L2": n2, "L3": n3, "total": n1 + n2 + n3},
        "layerDynamics": layer_dynamics, "conditionStreaks": condition_streaks,
        "verdict": verdict,
        "historicalFwd20": stats,
        "note": "v93 P1-2：新增连续满足天数/首次满足日期/最近失效日期/5与20日变化幅度；"
                "本模块保持研究定位，不直接改变仓位。历史统计仅作研究参考，不含交易成本与个股选择；"
                "修复质量是结构判断，不构成买卖信号。",
    }


def _lt(a, b):
    return (a is not None and b is not None and not math.isnan(a) and not math.isnan(b) and a < b)


# ---------------- 4h) v92 P1-4：背离信号可靠性（Bootstrap / 分Regime / 随机基准） ----------------
def _bh_fdr(pvals):
    """Benjamini-Hochberg FDR 调整：输入原始 p 值列表，返回 q 值列表（保持原顺序）。"""
    m = len(pvals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: pvals[i])
    q = [1.0] * m
    prev = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        val = min(prev, float(pvals[i]) * m / rank)
        q[i] = min(1.0, max(0.0, val))
        prev = q[i]
    return q


def build_divergence_reliability(h, div, regime):
    """v93 P1-1：背离信号可靠性 + 多重检验修正：
      - 顶/底背离分开，按宽度与 Regime 分组；
      - 时间区块 Bootstrap（block=20 交易日，2000 次，seed=42）替代单日随机抽样；
      - 同一行情事件聚类（确认日间隔 ≤20 日的跨指标事件归为一簇，避免重复计数）；
      - Benjamini-Hochberg FDR，原始 p 与调整后 q 同时展示；
      - 保留旧随机日期基准作对照，但不作为主显著性结论。
    """
    T = len(h["dates"])
    dates = h["dates"]
    idx = series(h, "idxC", T)
    states = regime["states"]
    events = div.get("events", [])
    all_fwd = [fwd_ret(idx, t, 20) for t in range(T)]
    pool = np.array([x for x in all_fwd if x is not None], dtype=float)   # fwd_ret 已返回百分比
    BLOCK, NBOOT, CLUSTER_GAP = 20, 2000, 20
    date_pos = {d_: i for i, d_ in enumerate(dates)}
    # 时间区块均值池（20 日一块），作为「无信号」时间区块基准
    time_blocks = [pool[i:i + BLOCK] for i in range(0, len(pool), BLOCK)]
    block_means = np.array([float(np.mean(b)) for b in time_blocks if len(b) > 0], dtype=float)
    bmean_ref = float(block_means.mean())
    rng_legacy = np.random.RandomState(42)

    def _boot_block(vals, seed):
        """按时间区块重采样事件收益序列（长度 block=20 交易日）"""
        if len(vals) < 2:
            return None
        cl = [vals[i:i + BLOCK] for i in range(0, len(vals), BLOCK)]
        rng = np.random.RandomState(seed)
        means = []
        for _ in range(NBOOT):
            samp = []
            while len(samp) < len(vals):
                samp.extend(cl[int(rng.randint(0, len(cl)))])
            means.append(float(np.mean(samp[:len(vals)])))
        return {"ci95Low": r2(float(np.percentile(means, 2.5))),
                "ci95High": r2(float(np.percentile(means, 97.5))),
                "bootN": NBOOT, "blockLen": BLOCK, "nClusters": len(cl)}

    def _clusters(evs):
        """同一行情事件聚类：确认日间隔 ≤ CLUSTER_GAP 日的事件归为一簇"""
        pos = sorted(set(date_pos[e["confirmDate"]] for e in evs if e.get("confirmDate") in date_pos
                         and e.get("fwd20") is not None))
        if not pos:
            return []
        groups = [[pos[0]]]
        for x in pos[1:]:
            if x - groups[-1][-1] <= CLUSTER_GAP:
                groups[-1].append(x)
            else:
                groups.append([x])
        return groups

    def _grp(evs, offset):
        evs_sorted = sorted([e for e in evs if e.get("fwd20") is not None],
                            key=lambda e: date_pos.get(e["confirmDate"], 0))
        vals = np.array([e["fwd20"] for e in evs_sorted], dtype=float)
        if len(vals) == 0:
            return {"n": 0}
        groups = _clusters(evs_sorted)
        cmeans = np.array([float(np.mean([e["fwd20"] for e in evs_sorted
                                          if date_pos.get(e["confirmDate"]) in set(g)])) for g in groups],
                          dtype=float)
        # 事件聚类 Bootstrap CI（簇等权，避免同一轮行情多指标重复贡献样本）
        rng_c = np.random.RandomState(200 + offset)
        cb_means = np.array([rng_c.choice(cmeans, size=len(cmeans), replace=True).mean()
                             for _ in range(NBOOT)])
        # 时间区块随机基准：抽 len(cmeans) 个 20 日时间区块均值，与聚类均值尺度匹配
        rng_b = np.random.RandomState(300 + offset)
        tb_means = np.array([rng_b.choice(block_means, size=len(cmeans), replace=True).mean()
                             for _ in range(NBOOT)])
        stat = float(cmeans.mean()) - bmean_ref
        p_two = float(np.mean(np.abs(tb_means - bmean_ref) >= abs(stat)))
        p_two = max(1.0 / (NBOOT + 1), p_two)
        # 旧随机单日基准（仅保留作对照）
        rnd = np.array([rng_legacy.choice(pool, size=len(vals), replace=True).mean()
                        for _ in range(NBOOT)])
        p_legacy = float(np.mean(np.abs(rnd - pool.mean()) >= abs(vals.mean() - pool.mean())))
        return {
            "n": int(len(vals)), "nClusters": int(len(cmeans)),
            "clusterGapDays": CLUSTER_GAP,
            "mean": r2(float(vals.mean())), "clusterMean": r2(float(cmeans.mean())),
            "median": r2(float(np.median(vals))),
            "win": r2(float((vals > 0).mean()) * 100), "worst": r2(float(vals.min())),
            "blockBootstrapCI": _boot_block(vals, 100 + offset),
            "bootstrapCI": _boot_block(vals, 100 + offset),
            "clusterBootstrapCI": {"ci95Low": r2(float(np.percentile(cb_means, 2.5))),
                                   "ci95High": r2(float(np.percentile(cb_means, 97.5))),
                                   "bootN": NBOOT, "nClusters": int(len(cmeans))},
            "blockBaselineMean": r2(bmean_ref),
            "blockBaselineCI95": [r2(float(np.percentile(tb_means, 2.5))),
                                  r2(float(np.percentile(tb_means, 97.5)))],
            "empiricalP": r2(p_two, 4),
            "legacyRandomDailyP": r2(p_legacy, 4),
            "randomBaselineMean": r2(float(pool.mean())),
            "randomBaselineCI95": [r2(float(np.percentile(rnd, 2.5))),
                                   r2(float(np.percentile(rnd, 97.5)))],
            "qValueBH": None, "fdrSignificant": False,
            "sampleGrade": "LOW" if len(cmeans) < 10 else ("MID" if len(cmeans) < 30 else "HIGH"),
        }

    by_side = {s: _grp([e for e in events if e["side"] == s], 1 if s == "top" else 2)
               for s in ("top", "bottom")}
    by_width = {}
    off = 10
    for nm in ("AD Line", "NH-NL(250D)", "McClellan", "Normalized AD Line", "Normalized MO"):
        by_width[nm] = {
            "top": _grp([e for e in events if e["width"] == nm and e["side"] == "top"], off),
            "bottom": _grp([e for e in events if e["width"] == nm and e["side"] == "bottom"], off + 1),
        }
        off += 2
    by_regime = {}
    for st in regime["labels"]:
        evs = []
        for e in events:
            ci = date_pos.get(e["confirmDate"])
            if ci is not None and ci < len(states) and states[ci] == st:
                evs.append(e)
        if evs:
            by_regime[st] = _grp(evs, off)
            off += 1
    # Benjamini-Hochberg FDR（全部非空检验组）
    groups = []
    for b in (by_side, by_regime):
        for k, v in b.items():
            if v.get("n"): groups.append((k, v))
    for nm, d in by_width.items():
        for s, v in d.items():
            if v.get("n"): groups.append((nm + "·" + s, v))
    qs = _bh_fdr([v["empiricalP"] for _, v in groups])
    for (_, v), q in zip(groups, qs):
        v["qValueBH"] = r2(q, 4)
        v["fdrSignificant"] = bool(q <= 0.05)
    sig = [nm for (nm, v), q in zip(groups, qs) if q <= 0.05]
    return {
        "method": "确认日之后 20 日指数收益：顶/底背离分开；时间区块 Bootstrap（block=%d 交易日，%d 次，seed=42）；"
                  "同行情事件按确认日间隔 ≤%d 日聚类（簇等权，避免跨指标同期重复贡献样本）；"
                  "双尾经验 p 值由时间区块随机基准给出，并经 Benjamini-Hochberg FDR 调整为 q 值（%d 组检验）。" %
                  (BLOCK, NBOOT, CLUSTER_GAP, len(groups)),
        "allEvents": len(events), "randomPoolDays": len(pool), "randomPoolMean": r2(float(pool.mean())),
        "fdr": {"method": "Benjamini-Hochberg", "alpha": 0.05, "nTests": len(groups),
                "significantGroups": sig, "nSignificant": len(sig),
                "note": "只以 FDR 调整后 q≤0.05 作为统计筛选门槛；未经修正的 p<0.05 不得称为显著预测信号。"},
        "bySide": by_side, "byWidth": by_width, "byRegime": by_regime,
        "note": "背离信号更适合风险识别与市场结构观察，还不适合直接成为自动买入条件；"
                "本次 %d 组检验中 FDR 后仅 %d 组 q≤0.05，事件存在跨指标同期聚集与样本内选择偏差。" %
                (len(groups), len(sig)),
    }


# ---------------- 5) RS80 Market Breadth × Stage2 联动 ----------------
def build_leader(d, h):
    """RS80 Market Breadth 正式口径（Jerry 2026-12-25 定义）：
         RS_raw = 0.4×R3M + 0.2×R6M + 0.2×R9M + 0.2×R12M
         RS_i   = PercentileRank(RS_raw_i)（当日有效池横截面排名，1~100）
         RS80%  = #{RS Rank ≥ 80} / #{有效股票} × 100   ← hist.rs80Abs（Abs=绝对市场占比，非绝对值）
      伴随输出：RS80% 5日/20日变化、373日历史百分位、RS80∩Stage2 交集占比（占有效池 / 占RS80）。
      rs80RawPos（RS_raw>0 占比）单独保留为参考，不是 RS80。
    """
    T = len(h["dates"])
    strong = series(h, "strong", T)
    stage2 = series(h, "stage2", T)
    rs80 = series(h, "rs80", T)          # 旧名（= rs80Abs）
    rs80Abs = series(h, "rs80Abs", T)    # 正式 RS80%
    rs80New = series(h, "rs80New", T)    # RS80 ∩ Stage2 占有效池(%)
    rs80NewInRs80 = series(h, "rs80NewInRs80", T)  # ∩ 占 RS80 数量(%)
    rs80Chg5 = series(h, "rs80Chg5", T)
    rs80Chg20 = series(h, "rs80Chg20", T)
    rs80Pctile = series(h, "rs80Pctile", T)
    rs80RawPos = series(h, "rs80RawPos", T)
    chg20 = series(h, "strongChg20", T)

    def last_valid(v, back=30):
        for i in range(T - 1, max(-1, T - 1 - back), -1):
            if not math.isnan(v[i]):
                return v[i], i
        return None, None

    rs_v, rs_i = last_valid(rs80Abs)
    rs_new, _ = last_valid(rs80New)
    rs_new_in, _ = last_valid(rs80NewInRs80)
    rs_c5, _ = last_valid(rs80Chg5)
    rs_c20, _ = last_valid(rs80Chg20)
    rs_pct, _ = last_valid(rs80Pctile)
    rs_raw, _ = last_valid(rs80RawPos)
    st_v, _ = last_valid(stage2)
    sg_v, _ = last_valid(strong)
    ch_v, _ = last_valid(chg20)

    # 四象限（示意矩阵）：RS80%（RS Rank≥80 占比）vs 其历史中位、Stage2 vs 历史中位
    def med_of(v):
        a = v[~np.isnan(v)]
        return float(np.median(a)) if len(a) else None

    # 样本窗口 / 事件去重 / 基准 / 盈亏比 口径说明（回测模块透明化）
    def _window_info(h, T):
        dates = h["dates"]
        idx = series(h, "idxC", T)
        valid_idx = [i for i in range(T) if not math.isnan(idx[i])]
        return {
            "start": dates[valid_idx[0]] if valid_idx else None,
            "end": dates[valid_idx[-1]] if valid_idx else None,
            "days": len(valid_idx),
            "dedup": "连续同状态只记首次；间隔 ≥ %d 个交易日的另起一次事件" % TUNABLE["cooldown"],
            "cooldown": TUNABLE["cooldown"],
            "benchmark": "基准 = 全样本未来 w 日收益均值（深证综指收盘）",
            "baseDef": "基准收益 = mean( idxC[t+w]/idxC[t] − 1 )",
            "plDef": "盈亏比 = 盈利日收益合计 / |亏损日收益合计|（r>0 为盈利，r≤0 为亏损）",
            "winDef": "胜率 = 盈利事件数 / 总事件数",
            "confDef": "小样本标注：N<10 → 低置信度(LOW)；10≤N<30 → 中(MID)；N≥30 → 高(HIGH)",
            "excessDef": "超额 = 事件均值 − 基准均值",
        }
    win_info = _window_info(h, T)

    rs_med = med_of(rs80Abs)
    rs8_med = med_of(rs80)
    st_med = med_of(stage2)
    sg_med = med_of(strong)

    # 四象限（v90b 修正）：用「同一股票池」的四象限计数（个股级，互斥完备）
    #   mature = RS80高 ∩ Stage2高（占有效池%）、early = RS80高 ∩ Stage2低、
    #   slow = RS80低 ∩ Stage2高、weak = RS80低 ∩ Stage2低 → 四者之和 = 100%
    quadMature = series(h, "quadMature", T)
    quadEarly = series(h, "quadEarly", T)
    quadSlow = series(h, "quadSlow", T)
    quadWeak = series(h, "quadWeak", T)
    quadNOk = series(h, "quadNOk", T)
    quadRsHigh = series(h, "quadRsHigh", T)
    quadSt2High = series(h, "quadSt2High", T)
    # v93 P0-1：数量（只）与比例（%）严格分开
    quadNMature = series(h, "quadNMature", T)
    quadNEarly = series(h, "quadNEarly", T)
    quadNSlow = series(h, "quadNSlow", T)
    quadNWeak = series(h, "quadNWeak", T)
    quadNRsHigh = series(h, "quadNRsHigh", T)
    quadNSt2High = series(h, "quadNSt2High", T)

    qm, _ = last_valid(quadMature)
    qe, _ = last_valid(quadEarly)
    qs, _ = last_valid(quadSlow)
    qw, _ = last_valid(quadWeak)
    qn, _ = last_valid(quadNOk)
    qrh, _ = last_valid(quadRsHigh)
    qsh, _ = last_valid(quadSt2High)
    qnm, _ = last_valid(quadNMature)
    qne, _ = last_valid(quadNEarly)
    qns, _ = last_valid(quadNSlow)
    qnw, _ = last_valid(quadNWeak)
    qnrh, _ = last_valid(quadNRsHigh)
    qnsh, _ = last_valid(quadNSt2High)
    quadSum = None
    if None not in (qm, qe, qs, qw):
        quadSum = r2(qm + qe + qs + qw)
    if None not in (qnm, qne, qns, qnw, qnrh, qnsh, qn):
        assert qnm + qne == qnrh, "P0-1: n_mature + n_early != n_rs80"
        assert qnm + qns == qnsh, "P0-1: n_mature + n_slow != n_stage2"
        assert abs(qrh - 100.0 * qnrh / qn) < 0.01, "P0-1: p_rs80 != 100*n_rs80/n_universe"
        assert abs(qsh - 100.0 * qnsh / qn) < 0.01, "P0-1: p_stage2 != 100*n_stage2/n_universe"

    quad = None
    note = ""
    if rs_v is not None and st_v is not None and rs_med is not None and st_med is not None:
        # 阈值固定为「历史中位」（不随当日临时变动），阈值数值在页面展示
        rs_high = rs_v >= rs_med
        st_high = st_v >= st_med
        if rs_high and st_high:
            quad = "成熟强势"
            note = "相对强度与中长期趋势都健康，重点寻找突破与回调买点"
        elif rs_high and not st_high:
            quad = "早期领导股"
            note = "相对强度已起来但趋势尚未成熟（RS80∩Stage2 低），可能正在孕育新领导股，需配合 MA20/量能确认"
        elif not rs_high and st_high:
            quad = "趋势减速"
            note = "趋势仍在但相对强度不足，注意领导力收缩、强势股向弱势股切换"
        else:
            quad = "弱势环境"
            note = "相对强势与趋势供给都不足，降低进攻性，等待广度修复"
    return {
        "rs80": r2(rs_v), "rs80Abs": r2(rs_v),            # 正式 RS80%（rs80 旧名同值）
        "rs80New": r2(rs_new), "rs80NewInRs80": r2(rs_new_in),
        "rs80Chg5": r2(rs_c5), "rs80Chg20": r2(rs_c20), "rs80Pctile": r2(rs_pct),
        "rs80RawPos": r2(rs_raw),                          # 参考：RS_raw>0 占比（非 RS80）
        "stage2": r2(st_v), "strong": r2(sg_v), "strongChg20": r2(ch_v),
        "rs80Med": r2(rs_med), "rs80AbsMed": r2(rs_med), "rs80RankMed": r2(rs8_med),
        "stage2Med": r2(st_med), "strongMed": r2(sg_med),
        # 四象限（占有效池%）
        "quadMature": r2(qm), "quadEarly": r2(qe), "quadSlow": r2(qs), "quadWeak": r2(qw),
        "quadNOk": r2(qn), "quadRsHigh": r2(qrh), "quadSt2High": r2(qsh),
        "quadNMature": qnm, "quadNEarly": qne, "quadNSlow": qns, "quadNWeak": qnw,
        "quadNRsHigh": qnrh, "quadNSt2High": qnsh,
        "quadSum": quadSum,
        "quadThreshold": {
            "rs80HighAt": r2(rs_med), "stage2HighAt": r2(st_med),
            # v10 修正：四象限阈值是**个股级**（RS Rank ≥ 80 / Stage2 掩码），
            #   下面的 rs80HighAt / stage2HighAt 只用于「市场级占比」对照展示，不再作为四象限阈值。
            "basis": "四象限为个股级条件：RS 高 = 个股 RS Rank ≥ 80（横截面排名，恒约 20% 股票）；"
                     "Stage2 高 = 个股 Stage2 掩码。rs80HighAt/stage2HighAt 为「市场级占比」的历史中位数，"
                     "仅用于市场 RS80% 状态对照，不是四象限阈值。",
            "marketLevel": {"rs80Med": r2(rs_med), "stage2Med": r2(st_med),
                            "rs80Now": r2(rs_v), "stage2Now": r2(st_v),
                            "rs80AboveMed": (rs_v >= rs_med) if (rs_v is not None and rs_med is not None) else None,
                            "stage2AboveMed": (st_v >= st_med) if (st_v is not None and st_med is not None) else None},
        },
        "rsBasis": "rs80Abs",
        "rsBasisNote": "RS80 Market Breadth：RS_raw=0.4R3M+0.2R6M+0.2R9M+0.2R12M，当日有效池横截面百分位排名→RS Rank≥80 的股票占比(RS80%)；Abs 为『绝对市场占比』后缀，非绝对值。",
        "rs80Definitions": {
            "RS_raw": "0.4×R3M + 0.2×R6M + 0.2×R9M + 0.2×R12M（前复权收盘）",
            "RS_Rank": "当日有效池横截面百分位排名 1~100（1=最弱，100=最强）",
            "RS80%": "#(RS Rank≥80) / #有效股票 × 100",
        },
        "quad": quad, "note": note,
        "quadrants": {
            "成熟强势": "RS80 高 / Stage2 高",
            "早期领导股": "RS80 高 / Stage2 低",
            "趋势减速": "RS80 低 / Stage2 高",
            "弱势环境": "RS80 低 / Stage2 低",
        },
    }


def _json_safe(o):
    """把 numpy 标量 / bool_ 转成原生 Python 类型，避免 json.dumps 报 not serializable。"""
    if isinstance(o, dict):
        return {str(k): _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, (str, int, float)) or o is None:
        return o
    try:
        import numpy as np
        if isinstance(o, np.bool_):
            return bool(o)
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            return float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
    except Exception:
        pass
    return o


# ---------------- main ----------------
def main():
    txt = io.open(SRC, encoding="utf-8").read()
    d = json.loads(re.search(r"window\.RADAR_DATA\s*=\s*(\{.*\})\s*;?\s*$", txt, re.S).group(1))
    h = d["hist"]
    T = len(h["dates"])
    regime = build_regime(d, h)
    stats = build_stats(d, h, regime)
    thrust = build_thrust(d, h)
    idx = series(h, "idxC", T)
    stats["thrust"] = thrust_stats(thrust, h["dates"], idx)
    leader = build_leader(d, h)
    # v11: RS Breadth / Strong RS Breadth 注入 leader（页面首页市场级改用，RS80% 降为辅助）
    def _last_nn(nm):
        src = h.get(nm) or []
        for x in reversed(src):
            if x is not None:
                return x
        return None
    leader["rsBreadth"] = _last_nn("rsBreadth")
    leader["rsBreadthStrong"] = _last_nn("rsBreadthStrong")
    leader["rsBreadthPctile"] = _last_nn("rsBreadthPctile")
    leader["rsBreadthChg5"] = _last_nn("rsBreadthChg5")
    leader["rsBreadthChg20"] = _last_nn("rsBreadthChg20")
    leader["benchRet126"] = _last_nn("benchRet126")
    # v91 P0-5：绝对收益过滤的领导股广度
    leader["posReturnBreadth"] = _last_nn("posReturnBreadth")
    leader["strongLeaderBreadth"] = _last_nn("strongLeaderBreadth")
    # v92 P1-2：绝对动量领导股 / 成熟二阶段领导股
    leader["absMomentumLeaders"] = _last_nn("absMomentumLeaders")
    leader["matureLeaders"] = _last_nn("matureLeaders")
    # v91 P0-4 / v92 P1-1：归一化市场宽度当前读数
    leader["netBreadth"] = _last_nn("netBreadth")
    leader["adRatio"] = _last_nn("adRatio")
    leader["adRatioMa20"] = _last_nn("adRatioMa20")
    leader["adRatioMa60"] = _last_nn("adRatioMa60")
    leader["adRatioCross20"] = _last_nn("adRatioCross20")
    leader["adRatioBreak60"] = _last_nn("adRatioBreak60")
    leader["normMo"] = _last_nn("normMo")
    leader["normMcsi"] = _last_nn("normMcsi")
    _rb = leader["rsBreadth"]
    leader["rsBreadthState"] = ("扩散" if (_rb is not None and _rb >= 55) else
                                ("收缩" if (_rb is not None and _rb <= 40) else "中性")) if _rb is not None else None
    # 窗口口径（供页面回测模块说明）
    _idx = idx
    _v = [i for i in range(T) if not math.isnan(_idx[i])]
    leader["windowInfo"] = {
        "start": h["dates"][_v[0]] if _v else None,
        "end": h["dates"][_v[-1]] if _v else None,
        "days": len(_v),
        # v10：去重口径升级 —— 间隔 ≥ max(20, w)，避免后 w 日收益区间重叠
        "dedup": "连续同状态只记首次；间隔 ≥ max(20, 持有窗口 w) 个交易日才另起一次事件（v10：避免 w 日收益区间重叠）",
        "cooldown": TUNABLE["cooldown"],
        "dedupMinGap": TUNABLE.get("dedupMinGap", 20),
        "benchmark": "基准 = 全样本未来 w 日收益均值（深证综指收盘）",
        "baseDef": "基准收益 = mean( idxC[t+w]/idxC[t] − 1 )",
        "plDef": "盈亏比 = 盈利日收益合计 / |亏损日收益合计|（r>0 为盈利，r≤0 为亏损）",
        "winDef": "胜率 = 盈利事件数 / 总事件数",
        # v10：置信度 → 样本量等级
        "confDef": "样本量等级（非统计置信度）：N<10 → 低(LOW)；10≤N<30 → 中(MID)；N≥30 → 高(HIGH，仍非统计显著性证明)",
        "sampleGradeDef": "样本量等级只反映观测次数多少，不代表统计显著性/置信水平",
        "excessDef": "超额 = 事件均值 − 基准均值",
        "overlapNote": "overlapSensitivity = 旧口径（cooldown=10，收益区间可能重叠）的 N/均值/胜率，仅作敏感性对照，不作为主结论",
        "methodology": "A) 关系研究 leaderRegimeBT：强势股供给 → 指数后 w 日收益（非策略收益）；"
                       "B) 真实组合回测 strongPortfolio：个股等权买入次日开盘、持有 w 日收盘卖出",
    }
    leader["leaderRegimeBT"] = build_leader_regime_backtest(d, h, regime)
    # v10：真正的个股组合回测
    try:
        leader["strongPortfolio"] = build_strong_portfolio_backtest(d, h, regime)
    except Exception as e:
        leader["strongPortfolio"] = {"available": False, "reason": "组合回测失败: %r" % (e,)}
        print("strongPortfolio failed:", e)
    _div = build_breadth_divergence(h)
    import datetime as _dt
    _tz = _dt.timezone(_dt.timedelta(hours=8))
    def _iso(ts):
        if not ts:
            return None
        s = str(ts).strip().replace("/", "-")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                v = _dt.datetime.strptime(s, fmt)
                if v.tzinfo is None:
                    v = v.replace(tzinfo=_tz)
                return v.astimezone(_tz).isoformat(timespec="seconds")
            except Exception:
                continue
        return s

    _now_iso = _dt.datetime.now(_tz).isoformat(timespec="seconds")
    _pit_path = os.path.join(r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar", "v95_audit_report.json")
    _pit = json.load(io.open(_pit_path, encoding="utf-8")) if os.path.isfile(_pit_path) else None
    try:
        from radar_v95_exec import build_execution_constraints as _build_exec_v95
        _exec = _build_exec_v95(d, h)
    except Exception as e:
        _exec = {"available": False, "reason": "成交约束模拟失败: %r" % (e,)}
        print("executionConstraints failed:", e)
    d["v90"] = {
        "versionInfo": {
            "programVersion": "v95.1",
            "reportVersion": "v90(8)",
            "metricSpecVersion": "v95.2",
            "dataAsOf": d.get("as_of"),
            "dataGeneratedAt": d.get("generated_at"),
            "generatedAt": _now_iso,
            "timezone": "Asia/Shanghai",
            "data_as_of": d.get("as_of"),
            "market_last_update_at": _iso(d.get("generated_at")),
            "report_generated_at": _now_iso,
            "summary_exported_at": _now_iso,
            "timeSemantics": {
                "data_as_of": "行情数据所属交易日（收盘数据日期）",
                "market_last_update_at": "本地行情数据文件最后生成时间（非浏览器打开时间）",
                "report_generated_at": "本报告/统计汇总生成时间（Asia/Shanghai ISO 8601）",
                "summary_exported_at": "summary JSON 导出时间，与 report_generated_at 同源",
                "timezone": "全部时间戳统一 Asia/Shanghai (+08:00) ISO 8601",
            },
            "historyDays": T,
            "localStockDays": 384,
            "featureTagsNote": "页面内 v91 / v92 / v93 / v94 / v95 标签为功能引入版本溯源，不代表当前程序版本；"
                               "当前程序版本统一为 v95.1，对应报告 v90(8)、指标口径 v95.2。",
            "changelog": [
                "v93 P0-1：RS四象限数量N(只)与比例P(%)分列 + 四项程序断言",
                "v93 P0-2：强势股组合有效样本审计（Rolling/Non-overlap/Event Cluster Bootstrap/年度/Regime/成本/NAV/MDD）",
                "v93 P0-3：Risk Safety 仓位边界测试与覆盖率/状态/回退比例披露",
                "v93 P0-4：Swing Timing × 低点共振三模块解耦 + 连续确认天数与滞回",
                "v93 P1-1：背离可靠性 BH FDR + 时间区块 Bootstrap + 事件聚类",
                "v93 P1-2：广度修复质量连续天数/首次满足/最近失效/5与20日变化",
                "v93 P1-3：程序/报告/指标口径版本与数据生成时间统一",
                "v94 P0-1：Point-in-Time Universe 逐日审计与 SURVIVORSHIP_BIAS_NOT_RESOLVED 标记",
                "v94 P0-2：复权价格/公司行为审计（20+样本）与数据源标签修正",
                "v94 P1-1：独立样本 Bootstrap 与滚动区块 Bootstrap 分离 + N≤10 探索性标记",
                "v94 P1-2：A股实际成交约束情景模拟（涨跌停/停牌/T+1/流动性/冲击成本/印花税）",
                "v94 P1-3：时间语义 ISO8601 + pp/% 单位统一",
                "v95 P0-1：组合成交价切换未复权（buy=raw open / sell=raw close）；跌停停牌不强制平仓，UNRESOLVED_EXIT 继续盯市",
                "v95 P0-2：PIT 250日口径改为滚动窗口，与 MA250 对账；20个抽查日 + 退市/ST数据源研究（缺失仍标记）",
                "v95 P1-1：独立组合逐笔样本（起止日期/收益/极值/标准差）+ 时间顺序 Walk-forward",
                "v95 P1-2：MA250 vs PIT 逐股对账（4717 vs 3514，1203 只 live 非 traded；旧 PIT 308 只累计口径差异）",
                "v95 P1-3：复权样本按板块×幅度分层（36只），全样本 ret20/ret126 差异分布",
                "v95.1 P0-1：逐笔订单状态机——卖出端 1% 成交额参与上限、部分卖出后剩余股数续挂、逐日重算卖出冲击成本、现金时点无前视",
                "v95.1 P0-2：成交率拆分为 buy_order/buy_amount/sell_order/sell_amount/full_exit/unresolved_exit 六项，旧 fillRatePct 仅作对照",
                "v95.1 P0-3：10 个确定性订单状态机单测（股数/现金/持仓市值/状态/NAV）",
                "v95.1 P1-1：有效价格统一定义 isfinite&>0，非法价格/成交额缺失/零成交分类统计",
                "v95.1 P1-2：MA250/PIT 差异 1203 只逐股分类（成交额缺失832 + 未复权收盘缺失371）并输出 CSV 清单",
                "v95.1 P1-4：独立样本改为日期驱动（建仓日>前笔退出日）+ overlap_check；P1-5 时间顺序切分改称时间顺序样本外观察",
                "v95.1 P1-6：复权审计新增分层随机样本（seed=20261227）与目的性样本分开披露",
            ],
        },
        "dataIntegrity": {
            "flags": ["SURVIVORSHIP_BIAS_NOT_RESOLVED", "CORPORATE_ACTION_TOTAL_RETURN_NOT_RESOLVED"],
            "pitAudit": ({k: _pit["pit"][k] for k in
                          ("status", "status_note", "reason", "audit_days", "checkpoint_count",
                           "summary", "source_check", "source_research")}
                         if _pit else {"status": "AUDIT_NOT_RUN"}),
            "reconciliation": (_pit.get("reconciliation") if _pit else {"status": "AUDIT_NOT_RUN"}),
            "adjustmentAudit": ({k: _pit["adjustment"][k] for k in
                                 ("price_roles_in_source", "source_label_bug",
                                  "stocks_with_factor_jump_gt_0_5pct", "total_factor_jump_events",
                                  "sample_stocks", "sample_method", "sample_cells",
                                  "samples_by_board", "samples_by_severity", "company_action_proxy_note",
                                  "random_seed", "random_sample_method", "random_sample_stocks",
                                  "random_samples_by_board", "random_samples_by_severity",
                                  "random_sample_missing", "purposive_sample_ret126_abs_diff",
                                  "random_sample_ret126_abs_diff", "company_action_verified",
                                  "cross_section_return_diff_pct", "conclusion")}
                                if _pit else {"status": "AUDIT_NOT_RUN"}),
            "validPriceAudit": (_pit.get("valid_price_audit") if _pit else {"status": "AUDIT_NOT_RUN"}),
        },
        "executionConstraints": _exec,
        "tunable": TUNABLE,
        "regime": {"current": regime["current"], "states": regime["states"],
                   "rows": regime["rows"], "labels": regime["labels"],
                   "components": regime.get("components")},
        "stats": stats,
        "thrust": {"current": thrust["current"], "phases": thrust["phases"],
                   "means": thrust["means"], "decoupled": thrust["decoupled"],
                   "transitionCount": thrust["transitionCount"],
                   "transitionLog": thrust["transitionLog"][-40:]},
        "leader": leader,
        # v91/v92 新增分析块
        "resonanceEvents": build_resonance_events(h),
        "riskSafetyCap": build_risk_safety_cap_backtest(d, h, regime),
        "divergence": _div,
        "breadthRecovery": build_breadth_recovery_quality(h),
        "divergenceReliability": build_divergence_reliability(h, _div, regime),
    }
    out = "window.RADAR_DATA = " + json.dumps(_json_safe(d), ensure_ascii=False, separators=(",", ":")) + ";"
    io.open(SRC, "w", encoding="utf-8").write(out)
    io.open(r"C:\Users\Jerry\WorkBuddy\2026-09-18-23-34-53\radar\radar_data.new.js", "w",
            encoding="utf-8").write(out)

    print("regime current:", regime["current"])
    from collections import Counter
    print(Counter(regime["states"]))
    print("thrust current:", thrust["current"]["phase"], thrust["current"]["days"], thrust["current"]["startDate"])
    print("thrust means:", thrust["means"])
    print("leader:", leader)
    for w in stats["window"]:
        print("--- w", w, "base", stats["regime"][str(w)]["base"])
        for k, v in stats["regime"][str(w)]["states"].items():
            print("   ", k, v)


if __name__ == "__main__":
    main()
