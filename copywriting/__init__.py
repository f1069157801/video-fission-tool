"""AI 文案中心 —— 对外只暴露这一个入口。

主程序调用方式（依赖注入，包内绝不 import 主程序）：

    from copywriting import open_copywriting_center

    open_copywriting_center(
        parent=root,
        theme={...},          # 主程序配色与字体常量
        data_dir=DATA_DIR,    # 主程序数据目录
        get_cfg=_load_config,
        save_cfg=_save_config,
        log=log_info,
    )
"""

__version__ = "1.0.0"

from .database import CopyDB
from .ai_client import AIClient, AIError
from .security import protect, unprotect
from .prompt_manager import PromptManager, BUILTIN_PROMPTS
from .analyzer import analyze_copy
from .generator import generate_copies

__all__ = [
    "open_copywriting_center",
    "CopyDB",
    "AIClient",
    "AIError",
    "PromptManager",
    "BUILTIN_PROMPTS",
    "analyze_copy",
    "generate_copies",
    "protect",
    "unprotect",
]


def open_copywriting_center(*, parent, theme, data_dir, get_cfg=None,
                            save_cfg=None, log=None, hide_parent=False,
                            on_close=None):
    """打开 AI 文案中心窗口（Toplevel，单例，重复点击聚焦已有窗口）。

    hide_parent=True：调用方负责先把宿主窗口收起，文案中心不再设 transient，
        关闭时通过 on_close 回调把宿主窗口放回来（单窗口模式）。
    """
    from .ui import CopywritingCenter

    return CopywritingCenter.open(
        parent=parent,
        theme=theme,
        data_dir=data_dir,
        get_cfg=get_cfg,
        save_cfg=save_cfg,
        log=log,
        hide_parent=hide_parent,
        on_close=on_close,
    )
