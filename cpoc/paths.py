# -*- coding: utf-8 -*-
"""路径解析：区分只读资源目录与可写数据目录，兼容 PyInstaller 打包。"""
import os
import sys


def is_frozen():
    return bool(getattr(sys, 'frozen', False))


def app_dir():
    """程序根目录：打包后为 exe 所在目录，源码运行时为项目根目录。"""
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def res_dir():
    """只读资源根目录（如 tab_x.png 模板）：打包后为 _MEIPASS 临时解压目录。"""
    if is_frozen():
        return getattr(sys, '_MEIPASS', app_dir())
    return app_dir()


def data_dir():
    """可写数据根目录（config/logs/shots/done_courses.json/select.txt 等）。
    默认与 exe 同目录；若安装到只读位置，可设环境变量 CPOC_HOME 指向用户目录。"""
    return os.environ.get('CPOC_HOME') or app_dir()
