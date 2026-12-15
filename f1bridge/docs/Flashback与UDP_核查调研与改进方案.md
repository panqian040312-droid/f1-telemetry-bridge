# Flashback 与 UDP 收发：核查 · 调研 · 改进方案

> 版本：**2026-12-16（v2）** · 核查/调研基线 `5389fa1` → P0 落地 `9757b99` · 游戏 F1 25，UDP Format **2025**
> 性质：§1–§6 写于 12-13（核查+调研）；**§7 的 P0-1…P0-4 已于 12-16 落地**（见 §7.0 落地记录），P1/P2 仍是待批方案。所有结论都带证据；证据不足的写"待 raw 验证"。
> 合并自两份过程文档（`改进方案_Flashback.md`、`调研_开源UDP与Flashback.md`），旧文档已删除，以本文为准。

---

## 目录

- [0. 摘要：三句话 + 我的理解](#0-摘要三句话--我的理解)
- [1. 方法与来源](#1-方法与来源)
- [2. 协议事实](#2-协议事实)
- [3. 我的理解：一次回退在数据流里到底发生了什么](#3-我的理解一次回退在数据流里到底发生了什么)
- [4. 实测证据](#4-实测证据)
- [5. 开源项目：三条流派与许可证](#5-开源项目三条流派与许可证)
- [6. 当前实现逐项对照](#6-当前实现逐项对照)
- [7. 改进方案（含代码草案与步骤）](#7-改进方案含代码草案与步骤)
- [8. 待验证清单](#8-待验证清单)
- [9. 参考链接](#9-参考链接)

---

## 0. 摘要：三句话 + 我的理解

**三句话**

1. **协议没问题，问题在两头**：我们没把官方白送的两个回退目标字段解出来（`overallFrameIdentifier` 解出来又丢掉、`FLBK` 的目标帧/目标时间只留了 hex）；另外回归测试自己把 uid 算错了，两个"失败"是假警报。**（12-16 已全部修掉：`9757b99`；`replaytest` 首次 6/6；此前我说"没有长度闸"也是错的——`sizeOk`/`_reject_packet` 早就存在，缺的是格式闸）**
2. **回退的真实语义是"时间轴回卷 + 墙钟不回卷"**：`fid`（模拟帧）退回去，`ofid`（总帧号）冻住不动，`FLBK` 事件告诉你退到哪一帧、哪个 sessionTime。所以判回退以**事件**为准，**帧号不能单独当判据**。
3. **开源里最成熟的一条路根本不用帧号**：`FLBK → 目标 sessionTime → 把已完赛圈弹成不可变副本重开 → 圈内采样按时间截断`。我们用的是 `revision` 版本表，语义等价、更可追溯，但缺"目标时间"和"存档加载"这两块。

**我的理解（一句话版）**

> 玩家按回退，游戏做的不是"撤销刚才那几秒"，而是**把整场时间轴退到一个旧快照，然后从那里重新往前跑**。旧快照之后跑出来的所有数据——圈速、分段、胎温、油量、车损、罚时——全部作废；同一圈号会被**第二次**跑一遍。所以数据层面对回退的正确反应永远是两件事：**把作废的东西标掉**（而不是删掉，留着可追溯），**把进行中的那段截断**（而不是拼起来）。

---

## 1. 方法与来源

| 来源类型 | 具体用它干什么 | 可信度 |
|---|---|---|
| EA 官方 UDP 结构定义（含 2025 / 2026 附件） | 字段名、类型、字节布局 | 最高（第一手） |
| 8 个开源仓库的实际代码/文档 | 别人的实现选择、踩过的坑、许可证约束 | 中（可交叉验证） |
| 我们自己的 6 GB raw（含 51 个真实 `FLBK`） | 逐字节验证布局与行为 | **最高（实测）** |
| 仓库代码逐行核对 | 现状与差距 | 最高 |
| 回归测试实跑 | 真实失败断言 | 最高 |

验证过的东西不写"据说"。本文出现的每个偏移、每个数字，都能在 §4 找到出处。

---

## 2. 协议事实

### 2.1 包头（29 字节，两种格式完全相同）

| 偏移 | 类型 | 字段 | 备注 |
|---|---|---|---|
| 0 | u16 | `m_packetFormat` | **2025 或 2026，逐包读** |
| 2 | u8 | `m_gameYear` | 25 |
| 3 | u8 | `m_gameMajorVersion` | |
| 4 | u8 | `m_gameMinorVersion` | |
| 5 | u8 | `m_packetVersion` | 我们实测恒为 1 |
| 6 | u8 | `m_packetId` | 分发键（**不是偏移 5**，交接文档记过这个坑） |
| 7 | u64 | `m_sessionUID` | |
| 15 | f32 | `m_sessionTime` | 回退时**回卷** |
| 19 | u32 | `m_frameIdentifier` | 回退时**回卷**到目标帧 |
| 23 | u32 | `m_overallFrameIdentifier` | **"doesn't go back after flashbacks"** |
| 27 | u8 | `m_playerCarIndex` | |
| 28 | u8 | `m_secondaryPlayerCarIndex` | 未使用时 255 |

我们 `packets.py` 的 `HEADER = "<HBBBBBQfIIBB"` 与之**逐字节一致**，包头本身没有错。

### 2.2 `FLBK` 事件（包 3，总长 45 字节）

```
29 包头 + 4 事件码("FLBK") + 12 联合体
```

联合体定义（官方结构原文）：

```c
struct {
    uint32 flashbackFrameIdentifier;   // Frame identifier flashed back to
    float  flashbackSessionTime;       // Session time flashed back to
} Flashback;
```

即：**目标帧 @ 偏移 33（u32），目标时间 @ 偏移 37（f32），最后 4 字节未使用（恒 0）**。

### 2.3 2025 与 2026 的差别（决定"要不要加格式闸"）

| 项 | 2025 | 2026 |
|---|---|---|
| 单车数 | 22 | **24** |
| Session 包 | 753 | **926** |
| CarTelemetry 槽 | 60 | 59（`engineTemperature` u16→u8） |
| CarStatus 槽 | 55 | 59（插入 `ersHarvestLimitPerLap` f32） |
| 新增包 | — | CarTelemetry2（id 16，269 字节） |
| ERS 模式 3 | Overtake | **Boost** |
| `formula` | 0/2 | 新增 13 = F1 26 |

> 这些数字来自 `rdgonzaga/f1-game-telemetry` 的 `docs/udp-spec.md`（MIT），并由其 `tests/test_fixtures.py` 拿真实录像验证过。**这是"换格式就静默错位"的直接原因**：926 字节的 Session 包进我们按 753 布局的解析器，不会抛异常，只会每个字段都读错位。

---

## 3. 我的理解：一次回退在数据流里到底发生了什么

### 3.1 逐包时序（巴西 10-25，包 13650 附近真实数据）

```
包13647  pid=3  fid=1679  ofid=1679  st=23.942  BUTN
包13648  pid=3  fid=1679  ofid=1679  st=23.942  BUTN
包13650  pid=3  fid=1679  ofid=1679  st=23.942  FLBK   ← 事件包本身还是"回退前"的帧
         └ payload: 目标帧=1146, 目标时间=15.054
包13651  pid=3  fid=1146  ofid=1679  st=23.942  BUTN   ← fid 立刻掉到 1146，ofid 不动
包13652  pid=1  fid=1146  ofid=1679  st=15.052  ...    ← 再隔一帧，st 才真的退回 15.05
包13653  pid=7  fid=1146  ofid=1679  st=15.052  ...    ← 从这里开始是"新时间线"的数据
```

读出来的四条：

| 观察 | 含义 |
|---|---|
| 事件包自己带的是**旧** fid/st | 不能用"这一包的时间"当回退目标，必须用**载荷**里的目标值 |
| `fid` 在 1 个包内就掉到目标值 | 它是最快的信号，但**只代表"模拟帧"**，不代表时间轴 |
| `st` 要晚 2–4 个包才更新 | 它是最慢的信号，我们现在的 0.5 s 阈值就是等它 |
| `ofid` 冻在 1679 不动 | **它是唯一"不会回卷"的墙钟**，可以用来区分"真回退"与"包头重置" |

### 3.2 为什么"那一圈仍然是一圈合法的整圈"

这正是上一轮你纠正我的地方，现在有数据了：回退后游戏从线下重新计满一圈，跨线时给的是**完整圈速**，`currentLapInvalid` 也不一定置位。

- 巴西正赛 13 次 `FLBK`，库里 **0 个 invalid 圈**；
- 巴西正赛2 7 次、维加斯正赛 12 次，同样 **0 invalid**；
- 同一圈可能被游戏发两条记录（一条 invalid，或两条都有效、差 30–40 ms，例：L8 = 78.198 / 78.162），我们去重时留最后一版。

**所以"回退会毁掉数据"是错的；它会毁掉的是"回退前那一版的成绩"，而重跑出来的那一版是真实成绩。**

### 3.3 为什么不能只靠"帧号变小"

真实反例（同一份巴西 raw）：

| 指标 | 数值 |
|---|---|
| `FLBK` 事件 | 13 |
| 帧号明显回退（`fid` 掉 >5） | **14** |
| 多出来的那一次 | 包 3663：`fid 597→0`、`ofid 597→0`、**`st` 一点没变（4.23→4.23）** |

维加斯那份更明显：31 次事件 vs 37 次帧号回退，多出的 6 次全是 `ofid → 0`。

**结论**：`fid` 回退 + `ofid` 也归零 + `st` 不变 = **包头重置**，不是回退。判据必须是「事件为准 + `ofid` 不减 + `st` 后退」的组合。

### 3.4 为什么 `overallFrameIdentifier` 会被发明出来

2023 年 3 月 EA 论坛的原始讨论（F1 22 时期）：

> "…when a flashback occurs, both `m_sessionTime` and `m_frameIdentifier` wind back … making it impossible to detect in a reliable way the event (e.g. if the FLBK event is lost or arrives out-of-order)."

Codemasters 回复：

> "In the case of flashbacks, the new variable will hopefully do what is required."

那个 "new variable" 就是 `m_overallFrameIdentifier`。**它的用途是当墙钟，不是当回退检测器。** 这解释了我们实测到的"回退时它冻结、不减小"。

---

## 4. 实测证据

### 4.1 协议布局：13 个真实事件逐个对上

数据：`raw/raw_20261025_151531_00.bin`（巴西，10-25 正赛），解析 `pid==3` 且 `data[29:33]==b"FLBK"`。

| 包序 | 事件时 fid | 事件时 st | 载荷 u32 | 载荷 float | 事件后 fid | 事件后 st |
|---|---|---|---|---|---|---|
| 13650 | 1679 | 23.942 | **1146** | **15.054** | 1146 | 15.052 |
| 47204 | 4239 | 63.076 | **3622** | **52.780** | 3622 | 52.850 |
| 92909 | 11416 | 181.743 | **10555** | **167.381** | 10555 | 167.430 |
| 197160 | 28666 | 460.827 | **27821** | **446.736** | 27821 | 446.7xx |
| 225081 | 32516 | 525.049 | **31638** | **510.406** | 31638 | 510.4xx |
| 234634 | 33247 | 537.256 | **32366** | **522.562** | 32366 | 522.5xx |

吻合度：`u32` **精确等于**事件后首个包的 `fid`（**44/44 全量复核：巴西 13 + 维加斯 31，全部在 1 个包内命中**）；末 4 字节恒 0。

`float` 的更正（12-16 全量统计，此前只测第一例说"差 2 ms"，不准）：
- 13 个巴西事件：恢复后首个新 `st` = 目标 +0.025~+0.069 s（一例 −0.002）；
- 31 个维加斯事件：26 个在 +0.016~+0.078 s，**5 个在 +2.405~+2.458 s**（成簇）；
- 没有一例早于目标。
⇒ `flashbackSessionTime` 只能当**下界 + 量级**，不能当"恢复瞬间的精确时间"；实测包 13650 的 2 ms 只是巧合。

### 4.2 `ofid` 的单调性

| 文件 | `FLBK` | `fid` 回退 | `ofid` 变小 | 变小的性质 |
|---|---|---|---|---|
| 巴西 10-25（501,103 包） | 13 | 14 | 1 | 归 0，伴随 `fid` 归 0、`st` 不变 → 包头重置 |
| 维加斯 12-09（499,258 包） | 31 | 37 | 6 | 全是 `ofid → 0` |

抽样看趋势（巴西）：`ofid` 从 3016 一路涨到 78219，`fid` 从 3016 涨到 71302，**两者会漂移但都不回卷**（回退时的冻结是唯一例外）。

### 4.3 库里三个有真实回退的场次

| 场次 | raw 里 `FLBK` | 库内圈数 | 库内 `invalid` |
|---|---|---|---|
| session 28 巴西正赛 | 13 | 36 | **0** |
| session 22 巴西正赛2 | 7 | 28 | **0** |
| session 55 维加斯正赛 | 12（两段 raw 合计） | 23 | **0** |

### 4.4 两个"失败"测试的真实根因（本文最重要的纠错）

`replaytest` 的 `flashback` / `finish` 两条一直在红。交接文档写"六场景全绿"（错），我上一轮写"既有缺陷在圈事件机"（也错）。手工按同样步骤走同一条落库链路：

```
事件: SessionChanged, LapClosed 1, LapClosed 2, LapClosed 3, LapClosed 4,
      LapInvalidated(4, reason=flashback), LapClosed 4
写入: success=5  failed=0  invalidated=1
库内: (1,valid=1,rev=1,90000) (2,1,1,90000) (3,1,1,90000) (4,1,**rev=2**,**91000**)
版本: (4, flashback) (4, superseded)
```

**产品行为完全正确**——正是断言想要的。失败原因只是 uid 对不上：

| 位置 | 写法 | 值 |
|---|---|---|
| `replaytest.py:50` `_fresh_db()` | `bridge.STATE["sessionUID"] = UID` | `424242424242` |
| `lapctx.py:713` `_synth_pkt()` | `"sessionUID": 777` 写死 | `777` |
| `replaytest.py:62` `_rows()` | 用 `_cur_uid()` 查库 | `424242424242` → 0 行 |

数据写在 777 名下，测试拿 424242424242 去查 → 永远 0 行。`finish` 同样（`success=3`、查询 0 行）。

**所以：圈事件机没有已知缺陷；这两条红灯是测试装置的账单，1 行就能修。**

### 4.5 性能（我们的现状）

| 指标 | 我们 | `rdgonzaga` |
|---|---|---|
| 单包处理 P95 | **0.073 ms（73 µs）** | 1.1–2.7 µs（已解析包） |
| 差异原因 | 每次解**全部 22 台车** + 建大量 dict | 只解玩家槽位 `29 + playerCarIndex*slot` |

---

## 5. 开源项目：三条流派与许可证

### 5.1 仓库一览（许可证与推送时间已用 GitHub API 核实）

| 仓库 | 语言 | 许可证 | 最近推送 | 星 | 价值 |
|---|---|---|---|---|---|
| `rdgonzaga/f1-game-telemetry` | Python | **MIT** | 2026-12-11 | 1 | ★★★★★ 唯一把 flashback + 存档加载 + 双格式都写透的 |
| `volodymyr-fed/F1Game.UDP` | C# | **MIT** | 2026-11-23 | 4 | ★★★★ 25.1.1 / 26.0.0 双版本结构，交叉核对偏移 |
| `MacManley/f1-25-udp` | C++/ESP | **MIT** | 2026-07-06 | 16 | ★★★ 29 字节包头与 FLBK 的独立佐证 |
| `chrimp/F1-25_UDP_Py` | Python | **MIT** | 2025-06-08 | 0 | ★★ Construct 声明式解析（另一种写法） |
| `SebastianGuevara/F1-25-Trace` | Python | **AGPL-3.0** | 2026-10-19 | 0 | ★★★ 位置驱动回退（**代码不可抄**） |
| `bobbythehuman/F1-Game-Telemetry` | Python | **GPL-3.0** | 2026-02-12 | 0 | ★★ 官方规格 PDF/txt 历史镜像 |
| `yashbhal/pitwall` | Python | **无** | 2026-09-14 | 0 | ★★ 下游过滤派：分析时丢 flashback 圈 |
| `SlenderMan1978/F1-25-UDP-Telemetry` | Python | **无** | 2026-01-07 | 0 | ★★ CSV 采集 + 退化拟合（k_0/k_1_lin/k_1_quad/k_2_quad） |

> **许可证纪律**：AGPL/GPL 只能读思路；**无许可证 = 默认版权保留**，也不能抄。MIT 的四家可以借鉴代码（仍建议自己写，避免风格冲突）。

### 5.2 流派 A：事件 + 目标时间（`rdgonzaga`，MIT，最成熟）

```python
def _rewind(self, target_session_time: float) -> None:
    session = self.session; lap = self.lap
    while session.laps and session.laps[-1].end_session_time > target_session_time:
        lap = session.laps.pop().reopened()
        self._closed_lap_number = None
        self.on_event(LapReopened(session, lap))
    if lap is not None:
        lap.samples.truncate_from(target_session_time)
    self.lap = lap
    self._last_lap_time_ms = None        # 回退前的圈速可能含被撤销的圈
    self._history = ()

def reopened(self) -> Lap:
    """A copy to keep driving after a flashback, leaving the completed lap as it was reported."""
    return Lap(self.number, self.start_session_time, invalid=self.invalid,
               start_distance=self.start_distance, end_distance=self.end_distance,
               sector1_ms=self.sector1_ms, sector2_ms=self.sector2_ms,
               samples=self.samples.copy())

def truncate_from(self, session_time: float) -> None:
    cut = bisect_left(self.session_time, session_time)
    if cut < len(self.session_time):
        for column in self.columns():
            del column[cut:]
```

要点：**只用目标时间，不用帧号**；已完赛圈弹出成**不可变副本**（"报出去的圈不篡改"）；圈内样本二分截断。另有两条兜底：**圈号变小**（事件丢包）与**任意 `sessionTime` 不前进**。

### 5.3 流派 B：位置驱动（`F1-25-Trace`，AGPL，仅读思路）

```python
# flashback / rewind / reset: drop samples past the new position, and re-seed validity from this frame —
# "restart lap" wipes the game's invalid flag, while a plain flashback keeps it set,
# so the frame itself is the truth
while samples and samples[-1][1] >= cl.lap_distance:
    samples.pop()
buf.invalid = bool(cl.invalid)
```

用 `lap_distance` 回退判定，弹掉越界采样。不依赖事件包，但只适用"有距离序列"的场景。

### 5.4 流派 C：下游过滤（`pitwall`，无许可证）

> `corner_detector.py` … discards passes that are not real attempts (**spins, flashbacks, pit laps**).

只适合单项分析工具；我们要播报+落库，不能这么干。

### 5.5 三条流派对比

| 维度 | A 事件+时间 | B 位置 | C 下游过滤 | 我们（现状） |
|---|---|---|---|---|
| 依赖 | `FLBK` 目标时间 | `lap_distance` | 事后特征 | `FLBK` 标志 + `st` 回退 |
| 事件丢包时 | 靠圈号/时间兜底 | 不受影响 | 不受影响 | 靠 `st` 兜底（0.5 s 粒度） |
| 已完赛圈处理 | 弹出 + 不可变副本 | 不管 | 丢弃 | `revision` 版本表（可追溯） |
| 圈内采样 | 按时间截断 | 按距离弹栈 | 不管 | 重置上下文后重开 |
| 存档加载 | 有完整识别 | 无 | 无 | **无** |

---

## 6. 当前实现逐项对照

| # | 位置 | 现状 | 差距 |
|---|---|---|---|
| 1 | `packets.py` `parse_header` | ✔ 12-16：返回 `overallFrameIdentifier`（此前解出但返回值里没有） |
| 2 | `packets.py` `parse_event` | ✔ 12-16：`FLBK` 解 `flashbackFrameId` / `flashbackSessionTime`（保留 `rawData` 兼容） |
| 3 | `packets.py` 全包 + `bridge._reject_packet` | **已有**长度闸 `sizeOk`+`KNOWN_SIZES`（坏包只计数、不进状态）；但**没有格式闸**：2026 有 4 个包长度与 2025 相同（Event/SessionHistory/TyreSets/MotionEx）会漏过 | ✔ 12-16 已补 `formatOk`+`formatMismatch` |
| 4 | `packets.py` 解析粒度 | 每次解全部 22 台车 | 只解玩家槽位可省一个数量级 |
| 5 | `lapctx.py:589-591` | `FLBK` → `_pending_rewind=True` | 正常 |
| 6 | `lapctx.py:617-634` | 同圈回退：重置 ctx、重开同圈、发 `LapRewoundInLap` | 正常（与流派 A 等价） |
| 7 | `lapctx.py:635-660` | 跨圈回退：撤销已封圈 + `revision`；>1 圈进 `FlashbackAnomaly` 保护模式 | 保护模式是否符合预期**待确认** |
| 8 | `bridge.py:1573-1583` | 回退时清 `FLBK_PENDING` / `_reset_lost` / `TRACE` / `LOG` 缓存 / `RECORDER.mark` | 分散 5 处，`RIVALS` **未接** |
| 9 | `rivals.py` | 全文无回退分支 | 跨圈回退时对手被撤销的圈不清理 |
| 10 | `bridge.py` 收包 | `SO_REUSEADDR` + `SO_RCVBUF` 4 MB + 回读 + 独立写盘线程 | 已达标（比多数开源项目更讲究） |
| 11 | 格式守卫 | ✔ 12-16：`packets.SUPPORTED_FORMATS=(2025,)` → `formatOk`；`_reject_packet` 命中时记 `formatMismatch` 并**只告警一次** |
| 12 | `replaytest.py:40` + `lapctx.py:713` | ✔ 12-16：`UID = lapctx.SYNTH_UID`（=777），`python replaytest.py` → **6 通 / 0 败** |

---

## 7. 改进方案（含代码草案与步骤）

### 7.0 总原则

- 每步**一个提交**，可单独 revert；
- **先补字段（能看到），再改判据（怎么用）**；
- 不动 `garage` 表结构与版本机制（实测已正确）；
- 不碰策略/拟合/播报判据（与本议题无关）；
- 不引入新依赖（不引 Construct）。

### 7.0.1 落地记录（2026-12-16，commit `9757b99`）

**已做**：P0-1 ~ P0-4。改动文件 5 个代码 + 1 个新测试 + 地图：

| 文件 | 改了什么 |
|---|---|
| `packets.py` | `parse_header` 返回 `overallFrameIdentifier`；`parse_event` 解 `FLBK` 的 `flashbackFrameId`/`flashbackSessionTime`；新增 `SUPPORTED_FORMATS=(2025,)` 与 `out["formatOk"]` |
| `bridge.py` | `_reject_packet`：多认一个 `formatOk`；命中记 `STATE["formatMismatch"]` 并**只告警一次**（文案点明"游戏 UDP 格式不是 2025，请切回 2025 或升级解析器"） |
| `lapctx.py` | 新增 `SYNTH_UID = 777` 常量，`_synth_pkt` 用它（原来写死 777） |
| `replaytest.py` | `UID = lapctx.SYNTH_UID`（原来 424242424242 与合成包对不上） |
| `tests/test_flashback_protocol.py`（新） | 20 条断言：头字段/FLBK 解码/2025 全包长 sizeOk/2026 全包长 formatOk=False/坏包出口/真实 raw 44 个 FLBK 全量对账 |

**验收（真实输出）**

| 命令 | 结果 |
|---|---|
| `python replaytest.py` | **6 通 / 0 败**（`flashback`、`finish` 首次转绿；原 4 通 2 败） |
| `python tests\test_flashback_protocol.py` | **20 通过 / 0 失败**（含巴西 501,103 包 13/13、维加斯 499,258 包 31/31） |
| `python selftest.py` / `python lint.py` / `python codemap.py --check` | 全绿 / 通过 / 地图最新 |
| `python lapctx.py --selftest` | 12 通过 |
| 真 raw 走 `bridge.on_packet`（193,347 包） | `badPackets=0`、`sizeMismatch` 空、`formatMismatch=None` → **零误伤** |
| `python udpcover.py` | 265/288（92%）不变（输出顺序仍不稳定，`udp-coverage.md` 未提交） |

**与原方案的三处偏差（要记的）**

1. **P0-4 不必新造**：`sizeOk` + `KNOWN_SIZES` + `_reject_packet` **本来就存在且已经生效**（12-13 调研时只看了 `parse_*` 里的长度判断，误判为"没有闸"）。真正缺的是**格式闸**：2026 有 4 个包（Event 45 / SessionHistory 1460 / TyreSets 231 / MotionEx 273）长度与 2025 完全相同，长度闸会放行它们。所以实际只补了 `formatOk`/`formatMismatch`，且动到了 `bridge.py`（原方案写"只碰 packets.py"）。
2. **P0-1 不是改一边**：改成两边共用一个常量 `lapctx.SYNTH_UID`，而不是把 777 抄到 replaytest —— 下次再加合成用例不会再分裂。
3. **FLBK"恢复时刻"的判据改了**：原方案写"`flashbackSessionTime` 与恢复后实测 st 差 < 50 ms"。全量实测后不成立（见 §4.1 更正）：目标帧 **44/44 在 1 包内精确命中**；恢复 st − 目标 ∈ [−0.002, +0.078] s 的 39 例，另有 **维加斯 5 例 +2.4 s 左右**。测试改成「目标帧 1 包内命中 + 恢复 st ∈ [目标−0.05, 目标+2.6]」。

**未做（仍待批）**：P1-1 起全部——判据 `ofid` 交叉验证、`_on_rewind` 统一+RIVALS、`lap_distance` 兜底、存档加载识别、玩家槽位优化。

### 7.0.2 落地记录（2026-12-16 第二轮，P1-1 ~ P1-3）

**已做**（P1-1 / P1-2 / P1-3）：

| 文件 | 改了什么 |
|---|---|
| `lapctx.py` | `LapTracker` 增 `_last_ofid` / `_max_fid` / `_last_dist`；回退判据四条腿：① `FLBK` ② `fid < max_fid−5` 且 `ofid` 不减 ③ `st` 掉 >0.5 s 且 `ofid` 不减 ④ 同圈 `lapDistance` 掉 >50 m 且新距离 >100 m（`_dist_rewound`）。`ofid==0 and fid==0` 视为包头重置：清 `_max_fid`、不判回退 |
| `bridge.py` | 新增 `_on_rewind(source, target_fid, target_st, lap_now)`：统一清 `FLBK_PENDING` / `_reset_lost` / `TRACE` / `LOG` / `RECORDER`，并接 `RIVALS.on_rewind(lap_now)`；`lapctx` 判出的 `LapRewoundInLap` / `LapInvalidated(flashback)` 也走它（0.5 s 内同源回声去重）；`STATE` 增 `rewinds` / `lastRewindAt` / `lastRewindTarget` |
| `rivals.py` | 新增 `on_rewind(lap_now)`：删 `laps`/`stops` 里 `> lap_now` 的条目、丢 `ts.lap > lap_now` 的轮胎快照。**只删 `>` 不删 `==`** —— 实测圈号语义是"读到这条时在跑的圈"（首条 (2, 78770) 是第 1 圈的完赛圈速） |
| `tests/test_rewind_detect.py`（新） | 22 条：ofid 交叉验证（真回退/重置不误判）、st 旧腿、重置后基准清、距离兜底/过线回卷不误判/小抖动不触发/换圈不插手、无 ofid 兼容、`RIVALS.on_rewind` 语义、`bridge._on_rewind` 去重、真实 raw（`--real-raw`，~13 s） |

**实测（这是 P1-1/P1-3 的全部依据）**

| 场景 | 结果 |
|---|---|
| 巴西 501,103 包 / 维加斯 499,258 包，**旧判据 vs 新判据**（不丢包） | 回退事件序列**完全一致**（巴西 12 LapRewoundInLap + 2 LapInvalidated；维加斯 31 + 2）— 零误伤、零改动 |
| 同两场，**人为丢掉全部 `FLBK` 事件包** | 巴西：旧判据只抓到 **1** 次同圈回退；新判据抓到 **12**（+2 跨圈）→ 补齐了 11 次 |
| 同圈 `lapDistance` 回跳 >50 m | 巴西 10 次全部伴 `FLBK`；维加斯 37 次：28 伴 `FLBK`、**2 次是正常过线**（6200→0，圈号晚一包）、7 次是 `st=0` 的场次开始 → 所以加了 `新距离 >100 m` + uid 重置兜底 |
| 包头重置反例 | 巴西包 3663 `fid 597→0, ofid 597→0, st 4.23 不变` → 新判据不触发（旧口径仅靠 `st` 没掉才侥幸没误判） |

**验收（真实输出）**

| 命令 | 结果 |
|---|---|
| `python tests\test_rewind_detect.py` | 20 通过 / 0 失败 |
| `python tests\test_rewind_detect.py --real-raw` | **22 / 0**（`无 FLBK 时 LapRewoundInLap=12, LapInvalidated=2`） |
| `python replaytest.py` | **6 通 / 0 败**（仍是） |
| `python tests\test_flashback_protocol.py` | 20 / 0 |
| `python lapctx.py --selftest` / `rivals.py --selftest` / `selftest.py` / `lint.py` | 12 / 14 / 全通过 / 通过 |

**暂缓（P2，明确写理由，不是忘了）**

- **P2-1 存档加载识别**：需要按 (sessionTime, lapDistance) 存一圈内样本窗、并在 `SessionChanged` 前判断 `SEND→新 UID→st 更小→同赛道/圈数/首条 LapData 距离 10 m 内`，才能把"读档"当回退而不是换场。**我们没有任何一份 mid-session save 的真实 raw**（现有 6 GB raw 全是连续场），只能凭开源文档造合成用例，按本仓库纪律不拿未验证的判据上实时链路。**要做先录一份**：进正赛 → 跑几圈 → 存档退出 → 读档 → 跑完 → 把 raw 给我。
- **P2-2 只解玩家槽位**：会改变 `parse_packet` 对全 22 车字段（`gridLap`/`gridTelemetry`/`gridStatus`/`gridDamage`/`gridMotion`）的输出形状，`rivals`、`undercut`、`交通` 都直接吃这些表 —— 收益是 P95 从 ~0.09 ms 往 0.01 ms 走，但当前 60 Hz 下 0.09 ms 远没到瓶颈。不值得现在动。
- 另：P1-1 判据里 `fid` 回退仅看 **pid 2（玩家 LapData）** 触发 —— 与旧口径一致，因为全部判据都在 `_on_lap_number` 内。`FLBK` 丢包且之后持续没有 LapData（如回退后回菜单）时不会判回退，这种情况本就不会产出圈。

### 7.0.3 审计修正（2026-12-16 第三轮，针对 `docs/Flashback_P1_代码审计_2026-12-16.md`）

审计基线 `4ef3880` 的 P1-A / P1-B / P2-A / P2-B 已修，P2-C 保留原判据只补测试：

| 项 | 改动 |
|---|---|
| **P1-A** 跨圈回退两阶段 | `bridge._on_rewind` 拆分：`FLBK` 阶段1 只清缓存（`FLBK_PENDING`/丢帧基准/TRACE/LOG/RECORDER）+ 记挂起目标（uid/fid/st），**不裁 RIVALS**；等 lapctx 在下一帧 LapData 确认目标圈号后，`LapRewoundInLap` / `LapInvalidated(flashback)` / **`FlashbackAnomaly`（此前完全没接）** 三条路都进阶段2，按确认圈号裁 `RIVALS.on_rewind(target)`。`lapctx` 三类回退事件新增 `rewindSeq`（每次回退唯一序号）与 `st`（确认时 sessionTime） |
| **P1-B** 身份去重 | 删掉「0.5 s 墙钟」窗口；改按 `(uid, rewindSeq)` 去重重复通知，挂起目标匹配看场次 uid + 目标时间区间（实测 Δ ∈ [−0.002, +2.46] s，取 [−0.5, +5] s）优先，墙钟只用于判断挂起是否过期（2 s）。两次真实回退再近也各自处理 |
| **P2-A** 事件历史 | 抽出 `bridge._record_event_history()`，`d` 白名单补 `flashbackFrameId` / `flashbackSessionTime` |
| **P2-B** 格式闸前移 | `packets.parse_packet` 算出 `formatOk=False` 后立刻返回（只含包头+诊断字段），不再按 2025 布局碰 2026 包体；`_reject_packet` 仍拒绝/计数/告警/留档 |
| **P2-C** 距离盲区 | 保留原判据（`d > 100` 排除实测维加斯过线 6200→0）；确认丢低距离回跳时仍由 fid/st/FLBK 兜底 |

**测试**（`tests/test_rewind_detect.py` 34 条含 `--real-raw` 36 条；`tests/test_flashback_protocol.py` 29 条）：
- 新增 t07 两阶段/身份去重（FLBK 不提前裁、回声补裁、重复 seq 不重计、不同回退 <0.5 s 都处理、跨 uid 挂起不误配）
- t08 跨圈 FLBK 先到 + LapData 后到：对手 laps/stops/ts 按确认目标 4 裁掉
- t09 跨多圈 `FlashbackAnomaly(to=3)` 触发裁剪
- t10 连续两条 FLBK 事件历史都有目标字段
- t06（协议测试）2026 同长度事件包不解析包体、2025 对照照常解出
- 回归：`selftest.py`、`lapctx --selftest` 12、`rivals --selftest` 14、`lint.py` 通过、`replaytest.py` **6/6**、`--real-raw` 36/36

**没改**：`RIVALS.on_rewind` 的 `>` / `==` 圈号语义、`_dist_rewound` 阈值（按审计建议先留）。`lapctx._on_lap_number` 抽了 `_rewound_now` 保持 120 行内。

### 7.0.4 复核补强（2026-12-16 第四轮，挂起队列 + 目标帧号排序）

针对审计修正后再复核提出的两点：

| 关注点 | 改动 |
|---|---|
| `_REWIND_PENDING` 只能存一个挂起 | 改成**挂起队列**（list，上限 16、TTL 10 s）：连续多个 FLBK 先于 LapData 到达时逐条追加、不覆盖；`_take_pending` 取最匹配的一条消费，过期项顺手清理 |
| 仅靠 uid + 时间区间匹配（同弯反复回退 st 很近） | lapctx 回退事件新增 `fid`（确认回退的恢复帧号）；匹配时**目标帧号参与排序**：恢复帧 ≥ 目标帧且 ≤ 600 帧（丢包/延迟容忍）记 `fid_rank=0` 优先于仅时间吻合；**不要求帧号精确相等**；缺 `event_fid` 时退回时间区间 |

**测试**（`tests/test_rewind_detect.py` 47 条；`--real-raw` 49 条）新增：
- t11 队列/匹配：两个 FLBK 先到各自保留；确认按帧号各配各的；同一 st 极近的两条靠帧号区分（不靠 FIFO）；恢复帧晚 3 帧仍吻合；缺 fid 退回时间匹配
- t12 自然链路：连续两个 FLBK 包先到，随后两个 LapData 分别确认（seq 1/2、fid 601/571），对手表两次裁剪（4 → 3）、挂起队列清空、rewind 只计 2 次
- 回归：`selftest`/`lint`/`lapctx --selftest` 12/`rivals --selftest` 14/`test_flashback_protocol` 29/`replaytest` 6/6/其余单测 exit=0

### 7.0.5 复核 P1-C / P1-D / P2-D 修正（2026-12-16 第五轮）

针对 `docs/Flashback_P1_挂起匹配与超时复核_2026-12-16.md`：

| 项 | 改动 |
|---|---|
| **P1-C** 帧号矛盾仍被消费 | 匹配改三态：`confirmed`（缺任一 fid → 时间降级匹配 rank 1；双方都有 fid 且恢复帧 ∈ [目标帧, 目标帧+600] → rank 0）/ `ambiguous`（双方都有 fid 但 df<0 或 df>600，**不消费、挂起保留**，本次确认仍按独立回退清场+裁对手+计数）/ 无候选独立回退。矛盾命中计 `pendingAmbiguous` 并记 `lastRewindAmbiguous` |
| **P1-D** TTL 用墙钟（暂停后确认被当独立回退） | 过期/被驱逐的挂起项不再直接丢弃：压入有界**摘要环**（容量 32、TTL 600 s，只用于识别同一次回退的晚到确认，不参与歧义关联）。确认晚到命中摘要 → 只裁 RIVALS、补记目标（`matchedFrom:"summary"`）、**不重复计数/清场**，计 `rewindLateConfirmed` |
| **P2-D** 过期/驱逐/歧义不可观察 | `STATE` 新增 `pendingExpired`、`pendingEvicted`、`pendingAmbiguous`、`rewindLateConfirmed` 与 `lastRewindAmbiguous`；`/state` 整表拷贝 `STATE`，自动暴露 |

**保留未动**：`[-0.5, +5.0]` s 时间窗、`0..600` 帧号窗、`RIVALS.on_rewind` 的 `>`/`==` 语义、`_dist_rewound` 阈值。

**测试**（`tests/test_rewind_detect.py` 66 条；`--real-raw` 68 条）新增：
- t13 帧号矛盾：A(5000)/B(4500) 挂起，确认配 B；df=−495 与 df=1000 都不消费挂起 A，按独立回退裁对手并计数 3、`pendingAmbiguous`+2；A 之后正确确认（fid=5004）仍能消费且不再加计数
- t14 暂停超时：FLBK → 挂起 at 回拨 15 s（>TTL）→ LapData 确认；`pendingExpired`+1、命中摘要裁对手到 7、`rewinds` 仅 +1、清缓存仅 1 次、`matchedFrom=summary`
- t15 队列溢出：连续 17 次 FLBK → 队列 16、`pendingEvicted`+1、最早项(fid=1000)进摘要；其晚到确认仍识别并裁剪，不重复计数

**回归**：`selftest`、`lint`、`lapctx --selftest` 12、`rivals --selftest` 14、`test_flashback_protocol` 29、`replaytest` 6/6、其余 6 套单测 exit=0。

### 7.1 P0-1 修测试 uid（1 行，先做）——✔ 已落地

```python
# lapctx.py:713  _synth_pkt
d = {"packetId": pid, "sessionTime": st, "frameIdentifier": fid,
     "sessionUID": 777}          # ← 改为与 replaytest 的 UID 共用常量
```

或（更稳）改测试侧：

```python
# replaytest.py:50
bridge.STATE["sessionUID"] = lapctx.SYNTH_UID   # 新增常量，与 _synth_pkt 共用
```

**验收**：`python replaytest.py` → **6/6 全绿**（现在 4/6）。
**回滚**：单提交 revert。

### 7.2 P0-2 让 `parse_header` 交出墙钟

```python
# packets.py:170-183
return {
    "packetFormat": fmt, "gameYear": year, "packetVersion": pver,
    "packetId": pid, "sessionUID": uid, "sessionTime": round(stime, 3),
    "frameIdentifier": fid,
    "overallFrameIdentifier": ofid,      # ← 新增
    "playerCarIndex": player,
}
```

风险：多一个键，现有调用方全是 `.get()` → 无破坏。
**验收**：`python selftest.py`；`python udpcover.py`（覆盖率 265 → 266，需重跑并提交 `udp-coverage.md`）。

### 7.3 P0-3 解出 `FLBK` 目标（8 行）

```python
# packets.py:444-452 附近，紧跟 rawData 之后
elif code == "FLBK" and len(data) >= d + 8:
    fb_fid, fb_st = struct.unpack_from("<If", data, d)
    out.update(flashbackFrameId=fb_fid, flashbackSessionTime=round(fb_st, 3))
    # 联合体里没有车号，不要用这个事件判"是谁回退的"
```

**验收**：只读校验脚本扫巴西 / 维加斯两份 raw，断言「`flashbackFrameId` == 事件后首个包的 `frameIdentifier`」**13/13、31/31** 命中；`flashbackSessionTime` 与恢复后实测 `st` 差 < 50 ms。

### 7.4 P0-4 包长精确匹配（挡 2026 静默错位）——✔ 以"格式闸"落地（原草案作废）

> 12-16 落地时改为：长度闸复用既有 `KNOWN_SIZES/sizeOk`，只补 `formatOk`。
> 下面是原草案，保留作对照；**不要按它新建 `PKT_LEN`**。

```python
# packets.py 新增（未采用，作废）
PKT_LEN = {
    2025: {0:1349, 1:753, 2:1285, 3:45, 4:1284, 5:1133, 6:1352, 7:1239,
           8:1042, 9:954, 10:1041, 11:1460, 12:231, 13:273, 14:101, 15:1131},
    2026: {0:1325, 1:926, 2:1399, 3:45, 4:1470, 5:1233, 6:1448, 7:1445,
           8:1134, 9:1062, 10:1133, 11:1460, 12:231, 13:273, 14:104, 15:1231,
           16:269},
}

def len_ok(data):
    """长度对不上就丢，并记一笔。格式不认识（非 2025/2026）也丢。"""
    if len(data) < HEADER.size:
        return False, "short"
    fmt, pid = struct.unpack_from("<H", data, 0)[0], data[6]
    table = PKT_LEN.get(fmt)
    if table is None:
        return False, "format:%d" % fmt
    want = table.get(pid)
    if want is None:
        return False, "pid:%d" % pid
    return (len(data) == want), ("len:%d!=%d" % (len(data), want))
```

> 表里 2026 的数字来自 `rdgonzaga/docs/udp-spec.md`，**2025 的数字有一部分要和官方附件复核**（我们现在的 `SESSION_HEAD` 等结构只为 2025 写过，长度是推出来的）。上线前必须用真实 raw 全量回放验一遍：**允许 0 个"长度不符"**。
> 这条同时给了一个新的可观测指标：`lenMismatch` 计数。若某天用户切了 2026，计数会瞬间爆表而不是数据悄悄变乱。

### 7.5 P1-1 回退判据：事件为准 + `ofid` 交叉验证 —— ✔ 已落地（见 §7.0.2）

现状只有两条腿（`FLBK` 标志 / `st` 回退 >0.5 s）。加上 `ofid` 后：

```
真回退 = FLBK_pending
      或 (ofid 不减小 且 fid < last_fid - 5)
      或 (st < last_st - 0.5 且 ofid >= last_ofid)

不是回退（只清基准、不动圈）：
      ofid == 0  或  (fid == 0 且 ofid == 0)
```

依据：§4.2 的 14 vs 13、37 vs 31 两次反例。
`ofid` 需要从 `parse_header` 一路透传到 `lapctx`（`bridge.on_packet` 已经在传 header 字典，只需别丢）。

### 7.6 P1-2 统一 `_on_rewind()`，把 `RIVALS` 接进来 —— ✔ 已落地（见 §7.0.2）

现在 `bridge.py:1573-1583` 散着 5 个清理动作，`RIVALS` 没接。改成：

```python
def _on_rewind(target_fid, target_st, lap_now):
    """所有横切状态在这里清；以后新增模块只要加一行。"""
    FLBK_PENDING[0] = True
    _reset_lost(); TRACE.reset(); LOG.reset_lap_cache()
    if RECORDER is not None: RECORDER.mark("flashback")
    RIVALS.on_rewind(lap_now)        # 新增
```

`RIVALS.on_rewind(lap_now)`：把 `lap >= lap_now` 的对手圈记录标 `stale`（或删除）。**只在回退时触发**，正常路径零影响。

### 7.7 P1-3 `lap_distance` 兜底（可选，低成本）—— ✔ 已落地（见 §7.0.2）

`LapData` 已带 `lapDistance`；圈内若出现"距离回退"，即便 `FLBK` 丢包也能判回退。这是流派 B 的核心，作为第三道保险。

### 7.8 P2-1 存档加载识别（mid-session save）—— ⏸ 暂缓：缺真实读档 raw（见 §7.0.2）

判据（`rdgonzaga` 的实测特征 + issue #62）：

```
SEND → 新 sessionUID → sessionTime 比 SEND 时的值小（且 >0）
      → 同 track_id / session_type / total_laps
      → 首条 LapData 的 currentLapNum 与 lap_distance 与历史样本吻合（10 m 容差）
⇒ 当回退处理，不新建会话
```
不做这条的后果：用一次 mid-session save，一场比赛会裂成 4 场（他们的 issue 里有完整包级日志）。

### 7.9 P2-2 只解玩家槽位（性能）—— ⏸ 暂缓：非瓶颈（见 §7.0.2）

`29 + playerCarIndex * slot_size`。收益：P95 从 73 µs 往 10 µs 量级走。风险：所有"全场 22 车"的功能（对手、TyreSets、SessionHistory）要单独保留全解路径。**只在确实卡了再做。**

### 7.10 实施顺序与验收

| 步 | 动作 | 验收 | 回滚 |
|---|---|---|---|
| 1 | P0-1 测试 uid | `python replaytest.py` 6/6 | revert |
| 2 | P0-2 交出 `ofid` | `selftest.py` + `udpcover.py` | revert |
| 3 | P0-3 解 `FLBK` | 校验脚本 13/13、31/31 | revert |
| 4 | P0-4 包长门 | 巴西+维加斯 raw 全量回放 0 次 `lenMismatch` | revert |
| 5 | P1-1 判据加 `ofid` | `lapctx.py --selftest` + `replaytest.py` | revert |
| 6 | P1-2 `_on_rewind` + `RIVALS` | `rivals.py --selftest` + 回放 | revert |
| 7 | P1-3 距离兜底 | 合成用例（删掉 FLBK 包） | revert |
| 8 | P2-1 存档加载 | 合成 `SEND+SSTA` 序列 | revert |

**每步的固定动作**（项目老规矩）：
`python selftest.py ; python lint.py ; python codemap.py --check ; python replaytest.py`

### 7.11 明确不改的东西

| 模块 | 原因 |
|---|---|
| `garage.py` 表结构与 `invalid/revision/lap_revisions` | 实测已正确（§4.4） |
| `stint_fit.py` / `tyre_model.py` / `racestrategy.py` | 吃圈表，回退已在落库层处理 |
| raw 落盘格式 | 只追加 + `RECORDER.mark` 已有 |
| `coach.py` 播报判据 | 罚时靠 `FLBK_PENDING` 已清 |
| 引入 Construct / 重写解析器 | 收益只是写法，风险大 |

---

## 8. 待验证清单

| # | 问题 | 怎么定 |
|---|---|---|
| 1 | `FLBK` 是否**永远**发？丢包时命中率多高？ | 人为丢 5% 包回放，统计 `FLBK` 命中 vs `fid` 回退次数 |
| 2 | 跨线回退（`currentLapNum` 减小）我们怎么处理？ | **刻意练习**：退过终点线一次，留 raw |
| 3 | 回退是否撤销车损（前翼 44%→0%）？ | 撞坏前翼后回退，看 `CarDamage` 记录 |
| 4 | 回退是否撤销罚时？ | 吃罚单后回退，看 `PENA` 与 `events` 表 |
| 5 | `FlashbackAnomaly`（跨 >1 圈）保护模式是否符合预期？ | 连续退 2 圈以上 |
| 6 | 2026 格式下我们的偏移 | 切格式后重新核对官方 2026 附件 + `F1Game.UDP` v26.0.0 |
| 7 | `ofid` 的"冻结"是否恒定（不只巴西一份） | 维加斯/卡塔尔 raw 重复 §4.2 的统计 |

---

## 9. 参考链接

| 内容 | 链接 | 许可证 |
|---|---|---|
| 官方 UDP 规格（2025 / 2026 附件） | https://forums.ea.com/blog/f1-games-game-info-hub-en/ea-sports%E2%84%A2-f1%C2%AE25-udp-specification/12187347 | EA |
| 协议与游戏行为笔记（引用最多） | https://github.com/rdgonzaga/f1-game-telemetry/blob/main/docs/udp-spec.md | MIT |
| 回退实现 `tracker.py` | https://github.com/rdgonzaga/f1-game-telemetry/blob/main/f1telemetry/tracker.py | MIT |
| 存档加载裂场的包级证据（issue #62） | https://github.com/rdgonzaga/f1-game-telemetry/issues/62 | MIT |
| 位置驱动回退 `recorder.py` | https://github.com/SebastianGuevara/F1-25-Trace/blob/main/f1trace/recorder.py | AGPL-3.0（仅读） |
| 双格式 C# 结构 | https://github.com/volodymyr-fed/F1Game.UDP | MIT |
| 微控制器侧解析 | https://github.com/MacManley/f1-25-udp | MIT |
| 官方规格历史镜像 | https://github.com/bobbythehuman/F1-Game-Telemetry | GPL-3.0（仅读） |
| 下游过滤派 | https://github.com/yashbhal/pitwall | 无（仅读） |
| CSV 采集 + 退化拟合 | https://github.com/SlenderMan1978/F1-25-UDP-Telemetry | 无（仅读） |
| Flashback 检测的历史讨论 | https://forums.ea.com/discussions/-/-/8418481 | EA 论坛 |
