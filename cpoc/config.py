# -*- coding: utf-8 -*-
"""配置加载：用户配置与内部参数分层，默认值合并与启动校验。

用户只需在 config.json 中关心 4 个键（目标培训班、最小化、静音、出错暂停）；
其余内部调优参数由 DEFAULTS 提供，需要覆盖时写入 "advanced" 段：
  - 分段写法："advanced": {"player": {"check_interval": 60}}
  - 扁平写法："advanced": {"check_interval": 60}
"""
import copy
import json


class ConfigError(Exception):
    pass


DEFAULTS = {
    'window': {
        'title_contains': ['学习客户端'],
        'class_prefix': 'Qt',
    },
    'timing': {
        'page_wait': 2.0,
        'hover_wait': 0.9,
        'max_retries': 3,
        'retry_wait': 3,
    },
    'player': {
        'minimize_during_study': True,
        'mute_video': True,
        'check_interval': 90,
        'fast_progress_threshold': 90,
        'fast_check_interval': 20,
        'stall_unminimize_after': 3,
        'restore_timeout': 180,
        'restore_retry_wait': 10,
    },
    'study': {
        'auto_next_class': False,
        'target_class': '',
    },
    'pause_on_error': False,
    'ocr': {
        'backend': 'auto',
    },
}

# advanced 扁平键 -> 所属配置段
_ADVANCED_MAP = {
    'title_contains': 'window', 'class_prefix': 'window',
    'page_wait': 'timing', 'hover_wait': 'timing',
    'max_retries': 'timing', 'retry_wait': 'timing',
    'minimize_during_study': 'player', 'mute_video': 'player',
    'check_interval': 'player', 'fast_progress_threshold': 'player',
    'fast_check_interval': 'player', 'stall_unminimize_after': 'player',
    'restore_timeout': 'player', 'restore_retry_wait': 'player',
    'auto_next_class': 'study', 'target_class': 'study',
    'backend': 'ocr',
}


def deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _strip_comments(d):
    """移除以 _ 开头的说明性字段（config.json 里的合法 JSON 注释）。"""
    return {k: (_strip_comments(v) if isinstance(v, dict) else v)
            for k, v in d.items() if not k.startswith('_')}


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_num(errs, key, val, min_val=None, gt_zero=False):
    if not _is_num(val):
        errs.append('%s 需为数字' % key)
    elif gt_zero and val <= 0:
        errs.append('%s 需大于 0（当前 %s）' % (key, val))
    elif min_val is not None and val < min_val:
        errs.append('%s 不能小于 %s（当前 %s）' % (key, min_val, val))


def validate(cfg):
    """校验关键配置，错误汇总后以 ConfigError 抛出（中文可读）。"""
    errs = []
    w = cfg['window']
    tc = w.get('title_contains')
    if not isinstance(tc, list) or not tc or not all(
            isinstance(x, str) and x.strip() for x in tc):
        errs.append('window.title_contains 需为非空字符串列表')
    if not isinstance(w.get('class_prefix'), str):
        errs.append('window.class_prefix 需为字符串')

    _check_num(errs, 'timing.hover_wait', cfg['timing'].get('hover_wait'), gt_zero=True)

    p = cfg['player']
    _check_num(errs, 'player.check_interval', p.get('check_interval'), gt_zero=True)
    _check_num(errs, 'player.fast_check_interval', p.get('fast_check_interval'), gt_zero=True)
    _check_num(errs, 'player.fast_progress_threshold', p.get('fast_progress_threshold'),
               min_val=0)
    if _is_num(p.get('fast_progress_threshold')) and p['fast_progress_threshold'] > 100:
        errs.append('player.fast_progress_threshold 不能大于 100')
    if _is_num(p.get('check_interval')) and _is_num(p.get('fast_check_interval')) \
            and p['fast_check_interval'] >= p['check_interval']:
        errs.append('player.fast_check_interval (%s) 必须小于 player.check_interval (%s)'
                    % (p['fast_check_interval'], p['check_interval']))
    if not isinstance(p.get('stall_unminimize_after'), int) \
            or isinstance(p.get('stall_unminimize_after'), bool) \
            or p['stall_unminimize_after'] < 1:
        errs.append('player.stall_unminimize_after 需为 >=1 的整数')
    _check_num(errs, 'player.restore_timeout', p.get('restore_timeout'), min_val=0)
    _check_num(errs, 'player.restore_retry_wait', p.get('restore_retry_wait'), gt_zero=True)
    if not isinstance(p.get('minimize_during_study'), bool):
        errs.append('player.minimize_during_study 需为 true 或 false')
    if not isinstance(p.get('mute_video'), bool):
        errs.append('player.mute_video 需为 true 或 false')

    if not isinstance(cfg.get('study', {}).get('target_class'), str):
        errs.append('study.target_class 需为字符串')
    if not isinstance(cfg.get('pause_on_error'), bool):
        errs.append('pause_on_error 需为 true 或 false')
    if cfg.get('ocr', {}).get('backend') not in ('auto', 'rapid', 'win'):
        errs.append('ocr.backend 只能是 auto / rapid / win')

    if errs:
        raise ConfigError('配置有误：\n  - ' + '\n  - '.join(errs))


def load_config(path):
    """读取 config.json，合并默认值并校验；文件缺失时直接用默认配置。"""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError) as e:
        raise ConfigError('读取配置失败（%s）：%s' % (path, e))
    if not isinstance(raw, dict):
        raise ConfigError('配置文件顶层需为 JSON 对象：%s' % path)
    raw = _strip_comments(raw)
    cfg = deep_merge(DEFAULTS, raw)
    adv = raw.get('advanced')
    if isinstance(adv, dict):
        for k, v in adv.items():
            if k in DEFAULTS and isinstance(v, dict):
                cfg[k] = deep_merge(cfg[k], v)
            elif k in _ADVANCED_MAP:
                cfg[_ADVANCED_MAP[k]][k] = copy.deepcopy(v)
            else:
                raise ConfigError('advanced 中的未知配置项：%s' % k)
    elif adv is not None:
        raise ConfigError('advanced 需为 JSON 对象')
    cfg.pop('advanced', None)
    validate(cfg)
    return cfg
