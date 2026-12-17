#!/usr/bin/env python
# occl_scan.py - kernel-only dump of all SpaceNode markers (pos/rot/AABB/model ptr) + camera state
# writes F:\work\mrzh\occl\scene.json
import os, sys, json, time, struct, importlib.util, math

sys.path.insert(0, r"F:\work\mrzh\mrzh-tools")
import probe_fp as pf

spec = importlib.util.spec_from_file_location("maa", r"C:\Users\ADMIN\Desktop\mrzh_auto_aim.py")
maa = importlib.util.module_from_spec(spec); spec.loader.exec_module(maa)

OUT = r"F:\work\mrzh\occl\scene.json"
os.makedirs(os.path.dirname(OUT), exist_ok=True)

MARKER = b"\x0e\x01\x22\x00\x00\x00"


def main():
    pid = pf.get_pid()
    base, segs = pf.maps(pid)
    nodes = []
    marker_hits = 0
    for s, e, perm, l in segs:
        if not (perm.startswith("rw") and "scudo:primary" in l):
            continue
        sz = e - s
        off = 0
        while off < sz:
            n = min(16 * 1024 * 1024, sz - off)
            buf = pf.kread(pid, s + off, n)
            if len(buf) == n:
                i = -1
                while True:
                    i = buf.find(MARKER, i + 1)
                    if i < 0:
                        break
                    if (s + off + i) % 8:
                        continue
                    marker_hits += 1
                    if i + 0x360 > len(buf):
                        continue
                    nid = struct.unpack_from("<I", buf, i + 6)[0]
                    pos = struct.unpack_from("<3f", buf, i + 32)
                    rot = [struct.unpack_from("<3f", buf, i + 0x38 + 12 * r) for r in range(3)]
                    f = struct.unpack_from("<12f", buf, i + 0x134)
                    mx = list(f[0:3]); mn = list(f[3:6])
                    modelp = struct.unpack_from("<Q", buf, i + 0x200)[0]
                    nodes.append({
                        "id": nid, "pos": [round(v, 2) for v in pos],
                        "rot": [[round(v, 4) for v in row] for row in rot],
                        "mx": [round(v, 2) for v in mx], "mn": [round(v, 2) for v in mn],
                        "model": modelp,
                    })
            off += n
    # camera
    mb, mregs = maa.maps(pid)
    cam = maa.find_cam(pid, mb, mregs)
    st = maa.cam_read(pid, cam)
    yr = math.radians(st["yaw"]); pr = math.radians(st["pitch"])
    fwd = [math.sin(yr) * math.cos(pr), math.sin(pr), math.cos(yr) * math.cos(pr)]
    data = {
        "pid": pid, "base": hex(base), "ts": time.time(),
        "marker_hits": marker_hits, "nodes": nodes,
        "cam": {"addr": hex(cam), "pos": [round(v, 2) for v in st["pos"]],
                "yaw": round(st["yaw"], 2), "pitch": round(st["pitch"], 2),
                "fwd": [round(v, 5) for v in fwd]},
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    print("pid", pid, "marker hits", marker_hits, "nodes", len(nodes))
    print("cam pos", data["cam"]["pos"], "yaw", data["cam"]["yaw"], "pitch", data["cam"]["pitch"])
    print("fwd", data["cam"]["fwd"])
    print("wrote", OUT, os.path.getsize(OUT), "bytes")


if __name__ == "__main__":
    main()
