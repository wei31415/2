#!/usr/bin/env python
# probe_fp.py - kernel-only exploration of character/XP resources for fingerprint fields
import subprocess, struct, math, sys, re

ADB = r"F:\Program Files\Netease\MuMu\nx_main\adb.exe"


def pick_dev():
    try:
        o = subprocess.run([ADB, "devices"], capture_output=True).stdout.decode("latin1", "ignore")
        for l in o.splitlines():
            p = l.split()
            if len(p) >= 2 and p[1] == "device":
                return p[0]
    except Exception:
        pass
    return "emulator-5554"


DEV = pick_dev()
XAN_OFF = 0x49D86F0
CAM_OFF = 0x49EE100


def sh(cmd, timeout=60):
    return subprocess.run([ADB, "-s", DEV, "shell", cmd], capture_output=True, timeout=timeout).stdout.decode("latin1", "ignore")


def get_pid():
    for t in sh("pidof com.netease.mrzh.wyzymnqsd").split():
        if t.isdigit():
            return int(t)
    return 0


def kread(pid, addr, n, retries=3):
    for _ in range(retries):
        try:
            o = subprocess.run([ADB, "-s", DEV, "exec-out",
                                "/data/local/tmp/pclient read %d %x %d" % (pid, addr, n)],
                               capture_output=True, timeout=120).stdout
            if len(o) == n:
                return o
        except Exception:
            pass
    return b""


def r64(b):
    return struct.unpack("<Q", b)[0] if len(b) == 8 else 0


def maps(pid):
    out = sh("cat /proc/%d/maps" % pid)
    base = 0
    segs = []
    for l in out.splitlines():
        sp = l.split()
        if len(sp) < 2:
            continue
        try:
            s, e = [int(x, 16) for x in sp[0].split("-")]
        except Exception:
            continue
        segs.append((s, e, sp[1], l))
        if not base and "libclient.so" in l:
            base = s
    return base, segs


def scan_ptr(pid, segs, value):
    pat = struct.pack("<Q", value)
    hits = []
    for s, e, perm, l in segs:
        if not perm.startswith("rw") or "scudo:primary" not in l:
            continue
        sz = e - s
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


def chars(pid, base, segs):
    out = []
    for xan in scan_ptr(pid, segs, base + XAN_OFF):
        ms = r64(kread(pid, xan + 0xc8, 8))
        if not (0x1000000000 < ms < 0x800000000000):
            continue
        node = r64(kread(pid, ms + 0x40, 8))
        if not (0x1000000000 < node < 0x800000000000):
            continue
        b = kread(pid, node - 16, 0x30)
        if len(b) != 0x30 or not b.startswith(b"\x0e\x01\x22\x00\x00\x00"):
            continue
        nid = struct.unpack_from("<I", b, 6)[0]
        pos = struct.unpack_from("<3f", b, 32)
        if abs(pos[0]) < 1 and abs(pos[1]) < 1 and abs(pos[2]) < 1:
            continue
        ab = kread(pid, node + 292, 48)
        if len(ab) != 48:
            continue
        f = struct.unpack("<12f", ab)
        size = (f[0] - f[3], f[1] - f[4], f[2] - f[5])
        if not (8 <= size[1] <= 30 and 3 <= size[0] <= 45 and 3 <= size[2] <= 45):
            continue
        out.append({"id": nid, "pos": pos, "size": size, "node": node, "ms": ms, "xan": xan})
    return out


def in_segs(segs, a):
    for s, e, p, l in segs:
        if s <= a < e:
            return p
    return None


def cstr(pid, addr, maxlen=200):
    b = kread(pid, addr, maxlen)
    i = b.find(b"\x00")
    if i >= 0:
        b = b[:i]
    return b.decode("latin1", "ignore")


def rtti(pid, segs, addr):
    try:
        if not in_segs(segs, addr):
            return None
        vp = r64(kread(pid, addr, 8))
        if vp < 0x1000000000 or not in_segs(segs, vp - 8):
            return None
        ti = r64(kread(pid, vp - 8, 8))
        if ti < 0x1000000000 or not in_segs(segs, ti + 8):
            return None
        np = r64(kread(pid, ti + 8, 8))
        if np < 0x1000000000 or not in_segs(segs, np):
            return None
        s = cstr(pid, np, 200)
        if len(s) < 3:
            return None
        return s
    except Exception:
        return None


def dump_graph(pid, segs, addr, size=0x480, label="obj"):
    print("=== graph %s 0x%x" % (label, addr))
    for off in range(0, size, 8):
        b = kread(pid, addr + off, 8)
        if len(b) != 8:
            continue
        v = r64(b)
        if v < 0x1000000000 or v > 0x800000000000:
            continue
        if not in_segs(segs, v):
            continue
        nm = rtti(pid, segs, v)
        if nm:
            print("  +0x%03x -> 0x%x  RTTI %s" % (off, v, nm))
        else:
            # maybe points to string
            s = cstr(pid, v, 60)
            if len(s) >= 4 and all(32 <= ord(c) < 127 for c in s[:min(len(s), 30)]):
                print("  +0x%03x -> 0x%x  str %r" % (off, v, s))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "chars"
    pid = get_pid()
    if not pid:
        print("no pid")
        return
    base, segs = maps(pid)
    print("pid", pid, "base", hex(base), "segs", len(segs))
    if mode == "chars":
        cs = chars(pid, base, segs)
        print("chars", len(cs))
        for c in cs:
            print(" id 0x%04x pos (%.1f,%.1f,%.1f) size %.1f/%.1f/%.1f xan 0x%x ms 0x%x node 0x%x" % (
                c["id"], c["pos"][0], c["pos"][1], c["pos"][2],
                c["size"][0], c["size"][1], c["size"][2], c["xan"], c["ms"], c["node"]))
    elif mode == "graph":
        addr = int(sys.argv[2], 16)
        size = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x480
        dump_graph(pid, segs, addr, size, sys.argv[4] if len(sys.argv) > 4 else "obj")


if __name__ == "__main__":
    main()
