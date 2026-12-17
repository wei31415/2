#!/usr/bin/env python
# -*- coding: utf-8 -*-
# mrzh_breadcrumbs_dense.py — 密集面包屑记录器
#   O  = 开始/停止 自动密集记录（人物每移动 >= 0.3m 自动记一个 path 点）
#   Y  = 手动记开火点    I = 手动记寻路点    Z = 撤销上一个
#   Ctrl+C = 退出
# 只读内核 pclient；数据存 mrzh_breadcrumbs_dense.json
import os, sys, time, json, ctypes, math, importlib.util, struct

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "mrzh_breadcrumbs_dense.json")
spec = importlib.util.spec_from_file_location("maa", os.path.join(BASE, "mrzh_auto_aim.py"))
maa = importlib.util.module_from_spec(spec); spec.loader.exec_module(maa)

user32 = ctypes.windll.user32
VK_O, VK_Y, VK_I, VK_Z = 0x4F, 0x59, 0x49, 0x5A
DENSE_STEP_M = 0.3
DENSE_PERIOD = 0.10


def key_down(vk):
    return (user32.GetAsyncKeyState(vk) & 0x8000) != 0


def load():
    try:
        return json.load(open(OUT, "r", encoding="utf-8"))
    except Exception:
        return {"version": 1, "points": []}


def save(db):
    """写文件带重试：Windows 下别的进程短暂占用时 os.replace 可能 PermissionError"""
    data = json.dumps(db, ensure_ascii=False, indent=1)
    tmp = OUT + ".tmp"
    for attempt in range(30):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, OUT)
            return True
        except Exception:
            time.sleep(0.05)
    for attempt in range(10):
        try:
            with open(OUT, "w", encoding="utf-8") as f:
                f.write(data); f.flush()
            try:
                os.remove(tmp)
            except Exception:
                pass
            return True
        except Exception:
            time.sleep(0.1)
    print("[save] 写文件失败，已跳过本次保存")
    return False


def find_player(pid, base, regs, cam):
    st = maa.cam_read(pid, cam)
    chars = maa.scan_chars(pid, base, regs)
    best = None
    for c in chars:
        m = maa.model_path(pid, c).lower()
        if "\\players\\" in m:
            d = math.hypot(c["pos"][0] - st["pos"][0], c["pos"][2] - st["pos"][2])
            if best is None or d < best[0]:
                best = (d, c)
    if best:
        return best[1]
    return chars[0] if chars else None


def setup():
    for _ in range(20):
        pid = maa.get_pid()
        if pid: break
        print("等待游戏进程..."); time.sleep(1)
    else:
        return None
    base, regs = maa.maps(pid)
    if not base: return None
    print("扫描相机中（约25秒）...", flush=True)
    cam = maa.find_cam(pid, base, regs)
    if not cam: return None
    st = maa.cam_read(pid, cam)
    if not st: return None
    print("扫描角色中（约25秒）...", flush=True)
    player = find_player(pid, base, regs, cam)
    if not player: return None
    print("pid %d cam 0x%x player 0x%04x pos %s" % (pid, cam, player["id"], [round(v, 1) for v in player["pos"]]))
    return {"pid": pid, "cam": cam, "player": player}


def append(db, typ, pos, ctx, dense=False):
    st = maa.cam_read(ctx["pid"], ctx["cam"])
    rec = {"seq": len(db["points"]) + 1, "type": typ, "dense": dense,
           "x": round(pos[0], 2), "y": round(pos[1], 2), "z": round(pos[2], 2),
           "yaw": round(st["yaw"], 2) if st else None,
           "pitch": round(st["pitch"], 2) if st else None,
           "time": time.strftime("%H:%M:%S")}
    d = None
    if len(db["points"]) >= 1:
        pv = db["points"][-1]
        d = math.hypot(pos[0] - pv["x"], pos[2] - pv["z"]) / 10.0
    db["points"].append(rec)
    save(db)
    print("[%d] %s%s pos=(%.2f, %.2f, %.2f)m yaw %s pitch %s Δprev %s" % (
        rec["seq"], typ, " *dense" if dense else "", pos[0] / 10, pos[1] / 10, pos[2] / 10,
        rec["yaw"], rec["pitch"], ("%.2fm" % d) if d is not None else "-"))


def main():
    print("==== 密集面包屑记录器 ====")
    print("O=开始/停止自动密集记录  Y=开火点  I=寻路点  Z=撤销  Ctrl+C=退出")
    print("密集步长 %.1fm / 采样周期 %.2fs" % (DENSE_STEP_M, DENSE_PERIOD))
    print("数据:", OUT)
    if not maa.ensure_kernel():
        print("内核模块不可用"); return
    db = load()
    print("已有点:", len(db["points"]))
    print("初始化中（相机扫描+角色扫描，约 50 秒），出现 >>> READY <<< 后再按键 ...", flush=True)
    ctx = setup()
    if not ctx:
        print("初始化失败"); return
    print(">>> READY <<<  现在可以按键了（O 密集记录开关 / I 寻路点 / Y 开火点 / Z 撤销）", flush=True)
    prev = {VK_O: False, VK_Y: False, VK_I: False, VK_Z: False}
    dense = False
    last_t = 0.0
    last_pos = None
    while True:
        try:
            now = time.time()
            if key_down(VK_O):
                if not prev[VK_O]:
                    dense = not dense
                    if dense:
                        pp = maa.read_node_pos(ctx["pid"], ctx["player"])
                        print("密集记录 ON  步长 %.1fm  当前玩家 (%.2f, %.2f, %.2f)m  已有 %d 点" % (
                            DENSE_STEP_M, pp[0] / 10, pp[1] / 10, pp[2] / 10, len(db["points"]))
                            if pp else "密集记录 ON  步长 %.1fm  已有 %d 点" % (DENSE_STEP_M, len(db["points"])))
                    else:
                        print("密集记录 OFF  已有 %d 点" % len(db["points"]))
            prev[VK_O] = key_down(VK_O)
            for vk, typ, label in ((VK_Y, "fire", "开火点"), (VK_I, "path", "寻路点")):
                d = key_down(vk)
                if d and not prev[vk]:
                    pos = maa.read_node_pos(ctx["pid"], ctx["player"])
                    if pos is not None:
                        try:
                            append(db, typ, pos, ctx)
                        except Exception as ex:
                            print("[warn] 记录点失败:", ex)
                    else:
                        print("读不到玩家节点")
                prev[vk] = d
            d = key_down(VK_Z)
            if d and not prev[VK_Z] and db["points"]:
                r = db["points"].pop(); save(db); print("撤销", r["seq"])
            prev[VK_Z] = d
            if dense and now - last_t > DENSE_PERIOD:
                last_t = now
                pos = maa.read_node_pos(ctx["pid"], ctx["player"])
                if pos is not None:
                    if last_pos is None or math.hypot(pos[0] - last_pos[0], pos[2] - last_pos[2]) / 10.0 >= DENSE_STEP_M:
                        try:
                            append(db, "path", pos, ctx, dense=True)
                        except Exception as ex:
                            print("[warn] 记录点失败:", ex)
                        last_pos = pos
                    ctx["player"]["pos"] = pos
            time.sleep(0.02)
        except KeyboardInterrupt:
            print("退出，共 %d 点" % len(db["points"]))
            return
        except Exception as ex:
            print("[warn]", ex)
            time.sleep(0.05)


if __name__ == "__main__":
    main()
