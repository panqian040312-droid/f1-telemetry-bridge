# -*- coding: utf-8 -*-
"""后台总管：把三个服务全丢到后台，一个窗口都不留。

    网关 :8098  ─┐
    遥测桥 :8765 ─┼─  全是子进程，CREATE_NO_WINDOW，输出进 logs/
    语音助手     ─┘

为什么要有这一层：
    以前是三个窗口（网关一个、语音一个），打游戏时切来切去很烦，而且
    误关一个就哑了。这里统一管起来：双击一次全起，双击 stop-all 全停，
    出问题全在 logs/ 里能查到。

用法：
    pythonw sup.py            后台启动全部（start-all.cmd 就是这么调的）
    python  sup.py --console  前台跑，能直接看到日志（排查用）
    python  sup.py --check    检查现在有没有在跑

控制文件（全在 run/ 里）：
    sup.pid     总管的进程号，stop-all.cmd 靠它找到要停谁
    status.txt  启动进度，start-all.cmd 读它给用户看
    stop.flag   一出现就优雅退出（stop-all.cmd 创建）
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOGDIR = os.path.join(HERE, "logs")
RUNDIR = os.path.join(HERE, "run")
STATUS = os.path.join(RUNDIR, "status.txt")
PIDFILE = os.path.join(RUNDIR, "sup.pid")
STOPFLAG = os.path.join(RUNDIR, "stop.flag")

GW_PORT = 8098
BR_PORT = 8765
GRID_PORT = 20778      # 桥往这儿再转一份，给 22 车格录制用（replaycap 绑这个口）

# 网关用的东西（和 start-serve-f1.cmd 保持一致）
GW_MODEL = "deepseek-v4.1-flash"
# 密码优先读环境变量，默认值保持和旧版本一致，不影响现有启动方式
GW_PASSWORD = os.getenv("F1_GW_PASSWORD", "f1voice-2026")
GW_SESSION = "f1voice"

# 入口不写死盘符：换盘、换机器、换安装目录都能找到。
# 查找顺序：环境变量 → 从项目目录逐级往上找 tools/codebuddy-cli → 常见安装位置
GW_ENTRY_REL = os.path.join("node_modules", "@tencent-ai", "codebuddy-code",
                            "dist", "codebuddy.js")


def _gw_roots():
    roots = [os.getenv("F1_TOOLS_DIR", "")]
    cur = HERE
    for _ in range(4):
        cur = os.path.dirname(cur)
        if not cur or cur == os.path.dirname(cur):
            break
        cand = os.path.join(cur, "tools", "codebuddy-cli")
        if os.path.isdir(cand):
            roots.append(cand)
    roots += [
        os.path.expandvars(r"%USERPROFILE%\AppData\Local\Programs\WorkBuddy\resources\app.asar.unpacked\cli"),
        os.path.expandvars(r"%PROGRAMFILES%\WorkBuddy\resources\app.asar.unpacked\cli"),
    ]
    return [r for r in roots if r]


GW_ENTRY_CANDIDATES = [p for p in
                       [os.getenv("F1_CODEBUDDY_JS", "")]
                       + [os.path.join(r, GW_ENTRY_REL) for r in _gw_roots()]
                       if p]
def _node_candidates():
    """node.exe 的候选清单，按可信度排序。

    🔴 2026-12-09 修：原来这里写死了 versions\\22.22.2-6 和 24.19.0 两个目录。
        换机器后 WorkBuddy 把版本目录改成了 22.23.4-6，独立安装的 Node 在
        E:\\Programs\\Node.js —— 两处都对不上，于是面板一键启动只报一句
        「[网关] 找不到 node.exe，跳过」，AI 网关永远起不来（而手点
        start-serve-f1.cmd 能起来，因为那份脚本写的是 E:\\Programs\\Node.js）。

    现在改成扫目录：WorkBuddy 自带的按版本目录名倒序列出（升级后不用改代码），
    再并列扫各盘 Programs\\Node.js（两台机器盘符不同，见 memory 的两机并列规则）。
    """
    cands = [shutil.which("node") or ""]

    vers = os.path.expandvars(r"%USERPROFILE%\.workbuddy\binaries\node\versions")
    try:
        names = sorted(os.listdir(vers), reverse=True)
    except OSError:
        names = []
    for n in names:
        cands.append(os.path.join(vers, n, "node.exe"))

    for drive in ("C", "D", "E"):
        cands.append(os.path.join(drive + ":\\", "Programs", "Node.js", "node.exe"))

    cands += [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\nodejs\node.exe"),
        os.path.expandvars(r"%PROGRAMFILES%\nodejs\node.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\nodejs\node.exe"),
    ]
    return [p for p in cands if p]


NODE_CANDIDATES = _node_candidates()

INHERIT = False        # --console 时把子进程输出接到控制台
CHILDREN = {}          # name -> Popen
LOGS = {}              # name -> file handle
NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW


# ---------------------------------------------------------------- 小工具

def log(msg):
    line = "%s  %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)


def status(msg):
    """写一行进度给 start-all.cmd 看"""
    try:
        with open(STATUS, "w", encoding="utf-8") as f:
            f.write(msg)
    except Exception:
        pass


def port_open(port, host="127.0.0.1", timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def alive(name):
    """CHILDREN 里这个子进程还活着吗。

    监听 UDP 的进程（22 车格录制绑的 20778）不能用 port_open 判断——
    那个函数是 TCP 握手，UDP 永远探不通，会被误判成"没在跑"然后重复启动。
    """
    p = CHILDREN.get(name)
    return p is not None and p.poll() is None


def wait_port(port, seconds):
    end = time.time() + seconds
    while time.time() < end:
        if port_open(port):
            return True
        time.sleep(0.4)
    return False


def daemonize_stdio(prefix="sup"):
    """后台模式：把自己的输出改到日志文件，并且**真的把句柄换掉**。

    为什么要 dup2 而不是只改 sys.stdout：sys.stdout 换了，但 fd 1 还指着
    启动它的那个控制台/管道。结果就是
      · 启动器的管道一直等不到 EOF（会卡住）
      · 用户关掉那个黑窗口时，我们还握着它的句柄，写入会报错
    """
    os.makedirs(LOGDIR, exist_ok=True)
    path = os.path.join(LOGDIR, "%s_%s.log" % (prefix, time.strftime("%Y%m%d_%H%M%S")))
    fh = open(path, "w", encoding="utf-8", buffering=1)
    try:
        os.dup2(fh.fileno(), 1)
        os.dup2(fh.fileno(), 2)
    except Exception:
        pass
    sys.stdout = sys.stderr = fh
    return path


def pid_alive(pid):
    """Windows 上绝对不能用 os.kill(pid, 0) —— 那个会真的把进程杀掉，
    Python 的 os.kill 在 Windows 上除了两个 CTRL 事件以外全是 TerminateProcess。"""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    QUERY = 0x1000          # PROCESS_QUERY_LIMITED_INFORMATION
    STILL_ACTIVE = 259
    h = ctypes.windll.kernel32.OpenProcess(QUERY, False, int(pid))
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        return bool(ok) and code.value == STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def find_first(paths):
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


def open_log(name):
    """返回打开的文件对象（不是路径！spawn 要拿它当 stdout）"""
    os.makedirs(LOGDIR, exist_ok=True)
    path = os.path.join(LOGDIR, "%s_%s.log" % (name, time.strftime("%Y%m%d_%H%M%S")))
    fh = open(path, "w", encoding="utf-8", buffering=1)
    LOGS[name] = fh
    return fh


def spawn(name, cmd, env=None, cwd=None):
    """起一个没有窗口的子进程。

    默认输出进 logs/name_时间戳.log（后台跑，没人看控制台）。
    --console 时直接继承控制台，方便当场看它在说什么（这时不建空日志）。
    """
    try:
        # 子进程往 UTF-8 打开的文件里写，如果它自己用 GBK 输出，落盘就是乱码。
        # 实测过：日志里的中文全是乱码，等于白记。
        env = dict(env) if env else dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        p = subprocess.Popen(cmd, cwd=cwd or HERE, env=env,
                             stdin=subprocess.DEVNULL,
                             stdout=None if INHERIT else open_log(name),
                             stderr=subprocess.STDOUT,
                             creationflags=NO_WINDOW)
    except Exception as e:
        log("[%s] 起不来：%s" % (name, e))
        if name in LOGS:
            LOGS[name].write("起不来：%s\n" % e)
        return None
    CHILDREN[name] = p
    log("[%s] 已启动 PID %d%s" % (name, p.pid,
                                  "" if INHERIT else " → %s" % os.path.basename(LOGS[name].name)))
    return p


# ---------------------------------------------------------------- 三个服务

def _read_api_key():
    keyfile = os.path.join(HERE, "apikey.txt")
    if os.path.exists(keyfile):
        try:
            with open(keyfile, encoding="utf-8-sig") as f:
                for line in f:
                    if line.strip():
                        return line.strip()
        except OSError:
            pass
    return ""


def _gw_cli_env():
    """CLI 网关子进程的环境：剥掉宿主注入的 CODEBUDDY_*/WORKBUDDY_*，不带 API key。

    2026-12-26 实测：CLI 2.167.0 带着本机登录态能起 --serve（同款 /api/v1/runs
    接口 2~3 秒出字）。把 apikey.txt 塞进 CODEBUDDY_API_KEY 反而会被当作
    custom-token 判 401（12-09 那条老路）；宿主环境里的 CODEBUDDY_MCP_CONFIG
    之类也会把这个只读问答会话弄脏，所以整族剥掉、只留我们显式要的。
    """
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("CODEBUDDY_", "WORKBUDDY_"))}
    env["CODEBUDDY_GATEWAY_PASSWORD"] = GW_PASSWORD
    env["CODEBUDDY_INTERNET_ENVIRONMENT"] = os.getenv("F1_INTERNET_ENV", "internal")
    return env


def start_gateway():
    if port_open(GW_PORT):
        log("[网关] :%d 已经在跑，跳过" % GW_PORT)
        return True

    key = _read_api_key()
    direct = os.path.join(HERE, "ai_direct.py")

    # 2026-12-26 起优先 CLI 带本机登录态（不管 apikey.txt 有没有都先试它）；
    # 找不到 node/入口、或 12 秒内端口没起来，再退回 ai_direct（用 apikey.txt）。
    #
    # 同日 MCP 实测结论（plan 模式拿不到 MCP 工具，别再改回 plan）：
    #   · --permission-mode plan 用的 Plan agent 固定 grantMcpAccess=false，MCP 工具不给
    #   · 默认 MCP 工具走"延迟加载"（ToolSearch/DeferExecuteTool），--tools "" 下摸不到
    #   · CODEBUDDY_DEFER_TOOL_LOADING=0 + dontAsk + --tools "" + --mcp-config 才行：
    #     内置 Bash/Write/Edit/Read 全关，模型只能调 mcp_tools.py 里列的只读工具
    entry = find_first(GW_ENTRY_CANDIDATES)
    node = find_first(NODE_CANDIDATES)
    if entry and node:
        ai_dir = os.path.join(RUNDIR, "ai")
        try:
            os.makedirs(ai_dir, exist_ok=True)
        except OSError:
            ai_dir = None
        mcp_cfg = None
        try:
            import mcp_tools
            mcp_cfg = mcp_tools.write_config(os.path.join(ai_dir or HERE, "mcp_f1.json"))
        except Exception as e:
            log("[网关] MCP 工具配置没写成（退回只读问答）：%s" % str(e)[:80])
        env = _gw_cli_env()
        cmd = [node, entry, "--serve", "--port", str(GW_PORT),
               "--session-id", GW_SESSION, "--model", GW_MODEL]
        if mcp_cfg:
            env["CODEBUDDY_DEFER_TOOL_LOADING"] = "0"
            cmd += ["--permission-mode", "dontAsk", "--tools", "",
                    "--mcp-config", mcp_cfg, "--strict-mcp-config"]
        else:
            cmd += ["--permission-mode", "plan", "--tools", "Read"]
        if spawn("gateway", cmd, env, cwd=ai_dir) is not None \
                and wait_port(GW_PORT, 12):
            log("[网关] CLI 已就绪（本机登录态，%s，模型 %s）"
                % ("只读 MCP 工具 f1tools" if mcp_cfg else "只读 plan", GW_MODEL))
            return True
        p = CHILDREN.get("gateway")
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
        log("[网关] CLI 没起来（没登录？跑一次 codebuddy 里 /login），改试直连")
    else:
        log("[网关] 找不到 node 或 codebuddy 入口，跳过 CLI，试直连")

    # 直连：只需 apikey.txt，不依赖登录态；也作为 CLI 起不来时的兜底。
    if key and os.path.exists(direct):
        if spawn("gateway", [sys.executable, "-u", direct,
                             "--port", str(GW_PORT)]) is not None:
            return True
        log("[网关] 直连网关没起来")
    if not key:
        log("[网关] apikey.txt 是空的，直连兜底也没有（AI 问答不可用，本地规则照常）")
    return False


def game_udp_port():
    """读游戏 XML 里的 <udp port="...">，读不到返回 None。

    用途只有一个：判断 MOZA 是不是在"前置"（游戏直接发给 MOZA）。
    是的话桥绝不能再往 MOZA 转发 —— 否则 MOZA 把它收到的包再转回 20777，
    桥又转回去，绕成环，转速灯乱闪（2026-12-10 就是这么闪的）。
    """
    home = os.path.expanduser("~")
    for base in (os.path.join(home, "Documents"),
                 os.path.join(home, "OneDrive", "Documents"),
                 os.path.join(home, "OneDrive", "文档"),
                 os.path.join(home, "文档")):
        path = os.path.join(base, "My Games", "F1 25", "hardwaresettings",
                            "hardware_settings_config.xml")
        try:
            raw = open(path, "rb").read()
        except OSError:
            continue
        m = re.search(rb'<udp\b[^>]*port="(\d+)"', raw)
        if m:
            return m.group(1).decode()
    return None


def game_udp_broadcast():
    """游戏 XML 里 <udp broadcast="true"> 吗？读不到当 False。"""
    home = os.path.expanduser("~")
    for base in (os.path.join(home, "Documents"),
                 os.path.join(home, "OneDrive", "Documents"),
                 os.path.join(home, "OneDrive", "文档"),
                 os.path.join(home, "文档")):
        path = os.path.join(base, "My Games", "F1 25", "hardwaresettings",
                            "hardware_settings_config.xml")
        try:
            raw = open(path, "rb").read()
        except OSError:
            continue
        m = re.search(rb'<udp\b[^>]*broadcast="(true|false)"', raw)
        if m:
            return m.group(1) == b"true"
    return False


def start_bridge():
    if port_open(BR_PORT):
        log("[桥] :%d 已经在跑，跳过" % BR_PORT)
        return True
    # 不再加 --tray：界面已经由 panel.py 统一管，多一个托盘图标只是干扰。
    # 输出由 spawn() 重定向到 logs/bridge_*.log。
    # 🔴 2026-12-09 改：MOZA 目前放在前置（游戏 → 22028 MOZA → 转发 20777 → 桥）。
    # 桥就只负责收 20777、再转一份 20778 给车格录制；千万不能再往 MOZA 的端口转发，
    # 否则 MOZA→桥→MOZA 绕成环，转速灯会抖、CPU 也白烧。
    # 想回到「桥在前」（游戏 → 20777 桥 → 转发 MOZA），设环境变量 F1_MOZA_PORT=22028，
    # 桥会自动多一档转发，游戏端口也要改回 20777。
    fwd = ["--forward", "127.0.0.1:%d" % GRID_PORT]
    extra = []
    # 🔴 2026-12-10（broadcast-mode 分支）：广播优先。
    #    游戏 broadcast=true 时，MOZA 和桥各自绑 20777 收广播，桥不用转发给 MOZA；
    #    设 F1_BROADCAST=1 启用。这时绝不能再往 MOZA 转发 —— 否则它收到两份包。
    gp = game_udp_port()
    if game_udp_broadcast() and gp:
        # 🔴 2026-12-10 晚：广播模式以**游戏 XML 为准**，不再靠环境变量。
        #    广播包只会投递给绑 0.0.0.0 且端口相同的套接字，所以必须
        #    --listen <游戏端口> + --broadcast（bridge 内部会强制 0.0.0.0）。
        #    实测：合成广播包发到 255.255.255.255:22028，桥 20/20 全收到。
        extra += ["--broadcast", "--listen", gp]
        log("[桥] 广播模式：游戏发广播到 :%s，本桥与 MOZA 各收一份，不转发" % gp)
        return spawn("bridge", [sys.executable, os.path.join(HERE, "bridge.py"),
                                "--voice", "--record"] + extra + fwd) is not None
    if os.getenv("F1_BROADCAST", "").strip().lower() in ("1", "true", "yes", "on"):
        # 🔴 2026-12-10 晚：这条分支当天下午加的，**没做过端到端验证**，而且它有两个前提：
        #    ① 游戏 XML 里 broadcast="true"（set-port.py 改不了这个字段，得手改）；
        #    ② Pit House 的监听端口也要跟着改成同一个口。
        #    任何一条没做，桥就一条包都收不到。现在固定走 MOZA 前置，别再自动切广播。
        log("[桥] F1_BROADCAST 已忽略：广播模式未验证，固定走 MOZA 前置（游戏→22028→转发20777）")
    else:
        moza = os.getenv("F1_MOZA_PORT", "").strip()
        if moza.isdigit():
            # 🔴 2026-12-10：护栏。环境变量可能是"桥在前"时代的遗留，而游戏早就改成
            #    直接发 MOZA 了 —— 那种情况下再转发就是环，灯会乱闪。以游戏 XML 为准。
            if game_udp_port() == moza:
                log("[桥] 游戏已在直接发给 MOZA(:%s)，忽略 F1_MOZA_PORT，不再转发（防环）" % moza)
            else:
                fwd = ["--forward", "127.0.0.1:" + moza] + fwd
                log("[桥] 另外往 MOZA 转发一份 → 127.0.0.1:%s" % moza)
    return spawn("bridge", [sys.executable, os.path.join(HERE, "bridge.py"),
                            "--voice", "--record"] + extra + fwd) is not None


def start_replaycap():
    """22 车格录制：桥已经把包转发到 GRID_PORT，这里绑住它落盘。

    只录不做分析（分析在赛后离线跑），所以给 --seconds 0 一直录到进程被杀。
    输出 trace/grid_<时间戳>.jsonl，和 bridge 的 trace_*.jsonl 分开放。
    """
    if alive("grid"):
        log("[格] 已经在跑，跳过")
        return True
    out = os.path.join(HERE, "trace", "grid_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))
    return spawn("grid", [sys.executable, "-u", os.path.join(HERE, "replaycap.py"),
                          "--port", str(GRID_PORT), "--hz", "20",
                          "--seconds", "0", "--out", out]) is not None


def read_ptt_button():
    """ptt.txt 里存着"说话键"是方向盘第几号按钮（wheel.py --pick 写的）。
    没有这个文件就走唤醒词（工程师 / 无线电 / 助手）。"""
    path = os.path.join(HERE, "ptt.txt")
    try:
        with open(path, encoding="utf-8") as f:
            n = int(f.read().strip())
        return n if 1 <= n <= 32 else None
    except Exception:
        return None


def joystick_ready():
    """方向盘在不在（listen.py 启动时用 wheel.devices() 做同一判断）。

    找不到它 listen.py 会自己退回唤醒词模式（一直开着麦，等「工程师 / 无线电」）。
    2026-12-27 15:33 就是：配了 23 号键但 Pit House 没开，面板照着 ptt.txt 报了
    "按键说话"，实际那节跑的是唤醒词 —— 用户以为不按键就不听，被坑了一整节。"""
    try:
        import wheel
        return bool(wheel.devices())
    except Exception:
        return False


def voice_trigger_hint():
    """给面板那句"现在就能…"用：说的是语音进程真正会走的触发方式。"""
    btn = read_ptt_button()
    if btn and joystick_ready():
        return "现在就能按方向盘 %d 号键说「video check」或「无线电检查」" % btn
    if btn:
        return ("方向盘还没上线（Pit House 开着了吗？）—— 语音在等它，连上后按 %d 号键"
                "说话；在那之前不开麦" % btn)
    return "语音在唤醒词模式：叫「工程师」或「无线电」再说问题"


VOICE_PID = os.path.join(RUNDIR, "voice.pid")


def start_voice():
    # 语音只能有一个：两个 listen.py 会抢同一个麦克风，抢到的那个把另一个饿死
    try:
        old = int(open(VOICE_PID, encoding="utf-8").read().strip())
        if pid_alive(old):
            log("[语音] 已经有一个在跑（PID %d），跳过" % old)
            return True
    except Exception:
        pass

    vpy = os.path.join(HERE, ".venv", "Scripts", "python.exe")
    if not os.path.exists(vpy):
        log("[语音] 没有 .venv，退回 voice.py 的旧引擎")
        return spawn("voice", [sys.executable, os.path.join(HERE, "voice.py"),
                              "--always-listen"]) is not None
    if not os.path.exists(os.path.join(HERE, "listen.py")):
        log("[语音] 找不到 listen.py")
        return False
    # -u：无缓冲。不然日志文件里要等缓冲区满了才有字，看起来像"它没启动"
    cmd = [vpy, "-u", os.path.join(HERE, "listen.py")]
    btn = read_ptt_button()
    if btn:
        cmd += ["--ptt-button", str(btn)]
        if joystick_ready():
            log("[语音] 触发方式：方向盘 %d 号键（ptt.txt）" % btn)
        else:
            log("[语音] ⚠ 配了 %d 号键，但现在没找到方向盘（Pit House 没开？）"
                "—— 语音先等它：连上后按 %d 号键说话，在那之前不开麦（不退回唤醒词）" % (btn, btn))
    else:
        log("[语音] 触发方式：唤醒词（想改成按键：双击 pick-button.cmd）")
    p = spawn("voice", cmd)
    if p is not None:
        try:
            os.makedirs(RUNDIR, exist_ok=True)
            with open(VOICE_PID, "w", encoding="utf-8") as f:
                f.write(str(p.pid))
        except OSError:
            pass
    return p is not None


# ---------------------------------------------------------------- 生命周期

def stop_all(reason=""):
    if reason:
        log("正在停止：%s" % reason)
    for name, p in list(CHILDREN.items()):
        if p.poll() is not None:
            continue
        try:
            p.terminate()
        except Exception:
            pass
    # 给它们几秒钟体面退出（桥要 flush 逐帧文件）
    end = time.time() + 6
    while time.time() < end:
        if all(p.poll() is not None for p in CHILDREN.values()):
            break
        time.sleep(0.3)
    for name, p in list(CHILDREN.items()):
        if p.poll() is None:
            log("[%s] 不理 terminate，强杀" % name)
            try:
                p.kill()
            except Exception:
                pass
    for fh in LOGS.values():
        try:
            fh.close()
        except Exception:
            pass
    for path in (PIDFILE, STATUS):
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        os.remove(STOPFLAG)
    except OSError:
        pass
    log("全部已停止")


def main():
    ap = argparse.ArgumentParser(description="F1 后台总管：网关 + 桥 + 语音一次全起")
    ap.add_argument("--console", action="store_true", help="前台跑，直接看日志（默认后台）")
    ap.add_argument("--no-gateway", action="store_true")
    ap.add_argument("--no-bridge", action="store_true")
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--check", action="store_true", help="只看现在有没有在跑")
    args = ap.parse_args()

    global INHERIT
    INHERIT = bool(args.console)

    if args.check:
        print("网关 :%-5d %s" % (GW_PORT, "在跑" if port_open(GW_PORT) else "没跑"))
        print("桥   :%-5d %s" % (BR_PORT, "在跑" if port_open(BR_PORT) else "没跑"))
        if os.path.exists(PIDFILE):
            print("总管 PID %s" % open(PIDFILE, encoding="utf-8").read().strip())
        else:
            print("总管 没在跑")
        return 0

    os.makedirs(RUNDIR, exist_ok=True)
    if not args.console:
        daemonize_stdio()          # 后台跑：自己的输出进 logs/sup_*.log
    try:
        os.remove(STOPFLAG)
    except OSError:
        pass

    if os.path.exists(PIDFILE):
        try:
            old = int(open(PIDFILE, encoding="utf-8").read().strip())
        except (OSError, ValueError):
            old = 0
        if old and pid_alive(old):
            log("已经有一个总管在跑（PID %d），这次不动" % old)
            return 0

    with open(PIDFILE, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    log("====== F1 后台启动 ======")
    status("starting")
    ok_any = False

    if not args.no_gateway:
        status("gateway")
        start_gateway()

    if not args.no_bridge:
        status("bridge")
        start_bridge()
        if wait_port(BR_PORT, 20):
            log("[桥] :%d 就绪" % BR_PORT)
        else:
            log("[桥] !! :%d 20 秒还没就绪，看 logs/bridge_*.log" % BR_PORT)

    if not args.no_voice:
        # 语音启动时会探一次网关，所以要等网关真的在监听
        if not args.no_gateway and not port_open(GW_PORT):
            status("waiting-gateway")
            if wait_port(GW_PORT, 30):
                log("[网关] :%d 就绪" % GW_PORT)
            else:
                log("[网关] !! 30 秒没就绪，语音将以「只用本地规则」启动")
        status("voice")
        if start_voice():
            ok_any = True

    ready = (port_open(BR_PORT) or args.no_bridge) and (port_open(GW_PORT) or args.no_gateway)
    status("ready" if ready else "partial")
    log("====== 启动完成（%s）======" % ("全部就绪" if ready else "部分就绪，看上面的告警"))
    log("  收包/面板  http://127.0.0.1:%d/" % BR_PORT)
    log("  日志        %s" % LOGDIR)
    log("  停止        双击 stop-all.cmd")

    # ---------------------------------------------------------- 守护循环
    gateway_restarts = 0
    try:
        while True:
            time.sleep(0.8)
            if os.path.exists(STOPFLAG):
                stop_all("收到 stop.flag")
                return 0
            for name, p in list(CHILDREN.items()):
                rc = p.poll()
                if rc is None:
                    continue
                log("[%s] 退出了（退出码 %s）" % (name, rc))
                CHILDREN.pop(name, None)
                if name == "bridge":
                    stop_all("桥没了，语音和网关也没意义")
                    return 0
                if name == "gateway" and gateway_restarts < 3 and not args.no_gateway:
                    gateway_restarts += 1
                    log("[网关] 2 秒后重启（第 %d 次）" % gateway_restarts)
                    time.sleep(2)
                    start_gateway()
    except KeyboardInterrupt:
        stop_all("Ctrl+C")
        return 0


if __name__ == "__main__":
    sys.exit(main())
