# -*- coding: utf-8 -*-
"""中邮网院自学习状态机。

流程（对应需求步骤）：
 1-2  首页点击“中邮网院” -> 邮储银行分院
  3    个人中心->我的培训->专业培训 悬停点击 -> 培训班列表页
  3.5  培训班列表页按用户输入的名字选培训班 -> 课程列表(xxzx.jsp)
  4    课程行“学习” -> 网院课程专区
  5-6  课程列表逐页找未完成课程（“已完成”行跳过；时间列不可靠不用）
 7-8  课程行“学习” -> 网院课程专区 -> 第一处“学习” -> 课程播放页
 9    读取学习进度与章节时长，最小化客户端等待，周期性恢复检查
 10   章节学完：关播放页与旧专区标签、重新进入专区（新标签加载取最新进度）继续下一节；专区学完关专区回学习中心
  整个培训班课程学完后流程结束。
"""
import os
import re
import time
import json

import numpy as np

from . import win, vision, paths

TAB_HOME = '中邮网院'
TAB_BRANCH = '邮储银行分院'
TAB_TRAIN = '专业培训'
TAB_CENTER = '学习中心'
TAB_ZONE = '网院课程专区'
TAB_PLAYER = '中邮网院课程播放'


class BotError(Exception):
    pass


def pct_values(text):
    """解析文本中的百分比值，过滤 OCR 越界脏数据（实测 2026-12-21 出现过
    21284163.0% 这类值：越界即视为无效读数，避免脏值触发误判完成/误跳过）。"""
    out = []
    for m in re.finditer(r'(?<![-\d.])(\d+(?:\.\d+)?)\s*%', text):
        v = float(m.group(1))
        if 0.0 <= v <= 100.0:
            out.append(v)
    return out


def taskbar_restore(hwnd, log, cfg):
    """兜底：OCR 任务栏，点击客户端按钮恢复窗口。返回是否成功。"""
    try:
        sw = win.user32.GetSystemMetrics(0)
        sh = win.user32.GetSystemMetrics(1)
        data, stride = win.capture_region(0, sh - 100, sw, 100)
        items = vision.ocr((data, stride, sw, 100),
                           backend=cfg.get('ocr', {}).get('backend', 'auto'))
        cand = [it for it in items
                if any(k in it.text for k in ('中邮', '学习客户端', '网院', '课程'))]
        if cand:
            c = cand[0]
            log.info('任务栏兜底恢复：点击 (%d,%d) %r', c.cx, sh - 100 + c.cy, c.text)
            win.mouse_click(c.cx, sh - 100 + c.cy)
            time.sleep(1.5)
            return not win.is_minimized(hwnd)
    except Exception as e:
        log.warn('任务栏兜底恢复失败: %r', e)
    return False


class Bot:
    def __init__(self, cfg, log, shots_dir):
        self.cfg = cfg
        self.log = log
        self.shots = shots_dir
        self.hwnd = None
        self._frame = None         # 最近一次完整截屏 (data, stride, w, h, ox, oy)，供像素分析复用
        self._shot_i = 0
        self._done_courses = set()   # 已完成课程名，跳过防止死循环
        self._done_cache = {}        # 已完成课程持久缓存（班名->{课程名:完成时间}），见 _load_done_cache
        self._pending_course = ''    # 当前正在学习的课程名
        self._zone_complete = False  # 最近一次专区循环是否以课程完成结束
        self._target_class = ''      # 用户指定的培训班名（步骤3.5 选择用）
        self._done_sections = set()   # 本课程内已完成小节名，防止回专区后误入已完成小节
        self._zone_fail = {}          # 课程名 -> 未确认完成次数（仅内存防重试死循环，不写缓存）
        self._last_click_row = ''     # 最近一次点专区“学习”按钮所在行标题（进入即100%且读不到小节名时兜底记录）

    # ---------- 基础 ----------

    def boot(self):
        self.hwnd = win.find_window(self.cfg['window']['title_contains'],
                                    self.cfg['window'].get('class_prefix', 'Qt'))
        if not self.hwnd:
            raise BotError('找不到中邮网院客户端窗口，请先打开客户端并登录。')
        self._load_done_cache()
        if not win.is_elevated():
            self.log.warn('当前进程非管理员权限，窗口控制可能被系统拦截（UIPI）。'
                          '请用 run.bat（自动提权）启动。')
        self.log.info('客户端窗口: hwnd=%s title=%s（标题仅供参考，不用于页面判定）',
                      self.hwnd, win.window_title(self.hwnd))

    def shot(self, tag):
        os.makedirs(self.shots, exist_ok=True)
        self._shot_i += 1
        path = os.path.join(self.shots, '%02d_%s.png' % (self._shot_i, tag))
        try:
            data, stride, w, h, ox, oy = self._cap()
        except Exception as e:
            self.log.warn('截图失败(%s): %r', tag, e)
            return None
        win.save_png(path, w, h, data, stride)
        return path

    def _cap(self):
        """截客户端窗口，返回 (data, stride, w, h, ox, oy)。
        ox/oy 为截屏原点（屏幕绝对坐标），OCR 坐标需加此偏移才是屏幕坐标。"""
        return win.capture_window(self.hwnd)

    @staticmethod
    def _shift(items, dx, dy):
        """把截屏相对坐标平移为屏幕绝对坐标。"""
        if not dx and not dy:
            return items
        for it in items:
            it.x0 += dx; it.x1 += dx; it.y0 += dy; it.y1 += dy
            it.cx += dx; it.cy += dy
            it.box = [[p[0] + dx, p[1] + dy] for p in it.box]
        return items

    def ensure_front(self):
        if win.is_minimized(self.hwnd):
            if not win.restore_verified(self.hwnd, self.log):
                if not self._taskbar_restore():
                    self.log.error('无法恢复客户端窗口，请手动点击客户端后重试。')
                    return False
            else:
                time.sleep(0.4)
        ok = win.ensure_visible_maximized(self.hwnd, maximize=True)
        if not ok:
            # 置前被前台锁拦截（客户端被其他窗口盖住）：点任务栏按钮唤起
            self.log.warn('客户端未能置前，尝试任务栏点击唤起。')
            if taskbar_restore(self.hwnd, self.log, self.cfg):
                time.sleep(0.8)
                ok = (win.foreground_hwnd() == self.hwnd or
                      win.ensure_visible_maximized(self.hwnd))
        if not ok:
            self.log.warn('客户端未能置前，点击操作可能失败。')
        time.sleep(0.4)
        return ok

    def _taskbar_restore(self):
        return taskbar_restore(self.hwnd, self.log, self.cfg)

    # 客户端自带模态弹窗签名：旧播放标签未关掉又重进播放页时弹
    # 「当前课程播放小程序正在运行，重新打开…？」（2026-12-24 实测）。
    # 模态会锁死主窗口：ensure_front 必失败、监督环重启也死在同一处。
    _DLG_BODY_SIGS = ('播放小程序', '重新打开')

    def _dismiss_client_dialog(self):
        """置前失败时检测客户端模态弹窗并点「替换」解除。
        直接截屏（不走 ensure_front：此刻主窗口正被模态锁住）。
        仅在正文签名与「替换」按钮同时命中、且按钮位于正文下方时点击，
        避免误点页面其他位置的普通文字。"""
        try:
            data, stride, w, h, ox, oy = win.capture_window(self.hwnd)
            items = vision.ocr((data, stride, w, h))
        except Exception as e:
            self.log.warn('弹窗检测截屏失败: %r', e)
            return False
        btn = None
        body = None
        for it in items:
            t = it.text.strip()
            if t == '替换':
                btn = it
            if any(s in it.text for s in self._DLG_BODY_SIGS) and \
                    (body is None or it.cy < body.cy):
                body = it
        if btn is None or body is None or btn.cy <= body.cy:
            return False
        self.log.warn('检测到客户端模态弹窗（播放运行中，重进播放页确认），点「替换」解除 @ (%d,%d)。',
                      btn.cx, btn.cy)
        win.mouse_click(btn.cx, btn.cy)
        time.sleep(1.5)
        return True

    def capture_items(self, region=None):
        """置前 -> 截屏 -> OCR。置前失败或黑屏自动重试。"""
        t0 = time.time()
        ok = self.ensure_front()
        if not ok and self._dismiss_client_dialog():
            # 模态弹窗已解除：再试一次置前，仍失败才走截图报错路径
            ok = self.ensure_front()
        if not ok:
            p = self.shot('front_fail')
            self.log.error('客户端无法置前，截屏内容不可信: %s', p)
            self.handle_error('客户端无法置前（被其他窗口遮挡），请手动将客户端置于前台')
            self._frame = None
            return []
        for attempt in range(3):
            data, stride, w, h, ox, oy = win.capture_window(self.hwnd)
            if not win.is_black_frame(data, stride, w, h):
                break
            self.log.warn('检测到黑遮罩，重试截屏 %d', attempt + 1)
            time.sleep(1.5)
        else:
            self.log.error('连续黑屏，跳过本次识别。')
            self._frame = None
            return []
        self._frame = (data, stride, w, h, ox, oy)
        img = (data, stride, w, h)
        items = vision.ocr(img, region=region,
                           backend=self.cfg.get('ocr', {}).get('backend', 'auto'))
        # 过滤标题栏文字（形如“X-中邮网院学习客户端”）：它不是页面内容，
        # 且会残留过期页面名，混入点击/悬停目标会造成误点。
        items = [it for it in items if '学习客户端' not in it.text]
        out = self._shift(items, ox, oy)
        # 耗时可见性：单次「置前+截屏+OCR」超过 15s 记一条 WARN，
        # 便于把「卡几分钟无反应」定位到具体环节（2026-12-24 排障需求）
        dt = time.time() - t0
        if dt > 15:
            self.log.warn('单次置前+截屏+OCR 耗时 %.0fs，本轮识别偏慢。', dt)
        return out

    # ---------- 交互 ----------

    def click_item(self, it, dy=0):
        if win.foreground_hwnd() != self.hwnd:
            self.ensure_front()
        self.log.info('点击 %r @ (%d,%d)', it.text, it.cx, it.cy + dy)
        win.mouse_click(it.cx, it.cy + dy)

    def click_text(self, items, query, exact=False, index=0):
        hits = vision.find_text(items, query, exact=exact)
        if not hits:
            return False
        hits.sort(key=lambda t: (t.cy, t.cx))
        self.click_item(hits[min(index, len(hits) - 1)])
        return True

    def hover_text(self, items, query, exact=False):
        hits = vision.find_text(items, query, exact=exact)
        if not hits:
            return False
        hits.sort(key=lambda t: (t.cy, t.cx))
        self.log.info('悬停 %r @ (%d,%d)', query, hits[0].cx, hits[0].cy)
        win.mouse_move(hits[0].cx, hits[0].cy)
        return True

    def _tab_band(self):
        """标签栏 OCR 区域（窗口相对坐标），宽度随实际窗口宽自适应。"""
        r = win.get_window_rect(self.hwnd)
        return (0, 40, max(1, r.width), min(140, max(60, r.height)))

    def wait_signature(self, sigs, timeout=20, interval=1.5):
        """轮询直到截图中出现任一签名文本/标签页。返回 items。"""
        # 纯标签签名（tab:）只需标签栏区域，区域 OCR 快一个量级
        band = self._tab_band() if sigs and all(
            s.startswith('tab:') for s in sigs) else None
        t0 = time.time()
        while time.time() - t0 < timeout:
            items = self.capture_items(region=band)
            self._last_items = items
            if self._match_sigs(items, sigs):
                return items
            time.sleep(interval)
        p = self.shot('fail_sig')
        self.log.error('等待页面签名 %s 超时，截图: %s', sigs, p)
        return None

    def _match_sigs(self, items, sigs):
        text = ' '.join(it.text for it in items)
        tabs = self._tabs(items)
        # 注意：窗口标题会残留过期页面名（实测），一律不得用于页面判定。
        # 页面判定只用两个可靠来源：顶部标签栏 OCR（tab: 签名）与页面内容 OCR。
        for s in sigs:
            if s.startswith('tab:'):
                if s[4:] in tabs:
                    return True
            elif s in text:
                return True
        return False

    def _tabs(self, items):
        """从窗口顶部条识别已打开的标签页。
        排除标题栏文字（形如“X-中邮网院学习客户端”）：标题会残留过期页面名，
        不得作为标签或页面依据。"""
        top = self._tabs_items(items)
        known = [TAB_HOME, TAB_BRANCH, TAB_TRAIN, TAB_CENTER, TAB_ZONE, TAB_PLAYER]
        return [name for name in known if vision.find_text(top, name)]

    def back_to_course_list(self):
        """回课程列表（学习中心）：优先“学习中心”标签，退而“专业培训”标签；
        都未命中时由 _ensure_target_class 自愈重选。"""
        if not self.switch_tab(TAB_CENTER):
            self.switch_tab(TAB_TRAIN)

    def _reenter_zone_fresh(self):
        """关闭旧专区标签，回课程列表重点目标课程行内“学习”重新进入专区。
        实测本客户端网页视图不接受外部 F5（按键送不到页面焦点），旧专区标签
        不会自动更新学习进度；新标签页加载必然取到服务器最新数据。
        顺带关掉旧专区标签，避免反复进出遗留无用标签（用户要求）。"""
        self.close_tab(TAB_ZONE)
        self.back_to_course_list()
        time.sleep(1.0)
        target = None
        for _ in range(3):
            items = self.capture_items()
            if self._on_course_list(items):
                target = self._find_course_row(items, self._pending_course)
                if target:
                    break
            time.sleep(1.5)
        if not target:
            self.log.warn('课程列表未定位到目标课程行（《%s》）。', self._pending_course)
            return False
        name, btn = target
        self.log.info('重新进入专区：点击课程《%s》行内学习。', name)
        self.click_item(btn)
        if self.wait_signature(['tab:%s' % TAB_ZONE], timeout=30) is None:
            self.log.warn('点击行内学习后未出现专区标签。')
            return False
        # 新标签可能仍在渲染：等内容出现（进度值或学习按钮）再返回
        for _ in range(6):
            its = self.capture_items()
            if (any(it.text.strip() == '学习' for it in its)
                    or any(re.search(r'\d+(?:\.\d+)?\s*%', it.text) for it in its)):
                return True
            time.sleep(0.8)
        return True  # 超时也继续：_click_first_unfinished 自带逐屏重试

    def _find_course_row(self, items, name):
        """课程列表页定位目标课程行，返回 (课程名, 学习按钮)；找不到返回 None。
        课程名会被 OCR 换行拆段：忽略空白做双向子串匹配。
        名称未命中时兜底取第一个“未完成且有学习按钮”的行。"""
        table = vision.Table(items, ['学习是否完成', '学习时长', '课程时长'])
        rows = table.rows if table.headers else []
        want = re.sub(r'\s+', '', name or '')
        fallback = None
        for _y, row in rows:
            texts = ' '.join(it.text for it in row)
            if '。' in texts:
                continue  # 页脚说明文字不是课程行
            btns = [it for it in row if it.text.strip() == '学习']
            if not btns:
                continue
            row_n = re.sub(r'\s+', '', texts)
            if want and (want in row_n or row_n in want):
                return (max((it.text for it in row), key=len, default=''), btns[0])
            if fallback is None:
                sv = table.col_values(row, '学习时长')
                cv = table.col_values(row, '课程时长')
                done = ('已完成' in texts and '未完成' not in texts) or \
                    (sv and cv and sv[0] >= cv[0])
                if not done and not any(dn and re.sub(r'\s+', '', dn) in row_n
                                        for dn in self._done_courses):
                    fallback = (max((it.text for it in row), key=len, default=''),
                                btns[0])
        return fallback

    _TAB_X_TPL = None

    def _tab_x_template(self):
        """叉号关闭按钮模板（灰度 numpy）。"""
        if Bot._TAB_X_TPL is None:
            from PIL import Image
            p = os.path.join(paths.res_dir(), 'cpoc', 'assets', 'tab_x.png')
            Bot._TAB_X_TPL = np.asarray(
                Image.open(p).convert('L'), dtype=np.float64)
        return Bot._TAB_X_TPL

    def _find_tab_x(self, arr, label, origin, thr=600):
        """在标签右侧区域模板匹配叉号 glyphs，返回屏幕坐标或 None。
        arr 为灰度数组（窗口文件坐标）；label 为标签栏 item（屏幕坐标）；
        origin 为本次截屏原点 (ox, oy)，由调用方传入避免重复截屏。
        粗搜步长 4 + 粗优邻域 ±4 精修：1080p 的叉号仅 12x12、笔画约 2px，
        MSE 对齐曲线极尖（偏 1px 即 646 > 阈值 600），只靠粗搜步长必失配
        （2026-12-24 实测：4K 提取的 32x32 模板在 1080p 全 None；换 14x14
        模板后精修前仍全 None，精修后精确位 MSE=0）。"""
        t = self._tab_x_template()
        th, tw = t.shape
        ox, oy = origin
        lx, ly = int(label.cx - ox), int(label.cy - oy)

        def mse(y, x):
            return float(np.mean((arr[y:y + th, x:x + tw] - t) ** 2))

        best = None
        bs = 1e18
        for y in range(max(0, ly - 25), min(arr.shape[0] - th, ly + 25), 4):
            for x in range(max(0, lx + 40), min(arr.shape[1] - tw, lx + 700), 4):
                s = mse(y, x)
                if s < bs:
                    bs = s
                    best = (x, y)
        # 1px 局部精修：覆盖粗搜格点与真实最优的最大 2px 错位
        if best is not None:
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    y = best[1] + dy
                    x = best[0] + dx
                    if 0 <= y and 0 <= x and \
                            y + th <= arr.shape[0] and x + tw <= arr.shape[1]:
                        s = mse(y, x)
                        if s < bs:
                            bs = s
                            best = (x, y)
        if best is None or bs > thr:
            return None
        x, y = best
        self._x_score = bs
        return (ox + x + tw // 2, oy + y + th // 2)

    def _find_tab_x_pixel(self, arr, tab, ox, oy, back=260):
        """像素字形兜底：标签文字右侧带内找与背景中位数偏差明显的字形块
        （叉号）。不依赖模板样式与 OCR 颜色对比——激活标签的叉号常为
        深底白字，模板与 OCR 皆失配（2026-12-24 实测播放标签激活态
        四次重试全失配、标签堆积）。只取紧邻标签文字的第一个连续列段，
        列段合并容差 5 覆盖叉号两斜划间 3-4 列空列，又不跨到相邻标签。"""
        try:
            x0 = int(tab.x1 - ox) + 2
            y0 = int(tab.cy - oy) - 14
            if x0 < 0 or y0 < 0 or y0 + 28 > arr.shape[0]:
                return None
            reg = arr[y0:y0 + 28, x0:x0 + back]
            if reg.size == 0:
                return None
            med = float(np.median(reg))
            mask = np.abs(reg - med) > 45
            colsum = mask.sum(axis=0)
            cols = np.where(colsum >= 5)[0]
            if cols.size == 0:
                return None
            start = int(cols[0])
            end = start
            for c in cols[1:]:
                # 叉号两斜划中间空列 gap 可达 3-4（2026-12-24 实测列投影
                # 108-111/114-117 两段），容差 ≤2 会把叉号截成 width=4 丢弃
                if int(c) - end <= 5:
                    end = int(c)
                else:
                    break
            width = end - start + 1
            if width < 5 or width > 30:
                return None
            rows = np.where(mask[:, start:end + 1].sum(axis=1) >= 2)[0]
            cy = oy + y0 + int(rows.mean()) if rows.size else int(tab.cy)
            return (ox + x0 + (start + end) // 2, cy)
        except Exception:
            return None

    def _tab_x_debug(self, label):
        """调试：悬停标签后匹配叉号，日志打印最佳分数/位置，并裁标签栏图存盘。"""
        win.mouse_move(label.cx, label.cy)
        time.sleep(0.8)
        data, stride, w, h, ox, oy = self._cap()
        arr = vision.rgb_array((data, stride, w, h)).mean(axis=2)
        pos = self._find_tab_x(arr, label, (ox, oy), thr=1e9)
        self.log.info('tabx: 标签屏幕(%d,%d) 最佳匹配 score=%.1f pos=%s',
                      label.cx, label.cy, getattr(self, '_x_score', -1), pos)
        from PIL import Image
        img = Image.fromarray(vision.rgb_array((data, stride, w, h)))
        lx, ly = int(label.cx - ox), int(label.cy - oy)
        box = (max(0, lx - 150), max(0, ly - 70), min(w, lx + 750), min(h, ly + 70))
        p = os.path.join(self.shots, 'tabx_debug.png')
        img.crop(box).save(p)
        self.log.info('tabx: 裁图 %s box=%s', p, box)
        return pos

    def close_tab(self, tab_text, attempts=3):
        """关闭指定标签页：模板匹配标签右侧的叉号并点击（该客户端唯一有效的关标签方式）。
        避免多次进出专区后遗留无用标签。标签不存在时直接返回 True。
        每次点击后立即复核：已关闭则直接返回；未关闭则重新悬停重配叉号，
        同坐标重复点击无效时施加小幅偏移再试（2026-12-24 实测：曾出现同坐标
        连点两次——首次点击未生效或标签栏未重绘，旧逻辑要到循环末尾才复核）。"""
        last_pos = None
        for attempt in range(attempts + 1):
            if attempt:
                # 标签栏关闭动画/重绘缓冲：紧邻关标签后的首次匹配易因
                # 栏体未重绘而失配（2026-12-24 实测专区标签故态）
                time.sleep(1.2)
            self.ensure_front()
            # 标签栏区域 OCR：顶部标签带约占整页 6% 面积，识别快一个量级
            items = self.capture_items(region=self._tab_band())
            hits = vision.find_text(self._tabs_items(items), tab_text, exact=False)
            if not hits:
                self.log.info('标签 %r 已关闭/不存在。', tab_text)
                return True
            tab = min(hits, key=lambda t: t.cx)
            # 悬停标签让叉号显现（多标签时叉号可能悬停才渲染）
            win.mouse_move(tab.cx, tab.cy)
            time.sleep(0.6)
            data, stride, w, h, ox, oy = self._cap()
            arr = vision.rgb_array((data, stride, w, h)).mean(axis=2)
            pos = self._find_tab_x(arr, tab, (ox, oy),
                                   thr=600 if attempt == 0 else 900)
            if pos is None:
                # 模板兜底：非激活标签的叉号样式与模板（激活态提取）可能不一致，
                # 但客户端 OCR 会把标签叉号稳定读成文本 'X'/'×'（2026-12-24
                # 实测：非激活标签叉号 OCR 命中）。限定标签带内、标签右侧区域，
                # 避免误点页面正文的相似字符。
                xr = [it for it in items
                      if it.text.strip() in ('X', 'x', '×')
                      and abs(it.cy - tab.cy) <= 20
                      and tab.cx + 20 < it.cx < tab.cx + 400]
                fb = None
                if not xr:
                    # 粘连字形兜底：OCR 可能把叉号与相邻标签文字连读成一个
                    # item（如 '×学习中心'），取叉号一侧边缘作点击点
                    for it in items:
                        t = it.text.strip()
                        if abs(it.cy - tab.cy) > 20 or len(t) < 2:
                            continue
                        if t[0] in 'Xx×' and t[1:].replace(' ', '')[:4] in tab_text:
                            pos = (it.x0 + 6, it.cy)
                            fb = '粘连字形'
                            break
                        if t[-1] in 'Xx×' and t[:-1].replace(' ', '')[:4] in tab_text:
                            pos = (it.x1 - 6, it.cy)
                            fb = '粘连字形'
                            break
                    if pos is None:
                        # 像素字形兜底：激活态叉号深底白字，模板/OCR 皆失配
                        px = self._find_tab_x_pixel(arr, tab, ox, oy)
                        if px is not None:
                            pos = px
                            fb = '像素字形'

                if xr:
                    pos = (min(xr, key=lambda t: t.cx).cx,
                           min(xr, key=lambda t: t.cx).cy)
                    fb = 'OCR'
                if fb:
                    self.log.info('叉号模板未命中，%s兜底定位 %r 叉号 @ (%d,%d)。',
                                  fb, tab_text, pos[0], pos[1])
                elif attempt < attempts:
                    self.log.warn('未识别到标签 %r 的叉号，重试（%d/%d）...',
                                  tab_text, attempt + 1, attempts)
                    continue
                else:
                    self.log.warn('未识别到标签 %r 的叉号。', tab_text)
                    return False
            if last_pos is not None and pos == last_pos:
                # 与上次点击同坐标且标签仍在：叉号区域小，模板居中误差可能落空，
                # 小幅偏移重试（仅重复失败时偏移，不影响正常首次点击路径）
                pos = (pos[0] + 4, pos[1] + (2 if attempt % 2 else -2))
                self.log.info('叉号坐标与上次点击相同，偏移至 (%d,%d) 重试。', pos[0], pos[1])
            last_pos = pos
            self.log.info('点击标签 %r 的叉号 @ (%d,%d) score=%.0f。',
                          tab_text, pos[0], pos[1], getattr(self, '_x_score', -1))
            win.mouse_click(pos[0], pos[1])
            time.sleep(1.2)
            # 点击后立即复核：已关闭直接返回，不再空耗一轮重试
            if not self._tab_present(tab_text):
                self.log.info('叉号已关闭标签 %r。', tab_text)
                return True
        if self._tab_present(tab_text):
            self.log.warn('点击叉号后标签 %r 仍未关闭。', tab_text)
            return False
        self.log.info('叉号已关闭标签 %r。', tab_text)
        return True

    def _tab_present(self, tab_text):
        items = self.capture_items(region=self._tab_band())
        return bool(vision.find_text(self._tabs_items(items), tab_text, exact=False))

    def switch_tab(self, tab_text):
        """点击标签栏指定标签切换页面。
        客户端（Qt 内嵌浏览器）不一定绑定 Ctrl+W 关标签，点标签更可靠。"""
        self.ensure_front()
        items = self.capture_items(region=self._tab_band())
        hits = vision.find_text(self._tabs_items(items), tab_text, exact=False)
        if hits:
            self.click_item(hits[0])
            time.sleep(1.5)
            return True
        self.log.warn('标签栏未找到 %r，切换失败。', tab_text)
        return False

    def refresh(self):
        """旧标签页“刷新”占位：实测本客户端网页视图不接受外部 F5（按键送不到
        页面焦点，见 README 第七节实测结论），不再发键，仅置前等待。需要最新
        数据的页面一律用“关旧标签重进”（_reenter_zone_fresh / study_classes 新点标签）。"""
        self.ensure_front()
        time.sleep(1.0)

    def handle_error(self, msg):
        p = self.shot('error')
        self.log.error('%s  截图: %s', msg, p)
        if self.cfg.get('pause_on_error', True):
            try:
                input('按回车继续 / Ctrl+C 退出... ')
            except (EOFError, KeyboardInterrupt):
                pass
        else:
            raise BotError(msg)

    # ---------- 阶段 ----------

    def run(self):
        self.boot()
        self._resolve_target_class()
        # 已在培训班列表页则直接选择（支持从专业培训页开始调试/运行）
        if self.wait_signature(['培训班名称'], timeout=5) is not None:
            self.log.info('已在培训班列表页，跳过步骤1-3。')
        else:
            self.step_to_branch()
            self.step_to_train_page()
        self._choose_training_class()
        self.study_classes()
        self.log.info('===== 全部流程结束 =====')

    def _resolve_target_class(self):
        """目标培训班：config study.target_class 或命令行参数；为空则留到列表页交互选择。"""
        name = (self.cfg.get('study', {}).get('target_class') or '').strip()
        self._target_class = name
        if name:
            self.log.info('配置指定目标培训班: %r', name)
        else:
            self.log.info('未指定培训班：将在培训班列表页列出供选择（也可用命令行参数指定）')

    def step_to_branch(self):
        self.log.info('--- 步骤1-2: 进入邮储银行分院页 ---')
        # 已在分院页（导航含“分院首页”）则直接使用，不再绕首页
        items = self.wait_signature(['分院首页'], timeout=5)
        if items is not None:
            self.log.info('已在邮储银行分院页')
            return
        items = self.wait_signature(['常用功能', '培训分院'], timeout=8)
        if items is None:
            # 可能不在首页：点击标签栏“中邮网院”标签回首页（视觉来源，不用标题）
            items = self.capture_items()
            hits = vision.find_text(self._tabs_items(items), TAB_HOME, exact=True)
            if hits:
                self.log.info('不在首页，点击标签栏 %r 返回首页。', TAB_HOME)
                for attempt in range(3):
                    self.ensure_front()
                    self.click_item(hits[0])
                    time.sleep(2)
                    items = self.wait_signature(['常用功能', '培训分院'], timeout=10)
                    if items is not None:
                        break
                    self.log.warn('点击 %r 未回首页，刷新重试（%d/3）。', TAB_HOME, attempt + 1)
                    self.refresh()
                    time.sleep(2)
        if items is None:
            self.handle_error('首页未就绪')
            return
        hits = vision.find_text(items, TAB_HOME, exact=True)
        # 排除顶部标签栏的候选（cy≈92），优先页面图标（图标文字 cy≈316）：
        # 阈值 0.12 倍窗高（≈262）介于两者之间
        body = [h for h in hits if h.cy > win.get_window_rect(self.hwnd).height * 0.12]
        for cand in body or hits:
            # 先点文字本身；不跳转则点文字上方的图标区域（常见网格布局：图在上、字在下）
            for dy in (0, -70):
                self.click_item(cand, dy=dy)
                time.sleep(2)
                # 分院页判定只用页面内容签名（导航含“个人中心/分院首页”）；
                # 标签栏签名会误报：首页标签栏也有“邮储银行分院”标签
                items2 = self.wait_signature(['个人中心', '分院首页'], timeout=15)
                if items2 is not None:
                    self.log.info('已进入邮储银行分院页')
                    return
            self.log.warn('点击 %r 未跳转，尝试下一个候选', cand.text)
        # 兜底1：首页正文“培训分院”入口（首页签名含该文字，说明正文存在此链接）
        items = self.capture_items()
        r = win.get_window_rect(self.hwnd)
        hits = [h for h in vision.find_text(items, '培训分院')
                if h.cy > r.height * 0.12]
        for cand in hits:
            self.click_item(cand)
            time.sleep(2)
            if self.wait_signature(['个人中心', '分院首页'], timeout=15) is not None:
                self.log.info('已通过首页“培训分院”入口进入分院页。')
                return
            self.log.warn('点击首页 %r 未跳转，尝试下一个候选', cand.text)
        # 兜底：标签栏“邮储银行分院”标签（该标签已打开时直接切过去）
        items = self.capture_items()
        hits = vision.find_text(self._tabs_items(items), TAB_BRANCH, exact=True)
        if hits:
            self.log.info('图标路径未成功，点击标签栏 %r。', TAB_BRANCH)
            self.click_item(hits[0])
            time.sleep(2)
            if self.wait_signature(['个人中心', '分院首页'], timeout=15) is not None:
                self.log.info('已进入邮储银行分院页')
                return
        self.handle_error('无法进入邮储银行分院页')

    def step_to_train_page(self):
        self.log.info('--- 步骤3: 个人中心->我的培训->专业培训 ---')
        hover_wait = self.cfg['timing'].get('hover_wait', 0.8)
        for attempt in range(4):
            # 先把鼠标移开重置悬停状态：下拉框偶尔不展开（鼠标已在原位不触发 enter）
            self._unhover_wiggle()
            items = self.capture_items()
            self.hover_text(items, '个人中心', exact=True)
            time.sleep(hover_wait)
            # 等待“我的培训”子菜单展开（精确匹配，重试截屏）
            got = False
            for _ in range(4):
                items = self.capture_items()
                if self.hover_text(items, '我的培训', exact=True):
                    got = True
                    break
                if _ == 1:
                    # 下拉框没展开：移走鼠标再移回来重新悬停
                    self.log.warn('下拉框未展开，移开鼠标重悬停“个人中心”。')
                    self._unhover_wiggle()
                    self.hover_text(self.capture_items(), '个人中心', exact=True)
                    time.sleep(hover_wait)
                time.sleep(1.0)
            if not got:
                self.log.warn('子菜单“我的培训”未展开，重试悬停链（%d）', attempt + 1)
                continue
            time.sleep(hover_wait)
            # “专业培训”只精确匹配，避免误点“专业培训报名”等相似文字
            hits = []
            for _ in range(4):
                items = self.capture_items()
                hits = vision.find_text(items, '专业培训', exact=True)
                if hits:
                    break
                time.sleep(1.0)
            if not hits:
                self.log.warn('未找到精确“专业培训”菜单项，重试悬停链（%d）', attempt + 1)
                continue
            hits.sort(key=lambda t: (t.cy, t.cx))
            self.click_item(hits[0])
            if self.wait_signature(['tab:%s' % TAB_TRAIN, '学习'], timeout=20) is not None:
                return
            self.log.warn('点击“专业培训”未进入页面，重试悬停链（%d）', attempt + 1)
        self.handle_error('未进入专业培训页')

    def _unhover_wiggle(self):
        """鼠标移到窗口中部空白处，重置菜单悬停状态。"""
        r = win.get_window_rect(self.hwnd)
        win.mouse_move(r.left + r.width // 2, r.top + int(r.height * 0.6))
        time.sleep(0.3)

    # ---------- 已完成课程持久缓存 ----------

    def _cache_path(self):
        """缓存文件路径：项目根目录 done_courses.json（与 select.txt 同目录）。"""
        return os.path.join(os.path.dirname(self.shots), 'done_courses.json')

    def _load_done_cache(self):
        """加载本地已完成课程缓存（班名->{课程名:完成时间}）。
        学习中心列状态与服务器进度可能长期不一致（列显示未完成、专区实测全 100%），
        每次运行都点进专区复核一遍要多花数分钟；此类课程记入本地缓存，
        后续运行直接跳过。删除 done_courses.json 可强制全部重新验证。"""
        self._done_cache = {}
        p = self._cache_path()
        if not os.path.exists(p):
            return
        try:
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                self._done_cache = {str(k): (v if isinstance(v, dict) else {})
                                    for k, v in data.items()}
            self.log.info('已加载已完成课程缓存：%d 个班、共 %d 门课。',
                          len(self._done_cache),
                          sum(len(v) for v in self._done_cache.values()))
        except Exception as e:
            self.log.warn('读取已完成课程缓存失败（忽略）：%r', e)
            self._done_cache = {}

    def _cache_mark_done(self, class_name, course_name):
        """把课程记入本地缓存并立即写盘（进程中断/控制台被关也不丢）。"""
        if not class_name or not course_name:
            return
        try:
            entry = self._done_cache.setdefault(class_name, {})
            if course_name in entry:
                return
            entry[course_name] = time.strftime('%Y-%m-%d %H:%M:%S')
            tmp = self._cache_path() + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self._done_cache, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._cache_path())
            self.log.info('课程缓存已记录：%r / %r（done_courses.json）。',
                          class_name, course_name)
        except Exception as e:
            self.log.warn('写入已完成课程缓存失败（忽略）：%r', e)

    def _cache_is_done(self, texts):
        """当前行文本是否命中本地缓存中当前培训班的已完成课程
        （子串匹配，与 _done_courses 的行判定同语义）。"""
        cls = (self._target_class or '').strip()
        if not cls:
            return False
        for course in self._done_cache.get(cls, {}):
            if course and course in texts:
                return True
        return False

    def study_classes(self):
        """学习中心主循环：逐课程探测专区进度（学习中心时间列不可靠），学未完成的。"""
        for _round in range(60):  # 轮次上限兜底，防死循环
            items = self.capture_items()
            if not self._ensure_target_class(items):
                return
            # 逐行探测：取第一个未标完成且未跳过的课程
            target = self._scan_row_target(items)
            if target is None:
                # 关标签后页面可能尚未渲染完：补截一次再扫
                time.sleep(2.5)
                items = self.capture_items()
                target = self._scan_row_target(items)
            if target is None:
                self.log.info('本页无可学课程，翻页。')
                # 必须用最新截屏找分页条：_last_items 是课程列表渲染完成前的早期
                # 截图（不含分页条），拿它翻页会把“有下一页”误判成“没有下一页”
                # （2026-12-21 实测 bug）。
                fp = self._page_fingerprint(items)
                if not self._click_page_next(items):
                    self.log.info('没有下一页，本培训班完成。')
                    break
                # 翻页后新页表格渲染需数秒（实测约 5-7s）：等指纹变化再判定，
                # 等满窗口仍不变才认为“下一页”禁用（已到最后一页），避免把
                # 加载慢误判成末页而漏学后续页课程。
                fp2 = ''
                for _ in range(3):
                    time.sleep(3.0)
                    fp2 = self._page_fingerprint(self.capture_items())
                    if fp2 != fp:
                        break
                if fp and fp2 == fp:
                    self.log.warn('点击下一页后页面内容未变化，视为已到最后一页。')
                    break
                continue
            name, btn = target
            self._pending_course = name
            self.log.info('课程《%s》：点击行内学习，探测专区进度。', name)
            self.click_item(btn)
            items = self.wait_signature(['tab:%s' % TAB_ZONE], timeout=20)
            if items is None:
                self.handle_error('点击学习后未进入专区')
                return
            # 新标签页可能尚未渲染完：等进度文字出现再读，避免读到空页误判
            for _ in range(6):
                if self._read_progress(items) is not None:
                    break
                time.sleep(1.5)
                items = self.capture_items()
            # 完成判定必须整页滚动扫描：所有小节进度均 100% 且无剩余学习按钮才算完成
            allp, left = self._zone_scan()
            self.log.info('专区整页扫描: %d 个进度值（最低 %s），剩余学习按钮 %d 个。',
                          len(allp), min(allp) if allp else None, len(left))
            # 判定只看进度值：未完成小节会显示 0%；100% 行可能仍带学习/复习按钮，
            # 故不能用"无学习按钮"作完成条件。
            if allp and all(p >= 99 for p in allp):
                self.log.info('课程《%s》所有小节均 100%%，已完成，跳过。', name)
                self._done_courses.add(name)
                self._cache_mark_done(self._target_class, name)
                self.close_tab(TAB_ZONE)
                self.back_to_course_list()
                time.sleep(1.5)
                self.refresh()  # 学习中心刷新完成状态，避免重复点已完成课程
                if self.wait_signature(['学习是否完成', '学习时长'], timeout=20) is None:
                    self.log.warn('跳过课程后未回到学习中心签名，继续以当前截图处理。')
                continue
            completed = self.study_zone(self.capture_items())
            if completed and name:
                self._done_courses.add(name)
                self._zone_fail.pop(name, None)
                self.log.info('课程《%s》学习完成，加入跳过集合。', name)
                self._cache_mark_done(self._target_class, name)
            elif name:
                # 未确认完成不写持久缓存；仅内存内限制重试次数，防止反复进出同一门课
                n = self._zone_fail.get(name, 0) + 1
                self._zone_fail[name] = n
                if n >= 3:
                    self.log.warn('课程《%s》连续 %d 次未确认完成，本轮跳过（不写完成缓存）。',
                                  name, n)
                    self._done_courses.add(name)
        else:
            self.log.warn('学习主循环达到轮次上限（60），退出以防死循环。')

    def _scan_row_target(self, items):
        """扫描学习中心表格，返回第一个可学课程 (名称, 学习按钮)；无则 None。
        完成判定（用户规则，无需点进专区验证）：
        - “学习是否完成”列显示“已完成”；或
        - “学习时长(分钟)” >= “课程时长(分钟)”（实测已完成课程两列相等，
          未完成的学满不可能追平课程时长；用户原话为“大于”，取 >= 覆盖相等情形）。
        （“未完成”含“已完成”子串，需排除。）"""
        table = vision.Table(items, ['学习是否完成', '学习时长', '课程时长', '课程学习'])
        if not table.headers:
            self.log.warn('课程列表表头未识别到，行扫描跳过。')
            return None
        act_x0 = table.cols['课程学习'][0] if '课程学习' in table.cols else None
        for _y, row in (table.rows if table.headers else []):
            texts = ' '.join(it.text for it in row)
            if '。' in texts or '上一页' in texts or '下一页' in texts or '跳转到' in texts:
                continue  # 页脚说明文字与分页条不是课程行
            sv = table.col_values(row, '学习时长')
            cv = table.col_values(row, '课程时长')
            done = '已完成' in texts and '未完成' not in texts
            self.log.info('行判定: 已完成=%s 学习时长=%s 课程时长=%s | %s',
                          done, sv[:2], cv[:2], texts[:60])
            if done:
                continue
            if sv and cv and sv[0] >= cv[0]:
                self.log.info('学习时长 %s >= 课程时长 %s，视为已完成，跳过。', sv[0], cv[0])
                continue
            name = max((it.text for it in row), key=len, default='')
            if name and any(dn and dn in texts for dn in self._done_courses):
                continue
            if self._cache_is_done(texts):
                self.log.info('课程《%s》已在本地完成缓存（此前专区验证全 100%%），跳过。', name)
                continue
            # 行内学习链接是独立短文本“学习”；页脚整句含“学习”子串不算。
            # 实测同一「学习」按钮 OCR 偶发误读为单字「区」（框宽与「学习」一致，
            # 位于「课程学习」操作列），按列位置兜底，避免未完成行被跳过漏学。
            btns = [it for it in row if it.text.strip() == '学习']
            if not btns:
                x_lo = act_x0 if act_x0 is not None else max(it.cx for it in row) - 40
                btns = [it for it in row
                        if it.text.strip() == '区' and it.cx >= x_lo]
            if btns:
                return (name, btns[0])
        return None

    def _on_course_list(self, items):
        """课程列表页（xxzx.jsp）判定：“课程列表”标题 + 表头特征。
        培训班列表页不含“课程列表”，据此区分两级页面。
        表头特征放宽为「学习是否」或「学习时长+课程时长」任一组合：1080p 下
        “学习是否完成”表头单元格偶发 OCR 漏读（2026-12-24 实测第 2 页漏读，
        致 _on_course_list 误判不在课程列表、翻页后触发死循环自愈）。"""
        if not vision.find_text(items, '课程列表'):
            return False
        if vision.find_text(items, '学习是否'):
            return True
        return bool(vision.find_text(items, '学习时长')) and \
            bool(vision.find_text(items, '课程时长'))

    def _select_training_class(self, items, name):
        """培训班列表页：定位培训班行并点击其行按钮。
        班级名在表格单元格里会换行，OCR 拆成多段（如“中邮网院信息科技课”+“程专区…”），
        整名子串匹配不到；改用 >=6 字的双向包含片段定位行，再点同一行的“学习”。"""
        frags = [it for it in items
                 if len(it.text.strip()) >= 6
                 and (it.text.strip() in name or name in it.text.strip())]
        if not frags:
            return False
        h = min(frags, key=lambda t: t.cy)
        # 行高约 140px，容差 60 足以覆盖换行的多段名字，又不会邻行误匹配
        cands = [it for it in items
                 if it.text.strip() in ('学习', '进入')
                 and abs(it.cy - h.cy) <= 60 and it.cx > h.cx]
        if not cands:
            cands = [it for it in items
                     if it.text.strip() in ('学习', '进入')
                     and abs(it.cy - h.cy) <= 60]
        if not cands:
            return False
        self.click_item(min(cands, key=lambda t: t.cx))
        return True

    def _ensure_target_class(self, items):
        """确保处于目标培训班的课程列表：
        - 在培训班列表页 -> 按名字点该班行按钮进入；
        - 在别的培训班课程列表 -> 回导航链重新选择；
        - 已在目标班课程列表 -> 直接通过。成功返回 True。"""
        name = self._target_class
        t0 = time.time()
        miss = 0          # 连续「未找到目标班」计数
        nav_tried = False  # 是否已尝试过导航链自愈（每轮只试一次，防死循环）
        # 窗口 120s：导航自愈链（分院页+专业培训页）自身约需 75-95s，
        # 90s 会在选班阶段到期误报（2026-12-24 实测）
        while time.time() - t0 < 120:
            if not items:
                items = self.capture_items()
            if self._on_course_list(items):
                if not name or self._class_on_page(items, name):
                    return True
                self.log.warn('当前课程列表不是目标培训班 %r，重新导航选择。', name)
                self.step_to_branch()
                self.step_to_train_page()
                t0 = time.time()  # 导航自愈链耗时不计入选班窗口
                items = self.capture_items()
                continue
            if self._select_training_class(items, name):
                self.log.info('已点击目标培训班 %r，等待课程列表。', name)
                got = self.wait_signature(['课程列表'], timeout=20)
                if got is not None and self._on_course_list(got) and \
                        (not name or self._class_on_page(got, name)):
                    return True
                self.log.warn('点击后未进入目标培训班课程列表，重试。')
            else:
                miss += 1
                self.log.warn('当前页未找到目标培训班 %r，重新截屏（%d）。', name, miss)
                if miss >= 3 and not nav_tried:
                    # 当前页既非培训班列表也非课程列表（如学习中心页）：
                    # 走启动同款导航链回分院页重选班，避免原地死循环
                    # （2026-12-24 实测：专区标签关不掉时会卡在此处）
                    nav_tried = True
                    self.log.info('导航链自愈：回分院页重选培训班 %r。', name)
                    self.step_to_branch()
                    self.step_to_train_page()
                    t0 = time.time()  # 自愈链耗时不计入选班窗口，重新计时
                    items = self.capture_items()
                    continue
            time.sleep(2)
            items = self.capture_items()
        self.handle_error('无法进入目标培训班 %r 的课程列表' % (name,))
        return False

    # ---------- 培训班选择 ----------

    def _class_on_page(self, items, name):
        """页面上是否能看到该培训班：整名匹配，或 >=6 字名字片段匹配
        （列表页班级名换行拆段、课程列表页绿框为整名，两种都要认）。"""
        if vision.find_text(items, name):
            return True
        for it in items:
            t = it.text.strip()
            if len(t) >= 6 and (t in name or name in t):
                return True
        return False

    def _list_classes(self, items):
        """解析培训班列表页：返回 [(展示名, 行锚点item), ...]，按页面顺序。
        班级名单元格换行会被 OCR 拆成多段，按 y 聚类拼回整名（去掉尾部状态徽章）。"""
        hdr = vision.find_text(items, '培训班名称')
        subj = vision.find_text(items, '所属专业')
        if not hdr:
            return []
        hy = hdr[0].cy
        x0 = hdr[0].cx - 40
        x1 = (subj[0].cx - 10) if subj else (hdr[0].cx + 400)
        frags = [it for it in items
                 if x0 <= it.cx <= x1 and it.cy > hy + 20 and it.text.strip()]
        frags.sort(key=lambda t: t.cy)
        clusters = []
        for it in frags:
            if not clusters or it.cy - clusters[-1][-1].cy > 60:
                clusters.append([])
            clusters[-1].append(it)
        rows = []
        for cl in clusters:
            name = ''.join(it.text.strip() for it in cl)
            for suf in ('即将结束', '已结束', '即将开始', '未开始'):
                while name.endswith(suf):
                    name = name[:-len(suf)]
            if name:
                rows.append((name, cl[0]))
        return rows

    def _print_class_list(self, rows):
        self.log.info('培训班列表（本页 %d 个）：', len(rows))
        lines = []
        for i, (name, _anchor) in enumerate(rows, 1):
            self.log.info('  %d. %s', i, name)
            lines.append('%d. %s' % (i, name))
        # 落盘供用户/外部选择器读取（控制台可能最小化/隐藏）
        try:
            path = os.path.join(os.path.dirname(self.shots), 'class_list.txt')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines) + '\n')
        except OSError as e:
            self.log.warn('class_list.txt 写入失败: %r', e)

    def _click_page_next(self, items=None):
        """点击列表页“下一页”：先查传入截图，未命中则重新截屏并向下滚动再找
        （分页条可能位于折叠线下）。返回是否点击成功。"""
        r = win.get_window_rect(self.hwnd)
        cx = r.left + r.width // 2
        cy = r.top + int(r.height * 0.6)
        for attempt in range(4):
            its = items if (items and attempt == 0) else self.capture_items()
            items = its
            for q in ('下一页', '下页'):
                hits = vision.find_text(its, q)
                if hits:
                    self.click_item(min(hits, key=lambda t: t.cy))
                    return True
            win.mouse_scroll(cx, cy, -3)
            time.sleep(1.0)
        return False

    def _page_fingerprint(self, items):
        """课程列表页指纹：前三行的课程名+时长列值，用于判断翻页是否真的生效
        （最后一页“下一页”禁用时点击无效，靠指纹不变识别）。"""
        try:
            table = vision.Table(items, ['学习是否完成', '学习时长', '课程时长'])
        except Exception:
            return ''
        rows = table.rows if table.headers else []
        parts = []
        for _y, row in rows[:3]:
            texts = ' '.join(it.text for it in row)
            if '。' in texts:
                continue
            name = max((it.text for it in row if it.text.strip() != '学习'),
                       key=len, default='')
            sv = table.col_values(row, '学习时长')
            cv = table.col_values(row, '课程时长')
            parts.append(re.sub(r'\s+', '', name)[:24] + '|' +
                         ','.join(str(v) for v in sv) + ',' +
                         ','.join(str(v) for v in cv))
        return '||'.join(parts)

    def _wait_select(self, sel_path, timeout=900):
        """轮询 select.txt 直到出现非空内容，消费文件并返回；超时返回 None。
        不依赖控制台输入，控制台可能被最小化或隐藏。"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                with open(sel_path, encoding='utf-8') as f:
                    content = f.read().lstrip('\ufeff').strip()
            except OSError:
                content = ''
            if content:
                try:
                    os.remove(sel_path)  # 消费掉，允许下一次选择
                except OSError:
                    pass
                return content
            time.sleep(2)
        return None

    def _choose_training_class(self):
        """步骤3.5：确定目标培训班。配置/参数有名字则直接选择（含翻页）；
        否则按序号列出本页培训班（log+class_list.txt），轮询 select.txt 等用户选择。"""
        name = self._target_class
        items = self.capture_items()
        rows = []
        for _ in range(3):
            rows = self._list_classes(items)
            if rows:
                break
            time.sleep(2)
            items = self.capture_items()
        if not rows:
            self.handle_error('无法解析培训班列表页')
            return
        self._print_class_list(rows)
        if name:
            for page in range(4):
                if self._select_training_class(items, name):
                    got = self.wait_signature(['课程列表'], timeout=20)
                    if got is not None and self._on_course_list(got) and \
                            self._class_on_page(got, name):
                        self.log.info('已按配置选择培训班 %r。', name)
                        return
                    self.log.warn('配置班级 %r 点击后未进入其课程列表，转交互选择。', name)
                    break
                if not self._click_page_next(items):
                    break
                time.sleep(2)
                items = self.capture_items()
                rows = self._list_classes(items) or rows
                self._print_class_list(rows)
        # 文件式选择：用户写序号/名字子串/n（n=下一页）
        base = os.path.dirname(self.shots)
        sel_path = os.path.join(base, 'select.txt')
        self.log.info('选择方式：向 %s 写入序号（或班级名子串）；写 n 翻页。等待中…', sel_path)
        ans = self._wait_select(sel_path)
        if ans is None:
            self.handle_error('等待选择培训班超时（15 分钟）')
            return
        if ans.lower() in ('n', 'next'):
            if self._click_page_next(items):
                time.sleep(2)
                items = self.capture_items()
                rows = self._list_classes(items) or rows
                self._print_class_list(rows)
            self.log.info('已翻页，重新等待选择：向 %s 写入序号。', sel_path)
            ans = self._wait_select(sel_path)
            if ans is None:
                self.handle_error('翻页后等待选择超时')
                return
        row = None
        if ans.isdigit():
            idx = int(ans) - 1
            if 0 <= idx < len(rows):
                row = rows[idx]
        else:
            m = [r for r in rows if ans in r[0]]
            if len(m) == 1:
                row = m[0]
        if row is None:
            self.log.warn('选择 %r 无法匹配本页培训班。', ans)
            self.handle_error('选择无效: %r' % ans)
            return
        cname, anchor = row
        cands = [it for it in items
                 if it.text.strip() in ('学习', '进入')
                 and abs(it.cy - anchor.cy) <= 60 and it.cx > anchor.cx]
        if not cands:
            cands = [it for it in items
                     if it.text.strip() in ('学习', '进入')
                     and abs(it.cy - anchor.cy) <= 60]
        if not cands:
            self.handle_error('培训班 %r 行内未找到学习按钮。' % cname)
            return
        self.click_item(min(cands, key=lambda t: t.cx))
        got = self.wait_signature(['课程列表'], timeout=20)
        if got is not None and self._on_course_list(got) and \
                self._class_on_page(got, cname):
            self._target_class = cname
            self.log.info('已选择培训班 %r，进入课程列表。', cname)
            return
        self.handle_error('点击后未进入 %r 的课程列表。' % cname)

    # ---------- 专区与播放 ----------

    def study_zone(self, items=None):
        self.log.info('--- 步骤7-8: 网院课程专区 -> 课程播放 ---')
        self._zone_complete = False
        self._done_sections = set()   # 新课程重置已完成小节记录
        if items is None:
            items = self.wait_signature(['tab:%s' % TAB_ZONE], timeout=20)
        if items is None:
            items = self._last_items or []
        # 循环：点第一个未完成小节 -> 播到 100% -> 关播放标签 -> 回专区刷新 -> 再找
        rounds = 0
        max_rounds = 400
        while rounds < max_rounds:
            rounds += 1
            # 进入第一个未完成小节（视口内逐屏向下查找后点击）
            if not self._click_first_unfinished():
                # 整页都已完成：视为课程完成（调用方已扫过一遍仍可能并发变化）
                self.log.info('专区内无未完成小节，视为课程完成。')
                self._zone_complete = True
                break
            # 播放页判定只用标签签名：专区页也含“学习进度”文字，会误报
            items = self.wait_signature(['tab:%s' % TAB_PLAYER], timeout=25)
            if items is None:
                self.handle_error('未进入课程播放页')
                return self._zone_complete
            res = self.study_player()
            if res == 'ppt':
                # PPT/课件类小节没有学习进度可轮询，按用户规则视为本节课程已完成：
                # 关播放页 -> 关专区页 -> 回学习中心，不再继续本课程后续小节。
                self.log.info('PPT/课件小节无学习进度：关闭播放页与专区页，返回学习中心。')
                self.close_tab(TAB_PLAYER)
                self.close_tab(TAB_ZONE)
                self.back_to_course_list()
                time.sleep(1.5)
                self.refresh()
                if self.wait_signature(['学习是否完成', '学习时长'], timeout=20) is None:
                    self.log.warn('PPT 收尾后未回到学习中心签名，继续以当前截图处理。')
                self._zone_complete = True
                return self._zone_complete
            # 当前小节播到 100%：本客户端网页视图不接受外部 F5（实测按 F5 并
            # 点击还焦点后仍不重载），旧专区标签永远不会自动更新。改为把播放
            # 与旧专区标签一并关闭，回课程列表重点行内“学习”进专区——新标签
            # 页加载必然取到服务器最新进度。
            self.log.info('当前小节已 100%：关闭播放/专区标签，重新进入专区取最新进度。')
            self.close_tab(TAB_PLAYER)
            if not self._reenter_zone_fresh():
                self.handle_error('重新进入专区失败')
                return self._zone_complete
        else:
            self.log.warn('小节循环轮数超过上限 %d，结束本课程学习。', max_rounds)
        # 步骤10：回专区刷新读取最新进度，确认课程完成
        self.log.info('--- 步骤10: 回专区刷新读取最新进度 ---')
        items = self.capture_items()
        if not vision.find_text(items, TAB_ZONE):
            hits = vision.find_text(self._tabs_items(items), TAB_ZONE)
            if hits:
                self.log.info('未处于专区，点击标签栏中的 %r。', TAB_ZONE)
                self.click_item(hits[0])
                time.sleep(1.5)
            else:
                self.log.warn('专区标签不存在，跳过步骤10。')
                self._zone_complete = True
                return self._zone_complete
        # 专区页是刚加载的全新标签页（循环内每个小节播满后经 _reenter_zone_fresh
        # 重新进入；首轮进入也是 study_classes 新点开的标签），进度已是最新，无需刷新。
        # 用户要求：逐屏滚动到最底部，确认所有小节进度；全部 100% 才算课程完成
        allp, left = self._zone_scan()
        self.log.info('刷新后专区整页扫描: %d 个进度值（最低 %s），剩余学习按钮 %d 个。',
                      len(allp), min(allp) if allp else None, len(left))
        done = bool(allp) and all(p >= 99 for p in allp) and not left
        if done:
            self.log.info('专区所有小节均 100%，课程完成，关闭专区回学习中心并刷新。')
        else:
            self.log.warn('专区仍见未完成内容（进度值 %d 个，学习按钮 %d 个），'
                          '不标记课程完成，回课程列表继续。', len(allp), len(left))
        self._zone_complete = done
        # 兜底清理：小节边界处播放标签关闭失败（激活态叉号失配）时会残留，
        # 课程级收尾再扫一次，避免播放标签长期堆积（2026-12-24 用户反馈）
        if vision.find_text(self._tabs_items(self.capture_items()), TAB_PLAYER):
            self.log.info('兜底清理残留播放标签。')
            self.close_tab(TAB_PLAYER, attempts=2)
        self.close_tab(TAB_ZONE)
        self.back_to_course_list()
        time.sleep(1.5)
        self.refresh()
        if self.wait_signature(['学习是否完成', '学习时长'], timeout=20) is None:
            self.log.warn('关闭专区后未回到学习中心签名，继续以当前截图处理。')
        return self._zone_complete

    # PPT/课件类小节：客户端明确标注「不支持学习进度」，播放页没有进度百分比
    _PPT_SIGS = ('不支持学习进度',)

    def _is_ppt_lesson(self, items, include_row=True):
        """判断当前小节是否为 PPT/课件（无学习进度可轮询）。
        仅凭 _read_progress 读不到不判定（OCR 偶发漏读会自行恢复），
        必须有客户端明确签名；include_row 允许用进入播放页前抓取的专区行标题判定，
        但播放循环内只用播放页自身 OCR，避免行标题残留造成跨小节误判。"""
        texts = ' '.join(it.text for it in items)
        if any(s in texts for s in self._PPT_SIGS):
            return True
        row = (self._last_click_row or '') if include_row else ''
        if any(s in row for s in self._PPT_SIGS):
            return True
        # 专区行/播放页同时出现「课件时长 + 学习时长」且确实读不到进度，按课件处理
        has_courseware = ('课件时长' in texts and '学习时长' in texts) or \
                         (bool(row) and '课件时长' in row and '学习时长' in row)
        if has_courseware and self._read_progress(items) is None:
            return True
        return False

    # 每日学习超 4 小时「拖动滑块解锁」弹窗的签名（提示语/滑轨文字均可能命中）
    _UNLOCK_SIGS = ('滑动滑块', '向右滑动', '滑动解锁', '超过4小时', '超过 4 小时')

    def _popup_present(self, items):
        """播放页中央是否正显示 4 小时学习时长解锁弹窗。"""
        for it in items:
            if any(s in it.text for s in self._UNLOCK_SIGS):
                return True
        return False

    def _unlock_slider(self, items=None):
        """每日学习超过 4 小时后，播放页中央弹「请滑动滑块继续学习」弹窗：
        按住双箭头滑块平滑拖到滑轨最右端松开即解锁播放（2026-12-22 实测）。
        返回解锁后的最新 OCR items；失败只告警不抛异常（交给人工/下轮重试）。"""
        if items is None:
            items = self.capture_items()
        if not self._popup_present(items):
            return items
        r = win.get_window_rect(self.hwnd)
        for attempt in range(3):
            handle = None
            for it in items:
                if '>>' in it.text or '»' in it.text:
                    handle = it
                    break
            if handle is None:
                self.log.warn('检测到解锁弹窗但未找到双箭头滑块，无法自动拖拽。')
                return items
            hint = None
            for it in items:
                if ('解锁' in it.text or '向右滑动' in it.text) \
                        and abs(it.cy - handle.cy) <= 60 and it.cx > handle.cx:
                    hint = it
                    break
            # 滑轨提示文字位于滑轨中部 => 右端≈2*提示x-滑块x；无提示则固定外扩
            target = (2 * hint.cx - handle.cx + 150) if hint else handle.cx + 900
            target += attempt * 200
            target = min(target, r.left + r.width - 30)
            self.log.info('拖动解锁滑块: (%d,%d) -> (%d,%d)，第 %d 次。',
                          handle.cx, handle.cy, target, handle.cy, attempt + 1)
            win.mouse_drag(handle.cx, handle.cy, target, handle.cy)
            time.sleep(1.5)
            items = self.capture_items()
            if not self._popup_present(items):
                self.log.info('滑块解锁成功，弹窗已关闭。')
                return items
        self.log.warn('拖拽 3 次后弹窗仍在，放弃自动解锁（可能需人工处理）。')
        return items

    def study_player(self):
        """播放页状态机：左下角进度仅对应当前小节；播放到 >=99% 返回 None，
        由 study_zone 关闭播放标签、回专区刷新后再找下一个未完成小节。
        检测到 PPT/课件（不支持学习进度）时返回 'ppt'，由 study_zone 收尾回学习中心。"""
        self.log.info('--- 步骤9: 课程播放页学习当前小节 ---')
        items = self.capture_items()
        items = self._unlock_slider(items)
        if self._is_ppt_lesson(items, include_row=True):
            self.log.info('检测到 PPT/课件小节（不支持学习进度），视为本节课程已完成。')
            return 'ppt'
        progress = self._read_progress(items)
        self.log.info('当前小节进度: %s', progress)
        playing = self._confirm_playing()
        want_minimize = bool(self.cfg.get('player', {}).get('minimize_during_study', True))
        if not playing:
            self.log.warn('未能确认视频正在播放，暂保持窗口可见（进度推进后将补最小化）。')
        minimize = want_minimize and playing
        interval = self.cfg.get('player', {}).get('check_interval', 120)
        # 自适应轮询：进度达到 fast_progress_threshold（默认 90%）后把检查间隔
        # 缩短为 fast_check_interval（默认 30s），快速捕获 100% 进入下一小节，
        # 避免每小节末尾空等 1-2 分钟（停顿计数按检查次数计，间隔缩短后
        # stall_unminimize_after 触发更早，属保守方向，不影响播放连续性）
        fast_threshold = float(self.cfg.get('player', {}).get('fast_progress_threshold', 90))
        fast_interval = int(self.cfg.get('player', {}).get('fast_check_interval', 30))
        stall_limit = self.cfg.get('player', {}).get('stall_unminimize_after', 3)
        restore_timeout = int(self.cfg.get('player', {}).get('restore_timeout', 180))
        if progress is not None and progress >= 99:
            self.log.warn('进入播放页即显示已完成（%s%%），无需等待。', progress)
        last_prog = progress
        stall = 0
        guard = 0
        first_read = True
        while True:
            guard += 1
            if guard > 2000:
                self.log.warn('播放等待轮数超过上限，退出播放页状态机。')
                return
            items = self.capture_items()
            if self._popup_present(items):
                # 播放中途跨过 4 小时阈值时弹窗可能再次出现（暂停播放）
                self.log.info('检测到学习时长解锁弹窗，拖动滑块解锁。')
                items = self._unlock_slider(items)
            if self._is_ppt_lesson(items, include_row=False):
                self.log.info('播放页显示不支持学习进度（PPT/课件），视为本节课程已完成。')
                return 'ppt'
            prog = self._read_progress(items)
            if prog is not None and last_prog is not None and prog < last_prog - 3:
                # OCR 数字误读（9→6 等）：同小节进度单调不减，回落即误读
                fixed = self._fix_progress_drop(prog, last_prog)
                if fixed is not None and fixed != prog:
                    self.log.warn('进度 %s 疑似 OCR 误读（前值 %s），校正为 %s。',
                                  prog, last_prog, fixed)
                    prog = fixed
            cur = self._blue_section(items)
            self.log.info('检查进度: %s -> %s（当前小节: %s）', last_prog, prog, cur)
            first = first_read
            first_read = False
            if prog is not None and prog >= 99:
                self.log.info('当前小节播放完毕（%s%%）。', prog)
                if cur:
                    self._done_sections.add(cur)
                    self.log.info('已记录完成小节: %r（本课程内不再进入该小节）', cur)
                elif first and self._last_click_row:
                    # 进入即 100% 且蓝字小节名未读到（OCR 漏读/弹窗遮挡）时的兜底：
                    # 记录本次点击所在行标题，防止专区行进度与播放页不一致时反复
                    # 点进同一个小节形成死循环。
                    self._done_sections.add(self._last_click_row)
                    self.log.info('已记录完成小节（按所在行标题兜底）: %r', self._last_click_row)
                return
            if prog is not None and last_prog is not None and prog > last_prog:
                stall = 0
                # 入口 6s _confirm_playing 常因底部栏 OCR 漏读时长而误判未播放；
                # 一旦观测到进度实际推进即确认视频在播，补上最小化，
                # 避免整个小节窗口一直可见（2026-12-25 实测两次误判）
                if want_minimize and not minimize:
                    self.log.info('进度已推进（%s -> %s），确认视频正在播放，补上最小化客户端。',
                                  last_prog, prog)
                    minimize = True
            elif prog is not None and prog == last_prog:
                stall += 1
                if stall >= stall_limit and minimize:
                    self.log.warn('进度多次未变化，取消最小化保持播放。')
                    minimize = False
            else:
                stall = 0
            last_prog = prog
            if self._all_chapters_done(items):
                self.log.info('章节目录显示全部完成。')
                return
            cur_interval = interval
            if prog is not None and prog >= fast_threshold and 0 < fast_interval < interval:
                cur_interval = fast_interval
            if minimize:
                self.log.info('最小化客户端，等待 %ds 后检查进度...', cur_interval)
                if not win.minimize_verified(self.hwnd, self.log):
                    self.log.warn('无法最小化客户端（被拦截），保持窗口可见继续。')
                    minimize = False
                    continue
                time.sleep(cur_interval)
                # 恢复失败多为前台锁（用户正在操作其他窗口），属暂时状态：
                # 最小化期间视频照常播放、学习时长照记，重试一段时间再放弃，
                # 避免一次短暂干扰就中断整轮流程（监督环重启会丢失导航节奏）。
                if not self._restore_with_retry(restore_timeout):
                    self.log.error('恢复窗口失败（重试 %ds 仍失败），暂停等待。', restore_timeout)
                    self.handle_error('恢复窗口失败')
                    return
            else:
                time.sleep(min(cur_interval, 30))

    def _restore_with_retry(self, timeout):
        """最小化等待后恢复窗口：前台锁导致的失败是暂时状态，按固定间隔重试直到超时。"""
        wait = int(self.cfg.get('player', {}).get('restore_retry_wait', 10))
        deadline = time.time() + timeout
        attempt = 0
        while True:
            attempt += 1
            ta = time.time()
            ok = self.ensure_front()
            dt = time.time() - ta
            if dt > 15:
                self.log.warn('ensure_front 单次尝试耗时 %.0fs。', dt)
            if ok:
                if attempt > 1:
                    self.log.info('客户端窗口恢复成功（第 %d 次重试）。', attempt - 1)
                return True
            remain = int(deadline - time.time())
            if remain <= 0:
                return False
            self.log.warn('客户端窗口恢复失败，%ds 后重试（剩余 %ds）...', wait, remain)
            time.sleep(min(wait, remain))

    def _zone_scan(self, max_screens=14):
        """专区页逐屏滚动到最底部，收集整页的小节进度百分比与“学习”按钮。
        返回 (进度值列表, 学习按钮列表)；扫完滚回顶部便于后续点击。"""
        pcts = []
        left = []
        items = self.capture_items()
        r = win.get_window_rect(self.hwnd)
        cx = r.left + r.width // 2
        cy = r.top + int(r.height * 0.6)

        def sig(its):
            return tuple(sorted(it.text.strip() for it in its if it.text.strip()))

        scrolled = False
        for _ in range(max_screens):
            for it in items:
                pcts.extend(pct_values(it.text))
            # 行级配对：学习按钮所在行（同 cy±60）的进度决定它是否未完成；
            # 100% 行的按钮（复习/重学）不计入 left，避免误点已完成小节。
            for it in items:
                if it.text.strip() != '学习':
                    continue
                if self._row_is_done(it, items):
                    continue
                row_pcts = []
                for other in items:
                    if abs(other.cy - it.cy) <= 60:
                        row_pcts += pct_values(other.text)
                if not row_pcts or min(row_pcts) < 99:
                    left.append(it)
            win.mouse_scroll(cx, cy, -3)
            time.sleep(1.0)
            items2 = self.capture_items()
            if sig(items2) == sig(items):
                if scrolled:
                    break  # 画面不再变化 => 已到底部
                # 首次滚动无变化：可能是滚轮事件没生效（前台被瞬间抢占等），
                # 此时只收到首屏内容，极易误判“全部完成”（2026-12-21 实测：
                # 19 小节的课只收到首屏 7 个值就被判完成）。重新置前+加大
                # 滚动量复核一次；仍无变化才接受（单屏页或真到底）。
                self.log.warn('专区滚动首次无变化，复核是否到底（重聚焦+加大滚动量）。')
                self.ensure_front()
                win.mouse_scroll(cx, cy, -6)
                time.sleep(1.5)
                items2 = self.capture_items()
                if sig(items2) == sig(items):
                    self.log.warn('复核后滚动仍无变化（单屏页或已到底），扫描结束。')
                    break
                scrolled = True
                items = items2
                continue
            scrolled = True
            items = items2
        # 滚回顶部，保证后续点击的按钮在视口内
        win.mouse_scroll(cx, cy, 60)
        time.sleep(1.0)
        return pcts, left

    def _blue_section(self, items):
        """右侧章节列表中当前播放小节字体为蓝色：按像素检测返回其文本。"""
        try:
            data, stride, w, h, ox, oy = self._frame or self._cap()
        except Exception:
            return None
        arr = vision.rgb_array((data, stride, w, h))
        # 限定章节面板 y 带（排除顶部标签栏与底部进度栏），并过滤已知标签名
        y_lo = oy + int(h * 0.15)
        y_hi = oy + int(h * 0.90)
        tabs = (TAB_HOME, TAB_BRANCH, TAB_TRAIN, TAB_CENTER, TAB_ZONE, TAB_PLAYER)
        cand = [it for it in items
                if y_lo <= it.cy <= y_hi and it.text.strip() not in tabs]
        return vision.blue_item(arr, cand, ox + int(w * 0.75), dx=ox, dy=oy)

    def _click_first_unfinished(self):
        """专区页逐屏向下滚动，点击第一个未完成小节的学习按钮；找不到返回 False。"""
        r = win.get_window_rect(self.hwnd)
        cx = r.left + r.width // 2
        cy = r.top + int(r.height * 0.6)
        for _ in range(8):
            items = self.capture_items()
            btn = self._first_unfinished_btn(items)
            if btn is not None:
                self._last_click_row = self._row_title(btn, items)
                self.click_item(btn)
                return True
            win.mouse_scroll(cx, cy, -3)
            time.sleep(1.0)
        return False

    def _first_unfinished_btn(self, items):
        """当前视口内第一个未完成小节（行进度<99 或无进度）的学习按钮。"""
        cands = []
        for it in items:
            if it.text.strip() != '学习':
                continue
            if self._row_is_done(it, items):
                continue
            row_pcts = []
            for other in items:
                if abs(other.cy - it.cy) <= 60:
                    row_pcts += pct_values(other.text)
            if not row_pcts or min(row_pcts) < 99:
                cands.append(it)
        if not cands:
            return None
        return min(cands, key=lambda t: (t.cy, t.cx))

    def _row_title(self, btn, items):
        """专区“学习”按钮所在行的小节名候选：按钮左侧文本中最长的一条
        （排除纯进度值与按钮字样）。供进入播放即 100% 且蓝字小节名读不到时兜底。"""
        skip_exact = {'学习', '复习', '已完成', '未完成', '查看', '下载', '开始学习', '重新学习'}
        best = ''
        for o in items:
            if abs(o.cy - btn.cy) > 60 or o.cx >= btn.cx:
                continue
            t = o.text.strip()
            if not t or t in skip_exact:
                continue
            if re.fullmatch(r'[\d\s.%（）()]+', t):
                continue
            if len(t) > len(best):
                best = t
        return best

    def _row_is_done(self, it, items):
        """按钮所在行（同 cy±60）是否为已知已完成小节：与 study_player 记录的
        小节名做忽略空白的子串匹配。OCR 漏读进度值时防止误入已完成小节。"""
        if not self._done_sections:
            return False
        row = ''.join(o.text for o in items if abs(o.cy - it.cy) <= 60)
        row_n = re.sub(r'\s+', '', row)
        for name in self._done_sections:
            n = re.sub(r'\s+', '', name)
            if len(n) >= 3 and n in row_n:
                return True
        return False

    def _tabs_items(self, items):
        """取标签栏区域的 OCR 条目。items 为屏幕绝对坐标，必须相对窗口原点
        r.top 判定，否则窗口位于副屏或未最大化时会把全部标签过滤掉。"""
        r = win.get_window_rect(self.hwnd)
        y0, y1 = r.top - 4, r.top + r.height * 0.16
        return [it for it in items
                if y0 <= it.cy < y1 and '学习客户端' not in it.text]

    @staticmethod
    def _fix_progress_drop(prog, last_prog):
        """OCR 数字误读校正：同小节进度单调不减，「回落」几乎必为数字
        误读（2026-12-24 实测 9→6：97→66、100→69，且误读态会连续多轮
        复读 66 导致卡等）。枚举整数部分 6↔9 翻转变体，取不低于
        (last_prog-3) 且不超过 100 的最大者；无可校正变体返回 None。"""
        lo = last_prog - 3
        s = '%g' % prog
        txt = s.split('.')
        base = txt[0]
        cands = set()
        for mask in range(1 << len(base)):
            t2 = ''.join(
                ('9' if ch == '6' else '6' if ch == '9' else ch)
                if (mask >> i & 1) else ch
                for i, ch in enumerate(base))
            cands.add(float(t2 + ('.' + txt[1] if len(txt) > 1 else '')))
        best = None
        for v in cands:
            if lo <= v <= 100 and v >= prog and (best is None or v > best):
                best = v
        return best

    def _read_progress(self, items):
        for it in items:
            vals = pct_values(it.text)
            if vals and ('进度' in it.text or '学习' in it.text):
                return vals[0]
        # 进度可能与“学习进度”标签分离（无 % 号，同样做范围校验）
        lab = vision.find_text(items, '学习进度')
        if lab:
            near = [it for it in items if abs(it.cy - lab[0].cy) < 40 and it.cx > lab[0].cx]
            for it in sorted(near, key=lambda t: t.cx)[:3]:
                m = re.search(r'(\d+(?:\.\d+)?)\s*%?', it.text)
                if m and 0.0 <= float(m.group(1)) <= 100.0:
                    return float(m.group(1))
        # 兜底：播放页底部栏是深色底小白色字，整页 OCR 常漏值；裁剪+放大重试
        for it in self._ocr_bottom():
            vals = pct_values(it.text)
            if vals:
                return vals[0]
        return None

    def _ocr_bottom(self, frac=0.08, scale=2):
        """底部栏（深色底小白色字，整页 OCR 易漏）裁剪 + 放大 OCR。
        返回屏幕绝对坐标的 items。"""
        try:
            data, stride, w, h, ox, oy = self._frame or self._cap()
        except Exception:
            return []
        y0 = int(h * (1 - frac))
        items = vision.ocr((data, stride, w, h), region=(0, y0, w, h), scale=scale)
        return self._shift(items, ox, oy)

    def _read_study_seconds(self):
        """读取底部“学习时长: X分Y秒”（秒）。"""
        for it in self._ocr_bottom():
            m = re.search(r'(\d+)\s*分(?:钟)?\s*(\d+)\s*秒', it.text)
            if m:
                return int(m.group(1)) * 60 + int(m.group(2))
            m = re.search(r'(\d+)\s*秒', it.text)
            if m:
                return int(m.group(1))
        return None

    def _confirm_playing(self):
        t1 = self._read_study_seconds()
        time.sleep(6)
        t2 = self._read_study_seconds()
        if t1 is not None and t2 is not None:
            return t2 > t1
        return True  # 无法判定时乐观处理

    def _all_chapters_done(self, items):
        texts = ' '.join(it.text for it in items)
        return ('已学完' in texts or '已完成' in texts) and '学习进度' in texts
