# -*- coding: utf-8 -*-
"""测试用的纯 Win32 目标窗口：记录 PostMessage 过来的鼠标消息。"""
import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)

user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
user32.LoadCursorW.restype = wintypes.HANDLE
user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UpdateWindow.argtypes = [wintypes.HWND]
user32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.c_void_p]
user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]

WM_DESTROY = 0x0002
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_TIMER = 0x0113

title = sys.argv[1]
log_path = Path(sys.argv[2])
log_path.write_text("", encoding="utf-8")
start = time.time()

class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON),
    ]

def record(kind, wparam, lparam):
    x = lparam & 0xFFFF
    y = (lparam >> 16) & 0xFFFF
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(f"{time.time() - start:.4f} {kind} wp={wparam:#x} x={x} y={y}\n")

@WNDPROC
def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_MOUSEMOVE:
        if wparam & 0x0001:
            record("drag", wparam, lparam)
        return 0
    if msg == WM_LBUTTONDOWN:
        record("press", wparam, lparam)
        return 0
    if msg == WM_LBUTTONUP:
        record("release", wparam, lparam)
        return 0
    if msg == WM_TIMER:
        user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

hinst = kernel32.GetModuleHandleW(None)
cls_name = "DragTestWindowClass"
wc = WNDCLASSEXW()
wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
wc.style = 0
wc.lpfnWndProc = wndproc
wc.hInstance = hinst
wc.hCursor = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))
wc.hbrBackground = wintypes.HBRUSH(6)
wc.lpszClassName = cls_name
user32.RegisterClassExW(ctypes.byref(wc))
hwnd = user32.CreateWindowExW(0, cls_name, title, 0x00CF0000, 160, 160, 500, 360,
                              None, None, hinst, None)
user32.ShowWindow(hwnd, 5)
user32.UpdateWindow(hwnd)
user32.SetTimer(hwnd, 1, 30000, None)
msg = ctypes.create_string_buffer(96)
while user32.GetMessageW(msg, None, 0, 0) > 0:
    user32.TranslateMessage(msg)
    user32.DispatchMessageW(msg)
