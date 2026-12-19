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
    """取游戏所在显示的 SurfaceFlinger display-id。
    重启后 mumuscreen 名字/编号会变：先用 dumpsys activity activities 找游戏任务所在的
    "Display #N"，再到 dumpsys display 里找 mDisplayId=N 的 DisplayInfo 的 uniqueId "local:<id>"。"""
    n = None
    try:
        out = subprocess.run([maa.ADB, "-s", maa.DEV, "shell", "dumpsys activity activities"],
                             capture_output=True, timeout=30).stdout.decode("latin1", "ignore")
        cur = None
        for ln in out.splitlines():
            ls = ln.strip()
            if ls.startswith("Display #"):
                cur = ls.split("#")[1].split()[0]
            elif cur is not None and "com.netease.mrzh" in ls and ("ResumedActivity" in ls or "Task{" in ls):
                n = cur
                break
    except Exception:
        pass
    if n is not None:
        try:
            out = subprocess.run([maa.ADB, "-s", maa.DEV, "shell", "dumpsys display"],
                                 capture_output=True, timeout=30).stdout.decode("latin1", "ignore")
            for ln in out.splitlines():
                if ("displayId %s," % n) in ln and "uniqueId" in ln:
                    m = re.search(r'uniqueId "local:(\d+)"', ln)
                    if m:
                        return m.group(1)
        except Exception:
            pass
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


def shot_raw():
    """原始 screencap（无 -p，约 1~1.4s，PNG 要 2.4s）：返回 (w, h, rgba_bytes) 或 None。"""
    try:
        p = subprocess.run([maa.ADB, "-s", maa.DEV, "exec-out", "screencap", "-d", DISPLAY_ID],
                           capture_output=True, timeout=60)
        b = p.stdout
        if len(b) < 16:
            return None
        w, h, fmt, cs = struct.unpack_from("<4I", b, 0)
        if fmt != 1 or w < 100 or h < 100 or len(b) < 16 + w * h * 4:
            return None
        return (w, h, b[16:16 + w * h * 4])
    except Exception:
        return None


def hp_green_raw(raw):
    """从 raw RGBA 直接算左上角 HP 绿条占比（无子进程）。"""
    w, h, px = raw
    x0, x1 = int(8 * w / 1920), int(215 * w / 1920)
    y0, y1 = int(8 * h / 1080), int(42 * h / 1080)
    n = t = 0
    for y in range(y0, y1):
        base = (y * w + x0) * 4
        for _ in range(x1 - x0):
            r = px[base]; g = px[base + 1]; b = px[base + 2]
            t += 1
            if g > 90 and g > r + 30 and g > b - 10 and r < 130:
                n += 1
            base += 4
    return n / max(1, t) * 100.0


def hp_dialog_watch(stop_ev):
    """后台盯左上角血条：消失(<0.5%) → 置 G_IN_DIALOG（视为进入对话）；出现 → 清除（对话结束）。"""
    while not stop_ev.is_set():
        try:
            raw = shot_raw()
            v = hp_green_raw(raw) if raw is not None else None
            if v is None:
                png = shot()
                v = hp_green(png) if png else None
            if v is not None:
                if v < 0.5 and not G_IN_DIALOG.is_set():
                    G_IN_DIALOG.set()
                    log("  [血条] 消失 → 视为进入对话")
                elif v >= 0.5 and G_IN_DIALOG.is_set():
                    G_IN_DIALOG.clear()
                    log("  [血条] 出现 → 对话结束")
        except Exception:
            pass
        stop_ev.wait(0.5)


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


# ---- 换武器 UI 坐标 (1920x1080 截图坐标) ----
WEAPON_HUD = (1815, 378)                      # 右上角“当前武器”HUD 图标：点击唤起武器面板
WEAPON_SLOTS = {1: (1447, 452), 6: (1580, 588)}  # 武器面板主武器格中心：1=清怪主武器，6=狙击枪


def switch_weapon(mt, slot, label=""):
    """换武器：点右上角当前武器 HUD 图标唤起武器面板 → 点对应主武器格（1 或 6）。
    各 tap 后等 1s 让面板动画完成。返回两次 tap 是否都发送成功。"""
    p = WEAPON_SLOTS.get(slot)
    if p is None:
        log("switch_weapon: 未知武器格 %s" % slot); return False
    ok1 = mt_tap(mt, WEAPON_HUD[0], WEAPON_HUD[1], 60)
    time.sleep(1.0)
    ok2 = mt_tap(mt, p[0], p[1], 60)
    time.sleep(1.0)
    log(">>> 换武器: 点 HUD 当前武器图标%s → 点 %d 号格%s（%s）" % (
        "成功" if ok1 else "失败", slot, "成功" if ok2 else "失败", label))
    return ok1 and ok2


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
    t0 = time.time()
    ok = False
    while time.time() - t0 < timeout:
        if hp_break and G_IN_DIALOG.is_set():
            mt.stick_off()
            log("  [走路] 血条消失 → 视为进入 NPC 对话")
            return True
        ppos = maa.read_node_pos(pid, player)
        if ppos is None:
            time.sleep(0.05); continue
        while ri < len(route) and maa.dist2d(route[ri], ppos) <= 2.6:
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


G_BASE = 0
G_REGS = None
G_NAV = None
G_IN_DIALOG = threading.Event()


def do_talk(pid, cam, mt, kbd, npc, player, nav):
    """NPC 对话：
    - 寻路到 NPC 周围 ~2.5m 停下（路点容差 2.6m）
    - 锁胸骨直到出现对话按钮（或血条消失自动进对话）
    - 对话：F 推进；左上角血条消失=进入对话，血条重现=对话结束；16 次未结束转 OCR 选项"""
    chest = maa.world_point(pid, npc, maa.CHEST_IDX)
    if chest is None:
        chest = tuple(npc["pos"])
        log("  NPC 胸骨读不到 → 用节点坐标")
    else:
        log("  NPC %s 胸骨 (%.1f,%.1f,%.1f)m" % (npc["name"], chest[0] / 10, chest[1] / 10, chest[2] / 10))
    tx, tz = chest[0], chest[2]
    ppos = maa.read_node_pos(pid, player)
    d0 = math.hypot(tx - ppos[0], tz - ppos[2]) / 10.0
    log("NPC %s 胸骨距玩家 %.1f m（目标 ≤2.5m + 对准）" % (npc["name"], d0))
    G_IN_DIALOG.clear()
    hp_stop = threading.Event()
    threading.Thread(target=hp_dialog_watch, args=(hp_stop,), daemon=True).start()
    try:
        if d0 > 2.5:
            if not walk_to(pid, cam, mt, player, tx, tz, nav, arrive_m=2.5, timeout=120.0, hp_break=True):
                log("走不到 NPC 胸骨旁"); return False
        in_dialog = G_IN_DIALOG.is_set()
        for attempt in range(20):
            if G_IN_DIALOG.is_set():
                in_dialog = True; break
            face_to(pid, cam, mt, tx, tz, player)
            time.sleep(0.5)
            png = shot()
            if png:
                if dialog_visible(png):
                    in_dialog = True; break
                prompt = find_prompt(png)
                if prompt:
                    log("  看到对话按钮 '%s' @(%.0f,%.0f) → 点击" % (prompt["text"], prompt["x"], prompt["y"]))
                    mt_tap(mt, prompt["x"], prompt["y"])
                    time.sleep(1.0)
                    continue
            pp = maa.read_node_pos(pid, player)
            if pp is not None and math.hypot(tx - pp[0], tz - pp[2]) / 10.0 > 2.5:
                c = maa.cam_read(pid, cam)
                if c:
                    bear = math.degrees(math.atan2(tx - pp[0], tz - pp[2]))
                    phi = maa.norm(bear - c["yaw"])
                    mt.stick(phi, 90); time.sleep(0.25); mt.stick_off()
            log("  对话按钮还没出现，微调 (%d/20)" % (attempt + 1))
            mt.swipe(40 if attempt % 2 == 0 else -40, 0)
            time.sleep(0.3)
        if not in_dialog:
            log("对准后也没出现对话按钮/对话界面"); return False
        for _ in range(8):
            if G_IN_DIALOG.is_set():
                break
            time.sleep(0.5)
        log("已进入对话（血条消失=%s）→ 按 F 推进（16 次未结束转 OCR 选项）" % G_IN_DIALOG.is_set())
        for i in range(80):
            if i:
                png = shot()
                if not png:
                    time.sleep(0.5); continue
                if not dialog_visible(png):
                    log("对话结束（OCR，按了 %d 次 F）" % i)
                    return True
                if not G_IN_DIALOG.is_set():
                    log("对话结束（血条出现，按了 %d 次 F）" % i)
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
    finally:
        hp_stop.set()


# ---------------- 主流程 ----------------
FIXED_POINT = (-322.0, 333.0, -504.0)   # 固定指定点（0.1m 单位）= (-32.2, 33.3, -50.4)m


def _aim_state_batch(pid, cam, ch, main):
    """一次 kbatch 读齐 相机矩阵 + 目标节点头(判死+位置) + 目标位姿 + 主号节点头 + 目标骨骼局部(缓存有效时)，
    替代原来每轮 5~6 次 kread，把瞄准循环从 ~1.3s 压到 ~0.3-0.5s。返回 (c, ppos, tp, tpos, dead)。
    骨骼缓存无效/Boss 等走 maa.aim_point 回退。"""
    sub = maa.CAM_SUB.get(cam)
    if not sub:
        c0 = maa.cam_read(pid, cam)
        if not c0:
            return None, None, None, None, False
        sub = maa.CAM_SUB.get(cam)
    node = ch["node"]; mnode = main["node"]
    arr = ch.get("arr"); fresh = bool(arr) and (time.time() - ch.get("arr_t", 0)) <= 2.0
    reqs = [(sub + 0x90, 64), (node - 16, 0x30), (node + 0x10, 0x50), (mnode - 16, 0x30)]
    if fresh:
        reqs.append((arr + maa.CHEST_IDX * 64 + 48, 12))
    out = maa.kbatch(pid, reqs, timeout=30)
    if not out:
        return None, None, None, None, False
    c = None; tp = None; ppos = None; tpos = None
    cmat = out[0]
    if maa.is_mat64(cmat):
        r = [struct.unpack_from("<3f", cmat, o) for o in (0, 16, 32)]
        p = struct.unpack_from("<3f", cmat, 48)
        yaw = math.atan2(r[2][0], r[2][2]) * 180.0 / math.pi
        pitch = math.asin(max(-1.0, min(1.0, r[2][1]))) * 180.0 / math.pi
        c = {"yaw": yaw, "pitch": pitch, "pos": p}
    hb = out[1]
    dead = False
    if len(hb) != 0x30 or not hb.startswith(b"\x0e\x01\x22\x00\x00\x00") or struct.unpack_from("<I", hb, 6)[0] != ch["id"]:
        dead = True
    else:
        tpos = struct.unpack_from("<3f", hb, 32)
    mh = out[3]
    if not dead and len(mh) == 0x30 and mh.startswith(b"\x0e\x01\x22\x00\x00\x00"):
        ppos = struct.unpack_from("<3f", mh, 32)
    if not dead:
        nb = out[2]
        lb = out[4] if (fresh and len(out) > 4) else None
        if len(nb) == 0x50 and lb is not None and len(lb) == 12:
            local = struct.unpack("<3f", lb)
            T = struct.unpack_from("<3f", nb, 0)
            R = [struct.unpack_from("<3f", nb, 0x18 + i * 12) for i in range(3)]
            tp = tuple(T[i] + sum(R[i][j] * local[j] for j in range(3)) for i in range(3))
        else:
            tp = maa.aim_point(pid, ch)   # 回退（arr 刷新/Boss 骨）
    return c, ppos, tp, tpos, dead


def fight_concurrent(pid, cam, ch, mt, main, nav, timeout=60, monsters=None):
    """单线程并发战斗（站桩锁定开火，不后退/不拉扯/不移动）：
    - 每轮一次 kbatch 读齐相机/目标/骨骼/主号（_aim_state_batch），瞄准修正更快更紧。
    - 枪(触点1/2)：**长按开火键**：20m 内有怪就按住不松，20m 内没怪才松开；>0.25° 滑屏修正。
    优先锁最近的怪：传入 monsters 列表时，每轮比较距主号距离，有更近的（差 >0.5m）立刻换目标。
    返回 dead（True=目标已死）。"""
    ch.pop("arr", None)
    t0 = time.time(); dead = False
    tp_none_since = None; tp_none_log_t = 0.0
    fail_log_t = 0.0
    while time.time() - t0 < timeout:
        c, ppos, tp, tpos, ddead = _aim_state_batch(pid, cam, ch, main)
        if ddead:
            dead = True; break
        if c is None:
            time.sleep(0.03); continue
        now = time.time()
        # ---- 优先锁最近的怪：有更近的（差 >0.5m）立刻换目标 ----
        if monsters and ppos is not None:
            try:
                near = min(monsters, key=lambda m: maa.dist2d(m["pos"], ppos))
                if near["id"] != ch["id"]:
                    nd = maa.dist2d(near["pos"], ppos)
                    cd = maa.dist2d(tpos, ppos) if tpos is not None else 1e9
                    if nd < cd - 0.5:
                        log("   [锁最近] 换目标 0x%04x %s (%.1fm) ← 0x%04x (%.1fm)" % (
                            near["id"], near.get("name", "?"), nd, ch["id"], cd))
                        ch = near
                        ch.pop("arr", None)
                        tp_none_since = None
                        continue
            except Exception:
                pass
        # ---- 长按开火：目标（实时位置）在 20m 内就按住，离开/死了就松开 ----
        _near = False
        if tpos is not None and ppos is not None:
            _near = maa.dist2d(tpos, ppos) <= maa.ENGAGE_DIST_M
        elif monsters and ppos is not None:
            _near = any(maa.dist2d(m["pos"], ppos) <= maa.ENGAGE_DIST_M for m in monsters)
        if _near:
            if not mt.fire_is_down and mt.fire_down():
                log("   [开火] 按住开火键（20m 内有怪，保持不松）")
        elif mt.fire_is_down:
            mt.fire_up()
            log("   [开火] 20m 内没怪 → 松开开火键")
        # ---- 枪：瞄准修正（开火键已长按） ----
        if tp is None:
            if tp_none_since is None:
                tp_none_since = time.time()
            else:
                _dur = time.time() - tp_none_since
                if _dur > 2.0 and time.time() - tp_none_log_t > 5.0:
                    tp_none_log_t = time.time()
                    log("   [战斗] 目标骨骼取不到（aim_point=None 已 %.1fs）" % _dur)
                if _dur > 4.0:
                    log("   [战斗] 目标骨骼持续取不到 → 放弃该目标（%.1fs）" % _dur)
                    break
        else:
            tp_none_since = None
            dv = [tp[i] - c["pos"][i] for i in range(3)]
            L = math.sqrt(sum(v * v for v in dv))
            if L >= 1:
                ty = math.degrees(math.atan2(dv[0], dv[2]))
                tpitch = max(maa.PITCH_MIN, min(maa.PITCH_MAX, math.degrees(math.asin(dv[1] / L))))
                ey = maa.norm(ty - c["yaw"]); ep = tpitch - c["pitch"]
                maa.aim_correct(mt, ey, ep, deadband=0.25, min_px=0.5)
        time.sleep(0.01)
    mt.stick_off(); mt.fire_up()
    return dead


def fight_one(pid, cam, ch, mt, main, nav, timeout=60, monsters=None):
    """兼容入口：调用单线程并发战斗 fight_concurrent（原 aim_worker+kite_worker 双线程已被替换）。"""
    return fight_concurrent(pid, cam, ch, mt, main, nav, timeout=timeout, monsters=monsters)


def kill_all(pid, base, regs, cam, mt, nav, main, monsters):
    """完整照搬 mrzh_auto_aim.run_pass 的寻路+战斗循环：
       - 每 3 轮 refresh_monsters
       - ≤ENGAGE_DIST_M(20m) 选最近开打（fight_concurrent：站桩长按开火，不拉扯）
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
    while True:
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
            ok = fight_one(pid, cam, t, mt, main, nav, timeout=60, monsters=monsters)
            dt = time.time() - _t0
            if ok:
                killed += 1
            log("   战斗结束 %.1fs: %s 0x%04x 名字=%s" % (
                dt, "击杀" if ok else "没打死/超时", t["id"], t.get("name", "?")))
            try:
                monsters.remove(t)
            except ValueError:
                pass
            monsters = maa.refresh_monsters(pid, monsters)   # 立刻剔掉已死的，避免对着死怪/地面继续按住开火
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
    return walk_to(pid, cam, mt, main, tx, tz, nav, arrive_m=2.0, timeout=240.0)


def wait_monsters(pid, base, regs, cam, min_count=1, timeout=45.0):
    """等怪物刷新：反复 classify，直到怪物数 >= min_count（或超时）。返回最后一次 sc。"""
    t0 = time.time(); sc = classify(pid, base, regs, cam)
    while len(sc["monsters"]) < min_count and time.time() - t0 < timeout:
        time.sleep(1.2)
        sc = classify(pid, base, regs, cam)
        log("  [等怪] 怪物 %d 个 (%.0fs/%.0fs)" % (len(sc["monsters"]), time.time() - t0, timeout))
    return sc


def stage2_fight(pid, base, regs, cam, mt, nav):
    """第二个任务：对话结束后扫到 6 个怪 → 寻路到固定指定点 → 锁定开火清完 →
    再次寻路回指定点 → 再扫内存（给第三任务扫 15 只）。"""
    sc = classify(pid, base, regs, cam)
    main = sc["main"]
    print_scene(sc, main["pos"] if main else None)
    if main is None:
        log("没找到主号"); return False
    log(">>> stage2: 对话完 → 先寻路到指定点，再扫第一波怪")
    if not walk_to_fixed(pid, cam, mt, main, nav):
        log("走不到指定点"); return False
    sc = wait_monsters(pid, base, regs, cam, 1, 45.0)
    if sc["main"] is not None:
        main = sc["main"]
    log(">>> stage2: 指定点处扫到怪物 %d 个" % len(sc["monsters"]))
    if not sc["monsters"]:
        log("到指定点后也没等到怪 → 退出"); return False
    log(">>> 开始锁定开火（%d 个目标）" % len(sc["monsters"]))
    killed = kill_all(pid, base, regs, cam, mt, nav, main, sc["monsters"])
    log(">>> stage2 清完：击杀 %d / 初始 %d" % (killed, len(sc["monsters"])))
    if not walk_to_fixed(pid, cam, mt, main, nav):
        log("走不回指定点"); return False
    sc2 = classify(pid, base, regs, cam)
    if len(sc2["monsters"]) < 10:
        log(">>> stage2: 清完后只有 %d 个怪 → 等第二波 15 怪（最多 60s）" % len(sc2["monsters"]))
        sc2 = wait_monsters(pid, base, regs, cam, 10, 60.0)
    log(">>> stage2 结束，重新扫描：怪物 %d 个" % len(sc2["monsters"]))
    return True


def stage3_kill15(pid, base, regs, cam, mt, nav):
    """第三个任务：扫到 15 只怪 → 锁定开火杀掉。"""
    sc = classify(pid, base, regs, cam)
    main = sc["main"]
    if main is None:
        log("没找到主号"); return False
    if len(sc["monsters"]) < 10:
        log(">>> stage3: 只有 %d 个怪 → 等 15 怪刷新（最多 60s）" % len(sc["monsters"]))
        sc = wait_monsters(pid, base, regs, cam, 10, 60.0)
        if sc["main"] is not None:
            main = sc["main"]
    log(">>> stage3: 扫到怪物 %d 个" % len(sc["monsters"]))
    if not sc["monsters"]:
        log("没扫到怪"); return False
    killed = kill_all(pid, base, regs, cam, mt, nav, main, sc["monsters"])
    log(">>> stage3 清完：击杀 %d / 初始 %d" % (killed, len(sc["monsters"])))
    return True


STAGE4_POINT = (408.0, 346.0, -112.0)   # stage4 第一段目标点 (40.8, 34.6, -11.2)m（0.1m 单位）


def stage4_first(pid, base, regs, cam, mt, nav, kbd):
    """stage4 第一部分：stage3 清完 15 怪后 → 寻路到 (40.8,34.6,-11.2)m → 扫 NPC → 寻路过去对话。
    对话逻辑严格同 stage1（do_talk：2.5m 停 + 锁胸骨 + OCR 对话按钮 + F 推进 + 血条判据）。"""
    sc = classify(pid, base, regs, cam)
    main = sc["main"]
    print_scene(sc, main["pos"] if main else None)
    if main is None:
        log("没找到主号"); return False
    log(">>> stage4: 清完 15 怪 → 寻路到 (40.8,34.6,-11.2)")
    if not walk_to(pid, cam, mt, main, STAGE4_POINT[0], STAGE4_POINT[2], nav, arrive_m=2.0, timeout=240.0):
        log("走不到 stage4 指定点"); return False
    sc = classify(pid, base, regs, cam)
    if sc["main"] is not None:
        main = sc["main"]
    npc = next((n for n in sc["npcs"] if n["name"].lower() == NPC1_NAME), None)
    for _ in range(5):
        if npc is not None:
            break
        time.sleep(1.0)
        sc = classify(pid, base, regs, cam)
        npc = next((n for n in sc["npcs"] if n["name"].lower() == NPC1_NAME), None)
    if npc is None:
        log("stage4: 没扫到 NPC %s" % NPC1_NAME); return False
    log(">>> stage4: 扫到 NPC %s @(%.1f,%.1f,%.1f) → 寻路过去对话" % (
        npc["name"], npc["pos"][0] / 10, npc["pos"][1] / 10, npc["pos"][2] / 10))
    ok = do_talk(pid, cam, mt, kbd, npc, main, nav)
    log(">>> stage4 第一部分 %s" % ("完成" if ok else "失败"))
    return ok


STAGE4_POINT2 = (933.0, 233.0, -80.0)   # stage4 第二段站位 (93.3, 23.3, -8.0)m（0.1m 单位）


def fight_still(pid, cam, ch, mt, timeout=90.0, sniper=False):
    """站在原地锁定开火：只跑 aim_worker（不追怪、不后退），等目标死/超时。
    sniper=True 用 aim_worker_sniper（长按开镜锁定 → 松开开火）。"""
    ch.pop("arr", None)
    stop = threading.Event()
    stt = maa.LockErr()

    def _aim():
        try:
            if sniper:
                maa.aim_worker_sniper(pid, cam, ch, mt, stt, stop)
            else:
                maa.aim_worker(pid, cam, ch, mt, stt, stop)
        except Exception:
            import traceback
            log("  [错误] aim_worker 异常:\n" + traceback.format_exc())

    ta = threading.Thread(target=_aim, daemon=True)
    ta.start()
    t0 = time.time(); dead = False
    while time.time() - t0 < timeout:
        if not maa.alive(ch, pid):
            dead = True; break
        time.sleep(0.1)
    stop.set()
    ta.join(timeout=2.0)
    mt.stick_off(); mt.fire_up()
    return dead


def _is_m4004(m):
    """stage4 第二部分的 6 只怪类型：m_4004（后面新刷的 8 只是 m_4003/m_4002/m_4001 等）。"""
    nm = (m.get("name") or "").lower()
    return nm.startswith("m_4004") or "\\m_4004\\" in (m.get("model") or "").lower()


def stage4_second(pid, base, regs, cam, mt, nav, main):
    """stage4 第二部分：NPC 对话完、原地换好狙击枪 → 不寻路，原地锁定瞄准 6 只 m_4004 狙击开火
    （长按开镜 → 松开开火）。"""
    if main is None:
        sc = classify(pid, base, regs, cam)
        main = sc["main"]
    if main is None:
        log("没找到主号"); return False
    log(">>> stage4: 对话完 → 已换狙击枪，原地锁定瞄准 6 只 m_4004（不寻路）")
    sc0 = wait_monsters(pid, base, regs, cam, 1, 30.0)   # 原地等怪刷出来（最多30s）
    need = sum(1 for m in sc0["monsters"] if _is_m4004(m)) or 6
    log(">>> stage4 第二部分：站位处扫到 %d 只 m_4004 → 只打这 %d 只 m_4004（新刷的其他类型 8 只留给第三段）" % (need, need))
    killed = 0; bad = set(); t_all = time.time()
    while time.time() - t_all < 420.0 and killed < need:
        sc = classify(pid, base, regs, cam)
        mons = [m for m in sc["monsters"] if m["id"] not in bad and _is_m4004(m)]
        if not mons:
            break
        pp = maa.read_node_pos(pid, main)
        if pp is not None:
            m = min(mons, key=lambda x: maa.dist2d(x["pos"], pp))
        else:
            m = mons[0]
        d = maa.dist2d(m["pos"], pp) if pp is not None else -1.0
        log(">>> stage4 原地锁定 0x%04x 名字=%s 距离=%.1fm（无视攻击距离，不追不拉）" % (
            m["id"], m.get("name", "?"), d))
        ok = fight_still(pid, cam, m, mt, timeout=90.0, sniper=True)
        if ok:
            killed += 1
            log("   击杀 0x%04x 名字=%s（stage4 原地击杀 %d）" % (m["id"], m.get("name", "?"), killed))
        else:
            bad.add(m["id"])
            log("   没打死/超时 0x%04x 名字=%s" % (m["id"], m.get("name", "?")))
            if len(bad) >= 6:
                log("   连续 6 个打不死 → 停止"); break
    log(">>> stage4 第二部分清怪结束：击杀 %d / 预期 %d" % (killed, need))
    return True


STAGE4_POINT3 = (1343.0, 232.0, -126.0)   # stage4 第三段终点 (134.3, 23.2, -12.6)m（0.1m 单位）


def stage4_third(pid, base, regs, cam, mt, nav, main):
    """stage4 第三段：6 怪打完后 → 前面刷 8 只新怪 → 边寻路到 (134.3,23.2,-12.6) 边锁定开火，
    最后在终点停下把剩下的怪打完。
    并发实现（枪脚各自独立）：
      - 脚：每轮按“当前相机 yaw + 路点方位”算摇杆 phi=bearing-yaw 推摇杆（沿 A* 路线往终点走）；
            视角被瞄准转走时 phi 随 yaw 变 —— 等价 WASD 跟着准心方向调整。走路只动摇杆(触点0)。
      - 枪：每轮读相机+胸骨 → 算 yaw/pitch 误差 → 滑屏修正(触点1) → 对齐后开 5s 连点窗口每 0.5s 开火(触点2)。
      - 到终点(<=2m) stick_off 停下，继续锁定开火到场上没怪。"""
    if main is None:
        sc = classify(pid, base, regs, cam); main = sc["main"]
    if main is None:
        log("没找到主号"); return False
    log(">>> stage4 第三段(并发): 边寻路到 (134.3,23.2,-12.6) 边锁定开火，到点停下清完")
    killed = 0
    route = None; ri = 0; last_replan = 0.0
    last_scan = 0.0; monsters = []
    cur_id = None
    arrived = False; t_empty = None; t0 = time.time()
    while time.time() - t0 < 480.0:
        now = time.time()
        c = maa.cam_read(pid, cam)
        if not c:
            time.sleep(0.05); continue
        ppos = maa.read_node_pos(pid, main)
        if ppos is None:
            time.sleep(0.1); continue
        if now - last_scan > 2.0:
            last_scan = now
            sc = classify(pid, base, regs, cam)
            if sc["main"] is not None:
                main = sc["main"]
            monsters = list(sc["monsters"])
        dpt = maa.dist2d(STAGE4_POINT3, ppos)
        if not arrived and dpt <= 2.0:
            arrived = True
            mt.stick_off()
            log(">>> stage4 第三段: 到达 (%.1f,%.1f) → 停下清完剩余怪" % (ppos[0] / 10, ppos[2] / 10))
        bearing = None
        if not arrived:
            # ---------- 脚：沿 A* 路线往终点走（只推摇杆，不动相机） ----------
            if route is None or now - last_replan > 3.0:
                last_replan = now
                route = None
                pn, _ = maa.nav_nearest(nav, ppos)
                gn, _ = maa.nav_nearest(nav, STAGE4_POINT3)
                if nav["comp"][pn] == nav["comp"][gn]:
                    path = maa.nav_astar(nav, pn, gn)
                    if path:
                        route = maa.nav_simplify(nav, path)
                ri = 0
            wp = STAGE4_POINT3
            if route:
                while ri < len(route) and maa.dist2d(route[ri], ppos) <= 2.6:
                    ri += 1
                if ri < len(route):
                    wp = maa.nav_lookahead(route, ri, ppos, 2.2)
            bearing = math.degrees(math.atan2(wp[0] - ppos[0], wp[2] - ppos[2]))
            mt.stick(maa.norm(bearing - c["yaw"]))
        # ---------- 长按开火：走路时 20m 内有怪按住；到终点停下后无视距离清完剩余怪 ----------
        if arrived:
            _near = bool(monsters)
        else:
            _near = any(maa.dist2d(m["pos"], ppos) <= maa.ENGAGE_DIST_M for m in monsters)
        if _near and not mt.fire_is_down:
            if mt.fire_down():
                log("   [开火] 按住开火键（20m 内有怪，保持不松）")
        elif not _near and mt.fire_is_down:
            mt.fire_up()
            log("   [开火] 20m 内没怪 → 松开开火键")
        # ---------- 枪：瞄准 ----------
        if monsters:
            tgt = min(monsters, key=lambda m: maa.dist2d(m["pos"], ppos))
            if tgt["id"] != cur_id:
                cur_id = tgt["id"]
            tp = maa.aim_point(pid, tgt)
            if tp is not None:
                dv = [tp[i] - c["pos"][i] for i in range(3)]
                L = math.sqrt(sum(v * v for v in dv))
                if L >= 1:
                    ty = math.degrees(math.atan2(dv[0], dv[2]))
                    tpitch = max(maa.PITCH_MIN, min(maa.PITCH_MAX, math.degrees(math.asin(dv[1] / L))))
                    ey = maa.norm(ty - c["yaw"])
                    ep = tpitch - c["pitch"]
                    if maa.aim_correct(mt, ey, ep, deadband=0.4, min_px=0.7):
                        if not arrived and bearing is not None:
                            # 视角被转 → 立刻按新 yaw 修正摇杆方向（WASD 跟准心）
                            c2 = maa.cam_read(pid, cam)
                            if c2:
                                mt.stick(maa.norm(bearing - c2["yaw"]))
        else:
            cur_id = None
            if arrived:
                if t_empty is None:
                    t_empty = now
                elif now - t_empty > 6.0:
                    mt.stick_off()
                    log(">>> stage4 第三段: 终点处怪清完 → 结束（时间 %.0fs）" % (now - t0))
                    return True
        if monsters:
            t_empty = None
        time.sleep(0.05)
    mt.stick_off(); mt.fire_up()
    log(">>> stage4 第三段超时结束（%.0fs）" % (time.time() - t0))
    return False


def main():
    global DISPLAY_ID, G_BASE, G_REGS, G_NAV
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


    todo = [stage] if stage is not None else [1, 2, 3, 4]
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
            elif st == 4:
                ok = stage4_first(pid, base, regs, cam, mt, nav, kbd)
                log(">>> stage4 第一部分 %s" % ("完成" if ok else "失败"))
                if ok:
                    ok = switch_weapon(mt, 6, "狙击枪")
                if ok:
                    sc4 = classify(pid, base, regs, cam)
                    ok = stage4_second(pid, base, regs, cam, mt, nav, sc4["main"])
                log(">>> stage4 第二部分 %s" % ("完成" if ok else "失败"))
                if ok:
                    ok = switch_weapon(mt, 1, "清怪主武器")
                if ok:
                    sc4 = classify(pid, base, regs, cam)
                    ok = stage4_third(pid, base, regs, cam, mt, nav, sc4["main"])
                log(">>> stage4 %s" % ("完成" if ok else "失败"))
                if not ok:
                    break
            else:
                log("stage %d 还没实现" % st)
        except Exception:
            import traceback
            log("[错误] stage %d 异常:\n%s" % (st, traceback.format_exc()))
            break

    kbd.close()
    mt.stick_off(); mt.fire_up()
    log("DONE")


if __name__ == "__main__":
    main()
