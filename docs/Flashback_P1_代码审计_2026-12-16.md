# Flashback P1 代码审计（2026-12-16）

审计基线：`4ef38803b245a214e7c1093eac3bec5d747f0262`。审计对象：`f1bridge/bridge.py`、`lapctx.py`、`rivals.py`、`packets.py` 和 `tests/test_rewind_detect.py`。基于 GitHub 提交差异及关键调用链静态检查；未独立运行测试或真实 RAW 回放。以下区分代码确认事实与待复现风险。

## 总结

新增 `overallFrameIdentifier` 交叉验证、帧号/时间/圈内距离回跳兜底、统一 `_on_rewind()`、`RIVALS.on_rewind()`，方向合理。主要风险在于：**FLBK 到达时，目标圈号可能尚未由 LapData 确认，而对手历史已经按旧圈号裁剪；随后 lapctx 回声又可能被 0.5 秒去重跳过。**

## 审计发现

### P1-A：跨圈回退的目标圈号时序风险（待复现）

`bridge.on_packet()` 收到 FLBK 后调用 `_on_rewind("FLBK", target_fid, target_st)`，未传 `lap_now`。`_on_rewind()` 因此使用 `LAPCTX.lap` 并调用 `RIVALS.on_rewind(lap_now)`。但 FLBK 事件包可能先于回退后的 LapData 到达，`LAPCTX.lap` 仍为回退前圈号。例如第 12 圈回退至第 10 圈，按 12 裁剪会保留应撤销的未来历史；稍后的 lapctx 事件若在 0.5 秒内到达，又会被跳过。

**建议**：分两阶段处理。FLBK 到达立即清除 TRACE、LOG、丢帧基准及播报缓存，同时记录场次和目标帧/时间；待回退后有效 LapData 确认目标圈号，再裁剪 RIVALS。去重不能跳过尚未完成的第二阶段。补跨圈 FLBK 先到、LapData 后到的集成测试，并断言历史数据内容。

### P1-B：仅按 0.5 秒墙钟去重（待复现）

`_on_rewind()` 当前对 `source == "lapctx"` 且距上次清理不足 0.5 秒的事件直接返回。它没有验证是否属于同一次回退。若短时间内两次真实回退且第二次 FLBK 丢失，可能吞掉第二次 lapctx 通知；同一次回声延迟超过 0.5 秒也可能重复清理。

**建议**：按 sessionUID、目标帧/时间或时间轴区间识别回退，时间窗口只作为辅助。测试两次不同回退间隔 <0.5 秒，以及同一回声延迟 >0.5 秒的情况。

### P2-A：FLBK 目标字段未进入事件历史（代码确认）

`packets.parse_event()` 已返回 `flashbackFrameId`、`flashbackSessionTime`，但 `bridge.on_packet()` 构造 `STATE["events"][...]["d"]` 的字段白名单未包含这两个键。虽然新版 `STATE["lastRewindTarget"]` 能保存最近目标，却不能替代完整事件历史。

**建议**：在事件白名单增加两个字段；按需要保存 sessionUID 和 overallFrameIdentifier。测试连续多次 FLBK 的历史记录。

### P2-B：UDP 格式闸在包体解析后才生效（代码确认）

`packets.parse_packet()` 计算 `formatOk` 后仍继续使用 2025 布局解析包体；直到 `bridge._reject_packet()` 才拒绝。错误格式的包可能造成额外工作或解析异常；本次没有复现异常。

**建议**：在不改变 `(pid, dict)` 返回契约的前提下，对不支持格式只返回包头、长度及格式诊断字段，跳过包体解析。保留 RAW 归档和告警。

### P2-C：lapDistance 低距离回退盲区（设计权衡）

`_dist_rewound()` 的 `d < self._last_dist - 50 and d > 100` 会漏掉如 200 m → 80 m 的距离回跳；但 FLBK、fid、sessionTime 仍可能兜底。由于 `d > 100` 用于排除正常过线回卷，**不建议未经真实 RAW 验证直接移除**。补低距离回退、正常过线、圈号晚更新和场次重置测试。

## 验收矩阵

| 场景 | 预期 |
|---|---|
| 同圈 FLBK | 清理一次，旧圈内缓存不残留 |
| 跨圈 FLBK 先于 LapData | 最终按目标圈号清理对手历史 |
| FLBK 丢包，fid/st/dist 兜底 | 正确识别并完整清理 |
| 同一次 FLBK + lapctx 回声 <0.5 秒 | 不重复计数，但目标圈裁剪必须完成 |
| 两次不同回退 <0.5 秒 | 两次均被处理 |
| 同一次回声 >0.5 秒 | 不重复清理 |
| fid/ofid 同时归零、正常过线 | 不误判 |
| 2026 格式且包长与 2025 相同 | 不按 2025 包体解析，RAW 仍保留 |
| 连续两次 FLBK | 事件历史各有目标帧/时间 |
| 200 m → 80 m | 验证其他判据能否兜底 |

## 测试证据与限制

提交记录报告：`test_rewind_detect.py` 20/20，带真实 RAW 22/22，`replaytest.py` 6/6，Flashback 协议测试 20/20；删除 FLBK 事件包后，巴西站同圈回退检出数从旧版 1 次提升至新版 12 次。这些是仓库所报告结果，**本次未独立执行**。

建议先补上述失败用例，再调整两阶段清理与去重，随后补事件字段、前移格式闸，最后运行 `python replaytest.py`、`python tests/test_flashback_protocol.py`、`python tests/test_rewind_detect.py --real-raw` 和项目既有自检。不要未经验证修改 `RIVALS.on_rewind()` 中 `>` 与 `==` 的圈号语义；优先核实传入的圈号是否代表目标时间轴。

**结论**：检测能力明显改善，但“检测到回退”和“确认目标圈并清理历史”之间仍需闭环。P1 项是高优先级待复现风险，不应在未验证前称为已发生的生产故障。
