# UDP 字段覆盖率（自动生成，别手改）

由 `python udpcover.py` 从官方规格 + 源码 AST 生成。改动 `packets.py` 或换规格后重跑一次。

词根匹配不完美，判定存疑时看「规格字段」那一列自己复核。

| 包 | ID | 规格字段 | 已解 | 覆盖率 | 没人用的已解字段 |
|---|---|---|---|---|---|
| Motion | 0 | 18 | 18 | 100% | gLongitudinal、gVertical、pitch、roll |
| Session | 1 | 78 | 68 | 87% | sessionLengthId、timeOfDayMin、airTempC、pitLaneTyreSim、gamePaused、ersAssist、dynamicRacingLine、tyreTemperatureMode、ruleSet、pitSpeedLimitKph、equalCarPerformance、dynamicRacingLineType、raceStarts、numSafetyCarPeriods |
| Lap Data | 2 | 32 | 32 | 100% | safetyCarDelta、totalWarnings、gridPosition、cornerCuttingWarnings、speedTrapFastestLap |
| Event | 3 | 1 | 1 | 100% | - |
| Participants | 4 | 11 | 7 | 64% | driverId、numActive、nationality |
| Car Setups | 5 | 23 | 23 | 100% | rearToe、diffOnThrottle、rearRideHeight、engineBraking、ballast |
| Car Telemetry | 6 | 14 | 12 | 86% | clutch、engineTempC、tyresPressurePsi |
| Car Status | 7 | 25 | 24 | 96% | tractionControl、antiLockBrakes、frontBrakeBias、pitLimiterOn、maxRpm、drsAllowed、enginePowerIceW |
| Final Classification | 8 | 13 | 13 | 100% | gridPosition、points、bestLapMs、numTyreStints |
| Car Damage | 10 | 22 | 18 | 82% | brakesDamagePercent |
| Session History | 11 | 13 | 8 | 62% | bestSector1LapNum |
| Tyre Sets | 12 | 8 | 8 | 100% | visual、recommendedSessionId、usableLifeLaps |
| Motion Ex | 13 | 28 | 28 | 100% | suspensionVelocity、frontWheelsAngleRad、rearAeroHeightM、angularAcceleration、chassisYaw |
| Lap Positions | 15 | 2 | 2 | 100% | lapStart |

## 每个包还没解的字段

### 0 · Motion —— 全部解出
### 1 · Session —— 还有 10 个
- `m_formula`
- `m_isSpectating`
- `m_spectatorCarIndex`
- `m_sliProNativeSupport`
- `m_forecastAccuracy`
- `m_aiDifficulty`  —— AI Difficulty
- `m_collisions`  —— 0 = Off,
- `m_mpOffForGriefing`  —— 0 = Disabled, 1 = Enabled
- `m_cornerCuttingStringency`  —— 0 = Regular, 1 = Strict
- `m_parcFermeRules`  —— 0 = Off, 1 = On

### 2 · Lap Data —— 全部解出
### 3 · Event —— 全部解出
### 4 · Participants —— 还有 4 个
- `m_aiControlled`
- `m_networkId`
- `m_yourTelemetry`  —— The player's UDP setting, 0 = restricted, 1 = public
- `m_showOnlineNames`  —— The player's show online names setting, 0 = off, 1 = on

### 5 · Car Setups —— 全部解出
### 6 · Car Telemetry —— 还有 2 个
- `m_revLightsPercent`  —— Rev lights indicator (percentage)
- `m_revLightsBitValue`  —— Rev lights (bit 0 = leftmost LED, bit 14 = rightmost LED)

### 7 · Car Status —— 还有 1 个
- `m_networkPaused`  —— Whether the car is paused in a network game

### 8 · Final Classification —— 全部解出
### 10 · Car Damage —— 还有 4 个
- `m_drsFault`  —— Indicator for DRS fault, 0 = OK, 1 = fault
- `m_ersFault`  —— Indicator for
- `m_engineBlown`
- `m_engineSeized`  —— Engine

### 11 · Session History —— 还有 5 个
- `m_position`  —— Finishing position
- `m_gridPosition`  —— Grid position of the car
- `m_points`  —— Number of points scored
- `m_resultStatus`  —— Result status
- `m_resultReason`

### 12 · Tyre Sets —— 全部解出
### 13 · Motion Ex —— 全部解出
### 15 · Lap Positions —— 全部解出

## 完全没接的包

- **9 · Lobby Info**（`packets.py` 里没有对应解析）
- **14 · Time Trial**（`packets.py` 里没有对应解析）
