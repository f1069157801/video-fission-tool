# -*- coding: utf-8 -*-
"""
AI 文案中心（V13 网页版）桥接层
- pywebview 开窗，加载 web_cw/index.html
- CwApi 暴露给前端调用（window.pywebview.api.xxx()）
- 长任务（AI 调用 / 扫描）走后台线程，结果用事件推给前端（window.__cwEvents）

页面共 9 个：文案库 / AI 创作 / AI 入库 / Prompt / 产品资料 /
合规词库 / 金句库 / 生成记录 / AI 设置。
业务逻辑直接复用 copywriting 包（database / generator / analyzer / compliance / golden），
本文件只做「界面状态 <-> 后端函数」的搬运。
"""

import ctypes
import json
import os
import re
import threading
import time
import traceback

# 必须在 import webview 之前设置：部分机器/会话下 WebView2 沙箱起不来会白屏
os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--no-sandbox")

import webview

import core
from copywriting import (AIClient, AIError, CopyDB, PromptManager,
                         analyze_copy, generate_copies, protect, unprotect)
from copywriting.analyzer import extract_review, merge_into_copy
from copywriting.compliance import (apply_fixes, collect_fixes, scan_typos)
from copywriting.database import SCOPE_VALUES, normalize_project
from copywriting.prompt_manager import MODE_LABELS, TEMPLATE_HINTS
from copywriting.security import is_secure, masked

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_INDEX = os.path.join(HERE, "web_cw", "index.html")

APP_VERSION = "2.3.0"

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
    return s if len(s) <= n else s[:n - 1] + "…"


# =========================================================
# 事件通道：任意线程 → 队列 → 定时批量推给 JS
# =========================================================

_window = None
_ready = threading.Event()
_q = []
_q_lock = threading.Lock()
_q_cond = threading.Condition(_q_lock)

# 后端服务（进程级单例）
db = None
pm = None
client = None
_client_lock = threading.RLock()

_last_results = []          # 最近一次 AI 创作的结果（一键替换 / 全部入库用）
_busy = False
_busy_lock = threading.Lock()


def _emit(kind, data=None):
    with _q_cond:
        _q.append({"kind": kind, "data": data})
        _q_cond.notify()


def _flush_loop():
    while True:
        with _q_cond:
            if not _q:
                _q_cond.wait(timeout=1.0)
            if not _q:
                continue
            if _window is None or not _ready.is_set():
                time.sleep(0.05)
                continue
            batch = _q[:]
            _q.clear()
        try:
            payload = json.dumps(batch, ensure_ascii=True, default=str)
            _window.evaluate_js(
                "window.__cwEvents && window.__cwEvents(%s)" % payload
            )
        except Exception as e:
            try:
                core.log_error("[cw_webui] 推送事件到前端失败：%s" % e)
            except Exception:
                pass


def _init_services():
    global db, pm, client
    db = CopyDB(os.path.join(core.DATA_DIR, "copywriting.db"))
    pm = PromptManager(db)
    pm.ensure_builtin()
    client = AIClient()
    _reload_client()


def _reload_client():
    vals = db.get_settings(SET_KEYS)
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
    with _client_lock:
        client.configure(
            base_url=vals.get("ai.base_url") or DEFAULTS["ai.base_url"],
            api_key=key,
            model=vals.get("ai.model") or DEFAULTS["ai.model"],
            temperature=temp,
            max_tokens=maxt,
            timeout=timeout,
        )


# ---------------- 候选值（预设 + 库内已有 + 最近输入） ----------------

def _recent_values(col):
    try:
        raw = db.get_setting("ui.recent_values", "")
        obj = json.loads(raw) if raw else {}
        return list((obj or {}).get(col, []))
    except Exception:
        return []


def _remember_value(col, value):
    value = (value or "").strip()
    if not value:
        return
    if col == "project":
        value = normalize_project(value)
        if not value:
            return
    try:
        raw = db.get_setting("ui.recent_values", "")
        obj = json.loads(raw) if raw else {}
        if not isinstance(obj, dict):
            obj = {}
        lst = obj.get(col, [])
        if value in lst:
            lst.remove(value)
        lst.insert(0, value)
        obj[col] = lst[:30]
        db.set_setting("ui.recent_values", json.dumps(obj, ensure_ascii=False))
    except Exception:
        pass


def _merged_values(preset, col):
    out = list(preset or [])
    try:
        for v in db.all_values(col):
            if v and v not in out:
                out.append(v)
    except Exception:
        pass
    for v in _recent_values(col):
        if col == "project":
            v = normalize_project(v)
        if v and v not in out:
            out.append(v)
    return out


def _split_input(text):
    parts = re.split(r"^\s*-{3,}\s*$", text or "", flags=re.M)
    return [p.strip() for p in parts if p.strip()]


def _review_of(result, content=""):
    """AI 复核 + 本地错别字词典兜底（AI 漏掉的本地补上）。"""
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


def _start_task(kind, task):
    """在后台线程跑一个长任务，完成后推 <kind>_done 事件。"""
    global _busy
    with _busy_lock:
        if _busy:
            return {"ok": False, "msg": "还有任务在执行，请稍候"}
        _busy = True

    def worker():
        global _busy
        try:
            res = task()
        except AIError as e:
            _emit(kind + "_done", {"ok": False, "error": str(e)})
        except Exception as e:
            _emit("log", traceback.format_exc())
            _emit(kind + "_done", {"ok": False,
                                   "error": f"{type(e).__name__}: {e}"})
        else:
            # task 可能自己返回 {ok: False, msg: ...}（业务失败但没抛异常）
            if isinstance(res, dict) and res.get("ok") is False:
                _emit(kind + "_done", res)
            else:
                out = dict(res) if isinstance(res, dict) else {"data": res}
                out.setdefault("ok", True)
                _emit(kind + "_done", out)
        finally:
            with _busy_lock:
                _busy = False

    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "started": True}


# ---------------- 剪贴板（ctypes，直接走 Windows API，不依赖 Tk） ----------------

def _clipboard_set(text):
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

    data = (text + "\0").encode("utf-16-le")
    opened = False
    for _ in range(12):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.04)
    if not opened:
        raise RuntimeError("剪贴板被其它程序占用，请稍后重试")
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        user32.CloseClipboard()


# =========================================================
# 暴露给前端的 API
# =========================================================

class CwApi:
    # ---------- 初始化 / 元信息 ----------

    def frontend_ready(self):
        _ready.set()
        return True

    def get_theme(self):
        """实时读磁盘上的主题，给两个窗口低频同步用"""
        try:
            t = (core._load_config() or {}).get("theme", "dark")
            return t if t in ("dark", "light") else "dark"
        except Exception:
            return "dark"

    def get_init(self):
        return {
            "app": {"name": "AI 文案中心", "version": APP_VERSION},
            "nav": [[k, v] for k, v in NAV_ITEMS],
            "hot_levels": [[label, v] for label, v in HOT_LEVELS],
            "hot_labels": HOT_LABELS,
            "hot_colors": HOT_COLORS,
            "mode_labels": MODE_LABELS,
            "secure": is_secure(),
            "stats": db.stats(),
            "presets": {
                "project": PRESET_PROJECTS,
                "copy_type": PRESET_TYPES,
                "mechanism": PRESET_MECHANISMS,
                "platform": PRESET_PLATFORMS,
                "scope": PRESET_SCOPES,
            },
            "filter_options": self.filter_options(),
            "generate_options": self.generate_options(),
            "golden_tip": self._golden_tip(),
            "compliance_tip": self._compliance_tip(),
            "theme": (core.cfg or {}).get("theme", "dark"),
        }

    def set_theme(self, theme):
        """记住亮色 / 暗色皮肤（和主界面共用 config.json 里的 theme 字段）"""
        try:
            if theme in ("dark", "light"):
                cur = core._load_config() or {}
                cur["theme"] = theme
                core._save_config(cur, quiet=True)
                core.cfg.update(cur)
            return {"ok": True, "theme": (core.cfg or {}).get("theme", "dark")}
        except Exception:
            return {"ok": False, "msg": traceback.format_exc()}

    def get_stats(self):
        return {"stats": db.stats(), "secure": is_secure()}

    def _golden_tip(self):
        try:
            n = len([r for r in db.list_golden() if r.get("enabled")])
            return f"金句库当前 {n} 条，可在「金句库」页扫描或手动添加"
        except Exception:
            return ""

    def _compliance_tip(self):
        try:
            from copywriting.compliance import load_replacements, load_words
            w = load_words(db)
            n_repl = len(load_replacements(db))
            return (f"词库：高危 {len(w['high'])} 条 / 中危 {len(w['medium'])} 条，"
                    f"替换对照 {n_repl} 条，可在「合规词库」页增删")
        except Exception:
            return ""

    def copy_text(self, text):
        try:
            _clipboard_set(str(text or ""))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def close_window(self):
        try:
            if _window is not None:
                _window.destroy()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    # ---------- 文案库 ----------

    def filter_options(self):
        return {
            "project": [""] + _merged_values(PRESET_PROJECTS, "project"),
            "copy_type": [""] + _merged_values(PRESET_TYPES, "copy_type"),
            "mechanism": [""] + _merged_values(PRESET_MECHANISMS, "mechanism"),
            "scope": [""] + _merged_values(PRESET_SCOPES, "scope"),
            "brand": [""] + _merged_values([], "brand"),
            "industry": [""] + _merged_values([], "industry"),
        }

    def library_list(self, filters):
        f = filters or {}
        hot_text = (f.get("hot") or "").strip()
        hot = dict(HOT_LEVELS).get(hot_text) if hot_text else None
        rows, total = db.list_copies(
            keyword=(f.get("kw") or "").strip(),
            project=(f.get("project") or "").strip() or None,
            copy_type=(f.get("copy_type") or "").strip() or None,
            mechanism=(f.get("mechanism") or "").strip() or None,
            favorite=True if f.get("fav") else None,
            hot=hot,
            scope=(f.get("scope") or "").strip() or None,
            brand=(f.get("brand") or "").strip() or None,
            industry=(f.get("industry") or "").strip() or None,
            limit=200,
            order="created_desc",
        )
        return {"rows": rows, "total": int(total)}

    def get_copy(self, cid):
        try:
            return db.get_copy(int(cid)) or {}
        except Exception:
            return {}

    def toggle_favorite(self, cid):
        try:
            new = db.toggle_favorite(int(cid))
            return {"ok": True, "fav": new}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def delete_copy(self, cid):
        try:
            db.delete_copy(int(cid))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def check_dup(self, content, exclude_id=None):
        try:
            return db.find_dup_level(content or "", exclude_id=exclude_id)
        except Exception:
            return {"level": "none", "similarity": 0.0}

    def save_copy(self, cid, data):
        data = dict(data or {})
        text = (data.get("content") or "").strip()
        if not text:
            return {"ok": False, "msg": "文案正文不能为空"}
        data["content"] = text
        try:
            data["rating"] = int(data.get("rating", 0) or 0)
        except Exception:
            data["rating"] = 0
        data["is_favorite"] = int(data.get("is_favorite", 0) or 0)
        data["analyzed"] = 1 if (data.get("structure") or data.get("mechanism")) else 0
        if not data.get("project"):
            data["project"] = "通用"
        if not data.get("scope"):
            data["scope"] = "自家"
        # 产品分类已并入项目：product 与 project 同步
        data["product"] = data["project"]
        try:
            if cid:
                db.update_copy(int(cid), data)
                new_id = int(cid)
            else:
                new_id = db.add_copy(data)
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        for col in ("project", "copy_type", "mechanism", "platform",
                    "scope", "brand", "industry"):
            _remember_value(col, str(data.get(col) or ""))
        return {"ok": True, "id": new_id}

    def reanalyze_copy(self, cid):
        try:
            row = db.get_copy(int(cid))
        except Exception:
            row = None
        if not row:
            return {"ok": False, "msg": "文案不存在"}
        ok, why = client.is_ready()
        if not ok:
            return {"ok": False, "msg": why + "\n请先到「AI 设置」填写并测试连接",
                    "goto": "settings"}
        cid = int(cid)

        def task():
            result = analyze_copy(client, row.get("content", ""),
                                  known_product=row.get("project", ""),
                                  prompt_manager=pm)
            data = merge_into_copy(result, row)
            db.update_copy(cid, data)
            return {"id": cid}
        return _start_task("reanalyze", task)

    # ---------- AI 创作 ----------

    def generate_options(self):
        try:
            products = db.product_names()
        except Exception:
            products = []
        if not products:
            products = PRESET_PROJECTS
        prompts, default_pid = [], None
        try:
            for row in pm.list_prompts(scene="generate"):
                if not row.get("enabled"):
                    continue
                # 下拉框只放内置模板 + 自定义模板 + 默认模板；
                # 升级时自动留存的「（用户版）」副本不拿出来，免得列表里一堆同名的
                if ("（用户版）" in (row.get("name") or "")
                        and not row.get("is_default")):
                    continue
                prompts.append({
                    "id": row["id"],
                    "name": row["name"],
                    "is_default": bool(row.get("is_default")),
                    "hint": TEMPLATE_HINTS.get(row["name"], ""),
                })
                if row.get("is_default") and not default_pid:
                    default_pid = row["id"]
        except Exception:
            prompts = []
        return {
            "products": [""] + list(products),
            "project": [""] + _merged_values(PRESET_PROJECTS, "project"),
            "scope": [""] + _merged_values(PRESET_SCOPES, "scope"),
            "copy_type": [""] + _merged_values(PRESET_TYPES, "copy_type"),
            "mechanism": [""] + _merged_values(PRESET_MECHANISMS, "mechanism"),
            "platform": [""] + _merged_values(PRESET_PLATFORMS, "platform"),
            "prompts": prompts,
            "default_prompt_id": default_pid,
        }

    def last_deal(self, product):
        name = (product or "").strip()
        if not name:
            return {"ok": False, "msg": "请先在「② 输出方向」里选好输出产品"}
        try:
            p = db.get_product_by_name(name)
        except Exception:
            p = {}
        deal = (p.get("last_deal") or "").strip() if p else ""
        if not deal:
            return {"ok": False,
                    "msg": f"「{name}」还没存过机制。\n现在填一次，下次就能一键带出。"}
        return {"ok": True, "deal": deal, "name": name}

    def generate(self, payload):
        global _last_results
        p = payload or {}
        ok, why = client.is_ready()
        if not ok:
            return {"ok": False, "msg": why + "\n请先到「AI 设置」填写并测试连接",
                    "goto": "settings"}

        requirement = (p.get("requirement") or "").strip()

        # 选中的生成模板（不传就用默认模板）
        tpl_row = None
        try:
            tid = p.get("prompt_id")
            if tid:
                tpl_row = pm.get(int(tid))
            elif p.get("prompt_name"):
                for row in pm.list_prompts(scene="generate"):
                    if row["name"] == p["prompt_name"]:
                        tpl_row = row
                        break
        except Exception:
            tpl_row = None
        if (p.get("prompt_id") or p.get("prompt_name")) and not tpl_row:
            return {"ok": False, "msg": "找不到选中的提示词模板，请重新选择（可能已被删除）"}
        if tpl_row and (tpl_row.get("scene") != "generate" or not tpl_row.get("enabled")):
            return {"ok": False, "msg": "选中的提示词模板不可用（已停用或不是创作场景），请换一个模板"}
        tpl_name = (tpl_row or {}).get("name") or ""
        tpl_id = (tpl_row or {}).get("id")

        # 换品复刻 / 去 AI 味润色不强制写需求，留空也能跑
        optional_req = ("换品复刻" in tpl_name) or ("去 AI 味" in tpl_name)
        if not requirement and not optional_req:
            return {"ok": False, "msg": "请先写创作需求，哪怕是「突出性价比」一句话"}

        product = (p.get("product") or "").strip()
        project = (p.get("project") or "").strip()
        scope = (p.get("scope") or "").strip()
        ctype = (p.get("copy_type") or "").strip()
        mech = (p.get("mechanism") or "").strip()
        platform = (p.get("platform") or "").strip()
        try:
            count = int(p.get("count") or 3)
        except Exception:
            count = 3

        rewrite_id = p.get("ref_lock_id") or None
        if rewrite_id:
            ref_count = 1
            try:
                ref_ids = [int(rewrite_id)]
            except Exception:
                ref_ids = None
        else:
            try:
                ref_count = int(p.get("ref_count") or 0) if p.get("use_ref") else 0
            except Exception:
                ref_count = 0
            ref_ids = None

        mode = p.get("mode") or "structure_rhythm"
        compliance = bool(p.get("compliance"))
        try:
            golden_count = int(p.get("golden_count") or 0) if p.get("golden") else 0
        except Exception:
            golden_count = 0
        deal = (p.get("deal") or "").strip()
        model_name = client.model

        # 新输入的产品/类型/机制立刻记进候选，下次不用重打
        for col, val in (("product", product), ("copy_type", ctype),
                         ("mechanism", mech), ("platform", platform),
                         ("project", project), ("scope", scope)):
            _remember_value(col, val)

        def task():
            global _last_results
            try:
                res = generate_copies(
                    client, pm, db,
                    requirement=requirement, product=product, project=project,
                    copy_type=ctype, mechanism=mech, platform=platform,
                    ref_count=ref_count, ref_ids=ref_ids, scope=scope,
                    mode=mode, count=count, compliance=compliance,
                    golden_count=golden_count, current_deal=deal,
                    prompt_id=tpl_id,
                )
            except Exception as e:
                try:
                    db.add_generation({
                        "scene": "generate", "model": model_name,
                        "requirement": requirement, "result": "",
                        "ok": False, "error": str(e)[:2000],
                    })
                except Exception:
                    pass
                raise

            results = list(res.get("results", []) or [])
            _last_results = list(results)
            refs = res.get("refs", [])
            usage = res.get("usage", {}) or {}
            try:
                db.add_generation({
                    "scene": "generate",
                    "prompt_id": res.get("prompt_id"),
                    "model": usage.get("model", model_name),
                    "requirement": requirement,
                    "filters_json": {
                        "product": product, "project": project, "scope": scope,
                        "copy_type": ctype, "mechanism": mech,
                        "platform": platform, "mode": mode, "count": count,
                        "ref_count": ref_count, "ref_locked": rewrite_id or "",
                        "template": tpl_name,
                    },
                    "ref_ids": [r.get("id") for r in refs if r.get("id") is not None],
                    "result": "\n---\n".join(results),
                    "tokens_in": usage.get("tokens_in", 0),
                    "tokens_out": usage.get("tokens_out", 0),
                    "elapsed_ms": res.get("elapsed_ms", 0),
                    "ok": True,
                })
            except Exception:
                pass

            comp = res.get("compliance") or {}
            return {
                "results": results,
                "refs": [{
                    "id": r.get("id"),
                    "product": r.get("product") or r.get("project") or "",
                    "mechanism": r.get("mechanism") or "",
                } for r in refs],
                "usage": {"tokens_in": usage.get("tokens_in", 0),
                          "tokens_out": usage.get("tokens_out", 0),
                          "model": usage.get("model", model_name)},
                "elapsed_ms": res.get("elapsed_ms", 0),
                "compliance_enabled": bool(comp.get("enabled")),
                "checks": comp.get("checks") or [],
                "rewrite_id": rewrite_id or "",
                "prompt_id": res.get("prompt_id"),
                "template": tpl_name,
            }

        return _start_task("generate", task)

    def auto_replace_risk(self):
        global _last_results
        if not _last_results:
            return {"ok": False, "msg": "还没有生成结果"}
        from copywriting.compliance import (AUTO_SAFE_REPL,
                                            load_custom_replacements,
                                            load_replacements, load_words, scan)
        repl = load_replacements(db)
        words = load_words(db)
        custom_repl = load_custom_replacements(db)
        auto_words = (AUTO_SAFE_REPL | set(custom_repl.keys()))

        applied = {}
        new_results = []
        for text in _last_results:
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
            return {"ok": False,
                    "msg": "当前命中的风险词都建议人工改写\n"
                           "（如「第一 / 绝对」容易嵌在正常短语里，自动换会改坏句子），\n"
                           "请参考每条下方的「建议改成」手动调整。"}

        _last_results = new_results
        checks = []
        for i, one in enumerate(new_results, 1):
            hits = scan(one, words)
            if hits:
                checks.append({"index": i, "hits": hits})
        return {"ok": True, "results": new_results, "applied": applied,
                "checks": checks}

    def save_results(self, meta):
        if not _last_results:
            return {"ok": False, "msg": "还没有生成结果"}
        m = meta or {}
        product = (m.get("product") or "").strip()
        ctype = (m.get("copy_type") or "").strip()
        mech = (m.get("mechanism") or "").strip()
        platform = (m.get("platform") or "").strip()

        n = 0
        dup_n = 0
        fuzzy_hits = []
        for text in _last_results:
            if not text.strip():
                continue
            dup = db.find_dup_level(text.strip())
            level = dup.get("level")
            if level == "exact":
                dup_n += 1
                continue
            if level == "fuzzy":
                fuzzy_hits.append({
                    "text": _short(text, 30),
                    "id": dup.get("id"),
                    "title": dup.get("title") or "未命名",
                    "similarity": dup.get("similarity", 0),
                })
            db.add_copy({
                "content": text.strip(),
                "title": _short(text, 20),
                "project": product or "通用",
                "product": product,
                "scope": "自家",
                "copy_type": ctype,
                "mechanism": mech,
                "platform": platform,
                "source": "AI 生成",
                "analyzed": 0,
            })
            n += 1
        return {"ok": True, "saved": n, "dup_n": dup_n,
                "fuzzy": fuzzy_hits[:5], "fuzzy_n": len(fuzzy_hits)}

    # ---------- AI 入库（拆解） ----------

    def analyze_screen(self, text):
        blocks = _split_input(text or "")
        if not blocks:
            return {"ok": False, "msg": "请先粘贴要拆解的文案"}
        from copywriting.database import _content_hash

        first_of = {}
        batch_dup_idx = set()
        for i, b in enumerate(blocks):
            h = _content_hash(b)
            if h:
                if h in first_of:
                    batch_dup_idx.add(i)
                else:
                    first_of[h] = i
        dups = [db.find_dup_level(b) for b in blocks]
        exact_idx = {i for i, d in enumerate(dups) if d.get("level") == "exact"}
        fuzzy_map = {i: d for i, d in enumerate(dups)
                     if d.get("level") == "fuzzy" and i not in exact_idx}
        clean_n = sum(1 for i in range(len(blocks))
                      if i not in exact_idx and i not in batch_dup_idx
                      and i not in fuzzy_map)
        fuzzy_items = [{
            "idx": i,
            "preview": _short(blocks[i], 90),
            "dup": {
                "id": fuzzy_map[i].get("id"),
                "title": fuzzy_map[i].get("title") or "未命名",
                "similarity": fuzzy_map[i].get("similarity", 0),
                "content_preview": _short(fuzzy_map[i].get("content_preview") or "", 70),
            },
        } for i in sorted(fuzzy_map)]
        return {"ok": True, "blocks": blocks, "clean_n": clean_n,
                "exact_n": len(exact_idx), "batch_n": len(batch_dup_idx),
                "fuzzy_n": len(fuzzy_map), "fuzzy_items": fuzzy_items}

    def analyze_run(self, blocks, keep_idx, opts):
        blocks = [str(b) for b in (blocks or []) if str(b).strip()]
        if not blocks:
            return {"ok": False, "msg": "请先粘贴要拆解的文案"}
        ok, why = client.is_ready()
        if not ok:
            return {"ok": False, "msg": why + "\n请先到「AI 设置」填写并测试连接",
                    "goto": "settings"}

        o = opts or {}
        known = (o.get("product") or "").strip()
        known_type = (o.get("copy_type") or "").strip()
        known_scope = (o.get("scope") or "").strip() or "自家"
        auto_fix = bool(o.get("autofix"))
        keep = set(int(x) for x in (keep_idx or []))

        _remember_value("project", known)
        _remember_value("scope", known_scope)
        if known_type:
            _remember_value("copy_type", known_type)

        from copywriting.database import _content_hash
        first_of = {}
        batch_dup_idx = set()
        for i, b in enumerate(blocks):
            h = _content_hash(b)
            if h:
                if h in first_of:
                    batch_dup_idx.add(i)
                else:
                    first_of[h] = i
        dups = [db.find_dup_level(b) for b in blocks]
        exact_idx = {i for i, d in enumerate(dups) if d.get("level") == "exact"}
        fuzzy_map = {i: d for i, d in enumerate(dups)
                     if d.get("level") == "fuzzy" and i not in exact_idx}

        work = []
        for i, b in enumerate(blocks):
            if i in exact_idx or i in batch_dup_idx:
                continue
            if i in fuzzy_map and i not in keep:
                continue
            work.append((b, fuzzy_map.get(i)))
        if not work:
            return {"ok": False,
                    "msg": "全部为重复文案，未消耗 token，可直接到「文案库」查看。"}

        def task():
            saved = []
            for block, fuzzy in work:
                result = analyze_copy(client, block, known_product=known,
                                      prompt_manager=pm)
                review = _review_of(result, block)
                content = block
                applied = []
                if auto_fix:
                    fixes = collect_fixes(block, scan_typos(block),
                                          review.get("typos"))
                    content, applied = apply_fixes(block, fixes)
                data = merge_into_copy(result, {"content": content,
                                                "product": known})
                if known_type:
                    data["copy_type"] = known_type
                data["scope"] = known_scope
                if not data.get("project"):
                    data["project"] = known or "通用"
                cid = db.add_copy(data)
                saved.append({
                    "cid": cid,
                    "data": data,
                    "review": review,
                    "fixes": applied,
                    "fuzzy": ({"id": fuzzy.get("id"),
                               "title": fuzzy.get("title") or "未命名",
                               "similarity": fuzzy.get("similarity", 0)}
                              if fuzzy else None),
                })
            kept_fuzzy = sum(1 for i in fuzzy_map if i in keep)
            return {
                "saved": saved,
                "exact_n": len(exact_idx),
                "batch_n": len(batch_dup_idx),
                "fuzzy_skipped": len(fuzzy_map) - kept_fuzzy,
            }

        return _start_task("analyze", task)

    def batch_analyze(self, confirm=False):
        ok, why = client.is_ready()
        if not ok:
            return {"ok": False, "msg": why, "goto": "settings"}
        rows, total = db.list_copies(analyzed=0, limit=500)
        if not rows:
            return {"ok": False, "msg": "没有待拆解的文案"}
        if not confirm:
            return {"ok": True, "confirm": len(rows)}

        def task():
            done_n = 0
            for row in rows:
                try:
                    result = analyze_copy(client, row.get("content", ""),
                                          known_product=row.get("project", ""),
                                          prompt_manager=pm)
                    db.update_copy(row["id"], merge_into_copy(result, row))
                    done_n += 1
                except Exception:
                    continue
            return {"n": done_n, "total": len(rows)}
        return _start_task("batch", task)

    # ---------- Prompt ----------

    def list_prompts(self):
        return pm.list_prompts()

    def get_prompt(self, pid):
        try:
            return pm.get(int(pid)) or {}
        except Exception:
            return {}

    def prompt_vars(self, template):
        try:
            return PromptManager.placeholders(template or "")
        except Exception:
            return []

    def save_prompt(self, data):
        d = dict(data or {})
        name = (d.get("name") or "").strip()
        template = (d.get("template") or "").strip()
        if not name:
            return {"ok": False, "msg": "请填写模板名称"}
        if not template:
            return {"ok": False, "msg": "提示词模板不能为空"}
        d["name"] = name
        d["template"] = template
        d["scene"] = (d.get("scene") or "generate").strip()
        d["system"] = (d.get("system") or "").strip()
        d["variables"] = PromptManager.placeholders(template)
        d["enabled"] = 1 if d.get("enabled") else 0
        try:
            pid = d.get("id")
            if pid:
                old = pm.get(int(pid))
                if old:
                    d["is_builtin"] = old.get("is_builtin", 0)
                    d["is_default"] = old.get("is_default", 0)
            new_id = pm.save(d)
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "id": new_id}

    def set_default_prompt(self, pid):
        try:
            pm.set_default(int(pid))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def reset_prompt(self, pid):
        try:
            row = pm.get(int(pid))
        except Exception:
            row = None
        if not row or not row.get("is_builtin"):
            return {"ok": False, "msg": "只有内置模板可以恢复"}
        pm.reset_builtin(row["name"])
        return {"ok": True, "row": pm.get(int(pid)) or {}}

    def delete_prompt(self, pid):
        try:
            if not pm.delete(int(pid)):
                return {"ok": False, "msg": "内置模板不能删除，可停用"}
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True}

    # ---------- 产品资料 ----------

    def list_products(self):
        try:
            return db.list_products()
        except Exception:
            return []

    def get_product(self, pid):
        try:
            return db.get_product(int(pid)) or {}
        except Exception:
            return {}

    def save_product(self, data):
        d = dict(data or {})
        name = (d.get("name") or "").strip()
        if not name:
            return {"ok": False, "msg": "产品名不能空"}
        d["name"] = name
        d["enabled"] = 1 if d.get("enabled") else 0
        try:
            pid = db.save_product(d)
        except Exception as e:
            return {"ok": False, "msg": f"可能已经有同名产品了。\n\n{e}"}
        return {"ok": True, "id": pid}

    def delete_product(self, pid):
        try:
            db.delete_product(int(pid))
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    # ---------- 合规词库 ----------

    def get_compliance(self):
        from copywriting.compliance import (BUILTIN_RISK, load_custom,
                                            load_custom_replacements,
                                            load_replacements, load_words)
        custom = load_custom(db)
        words = load_words(db)
        repl_custom = load_custom_replacements(db)
        repl_all = load_replacements(db)
        return {
            "custom": {
                "high": custom.get("high", []),
                "medium": custom.get("medium", []),
                "allow": custom.get("allow", []),
            },
            "custom_repl": "\n".join(
                f"{w}->{r.replace(' / ', '/')}"
                for w, r in sorted(repl_custom.items())),
            "builtin_repl": "\n".join(
                f"{w}  →  {r}"
                for w, r in sorted(repl_all.items(), key=lambda x: -len(x[0]))),
            "stat": {
                "builtin_total": sum(len(b["words"]) for b in BUILTIN_RISK.values()),
                "builtin_cats": [f"{k} {len(v['words'])}" for k, v in BUILTIN_RISK.items()],
                "high": len(words["high"]),
                "medium": len(words["medium"]),
                "custom_high": len(custom.get("high", [])),
                "custom_medium": len(custom.get("medium", [])),
                "custom_allow": len(custom.get("allow", [])),
                "repl_builtin": len(repl_all) - len(repl_custom),
                "repl_custom": len(repl_custom),
            },
        }

    def save_compliance(self, data):
        from copywriting.compliance import save_custom, save_custom_replacements
        d = data or {}
        out = {}
        for key in ("high", "medium", "allow"):
            raw = d.get(key) or ""
            if isinstance(raw, list):
                out[key] = [str(x).strip() for x in raw if str(x).strip()]
            else:
                out[key] = [x.strip() for x in re.split(r"[,，\n]", str(raw))
                            if x.strip()]
        try:
            save_custom(db, out)
            save_custom_replacements(db, d.get("custom_repl") or "")
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        res = self.get_compliance()
        res["ok"] = True
        res["compliance_tip"] = self._compliance_tip()
        return res

    def reset_compliance(self):
        from copywriting.compliance import (default_custom, save_custom,
                                            save_custom_replacements)
        try:
            save_custom(db, default_custom())
            save_custom_replacements(db, "")
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        res = self.get_compliance()
        res["ok"] = True
        res["compliance_tip"] = self._compliance_tip()
        return res

    # ---------- 金句库 ----------

    def list_golden(self):
        rows = db.list_golden()
        return {"rows": rows, "total": len(rows),
                "enabled": len([r for r in rows if r.get("enabled")])}

    def add_golden(self, phrase):
        phrase = (phrase or "").strip()
        if not phrase:
            return {"ok": False, "msg": "金句不能为空"}
        try:
            db.add_golden({"phrase": phrase, "copy_count": 0, "total_hits": 0,
                           "copy_ids": [], "source_type": "manual",
                           "enabled": 1})
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "golden_tip": self._golden_tip()}

    def toggle_golden(self, gid):
        try:
            db.toggle_golden(int(gid))
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "golden_tip": self._golden_tip()}

    def delete_golden(self, gid):
        from copywriting.golden import add_ignored
        gid = int(gid)
        phrase = ""
        for r in db.list_golden():
            if r["id"] == gid:
                phrase = r.get("phrase", "")
                break
        if phrase:
            try:
                add_ignored(db, phrase)
            except Exception:
                pass
        try:
            db.delete_golden(gid)
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "golden_tip": self._golden_tip()}

    def clear_golden(self):
        try:
            db.clear_golden()
            try:
                from copywriting.golden import clear_ignored
                clear_ignored(db)
            except Exception:
                pass
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "golden_tip": self._golden_tip()}

    def scan_golden(self, min_copy, min_len, limit):
        from copywriting.golden import refresh
        try:
            min_copy = int(min_copy or 2)
            min_len = int(min_len or 5)
            limit = int(limit or 100)
        except Exception:
            return {"ok": False, "msg": "扫描参数必须是数字"}
        rows, total = db.list_copies(limit=1)
        if total < min_copy:
            return {"ok": False,
                    "msg": f"文案库只有 {total} 条，少于「最少出现 {min_copy} 条」的要求。\n"
                           f"先多录入一些文案，或把这个值调小。"}

        def task():
            res = refresh(db, min_copy=min_copy, min_len=min_len,
                          max_len=24, limit=limit)
            res["golden_tip"] = self._golden_tip()
            return res
        return _start_task("golden", task)

    # ---------- 生成记录 ----------

    def list_generations(self):
        try:
            rows = db.list_generations(limit=200)
        except Exception:
            return []
        return [{
            "id": r.get("id"),
            "created_at": r.get("created_at") or "",
            "ok": bool(r.get("ok")),
            "requirement": r.get("requirement") or "",
            "model": r.get("model") or "",
        } for r in rows]

    def get_generation(self, gid):
        try:
            rows = db.list_generations(limit=200)
        except Exception:
            rows = []
        gid = int(gid)
        for r in rows:
            if r.get("id") == gid:
                r = dict(r)
                try:
                    r["filters_obj"] = json.loads(r.get("filters_json") or "{}")
                except Exception:
                    r["filters_obj"] = {}
                try:
                    r["ref_ids_list"] = json.loads(r.get("ref_ids") or "[]")
                except Exception:
                    r["ref_ids_list"] = []
                return r
        return {}

    def clear_generations(self):
        try:
            db.clear_generations()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    # ---------- AI 设置 ----------

    def get_settings(self):
        vals = db.get_settings(SET_KEYS)
        enc = vals.get("ai.api_key_enc", "")
        plain = unprotect(enc)
        key_tip = (f"已保存（{masked(plain)}），"
                   f"{'DPAPI 加密' if enc.startswith('ENC1:') else '降级存储'}。"
                   f"留空则不修改") if plain else "尚未配置 API Key"
        return {
            "base_url": vals.get("ai.base_url") or DEFAULTS["ai.base_url"],
            "model": vals.get("ai.model") or DEFAULTS["ai.model"],
            "temperature": vals.get("ai.temperature") or DEFAULTS["ai.temperature"],
            "max_tokens": vals.get("ai.max_tokens") or DEFAULTS["ai.max_tokens"],
            "timeout": vals.get("ai.timeout") or DEFAULTS["ai.timeout"],
            "has_key": bool(plain),
            "key_tip": key_tip,
            "secure": is_secure(),
        }

    def save_settings(self, data):
        d = data or {}
        base = (d.get("base_url") or "").strip().rstrip("/")
        model = (d.get("model") or "").strip()
        key = (d.get("api_key") or "").strip()
        if not base:
            return {"ok": False, "msg": "请填写 Base URL"}
        if not model:
            return {"ok": False, "msg": "请填写模型名称"}
        temp_s = str(d.get("temperature") or "").strip() or DEFAULTS["ai.temperature"]
        max_s = str(d.get("max_tokens") or "").strip() or DEFAULTS["ai.max_tokens"]
        to_s = str(d.get("timeout") or "").strip() or DEFAULTS["ai.timeout"]
        try:
            float(temp_s)
            int(max_s)
            int(to_s)
        except ValueError:
            return {"ok": False,
                    "msg": "Temperature 需为小数，最大输出/超时需为整数"}
        db.set_setting("ai.base_url", base)
        db.set_setting("ai.model", model)
        db.set_setting("ai.temperature", temp_s)
        db.set_setting("ai.max_tokens", max_s)
        db.set_setting("ai.timeout", to_s)
        if key:
            enc = protect(key)
            if not enc:
                return {"ok": False, "msg": "API Key 加密失败，请重试"}
            db.set_setting("ai.api_key_enc", enc)
        _reload_client()
        return {"ok": True, "settings": self.get_settings()}

    def clear_key(self):
        try:
            db.set_setting("ai.api_key_enc", "")
            _reload_client()
        except Exception as e:
            return {"ok": False, "msg": str(e)}
        return {"ok": True, "settings": self.get_settings()}

    def test_connection(self, data):
        d = data or {}
        base = (d.get("base_url") or "").strip().rstrip("/")
        model = (d.get("model") or "").strip()
        key = (d.get("api_key") or "").strip()
        if not key:
            saved = unprotect(db.get_setting("ai.api_key_enc", ""))
            if not saved:
                return {"ok": False, "msg": "请先填写 API Key"}
            key = saved
        if not base or not model:
            return {"ok": False, "msg": "请填写 Base URL 和模型名称"}
        try:
            to_s = int(d.get("timeout") or DEFAULTS["ai.timeout"])
        except Exception:
            to_s = 90
        probe = AIClient(base_url=base, api_key=key, model=model, timeout=to_s)

        def task():
            ok, msg = probe.test_connection()
            return {"conn_ok": bool(ok), "msg": str(msg)}
        return _start_task("test", task)


# =========================================================
# 启动
# =========================================================

def run():
    global _window
    _init_services()
    api = CwApi()
    threading.Thread(target=_flush_loop, daemon=True).start()
    _window = webview.create_window(
        "AI 文案中心",
        url="file:///" + WEB_INDEX.replace(os.sep, "/"),
        js_api=api, width=1280, height=840, min_size=(1080, 700),
        text_select=True,
    )
    webview.start(gui="edgechromium", debug=False)
    try:
        db.close()
    except Exception:
        pass


if __name__ == "__main__":
    run()
