#!/usr/bin/env python
# -*- coding: utf-8 -*-
# mrzh_breadcrumbs.py — 面包屑记录器
# 按 Y = 记录“开火点”，按 I = 记录“寻路点”，Z = 撤销上一个，Ctrl+C 退出
# 坐标用内核 pclient 读：玩家节点位置 + 当前相机 yaw/pitch
# 数据保存到同目录 mrzh_breadcrumbs.json
import os, sys, time, json, ctypes, struct, math, importlib.util

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "mrzh_breadcrumbs.json")

# 复用同目录的自动瞄准脚本里的 kernel 读取函数
spec = importlib.util.spec_from_file_location("maa", os.path.join(BASE, "mrzh_auto_aim.py"))
maa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maa)

user32 = ctypes.windll.user32
VK_Y, VK_I, VK_Z = 0x59, 0x49, 0x5A
CAM_OFF = 0x49EE100
XAN_OFF = 0x49D86F0


def key_down(vk):
    return (user32.GetAsyncKeyState(vk) & 0x8000) != 0


def load_db():
    try:
        with open(OUT, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"version": 1, "points": []}


def save_db(db):
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)


def combined_scan(pid, base, regs):
    """一次扫描同时找相机、XAnimationComponent 的 vptr（省一半时间）。"""
    pat_cam = struct.pack("<Q", base + CAM_OFF)
    pat_xan = struct.pack("<Q", base + XAN_OFF)
    cam_hits, xan_hits = [], []
    for s, e, sz in regs:
        off = 0
        while off < sz:
            n = min(16 * 1024 * 1024, sz - off)
            b = maa.kread(pid, s + off, n)
            if len(b) == n:
                j = -1
                while True:
                    j = b.find(pat_cam, j + 1)
                    if j < 0:
                        break
                    if (s + off + j) % 8 == 0:
                        cam_hits.append(s + off + j)
                j = -1
                while True:
                    j = b.find(pat_xan, j + 1)
                    if j < 0:
                        break
                    if (s + off + j) % 8 == 0:
                        xan_hits.append(s + off + j)
            off += n
    return cam_hits, xan_hits


def chars_from_xans(pid, xans):
    out = []
    for xan in xans:
        b = maa.kread(pid, xan + 0xc8, 8)
        ms = struct.unpack("<Q", b)[0] if len(b) == 8 else 0
        if not (0x1000000000 < ms < 0x800000000000):
            continue
        b = maa.kread(pid, ms + 0x40, 8)
        node = struct.unpack("<Q", b)[0] if len(b) == 8 else 0
        if not (0x1000000000 < node < 0x800000000000):
            continue
        b = maa.kread(pid, node - 16, 0x30)
        if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
            continue
        nid = struct.unpack_from("<I", b, 6)[0]
        pos = struct.unpack_from("<3f", b, 32)
        if abs(pos[0]) < 1 and abs(pos[1]) < 1 and abs(pos[2]) < 1:
            continue  # 只剔除 (0,0,0) 占位节点
        ab = maa.kread(pid, node + 292, 48)
        if len(ab) != 48:
            continue
        f = struct.unpack("<12f", ab)
        size = (f[0] - f[3], f[1] - f[4], f[2] - f[5])
        if not (8 <= size[1] <= 30 and 3 <= size[0] <= 45 and 3 <= size[2] <= 45):
            continue
        out.append({"id": nid, "pos": pos, "size": size, "node": node, "ms": ms})
    return out


def setup():
    """找 pid / 相机 / 玩家角色节点。"""
    for _ in range(20):
        pid = maa.get_pid()
        if pid:
            break
        print("等待游戏进程...")
        time.sleep(1)
    else:
        return None
    base, regs = maa.maps(pid)
    if not base:
        return None
    print("扫描中（一次扫出相机+角色，约 20 秒）...", flush=True)
    cam_hits, xan_hits = combined_scan(pid, base, regs)
    cam = 0
    best = -1.0
    for c in cam_hits:
        st = maa.cam_read(pid, c)
        if not st:
            continue
        p = st["pos"]
        if abs(p[0]) > 30000 or abs(p[2]) > 30000:
            continue
        if abs(st["pitch"]) >= 85:
            continue
        d = math.hypot(p[0], p[2])
        if d > best:
            best = d
            cam = c
    if not cam:
        print("相机没找到")
        return None
    st = maa.cam_read(pid, cam)
    chars = chars_from_xans(pid, xan_hits)
    if not chars:
        print("没找到角色")
        return None
    for c in chars:
        c["model"] = maa.model_path(pid, c)
    pl = [c for c in chars if ("\\players\\" in c.get("model", "").lower() or "/players/" in c.get("model", "").lower())]
    pool = pl if pl else chars
    pool.sort(key=lambda c: math.hypot(c["pos"][0] - st["pos"][0], c["pos"][2] - st["pos"][2]))
    player = pool[0]
    print("pid %d cam 0x%x player 0x%04x pos %s yaw %.1f pitch %.1f model=%s" % (
        pid, cam, player["id"], [round(v, 1) for v in player["pos"]], st["yaw"], st["pitch"], player.get("model", "")))
    return {"pid": pid, "cam": cam, "player": player}


def read_player_pos(ctx):
    p = ctx["player"]
    b = maa.kread(ctx["pid"], p["node"] - 16, 0x30)
    if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
        return None
    nid = struct.unpack_from("<I", b, 6)[0]
    if nid != p["id"]:
        return None
    return struct.unpack_from("<3f", b, 32)


def main():
    print("==== 面包屑记录器 ====")
    print("Y = 记录开火点   I = 记录寻路点   Z = 撤销上一个   Ctrl+C 退出")
    print("数据文件:", OUT)
    db = load_db()
    print("已有 %d 个点" % len(db["points"]))
    if not maa.ensure_kernel():
        print("内核模块加载失败，先确认 /data/local/tmp/paradise_x86.ko 存在")
        return
    ctx = setup()
    if not ctx:
        print("初始化失败（游戏进程/相机/角色没找到）")
        return
    print(">>> READY：现在按 Y 记开火点、按 I 记寻路点 <<<", flush=True)

    prev = {VK_Y: False, VK_I: False, VK_Z: False}
    while True:
        try:
            for vk, typ, label in ((VK_Y, "fire", "开火点"), (VK_I, "path", "寻路点")):
                down = key_down(vk)
                if down and not prev[vk]:
                    pos = read_player_pos(ctx)
                    if pos is None:
                        print("读不到玩家节点了（换场景？），重新扫描...", flush=True)
                        ctx2 = setup()
                        if ctx2:
                            ctx = ctx2
                            pos = read_player_pos(ctx)
                    if pos is not None:
                        st = maa.cam_read(ctx["pid"], ctx["cam"])
                        yaw = round(st["yaw"], 2) if st else None
                        pitch = round(st["pitch"], 2) if st else None
                        rec = {
                            "seq": len(db["points"]) + 1,
                            "type": typ,
                            "x": round(pos[0], 2), "y": round(pos[1], 2), "z": round(pos[2], 2),
                            "yaw": yaw, "pitch": pitch,
                            "time": time.strftime("%H:%M:%S"),
                        }
                        db["points"].append(rec)
                        save_db(db)
                        print("[%d] %s (%.1f, %.1f, %.1f)m  yaw %s pitch %s" % (
                            rec["seq"], label, pos[0] / 10.0, pos[1] / 10.0, pos[2] / 10.0,
                            yaw, pitch), flush=True)
                prev[vk] = down
            down = key_down(VK_Z)
            if down and not prev[VK_Z]:
                if db["points"]:
                    r = db["points"].pop()
                    save_db(db)
                    print("撤销 [%d] %s (%.1f, %.1f, %.1f)m" % (
                        r["seq"], r["type"], r["x"] / 10.0, r["y"] / 10.0, r["z"] / 10.0), flush=True)
                else:
                    print("没有可撤销的点", flush=True)
            prev[VK_Z] = down
            time.sleep(0.02)
        except KeyboardInterrupt:
            print("\n退出，已保存 %d 个点 -> %s" % (len(db["points"]), OUT))
            return


if __name__ == "__main__":
    main()
