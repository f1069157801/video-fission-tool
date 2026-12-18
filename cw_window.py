# -*- coding: utf-8 -*-
"""AI 文案中心窗口入口（单独进程运行）

默认走网页版（cw_webui.py，WebView2 界面）；
加 --copywriting-legacy 时回退到旧的 CustomTkinter 界面（copywriting/ui.py）。
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def main():
    """网页版文案中心（默认）"""
    # 必须在 import webview 之前设置，否则部分机器上 WebView2 起不来会白屏
    os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--no-sandbox")
    import cw_webui
    cw_webui.run()


def main_legacy():
    """旧 Tk 界面（回退用）"""
    import customtkinter as ctk
    import core
    from copywriting import open_copywriting_center

    # 与旧版保持一致的主题配色（copywriting 内部按这些 key 取色）
    theme = {
        "BG": "#101114",
        "CARD": "#1a1d22",
        "TEXT": "#ffffff",
        "SUB": "#8b93a1",
        "ACCENT": "#2dd4bf",
        "INPUT": "#262a32",
        "BORDER": "#333942",
        "HOVER_ACCENT": "#5eead4",
        "HOVER_CARD": "#242830",
        "HOVER_INPUT": "#2f343d",
        "HOVER_STOP": "#ef4444",
        "FONT_BODY": core.FONT_BODY,
        "FONT_LABEL": core.FONT_LABEL,
        "FONT_TITLE": core.FONT_TITLE,
        "FONT_H1": core.FONT_H1,
    }

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("dark-blue")

    root = ctk.CTk()
    root.withdraw()

    def _on_close():
        # 文案中心关掉后，隐藏的 root 还挂着会导致进程不退出
        try:
            root.destroy()
        except Exception:
            pass

    try:
        open_copywriting_center(
            parent=root,
            theme=theme,
            data_dir=core.DATA_DIR,
            get_cfg=core._load_config,
            save_cfg=core._save_config,
            log=core.log_info,
            hide_parent=True,
            on_close=_on_close,
        )
    except Exception:
        core.log_error("[文案中心] 打开失败:\n" + __import__("traceback").format_exc())
        _on_close()
        return

    root.mainloop()


if __name__ == "__main__":
    if "--legacy" in sys.argv:
        main_legacy()
    else:
        main()
