# pause_watcher.ps1 - 监听 P 键（0x50），每次"由松到按"就输出一行 TOGGLE
# 用 GetAsyncKeyState 轮询，不消耗按键、不影响游戏本身对该键的响应
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class DshKeyState {
    [DllImport("user32.dll")]
    public static extern short GetAsyncKeyState(int vKey);
}
"@

$prev = $false
while ($true) {
    $v = [int][DshKeyState]::GetAsyncKeyState(0x50)   # VK 'P'
    $down = (($v -band 0x8000) -ne 0)
    if ($down -and -not $prev) {
        Write-Output 'TOGGLE'
        [Console]::Out.Flush()
    }
    $prev = $down
    Start-Sleep -Milliseconds 60
}
