# -*- coding: utf-8 -*-
"""Flashback 协议字段、格式闸的回归测试（2026-12-16，P0-2 / P0-3 / P0-4）。

没装 pytest，直接跑，退出码表达结果：

    cd f1bridge
    python tests\\test_flashback_protocol.py

覆盖：
  t01  parse_header 交出 overallFrameIdentifier（不再解出来就丢）
  t02  parse_event 解 FLBK 的 flashbackFrameId / flashbackSessionTime
  t03  2025/2026 包长全部 sizeOk + formatOk；未知格式（2027）全部 formatOk=False
  t04  bridge._reject_packet 对未知格式包拒绝并记 formatMismatch；2026 正常放行
  t05  真实 raw 逐条对账：事件后 fid 落到目标帧、随后数包内 sessionTime 落到目标时间
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import packets as pk            # noqa: E402

OK, BAD = "✓", "✗"
_stat = {"ok": 0, "bad": 0}


def check(name, cond, detail=""):
    if cond:
        _stat["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _stat["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def info(t):
    print("      · " + t)


def _header(fmt=2025, pid=3, fid=1679, ofid=1679, st=23.942, uid=777, player=4):
    return pk.HEADER.pack(fmt, 25, 1, 26, 1, pid, uid, st, fid, ofid, player, 255)


# 2026 Season Pack 包长（来自 rdgonzaga/f1-game-telemetry docs/udp-spec.md，MIT）。
# 单独抄一份，是为了当"外部参考"来卡我们自己的 KNOWN_SIZES —— 不是复用实现。
LEN_2026 = {0: 1325, 1: 926, 2: 1399, 3: 45, 4: 1470, 5: 1233, 6: 1448, 7: 1445,
            8: 1134, 9: 1062, 10: 1133, 11: 1460, 12: 231, 13: 273, 14: 104,
            15: 1231, 16: 269}


def t01_header_ofid():
    """包头偏移 23 处的 overallFrameIdentifier 必须原样出现在 parse_header 结果里。"""
    h = _header(fid=1679, ofid=2000, st=123.456)
    check("包头 offset 23 == 2000（先验），fid @19 == 1679",
          struct.unpack_from("<I", h, 23)[0] == 2000
          and struct.unpack_from("<I", h, 19)[0] == 1679)
    d = pk.parse_header(h)
    check("parse_header 返回 overallFrameIdentifier=2000",
          d and d.get("overallFrameIdentifier") == 2000, d and d.get("overallFrameIdentifier"))
    check("frameIdentifier 仍是 1679（不能混）", d and d.get("frameIdentifier") == 1679)


def t02_event_flbk():
    """FLBK 联合体：uint32 目标帧 @+0、float 目标时间 @+4。"""
    ev = _header(pid=3, fid=1679, ofid=1679, st=23.942) \
        + b"FLBK" + struct.pack("<If", 1146, 15.054) + b"\0\0\0\0"
    check("事件包总长 45 字节（与官方一致）", len(ev) == 45, len(ev))
    e = pk.parse_event(ev)
    check("code == FLBK", e and e.get("code") == "FLBK")
    check("flashbackFrameId == 1146", e and e.get("flashbackFrameId") == 1146,
          e and e.get("flashbackFrameId"))
    check("flashbackSessionTime == 15.054",
          e and abs((e.get("flashbackSessionTime") or 0) - 15.054) < 1e-6,
          e and e.get("flashbackSessionTime"))
    check("rawData 仍保留（兼容旧读取方）", bool(e and e.get("rawData")))
    # 载荷不足 8 字节 → 不许崩、不许编
    short = _header(pid=3) + b"FLBK" + b"\x01\x02\x03"
    e2 = pk.parse_event(short)
    check("载荷不足 8 字节：不崩且不给目标字段",
          e2 is not None and e2.get("flashbackFrameId") is None, e2)
    # 经 parse_packet 整条链路也要能拿到
    pid, parsed = pk.parse_packet(ev)
    check("parse_packet 链路：pid=3 且带目标帧",
          pid == 3 and parsed and parsed.get("flashbackFrameId") == 1146,
          parsed and parsed.get("flashbackFrameId"))


def t03_size_and_format_gate():
    """2025/2026 长度：sizeOk=True / formatOk=True；未知格式：formatOk=False。"""
    # ---- 2025 / 2026：按各自的 KNOWN_SIZES 造出每个包长的空包，sizeOk/formatOk 必须 True
    for fmt, table in sorted(pk.KNOWN_SIZES_BY_FORMAT.items()):
        bad = []
        for pid, ln in table.items():
            buf = bytearray(ln)
            struct.pack_into("<H", buf, 0, fmt)
            buf[2] = 25
            buf[6] = pid
            buf[27] = 4
            try:
                _, parsed = pk.parse_packet(bytes(buf))
            except Exception as ex:            # noqa: BLE001
                bad.append((pid, "%s" % type(ex).__name__))
                continue
            if not parsed or not parsed.get("sizeOk") or not parsed.get("formatOk"):
                bad.append((pid, parsed and (parsed.get("sizeOk"), parsed.get("formatOk"))))
        check("%d 全部 %d 种包：解析不崩 + sizeOk/formatOk 均 True" % (fmt, len(table)),
              not bad, bad)

    # ---- 未知格式（2027）：同样字节长度也不许按任何布局解析
    bad_un = []
    for pid, ln in LEN_2026.items():
        buf = bytearray(ln)
        struct.pack_into("<H", buf, 0, 2027)
        buf[2] = 25
        buf[6] = pid
        buf[27] = 4
        try:
            _, parsed = pk.parse_packet(bytes(buf))
        except Exception as ex:            # noqa: BLE001
            bad_un.append((pid, "%s: %s" % (type(ex).__name__, str(ex)[:40])))
            continue
        if not parsed or parsed.get("formatOk") is not False:
            bad_un.append((pid, parsed and parsed.get("formatOk")))
    check("未知格式 2027 全部 %d 种包：不崩 + formatOk 全为 False" % len(LEN_2026),
          not bad_un, bad_un)

    # ---- 2025 头 + 2026 长度（混搭）→ sizeOk=False，formatOk=True → 仍被 length 闸挡
    buf = bytearray(926)
    struct.pack_into("<H", buf, 0, 2025)
    buf[2] = 25
    buf[6] = 1
    _, parsed = pk.parse_packet(bytes(buf))
    check("2025 头 + 926 字节 Session → sizeOk=False", parsed and parsed.get("sizeOk") is False)


def t04_bridge_reject():
    """bridge 的坏包出口：未知格式包被拒、计数、只告警一次；2026 正常放行。"""
    import bridge
    ev_bad = _header(fmt=2027, pid=3, fid=1, ofid=1, st=1.0) \
        + b"FLBK" + struct.pack("<If", 900, 10.0) + b"\0\0\0\0"
    pid, parsed = pk.parse_packet(ev_bad)
    before = bridge.STATE.get("formatMismatch", 0)
    # 2027 是测试合成包，不是游戏发来的。隔离告警落盘，别把
    # logs/warnings.log 污染成「游戏 UDP 格式 2027」（2026-12-29 被误导过一次）。
    old_warn_file = bridge._warn_file
    captured = []
    bridge._warn_file = lambda msg: captured.append(msg)
    try:
        with bridge.LOCK:
            r1 = bridge._reject_packet(pid, parsed, ev_bad, str(pid))
            r2 = bridge._reject_packet(pid, parsed, ev_bad, str(pid))
    finally:
        bridge._warn_file = old_warn_file
    after = bridge.STATE.get("formatMismatch", 0)
    check("未知格式事件包被拒（返回 True）", r1 is True and r2 is True)
    check("formatMismatch 每包 +1（两次 = +2）", after - before == 2, after - before)
    warns = [w for w in (bridge.STATE.get("warnings") or []) if "UDP 格式" in str(w)]
    check("格式不符告警只喊一次（不刷屏）", len(warns) == 1, warns[:3])
    check("测试合成 2027 不落真实 warnings.log", any("2027" in str(x) for x in captured),
          captured[:2])

    # 2026 事件包（45B 同长）现在应正常解析并放行
    ev26 = _header(fmt=2026, pid=3, fid=1, ofid=1, st=1.0) \
        + b"FLBK" + struct.pack("<If", 900, 10.0) + b"\0\0\0\0"
    pid26, parsed26 = pk.parse_packet(ev26)
    check("2026 事件包 formatOk=True + sizeOk=True + 解出 FLBK",
          parsed26 and parsed26.get("formatOk") and parsed26.get("sizeOk")
          and parsed26.get("flashbackFrameId") == 900, parsed26 and parsed26.get("formatOk"))
    with bridge.LOCK:
        r26 = bridge._reject_packet(pid26, parsed26, ev26, str(pid26))
    check("2026 正常事件包放行（返回 False）", r26 is False, r26)

    # 正常 2025 事件包不被拒
    ev25 = _header(pid=3, fid=1679, ofid=1679, st=23.942) \
        + b"FLBK" + struct.pack("<If", 1146, 15.054) + b"\0\0\0\0"
    pid2, parsed2 = pk.parse_packet(ev25)
    with bridge.LOCK:
        r3 = bridge._reject_packet(pid2, parsed2, ev25, str(pid2))
    check("2025 正常事件包放行（返回 False）", r3 is False)


def _raw_dir():
    env = os.environ.get("F1_RAW_DIR")
    cands = [env] if env else []
    cands += [os.path.join(ROOT, "raw"), os.path.join(os.path.dirname(ROOT), "raw")]
    for c in cands:
        if c and os.path.isdir(c):
            return c
    return None


def _verify_raw(path, max_hits=999):
    """扫 raw 逐个核对 FLBK。

    对每个事件断言两件事：
      1) 事件后 1 个包内，包头 fid == 载荷 flashbackFrameId（精确相等）
      2) 事件后首个"不同于回退前"的 sessionTime 落在 [目标 - 0.05, 目标 + 2.6] 秒
         —— 2026-12-16 实测 44 个事件：目标帧 44/44 精确命中；恢复时刻 39 个在
         目标后 0.00–0.08 s，维加斯有 5 个在目标后 2.4 s 左右（成簇），没有早于
         目标的（最小 -0.002）。所以"目标时间"只能当**下界 + 量级**，不能当精确恢复点。
    返回 (命中数, 对上数, 失败样本, 已扫包数, 最大滞后Δ)。
    """
    H = struct.Struct("<dH")
    hdr = pk.HEADER
    n = hits = matched = 0
    fails = []
    max_delta = None
    pending = None
    with open(path, "rb") as f:
        while hits < max_hits:
            h = f.read(10)
            if len(h) < 10:
                break
            _t, ln = H.unpack(h)
            d = f.read(ln)
            if len(d) < ln:
                break
            n += 1
            if len(d) < hdr.size:
                continue
            v = hdr.unpack_from(d, 0)
            fid, st, pid = v[8], v[7], v[5]
            if pid == 3 and len(d) >= 45 and d[29:33] == b"FLBK":
                tf, ts = struct.unpack_from("<If", d, 33)
                if pending is not None:
                    hits += 1
                    fails.append(("链式事件未闭环", pending["tf"]))
                pending = {"tf": tf, "ts": ts, "s0": st, "k": 0, "fid_ok": False}
                continue
            if pending is None:
                continue
            pending["k"] += 1
            if not pending["fid_ok"] and fid == pending["tf"]:
                pending["fid_ok"] = True
                pending["fid_k"] = pending["k"]
            if st != pending["s0"]:
                delta = st - pending["ts"]
                ok = pending["fid_ok"] and -0.05 <= delta <= 2.6
                if ok:
                    matched += 1
                else:
                    fails.append({"target": round(pending["ts"], 3),
                                  "fid_ok": pending["fid_ok"], "delta": round(delta, 3)})
                max_delta = delta if max_delta is None else max(max_delta, delta)
                hits += 1
                pending = None
            elif pending["k"] > 40:
                hits += 1
                fails.append({"target": round(pending["ts"], 3), "why": "40 包内 st 未变"})
                pending = None
    if pending is not None:
        hits += 1
        fails.append({"target": round(pending["ts"], 3), "why": "文件尾截断"})
    return hits, matched, fails, n, max_delta


def t05_real_raw():
    """真实 raw 全量对账（44 个事件：巴西 13 + 维加斯 31）。找不到 raw 就跳过。"""
    rd = _raw_dir()
    if not rd:
        print("  ⊘ 跳过真实 raw 校验（没有 raw 目录）")
        return
    names = {
        "巴西 10-25": "raw_20261025_151531_00.bin",
        "维加斯 12-09": "raw_20261209_222629_08712_00.bin",
    }
    for label, fn in names.items():
        p = os.path.join(rd, fn)
        if not os.path.exists(p):
            print("  ⊘ 跳过 %s（缺 %s）" % (label, fn))
            continue
        hits, matched, fails, n, max_delta = _verify_raw(p)
        check("%s：%d 个 FLBK 全部对上（目标帧+恢复时刻）" % (label, hits),
              hits > 0 and matched == hits and not fails,
              "fails=%s 已扫 %d 包" % (fails[:3], n))
        info("%s：扫 %d 包，%d/%d 对上，最大 Δ(恢复-目标)=%+.3f s"
             % (label, n, matched, hits, max_delta if max_delta is not None else 0))


def t06_format_gate_skips_body_parse():
    """审计 P2-B：不认识的格式在 parse_packet 里就不解析包体（不白做/不按误布局读）。"""
    # 45 字节、载荷里写死 FLBK + 目标字段：未知格式（2027）应只回首部+诊断字段
    pkt26 = _header(fmt=2027, pid=3, fid=5, ofid=5, st=2.0) \
        + b"FLBK" + struct.pack("<If", 900, 10.0) + b"\0\0\0\0"
    pid, d26 = pk.parse_packet(pkt26)
    check("未知格式事件包：pid 仍认出", pid == 3)
    check("formatOk=False 且 sizeOk=False（格式表里没有）",
          d26 and d26.get("formatOk") is False and d26.get("sizeOk") is False,
          d26 and (d26.get("formatOk"), d26.get("sizeOk")))
    check("包体没被按 2025 布局解析（无 code/rawData/flashbackFrameId）",
          d26 and "code" not in d26 and "rawData" not in d26
          and "flashbackFrameId" not in d26,
          sorted(k for k in (d26 or {}) if k in ("code", "rawData", "flashbackFrameId")))

    # 2025 同一份字节的载荷：照常解析出 code 与目标字段（对照）
    pkt25 = _header(pid=3, fid=5, ofid=5, st=2.0) \
        + b"FLBK" + struct.pack("<If", 900, 10.0) + b"\0\0\0\0"
    _, d25 = pk.parse_packet(pkt25)
    check("对照 2025：同样载荷照常解出 FLBK 目标",
          d25 and d25.get("code") == "FLBK"
          and d25.get("flashbackFrameId") == 900, d25 and d25.get("code"))
    # 诊断字段足够 _reject_packet 拒绝（不依赖包体）
    for k in ("packetFormat", "packetName", "bytes", "expectedBytes", "formatOk"):
        check("未知格式诊断字段含 %s" % k, k in d26, sorted(d26.keys()))


CASES = [t01_header_ofid, t02_event_flbk, t03_size_and_format_gate,
         t04_bridge_reject, t05_real_raw, t06_format_gate_skips_body_parse]


def main():
    for fn in CASES:
        print("\n[%s]" % fn.__name__)
        fn()
    print("\n结果：%d 通过，%d 失败" % (_stat["ok"], _stat["bad"]))
    return 0 if _stat["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
