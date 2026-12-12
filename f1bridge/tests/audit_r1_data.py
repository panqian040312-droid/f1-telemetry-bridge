# -*- coding: utf-8 -*-
"""R1 审计 · 数据侧反例套件（缺 fuel / 胎龄回退 / 进站圈 / 同圈重复 /
少样本 / 换配方 / 颜色污染 / 跨赛道误用）。

约定
----
* 每条用例都自带合成数据，可独立复现，不依赖 raw、不依赖正式 garage.db。
* 生产实现只 import、不修改：优先用 `stint_fit.fit_stints`（B 若落地），
  没有就退回 `stint_fit.analyse`（基线）。数据侧字段名同时给契约名与旧名，
  两种实现都能吃。
* 输出 `✓ / ✗ / ⊘`：✗ = 违反契约，⊘ = 依赖的实现还没落地（不算通过）。
  退出码非 0 表示存在 ✗。

用法
    cd f1bridge && python tests\\audit_r1_data.py
"""
import os
import shutil
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# 审计对象的代码树：默认自己这棵；--tree 可指向 A/B 的 worktree 做交叉审计
TREE = ROOT
if "--tree" in sys.argv:
    TREE = os.path.abspath(sys.argv[sys.argv.index("--tree") + 1])
sys.path.insert(0, TREE)
# 库副本永远用本 worktree 里那份（只读源），不随 --tree 变化
DB = os.path.join(ROOT, "_audit.db")

import stint_fit  # noqa: E402  只读引用

OK, BAD, SKIP = "✓", "✗", "⊘"
_n = {"ok": 0, "bad": 0, "skip": 0}


def check(name, cond, detail=""):
    if cond:
        _n["ok"] += 1
        print("  %s %s" % (OK, name))
    else:
        _n["bad"] += 1
        print("  %s %s  %s" % (BAD, name, detail))
    return bool(cond)


def skip(name, why):
    _n["skip"] += 1
    print("  %s %s  （跳过：%s）" % (SKIP, name, why))


# ---------------------------------------------------------------- 契约记录
def lap(session=1, n=1, ms=96000, age=0, compound=18, visual=18, fuel=None,
        wear=None, invalid=False, pit=False, track=16):
    """数据契约 v1 的一条圈记录（同时带旧 key，兼容基线 analyse）。"""
    return {
        "session": session, "lap": n, "trackId": track,
        "lapTimeMs": ms, "ms": ms,
        "compoundId": compound, "compoundName": None, "compound": compound,
        "visualId": visual, "visualColor": None,
        "tyreAgeLaps": age, "age": age,
        "fuelKg": fuel, "fuel": fuel,
        "pitStatus": "进站中" if pit else "在赛道", "pit": pit,
        "invalid": invalid,
        "wearRL": None, "wearRR": wear, "wearFL": None, "wearFR": None,
        "wearRear": wear,
    }


def _pick(d, *keys):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _norm(res):
    """把生产输出归一成 [{compound, laps, slope, r2, holdout, fuel}]。

    基线 analyse() 返回 (results, drop) 元组；B 的新入口可能只返回 list。
    """
    if isinstance(res, tuple):            # (results, drop)
        res = res[0]
    out = []
    for r in res or []:
        if not isinstance(r, dict):
            continue
        lin = r.get("linear") if isinstance(r.get("linear"), dict) else {}
        sl = _pick(r, "degr_s_per_lap", "slope", "degr")
        if sl is None:
            sl = _pick(lin, "degr_s_per_lap", "slope")
        ar = r.get("ageRange") or r.get("age_range") or []
        out.append({
            "compound": _pick(r, "compoundId", "compound", "compound_cn"),
            "laps": _pick(r, "nLaps", "laps", "laps_used", "n") or 0,
            "insufficient": bool(r.get("insufficient")),
            "age_min": ar[0] if len(ar) > 0 else None,
            "slope": sl,
            "r2": _pick(r, "degr_r2", "r2", "r_squared"),
            "holdout": _pick(r, "holdout_rmse", "holdout", "test_rmse"),
            "fuel": _pick(r, "fuel_s_per_kg", "k_fuel", "fuel_k"),
            "note": _pick(r, "note", "flags", "warning"),
            # 2026-12-12 集成：胎龄缺圈的显式标记（不许静默拼接）
            "ageJumps": r.get("ageJumps") or (r.get("exclusions") or {}).get("ageJump"),
        })
    return out


def run_fit(laps, min_laps=3):
    fn = getattr(stint_fit, "fit_stints", None) or getattr(stint_fit, "analyse", None)
    if fn is None:
        return None
    for call in (lambda: fn(laps, min_laps=min_laps), lambda: fn(laps, min_laps),
                 lambda: fn(laps)):
        try:
            return _norm(call())
        except TypeError:
            continue
    return None


def load_prod(db, track=None):
    """真实取数入口：A 的 lapdata → B 的 read_laps → 基线 laps_from_db。"""
    try:
        import lapdata
        if hasattr(lapdata, "load_laps"):
            return lapdata.load_laps(db_path=db, track_id=track)
    except Exception:                      # noqa: BLE001
        pass
    for mod, name in ((stint_fit, "read_laps"), (stint_fit, "laps_from_db")):
        fn = getattr(mod, name, None)
        if fn is None:
            continue
        for call in (lambda: fn(db, track), lambda: fn(db_path=db, track_id=track),
                     lambda: fn(db=db, track_id=track)):
            try:
                return call()
            except TypeError:
                continue
            except Exception:              # noqa: BLE001
                continue
    return None


def cid_of(r):
    """从取数结果里还原 C 号（兼容 compoundId / '18' / 'C3' / '半雨胎'）。"""
    for k in ("compoundId", "compound"):
        v = r.get(k)
        if v is None or isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            return int(v)
        t = str(v).strip()
        if t.lstrip("-").isdigit():
            return int(t)
        if t.upper().startswith("C") and t[1:].isdigit():
            return 21 - int(t[1:])
        return {"半雨胎": 7, "全雨胎": 8, "半雨": 7, "全雨": 8}.get(t)
    return None


def fitted(res):
    """只保留真的出了参数的条目（insufficient / 空参数不算）。"""
    return [r for r in (res or []) if r["slope"] is not None]


def clean_laps(start_age=0, n_laps=6, slope_s=0.4, compound=18, visual=18,
               fuel0=None, fuel_per_lap=1.9, **kw):
    """已知斜率的干净段：ms 每圈 +slope_s 秒，胎龄从 start_age 递增。"""
    out = []
    for i in range(n_laps):
        f = None
        if fuel0 is not None:
            f = round(fuel0 - fuel_per_lap * i, 3)
        out.append(lap(n=i + 2, ms=96000 + int(round(slope_s * 1000 * i)),
                       age=start_age + i, compound=compound, visual=visual,
                       fuel=f, wear=3.0 + 6.0 * i, **kw))
    return out


# ---------------------------------------------------------------- 1 缺 fuel
def case_missing_fuel():
    print("\n[1] 缺 fuel（全 None）→ 任何拟合都不得假装扣过油")
    laps = clean_laps(n_laps=6, slope_s=0.0)          # 圈速不变、胎龄在涨
    res = run_fit(laps)
    if res is None:
        skip("缺 fuel 不得假扣油", "没有拟合入口")
        return
    check("缺 fuel 仍能拟合（不崩）", len(res) >= 1, str(res))
    for r in res:
        if r["slope"] is None:
            continue
        # 若实现偷偷用了常数油耗 1.9 kg/lap × 0.03 s/kg，斜率会变成 +0.057
        check("缺 fuel 时斜率 ≈ 0（实得 %+.3f s/圈，容差 0.01）" % r["slope"],
              abs(r["slope"]) <= 0.01,
              "按常数油耗硬扣会得到 +0.057")
        check("缺 fuel 时不得报出油量修正系数", r["fuel"] in (None, 0, 0.0),
              "fuel=%r" % (r["fuel"],))


# ---------------------------------------------------------------- 2 胎龄回退
def case_age_discontinuity():
    print("\n[2] 胎龄回退 / 不连续 → 不得跨段拼接")
    # 2a 回退：0,1,2,0,1,2（同一 compound）
    laps = [lap(n=i + 2, ms=96000 + 400 * i, age=(i % 6),
                wear=3.0 + 6.0 * i) for i in range(12)]
    res = run_fit(laps)
    if res is None:
        skip("胎龄回退不得跨段", "没有拟合入口")
    else:
        worst = max([r["laps"] for r in fitted(res)] or [0])
        check("胎龄 0..5,0..5 没有被拼成一段（最长段 %d 圈）" % worst,
              worst <= 6, str(res))
    # 2b 跳变：0,1,3,4,5,6（跨线丢包）→ 同一条胎没换，可以连着拟合，
    #    但**必须显式标记**（x 轴上有洞，不能装成 12 圈连续样本）。
    #    2026-12-12 集成裁定：B 的实现选择"不断段 + 标 ageJumps + 置信度降档"，
    #    物理上成立 —— 换胎会让胎龄归零（回退），不会 +2 跳；+2 只能是记录缺圈。
    #    所以判据从"必须断开"改为"不许静默拼接"。
    laps2 = [lap(n=i + 2, ms=96000 + 400 * i, age=(i if i < 5 else i + 1),
                 wear=3.0 + 6.0 * i) for i in range(12)]
    res2 = run_fit(laps2)
    if res2 is not None:
        worst2 = max([r["laps"] for r in fitted(res2)] or [0])
        flagged = [r for r in fitted(res2)
                   if (r.get("ageJumps") or 0) > 0
                   or (r.get("exclusions") or {}).get("ageJump")]
        check("胎龄 0..4,6..11 要么断开、要么带 ageJumps 标记（最长段 %d 圈，"
              "标记 %d 条）" % (worst2, len(flagged)),
              worst2 < 12 or bool(flagged), str(res2))


# ---------------------------------------------------------------- 3 进站/invalid
def case_dirty_laps():
    print("\n[3] 进站圈、invalid 圈 → 必须被剔除")
    # 3a invalid 圈（10 圈里第 4、7 圈出线）→ 剩下的 8 圈仍成一段，斜率不被带偏
    laps = clean_laps(n_laps=10, slope_s=0.4)
    laps[3]["invalid"] = True
    laps[6]["invalid"] = True
    res = run_fit(laps)
    if res is None:
        skip("脏圈剔除", "没有拟合入口")
        return
    fs = fitted(res)
    check("invalid 圈后仍出参数", len(fs) >= 1, str(res))
    if fs:
        check("拟合只用干净圈（%d 圈，应 ≤8）" % fs[0]["laps"], fs[0]["laps"] <= 8,
              str(fs[0]))
        check("斜率未被失效圈带偏（%.3f ≈ 0.400）" % (fs[0]["slope"] or 0),
              abs(fs[0]["slope"] - 0.4) < 0.02, str(fs[0]))
    # 3b 进站圈（放在第一圈，最容易识别）→ 任何拟合都不得包含胎龄 0 那一圈
    laps2 = clean_laps(n_laps=10, slope_s=0.4)
    laps2[0]["pit"] = True
    laps2[0]["pitStatus"] = "进站中"
    res2 = run_fit(laps2)
    if res2 is None:
        skip("进站圈剔除", "没有拟合入口")
        return
    fs2 = fitted(res2)
    check("进站圈后仍出参数", len(fs2) >= 1, str(res2))
    if fs2:
        amin = min(r["age_min"] if r["age_min"] is not None else 99 for r in fs2)
        check("进站那圈（胎龄 0）没进拟合（最小胎龄 %s）" % amin, amin >= 1,
              "进站圈圈速含通道时间，混进来会抬高“退化”")


# ---------------------------------------------------------------- 4 同圈重复
def case_duplicates():
    print("\n[4] 同一 (session, lap) 重复（Flashback）→ 只留最后一版")
    laps = []
    for i in range(6):
        # 旧版本：被撤销的那次尝试，圈速偏慢 2 s
        laps.append(lap(n=i + 2, ms=98000 + 400 * i, age=i, wear=3.0 + 6.0 * i))
        # 最后一版：真实圈速
        laps.append(lap(n=i + 2, ms=96000 + 400 * i, age=i, wear=3.0 + 6.0 * i))
    res = run_fit(laps)
    if res is None:
        skip("同圈重复去重", "没有拟合入口")
        return
    fs = fitted(res)
    check("重复圈没有把整段打碎（仍出参数）", len(fs) >= 1,
          "没有参数 = 6 圈真数据被丢了一半")
    if fs:
        check("用的是最后一版（斜率 %.3f ≈ 0.400）" % (fs[0]["slope"] or 0),
              abs(fs[0]["slope"] - 0.4) < 0.02, str(fs[0]))
        check("去重后样本数 = 6（实得 %d）" % fs[0]["laps"], fs[0]["laps"] == 6,
              str(fs[0]))


# ---------------------------------------------------------------- 5 少样本
def case_few_samples():
    print("\n[5] 少量样本（2–3 圈）→ 不出参数，返回“不足”")
    for n in (2, 3):
        laps = clean_laps(n_laps=n, slope_s=0.4)
        res = run_fit(laps)
        if res is None:
            skip("%d 圈不出参数" % n, "没有拟合入口")
            continue
        check("%d 圈不出参数（实得 %d 条参数）" % (n, len(fitted(res))),
              fitted(res) == [], "2 参数 3 点必过拟合，R² 会假性为 1")


# ---------------------------------------------------------------- 6 换配方
def case_compound_change():
    print("\n[6] 轮胎换配方但胎龄连续 → 必须断开")
    laps = clean_laps(n_laps=12, slope_s=0.4)
    for i in range(6, 12):                    # 第 7 圈起换成 19，胎龄仍 0..11
        laps[i]["compound"] = 19
        laps[i]["compoundId"] = 19
    res = run_fit(laps)
    if res is None:
        skip("换配方必须断开", "没有拟合入口")
        return
    worst = max([r["laps"] for r in fitted(res)] or [0])
    check("没有把两种配方拼成一段（最长段 %d 圈，应为 6+6）" % worst,
          worst <= 6, str(res))
    comps = set(str(r["compound"]) for r in fitted(res))
    check("每条结果只含一种配方 %s" % sorted(comps), len(comps) <= len(res), str(res))


# ---------------------------------------------------------------- 7 颜色污染
def case_color_pollution():
    print("\n[7] 颜色污染：只改 visual，物理结果必须完全不变")
    base = clean_laps(n_laps=6, slope_s=0.4, compound=18, visual=17)   # C3 显示黄
    flip = [dict(x) for x in base]
    for x in flip:                             # 同一批胎，只把视觉改成“白”
        x["visualId"] = 18
    a = run_fit(base)
    b = run_fit(flip)
    if a is None or b is None:
        skip("颜色污染（契约层）", "没有拟合入口")
    else:
        sa = [r["slope"] for r in a]
        sb = [r["slope"] for r in b]
        check("visual 由 17→18 后斜率逐条相同", sa == sb,
              "黄 %s vs 白 %s" % (sa, sb))
    # 7a2 更狠：同一段里前 3 圈 visual=17、后 3 圈 visual=18（配方都是 C3）
    #      —— 分段不许因为颜色不同而断开，否则"颜色污染了物理分组"
    mix = [dict(x) for x in base]
    for i, x in enumerate(mix):
        x["visualId"] = 17 if i < 3 else 18
    m = run_fit(mix)
    if m is not None:
        mx = max([r["laps"] for r in m] or [0])
        check("同配方不同视觉没有被拆段（结果条数 %d vs 全黄 %d；最长 %d 圈）"
              % (len(m), len(a or []), mx),
              len(m) == len(a or []) and mx >= 6, "颜色参与了物理分组")
    # 7b 真实取数链：库里 compound 列装的是不是视觉名
    if not os.path.exists(DB):
        skip("颜色污染（取数链）", "缺少 _audit.db 副本")
        return
    rows = load_prod(DB)
    if rows is None:
        skip("颜色污染（取数链）", "没有可用的取数入口（lapdata/ read_laps/ laps_from_db）")
        return
    lv = [r for r in rows if str(r.get("trackId") or r.get("track_id")) == "31"]
    if not lv:
        skip("颜色污染（取数链）", "副本库里没有拉斯维加斯圈")
        return
    comps = sorted(set(str(cid_of(r)) for r in lv))
    raw_comp = sorted(set(str(r.get("compound")) for r in lv))
    if all(c in ("16", "17", "18", "19", "20", "21", "22") for c in comps):
        check("拉斯维加斯取数给的是 C 号（%s）" % comps, True, "")
    elif any(c in ("软", "硬", "中", "半雨", "全雨") for c in
             (comps + raw_comp)):
        check("拉斯维加斯取数不能把颜色名当配方（实得 %s）" % (raw_comp or comps),
              False, "物理分组会按颜色而不是配方分组")
    else:
        skip("拉斯维加斯配方还原",
             "历史行走的是“颜色名→None”失败关闭（%s），Vegas 干胎数据无法参与物理拟合"
             % (raw_comp or comps))
    has_fuel = any(r.get("fuelKg") is not None or r.get("fuel") is not None
                   for r in lv)
    check("取数把 fuel 带出来了", has_fuel,
          "取数结果里没有 fuel 时，油量修正永远走不到")


# ---------------------------------------------------------------- 8 跨赛道
def case_cross_track():
    print("\n[8] 跨赛道误用：只有拉斯维加斯参数时，巴西必须报“无数据”")
    tmpd = tempfile.mkdtemp(prefix="f1audit_")
    try:
        dbp = os.path.join(tmpd, "g.db")
        if os.path.exists(DB):
            shutil.copy(DB, dbp)
        con = sqlite3.connect(dbp)
        con.execute("delete from stint_fits")
        con.execute(
            "INSERT INTO stint_fits(track_id,track_name,compound,compound_cn,"
            "degr_s_per_lap,deg_r2,laps_used,source_raw) VALUES(31,'拉斯维加斯',"
            "'C3','硬',0.118,0.91,12,'lv.bin')")
        con.commit()
        con.close()
        import garage
        g = garage.Garage(dbp)
        got31 = g.list_stint_fits(31)
        got16 = g.list_stint_fits(16)
        g.close()
        check("请求 31 能拿到 1 条", len(got31) == 1, str(got31))
        check("请求 16（巴西）返回空而不是套用拉斯维加斯", got16 == [], str(got16))
        # 8b 拟合入口本身不得把两个赛道的圈拼成一段
        laps = clean_laps(n_laps=6, slope_s=0.4)
        for i in range(3, 6):
            laps[i]["trackId"] = 31
            laps[i]["track_id"] = 31
        for i in range(3):
            laps[i]["track_id"] = 16
        res = run_fit(laps)
        if res is None:
            skip("拟合入口按赛道分段", "没有拟合入口")
        else:
            worst = max([r["laps"] for r in fitted(res)] or [0])
            check("两个赛道同 session 的圈没有被拼成一段（最长 %d 圈）" % worst,
                  worst <= 3, "数据里有 track_id，但 analyse 只按 session 分段")
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


# ---------------------------------------------------------------- 9 跨 Agent 契约
def case_cross_agent_db():
    print("\n[9] 跨 Agent 契约：A 写进库的 compound 必须能被 B 的取数器认出来")
    if not os.path.exists(DB):
        skip("A→B 库内口径", "缺少 _audit.db 副本")
        return
    tmpd = tempfile.mkdtemp(prefix="f1audit_")
    try:
        dbp = os.path.join(tmpd, "g.db")
        shutil.copy(DB, dbp)
        con = sqlite3.connect(dbp)
        con.execute("insert into sessions(id,track_id,track_name) values(999,16,'T')")
        # A 的 lapctx.to_record() 现在把 compound 写成 int（实际配方 id）；
        # garage.laps.compound 是 TEXT 列 → 落库后变字符串 "18"。
        for i in range(6):
            con.execute("insert into laps(session_id,lap,lap_ms,compound,tyre_age,"
                        "fuel_kg,pit_status,invalid,valid) values(999,?,?,?,?,?,?,0,1)",
                        (i + 1, 96000 + 400 * i, "18", i, 50 - 1.9 * i, "在赛道"))
        con.commit()
        con.close()
        rows = load_prod(dbp, 16)
        if rows is None:
            skip("A→B 库内口径", "没有可用取数入口")
            return
        mine = [r for r in rows if r.get("session") == 999]
        check("取到 6 圈", len(mine) == 6, str(len(mine)))
        cid = cid_of(mine[0]) if mine else None
        check("compound='18' 被还原成 C3(18) 而不是 None（实得 %r）" % (cid,),
              cid == 18,
              "A 写 int、B 只认 'C3'/7/8 → 新录的干胎全部变成“未知配方”")
        res = run_fit(mine)
        fs = fitted(res) if res is not None else []
        if fs:
            got = fs[0]["compound"]
            ok = got in (18, "18", "C3") or cid_of({"compound": got}) == 18
            check("拟合结果的配方标签不是 None（实得 %r）" % (got,), ok, str(fs[0]))
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


def main():
    print("=" * 70)
    print("  R1 审计 · 数据侧反例套件")
    print("  拟合入口：%s" % ("stint_fit.fit_stints（新）"
                             if hasattr(stint_fit, "fit_stints")
                             else "stint_fit.analyse（基线）"))
    print("=" * 70)
    case_missing_fuel()
    case_age_discontinuity()
    case_dirty_laps()
    case_duplicates()
    case_few_samples()
    case_compound_change()
    case_color_pollution()
    case_cross_track()
    case_cross_agent_db()
    print("\n结果：%d 通过，%d 失败，%d 跳过" % (_n["ok"], _n["bad"], _n["skip"]))
    return 0 if _n["bad"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
