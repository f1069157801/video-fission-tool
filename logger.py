import os
import sys
import logging
from datetime import datetime

# =========================================================
# 日志目录与主程序保持一致，使用 AppData 而非 cwd
# os.getcwd() 在打包后指向 exe 所在目录，不稳定
# =========================================================

_local_app = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")

LOG_DIR = os.path.join(
    _local_app,
    "旭阳的裂变工具",
    "data",
    "logs"
)

os.makedirs(LOG_DIR, exist_ok=True)

log_name = datetime.now().strftime("%Y-%m-%d.log")

log_path = os.path.join(LOG_DIR, log_name)

logging.basicConfig(

    level=logging.INFO,

    format="[%(asctime)s] %(levelname)s: %(message)s",

    handlers=[

        logging.FileHandler(
            log_path,
            encoding="utf-8"
        )
    ]
)


def log_info(msg):
    logging.info(msg)


def log_error(msg):
    logging.error(msg)
