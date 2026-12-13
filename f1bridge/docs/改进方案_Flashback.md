# Flashback 协议核查与改进方案

> 核查时间：2026-12-13 · 仓库 HEAD：`5389fa1`（main）· 游戏：F1 25，UDP Format **2025**
> 状态：**只读核查，未改任何代码**。本文所有结论都附证据；证据不足的写「待 raw 验证」。

---

## 0. 一句话结论

协议本身没有问题，**问题在两头**：一头是我们**没把官方给的两个回退目标字段解出来**（`overallFrameIdentifier` 读出来又丢掉、`FLBK` 目标帧/目标时间只留了 hex），另一头是**回归测试自己算错了 uid**，导致两个"失败"其实是假警报。

真正的回退语义，官方结构写得很清楚，我们用真实 raw 也验证了：

> `FLBK` 事件带「回到哪一帧、回到哪个 sessionTime」；`m_overallFrameIdentifier` **after flashbacks 不会后退**，而 `m_frameIdentifier` 会。

---

## 1. 核查结论表（协议 / 实现 / 症状）

| # | 项目 | 结论 | 证据 |
|---|---|---|---|
| A1 | 当前 UDP 格式 | **2025 格式**（不是 2026 Season Pack） | 真实 raw 包头 `m_packetFormat=2025`、`m_gameYear=25`；`HEADER = "<HBBBBBQfIIBB"` 29 字节与之吻合 |
| A2 | `FLBK` 载荷布局 | **uint32 目标帧 @+0，float 目标时间 @+4，随后 4 字节 0** | 官方结构定义（见 §2.1）+ 13 个真实事件逐条对上（见 §2.2） |
| A3 | `frameIdentifier` 回退 | 成立：事件后从 1679 → 1146（恰等于载荷 uint32） | 原始包序列，见 §2.3 |
| A4 | `overallFrameIdentifier` 不后退 | 成立：回退期间**冻结**在 1679，不减小 | 同上 |
| A5 | 只靠"帧号变小"判回退 | **不可靠**：巴西那份 13 次 FLBK，却有 **14 次**帧号回退；多出来那次是 `fid=0 / ofid=0` 的包头重置 | §2.4 |
| B1 | `parse_header()` | `ofid` 已从包头解出，**但返回值里没有 `overallFrameIdentifier`** —— 解析出来就丢了 | `packets.py:170-183` |
| B2 | `parse_event()` 的 `FLBK` | 只保留 `rawData`（12 字节 hex），**未解目标帧与目标时间** | `packets.py:444-452` |
| B3 | `lapctx` 回退检测 | 两条腿：`FLBK` 标志 + `sessionTime` 回退 >0.5 s；**同圈**回退重置圈上下文并重开同一圈，**跨圈**回退按圈号撤销 | `lapctx.py:617-660` |
| B4 | 回退后的横切状态 | `FLBK_PENDING` 清罚时状态；`_reset_lost()` 重置丢帧基准；`TRACE.reset()`；`LOG.reset_lap_cache()`；`RECORDER.mark("flashback")` | `bridge.py:1573-1583` |
| B5 | 对手状态（`RIVALS`） | **无显式回退处理**。数据结构按圈号覆盖，同圈重跑会自愈；**跨圈回退不会删除已撤销的对手圈** | `rivals.py` 全文无 `rewind/Flashback` 分支 |
| B6 | UDP 格式校验 | **没有**。若把游戏切到 2026 Season Pack，包头/包长全变，会静默错位而不是报错 | `bridge.py`/`packets.py` 无 `packetFormat` 校验 |
| C1 | `replaytest --only flashback` | 报 `圈 []｜撤销 1｜4 圈 valid=None rev=None ms=None｜历史 []` | 实跑输出 |
| C2 | `replaytest --only finish` | 报 `行数 0（应 3）｜完赛事件 True` | 实跑输出 |
| C3 | 上面两条的真实根因 | **测试装置的 uid 不一致**，产品逻辑正确（见 §3） | 手工复现，写入 3–4 行成功 |

---

## 2. 协议证据

### 2.1 官方结构定义（逐字）

来源：EA 官方结构定义的公开镜像（`Alex-DSGN/F1-25-Telemetry`，文件头保留 EA 版权声明）。**不是二手转述**：

```c
// PacketHeader — 29 bytes
uint32 m_frameIdentifier;          // 数据取自哪一帧
uint32 m_overallFrameIdentifier;   // 总帧号，"doesn't go back after flashbacks"
uint8  m_playerCarIndex;
uint8  m_secondaryPlayerCarIndex;

// EventDataDetails 内的 Flashback 联合体
struct {
    uint32 flashbackFrameIdentifier;   // Frame identifier flashed back to
    float  flashbackSessionTime;       // Session time flashed back to
} Flashback;
```

对应我们代码里的事件包解析：事件包总长 45 字节 = 29 包头 + 4 事件码 + 12 联合体。

### 2.2 实测：13 个真实 `FLBK` 逐个对上

数据：`raw/raw_20261025_151531_00.bin`（巴西，10-25），逐包解析事件包。

| 包序 | 事件时 fid | 事件时 st | 载荷 u32 | 载荷 float | 事件后 fid | 事件后 st |
|---|---|---|---|---|---|---|
| 13650 | 1679 | 23.942 | **1146** | **15.054** | 1146 | 15.052 |
| 47204 | 4239 | 63.076 | **3622** | **52.780** | 3622 | 52.850 |
| 92909 | 11416 | 181.743 | **10555** | **167.381** | 10555 | 167.430 |
| 197160 | 28666 | 460.827 | **27821** | **446.736** | 27821 | 446.7xx |
| 225081 | 32516 | 525.049 | **31638** | **510.406** | 31638 | 510.4xx |
| 234634 | 33247 | 537.256 | **32366** | **522.562** | 32366 | 522.5xx |

三点吻合：
1. 载荷 `u32` **精确等于**事件后的 `fid`（不是近似）；
2. 载荷 `float` 与事件后实测 `sessionTime` 差 **≈2 ms**（游戏在恢复那一帧已推进了 2 ms，属正常）；
3. 载荷最后 4 字节恒为 `00000000`（未使用）。

**结论：布局与官方定义一致，可以直接解，不需要再猜。**

### 2.3 回退前后逐包（巴西第 13650 包）

```
包13647  pid=3  fid=1679  ofid=1679  st=23.942  BUTN
包13650  pid=3  fid=1679  ofid=1679  st=23.942  FLBK   ← 事件包本身还是旧帧
包13651  pid=3  fid=1146  ofid=1679  st=23.942  BUTN   ← fid 立刻掉到目标帧，ofid 不动
包13654  pid=1  fid=1146  ofid=1679  st=15.052   ...   ← 隔一帧 st 才真的退回
```

可执行的两个判据：
- **`fid` 会在事件后的 1 个包内掉到目标值**，而 `st` 要晚 2–4 个包才更新 → 事件是**最早**的信号，`st` 回退是**最晚**的信号；
- `ofid` 在回退期间**冻结**，不减小。

### 2.4 反例：只靠"帧号变小"会误判

| 文件 | `FLBK` 事件 | 帧号明显回退 | 多出来的那几次是什么 |
|---|---|---|---|
| `raw_20261025_151531_00.bin` | 13 | **14** | 包 3663：`fid 597→0`、`ofid 597→0`、**`st` 不变（4.23→4.23）**，是包头重置，不是回退 |
| `raw_20261209_222629_08712_00.bin` | 31 | **37** | 6 次均为 `ofid → 0` 的重置 |

所以正确判据是「**`FLBK` 事件为准；`ofid` 不减且 `st` 后退作为交叉验证**」，而不是「帧号变小就删数据」。这一条与源文档的警告一致，现在有数字了。

---

## 3. 关键发现：两个"失败场景"是测试自己的锅

这是本次核查里最值钱的一条，直接改写了此前的两个说法（交接文档写"六场景全绿"，我上一轮写"既有缺陷"）——**都不对**。

### 3.1 复现

手工照 `replaytest.case_flashback` 的步骤喂 5 圈、回退到第 4 圈、再跑完，走**同一条落库链路**：

```
事件: SessionChanged, LapClosed 1, LapClosed 2, LapClosed 3, LapClosed 4,
      LapInvalidated(4, reason=flashback), LapClosed 4
写入统计: success=5  failed=0  invalidated=1
库内: (1,valid=1,rev=1,90000) (2,1,1,90000) (3,1,1,90000) (4,1,rev=2,91000)
版本记录: (4, flashback) (4, superseded)
```

**产品行为完全正确**：撤销 → 重记 → `revision=2` → 圈速 91000 → 历史里有 `reason=flashback`。这正是断言想看的东西。

### 3.2 为什么报失败

`replaytest.py` 两个地方对 uid 的写法不一致：

| 位置 | 写法 | 值 |
|---|---|---|
| `_fresh_db()`（`replaytest.py:50`） | `bridge.STATE["sessionUID"] = UID` | `424242424242` |
| `_synth_pkt()`（`lapctx.py:713-715`） | `"sessionUID": 777` 写死 | `777` |
| `_rows()`（`replaytest.py:62`） | `g.laps_for_uid(_cur_uid())` | 查 `424242424242` |

数据被正确写在 uid=777 名下，测试却拿 424242424242 去查 → 0 行。`revisions_for_uid(UID, lap=4)` 同理 → `历史 []`。`finish` 场景一字不差地是同一个原因（`success=3`，查询 0 行）。

**所以：`flashback` 与 `finish` 两个红灯是假警报；圈事件机本身没有已知缺陷。** 这也解释了为什么库里三个有真实回退的场次（巴西 13 次、巴西2 7 次、维加斯 12 次）`invalid` 圈数都是 **0**。

---

## 4. 改进方案

分三档，**每档都能单独上线、单独回滚**。P0 只补字段与测试，不动时间线逻辑。

### P0-1 修测试 uid（1 行，先做）

```python
# lapctx.py:713  _synth_pkt
d = {"packetId": pid, "sessionTime": st, "frameIdentifier": fid,
     "sessionUID": 777}          # ← 改成 replaytest 的 UID
```
更稳的做法：不改 lapctx，改测试——`_fresh_db()` 里把 `bridge.STATE["sessionUID"]` 设成喂进去的帧的 uid：

```python
# replaytest.py:50
bridge.STATE["sessionUID"] = lapctx.SYNTH_UID   # 新增常量，与 _synth_pkt 共用
```
**验收**：`python replaytest.py --only flashback` 与 `--only finish` 双双转绿；`--only normal/drop5/damage/restart` 不变。

> 注意：这两条一转绿，六个场景就是 6/6。此后**任何**回退相关改动都必须让这两条保持绿。

### P0-2 `parse_header` 交出 `overallFrameIdentifier`（3 行）

```python
# packets.py:170-183
return {
    "packetFormat": fmt, "gameYear": year, "packetVersion": pver,
    "packetId": pid, "sessionUID": uid, "sessionTime": round(stime, 3),
    "frameIdentifier": fid,
    "overallFrameIdentifier": ofid,      # ← 新增：回退时它不后退
    "playerCarIndex": player,
}
```
风险：返回值多一个键，现有调用方全是 `.get()` 取值 → 无破坏。`udpcover.py` 的覆盖率会从 265 涨到 266，需要重跑并提交 `udp-coverage.md`。

### P0-3 解出 `FLBK` 的两个目标字段（8 行）

```python
# packets.py:444-452 附近，紧跟 rawData 之后
elif code == "FLBK" and len(data) >= d + 8:
    fb_fid, fb_st = struct.unpack_from("<If", data, d)
    out.update(flashbackFrameId=fb_fid,
               flashbackSessionTime=round(fb_st, 3),
               player=(len(data) >= d + 12 and data[d + 8:d + 12] == b"\0\0\0\0"))
```
（`player` 这一位**存疑**：Flashback 联合体里没有 playerIdx，别硬编。建议先只看前 8 字节，`player` 保持 `False`，并在注释里写「联合体未给车号，不要用它判是谁回退的」。）

**验收**：写一个只读校验脚本，扫巴西/维加斯两份 raw，断言「`flashbackFrameId` 等于事件后首个包的 `frameIdentifier`」13/13、31/31 命中；`flashbackSessionTime` 与恢复后实测 `sessionTime` 差 < 50 ms。

### P1-1 回退判据改成"事件为准 + 特征交叉验证"

现状（`lapctx.py:617-627`）只看 `FLBK` 标志与 `st` 回退，够用但有两个盲点：

| 盲点 | 后果 |
|---|---|
| 丢包时 `FLBK` 事件包可能收不到 | 只能靠 `st` 回退兜底（0.5 s 阈值），细碎回退（<0.5 s）会漏 |
| 无法区分"包头重置（fid/ofid→0）"与真回退 | 目前靠 `st>0` 侥幸避开；一旦游戏在菜单里发 `st>0` 的 0 帧，会误清上下文 |

建议（**不改时间线语义，只加判据**）：
```
rewind = FLBK_pending                                  # 主判据
      or (ofid 不减小 and fid < last_fid - 5)          # 帧号掉但总帧号没掉
      or (st < last_st - 0.5 and ofid >= last_ofid)     # 时间回退且总帧号没回退
不判回退（视为重置，只清基准不动圈）：
      ofid == 0 or (fid == 0 and ofid == 0)
```
`ofid` 需要从 P0-2 一路传到 `lapctx`（`bridge.on_packet` 已经在传 header 字典，只需透传）。

### P1-2 统一一个"回退目标"事件给横切模块消费

现在的清理由 `bridge.py:1573-1583` 逐个调用（`_reset_lost` / `TRACE.reset` / `LOG.reset_lap_cache` / `RECORDER.mark`），`RIVALS` 没接。建议在 bridge 里落一个函数：

```python
def _on_rewind(target_fid, target_st, lap_now):
    """所有横切状态在这里清；新增模块只要在这里加一行。"""
```
并在其中补 `RIVALS.on_rewind(lap_now)`：把 `lap >= lap_now` 的对手圈记录删掉（跨圈回退时对手时间线同样被撤销），或至少标 `stale`。这是**唯一需要动 `rivals.py` 的地方**，且只在回退时触发，不影响正常路径。

### P2-1 UDP 格式守卫（防"静默错位"）

`bridge` 收到首包时校验 `packetFormat`：

| 值 | 处理 |
|---|---|
| 2025 | 正常 |
| 其它（含 2026 Season Pack） | **大声警告一次**并写进 `/state.warnings`：「游戏 UDP 格式不是 2025，包布局不匹配」，不要假装能解析 |

理由：布局不同会让所有字段错位，目前的表现是"数据莫名其妙"，比报错难查得多。

### P2-2 补回退用例（现有覆盖不够）

| 场景 | 现状 | 建议 |
|---|---|---|
| 同圈内回退一次 | 有（合成） | 保留 |
| 同圈内**连续**回退 3 次 | 无 | 加：只应产生 1 个 `LapRewoundInLap` 链，圈速只记最后一版 |
| 跨 1 圈回退 | 有 | 保留 |
| **跨 2 圈以上**回退 | 无（代码会进 `FlashbackAnomaly` 保护模式） | 加：确认保护模式符合预期（目前是"不自动覆盖历史"） |
| **跨终点线**回退 | 无 | 加：验 `LapInvalidated` + 重记 |
| 进站前后回退 | 无 | 加：验分段不被拼错（配方/胎龄交界） |
| 回退时 `FLBK` 包丢失 | 无 | 加：删掉事件包，只留 `st` 回退，验兜底仍生效 |

真实数据侧：巴西 10-25、维加斯 12-09 两份 raw 里分别有 13 / 31 个 `FLBK`，可直接做端到端对照（见 P0-3 的验收脚本）。

---

## 5. 实施步骤（建议顺序，每步独立可回滚）

| 步 | 动作 | 改哪里 | 验收命令 | 回滚 |
|---|---|---|---|---|
| 1 | 修测试 uid | `replaytest.py` 或 `lapctx._synth_pkt` | `python replaytest.py`（应 6/6） | `git revert` 单提交 |
| 2 | `parse_header` 加 `overallFrameIdentifier` | `packets.py` | `python selftest.py`；`python udpcover.py` | 单提交 |
| 3 | `parse_event` 解 `FLBK` 目标 | `packets.py` | 新增只读校验脚本，13/13、31/31 | 单提交 |
| 4 | 回退判据加 `ofid` 交叉验证 | `bridge.py`（透传）+ `lapctx.py` | `python tests/test_lapdata.py`、`lapctx.py --selftest`、`replaytest.py` | 单提交 |
| 5 | 统一 `_on_rewind()` + `RIVALS.on_rewind` | `bridge.py`、`rivals.py` | `rivals.py --selftest` + 回放 | 单提交 |
| 6 | 格式守卫 | `bridge.py` | 造一个 `packetFormat=2026` 的假包，验只警告不崩 | 单提交 |
| 7 | 补 §4 P2-2 用例 | `replaytest.py` | 全绿 | 单提交 |

**总原则**：每步一个提交、都能单独 revert；第 3 步之后才碰第 4 步（先有字段，再改判据）。

---

## 6. 不需要动的模块（明确划界）

| 模块 | 为什么不动 |
|---|---|
| `garage.py` / SQLite schema | 回退走的是既有的 `invalid + revision + lap_revisions` 三件套，实测已经正确 |
| `stint_fit.py` / `tyre_model.py` / `racestrategy.py` | 它们吃的是圈表，回退已在落库层处理好；本轮与策略无关 |
| `raw` 落盘格式 | 原始包只追加，回退由 `RECORDER.mark("flashback")` 打界，已有 |
| `coach.py` 播报判据 | 只消费圈事件与实时状态；罚时靠 `FLBK_PENDING` 已清，无需改 |

---

## 7. 待 raw 验证（不写死结论）

1. **`player` 字段**：`Flashback` 联合体没有车号，线上多人时是否另发 `vehicleIdx`？—— 需一份线上 raw，目前没有。
2. **`ofid` 的"冻结"是否恒定**：目前只验证了巴西 1 份文件的 13 次；维加斯的 6 次也是守恒但要复核是否全部冻结而非仅在 `fid` 掉的瞬间。
3. **跨圈回退的圈号行为**：现有 raw 里没有"退到上一圈"的样本（`FlashbackAnomaly` 只在合成用例里出现过），需要一次刻意练习（退过终点线）来定。
4. **进站前后回退**：库里那 7 圈负油耗（巴西一练 L8/L10/L12）是否与回退有关，未验证；有可能是补油而非回退。
5. **2026 Season Pack**：若以后切格式，本文件的偏移全部作废，必须重新核对官方 2026 附件。

---

## 8. 附：这次核查用到的命令（只读，可复现）

```bat
cd <项目目录>\f1bridge
python replaytest.py --only flashback
python replaytest.py --only finish
python selftest.py
```
raw 侧的两个只读脚本（本次以内联方式执行，未落盘）：
- 事件扫描：读 `raw` 外层帧 `<dH>` → `parse_header` → 找 `pid==3 & data[29:33]==b'FLBK'` → 取 `data[33:45]`；
- 帧号回退统计：按 `sessionUID` 分组，比较相邻包的 `fid / ofid / st`，`fid` 掉 >5 且 `ofid` 不减 → 记一次回退候选。
