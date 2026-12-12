# -*- coding: utf-8 -*-
"""统一取数适配层（Round 1 公共入口）：把"库里的圈"和"raw 里的圈"变成同一种 dict。

为什么要有这个模块
------------------
`stint_fit.laps_from_db()` / `laps_from_raw()` 各自造了一套字段名（`ms`/`age`/`pit`），
`garage.laps_for_uid()` 又是第三套（`fuelInTankKg`/`tyreAgeLaps`/`compound` 是字符串）。
于是每个下游都要自己记住"哪个键是毫秒、哪个是圈尾油量、compound 是 C 号还是颜色"——
本轮复核发现库里 `compound` 同时存在 `C2/C3/C5`（实际配方）和 `软/中/硬`（视觉名）
两套写法，直接拿去拟合就会把两种口径混在一起。

这里只有两个函数，口径固定（见 G0 文档 §7 数据契约 v1）：

    load_laps(db_path=None, raw=None, track_id=None) -> list[dict]
    normalize_compound(raw_value) -> (compoundId, compoundName, visualColor, compoundUnknown)

关键口径（**下游不要再自己猜**）
--------------------------------
· `compoundId` = **实际配方** C 号（16=C5 17=C4 18=C3 19=C2 20=C1 21=C0 22=C6 7=半雨 8=全雨）。
  物理退化分组只能用这个。
· `visualId` / `visualColor` = **视觉** id 与颜色（红/黄/白/绿/蓝）。只给人和播报看。
  颜色**只能**来自 visual；库里存的是视觉名（"软/中/硬"）时能还原颜色，但**推不出 C 号**
  —— 那时候没把配方存下来，就只能是 `compoundUnknown=True` 的未知，不许猜。
· `fuelKg` = 圈**尾**油箱（库里的 `laps.fuel_kg`，由 `garage.py:476` 写入的
  `fuelInTankKg`）。从 raw 现算时另外给 `fuelAtStartKg`（圈首），别再自己用
  "圈首 - 圈尾" 反推油耗后又当成圈尾用。
· `tyreAgeLaps`：**0 是合法值**（刚换上的那一圈），未知一律 `None`，不许用 0 顶替。
· 缺失一律 `None`，绝不用 0 / -1。

两个来源的口径差异（都写在返回值里，不要自己猜）
------------------------------------------------
· `session`：raw 时是"文件内第几段场次"（0 起，遇 SessionChanged +1）；db 时是
  `sessions.id`。另有 `sessionId`（db 时有值）和 `sessionUID`（两边都有）。
· `fuelAtStartKg`：只有 raw 给得出（圈首），db 里没有这一列 → `None`。
· `compoundRaw`：库里/raw 里的**原始值**（'C3' / '软' / 18 …），出问题时用来追。
· `source`：`db` / `raw` / `raw-placeholder`（红旗跳号补的占位行，`invalid=True`）。

实现上的两个注意点
------------------
· db 一律用 SQLite 的 `mode=ro` 打开：只读、不迁移、不写。别改成 `garage.Garage()`
  —— 那会在打开时补列（对正式库就是写操作）。
· 同一份 raw 在一个进程里只扫一遍（缓存 key = 路径 + mtime + 大小 + 包数上限）。
  `bridge` 是有全局状态的单例，连扫两份 raw 会互相污染（实测第三遍只出 1 圈），
  缓存顺手把这条也堵住了。

用法
    python lapdata.py                      # 自检（快照库 + 巴西/维加斯 raw 抽样）
    python lapdata.py --db garage.db --track 31
"""
import os
import sqlite3
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import tyre_labels

# raw 文件的外层帧：<double 时间戳><uint16 包长><包体>
RAW_HDR = struct.Struct("<dH")

# 只在"库里的 compound 是一句视觉名"时才用来还原颜色。
# 注意这里**不含数字**：库里出现 '18' 只可能是实际的 C 号（新口径），
# 若把它当 visual 就会把 C3 错标成白胎 —— 那正是本轮要消灭的错误。
_VISUAL_NAME_ONLY = {
    "软": 16, "中": 17, "硬": 18, "半雨": 7, "全雨": 8,
    "红": 16, "黄": 17, "白": 18, "绿": 7, "蓝": 8,
}


# ---------------------------------------------------------------- 配方解析
def normalize_compound(raw_value):
    """把**任意写法的 compound 原始值**归一到契约口径。

    返回 `(compoundId, compoundName, visualColor, compoundUnknown)`：

    | 原始值 | compoundId | compoundName | visualColor | unknown |
    |---|---|---|---|---|
    | 18 / "18"        | 18 | "C3"  | None | False |
    | "C3" / "C5"      | 18 | "C3"  | None | False |
    | "半雨胎" / 7     | 7  | "半雨胎"| None | False |
    | "软" / "红"      | **None** | None | "红" | True |
    | "中" / "黄"      | **None** | None | "黄" | True |
    | "硬" / "白"      | **None** | None | "白" | True |
    | None / "" / 乱码 | None | None | None | True |

    为什么"软/中/硬"不许推 C 号：那是**视觉**名，同一个 C3 在巴西叫"中"、
    在维加斯叫"硬"。从"中"反推"这是个 C3"等于凭空造数据。
    """
    cid = tyre_labels.actual_id_of(raw_value)
    if cid is not None:
        return cid, tyre_labels.actual_name(cid), None, False
    vid = tyre_labels.visual_id_of(raw_value)
    if vid is not None and isinstance(raw_value, str) \
            and raw_value.strip() in _VISUAL_NAME_ONLY:
        return None, None, tyre_labels.visual_color(vid), True
    return None, None, None, True


def _visual_id_from_db(raw_value):
    """库里的 compound 若是视觉名，还原视觉 id；是 C 号/数字则 None（不许猜颜色）。"""
    if isinstance(raw_value, str) and raw_value.strip() in _VISUAL_NAME_ONLY:
        return _VISUAL_NAME_ONLY[raw_value.strip()]
    return None


def _make_lap(*, session, sessionUID, lap, lapTimeMs, compoundId, visualId,
              tyreAgeLaps, fuelKg, fuelAtStartKg, pitStatus, invalid,
              wear, trackId, compoundRaw, source, sessionId=None):
    """按契约拼一条圈记录。所有字段都显式列出，缺就是 None。"""
    w = list(wear or []) + [None] * 4
    return {
        "session": session,
        "sessionId": sessionId,
        "sessionUID": sessionUID,
        "lap": lap,
        "lapTimeMs": lapTimeMs,
        "compoundId": compoundId,
        "compoundName": tyre_labels.actual_name(compoundId),
        "compoundRaw": compoundRaw,
        "visualId": visualId,
        "visualColor": tyre_labels.visual_color(visualId),
        "compoundUnknown": compoundId is None,
        "tyreAgeLaps": tyreAgeLaps,
        "fuelKg": fuelKg,
        "fuelAtStartKg": fuelAtStartKg,
        "pitStatus": pitStatus,
        "invalid": bool(invalid),
        "wearRL": w[0], "wearRR": w[1], "wearFL": w[2], "wearFR": w[3],
        "trackId": trackId,
        "source": source,
    }


# ---------------------------------------------------------------- 从库取数
def _load_from_db(db_path, track_id=None):
    """只读打开（URI mode=ro），**绝不**做 schema 迁移、绝不写库。"""
    path = os.path.abspath(db_path)
    if not os.path.exists(path):
        raise FileNotFoundError(db_path)
    uri = "file:%s?mode=ro" % path.replace("\\", "/")
    db = sqlite3.connect(uri, uri=True)
    try:
        sql = ("SELECT l.session_id, l.lap, l.lap_ms, l.compound, l.tyre_age,"
               " l.invalid, l.pit_status, l.wear_rl, l.wear_rr, l.wear_fl, l.wear_fr,"
               " l.fuel_kg, s.track_id, s.uid "
               "FROM laps l LEFT JOIN sessions s ON s.id=l.session_id "
               "WHERE l.valid=1")
        args = []
        if track_id is not None:
            sql += " AND s.track_id=?"
            args.append(track_id)
        sql += " ORDER BY l.session_id, l.lap"
        out = []
        for r in db.execute(sql, args):
            cid, _, vcol, _unk = normalize_compound(r[3])
            vid = _visual_id_from_db(r[3])
            out.append(_make_lap(
                session=r[0], sessionId=r[0], sessionUID=r[13], lap=r[1],
                lapTimeMs=r[2] if (r[2] or 0) > 0 else None,
                compoundId=cid, visualId=vid,
                tyreAgeLaps=r[4], fuelKg=r[11], fuelAtStartKg=None,
                pitStatus=r[6], invalid=r[5], wear=[r[7], r[8], r[9], r[10]],
                trackId=r[12], compoundRaw=r[3], source="db"))
        return out
    finally:
        db.close()


# ---------------------------------------------------------------- 从 raw 现算
# 同一份 raw 在一个进程里只扫一遍。两个理由：
#   1) 扫 50 万包要一分多钟，重复调用纯属浪费；
#   2) `bridge` 是**有全局状态的单例**（STATE/LOG/RIVALS/LAPCTX），同一个进程里
#      连扫两份 raw 会互相污染 —— 实测第三遍只出 1 圈。加缓存顺手把这条路堵掉。
_RAW_CACHE = {}
_RAW_CACHE_MAX = 4


def _scan_raw(raw, max_packets=None):
    """真正扫 raw：走 bridge.on_packet + lapctx 的圈事件，不写库、不写盘。

    做法照 `stint_fit.laps_from_raw`（同一套办法，已被证明可用）：
    把 `bridge._on_lap_event` 换成 list.append，绕过 /state 只留 20 条的上限。
    """
    import bridge
    import lapctx

    bridge.LAPCTX = lapctx.LapTracker()
    bridge.STATE["garage"] = {}
    bridge.GARAGE = None
    events = []
    orig = bridge._on_lap_event
    bridge._on_lap_event = events.append
    n = 0
    try:
        with open(raw, "rb") as f:
            while max_packets is None or n < max_packets:
                h = f.read(RAW_HDR.size)
                if len(h) < RAW_HDR.size:
                    break
                _t, ln = RAW_HDR.unpack(h)
                data = f.read(ln)
                if len(data) < ln:
                    break
                n += 1
                bridge.on_packet(data)
    finally:
        bridge._on_lap_event = orig

    scope = bridge.STATE.get("scope") or {}
    sess = scope.get("1") or {}
    track = sess.get("trackId") if isinstance(sess, dict) else None
    uid = bridge.STATE.get("sessionUID")

    out = []
    seq = 0
    for ev in events:
        kind = ev.get("type")
        if kind == "SessionChanged":
            seq += 1
            continue
        if kind not in ("LapClosed", "LapFinished", "LapPlaceholder"):
            continue
        r = ev.get("record") or {}
        comp = tyre_labels.actual_id_of(r.get("compound"))
        vis = tyre_labels.visual_id_of(r.get("compoundVisual"))
        out.append(_make_lap(
            session=seq, sessionUID=uid, lap=r.get("lap"),
            lapTimeMs=r.get("lapTimeMs"), compoundId=comp, visualId=vis,
            tyreAgeLaps=r.get("tyreAgeLaps"),
            fuelKg=r.get("fuelInTankKg"),              # 圈尾
            fuelAtStartKg=r.get("fuelAtStartKg"),      # 圈首（只有 raw 给得出）
            pitStatus=r.get("pitStatus"),
            invalid=bool(r.get("invalid")), wear=r.get("tyresWearPercent"),
            trackId=track,
            compoundRaw=r.get("compound"),
            source="raw" if kind != "LapPlaceholder" else "raw-placeholder"))
    return out


def _load_from_raw(raw, track_id=None, max_packets=None, snapshot=False):
    path = os.path.abspath(raw)
    key = (path, os.path.getmtime(path), os.path.getsize(path), max_packets, snapshot)
    laps = _RAW_CACHE.get(key)
    if laps is None:
        laps = _scan_raw_snapshot(path, max_packets) if snapshot \
            else _scan_raw(path, max_packets)
        if len(_RAW_CACHE) >= _RAW_CACHE_MAX:
            _RAW_CACHE.pop(next(iter(_RAW_CACHE)))
        _RAW_CACHE[key] = laps
    if track_id is not None:
        return [x for x in laps if x["trackId"] in (None, track_id)]
    return laps


def _scan_raw_snapshot(path, max_packets=None):
    """离线取数用：直接按包重建"圈尾快照"，不经过 lapctx 的边界时效判定。

    为什么不走 lapctx
    -----------------
    lapctx 的台账要求字段在"跨线那一帧"附近有时效窗口内的样本，否则记 None。
    实测同一份拉斯维加斯一练 raw（`raw_20261209_222629`）：
        lapctx 路径 32 圈，fuel 只有 8 圈有值（25%）、胎龄 24/32；
        本函数     23 圈，fuel / 胎龄 / C 号 全部 100%。
    离线拟合要的是"这一圈结束时车是什么状态"，所以这里取本圈最后一个有效样本：
    油量/磨损/C 号取最后、胎龄取本圈最小（胎只会变老，回退就是换胎）。

    这条与实时链路（lapctx）**故意不同**，差异本身就是已知缺陷，登记在
    `交接文档` 的 backlog 里；不要以为这里修好了实时就会好。
    """
    import packets as pk
    out = []
    st = {"uid": None, "seq": -1, "track": None, "lap": None, "ms": 0,
          "age": None, "fuel": None, "cmp": None, "vis": None, "wear": None,
          "pit": False, "inv": False, "skip": False}
    n = 0
    with open(path, "rb") as f:
        while max_packets is None or n < max_packets:
            h = f.read(RAW_HDR.size)
            if len(h) < RAW_HDR.size:
                break
            _t, ln = RAW_HDR.unpack(h)
            data = f.read(ln)
            if len(data) < ln:
                break
            n += 1
            pid, parsed = pk.parse_packet(data)
            if not parsed:
                continue
            uid = parsed.get("sessionUID")
            if uid and st["uid"] and uid != st["uid"]:
                st.update(uid=uid, seq=st["seq"] + 1, lap=None, ms=0, age=None,
                          skip=False, fuel=None, cmp=None, vis=None, wear=None,
                          pit=False, inv=False)
            elif st["uid"] is None and uid:
                st.update(uid=uid, seq=st["seq"] + 1)
            if pid == 1:
                st["track"] = parsed.get("trackId", st["track"])
            elif pid == 2:
                ld = parsed.get("lapData") or {}
                cur = ld.get("currentLapNum")
                if not cur:
                    continue
                if st["lap"] is None or cur < st["lap"]:
                    # 圈号回退 = Flashback 重开这一段，重开的那圈不是真实的一圈
                    st.update(lap=cur, ms=0, age=None, fuel=None, cmp=None, vis=None,
                              wear=None, pit=False, inv=False,
                              skip=st["lap"] is not None)
                elif cur > st["lap"]:
                    # 2026-12-12：以前这里要求 `age is not None` 才落这一圈，结果
                    # 换胎圈/首圈/包序异常的圈被整条丢掉（实测一场正赛只剩 13 圈）。
                    # 现在只跳 Flashback 重开的那圈；字段缺就留 None，交给下游剔除 ——
                    # 「圈存在但字段缺」和「圈不存在」是两件事，不能混。
                    if not st["skip"]:
                        out.append(_snapshot_lap(st))
                    st.update(lap=cur, ms=ld.get("lastLapTimeMs") or 0, age=None,
                              fuel=None, cmp=None, vis=None, wear=None,
                              pit=False, inv=False, skip=False)
                else:
                    st["ms"] = ld.get("lastLapTimeMs") or st["ms"]
                if ld.get("pitStatus") not in (None, "在赛道"):
                    st["pit"] = True
                st["inv"] = st["inv"] or bool(ld.get("currentLapInvalid"))
            elif pid == 7:
                cs = parsed.get("carStatus") or {}
                a = cs.get("tyresAgeLaps")
                if a is not None and (st["age"] is None or a < st["age"]):
                    st["age"] = a
                if cs.get("fuelInTankKg") is not None:
                    st["fuel"] = cs.get("fuelInTankKg")
                if cs.get("actualTyreCompoundId") is not None:
                    st["cmp"] = cs.get("actualTyreCompoundId")
                if cs.get("visualTyreCompoundId") is not None:
                    st["vis"] = cs.get("visualTyreCompoundId")
            elif pid == 10:
                dm = parsed.get("carDamage") or {}
                if dm.get("tyresWearPercent"):
                    st["wear"] = dm["tyresWearPercent"]
    return [x for x in out if x["lapTimeMs"]]


def _snapshot_lap(st):
    w = st["wear"] or []
    return _make_lap(
        session=max(st["seq"], 0), sessionUID=st["uid"], lap=st["lap"],
        lapTimeMs=st["ms"], compoundId=st["cmp"], visualId=st["vis"],
        tyreAgeLaps=st["age"], fuelKg=st["fuel"], fuelAtStartKg=None,
        pitStatus="进站中" if st["pit"] else "在赛道", invalid=st["inv"],
        wear=w, trackId=st["track"], compoundRaw=None, source="raw-snapshot")


# ---------------------------------------------------------------- 公共入口
def load_laps(db_path=None, raw=None, track_id=None, snapshot=False):
    """统一取数入口。`raw` 优先；否则读 `db_path`。`track_id` 可筛。

    返回 list[dict]，字段见模块 docstring（G0 §7 契约 + `compoundRaw`/`fuelAtStartKg`
    等辅助键）。

    `snapshot=True`（只在 raw 时有意义）：走"圈尾快照"扫描器，不经过 lapctx 的
    边界时效判定。**离线拟合/标定默认该用它** —— 实测同一份 raw 里 fuel 覆盖率
    从 25% 提到 100%（原因见 `_scan_raw_snapshot`）。实时链路仍走 lapctx，两者
    故意不同。
    """
    if raw:
        return _load_from_raw(raw, track_id, snapshot=snapshot)
    if not db_path:
        raise ValueError("需要 db_path 或 raw 之一")
    return _load_from_db(db_path, track_id)


# ---------------------------------------------------------------- 自检
# ---------------------------------------------------------------- 数据位置
# 自检要用真实数据，但不能把盘符写死（换机器/换盘就废，lint 也会报）。
# 查找顺序：环境变量 → 正式仓库（模块旁边的 raw/）→ worktree 布局
# （E:\workbody\F1-wt\<分支>\f1bridge 的 ../../F1 就是正式仓库）。
def _raw_dirs():
    env = os.environ.get("F1_RAW_DIR")
    if env:
        yield env
    yield os.path.join(HERE, "raw")                     # 正式仓库：模块旁边就是 raw/
    yield os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, os.pardir,
                                        "F1", "f1bridge", "raw"))


def find_raw(name):
    """在已知位置里找一个 raw 文件；找不到返回 None。"""
    for d in _raw_dirs():
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return None


def find_snapshot_db():
    """G0 的库快照（db+wal 拷出来 checkpoint 过的那份）；找不到就退回同目录 garage.db。"""
    cands = [os.environ.get("F1_SNAPSHOT_DB"),
             os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, os.pardir,
                                           "F1", ".workbuddy", "tmp", "g0",
                                           "livecopy", "garage.db")),
             os.path.join(HERE, "garage.db")]
    for p in cands:
        if p and os.path.exists(p):
            return p
    return None


CONTRACT = ("session", "sessionUID", "lap", "lapTimeMs", "compoundId",
            "compoundName", "visualId", "visualColor", "tyreAgeLaps", "fuelKg",
            "pitStatus", "invalid", "wearRL", "wearRR", "wearFL", "wearFR",
            "trackId")


def _selftest():
    ok = bad = 0

    def check(name, cond, detail=""):
        nonlocal ok, bad
        if cond:
            ok += 1
            print("  ✓ %s" % name)
        else:
            bad += 1
            print("  ✗ %s  %s" % (name, detail))

    print("[1] normalize_compound —— 两套写法必须分清")
    cases = [
        (18, (18, "C3", None, False)),
        ("18", (18, "C3", None, False)),
        ("C3", (18, "C3", None, False)),
        ("C5", (16, "C5", None, False)),
        ("半雨胎", (7, "半雨胎", None, False)),
        ("软", (None, None, "红", True)),
        ("中", (None, None, "黄", True)),
        ("硬", (None, None, "白", True)),
        (None, (None, None, None, True)),
        ("", (None, None, None, True)),
        ("未知硬胎", (None, None, None, True)),
    ]
    for raw, want in cases:
        got = normalize_compound(raw)
        check("normalize(%r) = %r" % (raw, want), got == want, "得到 %r" % (got,))
    check("视觉名绝不推出 C 号",
          normalize_compound("硬")[0] is None and normalize_compound("中")[0] is None)

    snap = find_snapshot_db()
    if snap:
        print("\n[2] 快照库取数（%s）" % snap)
        laps = load_laps(db_path=snap)
        check("读出圈数 > 0", len(laps) > 0, "0 圈")
        if laps:
            miss = [k for k in CONTRACT if k not in laps[0]]
            check("契约字段齐全", not miss, "缺 %r" % (miss,))
            lv = load_laps(db_path=snap, track_id=31)
            br = load_laps(db_path=snap, track_id=16)
            check("track 31 能筛出来", len(lv) > 0 and all(x["trackId"] == 31 for x in lv),
                  "%d 圈" % len(lv))
            check("track 16 能筛出来", len(br) > 0 and all(x["trackId"] == 16 for x in br),
                  "%d 圈" % len(br))
            rawvals = {}
            for x in laps:
                rawvals.setdefault(x["compoundRaw"], 0)
                rawvals[x["compoundRaw"]] += 1
            print("     库里 compound 原始值分布：%r" % (rawvals,))
            c_only = [x for x in laps if x["compoundRaw"] in ("软", "中", "硬")]
            check("视觉名写法：compoundId=None + 有颜色 + compoundUnknown",
                  bool(c_only) and all(x["compoundId"] is None
                                       and x["visualColor"] is not None
                                       and x["compoundUnknown"] for x in c_only),
                  "%d 圈" % len(c_only))
            d_only = [x for x in laps if isinstance(x["compoundRaw"], str)
                      and x["compoundRaw"].startswith("C")]
            check("C 号写法：compoundId 有值 + compoundUnknown=False",
                  bool(d_only) and all(x["compoundId"] is not None
                                       and not x["compoundUnknown"] for x in d_only),
                  "%d 圈" % len(d_only))
            if d_only:
                print("     C 号写法样例：%s lap%s -> %s/%s"
                      % (d_only[0]["compoundRaw"], d_only[0]["lap"],
                         d_only[0]["compoundId"], d_only[0]["compoundName"]))
            z = [x for x in laps if x["tyreAgeLaps"] == 0]
            check("胎龄 0 是合法值（不是 None）", bool(z), "%d 圈" % len(z))
    else:
        print("\n[2] 快照库不存在，跳过（F1_SNAPSHOT_DB 可指定）")
        bad += 1

    print("\n[3] 巴西 raw（只读前 12 万包）")
    raw_br = find_raw("raw_20261025_151531_00.bin")
    if raw_br:
        laps = _load_from_raw(raw_br, max_packets=120000)
        check("从 raw 读出圈", len(laps) > 0, "%d 圈" % len(laps))
        if laps:
            check("契约字段齐全", not [k for k in CONTRACT if k not in laps[0]])
            got = sorted({(x["compoundId"], x["compoundName"], x["visualId"],
                           x["visualColor"]) for x in laps})
            print("     actual×visual：%r" % (got,))
            check("巴西至少有一圈是 C3 + 黄",
                  (18, "C3", 17, "黄") in got, repr(got))
            check("raw 记录带 trackId=16", all(x["trackId"] in (16, None) for x in laps),
                  repr({x["trackId"] for x in laps}))
            check("raw 记录同时给圈首/圈尾油量",
                  any(x["fuelAtStartKg"] is not None and x["fuelKg"] is not None
                      for x in laps))
            print("     样例：%r" % (laps[0],))
    else:
        print("     巴西 raw 不存在，跳过")
        bad += 1

    print("\n[4] 拉斯维加斯 raw（只读前 12 万包）")
    raw_lv = find_raw("raw_20261211_134449_08412_00.bin")
    if raw_lv:
        laps = _load_from_raw(raw_lv, max_packets=120000)
        check("从 raw 读出圈", len(laps) > 0, "%d 圈" % len(laps))
        if laps:
            got = sorted({(x["compoundId"], x["visualId"], x["visualColor"])
                          for x in laps})
            print("     actual×visual：%r" % (got,))
            check("C5 + 红 出现", (16, 16, "红") in got, repr(got))
            check("C5/C3 都只配自己那天的颜色（C3 不一定是黄）",
                  all(not (c == 18 and v == 17) for c, v, _col in got), repr(got))
    else:
        print("     拉斯维加斯 raw 不存在，跳过")
        bad += 1

    print("\n结果：%d 通过，%d 失败" % (ok, bad))
    return 0 if bad == 0 else 1


def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="统一取数适配层")
    ap.add_argument("--db")
    ap.add_argument("--raw")
    ap.add_argument("--track", type=int)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest or (not args.db and not args.raw):
        return _selftest()
    laps = load_laps(db_path=args.db, raw=args.raw, track_id=args.track)
    print("圈数：%d" % len(laps))
    for x in laps[:30]:
        print("%s lap%-3s %-8s %-6s 胎龄%-4s 油%-6s %s"
              % (x["session"], x["lap"],
                 "%d ms" % x["lapTimeMs"] if x["lapTimeMs"] else "-",
                 (x["compoundName"] or "?") + "/" + (x["visualColor"] or "?"),
                 x["tyreAgeLaps"] if x["tyreAgeLaps"] is not None else "-",
                 x["fuelKg"] if x["fuelKg"] is not None else "-",
                 "无效" if x["invalid"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
