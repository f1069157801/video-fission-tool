# -*- coding: utf-8 -*-
"""AI 文案中心窗口入口（单独进程运行，网页版 WebView2 界面）"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def main():
    """网页版文案中心"""
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--no-sandbox")
    import cw_webui
    cw_webui.run()


if __name__ == "__main__":
    main()
