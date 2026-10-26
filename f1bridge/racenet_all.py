# -*- coding: utf-8 -*-
"""racenet_all —— 一次把每条赛道的「参考走线 + 最快走线」都取下来并生成页面。

参考走线 = EA 官方的标准线（spline 的门连线，实测车手走线离它平均 1.07 m）
最快走线 = 该赛道计时赛榜首那一圈的真实轨迹（ghost，带速度/油门/刹车）

输出：map/复盘/走线/<编号>-<赛道>.html，外加一份 index.html 总览。

用法：
    python racenet_all.py                 # 全部赛道
    python racenet_all.py --only 16,00    # 只做指定几条
    python racenet_all.py --top 3         # 每条赛道取前 3 名
    python racenet_all.py --dry           # 只列赛道，不取数

令牌：读 trace/.racenet-token（4 小时过期）。过期后先跑
    python racenet.py --from-browser --port <比特浏览器 CDP 端口>
"""

import argparse
import json
import pathlib
import sys
import time

import racenet as R

OUT_DIR = R.HERE / "map" / "复盘" / "走线"
INDEX = OUT_DIR / "index.html"


def track_table(token: str) -> dict:
    st, body = R.api_get("/api/F125Stats/values", token)
    if st != 200:
        raise SystemExit("取赛道表失败 %s：%s" % (st, body[:150]))
    return json.loads(body)["f12025TrackTitle"]


def build_one(tid: str, name: str, token: str, top: int, weather: str) -> dict:
    """一条赛道：几何 + 榜单 + 前 N 名的圈 → 页面。"""
    d = R.dir_of(tid)
    spline, title = R._fetch_spline(token, tid, d)
    if spline is None:
        return {"id": tid, "name": name, "ok": False, "why": "spline 取不到"}

    lb = R._fetch_leaderboard(token, tid, weather, top, d)
    if lb is None:
        return {"id": tid, "name": name, "ok": False, "why": "榜单取不到"}

    mine, my_name = None, None
    try:
        mine, my_name = R.my_ssid(token)
    except SystemExit:
        pass

    def rank(e):
        r = e.get("rank")
        return r if isinstance(r, int) else 10 ** 9

    # 候选留 10 个：榜首的圈可能取不到，要能往下顺位
    refs = [e for e in sorted(lb.get("entries") or [], key=rank)
            if str(e.get("ssid")) != str(mine)][:10]
    if not refs:
        return {"id": tid, "name": name, "ok": False, "why": "榜单是空的"}

    # 榜首那圈的 ghost 有可能取不到（EA 返回 500，通常是那圈已失效），
    # 所以顺着名次往下试，凑够 top 圈为止，最多试 10 个。
    laps, tried = [], 0
    for e in refs:
        if len(laps) >= max(1, top) or tried >= 10:
            break
        tried += 1
        got = R._fetch_laps(token, tid, weather, [(e["ssid"], None)], mine, my_name, d)
        if got:
            laps.extend(got)
        else:
            print("\n      第 %s 名的圈取不到，试下一位" % e.get("rank"), end="", flush=True)
    if not laps:
        return {"id": tid, "name": name, "ok": False,
                "why": "前 %d 名的圈都取不到" % tried}
    R._style_laps(laps)

    slug = (title or tid).lower().replace(" ", "-").replace("(", "").replace(")", "")
    out = OUT_DIR / ("%s-%s.html" % (tid, slug))
    out, dev = R.render(title, tid, spline, laps, out, None)

    gates = R.gates_of(spline)
    _, _, width = R.track_edges(gates)
    best = laps[0]["meta"]
    return {
        "id": tid, "name": title or name, "ok": True, "file": out.name,
        "lap": best.get("lap_time"), "driver": best.get("driver") or refs[0]["ssid"],
        "team": best.get("team"), "vmax": best.get("top_speed"),
        "len": spline.get("distance", {}).get("metres"),
        "wmin": round(min(width), 1), "wmax": round(max(width), 1),
        "gates": len(gates), "laps": len(laps),
        "dev": dev[0]["max_off"] if dev else None,
        "entries": lb.get("totalEntries"),
    }


INDEX_TPL = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>全部赛道 · 参考走线与最快走线</title>
<style>
body{margin:0;background:#0b0f14;color:#e2e8f0;font:14px/1.7 "Microsoft YaHei",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:19px;margin:0 0 6px}
p.sub{color:#8b949e;margin:0 0 20px;font-size:13px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid #1c2530}
th{color:#8b949e;font-weight:500;font-size:11.5px;border-bottom:1px solid #26313f}
a{color:#7dd3fc;text-decoration:none}
a:hover{text-decoration:underline}
td.n{color:#c9d1d9;font-variant-numeric:tabular-nums}
.bad{color:#f87171}
.note{color:#64748b;font-size:12px;margin-top:18px;line-height:1.8}
</style></head><body><div class="wrap">
<h1>全部赛道 · 参考走线与最快走线</h1>
<p class="sub">参考走线＝EA 官方标准线（spline 的门连线）；最快走线＝该赛道计时赛榜首的真实轨迹。
点赛道名进详情页，图上虚线是标准线、实线是榜首走线（速度着色，慢紫快黄）。</p>
<table><tr><th>赛道</th><th>长度</th><th>宽度</th><th>榜首圈速</th><th>车手</th>
<th>偏标准线最大</th><th>榜上人数</th></tr>
__ROWS__
</table>
<p class="note">生成时间：__STAMP__　·　数据来自 EA Racenet 官方接口（只读）<br>
「偏标准线最大」＝榜首走线离 EA 标准线最远的那一点（米），越小说明这圈越贴着标准线跑。</p>
</div></body></html>"""


def write_index(rows: list[dict]) -> str:
    ok = [r for r in rows if r["ok"]]
    bad = [r for r in rows if not r["ok"]]
    html_rows = []
    for r in ok:
        html_rows.append(
            "<tr><td><a href=\"%s\">%s</a> <span style=\"color:#64748b\">(%s)</span></td>"
            "<td class=\"n\">%s m</td><td class=\"n\">%s–%s m</td>"
            "<td class=\"n\">%ss</td><td>%s</td><td class=\"n\">%s m</td>"
            "<td class=\"n\">%s</td></tr>"
            % (r["file"], r["name"], r["id"], int(r["len"] or 0),
               r["wmin"], r["wmax"], r["lap"], r["driver"] or "-",
               ("%.1f" % r["dev"]) if r["dev"] is not None else "-",
               "{:,}".format(r["entries"]) if r.get("entries") else "-"))
    for r in bad:
        html_rows.append("<tr><td>%s (%s)</td><td colspan=6 class=bad>%s</td></tr>"
                         % (r["name"], r["id"], r["why"]))
    stamp = time.strftime("%Y-%m-%d %H:%M")
    html = INDEX_TPL.replace("__ROWS__", "\n".join(html_rows)).replace("__STAMP__", stamp)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(html, encoding="utf-8")
    return stamp


def render_from_store(tid: str, name: str, top: int) -> dict:
    """不发请求，用 trace/racenet/t<id>/ 里已经存下的数据重画页面。"""
    d = R.dir_of(tid)
    sp = d / "spline.json"
    if not sp.exists():
        return {"id": tid, "name": name, "ok": False, "why": "本地没有 spline.json"}
    spline = json.loads(sp.read_text(encoding="utf-8"))

    order, total = [], None
    lbf = d / "leaderboard.json"
    if lbf.exists():
        lb = json.loads(lbf.read_text(encoding="utf-8"))
        total = lb.get("totalEntries")
        for e in sorted(lb.get("entries") or [], key=lambda x: x.get("rank") or 10 ** 9):
            order.append(str(e.get("ssid")))
    laps = []
    wanted = order + sorted(f.stem.split("-", 1)[1] for f in d.glob("lap-*.json"))
    seen = set()
    for ssid in wanted:
        if ssid in seen or len(laps) >= max(1, top):
            continue
        seen.add(ssid)
        f = d / ("lap-%s.json" % ssid)
        if not f.exists():
            continue
        g = json.loads(f.read_text(encoding="utf-8"))
        meta = R.lap_meta(g)
        laps.append({"ssid": ssid, "ghost": g, "meta": meta,
                     "label": meta.get("driver") or ssid, "is_me": False})
    if not laps:
        return {"id": tid, "name": name, "ok": False, "why": "本地没有圈数据"}

    R._style_laps(laps)
    gates = R.gates_of(spline)
    _, _, width = R.track_edges(gates)
    slug = (name or tid).lower().replace(" ", "-").replace("(", "").replace(")", "")
    out = OUT_DIR / ("%s-%s.html" % (tid, slug))
    out, dev = R.render(name, tid, spline, laps, out, None)
    best = laps[0]["meta"]
    return {
        "id": tid, "name": name, "ok": True, "file": out.name,
        "lap": best.get("lap_time"), "driver": best.get("driver"),
        "team": best.get("team"), "vmax": best.get("top_speed"),
        "len": spline.get("distance", {}).get("metres"),
        "wmin": round(min(width), 1), "wmax": round(max(width), 1),
        "gates": len(gates), "laps": len(laps),
        "dev": dev[0]["max_off"] if dev else None, "entries": total,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="批量生成所有赛道的参考走线与最快走线")
    ap.add_argument("--only", default=None, help="只做这几条，如 16,00")
    ap.add_argument("--top", type=int, default=1, help="每条赛道取前几名（默认 1）")
    ap.add_argument("--weather", default="D", choices=["D", "W"])
    ap.add_argument("--dry", action="store_true", help="只列赛道不取数")
    ap.add_argument("--render-only", action="store_true",
                    help="不发请求，用本地已存数据重画（改样式后用这个）")
    ap.add_argument("--sleep", type=float, default=0.35, help="请求间隔秒数")
    a = ap.parse_args(argv)

    token = R.load_token()
    titles = track_table(token)
    ids = sorted(titles, key=lambda x: int(x))
    if a.only:
        want = {R.norm_track(x) for x in a.only.replace("，", ",").split(",") if x.strip()}
        ids = [i for i in ids if i in want]

    if a.dry:
        for i in ids:
            print("  %s  %s" % (i, titles[i]))
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for n, tid in enumerate(ids, 1):
        name = titles.get(tid, tid)
        print("[%2d/%d] %s %s ..." % (n, len(ids), tid, name), end="", flush=True)
        t0 = time.time()
        try:
            r = (render_from_store(tid, name, a.top) if a.render_only
                 else build_one(tid, name, token, a.top, a.weather))
        except SystemExit as e:
            r = {"id": tid, "name": name, "ok": False, "why": str(e)}
        except Exception as e:
            r = {"id": tid, "name": name, "ok": False, "why": "%s: %s" % (type(e).__name__, e)}
        rows.append(r)
        if r["ok"]:
            print("  ok  %ss  宽 %s–%s m  离标准线 %s m  (%.1fs)" % (
                r["lap"], r["wmin"], r["wmax"],
                ("%.1f" % r["dev"]) if r["dev"] is not None else "-", time.time() - t0))
        else:
            print("  失败：%s" % r["why"])
        time.sleep(a.sleep)

    stamp = write_index(rows)
    ok = sum(1 for r in rows if r["ok"])
    print("\n完成 %d/%d 条，总览 → %s（%s）" % (ok, len(rows), INDEX, stamp))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
