# -*- coding: utf-8 -*-
"""WindowSyncPro2 风格的后台窗口自动化：三个窗口并行执行不同鼠标任务。

核心原理：
  * 通过 EnumWindows 找到目标窗口 HWND；
  * 每个目标窗口一个独立线程，各自执行自己的任务队列；
  * 鼠标移动/按下/抬起使用 PostMessageW 发送 WM_MOUSEMOVE /
    WM_LBUTTONDOWN / WM_LBUTTONUP 等标准 Win32 消息，目标窗口可以在后台；
  * 拖动 = WM_LBUTTONDOWN -> 多帧 WM_MOUSEMOVE(带 MK_LBUTTON) -> WM_LBUTTONUP；
  * 不移动系统真实鼠标，因此多个窗口可以同时后台执行。

仅使用 Python 标准库，运行环境：Windows + Python 3.8+。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

if sys.platform != "win32":
    raise SystemExit("此脚本仅支持 Windows。")

from ctypes import wintypes

# ---------------------------------------------------------------------------
# Win32 声明
# ---------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C

MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MK_SHIFT = 0x0004
MK_CONTROL = 0x0008
MK_MBUTTON = 0x0010
MK_XBUTTON1 = 0x0020
MK_XBUTTON2 = 0x0040

VK_F9 = 0x78
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short

kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

log = logging.getLogger("multi_window_drag")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def enable_dpi_awareness() -> None:
    """尽量使用物理像素坐标，避免 125%/150% 缩放下坐标偏移。"""
    fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if fn is not None:
        try:
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = wintypes.BOOL
            fn(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
            return
        except Exception:
            pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def is_admin() -> bool:
    try:
        return bool(ctypes.WinDLL("shell32").IsUserAnAdmin())
    except Exception:
        return False


def is_window(hwnd: int) -> bool:
    return bool(hwnd and user32.IsWindow(hwnd))


def process_name(pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(handle)


def client_size(hwnd: int) -> tuple[int, int]:
    rect = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return 0, 0
    return int(rect.right - rect.left), int(rect.bottom - rect.top)


def packed_point(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def post(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    ctypes.set_last_error(0)
    ok = bool(user32.PostMessageW(
        hwnd,
        int(msg),
        int(wparam) & 0xFFFFFFFFFFFFFFFF,
        int(lparam),
    ))
    if not ok:
        err = ctypes.get_last_error()
        hint = "（权限不足：请以管理员身份运行，或目标窗口完整性级别更高）" if err == 5 else ""
        log.warning("PostMessageW 失败 hwnd=%#x msg=%#x err=%d%s", hwnd, msg, err, hint)
    return ok


def wait(stop: threading.Event, seconds: float) -> bool:
    """可中断等待；返回 True 表示正常等完。"""
    if seconds <= 0:
        return not stop.is_set()
    return not stop.wait(seconds)


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    class_name: str
    process: str
    minimized: bool
    width: int
    height: int


def enum_windows(include_hidden: bool = False) -> list[WindowInfo]:
    out: list[WindowInfo] = []

    @WNDENUMPROC
    def callback(hwnd, _lparam):
        try:
            h = int(hwnd)
            if not include_hidden and not user32.IsWindowVisible(h):
                return True
            length = user32.GetWindowTextLengthW(h)
            title_buf = ctypes.create_unicode_buffer(max(1, length + 1))
            user32.GetWindowTextW(h, title_buf, len(title_buf))
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(h, cls_buf, len(cls_buf))
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            w, hh = client_size(h)
            out.append(WindowInfo(
                hwnd=h,
                pid=int(pid.value),
                title=title_buf.value,
                class_name=cls_buf.value,
                process=process_name(int(pid.value)),
                minimized=bool(user32.IsIconic(h)),
                width=w,
                height=hh,
            ))
        except Exception:
            pass
        return True

    user32.EnumWindows(callback, 0)
    return out


def resolve_target(spec: dict[str, Any], windows: list[WindowInfo]) -> WindowInfo:
    """按 hwnd / pid / 标题 / 类名 / 进程名解析唯一目标窗口。"""
    if spec.get("hwnd") is not None:
        raw = spec["hwnd"]
        hwnd = int(raw, 0) if isinstance(raw, str) else int(raw)
        for w in windows:
            if w.hwnd == hwnd:
                return w
        # 允许目标当前不可见时直接用 HWND 投递
        if is_window(hwnd):
            size = client_size(hwnd)
            return WindowInfo(hwnd, 0, "", "", "", False, size[0], size[1])
        raise ValueError(f"配置中的 hwnd 不存在: {raw!r}")

    candidates = list(windows)
    for key, getter in (
        ("title", lambda w: w.title),
        ("class_name", lambda w: w.class_name),
        ("process_name", lambda w: w.process),
    ):
        if spec.get(key) is not None:
            want = str(spec[key])
            candidates = [w for w in candidates if getter(w).lower() == want.lower()]

    if spec.get("title_contains") is not None:
        needle = str(spec["title_contains"]).lower()
        candidates = [w for w in candidates if needle in w.title.lower()]

    if spec.get("title_regex") is not None:
        pattern = re.compile(str(spec["title_regex"]))
        candidates = [w for w in candidates if pattern.search(w.title)]

    if spec.get("pid") is not None:
        pid = int(spec["pid"])
        candidates = [w for w in candidates if w.pid == pid]

    if not candidates:
        raise ValueError(f"没有找到匹配的目标窗口: {spec!r}")

    if spec.get("match_index") is not None:
        idx = int(spec["match_index"])
        if idx < 0 or idx >= len(candidates):
            raise ValueError(
                f"match_index={idx} 超出范围，共有 {len(candidates)} 个候选窗口"
            )
        return candidates[idx]

    if len(candidates) != 1:
        lines = [
            f"  [{i}] hwnd={w.hwnd:#x} pid={w.pid} class={w.class_name!r} "
            f"proc={w.process!r} title={w.title!r}"
            for i, w in enumerate(candidates[:12])
        ]
        raise ValueError(
            "窗口匹配到多个目标，请加 match_index，或改用 hwnd/pid 精确指定：\n"
            + "\n".join(lines)
        )
    return candidates[0]


# ---------------------------------------------------------------------------
# 任务执行
# ---------------------------------------------------------------------------
BUTTONS = {
    "left": (WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON, 0),
    "right": (WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON, 0),
    "middle": (WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON, 0),
    "x1": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON1, 1),
    "x2": (WM_XBUTTONDOWN, WM_XBUTTONUP, MK_XBUTTON2, 2),
}


@dataclass
class TargetCtx:
    name: str
    info: WindowInfo
    coord_mode: str
    logger: logging.Logger

    @property
    def hwnd(self) -> int:
        return self.info.hwnd

    def point(self, xy: Any, mode: Optional[str] = None) -> tuple[int, int]:
        if not isinstance(xy, (list, tuple)) or len(xy) != 2:
            raise ValueError(f"坐标格式应为 [x, y]，收到: {xy!r}")
        w, h = client_size(self.hwnd)
        if w <= 0 or h <= 0:
            raise RuntimeError(f"目标窗口客户区尺寸无效: {w}x{h}")
        m = mode or self.coord_mode
        x, y = float(xy[0]), float(xy[1])
        if m == "normalized":
            px = round(x * (w - 1)) if w > 1 else 0
            py = round(y * (h - 1)) if h > 1 else 0
        elif m == "pixel":
            px, py = int(round(x)), int(round(y))
        else:
            raise ValueError(f"未知 coord_mode: {m!r}")
        return max(0, min(w - 1, px)), max(0, min(h - 1, py))

    def move(self, pt: tuple[int, int], wparam: int = 0) -> bool:
        return post(self.hwnd, WM_MOUSEMOVE, wparam, packed_point(*pt))

    def button_wparam(self, button: str, down: bool) -> int:
        _, _, mk, xdata = BUTTONS[button]
        if not down:
            return (xdata << 16) if xdata else 0
        return int(mk) | ((xdata << 16) if xdata else 0)


def do_move(ctx: TargetCtx, step: dict[str, Any], stop: threading.Event) -> bool:
    pt = ctx.point(step.get("to") if "to" in step else [step.get("x", 0.5), step.get("y", 0.5)],
                   step.get("coord_mode"))
    duration = max(0.0, float(step.get("duration_ms", 0) or 0))
    if duration <= 0:
        ctx.move(pt, 0)
        return wait(stop, max(0.0, float(step.get("hold_ms", 0) or 0)) / 1000.0)
    start_raw = step.get("from")
    if start_raw is None:
        start_raw = [step.get("x", 0.5), step.get("y", 0.5)]
    start = ctx.point(start_raw, step.get("coord_mode"))
    ctx.move(start, 0)
    n = max(1, int(step.get("steps", max(2, int(duration / 16) or 1))))
    interval = duration / 1000.0 / n
    t0 = time.perf_counter()
    for i in range(1, n + 1):
        if stop.is_set():
            return False
        t = i / n
        cur = (round(start[0] + (pt[0] - start[0]) * t),
               round(start[1] + (pt[1] - start[1]) * t))
        if not ctx.move(cur, 0):
            return False
        remain = (t0 + interval * i) - time.perf_counter()
        if not wait(stop, max(0.0, remain)):
            return False
    return True


def do_click(ctx: TargetCtx, step: dict[str, Any], stop: threading.Event) -> bool:
    button = str(step.get("button", "left")).lower()
    if button not in BUTTONS:
        raise ValueError(f"不支持的鼠标按键: {button!r}")
    down_msg, up_msg, _, _ = BUTTONS[button]
    pt = ctx.point([step.get("x", 0.5), step.get("y", 0.5)], step.get("coord_mode"))
    hold_ms = max(0.0, float(step.get("hold_ms", 60)))
    gap_ms = max(0.0, float(step.get("gap_ms", 80)))
    count = max(1, int(step.get("count", 1)))
    if step.get("move_first", True):
        ctx.move(pt, 0)
    wp_down = ctx.button_wparam(button, True)
    wp_up = ctx.button_wparam(button, False)
    lp = packed_point(*pt)
    for i in range(count):
        if stop.is_set():
            return False
        if not post(ctx.hwnd, down_msg, wp_down, lp):
            return False
        if not wait(stop, hold_ms / 1000.0):
            post(ctx.hwnd, up_msg, wp_up, lp)
            return False
        if not post(ctx.hwnd, up_msg, wp_up, lp):
            return False
        if i + 1 < count and not wait(stop, gap_ms / 1000.0):
            return False
    return True


def do_drag(ctx: TargetCtx, step: dict[str, Any], stop: threading.Event) -> bool:
    button = str(step.get("button", "left")).lower()
    if button not in BUTTONS:
        raise ValueError(f"不支持的鼠标按键: {button!r}")
    down_msg, up_msg, _, _ = BUTTONS[button]
    start_raw = step.get("from", [step.get("x", 0.5), step.get("y", 0.5)])
    end_raw = step.get("to", [step.get("to_x", 0.5), step.get("to_y", 0.5)])
    start = ctx.point(start_raw, step.get("coord_mode"))
    end = ctx.point(end_raw, step.get("coord_mode"))
    duration_ms = max(0.0, float(step.get("duration_ms", 500)))
    steps = max(1, int(step.get("steps", max(2, int(duration_ms / 16) or 1))))
    settle_ms = max(0.0, float(step.get("settle_ms", 60)))
    hold_ms = max(0.0, float(step.get("hold_ms", 60)))
    end_hold_ms = max(0.0, float(step.get("end_hold_ms", 40)))
    wp_down = ctx.button_wparam(button, True)
    wp_up = ctx.button_wparam(button, False)
    wp_move = BUTTONS[button][2]
    down_sent = False
    last = start
    try:
        if step.get("pre_move", True):
            ctx.move(start, 0)
            if not wait(stop, settle_ms / 1000.0):
                return False
        if stop.is_set():
            return False
        if not post(ctx.hwnd, down_msg, wp_down, packed_point(*start)):
            return False
        down_sent = True
        if not wait(stop, hold_ms / 1000.0):
            return False
        interval = duration_ms / 1000.0 / steps
        t0 = time.perf_counter()
        for i in range(1, steps + 1):
            if stop.is_set():
                return False
            t = i / steps
            cur = (round(start[0] + (end[0] - start[0]) * t),
                   round(start[1] + (end[1] - start[1]) * t))
            last = cur
            if not ctx.move(cur, wp_move):
                return False
            remain = (t0 + interval * i) - time.perf_counter()
            if not wait(stop, max(0.0, remain)):
                return False
        if not wait(stop, end_hold_ms / 1000.0):
            return False
        return True
    finally:
        if down_sent:
            # 无论正常结束、异常还是 F9 中止，都把按键释放，避免目标窗口卡在拖动状态。
            post(ctx.hwnd, up_msg, wp_up, packed_point(*last))


def do_wheel(ctx: TargetCtx, step: dict[str, Any], stop: threading.Event) -> bool:
    pt = ctx.point([step.get("x", 0.5), step.get("y", 0.5)], step.get("coord_mode"))
    screen = POINT(pt[0], pt[1])
    if not user32.ClientToScreen(ctx.hwnd, ctypes.byref(screen)):
        return False
    delta = int(step.get("delta", 120))
    wp = (delta & 0xFFFF) << 16
    lp = packed_point(screen.x, screen.y)
    if not post(ctx.hwnd, WM_MOUSEWHEEL, wp, lp):
        return False
    return wait(stop, max(0.0, float(step.get("wait_after_ms", 0))) / 1000.0)


def run_step(ctx: TargetCtx, step: dict[str, Any], stop: threading.Event) -> bool:
    if not is_window(ctx.hwnd):
        ctx.logger.warning("目标窗口已关闭")
        return False
    kind = str(step.get("type", "sleep")).lower()
    if kind == "sleep":
        return wait(stop, max(0.0, float(step.get("ms", 0))) / 1000.0)
    if kind == "move":
        return do_move(ctx, step, stop)
    if kind == "click":
        return do_click(ctx, step, stop)
    if kind == "drag":
        return do_drag(ctx, step, stop)
    if kind == "wheel":
        return do_wheel(ctx, step, stop)
    raise ValueError(f"未知任务类型: {kind!r}")
    return False


def worker(ctx: TargetCtx, tasks: list[dict[str, Any]], repeat: bool,
           repeat_delay_ms: float, start_delay_ms: float,
           start_barrier: threading.Barrier, stop: threading.Event) -> None:
    # 所有目标在屏障处对齐，随后各自独立运行，互不等待。
    try:
        start_barrier.wait()
    except threading.BrokenBarrierError:
        return
    if not wait(stop, max(0.0, start_delay_ms) / 1000.0):
        return
    ctx.logger.info("开始执行 %d 个步骤 hwnd=%#x", len(tasks), ctx.hwnd)
    try:
        while not stop.is_set():
            for idx, step in enumerate(tasks, 1):
                if stop.is_set():
                    break
                ctx.logger.debug("步骤 %d/%d: %s", idx, len(tasks), step.get("type", "sleep"))
                if not run_step(ctx, step, stop):
                    if not stop.is_set():
                        ctx.logger.error("步骤 %d 失败/中止，停止该窗口的任务", idx)
                    return
            if not repeat:
                break
            if not wait(stop, max(0.0, repeat_delay_ms) / 1000.0):
                break
        ctx.logger.info("任务已结束")
    except Exception as exc:
        ctx.logger.exception("任务异常: %s", exc)


def print_windows(windows: list[WindowInfo], needle: str = "") -> None:
    rows = []
    for w in windows:
        if not w.title and not w.class_name:
            continue
        if needle:
            text = f"{w.title} {w.class_name} {w.process}".lower()
            if needle.lower() not in text:
                continue
        rows.append(w)
    print(f"{'HWND':<12} {'PID':<8} {'最小化':<6} {'客户区':<12} {'进程':<18} {'类名':<24} 标题")
    for w in sorted(rows, key=lambda x: (x.process.lower(), x.title.lower(), x.hwnd)):
        hwnd_text = hex(w.hwnd)
        print(f"{hwnd_text:<12} {w.pid:<8} {'是' if w.minimized else '否':<6} "
              f"{str(w.width) + 'x' + str(w.height):<12} "
              f"{w.process[:18]:<18} {w.class_name[:24]:<24} {w.title}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="三窗口并行后台鼠标任务（PostMessage 版）")
    parser.add_argument("--config", default="tasks.json", help="任务配置 JSON 路径")
    parser.add_argument("--list", action="store_true", help="列出可见窗口后退出")
    parser.add_argument("--filter", default="", help="--list 时按标题/类名/进程名过滤")
    parser.add_argument("--dry-run", action="store_true", help="只解析窗口并检查配置，不发送消息")
    parser.add_argument("--repeat", action="store_true", help="任务循环执行（覆盖配置）")
    parser.add_argument("--once", action="store_true", help="只执行一遍（覆盖配置）")
    parser.add_argument("--log-file", default="", help="日志文件路径")
    args = parser.parse_args(argv)

    if args.repeat and args.once:
        parser.error("--repeat 和 --once 只能选一个")
    enable_dpi_awareness()

    if args.list:
        print_windows(enum_windows(include_hidden=False), args.filter)
        return 0

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        # 兼容从脚本目录直接启动
        alt = Path(__file__).with_name(cfg_path.name)
        if alt.exists():
            cfg_path = alt
        else:
            print(f"找不到配置文件: {cfg_path}", file=sys.stderr)
            return 2
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    targets_cfg = cfg.get("targets") or []
    if not targets_cfg:
        print("配置里 targets 为空", file=sys.stderr)
        return 2

    repeat = bool(cfg.get("repeat", False))
    if args.once:
        repeat = False
    if args.repeat:
        repeat = True
    repeat_delay_ms = float(cfg.get("repeat_delay_ms", 800))
    start_delay_ms = float(cfg.get("start_delay_ms", 0))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.log_file:
        fh = logging.FileHandler(args.log_file, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        logging.getLogger().addHandler(fh)

    if not is_admin():
        log.warning("当前不是管理员权限；如果目标游戏以管理员运行，PostMessage 会返回 WinError 5。")

    windows = enum_windows(include_hidden=False)
    contexts: list[tuple[TargetCtx, list[dict[str, Any]], float]] = []
    for spec in targets_cfg:
        try:
            info = resolve_target(spec, windows)
        except Exception as exc:
            print(f"目标解析失败: {exc}", file=sys.stderr)
            return 2
        name = str(spec.get("name") or info.title or f"hwnd_{info.hwnd:#x}")
        child = logging.getLogger(f"target.{name}")
        ctx = TargetCtx(name, info, str(spec.get("coord_mode", "normalized")), child)
        tasks = list(spec.get("tasks") or [])
        if not tasks:
            print(f"目标 {name!r} 没有 tasks", file=sys.stderr)
            return 2
        contexts.append((ctx, tasks, float(spec.get("start_delay_ms", start_delay_ms))))
        child.info("已绑定 hwnd=%#x pid=%d 客户区=%dx%d title=%r class=%r proc=%r",
                   info.hwnd, info.pid, info.width, info.height,
                   info.title, info.class_name, info.process)
        if info.minimized:
            child.warning("目标当前最小化；部分程序最小化后会忽略输入消息")

    if args.dry_run:
        for ctx, tasks, delay in contexts:
            print(f"[dry-run] {ctx.name}: hwnd={ctx.hwnd:#x} size={ctx.info.width}x{ctx.info.height} "
                  f"coord={ctx.coord_mode} start_delay_ms={delay:g}")
            for i, step in enumerate(tasks, 1):
                print(f"  {i:02d}. {step}")
        return 0

    stop = threading.Event()
    barrier = threading.Barrier(len(contexts))
    threads: list[threading.Thread] = []
    for ctx, tasks, delay in contexts:
        th = threading.Thread(
            target=worker,
            args=(ctx, tasks, repeat, repeat_delay_ms, delay, barrier, stop),
            name=f"worker-{ctx.name}",
            daemon=True,
        )
        threads.append(th)
        th.start()

    log.info("已启动 %d 个独立窗口任务；按 Ctrl+C 或 F9 停止。", len(threads))
    try:
        while any(th.is_alive() for th in threads):
            for th in threads:
                th.join(timeout=0.05)
            if user32.GetAsyncKeyState(VK_F9) & 0x8000:
                log.info("检测到 F9，正在停止全部任务…")
                break
    except KeyboardInterrupt:
        log.info("收到 Ctrl+C，正在停止全部任务…")
    finally:
        stop.set()
        for th in threads:
            th.join(timeout=2.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
