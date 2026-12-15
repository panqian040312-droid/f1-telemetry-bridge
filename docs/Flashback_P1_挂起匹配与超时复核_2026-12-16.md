# Flashback P1 复核：挂起匹配、超时恢复与状态机不变量

> 日期：2026-12-16  
> 审计基线：`65a7f1473c3d8fdebf6d6d6ac66d64d988a3933b`  
> 范围：`f1bridge/bridge.py` 的 `_REWIND_PENDING`、`_pending_score`、`_take_pending`、`_on_rewind`；`lapctx.py` 的回退事件字段；相关回归测试。  
> 性质：只读静态复核，**未独立运行测试或真实 RAW**。本报告所述风险是待验证边界，不应直接标为已复现生产 Bug。

## 1. 当前实现与已解决的问题

最新提交将单槽挂起状态改为队列（上限 16、TTL 10 秒），并在 `lapctx` 回退事件中增加恢复帧号 `fid`。匹配使用场次 UID、恢复时间与目标时间的区间差，并将目标帧号作为候选排序依据。这解决了后一个 FLBK 覆盖前一个挂起的结构性问题，也增强了同一弯道反复回退时的区分能力。

当前评分核心：

```python
if pst is not None and event_st is not None:
    dd = event_st - pst
    if not (-0.5 <= dd <= 5.0):
        return None
elif age > 2.0:
    return None
fid_rank = 1
if pfid is not None and event_fid is not None:
    df = event_fid - pfid
    if 0 <= df <= 600:
        fid_rank = 0
return (fid_rank, abs(dd) if dd is not None else 999.0,
        -float(pend.get("at") or 0.0))
```

## 2. 待验证问题

### P1-C：帧号不吻合的候选仍可被消费（潜在错误关联）

`fid_rank=1` 只是降级排序，不会拒绝候选。只要 UID、时间窗口及 TTL 满足条件，即使 `event_fid < target_fid`，或差值大于 600，候选仍可被 `_take_pending` 消费。

**可构造反例**：挂起 A（fid=5000, st=80.0）、B（fid=4500, st=79.8）；恢复事件（fid=4503, st=80.1）优先匹配 B。若随后另一个恢复事件（fid=4505, st=80.2）到来，剩余 A 的 `df=-495`，但时间仍落在许可区间；若无其他候选，A 仍可能被消费。这里的事件顺序是故障注入示例，**尚未证明游戏会自然产生这种序列**。

**建议**：先新增“只有时间匹配、帧号明确矛盾”的测试，断言不能悄悄错误关联。区分“缺失帧号”（允许退回时间匹配）和“帧号存在但矛盾”（优先拒绝或标记为 ambiguous/pending）。不要直接把所有负帧差无条件拒绝：需考虑包头重置、不同时间轴与游戏真实 RAW。可以把匹配结果设计为 `confirmed / ambiguous / unmatched`，对 ambiguous 保留挂起并记录诊断，直到有更多证据或超时。

### P1-D：挂起 TTL 使用墙钟，暂停后确认可能被视为独立回退

`_REWIND_PENDING_TTL=10.0` 以 `time.time()` 计时；游戏暂停或进入菜单时，SessionTime 可能不推进，而墙钟继续。若 FLBK 后超过 10 秒才收到用于确认目标圈号的 LapData，挂起项会被视为过期；随后 lapctx 检出的回退可能进入“独立回退”路径，造成回退计数或缓存清理重复。**是否会发生取决于实际 UDP 发送与游戏暂停行为，本次未复现。**

**建议**：故障注入 FLBK → 暂停 15 秒 → LapData，检查 `STATE["rewinds"]`、`flashbacks`、`lastRewindTarget`、RIVALS 裁剪次数及缓存清理次数。考虑将“时间轴身份确认”与“挂起内存回收”分离；过期时保留有限的最近 FLBK 身份摘要，或使用游戏时间/状态辅助判断。必须给挂起内存设置容量和寿命上限，不能为了修复暂停问题无限延长 TTL。

### P2-D：挂起队列容量溢出和超时可观察性

队列超过 16 条时直接删除最早项，`_take_pending` 清理过期项时也直接丢弃。当前差异中未看到对这两类丢弃的独立计数或诊断。建议补 `pendingExpired`、`pendingEvicted`、`pendingAmbiguous` 等计数（或同等日志），以便区分 FLBK 丢失、匹配失败、TTL 过期和队列溢出。优先确认现有监控接口是否已经暴露等价信息，避免重复实现。

## 3. 状态机不变量（建议作为长期验收目标）

1. **唯一计数**：一次真实回退最多计入一次 `rewinds`；同一 FLBK 的 lapctx 确认不得重复计数。
2. **最终裁剪**：跨圈回退目标圈号一经确认，RIVALS 不得保留被撤销时间轴的未来历史。
3. **身份隔离**：不同 sessionUID 或互相矛盾的目标证据不得被强行关联。
4. **可恢复性**：FLBK 丢失、LapData 延迟、暂停/恢复、队列溢出时不得无限挂起或静默污染状态。
5. **可观察性**：每次匹配、独立回退、过期、驱逐、歧义均可通过测试或诊断追踪。

## 4. 建议补充的测试

| 测试 | 输入/注入 | 验收 |
|---|---|---|
| 帧号矛盾 | 仅剩 A(fid=5000)，恢复 fid=4505，时间吻合 | 不得无诊断地消费 A |
| 帧号缺失 | `event_fid=None`，UID 与时间吻合 | 按既定降级策略匹配 |
| 近目标多回退 | A/B 的 st 相近、fid 不同 | 匹配正确且不重复消费 |
| 暂停超时 | FLBK → 墙钟 +15s → LapData | 不重复计数，最终正确裁剪 |
| 延迟回声 | 同一回退的确认晚于 TTL | 不重复清场或统计 |
| 队列溢出 | 连续 17 条 FLBK | 明确驱逐策略及计数 |
| 场次切换 | 旧 UID 挂起，新 UID 确认 | 不跨场次匹配 |
| 包头重置 | fid/ofid 同归零 | 不误判真实回退 |
| 真实 RAW 对照 | 巴西、维加斯已有样本 | 原有回退事件序列不退化 |

测试不应只断言返回值和计数，也要核对 `RIVALS.cars` 的 `laps/stops/ts` 实际内容，以及 `lastRewindTarget` 与事件历史的关联。

## 5. 实施顺序与约束

先写失败用例并记录当前行为，再根据真实 RAW 和状态机不变量决定是严格拒绝、保留 ambiguous 状态，还是调整排序。不要在缺乏证据时随意收紧 `[-0.5, +5.0]` 的时间窗口或 `0..600` 的帧号窗口；这些参数已有项目实测背景。完成后运行 `tests/test_rewind_detect.py`（含 `--real-raw`）、`tests/test_flashback_protocol.py`、`replaytest.py`、`lapctx.py --selftest`、`rivals.py --selftest`、`selftest.py` 与 `lint.py`，保留输出和提交 SHA。

提交 `65a7f14` 自述测试为回退 47/47（真实 RAW 49/49）、协议 29/29、replaytest 6/6 及其他自检通过；**本次审计未独立复验**。

**结论**：队列与帧号排序是正确的增强方向。下一步应从“增加规则”转为验证错误关联、超时恢复和状态机不变量，避免把尚未复现的边界风险当成已确认故障。
