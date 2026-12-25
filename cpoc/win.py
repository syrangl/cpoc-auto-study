# -*- coding: utf-8 -*-
"""Win32 窗口控制 / 截屏 / 输入注入（纯 ctypes，无第三方依赖）。"""
import ctypes
import ctypes.wintypes as wt
import struct
import time
import zlib

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
advapi32 = ctypes.windll.advapi32

# DPI 感知：保证坐标与截屏为物理像素
try:
    ctx = ctypes.c_void_p(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if not user32.SetProcessDpiAwarenessContext(ctx):
        user32.SetProcessDPIAware()
except Exception:
    user32.SetProcessDPIAware()

SW_MINIMIZE, SW_RESTORE, SW_MAXIMIZE, SW_SHOW = 6, 9, 3, 5
WM_SYSCOMMAND = 0x0112
SC_RESTORE, SC_MAXIMIZE = 0xF120, 0xF030
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x8000, 0x4000
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120
KEYEVENTF_KEYUP = 0x0002
SPI_GETFOREGROUNDLOCKTIMEOUT, SPI_SETFOREGROUNDLOCKTIMEOUT = 0x2000, 0x2001

VK_ALT, VK_SPACE, VK_CTRL, VK_W, VK_F5 = 0x12, 0x20, 0x11, 0x57, 0x73
VK_N, VK_X = 0x4E, 0x58


class POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [('length', wt.UINT), ('flags', wt.UINT), ('showCmd', wt.UINT),
                ('ptMinTrackSize', POINT), ('ptMaxTrackSize', POINT),
                ('ptMinPosition', POINT), ('ptMaxPosition', POINT),
                ('rcNormalPosition', wt.RECT)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wt.LONG), ('dy', wt.LONG), ('mouseData', wt.DWORD),
                ('dwFlags', wt.DWORD), ('time', wt.DWORD),
                ('dwExtraInfo', ctypes.c_void_p)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wt.WORD), ('wScan', wt.WORD), ('dwFlags', wt.DWORD),
                ('time', wt.DWORD), ('dwExtraInfo', ctypes.c_void_p)]


class _INPUTU(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wt.DWORD), ('u', _INPUTU)]


def is_elevated():
    """以 TokenElevation 判定是否提权（标准做法）。
    旧版查 Administrators 组成员身份，在非提权的管理员令牌上会误报。"""
    try:
        kernel32.GetCurrentProcess.restype = wt.HANDLE
        advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD,
                                              ctypes.POINTER(wt.HANDLE)]
        tok = wt.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008,
                                         ctypes.byref(tok)):
            return False
        # TokenElevation = 20；TOKEN_ELEVATION { DWORD TokenIsElevated; }
        val = wt.DWORD()
        ret_len = wt.DWORD()
        if not advapi32.GetTokenInformation(tok, 20, ctypes.byref(val),
                                            ctypes.sizeof(val),
                                            ctypes.byref(ret_len)):
            return False
        return bool(val.value)
    except Exception:
        return False


class Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top

    @property
    def center(self):
        return (self.left + self.width / 2, self.top + self.height / 2)

    def __repr__(self):
        return 'Rect(%d,%d,%d,%d)' % (self.left, self.top, self.right, self.bottom)


def find_window(title_contains, class_prefix='Qt', exclude_pid=None):
    """按标题子串 + 类名前缀查找窗口；排除自身进程。"""
    if isinstance(title_contains, str):
        title_contains = [title_contains]
    my_pid = kernel32.GetCurrentProcessId()
    found = []
    all_hits = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, l):
        cn = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(h, cn, 256)
        n = user32.GetWindowTextLengthW(h)
        title = ''
        if n:
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, b, n + 1)
            title = b.value
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if title and any(t in title for t in title_contains):
            all_hits.append((h, title, cn.value, pid.value))
            if cn.value.startswith(class_prefix) and pid.value != my_pid:
                found.append(h)
        return True

    user32.EnumWindows(cb, 0)
    if not found and all_hits:
        found = [h for h, t, c, p in all_hits if p != my_pid]
    return found[0] if found else None


def get_window_rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return Rect(r.left, r.top, r.right, r.bottom)


def is_minimized(hwnd):
    return bool(user32.IsIconic(hwnd))


def is_maximized(hwnd):
    return bool(user32.IsZoomed(hwnd))


def foreground_hwnd():
    return user32.GetForegroundWindow()


def save_placement(hwnd):
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    user32.GetWindowPlacement(hwnd, ctypes.byref(wp))
    return wp


def restore_placement(hwnd, wp):
    user32.SetWindowPlacement(hwnd, ctypes.byref(wp))


def _bring_to_front(hwnd):
    """多策略置前，逐级加码：
    1) AttachThreadInput + SetForegroundWindow
    2) 附加模拟 Alt 按键（解锁前台锁，系统视为用户输入）
    3) 临时置前台锁超时为 0
    """
    for attempt in range(3):
        if user32.GetForegroundWindow() == hwnd:
            return
        fg = user32.GetForegroundWindow()
        attached_tid = 0
        try:
            if fg and fg != hwnd:
                fg_pid = wt.DWORD()
                fg_tid = user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
                my_tid = kernel32.GetCurrentThreadId()
                if fg_tid and fg_tid != my_tid:
                    if user32.AttachThreadInput(my_tid, fg_tid, True):
                        attached_tid = fg_tid
            if attempt >= 1:
                user32.keybd_event(VK_ALT, 0, 0, 0)
                user32.keybd_event(VK_ALT, 0, KEYEVENTF_KEYUP, 0)
            if attempt >= 2:
                old = wt.DWORD()
                user32.SystemParametersInfoW(SPI_GETFOREGROUNDLOCKTIMEOUT, 0,
                                             ctypes.byref(old), 0)
                user32.SystemParametersInfoW(SPI_SETFOREGROUNDLOCKTIMEOUT, 0, 0, 0)
                try:
                    user32.SetForegroundWindow(hwnd)
                finally:
                    user32.SystemParametersInfoW(SPI_SETFOREGROUNDLOCKTIMEOUT, 0,
                                                 old, 0)
            else:
                user32.SetForegroundWindow(hwnd)
            user32.BringWindowToTop(hwnd)
            time.sleep(0.2)
        finally:
            if attached_tid:
                user32.AttachThreadInput(kernel32.GetCurrentThreadId(),
                                         attached_tid, False)


def ensure_visible_maximized(hwnd, maximize=True):
    """恢复(若最小化)并(可选)最大化、置前。返回是否置前成功。"""
    if is_minimized(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE if not maximize else SW_MAXIMIZE)
        time.sleep(0.4)
    elif maximize and not is_maximized(hwnd):
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
        time.sleep(0.4)
    user32.ShowWindow(hwnd, SW_SHOW)
    for _ in range(3):
        _bring_to_front(hwnd)
        if foreground_hwnd() == hwnd:
            return True
        time.sleep(0.3)
    return foreground_hwnd() == hwnd


def minimize(hwnd):
    user32.ShowWindow(hwnd, SW_MINIMIZE)


def minimize_verified(hwnd, log=None):
    """最小化并验证；失败时尝试系统菜单键盘路径。返回是否成功。"""
    if is_minimized(hwnd):
        return True
    minimize(hwnd)
    time.sleep(0.6)
    if is_minimized(hwnd):
        return True
    if log:
        log.warn('ShowWindow 最小化被拦截，尝试系统菜单键盘路径。')
    system_menu(hwnd, 'min')
    return is_minimized(hwnd)


def restore_verified(hwnd, log=None):
    """从最小化恢复并验证；ShowWindow/PostMessage 均失败时返回 False，
    由调用方走任务栏点击兜底。"""
    if not is_minimized(hwnd):
        return True
    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.6)
    if not is_minimized(hwnd):
        return True
    if log:
        log.warn('ShowWindow 恢复被拦截，尝试 PostMessage。')
    user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_RESTORE, 0)
    time.sleep(0.6)
    return not is_minimized(hwnd)


def system_menu(hwnd, action):
    """用户等效键盘路径：置前后用系统菜单 最小化(N)/最大化还原(X)。"""
    _bring_to_front(hwnd)
    time.sleep(0.3)
    key_combo(VK_ALT, VK_SPACE)
    time.sleep(0.5)
    key_press(VK_N if action == 'min' else VK_X)
    time.sleep(0.8)


def window_title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    b = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, b, n + 1)
    return b.value


# ---------------- 截屏 ----------------

class BIH(ctypes.Structure):
    _fields_ = [('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG),
                ('biPlanes', wt.WORD), ('biBitCount', wt.WORD),
                ('biCompression', wt.DWORD), ('biSizeImage', wt.DWORD),
                ('biXPelsPerMeter', wt.LONG), ('biYPelsPerMeter', wt.LONG),
                ('biClrUsed', wt.DWORD), ('biClrImportant', wt.DWORD)]


def capture_region(x, y, w, h):
    """返回 (RGB bytes, stride)；异常路径也保证 GDI 资源释放。"""
    hdc = user32.GetDC(None)
    mdc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(mdc, bmp)
    try:
        gdi32.BitBlt(mdc, 0, 0, w, h, hdc, x, y, 0x00CC0020)
        bmi = BIH()
        bmi.biSize = ctypes.sizeof(BIH)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 24
        stride = ((w * 3 + 3) // 4) * 4
        buf = ctypes.create_string_buffer(stride * h)
        gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        return buf.raw, stride
    finally:
        if old:
            gdi32.SelectObject(mdc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mdc)
        user32.ReleaseDC(None, hdc)


def capture_window(hwnd):
    """截客户端窗口，返回 (data, stride, w, h, ox, oy)，已裁剪到虚拟屏幕内。
    ox/oy 为截屏左上角的屏幕绝对坐标：OCR 得到的坐标需加上 (ox, oy)
    才是屏幕坐标（窗口最大化时矩形常为 (-13,-13,...)，不可省略）。
    最小化窗口的 GetWindowRect 为 (-32000,-32000)：先尝试恢复，仍无效则抛错，
    避免把垃圾矩形传入截屏。
    """
    if _rect_invalid(hwnd):
        if not restore_verified(hwnd):
            raise RuntimeError('客户端窗口处于最小化/异常位置且恢复失败，无法截屏。')
        time.sleep(0.4)
    r = get_window_rect(hwnd)
    if _rect_invalid(hwnd):
        raise RuntimeError('客户端窗口矩形异常（最小化或离屏）：%s' % (r,))
    vx = user32.GetSystemMetrics(76)
    vy = user32.GetSystemMetrics(77)
    vw = user32.GetSystemMetrics(78)
    vh = user32.GetSystemMetrics(79)
    x0 = max(r.left, vx)
    y0 = max(r.top, vy)
    x1 = min(r.right, vx + vw)
    y1 = min(r.bottom, vy + vh)
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        raise RuntimeError('窗口与虚拟屏幕无交集，无法截屏：%s' % (r,))
    data, stride = capture_region(x0, y0, x1 - x0, y1 - y0)
    return data, stride, x1 - x0, y1 - y0, x0, y0


def _rect_invalid(hwnd):
    """最小化/异常窗口检测：is_minimized 或矩形坐标为 -32000 系列/尺寸非正。"""
    try:
        if is_minimized(hwnd):
            return True
        r = get_window_rect(hwnd)
        return (r.left <= -30000 or r.top <= -30000
                or r.right - r.left <= 0 or r.bottom - r.top <= 0)
    except Exception:
        return True


def image_stats(data, stride, w, h, step=8):
    """返回 (mean_luma, variance)，用于检测纯黑遮罩。"""
    s = 0.0
    s2 = 0.0
    c = 0
    for y in range(0, h, step):
        for x in range(0, w, step):
            off = y * stride + x * 3
            v = (data[off + 2] + data[off + 1] + data[off]) / 3.0
            s += v
            s2 += v * v
            c += 1
    mean = s / c
    var = s2 / c - mean * mean
    return mean, var


def is_black_frame(data, stride, w, h):
    mean, var = image_stats(data, stride, w, h)
    return mean < 10 and var < 25


def save_png(path, w, h, data, stride):
    raw = b''.join(b'\x00' + data[y * stride: y * stride + w * 3]
                   for y in range(h))

    def chunk(tag, d):
        return (struct.pack('>I', len(d)) + tag + d +
                struct.pack('>I', zlib.crc32(tag + d) & 0xffffffff))

    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
                chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


# ---------------- 输入注入 ----------------

class VirtualScreen:
    def __init__(self):
        self.x = user32.GetSystemMetrics(76)
        self.y = user32.GetSystemMetrics(77)
        self.w = user32.GetSystemMetrics(78)
        self.h = user32.GetSystemMetrics(79)

    def norm(self, x, y):
        return (int((x - self.x) * 65535 / self.w),
                int((y - self.y) * 65535 / self.h))


_VS = None


def vs():
    global _VS
    if _VS is None:
        _VS = VirtualScreen()
    return _VS


def mouse_move(x, y):
    nx, ny = vs().norm(x, y)
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi.dx = nx
    inp.u.mi.dy = ny
    inp.u.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def mouse_click(x, y, right=False, middle=False):
    mouse_move(x, y)
    time.sleep(0.05)
    if middle:
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    elif right:
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    else:
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    nx, ny = vs().norm(x, y)
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi.dx, inp.u.mi.dy = nx, ny
    inp.u.mi.dwFlags = down | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    time.sleep(0.05)
    inp.u.mi.dwFlags = up | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def mouse_drag(x1, y1, x2, y2, steps=40, delay=0.02, hold=0.15):
    """按住左键从 (x1,y1) 平滑拖到 (x2,y2) 再松开（滑块解锁类交互用）。
    轨迹用 smoothstep 缓动，模拟人手拖动；每步一个 SendInput 移动事件。"""
    mouse_move(x1, y1)
    time.sleep(hold)
    nx, ny = vs().norm(x1, y1)
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi.dx, inp.u.mi.dy = nx, ny
    inp.u.mi.dwFlags = MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    time.sleep(hold)
    for i in range(1, steps + 1):
        t = i / steps
        e = t * t * (3 - 2 * t)  # smoothstep：起止慢中段快
        mouse_move(int(x1 + (x2 - x1) * e), int(y1 + (y2 - y1) * e))
        time.sleep(delay)
    time.sleep(hold)
    nx, ny = vs().norm(x2, y2)
    inp.u.mi.dx, inp.u.mi.dy = nx, ny
    inp.u.mi.dwFlags = MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def mouse_scroll(x, y, notches):
    """在 (x,y) 处滚轮滚动：notches>0 向上、<0 向下（单位：格）。"""
    mouse_move(x, y)
    time.sleep(0.05)
    nx, ny = vs().norm(x, y)
    inp = INPUT(type=INPUT_MOUSE)
    inp.u.mi.dx, inp.u.mi.dy = nx, ny
    inp.u.mi.dwFlags = MOUSEEVENTF_WHEEL | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    inp.u.mi.mouseData = int(notches * WHEEL_DELTA)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def key_combo(*vks):
    """依次按下再逆序释放（如 Ctrl+W：key_combo(VK_CTRL, VK_W)）。"""
    for vk in vks:
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.u.ki.wVk = vk
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        time.sleep(0.03)
    for vk in reversed(vks):
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.u.ki.wVk = vk
        inp.u.ki.dwFlags = KEYEVENTF_KEYUP
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        time.sleep(0.03)


def key_press(vk):
    key_combo(vk)
