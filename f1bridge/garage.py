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
# 赛道 ID 表 —— 只认官方规格（F1 25 UDP spec p.26「Track IDs」）。
# 🔴 2026-12-09 修正：原来的表从 18 号起整体错位，31 被写成「马德里」，
#    实际官方 31 = Las Vegas 拉斯维加斯；表里还多出官方没有的
#    「保罗·里卡尔 / 霍根海姆 / 巴林短道 / 银石短道 / 奥斯汀短道 /
#    铃鹿短道 / 河内」，以及少不存在的马德里。用户当场指出「我明明在
#    拉斯维加斯」，就是这张表读错导致的。
# 注意官方 ID 不连续（1/8/18/21-25/28/33-38 空着），不要按顺序补。
TRACKS = {
    0: "墨尔本",
    2: "上海",
    3: "巴林",
    4: "加泰罗尼亚",
    5: "摩纳哥",
    6: "蒙特利尔",
    7: "银石",
    9: "匈牙利",
    10: "斯帕",
    11: "蒙扎",
    12: "新加坡",
    13: "铃鹿",
    14: "阿布扎比",
    15: "奥斯汀",
    16: "英特拉格斯",
    17: "红牛环",
    19: "墨西哥城",
    20: "巴库",
    26: "赞德福特",
    27: "伊莫拉",
    29: "吉达",
    30: "迈阿密",
    31: "拉斯维加斯",
    32: "卢赛尔",
    39: "银石（反向）",
    40: "红牛环（反向）",
    41: "赞德福特（反向）",
}


def track_name(tid):
    if tid is None:
        return "未知"
    return TRACKS.get(tid, "赛道%d" % tid)


def fmt(ms):
    if not ms:
        return "--"
    return "%d:%06.3f" % (ms // 60000, (ms % 60000) / 1000.0)


# ---------------------------------------------------------------- 表结构版本
#
# 🔴 2026-11-06（改进表 P2-6）：以前是几十行 `if "x" not in cols: ALTER`，
#    没有版本号，也没法回答"这个库是哪一版"。加列本身幂等（列在就跳过），
#    但**改数据**类的升级（回填字段、换算单位）重跑一次就出错，所以要有编号。
#
# 规矩：
#   · 加一列 / 加一张表 → 写进 _COLUMNS，同时把 SCHEMA_VERSION +1
#   · 要改已有数据 → 写进 _MIGRATIONS，带编号，只跑一次
SCHEMA_VERSION = 3

# 建库之后可能缺的列。新库靠 CREATE TABLE 就有，老库靠这里的 ALTER 补齐。
# (表, 列, 类型, 为什么加)
_COLUMNS = [
    ("laps", "position", "INTEGER", "名次（2026-10-19 前没存过）"),
    ("laps", "yellow", "INTEGER", "黄旗"),
    ("laps", "ers_at_line", "REAL", "过线时的电量"),
    ("laps", "ers_mj", "REAL", "本圈用的电量（MJ）"),
    ("laps", "gap_ahead", "INTEGER", "与前车差（毫秒）"),
    ("laps", "gap_leader", "INTEGER", "与领跑者差"),
    ("laps", "gap_behind", "INTEGER", "与后车差"),
    ("laps", "weather_id", "INTEGER", "干湿标签：赛后要把干地圈和雨胎圈分开统计"),
    ("laps", "track_temp", "REAL", "赛道温度"),
    ("laps", "slip_p95", "REAL", "滑移率 95 分位"),
    ("laps", "pit_lane_ms", "INTEGER", "维修区通道用时（算进站损失要用）"),
    ("laps", "pit_stop_ms", "INTEGER", "停车用时"),
    ("laps", "tyre_damage", "INTEGER", "胎体损伤"),
    ("laps", "blister", "INTEGER", "起泡"),
    ("laps", "wing_dmg", "INTEGER", "翼片损伤（影响下压力）"),
    ("laps", "floor_dmg", "INTEGER", "地板损伤（影响底部气流）"),
    ("laps", "engine_dmg", "INTEGER", "引擎损伤（影响功率）"),
    ("laps", "tread_temp", "REAL", "胎面均温（判赛道变湿的关键量）"),
    ("laps", "mu_p95", "REAL", "摩擦利用率 95 分位（干地约 1.8–1.9，全湿约 1.3–1.4）"),
    ("laps", "latg_p95", "REAL", "横向 G 95 分位（含下压力）"),
    ("laps", "mu_f_p95", "REAL", "前轴摩擦利用率（先到顶 = 推头）"),
    ("laps", "mu_r_p95", "REAL", "后轴摩擦利用率（先到顶 = 甩尾）"),
    ("laps", "valid", "INTEGER", "当前版本是否有效（Flashback 撤销后置 0，P0-2）"),
    ("laps", "revision", "INTEGER", "同圈重跑的版本号，从 1 开始"),
    ("laps", "supersedes_id", "INTEGER", "被本次版本取代的旧版本（lap_revisions.id）"),
    ("sessions", "packet_format", "INTEGER", "UDP packetFormat —— 格式变了能查出来"),
    ("sessions", "game_year", "INTEGER", "gameYear"),
]

# 编号迁移：只用于**改数据**的升级。纯加列走 _COLUMNS 就够，别往这里塞。
# (版本号, 说明, [SQL...])
_MIGRATIONS = [
]


def _sig_equal(a, b):
    """比较两行内容是否"同一个版本"。

    两个坑：
      · SQLite 取回的 REAL 是二进制近似值（1.95 读出来是 1.9499999…）；
      · `compound` 列是 TEXT，写进去的 16 读回来是 '16'。
    所以先试着按数值比（1e-3 容差），比不了才按字符串比。
    否则每次重投都会被判成"新版本"，revision 一路涨。
    """
    for x, y in zip(a, b):
        if x is None or y is None:
            if x is not y:
                return False
            continue
        try:
            if abs(float(x) - float(y)) <= 1e-3:
                continue
        except (TypeError, ValueError):
            pass
        if str(x) != str(y):
            return False
    return True


def _compound_text(v):
    """圈记录的 `compound` 落库前统一成文本。

    2026-12-12：`lapctx` 的 `compound` 从"视觉 id"改成"实际配方 id"（16/17/18），
    如果原样写进 TEXT 列就是字符串 '18' —— 能和旧库的 'C3' 混着读，但人看不懂、
    赛后报告会印出 "18"。这里只做一件事：**整数 → 规范名**（18 → "C3"）。
    字符串原样保留（旧库的 'C3'、'软'），不做推测性转换。
    """
    if v is None or isinstance(v, str):
        return v
    if isinstance(v, int) and not isinstance(v, bool):
        try:
            import tyre_labels
            name = tyre_labels.actual_name(v)
        except Exception:                     # noqa: BLE001
            name = None
        return name or str(v)
    return str(v)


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
        self.stats = {"success": 0, "failed": 0, "idempotent": 0, "invalidated": 0,
                      "lastCommitAt": None, "lastError": None}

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
            # 事件表先建（和补列无关，但要在 laps 补列之后、add_event 之前存在）
            self.db.execute("""
            CREATE TABLE IF NOT EXISTS events(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              session_id INTEGER,
              lap INTEGER,
              kind TEXT,
              detail TEXT,
              recorded_at REAL
            )""")
            # 轮胎实测拟合（第 2 版）。为什么要有这张表：
            # 以前退化率只是我在会话里从 raw 算一遍、抄进中文笔记，脚本是临时的、
            # 笔记人读不了机器查不了 —— 同一个问题每次都要重扫几个 GB 的 raw 重算。
            # 现在算一次就落这里，下次直接查：(赛道, 配方) → 每圈磨损 / 掉速。
            self.db.execute("""
            CREATE TABLE IF NOT EXISTS stint_fits(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              track_id INTEGER,
              track_name TEXT,
              compound TEXT,                 -- soft_C5 / medium_C4 / hard_C3 / inter / wet
              compound_cn TEXT,              -- 红 / 黄 / 白
              wear_rear_pct_per_lap REAL,    -- 后轴（RL、RR 取大）每圈磨损百分比
              wear_front_pct_per_lap REAL,
              degr_s_per_lap REAL,           -- 圈速线性斜率（秒/圈）
              deg_r2 REAL,                   -- 拟合优度，<0.7 说明这组有干扰
              laps_used INTEGER,             -- 参与拟合的圈数
              tyre_age_min INTEGER, tyre_age_max INTEGER,
              fuel_kg_min REAL, fuel_kg_max REAL,
              track_temp REAL,
              session_length TEXT,           -- 25% / 50% / 100%，圈数不同但胎耗率不变
              source_raw TEXT,               -- 从哪份 raw 算出来的（可追溯）
              computed_at TEXT,
              note TEXT,
              UNIQUE(track_id, compound, source_raw)
            )""")
            # 被 Flashback 取代的旧圈版本。laps 只保留每场每圈的当前版本，
            # 历史版本全在这里 —— 倒带重跑后仍能回答"重跑前那圈跑成什么样"。
            self.db.execute("""
            CREATE TABLE IF NOT EXISTS lap_revisions(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              session_id INTEGER,
              lap INTEGER,
              revision_of INTEGER,          -- 被归档时的版本号
              reason TEXT,                  -- superseded / flashback / migration-dup
              archived_at REAL,
              source_id INTEGER,            -- 归档前 laps.id
              lap_ms INTEGER,
              s1_ms INTEGER, s2_ms INTEGER, s3_ms INTEGER,
              invalid INTEGER, compound TEXT, tyre_age INTEGER,
              fuel_kg REAL, fuel_used REAL,
              wear_rl REAL, wear_rr REAL, wear_fl REAL, wear_fr REAL,
              pit_status TEXT, position INTEGER, yellow INTEGER,
              ers_at_line REAL, ers_mj REAL,
              gap_ahead INTEGER, gap_leader INTEGER, gap_behind INTEGER,
              weather_id INTEGER, track_temp REAL, slip_p95 REAL,
              pit_lane_ms INTEGER, pit_stop_ms INTEGER,
              tyre_damage INTEGER, blister INTEGER, wing_dmg INTEGER,
              floor_dmg INTEGER, engine_dmg INTEGER, tread_temp REAL,
              mu_p95 REAL, latg_p95 REAL, mu_f_p95 REAL, mu_r_p95 REAL,
              recorded_at REAL
            )""")
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_rev_sess ON lap_revisions(session_id, lap)")
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_fit_track ON stint_fits(track_id, compound)")
            self._migrate()

    def _backfill_lap_versions(self):
        """给迁移前就存在的圈补 valid/revision。

        为什么必须补：ALTER TABLE 只能加列、默认值是 NULL。迁移后老圈的 valid 是 NULL，
        而 /laps 与对账都按 `valid=1` 过滤 —— 结果就是"历史全都不见了"。
        2026-12-11 实机迁移时踩到：166 行全部 valid=NULL。
        """
        try:
            cur = self.db.execute(
                "UPDATE laps SET valid=1 WHERE valid IS NULL")
            n1 = cur.rowcount or 0
            cur = self.db.execute(
                "UPDATE laps SET revision=1 WHERE revision IS NULL")
            n2 = cur.rowcount or 0
            if n1 or n2:
                self.db.commit()
                print("[车库] 回填老圈版本：valid %d 行、revision %d 行" % (n1, n2))
        except Exception as e:
            print("[车库] 回填老圈版本失败：%s" % str(e)[:120])

    def _ensure_lap_unique(self):
        """给 laps 建 UNIQUE(session_id, lap)，建之前先把历史重复搬走。

        为什么不能直接 CREATE UNIQUE INDEX：老库里一场 12 圈写过 16 行的记录是真
        存在的（2026-10-19 倒带事故）。直接建索引会报错、启动失败。
        策略：同 (session_id, lap) 只留 id 最大的一行（最后写入的那次），
        其余抄进 lap_revisions（reason='migration-dup'）后删除。
        """
        has = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='uq_lap_sess'").fetchone()
        if has:
            return
        dups = self.db.execute(
            "SELECT session_id, lap, COUNT(*) c FROM laps GROUP BY session_id, lap "
            "HAVING c > 1").fetchall()
        moved = 0
        for sid, lap, _c in dups:
            ids = [r[0] for r in self.db.execute(
                "SELECT id FROM laps WHERE session_id=? AND lap=? ORDER BY id", (sid, lap))]
            for old_id in ids[:-1]:
                try:
                    self.db.execute(
                        "INSERT INTO lap_revisions(session_id,lap,revision_of,reason,"
                        "archived_at,source_id,lap_ms,s1_ms,s2_ms,s3_ms,invalid,compound,"
                        "tyre_age,fuel_kg,fuel_used,wear_rl,wear_rr,wear_fl,wear_fr,"
                        "pit_status,position,yellow,ers_at_line,ers_mj,gap_ahead,gap_leader,"
                        "gap_behind,weather_id,track_temp,slip_p95,pit_lane_ms,pit_stop_ms,"
                        "tyre_damage,blister,wing_dmg,floor_dmg,engine_dmg,tread_temp,"
                        "mu_p95,latg_p95,mu_f_p95,mu_r_p95,recorded_at) "
                        "SELECT session_id,lap,revision,'migration-dup',?,id,lap_ms,s1_ms,"
                        "s2_ms,s3_ms,invalid,compound,tyre_age,fuel_kg,fuel_used,wear_rl,"
                        "wear_rr,wear_fl,wear_fr,pit_status,position,yellow,ers_at_line,"
                        "ers_mj,gap_ahead,gap_leader,gap_behind,weather_id,track_temp,"
                        "slip_p95,pit_lane_ms,pit_stop_ms,tyre_damage,blister,wing_dmg,"
                        "floor_dmg,engine_dmg,tread_temp,mu_p95,latg_p95,mu_f_p95,"
                        "mu_r_p95,recorded_at FROM laps WHERE id=?",
                        (time.time(), old_id))
                    self.db.execute("DELETE FROM laps WHERE id=?", (old_id,))
                    moved += 1
                except Exception:
                    pass
        self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_lap_sess ON laps(session_id, lap)")
        self.db.commit()
        if moved:
            print("[车库] 唯一索引前搬走 %d 条重复圈（去 lap_revisions）" % moved)

    def _migrate(self):
        """补齐缺的列，跑一遍编号迁移，把版本号写进 user_version。

        · 加列是幂等的：列已存在就跳过，所以老库、新库走同一段代码
        · 编号迁移只跑一次（靠 user_version 记已到哪一版）
        · 版本号只升不降：拿旧版代码开新库时不会被"降级"
        """
        cache = {}
        added = []
        for table, name, typ, _why in _COLUMNS:
            if table not in cache:
                cache[table] = [r[1] for r in
                                self.db.execute("PRAGMA table_info(%s)" % table)]
            if name in cache[table]:
                continue
            self.db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, typ))
            cache[table].append(name)
            added.append("%s.%s" % (table, name))

        ver = self.db.execute("PRAGMA user_version").fetchone()[0]
        for num, why, sqls in _MIGRATIONS:
            if ver >= num:
                continue
            for sql in sqls:
                self.db.execute(sql)
            self.db.execute("PRAGMA user_version=%d" % num)   # PRAGMA 不能参数化
            ver = num
            print("[车库] 迁移到第 %d 版：%s" % (num, why))

        if ver < SCHEMA_VERSION:
            self.db.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
        self._ensure_lap_unique()
        self._backfill_lap_versions()
        if added:
            print("[车库] 补齐 %d 列：%s" % (len(added), ", ".join(added[:6])
                                            + (" …" if len(added) > 6 else "")))
        return added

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
                # packet_format / game_year 以前拿到了却没入库（改进表 P2-6/未解），
                # 记下来才能在出问题时回答"这份数据是哪个包格式录的"
                cur = self.db.execute(
                    "INSERT INTO sessions(uid,track_id,track_name,session_type,session_length,"
                    "weather,track_temp,air_temp,started_at,game_time,"
                    "packet_format,game_year) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid, meta.get("trackId"), track_name(meta.get("trackId")),
                     meta.get("sessionType"), meta.get("sessionLength"), meta.get("weather"),
                     meta.get("trackTemperatureC"), meta.get("airTemperatureC"),
                     meta.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
                     meta.get("sessionTime"),
                     meta.get("packetFormat"), meta.get("gameYear")))
                self.sid = cur.lastrowid
            self.db.commit()
            self.uid = uid

    # ---- 单圈写入（P0-2：原子 upsert + 单圈版本）-----------------------
    _LAP_COLS = (
        "lap_ms", "s1_ms", "s2_ms", "s3_ms", "invalid", "compound", "tyre_age",
        "fuel_kg", "fuel_used", "wear_rl", "wear_rr", "wear_fl", "wear_fr",
        "pit_status", "position", "yellow", "ers_at_line", "ers_mj",
        "gap_ahead", "gap_leader", "gap_behind", "weather_id", "track_temp",
        "slip_p95", "pit_lane_ms", "pit_stop_ms", "tyre_damage", "blister",
        "wing_dmg", "floor_dmg", "engine_dmg", "tread_temp", "mu_p95",
        "latg_p95", "mu_f_p95", "mu_r_p95", "recorded_at",
    )
    # 判"同一圈同一版本重复投递"时参与比较的列（recorded_at 每次都不同，不能算）
    _SIG_COLS = ("lap_ms", "s1_ms", "s2_ms", "s3_ms", "invalid", "compound", "tyre_age",
                 "fuel_kg", "fuel_used", "wear_rl", "wear_rr", "wear_fl", "wear_fr",
                 "ers_at_line", "ers_mj", "position", "pit_status")

    def _lap_row(self, lap):
        """把一条圈记录映射成 列名 → 值。用字典而不是 39 个位置参数，
        加列时不会因为顺序错一位把油量写进磨损。"""
        w = lap.get("tyresWearPercent") or []
        w = list(w) + [None] * (4 - len(w))
        return {
            "lap_ms": lap.get("lapTimeMs"),
            "s1_ms": lap.get("sector1Ms"), "s2_ms": lap.get("sector2Ms"),
            "s3_ms": lap.get("sector3Ms"),
            "invalid": 1 if lap.get("invalid") else 0,
            "compound": _compound_text(lap.get("compound")),
            "tyre_age": lap.get("tyreAgeLaps"),
            "fuel_kg": lap.get("fuelInTankKg"), "fuel_used": lap.get("fuelUsedKg"),
            "wear_rl": w[0], "wear_rr": w[1], "wear_fl": w[2], "wear_fr": w[3],
            "pit_status": lap.get("pitStatus"), "position": lap.get("position"),
            "yellow": 1 if lap.get("yellow") else 0,
            "ers_at_line": lap.get("ersAtLinePercent"),
            "ers_mj": lap.get("ersDeployedLapMJ"),
            "gap_ahead": lap.get("gapAheadMs"), "gap_leader": lap.get("gapLeaderMs"),
            "gap_behind": lap.get("gapBehindMs"),
            "weather_id": lap.get("weatherId"), "track_temp": lap.get("trackTempC"),
            "slip_p95": lap.get("slipP95"),
            "pit_lane_ms": lap.get("pitLaneMs"), "pit_stop_ms": lap.get("pitStopMs"),
            "tyre_damage": lap.get("tyreDamageMax"), "blister": lap.get("blisterMax"),
            "wing_dmg": lap.get("wingDamage"), "floor_dmg": lap.get("floorDamage"),
            "engine_dmg": lap.get("engineDamage"),
            "tread_temp": lap.get("treadTempC"), "mu_p95": lap.get("muPeak"),
            "latg_p95": lap.get("latGPeak"), "mu_f_p95": lap.get("muFrontPeak"),
            "mu_r_p95": lap.get("muRearPeak"),
            "recorded_at": lap.get("recordedAt") or time.time(),
        }

    def _archive_lap_locked(self, lap_id, reason):
        """把 laps 里的当前行抄进 lap_revisions，返回归档行 id。

        不删原行 —— 原行随后会被新版本就地覆盖，历史留在 lap_revisions。
        """
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(laps)")
                if r[1] not in ("id", "session_id", "lap", "valid", "revision",
                                "supersedes_id")]
        sel = ", ".join(cols)
        self.db.execute(
            "INSERT INTO lap_revisions(session_id,lap,revision_of,reason,archived_at,source_id,"
            + sel + ") SELECT session_id,lap,revision,?,?,id," + sel
            + " FROM laps WHERE id=?", (reason, time.time(), lap_id))
        return self.db.execute("SELECT last_insert_rowid()").fetchone()[0]

    def add_lap(self, lap, meta=None):
        """写一圈。返回 {"success", "session_id", "lap", "revision", ...}。

        幂等：同场同圈、内容一致 → 不新增、不改写，返回 idempotent=True。
        新版本：先归档旧行到 lap_revisions，再就地更新并 revision+1。
        commit 成功才算数 —— 失败返回 success=False，由调用方计入失败计数。
        """
        self.note_session(meta or {})
        n = lap.get("lap")
        if self.sid is None:
            return {"success": False, "error": "no-session", "lap": n}
        row = self._lap_row(lap)
        try:
            with self.lock:
                cur = self.db.execute(
                    "SELECT id, revision, valid, " + ", ".join(self._SIG_COLS)
                    + " FROM laps WHERE session_id=? AND lap=?", (self.sid, n)).fetchone()
                if cur:
                    same = _sig_equal(tuple(cur[3:]), tuple(row[c] for c in self._SIG_COLS))
                    if same and cur[2] == 1:
                        self.stats["idempotent"] += 1
                        return {"success": True, "session_id": self.sid, "lap": n,
                                "revision": cur[1], "idempotent": True}
                    arch_id = self._archive_lap_locked(cur[0], "superseded")
                    rev = (cur[1] or 1) + 1
                    sets = ", ".join("%s=?" % c for c in self._LAP_COLS)
                    self.db.execute(
                        "UPDATE laps SET " + sets
                        + ", valid=1, revision=?, supersedes_id=? WHERE id=?",
                        tuple(row[c] for c in self._LAP_COLS) + (rev, arch_id, cur[0]))
                    out = {"success": True, "session_id": self.sid, "lap": n,
                           "revision": rev, "idempotent": False, "archivedId": arch_id}
                else:
                    cols = ("session_id", "lap") + self._LAP_COLS + ("valid", "revision")
                    ph = ",".join("?" * len(cols))
                    self.db.execute(
                        "INSERT INTO laps(" + ",".join(cols) + ") VALUES(" + ph + ")",
                        (self.sid, n) + tuple(row[c] for c in self._LAP_COLS) + (1, 1))
                    out = {"success": True, "session_id": self.sid, "lap": n,
                           "revision": 1, "idempotent": False}
                self.db.commit()
                self.stats["success"] += 1
                self.stats["lastCommitAt"] = time.time()
                return out
        except Exception as e:
            self.stats["failed"] += 1
            self.stats["lastError"] = "%s: %s" % (type(e).__name__, str(e)[:160])
            try:
                self.db.rollback()
            except Exception:
                pass
            return {"success": False, "error": self.stats["lastError"], "lap": n}

    def invalidate_lap(self, lap_no, reason="flashback"):
        """Flashback 撤销一圈：归档当前版本，标记 valid=0，不删行。

        重跑完成后 add_lap 会把它变成 revision+1 的有效版本。
        """
        if self.sid is None:
            return {"success": False, "error": "no-session", "lap": lap_no}
        try:
            with self.lock:
                cur = self.db.execute(
                    "SELECT id, revision FROM laps WHERE session_id=? AND lap=?",
                    (self.sid, lap_no)).fetchone()
                if not cur:
                    return {"success": False, "error": "no-such-lap", "lap": lap_no}
                arch = self._archive_lap_locked(cur[0], reason)
                self.db.execute("UPDATE laps SET valid=0 WHERE id=?", (cur[0],))
                self.db.commit()
                self.stats["invalidated"] = self.stats.get("invalidated", 0) + 1
                return {"success": True, "session_id": self.sid, "lap": lap_no,
                        "revision": cur[1], "archivedId": arch}
        except Exception as e:
            self.stats["failed"] += 1
            self.stats["lastError"] = "%s: %s" % (type(e).__name__, str(e)[:160])
            try:
                self.db.rollback()
            except Exception:
                pass
            return {"success": False, "error": self.stats["lastError"], "lap": lap_no}

    def add_stint_fit(self, f):
        """写一条轮胎实测拟合。同一 (赛道, 配方, 来源 raw) 覆盖写，不堆重复行。"""
        cols = ("track_id", "track_name", "compound", "compound_cn",
                "wear_rear_pct_per_lap", "wear_front_pct_per_lap", "degr_s_per_lap",
                "deg_r2", "laps_used", "tyre_age_min", "tyre_age_max", "fuel_kg_min",
                "fuel_kg_max", "track_temp", "session_length", "source_raw",
                "computed_at", "note")
        vals = tuple(f.get(c) for c in cols)
        try:
            with self.lock:
                self.db.execute(
                    "INSERT INTO stint_fits(" + ",".join(cols) + ") VALUES("
                    + ",".join("?" * len(cols)) + ") "
                    "ON CONFLICT(track_id, compound, source_raw) DO UPDATE SET "
                    + ",".join("%s=excluded.%s" % (c, c) for c in cols
                               if c not in ("track_id", "compound", "source_raw")),
                    vals)
                self.db.commit()
            return {"success": True}
        except Exception as e:
            try:
                self.db.rollback()
            except Exception:
                pass
            return {"success": False, "error": str(e)[:160]}

    def list_stint_fits(self, track_id=None):
        sql = ("SELECT track_id,track_name,compound,compound_cn,wear_rear_pct_per_lap,"
               "wear_front_pct_per_lap,degr_s_per_lap,deg_r2,laps_used,source_raw,"
               "computed_at,note FROM stint_fits")
        args = []
        if track_id is not None:
            sql += " WHERE track_id=?"
            args.append(track_id)
        sql += " ORDER BY track_id, compound"
        out = []
        for r in self.db.execute(sql, args):
            out.append({"track_id": r[0], "track_name": r[1], "compound": r[2],
                        "compound_cn": r[3], "wearRear": r[4], "wearFront": r[5],
                        "degr": r[6], "r2": r[7], "lapsUsed": r[8],
                        "sourceRaw": r[9], "computedAt": r[10], "note": r[11]})
        return out

    def revisions_for_uid(self, uid, lap=None):
        """取本场被取代/被撤销的旧版本（给 /laps/revisions 用）。"""
        if uid is None:
            return []
        uid = int(uid) & 0x7FFFFFFFFFFFFFFF
        row = self.db.execute("SELECT id FROM sessions WHERE uid=?", (uid,)).fetchone()
        if not row:
            return []
        sql = ("SELECT lap,revision_of,reason,archived_at,lap_ms,compound,tyre_age,fuel_kg,"
               "wear_rl,wear_rr,wear_fl,wear_fr,source_id FROM lap_revisions "
               "WHERE session_id=?")
        args = [row[0]]
        if lap is not None:
            sql += " AND lap=?"
            args.append(lap)
        sql += " ORDER BY lap, id"
        return [{"lap": r[0], "revisionOf": r[1], "reason": r[2], "archivedAt": r[3],
                 "lapTimeMs": r[4], "compound": r[5], "tyreAgeLaps": r[6],
                 "fuelInTankKg": r[7], "tyresWearPercent": [r[8], r[9], r[10], r[11]],
                 "sourceId": r[12], "source": "revision"}
                for r in self.db.execute(sql, args)]

    def laps_for_uid(self, uid, include_invalid=False):
        """按 sessionUID 取本场圈（默认只取当前有效版本）。/laps 用它恢复历史。"""
        if uid is None:
            return []
        uid = int(uid) & 0x7FFFFFFFFFFFFFFF
        row = self.db.execute("SELECT id FROM sessions WHERE uid=?", (uid,)).fetchone()
        if not row:
            return []
        sql = ("SELECT lap,lap_ms,s1_ms,s2_ms,s3_ms,compound,tyre_age,fuel_kg,fuel_used,"
               "wear_rl,wear_rr,wear_fl,wear_fr,valid,revision,position,ers_at_line,"
               "ers_mj,tread_temp,recorded_at,invalid FROM laps WHERE session_id=?")
        if not include_invalid:
            sql += " AND valid=1"
        sql += " ORDER BY lap"
        out = []
        for r in self.db.execute(sql, (row[0],)):
            out.append({"lap": r[0], "lapTimeMs": r[1], "sector1Ms": r[2],
                        "sector2Ms": r[3], "sector3Ms": r[4], "compound": r[5],
                        "tyreAgeLaps": r[6], "fuelInTankKg": r[7], "fuelUsedKg": r[8],
                        "tyresWearPercent": [r[9], r[10], r[11], r[12]],
                        "valid": bool(r[13]), "revision": r[14], "position": r[15],
                        "ersAtLinePercent": r[16], "ersDeployedLapMJ": r[17],
                        "treadTempC": r[18], "recordedAt": r[19],
                        "invalid": bool(r[20]), "source": "db"})
        return out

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
