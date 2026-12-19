#!/usr/bin/env python
# -*- coding: utf-8 -*-
# mrzh_auto_aim.py  —  明日之后 副本自动锁敌/开火脚本（内核读内存 + minitouch）
#
# 用法：
#   python mrzh_auto_aim.py          # 开始
#   python mrzh_auto_aim.py --dry    # 只扫目标并打印，不开火
#   python mrzh_auto_aim.py --max 5  # 最多打几个目标
#
# 依赖（需先准备）：
#   1) 内核模块已加载，/data/local/tmp/pclient 可用
#   2) /data/local/tmp/minitouch 存在，脚本会自动用 /dev/input/event8 启动
#   3) 游戏在副本里、人物已进战斗（最好先手动选中/靠近怪）
#
# 流程：内核读小 scudo 段 -> 找 XAnimationComponent -> ModelSkeletal -> SpaceNode
#       -> 排除玩家(离相机最近) 和贴身小号(<8m) -> 最近的人形怪作为目标
#       -> 读目标胸口骨骼(idx16)世界坐标 -> 算 yaw/pitch -> minitouch 触点1滑屏闭环瞄准
#       -> minitouch 触点2 在 (1720,862) 长按开火 -> 目标失效(节点消失) 则换下一个
import os, sys, time, math, socket, struct, subprocess, threading, json, re, queue

# --------- 详细日志：每行带时间戳写 mrzh_auto_aim.log；控制台输出走后台线程，避免控制台被选中/阻塞时卡住主逻辑 ---------
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_auto_aim.log")
_print = print
_logq = queue.Queue()


def _console_writer():
    while True:
        s = _logq.get()
        try:
            _print(s)
        except Exception:
            pass


threading.Thread(target=_console_writer, daemon=True).start()


def log(*args, **kw):
    s = " ".join(str(a) for a in args)
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), s)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        _logq.put_nowait(line)
    except Exception:
        pass


print = log

ADB = r"F:\Program Files\Netease\MuMu\nx_main\adb.exe"
def _pick_dev():
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True).stdout.decode("latin1", "ignore")
        for line in out.splitlines():
            p = line.split()
            if len(p) >= 2 and p[1] == "device":
                return p[0]
    except Exception:
        pass
    return "emulator-5554"


DEV = _pick_dev()
PKG = "com.netease.mrzh.wyzymnqsd"
CAM_OFF = 0x49EE100
XAN_OFF = 0x49D86F0
YAW_PER_PX = 0.186
PITCH_PER_PX = 0.134
PITCH_MIN, PITCH_MAX = -60.0, 45.0
ANCHOR = (1400, 600)   # 视角拖拽点 (1920x1080)
STICK_XY = (500, 790)  # 左下虚拟摇杆锚点 (1920x1080)
FIRE_XY = (1720, 862)  # 开火键 (1920x1080)
FIRE_YAW_PER_PX = 0.185    # 长按开火键时拖动触点2的 yaw 增益（实测 °/px）
FIRE_PITCH_PER_PX = 0.120  # 长按开火键时拖动触点2的 pitch 增益（实测 °/px，向下拖 pitch 减小；主武器3次实测 0.094~0.122 取 0.12）
SNIPER_YAW_PER_PX = 0.066    # 狙击枪长按开镜时拖动触点2的 yaw 增益（实测 °/px）
SNIPER_PITCH_PER_PX = 0.046  # 狙击枪开镜时 pitch 增益（实测 °/px）
SNIPER_FIRE_TOL = 1.5        # 狙击松开开火的对准容差（度）
SNIPER_CYCLE_WAIT = 2.0      # 狙击松开开火后等上膛/冷却（秒；实测1s后长按仍不进入开镜，2s可以）
SNIPER_SCOPE_WAIT = 0.35     # 长按开火键后等开镜动画稳定的时间（秒）
CHEST_IDX = 16         # 胸口骨骼索引
BOSS_AIM_IDX = 18      # Boss 默认瞄准骨（未匹配的 BOSS 用）
# 各 Boss 瞄准骨（2026-12-17 实测）：Boss1 m_11010→18；Boss2 m_11004 老鼠状：4/5 是两只脚，头在脚之间
# → 先试 33 号（离 4/5 中点最近、x 在两只脚之间）；不行换 35 / 31
BOSS_AIM_BY_NAME = {"m_11010": 18, "m_11004": 33}
NEAR_EXCLUDE_M = 8.0   # 离玩家这么近的（小号）不当作目标
DRY = "--dry" in sys.argv
TOUCH_MEM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_touch_event.txt")
FIRE_TOL = 8.0          # 开火起始容差（度）：近战绕圈时误差常在 ±10° 波动，4° 时长时间打不开连点窗口
FIRE_HOLD_S = 5.0       # 锁定后连点开火窗口时长（秒）
FIRE_TAP_GAP = 0.5      # 两次点击开火键的间隔（秒）
FIRE_TAP_MS = 60        # 每次点击按住时长（毫秒）
TURN_TOL_DEG = 6.0      # 寻路时镜头对准路点的容差（度）；对准后摇杆正前推=疾跑
BOSS_NAME_PREFIXES = ("m_11010", "m_11004")   # 巨型 Boss：AABB 远超 humanoid 过滤，单独放行
_CAM_CACHE = {"pid": 0, "cam": 0}   # 同一进程内缓存相机对象地址，重扫时省掉 20 多秒的 find_cam 扫描
CAM_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_cam_cache.json")
BREAD_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_breadcrumbs.json")
DENSE_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_breadcrumbs_dense.json")
ARRIVE_TOL_M = 1.8      # 到达路点判定半径（米）——1.0 时疾跑容易绕过路点不切点，原地绕圈
NEAR_ENGAGE_M = 7.0     # （已不用）原 7m 拉扯阈值，拉扯/风筝逻辑已删除
FIRE_RANGE_M = 20.0     # 到开火点后，清这个范围内的怪
GAP_M = 5.0             # 相邻路线点距离超过此值视为跳跃/传送断点，不自动跨越
RELOCK_M = 20.0         # 玩家离当前路线点超过此值 → 重新定位到最近点


def arg_exclude():
    out = set()
    for i, a in enumerate(sys.argv):
        if a == "--exclude" and i + 1 < len(sys.argv):
            for t in sys.argv[i + 1].split(","):
                try:
                    out.add(int(t, 16))
                except Exception:
                    pass
    return out


def arg_int(name, default):
    try:
        i = sys.argv.index(name)
        return int(sys.argv[i + 1])
    except Exception:
        return default


def sh(cmd, timeout=30):
    try:
        return subprocess.run([ADB, "-s", DEV, "shell", cmd], capture_output=True, timeout=timeout).stdout.decode("latin1")
    except Exception:
        return ""


def get_pid():
    """取游戏主进程：pidof 可能返回多个（含已冻结的残留进程），要选有 libclient.so 的那个。"""
    pids = [t for t in sh("pidof " + PKG).split() if t.isdigit()]
    for t in pids:
        try:
            if "libclient.so" in sh("cat /proc/%s/maps" % t):
                return int(t)
        except Exception:
            pass
    return int(pids[0]) if pids else 0


def kread(pid, addr, n):
    for _ in range(2):
        try:
            o = subprocess.run([ADB, "-s", DEV, "exec-out",
                                "/data/local/tmp/pclient read %d %x %d" % (pid, addr, n)],
                               capture_output=True, timeout=6).stdout
            if len(o) == n:
                return o
        except Exception:
            pass
    return b""


def r_u64(b):
    return struct.unpack("<Q", b)[0] if len(b) == 8 else 0


def maps(pid):
    raw = sh("cat /proc/%d/maps" % pid)
    base = 0
    regs = []
    for l in raw.splitlines():
        sp = l.split()
        if len(sp) < 2:
            continue
        try:
            s, e = [int(x, 16) for x in sp[0].split("-")]
        except Exception:
            continue
        if not base and "libclient.so" in l:
            base = s
        if sp[1].startswith("rw") and "scudo:primary" in l:
            regs.append((s, e, e - s))
    return base, regs


def scan_ptr(pid, regs, value):
    pat = struct.pack("<Q", value)
    hits = []
    for s, e, sz in regs:
        off = 0
        while off < sz:
            n = min(16 * 1024 * 1024, sz - off)
            b = kread(pid, s + off, n)
            if len(b) == n:
                i = -1
                while True:
                    i = b.find(pat, i + 1)
                    if i < 0:
                        break
                    if (s + off + i) % 8 == 0:
                        hits.append(s + off + i)
            off += n
    return hits


def scan_ptr_iter(pid, regs, value):
    """scan_ptr 的惰性版：找到就 yield，可提前 break。"""
    pat = struct.pack("<Q", value)
    for s, e, sz in regs:
        off = 0
        while off < sz:
            n = min(16 * 1024 * 1024, sz - off)
            b = kread(pid, s + off, n)
            if len(b) == n:
                i = -1
                while True:
                    i = b.find(pat, i + 1)
                    if i < 0:
                        break
                    if (s + off + i) % 8 == 0:
                        yield s + off + i
            off += n


def scan_ptr_device(pid, value, timeout=180):
    """设备端 pclient scan：一次 adb 调用，在设备里遍历 rw scudo:primary 段按 8 字节对齐找 value。
    返回命中地址列表；pclient 不支持 scan（旧版）时返回 None，由调用方回退主机扫描。"""
    try:
        p = subprocess.run([ADB, "-s", DEV, "shell",
                            "/data/local/tmp/pclient scan %d %x" % (pid, value)],
                           capture_output=True, timeout=timeout)
    except Exception:
        return None
    txt = p.stdout.decode("latin1", "ignore")
    if not txt.startswith("#scan-v1"):
        return None
    hits = []
    for ln in txt.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        try:
            hits.append(int(ln, 16))
        except Exception:
            pass
    return hits


def kbatch(pid, reqs, timeout=120):
    """批量小读取：一次 adb shell 调 pclient batch 读多个 (addr, n)，返回 bytes 列表（失败项 b""，整体失败 None）。"""
    if not reqs:
        return []
    inp = "".join("%x %x\n" % (int(a), int(n)) for a, n in reqs).encode("ascii")
    try:
        p = subprocess.run([ADB, "-s", DEV, "shell", "/data/local/tmp/pclient batch %d" % pid],
                           input=inp, capture_output=True, timeout=timeout)
    except Exception:
        return None
    lines = []
    for ln in p.stdout.decode("latin1", "ignore").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if ln == "-" or all(ch in "0123456789abcdefABCDEF" for ch in ln):
            lines.append(ln)
    if len(lines) < len(reqs):
        return None
    out = []
    for ln in lines[:len(reqs)]:
        if ln == "-":
            out.append(b"")
        else:
            try:
                out.append(bytes.fromhex(ln))
            except Exception:
                out.append(b"")
    return out


def is_mat64(b):
    if len(b) != 64:
        return False
    r = [struct.unpack_from("<3f", b, o) for o in (0, 16, 32)]
    for v in r:
        if abs(math.sqrt(sum(x * x for x in v)) - 1) > 0.02:
            return False
    for i in range(3):
        for j in range(i + 1, 3):
            if abs(sum(r[i][k] * r[j][k] for k in range(3))) > 0.03:
                return False
    w = struct.unpack_from("<f", b, 60)[0]
    if abs(w - 1) > 0.001:
        return False
    p = struct.unpack_from("<3f", b, 48)
    return all(math.isfinite(x) for x in p) and abs(p[1]) <= 30000


CAM_SUB = {}


def cam_read(pid, cam):
    sub = CAM_SUB.get(cam)
    if not sub:
        q = kread(pid, cam + 24, 8)
        if len(q) != 8:
            return None
        sub = r_u64(q)
        if sub < 0x1000000000:
            return None
        CAM_SUB[cam] = sub
    m = kread(pid, sub + 0x90, 64)
    if not is_mat64(m):
        CAM_SUB.pop(cam, None)
        return None
    r = [struct.unpack_from("<3f", m, o) for o in (0, 16, 32)]
    p = struct.unpack_from("<3f", m, 48)
    yaw = math.atan2(r[2][0], r[2][2]) * 180.0 / math.pi
    pitch = math.asin(max(-1.0, min(1.0, r[2][1]))) * 180.0 / math.pi
    return {"yaw": yaw, "pitch": pitch, "pos": p}


def _cam_candidate_ok(st):
    """同 camloc_vt.js：排除局部空间/远景相机（|pos|<10m 原点附近）、超大坐标、俯视相机。"""
    if not st:
        return False
    p = st["pos"]
    if abs(p[0]) < 100 or abs(p[2]) < 100:
        return False
    if abs(p[0]) > 30000 or abs(p[2]) > 30000:
        return False
    if abs(st["pitch"]) >= 85:
        return False
    return True


def find_cam(pid, base, regs):
    """窄范围(16~48MB scudo，按段大小降序)优先 + 命中即停（同 camloc_vt.js 策略）；
    窄范围没找到再全量兜底。"""
    narrow = [r for r in regs if 16 * 1024 * 1024 <= r[2] <= 48 * 1024 * 1024]
    narrow.sort(key=lambda r: -r[2])
    for rr in (narrow, regs):
        for c in scan_ptr_iter(pid, rr, base + CAM_OFF):
            if _cam_candidate_ok(cam_read(pid, c)):
                return c
    return 0


def load_cam_cache():
    try:
        return json.load(open(CAM_CACHE_FILE, "r", encoding="utf-8"))
    except Exception:
        return {}


def save_cam_cache(pid, base, cam):
    try:
        with open(CAM_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "base": base, "cam": cam, "ts": time.time()}, f)
    except Exception as e:
        print("  (写 cam 缓存失败)", e)


def cam_cache_ok(pid, base, cam):
    """跨启动校验：vptr == base+CAM_OFF 且矩阵合法。只需读几十字节。"""
    if not cam:
        return False
    try:
        v = r_u64(kread(pid, cam, 8))
        if v != base + CAM_OFF:
            return False
        return cam_read(pid, cam) is not None
    except Exception:
        return False


XAN_CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_xan_cache.json")


def load_xan_cache():
    try:
        with open(XAN_CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_xan_cache(pid, base, xans):
    try:
        with open(XAN_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "base": base, "xans": xans, "ts": time.time()}, f)
    except Exception as e:
        print("  (写 XAN 缓存失败)", e)


def _parse_char(pid, xan):
    """由一个 XAnimationComponent 地址解析角色（id/位置/尺寸/node/ms）；不符合条件返回 None。"""
    ms = r_u64(kread(pid, xan + 0xc8, 8))
    if not (0x1000000000 < ms < 0x800000000000):
        return None
    node = r_u64(kread(pid, ms + 0x40, 8))
    if not (0x1000000000 < node < 0x800000000000):
        return None
    b = kread(pid, node - 16, 0x30)
    if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
        return None
    nid = struct.unpack_from("<I", b, 6)[0]
    pos = struct.unpack_from("<3f", b, 32)
    if abs(pos[0]) < 1 and abs(pos[1]) < 1 and abs(pos[2]) < 1:
        return None  # 只剔除 (0,0,0) 占位节点
    ab = kread(pid, node + 292, 48)
    if len(ab) != 48:
        return None
    f = struct.unpack("<12f", ab)
    size = (f[0] - f[3], f[1] - f[4], f[2] - f[5])
    if not (8 <= size[1] <= 30 and 3 <= size[0] <= 45 and 3 <= size[2] <= 45):
        # 非人形尺寸：只有已知巨型 Boss（m_11010 第一只大 Boss / m_11004）放行
        nm = monster_name(model_path(pid, {"ms": ms})).lower()
        if not nm.startswith(BOSS_NAME_PREFIXES):
            return None
    return {"id": nid, "pos": pos, "size": size, "node": node, "ms": ms}


def _parse_chars_batch(pid, xans):
    """批量版 _parse_char：每个 XAN 的多步 kread 合并成 4 次 pclient batch（大幅减少 adb 往返）。"""
    if not xans:
        return []

    def _fallback():
        return [ch for ch in (_parse_char(pid, x) for x in xans) if ch]

    r = kbatch(pid, [(x + 0xc8, 8) for x in xans])
    if r is None:
        return _fallback()
    ms = [r_u64(b) for b in r]
    cand = [(i, ms[i]) for i in range(len(xans)) if 0x1000000000 < ms[i] < 0x800000000000]
    r = kbatch(pid, [(mv + 0x40, 8) for _, mv in cand])
    if r is None:
        return _fallback()
    nodes = [r_u64(b) for b in r]
    cand2 = [(cand[k][0], cand[k][1], nodes[k]) for k in range(len(cand))
             if 0x1000000000 < nodes[k] < 0x800000000000]
    r = kbatch(pid, [(nd - 16, 0x30) for _, _, nd in cand2])
    if r is None:
        return _fallback()
    cand3 = []
    for k, (i, mv, nd) in enumerate(cand2):
        b = r[k]
        if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
            continue
        nid = struct.unpack_from("<I", b, 6)[0]
        pos = struct.unpack_from("<3f", b, 32)
        if abs(pos[0]) < 1 and abs(pos[1]) < 1 and abs(pos[2]) < 1:
            continue
        cand3.append((i, mv, nd, nid, pos))
    r = kbatch(pid, [(nd + 292, 48) for _, _, nd, _, _ in cand3])
    if r is None:
        return _fallback()
    out = []
    for k, (i, mv, nd, nid, pos) in enumerate(cand3):
        ab = r[k]
        if len(ab) != 48:
            continue
        f = struct.unpack("<12f", ab)
        size = (f[0] - f[3], f[1] - f[4], f[2] - f[5])
        if not (8 <= size[1] <= 30 and 3 <= size[0] <= 45 and 3 <= size[2] <= 45):
            nm = monster_name(model_path(pid, {"ms": mv})).lower()
            if not nm.startswith(BOSS_NAME_PREFIXES):
                continue
        out.append({"id": nid, "pos": pos, "size": size, "node": nd, "ms": mv})
    return out


_LAST_FULL = [0.0, None]   # 上次全量扫描时间 / (pid,base) —— 定期全量才能发现新刷的怪


def scan_chars(pid, base, regs, fast=True):
    """扫角色。
    fast=True：先验证上次的 XAN 地址缓存（读 8 字节校验 vptr，和相机缓存一个思路）。
    全部缓存地址都还有效 → 直接用（快）；否则回退全量 scan_ptr 并更新缓存。
    每 4s 强制一次全量（只验旧缓存发现不了新刷出来的怪）。CLI 加 --full-scan 可强制全量。"""
    _force = (_LAST_FULL[1] != (pid, base)) or (time.time() - _LAST_FULL[0] > 4.0)
    if fast and "--full-scan" not in sys.argv and not _force:
        cache = load_xan_cache()
        if cache.get("pid") == pid and cache.get("base") == base:
            old = cache.get("xans") or []
            good = []
            rb = kbatch(pid, [(a, 8) for a in old])
            if rb is not None:
                for a, b in zip(old, rb):
                    if r_u64(b) == base + XAN_OFF:
                        good.append(a)
            else:
                for a in old:
                    try:
                        if r_u64(kread(pid, a, 8)) == base + XAN_OFF:
                            good.append(a)
                    except Exception:
                        pass
            if old and len(good) == len(old):
                out = _parse_chars_batch(pid, good)
                print("  [快扫] XAN 缓存命中 %d/%d → 角色 %d" % (len(good), len(old), len(out)))
                return out
            if good:
                print("  [快扫] XAN 缓存部分失效 %d/%d → 回退全量扫描" % (len(good), len(old)))
    hit_list = scan_ptr_device(pid, base + XAN_OFF)
    if hit_list is not None:
        print("  [设备端] pclient scan 命中 XAN %d" % len(hit_list))
    else:
        hit_list = scan_ptr(pid, regs, base + XAN_OFF)
        print("  [主机] scan_ptr 命中 XAN %d" % len(hit_list))
    _LAST_FULL[0] = time.time(); _LAST_FULL[1] = (pid, base)
    out = _parse_chars_batch(pid, hit_list)
    save_xan_cache(pid, base, hit_list)
    print("  [全量] XAN 命中 %d → 角色 %d（缓存已更新）" % (len(hit_list), len(out)))
    return out


def world_point(pid, ch, idx):
    ms, node = ch["ms"], ch["node"]
    arr = ch.get("arr")
    if not arr or (time.time() - ch.get("arr_t", 0)) > 2.0:
        anim = r_u64(kread(pid, ms + 0x440, 8))
        if not (0x1000000000 < anim < 0x800000000000):
            return None
        arr = r_u64(kread(pid, anim + 0x2c8, 8))
        if not (0x1000000000 < arr < 0x800000000000):
            return None
        ch["arr"] = arr
        ch["arr_t"] = time.time()
    lb = kread(pid, arr + idx * 64 + 48, 12)
    if len(lb) != 12:
        ch.pop("arr", None)
        return None
    local = struct.unpack("<3f", lb)
    nb = kread(pid, node + 0x10, 0x50)
    if len(nb) != 0x50:
        return None
    T = struct.unpack_from("<3f", nb, 0)
    R = [struct.unpack_from("<3f", nb, 0x18 + r * 12) for r in range(3)]
    return tuple(T[i] + sum(R[i][j] * local[j] for j in range(3)) for i in range(3))


def node_aabb_center(pid, ch):
    """节点位姿 + AABB 局部中心 → 身体中心世界坐标（Boss 瞄准用，不依赖骨骼索引）。"""
    nb = kread(pid, ch["node"] + 0x10, 0x50)
    if len(nb) != 0x50:
        return None
    T = struct.unpack_from("<3f", nb, 0)
    R = [struct.unpack_from("<3f", nb, 0x18 + r * 12) for r in range(3)]
    ab = kread(pid, ch["node"] + 292, 48)
    if len(ab) != 48:
        return None
    f = struct.unpack("<12f", ab)
    mx = f[0:3]; mn = f[3:6]
    if any(not math.isfinite(v) for v in list(mx) + list(mn)):
        return None
    c = [(mx[i] + mn[i]) / 2.0 for i in range(3)]
    return tuple(T[i] + sum(R[i][j] * c[j] for j in range(3)) for i in range(3))


def aim_point(pid, ch):
    """瞄准点：普通怪用胸骨 CHEST_IDX(16)；Boss 按 BOSS_AIM_BY_NAME 选骨（m_11010→18, m_11004→4），
    默认 BOSS_AIM_IDX；arr 有 2s TTL。取不到时 Boss 退回 AABB 中心。"""
    if ch.get("boss"):
        nm = (ch.get("name") or "").lower()
        idx = BOSS_AIM_IDX
        for k, v in BOSS_AIM_BY_NAME.items():
            if nm.startswith(k):
                idx = v
                break
    else:
        idx = CHEST_IDX
    p = world_point(pid, ch, idx)
    if p is not None:
        return p
    if ch.get("boss"):
        return node_aabb_center(pid, ch)
    return None


def alive(ch, pid):
    b = kread(pid, ch["node"] - 16, 0x30)
    if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
        return False
    return struct.unpack_from("<I", b, 6)[0] == ch["id"]


def norm(a):
    return (a + 540) % 360 - 180


def raw_xy(sx, sy, maxX=1080, maxY=1920, W=1920, H=1080):
    return (round(maxX * (1 - sy / H)), round(maxY * sx / W))


def mt_connect():
    for _ in range(3):
        s = None
        try:
            s = socket.create_connection(("127.0.0.1", 1111), timeout=2)
            s.settimeout(1)
            buf = b""
            t = time.time()
            while b"$" not in buf and time.time() - t < 0.8:
                d = s.recv(1024)
                if not d:
                    break
                buf += d
            if b"$" in buf:
                return s
            try:
                s.close()
            except Exception:
                pass
        except Exception:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass
        time.sleep(0.3)
    return None


def mt_test_swipe(dx):
    s = mt_connect()
    if s is None:
        return False
    try:
        a = raw_xy(ANCHOR[0], ANCHOR[1])
        b = raw_xy(ANCHOR[0] + dx, ANCHOR[1])
        s.sendall(("d 1 %d %d 50\nc\n" % a).encode())
        time.sleep(0.03)
        for i in range(1, 6):
            xx = round(a[0] + (b[0] - a[0]) * i / 5)
            yy = round(a[1] + (b[1] - a[1]) * i / 5)
            s.sendall(("m 1 %d %d 50\nc\n" % (xx, yy)).encode())
            time.sleep(0.03)
        s.sendall(b"u 1\nc\n")
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _start_minitouch(ev):
    sh("killall minitouch 2>/dev/null")
    time.sleep(0.2)
    sh("nohup /data/local/tmp/minitouch -d /dev/input/event%d >/dev/null 2>&1 &" % ev)
    time.sleep(0.7)
    s = mt_connect()
    if s is None:
        return False
    try:
        s.close()
    except Exception:
        pass
    return True


def get_touch_event_by_display():
    """用 dumpsys input + focused display 算游戏触摸屏事件，避免乱滑试探。"""
    try:
        fd = int(sh("getprop nemud.current.focused_display").strip())
    except Exception:
        return None, None, {}
    try:
        out = subprocess.run([ADB, "-s", DEV, "shell", "dumpsys input"],
                             capture_output=True, timeout=30).stdout
    except Exception:
        return fd, None, {}
    txt = ""
    for enc in ("utf-8", "utf-16"):
        try:
            s = out.decode(enc)
            if "Xiaomi Touchscreen" in s:
                txt = s
                break
        except Exception:
            pass
    reader = {}
    for m in re.finditer(r'^\s*(\d+): Xiaomi Touchscreen\s*$', txt, re.M):
        seg = txt[m.end():m.end() + 800]
        p = re.search(r'Path: /dev/input/event(\d+)', seg)
        if p:
            reader[int(m.group(1))] = int(p.group(1))
    ev_by_disp = {}
    for m in re.finditer(r'^\s*Device (\d+): Xiaomi Touchscreen\s*$', txt, re.M):
        seg = txt[m.end():m.end() + 6000]
        nxt = seg.find("\n  Device ")
        if nxt > 0:
            seg = seg[:nxt]
        e = re.search(r'EventHub Devices: \[ (\d+) \]', seg)
        d = re.search(r'Viewport INTERNAL: displayId=(\d+)', seg)
        if e and d:
            ev = reader.get(int(e.group(1)))
            if ev is not None:
                ev_by_disp[int(d.group(1))] = ev
    return fd, ev_by_disp.get(fd), ev_by_disp


def ensure_minitouch(pid, cam):
    """按 focused display 的映射选触摸屏（不滑屏试探）；解析失败才退回 yaw 试探。"""
    fl = subprocess.run([ADB, "-s", DEV, "forward", "--list"], capture_output=True).stdout.decode("latin1")
    if "tcp:1111" not in fl:
        subprocess.run([ADB, "-s", DEV, "forward", "tcp:1111", "localabstract:minitouch"], capture_output=True)
    fd, ev, mapping = get_touch_event_by_display()
    if ev is not None:
        if _start_minitouch(ev):
            try:
                with open(TOUCH_MEM, "w") as f:
                    f.write(str(ev))
            except Exception:
                pass
            print("[touch] focused display %s -> event%d (map %s)" % (fd, ev, mapping))
            return True
    # fallback：记住的 event + 12/8/4，滑一下看 yaw 变化
    cands = []
    try:
        with open(TOUCH_MEM, "r") as f:
            v = int(f.read().strip())
        if v in (4, 8, 12):
            cands.append(v)
    except Exception:
        pass
    for ev2 in (12, 8, 4):
        if ev2 not in cands:
            cands.append(ev2)
    for ev2 in cands:
        if not _start_minitouch(ev2):
            continue
        before = cam_read(pid, cam)
        if not before:
            return False
        if not mt_test_swipe(50):
            continue
        time.sleep(0.3)
        after = cam_read(pid, cam)
        if after and abs(norm(after["yaw"] - before["yaw"])) > 2.0:
            mt_test_swipe(-50)
            time.sleep(0.15)
            try:
                with open(TOUCH_MEM, "w") as f:
                    f.write(str(ev2))
            except Exception:
                pass
            print("[touch] game touchscreen = event%d (swipe test)" % ev2)
            return True
    return False


class MT:
    """单条常驻 minitouch 连接 + 锁；触点1滑屏，触点2开火。"""
    def __init__(self):
        self.s = None
        self.lock = threading.Lock()
        self.fire_is_down = False
        self.fire_pos = (float(FIRE_XY[0]), float(FIRE_XY[1]))
        self.stick_down = False
        self.stick_phi = None
        self.stick_radius = None

    def _ensure(self):
        if self.s is None:
            self.s = mt_connect()
        return self.s is not None

    def _drop(self):
        try:
            if self.s is not None:
                self.s.close()
        except Exception:
            pass
        self.s = None
        self.fire_is_down = False
        self.stick_down = False
        self.stick_phi = None
        self.stick_radius = None

    def stick(self, phi_deg, radius=None):
        """摇杆触点0：phi=0=屏幕正上=当前相机前方；默认前方±45°推360(奔跑)，其余90(走)。"""
        if radius is None:
            radius = 360 if abs(phi_deg) <= 45 else 90
        with self.lock:
            if not self._ensure():
                return False
            try:
                if (self.stick_down and self.stick_phi is not None
                        and self.stick_radius == radius
                        and abs(norm(phi_deg - self.stick_phi)) < 8):
                    return True
                a = raw_xy(STICK_XY[0], STICK_XY[1])
                rad = math.radians(phi_deg)
                b = raw_xy(STICK_XY[0] + math.sin(rad) * radius,
                           STICK_XY[1] - math.cos(rad) * radius)
                if not self.stick_down:
                    self.s.sendall(("d 0 %d %d 50\nc\n" % a).encode())
                    self.stick_down = True
                    time.sleep(0.04)
                self.s.sendall(("m 0 %d %d 50\nc\n" % b).encode())
                self.stick_phi = phi_deg
                self.stick_radius = radius
                return True
            except Exception:
                self._drop()
                return False

    def stick_off(self):
        with self.lock:
            if not self.stick_down:
                return True
            try:
                if self.s is not None:
                    self.s.sendall(b"u 0\nc\n")
            except Exception:
                pass
            self.stick_down = False
            self.stick_phi = None
            self.stick_radius = None
            return True

    def swipe(self, dx, dy, steps=5, ms=150):
        with self.lock:
            if not self._ensure():
                return False
            try:
                a = raw_xy(ANCHOR[0], ANCHOR[1])
                b = raw_xy(ANCHOR[0] + dx, ANCHOR[1] + dy)
                self.s.sendall(("d 1 %d %d 50\nc\n" % a).encode())
                time.sleep(0.025)
                for i in range(1, steps + 1):
                    xx = round(a[0] + (b[0] - a[0]) * i / steps)
                    yy = round(a[1] + (b[1] - a[1]) * i / steps)
                    self.s.sendall(("m 1 %d %d 50\nc\n" % (xx, yy)).encode())
                    time.sleep(ms / 1000.0 / steps)
                self.s.sendall(b"u 1\nc\n")
                return True
            except Exception:
                self._drop()
                return False

    def fire_down(self):
        with self.lock:
            if self.fire_is_down:
                return True
            if not self._ensure():
                return False
            try:
                r = raw_xy(FIRE_XY[0], FIRE_XY[1])
                self.s.sendall(("d 2 %d %d 50\nc\n" % r).encode())
                self.fire_is_down = True
                self.fire_pos = (float(FIRE_XY[0]), float(FIRE_XY[1]))
                return True
            except Exception:
                self._drop()
                return False

    def fire_up(self):
        with self.lock:
            if not self.fire_is_down:
                return True
            try:
                if self.s is not None:
                    self.s.sendall(b"u 2\nc\n")
            except Exception:
                pass
            self.fire_is_down = False
            return True

    def fire_drag_to(self, sx, sy, steps=3, ms=20):
        """按住开火键时把触点2从 fire_pos 移到屏幕 (sx,sy)（1920x1080 px）——开火中微拖修正视角。"""
        with self.lock:
            if not self.fire_is_down:
                return False
            if not self._ensure():
                return False
            try:
                x0, y0 = self.fire_pos
                for i in range(1, steps + 1):
                    f = i / float(steps)
                    x = x0 + (sx - x0) * f
                    y = y0 + (sy - y0) * f
                    r = raw_xy(x, y)
                    self.s.sendall(("m 2 %d %d 50\nc\n" % r).encode())
                    time.sleep(ms / 1000.0 / steps)
                self.fire_pos = (float(sx), float(sy))
                return True
            except Exception:
                self._drop()
                return False

    def fire_tap(self, ms=FIRE_TAP_MS):
        """点击一次开火键：按下 ms 毫秒后松开。"""
        with self.lock:
            if not self._ensure():
                return False
            try:
                r = raw_xy(FIRE_XY[0], FIRE_XY[1])
                self.s.sendall(("d 2 %d %d 50\nc\n" % r).encode())
                self.fire_is_down = True
                time.sleep(max(10, ms) / 1000.0)
                self.s.sendall(b"u 2\nc\n")
                self.fire_is_down = False
                return True
            except Exception:
                self._drop()
                return False


class LockErr:
    def __init__(self):
        self.lock = threading.Lock()
        self.ey = 999.0
        self.ep = 999.0
        self.ts = 0.0

    def set(self, ey, ep):
        with self.lock:
            self.ey = ey
            self.ep = ep
            self.ts = time.time()

    def get(self):
        with self.lock:
            return self.ey, self.ep, self.ts


def aim_correct(mt, ey, ep, deadband=0.25, min_px=0.5, fire_yaw_gain=None, fire_pitch_gain=None):
    """按 yaw/pitch 误差(度)修正准心：
    - 开火键按住中：拖动触点2（开火键本身）微调视角（默认 0.185°/px yaw、0.135°/px pitch；
      狙击开镜时传 fire_yaw_gain=SNIPER_YAW_PER_PX / fire_pitch_gain=SNIPER_PITCH_PER_PX），
      自动选 ±360° 等价角让拖动落在屏幕内；不再用触点1滑屏（模拟器不能同时按住+划屏）。
    - 没按开火：正常触点1滑屏（YAW_PER_PX / PITCH_PER_PX）。
    返回 True=发送了修正动作。"""
    if abs(ey) <= deadband and abs(ep) <= deadband:
        return False
    if mt.fire_is_down:
        gy = fire_yaw_gain or FIRE_YAW_PER_PX
        gp = fire_pitch_gain or FIRE_PITCH_PER_PX
        fx, fy = mt.fire_pos
        best = None
        for a in (ey, ey - 360.0, ey + 360.0):
            nx = fx + a / gy
            if 4.0 <= nx <= 1916.0 and (best is None or abs(a) < abs(best[0])):
                best = (a, nx)
        if best is None:
            nx = max(4.0, min(1916.0, fx + ey / gy))
        else:
            nx = best[1]
        ny = max(4.0, min(1076.0, fy - ep / gp))
        if abs(nx - fx) < 0.7 and abs(ny - fy) < 0.7:
            return False
        return mt.fire_drag_to(nx, ny)
    dx = max(-220.0, min(220.0, ey / YAW_PER_PX))
    dy = max(-220.0, min(220.0, -ep / PITCH_PER_PX))
    if abs(dx) < min_px and abs(dy) < min_px:
        return False
    return mt.swipe(dx, dy)


def aim_worker(pid, cam, ch, mt, st, stop):
    """持续锁定 + 长按开火键：有目标就按住开火键不松（直到线程停止/目标没了），期间持续滑屏修准心。"""
    last_ok = time.time()
    warned = False
    swipe_fail_t = 0.0
    tp_none_since = None
    while not stop.is_set():
        c = cam_read(pid, cam)
        if not c:
            if not warned and time.time() - last_ok > 2.0:
                print("   [瞄准] 相机连续 %.1fs 读不到（卡顿/被挡?）" % (time.time() - last_ok))
                warned = True
            time.sleep(0.02)
            continue
        if warned:
            print("   [瞄准] 相机恢复读取")
            warned = False
        last_ok = time.time()
        tp = aim_point(pid, ch)
        if tp is None:
            if tp_none_since is None:
                tp_none_since = time.time()
            elif time.time() - tp_none_since > 2.0 and int(time.time()) % 5 == 0:
                print("   [瞄准] 目标骨骼取不到（aim_point=None 已 %.1fs）" % (time.time() - tp_none_since))
            time.sleep(0.02)
            continue
        tp_none_since = None
        dv = [tp[i] - c["pos"][i] for i in range(3)]
        L = math.sqrt(sum(v * v for v in dv))
        if L < 1:
            time.sleep(0.02)
            continue
        ty = math.degrees(math.atan2(dv[0], dv[2]))
        tpitch = max(PITCH_MIN, min(PITCH_MAX, math.degrees(math.asin(dv[1] / L))))
        ey = norm(ty - c["yaw"])
        ep = tpitch - c["pitch"]
        st.set(ey, ep)
        # 长按开火：有目标就按住开火键不松（目标死/线程停止才由下面 fire_up）
        if not mt.fire_is_down:
            if mt.fire_down():
                print("   [开火] 按住开火键（长按，目标 %.1fm）" % (L / 10.0))
        aim_correct(mt, ey, ep, deadband=0.4, min_px=0.7)
        time.sleep(0.02)
    mt.fire_up()


def aim_worker_sniper(pid, cam, ch, mt, st, stop):
    """狙击枪专用：长按开火键=开镜并锁定（开镜期间拖动触点2修正，灵敏度 0.066/0.046 °/px），
    对准（≤SNIPER_FIRE_TOL）后松开开火键=射击；松开后等 SNIPER_CYCLE_WAIT 再按下一次，直到 stop。"""
    last_shot = 0.0
    tp_none_since = None
    while not stop.is_set():
        c = cam_read(pid, cam)
        if not c:
            time.sleep(0.02); continue
        tp = aim_point(pid, ch)
        if tp is None:
            if tp_none_since is None:
                tp_none_since = time.time()
            elif time.time() - tp_none_since > 2.0 and int(time.time()) % 5 == 0:
                print("   [狙击] 目标骨骼取不到（aim_point=None 已 %.1fs）" % (time.time() - tp_none_since))
            time.sleep(0.02); continue
        tp_none_since = None
        dv = [tp[i] - c["pos"][i] for i in range(3)]
        L = math.sqrt(sum(v * v for v in dv))
        if L < 1:
            time.sleep(0.02); continue
        ty = math.degrees(math.atan2(dv[0], dv[2]))
        tpitch = max(PITCH_MIN, min(PITCH_MAX, math.degrees(math.asin(dv[1] / L))))
        ey = norm(ty - c["yaw"]); ep = tpitch - c["pitch"]
        st.set(ey, ep)
        if not mt.fire_is_down:
            if time.time() - last_shot < SNIPER_CYCLE_WAIT:
                time.sleep(0.03); continue
            # 开镜前先用普通滑屏（0.186/0.134）把大误差转过来（开镜后拖动行程有限：右边只有~13°）
            if abs(ey) > 8.0 or abs(ep) > 8.0:
                aim_correct(mt, ey, ep, deadband=1.0, min_px=0.7)
                time.sleep(0.05); continue
            if mt.fire_down():
                print("   [狙击] 按住开火键开镜（目标 %.1fm，误差 %.2f°, %.2f°）" % (L / 10.0, ey, ep))
                time.sleep(SNIPER_SCOPE_WAIT)
            continue
        if abs(ey) <= SNIPER_FIRE_TOL and abs(ep) <= SNIPER_FIRE_TOL:
            mt.fire_up(); last_shot = time.time()
            print("   [狙击] 松开开火 误差=(%.2f°, %.2f°)" % (ey, ep))
            continue
        aim_correct(mt, ey, ep, deadband=0.25, min_px=0.5,
                    fire_yaw_gain=SNIPER_YAW_PER_PX, fire_pitch_gain=SNIPER_PITCH_PER_PX)
        time.sleep(0.02)
    mt.fire_up()


def fire_worker(mt, st, stop):
    """兜底：脱锁/数据过期时立刻松开火（开火由 aim_worker 同步触发）。"""
    while not stop.is_set():
        ey, ep, ts = st.get()
        stale = (time.time() - ts) > 0.5
        if mt.fire_is_down and (stale or abs(ey) > FIRE_TOL + 0.6 or abs(ep) > FIRE_TOL + 0.6):
            mt.fire_up()
        time.sleep(0.005)
    mt.fire_up()


def aim_at(pid, cam, ch, tol=0.6, maxit=6):
    for _ in range(maxit):
        st = cam_read(pid, cam)
        if not st:
            return False
        tp = aim_point(pid, ch)
        if tp is None:
            return False
        dv = [tp[i] - st["pos"][i] for i in range(3)]
        L = math.sqrt(sum(v * v for v in dv))
        if L < 1:
            return False
        ty = math.degrees(math.atan2(dv[0], dv[2]))
        tpitch = max(PITCH_MIN, min(PITCH_MAX, math.degrees(math.asin(dv[1] / L))))
        ey = norm(ty - st["yaw"])
        ep = tpitch - st["pitch"]
        if abs(ey) <= tol and abs(ep) <= tol:
            return True
        dx = max(-220, min(220, ey / YAW_PER_PX))
        dy = max(-220, min(220, -ep / PITCH_PER_PX))
        mt_swipe(dx, dy)
        time.sleep(0.20)
    return False


def ensure_kernel():
    """内核模块已隐藏（lsmod 看不到）：pclient selftest 判断是否已加载；没加载就 insmod；设备未上线则等最多 30s。"""
    global DEV

    def pick_online():
        try:
            o = subprocess.run([ADB, "devices"], capture_output=True).stdout.decode("latin1", "ignore")
            for line in o.splitlines():
                p = line.split()
                if len(p) >= 2 and p[1] == "device":
                    DEV = p[0]
                    return True
        except Exception:
            pass
        return False

    def selftest():
        try:
            o = subprocess.run([ADB, "-s", DEV, "shell", "/data/local/tmp/pclient selftest"],
                               capture_output=True, timeout=20).stdout.decode("latin1")
        except Exception:
            o = ""
        return "ok=1" in o

    if not pick_online():
        print("[kernel] 没看到在线设备，尝试 adb connect 127.0.0.1:16384 ...")
        for port in ("16384", "7555", "5555"):
            try:
                subprocess.run([ADB, "connect", "127.0.0.1:" + port], capture_output=True, timeout=10)
            except Exception:
                pass
            if pick_online():
                break
    if not pick_online():
        print("[kernel] 等待设备上线...")
        t0 = time.time()
        while time.time() - t0 < 30 and not pick_online():
            time.sleep(1)
        if not pick_online():
            print("[kernel] 没找到 adb 在线设备")
            return False
    if selftest():
        print("[kernel] already loaded (selftest ok=1)")
        return True
    print("[kernel] not loaded -> insmod /data/local/tmp/paradise_x86.ko")
    try:
        r = subprocess.run([ADB, "-s", DEV, "shell", "insmod /data/local/tmp/paradise_x86.ko"],
                           capture_output=True, timeout=20)
        if r.returncode != 0:
            print("[kernel] insmod rc=%d %s" % (r.returncode, r.stderr.decode("latin1", "ignore")[:200]))
    except Exception as e:
        print("[kernel] insmod error:", e)
    time.sleep(0.5)
    ok = selftest()
    if ok:
        print("[kernel] insmod ok (selftest ok=1)")
    return ok


def dist2d(a, b):
    return math.hypot(a[0] - b[0], a[2] - b[2]) / 10.0


def read_node_pos(pid, ch):
    b = kread(pid, ch["node"] - 16, 0x30)
    if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
        return None
    if struct.unpack_from("<I", b, 6)[0] != ch["id"]:
        return None
    return struct.unpack_from("<3f", b, 32)


def model_path(pid, ch):
    """类别指纹：Animator(ms+0x440) +0x268 -> 模型路径字符串（如 character\\monsters\\m_4001_1\\...gim）。"""
    try:
        ms = ch["ms"]
        anim = r_u64(kread(pid, ms + 0x440, 8))
        if not (0x1000000000 < anim < 0x800000000000):
            return ""
        p = r_u64(kread(pid, anim + 0x268, 8))
        if not (0x1000000000 < p < 0x800000000000):
            return ""
        b = kread(pid, p, 160)
        i = b.find(b"\x00")
        if i >= 0:
            b = b[:i]
        if len(b) < 4:
            return ""
        return b.decode("latin1", "ignore")
    except Exception:
        return ""


def monster_name(model):
    """从模型路径取短名（如 character\\monsters\\m_4007\\m_4007.gim -> m_4007）。"""
    if not model:
        return "?"
    s = model.replace("/", "\\").rstrip("\\")
    parts = s.split("\\")
    base = parts[-1] if parts else s
    if base.lower().endswith(".gim"):
        base = base[:-4]
    if not base and len(parts) >= 2:
        base = parts[-2]
    return base or "?"


def is_combat_target(name, model):
    r"""目标怪判定：凡名字 n_ / npc 前缀、或模型在 npc_dress / \monsters\n_ 下 = NPC，一律排除；
    其余按模型前缀白名单（\monsters\m_ 或 monster_dress\）。"""
    low = (model or "").lower()
    nm = (name or "").lower()
    if nm.startswith("n_") or nm.startswith("npc") or nm.startswith("m_1030"):
        return False   # n_/npc = NPC；m_1030 也是 NPC（2026-12-17 实测 0xf28e）
    if ("npc_dress" in low) or ("\\monsters\\n_" in low) or ("/monsters/n_" in low):
        return False
    return (("\\monsters\\m_" in low) or ("/monsters/m_" in low) or ("monster_dress" in low))


def route_path():
    for i, a in enumerate(sys.argv):
        if a == "--route" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    if os.path.exists(DENSE_JSON):
        return DENSE_JSON
    return BREAD_JSON


def load_points():
    path = route_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            db = json.load(f)
        pts = [dict(p) for p in db.get("points", []) if p.get("type") in ("path", "fire")]
        pts.sort(key=lambda p: p.get("seq", 0))
        print("路线文件:", path)
        return pts
    except Exception as e:
        print("读面包屑失败:", e)
        return []


# ---------------- 密集点 → 稀疏导航图 ----------------
NAV_CELL = 10           # 0.1m 单位：10 = 1m 网格
NAV_LINK_M = 2.2        # 建边半径（米）——收紧后 A* 只能沿录制轨迹绕弯（路子发夹弯多），恢复 2.2
ENGAGE_DIST_M = 20.0    # 离怪 ≤ 此值就停下开打


def dnode(a, b):
    return math.hypot(a["x"] - b["x"], a["z"] - b["z"]) / 10.0


NAV_VERSION = 5


def build_nav(pts):
    """密集点 → 2.5D 1m 栅格图（CSR 邻接，缓存友好）：
    - 每个 (x/1m, z/1m, y/2m) 格一个节点（每格只留代表点）；
    - 边：8 邻格内（高差 ≤1.5m、平面距 ≤1.6m）+ 原录制顺序相邻（≤GAP_M，保连通）；
    - XZ 网格索引用于最近点查询；预计算连通分量。"""
    from array import array
    keys = {}; nodes = []; raw = []
    for p in pts:
        ix = int(math.floor(p["x"] / NAV_CELL)); iz = int(math.floor(p["z"] / NAV_CELL))
        iy = int(math.floor((p.get("y") or 0) / 20))
        k = (ix, iz, iy)
        nid = keys.get(k)
        if nid is None:
            nid = len(nodes); keys[k] = nid
            nodes.append({"x": p["x"], "y": p.get("y") or 0, "z": p["z"], "seq": p.get("seq")})
        raw.append(nid)
    n = len(nodes)
    adj = [set() for _ in range(n)]
    for a, b in zip(raw, raw[1:]):
        if a != b and dnode(nodes[a], nodes[b]) <= GAP_M:
            adj[a].add(b); adj[b].add(a)
    grid = {}
    for i, nd in enumerate(nodes):
        grid.setdefault((int(math.floor(nd["x"] / NAV_CELL)), int(math.floor(nd["z"] / NAV_CELL))), []).append(i)
    for i, nd in enumerate(nodes):
        ix = int(math.floor(nd["x"] / NAV_CELL)); iz = int(math.floor(nd["z"] / NAV_CELL))
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                if dx == 0 and dz == 0:
                    continue
                for j in grid.get((ix + dx, iz + dz), ()):
                    if abs(nd["y"] - nodes[j]["y"]) > 15:    # 1.5m 高差内才连（防穿楼板）
                        continue
                    if dnode(nd, nodes[j]) <= 1.6:
                        adj[i].add(j); adj[j].add(i)
    start = array("i", [0]); ids = array("i"); ws = array("f")
    for i in range(n):
        for j in adj[i]:
            ids.append(j); ws.append(dnode(nodes[i], nodes[j]))
        start.append(len(ids))
    comp = [-1] * n; cid = 0
    for i in range(n):
        if comp[i] >= 0:
            continue
        stack = [i]; comp[i] = cid
        while stack:
            u = stack.pop()
            for e in range(start[u], start[u + 1]):
                v = ids[e]
                if comp[v] < 0:
                    comp[v] = cid; stack.append(v)
        cid += 1
    return {"nodes": nodes, "start": start, "ids": ids, "ws": ws, "grid": grid, "comp": comp, "ncomp": cid}


def load_or_build_nav(pts, sig=""):
    """带磁盘缓存（pickle）的建图：数据文件大小/mtime/点数变了自动重建。"""
    import pickle, hashlib
    cache = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mrzh_nav_cache.pkl")
    key = "%d|%s|%d" % (NAV_VERSION, sig, len(pts))
    h = hashlib.md5(key.encode()).hexdigest()
    try:
        with open(cache, "rb") as f:
            c = pickle.load(f)
        if c.get("h") == h and c.get("nav"):
            return c["nav"]
    except Exception:
        pass
    nav = build_nav(pts)
    try:
        with open(cache, "wb") as f:
            pickle.dump({"h": h, "nav": nav}, f)
        print("导航图已缓存:", cache)
    except Exception as e:
        print("  (nav 缓存写失败)", e)
    return nav


def nav_nearest(nav, pos):
    """网格找最近关键点（按 XZ），找不到再回退全表。"""
    nodes = nav["nodes"]; grid = nav["grid"]
    ix = int(math.floor(pos[0] / NAV_CELL)); iz = int(math.floor(pos[2] / NAV_CELL))
    best = None; bd = 1e30
    for r in range(0, 6):
        for dx in range(-r, r + 1):
            for dz in range(-r, r + 1):
                if r > 0 and max(abs(dx), abs(dz)) != r:
                    continue
                for i in grid.get((ix + dx, iz + dz), ()):
                    dd = (nodes[i]["x"] - pos[0]) ** 2 + (nodes[i]["z"] - pos[2]) ** 2
                    if dd < bd:
                        bd = dd; best = i
        if best is not None:
            return best, math.sqrt(bd) / 10.0
    for i, nd in enumerate(nodes):
        dd = (nd["x"] - pos[0]) ** 2 + (nd["z"] - pos[2]) ** 2
        if dd < bd:
            bd = dd; best = i
    return best, math.sqrt(bd) / 10.0


def nav_astar(nav, sid, gid, max_expand=30000):
    import heapq
    nodes = nav["nodes"]; start = nav["start"]; ids = nav["ids"]; wts = nav["ws"]
    gx = nodes[gid]["x"]; gz = nodes[gid]["z"]
    def h(i):
        return math.hypot(nodes[i]["x"] - gx, nodes[i]["z"] - gz) / 10.0
    openh = [(h(sid), 0.0, sid)]
    g = {sid: 0.0}; parent = {sid: -1}; closed = set(); exp = 0
    while openh:
        f, gc, u = heapq.heappop(openh)
        if u in closed:
            continue
        closed.add(u)
        if u == gid:
            path = []; x = gid
            while x != -1:
                path.append(x); x = parent[x]
            path.reverse(); return path
        exp += 1
        if exp > max_expand:
            return None
        for e in range(start[u], start[u + 1]):
            v = ids[e]
            if v in closed:
                continue
            ng = gc + wts[e]
            if ng < g.get(v, 1e30):
                g[v] = ng; parent[v] = u
                heapq.heappush(openh, (ng + h(v), ng, v))
    return None


def _pt_seg_dist2d(p, a, b):
    px, pz = p[0], p[2]; ax, az = a[0], a[2]; bx, bz = b[0], b[2]
    dx = bx - ax; dz = bz - az; L2 = dx * dx + dz * dz
    if L2 <= 0:
        return math.hypot(px - ax, pz - az) / 10.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / L2))
    return math.hypot(px - (ax + t * dx), pz - (az + t * dz)) / 10.0


def nav_simplify(nav, path, corridor=1.5):
    """string pulling：能直线过去就跳过中间点（中间点需在走廊宽度内）。"""
    nodes = nav["nodes"]
    P = [(nodes[i]["x"], nodes[i]["y"], nodes[i]["z"]) for i in path]
    n = len(P)
    if n <= 2:
        return P
    out = [P[0]]; i = 0
    while i < n - 1:
        j = i + 1; best = j
        while j < n:
            ok = True
            for k in range(i + 1, j):
                if _pt_seg_dist2d(P[k], P[i], P[j]) > corridor:
                    ok = False; break
            if not ok:
                break
            best = j; j += 1
        out.append(P[best]); i = best
    return out


def nav_lookahead(route, ri, ppos, look_m=2.2):
    """纯追踪：从玩家在 route[ri-1]→route[ri] 段的投影起，沿折线前进 look_m 米的点。"""
    a = route[ri - 1] if ri > 0 else ppos
    b = route[ri]
    ax, az = a[0], a[2]; bx, bz = b[0], b[2]; px, pz = ppos[0], ppos[2]
    dx, dz = bx - ax, bz - az
    L2 = dx * dx + dz * dz
    if L2 > 1e-9:
        t = max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / L2))
    else:
        t = 1.0
    qx = ax + dx * t; qz = az + dz * t
    rem = look_m * 10.0
    i = ri
    while True:
        bb = route[i]
        seg = math.hypot(bb[0] - qx, bb[2] - qz)
        if seg >= rem or i == len(route) - 1:
            f = min(1.0, rem / seg) if seg > 1e-9 else 1.0
            return (qx + (bb[0] - qx) * f, bb[1], qz + (bb[2] - qz) * f)
        rem -= seg
        qx, qz = bb[0], bb[2]
        i += 1


def refresh_monsters(pid, monsters):
    out = []
    for m in monsters:
        mp = read_node_pos(pid, m)
        if mp is None:
            print("  怪 0x%04x 已死/消失" % m["id"])
            continue
        m["pos"] = mp
        out.append(m)
    return out


def fight_target(pid, cam, ch, mt, timeout=60, player=None, kite=False, nav=None):
    """锁定开火直到目标死亡/超时（站桩长按开火，不拉扯/不后退）。kite/player/nav 参数保留兼容但不再用。"""
    ch.pop("arr", None)
    stop = threading.Event()
    stt = LockErr()
    ta = threading.Thread(target=aim_worker, args=(pid, cam, ch, mt, stt, stop), daemon=True)
    ta.start()
    t0 = time.time(); dead = False
    while time.time() - t0 < timeout:
        if not alive(ch, pid):
            dead = True; break
        time.sleep(0.05)
    stop.set()
    ta.join(timeout=2.0)
    mt.stick_off()
    mt.fire_up()
    return dead


def run_pass(exclude):
    if not ensure_kernel():
        print("[kernel] module not available (insmod failed)")
        return
    pid = get_pid()
    if not pid:
        print("no game pid"); return
    base, regs = maps(pid)
    if not base:
        print("no libclient base"); return
    cam = 0
    cc = load_cam_cache()
    if cc.get("pid") == pid and cc.get("base") == base and cam_cache_ok(pid, base, cc.get("cam", 0)):
        cam = cc["cam"]
        print("相机: 磁盘缓存命中 0x%x" % cam)
    elif _CAM_CACHE["pid"] == pid and _CAM_CACHE["cam"] and cam_cache_ok(pid, base, _CAM_CACHE["cam"]):
        cam = _CAM_CACHE["cam"]
        print("相机: 内存缓存 0x%x" % cam)
    else:
        t_cam = time.time()
        print("相机: 扫描中（窄范围 16~48MB 优先，命中即停）...")
        cam = find_cam(pid, base, regs)
        print("相机: 扫描用时 %.1fs" % (time.time() - t_cam))
        if cam:
            save_cam_cache(pid, base, cam)
    if not cam:
        print("camera not found"); return
    _CAM_CACHE["pid"] = pid; _CAM_CACHE["cam"] = cam
    st = cam_read(pid, cam)
    print("pid %d cam 0x%x yaw %.2f pitch %.2f pos %s" %
          (pid, cam, st["yaw"], st["pitch"], [round(v, 1) for v in st["pos"]]))
    t_scan = time.time()
    print("扫描角色: 全 scudo 扫描中...")
    chars = scan_chars(pid, base, regs)
    print("扫描角色完成: %d 个，用时 %.1fs" % (len(chars), time.time() - t_scan))
    chars.sort(key=lambda c: math.hypot(c["pos"][0] - st["pos"][0], c["pos"][2] - st["pos"][2]))
    if not chars:
        print("no char"); return
    for c in chars:
        c["model"] = model_path(pid, c)
    # 玩家一定是 players 模型（小号也是 players 模型）；在它们里选离相机最近的，
    # 不能直接取 chars[0]——怪贴到镜头前时会被误当成玩家
    pcs = [c for c in chars if ("\\players\\" in c["model"].lower() or "/players/" in c["model"].lower())]
    player = pcs[0] if pcs else chars[0]
    if not pcs:
        print("[warn] 没找到 players 模型角色，退回离相机最近的 0x%04x (%s)" % (
            chars[0]["id"], monster_name(chars[0]["model"])))
    player_model = player["model"]
    print("player 0x%04x pos %s model=%s" % (player["id"], [round(v, 1) for v in player["pos"]], player_model))
    monsters = []
    for c in chars:
        if c is player:
            continue
        model = c["model"]
        c["name"] = monster_name(model)
        c["boss"] = c["name"].lower().startswith(BOSS_NAME_PREFIXES)
        d = dist2d(c["pos"], player["pos"])
        low = model.lower()
        if model:
            # 目标怪：\monsters\m_* 或 \monster_dress\*；名字带 n_/npc 前缀一律当 NPC 排除
            ok = is_combat_target(c["name"], model)
        else:
            ok = (d > 10.0)  # 读不到模型时退回旧的 10m 规则
        if (not ok) or c["id"] in exclude:
            print("char 0x%04x 名字=%s d=%.1fm model=%s -> 排除" % (c["id"], c["name"], d, model))
        else:
            monsters.append(c)
            print("monster 0x%04x 名字=%s%s d=%.1fm size=%.1f/%.1f/%.1f model=%s" % (
                c["id"], c["name"], " [BOSS]" if c.get("boss") else "", d,
                c["size"][0], c["size"][1], c["size"][2], model))
    print("monsters: %d  名字: %s" % (len(monsters), [m["name"] for m in monsters]))
    pts = load_points()
    if pts:
        print("面包屑 %d 个 (seq %s..%s)" % (len(pts), pts[0].get("seq"), pts[-1].get("seq")))
    if not pts:
        print("没有面包屑点，退出"); return
    if DRY:
        return
    if not ensure_minitouch(pid, cam):
        print("minitouch not available (no touchscreen responded)"); return
    mt = MT()

    try:
        _st = os.stat(route_path()); _sig = "%d|%d" % (_st.st_size, int(_st.st_mtime))
    except Exception:
        _sig = ""
    nav = load_or_build_nav(pts, _sig)
    print("导航图: %d 关键点 / %d 边 / %d 连通块 (CSR+缓存)" % (
        len(nav["nodes"]), len(nav["ids"]), nav["ncomp"]))
    tick = 0
    route = None
    route_ri = 0
    route_goal = None
    route_raw = None        # 未抽稀的关键点路径（卡住时退回）
    stuck_use_raw = False   # 本路线是否已切回原始关键点路径
    last_p = None
    stuck_t = time.time()
    last_move_log = 0.0
    yaw_per_px = YAW_PER_PX   # 镜头转向增益（运行时自适应校准）
    bad_mons = set()
    wait_n = 0
    print(">>> 自动寻路打怪开始 <<<")

    def do_fight(t, why):
        print(">>> %s 0x%04x 名字=%s (%.1fm)，开打" % (why, t["id"], t.get("name", "?"), dist2d(t["pos"], ppos)))
        mt.stick_off()
        _t0 = time.time()
        ok = fight_target(pid, cam, t, mt, player=player, kite=True, nav=nav)
        dt = time.time() - _t0
        print("   战斗结束 %.1fs: %s 0x%04x 名字=%s" % (
            dt, "击杀" if ok else "没打死/超时", t["id"], t.get("name", "?")))
        return ok

    while True:
        ppos = read_node_pos(pid, player)
        if ppos is None:
            for _try in range(3):
                time.sleep(0.25)
                ppos = read_node_pos(pid, player)
                if ppos is not None:
                    print("  (玩家节点重试读取成功)")
                    break
        if ppos is None:
            print("玩家节点读不到（被击倒/换场景?）停止"); break
        if tick % 3 == 0:
            monsters = refresh_monsters(pid, monsters)
        tick += 1
        if not monsters:
            mt.stick_off()
            print(">>> 没有目标怪了，本轮结束")
            break
        # 1) 进入交战距离 → 停步打
        nbl = [m for m in monsters if dist2d(m["pos"], ppos) <= ENGAGE_DIST_M]
        if nbl:
            t = min(nbl, key=lambda m: dist2d(m["pos"], ppos))
            do_fight(t, "进入交战距离")
            try: monsters.remove(t)
            except ValueError: pass
            route = None; last_p = None
            continue
        # 2) 目标丢失 → 清路线
        if route is not None and route_goal not in [m["id"] for m in monsters]:
            route = None; last_p = None
        # 3) 没路线 → A* 规划到最近可达怪附近的关键点
        if route is None:
            pn, pnd = nav_nearest(nav, ppos)
            pc = nav["comp"][pn]
            planned = False
            for m in sorted(monsters, key=lambda m: dist2d(m["pos"], ppos)):
                if m["id"] in bad_mons:
                    continue
                gn, gd = nav_nearest(nav, m["pos"])
                if nav["comp"][gn] != pc:
                    bad_mons.add(m["id"])
                    print("  怪 0x%04x 名字=%s 不在同一连通区(最近路线点 %.1fm)，跳过" % (m["id"], m.get("name", "?"), gd))
                    continue
                path = nav_astar(nav, pn, gn)
                if not path:
                    bad_mons.add(m["id"])
                    print("  怪 0x%04x 名字=%s A* 寻路失败，跳过" % (m["id"], m.get("name", "?")))
                    continue
                route = nav_simplify(nav, path)
                route_raw = [(nav["nodes"][i]["x"], nav["nodes"][i]["y"], nav["nodes"][i]["z"]) for i in path]
                route_ri = 0
                route_goal = m["id"]
                stuck_use_raw = False
                print(">>> 目标怪 0x%04x 名字=%s 距离 %.1fm → A* 路线 %d 关键点，抽稀后 %d 点" % (
                    m["id"], m.get("name", "?"), dist2d(m["pos"], ppos), len(path), len(route)))
                planned = True
                wait_n = 0
                break
            if not planned:
                mt.stick_off()
                wait_n += 1
                print("  没有可达的目标怪，等待刷新... (%d/3)" % wait_n)
                if wait_n >= 3:
                    print("  -> 一直无路可走，结束本轮重新扫描")
                    break
                time.sleep(1.0)
                continue
        # 4) 沿路线连续跟随（string pulling 抽稀后的折线）
        old_ri = route_ri
        while route_ri < len(route) and dist2d(route[route_ri], ppos) <= ARRIVE_TOL_M:
            route_ri += 1
        if route_ri != old_ri and route_ri < len(route):
            print("   → 路点 %d/%d (%.1f, %.1f)m  剩余 %d 点" % (
                route_ri + 1, len(route), route[route_ri][0] / 10, route[route_ri][2] / 10, len(route) - route_ri))
        if route_ri >= len(route):
            mt.stick_off()
            print(">>> 到达目标附近路线末端 (%d 点)" % len(route))
            if route_goal is not None:
                bad_mons.add(route_goal)
            route = None; last_p = None
            continue
        wp = route[route_ri]
        d = dist2d(wp, ppos)
        if route_ri > 0 and _pt_seg_dist2d(ppos, route[route_ri - 1], wp) > 5.0:
            print("  (偏离路线 → 重新规划)")
            route = None; last_p = None
            continue
        tgt = nav_lookahead(route, route_ri, ppos, 2.2)   # 纯追踪前瞻点
        bearing = math.degrees(math.atan2(tgt[0] - ppos[0], tgt[2] - ppos[2]))
        if last_p is None or dist2d(last_p, ppos) > 0.3:
            last_p = ppos
            stuck_t = time.time()
        elif time.time() - stuck_t > 1.2:
            c0 = cam_read(pid, cam)
            print("  [卡住] 1.2s 没挪动 ppos=(%.1f,%.1f) wp=(%.1f,%.1f) d=%.1fm yaw=%s phi≈%s stick_down=%s stick_phi=%s r=%s" % (
                ppos[0] / 10, ppos[2] / 10, wp[0] / 10, wp[2] / 10, d,
                "%.1f" % c0["yaw"] if c0 else "?",
                "%.1f" % norm(bearing - c0["yaw"]) if c0 else "?",
                mt.stick_down, ("%.0f" % mt.stick_phi) if mt.stick_phi is not None else "-", str(mt.stick_radius)))
            last_p = ppos; stuck_t = time.time()
            if (not stuck_use_raw) and route_raw:
                stuck_use_raw = True
                route = route_raw; route_ri = 0
                mt.stick_off(); mt._drop()
                ensure_minitouch(pid, cam)
                print("  -> 切回未抽稀关键点路径（%d 点）重试，并重连 minitouch" % len(route_raw))
                continue
            print("  -> 原始路径也走不动：放弃目标 0x%04x（可能被挡/无路）" % (route_goal or 0))
            if route_goal is not None:
                bad_mons.add(route_goal)
            mt.stick_off()
            route = None
            continue
        c = cam_read(pid, cam)
        if not c:
            time.sleep(0.05); continue
        # 让镜头（人物朝向）正对下一个路点，才能疾跑
        yerr = norm(bearing - c["yaw"])
        if abs(yerr) > TURN_TOL_DEG:
            # 每次只转 <= ~20°，转完等相机响应再重读；并用实测 Δyaw/px 在线校准增益（防左右摆动）
            dx = max(-110, min(110, yerr / yaw_per_px))
            if abs(dx) >= 0.7:
                y0 = c["yaw"]
                mt.swipe(dx, 0)
                time.sleep(0.18)
                c = cam_read(pid, cam) or c
                moved = norm(c["yaw"] - y0)
                if abs(dx) >= 12 and abs(moved) > 0.8 and moved * dx > 0:
                    g = moved / dx
                    if 0.05 <= g <= 0.6:
                        yaw_per_px = yaw_per_px * 0.7 + g * 0.3
        phi = norm(bearing - c["yaw"])
        # 快到路点就减速走（90），避免高速冲过路点、在路点周围转圈
        ok_stick = mt.stick(phi, 90 if d < 3.0 else None)
        if not ok_stick:
            print("  [输入] mt.stick 发送失败 → 重连 minitouch")
            mt.stick_off(); mt._drop()
            ensure_minitouch(pid, cam)
        if time.time() - last_move_log > 2.0:
            last_move_log = time.time()
            print("  [走动] ppos=(%.1f,%.1f) wp=(%.1f,%.1f) d=%.1fm yaw=%.1f phi=%.1f stick_down=%s r=%s" % (
                ppos[0] / 10, ppos[2] / 10, wp[0] / 10, wp[2] / 10, d, c["yaw"], phi,
                mt.stick_down, str(mt.stick_radius)))
        time.sleep(0.10)
    mt.stick_off(); mt.fire_up()
    print("DONE")


def main():
    exclude = arg_exclude()
    print("日志文件:", LOG_PATH)
    rnd = 0
    while True:
        rnd += 1
        print("===== 第 %d 轮开始 =====" % rnd)
        try:
            run_pass(exclude)
        except KeyboardInterrupt:
            print("bye")
            return
        except Exception as e:
            import traceback
            print("[错误]", e)
            print(traceback.format_exc())
        print("--- 2s 后自动重新扫描（Ctrl+C 退出）... ---")
        try:
            time.sleep(2.0)
        except KeyboardInterrupt:
            print("bye")
            return


if __name__ == "__main__":
    main()
