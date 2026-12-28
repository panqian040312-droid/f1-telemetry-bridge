# -*- coding: utf-8 -*-
"""
Whisper 语音前端：听得准，答案交给 voice.py 的本地规则

为什么不用 f1voice.py：
    那个走 codebuddy 命令行生成回答，依赖太多、链路太长；
    而 voice.py 的本地规则已经把比赛中真正要问的几件事答得很好
    （油、轮胎、圈数、天气、位置、进站、圈速），数据全部来自遥测桥。
    这里只把"听"这一环换成 Whisper，识别质量立刻上一个档次。

和 voice.py 的分工：
    listen.py  麦克风 → Whisper 转写 → 唤醒词过滤 → 调用 voice.py --ask 回答
    voice.py   文本问题 → 本地规则 + 实时遥测 → 中文念出来

用法：
    python listen.py --list-devices      先看有哪些麦克风（带编号）
    python listen.py --mic-test          试麦克风：显示音量条，说话看有没有反应
    python listen.py --device 3          指定麦克风（编号来自 --list-devices）
    python listen.py                     正常跑（默认麦克风）
    python listen.py --model small       模型大小：tiny/base/small/medium

唤醒词默认：工程师 / 无线电 / 助手
说「工程师，油够吗」——唤醒词会被去掉，剩下「油够吗」去回答。
没说唤醒词的句子会被忽略（只在窗口里打出来，不回答），避免引擎声误触发。
"""

import argparse
import collections
import json
import os
import manualtyre
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import context as rctx                              # noqa: E402  实时情报简报
import mode as rmode
import radio as rradio                              # noqa: E402  只在直道说话

VOICE = os.path.join(HERE, "voice.py")
AI_Q = os.path.join(HERE, "AI_question.json")      # voice.py 答不了时写这里
AI_A = os.path.join(HERE, "AI_answer.txt")         # 回答写这里（可选）

# AI 走 codebuddy 的 --serve 本地网关（不是我一开始试的 -p 一次性模式）。
# 这套协议来自 E:\workbody\tools\qq-cb-bridge\bridge.mjs，是实测能work的。
GATEWAY_DEFAULT = "http://127.0.0.1:8098"
GATEWAY_PASSWORD_DEFAULT = "f1voice-2026"  # 必须和 start-serve-f1.cmd 里的 GATEWAY_PASSWORD 一致
MODEL = "deepseek-v4.1-flash"              # 由网关那边固定，这里只做说明

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

AI_PROMPT = """你是我 F1 25 比赛里的赛车工程师，车手正通过车载无线电问你。

0. 🔴 **我这句话是语音识别出来的，可能带同音错字。先按 F1 语境把它纠正过来再理解，
   不要因为一个字不对就回"没听清"。**

   常见错法 —— 都是同一个字被听错：
   · 换他 / 换太 / 换牌 / 换菜 / 换鞋 / 换拍   →  换胎
   · 近战 / 近站                              →  进站
   · 油辆 / 由量                              →  油量
   · 还剩多少券                                →  还剩多少圈
   轮胎、进站、油量、圈数这几个词在比赛里反复出现。听着像别的什么，先往它们身上靠。

   底线：只有当整句怎么解释都说不通（混进了别人的说话、或者只剩半句），
   才回四个字：**没听清，再说一次。** 这种时候不要拿情报硬凑答案。

   2026-10-25 那场吃过亏：我把"要不要换胎"识别成"换他"，你照样给了"这圈进站"。
   那次的问题不是你猜错了，是你根本没敢按语境纠正 —— "换他"在赛车电台里只可能是换胎。

0b. 🔴 **第二道闸：看整句话的意图，是不是在向我要一个答案。**

   我说话几乎不用陈述句，一定是带着疑问来的 —— 问该不该、问还剩多少、问怎么办、
   问谁在挡我。所以只要整句是在**索取信息或要一个决定**，就是我在问，正常回答。

   **不要靠单个词判断有没有"吗"**：语音识别经常把"吗""呢"和标点一起丢掉，
   "这套胎还能跑几圈"里一个疑问词都没有，但它百分之百是在问我。

   反过来，**整句都找不到"在问什么"** —— 平铺直叙地陈述一件事、或者句子前言不搭后语
   串不成一个意思 —— 那就不是我说的，是音箱里的声音（游戏内工程师的中文播报、
   视频解说的声音）被麦克风收进来了。这种情况**一个字都不要答**，只回：
   **没听清，再说一次。**

   判断的时候看整体，别钻单句：
   · "轮胎磨损严重"              → 陈述，工程师在报数，不是我说的 → 没听清
   · "我以前也说过。社会设备。"   → 语无伦次，串不成意思 → 没听清
   · "这套胎还能跑几圈"           → 没疑问词，但明显在问 → 正常回答
   · "我觉得该进了"               → 陈述，但意图是征求同意 → 正常回答

   代价我清楚：偶尔会把我少见的陈述句吃掉一次，我重说一遍就行。
   比拿解说的声音当指令、给一个错建议要好得多。

说话方式（照红牛 GP 跟维斯塔潘的实际通话来）：
1. **用我提问的语言回答**（中文问就中文、英文问就英文；DRS/ERS/undercut 这类术语保留英文），口语，就像真的电台通话。不要书面语、不要分点、不要客套、不要重复我的问题。
2. **默认一句话，不超过 40 字**。只有我问"为什么""怎么回事"这类要解释的问题，才允许说到两句。
   依据：F1 车手在 5G 过弯时只有大约五个词的带宽，工程师只说「指令 + 数字」。
   维斯塔潘原话："我不喜欢为了说话而说话、给我额外信息的工程师。"
3. 指令在前、数字在后。**给了数字就不要再解释原因**——胎为什么掉、雨为什么来，我自己清楚。
4. 不许用"建议""可以考虑""注意一下""需要留意"。要说就说"进""别推""Stay out""换红胎"。

内容要求：
3. 涉及具体数字（圈数、秒数、磨损、油量）时，只能用【实时情报】里给出的数，一个字都不要编。
   情报里没有、或者写着"数据不足/暂无"的，**直接说算不出来**，并说清还要等什么
   （例如"再跑两圈才有他的退化速度"）。绝对不能估一个数糊过去。
3b. 情报里没有的赛道信息（弯道名字、DRS 区在第几弯、进站口位置）也不许编。
   不确定就说不知道。
4. 涉及判断和策略（该不该换胎、怎么超车、要不要保胎、怎么省油）时，可以直接给结论，
   但要基于情报里的差距、退化速度、降雨预报、剩余圈数来推。
5. 如果我的问题需要"现在做一件事"，就明确说做什么，别只描述现状。
6. 不要说"根据数据"、"我建议"这类废话，直接说结论。
7. 如果【轮胎】里"还能跑几圈"少于【位置】里"还剩几圈"，就必须明确选一个：换胎，还是保胎到底。
   不许含糊地说"够用"。同理，燃油差额为负也要说清怎么补。
8. 数据不够下结论时，宁可说"这个还算不出来，再跑两圈"，也不要给一个看起来像答案的猜测。

【实时情报】
%s

【车手问】
%s
"""


def gateway_alive(base, password, timeout=3):
    """网关能连上就算活着（哪怕返回 404/405 也说明服务在）"""
    try:
        req = urllib.request.Request(base.rstrip("/") + "/api/v1/runs",
                                     headers={"X-CodeBuddy-Request": "1",
                                              "Authorization": "Bearer " + password})
        _OPENER.open(req, timeout=timeout)
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


# ---------------------------------------------------------------- 闭嘴 / 恢复

# 这些话很短、很急，说得也常常不带唤醒词，所以单独识别，不走 AI。
MUTE_ON = ("停止播报", "别播了", "不要播报", "别说话", "不要说话", "安静",
           "闭嘴", "别烦我", "不要烦我", "烦死了", "别吵", "不要吵",
           "静音", "停一下播报", "太吵了")
MUTE_OFF = ("恢复播报", "继续播报", "可以说话", "接着说", "取消静音",
            "解除静音", "不烦了", "说完吧")

# 口令和识别结果走同一套归一化：去掉语气词和标点再比，否则
# "烦死了" 归一成 "烦死"、而词表里写的是"烦死了" —— 永远对不上。
_FILLER = re.compile(r"[\s，。！？、,.!?~的呢啊吧了]")


def _norm(s):
    return _FILLER.sub("", s or "")


MUTE_ON_N = tuple(_norm(w) for w in MUTE_ON)
MUTE_OFF_N = tuple(_norm(w) for w in MUTE_OFF)


def is_muted():
    """手动静音了吗（排位赛的默认静音不算——那是自动的）。"""
    return rmode.get() == rmode.OFF


def set_muted(on):
    rmode.set(rmode.OFF if on else rmode.ON)
    print("  [控制] 自动播报 %s" % ("已静音" if on else "已恢复"))


def control(q):
    """识别控制口令。命中返回要回的那句话，否则 None。

    必须先判"恢复"：像"取消静音"里也含"静音"，顺序反了会永远解不开。
    """
    t = _norm(q)
    if not t or len(t) > 14:
        return None
    if any(w in t for w in MUTE_OFF_N):
        if not is_muted():
            return "现在本来就没静音。"
        set_muted(False)
        return "好，恢复播报。"
    if any(w in t for w in MUTE_ON_N):
        if is_muted():
            return "已经静音了。要恢复就说恢复播报。"
        set_muted(True)
        return "好，我安静。要恢复就说恢复播报。"
    return None


# 语音识别的同音错字纠错表。2026-10-25 那场实测：干净环境下 SenseVoice 识别粤语是准的
# （"我要唔要换胎啊？"→ 正确），但车舱里引擎声一起就掉字 —— "换胎"被识别成"换他/换太"。
# 他问来问去就那几个词，所以按短语纠正比换模型便宜得多。
ASR_FIX = (
    # —— 同音错字（车舱噪声把字吃掉）——
    ("换他", "换胎"), ("换它", "换胎"), ("换太", "换胎"), ("换肽", "换胎"),
    ("这套太", "这套胎"), ("这淘", "这套"), ("条太", "条胎"),
    ("轮太", "轮胎"), ("轮的", "轮胎"),
    ("近站", "进站"), ("尽站", "进站"),
    ("由量", "油量"), ("店量", "电量"),
    # 下面这几条是 2026-10-28 拿合成语音实测出来的真错字（云端/本地都会犯）：
    #   "还剩多少圈" 两家都听成 "还剩多少券"
    #   "这套胎"     本地听成 "这套拍"，云端 -5dB 时听成 "这套胎还能好几下"
    #   "换胎"       本地听成 "换代"
    ("券", "圈"), ("这套拍", "这套胎"), ("换代", "换胎"),
    # 2026-10-28 网页测试台实测（B站游戏视频当背景音，云端引擎）：
    #   "这套胎我还能跑多久" → "这套菜我还能跑多久"  （胎 → 菜）
    #   "我应该进站还是留在外面" → "我应该近战还是留在外面"（进站 → 近战）
    #   "胎" 这个字被听错的花样特别多：太/他/拍/鞋/菜/代/台……
    ("这套菜", "这套胎"), ("菜还能跑", "胎还能跑"), ("换菜", "换胎"),
    ("条菜", "条胎"), ("轮菜", "轮胎"),
    ("近战", "进站"), ("近站", "进站"),
    ("这套鞋", "这套胎"), ("鞋还能跑", "胎还能跑"), ("换鞋", "换胎"),
    ("条鞋", "条胎"), ("轮鞋", "轮胎"),
    # 2026-10-28 mic_check 实测（真实采集链路 + 游戏声外放，云端引擎）：
    #   「这套胎也要快撑不住了」→「这套牌也要快撑不住了」（胎 → 牌）
    #   同一场测试里「这套胎好像要坏掉了」却是对的 —— 说明云端语言模型在
    #   「胎 + 也」这个组合上会往「牌」猜（"这套牌"是常见搭配）。所以按搭配纠，不按单字纠。
    ("这套牌", "这套胎"), ("换牌", "换胎"), ("条牌", "条胎"), ("轮牌", "轮胎"),
    ("牌还能跑", "胎还能跑"), ("牌也要", "胎也要"), ("牌快撑", "胎快撑"),
    # —— 粤语归一成普通话 ——
    # 实测：`language="zh"` 那个参数在 sherpa 的 SenseVoice 上**不起作用**（见下方 ASR_LANG 说明），
    # 粤语照样按粤语出字（"我要唔要换胎啊？"）。所以在后处理里做归一，
    # 让关键词匹配和 AI 拿到的都是一句普通话。
    ("唔要", "不要"), ("唔好", "不好"), ("唔使", "不用"), ("唔係", "不是"),
    ("唔会", "不会"), ("唔够", "不够"), ("唔得", "不行"), ("唔用", "不用"),
    ("幾時", "几点"), ("几时", "几点"), ("點解", "为什么"), ("点解", "为什么"),
    ("嘅", "的"), ("咗", "了"), ("係", "是"), ("搵", "找"), ("睇", "看"),
    ("咁", "这么"), ("嘅话", "的话"), ("有冇", "有没有"), ("得唔得", "行不行"),
    ("換", "换"), ("進", "进"), ("輪", "轮"), ("這", "这"), ("還", "还"),
)


def looks_like_ambient(text):
    """判断这句是不是"英文环境音"而不是他在说话。

    ⚠️ 适用范围只有**英文**：2026-10-28 用 B站游戏视频当背景实测，连着两句识别成
    "I understand." / "Okay, so remember when you get within a…"，白等几秒。
    但用户 2026-10-28 明确：**他游戏里的工程师是中文的** ——
    所以这条挡不住"工程师说话和他的话混在一起"那种情况。中文混音属于已知的可接受损耗
    （他本人也认可），真正的第二道保险是 AI 提示词第 0 条（听不懂只回"没听清"）。

    判据：几乎没有汉字（<2 个）却有 8 个以上英文字母 → 当环境音丢掉。
    他要是真讲英文单词（DRS / ERS / undercut），夹在中文句子里会有汉字，不受影响。
    """
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    lat = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    # 阈值 2026-10-28 从 8 降到 6：实测外放漏音会被云端识别成 "The.The."（6 个字母），
    # 按 8 判它算过关，就会被当成用户提问送进 AI 答非所问。
    # 降到 6 能挡住它，而单独说的 DRS / ERS（3 个字母）仍然保留。
    return cjk < 2 and lat >= 6


SPOKEN_LOG = os.path.join(HERE, "run", "spoken.txt")


def is_self_echo(text, window=20.0, ratio=0.45):
    """判断这句是不是"我们自己刚播报出去、又被麦克风收回来的"。

    为什么必须挡：喇叭外放（他不戴耳机），播报的中文和游戏工程师的中文都会被收进去。
    更要命的是**我们自己的播报**——"胎剩 14 圈，差 16 圈。第 16 圈进。"
    被识别回来当成他的提问，就会再去问 AI、再播报一遍，变成自问自答的死循环。

    做法：读 `run/spoken.txt` 最近 window 秒里说过的句子，做字符级相似度比对。
    阈值 0.45 是实测定的：同一句话被识别回来落在 0.53–0.78，而正常提问最高只有 0.25
    （"这套胎还能跑几圈"对播报"胎剩 14 圈"只有 0.18）—— 中间空一大截，取 0.45 两头都安全。
    """
    try:
        if not os.path.exists(SPOKEN_LOG):
            return False
        import difflib
        now = time.time()
        lt = time.localtime(now)
        # ⚠️ 别用 now % 86400 —— 那是 **UTC** 的当日秒数，本地时间（+8）会差 8 小时，
        # 时间戳全部落到"未来"，等于永远匹配不上（2026-10-28 第一版就是这么写的）。
        day_start = now - (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)
        flat = "".join(ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
        cand = []
        with open(SPOKEN_LOG, "r", encoding="utf-8") as f:
            for line in f.readlines()[-40:]:
                # 两种格式都要认：
                #   <epoch 秒>  <HH:MM:SS>  <文本>   ← 2026-11-07 起，speech._log_spoken 写的
                #   <HH:MM:SS>  <文本>              ← 旧行，还留在同一个文件里没删
                # 只认旧格式的话，升级之后回声检测会全部失配 ——
                # 后果是自问自答：播报被麦克风收回去，当成他的提问再问一遍 AI。
                parts = line.rstrip("\n").split("  ", 2)
                if len(parts) == 3:
                    try:
                        t = float(parts[0])
                    except ValueError:
                        continue
                    body = parts[2]
                elif len(parts) == 2:
                    try:
                        hh, mm, ss = [int(x) for x in parts[0].split(":")]
                    except ValueError:
                        continue
                    t = day_start + hh * 3600 + mm * 60 + ss
                    body = parts[1]
                else:
                    continue
                age = now - t
                if age < 0:
                    age += 86400          # 跨零点
                if 0 <= age <= window:
                    cand.append(body.strip())
        for c in cand:
            cf = "".join(ch for ch in c if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
            if len(cf) < 6:
                continue
            # 两条路任一命中就算：① 整体相似 ② 一方是另一方的子串
            # 第二条是关键 —— 识别经常只抓到播报的后半句（"差十六圈，第16圈进"）。
            if difflib.SequenceMatcher(None, flat, cf).ratio() >= ratio:
                return True
            if (len(flat) >= 6 and flat in cf) or (len(cf) >= 6 and cf in flat):
                return True
        return False
    except Exception:
        return False


def fix_asr(text):
    """把识别结果里常见的同音错字纠正掉。返回 (新文本, 是否改过)。"""
    out = text
    for a, b in ASR_FIX:
        if a in out:
            out = out.replace(a, b)
    return out, out != text


def conv_id_now(base_conv="f1-driver"):
    """当前该用哪个会话 id。

    每一场开一个新的 AI 会话（用户 2026-10-25 提的："每场从干净状态开始，
    不是应该新增一个对话窗口吗"）。做法不是删历史，是**换 conversation id**：
    桥的 sessionUID 每场都不一样，拼进去就天然一场一会话。

    · 同一场：id 不变 → 上下文连贯，接着刚才的话问没问题
    · 换场次/重开：id 变 → 全新会话，上一场的问答不会影响这一场
    · 历史全保留在 ~/.codebuddy/projects/... 下，想翻还能翻
    """
    if base_conv and base_conv != "f1-driver":
        return base_conv                      # 命令行显式指定了，尊重
    try:
        import context as rctx
        st = rctx._get("/state", timeout=2) or {}
        uid = st.get("sessionUID")
        if uid:
            return "f1-%s" % uid
    except Exception:
        pass
    return base_conv


def ask_gateway(base, password, question, conv_id="f1-driver", timeout=45, ctx=None):
    """把问题交给网关，顺着 SSE 等回答，返回纯文本（失败返回 None）

    ctx 不传就直接读桥的实时情报（context.py）。传了就用手上这份，
    打字窗口想固定一份快照测试时用得上。
    """
    if ctx is None:
        try:
            ctx = rctx.build()
        except Exception as e:
            ctx = "（取不到遥测：%s）" % str(e)[:60]
    prompt = AI_PROMPT % (ctx.strip(), question)

    base = base.rstrip("/")
    hdr = {"X-CodeBuddy-Request": "1",
           "Authorization": "Bearer " + password,
           "Content-Type": "application/json"}
    body = {
        "id": "f1-" + str(int(time.time() * 1000)),
        "type": "message",
        "version": "1.0",
        "source": {"platform": "f1",
                   "sender": {"id": "driver", "name": "driver"},
                   "conversation": {"id": conv_id, "type": "private"}},
        "payload": {"text": prompt},
    }
    t0 = time.time()
    try:
        req = urllib.request.Request(base + "/api/v1/runs",
                                     data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers=hdr, method="POST")
        with _OPENER.open(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        print("  [AI] 提交失败：%s" % str(e)[:110])
        return None

    run_id = ((j.get("data") or {}).get("runId")) if isinstance(j, dict) else None
    if not run_id:
        print("  [AI] 没拿到 runId：%s" % str(j)[:110])
        return None

    reply = ""
    try:
        req2 = urllib.request.Request(
            base + "/api/v1/runs/%s/stream" % run_id,
            headers={"X-CodeBuddy-Request": "1", "Authorization": "Bearer " + password})
        with _OPENER.open(req2, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line.startswith("data:"):
                    continue
                try:
                    d = json.loads(line[5:].strip())
                except Exception:
                    continue
                c = d.get("content") or {}
                md = c.get("markdown") or c.get("text")
                if md:
                    reply = md
                if d.get("status") == "completed":
                    break
    except Exception as e:
        print("  [AI] 读流中断：%s" % str(e)[:110])

    reply = (reply or "").strip()
    if not reply:
        return None
    print("  [AI] %.1f 秒，%d 字" % (time.time() - t0, len(reply)))
    return reply

WAKE_DEFAULT = "工程师,无线电,助手,engineer,radio"
#  Whisper 常把「工程师」写成这些；英文唤醒词也列在这儿（match 时忽略大小写）
WAKE_ALIASES = {
    "工程师": ["工程师", "工程師", "攻城狮", "攻城師", "工程是", "工程式"],
    "无线电": ["无线电", "無線電", "无线点", "无县电"],
    "助手": ["助手", "住手", "著手"],
    "engineer": ["engineer"],
    "radio": ["radio"],
}

SAMPLE_RATE = 16000
BLOCK = 0.03              # 每块 30ms
SPEECH_TRIGGER = 0.16     # 连续有声 0.16 秒算开始说话
SILENCE_END = 0.85        # 静音 0.85 秒算说完了
MAX_RECORD = 9.0
PRE_ROLL = 0.9            # 按下键后的音频先全留着，判明开口才决定留不留
# 0.008 时最低门限是 0.0096（noise 最低被钳到 0.4×这个值再 ×3）。2026-12-27 实测：
# UGREEN CM564 底噪块 rms ~0.001，扬声器放 0.3 幅度的 800Hz 只收到 0.0037 —— 用户说话
# 整段过不了门限，一节 50 分钟一条都没触发。10-28 同一条麦的说话录音块 rms 是 0.067–0.089，
# 说明是电平掉下来（麦没插好/加强没了），但门限也不该把最低值顶到 -40 dBFS。0.003 时
# 最低门限 0.0036，底噪 0.001 仍在线下，不会自己乱触发。
NOISE_FLOOR = 0.003


HEARD_FILE = os.path.join(HERE, "run", "heard.txt")


def _publish_heard(text):
    """把识别结果写给面板看。

    为什么不直接 print：面板拿不到本进程的 stdout（输出被 sup 重定向进日志文件了），
    所以走一个小文件，面板轮询它。写入是"整文件覆盖"，不会无限增长。
    """
    try:
        os.makedirs(os.path.dirname(HEARD_FILE), exist_ok=True)
        with open(HEARD_FILE, "w", encoding="utf-8") as f:
            f.write("%.3f\t%s" % (time.time(), (text or "").replace("\n", " ")))
    except OSError:
        pass

# 识别语言。用户 2026-10-25：会说粤语，但开车时基本不讲，要求"把粤语识别关掉"。
#
# ⚠️ 实测（2026-10-25）：这个参数传 "zh" 和传 ""（自动）**输出完全一样** ——
# sherpa-onnx 这个 SenseVoice 构建里 language 并不能真的限制语种，
# 粤语照样按粤语出字。所以**别指望它**，真正的"关粤语"是在 fix_asr() 里做归一。
# 保留这个参数只是为了将来换模型时能直接指定。
ASR_LANG = os.getenv("F1_ASR_LANG", "zh")

SENSEVOICE_DIR = os.path.join(HERE, "models")
SENSEVOICE_MODEL = os.path.join(SENSEVOICE_DIR, "model.int8.onnx")
SENSEVOICE_TOKENS = os.path.join(SENSEVOICE_DIR, "tokens.txt")


class Engine:
    """三种识别引擎，接口一样：transcribe(音频数组) -> 文本

    cloud      ：腾讯云「一句话识别」（和微信输入法同一套引擎）。车里抗噪最好，
                 需要 asr.json 里有密钥；失败自动退回本地，不会因为断网哑掉。
    sensevoice ：阿里 SenseVoice，本地，中文专精，实测 0.12 秒
    whisper    ：faster-whisper，本地，通用，实测 2.0 秒
    """

    def __init__(self, kind, whisper_size="small"):
        self.kind = kind
        self._local = None          # 云端失败时的本地退路（用到才加载，省内存）
        if kind == "cloud":
            pass                    # 什么都不用加载，asr_cloud 里按需调
        elif kind == "sensevoice":
            import sherpa_onnx
            self.rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=SENSEVOICE_MODEL, tokens=SENSEVOICE_TOKENS,
                num_threads=4, use_itn=True, debug=False,
                language=ASR_LANG)      # "zh" 只认普通话；"auto" 会自己猜粤语/英语
        else:
            from faster_whisper import WhisperModel
            self.wm = WhisperModel(whisper_size, device="cpu", compute_type="int8")

    def _fallback(self):
        """云端不可用时的本地引擎。优先 SenseVoice（有模型就用）。"""
        if self._local is None:
            self._local = Engine(pick_engine("auto", allow_cloud=False))
        return self._local

    def transcribe(self, audio):
        if self.kind == "cloud":
            try:
                import asr_cloud
                return asr_cloud.recognize(audio, SAMPLE_RATE)
            except Exception as e:
                # 比赛中宁可退回本地也别哑：云端超时、欠费、断网都走这条。
                print("[ASR] 云端识别失败（%s），这次退回本地" % str(e)[:90])
                try:
                    return self._fallback().transcribe(audio)
                except Exception:
                    return ""
        if self.kind == "sensevoice":
            s = self.rec.create_stream()
            s.accept_waveform(SAMPLE_RATE, audio)
            self.rec.decode_stream(s)
            return (s.result.text or "").strip()
        lang = whisper_language()
        segs, _ = self.wm.transcribe(audio, language=lang, beam_size=1,
                                     vad_filter=True, condition_on_previous_text=False)
        return "".join(x.text for x in segs).strip()


def whisper_language():
    """Whisper 用的 language 参数：ASR_LANG=auto/空 → None（让它自己判中英文）。

    以前这里写死 "zh"，就算传 --asr-lang auto/en 也没用；2026-12-27 改。
    """
    v = (ASR_LANG or "").strip().lower()
    return None if v in ("", "auto") else v


def pick_engine(requested, allow_cloud=True):
    """auto：配了云端密钥就用云端，否则本地 SenseVoice，再退 Whisper"""
    if requested == "whisper":
        return "whisper"
    if requested == "sensevoice":
        return "sensevoice"
    if allow_cloud:
        try:
            import asr_cloud
            if asr_cloud.configured():
                return "cloud"
            if requested == "cloud":
                print("⚠ 选了云端识别，但 asr.json 里没有密钥 —— 先用本地。"
                      "填好 secret_id / secret_key 再启动就生效。")
        except Exception as e:
            print("⚠ 云端识别模块加载失败（%s），先用本地" % str(e)[:60])
    if os.path.exists(SENSEVOICE_MODEL) and os.path.exists(SENSEVOICE_TOKENS):
        return "sensevoice"
    return "whisper"


def import_deps():
    """麦克风 + 数组是硬依赖；识别引擎按需在 Engine 里自己导入"""
    try:
        import numpy as np
        import sounddevice as sd
    except ImportError as e:
        print("[错误] 缺少依赖：%s" % e)
        print("先双击 install-deps.cmd 装好，再跑这个。")
        sys.exit(1)
    return np, sd


def list_devices(sd):
    print("可用的录音设备：")
    print("  %-4s %-38s %s" % ("编号", "名称", "通道"))
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            mark = "  ← 系统默认" if i == sd.default.device[0] else ""
            print("  %-4d %-38s %d%s" % (i, d["name"][:38], d["max_input_channels"], mark))
    print("\n用 --device 编号 指定，例如：python listen.py --device 3")


def mic_test(np, sd, device, seconds=8):
    print("试麦克风（%d 秒）。对着它正常说话，看条形有没有动。" % seconds)
    print("一直不动 = 选错设备或麦克风被静音。\n")
    try:
        stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device)
    except Exception as e:
        print("[错误] 打不开这个设备：%s" % e)
        return
    peak_all = 0.0
    with stream:
        t0 = time.time()
        while time.time() - t0 < seconds:
            data, _ = stream.read(int(SAMPLE_RATE * 0.1))
            rms = float((data ** 2).mean() ** 0.5)
            peak_all = max(peak_all, rms)
            bars = int(min(rms * 260, 40))
            print("  %-40s %5.3f" % ("#" * bars, rms))
    print()
    if peak_all < 0.005:
        print("峰值 %.4f —— 太小了，这个设备基本没声音，换一个。" % peak_all)
    elif peak_all < 0.02:
        print("峰值 %.4f —— 有点小，可以但会不稳，建议靠近麦克风或调高输入音量。" % peak_all)
    else:
        print("峰值 %.4f —— 正常，可以用。" % peak_all)


def normalize(text):
    text = re.sub(r"[\s，。、,.!！?？:：;；\"'“”‘’]", "", text)
    return text


# 语音识别对同音字没辙：SenseVoice 把「油够吗」写成「邮购吗」，Whisper 写成「有够吗」，
# 本地规则按关键词匹配就会漏。这里在进规则之前先归一化一次。
HOMOPHONES = {
    "有够": "油够", "邮购": "油够", "油购": "油够", "由够": "油够", "郵購": "油够",
    "轮肽": "轮胎", "轮台": "轮胎", "輪胎": "轮胎", "轮太": "轮胎",
    "磨損": "磨损", "胎夠": "胎够", "幾圈": "几圈", "還有": "还有",
    "天氣": "天气", "賽道": "赛道", "進站": "进站", "圈速": "圈速",
    "工程師": "工程师", "無線電": "无线电",
}


def fix_homophones(text):
    for a, b in HOMOPHONES.items():
        text = text.replace(a, b)
    return text


def find_wake(text, wake_words):
    """返回 (是否唤醒, 去掉唤醒词后的问题)。

    中文唤醒词沿用「紧凑匹配」（去空格标点后子串）；英文唤醒词必须出现在
    句首（前面最多一个 hey/ok/okay），避免视频里随便一句带 engineer/radio
    就误触发。英文匹配保留原句空格，否则 "what's the gap" 会粘成一串。
    """
    text = text or ""
    # ---- 英文唤醒词：只在句首（可带 hey/ok/okay/hi 前缀）+ 词边界 ----
    for w in wake_words:
        if not w.isascii():
            continue
        for alias in WAKE_ALIASES.get(w, [w]):
            pat = r"^\s*(?:(?:hey|ok|okay|hi)[\s,]+)?%s(?![a-z])" % re.escape(alias)
            m = re.match(pat, text, re.I)
            if m:
                after = text[m.end():].strip(" ,，。.!！?？:：;；")
                return True, fix_homophones(after)
    # ---- 中文唤醒词：先原文直接找（保留后面的英文空格）----
    for w in wake_words:
        if w.isascii():
            continue
        for alias in WAKE_ALIASES.get(w, [w]):
            idx = text.find(alias)
            if idx >= 0:
                after = text[idx + len(alias):]
                before = text[:idx]
                q = after.strip(" ,，。.!！?？:：;；") or before.strip(" ,，。.!！?？:：;；")
                return True, fix_homophones(q.strip())
    # ---- 退路：识别结果在汉字中间夹了空格/标点，用紧凑文本再找一次 ----
    n = normalize(text)
    for w in wake_words:
        if w.isascii():
            continue
        for alias in WAKE_ALIASES.get(w, [w]):
            a = normalize(alias)
            if a and a in n:
                idx = n.index(a)
                after = n[idx + len(a):]
                before = n[:idx]
                # 唤醒词后面是问题；如果它说在最后（"油够吗工程师"），就取前面那段。
                # 只叫了唤醒词、什么都没问 → 返回空，调用方会忽略。
                return True, fix_homophones((after or before).strip())
    return False, fix_homophones(n.strip())


def beep(freq=880, ms=70):
    """按键确认音。你盯着赛道，不看屏幕，靠这一声知道"它听见我按了"。"""
    try:
        import winsound
        winsound.Beep(freq, ms)
    except Exception:
        try:
            print("\a", end="", flush=True)
        except Exception:
            pass


class Turn:
    def __init__(self, np, sd, device):
        self.np, self.sd, self.device = np, sd, device
        self.last_peak = 0.0    # 上一次 record() 里最响的那个 30ms 块（rms）—— 判"是不是麦太小声"
        self.last_thr = 0.0     # 上一次 record() 当时的门限

    def record(self, max_wait_speech=None):
        """录一句话。返回 float32 一维数组（16kHz）。

        max_wait_speech：多久还没开口就放弃（秒）。常听模式传 None = 一直等；
        按键模式必须传，因为你按了键却不说话时不能把整个循环卡死。
        """
        np, sd = self.np, self.sd
        try:
            stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                                    dtype="float32", device=self.device)
        except Exception as e:
            print("[错误] 打不开麦克风：%s" % e)
            return None
        chunks, spoke, silent, voiced = [], 0, 0.0, 0.0
        peak = 0.0
        started = time.time()
        # 预录缓冲：按下键之后的音频**全部留着**，只在判明确实开口时才丢。
        # 以前是先读 0.5 秒测本底噪声、那 0.5 秒直接扔掉 —— 一按就开口的人
        # 第一个词会被削掉（"video check" 被听成 "Do check." 就是这个原因）。
        ring_d = collections.deque(maxlen=int(PRE_ROLL / BLOCK))
        noise = NOISE_FLOOR          # 本底噪声从固定下限起步，只在"安静的块"上慢慢跟
        with stream:
            while True:
                d, _ = stream.read(int(SAMPLE_RATE * BLOCK))
                rms = float((d ** 2).mean() ** 0.5)
                if rms > peak:
                    peak = rms
                ring_d.append(d.copy())
                thr = max(noise * 3.0, NOISE_FLOOR)
                self.last_peak, self.last_thr = peak, thr
                if rms > thr:
                    silent = 0.0
                    voiced += BLOCK
                    if spoke:
                        chunks.append(d.copy())
                    elif voiced >= SPEECH_TRIGGER:
                        spoke = 1
                        chunks = list(ring_d)      # 连按下后那一段一起收
                else:
                    # 安静的块才拿来更新噪声底：一旦你开始说话，就不该让说话声
                    # 把阈值顶上去（那会越说越听不见）。
                    noise = 0.95 * noise + 0.05 * rms
                    if noise < NOISE_FLOOR * 0.4:
                        noise = NOISE_FLOOR * 0.4
                    if spoke:
                        silent += BLOCK
                        chunks.append(d.copy())
                        if silent >= SILENCE_END:
                            break
                    else:
                        voiced = 0.0               # 没凑够时长就安静了 = 噪声
                if voiced > MAX_RECORD:
                    break
                if (max_wait_speech is not None and not spoke
                        and time.time() - started > max_wait_speech):
                    return None          # 按键了但一直没开口，别把循环卡死
        if not chunks:
            return None
        return np.concatenate(chunks).flatten()


def wait_for_wheel(button, device, poll=1.0):
    """按键模式但方向盘还没上线（先开控制台、后开 Pit House 是常态）：
    原地等它出现，**不退回唤醒词**（不退就一直开着麦）；一上线就接上按键监听。"""
    import wheel
    told = False
    while True:
        try:
            if any(d[3] for d in wheel.devices()):
                w = wheel.Watcher(button, device=device)
                w.start()
                return w
        except Exception as e:
            if not told:
                print("  [错误] 读不了方向盘：%s" % e)
                told = True
        if not told:
            print("  [等待] 方向盘还没上线（Pit House 开着了吗？）—— 连上就自动接上，这之前不开麦")
            told = True
        time.sleep(poll)


def main():
    global ASR_LANG                     # 下面 --asr-lang 的默认值就要读它，声明必须在最前
    ap = argparse.ArgumentParser(description="语音前端：SenseVoice/Whisper 识别 + voice.py 本地规则回答")
    ap.add_argument("--list-devices", action="store_true", help="列出录音设备")
    ap.add_argument("--mic-test", action="store_true", help="试麦克风音量")
    ap.add_argument("--device", type=int, default=None, help="麦克风编号")
    ap.add_argument("--model", default="small", help="Whisper 模型大小（仅 --engine whisper 时用）")
    ap.add_argument("--engine", choices=["auto", "cloud", "sensevoice", "whisper"],
                    default="auto",
                    help="识别引擎：auto=配了腾讯云密钥就用云端，否则本地 SenseVoice")
    ap.add_argument("--asr-lang", default=ASR_LANG,
                    help="识别语言：zh（默认，只认普通话）/ auto / yue / en")
    ap.add_argument("--wake", default=WAKE_DEFAULT, help="唤醒词，逗号分隔")
    ap.add_argument("--ask", help="不录音，直接把这句话交给 voice.py 回答（测试用）")
    ap.add_argument("--test-stt", type=int, nargs="?", const=3, default=None,
                    metavar="N", help="只听不答：录 N 句（默认 3），打印识别结果和唤醒判定")
    ap.add_argument("--mode", choices=["auto", "local", "ai"], default="auto",
                    help="auto=本地规则先答、答不了转 AI（默认）；local=只用规则；ai=没答上一律转 AI")
    ap.add_argument("--gateway", default=GATEWAY_DEFAULT,
                    help="codebuddy --serve 网关地址（默认 %s）" % GATEWAY_DEFAULT)
    ap.add_argument("--gateway-password", default=GATEWAY_PASSWORD_DEFAULT,
                    help="网关访问密码（必须和 start-serve-f1.cmd 里一致）")
    ap.add_argument("--conv", default="f1-driver", help="会话 id（同一个 id 会记住上下文）")
    ap.add_argument("--ai-timeout", type=int, default=30, help="AI 回答超时秒数（默认 30）")
    ap.add_argument("--no-speak", action="store_true", help="只打印不念")
    ap.add_argument("--no-radio-gate", action="store_true",
                    help="不挑时机，答完立刻念（默认只在直道说）")
    ap.add_argument("--ptt-button", type=int, metavar="N",
                    help="按住说话改成按方向盘第 N 号键（1 开始）。先用 wheel.py --probe 找号")
    ap.add_argument("--ptt-device", type=int, default=0, help="方向盘设备号（默认 0）")
    ap.add_argument("--no-ptt-beep", action="store_true", help="按键时不出提示音")
    args = ap.parse_args()

    np, sd = import_deps()

    if args.list_devices:
        list_devices(sd)
        return 0
    if args.mic_test:
        mic_test(np, sd, args.device)
        return 0

    wake_words = [w.strip() for w in args.wake.replace(";", ",").split(",") if w.strip()]
    gw_ok = gateway_alive(args.gateway, args.gateway_password)
    if not gw_ok and args.mode != "local" and not args.ask:
        # 面板的启动顺序是「语音 → 网关 → 桥」，语音先起来时网关要 3–5 秒才就绪。
        # 以前只看一眼就打印"✗ 网关没起，只能本地答"，用户以为整场没 AI；
        # 这里给网关 20 秒上线时间（面板本来就会起它）。
        deadline = time.time() + 20.0
        while not gw_ok and time.time() < deadline:
            time.sleep(0.5)
            gw_ok = gateway_alive(args.gateway, args.gateway_password)
    cli = args.gateway if gw_ok else None

    

    def _manual_tyre(q):
        """对手轮胎登记：你说一句"诺里斯白胎"，我记下来。

        为什么走这条路：F1 25 不给非玩家车的配方（CarStatus 与 SessionHistory 都是 0），
        但游戏 UI 你自己看得见。你报一次，策略推算和 AI 情报就用你报的这份，
        6 圈后自动过期（那期间他多半已经换胎）。
        """
        try:
            import context as rctx
            st = rctx._get("/state", timeout=2) or {}
            names = [e.get("name") for e in (st.get("rivalsEst") or []) if e.get("name")]
            lap = ((st.get("scope") or {}).get("2", {}).get("lapData") or {}).get("currentLapNum") or 0
            uid = st.get("sessionUID")
        except Exception:
            return False
        hit = manualtyre.parse(q, names)
        if not hit:
            return False
        name, comp, want_lap = hit
        lap = want_lap or lap
        if not lap:
            return False
        manualtyre.add(name, comp, lap, uid)
        RADIO.put("记下了：%s %s胎，第 %d 圈。" % (name, comp, lap), urgent=True)
        print("  [登记] %s → %s胎（第 %d 圈）" % (name, comp, lap))
        return True

    def answer(q):
        """先本地规则（快），答不了再走 AI（慢但自由）。"""
        nonlocal cli          # 网关可能是后来才起来的，要能改

        # ---- 对手轮胎登记：你说"诺里斯白胎"，我记下来（游戏不给对手配方）
        if _manual_tyre(q):
            return

        # ---- 控制口令：这两句不走规则也不走 AI，直接改状态
        hit = control(q)
        if hit:
            RADIO.put(hit, urgent=True)     # 用户正在等回应，标紧急直接说
            return

        before = _mtime(AI_Q)
        # 一律让 voice.py 静音：答案统一交给电台队列，等直道再说。
        # （以前是 voice.py 自己念，那样没法挑时机，刹着车也照说。）
        cmd = [sys.executable, VOICE, "--ask", q, "--quiet"]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = (r.stdout or "") + (r.stderr or "")
        local_text = None
        lines = out.splitlines()
        for i, line in enumerate(lines):
            if "[回答]" in line:
                # 2026-12-28 修：以前只取 "[回答]" 那一行，radio() 的多行汇报
                # （【正赛2】第 7/29 圈… / 【燃油】… / 【轮胎】…）只念了第一行，
                # 用户听到的就是半句话"【正赛2】第 7/29 圈｜位置 P1"。
                chunk = [line.split("[回答]", 1)[1].strip()]
                for nxt in lines[i + 1:]:
                    if nxt.lstrip().startswith("["):
                        break
                    chunk.append(nxt.rstrip())
                local_text = "\n".join(chunk).strip()
                print("  [回答] %s" % local_text)
        if r.returncode != 0 and not out.strip():
            print("  [错误] voice.py 调用失败：%s" % r.stderr[:120])
            return

        unknown = _mtime(AI_Q) != before        # voice.py 写了转接文件 = 本地答不了
        if not unknown and args.mode != "ai":
            if local_text:
                # 自检口令是用户主动发起的，答"通没通"要马上听到，
                # 不该跟普通播报一起排在直道后面。
                import voice as voice_mod
                RADIO.put(local_text, urgent=voice_mod.is_check_phrase(q))
            return                              # 本地答得挺好，不劳烦 AI
        if args.mode == "local":
            print("  [AI] 关掉了（--mode local），就这样")
            return

        if not cli:
            # 启动时网关可能还没起来（node 要好几秒），这里再探一次，
            # 免得整场都以为"没有 AI"只能用本地规则。
            if gateway_alive(args.gateway, args.gateway_password):
                cli = args.gateway
                print("  [AI] 网关现在通了（%s），这次开始用 AI" % args.gateway)
            else:
                print("  [AI] 网关没起（%s），先双击 start-serve-f1.cmd" % args.gateway)
                say("AI 网关没开，只能本地回答")
                return
        print("  [AI] 本地答不了，转给 %s …" % MODEL)
        text = ask_gateway(cli, args.gateway_password, q,
                           conv_id_now(args.conv), args.ai_timeout)
        if not text:
            RADIO.put("AI 那边没通，先看仪表盘吧")
            return
        print("  [AI答] %s" % text)
        try:
            json.dump({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "question": q,
                       "answer": text}, open(AI_A, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
        except Exception:
            pass
        RADIO.put(text)

    def say(text):
        if args.no_speak:
            return
        # 无窗口：python.exe 是控制台程序，不带这个标志会闪黑窗、把游戏弹回桌面
        subprocess.run([sys.executable, VOICE, "--say", text],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=0x08000000 if os.name == "nt" else 0)

    # 电台：答案先排队，等到"没在刹车、方向基本正"才念。
    RADIO = rradio.Radio(say, on_log=print, enabled=not args.no_radio_gate)
    RADIO.start()

    if args.ask:
        answer(args.ask)
        RADIO.wait_idle(40)      # 问一句就退出的模式：必须等话说完，否则进程先没了
        return 0

    ASR_LANG = args.asr_lang          # --asr-lang 必须在建引擎之前生效
    print("加载识别引擎 %s（语言 %s）…" % (pick_engine(args.engine), ASR_LANG or "auto"))
    t0 = time.time()
    model = Engine(pick_engine(args.engine), args.model)
    print("引擎就绪（%.2f 秒）" % (time.time() - t0))
    print("模型就绪。")

    dev_name = sd.query_devices(args.device)["name"] if args.device is not None else sd.query_devices(sd.default.device[0])["name"]
    print("\n" + "=" * 58)
    print("  麦克风    %s" % dev_name[:44])

    # ---- 按键唤醒（可选）：直接读方向盘上的物理按键，不需要映射软件
    # 启动时方向盘还没开（先开控制台、后开 Pit House 是常态）**不退回唤醒词**：
    # 只有"完全没配按键"才走唤醒词；配了按键就等方向盘上线（主循环里 wait_for_wheel）。
    ptt = None
    if args.ptt_button:
        pads = []
        try:
            import wheel
            pads = [d for d in wheel.devices() if d[3]]
        except Exception as e:
            print("  [错误] 读不了方向盘：%s" % e)
        if pads:
            ptt = wheel.Watcher(args.ptt_button, device=args.ptt_device)
            ptt.start()
            print("  触发方式  方向盘 %d 号键（按一下就说，不用叫唤醒词）" % args.ptt_button)
        else:
            print("  触发方式  方向盘 %d 号键（还没上线：等它连上，不退回唤醒词）" % args.ptt_button)
            print("  现在      等方向盘 —— 开 Pit House / 连上就自动接上，不用重启")
        print("  唤醒词    （按键模式下不需要）")
    if not args.ptt_button:
        print("  唤醒词    %s" % " / ".join(wake_words))
        print("  用法      说「%s，油够吗」——先叫唤醒词，停一下，再说问题" % wake_words[0])
    print("  回答方式  %s" % {"auto": "本地规则优先，答不了转 AI",
                              "local": "只用本地规则", "ai": "本地答不上就转 AI"}[args.mode])
    if args.mode != "local":
        print("  AI 通道   %s" % (("%s  网关 %s" % (MODEL, cli)) if cli
                                  else "✗ 网关没起，只能本地答（双击 start-serve-f1.cmd）"))
    print("  播报时机  %s" % ("说完立刻念" if args.no_radio_gate
                              else "只在直道念（刹车/弯里先憋着）"))
    print("  Ctrl+C 退出")
    print("=" * 58 + "\n")

    turn = Turn(np, sd, args.device)

    if args.test_stt is not None:
        print("只听不答模式：录 %d 句，只显示识别结果，不走回答。\n" % args.test_stt)
        for i in range(1, args.test_stt + 1):
            print("  第 %d/%d 句 —— 请说话…" % (i, args.test_stt))
            audio = turn.record()
            if audio is None or len(audio) < SAMPLE_RATE * 0.4:
                print("    没录到声音（太短或没触发）\n")
                continue
            t0 = time.time()
            text = model.transcribe(audio)
            woke, q = find_wake(text, wake_words)
            print("    识别: %r   (%.1fs, 录音 %.1fs)" % (text, time.time() - t0,
                                                        len(audio) / float(SAMPLE_RATE)))
            print("    唤醒: %s   →  问题: %r\n" % ("是" if woke else "否", q))
        print("以上如果识别得出来，说明麦克风和模型都没问题；")
        print("唤醒判定不对就调 --wake；识别成乱码就换 --model medium。")
        return 0

    try:
        while True:
            if args.ptt_button:
                if ptt is None:                # 方向盘还没上线（或中途拔了）
                    ptt = wait_for_wheel(args.ptt_button, args.ptt_device)
                    print("  方向盘上线：%d 号键（按一下就说）" % args.ptt_button)
                print("  [等待] 按方向盘 %d 号键…" % args.ptt_button)
                ok = ptt.arm()                 # 阻塞，直到"刚按下"
                if not ok or not ptt.alive:
                    print("  [警告] 方向盘读不到了（拔了？切到 Xbox 模式了？）—— 等它回来")
                    ptt = None
                    continue
                if not args.no_ptt_beep:
                    beep()                     # 滴一声，确认它听见你按了
                print("  [收音] 说话…（停 1 秒自动结束）")

            audio = turn.record(max_wait_speech=(8.0 if args.ptt_button else None))
            if audio is None or len(audio) < SAMPLE_RATE * 0.4:
                if args.ptt_button:
                    print("         没听到声音（按了键但没说话？最响一块 %.4f，门限 %.4f）"
                          % (turn.last_peak, turn.last_thr))
                continue
            t0 = time.time()
            text = model.transcribe(audio)
            cost = time.time() - t0
            if not text:
                continue
            # 太短的识别结果直接扔：实测一整场 9 次开口里有 1 次只识别出"好."，
            # 也一样转 AI、白等 3.9 秒。少于 3 个字（或 2 个英文词）不处理。
            # 同音错字先纠正："换他/换太" → "换胎"。不改的话关键词匹配不到，
            # 还会拿一句错话去问 AI（2026-10-25 那场就是这么瞎指挥的）。
            text, _fixed = fix_asr(text)
            if _fixed:
                print("         [纠错] → %s" % text)
            _bare = "".join(ch for ch in text if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
            if len(_bare) < 3:
                print("         [跳过] 只听到「%s」，太短不算一句话" % text.strip()[:10])
                continue
            # 是不是我们自己刚播出去、又被麦克风收回来的？（外放 + 不戴耳机必有）
            # 不挡的话会自问自答：播报 → 被识别成提问 → 再问 AI → 再播报。
            if is_self_echo(text):
                print("         [跳过] 这句像是我们自己的播报回声：%s" % text.strip()[:20])
                continue
            # 先判断这句是不是在叫我们（中文唤醒词 / 英文 engineer|radio / 方向盘按键）。
            # 英文环境音（B站/YouTube 之类）只在"没叫我们"时才丢 ——
            # 叫了唤醒词的英文句子必须放行（2026-12-27 用户反馈英文识别不到：
            # 以前这一步在唤醒判断之前，整句英文一律按环境音扔掉了）。
            if args.ptt_button:
                woke, q = True, text.strip()   # 按键本身就是唤醒，不用再叫唤醒词
            else:
                woke, q = find_wake(text, wake_words)
            if not woke and looks_like_ambient(text):
                print("         [跳过] 整句英文，当环境音：%s" % text.strip()[:24])
                continue
            # 识别结果先写出来（面板每秒读一次显示在控制台上）。
            _publish_heard(text)
            # 控制口令优先，而且**不需要唤醒词**：想让它闭嘴的时候，
            # 你多半已经烦了，不该还要求你先喊一声"工程师"。
            hit = control(text)
            if hit:
                print("[控制] %s" % hit)
                RADIO.put(hit, urgent=True)
                continue
            # ⚠️ 主动提问**一律不看 mode**。静音策略只挡自动播报：
            # 他按键问就是当下想要答案，拦掉等于把这个功能删了。
            # 排位、练习、发车前 3 圈这些静音条件，对问答全部不生效。
            print("[听到] %s   (%.1fs)" % (text, cost))
            if not woke:
                print("         没叫唤醒词，忽略")
                continue
            if not q:
                print("         只叫了唤醒词，没说问题")
                continue
            print("[提问] %s" % q)
            answer(q)
    except KeyboardInterrupt:
        print("\n已退出。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
