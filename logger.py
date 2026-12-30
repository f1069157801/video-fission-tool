# -*- coding: utf-8 -*-
"""日志模块（按天自动轮转，保留 14 天，使用独立 Logger 避免污染全局 root logger）"""

import logging
from logging.handlers import TimedRotatingFileHandler
import os

_local_app = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
LOG_DIR = os.path.join(_local_app, "旭阳的裂变工具", "data", "logs")
os.makedirs(LOG_DIR, exist_ok=True)

log_path = os.path.join(LOG_DIR, "app.log")

_logger = logging.getLogger("xuyang_fission")
_logger.setLevel(logging.INFO)
_logger.propagate = False

if not _logger.handlers:
    _handler = TimedRotatingFileHandler(
        log_path,
        when="midnight",
        interval=1,
        backupCount=14,
        encoding="utf-8",
    )
    _handler.suffix = "%Y-%m-%d"
    _handler.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s"))
    _logger.addHandler(_handler)


def log_info(msg):
    _logger.info(msg)


def log_warning(msg):
    _logger.warning(msg)


def log_error(msg):
    _logger.error(msg)
