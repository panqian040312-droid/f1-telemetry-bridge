# -*- coding: utf-8 -*-
"""
车库：把每次跑的圈次按赛道永久存下来，方便以后对比进步

为什么要它：
    trace/*.jsonl 是逐帧原始数据，几十 MB，只适合当场分析。
    /laps 只存在内存里，桥一重启就没了。
    这里用一个 SQLite 数据库（Python 自带，不用装东西）长期保存每圈的
    圈速、分段、配方、胎龄、磨损、油量 —— 下个赛季重跑同一条赛道，
    直接就能和这次的成绩比。

用法：
    python garage.py                 列出库里所有赛道
    python garage.py 16              看赛道 16（Interlagos）的全部场次
    python garage.py --import        把 laps_*.json 里的历史存档导进来
    python garage.py --db 别的.db     换一个库文件
"""

import argparse
import glob
import json
import os
import sqlite3
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = os.path.join(HERE, "garage.db")

# F1 25 的赛道编号（0 起）。只列常见的，没收录的显示编号。
TRACKS = {
    0: "墨尔本", 1: "保罗·里卡尔", 2: "上海", 3: "巴林", 4: "巴塞罗那",
    5: "摩纳哥", 6: "蒙特利尔", 7: "银石", 8: "霍根海姆", 9: "匈牙利",
    10: "斯帕", 11: "蒙扎", 12: "新加坡", 13: "铃鹿", 14: "亚斯码头",
    15: "奥斯汀", 16: "英特拉格斯", 17: "红牛环", 18: "墨西哥城", 19: "巴库",
    20: "巴林短道", 21: "银石短道", 22: "奥斯汀短道", 23: "铃鹿短道",
    24: "河内", 25: "赞德沃特", 26: "伊莫拉", 27: "吉达", 28: "迈阿密",
    29: "拉斯维加斯", 30: "卢赛尔", 31: "马德里",
}


def track_name(tid):
    if tid is None:
        return "未知"
    return TRACKS.get(tid, "赛道%d" % tid)


def fmt(ms):
    if not ms:
        return "--"
    return "%d:%06.3f" % (ms // 60000, (ms % 60000) / 1000.0)


class Garage:
    def __init__(self, path=DEFAULT_DB):
        self.path = path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        # 🔴 2026-11-05（改进表 P0-3）：WAL 默认每 1000 页才自动 checkpoint，
        #    而一场比赛每圈都 commit，中途被 taskkill /F 时 -wal 会一直涨。
        #    实测没关过的库：garage.db-wal 630,392 B vs 主库 40,960 B —— 
        #    这时候去备份/拷贝那个 .db，等于拿到一份没有最近数据的库。
        #    64 页（每页 4 KB ≈ 256 KB）压住上限，强杀也只丢这 256 KB。
        self.db.execute("PRAGMA wal_autocheckpoint=64")
        self._create()
        self.uid = None
        self.sid = None

    def close(self):
        """正常退出时收尾：先把 WAL 并回主库，再关连接。

        光靠 close() 不够 —— 强杀走不到这里，所以上面那个 autocheckpoint 才是主要防线；
        这里补的是 Ctrl+C / 托盘退出这种能收尾的路径，让库文件当场就是完整的。
        """
        try:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass

    def _create(self):
        with self.db:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              uid INTEGER UNIQUE,
              track_id INTEGER,
              track_name TEXT,
              session_type TEXT,
              session_length TEXT,
              weather TEXT,
              track_temp REAL,
              air_temp REAL,
              started_at TEXT,
              game_time REAL
            );
            CREATE TABLE IF NOT EXISTS laps(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              session_id INTEGER NOT NULL,
              lap INTEGER,
              lap_ms INTEGER,
              s1_ms INTEGER, s2_ms INTEGER, s3_ms INTEGER,
              invalid INTEGER,
              compound TEXT,
              tyre_age INTEGER,
              fuel_kg REAL,
              fuel_used REAL,
              wear_rl REAL, wear_rr REAL, wear_fl REAL, wear_fr REAL,
              pit_status TEXT,
              recorded_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_lap_sess ON laps(session_id);
            """)
            # 老库补列：名次 2026-10-19 之前没存过，赛后查不到每圈跑到第几
            cols = [r[1] for r in self.db.execute("PRAGMA table_info(laps)")]
            if "position" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN position INTEGER")
            if "yellow" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN yellow INTEGER")
            if "ers_at_line" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN ers_at_line REAL")
            if "ers_mj" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN ers_mj REAL")
            if "gap_ahead" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN gap_ahead INTEGER")
            if "gap_leader" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN gap_leader INTEGER")
            if "gap_behind" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN gap_behind INTEGER")
            # 干湿标签：赛后要把干地圈和雨胎圈分开统计，全靠这三列
            if "weather_id" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN weather_id INTEGER")
            if "track_temp" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN track_temp REAL")
            if "slip_p95" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN slip_p95 REAL")
            # 进站计时：攒够几次就能定下这条赛道的 T_pit（进站损失）
            if "pit_lane_ms" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN pit_lane_ms INTEGER")
            if "pit_stop_ms" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN pit_stop_ms INTEGER")
            # 爆胎前兆：胎体损伤 / 起泡（原来只存了磨损百分比）
            # 事件表：罚时、红旗、安全车这些是"什么时候发生了什么"，
            # 塞进 laps 会破坏"一圈一行"的结构，所以单独一张表。
            self.db.execute("""
            CREATE TABLE IF NOT EXISTS events(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              session_id INTEGER,
              lap INTEGER,
              kind TEXT,
              detail TEXT,
              recorded_at REAL
            )""")
            if "tyre_damage" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN tyre_damage INTEGER")
            if "blister" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN blister INTEGER")
            # 车损：包 10 一共解了 18 个损伤字段，以前一个都没存。
            # 按"影响什么"归成三列：翼片（下压力）、地板（底部气流）、引擎（性能衰减）。
            if "wing_dmg" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN wing_dmg INTEGER")
            if "floor_dmg" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN floor_dmg INTEGER")
            if "engine_dmg" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN engine_dmg INTEGER")
            # 胎面均温：判"赛道在变湿"的关键量（雨来了胎温往下掉，干地磨到后期往上走）
            if "tread_temp" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN tread_temp REAL")
            # 摩擦利用率 95 分位：抓地力的直接度量（干地约 1.8–1.9，全湿约 1.3–1.4）
            if "mu_p95" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN mu_p95 REAL")
            # 横向 G 95 分位：含下压力，和 mu_p95 一起看才能分清"滑了"还是"慢了"
            if "latg_p95" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN latg_p95 REAL")
            # 前/后轴摩擦利用率：判推头还是甩尾（前先到顶=推头，后先到顶=甩尾）
            if "mu_f_p95" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN mu_f_p95 REAL")
            if "mu_r_p95" not in cols:
                self.db.execute("ALTER TABLE laps ADD COLUMN mu_r_p95 REAL")

    def add_event(self, kind, detail, lap=None, meta=None):
        """记一条事件（罚时、红旗、安全车…）。返回是否写成功。"""
        try:
            self.note_session(meta or {})
            import json as _json
            with self.lock:      # 和 add_lap 共用同一条连接（check_same_thread=False），必须串行
                self.db.execute(
                    "INSERT INTO events(session_id,lap,kind,detail,recorded_at)"
                    " VALUES(?,?,?,?,?)",
                    (self.sid, lap, kind, _json.dumps(detail, ensure_ascii=False),
                     __import__("time").time()))
                self.db.commit()
            return True
        except Exception as e:
            print("[车库] 事件写入失败：%s: %s" % (type(e).__name__, e))
            return False

    # ---------------- 写入 ----------------
    def note_session(self, meta):
        """meta 来自桥的场次包。sessionUID 变了就新开一场。"""
        uid = meta.get("sessionUID")
        if uid is None:
            return
        # 游戏的 sessionUID 是 uint64，SQLite 的 INTEGER 是有符号 64 位，装不下会报
        # "Python int too large to convert to SQLite INTEGER"。压成 63 位再用。
        uid = int(uid) & 0x7FFFFFFFFFFFFFFF
        with self.lock:
            if uid == self.uid:
                return
            row = self.db.execute("SELECT id, track_id FROM sessions WHERE uid=?", (uid,)).fetchone()
            if row:
                self.sid = row[0]
                # 场次包来得晚时，先把赛道等信息补上
                if row[1] is None and meta.get("trackId") is not None:
                    self.db.execute(
                        "UPDATE sessions SET track_id=?,track_name=?,session_type=?,session_length=?,"
                        "weather=?,track_temp=?,air_temp=? WHERE id=?",
                        (meta.get("trackId"), track_name(meta.get("trackId")),
                         meta.get("sessionType"), meta.get("sessionLength"), meta.get("weather"),
                         meta.get("trackTemperatureC"), meta.get("airTemperatureC"), self.sid))
            else:
                cur = self.db.execute(
                    "INSERT INTO sessions(uid,track_id,track_name,session_type,session_length,"
                    "weather,track_temp,air_temp,started_at,game_time) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (uid, meta.get("trackId"), track_name(meta.get("trackId")),
                     meta.get("sessionType"), meta.get("sessionLength"), meta.get("weather"),
                     meta.get("trackTemperatureC"), meta.get("airTemperatureC"),
                     meta.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
                     meta.get("sessionTime")))
                self.sid = cur.lastrowid
            self.db.commit()
            self.uid = uid

    def add_lap(self, lap, meta):
        self.note_session(meta or {})
        if self.sid is None:
            return
        w = lap.get("tyresWearPercent") or [None] * 4
        with self.lock:
            # 同一场同一圈只留一条：回退重跑会反复写同一圈，历史上一场 12 圈
            # 写了 16 行。这里改成"有就改写、没有才新增"，库里留最终结果。
            row = self.db.execute(
                "SELECT id FROM laps WHERE session_id=? AND lap=? ORDER BY id DESC LIMIT 1",
                (self.sid, lap.get("lap"))).fetchone()
            vals = (lap.get("lapTimeMs"),
                    lap.get("sector1Ms"), lap.get("sector2Ms"), lap.get("sector3Ms"),
                    1 if lap.get("invalid") else 0, lap.get("compound"), lap.get("tyreAgeLaps"),
                    lap.get("fuelInTankKg"), lap.get("fuelUsedKg"),
                    w[0] if len(w) > 0 else None, w[1] if len(w) > 1 else None,
                    w[2] if len(w) > 2 else None, w[3] if len(w) > 3 else None,
                    lap.get("pitStatus"), lap.get("position"),
                    1 if lap.get("yellow") else 0,
                    lap.get("ersAtLinePercent"), lap.get("ersDeployedLapMJ"),
                    lap.get("gapAheadMs"), lap.get("gapLeaderMs"),
                    lap.get("gapBehindMs"),
                    lap.get("weatherId"), lap.get("trackTempC"), lap.get("slipP95"),
                    lap.get("pitLaneMs"), lap.get("pitStopMs"),
                    lap.get("tyreDamageMax"), lap.get("blisterMax"),
                    lap.get("wingDamage"), lap.get("floorDamage"), lap.get("engineDamage"),
                    lap.get("treadTempC"), lap.get("muPeak"), lap.get("latGPeak"),
                    lap.get("muFrontPeak"), lap.get("muRearPeak"),
                    lap.get("recordedAt"))
            if row:
                self.db.execute(
                    "UPDATE laps SET lap_ms=?,s1_ms=?,s2_ms=?,s3_ms=?,invalid=?,compound=?,"
                    "tyre_age=?,fuel_kg=?,fuel_used=?,wear_rl=?,wear_rr=?,wear_fl=?,wear_fr=?,"
                    "pit_status=?,position=?,yellow=?,ers_at_line=?,ers_mj=?,"
                    "gap_ahead=?,gap_leader=?,gap_behind=?,"
                    "weather_id=?,track_temp=?,slip_p95=?,pit_lane_ms=?,pit_stop_ms=?,"
                    "tyre_damage=?,blister=?,wing_dmg=?,floor_dmg=?,engine_dmg=?,tread_temp=?,mu_p95=?,latg_p95=?,mu_f_p95=?,mu_r_p95=?,recorded_at=?"
                    " WHERE id=?", vals + (row[0],))
            else:
                self.db.execute(
                    "INSERT INTO laps(session_id,lap,lap_ms,s1_ms,s2_ms,s3_ms,invalid,compound,"
                    "tyre_age,fuel_kg,fuel_used,wear_rl,wear_rr,wear_fl,wear_fr,pit_status,"
                    "position,yellow,ers_at_line,ers_mj,gap_ahead,gap_leader,gap_behind,"
                    "weather_id,track_temp,slip_p95,pit_lane_ms,pit_stop_ms,"
                    "tyre_damage,blister,wing_dmg,floor_dmg,engine_dmg,tread_temp,mu_p95,latg_p95,mu_f_p95,mu_r_p95,recorded_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.sid, lap.get("lap")) + vals)
            self.db.commit()

    def import_json(self, path, track_id=None, session_type="导入"):
        laps = json.load(open(path, encoding="utf-8"))
        if not laps:
            return 0
        uid = abs(hash(os.path.basename(path))) % (10 ** 15)
        # 用圈记录里的真实时间戳当开跑时间，而不是"导入这一刻"
        stamps = [l.get("recordedAt") for l in laps if l.get("recordedAt")]
        started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(min(stamps))) if stamps else None
        self.uid = None
        self.note_session({"sessionUID": uid, "trackId": track_id, "sessionType": session_type,
                           "sessionLength": "?", "weather": "?",
                           "trackTemperatureC": None, "airTemperatureC": None,
                           "started_at": started})
        n = 0
        for l in laps:
            self.add_lap(l, {"sessionUID": uid})
            n += 1
        return n


# ---------------- 报表 ----------------
def list_tracks(g):
    rows = g.db.execute("""
        SELECT s.track_id, s.track_name, COUNT(DISTINCT s.id), COUNT(l.id),
               MIN(CASE WHEN l.invalid=0 THEN l.lap_ms END), MAX(s.started_at)
        FROM sessions s LEFT JOIN laps l ON l.session_id=s.id
        GROUP BY s.track_id ORDER BY s.track_id""").fetchall()
    if not rows:
        print("库里还没有数据。跑几圈会自动进来。")
        return
    print("  %-5s %-14s %-6s %-6s %-11s %s" % ("编号", "赛道", "场次", "圈数", "最快圈", "最近一次"))
    print("  " + "-" * 62)
    for tid, name, ns, nl, best, last in rows:
        print("  %-5s %-14s %-6d %-6d %-11s %s" % (tid, name, ns, nl, fmt(best), last or "-"))


def track_report(g, tid):
    name = track_name(tid)
    rows = g.db.execute("""
        SELECT s.id, s.started_at, s.session_type, s.session_length, s.weather,
               s.track_temp, COUNT(l.id),
               MIN(CASE WHEN l.invalid=0 THEN l.lap_ms END)
        FROM sessions s LEFT JOIN laps l ON l.session_id=s.id
        WHERE s.track_id=? GROUP BY s.id ORDER BY s.started_at""", (tid,)).fetchall()
    if not rows:
        print("赛道 %s（%s）还没有记录。" % (tid, name))
        return
    print("=" * 78)
    print("  %s（编号 %s）—— 共 %d 场" % (name, tid, len(rows)))
    print("=" * 78)
    print("  %-19s %-8s %-9s %-7s %-4s %-6s %s"
          % ("时间", "类型", "长度", "天气", "圈数", "赛道温", "最快圈"))
    print("  " + "-" * 74)
    for sid, at, st, sl, we, tt, n, best in rows:
        print("  %-19s %-8s %-9s %-7s %-4d %-6s %s"
              % (at or "-", st or "-", sl or "-", we or "-", n or 0,
                 ("%s°C" % tt) if tt is not None else "-", fmt(best)))

    # 按配方看最快圈 —— 这是跨赛季比进步最直接的口径
    print("\n  各配方最快圈（只统计有效圈）：")
    comp = g.db.execute("""
        SELECT l.compound, MIN(l.lap_ms), COUNT(l.id), MIN(l.tyre_age)
        FROM laps l JOIN sessions s ON s.id=l.session_id
        WHERE s.track_id=? AND l.invalid=0 AND l.lap_ms>0 AND l.compound IS NOT NULL
        GROUP BY l.compound ORDER BY l.compound""", (tid,)).fetchall()
    if comp:
        print("    %-6s %-11s %s" % ("配方", "最快圈", "有效圈数"))
        for c, best, n, age in comp:
            print("    %-6s %-11s %d" % (c, fmt(best), n))

    # 跨场次对比：同一配方的每场最快圈
    print("\n  同一配方、不同场次的最快圈（看进步）：")
    rows2 = g.db.execute("""
        SELECT s.started_at, l.compound, MIN(l.lap_ms)
        FROM laps l JOIN sessions s ON s.id=l.session_id
        WHERE s.track_id=? AND l.invalid=0 AND l.lap_ms>0
        GROUP BY s.id, l.compound ORDER BY l.compound, s.started_at""", (tid,)).fetchall()
    cur = None
    for at, c, best in rows2:
        if c != cur:
            print("    %s：" % c); cur = c
        print("      %-19s %s" % (at or "-", fmt(best)))


def main():
    ap = argparse.ArgumentParser(description="车库：按赛道长期保存每圈数据")
    ap.add_argument("track", nargs="?", type=int, help="赛道编号，如 16")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--import", dest="do_import", action="store_true",
                    help="把 laps_*.json 历史存档导入（默认按 Interlagos/16 记）")
    ap.add_argument("--import-track", type=int, default=16, help="导入时算作哪条赛道")
    args = ap.parse_args()

    g = Garage(args.db)
    if args.do_import:
        files = sorted(glob.glob(os.path.join(HERE, "laps_*.json")))
        if not files:
            print("没有找到 laps_*.json")
            return 1
        for f in files:
            n = g.import_json(f, track_id=args.import_track, session_type="历史导入")
            print("  导入 %s → %d 圈" % (os.path.basename(f), n))
        print("完成。库文件：%s" % args.db)
        return 0
    if args.track is not None:
        track_report(g, args.track)
    else:
        list_tracks(g)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(1)
