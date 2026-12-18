# 给另一个 AI 的需求提示词（直接复制）

下面这段可以直接发给另一个 AI；如果它能读取本地文件，把 `F:\work\multi_window_drag\multi_window_drag.py`、`tasks.example.json` 一起给它，让它基于现成实现改；如果不能读文件，就让它按下面要求从零写。

---

请帮我写一个 **Windows 平台 Python 3.8+ 单文件脚本**，让我的三个窗口 **A、B、C 分别并行执行不同的鼠标点击/拖动任务**。核心要复用 `WindowSyncPro2` 的后台输入思路，而不是用 `pyautogui` 去移动真实鼠标。

## 我的目标窗口和任务

- 窗口 A：`[请填：标题 / HWND / PID / 进程名]`，任务：`[请填：点击坐标、拖动起点终点、时长等]`
- 窗口 B：`[请填]`，任务：`[请填]`
- 窗口 C：`[请填]`，任务：`[请填]`

窗口标题如果完全相同，请支持用 HWND 或候选序号区分；先运行 `--list` 能列出窗口信息，方便我填配置。

## 工作原理要求

1. 用 `ctypes` 调用 Win32 API：
   - `EnumWindows`、`IsWindowVisible`、`GetWindowTextW`、`GetClassNameW`、`GetWindowThreadProcessId`
   - `GetClientRect`
   - `PostMessageW`
   - `GetAsyncKeyState`（检测 F9 停止）
   - 可选：`QueryFullProcessImageNameW` 获取进程名
2. 每个目标窗口一个独立 `threading.Thread`，三个窗口各自执行自己的任务队列，互不等待。三个线程用同一个启动屏障同时开始，随后各自按自己的时间线运行。
3. 鼠标事件全部用 `PostMessageW` 发给目标窗口 HWND：
   - 移动：`WM_MOUSEMOVE = 0x0200`，`wParam = 0` 或当前按键掩码，`lParam = (y << 16) | (x & 0xFFFF)`
   - 左键按下：`WM_LBUTTONDOWN = 0x0201`，`wParam = MK_LBUTTON (0x0001)`
   - 左键抬起：`WM_LBUTTONUP = 0x0202`，`wParam = 0`
   - 右键/中键/侧键也最好支持：`WM_RBUTTONDOWN/UP`、`WM_MBUTTONDOWN/UP`、`WM_XBUTTONDOWN/UP`
   - 拖动一次完整序列必须是：
     ```text
     WM_MOUSEMOVE（到起点）
     可选短暂等待
     WM_LBUTTONDOWN（在起点按下）
     多帧 WM_MOUSEMOVE（wParam 带 MK_LBUTTON，坐标从起点线性插值到终点）
     WM_LBUTTONUP（在终点抬起）
     ```
   - 拖动过程中无论正常结束、异常还是按下 F9/Ctrl+C 中止，都要在 `finally` 里补发对应的抬起消息，防止目标窗口卡在鼠标按下状态。
4. 不要默认移动真实鼠标，不要默认使用 `SendInput`。真实 `SendInput` 只能作用于当前前台窗口，无法让三个后台窗口同时独立拖动；如果以后做兼容模式，也只能作为“单窗口前台串行执行”的可选分支，并在文档中说明。
5. 坐标默认使用归一化坐标 `[0.0, 1.0]`，按目标窗口客户区尺寸换算并限制在客户区内；也支持 `pixel` 模式表示客户区像素坐标。窗口客户区大小每次执行时用 `GetClientRect` 获取。

## 配置格式

请用 JSON 作为配置文件，类似：

```json
{
  "repeat": false,
  "repeat_delay_ms": 800,
  "start_delay_ms": 0,
  "targets": [
    {
      "name": "A",
      "hwnd": "0x123456",
      "coord_mode": "normalized",
      "tasks": [
        {"type": "click", "x": 0.25, "y": 0.40, "button": "left", "count": 1, "hold_ms": 60},
        {"type": "sleep", "ms": 250},
        {"type": "drag", "from": [0.20, 0.50], "to": [0.45, 0.60],
         "duration_ms": 500, "steps": 24, "hold_ms": 60, "end_hold_ms": 40}
      ]
    }
  ]
}
```

要求支持：

- 目标匹配：`hwnd`、`pid`、`title`、`title_contains`、`title_regex`、`process_name`、`class_name`、`match_index`
- 任务类型：`click`、`drag`、`move`、`sleep`、`wheel`
- 拖拽字段：`from`、`to`、`duration_ms`、`steps`、`settle_ms`、`hold_ms`、`end_hold_ms`、`button`、`pre_move`
- 点击字段：`x`、`y`、`button`、`count`、`hold_ms`、`gap_ms`
- 循环模式：`repeat` 控制是否循环，停止事件或 F9 要能立刻打断等待；每次任务开始前检查 `IsWindow(hwnd)`

## 工程化要求

- 只用 Python 标准库，不依赖 `pyautogui`、`pynput`、`keyboard`、`pywin32`、`psutil` 等第三方包。
- 提供命令行参数：
  - `--list`：列出可见顶层窗口（HWND、PID、最小化标志、客户区尺寸、进程名、类名、标题）
  - `--list --filter 关键词`：按标题/类名/进程名过滤
  - `--config tasks.json`
  - `--dry-run`：只解析窗口并打印每个目标的任务，不发送任何消息
  - `--repeat` / `--once`
  - `--log-file`
- 任意目标匹配到多个窗口时报错并打印候选列表，禁止随便选一个误操作。
- `PostMessageW` 返回 False 时记录 `GetLastError()`；如果错误码是 5，提示“目标窗口权限更高，需以管理员身份运行脚本”。
- 启动时检查是否管理员；非管理员只警告，不自动弹 UAC。
- 扫描窗口时跳过隐藏窗口；启动时调用 `SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)`（失败时尝试 `SetProcessDPIAware`）。
- 日志要有每个目标前缀、线程安全输出，记录开始、步骤、窗口消失、投递失败和中止原因。
- 支持 `Ctrl+C` 和 `F9` 停止所有目标；一个目标失败不应直接终止其他目标（记录该目标失败即可）。

## 验证要求（请实际写测试，不只输出代码）

请写一个测试脚本，创建三个独立的纯 Win32 测试窗口（不要只用 Tkinter；Tkinter 实测会忽略 `PostMessageW` 合成的鼠标消息），每个窗口用 WndProc 记录收到的 `WM_LBUTTONDOWN`、带 `MK_LBUTTON` 的 `WM_MOUSEMOVE`、`WM_LBUTTONUP` 到日志文件。给三个窗口配置三条不同方向的拖动轨迹，运行后确认：

- 三个窗口日志都有各自的按下、多帧拖动、抬起
- 三个窗口的时间戳互相重叠，证明不是串行执行
- 水平、垂直、对角拖动终点坐标符合配置
- F9 中止时目标仍能收到抬起消息

## 输出格式

请输出完整可运行代码（不要伪代码、不要省略 `...`），文件名建议：

- `multi_window_drag.py`
- `tasks.json`（带 A/B/C 三个窗口的示例）
- `README.md`（列出窗口、填配置、运行、停止和故障排查）

如果我的目标程序实际不处理 `PostMessageW` 消息（比如只认 Raw Input、GetCursorPos、DirectInput），请在 README 里明确告诉我如何判断，并说明真实光标 + `SendInput` 是串行方案，无法达到“三个窗口同时独立操作”的效果。不要声称后台消息对所有游戏都有效。
