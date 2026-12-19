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
        if RELOAD_FLAG.is_set():
            mt.stick_off()
            log("  [走路] 监控标志：备弹不足 → 中断寻路去换弹")
            reload_now(pid, G_BASE, G_REGS, cam, mt, player)
            log("  [走路] 换弹结束，重新寻路")
            return walk_to(pid, cam, mt, player, tx_units, tz_units, nav, arrive_m=arrive_m, timeout=timeout,
                           hp_break=hp_break)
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
G_IN_DIALOG = threading.Event()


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
    """NPC 对话：
    - 寻路到 NPC 周围 ~3m 停下（路点容差 2.6m）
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
    log("NPC %s 胸骨距玩家 %.1f m（目标 ≤3m + 对准）" % (npc["name"], d0))
    G_IN_DIALOG.clear()
    hp_stop = threading.Event()
    threading.Thread(target=hp_dialog_watch, args=(hp_stop,), daemon=True).start()
    try:
        if d0 > 3.0:
            if not walk_to(pid, cam, mt, player, tx, tz, nav, arrive_m=3.0, timeout=120.0, hp_break=True):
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
            if pp is not None and math.hypot(tx - pp[0], tz - pp[2]) / 10.0 > 3.0:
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
    last_wd = 0.0
    while time.time() - t0 < timeout:
        if not maa.alive(ch, pid):
            dead = True; break
        if RELOAD_FLAG.is_set():
            log("  [战斗] 监控标志：备弹不足 → 中断战斗去换弹")
            need_reload = True
            break
        if time.time() - last_wd > 5.0:
            last_wd = time.time()
            try:
                if time.time() - t0 > 6.0:
                    _ey, _ep, _ts = stt.get()
                    if _ts <= 0 or time.time() - _ts > 5.0:
                        log("  [战斗] 瞄准误差 5s 没更新（kread/adb 卡住? 上次=%s）" % (
                            ("%.1fs 前" % (time.time() - _ts)) if _ts > 0 else "从未"))
                        if time.time() - t0 > 8.0:
                            log("  [战斗] 瞄准 >8s 没更新 → 判目标骨骼取不到/已死，放弃该目标换下一个")
                            dead = True
                            break
                        try:
                            import sys as _sys, traceback as _tb
                            _names = {t.ident: t.name for t in threading.enumerate()}
                            for _tid, _fr in _sys._current_frames().items():
                                if _tid == threading.get_ident():
                                    continue
                                log("   [栈] %s:\n%s" % (_names.get(_tid, _tid),
                                    "".join(_tb.format_stack(_fr)[-4:]).rstrip()))
                        except Exception:
                            pass
            except Exception:
                pass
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
    对话逻辑严格同 stage1（do_talk：3m 停 + 锁胸骨 + OCR 对话按钮 + F 推进 + 血条判据）。"""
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


STAGE4_POINT2 = (798.0, 241.0, -38.0)   # stage4 第二段站位 (79.8, 24.1, -3.8)m（0.1m 单位）


def fight_still(pid, cam, ch, mt, timeout=90.0):
    """站在原地锁定开火：只跑 aim_worker（不追怪、不 kite 后退），等目标死/超时。"""
    ch.pop("arr", None)
    stop = threading.Event()
    stt = maa.LockErr()

    def _aim():
        try:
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
    """stage4 第二部分：NPC 对话完 → 寻路到 (79.8,24.1,-3.8)m → 原地不动，
    无视攻击距离锁定开火打 6 个怪（不追怪、不拉扯）。"""
    if main is None:
        sc = classify(pid, base, regs, cam)
        main = sc["main"]
    if main is None:
        log("没找到主号"); return False
    log(">>> stage4: 对话完 → 寻路到站位 (79.8,24.1,-3.8)")
    if not walk_to(pid, cam, mt, main, STAGE4_POINT2[0], STAGE4_POINT2[2], nav, arrive_m=2.0, timeout=240.0):
        log("走不到 stage4 站位"); return False
    sc0 = wait_monsters(pid, base, regs, cam, 1, 30.0)   # 到站位后等怪刷出来（最多30s）
    need = sum(1 for m in sc0["monsters"] if _is_m4004(m)) or 6
    log(">>> stage4 第二部分：站位处扫到 %d 只 m_4004 → 只打这 %d 只 m_4004（新刷的其他类型 8 只留给第三段）" % (need, need))
    killed = 0; bad = set(); t_all = time.time()
    while time.time() - t_all < 420.0 and killed < need:
        if RELOAD_FLAG.is_set():
            mt.stick_off()
            log(">>> stage4 第二部分：备弹不足 → 先换弹")
            reload_now(pid, base, regs, cam, mt, main)
            log(">>> stage4 第二部分：换弹结束，继续")
            continue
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
        ok = fight_still(pid, cam, m, mt, timeout=90.0)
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
    """stage4 第三段：第二段打完 6 怪后 → 前面刷 8 只新怪 → 边寻路到 (134.3,23.2,-12.6) 边锁定开火，
    最后到点停下把这 8 个怪打完。
    实现：走一段(最多12s，walk_to 超时) → 回来重扫，20m 内有怪就停步锁定开火清掉 → 再继续走；
    到点(<=2m)后原地把剩下的怪逐个锁定开火打完。"""
    if main is None:
        sc = classify(pid, base, regs, cam); main = sc["main"]
    if main is None:
        log("没找到主号"); return False
    log(">>> stage4 第三段: 8 只新怪 → 边寻路到 (134.3,23.2,-12.6) 边打，到点停下清完")
    killed = 0; failed = {}; t_all = time.time()
    while time.time() - t_all < 480.0:
        sc = classify(pid, base, regs, cam)
        if sc["main"] is not None:
            main = sc["main"]
        ppos = maa.read_node_pos(pid, main)
        if ppos is None:
            time.sleep(0.2); continue
        monsters = [m for m in sc["monsters"] if failed.get(m["id"], 0) < 2]
        dpt = maa.dist2d(STAGE4_POINT3, ppos)
        if dpt <= 2.0:
            if not monsters:
                log(">>> stage4 第三段: 已到站位 (%.1f,%.1f)，怪清完 → 击杀 %d" % (
                    ppos[0] / 10, ppos[2] / 10, killed))
                return True
            t = min(monsters, key=lambda m: maa.dist2d(m["pos"], ppos))
            log(">>> stage4 第三段[站位] 锁定 0x%04x 名字=%s (%.1fm) → 停下打完" % (
                t["id"], t.get("name", "?"), maa.dist2d(t["pos"], ppos)))
            mt.stick_off()
            ok, need_reload = fight_one(pid, cam, t, mt, main, nav, timeout=60)
            if need_reload:
                reload_now(pid, base, regs, cam, mt, main); continue
            if ok:
                killed += 1
            else:
                failed[t["id"]] = failed.get(t["id"], 0) + 1
                log("   没打死 0x%04x 名字=%s（%d 次）" % (t["id"], t.get("name", "?"), failed[t["id"]]))
            continue
        nbl = [m for m in monsters if maa.dist2d(m["pos"], ppos) <= maa.ENGAGE_DIST_M]
        if nbl:
            t = min(nbl, key=lambda m: maa.dist2d(m["pos"], ppos))
            log(">>> stage4 第三段[途中] 锁定 0x%04x 名字=%s (%.1fm) → 停步开火" % (
                t["id"], t.get("name", "?"), maa.dist2d(t["pos"], ppos)))
            mt.stick_off()
            ok, need_reload = fight_one(pid, cam, t, mt, main, nav, timeout=60)
            if need_reload:
                reload_now(pid, base, regs, cam, mt, main); continue
            if ok:
                killed += 1
            else:
                failed[t["id"]] = failed.get(t["id"], 0) + 1
                log("   没打死 0x%04x 名字=%s（%d 次）" % (t["id"], t.get("name", "?"), failed[t["id"]]))
            continue
        # 20m 内没怪 → 朝站位走一段（最多 12s），再回来重扫
        walk_to(pid, cam, mt, main, STAGE4_POINT3[0], STAGE4_POINT3[2], nav, arrive_m=2.0, timeout=12.0)
    log(">>> stage4 第三段超时结束：击杀 %d" % killed)
    return killed > 0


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

    threading.Thread(target=ammo_watch, args=(pid, cam), daemon=True).start()
    log(">>> 备弹监控线程已启动（每 5s OCR 一次，<50 随时置换弹标志）")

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
                    sc4 = classify(pid, base, regs, cam)
                    ok = stage4_second(pid, base, regs, cam, mt, nav, sc4["main"])
                log(">>> stage4 第二部分 %s" % ("完成" if ok else "失败"))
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
