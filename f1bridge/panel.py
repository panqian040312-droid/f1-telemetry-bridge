# -*- coding: utf-8 -*-
"""F1 25 控制台 —— 一个窗口管三样东西。

    AI 大脑（网关 :8098） / 遥测桥（:8765） / 语音助手（麦克风 + 方向盘按键）

为什么是 tkinter：
    不用装任何东西，Windows 自带的 Python 就有。注意**必须用装了 tk 的那个 Python**
    （这台机器上是 E:\\Programs\\Python312；.venv 那个 3.13 没有 tk）。
    start-all.cmd 会自动挑，你不用管。

为什么不是一个 exe：
    三个组件天生是三个进程（node 网关、Python 桥、Python 语音）。真打成单个 exe 也能做，
    但要把 node 和 Python 运行时都塞进去、还要解包到临时目录，几万个文件，体积 200MB+，
    反而更慢更容易被杀毒软件拦。这里的做法是**一个窗口 + 双击一个文件**，用户体验一样，
    但每个组件还是它本来的样子，出问题能单独查。
"""

import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mode
import sup  # noqa: E402  进程管理（起/停/健康检查都在它那儿）

GW_PORT, BR_PORT = sup.GW_PORT, sup.BR_PORT
# 语音进程把识别结果写这里，面板轮询显示（见 _poll_heard）
HEARD_FILE = os.path.join(sup.RUNDIR, "heard.txt")

UI_BG = "#f5f6f8"
CARD = "#ffffff"
GREY = "#6b7280"
GREEN = "#16a34a"
RED = "#dc2626"
AMBER = "#d97706"

LOG_DIR = sup.LOGDIR
# 面板自己的 pid（和 stop-all 用的 sup.pid 分开）：用来判断"是不是已经有一个窗口了"
PANEL_PID = os.path.join(sup.RUNDIR, "panel.pid")
SHOW_FLAG = os.path.join(sup.RUNDIR, "show.flag")
MUTE_FLAG = os.path.join(sup.RUNDIR, "mute.flag")


# ---------------------------------------------------------------- 工具

def newest_log(kind):
    try:
        files = [f for f in os.listdir(LOG_DIR)
                 if f.startswith(kind + "_") and f.endswith(".log")]
        if not files:
            return None
        files.sort(key=lambda f: os.path.getmtime(os.path.join(LOG_DIR, f)), reverse=True)
        return os.path.join(LOG_DIR, files[0])
    except OSError:
        return None


def tail(path, n=25):
    if not path or not os.path.exists(path):
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return "".join(lines[-n:])
    except OSError:
        return ""


def read_ptt():
    return sup.read_ptt_button()


def bridge_state():
    """从桥拿一份实时数据，桥没开就返回 None"""
    import json
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open("http://127.0.0.1:%d/state" % BR_PORT, timeout=1.2) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None


def bridge_radio():
    """取"当前局面"那段纯文本 —— 以前只能开浏览器看，现在直接放进窗口里。"""
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open("http://127.0.0.1:%d/radio" % BR_PORT, timeout=1.5) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        return ""


# ---------------------------------------------------------------- 主界面

class Panel:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()          # 日志行
        self.busy = False
        self.last_state = None
        self.last_radio = ""
        self.state_lock = threading.Lock()
        self._last_heard = [None]      # 上一次显示过的识别结果，避免重复刷屏

        root.title("F1 25 控制台")
        root.geometry("880x730")
        root.minsize(760, 620)
        root.configure(bg=UI_BG)
        self._icon()
        self._build()
        self._tick()
        self._poll_state()

        # 接管 sup 的日志输出（sup 里所有 log() 都进这里）
        sup.log = self.push_log
        sup.INHERIT = False

        # 记下自己的 pid，stop-all.cmd 还能用
        os.makedirs(sup.RUNDIR, exist_ok=True)
        try:
            with open(sup.PIDFILE, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except OSError:
            pass

        root.protocol("WM_DELETE_WINDOW", self.on_close)

        # 托盘图标：关掉窗口也不丢，右键能呼回来
        self.tray = None
        self._start_tray()

    # ---------------------------------------------------------- 托盘
    def _start_tray(self):
        try:
            import tray as traymod
            ico = self._ico_path()
            self.tray = traymod.TrayIcon(
                "F1 25 控制台", ico or "",
                "F1 25 控制台 · 双击打开")
            self.tray.menu = [
                (1, "打开控制台"),
                (2, "启动全部"),
                (3, "停止全部"),
                None,
                (4, "诊断信息"),
                (5, "日志文件夹"),
                None,
                (9, "退出"),
            ]
            threading.Thread(target=self._tray_loop, daemon=True).start()
        except Exception as e:
            self.push_log("托盘图标起不来：%s" % str(e)[:80])

    def _ico_path(self):
        try:
            import tray as traymod
            return traymod.find_game_icon()
        except Exception:
            return ""

    def _tray_loop(self):
        try:
            self.tray.run(self._on_tray, default_cmd=1)   # 双击 = 打开控制台
        except Exception as e:
            self.push_log("托盘线程出错：%s" % str(e)[:80])

    def _on_tray(self, cmd):
        """托盘菜单点击（在托盘线程里）——转到 Tk 线程执行，别跨线程动界面。"""
        def go():
            if cmd == 1:
                self.show_window()
            elif cmd == 2:
                self.on_start()
            elif cmd == 3:
                self.on_stop()
            elif cmd == 4:
                self.on_diag()
            elif cmd == 5:
                try:
                    os.startfile(LOG_DIR)
                except Exception:
                    pass
            elif cmd == 9:
                self.quit_app()
        try:
            self.root.after(0, go)
        except Exception:
            pass

    def show_window(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(300, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except Exception:
            pass

    def quit_app(self):
        """真的退出（只从托盘菜单走）。"""
        self.push_log("退出：正在停止…")
        try:
            sup.stop_all("托盘退出")
        except Exception:
            pass
        for path in (PANEL_PID,):
            try:
                os.remove(path)
            except OSError:
                pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------------------------------------------------------- 外观
    def _icon(self):
        try:
            import tray
            ico = tray.find_game_icon()
            if ico:
                self.root.iconbitmap(ico)
        except Exception:
            pass

    def _build(self):
        pad = {"padx": 14, "pady": 8}

        # ---- 标题
        head = tk.Frame(self.root, bg=UI_BG)
        head.pack(fill="x", **pad)
        tk.Label(head, text="F1 25 控制台", font=("Microsoft YaHei UI", 15, "bold"),
                 bg=UI_BG, fg="#111827").pack(side="left")
        self.lbl_hint = tk.Label(head, text="", font=("Microsoft YaHei UI", 9),
                                 bg=UI_BG, fg=GREY)
        self.lbl_hint.pack(side="right")

        # ---- 状态卡
        card = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                        highlightbackground="#e5e7eb")
        card.pack(fill="x", padx=14, pady=(0, 10))

        self.rows = {}
        for key, name, desc in (("gw", "AI 大脑", "回答「怎么超车、用什么胎」"),
                                ("br", "遥测桥", "收游戏数据 · 转 MOZA · 录逐帧"),
                                ("vo", "语音助手", "听你说话 · 直道才播报")):
            row = tk.Frame(card, bg=CARD)
            row.pack(fill="x", padx=12, pady=7)
            dot = tk.Label(row, text="●", font=("Microsoft YaHei UI", 13),
                           bg=CARD, fg=RED)
            dot.pack(side="left")
            tk.Label(row, text=name, width=10, anchor="w",
                     font=("Microsoft YaHei UI", 10, "bold"), bg=CARD,
                     fg="#111827").pack(side="left")
            sub = tk.Label(row, text=desc, anchor="w", width=34,
                           font=("Microsoft YaHei UI", 9), bg=CARD, fg=GREY)
            sub.pack(side="left")
            val = tk.Label(row, text="未启动", anchor="e",
                           font=("Microsoft YaHei UI", 9), bg=CARD, fg=GREY)
            val.pack(side="right")
            self.rows[key] = (dot, val)

        # ---- 按钮
        bar = tk.Frame(self.root, bg=UI_BG)
        bar.pack(fill="x", padx=14)
        self.btn_start = self._btn(bar, "启动全部", self.on_start, primary=True)
        self.btn_stop = self._btn(bar, "停止全部", self.on_stop)
        self.btn_restart = self._btn(bar, "重启语音", self.on_restart_voice)
        self.btn_mute = self._btn(bar, "静音播报", self.on_toggle_mute)
        self._btn(bar, "诊断信息", self.on_diag)
        self._btn(bar, "日志文件夹", lambda: os.startfile(LOG_DIR))
        self._btn(bar, "选说话键", lambda: self.run_cmd("pick-button.cmd"))
        self._btn(bar, "测试按键", lambda: self.run_cmd("test-button.cmd"))

        # ---- 赛段兜底：自动识别不出来时手动指定
        #
        # 判断"该不该播报"全靠 sessionTypeId，而它只在 Session 包里。
        # 刚进赛道还没收到那个包的那几秒它是空的，两道闸门（只播正赛 /
        # 发车三圈静音）同时失效。与其一律闭嘴（代价是安全车也不说），
        # 不如让车里的人自己指定 —— 自动读得到时手动值不参与判断，
        # 所以忘了切回来也不会盖掉真实赛段（练习赛照样闭嘴）。
        seg = tk.Frame(self.root, bg=UI_BG)
        seg.pack(fill="x", padx=14, pady=(8, 2))
        tk.Label(seg, text="赛段", font=("Microsoft YaHei UI", 9),
                 bg=UI_BG, fg=GREY).pack(side="left", padx=(0, 10))
        self.seg_btns = {}
        for text, sid in (("自动", None), ("练习", 3), ("排位", 6), ("正赛", 15)):
            b = self._btn(seg, text, lambda s=sid: self.on_pick_session(s))
            self.seg_btns[sid] = b
        self.lbl_seg = tk.Label(seg, text="", font=("Microsoft YaHei UI", 9),
                                bg=UI_BG, fg=GREY, anchor="w")
        self.lbl_seg.pack(side="left", padx=(8, 0))
        self._refresh_seg_buttons()

        # ---- 实时数据
        tele = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                        highlightbackground="#e5e7eb")
        tele.pack(fill="x", padx=14, pady=10)
        self.lbl_tele = tk.Label(tele, text="遥测：等待数据…", anchor="w", justify="left",
                                 font=("Consolas", 10), bg=CARD, fg="#111827")
        self.lbl_tele.pack(fill="x", padx=12, pady=9)

        # ---- 当前局面：等价于以前网页里那段文字，现在直接放窗口里
        cur = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                       highlightbackground="#e5e7eb")
        cur.pack(fill="x", padx=14, pady=(0, 10))
        tk.Label(cur, text="当前局面", font=("Microsoft YaHei UI", 9),
                 bg=CARD, fg=GREY, anchor="w").pack(fill="x", padx=12, pady=(7, 0))
        self.txt_radio = tk.Text(cur, height=7, bg=CARD, fg="#111827", relief="flat",
                                 font=("Consolas", 9), wrap="word", state="disabled")
        self.txt_radio.pack(fill="x", padx=8, pady=(2, 8))

        # ---- 日志
        logbox = tk.Frame(self.root, bg=UI_BG)
        logbox.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        tk.Label(logbox, text="运行日志", font=("Microsoft YaHei UI", 9),
                 bg=UI_BG, fg=GREY, anchor="w").pack(fill="x")
        wrap = tk.Frame(logbox, bg=CARD, highlightthickness=1,
                        highlightbackground="#e5e7eb")
        wrap.pack(fill="both", expand=True)
        self.txt = tk.Text(wrap, bg="#0f172a", fg="#e2e8f0", insertbackground="#e2e8f0",
                           font=("Consolas", 9), relief="flat", wrap="none",
                           state="disabled", height=12)
        sb = ttk.Scrollbar(wrap, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        self.txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _btn(self, parent, text, cmd, primary=False):
        b = tk.Button(parent, text=text, command=cmd,
                      font=("Microsoft YaHei UI", 9),
                      bg="#2563eb" if primary else "#e5e7eb",
                      fg="white" if primary else "#111827",
                      activebackground="#1d4ed8" if primary else "#d1d5db",
                      relief="flat", padx=12, pady=6, cursor="hand2", bd=0)
        b.pack(side="left", padx=(0, 8), pady=2)
        return b

    # ---------------------------------------------------------- 日志
    def push_log(self, msg):
        line = "%s  %s" % (time.strftime("%H:%M:%S"), msg)
        self.q.put(line)
        # 同时写进 logs/panel_*.log：窗口关掉以后还能回看发生了什么
        try:
            if sys.stdout:
                print(line, flush=True)
        except Exception:
            pass

    def drain_log(self):
        lines = []
        while True:
            try:
                lines.append(self.q.get_nowait())
            except queue.Empty:
                break
        if not lines:
            return
        self.txt.configure(state="normal")
        for ln in lines:
            self.txt.insert("end", ln + "\n")
        # 只留最近 600 行
        over = int(self.txt.index("end-1c").split(".")[0]) - 600
        if over > 0:
            self.txt.delete("1.0", "%d.0" % (over + 1))
        self.txt.see("end")
        self.txt.configure(state="disabled")

    # ---------------------------------------------------------- 状态刷新
    def _poll_heard(self):
        """把语音进程写下的识别结果显示在控制台日志里。

        语音进程的 stdout 被重定向进了 logs/voice_*.log，面板看不到，
        所以它每次识别完会覆盖写 run/heard.txt，这里轮询。
        """
        try:
            with open(HEARD_FILE, "r", encoding="utf-8") as f:
                line = f.read().strip()
        except OSError:
            return
        if not line or line == self._last_heard[0]:
            return
        self._last_heard[0] = line
        text = line.partition("\t")[2] or line
        self.push_log("[识别] %s" % text)

    def _tick(self):
        self.drain_log()
        self._poll_heard()
        gw = sup.port_open(GW_PORT)
        br = sup.port_open(BR_PORT)
        vo = None
        if "voice" in sup.CHILDREN:
            p = sup.CHILDREN["voice"]
            vo = p.poll() is None

        self._set("gw", gw, "运行中" if gw else "未启动")
        if br:
            own = "bridge" in sup.CHILDREN
            self._set("br", True, "运行中" if own else "复用已有的桥")
        else:
            self._set("br", False, "未启动")
        btn = read_ptt()
        self._set("vo", bool(vo), ("运行中 · %s 号键" % btn if btn else "运行中 · 唤醒词")
                  if vo else "未启动")

        # 又点了一次桌面入口 → 把已经缩到托盘的窗口叫出来
        if os.path.exists(SHOW_FLAG):
            try:
                os.remove(SHOW_FLAG)
            except OSError:
                pass
            self.show_window()

        # stop-all.cmd 也能关掉这个窗口
        if os.path.exists(sup.STOPFLAG):
            self.push_log("收到 stop.flag，正在停止…")
            self.on_stop(quit_after=True)
            return

        self.lbl_hint.configure(
            text="说话键 %s｜%s｜%s" % (
                ("%d 号" % btn) if btn else "唤醒词（工程师/无线电/助手）",
                "后台运行中" if (gw or br or vo) else "未启动",
                mode.describe(self._session_type_id())),
            fg=AMBER if mode.muted(self._session_type_id()) else GREY)
        self._refresh_mute_btn()
        self._refresh_seg_hint()          # 赛段来源会随"收到 Session 包"变化，得跟着刷
        self.root.after(700, self._tick)

    def _set(self, key, ok, text):
        dot, val = self.rows[key]
        dot.configure(fg=GREEN if ok else RED)
        val.configure(text=text, fg="#111827" if ok else GREY)

    def _poll_state(self):
        def work():
            st = bridge_state()
            rd = bridge_radio()
            with self.state_lock:
                self.last_state = st
                self.last_radio = rd
        threading.Thread(target=work, daemon=True).start()
        self._render_state()
        self.root.after(2500, self._poll_state)

    def _session_type_id(self):
        """当前赛段类型（面板要知道"现在是不是排位赛"才能显示对的播报状态）。"""
        try:
            with self.state_lock:
                st = self.last_state or {}
            return ((st.get("scope") or {}).get("1") or {}).get("sessionTypeId")
        except Exception:
            return None

    def _render_state(self):
        with self.state_lock:
            st = self.last_state
            rd = self.last_radio
        # 当前局面：桥给什么就显示什么，不重排、不加工
        if hasattr(self, "txt_radio"):
            self.txt_radio.configure(state="normal")
            self.txt_radio.delete("1.0", "end")
            self.txt_radio.insert("1.0", rd or "（桥没响应）")
            self.txt_radio.configure(state="disabled")
        if not st:
            self.lbl_tele.configure(text="遥测：桥没开或没进赛道（点「启动全部」）", fg=GREY)
            return
        sc = st.get("scope") or {}
        sess = sc.get("1") or {}
        lap = sc.get("2", {}).get("lapData") or {}
        status = sc.get("7", {}).get("carStatus") or {}
        dmg = sc.get("10", {}).get("carDamage") or {}
        if not sess and not lap:
            self.lbl_tele.configure(
                text="遥测：已收 %d 个包，还没有场次数据（在车库或菜单里）"
                     % st.get("totalPackets", 0), fg=GREY)
            return
        wear = dmg.get("tyresWearPercent")
        bits = []
        park = "  ⏸ 在 P 房" if lap.get("pitStatus") == "维修区" else ""
        bits.append("%s  第 %s/%s 圈  P%s  %s %s°C%s" % (
            sess.get("sessionType") or "?", lap.get("currentLapNum") or "?",
            sess.get("totalLaps") or "?", lap.get("position") or "?",
            sess.get("weather") or "?", sess.get("trackTemperatureC") or "?", park))
        flag = status.get("fiaFlag")
        if flag and flag not in ("无", "绿旗", "未知"):
            bits[0] += "  ▲%s" % flag          # 黄旗 / 蓝旗要一眼看得见
        ers = status.get("ersStorePercent")
        bits.append("油 %s kg   %s  %s  %s  %s" % (
            status.get("fuelInTankKg"), status.get("actualTyreCompound"),
            ("磨损 %.0f%%" % max(wear)) if isinstance(wear, list) and wear else "",
            ("电 %.0f%%" % ers) if ers is not None else "",
            "上圈 %s" % lap.get("lastLapTime")))
        inc = st.get("incidents") or []
        if inc:
            names = {"lock": "锁死", "spin": "打滑", "off": "压草"}
            bits.append("最近失误：" + "、".join(
                names.get(e.get("kind"), "异常") for e in inc[-3:]))
        spoken = st.get("spoken") or []
        if spoken:
            bits.append("刚才播报：%s" % (spoken[-1].get("text") or ""))
        self.lbl_tele.configure(text="\n".join(bits), fg="#111827")

    # ---------------------------------------------------------- 动作
    def _run_async(self, fn, *a):
        if self.busy:
            return
        self.busy = True
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="disabled")

        def wrap():
            try:
                fn(*a)
            except Exception as e:
                self.push_log("出错：%s" % e)
            finally:
                self.busy = False
                self.root.after(0, lambda: (
                    self.btn_start.configure(state="normal"),
                    self.btn_stop.configure(state="normal")))
        threading.Thread(target=wrap, daemon=True).start()

    def on_start(self):
        self._run_async(self._do_start)

    def _do_start(self):
        self.push_log("开始启动…")

        # 1) 语音第一优先。程序刚打开、游戏还没开的时候，也要能立刻按说话键
        #    问 "video check" / "无线电检查" 查联通 —— 它走本地口令，不依赖
        #    网关也不依赖桥，所以放在所有服务之前。
        if sup.start_voice():
            self.push_log("语音已优先启动 —— 现在就能按说话键说「video check」或「无线电检查」")
        else:
            self.push_log("语音没起来，看 logs/voice_*.log")

        # 2) AI 网关
        if not sup.port_open(GW_PORT):
            self.push_log("启动 AI 网关…")
            sup.start_gateway()
        else:
            self.push_log("AI 网关已在跑，复用")

        # 3) 遥测桥
        if not sup.port_open(BR_PORT):
            self.push_log("启动遥测桥…")
            sup.start_bridge()
            if sup.wait_port(BR_PORT, 20):
                self.push_log("遥测桥就绪")
            else:
                self.push_log("遥测桥 20 秒没就绪，看 logs/bridge_*.log")
        else:
            self.push_log("遥测桥已在跑，复用")

        # 4) 22 车格录制。桥会往 20778 再转一份，这里绑住它落盘。
        #    只录不分析（分析赛后离线跑），所以只要有数据就开始写 trace/grid_*.jsonl。
        if sup.start_replaycap():
            self.push_log("22 车格录制已启动 → trace/grid_*.jsonl")
        else:
            self.push_log("22 车格录制没起来，看 logs/grid_*.log")

        # 5) 网关端口。（语音早就跑起来了，等这段时间照样能问口令）
        if not sup.port_open(GW_PORT):
            self.push_log("等 AI 网关…")
            if sup.wait_port(GW_PORT, 30):
                self.push_log("AI 网关就绪")
            else:
                self.push_log("AI 网关没起来，语音将以本地规则启动")
        self.push_log("启动完成")

        # 三条链到底通没通：服务起来之后立刻验一遍，别等上了赛道才发现哑了。
        # 单独开线程：自检要花十几秒（AI 那项最慢），不能把"启动/停止"按钮卡住。
        def hc():
            try:
                import healthcheck
                healthcheck.run(log=self.push_log)
            except Exception as e:
                self.push_log("自检没跑起来：%s" % str(e)[:100])
            # 顺手把几句常说的话合成好：第一遍就有神经语音，不用等它
            try:
                import tts_edge
                if tts_edge.available():
                    self.push_log("预热语音…")
                    tts_edge.prewarm([
                        "黄旗解除，可以正常跑。",
                        "好，我安静。要恢复就说恢复播报。",
                        "好，恢复播报。",
                        "AI 那边没通，先看仪表盘吧。",
                    ], log=self.push_log)
            except Exception:
                pass

        threading.Thread(target=hc, daemon=True).start()

    def on_stop(self, quit_after=False):
        def do():
            self.push_log("正在停止全部…")
            sup.stop_all("界面操作")
            self.push_log("已停止")
            if quit_after:
                self.root.after(200, self.root.destroy)
        self._run_async(do)

    def on_restart_voice(self):
        def do():
            p = sup.CHILDREN.get("voice")
            if p and p.poll() is None:
                self.push_log("重启语音：先停旧的")
                p.terminate()
                for _ in range(20):
                    if p.poll() is not None:
                        break
                    time.sleep(0.2)
                sup.CHILDREN.pop("voice", None)
            sup.start_voice()
            self.push_log("语音已重启")
        self._run_async(do)

    def on_diag(self):
        """诊断窗口：连接信息 / 收包统计 / 告警。

        这些以前只能在浏览器里看（http://127.0.0.1:8765/），开一个标签页就是
        几百兆内存。现在改成窗口里的一个 Toplevel，用完关掉，不占常驻。
        """
        win = tk.Toplevel(self.root)
        win.title("诊断信息")
        win.geometry("760x460")
        win.configure(bg=UI_BG)

        def rerun():
            def work():
                try:
                    import healthcheck
                    self.push_log("—— 重新自检 ——")
                    healthcheck.run(log=self.push_log)
                except Exception as e:
                    self.push_log("自检没跑起来：%s" % str(e)[:100])
            threading.Thread(target=work, daemon=True).start()

        bar = tk.Frame(win, bg=UI_BG)
        bar.pack(side="bottom", fill="x", padx=10, pady=(0, 8))
        tk.Button(bar, text="重新自检", command=rerun,
                  font=("Microsoft YaHei UI", 9), bg="#e5e7eb", fg="#111827",
                  relief="flat", padx=12, pady=5, cursor="hand2", bd=0).pack(side="left")
        tk.Label(bar, text="结果同时写进运行日志", font=("Microsoft YaHei UI", 9),
                 bg=UI_BG, fg=GREY).pack(side="left", padx=10)

        txt = tk.Text(win, bg="#0f172a", fg="#e2e8f0", relief="flat",
                      font=("Consolas", 9), wrap="none")
        txt.pack(fill="both", expand=True, padx=10, pady=10)

        def refresh():
            try:
                if not win.winfo_exists():
                    return
            except tk.TclError:      # 窗口已经关掉了，别再刷
                return
            with self.state_lock:
                st = self.last_state or {}
            lines = []
            if not st:
                lines.append("桥没响应：可能没启动，或者游戏还在菜单里")
            else:
                lines.append("监听 %s → 转发 %s"
                             % (st.get("listen"),
                                "、".join(st.get("forwardTargets") or []) or "（无）"))
                lines.append("总包 %s｜已转发 %s｜已记录 %s 圈｜最后收包 %s 秒前｜语音 %s"
                             % (st.get("totalPackets"), st.get("forwarded"),
                                st.get("lapsRecorded"), st.get("silentForSec"),
                                "开" if st.get("voiceEnabled") else "关"))
                lines.append("")
                lines.append("包  ID 名称                 次数     官方字节  长度不符")
                cnt = st.get("counters") or {}
                for k in sorted(cnt, key=lambda x: int(x)):
                    sc = (st.get("scope") or {}).get(k) or {}
                    bad = (st.get("sizeMismatch") or {}).get(k)
                    lines.append("    %-3s %-19s %7s   %8s  %s"
                                 % (k, sc.get("packetName", "?"), cnt[k],
                                    sc.get("expectedBytes", "?"), bad or ""))
                lines.append("")
                w = st.get("warnings") or []
                lines.append("提示/告警：" + ("无" if not w else ""))
                for x in w:
                    lines.append("  - " + x)
            txt.configure(state="normal")
            txt.delete("1.0", "end")
            txt.insert("1.0", "\n".join(lines))
            txt.configure(state="disabled")
            win.after(2000, refresh)

        refresh()

    # ---- 播报模式：自动 → 全部 → 静音 → 自动
    def on_toggle_mute(self):
        cur = mode.get()
        nxt = {mode.AUTO: mode.ON, mode.ON: mode.OFF, mode.OFF: mode.AUTO}[cur]
        mode.set(nxt)
        self.push_log("播报模式：%s" % {
            mode.AUTO: "自动（正赛播、排位赛默认静音）",
            mode.ON: "全部播报",
            mode.OFF: "静音（说「恢复播报」或再点按钮）"}[nxt])
        self._refresh_mute_btn()

    def _refresh_mute_btn(self):
        cur = mode.get()
        text = {mode.AUTO: "播报：自动", mode.ON: "播报：全部", mode.OFF: "播报：静音"}[cur]
        bg = {mode.AUTO: "#e5e7eb", mode.ON: "#16a34a", mode.OFF: "#d97706"}[cur]
        fg = "#111827" if cur == mode.AUTO else "white"
        try:
            self.btn_mute.configure(text=text, bg=bg, fg=fg)
        except Exception:
            pass

    # ---- 赛段：自动 / 练习 / 排位 / 正赛（只在自动读不到时起作用）
    def on_pick_session(self, sid):
        if not mode.set_session_override(sid):
            messagebox.showwarning("改不了", "run 目录写不进去，赛段没存下来。")
            return
        self.push_log("赛段：%s" % (
            "交回自动识别" if sid is None
            else {3: "练习赛", 6: "排位赛", 15: "正赛"}.get(sid, str(sid))))
        self._refresh_seg_buttons()

    def _refresh_seg_buttons(self):
        """高亮当前手动选的那档。"""
        cur = mode.session_override()
        for sid, b in self.seg_btns.items():
            on = (sid == cur)
            b.configure(bg="#2563eb" if on else "#e5e7eb",
                        fg="white" if on else "#111827",
                        activebackground="#1d4ed8" if on else "#d1d5db")
        self._refresh_seg_hint()

    def _refresh_seg_hint(self):
        """旁边那行字：现在按哪个赛段判断、这个值打哪来的。

        这行是控制台上最该看的信息 —— 它等于直接回答
        "播报闸门现在到底有没有在工作"。自动读不到又没手动指定时是红的。
        """
        eff, src = mode.effective(self._session_type_id())
        names = {1: "练习", 2: "练习", 3: "练习", 4: "练习",
                 5: "排位", 6: "排位", 7: "排位", 8: "排位", 9: "排位",
                 10: "冲刺排位", 11: "冲刺排位", 12: "冲刺排位",
                 13: "冲刺排位", 14: "冲刺排位",
                 15: "正赛", 16: "正赛", 17: "正赛", 18: "计时赛"}
        if src == "auto":
            txt, fg = "自动读到：%s" % names.get(eff, eff), GREEN
        elif src == "manual":
            txt, fg = "自动读不到，按你指定的：%s" % names.get(eff, eff), AMBER
        else:
            txt, fg = "自动读不到，也没指定 → 播报闸门不生效", RED
        try:
            self.lbl_seg.configure(text=txt, fg=fg)
        except Exception:
            pass

    def run_cmd(self, name):
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            messagebox.showwarning("找不到文件", path)
            return
        subprocess.Popen(["cmd", "/c", "start", "", name], cwd=HERE)

    def on_close(self):
        """点 X = 缩到托盘，不退出。

        以前是弹窗问"要不要全停"——但那等于关一次窗口就丢一次服务，
        而且关掉之后就找不回来了。现在服务继续跑，窗口收进托盘，
        双击图标（或再点一次桌面入口）就回来。
        真要退出：托盘右键 → 退出。
        """
        self.root.withdraw()
        if not getattr(self, "_hid_once", False):
            self._hid_once = True
            self.push_log("窗口已缩到托盘（双击图标可呼出，右键→退出才是真退出）")
            try:
                if self.tray:
                    self.tray.notify("F1 25 控制台",
                                     "窗口已缩到托盘。双击图标打开，右键→退出才是真退出。")
            except Exception:
                pass


def main():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)   # 高分屏不糊
        except Exception:
            pass

    # ---- 单实例：已经有一个窗口在跑，就把那个叫出来，自己退出
    # 否则会出现两个窗口、两套托盘图标，还会互相抢 sup.pid
    try:
        os.makedirs(sup.RUNDIR, exist_ok=True)
        old = int(open(PANEL_PID, encoding="utf-8").read().strip())
        if old != os.getpid() and sup.pid_alive(old):
            with open(SHOW_FLAG, "w", encoding="utf-8") as f:
                f.write(str(time.time()))
            print("已经有一个控制台在跑了（PID %d），已通知它显示窗口" % old)
            return 0
    except Exception:
        pass
    try:
        with open(PANEL_PID, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass

    # pythonw 没有控制台，任何异常都会无声消失。没有控制台时先把输出接到日志，
    # 再挂上兜底钩子 —— 以后"点了没反应"能直接查 logs/panel_*.log。
    # 如果是在终端里跑（有控制台），就不要抢走输出，方便当场看。
    if sys.stdout is None or sys.stderr is None:
        logpath = sup.daemonize_stdio("panel")
    else:
        logpath = "(输出到当前控制台)"
    trace = []

    def hook(exc_type, exc, tb):
        import traceback
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        trace.append(text)
        try:
            sys.stderr.write(text)
            sys.stderr.flush()
        except Exception:
            pass

    sys.excepthook = hook

    root = tk.Tk()
    root.report_callback_exception = lambda *a: hook(*a)   # 界面回调里的异常也记下来
    try:
        p = Panel(root)
        # 打开窗口就等于"开始"：不用再点一次启动全部。
        # 想只开界面不启动：panel.py --no-autostart
        if "--no-autostart" not in sys.argv:
            root.after(250, p.on_start)
        root.mainloop()
    except Exception:
        import traceback
        sys.stderr.write(traceback.format_exc())
        sys.stderr.flush()
        try:
            sys.stderr.write("\n日志：%s\n" % logpath)
        except Exception:
            pass
        return 1
    finally:
        # 不管怎么退出的，都把自己的 pid 文件清掉，否则下次会以为还有窗口
        try:
            os.remove(PANEL_PID)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
