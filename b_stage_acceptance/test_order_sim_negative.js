/* B 阶段收尾负向测试：验证 C01/C02/C07 在人为破坏源数据时确实会失败 */
"use strict";
const fs = require("fs");
const path = require("path");
const C = require(path.join(__dirname, "order_sim_core.js"));
const P = JSON.parse(fs.readFileSync(path.join(__dirname, "order_sim_data.json"), "utf8"));
const BASELINE_JSON = JSON.stringify(P);

function clone() { return JSON.parse(BASELINE_JSON); }
function checkOf(p, id) { return C.compute(p).checks.find(x => x.id === id); }
function mutate(fn) { const p = clone(); fn(p); return p; }

const cases = [
  ["N00", "基线：真实快照 C01/C02/C07 均 PASS", clone(),
    r => r.C01.pass && r.C02.pass && r.C07.pass],
  ["N01", "破坏 hold=5 的 filled 计数（+1）→ C02 必须 FAIL",
    mutate(p => { p.scope.counts_by_hold["5"].filled += 1; }),
    r => r.C02.pass === false && r.C01.pass === true],
  ["N02", "破坏 hold=20 的 partial 计数（0→1）→ C02 必须 FAIL",
    mutate(p => { p.scope.counts_by_hold["20"].partial = 1; }),
    r => r.C02.pass === false && r.C01.pass === true],
  ["N03", "逐状态分组仍自洽但 total_orders +1 → C02 的两档合计等于 total_orders 分支必须 FAIL",
    mutate(p => { p.scope.total_orders += 1; }),
    r => r.C02.pass === false && r.C01.pass === false],
  ["N04", "破坏全量状态合计（filled +1）→ C01 必须 FAIL",
    mutate(p => { p.scope.counts_by_status.filled += 1; }),
    r => r.C01.pass === false],
  ["N05", "上游对账摘要出现违规（shares_identity=1）→ C07 必须 FAIL",
    mutate(p => { p.order_reconciliation.violations.shares_identity = 1; }),
    r => r.C07.pass === false],
];

let passed = 0;
for (const [id, label, payload, expect] of cases) {
  const res = { C01: checkOf(payload, "C01"), C02: checkOf(payload, "C02"), C07: checkOf(payload, "C07") };
  const ok = !!expect(res);
  if (ok) passed++;
  console.log((ok ? "PASS " : "FAIL ") + id + " " + label + " | " +
    ["C01", "C02", "C07"].map(k => k + "=" + (res[k].pass ? "PASS" : "FAIL")).join(" "));
}
console.log("NEGATIVE_CHECKS", passed + "/" + cases.length, "PAYLOAD_INTACT", JSON.stringify(P) === BASELINE_JSON);
process.exitCode = passed === cases.length ? 0 : 1;
