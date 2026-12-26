# -*- coding: utf-8 -*-
"""OCR 与视觉辅助：文本定位、行聚类、表格解析。"""
import re

_engine = None


class ItemList(list):
    """OCR 结果列表，附加行级结果（Windows OCR 后端用）。"""
    lines = None


def get_engine():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return _engine


class Item:
    __slots__ = ('text', 'box', 'score', 'cx', 'cy', 'x0', 'y0', 'x1', 'y1')

    def __init__(self, text, box, score):
        self.text = text
        self.box = box
        self.score = score
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        self.x0, self.y0, self.x1, self.y1 = min(xs), min(ys), max(xs), max(ys)
        self.cx = (self.x0 + self.x1) / 2
        self.cy = (self.y0 + self.y1) / 2

    def __repr__(self):
        return 'Item(%r, %.0f,%.0f)' % (self.text, self.cx, self.cy)


def ocr(img, region=None, backend=None, scale=1):
    """img: RGB bytes+shape 由调用方组装为 np.ndarray；或直接传文件路径。
    region: (x0,y0,x1,y1) 仅识别该区域（返回坐标为区域绝对坐标）。
    scale: >1 时先放大再识别（小字/低对比文本兜底），返回坐标已除回。"""
    backend = backend or 'auto'
    if backend == 'win':
        return _ocr_win(img, region)
    if backend == 'auto':
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            # 无 RapidOCR 时退化为系统 OCR（仅文本，无坐标兜底）
            try:
                return _ocr_win(img, region)
            except Exception:
                raise ImportError('请安装 rapidocr-onnxruntime（run.bat 会自动安装）')
    # RapidOCR 后端
    import numpy as np
    if isinstance(img, str):
        arr = _read_png_as_np(img)
    else:
        data, stride, w, h = img
        if w <= 0 or h <= 0 or stride < w * 3:
            raise ValueError('无效截屏维度: stride=%s w=%s h=%s' % (stride, w, h))
        arr = np.frombuffer(data, dtype=np.uint8)[:stride * h]
        arr = np.ascontiguousarray(arr.reshape(h, stride)[:, :w * 3]).reshape(h, w, 3)
    if region is not None:
        x0, y0, x1, y1 = region
        arr = arr[y0:y1, x0:x1]
    else:
        x0 = y0 = 0
    if scale and scale > 1:
        arr = np.repeat(np.repeat(arr, scale, axis=0), scale, axis=1)
    result, _elapse = get_engine()(arr[:, :, ::-1])  # RGB->BGR
    items = ItemList()
    if result:
        for box, text, score in result:
            box = [[p[0] / scale + x0, p[1] / scale + y0] for p in box]
            items.append(Item(text, box, float(score)))
    return items


def _ocr_win(img, region):
    import os
    import tempfile
    from . import winocr
    if isinstance(img, str):
        path = img
        x0 = y0 = 0
    else:
        data, stride, w, h = img
        x0, y0 = (region[0], region[1]) if region else (0, 0)
        x1, y1 = (region[2], region[3]) if region else (w, h)
        crop = data
        # 裁剪子区域后另存 PNG
        import struct, zlib
        cw, ch = x1 - x0, y1 - y0
        raw = bytearray()
        for y in range(y0, y1):
            row = data[y * stride + x0 * 3: y * stride + x1 * 3]
            raw += b'\x00' + row
        def chunk(tag, d):
            return struct.pack('>I', len(d)) + tag + d + struct.pack('>I', zlib.crc32(tag + d) & 0xffffffff)
        ihdr = struct.pack('>IIBBBBB', cw, ch, 8, 2, 0, 0, 0)
        fd, path = tempfile.mkstemp(suffix='.png')
        with os.fdopen(fd, 'wb') as f:
            f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
                    chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))
    items, lines = winocr.ocr_png(path)
    if not isinstance(img, str):
        os.unlink(path)
    for it in items + lines:
        # 坐标平移回窗口绝对坐标
        it.x0 += x0; it.x1 += x0; it.y0 += y0; it.y1 += y0
        it.cx += x0; it.cy += y0
    out = ItemList(items)
    out.lines = ItemList(lines)
    return out


def _read_png_as_np(path):
    import numpy as np
    import zlib
    import struct
    with open(path, 'rb') as f:
        blob = f.read()
    pos = 8
    idat = b''
    w = h = 0
    while pos < len(blob):
        length = struct.unpack('>I', blob[pos:pos + 4])[0]
        tag = blob[pos + 4:pos + 8]
        data = blob[pos + 8:pos + 8 + length]
        if tag == b'IHDR':
            w, h = struct.unpack('>II', data[:8])
        elif tag == b'IDAT':
            idat += data
        pos += 12 + length
    raw = zlib.decompress(idat)
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    stride = w * 3
    for y in range(h):
        row = raw[y * (stride + 1) + 1: y * (stride + 1) + 1 + stride]
        arr[y, :, :] = np.frombuffer(row, dtype=np.uint8).reshape(w, 3)
    return arr


def find_text(items, query, exact=False):
    out = []
    for it in items:
        if exact:
            if it.text.strip() == query:
                out.append(it)
        elif query in it.text:
            out.append(it)
    if not out and getattr(items, 'lines', None):
        for it in items.lines:
            if exact:
                if it.text.strip() == query:
                    out.append(it)
            elif query in it.text:
                out.append(it)
    return out


def find_any(items, queries):
    for q in queries:
        hits = find_text(items, q)
        if hits:
            return hits
    return []


def group_rows(items, y_tol=None):
    """按 y 聚类成行。"""
    if not items:
        return []
    if y_tol is None:
        hs = sorted(it.y1 - it.y0 for it in items)
        y_tol = max(10, hs[len(hs) // 2] * 1.2)
    rows = []
    for it in sorted(items, key=lambda t: t.cy):
        placed = False
        for row in rows:
            if abs(row[0].cy - it.cy) <= y_tol or any(abs(r.cy - it.cy) <= y_tol for r in row):
                row.append(it)
                placed = True
                break
        if not placed:
            rows.append([it])
    for row in rows:
        row.sort(key=lambda t: t.cx)
    return rows


def rgb_array(img):
    """(data, stride, w, h) -> RGB ndarray（capture_window 数据为 RGB 3 字节/像素）。"""
    import numpy as np
    data, stride, w, h = img
    buf = np.frombuffer(data, dtype=np.uint8)
    if buf.size < h * stride:
        return None
    return buf.reshape(h, stride)[:, :w * 3].reshape(h, w, 3)


def blue_item(arr, items, x_lo, min_count=12, dx=0, dy=0):
    """右侧区域中像素最“蓝主导”的 item 文本（播放页当前小节字体为蓝色）。
    无达标者返回 None。dx/dy 为 items 屏幕坐标到 arr 坐标的偏移。"""
    if arr is None:
        return None
    import numpy as np
    h, w = arr.shape[:2]
    best, best_cnt = None, 0
    for it in items:
        if it.cx < x_lo or len(it.text.strip()) < 3:
            continue
        x0 = max(0, int(it.x0) - dx)
        x1 = min(w, int(it.x1) - dx)
        y0 = max(0, int(it.y0) - dy)
        y1 = min(h, int(it.y1) - dy)
        if x1 <= x0 or y1 <= y0:
            continue
        patch = arr[y0:y1, x0:x1]
        b = patch[:, :, 2].astype(int)
        r = patch[:, :, 0].astype(int)
        g = patch[:, :, 1].astype(int)
        cnt = int(np.sum((b - r > 60) & (b - g > 60) & (b > 120)))
        if cnt > best_cnt:
            best_cnt, best = cnt, it.text
    return best if best_cnt >= min_count else None


def numbers_in(row_items, x0=None, x1=None):
    vals = []
    for it in row_items:
        if x0 is not None and (it.cx < x0 or it.cx > x1):
            continue
        for m in re.finditer(r'\d+(?:\.\d+)?', it.text):
            vals.append(float(m.group()))
    return vals


class Table:
    """学习中心式表格：表头列 + 数据行。"""

    def __init__(self, items, header_names):
        self.cols = {}   # name -> (x0, x1)
        self.rows = []   # list of (y, [items])
        headers = {}
        for name in header_names:
            hits = find_text(items, name)
            if hits:
                # 取最靠上且靠左的作为表头
                headers[name] = sorted(hits, key=lambda t: (t.cy, t.cx))[0]
        self.headers = headers
        names = sorted(headers, key=lambda n: headers[n].cx)
        for i, name in enumerate(names):
            left = headers[name].cx - 60 if i == 0 else (headers[names[i - 1]].cx + headers[name].cx) / 2
            right = (headers[name].cx + headers[names[i + 1]].cx) / 2 if i + 1 < len(names) else 10 ** 6
            self.cols[name] = (left, right)
        header_y = max(h.cy for h in headers.values()) if headers else 0
        # 表头可能占两行（如“学习是否/完成”“课程时长/(分钟)”），
        # 数据行起点需跳过整个表头带；按行高自适应而非固定 50px，
        # 否则紧贴表头的首行数据会被切掉（实测 1080p 表头底行 cy≈556，
        # 首行数据 cy≈582，+50 随表头识别的 cy 波动会误切首行）。
        hs = sorted(it.y1 - it.y0 for it in items)
        row_h = hs[len(hs) // 2] if hs else 20
        body = [it for it in items if it.cy > header_y + max(20, int(row_h * 1.4))]
        self.rows = [(row[0].cy, row) for row in group_rows(body)]
        self.rows.sort(key=lambda r: r[0])

    def col_values(self, row_items, name):
        x0, x1 = self.cols.get(name, (0, 10 ** 6))
        return numbers_in(row_items, x0, x1)
