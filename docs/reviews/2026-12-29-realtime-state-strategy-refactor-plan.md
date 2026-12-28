# F1 AI 工程师：实时状态与策略输出架构重构实施方案

日期：2026-12-29  
状态：设计方案，尚未实施；不修改运行代码  
依据：`架构图.md`、`索引.md`、`code-map.md`、`bridge.py`、`analysis.py`、`coach.py`、`context.py`、`radio.py`。

## 一、结论与边界

**建议小范围架构重构，不重写项目，也不新建第二套中央数据库。** 已有 `LIVE` 实时状态、`lapctx` 圈事件、`garage.db` 持久化、`analysis.LapLog`、`coach` 决策和 `radio` 排程。保留既有职责与模型。

目标只涉及：①同版本状态快照；②高影响策略指令的有效性和冲突门禁；③排队播报前的过期检查；④可诊断日志。修复 `penalty_plan` 的已确认错误另列为业务缺陷修复。

## 二、经源码确认的现状

- `bridge.current_for_analysis()` 在锁内浅拷贝 `LIVE`，但不输出统一版本/游戏时间/回退代数。
- `bridge` 每秒计算 `LOG.strategy(st)`，`/strategy` 又独立调用 `LOG.strategy(current_for_analysis())`。
- `context.build()` 分别请求 `/state` 与 `/strategy`，无同版本检查；失败可使用 45 秒内缓存（有提示，但不应作为确定性行动依据）。
- `coach.penalty_plan()` 根据罚时和剩余圈数直接要求追回时间/进站，未检查净领先，已复现对应用户反馈。
- `radio.Radio.put()` 只接收 `(text, urgent, cut)`，队列元素仅 `(queued_at,text,urgent)`；`_worker()` 在播报前只检查驾驶是否适合说话，**不重新检查策略是否仍有效**。
- `radio._worker()` 等待达到 4 秒（紧急）/10 秒（普通）后会“直接说”，即使 `judge()` 返回不适合说话；该行为是现有明确设计，是否修改应独立评估，不与策略重构混为一谈。
- `lapctx` 和 `bridge._on_rewind()` 已有成熟 Flashback 机制，应复用而非重造。

## 三、目标数据契约

由桥内部唯一的快照生产者生成**不可变/防共享修改**的 `RaceSnapshot`（可以先用普通 dict，不强制引入大型框架）：

```text
snapshot_id       单调递增的本地版本号
session_uid       场次身份
rewind_epoch      每次确认/检测到回退后递增
game_frame_id     最近有效游戏帧号（可用时）
game_time_s       游戏内时间（可用时）
received_at       本机单调时钟接收时间
freshness         每类关键数据的年龄/有效性
state             当前比赛状态字段（保留既有键名以兼容）
strategy          基于同一 state 计算的策略结果
```

**注意**：UDP 各包异步到达，统一快照不是宣称“所有字段来自同一游戏帧”，而是明确记录各字段最近更新时间并执行可用性门禁。缺失不能用 0 冒充；回退后旧 epoch 的决策全部失效。

对外先增设兼容的 `/briefing_snapshot`（名字实施时可调整），一次返回状态+策略+版本信息；保留 `/state`、`/strategy`，旧调用方不立即迁移。

## 四、建议对象：从文字升级为有元数据的 Advice

高影响策略建议在 `coach` 计算后形成结构化对象：

```text
key / action / text / priority
session_uid / rewind_epoch / snapshot_id
created_at / expires_at
preconditions (position, gaps, tyre, pit state, lap range, etc.)
reason_code / inputs_summary / confidence
```

不要求所有旧播报一次性改造：先覆盖 `penalty_plan`、`pit_call`、`tyre_critical` 和安全车进站建议。其他普通信息仍可走旧 `fire(text)`。

策略仲裁仅拦截**明显失效或互斥的行动建议**：例如已经进站却再叫进、Flashback 后旧指令、P1 罚时仍被净领先覆盖却叫追赶；不能把“有不确定性”的对手预测当成缺陷。

## 五、Radio 出队有效性校验

当前 `radio.py` 只在排队期间根据刹车、方向盘和速度找播报窗口。对高影响 Advice，在**真正发声前**调用桥提供的只读有效性校验（或携带可安全读取的最新状态），检查：
- 场次/回退 epoch 一致；
- 未超过有效期；
- 关键前提（名次、进站状态、轮胎、圈数等）仍成立；
- 如失败则丢弃并记录原因，不把旧建议念出来。

保持 `Radio.put(text,...)` 兼容；新增 `put_advice(...)` 或可选 metadata 参数。不能让同步 HTTP 校验阻塞 UDP 接收线程；失败时对高风险行动指令采用保守静默，并记日志。

## 六、实施步骤（建议一轮完成，分小提交）

1. **只读观测**：补快照版本、字段新鲜度和建议决策日志；记录同一事件从收包、策略计算、入队到播报的 ID。
2. **同源快照**：桥统一生成状态+策略，`context.py` 优先使用组合接口；旧接口兼容。
3. **行动门禁**：先为罚时/进站/轮胎临界加决策前提，修正已确认的罚时净领先错误；其他启发式规则暂不重写。
4. **出队校验**：`radio.py` 仅针对高影响指令校验 epoch、TTL、关键前提；普通播报保持原逻辑。
5. **验证与回滚**：增加测试，保留功能开关以便比较新旧播报，不新增独立数据库。

## 七、验收用例

| 场景 | 必须满足 |
|---|---|
| 卡塔尔 P1、领先 22s、罚时 3s | 不要求追回三秒或额外换软胎 |
| P1、领先 2s、罚时 3s | 明确存在罚时威胁，但不无条件要求进站 |
| 建议进站后已经换胎 | 旧 Box 指令出队前取消 |
| Flashback 回到罚时前 | 旧罚时与旧 epoch 建议不得播报 |
| /state 和 /strategy 跨时刻更新 | 组合接口保持版本一致，并标注各字段年龄 |
| 桥临时无响应 | 不用 45s 缓存生成确定性行动指令；普通问答可明确提示旧快照 |
| 正常对手进站预测 | 允许“我认为”，不因预测不确定而被阻断 |
| 正常赛车周末 | UDP 接收、MOZA 转发、TTS、GUI、SQLite、已有回退逻辑不回归 |

验证命令遵循现有 `索引.md` 和 `交接.md`：`selftest.py`、`replaytest.py`、相关 tests、`lint.py`、`codemap.py --check`；真实比赛或录制 raw 的回放验收。已有基线失败须与新增失败区分。

## 八、明确不做

- 不重写 UDP 解析、`lapctx`、SQLite、轮胎数学模型、ASR/TTS、GUI。
- 不新建第二套持久化“中央数据库”，不引入复杂 MPC。
- 不恢复已撤销的 P1-03（对手预测阈值）和 P1-06（红旗天气建议）。
- 不为理论边界无限递归审查：一次集中修复后转回放/实机验证。
- 未经用户确认不直接修改运行代码。

## 九、实施前必须核实

1. 当前代码的 `LIVE` 写入、锁与回退清理路径，明确哪些字段已附帧号/时间。
2. `voice.py`、`listen.py`、`mcp_tools.py` 对旧 HTTP 返回格式的依赖。
3. `radio.py` 在普通/紧急消息、抢话和失败降级时的行为与测试覆盖。
4. 现有日志和 raw 是否能复现卡塔尔那场；若没有，以合成状态回归测试替代，不伪称已实机验证。
