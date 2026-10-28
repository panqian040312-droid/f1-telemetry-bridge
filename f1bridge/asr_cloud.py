# -*- coding: utf-8 -*-
"""腾讯云「一句话识别」—— 云端 ASR。

为什么不直接用微信输入法：
    它的语音输入靠**系统输入法**把字打进"当前有焦点的输入框"。
    比赛里要接住那些字，就得把焦点从游戏抢走；F1 25 一失焦立刻暂停回菜单，
    等于比赛结束。所以走它背后同一个引擎（腾讯云语音识别），录音仍由我们自己录，
    方向盘按键、播报、AI 问答全部不动。

配置（`<项目目录>/asr.json`，已 gitignore，不要提交）：
    {"secret_id": "...", "secret_key": "...", "engine": "16k_zh-PY", "region": "ap-shanghai"}
也可以只给环境变量 TENCENT_SECRET_ID / TENCENT_SECRET_KEY。

费用：一句话识别 每月免费 5000 次；超出 0.013 元/分钟（大模型引擎）。
一场比赛问 20 次左右，额度用不完。

只依赖标准库（urllib + hmac），不新增第三方包。
"""

import base64
import hashlib
import hmac
import io
import json
import os
import time
import urllib.error
import urllib.request
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.path.join(HERE, "asr.json")

HOST = "asr.tencentcloudapi.com"
SERVICE = "asr"
ACTION = "SentenceRecognition"
VERSION = "2019-06-14"

# 引擎取值只认官方那句话识别接口的枚举（2026-10-27 查文档核对过）：
#   16k_zh 中文通用 / 16k_zh-PY **中英粤混合** / 16k_yue 纯粤语 / 16k_en 英语 /
#   16k_zh_dialect 23 种方言 / 8k_zh 电话音质…
# ⚠️ 没有 "16k_zh_large" 这个值 —— 那是「语音识别 2.0 / 实时」那套接口的参数名，别混。
# 选 16k_zh-PY：他中文为主，但嘴里全是 DRS、ERS、undercut 这种英文词，偶尔冒粤语。
DEFAULT_ENGINE = "16k_zh-PY"
FALLBACK_ENGINE = "16k_zh"


class CloudASRError(RuntimeError):
    """云端识别的错误。分类型，别把所有失败都当成"没配密钥"。"""


def _load_conf():
    conf = {}
    if os.path.exists(CONF_PATH):
        try:
            with open(CONF_PATH, "r", encoding="utf-8") as f:
                conf = json.load(f) or {}
        except Exception:
            conf = {}
    sid = conf.get("secret_id") or os.getenv("TENCENT_SECRET_ID") or ""
    skey = conf.get("secret_key") or os.getenv("TENCENT_SECRET_KEY") or ""
    return {
        "secret_id": sid.strip(),
        "secret_key": skey.strip(),
        "engine": (conf.get("engine") or DEFAULT_ENGINE).strip(),
        "region": (conf.get("region") or "ap-shanghai").strip(),
    }


def configured():
    c = _load_conf()
    return bool(c["secret_id"] and c["secret_key"])


def _sha256_hex(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _hmac(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sign(secret_id, secret_key, payload, region, timestamp):
    """TC3-HMAC-SHA256 签名。照腾讯云官方文档第 3 版签名算法实现。"""
    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
    canonical = "\n".join([
        "POST", "/", "",
        "content-type:application/json; charset=utf-8",
        "host:" + HOST, "",
        "content-type;host",
        _sha256_hex(payload),
    ])
    scope = "%s/%s/tc3_request" % (date, SERVICE)
    to_sign = "\n".join(["TC3-HMAC-SHA256", str(timestamp), scope, _sha256_hex(canonical)])
    k_date = _hmac(("TC3" + secret_key).encode("utf-8"), date)
    k_service = _hmac(k_date, SERVICE)
    k_signing = _hmac(k_service, "tc3_request")
    signature = hmac.new(k_signing, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return (
        "TC3-HMAC-SHA256 Credential=%s/%s, SignedHeaders=content-type;host, Signature=%s"
        % (secret_id, scope, signature)
    )


def _wav_bytes(audio, sample_rate):
    """float32 [-1,1] → 16bit 单声道 WAV 字节。一句话识别要真实音频文件，不能塞裸 PCM。

    不硬依赖 numpy：有就用（快），没有就用标准库 array（慢一点但这函数本来就短）。
    """
    try:
        import numpy as np
        a = np.clip(np.asarray(audio, dtype="float32"), -1.0, 1.0)
        pcm = (a * 32767.0).astype("<i2").tobytes()
    except Exception:
        import array as _array
        ints = _array.array("h", (int(max(-1.0, min(1.0, float(x))) * 32767)
                                  for x in audio))
        pcm = ints.tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _call(conf, wav, engine):
    params = {
        "EngSerViceType": engine,
        "SourceType": 1,                    # 1 = 直接传音频数据
        "VoiceFormat": "wav",
        "Data": base64.b64encode(wav).decode("ascii"),
        "DataLen": len(wav),
    }
    payload = json.dumps(params, separators=(",", ":"))
    ts = int(time.time())
    headers = {
        "Authorization": _sign(conf["secret_id"], conf["secret_key"], payload,
                               conf["region"], ts),
        "Content-Type": "application/json; charset=utf-8",
        "Host": HOST,
        "X-TC-Action": ACTION,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": VERSION,
    }
    # 官方文档：一句话识别「Region 不需要传递」。传了不报错，但没必要，少一个出错点。
    if conf["region"] and conf["region"] != "none":
        headers["X-TC-Region"] = conf["region"]
    req = urllib.request.Request("https://" + HOST, data=payload.encode("utf-8"),
                                 headers=headers, method="POST")
    # 本地代理会拖慢甚至破坏签名请求，显式绕过
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=12) as r:
            body = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise CloudASRError("HTTP %s：%s" % (e.code, e.read()[:200]))
    except Exception as e:
        raise CloudASRError("连不上腾讯云：%s" % str(e)[:120])

    resp = body.get("Response") or {}
    err = resp.get("Error")
    if err:
        raise CloudASRError("%s %s" % (err.get("Code"), err.get("Message")))
    return (resp.get("Result") or "").strip()


def recognize(audio, sample_rate=16000):
    """把一段 float32 音频转成文字。失败抛 CloudASRError（调用方负责退回本地）。"""
    conf = _load_conf()
    if not (conf["secret_id"] and conf["secret_key"]):
        raise CloudASRError("没配密钥：在 <项目目录>/asr.json 里填 secret_id / secret_key")
    if audio is None or len(audio) == 0:
        return ""
    wav = _wav_bytes(audio, sample_rate)
    try:
        return _call(conf, wav, conf["engine"])
    except CloudASRError as e:
        # 大模型引擎没开通时，腾讯云会回 InvalidParameterValue；
        # 自动退回标准引擎再试一次，别让整场因为他没开通高级版就哑掉。
        if conf["engine"] != FALLBACK_ENGINE and "InvalidParameter" in str(e):
            print("[ASR] 引擎 %s 不可用（%s），退回 %s"
                  % (conf["engine"], str(e)[:60], FALLBACK_ENGINE))
            return _call(conf, wav, FALLBACK_ENGINE)
        raise


if __name__ == "__main__":
    # 自检：① 配置是否就绪 ② 签名能不能算出来 ③ 有密钥时跑一段静音
    print("配置文件   %s" % CONF_PATH)
    print("已配置     %s" % ("是" if configured() else "否（填 asr.json 后可用）"))
    demo = json.dumps({"a": 1}, separators=(",", ":"))
    print("签名自检   %s…" % _sign("AKIDtest", "skeytest", demo, "ap-shanghai", 1700000000)[:48])
    if configured():
        try:
            print("实调结果   「%s」" % recognize([0.0] * 16000))
        except CloudASRError as e:
            print("实调失败   %s" % e)
