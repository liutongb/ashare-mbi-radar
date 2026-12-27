# -*- coding: utf-8 -*-
"""v95.3 三交易日生产验证编排器（只编排/监控/留证，不改交易策略核心）。

用法：
  python v95_3_verify.py --status
  python v95_3_verify.py --preflight
  python v95_3_verify.py --set-targets 20261228,20261229,20261230
  python v95_3_verify.py --run-once [--approve-online-version-mismatch]
  python v95_3_verify.py --recover
  python v95_3_verify.py --report

调度：由 WorkBuddy recurring automation 非整点触发（主 16:17 / 补偿 17:23），
每次读取持久化 state.json 与真实交易日历，幂等推进；绝不覆盖已通过日期结果。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import v95_3_calendar as CAL
import v95_3_checks as CHK
import v95_3_state as ST

DEFAULT_ROOT = "C:/Users/Jerry/WorkBuddy/2026-09-18-23-34-53/radar"
DEFAULT_ARTIFACTS = "C:/Users/Jerry/WorkBuddy/2026-12-24-19-15-46/artifacts/production_validation/v95.3"
PREFLIGHT_BLOCK_CODES = ("DATA_DATE_MISMATCH", "VERSION_MISMATCH", "OUTPUT_DATE_MISMATCH",
                         "CACHE_INCOMPLETE", "DUPLICATE_CODES", "DATA_ROLLBACK")


def redact(text):
    s = str(text)
    s = re.sub(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b", "[REDACTED_TOKEN]", s)
    s = re.sub(r"(?i)\b(token|api[_-]?key|password|secret)\s*[:=]\s*[^\s,;\"']+",
               r"\1=[REDACTED]", s)
    return s


class RuntimeLogger:
    def __init__(self, path, now_fn=None):
        self.path = path
        self.now_fn = now_fn or CAL.iso_now
        os.makedirs(os.path.dirname(path), exist_ok=True)

    def log(self, step, msg):
        line = "[%s] [%s] %s" % (self.now_fn(), step, redact(msg))
        with open(self.path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")
        return line


def _config_sha256(root):
    files = ["names.json", "meta.json", "summary.json"]
    hashes = {f: ST.sha256_file(os.path.join(root, f))
              for f in files if os.path.exists(os.path.join(root, f))}
    return "sha256:" + __import__("hashlib").sha256(
        json.dumps(hashes, sort_keys=True).encode("utf-8")).hexdigest()


def _preflight_blocking(artifacts_dir):
    p = os.path.join(artifacts_dir, "preflight_report.json")
    if not os.path.exists(p):
        return ["NO_PREFLIGHT_REPORT"]
    r = json.load(open(p, encoding="utf-8"))
    return list(r.get("blockers", []))


def load_frozen_source_sha(artifacts_dir):
    """从 preflight_report.json 读取冻结源码 SHA256 集合（每日版本审计基准）。"""
    p = os.path.join(artifacts_dir, "preflight_report.json")
    if not os.path.exists(p):
        return {}
    r = json.load(open(p, encoding="utf-8"))
    return ((r.get("config_sha256") or {}).get("source_files_sha256") or {})


def _write_json(path, obj):
    return ST.atomic_write_json(path, obj)


def _day_files(day_index):
    return {
        "data_quality": "day_%d_data_quality.json" % day_index,
        "validation": "day_%d_validation.json" % day_index,
        "runtime_log": "day_%d_runtime.log" % day_index,
        "diff": "day_%d_diff.json" % day_index,
        "manifest": "day_%d_manifest.json" % day_index,
    }


def _write_day_artifacts(artifacts_dir, day_index, result, inp, logpath,
                         frozen_sha, config_sha):
    names = _day_files(day_index)
    paths = {k: os.path.join(artifacts_dir, v) for k, v in names.items()}
    _write_json(paths["data_quality"], result["data_quality"])
    _write_json(paths["validation"], result)
    _write_json(paths["diff"], result["diff"])
    manifest = {
        "day_index": day_index,
        "expected_date": result["expected_date"],
        "frozen_version": CHK.FROZEN_VERSION,
        "frozen_git_sha": frozen_sha,
        "config_sha256": config_sha,
        "input_version_id": inp["input_version_id"],
        "input_files": inp["files"],
        "artifacts": {k: ST.sha256_file(paths[k]) for k in ("data_quality", "validation", "diff", "runtime_log")
                      if os.path.exists(paths[k])},
        "artifact_names": names,
        "runtime_manifest_sha256": (ST.sha256_file(os.path.join(artifacts_dir, "runtime_manifest.json"))
                                    if os.path.exists(os.path.join(artifacts_dir, "runtime_manifest.json")) else None),
        "p0_count": len(result["p0"]),
        "p1_count": len(result["p1"]),
        "blocking_p1_count": len(result["blocking_p1"]),
        "passed": result["passed"],
        "generated_at": CAL.iso_now(),
    }
    _write_json(paths["manifest"], manifest)
    manifest["artifacts"]["manifest"] = ST.sha256_file(paths["manifest"])
    _write_json(paths["manifest"], manifest)
    return {"names": names, "manifest_sha256": manifest["artifacts"]["manifest"],
            "manifest": manifest}


def load_prev_manifest(artifacts_dir, day_index):
    if day_index <= 1:
        return None
    p = os.path.join(artifacts_dir, "day_%d_validation.json" % (day_index - 1))
    if not os.path.exists(p):
        return None
    return {
        "expected_date": json.load(open(p, encoding="utf-8")).get("expected_date"),
        "data_quality": json.load(open(os.path.join(artifacts_dir, "day_%d_data_quality.json" % (day_index - 1)), encoding="utf-8")),
        "breadth": json.load(open(p, encoding="utf-8")).get("breadth", {}),
        "regime_swing": json.load(open(p, encoding="utf-8")).get("regime_swing", {}),
    }


def generate_final_report(artifacts_dir, store, now_fn=None):
    """生成三交易日汇总/异常/manifest/Markdown（未完成时明确标记 NOT_COMPLETED）。"""
    now_fn = now_fn or CAL.iso_now
    st = store.load()
    targets = st.get("target_trading_days", [])
    days = st.get("days", {})
    passed = st.get("passing_days", 0)
    completed = (st.get("state") == "COMPLETED" and passed >= 3 and st.get("failed_days", 0) == 0)
    rows, anomalies, manifests = [], [], {}
    for i, d in enumerate(targets, 1):
        rec = days.get(d, {})
        vp = os.path.join(artifacts_dir, "day_%d_validation.json" % i)
        mp = os.path.join(artifacts_dir, "day_%d_manifest.json" % i)
        v = json.load(open(vp, encoding="utf-8")) if os.path.exists(vp) else None
        m = json.load(open(mp, encoding="utf-8")) if os.path.exists(mp) else None
        if m:
            manifests["day_%d" % i] = m.get("manifest_sha256", ST.sha256_file(mp))
        rows.append({
            "day_index": i, "trading_date": CAL.iso_day(d), "status": rec.get("status", "NOT_RUN"),
            "attempts": rec.get("attempts", 0), "retries": rec.get("retries", 0),
            "input_version_id": (v or {}).get("data_quality", {}).get("input_version_id"),
            "p0": (v or {}).get("p0", []), "p1": (v or {}).get("p1", []),
            "regime": ((v or {}).get("regime_swing", {}).get("regime") or {}).get("state"),
            "swing": ((v or {}).get("regime_swing", {}).get("swing") or {}).get("phase"),
            "amount_coverage_pct": ((v or {}).get("data_quality", {}).get("amount") or {}).get("coverage_pct"),
            "manifest_sha256": (m or {}).get("artifacts", {}).get("manifest"),
        })
        for x in (v or {}).get("p0", []) + (v or {}).get("p1", []):
            anomalies.append(dict(x, trading_date=CAL.iso_day(d), day_index=i))
    summary = {
        "version": "v95.3", "target_version": CHK.FROZEN_VERSION,
        "frozen_git_sha": st.get("frozen_sha", CHK.FROZEN_GIT_SHA),
        "verification_completed": completed,
        "conclusion": "COMPLETED" if completed else "NOT_COMPLETED",
        "state": st.get("state"), "passing_days": passed,
        "failed_days": st.get("failed_days", 0), "target_trading_days": [CAL.iso_day(x) for x in targets],
        "days": rows, "generated_at": now_fn(),
        "scope_note": "生产运行稳定性验证，非策略收益有效性验证；三个交易日正常不代表实盘收益验证",
    }
    _write_json(os.path.join(artifacts_dir, "three_day_summary.json"), summary)
    _write_json(os.path.join(artifacts_dir, "three_day_anomalies.json"),
                {"count": len(anomalies), "items": anomalies, "generated_at": now_fn()})
    combined = "sha256:" + __import__("hashlib").sha256(
        json.dumps(manifests, sort_keys=True).encode("utf-8")).hexdigest()
    _write_json(os.path.join(artifacts_dir, "three_day_manifest.json"),
                {"day_manifests": manifests, "combined_sha256": combined,
                 "verification_completed": completed, "generated_at": now_fn()})
    md = ["# 妙法 MBI v95.3 三交易日生产验证报告", "",
          "- 结论：**%s**（%d/3 交易日通过）" % ("通过 COMPLETED" if completed else "未完成 NOT_COMPLETED", passed),
          "- 目标冻结版本：%s / Git SHA `%s`" % (CHK.FROZEN_VERSION, st.get("frozen_sha", CHK.FROZEN_GIT_SHA)),
          "- 状态：`%s`；生成时间：%s" % (st.get("state"), now_fn()),
          "- 范围声明：本验证仅覆盖生产运行稳定性与数据链路，**不是策略收益有效性或真实成交验证**。", "",
          "## 1. 三个交易日执行情况", "",
          "| 日序 | 交易日 | 状态 | 尝试/重试 | 输入快照 | Regime | Swing | 成交额覆盖率% |",
          "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append("| %d | %s | %s | %d/%d | %s | %s | %s | %s |" % (
            r["day_index"], r["trading_date"] or "--", r["status"], r["attempts"], r["retries"],
            (r["input_version_id"] or "--")[:19], r["regime"] or "--", r["swing"] or "--",
            "--" if r["amount_coverage_pct"] is None else r["amount_coverage_pct"]))
    md += ["", "## 2. 每日数据采集结果", "",
           "每日 `day_N_data_quality.json` 记录日期、代码数、重复数、停牌/缺失数、价格/成交额 NaN/Inf/零/负、回退检测、源部分失败与缓存完整性；输入快照以 SHA256 标识。", "",
           "## 3. 市场宽度计算结果", "",
           "逐日校验 MA5/20/50/120/250、AD Line、新高新低、BTI/ZBT、RS Breadth、强势股供给与 p0p1 扩展标志，字段完整性与跳变见 `day_N_validation.json`。", "",
           "## 4. Regime / Swing Timing 运行情况", "",
           "只读核对现有枚举、asOf、stale/incomplete，不修改任何阈值或规则。", "",
           "## 5. 行业数据运行情况", "",
           "当前生产链路无独立行业模块，按 `NA_DOCUMENTED` 记录为覆盖范围限制；本轮不新增开发。", "",
           "## 6. 服务运行情况", "",
           "线上静态页面 HTTP 可达性与 JSON 产物可解析性、版本/日期一致性、旧缓存覆盖检测逐日留证。", "",
           "## 7. 数据质量与异常跳变", "",
           "前一日对照写入 `day_N_diff.json`（股票池、宽度、Regime、缺失率、成交额覆盖率变化）。", "",
           "## 8. 自动重试记录", ""]
    for r in rows:
        md.append("- 第 %d 日（%s）：尝试 %d 次、重试 %d 次" % (
            r["day_index"], r["trading_date"] or "--", r["attempts"], r["retries"]))
    md += ["", "## 9. P0 / P1 问题清单", "",
           "总计 P0 %d 项、P1 %d 项（明细见 `three_day_anomalies.json`）。" % (
               sum(1 for a in anomalies if a["code"] in PREFLIGHT_BLOCK_CODES or a.get("step") in (1,2,3,5) and "MISSING" in a["code"]),
               len(anomalies)), "",
           "## 10. 最终是否通过", "",
           "**%s**" % ("三个实际交易日全部 DAY_PASSED，无遗留 P0，允许标记 COMPLETED" if completed else
                      "未完成：须三个交易日全部 DAY_PASSED，失败日修复后重新验证该日，不得跳过"), "",
           "## 11. 是否建议进入下一阶段", "",
           "建议先冻结订单模拟器接口并进入受控数据验证；继续保留幸存者偏差、公司行为现金流与日线代理限制。" if completed else
           "不建议进入下一阶段，先解决阻断项并重新验证受影响交易日。", ""]
    mdpath = os.path.join(artifacts_dir, "three_day_validation_report.md")
    with open(mdpath, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md))
    return summary


def run_once(root=DEFAULT_ROOT, artifacts_dir=DEFAULT_ARTIFACTS, now=None,
             page_probe=None, input_loader=None, approve_online_mismatch=False,
             sleep_fn=time.sleep, gate_hhmm=CAL.DEFAULT_GATE_HHMM,
             max_data_attempts=3, max_compute_attempts=2, stale_after_sec=900,
             online_probe=None, is_compensation=False,
             data_retry_interval_sec=180,
             final_data_deadline_hhmm=CHK.DATA_READY_DEADLINE_HHMM):
    now = CAL.now_cst(now)
    now_fn = lambda: CAL.iso_now(now)
    store = ST.StateStore(artifacts_dir, CHK.FROZEN_GIT_SHA, CHK.FROZEN_VERSION,
                          _config_sha256(root), now_fn=now_fn)
    lock = ST.FileLock(artifacts_dir, stale_after_sec=stale_after_sec, now_fn=now_fn)
    try:
        lock.acquire(now_fn())
    except ST.LockBusy as e:
        store.log_event("lock_busy", detail=str(e))
        return {"status": "lock_busy", "detail": redact(str(e))}
    try:
        store.recover_after_crash(lock, now_fn())
        st = store.load()
        if st["state"] == "COMPLETED":
            return {"status": "completed", "state": st["state"]}
        blockers = _preflight_blocking(artifacts_dir)
        if blockers and not approve_online_mismatch:
            store.transition("PAUSED", "preflight_blocked", detail=blockers)
            return {"status": "blocked_preflight", "blockers": blockers}
        if approve_online_mismatch and blockers:
            store.log_event("approval_recorded", detail="online_version_mismatch_approved_by_operator")
        exp_day, is_td, gate_ok = CAL.gate_passed(now, gate_hhmm=gate_hhmm)
        targets = st.get("target_trading_days", [])
        if not targets:
            head = [exp_day] if is_td else []
            targets = (head + CAL.next_trading_days(exp_day, 3 - len(head)))[:3]
            store.set_target_days(targets)
            store.log_event("target_days_initialized", detail=targets)
        if not is_td or not gate_ok:
            store.transition("WAITING_FOR_TRADING_DAY", "waiting_for_gate", day=exp_day,
                             detail={"is_trading_day": is_td, "gate_passed": gate_ok, "now": now_fn()})
            return {"status": "waiting_for_trading_day", "expected_date": CAL.iso_day(exp_day),
                    "is_trading_day": is_td, "gate_passed": gate_ok}
        if store.is_day_passed(exp_day):
            return {"status": "already_passed", "trading_date": CAL.iso_day(exp_day),
                    "passing_days": store.load()["passing_days"]}
        pending = [d for d in targets if not store.is_day_passed(d)]
        if not pending:
            st = store.maybe_complete()
            return {"status": "completed" if st["state"] == "COMPLETED" else "no_pending_days",
                    "state": st["state"]}
        day = pending[0]
        if CAL.normalize_day(exp_day) < CAL.normalize_day(day):
            store.transition("WAITING_FOR_TRADING_DAY", "before_target_day", day=day)
            return {"status": "waiting_for_trading_day", "expected_date": CAL.iso_day(exp_day),
                    "next_target": CAL.iso_day(day)}
        day_index = targets.index(day) + 1
        if store.is_day_passed(day):
            return {"status": "already_passed", "trading_date": CAL.iso_day(day)}
        names = _day_files(day_index)
        logger = RuntimeLogger(os.path.join(artifacts_dir, names["runtime_log"]), now_fn=now_fn)
        loader = input_loader or CHK.load_inputs
        frozen_src = load_frozen_source_sha(artifacts_dir)
        config_sha = st.get("config_sha256") or _config_sha256(root)
        total_retries = 0
        calc = None
        dr = None
        online_info = None
        # Step 1 COLLECTING（明确 data_ready 闸门：本地+线上+冻结源码，有限重试与等待）
        for attempt in range(1, max_data_attempts + 1):
            store.transition("COLLECTING", "collecting_start", day=day,
                             detail={"attempt": attempt, "expected_date": CAL.iso_day(day),
                                     "is_compensation": is_compensation})
            store.heartbeat()
            inp = loader(root)
            online_info = online_probe() if online_probe is not None else None
            dr = CHK.check_data_ready(day, inp, online=online_info, frozen_source_sha=frozen_src)
            ready = dr["data_ready"]
            drift = dr["local_checks"].get("generator_source_drift") or []
            logger.log("COLLECTING", "attempt=%d ready=%s is_compensation=%s reasons=%s" % (
                attempt, ready, is_compensation, dr["reasons"]))
            if dr.get("fatal_reasons"):
                reason = ",".join(dr["fatal_reasons"])
                store.mark_day_failed(day, reason, retries=total_retries, index=day_index)
                store.transition("PAUSED", "fatal_data_or_generator_drift", day=day, detail=reason)
                logger.log("DAY_FAILED", reason)
                return {"status": "fail", "failure_class": "validation", "reason": reason,
                        "trading_date": CAL.iso_day(day), "day_index": day_index}
            if ready:
                break
            total_retries += 1
            if attempt < max_data_attempts:
                store.record_attempt(day, total_retries)
                store.transition("WAITING_FOR_TRADING_DAY", "waiting_data_ready", day=day,
                                 detail={"attempt": attempt, "reasons": dr["reasons"],
                                         "local_ready": dr["local_ready"],
                                         "online_ready": dr["online_ready"],
                                         "is_compensation": is_compensation})
                sleep_fn(data_retry_interval_sec)
        else:
            reason = "data_not_ready_after_%d_attempts:%s" % (
                max_data_attempts, ",".join(dr["reasons"]))
            store.record_attempt(day, total_retries)
            hh, mm = (int(x) for x in final_data_deadline_hhmm.split(":"))
            past_deadline = (now.hour, now.minute) >= (hh, mm)
            if is_compensation and past_deadline:
                store.mark_day_failed(day, reason, retries=total_retries, index=day_index)
                store.transition("PAUSED", "data_collection_failed", day=day,
                                 detail={"reason": reason, "final_deadline": final_data_deadline_hhmm})
                logger.log("DAY_FAILED", reason)
                return {"status": "fail", "failure_class": "source_not_ready",
                        "reason": reason, "trading_date": CAL.iso_day(day),
                        "final_deadline": final_data_deadline_hhmm}
            store.transition("WAITING_FOR_TRADING_DAY", "waiting_data_ready", day=day,
                             detail={"reason": reason, "is_compensation": is_compensation,
                                     "final_deadline": final_data_deadline_hhmm})
            logger.log("WAITING_DATA_READY", reason)
            return {"status": "waiting_data_ready", "failure_class": "source_not_ready",
                    "reason": reason, "trading_date": CAL.iso_day(day),
                    "is_compensation": is_compensation,
                    "final_deadline": final_data_deadline_hhmm}
        rm = CHK.build_runtime_manifest(day, inp, st.get("frozen_sha", CHK.FROZEN_GIT_SHA),
                                        config_sha, dr, online_info, now_fn=now_fn)
        _write_json(os.path.join(artifacts_dir, "runtime_manifest.json"), rm)
        logger.log("DATA_READY", "runtime_manifest=%s source_matches_frozen=%s" % (
            rm["generator_git_sha"], rm["source_matches_frozen"]))
        # Step 2~4 COMPUTING（宽度 / Regime+Swing / 行业）
        for attempt in range(1, max_compute_attempts + 1):
            store.transition("COMPUTING", "computing_start", day=day, detail={"attempt": attempt})
            store.heartbeat()
            calc = CHK.evaluate_day(day, inp, prev_manifest=load_prev_manifest(artifacts_dir, day_index),
                                    page_status=None if page_probe is None else page_probe())
            transient = any(x["code"] in ("SUMMARY_DATE_MISMATCH", "BREADTH_FIELD_MISSING_OR_NONFINITE",
                                          "P0P1_EXTENSION_MISSING") for x in calc["p0"])
            logger.log("COMPUTING", "attempt=%d transient=%s p0=%s" % (
                attempt, transient, [x["code"] for x in calc["p0"]]))
            if not transient:
                break
            total_retries += 1
            if attempt < max_compute_attempts:
                store.record_attempt(day, total_retries)
                sleep_fn(0)
        # Step 5 VALIDATING + 审计落盘
        store.transition("VALIDATING", "validating_start", day=day)
        store.heartbeat()
        if page_probe is not None:
            calc = CHK.evaluate_day(day, inp, prev_manifest=load_prev_manifest(artifacts_dir, day_index),
                                    page_status=page_probe())
        art = _write_day_artifacts(artifacts_dir, day_index, calc, inp,
                                   os.path.join(artifacts_dir, names["runtime_log"]),
                                   st.get("frozen_sha", CHK.FROZEN_GIT_SHA),
                                   st.get("config_sha256") or _config_sha256(root))
        store.record_attempt(day, total_retries)
        logger.log("VALIDATING", "passed=%s p0=%d p1=%d" % (
            calc["passed"], len(calc["p0"]), len(calc["p1"])))
        if calc["passed"]:
            store.mark_day_passed(day, art["manifest_sha256"], art["names"], day_index)
            store.transition("DAY_PASSED", "day_passed", day=day, detail=art["manifest_sha256"])
            st2 = store.maybe_complete()
            if st2["state"] == "COMPLETED":
                generate_final_report(artifacts_dir, store, now_fn=now_fn)
            return {"status": "pass", "trading_date": CAL.iso_day(day), "day_index": day_index,
                    "passing_days": store.load()["passing_days"],
                    "retries": total_retries, "state": store.load()["state"]}
        reason = "p0_or_blocking_p1:" + ",".join(
            sorted({x["code"] for x in calc["p0"] + calc["blocking_p1"]}))
        store.mark_day_failed(day, reason, retries=total_retries, index=day_index)
        store.transition("PAUSED", "day_validation_failed", day=day, detail=reason)
        logger.log("DAY_FAILED", reason)
        return {"status": "fail", "failure_class": "validation", "reason": reason,
                "trading_date": CAL.iso_day(day), "day_index": day_index,
                "p0": calc["p0"], "blocking_p1": calc["blocking_p1"]}
    finally:
        lock.release()


def recover(artifacts_dir=DEFAULT_ARTIFACTS, root=DEFAULT_ROOT):
    now_fn = CAL.iso_now
    store = ST.StateStore(artifacts_dir, CHK.FROZEN_GIT_SHA, CHK.FROZEN_VERSION,
                          _config_sha256(root), now_fn=now_fn)
    lock = ST.FileLock(artifacts_dir, now_fn=now_fn)
    lock.recover_stale()
    st = store.load()
    if st["state"] in ST.IN_FLIGHT:
        st = store.transition("PAUSED", "manual_recover", detail="in_flight_state_reset", force=True)
    return {"status": "recovered", "state": st["state"], "passing_days": st["passing_days"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="v95.3 three-day production validation orchestrator")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--set-targets", default=None)
    ap.add_argument("--run-once", action="store_true")
    ap.add_argument("--compensation", action="store_true",
                    help="17:23 漏触发补偿模式：共用同一状态机，超过最终截止仍 data_not_ready 才标记失败暂停")
    ap.add_argument("--approve-online-version-mismatch", action="store_true")
    ap.add_argument("--recover", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--now", default=None)
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--artifacts", default=DEFAULT_ARTIFACTS)
    a = ap.parse_args(argv)
    store = ST.StateStore(a.artifacts, CHK.FROZEN_GIT_SHA, CHK.FROZEN_VERSION,
                          _config_sha256(a.root))
    if a.preflight:
        p = os.path.join(a.artifacts, "preflight_report.json")
        print(json.dumps({"preflight_exists": os.path.exists(p),
                          "blockers": _preflight_blocking(a.artifacts)}, ensure_ascii=False))
    if a.set_targets:
        ds = [CAL.normalize_day(x) for x in a.set_targets.split(",") if x.strip()]
        assert len(ds) == 3, "must provide exactly 3 trading days"
        assert all(CAL.is_trading_day(x) for x in ds), "all targets must be actual A-share trading days"
        store.set_target_days(ds)
        store.log_event("target_days_set", detail=ds)
        print(json.dumps({"target_trading_days": ds}, ensure_ascii=False))
    if a.run_once:
        r = run_once(root=a.root, artifacts_dir=a.artifacts, now=a.now,
                     approve_online_mismatch=a.approve_online_version_mismatch,
                     online_probe=CHK.probe_online_published,
                     is_compensation=a.compensation)
        print(json.dumps(r, ensure_ascii=False))
    if a.recover:
        print(json.dumps(recover(a.artifacts, a.root), ensure_ascii=False))
    if a.report:
        s = generate_final_report(a.artifacts, store)
        print(json.dumps({"conclusion": s["conclusion"], "passing_days": s["passing_days"]}, ensure_ascii=False))
    if a.status or not any((a.preflight, a.set_targets, a.run_once, a.recover, a.report)):
        print(json.dumps(store.status(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    main()
