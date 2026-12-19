# -*- coding: utf-8 -*-
"""临时探测：置前客户端 -> 截屏 -> OCR，结果写 UTF-8 文件（调试页面签名用）。"""
import io
import json
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from cpoc import win, vision

cfg = json.load(open(os.path.join(BASE, 'config.json'), encoding='utf-8'))
hwnd = win.find_window(cfg['window']['title_contains'], cfg['window'].get('class_prefix', 'Qt'))
if not hwnd:
    print('window not found')
    sys.exit(1)
win.ensure_visible_maximized(hwnd, maximize=True)
time.sleep(1.2)
data, stride, w, h = win.capture_window(hwnd)
items = vision.ocr((data, stride, w, h))
out = os.path.join(BASE, 'probe_ocr.txt')
with io.open(out, 'w', encoding='utf-8') as f:
    f.write('window=%dx%d items=%d\n' % (w, h, len(items)))
    for it in sorted(items, key=lambda t: (round(t.cy / 12), t.cx)):
        f.write('(%5d,%5d) %s\n' % (it.cx, it.cy, it.text))
print('saved', out, len(items))