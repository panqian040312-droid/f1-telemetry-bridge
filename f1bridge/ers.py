# -*- coding: utf-8 -*-
"""ERS 口径与能量账的**唯一实现**。所有工具都从这里取数，不要再各自 unpack 包 7。

命令行：
    python ers.py --check                     # 自检：结构体/偏移/合成帧回环，改代码后必跑
    python ers.py --raw raw/xxx.bin           # 回放一份存档，出每圈能量表
    python ers.py --raw raw/xxx.bin --csv out.csv
    python ers.py --raw raw/xxx.bin --json out.json --lap 7

## 固定口径（每条都实测确认过；改之前先看 交接_ERS精确解析.md）

包 7 = CarStatusData，单条 **55 字节**，包头 29 字节（官方规格 `references/规格纯文本-可搜索.txt`
1495 行起）。相对单条起点的字节偏移：

| 偏移 | 字段 | 类型 | 含义 |
|---|---|---|---|
| 29 | `m_enginePowerICE` | float | 内燃机功率 W |
| 33 | `m_enginePowerMGUK` | float | MGU-K 功率 W |
| 37 | `m_ersStoreEnergy` | float | 电池电量 **J** |
| 41 | `m_ersDeployMode` | uint8 | 0 无 / 1 中等 / 2 热圈 / 3 超车 |
| 42 | `m_ersHarvestedThisLapMGUK` | float | 本圈 MGU-K 回收 J |
| 46 | `m_ersHarvestedThisLapMGUH` | float | 本圈 MGU-H 回收 J |
| 50 | `m_ersDeployedThisLap` | float | 本圈投放 J |

**四条硬规则**（不遵守就会得出假结论，2026-12-10 踩过）：

1. **电池容量 = 4,000,000 J**。实测 11,054 帧最大值恰为此值、零帧超过，
   所以百分比直接 `store_j / 4e6`，不是估算。
2. **MGU-K 每圈回收上限 = 2,000,000 J**。巴西正赛 37 段全部精确顶在 2000 kJ，练习贴 1.8–2.0 MJ。
   这是规则量，算"每圈能回收多少"时不要给超过它的数字。
3. **原始存档里的包会重复且乱序**：同一 `frameIdentifier` 出现 2–3 次，帧号还会倒退上万次，
   而且同一 `sessionUID` 内帧号会重启（换了 run）。→ 去重用 `(sessionUID, frameIdentifier)`，
   **排序一律用 `sessionTime`**（实测同一 sessionUID 内它严格单调、零逆序）。
4. **累计量有 kJ 级抖动**（同圈内 MGU-K 会退 0.8 kJ、投放退 0.3 kJ）。
   → 判"新圈"要用阈值（`RESET_DROP_J = 100 kJ`），不能用"回落即新圈"（那样一份存档切出 7,316 个假圈）。

**两个还没定死的现象**（只记录，不当结论用）：

- 跨线时电池会被砍到**精确 2,000,000 J**，但不是每圈都砍（练习 2/8 次，巴西正赛那场 0/37 次）。
  触发条件未知，用户对这种"正赛不砍"的说法持保留意见（2026-12-10）。
- "回收 − 投放"与电量变化对不上（每圈差 2.6–4.6 MJ），因为电池满 4 MJ 后多余回收就地丢掉。
  → `net_j` 只在电池没满时有物理意思，**不能拿来当电量守恒校验**。
"""
import argparse
import bisect
import csv
import json
import struct

from rawread import iter_packets, pid_of

# ---------------------------------------------------------------- 常量

CAR_BYTES = 55                     # CarStatusData 单条字节数
HEADER_BYTES = 29
O_SESSION_TIME = 15                # 包头里的 sessionTime(float)
O_FRAME_ID = 19                    # 包头里的 frameIdentifier(uint32)
O_PLAYER_IDX = 27                  # 包头里的 playerCarIndex

O_ICE, O_MGUK, O_STORE = 29, 33, 37
O_MODE = 41
O_HVK, O_HVH, O_DEP = 42, 46, 50

CAPACITY_J = 4_000_000             # 电池容量（实测值，不是假设）
MGUK_LAP_CAP_J = 2_000_000         # MGU-K 每圈回收上限（规则量，实测顶格）
RESET_DROP_J = 100_000             # 判"新圈"的回落阈值；低于它的当抖动
LINE_SETTLED_J = 2_000_000         # 跨线被砍时的落点（实测精确到 2.000 MJ）
LINE_JUMP_J = 50_000               # 跨线判定：单帧掉这么多就算"砍了一刀"

ERS_MODE = {0: "无", 1: "中等", 2: "热圈", 3: "超车"}
SNAPSHOT_KEYS = ("store_j", "mode", "mguk_j", "mguh_j", "deployed_j")


# ---------------------------------------------------------------- 取数

def snapshot_from_raw(body, player_idx=None):
    """从一条完整的包 7 负载里取 ERS 快照。返回 (字段元组) 或 None。

    比走 parse_car_status 快得多，字段口径完全一致（同一个偏移表）。
    """
    if len(body) < HEADER_BYTES + CAR_BYTES:
        return None
    p = body[O_PLAYER_IDX] if player_idx is None else player_idx
    base = HEADER_BYTES + p * CAR_BYTES
    if base + CAR_BYTES > len(body):
        return None
    store = struct.unpack_from("<f", body, base + O_STORE)[0]
    mguk, mguh, dep = struct.unpack_from("<3f", body, base + O_HVK)
    return (store, body[base + O_MODE], mguk, mguh, dep)


def snapshot_from_parsed(car_status):
    """从 packets.parse_car_status() 的 dict 里取同一份快照（在线链路用这个）。"""
    if not car_status:
        return None
    return (car_status.get("ersStoreJoules") or 0.0,
            car_status.get("ersDeployModeId") or 0,
            car_status.get("ersHarvestedThisLapMgukJ") or 0.0,
            car_status.get("ersHarvestedThisLapMguhJ") or 0.0,
            car_status.get("ersDeployedThisLapJ") or 0.0)


def percent(store_j):
    """电量百分比。分母是实测容量 4 MJ，不是假设值。"""
    return round(max(0.0, min(100.0, store_j / CAPACITY_J * 100.0)), 1)


# ---------------------------------------------------------------- 记账

class Book:
    """按圈记账。喂 (frame_id, session_time, lap_num, snapshot)，出一份每圈表。

    不依赖"投放归零"或"圈号变化"判圈——那两个在滑行和车库时都会误判；
    只认 MGU-K 回收累计量的真实回落（带 100 kJ 阈值）。
    """

    def __init__(self):
        self.laps = []
        self.line_resets = []      # 跨线被砍的记录 {t, before_j, after_j}
        self._last_fid = -1
        self._last_t = None
        self._uid = None
        self._cur = None
        self._dup = 0
        self._out_of_order = 0
        self.frames = 0

    # -- 内部 ------------------------------------------------------
    def _open(self, t, lap, snap):
        self._cur = {"t0": t, "lap": lap, "store0": snap[0], "store_min": snap[0],
                     "mguk_j": 0.0, "mguh_j": 0.0, "deployed_j": 0.0,
                     "modes": {}, "frames": 0}

    def _accumulate(self, t, lap, snap):
        cur = self._cur
        store, mode, mguk, mguh, dep = snap
        cur["t1"] = t
        cur["lap_end"] = lap
        cur["store1"] = store
        cur["store_min"] = min(cur["store_min"], store)
        cur["mguk_j"] = max(cur["mguk_j"], mguk)
        cur["mguh_j"] = max(cur["mguh_j"], mguh)
        cur["deployed_j"] = max(cur["deployed_j"], dep)
        cur["modes"][mode] = cur["modes"].get(mode, 0) + 1
        cur["frames"] += 1

    def _close(self, t_before, store_before, dt=None):
        """收尾一段：算出净收支、跨线砍电、以及各项派生指标。

        dt = 上一帧到本帧的时间差。只有 dt 很小（同一口气）才可能是"跨线砍一刀"；
        dt 大说明中间丢了包，那点差值只是这段时间里正常用掉的电，不能算砍。
        """
        cur = self._cur
        if cur is None:
            return
        cur.setdefault("t1", cur["t0"])
        cur.setdefault("store1", cur["store0"])
        cur["duration_s"] = round(cur["t1"] - cur["t0"], 1)
        cur["net_j"] = cur["mguk_j"] + cur["mguh_j"] - cur["deployed_j"]
        cur["store_delta_j"] = cur["store1"] - cur["store0"]
        cur["closed_at_line"] = (store_before is not None and dt is not None and dt < 0.5)
        cur["line_jump_j"] = None
        if store_before is not None:
            cur["store_before_line_j"] = store_before
        if cur["closed_at_line"] and (store_before - cur["store0"]) >= LINE_JUMP_J:
            cur["line_jump_j"] = cur["store0"] - store_before
        cur["mguk_at_cap"] = cur["mguk_j"] >= MGUK_LAP_CAP_J * 0.99
        cur["main_mode"] = (ERS_MODE.get(max(cur["modes"], key=cur["modes"].get), "?")
                            if cur["modes"] else "?")
        self.laps.append(cur)
        self._cur = None

    # -- 对外 ------------------------------------------------------
    def feed(self, frame_id, t, lap, snap, uid=None):
        """喂一帧。返回 False 表示这帧被当重复/乱序丢掉了。

        uid = sessionUID。换了 session 就是"另一场"（重启/换赛段），
        必须先收尾再重开，否则两份 session 的 frameIdentifier 会撞在一起。
        """
        if snap is None:
            return False
        if uid is not None and self._uid is not None and uid != self._uid:
            self._close(None, None, None)        # 换场：安静收尾，不算跨线
            self._last_fid = -1
            # 🔴 2026-12-10：换场必须把时间轴也清掉。新 session 的 sessionTime 从 0 开始，
            #    不清就会全部被判成"时间不前进的重复包"，一整场数据被静默丢掉。
            self._last_t = None
        self._uid = uid
        # 排序以 sessionTime 为准（规则 3）：同一 sessionUID 内它严格单调，
        # 而 frameIdentifier 会重启。时间不前进的一律当重复包丢掉。
        if self._last_t is not None and t <= self._last_t:
            if t == self._last_t:
                self._dup += 1
            else:
                self._out_of_order += 1
            return False
        if self._last_t is not None and t < self._last_t - 2.0:
            self._close(None, None, None)       # 时间倒跳 = 换了 run
        self._last_t = t
        self._last_fid = frame_id
        self.frames += 1

        cur = self._cur
        if cur is not None and snap[2] < cur["mguk_j"] - RESET_DROP_J:
            # MGU-K 回收真回落 = 跨线（规则 4）
            prev_store = self._last_store
            dt = t - cur.get("t1", t)
            jump = prev_store - snap[0]
            self._close(t, prev_store, dt)
            if cur["closed_at_line"] and jump >= LINE_JUMP_J:
                self.line_resets.append({"t": round(t, 3), "before_j": round(prev_store),
                                         "after_j": round(snap[0]), "dt": round(dt, 2),
                                         "settled_at_2mj": abs(snap[0] - LINE_SETTLED_J) < 5000})
        if self._cur is None:
            self._open(t, lap, snap)
        self._accumulate(t, lap, snap)
        self._last_store = snap[0]
        return True

    def finish(self):
        self._close(None, None, None)
        return self.laps

    @property
    def stats(self):
        return {"frames": self.frames, "dup": self._dup, "out_of_order": self._out_of_order,
                "laps": len(self.laps), "line_resets": len(self.line_resets)}


# ---------------------------------------------------------------- 读存档

def read_raw(paths, keep_lap_num=True):
    """读 raw 存档（可传多份，按先后拼成一整场），返回 (Book, 圈号查表)。

    包按 frameIdentifier 去重排序；多份文件是同一场的分段时，帧号本来就连续。
    """
    from packets import parse_lap_data          # 延迟导入，--check 时不拖解析层

    if isinstance(paths, str):
        paths = [paths]
    snaps = {}          # key = (sessionUID, frameIdentifier)
    order = []          # session 出现顺序
    laps = {}
    total7 = 0
    for path in paths:
      for _t, body in iter_packets(path):
        pid = pid_of(body)
        if pid == 7:
            total7 += 1
            fidx = struct.unpack_from("<I", body, O_FRAME_ID)[0]
            uid = struct.unpack_from("<Q", body, 7)[0]
            key = (uid, fidx)
            snap = snapshot_from_raw(body)
            if snap is not None and key not in snaps:
                if uid not in order:
                    order.append(uid)
                snaps[key] = (struct.unpack_from("<f", body, O_SESSION_TIME)[0], snap)
        elif pid == 2 and keep_lap_num:
            lp = parse_lap_data(body, body[O_PLAYER_IDX])
            if lp:
                uid = struct.unpack_from("<Q", body, 7)[0]
                laps[(uid, struct.unpack_from("<I", body, O_FRAME_ID)[0])] = lp["currentLapNum"]

    book = Book()
    book.raw_packets = total7
    book.sessions = len(order)
    for uid in order:
        keys = sorted((k for k in snaps if k[0] == uid),
                      key=lambda k: (snaps[k][0], k[1]))     # 按 sessionTime 排，不是帧号
        lap_keys = sorted(k[1] for k in laps if k[0] == uid)
        for u, fidx in keys:
            t, snap = snaps[(u, fidx)]
            i = bisect.bisect_right(lap_keys, fidx) - 1
            book.feed(fidx, t, laps[(uid, lap_keys[i])] if i >= 0 else None, snap, uid=uid)
    return book, laps


def rows(book, min_frames=30, only_lap=None):
    """把 Book 里的段转成给人看的行（字典列表）。"""
    out = []
    for seg in book.laps:
        if seg["frames"] < min_frames:
            continue
        if only_lap is not None and seg.get("lap") != only_lap:
            continue
        out.append({
            "圈号": seg.get("lap"),
            "起点s": round(seg["t0"], 1),
            "终点s": round(seg.get("t1", seg["t0"]), 1),
            "时长s": seg["duration_s"],
            "帧": seg["frames"],
            "MGUK回收kJ": round(seg["mguk_j"] / 1000, 1),
            "MGUH回收kJ": round(seg["mguh_j"] / 1000, 1),
            "投放kJ": round(seg["deployed_j"] / 1000, 1),
            "净收支kJ": round(seg["net_j"] / 1000, 1),
            "电量起%": percent(seg["store0"]),
            "电量终%": percent(seg["store1"]),
            "电量最低%": percent(seg["store_min"]),
            "跨线砍kJ": (round(-seg["line_jump_j"] / 1000, 1)
                         if seg.get("line_jump_j") is not None else None),
            "主模式": seg["main_mode"],
            "MGUK顶格": seg["mguk_at_cap"],
        })
    return out


# ---------------------------------------------------------------- 自检

def self_check():
    """不碰存档、不碰网络的自检。改 packets.py / 本文件的偏移表之后必须跑。"""
    from packets import CAR_STATUS, parse_car_status

    ok = True
    print("1) 结构体：CAR_STATUS 单条 %d 字节（应为 %d）%s"
          % (CAR_STATUS.size, CAR_BYTES, "OK" if CAR_STATUS.size == CAR_BYTES else "×"))

    # 造一条合成包：每个 ERS 字段塞唯一值，再验证解出来的位置对
    body = bytearray(HEADER_BYTES + CAR_BYTES)
    struct.pack_into("<f", body, HEADER_BYTES + O_STORE, 3_141_592.0)
    body[HEADER_BYTES + O_MODE] = 3
    struct.pack_into("<f", body, HEADER_BYTES + O_HVK, 1_111_111.0)
    struct.pack_into("<f", body, HEADER_BYTES + O_HVH, 2_222_222.0)
    struct.pack_into("<f", body, HEADER_BYTES + O_DEP, 555_555.0)
    struct.pack_into("<f", body, HEADER_BYTES + O_ICE, 610_000.0)

    parsed = parse_car_status(bytes(body), 0)
    raw = snapshot_from_raw(bytes(body), 0)
    pd = snapshot_from_parsed(parsed)
    print("2) 合成帧回环：parse_car_status 与裸偏移读数%s"
          % ("一致" if raw == pd else "不一致 → 偏移表或解析层有一边错了"))
    print("   store=%.0f mode=%d mguk=%.0f mguh=%.0f dep=%.0f"
          % (raw[0], raw[1], raw[2], raw[3], raw[4]))
    ok &= (raw == pd)
    ok &= (raw[0] == 3_141_592.0 and raw[1] == 3 and raw[2] == 1_111_111.0
           and raw[3] == 2_222_222.0 and raw[4] == 555_555.0)
    ok &= (parsed["ersStorePercent"] == round(3_141_592.0 / CAPACITY_J * 100, 1))
    print("3) 百分比换算：%.1f%%（分母 %.0f J）" % (percent(raw[0]), CAPACITY_J))
    print("4) 规则常量：容量 %.1f MJ / MGU-K 上限 %.1f MJ / 判圈阈值 %d kJ"
          % (CAPACITY_J / 1e6, MGUK_LAP_CAP_J / 1e6, RESET_DROP_J // 1000))
    print("\n结论：%s" % ("全部通过" if ok else "有不通过项，先别用这些数"))
    return 0 if ok else 1


# ---------------------------------------------------------------- 命令行

def main():
    ap = argparse.ArgumentParser(description="ERS 口径与每圈能量账（唯一实现）")
    ap.add_argument("--raw", nargs="+", help="一份或多份 raw 存档（同一场的分段按顺序给）")
    ap.add_argument("--lap", type=int, default=None)
    ap.add_argument("--min-frames", type=int, default=30)
    ap.add_argument("--csv")
    ap.add_argument("--json")
    ap.add_argument("--check", action="store_true", help="只跑自检")
    a = ap.parse_args()

    if a.check or not a.raw:
        return self_check()

    book, _ = read_raw(a.raw)
    rows_ = rows(book, a.min_frames, a.lap)
    st = book.stats
    print("包 7：收到 %d 条，去重后 %d 帧（重复 %.0f%%，%d 个 session）→ %d 段，跨线砍电 %d 次"
          % (getattr(book, "raw_packets", st["frames"]), st["frames"],
             100.0 * max(0, getattr(book, "raw_packets", st["frames"]) - st["frames"])
             / max(1, getattr(book, "raw_packets", st["frames"])),
             getattr(book, "sessions", 1), st["laps"], st["line_resets"]))
    if book.line_resets:
        print("跨线砍电明细：")
        for r in book.line_resets:
            print("  t=%s  %.3f MJ → %.3f MJ（%s）"
                  % (r["t"], r["before_j"] / 1e6, r["after_j"] / 1e6,
                     "精确落到 2.000 MJ" if r["settled_at_2mj"] else "落点不是 2 MJ"))
    if not rows_:
        print("没有符合条件的段（调小 --min-frames 或去掉 --lap）")
        return 0

    head = ("圈", "起点s", "时长", "MGUK", "MGUH", "投放", "净", "电起%", "电终%",
            "电最低%", "砍电kJ", "主模式")
    print("\n%-4s %-8s %-6s %-7s %-7s %-6s %-7s %-6s %-6s %-7s %-7s %s" % head)
    print("-" * 100)
    for r in rows_:
        print("%-4s %-8.1f %-6.1f %-7.0f %-7.0f %-6.0f %-7.0f %-6.1f %-6.1f %-7.1f %-7s %s"
              % (r["圈号"], r["起点s"], r["时长s"], r["MGUK回收kJ"], r["MGUH回收kJ"],
                 r["投放kJ"], r["净收支kJ"], r["电量起%"], r["电量终%"], r["电量最低%"],
                 "—" if r["跨线砍kJ"] is None else r["跨线砍kJ"], r["主模式"]))

    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows_[0]))
            w.writeheader()
            w.writerows(rows_)
        print("\n已写出 %s" % a.csv)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"stats": st, "line_resets": book.line_resets, "laps": rows_},
                      f, ensure_ascii=False, indent=1)
        print("已写出 %s" % a.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
