# -*- coding: utf-8 -*-
"""Windows 内置 OCR 后端（Windows.Media.Ocr，需系统已安装中文 OCR 语言包）。

通过 PowerShell 子进程调用，零 pip 依赖。返回 (word_items, line_items)。
"""
import json
import os
import subprocess
import tempfile

from .vision import Item

PS_SCRIPT = r'''
param([string]$Path)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]
Function Await($WinRtTask, $ResultType) {
  $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
  $netTask = $asTask.Invoke($null, @($WinRtTask))
  try { $netTask.Wait(-1) | Out-Null }
  catch { Write-Error ("STEP FAIL: " + $_.Exception.Message + " INNER: " + $_.Exception.InnerException.Message); exit 3 }
  $netTask.Result
}
$T_STORAGE = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$T_STREAM = [Windows.Storage.Streams.IRandomAccessStream,Windows.Storage,ContentType=WindowsRuntime]
$T_MODE = [Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime]
$T_DECODER = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$T_BITMAP = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$T_ENGINE = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$T_RESULT = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$file = Await ($T_STORAGE::GetFileFromPathAsync($Path)) $T_STORAGE
$stream = Await ($file.OpenAsync($T_MODE::Read)) $T_STREAM
$decoder = Await ($T_DECODER::CreateAsync($stream)) $T_DECODER
$bmp = Await ($decoder.GetSoftwareBitmapAsync()) $T_BITMAP
$engine = $T_ENGINE::TryCreateFromUserProfileLanguages()
if (-not $engine) { Write-Error 'no ocr engine'; exit 2 }
$result = Await ($engine.RecognizeAsync($bmp)) $T_RESULT
$out = @()
foreach ($line in $result.Lines) {
  $lr = $line.Rect
  $words = @()
  foreach ($w in $line.Words) {
    $r = $w.Rect
    $words += @{ text = $w.Text; x = $r.X; y = $r.Y; w = $r.Width; h = $r.Height }
  }
  $out += @{ text = $line.Text; x = $lr.X; y = $lr.Y; w = $lr.Width; h = $lr.Height; words = $words }
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
ConvertTo-Json -Depth 6 -InputObject $out | Write-Output
'''


def _to_item(d):
    box = [[d['x'], d['y']], [d['x'] + d['w'], d['y']],
           [d['x'] + d['w'], d['y'] + d['h']], [d['x'], d['y'] + d['h']]]
    return Item(d['text'], box, 1.0)


def ocr_png(path):
    """对 PNG 文件做 Windows OCR，返回 (items, lines)。"""
    path = os.path.abspath(path)
    with tempfile.NamedTemporaryFile('w', suffix='.ps1', delete=False, encoding='utf-8') as f:
        f.write(PS_SCRIPT)
        script = f.name
    try:
        proc = subprocess.run(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', script, path],
            capture_output=True, timeout=120)
        text = proc.stdout.decode('utf-8', 'replace').strip()
        if not text:
            raise RuntimeError('winocr empty: ' + proc.stderr.decode('utf-8', 'replace')[:300])
        data = json.loads(text)
    finally:
        os.unlink(script)
    items, lines = [], []
    if isinstance(data, dict):
        data = [data]
    for line in data:
        lines.append(_to_item(line))
        for w in line.get('words', []):
            items.append(_to_item(w))
    return items, lines


def available():
    try:
        proc = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             'Add-Type -AssemblyName System.Runtime.WindowsRuntime; '
             '$t=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]; '
             '$e=$t::TryCreateFromUserProfileLanguages(); if($e){$e.RecognizerLanguage.LanguageTag}else{""}'],
            capture_output=True, timeout=60)
        return proc.stdout.decode('utf-8', 'replace').strip()
    except Exception:
        return ''
