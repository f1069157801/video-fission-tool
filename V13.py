# -*- coding: utf-8 -*-
"""V13 入口：pywebview 网页界面版（界面在 web/ 里，逻辑在 core.py）

带 --copywriting 参数启动时，打开网页版 AI 文案中心窗口（由主界面按需另起进程）；
带 --copywriting-legacy 时回退到旧的 Tk 文案中心。
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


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
    main()
