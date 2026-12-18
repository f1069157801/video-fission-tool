# -*- coding: utf-8 -*-
"""V13 入口：pywebview 网页界面版（界面在 web/ 里，逻辑在 core.py）

带 --copywriting 参数启动时，打开网页版 AI 文案中心窗口（由主界面按需另起进程）；
带 --copywriting-legacy 时回退到旧的 Tk 文案中心。
"""

import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _report_startup_error(detail):
    """启动阶段未捕获异常：写文件 + 弹窗。命令行模式被禁用时也能看到原因。"""
    path = ""
    try:
        import time
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                            "旭阳的裂变工具", "data")
        os.makedirs(base, exist_ok=True)
        path = os.path.join(base, "startup_error.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n==== %s ====\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), detail))
    except Exception:
        path = ""
    try:
        import ctypes
        msg = "程序启动失败：\n\n" + detail[-1200:]
        if path:
            msg += "\n\n详细信息已写入：\n" + path
        ctypes.windll.user32.MessageBoxW(None, msg, "旭阳的裂变工具 - 启动失败", 0x10)
    except Exception:
        pass


def main():
    # 必须在 import webview 之前设置：
    # 部分机器/会话下 WebView2 的沙箱起不来，会导致窗口白屏（loaded 事件永不触发）
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--no-sandbox")

    if "--copywriting-legacy" in sys.argv:
        import cw_window
        cw_window.main_legacy()
        return

    if "--copywriting" in sys.argv:
        import cw_window
        cw_window.main()
        return

    import webui
    webui.run()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        _report_startup_error(traceback.format_exc())
        raise
