# 多窗口后台点击/拖动脚本

基于 `WindowSyncPro2` 的 `PostMessageW` 后台消息原理：每个目标窗口一个独立线程，各自执行不同的鼠标任务，**不需要移动系统真实鼠标**，因此三个窗口可以同时执行点击/拖动。

## 文件

- `multi_window_drag.py`：可直接运行的脚本（Windows + Python 3.8+，只用标准库）
- `tasks.example.json`：三窗口任务配置样例
- `prompt_for_other_ai.md`：给另一个 AI 的需求提示词，可直接复制
- `test_win32_target.py`：本机验证用的纯 Win32 测试窗口
- `test_target.py`：Tkinter 测试窗口（用于说明部分程序会忽略 `PostMessage` 合成的鼠标消息）

## 快速使用

```powershell
# 1. 列出窗口，找到目标窗口的 HWND / 标题 / PID
python .\multi_window_drag.py --list
python .\multi_window_drag.py --list --filter 游戏名关键词

# 2. 复制并修改配置
Copy-Item .\tasks.example.json .\tasks.json
# 编辑 tasks.json，填入三个窗口的 hwnd 或 title

# 3. 只检查配置，不发消息
python .\multi_window_drag.py --config .\tasks.json --dry-run

# 4. 正式运行（建议在管理员 PowerShell 中运行）
python .\multi_window_drag.py --config .\tasks.json

# 循环执行
python .\multi_window_drag.py --config .\tasks.json --repeat
```

停止方式：`Ctrl+C` 或按 `F9`。拖动中途停止时，脚本会补发鼠标抬起消息，避免目标窗口卡在按下状态。

## 配置说明

- `targets`：三个窗口，每个窗口独立 `tasks`
- `hwnd` / `title` / `title_contains` / `title_regex` / `process_name` / `class_name` / `pid`：窗口匹配条件
- `match_index`：匹配到多个窗口时选第几个（从 0 开始）
- `coord_mode`：
  - `normalized`：坐标是 0.0–1.0 的比例，按目标窗口客户区换算，推荐
  - `pixel`：坐标是目标窗口客户区像素
- `tasks` 步骤类型：
  - `click`：`x, y, button, count, hold_ms, gap_ms, move_first`
  - `drag`：`from: [x,y], to: [x,y], duration_ms, steps, settle_ms, hold_ms, end_hold_ms, button, pre_move`
  - `move`：`from, to, duration_ms, steps, hold_ms`
  - `sleep`：`ms`
  - `wheel`：`x, y, delta`
- 支持鼠标键：`left`、`right`、`middle`、`x1`、`x2`

## 拖动原理

一次后台拖动发送的是：

```text
WM_MOUSEMOVE (移动到起点)
WM_LBUTTONDOWN (wParam = MK_LBUTTON)
WM_MOUSEMOVE (wParam = MK_LBUTTON，多次，坐标插值)
WM_LBUTTONUP (wParam = 0)
```

每一步都通过 `PostMessageW(hwnd, ...)` 发到各自目标窗口。不同目标线程互不等待，因此三个窗口可以同时执行不同轨迹。

## 常见问题

1. **WinError 5（拒绝访问）**：目标窗口比脚本进程权限高。用管理员身份运行 PowerShell/终端，再运行脚本。
2. **目标窗口没反应**：目标程序不处理 `PostMessage` 合成的鼠标消息。常见于使用 Raw Input、DirectInput、`GetAsyncKeyState`、`GetCursorPos` 或特殊输入层的程序。
3. **点击位置偏移**：部分引擎（尤其 Unity）用真实光标位置而不是消息内坐标。此时后台 `PostMessage` 路线会偏移；要兼容这类程序，需要切到真实光标 + `SendInput`，但真实鼠标全局只有一个，三个窗口无法同时独立操作，只能串行切前台执行。
4. **最小化后不执行**：Windows 仍会把消息放进队列，但有的游戏最小化后暂停逻辑。建议保持窗口可见，可被其他窗口遮挡。
5. **窗口标题相同**：三个游戏窗口可能都叫同一个标题。用 `--list` 查出各自 `hwnd` 直接填 `hwnd`，或用 `match_index` 区分；`hwnd` 每次重启程序后可能变化。
6. **配置里的 `title` 必须唯一匹配**：匹配到多个窗口会直接报错并打印候选列表，避免误操作。

## 已验证

本目录的 `test_win32_target.py` 创建三个独立 Win32 窗口，`tasks.test.json` 给三个窗口分别配置不同拖动轨迹；实际运行时三个窗口同时记录了各自的 `press`、多帧 `drag`、`release` 和后续 `click`，时间戳交叉且坐标与各自配置一致。

注意：Tkinter 窗口实测会忽略这种 `PostMessage` 合成鼠标消息，所以不能保证所有程序都像纯 Win32 测试窗口那样接受后台拖动。
