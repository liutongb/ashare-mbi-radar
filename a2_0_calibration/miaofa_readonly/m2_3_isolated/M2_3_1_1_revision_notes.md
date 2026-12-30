# M2.3.1.1 T09 测试契约与报告字段订正说明

- 范围：仅订正 M2.3.1 的 T09 测试调用方式与报告字段语义；**不修改已验收通过的 `m2_3_1_orchestrator.py` 实现**，不触碰妙法生产代码/缓存/锁/前端，不连接真实 TQ，不重启 8899。
- 保留：原 M2.3.1 提交 `5b6a221e64341b697123e194d500cd18c5e6f647` 及本地 `test_m2_3_1.py`、`M2_3_1_test_report.json`、`M2_3_1_fix_report.md` 均原样保留，未覆盖。
- 执行范围：只运行 T09（`test_m2_3_1_1_t09.py`），**1 PASS / 0 FAIL**；未重跑 T10/T11/T12，未重跑 M2.2/M2.3 全量测试。

## 一、调用契约订正

`_remove_owner_if_matches()` 的文档要求「调用方已持有 OS stage 锁」。原 T09 在 B 接管后直接调用它，虽能证明旧 token 不匹配时不删除新 owner，但不满足该内部函数的调用契约。

修订后 `test_m2_3_1_1_t09.py` 通过合法持锁路径验证：
1. `fh_holder, owner_holder = O3._acquire_stage_lock(d9)` 显式取得 OS stage 锁；
2. 在持锁保护下用 `O3._atomic_write_owner()` 写入 B 的新 owner（`B_legal_token`）；
3. 调用 `M31._remove_owner_if_matches(d9, 999999, "crashed_A")`，要求返回 `False` 且 B 的新 owner 存活；
4. `O3._release_stage_lock(d9, fh_holder, owner_holder)` 时 holder token 与 B 不一致，释放路径亦不得删除 B 的 owner；
5. 释放后复核 B 的新 owner 仍完整存在。

修复前竞争复现证据完整保留：M2.3 `_owner_active()` 在 `os.remove` 注入 B 新 owner 的竞争下 `before_fix_deleted_B=True`（误删 B 的新 token）；修复后 A 持探测锁期间 B 的 `_acquire_stage_lock()` 返回 `blocked=True`，旧 owner 恢复并记录 `stale_owner_recovered`。

## 二、报告字段语义统一

原 `M2_3_1_test_report.json` 中 `tests[0].detail.stale_delete_rejected = true`（语义为「已拒绝」），而 `audit.t09.stale_delete_rejected = false`（内部函数原始返回值 False，语义同为「已拒绝」），同名字段取值相反易造成误读。

新报告 `M2_3_1_1_T09_report.json` 在 `tests[0].detail` 与 `audit.t09` 两处统一为：

```json
{
  "stale_delete_returned_false": true,
  "new_owner_survived": true
}
```

| 字段 | 语义 | T09 实测 |
|---|---|---|
| `before_fix_deleted_B` | 修复前竞争注入是否复现「误删 B 新 owner」 | `true`（缺陷复现） |
| `b_probe.blocked` | A 持探测锁期间 B 的 `_acquire_stage_lock()` 是否被挡住 | `true` |
| `stale_owner_recovered` | 是否记录 `stale_owner_recovered` 事件（旧 token `crashed_A`） | `true` |
| `stale_delete_returned_false` | 合法持锁调用 `_remove_owner_if_matches()` 是否返回 `False`（拒绝删除） | `true` |
| `new_owner_survived` | B 的新 owner 在持锁期间与锁释放后是否均存活 | `true` |

## 三、结论

T09 的调用契约与报告字段均已订正且通过。M2.3 隔离工程阶段可据此关闭；真实 TQ 会话、全市场约 5200 只规模、前端四模块数据日展示与生产变更授权仍属独立后续事项。
