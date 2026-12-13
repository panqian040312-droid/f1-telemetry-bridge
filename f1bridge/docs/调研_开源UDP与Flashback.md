# 调研：开源项目的 UDP 遥测收发 与 Flashback 处理

> 调研时间：2026-12-13 · 只读调研，**未改任何代码** · 我们仓库 HEAD `5389fa1`
> 上游依据：EA 官方结构定义 + 8 个开源仓库的实际代码/文档（许可证与推送时间已逐个核实）

---

## 0. 三条结论

1. **收发层的差距不在协议，在"丢弃策略"**。成熟实现都做三件事：**逐包读 `packetFormat` 选布局**、**包长精确匹配否则丢**、**只解玩家槽位**。我们只做第一件的一半（读到了但没校验），第二件完全没做——这意味着一换成 2026 格式会**静默错位**而不是报错。
2. **Flashback 有三条流派，最成熟的那条根本不用帧号**。`rdgonzaga/f1-game-telemetry`（MIT）用 `FLBK` 事件里的 `flashbackSessionTime` 做"撤回目标"，把已完赛圈弹出成**不可变副本 + `LapReopened` 事件**，再把圈内采样按目标时间截断。我们用 `revision` 版本表，语义等价但更可追溯。
3. **许可证要当心**：`F1-25-Trace` 是 **AGPL-3.0**，`bobbythehuman` 是 GPL-3.0，`SlenderMan1978` 与 `pitwall` **没有许可证**（默认保留版权）。这四家只能读思路，**不能抄代码**。MIT 的只有 `rdgonzaga`、`volodymyr-fed`、`chrimp`、`MacManley`。

---

## 1. 调研对象（许可证 / 活跃度已核实）

| 仓库 | 语言 | 许可证 | 最近推送 | 星 | 对我们的价值 |
|---|---|---|---|---|---|
| `rdgonzaga/f1-game-telemetry` | Python | **MIT** | 2026-12-11 | 1 | ★★★★★ 唯一把 flashback + 存档加载 + 2025/2026 双格式都写清楚的实现 |
| `volodymyr-fed/F1Game.UDP` | C# | **MIT** | 2026-11-23 | 4 | ★★★★ 25.1.1 / 26.0.0 双版本结构定义，可交叉核对偏移 |
| `MacManley/f1-25-udp` | C++/ESP | **MIT** | 2026-07-06 | 16 | ★★★ 29 字节包头与 FLBK 事件码的独立佐证 |
| `chrimp/F1-25_UDP_Py` | Python | **MIT** | 2025-06-08 | 0 | ★★ 用 Construct 声明式解析，可看"另一种写法" |
| `SebastianGuevara/F1-25-Trace` | Python | **AGPL-3.0** | 2026-10-19 | 0 | ★★★ 位置驱动回退的思路（**代码不可抄**） |
| `bobbythehuman/F1-Game-Telemetry` | Python | **GPL-3.0** | 2026-02-12 | 0 | ★★ 官方规格 PDF/txt 的镜像库，查历史版本方便 |
| `yashbhal/pitwall` | Python | **无** | 2026-09-14 | 0 | ★★ "下游过滤"派：分析阶段丢弃 flashback 圈 |
| `SlenderMan1978/F1-25-UDP-Telemetry` | Python | **无** | 2026-01-07 | 0 | ★★ CSV 采集 + 轮胎退化拟合（k_0/k_1_lin/k_1_quad/k_2_quad） |

> 核实方式：GitHub API `/repos/{owner}/{repo}` 的 `license.spdx_id` 与 `pushed_at`。
> **无许可证 ≠ 免费**：默认版权保留，只能读，不能复制片段进我们的仓库。

---

## 2. UDP 收发层：各家怎么做

### 2.1 头部与格式选择（这是最该抄的一条）

`rdgonzaga` 的 `docs/udp-spec.md` 写得很直接：

> 29 字节包头，**两种格式完全一样**；`packetId` 在 byte 6 用来分发，**`packetFormat` 在 byte 0 选布局**。

| 偏移 | 类型 | 字段 | 备注 |
|---|---|---|---|
| 0 | u16 | `packetFormat` | 2025 或 2026，**逐包读** |
| 6 | u8 | `packetId` | 分发键 |
| 15 | f32 | `sessionTime` | |
| 19 | u32 | `frameIdentifier` | 回退时回退 |
| 23 | u32 | `overallFrameIdentifier` | **回退时继续计数** |
| 27/28 | u8 | `playerCarIndex` / `secondary` | 次级没开时 255 |

这套偏移与我们 `packets.py` 的 `HEADER = "<HBBBBBQfIIBB"` **逐字节一致**（29 字节），说明我们包头没问题。差的是**用法**。

### 2.2 包长当"丢弃门"

他们列了 2025/2026 全套包长的对照表（节选）：

| Id | 包 | 2025 | 2026 | 单车槽 2025 | 单车槽 2026 |
|---|---|---|---|---|---|
| 0 | Motion | 1349 | 1325 | 60 | 54 |
| 1 | Session | 753 | **926** | — | — |
| 2 | LapData | 1285 | 1399 | 57 | 57 |
| 3 | Event | **45** | 45 | — | — |
| 6 | CarTelemetry | 1352 | 1448 | 60 | 59 |
| 7 | CarStatus | 1239 | 1445 | 55 | 59 |
| 10 | CarDamage | 1041 | 1133 | 46 | 46 |
| 12 | TyreSets | 231 | 231 | — | — |
| 16 | CarTelemetry2 | — | **269** | — | — |

规则是：**长度对不上就丢**。这条比"读 packetFormat 就够"更硬——2026 的 Session 包 926 字节，落到我们按 753 布局的解析器里，不会抛异常，只会把每个字段读错位。

我们的现状：`packets.py` 里只有"长度不够就返回 None"（`len(data) < HEADER.size + XXX.size`），**没有"长度不符就丢"**。这是我认为最值得立刻补的一条。

### 2.3 缓冲区与读循环

| 做法 | 出处 | 说明 |
|---|---|---|
| `SO_RCVBUF` 显式放大并回读实际值 | 我们的 `bridge.py:2137-2138`（4 MB） | 已经做了，`getsockopt` 回读也对（Windows 会把请求值翻倍/截断） |
| 单线程专责 `recvfrom`，处理不阻塞收包 | 我们 `bridge.py` 收包线程 + 独立写盘线程（P1-4） | 已做；`rdgonzaga` 也是"recorder 线程独占 socket" |
| `recvfrom_into` + `memoryview` 减少拷贝 | 通用实践（多篇） | 60 Hz × 小包，收益有限；不构成瓶颈，暂不必改 |
| 只解玩家槽位：`29 + playerCarIndex * slot` | `rdgonzaga` | 我们**解全部 22 台车**，CPU 代价明显更高 |
| 解析耗时 | `rdgonzaga` 的 `tools/bench_parse.py` | 1.1–2.7 µs/已解析包，0.15 µs/丢弃包；60 Hz 每帧约 6 µs |

> 我们的实测：整份 raw 回放 P95 = 0.073 ms/包（≈73 µs），比他们慢一个数量级。原因不是 Python 慢，是**我们每次都解 22 台车 + 建一堆 dict**。这条是"想省 CPU 时"的现成优化点，但不紧急。

### 2.4 双格式支持的代价（2026 Season Pack）

`rdgonzaga` 的差异清单（会影响我们的字段语义）：

| 变化 | 影响 |
|---|---|
| 24 台车（原 22） | 所有 per-car 包变长，槽位偏移全变 |
| CarTelemetry 的 `engineTemperature` u16→u8 | 槽 60→59 字节 |
| CarStatus 插入 `ersHarvestLimitPerLap`(f32) | 槽 55→59 字节 |
| ERS 模式 3：2025=Overtake，2026=**Boost** | 播报用词要按格式切换 |
| Session 追加 active aero / DRS 区 / 反应时间 | 753→926 |
| 新增 CarTelemetry2（包 16） | 2026 独有 |
| `formula` 13 = F1 26 | 新车种 |

**结论**：我们目前只支持 2025。这不是缺陷，但**必须加一道"格式不符就大声警告"的闸**，否则用户切到 2026 那天会得到一堆"看起来正常但全错"的数据。

---

## 3. Flashback：三条流派

### 3.1 流派 A：事件 + 目标时间（`rdgonzaga`，MIT，最成熟）

核心三段代码（原文摘录）：

```python
def _rewind(self, target_session_time: float) -> None:
    session = self.session; lap = self.lap
    # Reopen laps that closed after the target; the lap that followed them never happened.
    while session.laps and session.laps[-1].end_session_time > target_session_time:
        lap = session.laps.pop().reopened()
        self._closed_lap_number = None
        self.on_event(LapReopened(session, lap))
    if lap is not None:
        lap.samples.truncate_from(target_session_time)
    self.lap = lap
    self._last_lap_time_ms = None   # 回退前发出的圈速可能含被撤销的圈
    self._history = ()
```

```python
def reopened(self) -> Lap:
    """A copy to keep driving after a flashback, leaving the completed lap as it was reported."""
    return Lap(self.number, self.start_session_time, invalid=self.invalid,
               start_distance=self.start_distance, end_distance=self.end_distance,
               sector1_ms=self.sector1_ms, sector2_ms=self.sector2_ms,
               samples=self.samples.copy())

def truncate_from(self, session_time: float) -> None:
    """Drop every sample at or after `session_time`."""
    cut = bisect_left(self.session_time, session_time)
    if cut < len(self.session_time):
        for column in self.columns():
            del column[cut:]
```

要点：
- **只用 `FLBK` 的 `flashbackSessionTime`**，**不用帧号**（他们的 tracker 里 `frameIdentifier` / `overallFrameIdentifier` 一次都没出现）。
- 已完赛圈：**弹出 + 生成不可变副本重开** → 保证"报出去的圈不篡改"，同时"同一圈号可以再跑一遍"。
- 圈内样本：按时间二分截断。
- 兜底 1：**圈号变小**（丢包没收到 FLBK）→ 同样走 `_rewind(session_time)`。
- 兜底 2：**任意 `sessionTime` 不前进** → 截断重叠样本（"游戏可能比宣告的目标早恢复"）。
- 存档加载：`SEND` → 新 UID → `sessionTime` 比 SEND 时小 **且** 同赛道/同类型/同总圈数 → 当回退处理，再用首条 `LapData` 的 `lap_distance` 与历史样本比对（**10 m 容差**），防止"另一场比赛的同长度存档"被误判成回退。

### 3.2 流派 B：位置驱动（`F1-25-Trace`，**AGPL-3.0**，只可读思路）

```python
# flashback / rewind / reset: drop samples past the new position, and re-seed validity from this frame —
# "restart lap" wipes the game's invalid flag (same lap number, fresh valid run),
# while a plain flashback keeps it set, so the frame itself is the truth
while samples and samples[-1][1] >= cl.lap_distance:
    samples.pop()
buf.invalid = bool(cl.invalid)
```

用 **`lap_distance` 回退**当判据，把"距离已经超过当前车位置"的采样全弹掉；`invalid` 用当帧重新播种。
优点：不依赖事件包是否收到；缺点：只在"有距离"的包上有效，且不适合只做圈级统计的场景。

### 3.3 流派 C：下游过滤（`pitwall`，无许可证）

不修时间线，直接在分析阶段丢：

> `src/corner_detector.py` … discards passes that are not real attempts (**spins, flashbacks, pit laps**).

适合"只做单项分析（刹车点）"的工具，不适合我们（要发播报、要落库）。

### 3.4 历史背景（值得记一笔）

F1 2023 之前，官方数据里**没有任何字段能可靠识别回退**。EA/Codemasters 论坛的原始讨论（2023-03）：

> "…when a flashback occurs, both `m_sessionTime` and `m_frameIdentifier` wind back … making it impossible to detect in a reliable way the event (e.g. if the FLBK event is lost or arrives out-of-order)."

Codemasters 的回复确认新增字段就是为此：

> "In the case of flashbacks, the new variable will hopefully do what is required."

那个"new variable"就是 **`m_overallFrameIdentifier`**。所以：**帧号不是用来判回退的，是用来当"不会回退的墙钟"的**。

### 3.5 我们的现状（已实测）

| 能力 | 我们的做法 | 评价 |
|---|---|---|
| 同圈回退 | `FLBK` 标志 + `st` 回退 >0.5 s → 重置圈上下文、重开同圈 | 与流派 A 等价（我们不用目标时间，靠"下一帧发现"） |
| 跨圈回退 | 圈号变小 → 撤销已封圈（`LapInvalidated` + `revision`） | 比 A 更可追溯：A 是"弹出 + 副本"，我们是"版本表" |
| 跨 2 圈以上 | 进 `FlashbackAnomaly` 保护模式，**不自动覆盖** | 保守，需实测确认是否符合预期 |
| 目标字段 | **未解**（只留 12 字节 hex） | 缺口，见 `改进方案_Flashback.md` |
| 圈号变小兜底 | 有 | 同 A |
| 时间不前进截断 | 有（0.5 s 阈值） | A 是"任意不前进都截断"，我们更粗 |
| 存档加载 | **未处理**（会当成换场） | 若用户用 mid-session save，会分裂成多场（`rdgonzaga` issue #62 有完整包级特征） |

---

## 4. 跨仓库一致、且我们实测印证过的游戏行为

| 行为 | 来源 | 我们的实测 |
|---|---|---|
| `FLBK` 事件包头仍是**回退前**的 fid/st | `rdgonzaga` 文档 | 包 13650：fid=1679、st=23.942，载荷却是 1146/15.054 ✔ |
| 恢复后 `fid` 从目标重开、`ofid` 继续 | 同上 | 13651 起 fid=1146、ofid=1679 不变 ✔ |
| 游戏可能比宣告目标**早最多 1 s** 恢复 | 同上 | 我们实测差 2 ms（这一例），未见早 1 s |
| 可以**链式回退**（连续多次，fid 递减） | 同上 | 维加斯一练 31 次，密集处 fid 连续递减 ✔ |
| 回退会**撤销车损**（前翼 44% → 0%） | 同上 | 未验证（待 raw） |
| 跨线回退会让 `currentLapNum` 减小 | 同上 | 未验证（库里无样本） |
| **完赛时 `currentLapNum` 不再增加**，只有 `lastLapTimeInMS` 变 | 同上 | 我们已按 `resultStatus=完赛` 封圈（`lapctx.py:703`），覆盖了这条 |
| 暂停期间**完全不发包**，不能用"无包"判结束 | 同上 | 交接文档里红旗 `sessionTime` 跳变即为同类现象 |
| 菜单会发 `sessionUID=0` 的包 | 同上 | 我们已按 uid=0 处理（交接文档 §8） |
| 包长不符就丢 | `rdgonzaga` | **我们没做**（只有"长度不够"） |
| 只解玩家槽位即可 | 同上 | 我们解全 22 台，CPU 高一个数量级 |

---

## 5. 对我们桥的启示（按 成本 / 收益 排序，仍不改代码）

| 优先级 | 事项 | 成本 | 收益 | 依据 |
|---|---|---|---|---|
| P0 | **包长精确匹配否则丢 + 计数** | 1 个 `dict` + 十几行 | 立刻挡住 2026 格式静默错位；也让"坏包"变成可观测指标 | §2.2 |
| P0 | `parse_header` 交出 `ofid`、`parse_event` 解 `FLBK` 目标 | 11 行 | 回退从"猜"变"知道" | 见 `改进方案_Flashback.md` |
| P1 | 回退统一成 `_on_rewind(target_st, target_fid)`，各模块挂上去 | 中 | 现在 5 处分散清理，漏一个就状态不一致 | §3.1 |
| P1 | 用 `ofid` 区分"包头重置（fid/ofid→0）"与真回退 | 小 | 已实测有 1/7 次误判风险 | 上一份文档 §2.4 |
| P2 | 存档加载识别（`SEND`+新 UID+时间倒流+同赛道圈数+距离 10 m） | 中 | 用 mid-session save 时不再裂成多场 | §3.1 |
| P2 | `lap_distance` 兜底判据 | 小 | 事件包丢失时的第二道保险 | §3.2 |
| P3 | 只解玩家槽位 | 中 | P95 从 73 µs 降下来 | §2.3 |
| 不建议 | 引入 Construct 重写解析 | 大 | 收益只是"写法好看"，现有 struct 已经够快 | `chrimp` 自己也说 "bit messy" |
| 不建议 | 抄 `F1-25-Trace` / `pitwall` 代码 | — | **许可证不允许**（AGPL / 无许可证） | §1 |

---

## 6. 未验证 / 待补数据

1. **`FLBK` 是否永远发**：`rdgonzaga` 有"丢包时靠圈号兜底"的分支，说明他们认为不可靠。我们需在一份**高丢包** raw 上统计 `FLBK` 命中率（可人为丢 5% 包回放）。
2. **跨线回退**：库里零样本，需刻意练习一次。
3. **车损撤销**：`rdgonzaga` 说回退会把前翼损伤还原，我们的 `CarDamage` 台账是否也会被"旧值覆盖"污染，未验证。
4. **2026 格式**：一旦切换，我们所有偏移作废，必须重新核对官方 2026 附件 + `F1Game.UDP` v26.0.0。
5. **存档加载**：我们完全没处理，是否有必要取决于用户是否用 mid-session save。

---

## 7. 参考清单（可点开核对）

| 内容 | 链接 |
|---|---|
| 官方规格（EA 论坛，含 2025/2026 附件） | https://forums.ea.com/blog/f1-games-game-info-hub-en/ea-sports%E2%84%A2-f1%C2%AE25-udp-specification/12187347 |
| 协议与游戏行为笔记（MIT，本次引用最多） | https://github.com/rdgonzaga/f1-game-telemetry/blob/main/docs/udp-spec.md |
| 回退实现（MIT） | https://github.com/rdgonzaga/f1-game-telemetry/blob/main/f1telemetry/tracker.py |
| 存档加载裂成多场的完整包级特征（issue #62） | https://github.com/rdgonzaga/f1-game-telemetry/issues/62 |
| 位置驱动回退（AGPL-3.0，仅读思路） | https://github.com/SebastianGuevara/F1-25-Trace/blob/main/f1trace/recorder.py |
| 双格式 C# 结构参考（MIT） | https://github.com/volodymyr-fed/F1Game.UDP |
| 微控制器侧解析（MIT） | https://github.com/MacManley/f1-25-udp |
| 官方规格历史镜像（GPL-3.0） | https://github.com/bobbythehuman/F1-Game-Telemetry |
| 下游过滤派（无许可证） | https://github.com/yashbhal/pitwall |
| CSV 采集 + 退化拟合（无许可证） | https://github.com/SlenderMan1978/F1-25-UDP-Telemetry |
| Flashback 检测的历史讨论（EA 论坛） | https://forums.ea.com/discussions/-/-/8418481 |
