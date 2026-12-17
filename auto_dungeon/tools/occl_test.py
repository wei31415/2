#!/usr/bin/env python
# occl_test.py - ray-OBB against scene.json along crosshair; prints nearest hits
import json, math, sys

SCENE = r"F:\work\mrzh\occl\scene.json"


def ray_obb(O, D, node):
    p = node["pos"]
    R = node["rot"]
    mn, mx = node["mn"], node["mx"]
    # world -> local
    ol = [sum(R[i][j] * (O[i] - p[i]) for i in range(3)) for j in range(3)]
    dl = [sum(R[i][j] * D[i] for i in range(3)) for j in range(3)]
    tmin = 0.0
    tmax = 1e30
    for k in range(3):
        lo, hi = mn[k], mx[k]
        if lo > hi:
            lo, hi = hi, lo
        if abs(dl[k]) < 1e-9:
            if ol[k] < lo or ol[k] > hi:
                return None
            continue
        t1 = (lo - ol[k]) / dl[k]
        t2 = (hi - ol[k]) / dl[k]
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None
    return tmin


def main():
    data = json.load(open(SCENE, encoding="utf-8"))
    O = data["cam"]["pos"]
    D = data["cam"]["fwd"]
    L = math.sqrt(sum(v * v for v in D))
    D = [v / L for v in D]
    hits = []
    for n in data["nodes"]:
        sx = abs(n["mx"][0] - n["mn"][0])
        sy = abs(n["mx"][1] - n["mn"][1])
        sz = abs(n["mx"][2] - n["mn"][2])
        if sx <= 0 or sy <= 0 or sz <= 0:
            continue
        if max(sx, sy, sz) >= 100000:  # camera/skybox
            continue
        t = ray_obb(O, D, n)
        if t is None:
            continue
        hits.append((t, n, (sx, sy, sz)))
    hits.sort(key=lambda x: x[0])
    print("cam O", O, "D", [round(v, 4) for v in D], "hits", len(hits))
    for t, n, sz in hits[:25]:
        print("t=%8.1f (0.1m) = %6.2fm id 0x%04x pos (%7.1f,%7.1f,%7.1f) size %7.1f/%7.1f/%7.1f model 0x%x" % (
            t, t / 10.0, n["id"], n["pos"][0], n["pos"][1], n["pos"][2], sz[0], sz[1], sz[2], n["model"]))


if __name__ == "__main__":
    main()
