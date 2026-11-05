# -*- coding: utf-8 -*-
"""screen_probe.py - 死亡/复活画面判别 + 橙色按钮定位（只读，不点）

判据（实测标定，1280x720 基准，其它分辨率等比换算）：
  在右下角搜索区 x 998~1228, y 620~670 内：
    ① 中位色是橙色系：R-B >= 45 且 R >= 110
    ② 纯色块占比 >= 65%（按钮是一整块纯色；场景是杂乱像素，实测只有 40% 左右）

实测标定数据：
  地图界面        纯色 40.4%  中位色(96,57,31)    → 无
  倒地可自救      纯色 40.9%  中位色(89,58,40)    → 无
  死亡画面(苏醒)  纯色 91.0%  中位色(176,113,42)  → 有，按钮盒 (998,620,1228,670) 中心 (1113,645)
  默认苏醒屏      纯色 79.3%  中位色(145,84,14)   → 有，按钮盒 (998,620,1228,670) 中心 (1113,645)

用法:
  python screen_probe.py 图1.png [图2.png ...]        人类可读表格
  python screen_probe.py --quiet 图.png               只输出机器行

机器行格式（stdout 最后一行）：
  VERDICT <ok|none> <cx> <cy> <x0> <y0> <x1> <y1> <flat_percent>
"""
import sys
import statistics
from PIL import Image

BASE_W, BASE_H = 1280, 720
SEARCH = (998, 620, 1228, 670)     # 1280x720 下的按钮搜索区
FLAT_TOL = 14                       # 与中位色每通道允许偏差
FLAT_MIN = 0.65                     # 纯色块占比阈值
ORANGE_DR = 45                      # R-B 下限
ORANGE_RMIN = 110                   # R 下限


def scale_box(size):
    sx = size[0] / BASE_W
    sy = size[1] / BASE_H
    return (int(SEARCH[0] * sx), int(SEARCH[1] * sy), int(SEARCH[2] * sx), int(SEARCH[3] * sy))


def analyze(path):
    im = Image.open(path).convert("RGB")
    W, H = im.size
    box = scale_box((W, H))
    px = im.load()
    pts = []
    for y in range(box[1], box[3], 2):
        for x in range(box[0], box[2], 2):
            pts.append((x, y, px[x, y]))
    if not pts:
        return {"ok": False, "flat": 0.0, "med": (0, 0, 0), "center": None, "bbox": None, "file": path}

    mr = statistics.median([p[2][0] for p in pts])
    mg = statistics.median([p[2][1] for p in pts])
    mb = statistics.median([p[2][2] for p in pts])

    flat = [(x, y) for x, y, (r, g, b) in pts
            if abs(r - mr) <= FLAT_TOL and abs(g - mg) <= FLAT_TOL and abs(b - mb) <= FLAT_TOL]
    ratio = len(flat) / len(pts)
    is_orange = (mr - mb) >= ORANGE_DR and mr >= ORANGE_RMIN
    ok = bool(is_orange and ratio >= FLAT_MIN and flat)

    bbox = center = None
    if ok:
        xs = [p[0] for p in flat]
        ys = [p[1] for p in flat]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        center = ((bbox[0] + bbox[2]) // 2, (bbox[1] + bbox[3]) // 2)

    return {"ok": ok, "flat": ratio, "med": (mr, mg, mb), "center": center,
            "bbox": bbox, "file": path, "orange": is_orange}


def main():
    args = sys.argv[1:]
    quiet = "--quiet" in args
    files = [a for a in args if not a.startswith("--")]
    if not files:
        print("用法: python screen_probe.py [--quiet] <png> [png...]")
        return

    if not quiet:
        print(f"{'文件':<24} {'纯色占比':>8}  {'中位色':<16} {'橙色系':<7} {'按钮中心':<14} 判定")
    for f in files:
        try:
            r = analyze(f)
        except Exception as e:
            if not quiet:
                print(f"{f:<24}  读取失败: {e}")
            print("VERDICT none 0 0 0 0 0 0 0.0")
            continue
        if not quiet:
            c = f"({r['center'][0]}, {r['center'][1]})" if r["center"] else "-"
            print(f"{r['file']:<24} {r['flat']*100:>7.1f}%  {str(r['med']):<16} "
                  f"{'是' if r['orange'] else '否':<7} {c:<14} "
                  f"{'死亡/复活画面' if r['ok'] else '非死亡画面'}")
            if r["bbox"]:
                print(f"{'':<24}  按钮包围盒: {r['bbox']}")
        if r["ok"]:
            print(f"VERDICT ok {r['center'][0]} {r['center'][1]} "
                  f"{r['bbox'][0]} {r['bbox'][1]} {r['bbox'][2]} {r['bbox'][3]} {r['flat']*100:.1f}")
        else:
            print(f"VERDICT none 0 0 0 0 0 0 {r['flat']*100:.1f}")


if __name__ == "__main__":
    main()
