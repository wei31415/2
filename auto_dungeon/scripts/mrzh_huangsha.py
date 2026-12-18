#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""明日之后 · 黄沙戈壁 副本自动化（分层任务状态机）

用法:
  python mrzh_huangsha.py --scan        # 只扫描并列出场景角色（找 NPC/怪）
  python mrzh_huangsha.py --stage 1     # 执行指定阶段
  python mrzh_huangsha.py               # 自动从当前阶段往下跑（目前只实现了 1）

阶段（来自《黄沙戈壁自动化项目目标》）:
  0  开场：minitouch 往前走 3s，把大号和小号分开（防相机/定位认错）
  1  第一个 NPC：拉扎罗夫 n_1010 —— 寻路过去 + 对话
  2  清 6 个怪（寻路到指定点再打）
  3  去指定点等 15 怪刷新并清掉
  ...  （其余阶段后续按文档逐层实现）
"""
import os, sys, time, math, json, subprocess, importlib.util, re, threading, struct

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("mrzh_auto_aim", os.path.join(HERE, "mrzh_auto_aim.py"))
maa = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(maa)

PY = r"C:\Users\ADMIN\.dsh\dsh-runtimes\dsh-next-primary-runtime\dependencies\python\python.exe"
PSH = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
HELPER = os.path.join(HERE, "mrzh_ocr_helper.py")
KC = os.path.join(HERE, "明日之后-禁区巡航-副本", "mrzh-tools")
OCR_PS1 = os.path.join(KC, "ocr.ps1")
INPUT_PS1 = os.path.join(KC, "input_helper.ps1")

NPC1_NAME = "n_1010"      # 拉扎罗夫
LOG_PATH = os.path.join(HERE, "mrzh_huangsha.log")
DISPLAY_ID = None


def log(*a):
    s = " ".join(str(x) for x in a)
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), s)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


# ---------------- 显示/截图/OCR ----------------
def get_display_id():
    out = subprocess.run([maa.ADB, "-s", maa.DEV, "shell", "dumpsys SurfaceFlinger --display-id"],
                         capture_output=True, timeout=30).stdout.decode("latin1", "ignore")
    cands = []
    for ln in out.splitlines():
        if "mumuscreen" in ln:
            parts = ln.split()
            try:
                did = parts[1]
                name = parts[-1].split('"')[1]
                cands.append((name, did))
            except Exception:
                pass
    for name, did in cands:
        if name == "mumuscreen001":
            return did
    return cands[-1][1] if cands else None


def shot(path=None):
    p = subprocess.run([maa.ADB, "-s", maa.DEV, "exec-out", "screencap", "-p", "-d", DISPLAY_ID],
                       capture_output=True, timeout=60)
    b = p.stdout
    i = b.find(b"\x89PNG\r\n\x1a\n")
    if i < 0:
        return None
    path = path or os.path.join(os.environ["TEMP"], "hs_shot.png")
    with open(path, "wb") as f:
        f.write(b[i:])
    return path


def ocr_crop(png, box, scale=3, tag="t"):
    """裁剪 box=(x0,y0,x1,y1)（1920x1080 像素坐标）放大后 OCR，返回 [{text,x,y}]（x/y 为原图坐标）。"""
    out = os.path.join(os.environ["TEMP"], "hs_ocr_%s.png" % tag)
    try:
        subprocess.run([PY, HELPER, "crop", png] + [str(v) for v in box] + [str(scale), out],
                       capture_output=True, timeout=30)
        if not os.path.exists(out):
            return []
        r = subprocess.run([PSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", OCR_PS1, out],
                           capture_output=True, timeout=90).stdout.decode("utf-8", "ignore")
    except Exception:
        return []
    for ln in r.splitlines():
        ln = ln.strip()
        if ln.startswith("[{") or ln.startswith("{"):
            try:
                arr = json.loads(ln)
                if isinstance(arr, dict):
                    arr = [arr]
            except Exception:
                return []
            res = []
            for o in arr:
                res.append({"text": o.get("text", "").replace(" ", ""),
                            "x": box[0] + o.get("cx", 0) / scale,
                            "y": box[1] + o.get("cy", 0) / scale})
            return res
    return []


def hp_green(png):
    try:
        r = subprocess.run([PY, HELPER, "hp", png], capture_output=True, timeout=30)
        return float(r.stdout.decode().strip())
    except Exception:
        return -1.0


# ---------------- 键盘（F 推进对话，走 Windows keybd_event） ----------------
class Kbd:
    def __init__(self):
        self.p = None

    def start(self):
        try:
            self.p = subprocess.Popen([PSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", INPUT_PS1],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="ignore")
            t0 = time.time()
            while time.time() - t0 < 8:
                ln = self.p.stdout.readline()
                if "READY" in ln:
                    break
            self.send("FOCUS")
            time.sleep(0.2)
            return True
        except Exception:
            return False

    def send(self, cmd):
        try:
            self.p.stdin.write(cmd + "\n"); self.p.stdin.flush()
        except Exception:
            pass

    def tap_f(self):
        self.send("TAP 46")

    def close(self):
        try:
            self.send("QUIT"); self.p.kill()
        except Exception:
            pass


# ---------------- PC 客户端窗口（lifeafter.exe）输入：PostMessageW 鼠标消息（需管理员） ----------------
try:
    import ctypes
    import ctypes.wintypes as _wt
    _u32 = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    try:
        _u32.PostMessageW.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
        _u32.PostMessageW.restype = _wt.BOOL
        _u32.GetClientRect.argtypes = [_wt.HWND, ctypes.POINTER(_wt.RECT)]
        _u32.GetClientRect.restype = _wt.BOOL
    except Exception:
        pass
except Exception:
    _u32 = None

PC_WIN_CLASS = "G66Win32Window"
PC_TITLE_KEY = "明日之后"
G_PC_WINS = {}


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def list_pc_windows():
    """枚举 lifeafter PC 客户端窗口（可见、class G66Win32Window、标题含 明日之后）。"""
    if _u32 is None:
        return []
    res = []
    EP = ctypes.WINFUNCTYPE(_wt.BOOL, _wt.HWND, _wt.LPARAM)

    def cb(h, l):
        try:
            if _u32.IsWindowVisible(h):
                b = ctypes.create_unicode_buffer(512); _u32.GetWindowTextW(h, b, 512)
                if PC_TITLE_KEY in b.value and " - " in b.value:
                    c = ctypes.create_unicode_buffer(128); _u32.GetClassNameW(h, c, 128)
                    if c.value == PC_WIN_CLASS:
                        pid = _wt.DWORD(); _u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                        res.append({"hwnd": int(h), "title": b.value, "pid": pid.value})
        except Exception:
            pass
        return True

    _u32.EnumWindows(EP(cb), 0)
    return res


class PcMT:
    """PC 客户端窗口的触摸输入（PostMessageW 鼠标消息，必须管理员权限）。
    坐标归一化 0..1（按窗口客户区 px 换算）。"""
    STICK_ANCHOR = (0.26, 0.73)     # 摇杆锚点
    STICK_RUN_N = 0.33              # 跑：归一化高度（540*0.33≈178px）
    STICK_WALK_N = 0.083            # 走：45px/540
    FIRE_BTN = (0.894, 0.811)       # 开火键（白色子弹图标）
    AMMO_BOX = (0.923, 0.935)       # 右下弹药箱按钮
    WM_MOUSEMOVE = 0x0200
    WM_LBUTTONDOWN = 0x0201
    WM_LBUTTONUP = 0x0202

    def __init__(self, hwnd, title=""):
        self.hwnd = hwnd; self.title = title
        self.is_down = False; self.last = (0.5, 0.5)

    def client_size(self):
        r = _wt.RECT()
        ok = _u32.GetClientRect(self.hwnd, ctypes.byref(r))
        return (r.right, r.bottom) if ok and r.right > 0 else (960, 540)

    def _lp(self, nx, ny):
        cw, ch = self.client_size()
        x = max(0, min(cw - 1, int(round(nx * cw))))
        y = max(0, min(ch - 1, int(round(ny * ch))))
        return (y << 16) | (x & 0xFFFF)

    def _post(self, msg, wp, nx, ny):
        ok = bool(_u32.PostMessageW(self.hwnd, msg, wp, self._lp(nx, ny)))
        if not ok:
            log("  [PC] PostMessage 失败 hwnd=0x%x msg=0x%x（需管理员权限运行）" % (self.hwnd, msg))
        return ok

    def move(self, nx, ny):
        self.last = (nx, ny)
        return self._post(self.WM_MOUSEMOVE, 0, nx, ny)

    def down(self, nx=None, ny=None):
        if nx is not None:
            self.move(nx, ny)
        self.is_down = True
        return self._post(self.WM_LBUTTONDOWN, 0x0001, self.last[0], self.last[1])

    def up(self):
        self.is_down = False
        return self._post(self.WM_LBUTTONUP, 0, self.last[0], self.last[1])

    def tap(self, nx, ny, hold_ms=60):
        self.move(nx, ny); time.sleep(0.02)
        self.down(); time.sleep(hold_ms / 1000.0); self.up()
        return True

    def drag(self, x0, y0, x1, y1, dur=0.3, steps=12, hold=0.0):
        self.move(x0, y0); time.sleep(0.01)
        self.down(); time.sleep(0.02)
        for i in range(1, steps + 1):
            f = i / float(steps)
            self.move(x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
            time.sleep(max(0.0, dur / steps))
        if hold > 0:
            time.sleep(hold)
        self.up()
        return True

    def stick(self, phi_deg, run=False):
        """推摇杆：phi=0=屏幕正上=相机前方；run=True 拉满奔跑。"""
        ax, ay = self.STICK_ANCHOR
        n = self.STICK_RUN_N if run else self.STICK_WALK_N
        rad = math.radians(phi_deg)
        tx = ax + math.sin(rad) * n * (540.0 / 960.0)
        ty = ay - math.cos(rad) * n
        if not self.is_down:
            self.move(ax, ay); time.sleep(0.02); self.down()
        self.move(tx, ty)
        return True

    def stick_off(self):
        if self.is_down:
            return self.up()
        return True

    def fire_tap(self, hold_ms=60):
        return self.tap(self.FIRE_BTN[0], self.FIRE_BTN[1], hold_ms)

    def swipe(self, dx_px, dy_px=0.0, dur=0.12, steps=5):
        """滑屏转视角：屏幕中部按下 → 拖 dx_px（客户区像素）→ 抬起。"""
        cw, ch = self.client_size()
        x0, y0 = 0.42, 0.45
        x1 = max(0.02, min(0.98, x0 + dx_px / float(cw)))
        y1 = max(0.05, min(0.95, y0 + dy_px / float(ch)))
        return self.drag(x0, y0, x1, y1, dur=dur, steps=steps)


def map_pc_alts(pid, base, regs, cam):
    """大号定位相机后：逐个 PC 窗口推摇杆走一下，看内存里哪个玩家坐标变了，
    把窗口和玩家对象 id 对上号。返回 {player_id: {"hwnd","title","mt"}}。"""
    wins = list_pc_windows()
    log(">>> PC: 枚举到 %d 个 lifeafter 窗口 %s" % (len(wins), [w["title"] for w in wins]))
    if not wins:
        return {}
    if not is_admin():
        log(">>> PC: [警告] 当前不是管理员，PostMessageW 可能被 UIPI 拦（WinError 5）")
    sc = classify(pid, base, regs, cam)
    pos0 = {p["id"]: p["pos"] for p in sc["players"] if p.get("pos")}
    mapping = {}
    for w in wins:
        pm = PcMT(w["hwnd"], w["title"])
        log(">>> PC 窗口 %s (hwnd=0x%x) → 推摇杆走一下 …" % (w["title"], w["hwnd"]))
        pm.stick(0.0, run=False); time.sleep(0.8); pm.stick_off(); time.sleep(1.0)
        sc2 = classify(pid, base, regs, cam)
        moved = []
        for p in sc2["players"]:
            old = pos0.get(p["id"])
            if old is not None and p.get("pos") is not None:
                d = maa.dist2d(old, p["pos"])
                if d > 1.0:   # 米：走 0.8s 会走 3~6m
                    moved.append((p, d))
        for p, d in moved:
            pos0[p["id"]] = p["pos"]
        if len(moved) == 1:
            p, d = moved[0]
            mapping[p["id"]] = {"hwnd": w["hwnd"], "title": w["title"], "mt": pm}
            log("    → 玩家 0x%04x 移动 %.1fm → 该窗口 = 0x%04x" % (p["id"], d, p["id"]))
        elif not moved:
            log("    没有玩家移动 → 窗口 %s 映射失败" % w["title"])
        else:
            log("    多个玩家动了 %s → 无法分辨" % ["0x%04x" % p["id"] for p, d in moved])
    log(">>> PC 窗口映射结果: %s" % {("0x%04x" % k): v["title"] for k, v in mapping.items()})
    return mapping


PC_ALT_ENGAGE_M = 25.0
PC_ALT_KITE_M = 6.5
PC_ALT_YAW_GAIN = 0.2396   # °/px（960 客户区，实测 96px→23.0°）
PC_ALT_TOL_DEG = 2.5
PC_ALT_FIRE_GAP = 0.5


def pc_player_yaw(pid, player):
    """角色朝向：节点旋转矩阵第 3 行 → yaw（与相机 yaw 同公式，随转镜头变化）。"""
    nb = maa.kread(pid, player["node"] + 0x10, 0x50)
    if len(nb) != 0x50:
        return None
    r2 = struct.unpack_from("<3f", nb, 0x18 + 24)
    return math.degrees(math.atan2(r2[0], r2[2]))


def pc_alt_team(pid, cam, stop):
    """PC 小号协同战斗线程：共享内存扫描（玩家+怪），按每个小号自己的 yaw 算视角误差 →
    滑屏转视角（PostMessage）→ 对齐后 0.5s 点一次开火键；怪贴脸（<6.5m）先摇杆后撤。
    注意：单鼠标只有一套按下状态，后撤时不瞄准不开火（时间片轮换）。"""
    last_scan = 0.0; players = {}; monsters = []; last_fire = {}
    while not stop.is_set() and G_PC_WINS:
        try:
            now = time.time()
            if now - last_scan > 1.2:
                last_scan = now
                sc = classify(pid, G_BASE, G_REGS, cam)
                players = {p["id"]: p for p in sc["players"]}
                monsters = list(sc["monsters"])
            for pidx, win in list(G_PC_WINS.items()):
                p = players.get(pidx); pm = win["mt"]
                if p is None:
                    continue
                ppos = maa.read_node_pos(pid, p)
                if ppos is None:
                    continue
                yaw = pc_player_yaw(pid, p)
                if yaw is None:
                    continue
                if not monsters:
                    pm.stick_off(); continue
                tgt = min(monsters, key=lambda m: maa.dist2d(m["pos"], ppos))
                tdist = maa.dist2d(tgt["pos"], ppos)
                if tdist > PC_ALT_ENGAGE_M:
                    pm.stick_off(); continue
                tp = maa.aim_point(pid, tgt) or tgt["pos"]
                if tdist < PC_ALT_KITE_M:
                    away = math.degrees(math.atan2(ppos[0] - tp[0], ppos[2] - tp[2]))
                    phi = maa.norm(away - yaw)
                    pm.stick(phi, run=(tdist < 3.0))
                    continue
                if pm.is_down:
                    pm.stick_off()
                bearing = math.degrees(math.atan2(tp[0] - ppos[0], tp[2] - ppos[2]))
                err = maa.norm(bearing - yaw)
                if abs(err) > PC_ALT_TOL_DEG:
                    dx_px = max(-260.0, min(260.0, err / PC_ALT_YAW_GAIN))
                    pm.swipe(dx_px, 0.0)
                elif now - last_fire.get(pidx, 0.0) > PC_ALT_FIRE_GAP:
                    pm.fire_tap(60)
                    last_fire[pidx] = now
            time.sleep(0.1)
        except Exception:
            import traceback
            log("[错误] pc_alt_team: " + traceback.format_exc())
            time.sleep(0.5)
    for win in G_PC_WINS.values():
        try:
            win["mt"].stick_off()
        except Exception:
            pass


def mt_tap(mt, sx, sy, ms=80):
    with mt.lock:
        if not mt._ensure():
            return False
        try:
            r = maa.raw_xy(int(sx), int(sy))
            mt.s.sendall(("d 2 %d %d 50\nc\n" % r).encode())
            time.sleep(max(10, ms) / 1000.0)
            mt.s.sendall(b"u 2\nc\n")
            return True
        except Exception:
            mt._drop()
            return False


# ---------------- 场景识别 ----------------
MAIN_FILE = os.path.join(HERE, "mrzh_huangsha_main.json")


def _load_main():
    try:
        with open(MAIN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_main(pid, mid):
    try:
        with open(MAIN_FILE, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "main": mid}, f)
    except Exception:
        pass


def classify(pid, base, regs, cam):
    """返回 dict: chars, main(玩家), npcs(list), monsters(list), camst
    主号判定：优先沿用记录的主号 id（同 pid 有效时）；否则取离相机最近的 player 并记录。"""
    chars = maa.scan_chars(pid, base, regs)
    camst = maa.cam_read(pid, cam)
    cpos = camst["pos"] if camst else (0, 0, 0)
    for c in chars:
        mp = maa.model_path(pid, c)
        c["model"] = mp
        c["name"] = maa.monster_name(mp)
        c["dcam"] = math.hypot(c["pos"][0] - cpos[0], c["pos"][2] - cpos[2]) / 10.0
    players = [c for c in chars if "\\players\\" in c["model"].lower()]
    players.sort(key=lambda c: c["dcam"])
    main = None
    km = _load_main()
    if km.get("pid") == pid and km.get("main") is not None:
        for c in players:
            if c["id"] == km.get("main"):
                main = c
                break
    if main is None:
        main = players[0] if players else None
        if main is not None:
            _save_main(pid, main["id"])
    elif players and main is not players[0]:
        log("  [主号] 沿用记录的主号 0x%04x（它离相机 %.1fm；更近的 0x%04x 是 %.1fm，未采用）" % (
            main["id"], main["dcam"], players[0]["id"], players[0]["dcam"]))
    npcs = [c for c in chars if c is not main and (c["name"].lower().startswith(("n_", "npc")) or "npc" in c["model"].lower())]
    mons = [c for c in chars if c is not main and c not in npcs and maa.is_combat_target(c["name"], c["model"])]
    return {"chars": chars, "main": main, "npcs": npcs, "monsters": mons, "camst": camst, "players": players}


def print_scene(sc, main_pos=None):
    log("---- 场景 ----")
    for c in sc["chars"]:
        d = ""
        if main_pos:
            d = " dmain=%.1fm" % (math.hypot(c["pos"][0] - main_pos[0], c["pos"][2] - main_pos[2]) / 10.0)
        log("  0x%04x %-16s pos=(%.1f,%.1f,%.1f)m size=%.1f/%.1f/%.1f%s %s" % (
            c["id"], c["name"], c["pos"][0] / 10, c["pos"][1] / 10, c["pos"][2] / 10,
            c["size"][0], c["size"][1], c["size"][2], d, c["model"]))
    log("  主号: %s  小号: %d  NPC: %s  怪物: %d" % (
        ("0x%04x" % sc["main"]["id"]) if sc["main"] else None,
        len(sc["players"]) - 1,
        [("%s@0x%04x" % (n["name"], n["id"])) for n in sc["npcs"]],
        len(sc["monsters"])))


# ---------------- 寻路移动 ----------------
def build_nav():
    pts = maa.load_points()
    try:
        st = os.stat(maa.route_path()); sig = "%d|%d" % (st.st_size, int(st.st_mtime))
    except Exception:
        sig = ""
    nav = maa.load_or_build_nav(pts, sig)
    log("导航图: %d 关键点 / %d 边 / %d 连通块  面包屑 %d 个" % (
        len(nav["nodes"]), len(nav["ids"]), nav["ncomp"], len(pts)))
    return nav


G_HP_EVENT = threading.Event()


def hp_dialog_watch(stop_ev):
    """后台盯左上角血条：消失（占比<0.5%）→ 置 G_HP_EVENT（寻路时视为已进 NPC 对话）。
    放到独立线程里截图/识别，避免阻塞 walk_to 的走位循环。"""
    while not stop_ev.is_set():
        try:
            png = shot()
            if png and hp_green(png) < 0.5:
                G_HP_EVENT.set()
                return
        except Exception:
            pass
        stop_ev.wait(0.8)


def walk_to(pid, cam, mt, player, tx_units, tz_units, nav, arrive_m=1.2, timeout=90.0, hp_break=False):
    """寻路走到 (tx_units, tz_units)（0.1m 单位）。自动寻路 + 纯追踪 + 纯追踪末尾直接对准目标。"""
    target = (tx_units, 0.0, tz_units)
    ppos = maa.read_node_pos(pid, player)
    if ppos is None:
        log("  走路: 玩家节点读不到"); return False
    pn, pd = maa.nav_nearest(nav, ppos)
    gn, gd = maa.nav_nearest(nav, target)
    if nav["comp"][pn] != nav["comp"][gn]:
        log("  走路: 目标不在同一连通块 (%s vs %s)" % (nav["comp"][pn], nav["comp"][gn])); return False
    path = maa.nav_astar(nav, pn, gn)
    if not path:
        log("  走路: A* 失败"); return False
    route = maa.nav_simplify(nav, path)
    log("  走路: A* %d 关键点 → 抽稀 %d 点，目标 (%.1f,%.1f)m，现在 (%.1f,%.1f)m" % (
        len(path), len(route), tx_units / 10, tz_units / 10, ppos[0] / 10, ppos[2] / 10))
    ri = 0
    yaw_per_px = maa.YAW_PER_PX
    last_p = None; stuck_t = time.time(); last_log = 0.0
    stuck_n = 0
    last_hp = 0.0
    t0 = time.time()
    ok = False
    while time.time() - t0 < timeout:
        if RELOAD_FLAG.is_set():
            mt.stick_off()
            log("  [走路] 监控标志：备弹不足 → 中断寻路去换弹")
            reload_now(pid, G_BASE, G_REGS, cam, mt, player)
            log("  [走路] 换弹结束，重新寻路")
            return walk_to(pid, cam, mt, player, tx_units, tz_units, nav, arrive_m=arrive_m, timeout=timeout,
                           hp_break=hp_break)
        if hp_break and G_HP_EVENT.is_set():
            G_HP_EVENT.clear()
            mt.stick_off()
            log("  [走路] 左上角血条消失 → 视为进入 NPC 对话")
            return True
        ppos = maa.read_node_pos(pid, player)
        if ppos is None:
            time.sleep(0.05); continue
        while ri < len(route) and maa.dist2d(route[ri], ppos) <= maa.ARRIVE_TOL_M:
            ri += 1
        if ri >= len(route):
            # 路线末端，直接朝目标点走
            d = maa.dist2d(target, ppos)
            if d <= arrive_m:
                ok = True; break
            tgt = target
            want_arrive = True
        else:
            tgt = maa.nav_lookahead(route, ri, ppos, 2.2)
            want_arrive = False
        bearing = math.degrees(math.atan2(tgt[0] - ppos[0], tgt[2] - ppos[2]))
        # 卡住检测
        if last_p is None or maa.dist2d(last_p, ppos) > 0.3:
            last_p = ppos; stuck_t = time.time()
        elif time.time() - stuck_t > 3.0:
            stuck_n += 1
            log("  [走路] 3s 没挪动 (%.1f,%.1f) → 重新寻路 (%d/5)" % (ppos[0] / 10, ppos[2] / 10, stuck_n))
            if stuck_n >= 5:
                log("  [走路] 连续卡住 %d 次 → 放弃" % stuck_n)
                break
            last_p = ppos; stuck_t = time.time()
            pn2, _ = maa.nav_nearest(nav, ppos)
            gn2, _ = maa.nav_nearest(nav, target)
            if nav["comp"][pn2] == nav["comp"][gn2]:
                path2 = maa.nav_astar(nav, pn2, gn2)
                if path2:
                    if stuck_n % 2 == 1:
                        route = [(nav["nodes"][i]["x"], nav["nodes"][i]["y"], nav["nodes"][i]["z"]) for i in path2]
                        log("  → 切未抽稀关键点路径 (%d 点)" % len(route))
                    else:
                        route = maa.nav_simplify(nav, path2)
                        log("  → 重新规划抽稀路径 (%d 点)" % len(route))
                    ri = 0
            mt.stick_off()
            continue
        c = maa.cam_read(pid, cam)
        if not c:
            time.sleep(0.05); continue
        yerr = maa.norm(bearing - c["yaw"])
        if abs(yerr) > 6.0:
            dx = max(-110, min(110, yerr / yaw_per_px))
            if abs(dx) >= 0.7:
                y0 = c["yaw"]
                mt.swipe(dx, 0)
                time.sleep(0.18)
                c = maa.cam_read(pid, cam) or c
                moved = maa.norm(c["yaw"] - y0)
                if abs(dx) >= 12 and abs(moved) > 0.8 and moved * dx > 0:
                    g = moved / dx
                    if 0.05 <= g <= 0.6:
                        yaw_per_px = yaw_per_px * 0.7 + g * 0.3
        phi = maa.norm(bearing - c["yaw"])
        ok_stick = mt.stick(phi, 90 if maa.dist2d(tgt, ppos) < 3.0 else None)
        if not ok_stick:
            log("  [走路] stick 发送失败 → 重连 minitouch")
            mt.stick_off(); mt._drop()
            maa.ensure_minitouch(pid, cam)
        if time.time() - last_log > 3.0:
            last_log = time.time()
            log("  [走路] ppos=(%.1f,%.1f) tgt=(%.1f,%.1f) d=%.1fm yaw=%.1f phi=%.1f r=%s" % (
                ppos[0] / 10, ppos[2] / 10, tgt[0] / 10, tgt[2] / 10,
                maa.dist2d(tgt, ppos), c["yaw"], phi, mt.stick_radius))
        time.sleep(0.10)
    mt.stick_off()
    if ok:
        log("  到达 (%.1f,%.1f) ±%.1fm" % (tx_units / 10, tz_units / 10, arrive_m))
    return ok


# ---------------- 对话 ----------------
PROMPT_KEYS = ("交谈", "对话", "互动", "调查", "开启", "使用", "查看", "拾取", "采集", "操作")
PROMPT_REGIONS = [(560, 260, 1150, 560), (600, 250, 810, 340), (900, 380, 1450, 760)]


def find_prompt(png):
    for i, box in enumerate(PROMPT_REGIONS):
        res = ocr_crop(png, box, scale=3, tag="prompt%d" % i)
        for o in res:
            t = o["text"]
            if any(k in t for k in PROMPT_KEYS):
                return o
    return None


def face_to(pid, cam, mt, tx, tz, player=None, tol=6.0, tries=10):
    """把镜头转向 (tx,tz) 方向（tx,tz 为 0.1m 单位世界坐标）。"""
    g = maa.YAW_PER_PX
    for _ in range(tries):
        c = maa.cam_read(pid, cam)
        if not c:
            return False
        ppos = maa.read_node_pos(pid, player) if player is not None else None
        ox, oz = (ppos[0], ppos[2]) if ppos is not None else (c["pos"][0], c["pos"][2])
        bearing = math.degrees(math.atan2(tx - ox, tz - oz))
        yerr = maa.norm(bearing - c["yaw"])
        if abs(yerr) <= tol:
            return True
        dx = max(-110, min(110, yerr / g))
        if abs(dx) < 0.7:
            return True
        y0 = c["yaw"]
        mt.swipe(dx, 0)
        time.sleep(0.18)
        c2 = maa.cam_read(pid, cam)
        if c2:
            moved = maa.norm(c2["yaw"] - y0)
            if abs(dx) >= 12 and abs(moved) > 0.8 and moved * dx > 0:
                g2 = moved / dx
                if 0.05 <= g2 <= 0.6:
                    g = g * 0.7 + g2 * 0.3
    return False


def find_options(png):
    """对话框右侧选项（x≈1300~1800, y≈550~820），返回按 y 排序的 [{text,x,y}]。"""
    res = []
    for box in [(1300, 550, 1800, 650), (1300, 650, 1800, 740), (1300, 740, 1800, 820)]:
        for o in ocr_crop(png, box, scale=3, tag="opt"):
            t = o["text"]
            if not t:
                continue
            # 过滤世界里把“14米”之类的标记误读成文字
            if ("?" in t or "？" in t or "离开" in t
                    or any(k in t for k in ("行动", "继续", "好的", "是的", "确定", "明白", "了解",
                                            "任务", "我们", "怎么", "什么", "可以", "不行"))):
                res.append(o)
    res.sort(key=lambda o: o["y"])
    return res


def dialog_visible(png):
    """有没有对话界面：底部字幕条(700~1250,850~1000) 或 右侧选项有文字 → 认为还在对话。"""
    for o in ocr_crop(png, (760, 860, 1220, 980), scale=3, tag="sub"):
        if o["text"]:
            return True
    return len(find_options(png)) > 0


AMMO_BOX_XY = (1788, 1000)     # 右下角弹药箱图标（OCR 认不出图标，用坐标点）
AMMO_REGION = (1830, 325, 1920, 405)   # 右上角弹药数字（紧裁+4x 才 OCR 得准；宽裁会 0 行）
PANEL_REGION = (1200, 460, 1560, 740)  # 弹药箱面板 "精制弹药箱 / 打开（F） / 已满弹"
RELOAD_BELOW = 50
SAFE_MARGIN_M = 20.0   # 换弹要求：20m 内无怪


def _parse_ammo_text(t):
    t = (t or "").replace(" ", "")
    if not t:
        return None
    # OCR 常见混淆：O/o→0，I/l/!→分隔符
    t = t.replace("O", "0").replace("o", "0").replace("I", "|").replace("l", "|").replace("!", "|")
    m = re.search(r"(\d+)\D+(\d+)", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)", t)
    if m:
        v = int(m.group(1))
        return v, v
    return None


def _ocr_ammo_redmask(png):
    """红字 0|0 用：红色掩膜→白字黑底，再 OCR（正常 OCR 对红 0|0 0 行，掩膜可读成 'OI 0'）。"""
    out = os.path.join(os.environ["TEMP"], "hs_ammo_mask.png")
    try:
        subprocess.run([PY, HELPER, "redmask", png, "1850", "325", "1920", "380", "6", out],
                       capture_output=True, timeout=30)
        if not os.path.exists(out):
            return None
        r = subprocess.run([PSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", OCR_PS1, out],
                           capture_output=True, timeout=90).stdout.decode("utf-8", "ignore")
    except Exception:
        return None
    for ln in r.splitlines():
        s = ln.strip()
        if s.startswith("{") or s.startswith("[{"):
            try:
                arr = json.loads(s)
                if isinstance(arr, dict):
                    arr = [arr]
                for p in arr:
                    res = _parse_ammo_text(p.get("text", ""))
                    if res:
                        return res
            except Exception:
                return None
    return None


def ocr_ammo(png):
    """OCR 右上角弹药：返回 (弹匣, 备弹) 或 None。正常 OCR 读 '36|260'；红色 '0|0' 走红色掩膜兜底。"""
    for o in ocr_crop(png, AMMO_REGION, scale=4, tag="ammo"):
        r = _parse_ammo_text(o["text"])
        if r:
            return r
    return _ocr_ammo_redmask(png)


def ocr_out_of_ammo(png):
    """OCR 顶部“没有子弹了，请使用弹药箱进行补充”提示（备用换弹触发条件，专治 0|0 红字 OCR 读不出）。"""
    for o in ocr_crop(png, (600, 150, 1300, 310), scale=2, tag="noammo"):
        if "没有子弹" in o["text"]:
            return True
    return False


def panel_open(png):
    """弹药箱面板是否打开（出现 '打开' 按钮 / '精制弹药箱'）。"""
    for o in ocr_crop(png, PANEL_REGION, scale=3, tag="panel"):
        if "打开" in o["text"] or "弹药箱" in o["text"]:
            return True
    return False


def _flee_point(nav, ppos, mons, radius_m=12.0):
    """在 nav 关键点里找：离 ppos <= radius_m 且离最近怪最远的点（用于被怪追时快寻路跑开）。"""
    nodes = nav["nodes"]
    best = None; bestd = -1.0
    for nd in nodes:
        d = math.hypot(nd["x"] - ppos[0], nd["z"] - ppos[2]) / 10.0
        if d > radius_m or d < 2.0:
            continue
        dm = 999.0
        for m in mons:
            dd = math.hypot(nd["x"] - m["pos"][0], nd["z"] - m["pos"][2]) / 10.0
            if dd < dm:
                dm = dd
        if dm > bestd:
            bestd = dm; best = nd
    if best is None:
        return None
    return (best["x"], best["y"], best["z"])


def do_reload(pid, base, regs, cam, mt, main):
    """备弹<50 时的换弹：
    - 20m 内有怪：立刻用寻路朝“离怪最远的 nav 点”快跑，反复检测直到 20m 内没怪；
    - 20m 内没怪：点右下角弹药箱 → 等 2s → 往后退几步直到 OCR 看不到「打开」按钮。"""
    nav = G_NAV
    sc = classify(pid, base, regs, cam)
    mons = sc["monsters"]
    ppos = maa.read_node_pos(pid, main)
    if ppos is None:
        log("  [换弹] 读不到主号坐标"); return False
    dmin = min((maa.dist2d(m["pos"], ppos) for m in mons), default=999.0)
    if dmin > SAFE_MARGIN_M:
        log("  [换弹] 20m 内无怪（最近 %.1fm）→ 安全，开始换弹" % dmin)
    else:
        # ---- 不停跑：边跑边刷新怪位置 + 提前规划下一个远点（到点前就换目标，不停） ----
        log("  [换弹] 最近怪 %.1fm（<=20m）→ 开始边跑边检测/规划" % dmin)
        t_start = time.time()
        last_eval = 0.0; last_log = 0.0
        fp = None
        yaw_per_px = maa.YAW_PER_PX
        safe = False
        while time.time() - t_start < 120.0:
            ppos = maa.read_node_pos(pid, main)
            if ppos is None:
                time.sleep(0.1); continue
            if time.time() - last_eval > 0.5:
                last_eval = time.time()
                mons = maa.refresh_monsters(pid, mons)
                dmin = min((maa.dist2d(m["pos"], ppos) for m in mons), default=999.0)
                if dmin > SAFE_MARGIN_M:
                    log("  [换弹] 20m 内无怪（最近 %.1fm）→ 安全，停跑去换弹" % dmin)
                    safe = True
                    break
                # 提前规划下一个点：靠近当前点 4m 内或没点时换新目标
                if nav is not None and mons and (fp is None or maa.dist2d(fp, ppos) < 4.0):
                    nfp = _flee_point(nav, ppos, mons, radius_m=16.0)
                    if nfp is not None:
                        fp = nfp
                        log("  [换弹] 最近怪 %.1fm → 新逃跑点 (%.1f,%.1f)m" % (dmin, fp[0] / 10, fp[2] / 10))
            if not mons:
                safe = True; break
            if fp is not None and nav is not None:
                bearing = math.degrees(math.atan2(fp[0] - ppos[0], fp[2] - ppos[2]))
                c = maa.cam_read(pid, cam)
                if c:
                    yerr = maa.norm(bearing - c["yaw"])
                    if abs(yerr) > 6.0:
                        dx = max(-110, min(110, yerr / yaw_per_px))
                        if abs(dx) >= 0.7:
                            y0 = c["yaw"]
                            mt.swipe(dx, 0)
                            time.sleep(0.16)
                            c = maa.cam_read(pid, cam) or c
                            moved = maa.norm(c["yaw"] - y0)
                            if abs(dx) >= 12 and abs(moved) > 0.8 and moved * dx > 0:
                                g = moved / dx
                                if 0.05 <= g <= 0.6:
                                    yaw_per_px = yaw_per_px * 0.7 + g * 0.3
                    phi = maa.norm(bearing - c["yaw"])
                    mt.stick(phi, 90 if maa.dist2d(fp, ppos) < 3.0 else None)
            else:
                near = min(mons, key=lambda m: maa.dist2d(m["pos"], ppos))
                bear = math.degrees(math.atan2(ppos[0] - near["pos"][0], ppos[2] - near["pos"][2]))
                c = maa.cam_read(pid, cam)
                if c:
                    phi = maa.norm(bear - c["yaw"])
                    mt.stick(phi, None)
            if time.time() - last_log > 2.0:
                last_log = time.time()
                log("  [换弹] 跑动中 ppos=(%.1f,%.1f) 最近怪 %.1fm 目标=%s" % (
                    ppos[0] / 10, ppos[2] / 10, dmin,
                    ("(%.1f,%.1f)m" % (fp[0] / 10, fp[2] / 10)) if fp is not None else "-"))
            time.sleep(0.1)
        mt.stick_off()
        if not safe:
            log("  [换弹] 120s 内没跑到 20m 无怪的地方"); return False
    mt_tap(mt, AMMO_BOX_XY[0], AMMO_BOX_XY[1], 40)
    time.sleep(1.2)
    png = shot()
    btn = None
    if png:
        for o in ocr_crop(png, PANEL_REGION, scale=3, tag="panel"):
            if "打开" in o["text"]:
                btn = o
                break
    if btn:
        log("  [换弹] 出现「%s」按钮 @(%.0f,%.0f) → 点击" % (btn["text"], btn["x"], btn["y"]))
        mt_tap(mt, btn["x"], btn["y"], 60)
        time.sleep(2.0)
        png = shot()
        a = ocr_ammo(png) if png else None
        log("  [换弹] 点「打开」后等待 2s，弹药 = %s" % (a,))
    else:
        time.sleep(0.8)
        png = shot()
        a = ocr_ammo(png) if png else None
        log("  [换弹] 没看到「打开」按钮，等待后弹药 = %s" % (a,))
    for i in range(10):
        png = shot()
        if not png or not panel_open(png):
            log("  [换弹] 已看不到「打开」按钮（后退 %d 次）" % i)
            return True
        mt.stick(180.0, 90); time.sleep(0.45); mt.stick_off(); time.sleep(0.4)
        log("  [换弹] 还看到「打开」按钮 → 后退一步 (%d/10)" % (i + 1))
    log("  [换弹] 后退 10 次后仍看到「打开」按钮")
    return True


G_BASE = 0
G_REGS = None
G_NAV = None
RELOAD_FLAG = threading.Event()
RELOADING = threading.Event()


def ammo_watch(pid, cam):
    """独立线程：每 5s OCR 一次备弹；不足（<50 或看到没子弹提示）要连续确认两次才置 RELOAD_FLAG，
    让 寻路/战斗/其它 任何正在进行的任务立刻放下活去换弹。"""
    while True:
        try:
            if not RELOADING.is_set():
                png = shot()
                if png:
                    am = ocr_ammo(png)
                    low = (am is not None and am[1] < RELOAD_BELOW) or (am is None and ocr_out_of_ammo(png))
                    if low and not RELOAD_FLAG.is_set():
                        time.sleep(0.5)
                        png2 = shot()
                        am2 = ocr_ammo(png2) if png2 else None
                        low2 = (am2 is not None and am2[1] < RELOAD_BELOW) or (
                            am2 is None and png2 is not None and ocr_out_of_ammo(png2))
                        if low2:
                            log(">>> [监控] 备弹不足（连续两次确认: %s / %s）→ 置换弹标志" % (am, am2))
                            RELOAD_FLAG.set()
        except Exception:
            pass
        time.sleep(5.0)


def reload_now(pid, base, regs, cam, mt, main):
    """消费换弹标志：去换弹并把状态清干净。"""
    RELOAD_FLAG.clear()
    RELOADING.set()
    try:
        ok = do_reload(pid, base, regs, cam, mt, main)
    finally:
        RELOADING.clear()
        RELOAD_FLAG.clear()
    return ok


def do_talk(pid, cam, mt, kbd, npc, player, nav):
    """走到 NPC 胸骨 2m 内并对准，直到出现对话按钮/进入对话 → F 推进（16 次未结束转 OCR 选项）。
    结束判据：OCR 看不到对话字幕/选项。"""
    chest = maa.world_point(pid, npc, maa.CHEST_IDX)
    if chest is None:
        chest = tuple(npc["pos"])
        log("  NPC 胸骨读不到 → 用节点坐标")
    else:
        log("  NPC %s 胸骨 (%.1f,%.1f,%.1f)m" % (npc["name"], chest[0] / 10, chest[1] / 10, chest[2] / 10))
    tx, tz = chest[0], chest[2]
    ppos = maa.read_node_pos(pid, player)
    d0 = math.hypot(tx - ppos[0], tz - ppos[2]) / 10.0
    log("NPC %s 胸骨距玩家 %.1f m（目标 ≤2m + 对准）" % (npc["name"], d0))
    if d0 > 2.0:
        G_HP_EVENT.clear()
        hp_stop = threading.Event()
        threading.Thread(target=hp_dialog_watch, args=(hp_stop,), daemon=True).start()
        okw = walk_to(pid, cam, mt, player, tx, tz, nav, arrive_m=1.6, timeout=120.0, hp_break=True)
        hp_stop.set()
        if not okw:
            log("走不到 NPC 胸骨旁"); return False
    # 对准胸骨，等对话按钮出现（或靠近自动进入对话）
    in_dialog = False
    for attempt in range(10):
        face_to(pid, cam, mt, tx, tz, player)
        time.sleep(0.5)
        png = shot()
        if not png:
            continue
        if dialog_visible(png):
            in_dialog = True
            break
        prompt = find_prompt(png)
        if prompt:
            log("  看到对话按钮 '%s' @(%.0f,%.0f) → 点击" % (prompt["text"], prompt["x"], prompt["y"]))
            mt_tap(mt, prompt["x"], prompt["y"])
            time.sleep(1.2)
            png = shot()
            if png and dialog_visible(png):
                in_dialog = True
                break
        # 按钮还没出现：若距离还 >1.2m 就朝胸骨再走一小步
        pp = maa.read_node_pos(pid, player)
        if pp is not None and math.hypot(tx - pp[0], tz - pp[2]) / 10.0 > 1.2:
            c = maa.cam_read(pid, cam)
            if c:
                bear = math.degrees(math.atan2(tx - pp[0], tz - pp[2]))
                phi = maa.norm(bear - c["yaw"])
                mt.stick(phi, 90); time.sleep(0.25); mt.stick_off()
        log("  对话按钮还没出现，微调 (%d/10)" % (attempt + 1))
        mt.swipe(40 if attempt % 2 == 0 else -40, 0)
        time.sleep(0.3)
    if not in_dialog:
        log("对准后也没出现对话按钮/对话界面"); return False
    log("已进入对话 → 按 F 推进（主路径），16 次未结束转 OCR 选项")
    for i in range(80):
        if i:
            png = shot()
            if not png:
                time.sleep(0.5); continue
        if not dialog_visible(png):
            log("对话结束（按了 %d 次 F）" % i)
            return True
        if i < 16:
            kbd.tap_f()
            if i % 4 == 0:
                log("  F ×%d" % (i + 1))
        else:
            opts = find_options(png)
            if opts:
                o = opts[0]
                log("  F 16 次未结束 → OCR 选项 '%s' @(%.0f,%.0f) 点击" % (o["text"], o["x"], o["y"]))
                mt_tap(mt, o["x"], o["y"])
            else:
                kbd.tap_f()
        time.sleep(1.0)
    log("对话超时（80 轮还没结束）")
    return False


# ---------------- 主流程 ----------------
FIXED_POINT = (-322.0, 333.0, -504.0)   # 固定指定点（0.1m 单位）= (-32.2, 33.3, -50.4)m


def fight_one(pid, cam, ch, mt, main, nav, timeout=60):
    """和 maa.fight_target 一样的战斗（aim_worker + kite_worker），但每 5s OCR 一次备弹，
    备弹 < 50 时中断战斗返回 need_reload=True（让 kill_all 去换弹，不丢目标）。"""
    ch.pop("arr", None)
    stop = threading.Event()
    stt = maa.LockErr()

    def _aim_guard():
        try:
            maa.aim_worker(pid, cam, ch, mt, stt, stop)
        except Exception:
            import traceback
            log("  [错误] aim_worker 异常:\n" + traceback.format_exc())

    def _kite_guard():
        try:
            maa.kite_worker(pid, cam, ch, mt, main, nav, stop)
        except Exception:
            import traceback
            log("  [错误] kite_worker 异常:\n" + traceback.format_exc())

    ta = threading.Thread(target=_aim_guard, daemon=True)
    ta.start()
    tk = threading.Thread(target=_kite_guard, daemon=True)
    tk.start()
    t0 = time.time()
    dead = False; need_reload = False; last_ammo = 0.0
    while time.time() - t0 < timeout:
        if not maa.alive(ch, pid):
            dead = True; break
        if RELOAD_FLAG.is_set():
            log("  [战斗] 监控标志：备弹不足 → 中断战斗去换弹")
            need_reload = True
            break
        time.sleep(0.1)
    stop.set()
    ta.join(timeout=2.0)
    tk.join(timeout=2.0)
    mt.stick_off(); mt.fire_up()
    return dead, need_reload


def kill_all(pid, base, regs, cam, mt, nav, main, monsters):
    """完整照搬 mrzh_auto_aim.run_pass 的寻路+战斗循环：
       - 每 3 轮 refresh_monsters
       - ≤ENGAGE_DIST_M(20m) 选最近开打（fight_target：aim_worker 锁定连点 + kite_worker 7m 拉扯）
       - 无近怪：A* 规划到最近可达怪 → route（抽稀）/ route_raw（未抽稀，卡住回退）
         → 纯追踪 2.2m 前瞻 → 偏离>5m 重规划 → 卡住 1.2s 切原始路径+重连 minitouch → 再卡 bad_mons
       - 到达路线末端 / 不可达 / 打不死 → bad_mons；连续 3 次无可达目标 → 结束
    返回击杀数。"""
    tick = 0
    route = None; route_ri = 0; route_goal = None; route_raw = None
    stuck_use_raw = False
    last_p = None; stuck_t = time.time(); last_move_log = 0.0
    yaw_per_px = maa.YAW_PER_PX
    bad_mons = set(); wait_n = 0
    killed = 0
    last_ammo_t = 0.0
    while True:
        if RELOAD_FLAG.is_set():
            log(">>> [换弹] 监控标志：放下当前任务，先去换弹")
            mt.stick_off()
            reload_now(pid, base, regs, cam, mt, main)
            log(">>> 换弹结束，继续战斗")
            route = None; last_p = None
        ppos = maa.read_node_pos(pid, main)
        if ppos is None:
            for _try in range(3):
                time.sleep(0.25)
                ppos = maa.read_node_pos(pid, main)
                if ppos is not None:
                    log("  (主号节点重试读取成功)"); break
        if ppos is None:
            log("主号节点读不到（被击倒/换场景?）停止"); break
        if tick % 3 == 0:
            monsters = maa.refresh_monsters(pid, monsters)
        tick += 1
        if not monsters:
            mt.stick_off(); log(">>> 没有目标怪了，本轮结束"); break
        # 1) 进入交战距离 → 停步打（选最近的）
        nbl = [m for m in monsters if maa.dist2d(m["pos"], ppos) <= maa.ENGAGE_DIST_M]
        if nbl:
            t = min(nbl, key=lambda m: maa.dist2d(m["pos"], ppos))
            log(">>> 进入交战距离 0x%04x 名字=%s (%.1fm)，开打" % (
                t["id"], t.get("name", "?"), maa.dist2d(t["pos"], ppos)))
            mt.stick_off()
            _t0 = time.time()
            ok, need_reload = fight_one(pid, cam, t, mt, main, nav, timeout=60)
            dt = time.time() - _t0
            if need_reload:
                log("   战斗 %.1fs 中断：备弹不足 → 去换弹" % dt)
                mt.stick_off()
                reload_now(pid, base, regs, cam, mt, main)
                log(">>> 换弹结束，继续战斗")
                route = None; last_p = None
                continue
            if ok:
                killed += 1
            log("   战斗结束 %.1fs: %s 0x%04x 名字=%s" % (
                dt, "击杀" if ok else "没打死/超时", t["id"], t.get("name", "?")))
            try:
                monsters.remove(t)
            except ValueError:
                pass
            route = None; last_p = None
            continue
        # 2) 目标丢失 → 清路线
        if route is not None and route_goal not in [m["id"] for m in monsters]:
            route = None; last_p = None
        # 3) 没路线 → A* 规划到最近可达怪附近的关键点
        if route is None:
            pn, pnd = maa.nav_nearest(nav, ppos)
            pc = nav["comp"][pn]
            planned = False
            for m in sorted(monsters, key=lambda m: maa.dist2d(m["pos"], ppos)):
                if m["id"] in bad_mons:
                    continue
                gn, gd = maa.nav_nearest(nav, m["pos"])
                if nav["comp"][gn] != pc:
                    bad_mons.add(m["id"])
                    log("  怪 0x%04x 名字=%s 不在同一连通区(最近路线点 %.1fm)，跳过" % (
                        m["id"], m.get("name", "?"), gd))
                    continue
                path = maa.nav_astar(nav, pn, gn)
                if not path:
                    bad_mons.add(m["id"])
                    log("  怪 0x%04x 名字=%s A* 寻路失败，跳过" % (m["id"], m.get("name", "?")))
                    continue
                route = maa.nav_simplify(nav, path)
                route_raw = [(nav["nodes"][i]["x"], nav["nodes"][i]["y"], nav["nodes"][i]["z"]) for i in path]
                route_ri = 0
                route_goal = m["id"]
                stuck_use_raw = False
                log(">>> 目标怪 0x%04x 名字=%s 距离 %.1fm → A* 路线 %d 关键点，抽稀后 %d 点" % (
                    m["id"], m.get("name", "?"), maa.dist2d(m["pos"], ppos), len(path), len(route)))
                planned = True
                wait_n = 0
                break
            if not planned:
                mt.stick_off()
                wait_n += 1
                log("  没有可达的目标怪，等待刷新... (%d/3)" % wait_n)
                if wait_n >= 3:
                    log("  -> 一直无路可走，结束本轮重新扫描")
                    break
                time.sleep(1.0)
                continue
        # 4) 沿路线连续跟随
        old_ri = route_ri
        while route_ri < len(route) and maa.dist2d(route[route_ri], ppos) <= maa.ARRIVE_TOL_M:
            route_ri += 1
        if route_ri != old_ri and route_ri < len(route):
            log("   → 路点 %d/%d (%.1f, %.1f)m  剩余 %d 点" % (
                route_ri + 1, len(route), route[route_ri][0] / 10, route[route_ri][2] / 10, len(route) - route_ri))
        if route_ri >= len(route):
            mt.stick_off()
            log(">>> 到达目标附近路线末端 (%d 点)" % len(route))
            if route_goal is not None:
                bad_mons.add(route_goal)
            route = None; last_p = None
            continue
        wp = route[route_ri]
        d = maa.dist2d(wp, ppos)
        if route_ri > 0 and maa._pt_seg_dist2d(ppos, route[route_ri - 1], wp) > 5.0:
            log("  (偏离路线 → 重新规划)")
            route = None; last_p = None
            continue
        tgt = maa.nav_lookahead(route, route_ri, ppos, 2.2)   # 纯追踪前瞻点
        bearing = math.degrees(math.atan2(tgt[0] - ppos[0], tgt[2] - ppos[2]))
        if last_p is None or maa.dist2d(last_p, ppos) > 0.3:
            last_p = ppos
            stuck_t = time.time()
        elif time.time() - stuck_t > 1.2:
            c0 = maa.cam_read(pid, cam)
            log("  [卡住] 1.2s 没挪动 ppos=(%.1f,%.1f) wp=(%.1f,%.1f) d=%.1fm yaw=%s phi≈%s stick_down=%s stick_phi=%s r=%s" % (
                ppos[0] / 10, ppos[2] / 10, wp[0] / 10, wp[2] / 10, d,
                "%.1f" % c0["yaw"] if c0 else "?",
                "%.1f" % maa.norm(bearing - c0["yaw"]) if c0 else "?",
                mt.stick_down, ("%.0f" % mt.stick_phi) if mt.stick_phi is not None else "-", str(mt.stick_radius)))
            last_p = ppos; stuck_t = time.time()
            if (not stuck_use_raw) and route_raw:
                stuck_use_raw = True
                route = route_raw; route_ri = 0
                mt.stick_off(); mt._drop()
                maa.ensure_minitouch(pid, cam)
                log("  -> 切回未抽稀关键点路径（%d 点）重试，并重连 minitouch" % len(route_raw))
                continue
            log("  -> 原始路径也走不动：放弃目标 0x%04x（可能被挡/无路）" % (route_goal or 0))
            if route_goal is not None:
                bad_mons.add(route_goal)
            mt.stick_off()
            route = None
            continue
        c = maa.cam_read(pid, cam)
        if not c:
            time.sleep(0.05); continue
        yerr = maa.norm(bearing - c["yaw"])
        if abs(yerr) > maa.TURN_TOL_DEG:
            dx = max(-110, min(110, yerr / yaw_per_px))
            if abs(dx) >= 0.7:
                y0 = c["yaw"]
                mt.swipe(dx, 0)
                time.sleep(0.18)
                c = maa.cam_read(pid, cam) or c
                moved = maa.norm(c["yaw"] - y0)
                if abs(dx) >= 12 and abs(moved) > 0.8 and moved * dx > 0:
                    g = moved / dx
                    if 0.05 <= g <= 0.6:
                        yaw_per_px = yaw_per_px * 0.7 + g * 0.3
        phi = maa.norm(bearing - c["yaw"])
        ok_stick = mt.stick(phi, 90 if d < 3.0 else None)
        if not ok_stick:
            log("  [输入] mt.stick 发送失败 → 重连 minitouch")
            mt.stick_off(); mt._drop()
            maa.ensure_minitouch(pid, cam)
        if time.time() - last_move_log > 2.0:
            last_move_log = time.time()
            log("  [走动] ppos=(%.1f,%.1f) wp=(%.1f,%.1f) d=%.1fm yaw=%.1f phi=%.1f stick_down=%s r=%s" % (
                ppos[0] / 10, ppos[2] / 10, wp[0] / 10, wp[2] / 10, d, c["yaw"], phi,
                mt.stick_down, str(mt.stick_radius)))
        time.sleep(0.10)
    mt.stick_off(); mt.fire_up()
    return killed


def walk_to_fixed(pid, cam, mt, main, nav):
    ppos = maa.read_node_pos(pid, main)
    if ppos is None:
        log("读不到主号位置"); return False
    tx, tz = FIXED_POINT[0], FIXED_POINT[2]
    d0 = math.hypot(tx - ppos[0], tz - ppos[2]) / 10.0
    log("主号 (%.1f,%.1f)m → 指定点 (%.1f,%.1f)m 距离 %.1fm，寻路" % (
        ppos[0] / 10, ppos[2] / 10, tx / 10, tz / 10, d0))
    return walk_to(pid, cam, mt, main, tx, tz, nav, arrive_m=1.0, timeout=240.0)


def stage2_fight(pid, base, regs, cam, mt, nav):
    """第二个任务：对话结束后扫到 6 个怪 → 寻路到固定指定点 → 锁定开火清完 →
    再次寻路回指定点 → 再扫内存（给第三任务扫 15 只）。"""
    sc = classify(pid, base, regs, cam)
    main = sc["main"]
    print_scene(sc, main["pos"] if main else None)
    if main is None:
        log("没找到主号"); return False
    log(">>> stage2: 初始扫到怪物 %d 个" % len(sc["monsters"]))
    if not walk_to_fixed(pid, cam, mt, main, nav):
        log("走不到指定点"); return False
    log(">>> 开始锁定开火（%d 个目标）" % len(sc["monsters"]))
    killed = kill_all(pid, base, regs, cam, mt, nav, main, sc["monsters"])
    log(">>> stage2 清完：击杀 %d / 初始 %d" % (killed, len(sc["monsters"])))
    if not walk_to_fixed(pid, cam, mt, main, nav):
        log("走不回指定点"); return False
    sc2 = classify(pid, base, regs, cam)
    log(">>> stage2 结束，重新扫描：怪物 %d 个" % len(sc2["monsters"]))
    return True


def stage3_kill15(pid, base, regs, cam, mt, nav):
    """第三个任务：扫到 15 只怪 → 锁定开火杀掉。"""
    sc = classify(pid, base, regs, cam)
    main = sc["main"]
    if main is None:
        log("没找到主号"); return False
    log(">>> stage3: 扫到怪物 %d 个" % len(sc["monsters"]))
    if not sc["monsters"]:
        log("没扫到怪"); return False
    killed = kill_all(pid, base, regs, cam, mt, nav, main, sc["monsters"])
    log(">>> stage3 清完：击杀 %d / 初始 %d" % (killed, len(sc["monsters"])))
    return True


def main():
    global DISPLAY_ID, G_BASE, G_REGS, G_NAV, G_PC_WINS
    args = sys.argv[1:]
    scan_only = "--scan" in args
    stage = None
    if "--stage" in args:
        i = args.index("--stage")
        stage = int(args[i + 1])

    if not maa.ensure_kernel():
        return
    pid = maa.get_pid()
    if not pid:
        log("没有游戏进程"); return
    base, regs = maa.maps(pid)
    if not base:
        log("没找到 libclient 基址"); return
    G_BASE, G_REGS = base, regs

    mt = None
    if not scan_only:
        # === 开场：先往前走 3 秒，脱离小号；之后才定位相机/玩家坐标 ===
        if not maa.ensure_minitouch(pid, 0):
            log("minitouch 不可用"); return
        mt = maa.MT()
        log(">>> 开场：向前走 3 秒，分开小号（之后才定位坐标）")
        mt.stick(0.0, 360)
        time.sleep(3.0)
        mt.stick_off()
        time.sleep(0.2)
        log(">>> 开场前进完成（已脱离小号）")
        if stage == 0:
            log("DONE"); return

    cam = 0
    cc = maa.load_cam_cache()
    if cc.get("pid") == pid and cc.get("base") == base and maa.cam_cache_ok(pid, base, cc.get("cam", 0)):
        cam = cc["cam"]
    else:
        t = time.time()
        cam = maa.find_cam(pid, base, regs)
        log("相机扫描 %.1fs cam=%s" % (time.time() - t, hex(cam) if cam else None))
        if cam:
            maa.save_cam_cache(pid, base, cam)
    if not cam:
        log("找不到相机"); return
    DISPLAY_ID = get_display_id()
    log("pid=%d base=0x%x cam=0x%x display=%s" % (pid, base, cam, DISPLAY_ID))

    sc = classify(pid, base, regs, cam)
    mp = sc["main"]["pos"] if sc["main"] else None
    print_scene(sc, mp)
    if scan_only:
        return

    threading.Thread(target=ammo_watch, args=(pid, cam), daemon=True).start()
    log(">>> 备弹监控线程已启动（每 5s OCR 一次，<50 随时置换弹标志）")

    todo = [stage] if stage is not None else [1, 2, 3]
    npc1 = next((n for n in sc["npcs"] if n["name"].lower() == NPC1_NAME), None)
    if 1 in todo and npc1 is None:
        log("没扫到第一个 NPC %s" % NPC1_NAME); return
    if sc["main"] is None:
        log("没找到主号玩家"); return

    if mt is None:
        if not maa.ensure_minitouch(pid, cam):
            log("minitouch 不可用"); return
        mt = maa.MT()
    kbd = Kbd()
    if not kbd.start():
        log("警告: 键盘助手没起来（F 对话可能无效）")
    nav = build_nav()
    G_NAV = nav

    # PC 小号窗口 ↔ 内存玩家对象 映射（逐个窗口推摇杆走一下，看谁坐标变了）
    PC_STOP = None
    try:
        G_PC_WINS = map_pc_alts(pid, base, regs, cam)
    except Exception:
        import traceback
        log("[错误] PC 窗口映射异常:\n" + traceback.format_exc())
    if G_PC_WINS:
        PC_STOP = threading.Event()
        threading.Thread(target=pc_alt_team, args=(pid, cam, PC_STOP), daemon=True).start()
        log(">>> PC 小号战斗线程已启动（%d 个窗口）" % len(G_PC_WINS))

    for st in todo:
        try:
            if st == 1:
                log(">>> stage1 第一个 NPC：%s" % npc1["name"])
                ok = do_talk(pid, cam, mt, kbd, npc1, sc["main"], nav)
                log(">>> stage1 %s" % ("完成" if ok else "失败"))
                if not ok:
                    break
            elif st == 2:
                ok = stage2_fight(pid, base, regs, cam, mt, nav)
                log(">>> stage2 %s" % ("完成" if ok else "失败"))
                if not ok:
                    break
            elif st == 3:
                ok = stage3_kill15(pid, base, regs, cam, mt, nav)
                log(">>> stage3 %s" % ("完成" if ok else "失败"))
                if not ok:
                    break
            else:
                log("stage %d 还没实现" % st)
        except Exception:
            import traceback
            log("[错误] stage %d 异常:\n%s" % (st, traceback.format_exc()))
            break

    if PC_STOP is not None:
        PC_STOP.set(); time.sleep(0.5)
    kbd.close()
    mt.stick_off(); mt.fire_up()
    log("DONE")


if __name__ == "__main__":
    main()
