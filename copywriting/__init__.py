# -*- coding: utf-8 -*-
"""AI 文案中心核心业务包（供 cw_webui.py 调用，不依赖主程序与 Tk）。"""

__version__ = "2.0.0"

from .database import CopyDB
from .ai_client import AIClient, AIError
from .security import protect, unprotect
from .prompt_manager import PromptManager, BUILTIN_PROMPTS
from .analyzer import analyze_copy
from .generator import generate_copies

__all__ = [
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
