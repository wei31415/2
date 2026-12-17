#!/usr/bin/env python
# camk.py - read camera yaw/pitch via kernel module (pclient), x86_64 LifeAfter
# usage: python camk.py            (scan & print yaw/pitch, cache cam addr)
#        python camk.py quick      (use cached cam addr)
#        python camk.py raw        (scan & print all candidate matrices)
import subprocess, struct, math, json, sys, os

ADB = r"F:\Program Files\Netease\MuMu\nx_main\adb.exe"
CACHE = r"F:\work\mrzh\mrzh-pkgs\camk_cache.json"
CAM_OFF = 0x49EE100

def run(args, timeout=60):
    return subprocess.run(args, capture_output=True, timeout=timeout)

def sh(cmd):
    return run([ADB, "-s", "emulator-5554", "shell", cmd]).stdout.decode("latin1")

def get_pid():
    out = sh("pidof com.netease.mrzh.wyzymnqsd")
    for tok in out.split():
        if tok.isdigit():
            return int(tok)
    return 0

def kread(pid, addr, n):
    for _ in range(3):
        o = run([ADB, "-s", "emulator-5554", "exec-out",
                 f"/data/local/tmp/pclient read {pid} {addr:x} {n}"], timeout=60).stdout
        if len(o) == n:
            return o
    return b""

def maps_parse(pid):
    txt = sh(f"cat /proc/{pid}/maps")
    lines = []
    for l in txt.splitlines():
        sp = l.split()
        if len(sp) < 2:
            continue
        try:
            s, e = [int(x, 16) for x in sp[0].split("-")]
        except ValueError:
            continue
        lines.append((s, e, sp[1], l))
    return lines

def is_mat(b):
    if len(b) < 64:
        return None
    r0 = struct.unpack_from("<3f", b, 0)
    r1 = struct.unpack_from("<3f", b, 16)
    r2 = struct.unpack_from("<3f", b, 32)
    for v in (r0, r1, r2):
        n = math.sqrt(sum(x * x for x in v))
        if abs(n - 1) > 0.02:
            return None
    def dot(a, c):
        return a[0]*c[0] + a[1]*c[1] + a[2]*c[2]
    if abs(dot(r0, r1)) > 0.03 or abs(dot(r0, r2)) > 0.03 or abs(dot(r1, r2)) > 0.03:
        return None
    w = struct.unpack_from("<f", b, 60)[0]
    if abs(w - 1) > 0.001:
        return None
    p = struct.unpack_from("<3f", b, 48)
    if not all(math.isfinite(x) for x in p) or abs(p[1]) > 20000:
        return None
    return {"r": (r0, r1, r2), "p": p}

def yaw_pitch(m):
    r = m["r"]
    yaw = math.atan2(r[2][0], r[2][2]) * 180 / math.pi
    pitch = math.asin(max(-1, min(1, r[2][1]))) * 180 / math.pi
    return yaw, pitch

def try_cam(pid, cam):
    q = kread(pid, cam + 24, 8)
    if len(q) != 8:
        return None
    sub = struct.unpack("<Q", q)[0]
    if sub < 0x1000000000:
        return None
    m = kread(pid, sub + 0x90 - 8, 80)
    if len(m) != 80:
        return None
    mm = is_mat(m[8:72])
    if not mm:
        return None
    return {"cam": cam, "sub": sub, "mat": mm}

def scan(pid, base, regs, verbose=False):
    pat = struct.pack("<Q", base + CAM_OFF)
    out = []
    for (s, e, perm, line) in regs:
        if "scudo:primary" not in line:
            continue
        size = e - s
        if not (16 * 1024 * 1024 <= size <= 48 * 1024 * 1024):
            continue
        CH = 16 * 1024 * 1024
        off = 0
        while off < size:
            n = min(CH, size - off)
            b = kread(pid, s + off, n)
            if len(b) == n:
                i = -1
                while True:
                    i = b.find(pat, i + 1)
                    if i < 0:
                        break
                    if (s + off + i) % 8:
                        continue
                    c = try_cam(pid, s + off + i)
                    if c:
                        y, p = yaw_pitch(c["mat"])
                        c["yaw"] = y; c["pitch"] = p
                        out.append(c)
                        if verbose:
                            print("cam", hex(c["cam"]), "pos", [round(v, 1) for v in c["mat"]["p"]], "yaw %.2f pitch %.2f" % (y, p))
            off += n
    return out

def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    pid = get_pid()
    if not pid:
        print("no pid"); return
    ml = maps_parse(pid)
    base = 0
    for (s, e, perm, line) in ml:
        if "libclient.so" in line:
            base = s; break
    print("pid", pid, "base", hex(base))
    cands = []
    if mode == "quick" and os.path.exists(CACHE):
        try:
            c = json.load(open(CACHE))
            if c.get("pid") == pid and c.get("base") == base:
                m = try_cam(pid, c["cam"])
                if m:
                    p = m["mat"]
                    print("cam", hex(m["cam"]), "pos", [round(v, 1) for v in p["p"]], "yaw %.2f pitch %.2f" % yaw_pitch(p))
                    return
        except Exception:
            pass
        mode = ""
    cands = scan(pid, base, ml, verbose=(mode == "raw" or mode == ""))
    if mode == "quick":
        for c in cands:
            print("cam", hex(c["cam"]), "pos", [round(v, 1) for v in c["mat"]["p"]], "yaw %.2f pitch %.2f" % (c["yaw"], c["pitch"]))
    if cands:
        # choose the camera with abs pos > 100 and sensible
        best = None
        for c in cands:
            p = c["mat"]["p"]
            if abs(p[0]) > 100 and abs(p[2]) > 100:
                best = c; break
        if not best:
            best = cands[0]
        json.dump({"pid": pid, "base": base, "cam": best["cam"]}, open(CACHE, "w"))
        print("SELECT cam", hex(best["cam"]), "pos", [round(v, 1) for v in best["mat"]["p"]], "yaw %.2f pitch %.2f" % (best["yaw"], best["pitch"]))

if __name__ == "__main__":
    main()
