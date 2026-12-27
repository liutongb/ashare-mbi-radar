# -*- coding: utf-8 -*-
"""v95.3 A 股交易日历（历史权威日历 + 交易所公告节假日表；覆盖不足时 fail-closed）。

历史日期：直接读取本机通达信基准指数 sh000300.day（与生产行情同源）。
未来日期：周末 + 上交所/深交所公告的法定休市日（2027 年：上证函〔2026〕4229号，
2026-12-23 发布）。超出公告覆盖区间时抛 CalendarCoverageError，禁止用自然日推断。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import struct

TZ_CST = _dt.timezone(_dt.timedelta(hours=8))
DEFAULT_DAY_PATH = "C:/new_tdx_mock/vipdoc/sh/lday/sh000300.day"
HOLIDAY_TABLE_VERSION = "SSE-2027-上证函〔2026〕4229号 / SZSE-深证会〔2026〕492号"
CALENDAR_COVERAGE_END = "20271231"

# 2027 年沪深交易所公告休市日（含周末休市注明日；周末本身已按 weekday 排除）
_HOLIDAYS_2027 = [
    # 元旦 1/1-1/3
    "20270101", "20270102", "20270103",
    # 春节 2/5-2/13（另外 1/31、2/14 为周日周末休市）
    "20270205", "20270206", "20270207", "20270208", "20270209",
    "20270210", "20270211", "20270212", "20270213",
    # 清明 4/3-4/5
    "20270403", "20270404", "20270405",
    # 劳动节 5/1-5/5（另外 5/8 周六周末休市）
    "20270501", "20270502", "20270503", "20270504", "20270505",
    # 端午 6/9
    "20270609",
    # 中秋 9/15
    "20270915",
    # 国庆 10/1-10/7（另外 9/26 周日、10/9 周六周末休市）
    "20271001", "20271002", "20271003", "20271004",
    "20271005", "20271006", "20271007",
]
HOLIDAY_DATES = frozenset(_HOLIDAYS_2027)

# 默认收盘后采集闸门：16:17（非整点，等待数据源落地，不假设 15:00 立即完整）
DEFAULT_GATE_HHMM = "16:17"


class CalendarCoverageError(RuntimeError):
    """交易日历公告覆盖不足，禁止推断。"""


def now_cst(now=None):
    if now is None:
        return _dt.datetime.now(TZ_CST)
    if isinstance(now, str):
        s = now.strip().replace("Z", "+00:00")
        d = _dt.datetime.fromisoformat(s)
        return d.astimezone(TZ_CST) if d.tzinfo else d.replace(tzinfo=TZ_CST)
    return now.astimezone(TZ_CST) if now.tzinfo else now.replace(tzinfo=TZ_CST)


def iso_now(now=None):
    return now_cst(now).isoformat(timespec="seconds")


def normalize_day(v):
    if v is None:
        return None
    if hasattr(v, "strftime"):
        return v.strftime("%Y%m%d")
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    s = s.replace("-", "").replace("/", "")
    return s if (len(s) == 8 and s.isdigit()) else None


def iso_day(day):
    d = normalize_day(day)
    return None if d is None else "%s-%s-%s" % (d[:4], d[4:6], d[6:8])


def load_historical(path=None, force=False):
    """读取真实历史交易日升序列表；文件缺失或解析为空返回 None（fail-closed）。"""
    p = path or DEFAULT_DAY_PATH
    try:
        st = os.stat(p)
        raw = open(p, "rb").read()
        sig = (p, int(st.st_mtime_ns), int(st.st_size), hashlib.sha256(raw).hexdigest())
    except OSError:
        return None
    if not force and getattr(load_historical, "_sig", None) == sig:
        return load_historical._dates
    out = set()
    for i in range(0, len(raw) - 31, 32):
        d, _o, _h, _l, c = struct.unpack("<IIIII", raw[i:i + 20])
        if c > 0 and 19900101 <= d <= 21001231:
            out.add(str(int(d)).zfill(8))
    dates = sorted(out) or None
    load_historical._sig = sig
    load_historical._dates = dates
    load_historical._path = p
    load_historical._sha256 = sig[3]
    return dates


def calendar_digest(cal):
    if not cal:
        return None
    blob = ("v95_3_calendar\n" + "\n".join(normalize_day(x) for x in cal)).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def is_trading_day(day, cal=None, path=None):
    d = normalize_day(day)
    if d is None:
        return False
    cal = cal if cal is not None else load_historical(path)
    if cal:
        if d <= cal[-1]:
            return d in set(cal)
    else:
        # 历史权威日历不可用时 fail-closed：拒绝一切分类
        raise CalendarCoverageError("historical_trading_calendar_unavailable")
    if d > CALENDAR_COVERAGE_END:
        raise CalendarCoverageError("holiday_table_not_covered:" + d)
    dt = _dt.datetime.strptime(d, "%Y%m%d").date()
    if dt.weekday() >= 5 or d in HOLIDAY_DATES:
        return False
    return True


def next_trading_days(after, n, cal=None, path=None, max_scan=4000):
    cal = cal if cal is not None else load_historical(path)
    if not cal:
        raise CalendarCoverageError("historical_trading_calendar_unavailable")
    d = normalize_day(after)
    if d is None:
        raise ValueError("invalid_after_day")
    out = []
    cur = _dt.datetime.strptime(d, "%Y%m%d").date()
    for _ in range(max_scan):
        cur += _dt.timedelta(days=1)
        s = cur.strftime("%Y%m%d")
        if is_trading_day(s, cal=cal):
            out.append(s)
            if len(out) >= n:
                return out
    raise CalendarCoverageError("scan_limit_reached")


def gate_passed(now=None, gate_hhmm=DEFAULT_GATE_HHMM, cal=None, path=None):
    """返回 (expected_trading_day, is_trading_today, gate_ok)。

    当日是交易日且已过闸门 → 期望数据日=当日；否则期望数据日=上一交易日。
    """
    t = now_cst(now)
    day = t.strftime("%Y%m%d")
    hh, mm = (int(x) for x in gate_hhmm.split(":"))
    is_td = is_trading_day(day, cal=cal, path=path)
    ok = is_td and (t.hour, t.minute) >= (hh, mm)
    if ok:
        return day, True, True
    cal = cal if cal is not None else load_historical(path)
    # 向前找最近一个交易日
    cur = t.date()
    for _ in range(30):
        cur -= _dt.timedelta(days=1)
        s = cur.strftime("%Y%m%d")
        if is_trading_day(s, cal=cal):
            return s, is_td, False
    raise CalendarCoverageError("no_previous_trading_day")
