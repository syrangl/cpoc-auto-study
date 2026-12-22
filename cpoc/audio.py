# -*- coding: utf-8 -*-
"""客户端进程音频会话静音（系统级、按应用）。

背景（2026-12-22 调研）：播放页控制条的静音按钮在播放中自动隐藏、依赖页面
UI 不稳定，用户要求不依靠页面按钮。改用 Windows Core Audio 的按进程音频
会话 API（pycaw）：只静音中邮网院学习客户端（xBrowser 进程）的音频会话，
系统音量、其他软件、其他进程均不受影响；学习进度在服务端记账，与声音无关。

生命周期：run 启动时静音、正常退出（含 KeyboardInterrupt）时恢复；被强杀
时保持静音，可用 `python main.py unmute` 恢复。pycaw/psutil 缺失时降级 no-op。
"""


def _xbrowser_pids():
    """xBrowser（含多进程渲染子进程，exe 名相同）的 pid 集合。"""
    import psutil
    pids = set()
    for pid in psutil.pids():
        try:
            if psutil.Process(pid).name().lower().startswith('xbrowser'):
                pids.add(pid)
        except Exception:
            continue
    return pids


def _client_sessions():
    """xBrowser 进程的全部音频会话；依赖缺失时抛异常由调用方兜底。
    会话只登记在「正在渲染音频」的进程上，按会话 pid 逐一解析名字匹配。"""
    from pycaw.pycaw import AudioUtilities
    import psutil
    pids = _xbrowser_pids()
    out = []
    for s in AudioUtilities.GetAllSessions():
        try:
            pid = int(s.ProcessId)
        except Exception:
            continue
        if pid in pids:
            out.append(s)
            continue
        try:
            if psutil.Process(pid).name().lower().startswith('xbrowser'):
                out.append(s)
        except Exception:
            continue
    return out


def set_client_mute(mute):
    """静音/恢复 xBrowser 音频会话；返回操作的会话数，-1 表示依赖不可用。"""
    try:
        sessions = _client_sessions()
    except Exception:
        return -1
    n = 0
    for s in sessions:
        try:
            s.SimpleAudioVolume.SetMute(1 if mute else 0, None)
            n += 1
        except Exception:
            continue
    return n


def get_client_mute():
    """回读 xBrowser 会话静音状态：返回 [bool, ...]（空列表=无会话）。"""
    try:
        sessions = _client_sessions()
    except Exception:
        return None
    vals = []
    for s in sessions:
        try:
            vals.append(bool(s.SimpleAudioVolume.GetMute()))
        except Exception:
            continue
    return vals