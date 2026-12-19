# -*- coding: utf-8 -*-
import os
import sys
import time


class Log:
    def __init__(self, path=None):
        if path:
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
        self.f = open(path, 'a', encoding='utf-8') if path else None

    def _emit(self, level, msg):
        line = '%s [%s] %s' % (time.strftime('%H:%M:%S'), level, msg)
        try:
            print(line)
        except UnicodeEncodeError:
            print(line.encode('gbk', 'replace').decode('gbk'))
        sys.stdout.flush()
        if self.f:
            self.f.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), line))
            self.f.flush()

    def info(self, msg, *a):
        self._emit('INFO', msg % a if a else msg)

    def warn(self, msg, *a):
        self._emit('WARN', msg % a if a else msg)

    def error(self, msg, *a):
        self._emit('ERROR', msg % a if a else msg)