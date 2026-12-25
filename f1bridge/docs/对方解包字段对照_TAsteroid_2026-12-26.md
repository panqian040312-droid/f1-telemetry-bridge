# 对方（TAsteroid/F1-25-telemetry-record）解包字段对照与抄录（2026-12-26）

> 来源：<https://github.com/TAsteroid/F1-25-telemetry-record>（MIT），截取时 HEAD `d3db886`（2026-12-25，v0.4.5）。
> 对照文件：对方 `src/protocol/{header,types,v2025,v2026,mod}.rs` ↔ 本目录 `packets.py`。
> 口径：只记录**字段/偏移/语义**，不搬 Rust 代码。所有字段名都是我们这边的 key。

## 一、这次真补进 packets.py 的（2025 布局，低风险）

| 包 | 对方字段 | 我们补的 key | 偏移（包内绝对偏移 = 29 + …） |
|---|---|---|---|
| Session（1） | `SessionSnapshot.formula` | `formula` | 绝对 37（29 + `SESSION_HEAD` 内偏移 **+8** = 第 9 个字段；字段下标 v[7]，原本解了但没往外给） |
| Session 天气预报 | `track_temp_change` / `air_temp_change`（0=up 1=down 2=no_change） | `trackTempChange(Id)` / `airTempChange(Id)`、每条再带 `sessionType(Id)` | 每条 8B：`+0` 赛段、`+1` 分钟偏移、`+2` 天气、`+3` 赛道温、`+4` 赛道温变、`+5` 气温、`+6` 气温变、`+7` 雨量% |
| Participants（4） | `ai_controlled` / `network_id` / `my_team` | `aiControlled`（旧键 `ai` 保留）/ `networkId` / `myTeam`；`teamId=255` → `"无"` | 每车 57B：`+0` ai、`+1` driverId、`+2` networkId、`+3` teamId、`+4` myTeam、`+5` raceNumber、`+6` nationality、`+7..39` name[32] |
| CarSetups（5） | `next_front_wing_value`（float32） | `nextFrontWingValue` | 22×50B 之后（绝对 1129..1133）；只在按标准偏移 29 解出时给 |
| LapData（2）全场表 | `GridCarLapSnapshot.result_status` | `gridLap[*].resultStatus`（原始 id） | 每车 57B 的 `+45` |
| CarDamage（10） | `drs_fault` / `ers_fault` / `engine_blown` / `engine_seized` | 同键，**由 int 改成 bool**（键也改成显式写出） | 每车 46B：`+34` drsFault、`+35` ersFault、`+44` engineBlown、`+45` engineSeized |

⚠️ 更正上一轮口头结论："车损 4 个字段我们没解"是**错的** —— `packets.py` 早就从 CarDamage 解出来并接了 `coach.fault_call`，是 `udpcover.py` 只扫 dict 字面量、扫不到循环填的键，才在报告里误报。已修 `udpcover.py` 的 `code_keys()`（同时认 `out["x"] = …` 下标赋值），重扫后 274/288 = 95%，CarDamage 22/22。复核文档时又修了 `udpcover.py` 两处（Session History 认错 struct + `m_carIdx` 这样拆不出词根的字段退回整名比对），当前是 **273/282 = 97%**，Session History 7/7。

## 二、对方解了、我们本来就有的（不再重复抄）

- **Motion（0）**：`g_force_lateral/longitudinal/vertical`（我们另有 yaw/pitch/roll、世界坐标、全场 gridMotion）。
- **Session（1）**：天气/赛道温/气温/总圈数/赛道长/场次类型/trackId/进站限速/暂停/观战/安全车/联机/天气预报 64 条/`forecast_accuracy`/`ai_difficulty`/进站窗口三件套/SC·VSC·红旗累计次数。
- **LapData（2）**：两段单圈时间、S1/S2、前后车差、圈上距离、名次、圈号、进站状态/次数、当前段、无效位、罚时秒、driverStatus、resultStatus。
- **Event（3）**：`RDFL`（我们走 `code == "RDFL"`）、`SCAR`（type/event）、`FLBK`（目标帧 + 目标 sessionTime）。我们另有 PENA/SPTP/RTMT/FTUP/OVTK/COLL。
- **Participants**：`driverId`、`teamId`、`raceNumber`、`name`（对方只额外用了 teamId 判空）。
- **CarSetups（5）**：前/后翼、差速 on/off、四轮倾角/前束、悬挂、防倾杆、车身高度、刹车压力/偏置、引擎制动、四轮胎压、压舱、油量；我们另有 `trailing` 原样留存。
- **CarTelemetry（6）**：速度/油门/转向/刹车/挡位/转速/DRS/四轮刹车温、胎面温、胎内温、胎压；我们另有 clutch/engineTemp/地表类型。
- **CarStatus（7）**：油混模式/刹车偏置/油量/油容/剩余圈/实际+视觉配方/胎龄/ERS 电量/部署模式/MGU-K·MGU-H 回收/本圈投放/……；全场 22 台的配方+胎龄 grid 我们也有。
- **CarDamage（10）**：四轮磨损、轮胎损伤、刹车损伤、起泡、六处空力面、变速箱/引擎损伤、六大 PU 磨损、爆缸/卡死（本次改为 bool）。
- **TyreSets（12）**：20 套×10B（配方/视觉/wear/available/session/lifeSpan/usableLife/lapDeltaMs/fitted）+ fittedIdx；完全一致。
- **MotionEx（13）**：悬挂行程、滑移率、滑移角、前后空力高度（对方只取这几项，我们还取了轮速/轮力/垂向力/角速度/外倾等 28 项）。
- **Session** 的 `pit_stop_window_*`、`num_*_periods`：我们早已解出。

## 三、我们和对方都没解、列出来备查的（不进本次改动）

| 包 | 规格字段 | 说明 |
|---|---|---|
| Session（1） | `m_sliProNativeSupport` | 在**包头**里：包内绝对偏移 **+46**（`SESSION_HEAD` 内 +17），`parse_session` 其实已经解包成局部变量 `sli`，只是没往外给 |
| Session（1） | `m_collisions`、`m_mpOffForGriefing`、`m_cornerCuttingStringency`、`m_parcFermeRules` | 都在 Session **设置区、`m_carDamage` 之后**（`carDamageRate → collisions → collisionsOffForFirstLapOnly → mpUnsafePitRelease → mpOffForGriefing → cornerCuttingStringency → parcFermeRules → …`）；我们 `SESSION_TAIL` 只解到 `m_carDamage` 为止。`SESSION_TAIL_OFFSET` 里跳过的 12 字节是三个 link identifier（season / weekend / session），**不是保留区** |
| Participants（4） | `m_showOnlineNames` | 对方也没解 |
| CarTelemetry（6） | `m_revLightsPercent`、`m_revLightsBitValue` | 转速灯，我们用不上（MOZA 自己亮） |
| CarStatus（7） | `m_networkPaused` | 线上暂停 |
| SessionHistory（11） | —（**没有缺**） | 官方 `LapHistoryData`（14B：单圈、三段、`m_lapValidBitFlags`，8 项）+ `TyreStintHistoryData`（3B）**全解出来了**。`m_position` / `m_gridPosition` / `m_points` / `m_resultStatus` / `m_resultReason` 是**包 8 Final Classification** 的字段（那边 13/13 全解），之前 `udp-coverage.md` 把它们列在包 11 名下，是 `udpcover.py` 用 `m_numTyreStints` 认 struct、撞上同样有这个字段的 `FinalClassificationData`，已修 |
| 包 9 LobbyInfo / 包 14 TimeTrial | — | 双方都没接 |

## 四、对方多出来的：2026 Season Pack 布局（抄下来备查，**尚未启用**）

对方 `v2026.rs` 的完整差异（同一份官方 2026 格式；以下偏移都是按对方实现抄的，**没拿 2026 真包验证过**）：

| 项 | 2025 | 2026（Season Pack） |
|---|---|---|
| 车数 `MAX_CARS` | 22 | **24** |
| 包头 | 29B 同 | 29B 同（`m_packetFormat = 2026`） |
| Motion（0） | 60B/车，float G 值 | **54B/车**；`+36/+38/+40` 各 **int16**，除以 1000.0 得 G |
| Session（1） | 753B | 对方沿用 2025 解析（`v2026::parse_session → v2025::parse_session`，偏移同） |
| LapData（2） | 57B/车 | **57B/车同**，车数 24；总长按对方 `+2` 尾 = 29+24×57+2 = 1399 |
| Event（3） | 45B | 同（`v2025::parse_event`） |
| Participants（4） | 57B/车：7×u8 + name[32] | **60B/车**：`+0` ai(u8)、`+1` driverId(u16)、`+3` networkId(u16)、`+5` teamId(u16，65535=无)、`+7` myTeam(u8)、`+8` raceNumber(u8)、`+9` nationality(u8)、`+10..42` name[32]；总长 29+1+24×60 = 1470 |
| CarSetups（5） | 50B/车，尾 4B `nextFrontWingValue` | **50B/车同**，24 车；`nextFrontWingValue` 在 29+24×50 = 1229（总 1233） |
| CarTelemetry（6） | 60B/车，`m_engineTemperature` u16 @+38，四轮胎压 f32 @+40..55 | **59B/车**：`m_engineTemperature` **u8** @+38，胎压整体前移到 **@+39..54**；总长 29+24×59+3 = 1448 |
| CarStatus（7） | 55B/车 | **59B/车**：`+50` 插入 `m_ersHarvestLimitPerLap`(f32)，`m_ersDeployedThisLap` 挪到 **+54**；其余（胎配方 +25/26/27、ERS 电量 +37、部署模式 +41、MGU-K +42、MGU-H +46）同；ERS 部署模式 id=3 在 2026 叫 **Boost**（2025 叫 Overtake）；总长 29+24×59 = 1445 |
| CarDamage（10） | 46B/车 | **46B/车同**，24 车；总长 29+24×46 = 1133 |
| TyreSets（12） | 231B | **231B 同**（20 套×10B + 车号 + fittedIdx；只校验 carIdx < 24） |
| MotionEx（13） | 273B | **273B 同**（前 244B 包体） |
| 包 200（Swofty 自定义赛道） | 无 | 对方私有：`+0` swoftyTrackId(u32)、`+4` gameTrackId(u8)、`+5..69` trackKey[64]，最小 29+69=98B。**不抄**（只对 Swofty 启动器有意义） |

**为什么这次不直接开 2026**：
1. 没有 2026 真包(raw)能验收 —— 只靠抄字段等于把"格式闸"从可靠变不可靠，违反数据口径。
2. 开启 `SUPPORTED_FORMATS` 会牵动一整串 22 车假设：`GRID_MAX`、全场 `gridLap/gridStatus/gridTelemetry/gridDamage`、`KNOWN_SIZES`、`bridge.py` 的 `gridExpected` 校验、`lapctx`、`racestrategy` 的固定数组。
3. 真要上：先录一份 2026 真 raw → 给 `packets.py` 加 2026 步长/包长与 `KNOWN_SIZES_2026` → 把 `GRID_MAX` 改成按格式取值 → 各下游数组/断言一起改 → 用 `tests/test_flashback_protocol.py` 的 2026 用例改写为"可解析"。届时按上表逐项对。

## 五、抄的时候顺手改的两处工具/口径

- `udpcover.py:code_keys()`：同时认 dict 字面量和 `out["k"] = …` 下标赋值 → 覆盖率 265/288 → 274/288（之前"CarDamage 缺 4 个"和"Session 缺 forecastAccuracy/aiDifficulty"都是扫描盲区）。
- 同日复核又修 `udpcover.py` 两处：① `PACKETS` 里 Session History（11）的识别特征 `m_numTyreStints` 与 FinalClassificationData 重名 → 换成独有字段 `m_bestSector1LapNum`；② 拆不出词根的字段（`m_carIdx` 全是停用词）退回整名比对，不再一律判没解。重扫覆盖率 **273/282 (97%)**，Session History 7/7 全解。
- `packets.py:_parse_forecast()` 从 `parse_session()` 拆出（parse_session 原来改完 122 行超过 lint 120 上限）。

新增测试：`tests/test_ported_fields.py`（26 条，合成包验证上述 6 项偏移与语义）。

## 六、真实 2025 raw 回放验证（2026-12-26）

审查意见要求"合成包测试不能替代真实包验证"。用本地一份 2025 格式原始录包（`raw/raw_20261212_204344_32300_00.bin`，约 3 秒）跑 `packets.parse_*` 逐条检查：
**`bad: {}`（没有结构错位/越界/解析异常），新增与改动字段的观察值如下**（单份练习类录包，数值为统计口径）：

| 字段 | 实测观察 | 结论 |
|---|---|---|
| `Session.formula` | 3004 个 Session 包全为 0 | 偏移不串（串了会落到非零随机值或越界）；本录包未出现非 0 取值，**语义未覆盖** |
| 预报 `trackTempChange` / `airTempChange` | 每包 27 条；两字段 0 / 1 / 2 三种取值都出现 | 枚举与偏移对上 |
| 预报 `sessionType(Id)` | 出现 1 / 9 / 14 / 15 / 16 | 原样透传，不夹紧到 0~2；枚举值域比预期宽 |
| `Participants.aiControlled` | False 1204 条 / True 5418 条 | 真值两态都出现，bool 正常 |
| `Participants.myTeam` | 全 False | 偏移不串；本录包不含玩家本人（或非该字段置位场景），**True 场景未覆盖** |
| `Participants.networkId` | 1 或 255 两种 | 透传原始值，没被当 teamId 读串 |
| `Participants.teamId` | 0–9 与 255 都有 | 255 仍走"无" |
| `CarSetups.nextFrontWingValue` | 每包 22 车；3004 条值域 9.00–12.00（共 3 种取值） | 位置（22×50B 后 4B）与 float32 解释正确；`offsetGuessed` 全 0 |
| `gridLap[*].resultStatus` | 每包 22 车；取值 2 或 0 | 步长 57B 没偏；枚举只见到这两态 |
| `CarDamage` 四故障标志 | `drsFault/ersFault/engineBlown/engineSeized` 全 False，类型 bool | 偏移/类型对；**True 场景未覆盖** |

**口径**：
- `udp-coverage.md` 的 **273/282（97%）是静态字段识别率**（`udpcover.py` 扫 `packets.py` 有没有这个键），**不等于**真实包解析正确率，也不等于功能使用率。真实包正确率靠上表这类回放 + `tests/test_ported_fields.py` 合成包语义断言共同覆盖。
- 单份 3 秒录包只证明"偏移/步长/类型/值域对，不串位"，未覆盖：正赛场景（`myTeam=True`、更多 `resultStatus` 枚举、故障=True、`formula` 非 0）。要覆盖这些取值需要对应场景的真 raw。
- 短包 / 未知格式输入由既有 `flashback_protocol` 等测试覆盖（长度闸 `KNOWN_SIZES` 先拦，不进新字段解析）。
