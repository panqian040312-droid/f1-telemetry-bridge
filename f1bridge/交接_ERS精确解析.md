# 交接：F1 25 ERS 回收/部署的精确解析

> 写于 2026-12-10 18:30。**目的：把包 7 的 ERS 能量账算准。**
> 当前状态是「半成品」——数值能读出来，但读数可信度存疑，需要按官方规格逐字段核对。

---

## 一、要解决什么

用户关心的是「为什么电会掉到 49%、为什么感觉充不上电」。

要回答这个，需要每圈的三个量：

| 量 | 含义 | 用途 |
|---|---|---|
| 本圈回收（MGU-K） | 刹车时回收的动能 | 判断这条赛道回收够不够 |
| 本圈回收（MGU-H） | 排气热能回收 | 同上 |
| 本圈部署 | 实际放出去的电 | 判断用户有没有在用电 |

**回收 − 部署 = 净收支**。净收支为负，才说明「真的充不上电」。

---

## 二、现在的代码状态

### 解析入口

| 位置 | 内容 |
|---|---|
| `packets.py:52` | `CAR_STATUS = struct.Struct("<5B3f2HBHB3Bb3fB3fB")` |
| `packets.py:335` | `parse_car_status(data, player_idx)` |
| `packets.py:362-373` | ERS 字段的取值：`v[19]`–`v[23]` |
| `bridge.py:873` | 包 7 进来时存进 `self.status` |
| `bridge.py:897-903` | 写 trace 时取 `e`（电量）/`em`（模式）/`f`（油量） |

### 已经验证可靠的部分

**电量百分比 `ersStorePercent`**（trace 里的 `e`）—— 实测 48.8%–100% 连续变化，
和驾驶行为对得上（跑圈时下降、刹车时回升）。**这个可以直接用。**

### 存疑的部分

**`ersHarvestedThisLapMgukJ` / `ersHarvestedThisLapMguhJ` / `ersDeployedThisLapJ`**
（packets.py 的 `v[21]` / `v[22]` / `v[23]`）。

**症状**：从原始包回放 25,253 帧包 7，按「部署量归零 = 新圈」切分，得到 **117 个"圈"**，
而且每圈的三个值**完全一样**：

```
圈 | 回收MGU-K | 回收MGU-H | 部署
 1 |         0 |      6537 |   2324
 2 |         0 |      6537 |   2324
 3 |         0 |      6537 |   2324
...（117 个全部相同）
```

一场练习最多十几圈，**117 个圈本身就不成立**。这说明三个值之一一定读错了字节位置。

---

## 三、怀疑的三个方向（按可能性排序）

### 1. 字节偏移错位（最可能）

`CAR_STATUS` 的结构串是 `<5B3f2HBHB3Bb3fB3fB`，逐段手动展开：

| 段 | 类型 | 字节数 | 对应字段 |
|---|---|---|---|
| `5B` | 5×uint8 | 5 | tractionControl / abs / fuelMix / brakeBias / pitLimiter |
| `3f` | 3×float | 12 | fuelInTank / fuelCapacity / fuelRemainingLaps |
| `2H` | 2×uint16 | 4 | maxRpm / idleRpm |
| `B` | uint8 | 1 | maxGears |
| `H` | uint16 | 2 | drsAllowed |
| `B` | uint8 | 1 | drsActivationDistance？ |
| `3B` | 3×uint8 | 3 | actualTyre / visualTyre / tyresAge |
| `b` | int8 | 1 | fiaFlags |
| `3f` | 3×float | 12 | enginePowerICE / enginePowerMGUK / ersStore |
| `B` | uint8 | 1 | ersDeployMode |
| `3f` | 3×float | 12 | ← **代码把这里当成 harvested/deployed** |
| `B` | uint8 | 1 | ？ |

**核对方法**：拿 `references/规格纯文本-可搜索.txt` 搜 `m_ersHarvestedThisLapMGUK`，
看它在官方结构里的**字节偏移**（不是第几个字段），和上表逐字节对一遍。

**注意**：`drsActivationDistance` 和 `drsAllowed` 之间可能还有一个 `uint8` 的
`drsActivationDistance` 是 uint16 还是 uint8，官方规格里要确认 —— 差 1 个字节，
后面所有 float 全部错位。

### 2. 这些值本来就不按圈重置

如果字段是「本 session 累计」而不是「本圈累计」，那按「归零」切圈就是错的。
**验证**：连续打印 200 帧的这三个值，看它们是否单调增长。单调增长 → 累计值，
不会重置；如果偶尔回落 → 确实按圈重置。

### 3. 游戏只在特定模式刷新这些值

`ersDeployMode = 无`（滑行）时，游戏可能不更新 harvested/deployed。
**验证**：只看 `中等` 模式期间的帧，看三个值是否变化。

---

## 四、正确做法（建议按这个顺序）

```bash
# 1) 先确认字节偏移（不开代码，先算）
#    打开 references/规格纯文本-可搜索.txt
#    搜 m_ersHarvestedThisLapMGUK / m_ersHarvestedThisLapMGUH / m_ersDeployedThisLap
#    记下它们在 struct 里的字节位置，和 packets.py:52 的结构串逐字节核对

# 2) 用一帧真实数据做定点验证
#    从 raw/*.bin 里取一帧包 7，手工 unpack 到 float，
#    看三个值是否落在合理范围（回收 0–500 kJ、部署 0–200 kJ）

# 3) 写一个最小回放脚本（不写 trace，只算）
python verify_ers.py --raw raw/xxx.bin --lap 2

# 4) 对上之后，再改 packets.py 的索引，然后重新跑诊断
```

**验收标准**：

| 检查 | 期望 |
|---|---|
| 一帧的回收值 | 0 – 500,000 J 之间 |
| 一帧的部署值 | 0 – 200,000 J 之间 |
| 按圈切分 | 圈数和实际跑过的圈数一致（个位数） |
| 同一圈内 | 值单调不减 |
| 净收支 | 负值时，电量确实在下降 |

---

## 五、相关文件

| 文件 | 作用 |
|---|---|
| `packets.py` | 包解析（`CAR_STATUS` 结构在 52 行） |
| `rawdump.py` | 原始包存档格式：`<d 时间戳> <H 包长> <负载>` |
| `rawread.py` | `iter_packets(path)` 迭代、`pid_of(body)` 取包 ID |
| `references/规格纯文本-可搜索.txt` | **官方规格纯文本，逐字段核对的唯一依据** |
| `references/F1-25-UDP规格-官方.pdf` | 官方 PDF（带页码） |
| `raw/raw_20261210_181900_13572_00.bin` | 本次 ERS 练习的原始包（211 MB，可回放） |
| `trace/trace_20261210_181501.jsonl` | 同步的逐帧 trace（e/em/f 已验证可用） |

---

## 六、已知的坑（别重犯）

1. **不要跨圈比较累计量**。我犯过一次：拿上一圈的 211 kJ 回收和本圈刚开始的 5 kJ
   部署相比，得出「回收是部署的 42 倍」——那个结论是假的。
2. **不要用「看起来单调」判圈**。trace 里 dist 会跨线归零，raw 里的时间戳是绝对时间，
   两者不是一回事。
3. **`ws`（滑移）的单位是 m/s，不是滑移率**。车速 21 m/s 时 ws=21 表示轮子空转一倍。
   做打滑诊断时按 m/s 定阈值（>5 轻微、>10 明显、>20 空转浪费）。
4. **trace 的电量 `e` 是可靠的**，别因为 raw 解析失败就把它也否了。

---

## 七、这件事的优先级

**不紧急**。用户当前能用的结论已经成立：

- 电量在 48.8%–100% 之间波动 → 消耗真实存在，保守开法是对的
- 超车模式只用了 3%（trace 的 `em` 可靠）→ 想快的话有空间

**精确的焦耳账是「锦上添花」**，用来算「这一圈到底亏了多少能量」。
等有完整圈数据、且用户想深挖能量管理时再做。
