# -*- coding: utf-8 -*-
"""中邮网院自学习工具 入口。

用法:
  python main.py [run [培训班名]]  默认运行自动学习流程（可选指定培训班）
  python main.py selftest          诊断：窗口/权限/截屏/OCR
  python main.py shot [tag]        截一张客户端截图用于观察
  python main.py ocr               对当前截屏做 OCR 并打印文本（调试选择器）
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cpoc import win, vision, paths, config
from cpoc.logutil import Log
from cpoc.bot import Bot

BASE = paths.data_dir()


def load_cfg():
    return config.load_config(os.path.join(BASE, 'config.json'))


def get_hwnd(cfg, log):
    hwnd = win.find_window(cfg['window']['title_contains'],
                           cfg['window'].get('class_prefix', 'Qt'))
    if not hwnd:
        log.error('未找到客户端窗口（标题包含 %s）。请先启动客户端。',
                  cfg['window']['title_contains'])
        return None
    return hwnd


def cmd_selftest(cfg, log):
    log.info('管理员权限: %s', '是' if win.is_elevated() else '否（窗口控制可能被 UIPI 拦截）')
    hwnd = get_hwnd(cfg, log)
    if not hwnd:
        return 1
    log.info('窗口: %s | 最小化=%s 最大化=%s', win.window_title(hwnd),
             win.is_minimized(hwnd), win.is_maximized(hwnd))
    log.info('屏幕: %dx%d  窗口矩形: %s',
             win.user32.GetSystemMetrics(78), win.user32.GetSystemMetrics(79),
             win.get_window_rect(hwnd))
    # 截屏（不置前，仅观察当前可见性）
    data, stride, w, h, ox, oy = win.capture_window(hwnd)
    mean, var = win.image_stats(data, stride, w, h)
    log.info('截屏平均亮度=%.1f 方差=%.1f 黑遮罩=%s', mean, var,
             win.is_black_frame(data, stride, w, h))
    os.makedirs(os.path.join(BASE, 'shots'), exist_ok=True)
    p = os.path.join(BASE, 'shots', 'selftest.png')
    win.save_png(p, w, h, data, stride)
    log.info('截图已保存: %s', p)
    # OCR 抽样
    try:
        t0 = time.time()
        items = vision.ocr((data, stride, w, h))
        log.info('OCR 识别 %d 条文本，耗时 %.1fs，样例: %s', len(items),
                 time.time() - t0, [it.text for it in items[:12]])
    except ImportError:
        log.warn('rapidocr 未安装，跳过 OCR 抽样。请先执行 run.bat 完成依赖安装。')
    return 0


def cmd_shot(cfg, log, tag='shot'):
    hwnd = get_hwnd(cfg, log)
    if not hwnd:
        return 1
    win.ensure_visible_maximized(hwnd, maximize=True)
    time.sleep(1.0)
    data, stride, w, h, ox, oy = win.capture_window(hwnd)
    os.makedirs(os.path.join(BASE, 'shots'), exist_ok=True)
    p = os.path.join(BASE, 'shots', '%s.png' % tag)
    win.save_png(p, w, h, data, stride)
    log.info('已保存 %s', p)
    return 0


def cmd_ocr(cfg, log):
    hwnd = get_hwnd(cfg, log)
    if not hwnd:
        return 1
    data, stride, w, h, ox, oy = win.capture_window(hwnd)
    items = vision.ocr((data, stride, w, h))
    Bot._shift(items, ox, oy)  # 输出屏幕绝对坐标，便于与点击坐标对照
    for it in sorted(items, key=lambda t: (round(t.cy / 10), t.cx)):
        log.info('(%4d,%4d) %s', it.cx, it.cy, it.text)
    return 0


def cmd_probe(cfg, log, x=None, y=None):
    """探测当前页面：可选先点击 (x,y)，再截屏 OCR 写 probe_ocr.txt。"""
    hwnd = get_hwnd(cfg, log)
    if not hwnd:
        return 1
    win.ensure_visible_maximized(hwnd, maximize=True)
    time.sleep(1.0)
    if x is not None and y is not None:
        log.info('点击 (%d,%d)', x, y)
        win.mouse_click(x, y)
        time.sleep(4)
    data, stride, w, h, ox, oy = win.capture_window(hwnd)
    items = vision.ocr((data, stride, w, h))
    items = [it for it in items if '学习客户端' not in it.text]
    Bot._shift(items, ox, oy)
    out = os.path.join(BASE, 'probe_ocr.txt')
    with open(out, 'w', encoding='utf-8') as f:
        f.write('window=%dx%d origin=(%d,%d) items=%d\n' % (w, h, ox, oy, len(items)))
        for it in sorted(items, key=lambda t: (round(t.cy / 12), t.cx)):
            f.write('(%5d,%5d) %s\n' % (it.cx, it.cy, it.text))
    log.info('probe 已保存 %s，共 %d 条', out, len(items))
    return 0


def cmd_run(cfg, log):
    # C 级崩溃（segfault 等）也写入日志，便于排查静默死亡
    try:
        import faulthandler
        if getattr(log, 'f', None):
            faulthandler.enable(log.f)
    except Exception:
        pass
    bot = Bot(cfg, log, os.path.join(BASE, 'shots'))
    # 托管学习期间静音客户端音频会话（按应用、不动系统音量）；退出时恢复。
    # 音频会话只在视频渲染时才登记，一次性静音盖不住后出现的新会话 =>
    # 后台线程每 5s 重新静音（SetMute 幂等），覆盖播放开始/切节新会话。
    mute_on = bool(cfg.get('player', {}).get('mute_video', True))
    stop = None
    th = None
    if mute_on:
        from cpoc import audio
        import threading
        stop = threading.Event()

        def _mute_loop():
            logged = False
            while not stop.is_set():
                n = audio.set_client_mute(True)
                if n and not logged:
                    logged = True
                    log.info('已静音客户端音频会话 %d 个（视频音频正在渲染）。', n)
                stop.wait(5.0)

        th = threading.Thread(target=_mute_loop, daemon=True)
        th.start()
        log.info('客户端音频会话静音线程已启动（每 5s 复静音新会话）。')
    try:
        bot.run()
        return 0
    except KeyboardInterrupt:
        log.warn('收到 Ctrl+C，停止运行（不触发监督环重启）。')
        return 130
    except Exception as e:
        import traceback
        log.error('运行异常: %r\n%s', e, traceback.format_exc())
        return 1
    except BaseException as e:
        # KeyboardInterrupt / SystemExit 等非 Exception 也写日志文件：
        # 否则 traceback 只进控制台窗口，日志里出现"无 Traceback 静默退出"（2026-12-21 实测）。
        import traceback
        log.error('运行中断(非Exception): %r\n%s', e, traceback.format_exc())
        return 1
    finally:
        if mute_on:
            from cpoc import audio
            if stop is not None:
                stop.set()
            if th is not None:
                th.join(timeout=2)
            log.info('退出清理: 恢复客户端音频会话 %d 个。',
                     audio.set_client_mute(False))


def cmd_run_supervised(cfg, max_restarts=30, wait=10):
    """run 监督环：异常退出后自动重启（最多 max_restarts 次，间隔 wait 秒）。
    统一放在 Python 侧，run.bat 与打包 exe 行为一致；正常退出或 Ctrl+C 不重启。"""
    attempts = 0
    while True:
        attempts += 1
        log = Log(os.path.join(BASE, 'logs', 'run_%s.log'
                               % time.strftime('%Y%m%d_%H%M%S')))
        rc = cmd_run(cfg, log)
        if rc == 0 or rc == 130:
            return rc
        if attempts >= max_restarts:
            log.error('已达到最大重启次数 %d，监督环停止。', max_restarts)
            return rc
        log.info('run 异常退出，%ds 后自动重启（%d/%d）...', wait, attempts, max_restarts)
        time.sleep(wait)


def cmd_unlock(cfg, log):
    """调试：检测当前播放页 4 小时解锁弹窗并执行拖拽解锁，存解锁后截图。"""
    hwnd = get_hwnd(cfg, log)
    if not hwnd:
        return 1
    bot = Bot(cfg, log, os.path.join(BASE, 'shots'))
    bot.boot()
    items = bot.capture_items()
    log.info('检测到解锁弹窗: %s', bot._popup_present(items))
    ok_items = bot._unlock_slider(items)
    log.info('解锁后弹窗仍在: %s', bot._popup_present(ok_items))
    p = bot.shot('unlock_after')
    log.info('解锁后截图: %s', p)
    return 0


def cmd_mute(cfg, log, mute=True):
    """调试：系统级按应用静音/恢复客户端音频会话（pycaw），并回读状态。"""
    from cpoc import audio
    n = audio.set_client_mute(mute)
    vals = audio.get_client_mute()
    log.info('set_client_mute(%s): 操作会话数=%d 回读=%s', mute, n, vals)
    if n < 0:
        log.warn('pycaw 不可用（请先 pip install pycaw）。')
        return 1
    return 0


def cmd_zone(cfg, log):
    """调试：对当前专区页整页滚动扫描，打印全部进度值、学习按钮与完成判定。"""
    log = Log(os.path.join(BASE, 'logs', 'zone_%s.log' % time.strftime('%Y%m%d_%H%M%S')))
    bot = Bot(cfg, log, os.path.join(BASE, 'shots'))
    bot.boot()
    items = bot.capture_items()
    log.info('当前页 OCR 条目: %d 条', len(items))
    allp, left = bot._zone_scan()
    log.info('整页进度值: %s', allp)
    log.info('最低进度: %s；剩余学习按钮: %d 个', min(allp) if allp else None, len(left))
    for it in left[:20]:
        log.info('  学习按钮 @ (%d,%d)', it.cx, it.cy)
    log.info('判定全部小节完成 = %s',
             bool(allp) and all(p >= 99 for p in allp) and not left)
    return 0


def cmd_tabx(cfg, log):
    """调试：标签栏叉号模板匹配（悬停标签后匹配并裁图存盘）。"""
    log = Log(os.path.join(BASE, 'logs', 'tabx_%s.log' % time.strftime('%Y%m%d_%H%M%S')))
    bot = Bot(cfg, log, os.path.join(BASE, 'shots'))
    bot.boot()
    items = bot.capture_items()
    tabs = bot._tabs_items(items)
    for it in sorted(tabs, key=lambda t: t.cx):
        log.info('tabx: 标签栏 item (%d,%d) %r', it.cx, it.cy, it.text)
    name = sys.argv[2] if len(sys.argv) > 2 else '网院课程专区'
    hits = vision.find_text(tabs, name, exact=False)
    if not hits:
        log.error('tabx: 标签栏未找到 %r', name)
        return 1
    bot._tab_x_debug(min(hits, key=lambda t: t.cx))
    return 0


def cmd_selftest_ops(cfg, log):
    """能力探测：最小化/恢复链路（含兜底），结束后恢复原状态。"""
    from cpoc.bot import taskbar_restore
    hwnd = get_hwnd(cfg, log)
    if not hwnd:
        return 1
    was_min = win.is_minimized(hwnd)
    log.info('初始状态: 最小化=%s 最大化=%s', was_min, win.is_maximized(hwnd))
    if not was_min:
        log.info('最小化(带验证)=%s', win.minimize_verified(hwnd, log))
        time.sleep(2.0)
    ok = win.restore_verified(hwnd, log)
    log.info('恢复(ShowWindow/PostMessage)=%s', ok)
    if not ok:
        log.info('恢复(任务栏兜底)=%s', taskbar_restore(hwnd, log, cfg))
    if was_min and not win.is_minimized(hwnd):
        win.minimize(hwnd)
        log.info('已按初始状态保持最小化')
    return 0


def main():
    try:
        cfg = load_cfg()
    except config.ConfigError as e:
        Log().error('%s\n请检查 config.json（删除该文件可恢复默认配置）。', e)
        return 2
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'run'
    if cmd == 'run':
        if len(sys.argv) > 2:
            # 命令行指定培训班名（覆盖 config study.target_class）
            cfg.setdefault('study', {})['target_class'] = sys.argv[2]
        return cmd_run_supervised(cfg)
    log = Log()
    if cmd == 'selftest':
        if len(sys.argv) > 2 and sys.argv[2] == 'ops':
            return cmd_selftest_ops(cfg, log)
        return cmd_selftest(cfg, log)
    if cmd == 'shot':
        return cmd_shot(cfg, log, sys.argv[2] if len(sys.argv) > 2 else 'shot')
    if cmd == 'ocr':
        return cmd_ocr(cfg, log)
    if cmd == 'probe':
        xs = [int(a) for a in sys.argv[2:4]]
        return cmd_probe(cfg, log, *(xs + [None] * (2 - len(xs))))
    if cmd == 'zone':
        return cmd_zone(cfg, log)
    if cmd == 'unlock':
        return cmd_unlock(cfg, log)
    if cmd == 'mute':
        return cmd_mute(cfg, log, True)
    if cmd == 'unmute':
        return cmd_mute(cfg, log, False)
    if cmd == 'tabx':
        return cmd_tabx(cfg, log)
    log.error('未知命令: %s', cmd)
    return 2


if __name__ == '__main__':
    sys.exit(main())
