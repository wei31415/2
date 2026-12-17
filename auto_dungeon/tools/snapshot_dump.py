#!/usr/bin/env python
# snapshot_dump.py - kernel-only structured snapshot for subagent analysis (NO other memory access)
import os, sys, json, time, struct, math, io, contextlib

sys.path.insert(0, r"F:\work\mrzh\mrzh-tools")
import probe_fp as pf
import importlib.util
spec = importlib.util.spec_from_file_location("maa", r"C:\Users\ADMIN\Desktop\mrzh_auto_aim.py")
maa = importlib.util.module_from_spec(spec); spec.loader.exec_module(maa)

OUT = r"F:\work\mrzh\memdump_2026-12-17"
os.makedirs(OUT, exist_ok=True)
M1 = b"\x0e\x01\x22\x00\x00\x00"
M2 = b"\x0e\x00\x22\x00\x00\x00"


def world_pt(pid, node, anim, idx):
    arr = pf.r64(pf.kread(pid, anim + 0x2c8, 8)) if anim else 0
    if not (0x1000000000 < arr < 0x800000000000):
        return None
    lb = pf.kread(pid, arr + idx * 64 + 48, 12)
    if len(lb) != 12:
        return None
    local = struct.unpack("<3f", lb)
    nb = pf.kread(pid, node + 0x10, 0x50)
    if len(nb) != 0x50:
        return None
    T = struct.unpack_from("<3f", nb, 0)
    R = [struct.unpack_from("<3f", nb, 0x18 + r * 12) for r in range(3)]
    return [round(T[i] + sum(R[i][j] * local[j] for j in range(3)), 2) for i in range(3)]


def main():
    pid = pf.get_pid()
    if not pid:
        print("no pid"); return
    base, segs = pf.maps(pid)
    print("pid", pid, "base", hex(base))

    # ---- scene nodes (both marker families) ----
    nodes = []
    c1 = c2 = 0
    for s, e, perm, l in segs:
        if not (perm.startswith("rw") and "scudo:primary" in l):
            continue
        sz = e - s; off = 0
        while off < sz:
            n = min(16 * 1024 * 1024, sz - off)
            buf = pf.kread(pid, s + off, n)
            if len(buf) == n:
                for pat, kind in ((M1, 1), (M2, 2)):
                    i = -1
                    while True:
                        i = buf.find(pat, i + 1)
                        if i < 0: break
                        if (s + off + i) % 8: continue
                        if kind == 1: c1 += 1
                        else: c2 += 1
                        if i + 0x360 > len(buf): continue
                        nid = struct.unpack_from("<I", buf, i + 6)[0]
                        pos = struct.unpack_from("<3f", buf, i + 32)
                        rot = [struct.unpack_from("<3f", buf, i + 0x38 + 12 * r) for r in range(3)]
                        f = struct.unpack_from("<12f", buf, i + 0x134)
                        nodes.append({"id": nid, "mk": kind,
                                      "pos": [round(v, 2) for v in pos],
                                      "rot": [[round(v, 4) for v in r] for r in rot],
                                      "mx": [round(v, 2) for v in f[0:3]],
                                      "mn": [round(v, 2) for v in f[3:6]],
                                      "model": struct.unpack_from("<Q", buf, i + 0x200)[0]})
            off += n
    print("scene nodes", len(nodes), "mk1", c1, "mk2", c2)

    # ---- camera ----
    mb, mregs = maa.maps(pid)
    cam = maa.find_cam(pid, mb, mregs)
    st = maa.cam_read(pid, cam)
    yr = math.radians(st["yaw"]); pr = math.radians(st["pitch"])
    fwd = [math.sin(yr) * math.cos(pr), math.sin(pr), math.cos(yr) * math.cos(pr)]

    # ---- characters: all XAnimationComponent mapped ----
    chars = []
    xans = pf.scan_ptr(pid, segs, base + pf.XAN_OFF)
    for xan in xans:
        ms = pf.r64(pf.kread(pid, xan + 0xc8, 8))
        if not (0x1000000000 < ms < 0x800000000000): continue
        node = pf.r64(pf.kread(pid, ms + 0x40, 8))
        if not (0x1000000000 < node < 0x800000000000): continue
        b = pf.kread(pid, node - 16, 0x30)
        if len(b) != 0x30 or not b.startswith(M1): continue
        nid = struct.unpack_from("<I", b, 6)[0]
        pos = struct.unpack_from("<3f", b, 32)
        ab = pf.kread(pid, node + 292, 48)
        if len(ab) != 48: continue
        f = struct.unpack("<12f", ab)
        size = [round(f[0] - f[3], 2), round(f[1] - f[4], 2), round(f[2] - f[5], 2)]
        anim = pf.r64(pf.kread(pid, ms + 0x440, 8))
        mp = pf.r64(pf.kread(pid, anim + 0x268, 8)) if anim else 0
        model = pf.cstr(pid, mp, 200) if mp else "?"
        head = world_pt(pid, node, anim, 1) if anim else None
        chest = world_pt(pid, node, anim, 16) if anim else None
        cd = math.hypot(pos[0] - st["pos"][0], pos[2] - st["pos"][2]) / 10.0 if (abs(pos[0]) + abs(pos[2]) > 0) else -1
        chars.append({"id": nid, "xan": xan, "ms": ms, "node": node, "anim": anim,
                      "pos": [round(v, 2) for v in pos], "size": size, "model": model,
                      "head": head, "chest": chest, "camdist_m": round(cd, 2)})
    print("chars", len(chars))

    # ---- object graphs for player + monsters + camera sub ----
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        # player = nearest camdist humanoid players model
        pcs = sorted([c for c in chars if "players\\" in c["model"].lower() and c["camdist_m"] >= 0],
                     key=lambda c: c["camdist_m"])
        samples = []
        if pcs: samples.append(("player", pcs[0]))
        mons = [c for c in chars if "monsters\\m_" in c["model"].lower() and c["camdist_m"] >= 0]
        mons.sort(key=lambda c: c["camdist_m"])
        for i, m in enumerate(mons[:3]):
            samples.append(("monster%d" % i, m))
        for nm, c in samples:
            print("### %s id 0x%04x model %s" % (nm, c["id"], c["model"]))
            for label, addr, size in (("xan", c["xan"], 0x400), ("ms", c["ms"], 0x480),
                                      ("animator", c.get("anim", 0), 0x400), ("node", c["node"], 0x400)):
                if addr:
                    pf.dump_graph(pid, segs, addr, size, "%s.%s" % (nm, label))
        sub = pf.r64(pf.kread(pid, cam + 24, 8))
        if sub > 0x1000000000:
            pf.dump_graph(pid, segs, sub, 0x200, "cam.sub")
    graph_txt = buf.getvalue()
    open(os.path.join(OUT, "object_graphs.txt"), "w", encoding="utf-8").write(graph_txt)

    # ---- raw hex of a few structs ----
    raws = {}
    if pcs:
        p = pcs[0]
        for label, addr, n in (("player.node", p["node"], 0x400), ("player.ms", p["ms"], 0x500),
                               ("player.xan", p["xan"], 0x400), ("player.anim", p["anim"], 0x400)):
            if addr:
                raws[label] = pf.kread(pid, addr, n).hex()
    sub = pf.r64(pf.kread(pid, cam + 24, 8))
    if sub > 0x1000000000:
        raws["cam.sub"] = pf.kread(pid, sub, 0x200).hex()
    json.dump(raws, open(os.path.join(OUT, "raw_structs.json"), "w"), indent=0)

    # ---- write files ----
    meta = {"pid": pid, "base": hex(base), "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "uptime": pf.sh("cat /proc/uptime").strip(),
            "device": pf.DEV,
            "cam": {"addr": hex(cam), "sub": hex(sub) if sub > 0x1000000000 else None,
                    "pos": [round(v, 2) for v in st["pos"]], "yaw": round(st["yaw"], 2),
                    "pitch": round(st["pitch"], 2), "fwd": [round(v, 5) for v in fwd]},
            "marker_hits": {"mk1": c1, "mk2": c2},
            "counts": {"nodes": len(nodes), "chars": len(chars)}}
    json.dump(meta, open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(nodes, open(os.path.join(OUT, "scene_nodes.json"), "w"), ensure_ascii=False)
    json.dump(chars, open(os.path.join(OUT, "characters.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("wrote", OUT, "files:", os.listdir(OUT))


if __name__ == "__main__":
    main()
