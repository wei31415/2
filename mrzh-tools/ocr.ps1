param(
  [Parameter(Mandatory=$true)][string]$Path,
  [string]$Lang = "zh-Hans-CN",
  [switch]$Json
)
# ocr.ps1 - 用 Windows 自带 WinRT OCR（zh-Hans-CN）识别图片文字，输出行文本 + 包围盒 + 中心点
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

if (-not (Test-Path $Path)) { Write-Host "文件不存在: $Path"; exit 1 }
$full = (Resolve-Path $Path).Path

Add-Type -AssemblyName System.Runtime.WindowsRuntime | Out-Null

$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
  })[0]
if (-not $asTask) { Write-Host "找不到 AsTask 泛型方法"; exit 1 }

function Await($op, [Type]$t) {
  $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
  return $task.Result
}

$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$file    = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($full)) ([Windows.Storage.StorageFile])
$stream  = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp     = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])

$language = New-Object Windows.Globalization.Language $Lang
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
if (-not $engine) { Write-Host "OCR 引擎创建失败（语言包缺失？）"; exit 1 }

$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])

$lines = @()
foreach ($ln in $res.Lines) {
  $x0 = [double]::MaxValue; $y0 = [double]::MaxValue; $x1 = -1.0; $y1 = -1.0
  foreach ($wd in $ln.Words) {
    $r = $wd.BoundingRect
    if ($r.X -lt $x0) { $x0 = $r.X }
    if ($r.Y -lt $y0) { $y0 = $r.Y }
    if (($r.X + $r.Width) -gt $x1) { $x1 = $r.X + $r.Width }
    if (($r.Y + $r.Height) -gt $y1) { $y1 = $r.Y + $r.Height }
  }
  if ($x1 -lt 0) { continue }
  $lines += [pscustomobject]@{
    text = $ln.Text
    x0 = [int]$x0; y0 = [int]$y0; x1 = [int]$x1; y1 = [int]$y1
    cx = [int](($x0 + $x1) / 2); cy = [int](($y0 + $y1) / 2)
    w  = [int]($x1 - $x0); h = [int]($y1 - $y0)
  }
}

if ($Json) {
  $lines | ConvertTo-Json -Compress
  exit 0
}

Write-Host ("图片: {0}   {1}x{2}   识别到 {3} 行" -f (Split-Path $full -Leaf), $bmp.PixelWidth, $bmp.PixelHeight, $lines.Count)
Write-Host ("{0,-40} {1,-22} {2}" -f "文字", "包围盒(x0,y0,x1,y1)", "中心")
foreach ($l in $lines) {
  $t = $l.text
  if ($t.Length -gt 38) { $t = $t.Substring(0, 38) + "…" }
  Write-Host ("{0,-40} {1,-22} ({2},{3})" -f $t, ("({0},{1},{2},{3})" -f $l.x0,$l.y0,$l.x1,$l.y1), $l.cx, $l.cy)
}
# 机器可读行
Write-Host "---OCRJSON---"
Write-Host ($lines | ConvertTo-Json -Compress)
