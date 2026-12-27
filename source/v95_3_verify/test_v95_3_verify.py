# -*- coding: utf-8 -*-
"""v95.3 确定性自动化测试：交易日历 / 状态机 / 执行锁 / 幂等 / 重试 / 故障注入 / 恢复 / 凭证脱敏。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import v95_3_calendar as CAL
import v95_3_checks as CHK
import v95_3_state as ST
import v95_3_verify as V

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ((" | " + str(detail)) if detail else ""))


def make_root(root, day, *, bad_price=None, summary_date=None, data_asof=None):
    """构造与生产结构一致的合成只读快照（3 个交易日窗口，10 只股票）。"""
    os.makedirs(root, exist_ok=True)
    iso = CAL.iso_day(day)
    axis = ["2026-12-24", "2026-12-25", iso]
    codes = ["sh%06d" % (600000 + i) for i in range(10)]
    arr = np.full((10, 3, 4), np.nan, dtype=np.float32)
    ext = np.full((10, 3, 6), np.nan, dtype=np.float32)
    rawc = np.full((10, 3), np.nan, dtype=np.float32)
    for j in range(3):
        arr[:, j, 0] = 10.0 + j
        arr[:, j, 1] = 10.5 + j
        arr[:, j, 2] = 9.5 + j
        arr[:, j, 3] = 10.0 + j
        ext[:, j, 0] = 1e8
        rawc[:, j] = 10.0 + j
    if bad_price == "inf":
        arr[0, 2, 3] = np.inf
    elif bad_price == "negative":
        arr[0, 2, 3] = -1.0
    json.dump({"codes": codes, "axis": axis}, open(os.path.join(root, "meta.json"), "w", encoding="utf-8"))
    np.save(os.path.join(root, "arr.npy"), arr)
    np.save(os.path.join(root, "ext.npy"), ext)
    np.save(os.path.join(root, "raw_close.npy"), rawc)
    json.dump({"n": 10}, open(os.path.join(root, "names.json"), "w", encoding="utf-8"))
    summary = {"date": summary_date or iso, "signal": "长线低位", "short": 17.99, "long": 14.05,
               "ma5": 13.91, "ma20": 23.02, "ma50": 22.08, "ma120": 16.68, "ma250": 11.43,
               "bti": 38.15, "nh": 39, "nl": 553, "diff": -514, "strong": 3.77,
               "stage2": 1.88, "strongAvg": 9.58, "stage2Avg": 12.99, "adv": 711, "dec": 4435,
               "total": 10, "p0p1": {"ma20": 23.02}}
    json.dump(summary, open(os.path.join(root, "summary.json"), "w", encoding="utf-8"))
    rd = {
        "generated_at": _dt.datetime.now(CAL.TZ_CST).isoformat(timespec="seconds"),
        "as_of": data_asof or iso, "total_stocks": 10, "index": {}, "hist": [],
        "p0p1": {k: True for k in CHK.P0P1_FIELDS},
        "universe": {"poolTotal": 10, "poolEff": 10, "eff": {k: 10 for k in ("ma5","ma20","ma50","ma120","ma250")}},
        "quality": {"asOf": iso, "missing": 0, "missingRate": 0.0, "zeroAmt": None},
        "v90": {
            "versionInfo": {"programVersion": CHK.FROZEN_VERSION, "reportVersion": "v90(9)",
                            "metricSpecVersion": "v95.3", "dataAsOf": data_asof or iso,
                            "dataGeneratedAt": "2026/12/28 16:05:00",
                            "generatedAt": _dt.datetime.now(CAL.TZ_CST).isoformat(timespec="seconds")},
            "regime": {"current": {"state": "Bear / Deterioration", "asOf": data_asof or iso, "stale": False}},
            "thrust": {"current": {"phase": "Oversold", "asOf": data_asof or iso, "incomplete": False}},
            "breadthRecovery": {"date": data_asof or iso},
        },
        "v90meta": {},
    }
    blob = "window.RADAR_DATA = " + json.dumps(rd, ensure_ascii=False) + ";"
    for fn in ("radar_data.js", "radar_data.new.js"):
        open(os.path.join(root, fn), "w", encoding="utf-8").write(blob)
    open(os.path.join(root, "update_log.txt"), "w", encoding="utf-8").write("fetch done 80s\n")
    open(os.path.join(root, "ext_fetch_log.txt"), "w", encoding="utf-8").write("saved ext.npy\n")
    return root


TMP = tempfile.mkdtemp(prefix="v95_3_test_")
ART = os.path.join(TMP, "artifacts")
ROOT = os.path.join(TMP, "radar")
os.makedirs(ART, exist_ok=True)
json.dump({"allow_start_validation": True, "blockers": []},
          open(os.path.join(ART, "preflight_report.json"), "w", encoding="utf-8"), indent=2)

# =====================================================================
# A. 真实交易日历（权威历史日历 + 交易所 2027 公告）
# =====================================================================
check("A.1 下一实际交易日为 12/28,12/29,12/30（周末不计入）",
      CAL.next_trading_days("20261227", 3) == ["20261228", "20261229", "20261230"],
      CAL.next_trading_days("20261227", 3))
check("A.2 周末与 2027 元旦休市排除（交易所公告口径）",
      not CAL.is_trading_day("20261226") and not CAL.is_trading_day("20270101")
      and CAL.is_trading_day("20270104"))
check("A.3 收盘后闸门 16:17 非整点生效",
      CAL.gate_passed("2026-12-28T16:16:00+08:00")[2] is False
      and CAL.gate_passed("2026-12-28T16:17:00+08:00") == ("20261228", True, True))
try:
    CAL.is_trading_day("20280102")
    check("A.4 超出公告覆盖年份 fail-closed", False)
except CAL.CalendarCoverageError:
    check("A.4 超出公告覆盖年份 fail-closed", True)
try:
    CAL.is_trading_day("20261228", cal=[], path=os.path.join(TMP, "missing.day"))
    check("A.5 历史权威日历不可用 fail-closed", False)
except CAL.CalendarCoverageError:
    check("A.5 历史权威日历不可用 fail-closed", True)

# =====================================================================
# B. 持久化状态机
# =====================================================================
store = ST.StateStore(ART, CHK.FROZEN_GIT_SHA, now_fn=CAL.iso_now)
store.transition("WAITING_FOR_TRADING_DAY", "test_init")
try:
    store.transition("COMPLETED", "illegal_jump")
    check("B.1 非法状态跃迁被拒绝", False)
except ST.InvalidTransition:
    check("B.1 非法状态跃迁被拒绝", True)
store.set_target_days(["20261228", "20261229", "20261230"])
check("B.2 DAY_PASSED 幂等且不可覆盖",
      store.mark_day_passed("20261228", "sha:1", {"validation": "day_1_validation.json"}, 1) is True
      and store.mark_day_passed("20261228", "sha:2", {"validation": "x"}, 1) is False
      and store.load()["days"]["20261228"]["manifest_sha256"] == "sha:1")
store.mark_day_passed("20261229", "sha:2", {}, 2)
check("B.3 未达三日不得 COMPLETED",
      store.maybe_complete()["state"] != "COMPLETED" and store.load()["passing_days"] == 2)
store.mark_day_passed("20261230", "sha:3", {}, 3)
st = store.maybe_complete()
check("B.4 三日全通过后标记 COMPLETED", st["state"] == "COMPLETED" and st["passing_days"] == 3)
check("B.5 append-only 事件流已落盘",
      os.path.exists(store.events) and len(open(store.events, encoding="utf-8").readlines()) >= 4)
# 模拟崩溃恢复（独立目录）
crash_art = os.path.join(TMP, "crash")
cs = ST.StateStore(crash_art, CHK.FROZEN_GIT_SHA, now_fn=CAL.iso_now)
cl = ST.FileLock(crash_art, stale_after_sec=60, now_fn=CAL.iso_now)
cs.transition("COLLECTING", "start")
cs.mark_day_passed("20261228", "sha:keep", {}, 1)
old_hb = (_dt.datetime.now(CAL.TZ_CST) - _dt.timedelta(seconds=3600)).isoformat(timespec="seconds")
cst = cs.load(); cst["heartbeat_at"] = old_hb; cs.save(cst)
meta = {"pid": 99999999, "heartbeat_at": old_hb}
ST.atomic_write_json(os.path.join(crash_art, "verify.lock.json"), meta)
open(os.path.join(crash_art, "verify.lock"), "wb").write(b"0")
cs_rec = cs.recover_after_crash(cl, CAL.iso_now())
check("B.6 崩溃后过期在途状态恢复为 PAUSED 且保留已通过日",
      cs_rec["state"] == "PAUSED" and cs.load()["passing_days"] == 1
      and cs.load()["days"]["20261228"]["manifest_sha256"] == "sha:keep")

# =====================================================================
# C. 执行锁与凭证脱敏
# =====================================================================
lock_art = os.path.join(TMP, "locks")
l1 = ST.FileLock(lock_art, stale_after_sec=600, now_fn=CAL.iso_now)
l1.acquire()
l2 = ST.FileLock(lock_art, stale_after_sec=600, now_fn=CAL.iso_now)
try:
    l2.acquire(); locked = False
except ST.LockBusy:
    locked = True
check("C.1 并发执行锁互斥", locked)
check("C.2 新鲜锁不得被恢复", l2.recover_stale() is False)
l1.release()
fresh = ST.FileLock(lock_art, stale_after_sec=600, now_fn=CAL.iso_now)
check("C.3 释放后可重新获取", (fresh.acquire() or True) and fresh.release() is None)
old_hb = (_dt.datetime.now(CAL.TZ_CST) - _dt.timedelta(seconds=3600)).isoformat(timespec="seconds")
ST.atomic_write_json(os.path.join(lock_art, "verify.lock.json"), {"pid": 99999999, "heartbeat_at": old_hb})
open(os.path.join(lock_art, "verify.lock"), "wb").write(b"0")
stale = ST.FileLock(lock_art, stale_after_sec=600, now_fn=CAL.iso_now)
check("C.4 过期锁可恢复并归档原件", stale.recover_stale()
      and os.path.isdir(os.path.join(lock_art, "archived_locks"))
      and not os.path.exists(os.path.join(lock_art, "verify.lock")))
lg = V.RuntimeLogger(os.path.join(TMP, "secret.log"), now_fn=CAL.iso_now)
lg.log("TEST", "token=FAKE_TOKEN_FOR_REDACTION_TEST_0001 api_key=abc123xyz")
txt = open(os.path.join(TMP, "secret.log"), encoding="utf-8").read()
check("C.5 日志凭证脱敏（不泄漏 Token/API Key）",
      "FAKE_TOKEN_FOR_REDACTION_TEST_0001" not in txt
      and "abc123xyz" not in txt and "[REDACTED]" in txt)

# =====================================================================
# D. 阻塞闸门 / 三交易日全流程 / 故障注入 / 幂等
# =====================================================================
ART2 = os.path.join(TMP, "flow")
ROOT2 = os.path.join(TMP, "root")
os.makedirs(ART2, exist_ok=True)
json.dump({"allow_start_validation": False,
           "blockers": ["BLOCKER-1：线上版本 ≠ v95.2.1"]},
          open(os.path.join(ART2, "preflight_report.json"), "w", encoding="utf-8"))
make_root(ROOT2, "20261228")
r = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-28T16:20:00+08:00",
               page_probe=lambda: 200, sleep_fn=lambda x: None)
check("D.1 preflight 未通过时自动停止（不擅自覆盖生产）",
      r["status"] == "blocked_preflight" and ST.StateStore(ART2, CHK.FROZEN_GIT_SHA).load()["state"] == "PAUSED")
json.dump({"allow_start_validation": True, "blockers": []},
          open(os.path.join(ART2, "preflight_report.json"), "w", encoding="utf-8"))

# Day 1 故障注入：前两次数据源未就绪，第三次恢复（最多 3 次重试）
orig_loader = CHK.load_inputs
attempts = {"n": 0}
def flaky_loader(root):
    attempts["n"] += 1
    sub = os.path.join(TMP, "snap_%d" % attempts["n"])
    make_root(sub, "20261225" if attempts["n"] <= 2 else "20261228")  # 前两次故意落后一日
    return orig_loader(sub)
r1 = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-28T16:20:00+08:00",
                page_probe=lambda: 200, input_loader=flaky_loader, sleep_fn=lambda x: None)
check("D.2 数据源未就绪按有界重试 3 次后恢复并通过",
      r1["status"] == "pass" and r1["retries"] == 2 and r1["passing_days"] == 1, r1)
check("D.3 每日五类证据文件齐全",
      all(os.path.exists(os.path.join(ART2, "day_1_" + s + (".log" if s == "runtime" else ".json")))
          for s in ("data_quality", "validation", "diff", "manifest", "runtime")))
v1 = json.load(open(os.path.join(ART2, "day_1_validation.json"), encoding="utf-8"))
check("D.4 行业模块缺失显式记为 NA_DOCUMENTED（不静默放行）",
      v1["industry"]["status"] == "NA_DOCUMENTED"
      and any(x["code"] == "INDUSTRY_MODULE_ABSENT" for x in v1["p1"]))
m1 = json.load(open(os.path.join(ART2, "day_1_manifest.json"), encoding="utf-8"))
check("D.5 manifest 含冻结版本/输入快照/证据 SHA256",
      m1["frozen_git_sha"] == CHK.FROZEN_GIT_SHA and m1["version_info"] if False else
      (m1["frozen_version"] == CHK.FROZEN_VERSION and m1["input_version_id"].startswith("sha256:")
       and "validation" in m1["artifacts"]))

# 幂等：重跑同一交易日不得覆盖已通过结果
r1b = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-28T16:25:00+08:00",
                 page_probe=lambda: 200, sleep_fn=lambda x: None)
m1b = json.load(open(os.path.join(ART2, "day_1_manifest.json"), encoding="utf-8"))
check("D.6 已通过日幂等重跑不重复计算/不覆盖",
      r1b["status"] in ("already_passed", "completed") and m1b == m1)

# Day 2 故障注入：P0 非法价格 → DAY_FAILED + PAUSED，禁止标记成功
bad_sub = os.path.join(TMP, "snap_bad_day2"); make_root(bad_sub, "20261229", bad_price="inf")
r2 = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-29T16:20:00+08:00",
                page_probe=lambda: 200, input_loader=lambda _r: orig_loader(bad_sub), sleep_fn=lambda x: None)
check("D.7 P0 异常（Inf 价格）触发 DAY_FAILED+PAUSED",
      r2["status"] == "fail" and r2["failure_class"] == "validation"
      and "INVALID_PRICE_INF_OR_NEGATIVE" in r2["reason"]
      and ST.StateStore(ART2, CHK.FROZEN_GIT_SHA).load()["state"] == "PAUSED")
check("D.8 失败日不得计入通过天数、不得生成 COMPLETED",
      ST.StateStore(ART2, CHK.FROZEN_GIT_SHA).load()["passing_days"] == 1
      and ST.StateStore(ART2, CHK.FROZEN_GIT_SHA).load()["state"] != "COMPLETED")
# 修复后重验 Day2
ok2 = os.path.join(TMP, "snap_ok_day2"); make_root(ok2, "20261229")
r2b = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-29T16:30:00+08:00",
                 page_probe=lambda: 200, input_loader=lambda _r: orig_loader(ok2), sleep_fn=lambda x: None)
check("D.9 修复后重验受影响交易日通过",
      r2b["status"] == "pass" and r2b["passing_days"] == 2, r2b)

# Day 3 正常 + 补偿检查（17:23）自动完成
ok3 = os.path.join(TMP, "snap_ok_day3"); make_root(ok3, "20261230")
r3 = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-30T17:23:00+08:00",
                page_probe=lambda: 200, input_loader=lambda _r: orig_loader(ok3), sleep_fn=lambda x: None)
s3 = ST.StateStore(ART2, CHK.FROZEN_GIT_SHA).load()
check("D.10 第三日通过后自动 COMPLETED（3/3）",
      r3["status"] == "pass" and s3["state"] == "COMPLETED" and s3["passing_days"] == 3, r3)
check("D.11 最终报告四类文件齐全且结论 COMPLETED",
      all(os.path.exists(os.path.join(ART2, f)) for f in
          ("three_day_summary.json", "three_day_validation_report.md",
           "three_day_anomalies.json", "three_day_manifest.json"))
      and json.load(open(os.path.join(ART2, "three_day_summary.json"), encoding="utf-8"))["conclusion"] == "COMPLETED")
check("D.12 逐日 diff 与最终报告包含 11 个章节",
      json.load(open(os.path.join(ART2, "day_2_diff.json"), encoding="utf-8"))["has_previous"] is True
      and all(("## %d. " % i) in open(os.path.join(ART2, "three_day_validation_report.md"), encoding="utf-8").read()
              for i in range(1, 12)))
r3b = V.run_once(root=ROOT2, artifacts_dir=ART2, now="2026-12-30T17:30:00+08:00",
                 page_probe=lambda: 200, sleep_fn=lambda x: None)
check("D.13 COMPLETED 后重复触发幂等返回 completed", r3b["status"] == "completed")

# E. 独立交易日/日历补偿检查（非交易日、闸门未到不计数）
ART3 = os.path.join(TMP, "gate")
os.makedirs(ART3, exist_ok=True)
json.dump({"allow_start_validation": True, "blockers": []},
          open(os.path.join(ART3, "preflight_report.json"), "w", encoding="utf-8"))
make_root(ROOT2, "20261225")
rg = V.run_once(root=ROOT2, artifacts_dir=ART3, now="2026-12-26T16:20:00+08:00",
                page_probe=lambda: 200, sleep_fn=lambda x: None)
check("E.1 周末不计入验证天数",
      rg["status"] == "waiting_for_trading_day" and rg["is_trading_day"] is False)
rg2 = V.run_once(root=ROOT2, artifacts_dir=ART3, now="2026-12-28T16:10:00+08:00",
                 page_probe=lambda: 200, sleep_fn=lambda x: None)
check("E.2 闸门未到不得提前判定通过",
      rg2["status"] == "waiting_for_trading_day" and rg2["gate_passed"] is False
      and ST.StateStore(ART3, CHK.FROZEN_GIT_SHA).load()["passing_days"] == 0)

# F. data_ready 闸门 / 补偿截止 / 每日 runtime_manifest / 生成器源码漂移
def _make_art_with_frozen(name, root):
    d = os.path.join(TMP, name)
    os.makedirs(d, exist_ok=True)
    json.dump({"allow_start_validation": True, "blockers": [],
               "config_sha256": {"source_files_sha256": CHK.source_files_sha256(root)}},
              open(os.path.join(d, "preflight_report.json"), "w", encoding="utf-8"))
    return d

ART4 = _make_art_with_frozen("data_ready", ROOT2)
make_root(ROOT2, "20261228")
stale_online = {"probe_ok": True, "http_status": 200, "as_of": "2026-12-25",
                "programVersion": CHK.FROZEN_VERSION, "reportVersion": "v90(9)",
                "metricSpecVersion": "v95.3", "frozenGitSha": CHK.FROZEN_GIT_SHA,
                "content_version": "149", "sha256": "a" * 64}
inp_f = CHK.load_inputs(ROOT2)
dr_f = CHK.check_data_ready("20261228", inp_f, online=stale_online,
                            frozen_source_sha=CHK.source_files_sha256(ROOT2))
check("F.1 线上发布落后一日时 data_ready=False 且本地就绪",
      dr_f["data_ready"] is False and dr_f["local_ready"] is True
      and dr_f["online_ready"] is False and "ONLINE_DATE_MISMATCH" in ",".join(dr_f["reasons"]), dr_f["reasons"])

r_main = V.run_once(root=ROOT2, artifacts_dir=ART4, now="2026-12-28T16:17:00+08:00",
                    page_probe=lambda: 200, input_loader=lambda _r: CHK.load_inputs(ROOT2),
                    online_probe=lambda: stale_online, sleep_fn=lambda x: None)
check("F.2 16:17 主触发数据未就绪只等待、不判失败不计算",
      r_main["status"] == "waiting_data_ready"
      and ST.StateStore(ART4, CHK.FROZEN_GIT_SHA).load()["passing_days"] == 0
      and ST.StateStore(ART4, CHK.FROZEN_GIT_SHA).load()["state"] == "WAITING_FOR_TRADING_DAY", r_main)

r_comp = V.run_once(root=ROOT2, artifacts_dir=ART4, now="2026-12-28T17:23:00+08:00",
                    page_probe=lambda: 200, input_loader=lambda _r: CHK.load_inputs(ROOT2),
                    online_probe=lambda: stale_online, sleep_fn=lambda x: None,
                    is_compensation=True)
st_comp = ST.StateStore(ART4, CHK.FROZEN_GIT_SHA).load()
check("F.3 17:23 补偿超过最终截止仍不就绪：标记失败并暂停、不盲目重算",
      r_comp["status"] == "fail" and r_comp["failure_class"] == "source_not_ready"
      and st_comp["state"] == "PAUSED" and st_comp["passing_days"] == 0, r_comp)

ART5 = _make_art_with_frozen("runtime_manifest", ROOT2)
ready_online = dict(stale_online, as_of="2026-12-28", sha256="b" * 64)
r_ok = V.run_once(root=ROOT2, artifacts_dir=ART5, now="2026-12-28T16:17:00+08:00",
                  page_probe=lambda: 200, input_loader=lambda _r: CHK.load_inputs(ROOT2),
                  online_probe=lambda: ready_online, sleep_fn=lambda x: None)
rm = json.load(open(os.path.join(ART5, "runtime_manifest.json"), encoding="utf-8"))
m5 = json.load(open(os.path.join(ART5, "day_1_manifest.json"), encoding="utf-8"))
req_rm = ("trading_date", "generator_git_sha", "generator_version", "metric_version",
          "config_sha256", "input_data_sha256", "output_data_sha256", "execution_timestamp")
check("F.4 通过日生成 runtime_manifest.json 且逐日 manifest 绑定其 SHA256",
      r_ok["status"] == "pass" and all(k in rm for k in req_rm)
      and rm["source_matches_frozen"] is True
      and m5["runtime_manifest_sha256"] == ST.sha256_file(os.path.join(ART5, "runtime_manifest.json")), rm)

ART6 = _make_art_with_frozen("source_drift", ROOT2)
drifted = dict(stale_online, as_of="2026-12-28")
p6 = os.path.join(ART6, "preflight_report.json")
j6 = json.load(open(p6, encoding="utf-8"))
j6["config_sha256"]["source_files_sha256"]["radar_v95_exec.py"] = "deadbeef"
json.dump(j6, open(p6, "w", encoding="utf-8"))
r_drift = V.run_once(root=ROOT2, artifacts_dir=ART6, now="2026-12-28T16:17:00+08:00",
                     page_probe=lambda: 200, input_loader=lambda _r: CHK.load_inputs(ROOT2),
                     online_probe=lambda: drifted, sleep_fn=lambda x: None)
check("F.5 生成器源码与冻结基线漂移立即 P0 失败并暂停",
      r_drift["status"] == "fail" and r_drift["failure_class"] == "validation"
      and "GENERATOR_SOURCE_DRIFT" in r_drift["reason"]
      and ST.StateStore(ART6, CHK.FROZEN_GIT_SHA).load()["state"] == "PAUSED", r_drift)

shutil.rmtree(TMP, ignore_errors=True)
print("\nV95.3 VERIFICATION TESTS: %d PASS / %d FAIL" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
