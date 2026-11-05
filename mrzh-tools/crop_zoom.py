# -*- coding: utf-8 -*-
"""crop_zoom.py - 裁剪 + 放大，用于提高小字 OCR 识别率
用法: python crop_zoom.py <输入.png> <输出.png> <x0> <y0> <x1> <y1> [放大倍数=3]
"""
import sys
from PIL import Image


def main():
    if len(sys.argv) < 7:
        print("用法: python crop_zoom.py in.png out.png x0 y0 x1 y1 [scale]", file=sys.stderr)
        return 2
    src, dst = sys.argv[1], sys.argv[2]
    x0, y0, x1, y1 = (int(float(v)) for v in sys.argv[3:7])
    scale = float(sys.argv[7]) if len(sys.argv) > 7 else 3.0

    im = Image.open(src).convert("RGB")
    W, H = im.size
    x0 = max(0, min(x0, W - 1))
    y0 = max(0, min(y0, H - 1))
    x1 = max(x0 + 2, min(x1, W))
    y1 = max(y0 + 2, min(y1, H))
    crop = im.crop((x0, y0, x1, y1))
    if scale != 1:
        crop = crop.resize((int(crop.width * scale), int(crop.height * scale)), Image.LANCZOS)
    crop.save(dst)
    print(f"OK {dst} {crop.width}x{crop.height} offset={x0},{y0} scale={scale}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
