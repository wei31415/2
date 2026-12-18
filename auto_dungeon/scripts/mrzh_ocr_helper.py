#!/usr/bin/env python
# -*- coding: utf-8 -*-
# 小工具（用带 Pillow 的 python 运行）：
#   crop <in.png> <x0> <y0> <x1> <y1> <scale> <out.png>
#   hp   <png>        → 打印左上角 HP 绿条占比
#   nonblack <png>    → 打印非黑像素比例（找游戏所在的 display 用）
import sys
from PIL import Image


def main():
    mode = sys.argv[1]
    if mode == "crop":
        src, x0, y0, x1, y1, scale, out = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]), float(sys.argv[7]), sys.argv[8]
        im = Image.open(src).convert("RGB")
        c = im.crop((x0, y0, x1, y1))
        c = c.resize((int(c.width * scale), int(c.height * scale)), Image.LANCZOS)
        c.save(out)
        print("ok")
    elif mode == "hp":
        im = Image.open(sys.argv[2]).convert("RGB")
        px = im.load()
        n = t = 0
        for y in range(8, 42):
            for x in range(8, 215):
                r, g, b = px[x, y]
                t += 1
                if g > 90 and g > r + 30 and g > b - 10 and r < 130:
                    n += 1
        print(round(n / max(1, t) * 100.0, 2))
    elif mode == "nonblack":
        im = Image.open(sys.argv[2]).convert("RGB")
        im = im.resize((160, 90))
        px = list(im.getdata())
        nb = sum(1 for p in px if p[0] + p[1] + p[2] > 40)
        print(round(nb / len(px), 3))
    elif mode == "redmask":
        src, x0, y0, x1, y1, scale, out = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), int(sys.argv[6]), float(sys.argv[7]), sys.argv[8]
        im = Image.open(src).convert("RGB").crop((x0, y0, x1, y1))
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS)
        px = im.load()
        o = Image.new("L", im.size, 0)
        po = o.load()
        for y in range(im.height):
            for x in range(im.width):
                r, g, b = px[x, y]
                if r > 55 and r - max(g, b) > 18:
                    po[x, y] = 255
        o.save(out)
        print("ok")
    else:
        print("unknown")


if __name__ == "__main__":
    main()
