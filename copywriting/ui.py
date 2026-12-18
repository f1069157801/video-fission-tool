"""AI 文案中心界面。

线程铁律：所有 AI 调用走子线程，结果通过 win.after(0, cb) 回主线程，
子线程绝不直接碰 Tk 控件。

依赖全部由主程序注入，本文件不 import 主程序。
"""

import json
import os
import queue
import threading
import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from .ai_client import AIClient, AIError
from .analyzer import analyze_copy, merge_into_copy
from .compliance import apply_fixes, collect_fixes, scan_typos
from .database import SCOPE_VALUES, CopyDB, normalize_project
from .generator import generate_copies
from .prompt_manager import (MODE_LABELS, PromptManager, mode_instruction)
from .security import is_secure, masked, protect, unprotect

# 预设选项（数据库中的历史值会自动合并进来）
PRESET_PROJECTS = ["通用", "其他"]
PRESET_TYPES = ["信息流口播", "种草", "促销", "剧情", "测评", "口播科普"]
PRESET_MECHANISMS = ["价格递进", "痛点", "对比", "反转", "故事", "福利",
                     "权威背书", "稀缺紧迫"]
PRESET_PLATFORMS = ["抖音", "抖音千川", "快手", "视频号", "小红书"]
PRESET_SCOPES = list(SCOPE_VALUES)

SET_KEYS = ("ai.base_url", "ai.api_key_enc", "ai.model", "ai.temperature",
            "ai.max_tokens", "ai.timeout")

DEFAULTS = {
    "ai.base_url": "https://api.deepseek.com",
    "ai.model": "deepseek-chat",
    "ai.temperature": "0.7",
    "ai.max_tokens": "4000",
    "ai.timeout": "90",
}

NAV_ITEMS = [
    ("library", "文案库"),
    ("generate", "AI 创作"),
    ("analyze", "AI 入库"),
    ("prompts", "Prompt"),
    ("products", "产品资料"),
    ("compliance", "合规词库"),
    ("golden", "金句库"),
    ("history", "生成记录"),
    ("settings", "AI 设置"),
]

# 爆款标签（复用 rating 字段：0=普通 1=小爆 2=大爆）
HOT_LEVELS = [("普通", 0), ("小爆", 1), ("大爆", 2)]
HOT_LABELS = {0: "普通", 1: "小爆", 2: "大爆"}
HOT_COLORS = {0: "#8b93a1", 1: "#facc15", 2: "#ef4444"}



def _short(text, n=90):
    s = (text or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[:n] + "…"


class _Picker(ctk.CTkFrame):
    """可输入 + 单一选择按钮。

    为什么不用 CTkComboBox：它自带一个下拉箭头，再额外加按钮就成了
    两个同功能的按钮。这里用 Entry 打底，只保留一个自己画的按钮，
    点它弹出 CTk 风格的候选面板（比原生菜单更贴合深色主题，也更好读）。

    接口刻意兼容 CTkComboBox 的 get / set / configure(values) / cget("values")，
    这样上层调用点不用改。
    """

    def __init__(self, master, values=None, width=300, height=32,
                 command=None, theme=None, btn_text="选择", btn_width=58):
        super().__init__(master, fg_color="transparent")
        self._values = list(values or [])
        self._command = command
        self._t = theme or {}
        self._panel = None
        self._outside_id = None

        self.entry = ctk.CTkEntry(
            self, width=max(70, width - btn_width - 4), height=height,
            fg_color=self._t.get("INPUT", "#262a32"),
            border_color=self._t.get("BORDER", "#333942"),
            text_color=self._t.get("TEXT", "#ffffff"),
            font=self._t.get("FONT_BODY", ("微软雅黑", 13)),
            corner_radius=8,
        )
        self.entry.pack(side="left")

        self.btn = ctk.CTkButton(
            self, text=btn_text, width=btn_width, height=height,
            command=self._popup,
            fg_color=self._t.get("INPUT", "#262a32"),
            hover_color=self._t.get("HOVER_INPUT", "#2f343d"),
            text_color=self._t.get("TEXT", "#ffffff"),
            corner_radius=8,
            font=self._t.get("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.btn.pack(side="left", padx=(4, 0))

    # ---- 兼容 CTkComboBox ----

    def get(self):
        try:
            return self.entry.get()
        except Exception:
            return ""

    def set(self, value, silent=False):
        """写入值。

        silent=True 时不触发 command 回调 —— 批量初始化下拉选项必须用它。
        否则每 set 一个下拉就会触发一次 _refresh_library()，
        6 个筛选下拉 = 6 次全量销毁重建卡片，是打开卡死的主因之一。
        """
        try:
            self.entry.delete(0, "end")
            if value:
                self.entry.insert(0, str(value))
        except Exception:
            pass
        if self._command and not silent:
            try:
                self._command(str(value or ""))
            except Exception:
                pass

    def cget(self, key):
        if key == "values":
            return list(self._values)
        return super().cget(key)

    def configure(self, require_redraw=False, **kwargs):
        if "values" in kwargs:
            self._values = list(kwargs.pop("values") or [])
            return
        try:
            return super().configure(require_redraw=require_redraw, **kwargs)
        except Exception:
            return None

    # ---- 候选面板 ----

    def _popup(self):
        try:
            self._close_panel()
            vals = list(self._values)
            if not vals:
                return

            # 如果界面上正有人持有 grab（比如某个模态对话框），
            # 面板必须挂到那个窗口下，否则会被 grab 挡住、点不动
            parent = self
            try:
                grabbed = self.winfo_toplevel().grab_current()
                if grabbed is not None and str(grabbed):
                    parent = grabbed
            except Exception:
                pass

            panel = ctk.CTkToplevel(parent)
            panel.overrideredirect(True)
            panel.configure(fg_color=self._t.get("CARD", "#1a1d22"))
            try:
                panel.attributes("-topmost", True)
            except Exception:
                pass

            w = max(170, self.winfo_width() or 240)
            h = min(300, 30 * len(vals) + 14)
            panel.geometry(
                f"{w}x{h}+{self.winfo_rootx()}+{self.winfo_rooty() + self.winfo_height() + 2}"
            )

            box = ctk.CTkScrollableFrame(
                panel, fg_color="transparent", width=w - 10, height=h - 10,
                scrollbar_button_color=self._t.get("INPUT", "#262a32"),
                scrollbar_button_hover_color=self._t.get("HOVER_INPUT", "#2f343d"),
            )
            box.pack(fill="both", expand=True, padx=5, pady=5)

            for v in vals:
                label = str(v) if str(v).strip() else "（清空）"
                ctk.CTkButton(
                    box, text=label, anchor="w", height=28,
                    command=lambda val=v: self._pick(val),
                    fg_color="transparent",
                    hover_color=self._t.get("HOVER_INPUT", "#2f343d"),
                    text_color=self._t.get("TEXT", "#ffffff"),
                    font=self._t.get("FONT_LABEL", ("微软雅黑", 12)),
                    corner_radius=6,
                ).pack(fill="x", pady=1)

            panel.bind("<Escape>", lambda e: self._close_panel())
            # FocusOut 要延迟绑：刚弹出时焦点还没过来，立即绑会被瞬间触发而关闭
            panel.after(200, lambda: (
                panel.bind("<FocusOut>", lambda e: self._close_panel())
                if panel.winfo_exists() else None
            ))

            # 点面板外关闭。记住 bind id，关闭时只解绑自己，
            # 别把别人的绑定一起干掉
            self._outside_id = self.winfo_toplevel().bind(
                "<Button-1>", self._on_outside_click, add="+")

            self._panel = panel

            # 兜底：任何异常下最多 90 秒自动关闭，绝不把界面锁死
            panel.after(90000, lambda: self._close_panel() if self._panel else None)
        except Exception:
            self._panel = None

    def _pick(self, value):
        self.set(value or "")
        self._close_panel()

    def _on_outside_click(self, event):
        """点面板外任意处关闭。"""
        if self._panel is None:
            return
        try:
            w = event.widget
            while w is not None:
                if w == self._panel:
                    return
                w = getattr(w, "master", None)
        except Exception:
            pass
        self._close_panel()

    def _close_panel(self):
        """关闭面板。

        绝对不能在这里 grab_set()：一旦有窗口持有 grab，
        整个界面的输入就被锁死了，点哪儿都没反应。
        """
        panel, self._panel = self._panel, None

        if self._outside_id:
            try:
                self.winfo_toplevel().unbind("<Button-1>", self._outside_id)
            except Exception:
                pass
            self._outside_id = None

        if panel is None:
            return
        try:
            if panel.winfo_exists():
                panel.destroy()
        except Exception:
            pass


class CopywritingCenter:
    _instance = None

    # ---------------- 单例入口 ----------------

    @classmethod
    def open(cls, *, parent, theme, data_dir, get_cfg=None, save_cfg=None,
             log=None, hide_parent=False, on_close=None):
        if cls._instance is not None:
            try:
                cls._instance.win.lift()
                cls._instance.win.focus_force()
                return cls._instance
            except Exception:
                cls._instance = None

        inst = cls(parent=parent, theme=theme, data_dir=data_dir,
                   get_cfg=get_cfg, save_cfg=save_cfg, log=log,
                   hide_parent=hide_parent, on_close=on_close)
        cls._instance = inst
        return inst

    def __init__(self, *, parent, theme, data_dir, get_cfg=None,
                 save_cfg=None, log=None, hide_parent=False, on_close=None):
        self.parent = parent
        self.theme = dict(theme or {})
        self.data_dir = data_dir
        self._get_cfg = get_cfg
        self._save_cfg = save_cfg
        self._log = log
        # hide_parent：打开时把宿主窗口收起来，屏幕上只留文案中心这一个窗口。
        # on_close：关掉时回调，由调用方负责把宿主窗口放回来。
        self._hide_parent = bool(hide_parent)
        self._on_close_cb = on_close

        self.db = CopyDB(os.path.join(data_dir, "copywriting.db"))
        self.pm = PromptManager(self.db)
        self.pm.ensure_builtin()
        self.client = AIClient()

        self._busy = False
        self._pending = queue.Queue()
        self._nav_buttons = {}
        self.pages = {}
        self._lib_rows = []
        self._current_copy_id = None
        self._last_results = []
        self._prompt_current = None
        self._product_current = None
        self._rewrite_ref_id = None
        # 懒加载：页面按需构建，打开时只建首屏那一页
        self._pages_built = {}
        self._current_page = None
        self._lib_sig = None

        self._build_window()
        self._reload_client()
        self._start_poller()

    def _start_poller(self):
        """主线程轮询结果队列。

        Tk 只能在主线程碰：子线程直接 win.after() 会抛
        "main thread is not in main loop"，导致结果回调永远不执行。
        所以子线程只往队列里放，主线程定时取。
        """
        def poll():
            try:
                while True:
                    finish, ok, payload = self._pending.get_nowait()
                    try:
                        finish(ok, payload)
                    except Exception as e:
                        self.err("界面更新失败", e)
            except queue.Empty:
                pass
            try:
                if self.win.winfo_exists():
                    self.win.after(80, poll)
            except Exception:
                pass

        try:
            self.win.after(80, poll)
        except Exception:
            pass

    # ---------------- 工具 ----------------

    def t(self, key, default):
        return self.theme.get(key, default)

    def log(self, msg):
        try:
            if self._log:
                self._log(f"[文案中心] {msg}")
        except Exception:
            pass

    def err(self, title, msg):
        self.log(f"错误 {title}: {msg}")
        try:
            self.win.after(0, lambda: messagebox.showerror(title, str(msg), parent=self.win))
        except Exception:
            pass

    def info(self, title, msg):
        try:
            self.win.after(0, lambda: messagebox.showinfo(title, str(msg), parent=self.win))
        except Exception:
            pass

    def _reload_client(self):
        vals = self.db.get_settings(SET_KEYS)
        key = unprotect(vals.get("ai.api_key_enc", ""))
        try:
            temp = float(vals.get("ai.temperature") or DEFAULTS["ai.temperature"])
        except ValueError:
            temp = 0.7
        try:
            maxt = int(vals.get("ai.max_tokens") or DEFAULTS["ai.max_tokens"])
        except ValueError:
            maxt = 4000
        try:
            timeout = int(vals.get("ai.timeout") or DEFAULTS["ai.timeout"])
        except ValueError:
            timeout = 90

        self.client.configure(
            base_url=vals.get("ai.base_url") or DEFAULTS["ai.base_url"],
            api_key=key,
            model=vals.get("ai.model") or DEFAULTS["ai.model"],
            temperature=temp,
            max_tokens=maxt,
            timeout=timeout,
        )

    def _run_async(self, task, on_ok=None, on_err=None, busy_widgets=()):
        """子线程执行 task()，结果回主线程。"""
        if self._busy:
            self.info("提示", "还有任务在执行，请稍候")
            return

        self._busy = True
        for w in busy_widgets:
            try:
                w.configure(state="disabled")
            except Exception:
                pass

        def _finish(ok, payload):
            self._busy = False
            for w in busy_widgets:
                try:
                    w.configure(state="normal")
                except Exception:
                    pass
            try:
                if ok:
                    on_ok and on_ok(payload)
                else:
                    if on_err:
                        on_err(payload)
                    else:
                        self.err("AI 调用失败", payload)
            except Exception as e:
                self.err("界面更新失败", e)

        def _worker():
            # 子线程只做计算，结果丢进队列，绝不碰 Tk
            try:
                result = task()
            except AIError as e:
                self._pending.put((_finish, False, str(e)))
            except Exception as e:
                import traceback
                self.log(traceback.format_exc())
                self._pending.put((_finish, False, f"{type(e).__name__}: {e}"))
            else:
                self._pending.put((_finish, True, result))

        threading.Thread(target=_worker, daemon=True).start()

    # ---------------- 窗口骨架 ----------------

    def _build_window(self):
        self.win = ctk.CTkToplevel(self.parent)
        self.win.title("AI 文案中心")
        self.win.geometry("1280x820")
        self.win.minsize(1100, 700)
        self.win.configure(fg_color=self.t("BG", "#101114"))
        # 宿主窗口被收起时不能 transient：transient 子窗口会跟着父窗口
        # 一起隐藏，而且不会单独出现在任务栏，主窗口一藏就连它也找不到了
        if not self._hide_parent:
            try:
                self.win.transient(self.parent)
            except Exception:
                pass
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)

        self.win.update_idletasks()
        try:
            pw, ph = self.parent.winfo_width(), self.parent.winfo_height()
            px, py = self.parent.winfo_x(), self.parent.winfo_y()
            x = px + max(0, (pw - 1280) // 2)
            y = py + max(0, (ph - 820) // 2)
            self.win.geometry(f"1280x820+{x}+{y}")
        except Exception:
            pass

        # 左侧导航
        nav = ctk.CTkFrame(self.win, width=170, corner_radius=0,
                           fg_color=self.t("CARD", "#1a1d22"))
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)

        ctk.CTkLabel(
            nav, text="AI 文案中心",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(pady=(22, 4))

        self._stat_label = ctk.CTkLabel(
            nav, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), wraplength=150, justify="left",
        )
        self._stat_label.pack(pady=(0, 16))

        for key, label in NAV_ITEMS:
            btn = ctk.CTkButton(
                nav, text=label, anchor="w",
                command=lambda k=key: self._switch(k),
                fg_color="transparent",
                text_color=self.t("SUB", "#8b93a1"),
                hover_color=self.t("HOVER_CARD", "#242830"),
                height=38, corner_radius=8,
                font=self.t("FONT_BODY", ("微软雅黑", 13)),
            )
            btn.pack(fill="x", padx=12, pady=2)
            self._nav_buttons[key] = btn

        ctk.CTkFrame(nav, height=1, fg_color=self.t("INPUT", "#262a32")).pack(
            fill="x", padx=12, pady=14)

        ctk.CTkButton(
            nav, text="刷新统计",
            command=self._refresh_stats,
            fg_color=self.t("INPUT", "#262a32"),
            hover_color=self.t("HOVER_CARD", "#242830"),
            text_color=self.t("SUB", "#8b93a1"),
            height=32, corner_radius=8,
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        ).pack(fill="x", padx=12)

        # 单窗口模式下主窗口被收起了，这里必须给一个明确的回路，
        # 否则用户只能靠右上角的 X，不知道关掉就回去了
        if self._hide_parent:
            ctk.CTkButton(
                nav, text="← 返回裂变工具",
                command=self._on_close,
                fg_color=self.t("ACCENT", "#2dd4bf"),
                hover_color=self.t("HOVER_ACCENT", "#5eead4"),
                text_color="white",
                height=34, corner_radius=8,
                font=self.t("FONT_BODY", ("微软雅黑", 13)),
            ).pack(fill="x", padx=12, pady=(8, 0))

        # 右侧内容区
        self.content = ctk.CTkFrame(self.win, fg_color="transparent")
        self.content.pack(side="left", fill="both", expand=True)

        # 收起宿主窗口放在几何计算之后：位置要照着主窗口算，
        # 藏早了 winfo_x/y 会拿到 0
        if self._hide_parent:
            try:
                self.parent.withdraw()
            except Exception:
                pass
            try:
                self.win.deiconify()
                self.win.lift()
            except Exception:
                pass

        for key, _ in NAV_ITEMS:
            frame = ctk.CTkFrame(self.content, fg_color="transparent")
            self.pages[key] = frame

        # 只建首屏这一页。其余 8 个页面等到第一次点进去才建 ——
        # 9 个页面合计约 1200 个 CTk 控件，全量预构建要占满主线程近 10 秒，
        # 期间界面完全无响应，用户点关闭会被排队，恢复后窗口直接消失，
        # 看起来就像"打开卡死然后自己关掉了"。
        self._ensure_page("library")

        self._refresh_stats()
        self._switch("library")
        self.win.focus_force()

    # 懒加载：key -> 构建方法名
    _PAGE_BUILDERS = {
        "library": "_build_library_page",
        "generate": "_build_generate_page",
        "analyze": "_build_analyze_page",
        "prompts": "_build_prompts_page",
        "products": "_build_products_page",
        "compliance": "_build_compliance_page",
        "golden": "_build_golden_page",
        "history": "_build_history_page",
        "settings": "_build_settings_page",
    }

    def _ensure_page(self, key):
        """确保页面已构建；已建过就直接返回。"""
        if self._pages_built.get(key):
            return
        builder = getattr(self, self._PAGE_BUILDERS[key])
        # 清掉「加载中…」占位，构建代码往同一个容器里 pack
        try:
            for w in self.pages[key].winfo_children():
                w.destroy()
        except Exception:
            pass
        builder()
        self._pages_built[key] = True

    def _on_close(self):
        # 先把宿主窗口放回来，再销毁自己 —— 反过来的话中间有一帧
        # 屏幕上什么窗口都没有，Alt+Tab 会闪一下
        cb = getattr(self, "_on_close_cb", None)
        self._on_close_cb = None
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
        try:
            self.db.close()
        except Exception:
            pass
        CopywritingCenter._instance = None
        try:
            self.win.destroy()
        except Exception:
            pass

    def _switch(self, key):
        # 首次进入的页面：先画一个「加载中」再构建，
        # 免得点一下导航就白屏卡住，用户以为又死机了
        if not self._pages_built.get(key):
            try:
                ctk.CTkLabel(
                    self.pages[key], text="加载中…",
                    font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
                    text_color=self.t("SUB", "#8b93a1"),
                ).pack(pady=60)
                for k, frame in self.pages.items():
                    if k == key:
                        frame.pack(fill="both", expand=True)
                    else:
                        frame.pack_forget()
                self.win.update_idletasks()
            except Exception:
                pass
            self._ensure_page(key)

        for k, btn in self._nav_buttons.items():
            active = (k == key)
            try:
                btn.configure(
                    fg_color=self.t("ACCENT", "#2dd4bf") if active else "transparent",
                    text_color="white" if active else self.t("SUB", "#8b93a1"),
                )
            except Exception:
                pass

        for k, frame in self.pages.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

        self._current_page = key

        if key == "library":
            self._refresh_filter_options()
            self._refresh_library()
        elif key == "analyze":
            self._refresh_analyze_options()
        elif key == "prompts":
            self._refresh_prompts()
        elif key == "compliance":
            self._load_compliance_into_ui()
        elif key == "golden":
            self._refresh_golden_list()
        elif key == "history":
            self._refresh_history()
        elif key == "settings":
            self._load_settings_into_ui()
        elif key == "generate":
            self._refresh_generate_options()
            self._refresh_compliance_tip()
            self._refresh_golden_tip()

    def _refresh_stats(self):
        try:
            s = self.db.stats()
            mode = "DPAPI 加密" if is_secure() else "降级存储"
            self._stat_label.configure(
                text=f"文案 {s['total']} 条\n已拆解 {s['analyzed']} 条\n"
                     f"被引用 {s['referenced']} 次\nKey：{mode}"
            )
        except Exception:
            pass

    # ---------------- 通用控件辅助 ----------------

    def _label(self, parent, text):
        return ctk.CTkLabel(
            parent, text=text,
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        )

    def _entry(self, parent, placeholder="", width=200):
        return ctk.CTkEntry(
            parent, placeholder_text=placeholder, width=width, height=32,
            fg_color=self.t("INPUT", "#262a32"),
            border_color=self.t("BORDER", "#333942"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
        )

    def _combo(self, parent, values, width=160, command=None, height=32):
        return ctk.CTkComboBox(
            parent, values=values or [""], width=width, height=height,
            fg_color=self.t("INPUT", "#262a32"),
            border_color=self.t("BORDER", "#333942"),
            button_color=self.t("INPUT", "#262a32"),
            button_hover_color=self.t("HOVER_INPUT", "#2f343d"),
            dropdown_fg_color=self.t("CARD", "#1a1d22"),
            dropdown_hover_color=self.t("HOVER_CARD", "#242830"),
            dropdown_text_color=self.t("TEXT", "#ffffff"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
            command=command,
        )

    def _button(self, parent, text, command, *, accent=False, width=90, height=34):
        return ctk.CTkButton(
            parent, text=text, command=command, width=width, height=height,
            fg_color=self.t("ACCENT", "#2dd4bf") if accent else self.t("INPUT", "#262a32"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4") if accent else self.t("HOVER_CARD", "#242830"),
            text_color="white" if accent else self.t("SUB", "#8b93a1"),
            corner_radius=8, font=self.t("FONT_BODY", ("微软雅黑", 13)),
        )

    def _textbox(self, parent, height=200):
        return ctk.CTkTextbox(
            parent, height=height,
            fg_color=self.t("INPUT", "#262a32"),
            border_color=self.t("BORDER", "#333942"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
            corner_radius=8, wrap="word",
        )

    # ---- 可输入 + 显式下拉按钮 ----

    def _combo_picker(self, parent, values, width=300, height=32,
                      command=None, btn_text="选择", btn_width=58):
        """返回 (控件, 控件) —— 同一个对象既是容器也是取值控件。

        统一用 _Picker：只有一个「选择」按钮，点它弹出候选面板，
        同时保留手动输入新值的能力。
        """
        p = _Picker(
            parent, values=values, width=width, height=height,
            command=command, theme=self.theme,
            btn_text=btn_text, btn_width=btn_width,
        )
        return p, p

    def _popup_combo(self, combo):
        """兼容旧调用：弹出候选面板。"""
        try:
            combo._popup()
        except Exception:
            pass

    def _fix_wheel_scroll(self, scrollable):
        """按「鼠标位置」判断的滚轮兜底绑定（双通道加固版）。

        Windows 上滚轮事件发给**焦点控件**而不是鼠标下方的控件；
        CTk 5.2.2 自带的 bind_all 只在焦点位于滚动区内部时才滚动，
        所以焦点停在别的页面/按钮上时，鼠标悬停在滚动区里也滚不动。

        除此之外还有一个隐蔽的坑：宿主程序（裂变工具主界面）早期
        用过「Enter 时 bind_all / Leave 时 unbind_all」的滚轮模式，
        unbind_all 会把 all 标签上**所有**滚轮绑定连锅端（包括 CTk
        原生和这里的兜底），导致滚轮永久失效。因此这里把同一个
        handler 挂到两个通道：

          1) 文案中心窗口的 toplevel 绑定 —— unbind_all 清不掉；
          2) all 标签绑定 —— 事件落到应用内其他窗口时也能兜住。

        同一个事件（event.serial 相同）只处理一次，避免双通道双滚。

        处理规则：
          - 焦点在本滚动区内、且 CTk 原生绑定还活着 → 让 CTk 滚；
          - 焦点在本滚动区内、但 CTk 原生绑定已被清掉 → 自己滚；
          - 指针悬停在本滚动区可视视口内（且不在弹出面板等别的
            顶层窗口上）→ 自己滚。
        """
        try:
            canvas = scrollable._parent_canvas
        except AttributeError:
            return

        win = scrollable.winfo_toplevel()
        # 每个窗口一份「已处理事件」标记，双通道去重用
        if not hasattr(win, "_wheel_fix_serial"):
            win._wheel_fix_serial = None

        def _inside(node):
            while node is not None:
                if node is canvas or node is scrollable:
                    return True
                node = getattr(node, "master", None)
            return False

        def _ctk_wheel_alive():
            """CTk 原生滚轮绑定是否还挂在 all 标签上。

            查不到就当它活着 —— 宁可少兜一次，也别双滚。"""
            try:
                return "_mouse_wheel_all" in str(
                    win.tk.call("bind", "all", "<MouseWheel>"))
            except Exception:
                return True

        def _pointer_over():
            try:
                # 指针若落在别的顶层窗口上（筛选下拉的弹出面板、
                # 主工具窗口），不抢事件，让那个窗口自己处理。
                # winfo_containing 在被其他进程遮挡时会返回 None，
                # 此时退回包围盒判断（老行为）。
                try:
                    w = win.winfo_containing(_pointer_over.px, _pointer_over.py)
                except Exception:
                    w = None
                if w is not None and w.winfo_toplevel() is not win:
                    return False
                # 用 canvas（可视视口）而不是内层 frame 判断：
                # 内层 frame 高度是全部内容高度，会把窗口外也圈进来
                x0, y0 = canvas.winfo_rootx(), canvas.winfo_rooty()
                x1 = x0 + canvas.winfo_width()
                y1 = y0 + canvas.winfo_height()
                return (x0 <= _pointer_over.px <= x1
                        and y0 <= _pointer_over.py <= y1)
            except Exception:
                return False

        def _on_wheel(event):
            try:
                serial = getattr(event, "serial", None)
                if serial is not None and serial == win._wheel_fix_serial:
                    return  # 同一事件的第二通道，已处理过
                if _inside(event.widget):
                    if _ctk_wheel_alive():
                        return  # CTk 原生会滚，避免双滚
                    # CTk 绑定被清掉了：自己滚（与 CTk 语义一致，
                    # 焦点在哪个滚动区就滚哪个）
                else:
                    _pointer_over.px = getattr(event, "x_root", -1)
                    _pointer_over.py = getattr(event, "y_root", -1)
                    if not _pointer_over():
                        return
                win._wheel_fix_serial = serial
                if canvas.yview() != (0.0, 1.0):
                    canvas.yview("scroll", -int(event.delta / 6), "units")
            except Exception:
                pass

        _pointer_over.px = -1
        _pointer_over.py = -1

        # 挂在控件上，冒烟测试可以直接调它验证行为
        scrollable._wheel_fix_handler = _on_wheel
        try:
            win.bind("<MouseWheel>", _on_wheel, add="+")
            win.bind_all("<MouseWheel>", _on_wheel, add="+")
        except Exception:
            pass

    def _recent_values(self, col: str) -> list:
        """最近手动输入过的值，避免创作时输过一次、下次还得重打。"""
        try:
            raw = self.db.get_setting("ui.recent_values", "")
            obj = json.loads(raw) if raw else {}
            return list((obj or {}).get(col, []))
        except Exception:
            return []

    def _remember_value(self, col: str, value: str) -> None:
        """记住一个新输入的值，供所有下拉候选使用。"""
        value = (value or "").strip()
        if not value:
            return
        # 项目列按归一化后的名字记，避免「示例产品礼盒」又混进候选里
        if col == "project":
            value = normalize_project(value)
            if not value:
                return
        try:
            raw = self.db.get_setting("ui.recent_values", "")
            obj = json.loads(raw) if raw else {}
            if not isinstance(obj, dict):
                obj = {}
            lst = obj.get(col, [])
            if value in lst:
                lst.remove(value)
            lst.insert(0, value)
            obj[col] = lst[:30]
            self.db.set_setting("ui.recent_values",
                                json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    def _merged_values(self, preset, col):
        out = list(preset or [])
        try:
            for v in self.db.all_values(col):
                if v and v not in out:
                    out.append(v)
        except Exception:
            pass
        for v in self._recent_values(col):
            if col == "project":
                # 老的「最近输入」里可能存过变体写法，展示前归一化去重
                v = normalize_project(v)
            if v and v not in out:
                out.append(v)
        return out

    # =========================================================
    # 页面 1：文案库
    # =========================================================

    def _build_library_page(self):
        p = self.pages["library"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 8))

        ctk.CTkLabel(
            head, text="文案库",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")

        self._button(head, "新增文案", self._open_editor_new, accent=True, width=100).pack(
            side="right", padx=(8, 0))
        self._button(head, "全部", lambda: self._reset_filters(), width=60).pack(side="right")

        # 筛选行
        bar = ctk.CTkFrame(p, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        bar.pack(fill="x", padx=22, pady=(0, 10))

        r1 = ctk.CTkFrame(bar, fg_color="transparent")
        r1.pack(fill="x", padx=14, pady=12)

        self.lib_kw = self._entry(
            r1, "输入内容关键词搜索正文（回车或点搜索）", width=250)
        self.lib_kw.pack(side="left", padx=(0, 10))
        self.lib_kw.bind("<Return>", lambda e: self._refresh_library())

        self._button(r1, "搜索", self._refresh_library, width=64).pack(side="left", padx=(0, 16))

        for text, attr, col in (
            ("项目", "lib_project", "project"),
            ("类型", "lib_type", "copy_type"),
            ("机制", "lib_mechanism", "mechanism"),
        ):
            self._label(r1, text).pack(side="left", padx=(0, 4))
            crow, cb = self._combo_picker(
                r1, [""], width=160, btn_text="▼", btn_width=34,
                command=lambda _=None: self._refresh_library(),
            )
            cb.set("")
            crow.pack(side="left", padx=(0, 12))
            setattr(self, attr, cb)

        self.lib_count = ctk.CTkLabel(
            r1, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        )
        self.lib_count.pack(side="right")

        # 第二行筛选：等级 / 归属 / 品牌 / 行业 / 收藏
        # （等级和收藏从第一行挪下来：第一行内容约 1200px，
        #   窗口压到 minsize 1100 时会把右侧控件挤出可视区）
        r2 = ctk.CTkFrame(bar, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=(0, 12))

        self._label(r2, "等级").pack(side="left", padx=(0, 4))
        crow_hot, self.lib_hot = self._combo_picker(
            r2, [""] + [label for label, _v in HOT_LEVELS],
            width=120, btn_text="▼", btn_width=34,
            command=lambda _=None: self._refresh_library(),
        )
        self.lib_hot.set("")
        crow_hot.pack(side="left", padx=(0, 12))

        for text, attr in (
            ("归属", "lib_scope"), ("品牌", "lib_brand"), ("行业", "lib_industry"),
        ):
            self._label(r2, text).pack(side="left", padx=(0, 4))
            crow, cb = self._combo_picker(
                r2, [""], width=160, btn_text="▼", btn_width=34,
                command=lambda _=None: self._refresh_library(),
            )
            cb.set("")
            crow.pack(side="left", padx=(0, 12))
            setattr(self, attr, cb)

        self.lib_fav = ctk.CTkCheckBox(
            r2, text="只看收藏", command=self._refresh_library,
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("SUB", "#8b93a1"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.lib_fav.pack(side="left")

        self.lib_list = ctk.CTkScrollableFrame(
            p, fg_color="transparent",
            scrollbar_button_color=self.t("INPUT", "#262a32"),
            scrollbar_button_hover_color=self.t("HOVER_INPUT", "#2f343d"),
        )
        self.lib_list.pack(fill="both", expand=True, padx=18, pady=(0, 18))
        self._fix_wheel_scroll(self.lib_list)

        # 必须调用：否则筛选下拉只有空串一项
        self._refresh_filter_options()

    def _refresh_filter_options(self):
        """把预设值 + 库里已有的值填进筛选下拉（保留当前选中项）。

        注意必须 silent=True：这里只是回填候选值，不该触发筛选刷新。
        真正的列表刷新由调用方在最后统一做一次。
        """
        for attr, preset, col in (
            ("lib_project", PRESET_PROJECTS, "project"),
            ("lib_type", PRESET_TYPES, "copy_type"),
            ("lib_mechanism", PRESET_MECHANISMS, "mechanism"),
            ("lib_scope", PRESET_SCOPES, "scope"),
            ("lib_brand", None, "brand"),
            ("lib_industry", None, "industry"),
        ):
            cb = getattr(self, attr, None)
            if cb is None:
                continue
            cur = cb.get()
            cb.configure(values=[""] + self._merged_values(preset, col))
            cb.set(cur or "", silent=True)

    def _reset_filters(self):
        self.lib_kw.delete(0, "end")
        self.lib_fav.deselect()
        for attr in ("lib_project", "lib_type", "lib_mechanism", "lib_hot",
                     "lib_scope", "lib_brand", "lib_industry"):
            getattr(self, attr).set("", silent=True)
        self._refresh_filter_options()
        self._refresh_library(force=True)

    def _refresh_library(self, force=False):
        """重建文案列表。

        force=False 时：筛选条件与上次完全一致 → 直接复用现有卡片。
        卡片渲染是全应用最贵的一步（每张约 30ms，全在 CTk 控件创建上），
        以前一次打开要重复渲染十几轮，现在只渲染该渲染的。

        页面不可见时只做失效标记，等切回来再真正重建，
        避免在后台给一个看不见的页面白做几百毫秒的活。
        """
        if getattr(self, "lib_list", None) is None:
            return  # library 页还没建（懒加载），没什么可刷的

        kw = self.lib_kw.get().strip()
        project = self.lib_project.get().strip()
        ctype = self.lib_type.get().strip()
        mech = self.lib_mechanism.get().strip()
        hot_text = self.lib_hot.get().strip()
        hot = dict(HOT_LEVELS).get(hot_text) if hot_text else None
        scope = self.lib_scope.get().strip()
        brand = self.lib_brand.get().strip()
        industry = self.lib_industry.get().strip()
        fav = bool(self.lib_fav.get())

        # db.version 参与指纹：任何增删改都会让它变化，
        # 这样"在别的页面入库后切回文案库"也能自动看到新内容，
        # 不依赖每个调用点都记得手动刷新一次。
        sig = (kw, project, ctype, mech, hot, scope, brand, industry, fav,
               getattr(self.db, "version", 0))
        if not force and sig == getattr(self, "_lib_sig", None):
            return

        if self._current_page != "library":
            self._lib_sig = None  # 标脏，切回本页时再重建
            return

        self._lib_sig = sig

        for w in self.lib_list.winfo_children():
            w.destroy()

        rows, total = self.db.list_copies(
            keyword=kw, project=project or None, copy_type=ctype or None,
            mechanism=mech or None, favorite=True if self.lib_fav.get() else None,
            hot=hot, scope=scope or None, brand=brand or None,
            industry=industry or None, limit=200, order="created_desc",
        )
        self._lib_rows = rows
        self.lib_count.configure(text=f"共 {total} 条" + ("（显示前 200）" if total > 200 else ""))

        if not rows:
            ctk.CTkLabel(
                self.lib_list, text="暂无文案。点右上角「新增文案」，或去「AI 入库」粘贴爆款自动拆解。",
                font=self.t("FONT_BODY", ("微软雅黑", 13)),
                text_color=self.t("SUB", "#8b93a1"),
            ).pack(pady=60)
            return

        for row in rows:
            self._render_copy_card(row)

    def _render_copy_card(self, row):
        card = ctk.CTkFrame(
            self.lib_list, fg_color=self.t("CARD", "#1a1d22"),
            corner_radius=10, border_width=1,
            border_color=self.t("BORDER", "#333942"),
        )
        card.pack(fill="x", padx=6, pady=5)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(11, 4))

        # 归属只在非「自家」时展示，避免每张卡片都顶一个"自家"的噪音
        scope_txt = row.get("scope") or ""
        meta_parts = []
        if scope_txt and scope_txt != "自家":
            meta_parts.append(scope_txt)
        meta_parts += [x for x in (
            row.get("project"),
            row.get("mechanism"), row.get("copy_type"),
        ) if x]
        meta = "｜".join(meta_parts) or "未分类"
        extra = "、".join(x for x in (row.get("brand"), row.get("industry")) if x)
        if extra:
            meta += f"（{extra}）"

        ctk.CTkLabel(
            top, text=meta,
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("ACCENT", "#2dd4bf"),
        ).pack(side="left")

        try:
            hot = int(row.get("rating", 0) or 0)
        except (TypeError, ValueError):
            hot = 0
        if hot in HOT_LABELS and hot > 0:
            ctk.CTkLabel(
                top, text=HOT_LABELS[hot],
                font=("微软雅黑", 12, "bold"),
                text_color=HOT_COLORS[hot],
            ).pack(side="left", padx=(10, 0))

        if row.get("is_favorite"):
            ctk.CTkLabel(
                top, text="收藏",
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color="#f59e0b",
            ).pack(side="left", padx=(10, 0))

        if row.get("use_count"):
            ctk.CTkLabel(
                top, text=f"被引用 {row['use_count']} 次",
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color=self.t("SUB", "#8b93a1"),
            ).pack(side="left", padx=(10, 0))

        ctk.CTkLabel(
            top, text=(row.get("created_at") or "")[:16],
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        ).pack(side="right")

        body = ctk.CTkLabel(
            card, text=_short(row.get("content", ""), 120),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
            text_color=self.t("TEXT", "#ffffff"),
            anchor="w", justify="left", wraplength=900,
        )
        body.pack(fill="x", padx=14, pady=(2, 4))

        if row.get("structure"):
            ctk.CTkLabel(
                card, text="结构：" + _short(row.get("structure"), 110),
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color=self.t("SUB", "#8b93a1"),
                anchor="w", justify="left", wraplength=900,
            ).pack(fill="x", padx=14, pady=(0, 4))

        if row.get("tags"):
            ctk.CTkLabel(
                card, text="标签：" + _short(row.get("tags"), 90),
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color="#22d3ee", anchor="w", justify="left", wraplength=900,
            ).pack(fill="x", padx=14, pady=(0, 8))

        ops = ctk.CTkFrame(card, fg_color="transparent")
        ops.pack(fill="x", padx=12, pady=(0, 10))

        cid = row["id"]
        self._button(ops, "查看", lambda c=cid: self._view_copy(c), width=58, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "编辑", lambda c=cid: self._open_editor(c), width=58, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "收藏", lambda c=cid: self._toggle_fav(c), width=58, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "仿写这条", lambda c=cid: self._rewrite_copy(c), width=88, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "AI 重新拆解", lambda c=cid: self._reanalyze(c), width=96, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "删除", lambda c=cid: self._delete_copy(c), width=58, height=28).pack(side="right")

    def _toggle_fav(self, cid):
        self.db.toggle_favorite(cid)
        self._refresh_library(force=True)

    def _delete_copy(self, cid):
        if not messagebox.askyesno("确认删除", "删除后不可恢复，确定删除这条文案？", parent=self.win):
            return
        self.db.delete_copy(cid)
        self._refresh_library(force=True)
        self._refresh_stats()

    def _rewrite_copy(self, cid):
        """单条仿写：跳到创作页，参考锁定为这一条（只它一个，不自动掺别的）。"""
        row = self.db.get_copy(cid)
        if not row:
            return
        # 页面是懒加载的：没进过创作页时 gen_* 控件还不存在，
        # 这里直接 set 会 AttributeError，先确保页面已建
        self._ensure_page("generate")
        # 取消上一次的锁定，换成这条
        self._rewrite_ref_id = cid
        self._rewrite_title = (row.get("title") or "").strip() or \
            (row.get("content") or "").strip()[:16]
        if row.get("project"):
            self.gen_project.set(row["project"])
            self.gen_product.set(row["project"])
        if row.get("copy_type"):
            self.gen_type.set(row["copy_type"])
        if row.get("mechanism"):
            self.gen_mechanism.set(row["mechanism"])
        if row.get("scope"):
            self.gen_scope.set(row["scope"])
        # 参考必须开着，锁定的参考才有意义
        self.gen_use_ref.select()
        self._switch("generate")
        self._update_rewrite_hint()
        self.gen_req.focus()

    def _update_rewrite_hint(self):
        """创作页提示当前锁定的是哪条文案（顶部横幅 + 参考数量旁小字）。"""
        try:
            cid = getattr(self, "_rewrite_ref_id", None)
            banner = getattr(self, "gen_rewrite_banner", None)
            if cid:
                title = getattr(self, "_rewrite_title", "") or f"#{cid}"
                if banner is not None:
                    self.gen_rewrite_label.configure(
                        text=f"已锁定参考，只仿写这一条：\n《{title}》\n"
                             f"（点「开始 AI 创作」生效，生成一次后自动解除）")
                    banner.pack(fill="x", pady=(0, 8),
                                before=self._gen_first_section)
                self.gen_ref_hint.configure(
                    text=f"已锁定：只参考《{title}》，参考数量不生效",
                    text_color="#f59e0b",
                )
            else:
                if banner is not None:
                    banner.pack_forget()
                self.gen_ref_hint.configure(
                    text="参考文案按「参考范围」自动挑选", text_color=self.t("SUB", "#8b93a1"),
                )
        except Exception:
            pass

    def _clear_rewrite_ref(self):
        self._rewrite_ref_id = None
        self._update_rewrite_hint()

    def _reanalyze(self, cid):
        row = self.db.get_copy(cid)
        if not row:
            return
        ok, why = self.client.is_ready()
        if not ok:
            self.err("AI 未配置", why + "\n请先到「AI 设置」填写并测试连接")
            self._switch("settings")
            return

        def task():
            return analyze_copy(
                self.client, row.get("content", ""),
                known_product=row.get("project", ""),
                prompt_manager=self.pm,
            )

        def done(result):
            data = merge_into_copy(result, row)
            self.db.update_copy(cid, data)
            self._refresh_library(force=True)
            self._refresh_stats()
            self.info("拆解完成", "已更新这条文案的结构化字段")

        self._run_async(task, on_ok=done)

    def _view_copy(self, cid):
        row = self.db.get_copy(cid)
        if not row:
            return
        dlg = ctk.CTkToplevel(self.win)
        dlg.title("文案详情")
        dlg.geometry("720x560")
        dlg.configure(fg_color=self.t("BG", "#101114"))
        dlg.transient(self.win)

        box = self._textbox(dlg, height=380)
        box.pack(fill="both", expand=True, padx=18, pady=18)

        lines = [row.get("content", ""), "", "─" * 40]
        fields = [
            ("项目", "project"), ("品牌", "brand"),
            ("行业", "industry"), ("平台", "platform"), ("文案类型", "copy_type"),
            ("核心机制", "mechanism"), ("风格", "style"), ("钩子", "hook"),
            ("结构", "structure"), ("卖点", "selling_points"),
            ("目标人群", "target_audience"), ("情绪曲线", "emotion_curve"),
            ("行动号召", "cta"), ("标签", "tags"), ("来源", "source"),
        ]
        for label, key in fields:
            if row.get(key):
                lines.append(f"{label}：{row[key]}")
        hot = int(row.get("rating", 0) or 0)
        lines.append(f"爆款标签：{HOT_LABELS.get(hot, '普通')}")
        if row.get("scope"):
            lines.append(f"归属：{row['scope']}")
        lines.append(f"被引用：{row.get('use_count', 0)} 次")
        lines.append(f"创建：{row.get('created_at', '')}")

        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")

        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(fill="x", padx=18, pady=(0, 16))
        self._button(bar, "复制正文",
                     lambda: self._copy_text(row.get("content", "")), width=90).pack(side="left")
        self._button(bar, "关闭", dlg.destroy, width=90).pack(side="right")

    def _copy_text(self, text):
        try:
            self.win.clipboard_clear()
            self.win.clipboard_append(text or "")
            self.info("已复制", "文案正文已复制到剪贴板")
        except Exception as e:
            self.err("复制失败", e)

    # ---------------- 文案编辑器 ----------------

    def _open_editor_new(self):
        self._open_editor(None)

    def _open_editor(self, cid=None, prefilled=None):
        row = self.db.get_copy(cid) if cid else (prefilled or {})

        # 同一个编辑器不重复打开，避免开出好几个一模一样的窗口
        if getattr(self, "_editor_win", None) is not None:
            try:
                if self._editor_win.winfo_exists():
                    self._editor_win.lift()
                    self._editor_win.focus_force()
                    return
            except Exception:
                self._editor_win = None

        dlg = ctk.CTkToplevel(self.win)
        dlg.title("编辑文案" if cid else "新增文案")
        dlg.geometry("900x760")
        dlg.configure(fg_color=self.t("BG", "#101114"))
        dlg.transient(self.win)
        # 不用 grab_set：它会锁死输入，导致选项面板等浮层全部点不动
        dlg.lift()
        self._editor_win = dlg
        dlg.protocol("WM_DELETE_WINDOW", lambda: self._close_editor(dlg))

        ctk.CTkLabel(
            dlg,
            text="下拉框可直接输入新值，项目 / 产品 / 机制会自动记住，下次出现在候选里",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w",
        ).pack(anchor="w", padx=20, pady=(14, 0))

        ctk.CTkLabel(
            dlg, text="文案正文 *",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        ).pack(anchor="w", padx=20, pady=(10, 2))

        content = self._textbox(dlg, height=170)
        content.pack(fill="x", padx=20, pady=(0, 10))
        content.insert("1.0", row.get("content", ""))

        grid = ctk.CTkScrollableFrame(dlg, fg_color="transparent", height=330)
        grid.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        self._fix_wheel_scroll(grid)

        entries = {}
        spec = [
            ("项目", "project", "combo", PRESET_PROJECTS),
            ("文案类型", "copy_type", "combo", PRESET_TYPES),
            ("核心机制", "mechanism", "combo", PRESET_MECHANISMS),
            ("平台", "platform", "combo", PRESET_PLATFORMS),
            ("归属", "scope", "combo", PRESET_SCOPES),
            ("品牌", "brand", "combo", []),
            ("行业", "industry", "combo", []),
            ("风格", "style", "entry", None),
            ("钩子", "hook", "entry", None),
            ("标签", "tags", "entry", None),
            ("卖点", "selling_points", "entry", None),
            ("目标人群", "target_audience", "entry", None),
            ("情绪曲线", "emotion_curve", "entry", None),
            ("行动号召", "cta", "entry", None),
            ("来源", "source", "entry", None),
        ]

        for i, (label, key, kind, preset) in enumerate(spec):
            r, c = divmod(i, 2)
            cell = ctk.CTkFrame(grid, fg_color="transparent")
            cell.grid(row=r, column=c, sticky="ew", padx=(0, 14), pady=5)
            grid.grid_columnconfigure(c, weight=1)

            self._label(cell, label).pack(anchor="w")
            if kind == "combo":
                # 首项留空，方便把字段清空；带显式下拉按钮
                crow, w = self._combo_picker(
                    cell, [""] + self._merged_values(preset, key), width=390)
                # 归属是三值逻辑，新增时给个明确默认值，别存一列空串
                w.set(row.get(key, "") or ("自家" if key == "scope" else ""))
                crow.pack(fill="x")
            else:
                w = self._entry(cell, width=390)
                w.insert(0, row.get(key, "") or "")
                w.pack(fill="x")
            entries[key] = w

        self._label(grid, "结构（用 → 连接，这是 AI 仿写时最重要的字段）").grid(
            row=99, column=0, columnspan=2, sticky="w", pady=(10, 2))
        struct = self._textbox(grid, height=70)
        struct.grid(row=100, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        struct.insert("1.0", row.get("structure", "") or "")

        # 底部：评分 / 收藏 / 保存
        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=(0, 18))

        self._label(bar, "爆款等级").pack(side="left", padx=(0, 6))
        rating = ctk.CTkComboBox(
            bar, values=[label for label, _v in HOT_LEVELS],
            width=90, height=32,
            fg_color=self.t("INPUT", "#262a32"),
            border_color=self.t("BORDER", "#333942"),
            button_color=self.t("INPUT", "#262a32"),
            dropdown_fg_color=self.t("CARD", "#1a1d22"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
        )
        try:
            cur_rating = int(row.get("rating", 0) or 0)
        except (TypeError, ValueError):
            cur_rating = 0
        rating.set(HOT_LABELS.get(cur_rating, "普通"))
        rating.pack(side="left", padx=(0, 18))

        fav_var = tk.IntVar(value=int(row.get("is_favorite", 0) or 0))
        ctk.CTkCheckBox(
            bar, text="收藏", variable=fav_var,
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("SUB", "#8b93a1"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        ).pack(side="left")

        def _save():
            text = content.get("1.0", "end").strip()
            if not text:
                messagebox.showwarning("缺少内容", "文案正文不能为空", parent=dlg)
                return

            data = {"content": text}
            for key, w in entries.items():
                try:
                    data[key] = w.get().strip()
                except Exception:
                    data[key] = ""
            data["structure"] = struct.get("1.0", "end").strip()
            data["rating"] = dict(HOT_LEVELS).get(rating.get().strip(), 0)
            data["is_favorite"] = int(fav_var.get())
            data["analyzed"] = 1 if data.get("structure") or data.get("mechanism") else 0
            if not data.get("project"):
                data["project"] = "通用"
            if not data.get("scope"):
                data["scope"] = "自家"
            # 产品分类已并入项目：product 与 project 同步，旧数据不受影响
            data["product"] = data["project"]

            # 查重：与库里其他文案完全一致时让用户决定（编辑现有文案除外）
            dup = self.db.find_dup_level(data.get("content", ""), exclude_id=cid)
            if dup.get("level") == "exact":
                title = dup.get("title") or _short(dup.get("content_preview", ""), 16)
                if not messagebox.askyesno(
                        "疑似重复",
                        f"库里已有完全相同的文案：\n\n《{title}》（#{dup['id']}）\n\n"
                        "仍要保存这一条吗？",
                        parent=dlg):
                    return
            elif dup.get("level") == "fuzzy":
                title = dup.get("title") or _short(dup.get("content_preview", ""), 16)
                pct = int(round(dup["similarity"] * 100))
                if not messagebox.askyesno(
                        "文案高度相似",
                        f"这条文案与库里《{title}》（#{dup['id']}）"
                        f"相似度 {pct}%：\n\n"
                        f"  已有：{dup.get('content_preview','')}\n"
                        f"  本次：{_short(data.get('content',''), 40)}\n\n"
                        "仍要保存吗？",
                        parent=dlg):
                    return

            try:
                if cid:
                    self.db.update_copy(cid, data)
                else:
                    self.db.add_copy(data)
            except Exception as e:
                self.err("保存失败", e)
                return

            self._close_editor(dlg)
            self._refresh_library(force=True)
            self._refresh_filter_options()
            self._refresh_stats()
            self.info("已保存", f"文案已{'更新' if cid else '新增'}到文案库")

        self._button(bar, "保存", _save, accent=True, width=100).pack(side="right", padx=(8, 0))
        self._button(bar, "取消", lambda: self._close_editor(dlg),
                     width=80).pack(side="right")

    def _close_editor(self, dlg):
        """关掉编辑器窗口并清掉单例引用。

        注意这个方法只能定义在编辑器构建代码之后 —— 中间插一个方法定义，
        Python 会因为缩进把后面的构建代码吞进这个方法体里。
        """
        try:
            dlg.destroy()
        except Exception:
            pass
        if getattr(self, "_editor_win", None) is dlg:
            self._editor_win = None

    # =========================================================
    # 页面 2：AI 创作
    # =========================================================

    def _build_generate_page(self):
        p = self.pages["generate"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="AI 创作",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")

        body = ctk.CTkFrame(p, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))

        left = ctk.CTkFrame(body, width=430, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)

        right = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        right.pack(side="left", fill="both", expand=True, padx=(14, 0))

        # ---- 左：参数 ----
        # 参数拆成两组后数量翻倍，改用滚动容器，小屏也不会被裁掉
        form = ctk.CTkScrollableFrame(
            left, fg_color="transparent",
            scrollbar_button_color=self.t("INPUT", "#262a32"),
            scrollbar_button_hover_color=self.t("HOVER_INPUT", "#2f343d"),
        )
        form.pack(fill="both", expand=True, padx=16, pady=14)
        self._fix_wheel_scroll(form)

        def _section(text):
            lbl = ctk.CTkLabel(
                form, text=text,
                font=self.t("FONT_TITLE", ("微软雅黑", 14, "bold")),
                text_color=self.t("ACCENT", "#2dd4bf"), anchor="w",
            )
            lbl.pack(anchor="w", pady=(6, 4))
            return lbl

        ctk.CTkLabel(
            form,
            text="「参考范围」只管从库里挑哪些文案喂给 AI；「输出方向」管写出来的"
                 "文案给哪个产品、投哪个平台。留空 = 自动档，由 AI 自行判断。",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
            anchor="w", justify="left", wraplength=390,
        ).pack(anchor="w", pady=(0, 8))

        # 单条仿写的锁定横幅：平时隐藏，点了「仿写这条」才出现
        self.gen_rewrite_banner = ctk.CTkFrame(
            form, fg_color="transparent", corner_radius=8,
            border_width=1, border_color="#f59e0b",
        )
        brow = ctk.CTkFrame(self.gen_rewrite_banner, fg_color="transparent")
        brow.pack(fill="x", padx=10, pady=8)
        self.gen_rewrite_label = ctk.CTkLabel(
            brow, text="", anchor="w", justify="left", wraplength=300,
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color="#f59e0b",
        )
        self.gen_rewrite_label.pack(side="left", fill="x", expand=True)
        self._button(
            brow, "解除锁定", self._clear_rewrite_ref, width=76, height=26,
        ).pack(side="right", padx=(8, 0))
        # pack/pack_forget 由 _update_rewrite_hint 控制

        # ---- 参考范围 ----
        # 记住锚点：锁定横幅要用 before= 这个标签插到它上面
        self._gen_first_section = _section("① 参考范围（学谁）")

        self._label(form, "参考项目（留空 = 全部项目）").pack(anchor="w", pady=(0, 2))
        _row, self.gen_project = self._combo_picker(form, PRESET_PROJECTS, width=390)
        self.gen_project.set("")
        _row.pack(anchor="w", pady=(0, 10))

        refrow = ctk.CTkFrame(form, fg_color="transparent")
        refrow.pack(fill="x", pady=(0, 10))
        for text, attr, preset, col in (
            ("参考归属", "gen_scope", PRESET_SCOPES, "scope"),
        ):
            cell = ctk.CTkFrame(refrow, fg_color="transparent")
            cell.pack(side="left", padx=(0, 10))
            self._label(cell, text).pack(anchor="w")
            _row, cb = self._combo_picker(cell, preset, width=188)
            cb.set("")
            _row.pack(anchor="w")
            setattr(self, attr, cb)

        self.gen_use_ref = ctk.CTkCheckBox(
            form, text="自动从数据库挑选参考文案",
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("SUB", "#8b93a1"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.gen_use_ref.select()
        self.gen_use_ref.pack(anchor="w", pady=(0, 6))

        refline = ctk.CTkFrame(form, fg_color="transparent")
        refline.pack(fill="x", pady=(0, 4))
        self._label(refline, "参考数量").pack(side="left", padx=(0, 8))
        _row, self.gen_ref_count = self._combo_picker(
            refline, [str(i) for i in (0, 3, 5, 8, 10, 15, 20)], width=150)
        self.gen_ref_count.set("5")
        _row.pack(side="left")

        self.gen_ref_hint = ctk.CTkLabel(
            form, text="参考文案按「参考范围」自动挑选",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
            wraplength=380,
        )
        self.gen_ref_hint.pack(anchor="w", pady=(0, 8))

        # ---- 输出方向 ----
        _section("② 输出方向（写成什么样）")

        self._label(form, "输出产品（即产品线，留空 = 自动档）").pack(anchor="w", pady=(0, 2))
        _row, self.gen_product = self._combo_picker(form, PRESET_PROJECTS, width=390)
        self.gen_product.set("")
        _row.pack(anchor="w", pady=(0, 10))

        row1 = ctk.CTkFrame(form, fg_color="transparent")
        row1.pack(fill="x", pady=(0, 10))
        for text, attr, preset, col in (
            ("文案类型", "gen_type", PRESET_TYPES, "copy_type"),
            ("核心机制", "gen_mechanism", PRESET_MECHANISMS, "mechanism"),
        ):
            cell = ctk.CTkFrame(row1, fg_color="transparent")
            cell.pack(side="left", padx=(0, 10))
            self._label(cell, text).pack(anchor="w")
            _row, cb = self._combo_picker(cell, preset, width=188)
            cb.set("")
            _row.pack(anchor="w")
            setattr(self, attr, cb)

        row2 = ctk.CTkFrame(form, fg_color="transparent")
        row2.pack(fill="x", pady=(0, 10))
        for text, attr, preset, col in (
            ("平台", "gen_platform", PRESET_PLATFORMS, "platform"),
            ("生成条数", "gen_count", None, None),
        ):
            cell = ctk.CTkFrame(row2, fg_color="transparent")
            cell.pack(side="left", padx=(0, 10))
            self._label(cell, text).pack(anchor="w")
            if preset:
                _row, cb = self._combo_picker(cell, preset, width=188)
                cb.set("")
                _row.pack(anchor="w")
                setattr(self, attr, cb)
            else:
                _row, cb = self._combo_picker(
                    cell, [str(i) for i in range(1, 11)], width=188)
                cb.set("3")
                _row.pack(anchor="w")
                setattr(self, attr, cb)

        self._label(form, "创作需求").pack(anchor="w", pady=(0, 2))
        self.gen_req = self._textbox(form, height=120)
        self.gen_req.pack(fill="x", pady=(0, 10))

        # ---- 本期机制：每期都变的价格 / 赠品 / 活动，不写死在模板里 ----
        deal_head = ctk.CTkFrame(form, fg_color="transparent")
        deal_head.pack(fill="x", pady=(0, 2))
        self._label(deal_head, "本期机制（价格 / 赠品 / 活动）").pack(side="left")
        self._button(deal_head, "带出上期", self._fill_last_deal,
                     width=80, height=26).pack(side="right")

        self.gen_deal = self._textbox(form, height=76)
        self.gen_deal.pack(fill="x", pady=(0, 4))

        self.gen_deal_tip = ctk.CTkLabel(
            form,
            text="这里是唯一会被当成「事实」的东西。没有就填「无」——"
                 "填了「无」，它一个字都不会提。",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
            wraplength=380,
        )
        self.gen_deal_tip.pack(anchor="w", pady=(0, 8))

        self.gen_compliance = ctk.CTkCheckBox(
            form, text="违规词规避（生成前禁用 + 生成后复检）",
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.gen_compliance.select()
        self.gen_compliance.pack(anchor="w", pady=(6, 2))

        self.gen_comp_tip = ctk.CTkLabel(
            form, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
            wraplength=380,
        )
        self.gen_comp_tip.pack(anchor="w", pady=(0, 6))

        gline = ctk.CTkFrame(form, fg_color="transparent")
        gline.pack(fill="x", pady=(2, 6))

        self.gen_golden = ctk.CTkCheckBox(
            gline, text="附带金句",
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.gen_golden.pack(side="left", padx=(0, 8))

        _row, self.gen_golden_count = self._combo_picker(
            gline, [str(i) for i in (3, 5, 8, 12, 20)], width=130)
        self.gen_golden_count.set("5")
        _row.pack(side="left")

        self.gen_golden_tip = ctk.CTkLabel(
            form, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
            wraplength=380,
        )
        self.gen_golden_tip.pack(anchor="w", pady=(0, 6))

        self._label(form, "仿写强度").pack(anchor="w", pady=(4, 4))
        self.gen_mode = tk.StringVar(value="structure_rhythm")
        for key, label in MODE_LABELS.items():
            ctk.CTkRadioButton(
                form, text=label, variable=self.gen_mode, value=key,
                fg_color=self.t("ACCENT", "#2dd4bf"),
                hover_color=self.t("HOVER_ACCENT", "#5eead4"),
                text_color=self.t("TEXT", "#ffffff"),
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            ).pack(anchor="w", pady=1)

        self.gen_btn = self._button(form, "开始 AI 创作", self._do_generate,
                                    accent=True, width=390, height=40)
        self.gen_btn.pack(fill="x", pady=(14, 0))

        # ---- 右：结果 ----
        rhead = ctk.CTkFrame(right, fg_color="transparent")
        rhead.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(
            rhead, text="生成结果",
            font=self.t("FONT_TITLE", ("微软雅黑", 15, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")
        self.gen_info = ctk.CTkLabel(
            rhead, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        )
        self.gen_info.pack(side="left", padx=(12, 0))
        self._button(rhead, "全部入库", self._save_all_results, width=90, height=30).pack(side="right")
        self._button(rhead, "一键替换风险词", self._auto_replace_risk,
                     width=120, height=30).pack(side="right", padx=(0, 8))

        self.gen_out = self._textbox(right, height=400)
        self.gen_out.pack(fill="both", expand=True, padx=16, pady=(0, 16))

    def _refresh_generate_options(self):
        # 生成页是懒加载的：产品资料页保存后会调到这儿，
        # 但那时生成页可能还没建过，直接返回免得取不到控件
        if getattr(self, "gen_product", None) is None:
            return

        # 「输出产品」只吃产品资料里的标准名：别名不再单独占位，也不把
        # 历史入库文案的项目分类混进来。资料页还空着就退回内置预设，
        # 不至于没法用。
        try:
            products = self.db.product_names()
        except Exception:
            products = []
        if not products:
            products = PRESET_PROJECTS

        # 「参考项目」吃的是历史入库文案的项目分类（copies.project），
        # 跟「输出产品」是两回事 —— 早期没有产品资料页时，文案的项目
        # 栏写的就是品类名，混进产品下拉只会让列表翻倍。
        for attr, preset, col in (
            ("gen_project", PRESET_PROJECTS, "project"),
            ("gen_scope", PRESET_SCOPES, "scope"),
            ("gen_type", PRESET_TYPES, "copy_type"),
            ("gen_mechanism", PRESET_MECHANISMS, "mechanism"),
            ("gen_platform", PRESET_PLATFORMS, "platform"),
        ):
            cb = getattr(self, attr, None)
            if cb is None:
                continue
            cur = cb.get()
            cb.configure(values=[""] + self._merged_values(preset, col))
            cb.set(cur)

        # 产品单独处理：不走 _merged_values，否则历史 project 值又混回来
        self.gen_product.configure(values=[""] + list(products))
        # 已填的值收敛回标准名：手打过别名/旧写法的，这里换回产品资料里的名字
        cur = self.gen_product.get().strip()
        if cur:
            try:
                _p = self.db.get_product_by_name(cur)
            except Exception:
                _p = {}
            _std = (_p.get("name") or "").strip() if _p else ""
            if _std:
                cur = _std
        self.gen_product.set(cur)

        self._update_rewrite_hint()

    def _fill_last_deal(self):
        """把「产品资料」里存的上期机制带进本期机制框。"""
        name = self.gen_product.get().strip()
        if not name:
            messagebox.showinfo(
                "提示", "请先在「② 输出方向」里选好输出产品", parent=self.win)
            return
        p = self.db.get_product_by_name(name)
        deal = (p.get("last_deal") or "").strip() if p else ""
        if not deal:
            messagebox.showinfo(
                "没有可带出的机制",
                f"「{name}」还没存过机制。\n现在填一次，下次就能一键带出。",
                parent=self.win,
            )
            return
        self.gen_deal.delete("1.0", "end")
        self.gen_deal.insert("1.0", deal)
        self.gen_deal_tip.configure(
            text=f"已带出「{name}」上期机制 —— 核对一遍再生成，"
                 "过期的价格比不写更危险。")

    def _do_generate(self):
        ok, why = self.client.is_ready()
        if not ok:
            self.err("AI 未配置", why + "\n请先到「AI 设置」填写并测试连接")
            self._switch("settings")
            return

        requirement = self.gen_req.get("1.0", "end").strip()
        if not requirement:
            messagebox.showwarning("缺少需求", "请先写创作需求，哪怕是「突出性价比」一句话", parent=self.win)
            return

        product = self.gen_product.get().strip()
        project = self.gen_project.get().strip()
        scope = self.gen_scope.get().strip()
        ctype = self.gen_type.get().strip()
        mech = self.gen_mechanism.get().strip()
        platform = self.gen_platform.get().strip()
        count = int(self.gen_count.get() or 3)
        # 锁定参考（「仿写这条」）时无视参考数量，只喂那一条
        rewrite_id = getattr(self, "_rewrite_ref_id", None)
        if rewrite_id:
            ref_count = 1
            ref_ids = [rewrite_id]
        else:
            ref_count = int(self.gen_ref_count.get() or 0) if self.gen_use_ref.get() else 0
            ref_ids = None
        mode = self.gen_mode.get()
        compliance = bool(self.gen_compliance.get())
        try:
            golden_count = int(self.gen_golden_count.get() or 0) if self.gen_golden.get() else 0
        except ValueError:
            golden_count = 0

        self.gen_out.delete("1.0", "end")
        if rewrite_id:
            self.gen_out.insert("1.0", f"AI 正在仿写文案 #{rewrite_id}，请稍候…\n")
        else:
            self.gen_out.insert("1.0", "AI 正在创作，请稍候…\n")
        self.gen_info.configure(text="")

        # 新输入的产品/类型/机制立刻记进候选，下次不用重打
        for col, val in (("product", product), ("copy_type", ctype),
                         ("mechanism", mech), ("platform", platform),
                         ("project", project), ("scope", scope)):
            self._remember_value(col, val)

        deal = self.gen_deal.get("1.0", "end").strip()

        def task():
            return generate_copies(
                self.client, self.pm, self.db,
                requirement=requirement, product=product, project=project,
                copy_type=ctype, mechanism=mech, platform=platform,
                ref_count=ref_count, ref_ids=ref_ids, scope=scope,
                mode=mode, count=count, compliance=compliance,
                golden_count=golden_count, current_deal=deal,
            )

        def done(res):
            self._clear_rewrite_ref()
            self._last_results = res.get("results", [])
            refs = res.get("refs", [])
            usage = res.get("usage", {})
            comp = res.get("compliance") or {}
            checks = comp.get("checks") or []

            self.gen_out.delete("1.0", "end")

            if comp.get("enabled"):
                if checks:
                    n_hit = sum(len(c["hits"]) for c in checks)
                    n_typo = sum(len(c["typos"]) for c in checks)
                    self.gen_out.insert(
                        "end",
                        f"注意：合规复检命中 {n_hit} 处风险词"
                        + (f"、{n_typo} 处疑似错别字" if n_typo else "")
                        + f"，涉及 {len(checks)} 条文案，明细附在每条下方。\n\n",
                    )
                else:
                    self.gen_out.insert("end", "合规复检：未命中违规词\n\n")

            for i, text in enumerate(self._last_results, 1):
                self.gen_out.insert("end", f"【文案 {i}】\n{text}\n")
                for c in checks:
                    if c["index"] != i:
                        continue
                    for h in c["hits"]:
                        sug = f"  建议改成：{h['suggest']}" if h.get("suggest") else ""
                        self.gen_out.insert(
                            "end",
                            f"  [{h['level_label']}·{h['category']}] “{h['word']}”"
                            f"  上下文：{h['context']}\n{sug}\n",
                        )
                    for tp in c["typos"]:
                        self.gen_out.insert(
                            "end",
                            f"  [疑似错别字] {tp['wrong']} → {tp['right']}"
                            f"  上下文：{tp['context']}\n",
                        )
                self.gen_out.insert("end", "\n" + "─" * 46 + "\n\n")

            ref_txt = "，".join(
                f"{r.get('product') or '未命名'}/{r.get('mechanism') or '无机制'}"
                for r in refs
            ) or "无"
            self.gen_info.configure(
                text=f"参考 {len(refs)} 条 · {usage.get('tokens_out', 0)} tokens · "
                     f"{res.get('elapsed_ms', 0)} ms"
            )
            self.gen_out.insert("end", f"参考文案：{ref_txt}\n")

            try:
                self.db.add_generation({
                    "scene": "generate",
                    "prompt_id": res.get("prompt_id"),
                    "model": usage.get("model", self.client.model),
                    "requirement": requirement,
                    "filters_json": {
                        "product": product, "project": project, "scope": scope,
                        "copy_type": ctype,
                        "mechanism": mech, "platform": platform,
                        "mode": mode, "count": count, "ref_count": ref_count,
                        "ref_locked": rewrite_id or "",
                    },
                    "ref_ids": [r["id"] for r in refs],
                    "result": "\n---\n".join(self._last_results),
                    "tokens_in": usage.get("tokens_in", 0),
                    "tokens_out": usage.get("tokens_out", 0),
                    "elapsed_ms": res.get("elapsed_ms", 0),
                    "ok": True,
                })
            except Exception as e:
                self.log(f"生成记录写入失败: {e}")

            self._refresh_stats()

        def failed(msg):
            self._clear_rewrite_ref()
            self.gen_out.delete("1.0", "end")
            self.gen_out.insert("1.0", f"生成失败：\n{msg}\n")
            try:
                self.db.add_generation({
                    "scene": "generate", "model": self.client.model,
                    "requirement": requirement, "result": "",
                    "ok": False, "error": str(msg)[:2000],
                })
            except Exception:
                pass

        self._run_async(task, on_ok=done, on_err=failed,
                        busy_widgets=(self.gen_btn,))

    def _auto_replace_risk(self):
        """一键把安全子集里的风险词换成推荐替代。

        只动两类词：
        1. 内置 AUTO_SAFE_REPL 里的词 —— 整词性强，不会嵌在别的短语里
        2. 用户在「合规词库 → 自定义替换」里定义的词 —— 用户自己定的映射
        「第一 / 绝对 / 一定」这类容易嵌进正常短语的词只提示，不自动换。
        """
        if not self._last_results:
            messagebox.showinfo("提示", "还没有生成结果", parent=self.win)
            return

        from .compliance import (AUTO_SAFE_REPL, load_custom_replacements,
                                 load_replacements, load_words, scan)
        repl = load_replacements(self.db)
        words = load_words(self.db)
        custom_repl = load_custom_replacements(self.db)
        # 可自动替换的词：内置安全子集 + 用户自定义映射
        auto_words = (AUTO_SAFE_REPL | set(custom_repl.keys()))

        applied = {}  # word -> {"alt", "count"}
        new_results = []
        for text in self._last_results:
            # 候选 = 扫描命中的禁用词 + 文本里出现的自定义映射词
            # （自定义词不一定同时加进了禁用词表，但既然定义了替换就该能换）
            cand = {h["word"] for h in scan(text, words)}
            cand |= {w for w in custom_repl if w in text}
            for w in cand:
                if w not in auto_words or w not in repl:
                    continue
                alt = repl[w].split(" / ")[0].strip()
                if not alt or alt == w:
                    continue
                n = text.count(w)
                if n:
                    text = text.replace(w, alt)
                    rec = applied.setdefault(w, {"alt": alt, "count": 0})
                    rec["count"] += n
            new_results.append(text)

        if not applied:
            messagebox.showinfo(
                "没有可自动替换的词",
                "当前命中的风险词都建议人工改写\n"
                "（如「第一 / 绝对」容易嵌在正常短语里，自动换会改坏句子），\n"
                "请参考每条下方的「建议改成」手动调整。",
                parent=self.win)
            return

        self._last_results = new_results

        # 替换后复检：展示剩余命中，确认没有漏网
        checks = []
        for i, one in enumerate(new_results, 1):
            hits = scan(one, words)
            if hits:
                checks.append({"index": i, "hits": hits})

        self.gen_out.delete("1.0", "end")
        detail = "、".join(f"“{w}”→{v['alt']}×{v['count']}"
                           for w, v in applied.items())
        self.gen_out.insert("end", f"已自动替换 {len(applied)} 个词：{detail}\n")
        if checks:
            n_left = sum(len(c["hits"]) for c in checks)
            self.gen_out.insert(
                "end",
                f"\n复检：仍有 {n_left} 处风险词建议人工改写（明细附在每条下方）。\n")
        else:
            self.gen_out.insert("end", "\n复检：未再命中风险词。\n")
        self.gen_out.insert("end", "\n" + "─" * 46 + "\n\n")

        for i, text in enumerate(self._last_results, 1):
            self.gen_out.insert("end", f"【文案 {i}】\n{text}\n")
            for c in checks:
                if c["index"] != i:
                    continue
                for h in c["hits"]:
                    sug = f"  建议改成：{h['suggest']}" if h.get("suggest") else ""
                    self.gen_out.insert(
                        "end",
                        f"  [{h['level_label']}·{h['category']}] “{h['word']}”"
                        f"  上下文：{h['context']}\n{sug}\n",
                    )
            self.gen_out.insert("end", "\n" + "─" * 46 + "\n\n")

    def _save_all_results(self):
        if not self._last_results:
            messagebox.showinfo("提示", "还没有生成结果", parent=self.win)
            return

        product = self.gen_product.get().strip()
        ctype = self.gen_type.get().strip()
        mech = self.gen_mechanism.get().strip()
        platform = self.gen_platform.get().strip()

        n = 0
        dup_n = 0
        fuzzy_hits = []
        for text in self._last_results:
            if not text.strip():
                continue
            # 查重：精确命中跳过；模糊命中仍入库但提示用户核查
            dup = self.db.find_dup_level(text.strip())
            level = dup.get("level")
            if level == "exact":
                dup_n += 1
                continue
            if level == "fuzzy":
                fuzzy_hits.append((text, dup))
            self.db.add_copy({
                "content": text.strip(),
                "title": _short(text, 20),
                "project": product or "通用",
                "product": product,
                "scope": "自家",  # AI 生成的自然是自家文案
                "copy_type": ctype,
                "mechanism": mech,
                "platform": platform,
                "source": "AI 生成",
                "analyzed": 0,
            })
            n += 1

        self._refresh_stats()
        tip = f"{n} 条文案已存入文案库（未拆解，可在文案库里点「AI 重新拆解」补全结构）"
        if dup_n:
            tip += f"\n另有 {dup_n} 条与库里已有文案完全一致，已跳过。"
        if fuzzy_hits:
            tip += (f"\n另有 {len(fuzzy_hits)} 条与库内文案相似度高"
                    f"（>85%），已入库，建议到文案库对比差异后决定是否合并。")
            lines = []
            for text, dup in fuzzy_hits[:5]:
                pct = int(round(dup["similarity"] * 100))
                lines.append(f"  - 与 #{dup['id']}《{dup.get('title') or '未命名'}》"
                              f"相似 {pct}%；本次：{_short(text, 24)}")
            tip += "\n" + "\n".join(lines)
            if len(fuzzy_hits) > 5:
                tip += f"\n  …还有 {len(fuzzy_hits) - 5} 条"
        self.info("已入库", tip)

    # =========================================================
    # 页面 3：AI 入库（拆解）
    # =========================================================

    def _build_analyze_page(self):
        p = self.pages["analyze"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="AI 入库",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")
        ctk.CTkLabel(
            head, text="粘贴爆款文案，AI 自动拆解成结构化字段再入库",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        ).pack(side="left", padx=(14, 0))
        self._button(head, "入库数据库已有的", self._batch_analyze_unanalyzed, width=150).pack(side="right")

        body = ctk.CTkFrame(p, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))

        left = ctk.CTkFrame(body, width=470, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        left.pack(side="left", fill="y")
        left.pack_propagate(False)

        right = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        right.pack(side="left", fill="both", expand=True, padx=(14, 0))

        ctk.CTkLabel(
            left, text="粘贴文案（多条用单独一行 --- 分隔）",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        ).pack(anchor="w", padx=16, pady=(14, 4))

        self.an_input = self._textbox(left, height=300)
        self.an_input.pack(fill="both", expand=True, padx=16, pady=(0, 10))

        # 参数行统一两行布局：标签太长时横排会把「选择」按钮挤出可视区，
        # 看起来就像"没有下拉、只能手动输入"。竖排彻底避免这个问题。
        pl = ctk.CTkFrame(left, fg_color="transparent")
        pl.pack(fill="x", padx=16, pady=(0, 8))
        self._label(pl, "项目（可选，即产品线）").pack(anchor="w", pady=(0, 2))
        _row, self.an_product = self._combo_picker(pl, PRESET_PROJECTS, width=250)
        self.an_product.set("")
        _row.pack(anchor="w")

        pl2 = ctk.CTkFrame(left, fg_color="transparent")
        pl2.pack(fill="x", padx=16, pady=(0, 8))
        self._label(pl2, "文案类型（可选，留空由 AI 判断）").pack(anchor="w", pady=(0, 2))
        _row2, self.an_type = self._combo_picker(pl2, PRESET_TYPES, width=250)
        self.an_type.set("")
        _row2.pack(anchor="w")

        pl3 = ctk.CTkFrame(left, fg_color="transparent")
        pl3.pack(fill="x", padx=16, pady=(0, 8))
        self._label(pl3, "归属（粘贴对标品牌 / 跨行业参考时改这里）").pack(
            anchor="w", pady=(0, 2))
        _row3, self.an_scope = self._combo_picker(pl3, PRESET_SCOPES, width=250)
        self.an_scope.set("自家")
        _row3.pack(anchor="w")

        self.an_autofix = ctk.CTkCheckBox(
            left, text="入库时自动纠正错别字（本地词典 + AI 复核）",
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("TEXT", "#ffffff"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.an_autofix.select()
        self.an_autofix.pack(anchor="w", padx=16, pady=(0, 4))

        ctk.CTkLabel(
            left,
            text="纠正记录会显示在结果卡片上，误纠可在「编辑」里改回",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
            anchor="w", justify="left", wraplength=430,
        ).pack(anchor="w", padx=16, pady=(0, 8))

        self.an_btn = self._button(left, "AI 分析并入库", self._do_analyze,
                                   accent=True, width=438, height=40)
        self.an_btn.pack(fill="x", padx=16, pady=(0, 16))

        ctk.CTkLabel(
            right, text="分析结果（AI 拆得不准可直接点「编辑」改）",
            font=self.t("FONT_TITLE", ("微软雅黑", 15, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(anchor="w", padx=16, pady=(14, 6))

        self.an_list = ctk.CTkScrollableFrame(
            right, fg_color="transparent",
            scrollbar_button_color=self.t("INPUT", "#262a32"),
            scrollbar_button_hover_color=self.t("HOVER_INPUT", "#2f343d"),
        )
        self.an_list.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self._fix_wheel_scroll(self.an_list)

        self.an_out = self._textbox(right, height=88)
        self.an_out.pack(fill="x", padx=16, pady=(0, 16))
        self._refresh_analyze_options()
        self._set_hint("粘贴文案后点「AI 分析并入库」。\n")

    def _refresh_analyze_options(self):
        """入库页下拉与创作页同源。

        「产品」这一栏写的是 copies.product，跟创作页「输出产品」是同一个
        字段，候选必须一致：一边只给产品资料的标准名、另一边塞历史 project
        值，同一个产品会被打上两种写法，统计就裂成两份。
        「类型」仍走「预设 + 库内已有 + 最近输入」。
        """
        try:
            products = self.db.product_names()
        except Exception:
            products = []
        if not products:
            products = PRESET_PROJECTS

        if getattr(self, "an_product", None) is not None:
            cur = self.an_product.get()
            self.an_product.configure(values=[""] + list(products))
            self.an_product.set(cur or "")

        for attr, preset, col in (
            ("an_type", PRESET_TYPES, "copy_type"),
        ):
            cb = getattr(self, attr, None)
            if cb is None:
                continue
            cur = cb.get()
            cb.configure(values=[""] + self._merged_values(preset, col))
            cb.set(cur or "")

    def _set_hint(self, text):
        """写入提示。这个框是给人看的，不可编辑。"""
        try:
            self.an_out.configure(state="normal")
            self.an_out.delete("1.0", "end")
            self.an_out.insert("1.0", text)
            self.an_out.configure(state="disabled")
        except Exception:
            pass

    def _append_hint(self, text):
        try:
            self.an_out.configure(state="normal")
            self.an_out.insert("end", text)
            self.an_out.configure(state="disabled")
        except Exception:
            pass

    def _clear_analyze_list(self):
        for w in self.an_list.winfo_children():
            w.destroy()

    def _render_analyze_card(self, cid, data, review=None, fixes=None, fuzzy_dup=None):
        """一条入库结果 = 一张卡片，带编辑/删除。"""
        review = review or {}
        fixes = fixes or []
        card = ctk.CTkFrame(
            self.an_list, fg_color=self.t("INPUT", "#262a32"),
            corner_radius=8, border_width=1,
            border_color="#f87171" if fuzzy_dup else self.t("BORDER", "#333942"),
        )
        card.pack(fill="x", padx=6, pady=5)

        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(9, 2))

        ctk.CTkLabel(
            head, text=f"#{cid}",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        ).pack(side="left", padx=(0, 8))

        if fuzzy_dup:
            pct = int(round(fuzzy_dup["similarity"] * 100))
            ctk.CTkLabel(
                head,
                text=f"⚠ 疑似与 #{fuzzy_dup['id']}《{fuzzy_dup.get('title') or '未命名'}》"
                     f"重复 {pct}%",
                font=self.t("FONT_LABEL", ("微软雅黑", 12, "bold")),
                text_color="#f87171",
            ).pack(side="left", padx=(0, 8))

        for key in ("product", "copy_type", "mechanism", "platform"):
            if data.get(key):
                ctk.CTkLabel(
                    head, text=data[key],
                    font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                    text_color=self.t("ACCENT", "#2dd4bf"),
                ).pack(side="left", padx=(0, 8))

        if data.get("scope") and data["scope"] != "自家":
            ctk.CTkLabel(
                head, text=data["scope"],
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color="#f59e0b",
            ).pack(side="left", padx=(0, 8))

        ctk.CTkLabel(
            card, text=_short(data.get("content", ""), 100),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
            text_color=self.t("TEXT", "#ffffff"),
            anchor="w", justify="left", wraplength=560,
        ).pack(fill="x", padx=12, pady=(2, 3))

        if data.get("structure"):
            ctk.CTkLabel(
                card, text="结构：" + _short(data["structure"], 90),
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color=self.t("SUB", "#8b93a1"),
                anchor="w", justify="left", wraplength=560,
            ).pack(fill="x", padx=12, pady=(0, 2))

        if fixes:
            detail = "、".join(f"{f['wrong']}→{f['right']}" for f in fixes)
            ctk.CTkLabel(
                card, text="已自动纠错：" + detail,
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color=self.t("ACCENT", "#2dd4bf"),
                anchor="w", justify="left", wraplength=560,
            ).pack(fill="x", padx=12, pady=(0, 2))

        # AI 复核提示
        for field, color, prefix in (
            ("typos", "#f59e0b", "疑似错别字："),
            ("risk_notes", "#f87171", "风险提示："),
        ):
            val = (review.get(field) or "").strip()
            if val:
                ctk.CTkLabel(
                    card, text=prefix + val.replace("\n", "；"),
                    font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                    text_color=color, anchor="w", justify="left", wraplength=560,
                ).pack(fill="x", padx=12, pady=(0, 2))

        ops = ctk.CTkFrame(card, fg_color="transparent")
        ops.pack(fill="x", padx=10, pady=(2, 9))
        self._button(ops, "编辑", lambda c=cid: self._open_editor(c),
                     width=58, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "查看", lambda c=cid: self._view_copy(c),
                     width=58, height=28).pack(side="left", padx=(0, 6))
        self._button(ops, "删除",
                     lambda c=cid: self._delete_analyzed(c, card),
                     width=58, height=28).pack(side="right")

    def _delete_analyzed(self, cid, card):
        if not messagebox.askyesno("确认删除", "删除这条入库的文案？", parent=self.win):
            return
        self.db.delete_copy(cid)
        card.destroy()
        self._refresh_stats()

    def _split_input(self, text):
        import re
        parts = re.split(r"^\s*-{3,}\s*$", text, flags=re.M)
        return [p.strip() for p in parts if p.strip()]

    def _dup_screen_dialog(self, fuzzy_items, n_clean, n_exact, n_batch):
        """拆解前的重复确认弹窗（纯本地筛查结果，不消耗 token）。

        fuzzy_items: [(序号, 文案预览, dup_info), ...]
        返回：set()  -> 相似项全部跳过，只拆解干净项
              {序号} -> 勾选中的相似项也拆解
              None   -> 用户取消，本次不拆解
        """
        result = {"keep": set(), "cancel": False}

        dlg = ctk.CTkToplevel(self.win)
        dlg.title("拆解前查重")
        dlg.geometry("780x560")
        dlg.configure(fg_color=self.t("BG", "#101114"))
        dlg.transient(self.win)
        dlg.lift()

        def _on_close():
            result["cancel"] = True
            dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", _on_close)

        summary_lines = [
            f"本地查重完成（未消耗 token）：",
            f"· {n_clean} 条无重复，将正常拆解",
            f"· {n_exact} 条与库内完全重复，将自动跳过",
        ]
        if n_batch:
            summary_lines.append(f"· {n_batch} 条为本次粘贴里的重复，将自动跳过")
        summary_lines.append(f"· {len(fuzzy_items)} 条高度相似，需你确认")

        ctk.CTkLabel(
            dlg, text="\n".join(summary_lines),
            font=self.t("FONT_LABEL", ("微软雅黑", 13, "bold")),
            text_color=self.t("TEXT", "#ffffff"), anchor="w", justify="left",
            wraplength=730,
        ).pack(fill="x", padx=20, pady=(16, 4))

        ctk.CTkLabel(
            dlg, text="以下文案与库内已有文案高度相似。默认跳过（不消耗 token），"
                      "勾选「仍然拆解这条」才会调用 AI。",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
            wraplength=730,
        ).pack(fill="x", padx=20, pady=(0, 8))

        area = ctk.CTkScrollableFrame(dlg, fg_color="transparent")
        area.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self._fix_wheel_scroll(area)

        checks = {}
        for idx, preview, dup in fuzzy_items:
            pct = int(round(dup["similarity"] * 100))
            card = ctk.CTkFrame(
                area, fg_color=self.t("INPUT", "#262a32"),
                corner_radius=8, border_width=1,
                border_color="#f59e0b",
            )
            card.pack(fill="x", padx=4, pady=5)

            var = tk.BooleanVar(value=False)
            checks[idx] = var
            head = ctk.CTkFrame(card, fg_color="transparent")
            head.pack(fill="x", padx=12, pady=(9, 2))
            ctk.CTkCheckBox(
                head, text="仍然拆解这条", variable=var,
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                fg_color="#f59e0b", checkmark_color="#101114",
                text_color=self.t("TEXT", "#ffffff"),
            ).pack(side="left")
            ctk.CTkLabel(
                head, text=f"相似 {pct}%",
                font=self.t("FONT_LABEL", ("微软雅黑", 12, "bold")),
                text_color="#f59e0b",
            ).pack(side="right")

            ctk.CTkLabel(
                card,
                text=f"疑似与 #{dup['id']}《{dup.get('title') or '未命名'}》重复",
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color="#f87171", anchor="w",
            ).pack(fill="x", padx=12, pady=(0, 2))
            ctk.CTkLabel(
                card, text=_short(preview, 90),
                font=self.t("FONT_BODY", ("微软雅黑", 13)),
                text_color=self.t("TEXT", "#ffffff"), anchor="w",
                justify="left", wraplength=680,
            ).pack(fill="x", padx=12, pady=(0, 3))
            ctk.CTkLabel(
                card, text="库内已有：" + _short(dup.get("content_preview") or "", 70),
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color=self.t("SUB", "#8b93a1"), anchor="w",
                justify="left", wraplength=680,
            ).pack(fill="x", padx=12, pady=(0, 8))

        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=(0, 16))

        def _finish(cancel=False):
            if cancel:
                result["cancel"] = True
            else:
                result["keep"] = {i for i, v in checks.items() if v.get()}
            dlg.destroy()

        ctk.CTkButton(
            btns, text="取消", width=90,
            fg_color="transparent", border_width=1,
            border_color=self.t("BORDER", "#333942"),
            hover_color=self.t("INPUT", "#262a32"),
            text_color=self.t("SUB", "#8b93a1"),
            command=lambda: _finish(cancel=True),
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            btns, text="继续拆解（未勾选的相似项跳过）", width=230,
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color="#14b8a6", text_color="#0b1220",
            command=lambda: _finish(),
        ).pack(side="right")

        dlg.wait_window()
        return None if result["cancel"] else result["keep"]

    def _do_analyze(self):
        ok, why = self.client.is_ready()
        if not ok:
            self.err("AI 未配置", why + "\n请先到「AI 设置」填写并测试连接")
            self._switch("settings")
            return

        raw = self.an_input.get("1.0", "end").strip()
        blocks = self._split_input(raw)
        if not blocks:
            messagebox.showwarning("缺少内容", "请先粘贴要拆解的文案", parent=self.win)
            return

        known = self.an_product.get().strip()
        known_type = self.an_type.get().strip()
        known_scope = self.an_scope.get().strip() or "自家"
        auto_fix = bool(self.an_autofix.get())
        self._remember_value("project", known)
        self._remember_value("scope", known_scope)
        if known_type:
            self._remember_value("copy_type", known_type)

        # ---- 拆解前本地查重：先筛、先提示，再决定花不花 token ----
        from .database import _content_hash

        first_of = {}
        batch_dup_idx = set()   # 同一次粘贴里出现多遍的（只保留第一份）
        for i, b in enumerate(blocks):
            h = _content_hash(b)
            if h:
                if h in first_of:
                    batch_dup_idx.add(i)
                else:
                    first_of[h] = i

        dups = [self.db.find_dup_level(b) for b in blocks]
        exact_idx = {i for i, d in enumerate(dups) if d.get("level") == "exact"}
        fuzzy_map = {i: d for i, d in enumerate(dups)
                     if d.get("level") == "fuzzy" and i not in exact_idx}
        clean_n = sum(1 for i in range(len(blocks))
                      if i not in exact_idx and i not in batch_dup_idx
                      and i not in fuzzy_map)

        keep = set()
        if fuzzy_map:
            fuzzy_items = [(i, blocks[i], fuzzy_map[i]) for i in sorted(fuzzy_map)]
            keep = self._dup_screen_dialog(
                fuzzy_items, clean_n, len(exact_idx), len(batch_dup_idx))
            if keep is None:
                self._set_hint("已取消，未消耗 token。\n")
                return

        work = []   # (block, fuzzy_dup or None)
        for i, b in enumerate(blocks):
            if i in exact_idx or i in batch_dup_idx:
                continue
            if i in fuzzy_map and i not in keep:
                continue
            work.append((b, fuzzy_map.get(i)))

        if not work:
            self._set_hint("全部为重复文案，未消耗 token，"
                           "可直接到「文案库」查看。\n")
            self.info("无需拆解", f"{len(blocks)} 条全部为重复文案，未调用 AI。")
            return

        self._set_hint(f"开始拆解 {len(work)} 条，请稍候…\n")
        self._clear_analyze_list()

        def task():
            saved = []      # (cid, data, review, applied, dup_info or None)
            for block, fuzzy in work:
                result = analyze_copy(
                    self.client, block, known_product=known, prompt_manager=self.pm
                )
                review = self._review_of(result, block)

                # 入库前纠正错别字：库里存的是纠正后的版本
                content = block
                applied = []
                if auto_fix:
                    fixes = collect_fixes(
                        block, scan_typos(block), review.get("typos"))
                    content, applied = apply_fixes(block, fixes)

                data = merge_into_copy(result, {"content": content,
                                                "product": known})
                if known_type:
                    data["copy_type"] = known_type
                data["scope"] = known_scope
                if not data.get("project"):
                    data["project"] = known or "通用"
                cid = self.db.add_copy(data)
                saved.append((cid, data, review, applied, fuzzy))
            return saved

        def done(saved):
            self._clear_analyze_list()
            for cid, data, review, applied, fuzzy in saved:
                self._render_analyze_card(cid, data, review, applied, fuzzy)

            warned = sum(1 for _, _, r, _, _ in saved
                         if (r.get("typos") or "").strip()
                         or (r.get("risk_notes") or "").strip())
            fixed_n = sum(1 for _, _, _, a, _ in saved if a)
            fuzzy_shown = sum(1 for _, _, _, _, f in saved if f)
            fuzzy_skipped = len(fuzzy_map) - len(keep)

            tip = f"已入库 {len(saved)} 条。"
            if exact_idx or batch_dup_idx:
                tip += (f"跳过 {len(exact_idx)} 条库内完全重复、"
                        f"{len(batch_dup_idx)} 条批内重复。")
            if fuzzy_skipped:
                tip += f"{fuzzy_skipped} 条高度相似项按选择跳过。"
            if fixed_n:
                tip += f"其中 {fixed_n} 条自动纠正了错别字。"
            if fuzzy_shown:
                tip += (f"其中 {fuzzy_shown} 条与库内文案相似度高，"
                        f"卡片头部会标红，请确认是否合并。")
            if warned:
                tip += f"{warned} 条有风险提示，建议点「编辑」核对。"

            self._set_hint(tip + "\n拆错的字段直接点卡片上的「编辑」改。\n")
            self._refresh_stats()
            if fuzzy_shown or exact_idx or batch_dup_idx or fuzzy_skipped:
                self.info("拆解完成", tip)
            else:
                self.info("拆解完成", f"{len(saved)} 条已入库，可在「文案库」查看")

        self._run_async(task, on_ok=done, busy_widgets=(self.an_btn,))

    def _review_of(self, result, content=""):
        """AI 复核 + 本地错别字词典兜底（AI 漏掉的本地补上）。"""
        from .analyzer import extract_review
        from .compliance import scan_typos

        review = extract_review(result)

        found = scan_typos(content or "")
        if found:
            items = [f"{h['wrong']}->{h['right']}" for h in found]
            merged = [x.strip() for x in (review.get("typos") or "").split("\n")
                      if x.strip()]
            for it in items:
                if it not in merged:
                    merged.append(it)
            review["typos"] = "\n".join(merged[:20])

        return review

    def _batch_analyze_unanalyzed(self):
        ok, why = self.client.is_ready()
        if not ok:
            self.err("AI 未配置", why)
            self._switch("settings")
            return

        rows, total = self.db.list_copies(analyzed=0, limit=500)
        if not rows:
            messagebox.showinfo("提示", "没有待拆解的文案", parent=self.win)
            return
        if not messagebox.askyesno(
            "批量拆解",
            f"将对 {len(rows)} 条未拆解文案逐条调用 AI，可能耗时较久。\n确定继续？",
            parent=self.win,
        ):
            return

        self._set_hint(f"批量拆解 {len(rows)} 条，请稍候…\n")

        def task():
            done_n = 0
            for row in rows:
                try:
                    result = analyze_copy(
                        self.client, row.get("content", ""),
                        known_product=row.get("project", ""),
                        prompt_manager=self.pm,
                    )
                    self.db.update_copy(row["id"], merge_into_copy(result, row))
                    done_n += 1
                except Exception:
                    continue
            return done_n

        def done(n):
            self._append_hint(f"完成，成功拆解 {n} 条\n")
            self._refresh_stats()
            self.info("批量拆解完成", f"成功 {n} 条")

        self._run_async(task, on_ok=done)

    def _refresh_golden_tip(self):
        try:
            n = len([r for r in self.db.list_golden() if r.get("enabled")])
            self.gen_golden_tip.configure(
                text=f"金句库当前 {n} 条，可在「金句库」页扫描或手动添加"
            )
        except Exception:
            pass

    # =========================================================
    # 页面 4：Prompt
    # =========================================================

    def _build_prompts_page(self):
        p = self.pages["prompts"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="Prompt 模板",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")
        self._button(head, "新建", self._new_prompt, accent=True, width=80).pack(side="right", padx=(8, 0))
        self._button(head, "刷新", self._refresh_prompts, width=80).pack(side="right")

        body = ctk.CTkFrame(p, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))
        # 同 history 页：grid 让 pm_list 撑满行高，不再被 editor 抢走空间
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=0, minsize=260)
        body.grid_columnconfigure(1, weight=1)

        list_card = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"),
                                 corner_radius=10)
        list_card.grid(row=0, column=0, sticky="nsw")
        self.pm_list = ctk.CTkScrollableFrame(
            list_card, width=252, fg_color="transparent", corner_radius=0)
        self.pm_list.pack(fill="both", expand=True, padx=4, pady=4)
        self._fix_wheel_scroll(self.pm_list)

        editor = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        editor.grid(row=0, column=1, sticky="nsew", padx=(14, 0))

        top = ctk.CTkFrame(editor, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(14, 8))

        self._label(top, "名称").pack(side="left", padx=(0, 6))
        self.pm_name = self._entry(top, width=220)
        self.pm_name.pack(side="left", padx=(0, 14))

        self._label(top, "场景").pack(side="left", padx=(0, 6))
        _row, self.pm_scene = self._combo_picker(
            top, ["generate", "analyze"], width=180)
        self.pm_scene.set("generate")
        _row.pack(side="left")

        self.pm_enabled = ctk.CTkCheckBox(
            top, text="启用",
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("SUB", "#8b93a1"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.pm_enabled.pack(side="right")

        self._label(editor, "System 提示词").pack(anchor="w", padx=16, pady=(4, 2))
        self.pm_system = self._textbox(editor, height=130)
        self.pm_system.pack(fill="x", padx=16, pady=(0, 8))

        self._label(editor, "用户提示词模板（用 {变量名} 占位）").pack(anchor="w", padx=16, pady=(0, 2))
        self.pm_template = self._textbox(editor, height=230)
        self.pm_template.pack(fill="both", expand=True, padx=16, pady=(0, 8))

        self.pm_vars = ctk.CTkLabel(
            editor, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color="#22d3ee", anchor="w", justify="left", wraplength=800,
        )
        self.pm_vars.pack(fill="x", padx=16, pady=(0, 8))

        bar = ctk.CTkFrame(editor, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(0, 16))
        self._button(bar, "保存", self._save_prompt, accent=True, width=90).pack(side="left", padx=(0, 8))
        self._button(bar, "设为默认", self._set_default_prompt, width=90).pack(side="left", padx=(0, 8))
        self._button(bar, "恢复内置", self._reset_prompt, width=90).pack(side="left", padx=(0, 8))
        self._button(bar, "删除", self._delete_prompt, width=80).pack(side="right")

        self.pm_template.bind("<KeyRelease>", lambda e: self._update_vars_hint())

    def _update_vars_hint(self):
        try:
            text = self.pm_template.get("1.0", "end")
            names = PromptManager.placeholders(text)
            self.pm_vars.configure(
                text="检测到的变量：" + ("、".join("{ %s }" % n for n in names) if names else "无")
            )
        except Exception:
            pass

    def _refresh_prompts(self):
        for w in self.pm_list.winfo_children():
            w.destroy()

        for row in self.pm.list_prompts():
            self._render_prompt_item(row)

    def _render_prompt_item(self, row):
        item = ctk.CTkFrame(self.pm_list, fg_color="transparent")
        item.pack(fill="x", padx=8, pady=3)

        mark = "★ " if row.get("is_default") else ""
        dis = "" if row.get("enabled") else "（停用）"
        label = f"{mark}{row['name']}{dis}"

        btn = ctk.CTkButton(
            item, text=label, anchor="w",
            command=lambda r=row: self._load_prompt(r),
            fg_color=self.t("INPUT", "#262a32") if row["id"] != self._prompt_current
            else self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_INPUT", "#2f343d"),
            text_color=self.t("TEXT", "#ffffff"),
            height=34, corner_radius=8,
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        btn.pack(fill="x")

    def _load_prompt(self, row):
        self._prompt_current = row["id"]
        self.pm_name.delete(0, "end")
        self.pm_name.insert(0, row.get("name", ""))
        self.pm_scene.set(row.get("scene", "generate"))

        if row.get("enabled"):
            self.pm_enabled.select()
        else:
            self.pm_enabled.deselect()

        self.pm_system.delete("1.0", "end")
        self.pm_system.insert("1.0", row.get("system", "") or "")
        self.pm_template.delete("1.0", "end")
        self.pm_template.insert("1.0", row.get("template", "") or "")
        self._update_vars_hint()
        self._refresh_prompts()

    def _new_prompt(self):
        self._prompt_current = None
        self.pm_name.delete(0, "end")
        self.pm_name.insert(0, "新建模板")
        self.pm_scene.set("generate")
        self.pm_enabled.select()
        self.pm_system.delete("1.0", "end")
        self.pm_template.delete("1.0", "end")
        self.pm_template.insert(
            "1.0",
            "【产品名称】{product}\n【创作需求】{requirement}\n\n请输出 {count} 条口播文案，"
            "每条之间用单独一行 --- 分隔。",
        )
        self._update_vars_hint()
        self._refresh_prompts()

    def _save_prompt(self):
        name = self.pm_name.get().strip()
        if not name:
            messagebox.showwarning("缺少名称", "请填写模板名称", parent=self.win)
            return

        template = self.pm_template.get("1.0", "end").strip()
        if not template:
            messagebox.showwarning("缺少内容", "提示词模板不能为空", parent=self.win)
            return

        data = {
            "name": name,
            "scene": self.pm_scene.get().strip(),
            "system": self.pm_system.get("1.0", "end").strip(),
            "template": template,
            "variables": PromptManager.placeholders(template),
            "enabled": 1 if self.pm_enabled.get() else 0,
        }
        if self._prompt_current:
            data["id"] = self._prompt_current
            old = self.pm.get(self._prompt_current)
            if old:
                data["is_builtin"] = old.get("is_builtin", 0)
                data["is_default"] = old.get("is_default", 0)

        pid = self.pm.save(data)
        self._prompt_current = pid
        self._refresh_prompts()
        self.info("已保存", f"模板「{name}」已保存")

    def _set_default_prompt(self):
        if not self._prompt_current:
            messagebox.showinfo("提示", "请先选中一个模板", parent=self.win)
            return
        self.pm.set_default(self._prompt_current)
        self._refresh_prompts()

    def _reset_prompt(self):
        if not self._prompt_current:
            return
        row = self.pm.get(self._prompt_current)
        if not row or not row.get("is_builtin"):
            messagebox.showinfo("提示", "只有内置模板可以恢复", parent=self.win)
            return
        if not messagebox.askyesno("恢复内置", "将覆盖当前内容，确定？", parent=self.win):
            return
        self.pm.reset_builtin(row["name"])
        self._load_prompt(self.pm.get(self._prompt_current))

    def _delete_prompt(self):
        if not self._prompt_current:
            return
        if not self.pm.delete(self._prompt_current):
            messagebox.showwarning("无法删除", "内置模板不能删除，可停用", parent=self.win)
            return
        self._prompt_current = None
        self._refresh_prompts()

    # =========================================================
    # 页面：产品资料
    # =========================================================

    def _build_products_page(self):
        p = self.pages["products"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 6))
        ctk.CTkLabel(
            head, text="产品资料",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")
        self._button(head, "新建", self._new_product, accent=True,
                     width=80).pack(side="right", padx=(8, 0))
        self._button(head, "刷新", self._refresh_products,
                     width=80).pack(side="right")

        ctk.CTkLabel(
            p,
            text="这一页只写「长期不变」的事实：叫什么、什么包装、多少克、什么配料、卖什么点。\n"
                 "价格、赠品、活动是每期都变的，别写在这儿 —— 生成时在「本期机制」里填，\n"
                 "点「带出上期」把上次那套带出来改一改就行。",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 10))

        body = ctk.CTkFrame(p, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=0, minsize=210)
        body.grid_columnconfigure(1, weight=1)

        list_card = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"),
                                 corner_radius=10)
        list_card.grid(row=0, column=0, sticky="nsw")
        self.pd_list = ctk.CTkScrollableFrame(
            list_card, width=202, fg_color="transparent", corner_radius=0)
        self.pd_list.pack(fill="both", expand=True, padx=4, pady=4)
        self._fix_wheel_scroll(self.pd_list)

        editor = ctk.CTkScrollableFrame(
            body, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        editor.grid(row=0, column=1, sticky="nsew", padx=(14, 0))
        self._fix_wheel_scroll(editor)

        # (字段名, 标题, 要不要用长文本框)
        self.pd_fields = {}
        specs = [
            ("name", "产品名（写成标准名，生成页的下拉就从这儿来）", False),
            ("aliases", "也可以叫（简称、别名，顿号分隔，几个都行）", False),
            ("brand", "品牌", False),
            ("pack_form", "包装形态（写清到底是什么。例：盒装，每盒 256g，盒内独立小条）", True),
            ("spec", "规格（净含量 / 内装数量）", False),
            ("ingredients", "配料（有几样写几样。说不准就留空 —— 留空它就不会报配料）", True),
            ("selling_points", "卖点（一条一行）", True),
            ("audience", "目标人群", False),
            ("last_deal", "上期机制（只用来一键带出，不会自动进 Prompt）", True),
            ("forbid", "本品禁止出现的写法（一条一行。例：严禁写成罐装）", True),
        ]
        for key, label, tall in specs:
            self._label(editor, label).pack(anchor="w", padx=16, pady=(8, 2))
            if tall:
                box = self._textbox(editor, height=62)
                box.pack(fill="x", padx=16)
            else:
                box = self._entry(editor, width=420)
                box.pack(anchor="w", padx=16)
            self.pd_fields[key] = box

        row = ctk.CTkFrame(editor, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(12, 4))
        self.pd_enabled = ctk.CTkCheckBox(
            row, text="启用（会出现在生成页的产品下拉里）",
            fg_color=self.t("ACCENT", "#2dd4bf"),
            hover_color=self.t("HOVER_ACCENT", "#5eead4"),
            text_color=self.t("SUB", "#8b93a1"),
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
        )
        self.pd_enabled.select()
        self.pd_enabled.pack(side="left")

        bar = ctk.CTkFrame(editor, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(6, 16))
        self._button(bar, "保存", self._save_product, accent=True,
                     width=90).pack(side="left", padx=(0, 8))
        self._button(bar, "删除", self._delete_product,
                     width=80).pack(side="right")

        self._refresh_products()

    def _pd_get(self, key):
        w = self.pd_fields[key]
        if isinstance(w, ctk.CTkTextbox):
            return w.get("1.0", "end").strip()
        return w.get().strip()

    def _pd_set(self, key, value):
        w = self.pd_fields[key]
        if isinstance(w, ctk.CTkTextbox):
            w.delete("1.0", "end")
            w.insert("1.0", value or "")
        else:
            w.delete(0, "end")
            w.insert(0, value or "")

    def _refresh_products(self):
        for w in self.pd_list.winfo_children():
            w.destroy()
        for row in self.db.list_products():
            item = ctk.CTkFrame(self.pd_list, fg_color="transparent")
            item.pack(fill="x", padx=8, pady=3)
            label = row["name"] + ("" if row.get("enabled") else "（停用）")
            ctk.CTkButton(
                item, text=label, anchor="w",
                command=lambda r=row: self._load_product(r),
                fg_color=(self.t("ACCENT", "#2dd4bf")
                          if row["id"] == getattr(self, "_product_current", None)
                          else self.t("INPUT", "#262a32")),
                hover_color=self.t("HOVER_INPUT", "#2f343d"),
                text_color=self.t("TEXT", "#ffffff"),
                height=34, corner_radius=8,
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            ).pack(fill="x")

    def _load_product(self, row):
        self._product_current = row["id"]
        for key in self.pd_fields:
            self._pd_set(key, row.get(key, "") or "")
        if row.get("enabled"):
            self.pd_enabled.select()
        else:
            self.pd_enabled.deselect()
        self._refresh_products()

    def _new_product(self):
        self._product_current = None
        for key in self.pd_fields:
            self._pd_set(key, "")
        self.pd_enabled.select()
        self._refresh_products()

    def _save_product(self):
        name = self._pd_get("name")
        if not name:
            messagebox.showwarning("缺少名称", "产品名不能空", parent=self.win)
            return
        data = {"name": name, "enabled": 1 if self.pd_enabled.get() else 0}
        for key in self.pd_fields:
            if key != "name":
                data[key] = self._pd_get(key)
        if getattr(self, "_product_current", None):
            data["id"] = self._product_current
        try:
            pid = self.db.save_product(data)
        except Exception as e:
            # name 有唯一约束，同名保存会撞
            messagebox.showwarning(
                "保存失败", f"可能已经有同名产品了。\n\n{e}", parent=self.win)
            return
        self._product_current = pid
        self._refresh_products()
        self._refresh_generate_options()
        self.info("已保存", f"产品「{name}」已保存")

    def _delete_product(self):
        pid = getattr(self, "_product_current", None)
        if not pid:
            return
        if not messagebox.askyesno(
                "删除", "删掉这份产品资料？文案库不受影响。", parent=self.win):
            return
        self.db.delete_product(pid)
        self._new_product()
        self._refresh_generate_options()

    # =========================================================
    # 页面 5：合规词库
    # =========================================================

    def _build_compliance_page(self):
        p = self.pages["compliance"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="合规词库",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")
        self._button(head, "保存", self._save_compliance, accent=True, width=90).pack(
            side="right", padx=(8, 0))
        self._button(head, "清空自定义", self._reset_compliance, width=100).pack(side="right")

        stat = ctk.CTkFrame(p, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        stat.pack(fill="x", padx=22, pady=(0, 12))
        self.cmp_stat = ctk.CTkLabel(
            stat, text="", font=self.t("FONT_BODY", ("微软雅黑", 13)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w", justify="left",
            wraplength=1080,
        )
        self.cmp_stat.pack(fill="x", padx=18, pady=14)

        body = ctk.CTkFrame(p, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))

        row1 = ctk.CTkFrame(body, fg_color="transparent")
        row1.pack(fill="both", expand=True)
        row2 = ctk.CTkFrame(body, fg_color="transparent")
        row2.pack(fill="both", expand=True, pady=(12, 0))

        specs = [
            ("自定义高危词", "cmp_high",
             "生成前强制禁用，生成后标红。每行一个或逗号分隔"),
            ("自定义中危词", "cmp_medium",
             "生成前一并禁用，生成后提示。适合行业特有敏感词"),
            ("白名单", "cmp_allow",
             "内置词库里命中、但你确实要用的词，写这里即可豁免"),
        ]

        for i, (label, attr, hint) in enumerate(specs):
            cell = ctk.CTkFrame(row1, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
            cell.pack(side="left", fill="both", expand=True,
                      padx=((0 if i == 0 else 12), 0))

            ctk.CTkLabel(
                cell, text=label,
                font=self.t("FONT_TITLE", ("微软雅黑", 15, "bold")),
                text_color=self.t("TEXT", "#ffffff"),
            ).pack(anchor="w", padx=14, pady=(14, 2))

            ctk.CTkLabel(
                cell, text=hint,
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
                text_color=self.t("SUB", "#8b93a1"),
                anchor="w", justify="left", wraplength=300,
            ).pack(anchor="w", padx=14, pady=(0, 8))

            box = self._textbox(cell, height=190)
            box.pack(fill="both", expand=True, padx=14, pady=(0, 14))
            setattr(self, attr, box)

        # ---- 第二行：替换对照 ----
        repl_card = ctk.CTkFrame(row2, fg_color=self.t("CARD", "#1a1d22"),
                                 corner_radius=10)
        repl_card.pack(side="left", fill="both", expand=True)

        ctk.CTkLabel(
            repl_card, text="自定义替换",
            font=self.t("FONT_TITLE", ("微软雅黑", 15, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(anchor="w", padx=14, pady=(14, 2))
        ctk.CTkLabel(
            repl_card,
            text="每行一条「禁用词->替代1/替代2」，替代词会注入生成 Prompt、"
                 "并在复检时提示。例：减肥->体重管理/掉秤",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
            anchor="w", justify="left", wraplength=560,
        ).pack(anchor="w", padx=14, pady=(0, 8))
        self.cmp_repl = self._textbox(repl_card, height=170)
        self.cmp_repl.pack(fill="both", expand=True, padx=14, pady=(0, 14))

        view_card = ctk.CTkFrame(row2, fg_color=self.t("CARD", "#1a1d22"),
                                 corner_radius=10)
        view_card.pack(side="left", fill="both", expand=True, padx=(12, 0))

        ctk.CTkLabel(
            view_card, text="内置对照表（合并自定义后生效）",
            font=self.t("FONT_TITLE", ("微软雅黑", 15, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(anchor="w", padx=14, pady=(14, 2))
        ctk.CTkLabel(
            view_card,
            text="生成时 AI 会优先用右边的说法改写；只读预览，"
                 "改不了的话在左边加同名词条覆盖",
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
            anchor="w", justify="left", wraplength=420,
        ).pack(anchor="w", padx=14, pady=(0, 8))
        self.cmp_repl_view = self._textbox(view_card, height=170)
        self.cmp_repl_view.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.cmp_repl_view.configure(state="disabled")

    def _load_compliance_into_ui(self):
        from .compliance import (BUILTIN_RISK, load_custom,
                                 load_custom_replacements, load_replacements,
                                 load_words)

        custom = load_custom(self.db)
        words = load_words(self.db)
        total = sum(len(b["words"]) for b in BUILTIN_RISK.values())
        cats = "、".join(f"{k} {len(v['words'])}" for k, v in BUILTIN_RISK.items())
        repl_custom = load_custom_replacements(self.db)
        repl_all = load_replacements(self.db)

        self.cmp_stat.configure(
            text=f"内置词库 {total} 条 —— {cats}\n"
                 f"当前生效：高危 {len(words['high'])} 条、中危 {len(words['medium'])} 条；"
                 f"自定义高危 {len(custom['high'])}、中危 {len(custom['medium'])}、"
                 f"白名单 {len(custom['allow'])}\n"
                 f"替换对照：内置 {len(repl_all) - len(repl_custom)} 条、"
                 f"自定义 {len(repl_custom)} 条"
        )

        for attr, key in (("cmp_high", "high"), ("cmp_medium", "medium"),
                          ("cmp_allow", "allow")):
            box = getattr(self, attr)
            box.delete("1.0", "end")
            box.insert("1.0", "\n".join(custom.get(key, [])))

        # 自定义替换框 + 内置对照预览
        self.cmp_repl.delete("1.0", "end")
        self.cmp_repl.insert(
            "1.0",
            "\n".join(f"{w}->{r.replace(' / ', '/')}"
                      for w, r in sorted(repl_custom.items())))
        self.cmp_repl_view.configure(state="normal")
        self.cmp_repl_view.delete("1.0", "end")
        self.cmp_repl_view.insert(
            "1.0",
            "\n".join(f"{w}  →  {r}" for w, r in
                      sorted(repl_all.items(), key=lambda x: -len(x[0]))))
        self.cmp_repl_view.configure(state="disabled")

    def _save_compliance(self):
        import re as _re
        from .compliance import save_custom, save_custom_replacements

        data = {}
        for attr, key in (("cmp_high", "high"), ("cmp_medium", "medium"),
                          ("cmp_allow", "allow")):
            raw = getattr(self, attr).get("1.0", "end")
            data[key] = [x.strip() for x in _re.split(r"[,，\n]", raw) if x.strip()]

        save_custom(self.db, data)
        save_custom_replacements(self.db, self.cmp_repl.get("1.0", "end"))
        self._load_compliance_into_ui()
        self._refresh_compliance_tip()
        self.info("已保存", "合规词库已更新，下一次生成生效")

    def _reset_compliance(self):
        from .compliance import default_custom, save_custom, save_custom_replacements

        if not messagebox.askyesno(
                "确认", "清空全部自定义词、白名单和自定义替换？", parent=self.win):
            return
        save_custom(self.db, default_custom())
        save_custom_replacements(self.db, "")
        self._load_compliance_into_ui()
        self._refresh_compliance_tip()

    def _refresh_compliance_tip(self):
        try:
            from .compliance import load_replacements, load_words
            w = load_words(self.db)
            n_repl = len(load_replacements(self.db))
            self.gen_comp_tip.configure(
                text=f"词库：高危 {len(w['high'])} 条 / 中危 {len(w['medium'])} 条，"
                     f"替换对照 {n_repl} 条，可在「合规词库」页增删"
            )
        except Exception:
            pass

    # =========================================================
    # 页面 6：金句库
    # =========================================================

    def _build_golden_page(self):
        p = self.pages["golden"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="金句库",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")

        self.golden_scan_btn = self._button(
            head, "开始扫描", self._scan_golden, accent=True, width=100)
        self.golden_scan_btn.pack(side="right", padx=(8, 0))
        self._button(head, "清空", self._clear_golden, width=70).pack(side="right")

        bar = ctk.CTkFrame(p, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        bar.pack(fill="x", padx=22, pady=(0, 10))

        line = ctk.CTkFrame(bar, fg_color="transparent")
        line.pack(fill="x", padx=16, pady=12)

        self._label(line, "最少出现在几条文案里").pack(side="left", padx=(0, 6))
        _r, self.golden_min_copy = self._combo_picker(
            line, [str(i) for i in (2, 3, 4, 5, 8)], width=120)
        self.golden_min_copy.set("2")
        _r.pack(side="left", padx=(0, 18))

        self._label(line, "最短长度").pack(side="left", padx=(0, 6))
        _r2, self.golden_min_len = self._combo_picker(
            line, [str(i) for i in (4, 5, 6, 8, 10)], width=120)
        self.golden_min_len.set("5")
        _r2.pack(side="left", padx=(0, 18))

        self._label(line, "最多保留").pack(side="left", padx=(0, 6))
        _r3, self.golden_limit = self._combo_picker(
            line, [str(i) for i in (50, 100, 200, 300)], width=130)
        self.golden_limit.set("100")
        _r3.pack(side="left")

        addline = ctk.CTkFrame(bar, fg_color="transparent")
        addline.pack(fill="x", padx=16, pady=(0, 14))

        self.golden_new = self._entry(addline, "手动添加金句，回车即可加入", width=380)
        self.golden_new.pack(side="left", padx=(0, 8))
        self.golden_new.bind("<Return>", lambda e: self._add_golden_manual())
        self._button(addline, "添加", self._add_golden_manual, width=70).pack(side="left")

        self.golden_stat = ctk.CTkLabel(
            addline, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        )
        self.golden_stat.pack(side="right")

        self.golden_list = ctk.CTkScrollableFrame(
            p, fg_color="transparent",
            scrollbar_button_color=self.t("INPUT", "#262a32"),
            scrollbar_button_hover_color=self.t("HOVER_INPUT", "#2f343d"),
        )
        self.golden_list.pack(fill="both", expand=True, padx=18, pady=(0, 18))
        self._fix_wheel_scroll(self.golden_list)

    def _refresh_golden_list(self):
        for w in self.golden_list.winfo_children():
            w.destroy()

        rows = self.db.list_golden()
        total = len(rows)
        on = len([r for r in rows if r.get("enabled")])
        self.golden_stat.configure(text=f"共 {total} 条，启用 {on} 条")

        if not rows:
            ctk.CTkLabel(
                self.golden_list,
                text="还没有金句。点右上角「开始扫描」，程序会从文案库里\n"
                     "找出反复出现的表达；也可以直接在上面手动添加。",
                font=self.t("FONT_BODY", ("微软雅黑", 13)),
                text_color=self.t("SUB", "#8b93a1"),
                justify="left",
            ).pack(pady=50)
            return

        for row in rows:
            self._render_golden_card(row)

    def _render_golden_card(self, row):
        enabled = bool(row.get("enabled"))
        card = ctk.CTkFrame(
            self.golden_list,
            fg_color=self.t("CARD", "#1a1d22"),
            corner_radius=8, border_width=1,
            border_color=self.t("BORDER", "#333942"),
        )
        card.pack(fill="x", padx=6, pady=4)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(9, 4))

        ctk.CTkLabel(
            top, text=row.get("phrase", ""),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
            text_color=self.t("TEXT", "#ffffff") if enabled
            else self.t("SUB", "#8b93a1"),
            anchor="w", justify="left", wraplength=760,
        ).pack(side="left")

        meta = f"{row.get('copy_count', 0)} 条文案 · 共 {row.get('total_hits', 0)} 次"
        if row.get("source_type") == "manual":
            meta += " · 手动添加"

        ctk.CTkLabel(
            top, text=meta,
            font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("ACCENT", "#2dd4bf"),
        ).pack(side="right")

        ops = ctk.CTkFrame(card, fg_color="transparent")
        ops.pack(fill="x", padx=10, pady=(0, 9))

        gid = row["id"]
        self._button(
            ops, "停用" if enabled else "启用",
            lambda g=gid: self._toggle_golden(g), width=58, height=26,
        ).pack(side="left", padx=(0, 6))
        self._button(
            ops, "复制",
            lambda ph=row.get("phrase", ""): self._copy_text(ph),
            width=58, height=26,
        ).pack(side="left", padx=(0, 6))
        self._button(
            ops, "删除", lambda g=gid: self._delete_golden(g),
            width=58, height=26,
        ).pack(side="right")

    def _scan_golden(self):
        from .golden import refresh

        try:
            min_copy = int(self.golden_min_copy.get() or 2)
            min_len = int(self.golden_min_len.get() or 5)
            limit = int(self.golden_limit.get() or 100)
        except ValueError:
            messagebox.showwarning("参数错误", "扫描参数必须是数字", parent=self.win)
            return

        rows, total = self.db.list_copies(limit=1)
        if total < min_copy:
            messagebox.showinfo(
                "数据不足",
                f"文案库只有 {total} 条，少于「最少出现 {min_copy} 条」的要求。\n"
                f"先多录入一些文案，或把这个值调小。",
                parent=self.win,
            )
            return

        def task():
            return refresh(self.db, min_copy=min_copy, min_len=min_len,
                           max_len=24, limit=limit)

        def done(res):
            self._refresh_golden_list()
            self._refresh_golden_tip()
            self.info(
                "扫描完成",
                f"扫描了 {res['scanned']} 条文案，得到 {res['golden']} 条金句。\n"
                f"停用不想用的，创作时勾选「附带金句」即可注入。",
            )

        self._run_async(task, on_ok=done, busy_widgets=(self.golden_scan_btn,))

    def _add_golden_manual(self):
        phrase = self.golden_new.get().strip()
        if not phrase:
            return
        self.db.add_golden({
            "phrase": phrase,
            "copy_count": 0,
            "total_hits": 0,
            "copy_ids": [],
            "source_type": "manual",
            "enabled": 1,
        })
        self.golden_new.delete(0, "end")
        self._refresh_golden_list()
        self._refresh_golden_tip()

    def _toggle_golden(self, gid):
        self.db.toggle_golden(gid)
        self._refresh_golden_list()
        self._refresh_golden_tip()

    def _delete_golden(self, gid):
        """删掉并记进忽略列表 —— 否则下次扫描又会把它挖回来。"""
        from .golden import add_ignored

        phrase = ""
        for r in self.db.list_golden():
            if r["id"] == gid:
                phrase = r.get("phrase", "")
                break
        if phrase:
            add_ignored(self.db, phrase)

        self.db.delete_golden(gid)
        self._refresh_golden_list()
        self._refresh_golden_tip()

    def _clear_golden(self):
        if not messagebox.askyesno(
            "确认", "清空全部金句？手动添加的也会一起清掉。", parent=self.win
        ):
            return
        self.db.clear_golden()
        try:
            from .golden import clear_ignored
            clear_ignored(self.db)
        except Exception:
            pass
        self._refresh_golden_list()
        self._refresh_golden_tip()

    # =========================================================
    # 页面 7：生成记录
    # =========================================================

    def _build_history_page(self):
        p = self.pages["history"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="生成记录",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")
        self._button(head, "清空记录", self._clear_history, width=90).pack(side="right", padx=(8, 0))
        self._button(head, "刷新", self._refresh_history, width=80).pack(side="right")

        body = ctk.CTkFrame(p, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=22, pady=(0, 18))
        # grid：列 0 固定宽（左侧列表），列 1 弹性（详情区）。
        # 之前用 pack side=left + fill=y 时，兄弟 detail 的 expand=True
        # 会把 body 里所有垂直额外空间抢走，his_list 塌陷成 1px 高，
        # 列表里的按钮全部被压成不可见 —— 表现为「生成记录永远是空的」。
        # grid + 卡片外框包住 scrollable，确保 list 撑满整行高度。
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=0, minsize=340)
        body.grid_columnconfigure(1, weight=1)

        list_card = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"),
                                 corner_radius=10)
        list_card.grid(row=0, column=0, sticky="nsw")
        self.his_list = ctk.CTkScrollableFrame(
            list_card, width=332, fg_color="transparent", corner_radius=0)
        self.his_list.pack(fill="both", expand=True, padx=4, pady=4)
        self._fix_wheel_scroll(self.his_list)

        detail = ctk.CTkFrame(body, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        detail.grid(row=0, column=1, sticky="nsew", padx=(14, 0))

        self.his_out = self._textbox(detail, height=400)
        self.his_out.pack(fill="both", expand=True, padx=16, pady=16)

    def _refresh_history(self):
        for w in self.his_list.winfo_children():
            w.destroy()

        rows = self.db.list_generations(limit=200)
        if not rows:
            ctk.CTkLabel(
                self.his_list, text="暂无生成记录",
                font=self.t("FONT_BODY", ("微软雅黑", 13)),
                text_color=self.t("SUB", "#8b93a1"),
            ).pack(pady=40)
            return

        for row in rows:
            tag = "成功" if row.get("ok") else "失败"
            label = f"{row.get('created_at', '')[5:16]}  {tag}  {_short(row.get('requirement', ''), 16)}"
            btn = ctk.CTkButton(
                self.his_list, text=label, anchor="w",
                command=lambda r=row: self._show_generation(r),
                fg_color=self.t("INPUT", "#262a32"),
                hover_color=self.t("HOVER_INPUT", "#2f343d"),
                text_color="#f59e0b" if not row.get("ok") else self.t("TEXT", "#ffffff"),
                height=34, corner_radius=8,
                font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            )
            btn.pack(fill="x", padx=8, pady=3)

    def _show_generation(self, row):
        self.his_out.delete("1.0", "end")
        lines = [
            f"时间：{row.get('created_at', '')}",
            f"模型：{row.get('model', '')}",
            f"状态：{'成功' if row.get('ok') else '失败'}",
            f"耗时：{row.get('elapsed_ms', 0)} ms   "
            f"tokens：{row.get('tokens_in', 0)} in / {row.get('tokens_out', 0)} out",
            "",
            f"需求：{row.get('requirement', '')}",
        ]
        try:
            filters = json.loads(row.get("filters_json", "") or "{}")
            if filters:
                lines.append("筛选条件：" + "  ".join(
                    f"{k}={v}" for k, v in filters.items() if v))
        except Exception:
            pass

        try:
            refs = json.loads(row.get("ref_ids", "") or "[]")
            if refs:
                lines.append(f"参考文案 ID：{refs}")
        except Exception:
            pass

        lines += ["", "─" * 46, "", row.get("result", "") or "(无结果)"]
        if row.get("error"):
            lines += ["", "错误信息：", row["error"]]

        self.his_out.insert("1.0", "\n".join(lines))

    def _clear_history(self):
        if not messagebox.askyesno("确认", "清空全部生成记录？文案库不受影响。", parent=self.win):
            return
        self.db.clear_generations()
        self.his_out.delete("1.0", "end")
        self._refresh_history()

    # =========================================================
    # 页面 6：AI 设置
    # =========================================================

    def _build_settings_page(self):
        p = self.pages["settings"]

        head = ctk.CTkFrame(p, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 10))
        ctk.CTkLabel(
            head, text="AI 设置",
            font=self.t("FONT_H1", ("微软雅黑", 17, "bold")),
            text_color=self.t("TEXT", "#ffffff"),
        ).pack(side="left")

        card = ctk.CTkFrame(p, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        card.pack(fill="x", padx=22, pady=(0, 12))

        form = ctk.CTkFrame(card, fg_color="transparent")
        form.pack(fill="x", padx=18, pady=16)

        self.set_base = self._add_setting_row(form, 0, "Base URL", "https://api.deepseek.com", 420)
        self.set_model = self._add_setting_row(form, 1, "模型名称", "deepseek-chat", 420)

        self._label(form, "API Key").grid(row=4, column=0, sticky="w", pady=(10, 2))
        self.set_key = self._entry(form, width=420)
        self.set_key.configure(show="*")
        self.set_key.grid(row=5, column=0, sticky="w")

        self.set_key_tip = ctk.CTkLabel(
            form, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"), anchor="w",
        )
        self.set_key_tip.grid(row=6, column=0, sticky="w", pady=(4, 0))

        nums = ctk.CTkFrame(form, fg_color="transparent")
        nums.grid(row=7, column=0, sticky="w", pady=(14, 0))
        self.set_temp = self._add_inline(nums, "Temperature", "0.7", 120)
        self.set_max = self._add_inline(nums, "最大输出", "4000", 120)
        self.set_timeout = self._add_inline(nums, "超时(秒)", "90", 120)

        bar = ctk.CTkFrame(card, fg_color="transparent")
        bar.pack(fill="x", padx=18, pady=(0, 16))
        self.set_test_btn = self._button(bar, "测试连接", self._test_connection,
                                         accent=True, width=110)
        self.set_test_btn.pack(side="left", padx=(0, 10))
        self._button(bar, "保存", self._save_settings, width=90).pack(side="left", padx=(0, 10))
        self._button(bar, "清除 Key", self._clear_key, width=90).pack(side="left")
        self.set_status = ctk.CTkLabel(
            bar, text="", font=self.t("FONT_LABEL", ("微软雅黑", 12)),
            text_color=self.t("SUB", "#8b93a1"),
        )
        self.set_status.pack(side="right")

        tip = ctk.CTkFrame(p, fg_color=self.t("CARD", "#1a1d22"), corner_radius=10)
        tip.pack(fill="both", expand=True, padx=22, pady=(0, 18))
        ctk.CTkLabel(
            tip,
            text=(
                "说明\n\n"
                "· API Key 用 Windows DPAPI 加密后存在本地数据库，绑定当前 Windows 账户，\n"
                "  换电脑或换账户需要重新填写，不会写入 config.json（避免被主程序覆盖）。\n\n"
                "· 任何兼容 OpenAI 接口的服务都能接：DeepSeek / 豆包火山方舟 / 通义 DashScope\n"
                "  / 智谱 / OpenAI / 本地 Ollama。\n\n"
                "· DeepSeek 填 https://api.deepseek.com，模型 deepseek-chat 即可。\n"
                "  火山方舟需要在模型名里填 Endpoint ID。\n\n"
                "· 温度越低越稳定（拆解建议 0.3），越高越发散（创作建议 0.7-0.9）。"
            ),
            font=self.t("FONT_BODY", ("微软雅黑", 13)),
            text_color=self.t("SUB", "#8b93a1"),
            anchor="w", justify="left",
        ).pack(fill="both", expand=True, padx=20, pady=16)

    def _add_setting_row(self, parent, row, label, placeholder, width):
        self._label(parent, label).grid(row=row * 2, column=0, sticky="w", pady=(10, 2))
        e = self._entry(parent, placeholder, width=width)
        e.grid(row=row * 2 + 1, column=0, sticky="w")
        return e

    def _add_inline(self, parent, label, default, width):
        cell = ctk.CTkFrame(parent, fg_color="transparent")
        cell.pack(side="left", padx=(0, 18))
        self._label(cell, label).pack(anchor="w")
        e = self._entry(cell, width=width)
        e.insert(0, default)
        e.pack(anchor="w")
        return e

    def _load_settings_into_ui(self):
        vals = self.db.get_settings(SET_KEYS)
        for entry, key in (
            (self.set_base, "ai.base_url"),
            (self.set_model, "ai.model"),
            (self.set_temp, "ai.temperature"),
            (self.set_max, "ai.max_tokens"),
            (self.set_timeout, "ai.timeout"),
        ):
            entry.delete(0, "end")
            entry.insert(0, vals.get(key) or DEFAULTS.get(key, ""))

        enc = vals.get("ai.api_key_enc", "")
        plain = unprotect(enc)
        self.set_key.delete(0, "end")
        if plain:
            self.set_key_tip.configure(
                text=f"已保存（{masked(plain)}），"
                     f"{'DPAPI 加密' if enc.startswith('ENC1:') else '降级存储'}。"
                     f"留空则不修改"
            )
        else:
            self.set_key_tip.configure(text="尚未配置 API Key")

    def _save_settings(self):
        base = self.set_base.get().strip().rstrip("/")
        model = self.set_model.get().strip()
        key = self.set_key.get().strip()

        if not base:
            messagebox.showwarning("缺少配置", "请填写 Base URL", parent=self.win)
            return
        if not model:
            messagebox.showwarning("缺少配置", "请填写模型名称", parent=self.win)
            return

        temp_s = self.set_temp.get().strip() or DEFAULTS["ai.temperature"]
        max_s = self.set_max.get().strip() or DEFAULTS["ai.max_tokens"]
        to_s = self.set_timeout.get().strip() or DEFAULTS["ai.timeout"]

        try:
            float(temp_s)
            int(max_s)
            int(to_s)
        except ValueError:
            messagebox.showwarning("格式错误",
                                   "Temperature 需为小数，最大输出/超时需为整数", parent=self.win)
            return

        self.db.set_setting("ai.base_url", base)
        self.db.set_setting("ai.model", model)
        self.db.set_setting("ai.temperature", temp_s)
        self.db.set_setting("ai.max_tokens", max_s)
        self.db.set_setting("ai.timeout", to_s)

        if key:
            enc = protect(key)
            if not enc:
                self.err("保存失败", "API Key 加密失败，请重试")
                return
            self.db.set_setting("ai.api_key_enc", enc)

        self._reload_client()
        self._refresh_stats()
        self.set_status.configure(text="已保存 " + self._now_hm())
        self.info("已保存", "配置已保存并生效")

    def _now_hm(self):
        from datetime import datetime
        return datetime.now().strftime("%H:%M:%S")

    def _clear_key(self):
        if not messagebox.askyesno("确认", "清除已保存的 API Key？", parent=self.win):
            return
        self.db.set_setting("ai.api_key_enc", "")
        self.set_key.delete(0, "end")
        self._reload_client()
        self._load_settings_into_ui()
        self.set_status.configure(text="Key 已清除")

    def _test_connection(self):
        base = self.set_base.get().strip().rstrip("/")
        model = self.set_model.get().strip()
        key = self.set_key.get().strip()

        if not key:
            saved = unprotect(self.db.get_setting("ai.api_key_enc", ""))
            if not saved:
                messagebox.showwarning("缺少 Key", "请先填写 API Key", parent=self.win)
                return
            key = saved

        if not base or not model:
            messagebox.showwarning("缺少配置", "请填写 Base URL 和模型名称", parent=self.win)
            return

        try:
            to_s = int(self.set_timeout.get().strip() or DEFAULTS["ai.timeout"])
        except ValueError:
            to_s = 90

        probe = AIClient(base_url=base, api_key=key, model=model, timeout=to_s)
        self.set_status.configure(text="测试中…")

        def task():
            return probe.test_connection()

        def done(res):
            ok, msg = res
            if ok:
                self.set_status.configure(text="连接成功")
                self.info("连接成功", msg)
            else:
                self.set_status.configure(text="连接失败")
                self.err("连接失败", msg)

        self._run_async(task, on_ok=done, busy_widgets=(self.set_test_btn,))
