# 代码地图（自动生成，别手改）

生成时间：2027-01-02 22:15　文件 89 个　函数 889 个

> 这份表由 `python codemap.py --build` 从源码直接读出来，不会过期。
> 「为什么这么改、连带要动哪几处」这类人脑知识仍在 `索引.md`。

## 一、文件职责与依赖

| 文件 | 行数 | 职责（模块 docstring 首行） | 依赖谁 | 被谁依赖 |
|---|---|---|---|---|
| `_tyre_raw.py` | 106 | 开发期探针：从 raw/*.bin 里重建"按配方分组的每圈实测"（圈速 / 胎龄 / 四轮磨损 / 油）。 | packets | — |
| `aec_probe.py` | 371 | 回声消除可行性探针 —— 先量数据，再决定要不要工程化。 | — | aec_test.py, mic_check.py |
| `aec_test.py` | 577 | 回声消除测试台（网页版）—— 点一下按钮，结果直接看。 | aec_probe, listen | — |
| `ai_direct.py` | 351 | AI 直连网关：替掉 codebuddy CLI 的 serve，直接用访问密钥调模型。 | — | calc.py |
| `analysis.py` | 929 | 把桥收到的实时数据累积成"圈次日志"，并算出策略结论。 | tyre_labels | bridge.py, replay.py |
| `asr_cloud.py` | 199 | 腾讯云「一句话识别」—— 云端 ASR。 | — | listen.py |
| `asr_test.py` | 348 | 语音测试台（网页版）：按住空格说话，立刻看到它听成了什么。 | listen | — |
| `atomicio.py` | 90 | 跨进程状态文件的原子写。 | — | bridge.py, chat.py, mode.py, pitentry.py, practice.py, racenet.py, voice.py |
| `autofit.py` | 129 | 自动对齐：把官方 gates 中心线贴到卫星图的路网上，网格搜索最优经纬度+缩放。 | — | — |
| `autofit2.py` | 130 | 用 OSM 路网做配准：把官方 gates 拟合到道路网络上。 | — | — |
| `brakemap.py` | 207 | 把干地/雨天的刹车点投到卫星图上，生成 map/复盘/brake-map.html。 | — | — |
| `bridge.py` | 2986 | F1 25 遥测桥 | analysis, atomicio, coach, driving, garage, lapctx, mode, packets, race_ops, race_plan, radio, rawdump, rivals, speech, tray, ttslock, weekend_prep | lapdata.py, replaytest.py |
| `broadcast_audit.py` | 420 | 播报审计：这句话从"算出来"到"念出来"隔了多久，车又跑了多远。 | — | — |
| `calc.py` | 224 | 让模型"临场算"——但它只出算式，数字由本地精确求值。 | ai_direct | — |
| `chat.py` | 139 | 对话窗口：直接跟 F1 语音大脑（独立网关）打字聊天 | atomicio, context, listen | — |
| `check-apikey.py` | 93 | 检查 apikey.txt 格式对不对 —— 只看格式，不显示内容 | — | — |
| `check-index.py` | 173 | 索引一致性检查：核对 索引.md（代码地图）与真实代码是否还对得上。 | — | — |
| `coach.py` | 1283 | 策略决策：出事的那一刻，该做什么。 | tyre_model | bridge.py, context.py, replay.py, voice.py |
| `codemap.py` | 646 | codemap —— 自动维护的代码地图（人不用写，AI 每次改完跑一条命令）。 | — | — |
| `context.py` | 535 | 给 AI 工程师喂的"情报简报"。 | coach, garage | chat.py, listen.py, mcp_tools.py |
| `corners.py` | 250 | 把一圈切成弯：每个弯的弯心、刹车点、刹车距离、挡位、进出弯速度。 | — | — |
| `desktop_icon.py` | 149 | 在桌面生成一个带 F1 图标的「F1控制台」快捷方式。 | — | — |
| `drive.py` | 357 | 逐帧跑法分析：锁死、跑出赛道、逐圈速度对比 | — | — |
| `driving.py` | 82 | 一圈的驾驶操作账本：用来回答"这圈为什么慢"。 | — | bridge.py |
| `duck.py` | 641 | 播报时压低游戏音量 —— 只动 Windows「音量合成器」里游戏那一路的滑块。 | — | speech.py |
| `ers.py` | 402 | ERS 口径与能量账的**唯一实现**。所有工具都从这里取数，不要再各自 unpack 包 7。 | packets, rawread | verify_ers.py |
| `ers_advice.py` | 216 | ERS 该在哪段用、哪段留 —— 按赛道位置给结论，不是报余量。 | packets | — |
| `ers_map.py` | 150 | 把拉斯维加斯一圈的遥测轨迹画成赛道图，标出 ERS 该放/该收的区段。 | — | — |
| `ers_plan.py` | 147 | 每条赛道一份 ERS 预算（赛前算，赛中按对手动态改）。 | packets, trackmap | — |
| `fitpage.py` | 137 | fitpage —— 给已生成好的 HTML 注入「适应屏幕 / 实际大小」两档。 | — | — |
| `garage.py` | 821 | 车库：把每次跑的圈次按赛道永久存下来，方便以后对比进步 | tyre_labels | bridge.py, context.py, race_report.py, replay.py, replaytest.py, stint_fit.py |
| `healthcheck.py` | 328 | 启动自检：三条链到底通没通。 | sup, wheel | panel.py, voice.py |
| `incident.py` | 207 | 异常行为分析：把撞车、冲出去、异常停车这些事件单独拎出来看 | — | — |
| `lapctx.py` | 991 | 圈上下文 / 字段台账 / 圈事件状态机（P0-1）。 | tyre_labels | bridge.py, lapdata.py, replaytest.py |
| `lapdata.py` | 553 | 统一取数适配层（Round 1 公共入口）：把"库里的圈"和"raw 里的圈"变成同一种 dict。 | bridge, lapctx, packets, tyre_labels | stint_fit.py |
| `lint.py` | 169 | lint —— 这个项目的静态体检。只读，不改代码。 | — | — |
| `listen.py` | 1108 | Whisper 语音前端：听得准，答案交给 voice.py 的本地规则 | asr_cloud, context, manualtyre, mode, radio, voice, wheel | aec_test.py, asr_test.py, chat.py, mic_check.py |
| `lv_clean.py` | 182 | 拉斯维加斯赛道纯几何图（不依赖卫星底图）。 | — | — |
| `lv_gates.py` | 226 | 拉斯维加斯赛道图 —— 官方 gates 中心线 + 遥测速度着色 + 卫星底图。 | — | — |
| `lv_lap_html.py` | 186 | 拉斯维加斯圈速复盘 HTML：卫星瓦片 + 遥测轨迹叠加（照 brake-map.html 的做法）。 | — | — |
| `lv_sat.py` | 144 | 把遥测轨迹叠到拉斯维加斯卫星底图上。 | — | — |
| `lv_shape.py` | 127 | 拉斯维加斯赛道形状图（无底图，坐标来自遥测，形状精确）+ 分段速度着色。 | — | — |
| `manualtyre.py` | 144 | 对手轮胎手动录入（你能看到，就由你报，我们记）。 | — | listen.py, rivals.py |
| `mcp_tools.py` | 375 | F1 遥测 MCP 工具层（只读，stdio JSON-RPC）—— 给 CLI 网关里的云端模型调本地数据。 | context | sup.py |
| `mic_check.py` | 691 | 麦克风识别检查器 —— 用比赛时一模一样的采集方式，测识别准不准。 | aec_probe, listen | — |
| `mode.py` | 211 | 播报模式：什么时候该闭嘴。 | atomicio | bridge.py, listen.py, panel.py, replay.py |
| `packets.py` | 1187 | F1 25 UDP 包结构定义与解析 | — | _tyre_raw.py, bridge.py, ers.py, ers_advice.py, ers_plan.py, lapdata.py, racestrategy.py, replaycap.py, replayprobe.py, rivals.py, selftest.py, trace.py, trackmap.py, weekend_prep.py |
| `panel.py` | 871 | F1 25 控制台 —— 一个窗口管三样东西。 | healthcheck, mode, sup, tray, tts_edge | — |
| `pitentry.py` | 205 | 算"真正开始进站"的那个点：从哪一米起你脱离了正常行车线。 | atomicio | — |
| `practice.py` | 717 | 练习赛三组长距离 → 比赛策略 | atomicio | — |
| `prefetch_tracks.py` | 122 | 一次性把所有赛道的卫星瓦片下到本地，以后谁都不用再联网。 | — | — |
| `quali.py` | 232 | 排位赛分析：三节排位跑完，告诉你时间丢在哪一段、哪一圈。 | — | — |
| `race_ops.py` | 319 | 赛中计划偏差处理（纯函数，输入 dict 输出结论，不碰 IO）。 | — | bridge.py |
| `race_plan.py` | 331 | 正赛策略文件（Q3 后写入，桥只读）。 | — | bridge.py, weekend_prep.py |
| `race_report.py` | 236 | 赛后报告：一场比赛发生了什么、跑得怎么样、胎怎么掉的。 | garage, stint_fit | — |
| `racenet.py` | 1025 | Racenet 取数：赛道几何、EA 标准行车线、任意一圈的真实走线。 | atomicio | racenet_all.py |
| `racenet_all.py` | 255 | racenet_all —— 一次把每条赛道的「参考走线 + 最快走线」都取下来并生成页面。 | racenet | — |
| `racestrategy.py` | 1272 | 确定性策略数学：几停 + 第几圈进（纯函数、离线、可手算复算）。 | packets, rivals, tyre_labels, tyre_model | — |
| `racingline.py` | 186 | racingline —— 由赛道中心线算一条「几何参考走线」。 | — | — |
| `radio.py` | 338 | 电台调度：什么时候该说话，什么时候该闭嘴。 | speech | bridge.py, listen.py |
| `rawdump.py` | 178 | 原始 UDP 包存档：把收到的每一帧原样写盘，供开发期回溯。 | rawread | bridge.py |
| `rawprune.py` | 151 | 原始包存档的清理：按「最近 N 场 + M 天」给出可删清单。 | — | — |
| `rawread.py` | 140 | 读原始包存档（raw_*.bin），把里面的包还原出来。 | — | ers.py, rawdump.py, weekend_prep.py |
| `replay.py` | 179 | 把一场真实比赛一圈圈喂回去，看这套系统会播什么、算力花在哪。 | analysis, coach, garage, mode | — |
| `replaycap.py` | 262 | 全场抓取器：把 22 台车的逐帧数据录成一条 JSONL，供赛后解读。 | packets | — |
| `replayprobe.py` | 253 | 回放抓取探针：验证《F1 25》回放模式到底发不发 UDP 遥测。 | packets | — |
| `replaytest.py` | 277 | 回放与故障注入测试（P0-4）。 | bridge, garage, lapctx | — |
| `reqgate.py` | 436 | reqgate —— 需求台账校验、冲突登记与提交门禁（只读，不改任何文件）。 | — | — |
| `rivals.py` | 619 | 对手轮胎推算（配方读不到，就用圈速和历史反推）。 | manualtyre, packets, tyre_model | bridge.py, racestrategy.py |
| `selftest.py` | 103 | 冒烟测试：把每一种包的解析都跑一遍，确保不会炸 | packets | — |
| `session_view.py` | 946 | session_view —— 场次复盘：把 bridge.py 录的逐帧遥测做成能回放、能看走线的一页。 | — | — |
| `set-port.py` | 250 | 改 F1 25 的 UDP 遥测端口（直接改游戏的配置文件，不用在游戏里一格格按） | — | — |
| `setup-hooks.py` | 90 | 把 tools/pre-commit 与 tools/commit-msg 装进 .git/hooks/。 | — | — |
| `speech.py` | 312 | 喇叭的唯一出口：所有 TTS 都从这里走，所以能被"掐断"。 | duck, tts_edge | bridge.py, radio.py, voice.py |
| `stint_fit.py` | 888 | 轮胎退化拟合 v2（P1，赛后历史分析）。 | garage, lapdata, tyre_labels | race_report.py |
| `sup.py` | 674 | 后台总管：把三个服务全丢到后台，一个窗口都不留。 | mcp_tools, wheel | healthcheck.py, panel.py |
| `telemetry_view.py` | 241 | telemetry_view —— 生成「单圈逐帧分析」网页（仿 Racenet Detailed Analysis）。 | — | — |
| `trace.py` | 423 | trace —— 需求 / 代码 / 官方规格 三层双向索引（可倒查）。 | packets | — |
| `trackmap.py` | 167 | 赛道轮廓：从遥测里自动找出每个弯和每段直道（不靠手写表）。 | packets | ers_plan.py |
| `tray.py` | 297 | 系统托盘图标（纯 ctypes 调 Win32，不依赖 pystray / pywin32） | — | bridge.py, panel.py |
| `tts_edge.py` | 254 | 神经语音（edge-tts）+ 本地缓存。念一句话，尽量快、尽量像人。 | — | panel.py, speech.py |
| `ttslock.py` | 69 | 同一个喇叭，两套程序都想说话——得排队。 | — | bridge.py, voice.py |
| `tyre_labels.py` | 215 | 轮胎配方与颜色的标签层（纯函数，无 IO、无第三方依赖）。 | — | analysis.py, garage.py, lapctx.py, lapdata.py, racestrategy.py, stint_fit.py, tyre_model.py |
| `tyre_model.py` | 631 | 轮胎模型读取接口 —— 全项目唯一的「标定参数」入口。 | tyre_labels | coach.py, racestrategy.py, rivals.py |
| `udpcover.py` | 249 | UDP 字段覆盖率报告：官方规格里有什么、我们解了什么、解了的东西有没有人用。 | — | — |
| `verify_ers.py` | 14 | 兼容入口。**口径与实现全部收在 `ers.py`**，这里只做转发，不再重复解析。 | ers | — |
| `voice.py` | 1041 | F1 25 语音助手 —— 比赛中说一句，它念出回答 | atomicio, coach, healthcheck, speech, ttslock | listen.py |
| `weekend_prep.py` | 410 | weekend_prep —— 从本周末练习赛 raw 自动汇总 evidence（R25 未做完的那块）。 | packets, race_plan, rawread | bridge.py |
| `wheel.py` | 237 | 直接读方向盘/手柄上的物理按键，不需要 JoyToKey 之类的映射软件。 | — | healthcheck.py, listen.py, sup.py |

## 二、对外接口

### 提供服务的文件（这些路由真的能被访问）

| 路由 | 文件 |
|---|---|
| `/api/start` | `aec_test.py` |
| `/api/state` | `aec_test.py` |
| `/audio/` | `aec_test.py` |
| `/api/v1/runs` | `ai_direct.py` |
| `/api/v1/runs/%s/stream` | `ai_direct.py` |
| `/ask` | `asr_test.py` |
| `/index.html` | `asr_test.py` |
| `/recognize` | `asr_test.py` |
| `/briefing_snapshot` | `bridge.py` |
| `/laps` | `bridge.py` |
| `/laps/revisions` | `bridge.py` |
| `/radio` | `bridge.py` |
| `/raw` | `bridge.py` |
| `/state` | `bridge.py` |
| `/strategy` | `bridge.py` |
| `/weather` | `bridge.py` |
| `/api/clear` | `mic_check.py` |
| `/api/level` | `mic_check.py` |
| `/api/start` | `mic_check.py` |
| `/api/state` | `mic_check.py` |
| `/audio/last.wav` | `mic_check.py` |

### 调用这些接口的文件（客户端）

| 路由 | 文件 |
|---|---|
| `/state` | `codemap.py` |
| `/briefing_snapshot` | `context.py` |
| `/state` | `context.py` |
| `/strategy` | `context.py` |
| `/api/v1/runs` | `listen.py` |
| `/api/v1/runs/%s/stream` | `listen.py` |
| `/state` | `listen.py` |
| `/laps` | `mcp_tools.py` |
| `/state` | `mcp_tools.py` |
| `/strategy` | `mcp_tools.py` |
| `/weather` | `mcp_tools.py` |
| `/laps` | `practice.py` |
| `/state` | `practice.py` |
| `/api/identity/secured` | `racenet.py` |
| `/state` | `radio.py` |
| `/radio` | `voice.py` |
| `/state` | `voice.py` |
| `/strategy` | `voice.py` |

## 三、读写哪些文件

| 文件 | 出现在 |
|---|---|
| `mic_aec.wav` | `aec_probe.py` |
| `mic_raw.wav` | `aec_probe.py` |
| `out.wav` | `aec_probe.py` |
| `rec.wav` | `aec_probe.py` |
| `ref.wav` | `aec_probe.py` |
| `aec_test.log` | `aec_test.py` |
| `mic_aec.wav` | `aec_test.py` |
| `mic_raw.wav` | `aec_test.py` |
| `ref.wav` | `aec_test.py` |
| `apikey.txt` | `ai_direct.py` |
| `✗ 缺失，去填 apikey.txt` | `ai_direct.py` |
| `asr.json` | `asr_cloud.py` |
| `state.json` | `atomicio.py` |
| `align_31.json` | `autofit.py` |
| `spline_31.json` | `autofit.py` |
| `align_31.json` | `autofit2.py` |
| `spline_31.json` | `autofit2.py` |
| `aligned.json` | `brakemap.py` |
| `layout.json` | `brakemap.py` |
| `garage.db` | `bridge.py` |
| `laps.txt` | `bridge.py` |
| `pits.json` | `bridge.py` |
| `warnings.log` | `bridge.py` |
| `spoken.txt` | `broadcast_audit.py` |
| `直连：没读到 apikey.txt` | `calc.py` |
| `AI_question.json` | `chat.py` |
| `apikey.txt` | `check-apikey.py` |
| `F1控制台.cmd` | `check-index.py` |
| `pits.json` | `check-index.py` |
| `run/session_type.txt` | `check-index.py` |
| `地图文件名，默认 索引.md` | `check-index.py` |
| `索引.md` | `check-index.py` |
| `cmd` | `codemap.py` |
| `code-map.json` | `codemap.py` |
| `code-map.md` | `codemap.py` |
| `codemap.snapshot.json` | `codemap.py` |
| `db` | `codemap.py` |
| `flag` | `codemap.py` |
| `json` | `codemap.py` |
| `lock` | `codemap.py` |
| `log` | `codemap.py` |
| `md` | `codemap.py` |
| `pid` | `codemap.py` |
| `txt` | `codemap.py` |
| `wav` | `codemap.py` |
| `变更记录.md` | `codemap.py` |
| `索引.md` | `codemap.py` |
| `脚本索引.md` | `codemap.py` |
| `F1控制台.cmd` | `desktop_icon.py` |
| `duck.json` | `duck.py` |
| `duck.log` | `duck.py` |
| `warnings.log` | `duck.py` |
| `ers_%d.json` | `ers_plan.py` |
| `track_%d.json` | `ers_plan.py` |
| `garage.db` | `garage.py` |
| `ptt.txt` | `healthcheck.py` |
| `garage.db` | `lapdata.py` |
| `lint.baseline.json` | `lint.py` |
| `AI_answer.txt` | `listen.py` |
| `AI_question.json` | `listen.py` |
| `heard.txt` | `listen.py` |
| `spoken.txt` | `listen.py` |
| `tokens.txt` | `listen.py` |
| `spline_31.json` | `lv_clean.py` |
| `align_31.json` | `lv_gates.py` |
| `gates_centerline.json` | `lv_gates.py` |
| `rivals_manual.json` | `manualtyre.py` |
| `mcp.log` | `mcp_tools.py` |
| `audio/last.wav` | `mic_check.py` |
| `last_speech.wav` | `mic_check.py` |
| `level_mic.wav` | `mic_check.py` |
| `level_ref.wav` | `mic_check.py` |
| `mic_check.log` | `mic_check.py` |
| `mute.flag` | `mode.py` |
| `session_type.txt` | `mode.py` |
| `speech_mode.txt` | `mode.py` |
| `heard.txt` | `panel.py` |
| `log` | `panel.py` |
| `mute.flag` | `panel.py` |
| `panel.pid` | `panel.py` |
| `pick-button.cmd` | `panel.py` |
| `show.flag` | `panel.py` |
| `test-button.cmd` | `panel.py` |
| `pits.json` | `pitentry.py` |
| `meta.json` | `prefetch_tracks.py` |
| `garage.db` | `quali.py` |
| `race_plan.json` | `race_plan.py` |
| `garage.db` | `race_report.py` |
| `index.json` | `racenet.py` |
| `leaderboard.json` | `racenet.py` |
| `spline.json` | `racenet.py` |
| `leaderboard.json` | `racenet_all.py` |
| `spline.json` | `racenet_all.py` |
| `本地没有 spline.json` | `racenet_all.py` |
| `ai_stops_%d.json` | `racestrategy.py` |
| `json` | `racestrategy.py` |
| `ring.json` | `racingline.py` |
| `segments.json` | `racingline.py` |
| `② 已经进过 garage.db` | `rawprune.py` |
| `garage.db` | `replay.py` |
| `f1bridge/spec/需求关联例外.json` | `reqgate.py` |
| `f1bridge/spec/需求冲突.json` | `reqgate.py` |
| `f1bridge/spec/需求台账.json` | `reqgate.py` |
| `树.md` | `reqgate.py` |
| `需求关联例外.json` | `reqgate.py` |
| `需求冲突.json` | `reqgate.py` |
| `需求台账.json` | `reqgate.py` |
| `v2_7_test.json` | `rivals.py` |
| `aligned.json` | `session_view.py` |
| `garage.db` | `session_view.py` |
| `spline.json` | `session_view.py` |
| `cut.flag` | `speech.py` |
| `sapi_%d.wav` | `speech.py` |
| `spoken.txt` | `speech.py` |
| `garage.db` | `stint_fit.py` |
| `json` | `stint_fit.py` |
| `apikey.txt` | `sup.py` |
| `mcp_f1.json` | `sup.py` |
| `ptt.txt` | `sup.py` |
| `status.txt` | `sup.py` |
| `stop.flag` | `sup.py` |
| `sup.pid` | `sup.py` |
| `voice.pid` | `sup.py` |
| `停止        双击 stop-all.cmd` | `sup.py` |
| `收到 stop.flag` | `sup.py` |
| `ring.json` | `telemetry_view.py` |
| `spec-fields.json` | `trace.py` |
| `台账.json` | `trace.py` |
| `树.md` | `trace.py` |
| `需求台账.json` | `trace.py` |
| `wav` | `tts_edge.py` |
| `tts.lock` | `ttslock.py` |
| `stints.json` | `tyre_model.py` |
| `udp-coverage.md` | `udpcover.py` |
| `规格纯文本-可搜索.txt` | `udpcover.py` |
| `AI_answer.txt` | `voice.py` |
| `AI_question.json` | `voice.py` |
| `_loopback.wav` | `voice.py` |
| `_phrases.json` | `voice.py` |
| `转接文件   AI_question.json / AI_answer.txt` | `voice.py` |
| `evidence.json` | `weekend_prep.py` |
| `garage.db` | `weekend_prep.py` |
| `ptt.txt` | `wheel.py` |

## 四、数据库表

| 表 | 出现在 |
|---|---|
| `SET` | `garage.py` |
| `events` | `garage.py` |
| `lap_revisions` | `garage.py` |
| `laps` | `garage.py` |
| `sessions` | `garage.py` |
| `sqlite_master` | `garage.py` |
| `stint_fits` | `garage.py` |
| `laps` | `lapdata.py` |
| `laps` | `quali.py` |
| `sessions` | `quali.py` |
| `events` | `race_report.py` |
| `sessions` | `race_report.py` |
| `laps` | `replay.py` |
| `laps` | `session_view.py` |
| `sessions` | `session_view.py` |
| `laps` | `weekend_prep.py` |
| `sessions` | `weekend_prep.py` |

## 五、协议常量表（包 ID / 字节数等）

- `_tyre_raw.py` · `COMPOUND`（0 项）：
- `bridge.py` · `PENALTY_TYPES`（0 项）：
- `drive.py` · `SURFACE`（0 项）：
- `ers.py` · `ERS_MODE`（0 项）：
- `garage.py` · `TRACKS`（0 项）：
- `packets.py` · `PACKET_NAMES`（0 项）：
- `packets.py` · `KNOWN_SIZES`（16 项）：0:1349, 1:753, 2:1285, 3:45, 4:1284, 5:1133, 6:1352, 7:1239, 8:1042, 9:954, 10:1041, 11:1460 …
- `packets.py` · `KNOWN_SIZES_2026`（17 项）：0:1325, 1:926, 2:1399, 3:45, 4:1470, 5:1233, 6:1448, 7:1445, 8:1134, 9:1062, 10:1133, 11:1460 …
- `packets.py` · `SESSION_LENGTH`（0 项）：
- `packets.py` · `RECOVERY_MODE`（0 项）：
- `packets.py` · `FLASHBACK_LIMIT`（0 项）：
- `packets.py` · `BRAKE_ASSIST`（0 项）：
- `packets.py` · `GEARBOX_ASSIST`（0 项）：
- `packets.py` · `RACING_LINE`（0 项）：
- `packets.py` · `CAR_DAMAGE_LEVEL`（0 项）：
- `packets.py` · `TYRE_COMPOUND`（0 项）：
- `packets.py` · `SESSION_TYPE`（0 项）：
- `packets.py` · `WEATHER`（0 项）：
- `packets.py` · `SAFETY_CAR`（0 项）：
- `packets.py` · `TEMP_CHANGE`（0 项）：
- `packets.py` · `PIT_STATUS`（0 项）：
- `packets.py` · `TEAMS`（0 项）：
- `packets.py` · `DRIVER_STATUS`（0 项）：
- `packets.py` · `FUEL_MIX`（0 项）：
- `packets.py` · `ERS_MODE`（0 项）：
- `packets.py` · `ERS_MODE_2026`（0 项）：
- `packets.py` · `RESULT_STATUS`（0 项）：
- `packets.py` · `PENALTY_TYPE`（0 项）：
- `packets.py` · `VISUAL_TYRE`（0 项）：
- `rawread.py` · `NAMES`（0 项）：
- `replayprobe.py` · `PKG`（0 项）：
- `replayprobe.py` · `TRACK`（0 项）：
- `replayprobe.py` · `SESSION`（0 项）：
- `replayprobe.py` · `WEATHER`（0 项）：
- `stint_fit.py` · `COMPOUND_NAME`（0 项）：
- `stint_fit.py` · `VISUAL_NAME`（0 项）：
- `tyre_labels.py` · `ACTUAL_NAME`（0 项）：
- `tyre_labels.py` · `VISUAL_COLOR`（0 项）：

## 六、函数索引

### `_tyre_raw.py`

- `scan()` L21
- `show()` L75
- `main()` L98

### `aec_probe.py`

- `pick_devices()` L64 — 返回 (loopback 采集对象, 麦克风对象)。找不到就抛异常说清楚。
- `list_devices()` L85
- `capture()` L96 — 两个线程同时录，各自阻塞 secs 秒后返回。
- `resample()` L135 — 线性插值降采样。48k→16k 是整数倍，先做 3 点平均压一下混叠。
- `to_i16()` L147
- `rms_db()` L152 — 信号电平，dBFS。满幅正弦约 -3 dBFS。
- `est_delay()` L158 — 互相关估延迟。返回 (延迟样本, 可信度 z)。
- `shift_ref()` L184 — 把参考信号平移 d 个样本，正数表示往后推。
- `run_aec()` L193 — 分帧喂 pyaec。返回消完的 int16。
- `run_aec3()` L207 — 调 AEC3 可执行文件，返回消完的 int16。
- `erle()` L241 — 回声抑制量（dB）。只在「纯回声段」算才有意义。
- `save_wav()` L250
- `main()` L261

### `aec_test.py`

- `snap()` L67
- `set_state()` L73
- `record_worker()` L100
- `get_engine()` L135 — 延迟加载识别引擎，只建一次。云端模式秒开；本地模式要加载模型，所以复用。
- `asr_both()` L145 — 对「原始」和「消回声后」各识别一遍，用来对比 AEC 到底帮了还是拖了。
- `process()` L173
- `main()` L549

### `ai_direct.py`

- `log()` L65
- `read_key()` L69
- `ask_model()` L83 — 调一次模型，流式累积，返回完整文本。失败抛异常。
- `ask_via_gateway()` L122 — 经本机 8098 网关问一句（CLI 登录态或本文件自己都行），返回完整文本。失败抛异常。
- `selftest()` L304
- `main()` L322

### `analysis.py`

- `nearby_rivals()` L29 — 紧挨着我前后几台车用的是什么胎、跑了多少圈。

### `asr_cloud.py`

- `configured()` L70
- `recognize()` L169 — 把一段 float32 音频转成文字。失败抛 CloudASRError（调用方负责退回本地）。

### `asr_test.py`

- `log_result()` L159 — 每次识别写一行 JSON。浏览器关掉历史就没了，落到盘上才能事后核对。
- `trim_speech()` L173 — 只留"有人在说话"的那一段，头尾的静音/音乐砍掉。
- `fix_audio()` L207 — 去直流偏置 + 按峰值拉到 -3 dBFS。
- `selftest()` L297 — 不开界面：录 1.5 秒，跑一次「麦克风 → 引擎 → 纠错」。
- `main()` L314

### `atomicio.py`

- `write_text_atomic()` L32 — 原子写文本。失败时抛异常，旧文件保持不变。
- `write_json_atomic()` L64 — 原子写 JSON（ensure_ascii=False，中文不转义）。

### `autofit.py`

- `build_base()` L26
- `build_dist()` L45
- `load_gates()` L57
- `project()` L63 — 游戏坐标 → 瓦片像素坐标。
- `score()` L79
- `search()` L86
- `main()` L113

### `autofit2.py`

- `deg2px()` L28
- `build_road_mask()` L35
- `load_gates()` L55
- `project()` L68
- `score()` L85
- `main()` L92

### `brakemap.py`

- `load()` L39
- `merc()` L45
- `build()` L87
- `main()` L199

### `bridge.py`

- `save_pits()` L139 — 原子写：走 atomicio（临时名带 pid/线程，被占用会自动重试）。
- `pit_approach()` L153 — 离进站口还有多少米。不知道进站口在哪就返回 None（当成"还远"）。
- `recent_incidents()` L221
- `warn()` L286
- `voice_loop()` L503 — 规则播报：只在事件发生时报，不刷屏。
- `rivals_snapshot()` L1000 — 全场每台车现在的胎：配方 + 这套跑了多少圈。
- `current_for_analysis()` L1059
- `lap_log()` L1096 — 每次玩家过线，往 logs/laps.txt 追一行（圈速 + 分段 + 电量 + 场次）。
- `rivals_estimate()` L1408 — 对手推算：全场每车"跑了几圈、停了几次、像什么胎、还要不要再停"。
- `on_packet()` L2104
- `garage_status()` L2215 — 落库对账：本场应该有几圈 / 库里有几圈 / 缺哪几圈。
- `pipeline_status()` L2250
- `snapshot()` L2320
- `briefing_snapshot()` L2326 — 同一次捕获里的 state + strategy（2026-12-29 修 A-01）。
- `run_http()` L2490
- `dump_loop()` L2498
- `game_udp_settings()` L2527 — 读游戏自己的配置文件，看它现在把遥测发到哪个端口。
- `game_running()` L2560 — F1 25 是不是开着。游戏退出时才把配置写盘，所以开着的时候文件里的值可能是旧的。
- `run_tray()` L2581 — 把桥挂到系统托盘。阻塞在托盘的消息循环里，直到用户选「退出」。
- `main()` L2620

### `broadcast_audit.py`

- `norm()` L59 — 归一化：只留中英文和数字。播报文本是 TTS 直接念的，不做改写，
- `load_broadcast()` L66 — 读 bridge 记的"算出来"那本账。坏行跳过，不中断。
- `load_spoken()` L87 — 读语音记的"念出来"那本账。
- `pair()` L112 — 把"要说的"和"真说了的"对上。返回 (对上的, 没对上的)。
- `analyse()` L150 — 出四类结论。返回一个 dict，渲染和自检都吃它。
- `render()` L255 — 出 HTML 全文。
- `main()` L396

### `calc.py`

- `safe_eval()` L66 — 只认数字和四则/幂/括号/白名单函数。非法一律抛 ValueError。
- `parse_json()` L99 — 模型偶尔包 ```json，偶尔前后带废话，尽量捞出来。
- `solve()` L132 — 问模型 → 拿算式 → 本地算。返回 dict，永不抛异常。
- `check()` L158 — 求值器自检：不碰网络、不花 token。用实测里模型算错的那几道当靶子。
- `main()` L195

### `chat.py`

- `bridge_get()` L43
- `telemetry_text()` L51 — 实时情报：交给 context.py 统一生成，别在这里再写一份（两份必然走样）
- `prime_telemetry()` L56 — 把遥测写进 AI_question.json —— ask_gateway 会从那里读上下文
- `speak()` L65
- `main()` L75

### `check-apikey.py`

- `main()` L25

### `check-index.py`

- `load_code()` L46 — 返回（所有 py 拼起来的文本, {文件名: 源码}）。
- `resolve_file()` L54 — 按名字在项目里找文件：先根目录，再递归（跳过第三方/产物目录）。
- `is_placeholder()` L66
- `main()` L70

### `coach.py`

- `is_dry()` L19
- `is_inter()` L23
- `is_wet()` L27
- `call()` L60 — 英文电台术语 + 中文解释。
- `lap_note()` L84 — 圈速只在**不对劲**的时候说。返回 (类型, 文本)。
- `penalty_plan()` L99 — 罚时**已经**被游戏报过了，这里只说"策略要怎么改"。
- `lap_diag()` L149 — 圈速慢了，找原因并给建议。
- `session_kind()` L208 — 'race' / 'quali' / 'practice' / 'other'
- `is_race()` L225
- `safety_car()` L231 — 安全车/虚拟安全车出来的那一下：进不进站。
- `grip_warning()` L302 — 赛道在变湿、但游戏还没报"下雨"—— 只在数据三条件同时成立时开口。
- `rain_start()` L319 — 刚开始下雨：换不换雨胎、换哪种。
- `rain_stop()` L353 — 雨停了：什么时候换回干胎。
- `rain_eta()` L368 — 预报说 N 分钟后下雨——提前那一下该干什么。
- `tyre_critical()` L390 — 胎撑不到终点——在还没进站的时候提醒一次该进站了。
- `active_plan()` L466 — 公开只读接口：当前会话内计划（红旗后生成）是否仍有效；无效返回 None。
- `plan_blocks_pit()` L474 — 计划说"这套胎跑到终点"，那就别再喊进站。
- `red_flag()` L508 — 红旗：比赛暂停，可以免费换胎 —— 这是重做策略的最好时机。
- `ers_plan()` L599 — 你问才答：这场电怎么分。
- `battle_plan()` L630 — 进攻 / 防守 —— 你主动问才答，带距离和电量。
- `fault_call()` L666 — 机械/电子故障：DRS、ERS、爆缸、卡死。
- `temps()` L704 — (最冷的刹车, 最冷的胎面, 最冷的胎体)，缺数据给 None
- `cold_warning()` L713 — 安全车下/刚换胎那两圈，刹车和轮胎会掉温度——重启那一下最容易锁死、打滑。
- `ers_warning()` L746 — ERS 只在两种情况下主动开口，其余一律闭嘴。
- `tyre_integrity()` L772 — 胎体损伤 / 起泡 —— 但**不能按绝对值报**。
- `yellow_flag()` L802 — 黄旗该怎么报 —— 关键是"你在不在黄旗区里"，不是报一个玩家看不懂的赛段编号。
- `chase_warning()` L837 — trend：每圈追近多少秒（正数 = 在追近）。
- `find_rival()` L914 — 按名次找"紧挨着前面那台车"，返回 (他的圈数据, 他的轮胎)。
- `traffic_after_pit()` L946 — 估算进站后的落点与会被谁堵。
- `pit_call()` L1001 — undercut / overcut 值不值得做。返回一句话或 None。
- `pit_traffic()` L1068 — 你问"进站会不会被堵"时回答：会落到谁后面、被堵多久。
- `rival_strategy()` L1088 — 预测前车还要不要停 —— 就是虚拟工程师说的"他会停一站/两站"。
- `data_gap_note()` L1150 — 算不出来的时候，**明确说算不出来、还要等什么**。

### `codemap.py`

- `scan_module()` L140
- `scan()` L184
- `write_maps()` L196
- `write_inventory()` L288 — 生成 脚本索引.md：按人维护的分组，把文件/行数/职责/跑法列成表。
- `snapshot_of()` L352
- `load_snapshot()` L361
- `diff()` L371
- `impact()` L387
- `check()` L437
- `record()` L495
- `selftest()` L534
- `main()` L605

### `context.py`

- `build()` L62 — 返回给 AI 的情报文本。桥不通时返回一句说明，不抛异常。

### `corners.py`

- `load_laps()` L36 — 切圈：**距离跨线 或 圈号变化** 都算换圈。
- `clean()` L82 — 同一个时间戳只留一条，再按距离排序。
- `bin_lap()` L99 — 按距离分桶：每桶取最低速（弯心判断要最低速）、最大油门、最大刹车。
- `smooth()` L117
- `find_apexes()` L127 — 速度的局部极小（窗口内最低 + 两侧高得够多）。返回索引列表。
- `brake_start()` L146 — 弯心往前找到"这一段进弯"的刹车起点。
- `corners_of()` L171
- `lap_time()` L188
- `pick()` L192
- `show()` L214
- `main()` L228

### `desktop_icon.py`

- `find_icon()` L51
- `check()` L85
- `build()` L114
- `main()` L142

### `drive.py`

- `fmt_t()` L45
- `drop_rewound()` L49 — 丢掉倒带（Flashback）之前的帧。
- `load()` L79
- `merge_events()` L96 — 按帧序号合并，隔得近的算一次
- `event_info()` L113
- `locking_wheels()` L126 — 这一帧有没有轮子锁死。返回 [(轮子, 轮速/车速, 滑移率), ...]
- `offroad_surfaces()` L148
- `spinning_wheels()` L153 — 驱动轮打滑：没在刹车、轮子转得比车速快很多。
- `report()` L183
- `main()` L313

### `duck.py`

- `target_procs()` L71 — 要压的进程 exe 名集合（小写）。raw 给了就用 raw，否则读 F1_DUCK_PROCS。
- `duck_ratio()` L78 — 压到原音量的几成。非法值退回默认 —— 这里绝不抛错拦住播报。
- `enabled()` L89
- `duck()` L511 — 压低目标进程的会话音量。返回本次实际压住的会话数（0 = 没找到/关掉/写盘失败）。
- `restore()` L541 — 恢复 duck() 压下去的音量。重入计数归零才真恢复；失败项保留记录等重试。
- `recover()` L565 — 启动 / 下次开口前调：把上次进程被硬杀（或上轮失败）没还的音量还回去。返回还原路数。
- `list_sessions()` L596 — 诊断用：[(实例 id, exe, pid, 音量)]（只列有进程名的会话）。

### `ers.py`

- `snapshot_from_raw()` L76 — 从一条完整的包 7 负载里取 ERS 快照。返回 (字段元组) 或 None。
- `snapshot_from_parsed()` L92 — 从 packets.parse_car_status() 的 dict 里取同一份快照（在线链路用这个）。
- `percent()` L103 — 电量百分比。分母是实测容量 4 MJ，不是假设值。
- `read_raw()` L232 — 读 raw 存档（可传多份，按先后拼成一整场），返回 (Book, 圈号查表)。
- `rows()` L278 — 把 Book 里的段转成给人看的行（字典列表）。
- `self_check()` L309 — 不碰存档、不碰网络的自检。改 packets.py / 本文件的偏移表之后必须跑。
- `main()` L346

### `ers_advice.py`

- `analyse()` L48
- `zones()` L111 — 把相邻的"全油门槽"合并成连续区段。
- `advise()` L138 — 分三类：优先放（长直道）/ 可以放（中段）/ 留着（刹车区）。
- `main()` L151

### `ers_map.py`

- `pick_lap()` L29
- `col_for()` L57
- `build()` L70

### `ers_plan.py`

- `measure()` L38 — 量每圈的回收/投放/跨线余量。返回 {lap: {...}}。
- `plan()` L75
- `main()` L119

### `fitpage.py`

- `inject()` L63
- `strip()` L72
- `parse_design()` L83
- `main()` L90

### `garage.py`

- `track_name()` L70
- `fmt()` L76
- `list_tracks()` L726
- `track_report()` L741
- `main()` L789

### `healthcheck.py`

- `check_bridge()` L74 — 三态：True 通 / False 坏了 / None 桥活着但游戏没在发数据。
- `check_voice()` L95
- `check_mic()` L105
- `check_asr()` L118
- `check_button()` L134
- `check_ai()` L154
- `check_persistence()` L212 — 数据落库完整性：预期圈集合 vs 库内有效圈集合。
- `voice_report()` L256 — 语音口令触发的一次简报（会被念出来，所以必须短）。
- `run()` L293 — 跑一遍自检。log 是回显函数（面板把它指向日志框）。返回 (通的项数, 总项数)。

### `incident.py`

- `load()` L30
- `split_by_rewind()` L43 — 按倒带切成若干次"尝试"：每次倒带之前的那段，就是一次被放弃的尝试
- `clean_laps()` L55 — 完整的圈：帧数接近 60×圈速，且距离覆盖 0~赛道长
- `analyse_attempt()` L71 — 分析一次出错尝试：找到停住/大幅掉速的地方，把它前后的操作列出来
- `describe()` L125 — 把一次异常和正常跑法对比，指出差别最大的那几项
- `main()` L147

### `lapdata.py`

- `normalize_compound()` L73 — 把**任意写法的 compound 原始值**归一到契约口径。
- `load_laps()` L354 — 统一取数入口。`raw` 优先；否则读 `db_path`。`track_id` 可筛。
- `find_raw()` L386 — 在已知位置里找一个 raw 文件；找不到返回 None。
- `find_snapshot_db()` L395 — G0 的库快照（db+wal 拷出来 checkpoint 过的那份）；找不到就退回同目录 garage.db。

### `lint.py`

- `fingerprint()` L40 — 指纹不带行号：行号会随编辑漂移，指纹要能跨版本对上。
- `check_file()` L45 — 返回 [(code, detail, line, message)]。
- `collect()` L100
- `load_baseline()` L108
- `main()` L118

### `listen.py`

- `gateway_alive()` L128 — 网关能连上就算活着（哪怕返回 404/405 也说明服务在）
- `is_muted()` L171 — 手动静音了吗（排位赛的默认静音不算——那是自动的）。
- `set_muted()` L176
- `control()` L181 — 识别控制口令。命中返回要回的那句话，否则 None。
- `looks_like_ambient()` L245 — 判断这句是不是"英文环境音"而不是他在说话。
- `is_self_echo()` L268 — 判断这句是不是"我们自己刚播报出去、又被麦克风收回来的"。
- `fix_asr()` L333 — 把识别结果里常见的同音错字纠正掉。返回 (新文本, 是否改过)。
- `conv_id_now()` L342 — 当前该用哪个会话 id。
- `ask_gateway()` L366 — 把问题交给网关，顺着 SSE 等回答，返回纯文本（失败返回 None）
- `whisper_language()` L543 — Whisper 用的 language 参数：ASR_LANG=auto/空 → None（让它自己判中英文）。
- `pick_engine()` L552 — auto：配了云端密钥就用云端，否则本地 SenseVoice，再退 Whisper
- `import_deps()` L573 — 麦克风 + 数组是硬依赖；识别引擎按需在 Engine 里自己导入
- `list_devices()` L585
- `mic_test()` L595
- `normalize()` L621
- `fix_homophones()` L637
- `find_wake()` L643 — 返回 (是否唤醒, 去掉唤醒词后的问题)。
- `beep()` L689 — 按键确认音。你盯着赛道，不看屏幕，靠这一声知道"它听见我按了"。
- `wait_for_wheel()` L768 — 按键模式但方向盘还没上线（先开控制台、后开 Pit House 是常态）：
- `main()` L789

### `lv_clean.py`

- `load_main_gates()` L15
- `load_lap()` L29
- `main()` L61

### `lv_gates.py`

- `deg2px()` L33
- `game2px()` L43
- `load_gates()` L54 — 赛道中心线（由左右边界取中点算出），不是车手的行车线。
- `load_lap()` L73
- `main()` L109

### `lv_lap_html.py`

- `deg2px()` L25
- `load_lap()` L32
- `main()` L67

### `lv_sat.py`

- `deg2px()` L28 — 经纬度 → 底图像素坐标（Web Mercator）。
- `pick_lap()` L36
- `build()` L65

### `lv_shape.py`

- `load()` L11
- `main()` L41

### `manualtyre.py`

- `add()` L61 — 记一条。同名同场覆盖。返回写入的条目。
- `load()` L73 — 取本场的手动记录：{车名: 条目}。
- `lookup()` L81 — 按当前圈取某车的手动配方。太旧就返回 None（默认 6 圈）。
- `parse()` L92 — 从一句中文里抠出 (车名, 配方, 圈号)。

### `mcp_tools.py`

- `t_briefing()` L136 — 同语音 AI 的情报简报，直接复用 context.build()。
- `t_state()` L149
- `t_strategy()` L185
- `t_laps()` L192
- `t_compare()` L221
- `t_weather()` L251
- `call_tool()` L262 — 执行一个工具：返回 (text, is_error, meta)，写一行日志。不抛异常。
- `handle()` L285 — 处理一条 JSON-RPC 消息。返回要写回的 dict；通知（无 id）返回 None。
- `serve()` L316 — stdio 主循环：一行一条 JSON-RPC，写回一行一条。
- `write_config()` L333 — 写 CLI 用的 --mcp-config 文件（command 用当前 Python 的绝对路径）。返回路径。
- `main()` L347

### `mic_check.py`

- `snap()` L71
- `set_state()` L79
- `record_vad()` L86 — 自适应门限：先听底噪，再等开口，说完静音 1 秒就停。
- `measure_level()` L147 — 同时录「系统在放什么」和「麦克风收到什么」，给出隔离度。
- `get_engine()` L244
- `do_asr()` L253
- `main()` L666

### `mode.py`

- `get()` L51 — 当前模式。
- `set()` L65 — 切模式，并清掉旧标记文件（两种表示方式不并存）。
- `is_quali()` L80
- `muted()` L84 — 这一刻是不是"全静音"。保留给旧调用方；新代码用 allows()。
- `session_override()` L102 — 手动指定的赛段 id；没设或设成 auto 就返回 None。非法值当没设。
- `set_session_override()` L115 — 手动指定赛段；传 None 表示交回自动识别。
- `effective()` L128 — 这一刻按哪个赛段判断，以及这个值是哪儿来的。
- `threshold()` L143 — 这一刻放行到哪一档（低于这个档位的不说）。
- `allows()` L172 — 这条播报现在能不能说。priority 见上面的 P_KEY / P_TACTIC / P_CHAT。
- `early_lap_muted()` L177 — 正赛前 3 圈要不要把这条按住。
- `describe()` L195 — 给人看的一句话（面板上用）。

### `packets.py`

- `ms_to_time()` L181 — 毫秒 -> 可读圈速；0 或无效返回 None
- `sector_to_ms()` L190
- `parse_header()` L198
- `parse_session()` L237
- `parse_lap_data()` L345
- `parse_car_telemetry()` L386
- `parse_car_status()` L410
- `parse_car_damage()` L462
- `parse_event()` L497 — 事件包（id=3）：只看两种。
- `parse_session_history()` L575
- `grid_count()` L631
- `parse_grid_lap()` L635 — 22（2025）/ 24（2026）台车的圈数据——只取做 undercut/overcut 要用的那几个字段。
- `parse_grid_telemetry()` L664 — 全场每台车的车遥测——整张表都在包里，只解析自己那一行等于白扔 21 台车。
- `parse_grid_status()` L690 — 22 / 24 台车的轮胎状态（配方 + 胎龄）——判断对手的胎有多旧。
- `parse_grid_damage()` L706 — 22 / 24 台车的磨损（四轮取最差）。
- `parse_car_setups()` L778 — 调校包（5）：22（2025）/ 24（2026）台车的翼角、胎压、刹车偏置、悬挂、油量。
- `parse_final_classification()` L836 — 成绩单（8）：整场跑完才来一次，给的是官方结果 —— 名次、积分、最快圈、罚时、几段胎。
- `parse_tyre_sets()` L866 — TyreSets（包 12）：这位车手还剩哪些胎、每套磨到什么程度。
- `parse_motion()` L927 — Motion（包 0）：玩家车的横向/纵向 g 值与姿态。
- `parse_grid_motion()` L954 — 22（2025）/ 24（2026）台车的世界坐标 —— 判"并排、贴身、谁把谁挤出线"只能靠它。
- `parse_participants()` L978 — Participants（包 4）：22（2025）/ 24（2026）台车是谁。
- `parse_lap_positions()` L1034 — LapPositions（包 15）：每一圈、每一台车（22/24）的名次。
- `parse_motion_ex()` L1059 — Motion Ex（包 13）：每轮的轮速、滑移率、滑移角。
- `parse_packet()` L1098 — 解析一个 UDP 包，返回 (packetId, dict)。无法解析时返回 (packetId, None)。

### `panel.py`

- `newest_log()` L52
- `tail()` L64
- `read_ptt()` L75
- `bridge_state()` L79 — 从桥拿一份实时数据，桥没开就返回 None
- `bridge_radio()` L91 — 取"当前局面"那段纯文本 —— 以前只能开浏览器看，现在直接放进窗口里。
- `main()` L796

### `pitentry.py`

- `load_laps()` L38
- `to_line()` L63
- `dev_profile()` L74 — 逐点算跟参考线的距离，返回 [(距离, 偏离)]（按赛道距离升序）。
- `onset()` L87 — 从后往前找脱离点：连续 need 个点都超过阈值的第一处。
- `all_laps()` L102 — 把多个录制里的圈全捞出来（进站圈和参考圈往往不在同一个文件里）。
- `median_line()` L113 — 多圈取中位数 → 一条"正常赛车线"。单圈当参考容易被那一圈自己的毛病带偏。
- `main()` L123

### `practice.py`

- `fmt_ms()` L69
- `parse_ms()` L76 — 既吃 92345 这样的毫秒整数，也吃 '1:32.345' 这样的字符串
- `linfit()` L94 — 最小二乘回归，返回 (斜率, 截距, R²)
- `mad()` L113
- `fetch_live()` L129
- `archive()` L139 — 把逐圈数据追加到存档文件里，桥重启也不会丢
- `demo_laps()` L161 — 造三套胎的数据，用来验证分析逻辑（退化率故意设成三种，方便对数）
- `stintify()` L199 — 把逐圈数据切成一套胎一组。
- `analyse_stint()` L234 — 算一组胎的各项指标
- `apply_fuel_correction()` L354 — 三组起跑油量差得多就做油量修正；差得少就不做（这时候系数不影响结论）
- `usable_laps()` L380 — 这套胎从全新跑到不能用，能撑几圈 = 两个限制里更严的那个
- `plan_strategy()` L400 — 枚举停站次数 × 每段用哪套胎 × 每段几圈，找总时间最短的
- `report()` L492
- `main()` L624

### `prefetch_tracks.py`

- `deg2num()` L56
- `fetch()` L63
- `do_track()` L69
- `main()` L108

### `quali.py`

- `fmt_ms()` L32
- `sec()` L38
- `sessions()` L42 — 所有赛段，按开始时间排。带每场有效圈数。
- `laps_of()` L55 — 取一场的圈，按圈号合并重复行。
- `best_sectors()` L89 — 三段各自的最好值 —— 拼起来就是理论最佳圈。
- `evolution()` L98 — 赛道演化：有效圈速对"第几个飞驰圈"做线性回归，返回秒/圈。
- `weak_sector()` L113 — 哪一段最不稳：最好成绩与次好成绩差得最多。
- `report()` L123
- `main()` L196

### `race_ops.py`

- `planned_stops()` L43
- `authority()` L69 — 返回 {"source": ..., "suppress": [key...], "reason": ...}。
- `filter_suppressed()` L90 — 按 authority 结果过滤候选播报。
- `annotate_plan_state()` L108 — 给 replan_remaining 的结果补“是否仍具权威”的标记（不改变计划数值）。
- `safety_car_decision()` L123 — 安全车/虚拟安全车下：进还是不进。
- `safety_car_output()` L188 — 安全车期间「唯一有效的进不进站输出」（bridge 与测试都走这里）。
- `pit_deviation()` L213 — numPitStops 增加后调用：对照计划判这次进站。
- `replan_remaining()` L268 — 剩余比赛怎么跑（只基于 plan + 当前状态，不重新生成赛前计划）。

### `race_plan.py`

- `validate()` L44 — 返回错误列表；空列表 = 可被桥使用。
- `save()` L82
- `load()` L95 — 返回 (plan, error)。任何异常都不抛，桥读文件失败只降级不使用。
- `build_plan()` L174 — 根据 evidence 生成可写盘、可被桥读取的策略 dict。
- `summary_line()` L276 — 给日志/面板/情报用的一行摘要。

### `race_report.py`

- `pick_session()` L44
- `build()` L56
- `render()` L130
- `main()` L212

### `racenet.py`

- `norm_track()` L77
- `load_token()` L86
- `api_get()` L101
- `grab_token_from_browser()` L158 — 从已登录的 Racenet 页面里把 access_token 抠出来（它在 SignalR 的 URL 参数里）。
- `dir_of()` L182
- `save_json()` L188
- `gates_of()` L195 — 取出主赛道（不含维修区）的门，按 id 排序。
- `gate_offsets()` L211
- `ea_line()` L216 — EA 标准行车线 = 门的位置连起来。
- `track_edges()` L221 — 左右赛道边缘（用门的位置 + 法线 + 左右限制推出来）。
- `corners_of()` L236 — 弯角：起点门 + 终点门。接口没给弯名，按顺序编号 T1..Tn。
- `brake_gate_ids()` L260
- `lap_points()` L267 — 把 ghost 的并行数组拼成逐点记录。
- `lap_meta()` L292
- `my_ssid()` L304 — 自己的 ssid 与显示名（/api/F125Stats/player 不给 ssid，要从身份接口取）。
- `my_times()` L318
- `dist_to_polyline()` L328
- `nearest_gate()` L344
- `deviation_report()` L354 — 逐弯给出「这一圈离 EA 标准线最远偏了多少米，偏在哪一侧」。
- `track_metres()` L387 — 每个门对应的沿赛道距离（米）。门是沿赛道顺序排的，累加相邻直线距离即可。
- `lateral_offsets()` L402 — 把一串 (x, z) 投影到赛道，返回 [(门的 id, 沿赛道米数, 横向偏移)]。
- `corner_times()` L435 — 每个弯用掉多少秒（按弯起止门对应的采样点时刻相减）。
- `speed_color()` L465
- `poly_d()` L475
- `lateral_profile()` L482 — 每个采样点相对 EA 标准线的横向偏移（米，左正右负）+ 沿赛道的进度 0~1。
- `build_chart()` L513 — 横向偏移曲线：横轴赛道进度，纵轴离标准线左右偏多少米。
- `build_svg()` L566 — 赛道 + EA 标准线（虚线）+ 若干条实跑线。
- `render()` L794 — laps: [{"ssid","ghost","meta","label","color","heat"}]，按圈速排好序。
- `main()` L904

### `racenet_all.py`

- `track_table()` L31
- `build_one()` L38 — 一条赛道：几何 + 榜单 + 前 N 名的圈 → 页面。
- `write_index()` L129
- `render_from_store()` L153 — 不发请求，用 trace/racenet/t<id>/ 里已经存下的数据重画页面。
- `main()` L203

### `racestrategy.py`

- `get_model()` L224 — 配方 → 统一模型 dict。真接口优先，缺失时走临时桩。
- `degrade_per_lap()` L230 — 瞬时掉速（s/圈，**不钳位**）。拿不到就 None。
- `predict_loss()` L235 — 相对掉速（不含 a）。可以是负数。拿不到就 None。
- `life_laps()` L240 — 到 cliff（默认 75% 磨损）的圈数。拿不到就 None —— 不许拿旧常数兜。
- `stint_breakdown()` L360 — 一段 stint 的逐圈账（C 对账用这个，别自己再积一次分）。
- `stint_cost()` L392 — 一段 stint 的累计时间成本（秒）= Σ 单圈计费 + 基线差（离散，不是积分）。
- `comps_of()` L518 — 本场可用的配方列表（按软硬排序）。
- `plan_race()` L576 — 算这一场该怎么停：0..max_stops 每种停站次数的最优方案 + 窗口 + 边际站。
- `predict_next_stop()` L958 — 他还撑得住吗：当前掉速若持续，剩余圈多损失多少 vs 进站代价。
- `learn_ai_stops()` L1019 — 学 AI 的*策略*停站 —— **这是赛后对照，不是预测**。
- `read_start_compounds()` L1076 — 从 TyreSets（包 12）读每车在开赛几圈时装的是什么胎。
- `selftest()` L1116
- `main()` L1188

### `racingline.py`

- `project()` L38
- `curvature()` L49 — 三点法曲率（1/m），带符号：正=左弯，负=右弯。
- `smooth()` L68
- `build()` L78
- `to_svg()` L124
- `main()` L175

### `radio.py`

- `read_state()` L45
- `judge()` L62 — 返回 (能不能说, 原因)。st 是 /state 的完整结构。
- `describe()` L100 — 给日志用的一句话，看清现在卡在哪

### `rawprune.py`

- `group_sessions()` L44 — items: [(时间戳, 路径)]，按时间排序后按间隔切场。返回 [[路径...], ...]
- `main()` L57

### `rawread.py`

- `iter_packets()` L27 — 逐条产出 (时间戳, 负载)。文件坏了就停在坏的地方，不抛异常。
- `pid_of()` L59 — 包 ID 在 header 的**偏移 6**（0 起）。
- `main()` L69

### `replay.py`

- `load()` L32
- `to_state()` L46 — 把一行圈记录还原成"跨线那一刻"的 state。
- `as_lap_record()` L64
- `main()` L77

### `replaycap.py`

- `port_from_xml()` L53 — 从游戏 XML 读遥测目标。这是唯一的权威来源，别信端口表。
- `main()` L180

### `replayprobe.py`

- `port_from_xml()` L67 — 从游戏的 hardware_settings_config.xml 读遥测目标。权威来源是这份文件。
- `game_running()` L86 — 查游戏进程在不在。返回 True/False，查不出来返回 None。
- `main()` L106
- `report()` L181 — 把收到的结果打印成人能读的结论。返回进程退出码。

### `replaytest.py`

- `case_normal()` L131
- `case_drop5()` L142
- `case_damage()` L162
- `case_flashback()` L171
- `case_finish()` L193
- `case_restart()` L203 — 真重启：关连接 → 新连接 → 空内存 → 只从库里恢复 → 再重放同一份 raw。
- `main()` L232

### `reqgate.py`

- `file_symbols()` L71 — 返回 (top_funcs, classes, methods)；methods 是 {类名: {方法名}}。
- `resolve_impl()` L91 — 校验一条 impl；返回错误字符串或 None。
- `run_checks()` L268 — 返回 (errors, warnings, info)。errors 非空即不通过。
- `parse_message_decl()` L286 — 从提交说明里取 (req_ids, noreq_reason)。
- `check_commit_message()` L298 — 返回 (errors, warnings)。staged 可传列表（测试用）；默认读 git 暂存区。
- `reverse_lookup()` L352 — 从函数名/文件名反查需求；找不到就明确说「无需求依据 / 见例外」。
- `main()` L370

### `selftest.py`

- `header()` L21
- `main()` L25

### `session_view.py`

- `mode_code()` L60 — ERS 模式可能是中文名（解析层）也可能是数字（老数据/测试），两种都认。
- `scan_traces()` L75
- `load_frames()` L90
- `split_runs()` L107
- `sector_times()` L121
- `smooth_arr()` L132 — 滑动平均，按环回处理首尾（一圈本来首尾相接）。
- `db_index()` L150 — garage.db：圈速 → 场次类型 / 配方 / 胎龄 / ERS。
- `trace_time()` L169 — trace 文件名里的时间（bridge.py 用 trace_YYYYMMDD_HHMMSS 命名）。
- `match_db()` L179 — 把一串圈对到数据库里的场次。
- `racenet_track()` L226 — Racenet 的赛道几何（世界坐标）：中线 + 左右边缘。没有就返回 None。
- `aligned_ring()` L257 — 没有世界坐标时的退路：沿圈每 5 米的经纬度环。
- `lap_payload()` L274
- `build_session()` L294
- `project()` L377 — 把所有点投到同一块画布上。
- `add_delta()` L439
- `polyline()` L467
- `build_html()` L870
- `main()` L906

### `set-port.py`

- `find_config()` L30 — 找游戏的遥测配置文件。用户目录可能被 OneDrive 重定向，所以几个位置都试。
- `read_udp_tag()` L45 — 返回 (完整<udp>标签, 在文件里的起始位置, 原始字节)
- `field()` L54
- `game_running()` L59
- `show()` L69
- `set_port()` L91
- `set_broadcast()` L144 — 把游戏 XML 里的 <udp broadcast="true/false"> 改掉。
- `set_telemetry()` L187 — 改 <udp yourTelemetry="restricted|public">。
- `main()` L221

### `setup-hooks.py`

- `repo_root()` L34 — 仓库根目录。不在 git 仓库里就返回 None。
- `main()` L46

### `speech.py`

- `speak()` L57 — 跑一次系统语音，跑完返回 (returncode, stdout, stderr)。可以被 cut() 打断。
- `cut()` L81 — 掐掉当前这句（本进程内）。返回是否真的掐了。
- `play_wav()` L102 — 用系统 API 直接播 WAV：不起进程、不占内存、可以被 cut() 打断。
- `sapi_say()` L182 — 系统语音退路：先落 WAV，把响度提上来，再播（顺便可被 cut() 掐断）。
- `say_text()` L210 — 念一句话。返回跟 speak() 一样的 (returncode, out, err)。
- `prewarm()` L244 — 启动时预热一次神经语音。
- `request_cut()` L261 — 跨进程打断：本进程立刻停，同时写信号让对面也停。
- `watch()` L272 — 起后台线程盯 cut.flag。
- `clear_flag()` L307 — 程序启动时清掉上次残留的信号，免得第一句话被误掐。

### `stint_fit.py`

- `compound_id_from_name()` L104 — 'C3'/'半雨胎' → C 号；'软'/'硬'（视觉名）→ None（未知，不许猜）。
- `visual_id_from_name()` L123 — 视觉配方：数字或 '软/中/硬/半雨/全雨'；C 号不算视觉，返回 None。
- `compound_label()` L136 — 给出 C 号。**不给颜色**：颜色只走 `tyre_labels.tyre_label()`。
- `read_laps()` L160 — 走 A 的适配层 `lapdata.load_laps`。
- `read_raw_files()` L172 — 一份比赛常被切成几个 raw 文件：圈号接得上就并成同一场，接不上就整体偏移。
- `fit_stint()` L473 — 一段（同一套胎）→ 一个结果 dict。
- `analyse()` L655 — 输入契约 dict（或旧的 ms/age/compound 写法），返回 (结果列表, 剔除计数)。
- `write_fits_json()` L693 — 版本化落盘：v2_<trackId>_<YYYYMMDD>.json；同名已存在就加时分秒，绝不覆盖。
- `main()` L763

### `sup.py`

- `log()` L121
- `status()` L126 — 写一行进度给 start-all.cmd 看
- `port_open()` L135
- `alive()` L143 — CHILDREN 里这个子进程还活着吗。
- `wait_port()` L153
- `daemonize_stdio()` L162 — 后台模式：把自己的输出改到日志文件，并且**真的把句柄换掉**。
- `pid_alive()` L182 — Windows 上绝对不能用 os.kill(pid, 0) —— 那个会真的把进程杀掉，
- `find_first()` L205
- `open_log()` L212 — 返回打开的文件对象（不是路径！spawn 要拿它当 stdout）
- `spawn()` L221 — 起一个没有窗口的子进程。
- `start_gateway()` L279
- `game_udp_port()` L344 — 读游戏 XML 里的 <udp port="...">，读不到返回 None。
- `game_udp_broadcast()` L368 — 游戏 XML 里 <udp broadcast="true"> 吗？读不到当 False。
- `start_bridge()` L387
- `start_replaycap()` L433 — 22 车格录制：桥已经把包转发到 GRID_PORT，这里绑住它落盘。
- `read_ptt_button()` L448 — ptt.txt 里存着"说话键"是方向盘第几号按钮（wheel.py --pick 写的）。
- `joystick_ready()` L460 — 方向盘在不在（listen.py 启动时用 wheel.devices() 做同一判断）。
- `voice_trigger_hint()` L473 — 给面板那句"现在就能…"用：说的是语音进程真正会走的触发方式。
- `start_voice()` L487
- `stop_all()` L530
- `main()` L570

### `telemetry_view.py`

- `pick_trace()` L30
- `load_lap()` L39
- `downsample()` L60
- `track_path()` L67 — 返回 (path d, viewW, viewH, 每米对应的展示比例, [dist→index 用的累计里程])。
- `build_html()` L120
- `main()` L227

### `trace.py`

- `load_spec()` L56
- `spec_fields()` L60
- `spec_size()` L64
- `code_structs()` L68 — 直接 import packets.py，拿它真实的 struct.Struct 对象（不复制常量）。
- `code_uses()` L76 — 这个字段名在代码里出现在哪（含 packets.py 里的别名写法）。
- `expand_types()` L97 — 把 '<Bbb4H' 展开成 [uint8, int8, int8, uint16, uint16, uint16, uint16]。
- `code_unpacks()` L113 — 找 `a, b, c = XXX.unpack_from(...)` 这种命名解包。
- `build_aliases()` L136 — 按「类型序列」把代码里的局部变量对回规格字段名。类型必须逐个吻合，否则不认。
- `build_ledger()` L166
- `check_sizes()` L211 — 返回（真不一致, 无法自动校验）。差额要算上 29 字节包头。
- `write_tree()` L238
- `cmd_build()` L295
- `cmd_check()` L318
- `cmd_field()` L332
- `cmd_req()` L375
- `cmd_tree()` L392
- `main()` L400

### `trackmap.py`

- `lap_length()` L34 — 一圈长度 = lapDistance 的最大值（跨线会归零，取全文件最大值即可）。
- `profile()` L53 — 按 5 m 一格，累积多圈的速度/油门样本（距离取最近一次包 2 的值）。
- `detect()` L82
- `main()` L137

### `tray.py`

- `find_game_icon()` L119 — 找 F1 25 的 exe，用它的图标。找不到就返回空，走系统默认图标。

### `tts_edge.py`

- `available()` L39 — 依赖装没装（bridge 跑在系统 python 上，可能没有这两个包）。
- `cached_wav()` L56 — 这条已经有现成的 WAV 吗？
- `loudness_norm()` L83 — float32 [-1,1] 的语音 → 按 RMS 提到目标响度，峰值用**软膝限幅**压住。
- `normalize_wav()` L110 — 就地改一个 16bit 单声道 WAV 的音量。SAPI 退路也走这个，两套声音响度一致。
- `build()` L158 — 合成一条并落盘，返回 WAV 路径；失败返回 None。
- `prewarm()` L199 — 赛前把常说的话先合成好。失败就算了，不阻塞。
- `cache_stats()` L215
- `main()` L228

### `tyre_labels.py`

- `as_int_id()` L57 — 把 id 规整成 int；拿不到就 None。接受 int / 数字字符串（库里是 TEXT）。
- `actual_name()` L72 — actual 配方 id → 名字。16->"C5" … 22->"C6", 7->"半雨胎", 8->"全雨胎", 其它/None->None。
- `visual_color()` L77 — visual id → 颜色。16->"红", 17->"黄", 18->"白", 7->"绿", 8->"蓝", 其它/None->None。
- `tyre_label()` L87 — 配方 + 视觉 → 展示用的标签字典。
- `actual_id_of()` L109 — 把各种写法的**物理配方**还原成 C 号 id；还原不出来 None。
- `visual_id_of()` L127 — 把各种写法的**视觉**还原成 visual id；还原不出来 None。

### `tyre_model.py`

- `get_model()` L348 — 按 (赛道, 配方) 取模型。**找不到就 available=False，绝不跨赛道借用。**
- `predict_loss()` L455 — age_from → age_to 的**相对**圈速损失（秒，正=变慢）。
- `degrade_per_lap()` L482 — 该胎龄下的瞬时斜率（秒/圈）。线性就是 b；二次是 α + 2β·age。
- `life_laps()` L505 — 跑到 cliff_wear_pct% 磨损大约几圈。没有磨损参数/外推太远 → None。
- `list_models()` L563 — 列出当前 fits 目录里的模型（每个 (赛道, 配方) 一条，已按最新版挑选）。

### `udpcover.py`

- `words()` L79 — 把 m_tyresSurfaceTemperature / tyresSurfaceTempC 都拆成词根集合。
- `load_spec()` L92 — {struct 名: [(字段名, 注释)]}。名字可能是折行的残片，但字段一定完整。
- `pick_struct()` L108 — 按独有字段认出是哪个 struct。
- `code_keys()` L121 — packets.py 每个 parse 函数会吐出来的 key。
- `users()` L149 — 这个 key 除了 packets.py，还被哪些文件用过。
- `render()` L161
- `main()` L191

### `voice.py`

- `parse_hotkey()` L85
- `hotkey_loop()` L100 — 注册全局热键并等它被按下。游戏全屏时也能收到（不碰游戏进程，反作弊无关）。
- `xinput_loop()` L179 — 轮询：按钮从松到按的瞬间触发一次。
- `list_xinput()` L192
- `strip_wake()` L446 — 把唤醒词从句子里去掉，剩下的才是真正的问题。
- `get_json()` L457
- `get_text()` L465
- `sec()` L473
- `is_check_phrase()` L479 — 是不是"做一次联通检查"的口令。
- `build_answer()` L510 — 返回 (回答文本, 是否答得了)。答不了就交给 AI。
- `relay_to_ai()` L754 — 本地答不了 -> 把问题和当前遥测快照存下来，等 AI 回答。
- `one_turn()` L773
- `watch_ai_answer()` L789 — AI 把答案写进 AI_answer.txt，这里检测到变化就念出来。
- `main()` L808

### `weekend_prep.py`

- `scan_file()` L72 — 扫一个 raw，抽出练习赛里的完整圈记录。返回 dict(laps=[...], session_type_ids=set())。
- `summarize()` L154 — 把 scan_file 的 laps 汇总成 compounds / fuelPerLapKg / notes。纯函数，便于单测。
- `pit_loss_from_garage()` L245 — 同赛道历史正赛的两圈法实测进站损失（进站圈+出站圈−2×干净圈中位数）。
- `collect_evidence()` L281 — 扫描 raw → evidence dict（可直接喂 race_plan.build_plan）。
- `main()` L355

### `wheel.py`

- `devices()` L63 — 返回 [(设备号, 名字, 按钮数, 是否在线)]
- `buttons()` L79 — 当前按下的按钮位掩码。读不到返回 None。
- `pressed_numbers()` L89 — 位掩码 → 按钮编号列表（1 开始，和方向盘上的第几个键对得上）

