# -*- coding: utf-8 -*-
"""英文语音识别的回归测试（2026-12-27）。

背景：用户反馈“英文识别不到”。查下来云端 16k_zh-PY 其实能把英文转成英文，
但前端有两道闸把它扔了/挡了：
  1. looks_like_ambient() 在唤醒判断**之前**跑：整句英文一律当环境音丢弃；
  2. 唤醒词只有中文：工程师 / 无线电 / 助手，英文句子里没这几个字。
现在：新增英文唤醒词 engineer / radio（只在句首，可带 hey/ok/okay/hi 前缀），
并且只有“没叫我们”的英文句子才当环境音；Whisper 不再写死 language="zh"。

    cd f1bridge
    python tests/test_voice_english.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import listen as L          # noqa: E402

_stat = {"ok": 0, "bad": 0}


def check(name, cond, detail=""):
    if cond:
        _stat["ok"] += 1
        print("  ✓ %s" % name)
    else:
        _stat["bad"] += 1
        print("  ✗ %s  %s" % (name, detail))
    return bool(cond)


WAKE = [x.strip() for x in L.WAKE_DEFAULT.split(",")]


def t01_default_wake():
    check("默认唤醒词含中文三个 + engineer / radio",
          all(w in WAKE for w in ("工程师", "无线电", "助手", "engineer", "radio")), WAKE)


def t02_find_wake_english():
    woke, q = L.find_wake("Engineer, what's the gap?", WAKE)
    check("英文句首唤醒词：Engineer, what's the gap? → 唤醒且保留空格",
          woke and q == "what's the gap", (woke, q))
    woke, q = L.find_wake("Hey engineer, box now?", WAKE)
    check("Hey engineer, box now? → 唤醒", woke and q == "box now", (woke, q))
    woke, q = L.find_wake("engineer", WAKE)
    check("只叫唤醒词（没有后续问题）→ woke=True, q 为空",
          woke and q == "", (woke, q))
    woke, q = L.find_wake("Radio, check my tyres", WAKE)
    check("Radio 唤醒词可用", woke and q == "check my tyres", (woke, q))

    woke, _ = L.find_wake("The engineer said hello", WAKE)
    check("英文唤醒词不在句首（视频里的 engineer）→ 不算唤醒", woke is False)
    woke, _ = L.find_wake("what's the gap?", WAKE)
    check("英文无唤醒词 → 不算唤醒", woke is False)


def t03_find_wake_chinese():
    woke, q = L.find_wake("工程师，油够吗？", WAKE)
    check("中文原样：工程师，油够吗？", woke and q == "油够吗", (woke, q))
    woke, q = L.find_wake("油够吗工程师", WAKE)
    check("中文后置：油够吗工程师 → 油够吗（旧行为不变）", woke and q == "油够吗", (woke, q))
    woke, q = L.find_wake("工程师, what's the gap?", WAKE)
    check("中文唤醒 + 英文问题：空格保留", woke and q == "what's the gap", (woke, q))
    # 主循环顺序：先 fix_asr（同音错字）再 find_wake
    fixed, _ = L.fix_asr("攻城狮换他")
    woke, q = L.find_wake(fixed, WAKE)
    check("中文别名 + 同音纠错仍生效（攻城狮换他→换胎）",
          woke and q == "换胎", (fixed, woke, q))


def t04_ambient_only_when_not_woken():
    """英文环境音仍要被挡，但叫了唤醒词（或按键）的英文必须放行。"""
    ambient = "Everyone made fun of max"
    check("没叫唤醒词的英文句子仍判为环境音",
          L.looks_like_ambient(ambient) is True
          and L.find_wake(ambient, WAKE)[0] is False)
    eng_q = "Engineer, what's my gap to the car ahead?"
    woke, _ = L.find_wake(eng_q, WAKE)
    # 主循环的条件：(not woke) and looks_like_ambient(text) 才丢
    check("叫了英文唤醒词的句子不会被环境音过滤丢掉",
          woke is True and (not woke and L.looks_like_ambient(eng_q)) is False)
    check("纯英文短词 DRS 不被当环境音", L.looks_like_ambient("DRS") is False)
    check("夹中文的混句不被当环境音", L.looks_like_ambient("工程师 what's the gap") is False)


def t05_whisper_lang():
    old = L.ASR_LANG
    try:
        L.ASR_LANG = "auto"
        check("ASR_LANG=auto → whisper language=None（自动判中英）",
              L.whisper_language() is None)
        L.ASR_LANG = ""
        check("ASR_LANG 空 → whisper language=None", L.whisper_language() is None)
        L.ASR_LANG = "en"
        check("ASR_LANG=en → whisper language='en'", L.whisper_language() == "en")
        L.ASR_LANG = "zh"
        check("ASR_LANG=zh → whisper language='zh'", L.whisper_language() == "zh")
    finally:
        L.ASR_LANG = old
    src = open(os.path.join(os.path.dirname(HERE), "listen.py"), encoding="utf-8").read()
    check("whisper 不再是写死的 language=\"zh\"",
          'transcribe(audio, language=lang, beam_size=1' in src)


def t06_answer_language_prompt():
    check("AI 提示词要求用提问的语言回答（不再强制全中文）",
          "用我提问的语言回答" in L.AI_PROMPT and "全中文，口语" not in L.AI_PROMPT)


CASES = [t01_default_wake, t02_find_wake_english, t03_find_wake_chinese,
         t04_ambient_only_when_not_woken, t05_whisper_lang, t06_answer_language_prompt]


def main():
    for fn in CASES:
        print("\n[%s]" % fn.__name__)
        fn()
    print("\n结果：%d 通过，%d 失败" % (_stat["ok"], _stat["bad"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
