# -*- coding: utf-8 -*-
"""
V13 网页界面桥接层
- pywebview 开窗，加载 web/index.html
- Api 类暴露给 JS 调用（前端用 window.pywebview.api.xxx()）
- core 的界面回调（ui_status / ui_log / ...）被换成推事件给前端
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime

import webview

import core
import deps
import logger
import net_utils
import updater
from changelog import CHANGELOG

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_INDEX = os.path.join(HERE, "web", "index.html")

_window = None
_ready = threading.Event()
_q = []
_q_lock = threading.Lock()

_running = False
_run_lock = threading.RLock()
_stop_event = threading.Event()
_cw_proc = None          # AI 文案中心子进程


# =========================================================
# 事件通道：任意线程 → 队列 → 定时批量推给 JS
# =========================================================

def _emit(kind, data=None):
    with _q_lock:
        _q.append({"kind": kind, "data": data})


def _flush_loop():
    while True:
        time.sleep(0.06)
        if _window is None or not _ready.is_set():
            continue
        with _q_lock:
            if not _q:
                continue
            batch = _q[:]
            _q.clear()
        try:
            payload = json.dumps(batch, ensure_ascii=True, default=str)
            _window.evaluate_js(
                "window.__onEvents && window.__onEvents(%s)" % payload
            )
        except Exception as e:
            logger.log_error("[webui] 推送事件到前端失败：%s" % e)


def _install_bridge():
    """把 core 里的界面回调换成「推事件给前端」"""
    core.ui_status = lambda text: _emit("status", str(text))
    core.ui_progress = lambda v: _emit("progress", v)
    core.ui_log = lambda msg: _emit("log", str(msg))
    core.ui_progress_detail = lambda cur, total, remain=None: _emit(
        "progress_detail", {"cur": cur, "total": total, "remain": remain})
    core.ui_item = lambda state, i, total=0, extra="": _emit(
        "item", {"state": state, "i": i, "total": total, "extra": extra})

    def _dialog(level):
        def _f(title, msg, category=None, detail=None):
            _emit("dialog", {"level": level, "title": str(title), "msg": str(msg)})
        return _f

    core.ui_error = _dialog("error")
    core.ui_warning = _dialog("warning")
    core.ui_info = _dialog("info")

    core.call_in_main = lambda fn: fn() if callable(fn) else None
    core._reset_progress_detail = lambda: _emit("progress_detail", None)


# =========================================================
# 素材 / 预估（与 run() 里的算法保持一致）
# =========================================================

def _mk_mats(files, probe, roots=None):
    if roots is not None:
        core.input_dirs[:] = list(roots)
    try:
        newest = max((os.path.getmtime(f) for f in files if os.path.exists(f)), default=0)
    except Exception:
        newest = 0
    mats = []
    for f, info in zip(files, probe):
        if info is None or info.get("dur", 0) <= 0 or info.get("width", 0) <= 0:
            continue
        t = core.detect_type(f, roots=roots)
        w = max(1, core.get_weight(t) + core.get_name_bonus(f)
                + core.get_time_bonus(f, newest) + core.get_week_bonus(f))
        mats.append({
            "path": f,
            "name": os.path.basename(f),
            "dur": info["dur"],
            "hash": core.file_hash(f),
            "type": t,
            "weight": w,
        })
    return mats


def _estimate(mats, cfg):
    """返回 (预估条数, 动态最大复用, 健康值, 健康说明)"""
    mode = cfg.get("mode", "time")
    hist = core.history_for_cfg(cfg)

    formula = None
    if mode == "formula":
        ft = cfg.get("formula_type", "A")
        if ft == "B":
            formula = core.FORMULA_B
        elif ft == "CUSTOM":
            formula = core.FORMULA_CUSTOM
        else:
            formula = core.FORMULA_A
        avg_segments = len(formula) or 3
    elif mode == "seg":
        avg_segments = int(cfg.get("seg", 4) or 4)
    else:
        lo = float(cfg.get("min", 120) or 120)
        hi = float(cfg.get("max", 200) or 200)
        if hi < lo:
            lo, hi = hi, lo
        durs = [m["dur"] for m in (mats or []) if m.get("dur", 0) > 0 and (hi <= 0 or m["dur"] <= hi)]
        avg_dur = (sum(durs) / len(durs)) if durs else 15.0
        target_mid = (lo + hi) / 2.0
        avg_segments = max(1.0, min(30.0, target_mid / max(1.0, avg_dur)))

    dmu = core.calculate_dynamic_max_use(
        int(cfg.get("count", 4) or 4), avg_segments, mats, hist, formula=formula)
    est_cfg = {
        "mode": mode,
        "seg": int(cfg.get("seg", 4) or 4),
        "min": int(cfg.get("min", 120) or 120),
        "max": int(cfg.get("max", 200) or 200),
        "formula_type": cfg.get("formula_type", "A"),
        "opener_only": bool(cfg.get("opener_only", False)),
    }
    est = core.estimate_capacity(mats, est_cfg, dmu)
    health, desc = core.get_health_text(dmu)
    return est, dmu, health, desc


# =========================================================
# 暴露给前端的 API
# =========================================================

class Api:
    def __init__(self):
        c = core.cfg or {}
        self._lock = threading.RLock()
        self.dirs = list(c.get("input_dirs", []) or [])
        core.input_dirs[:] = list(self.dirs)
        self._last_mats = []      # 最近一次扫描的素材明细（给「查看详情」用）
        self._mats = None         # 最近一次扫描的完整 mats（拼接预览复用，避免重复扫描）
        self._mats_dirs = None
        self._preview = None      # 最近一次预览结果 {sig, combos, stats}
        self._scan_token = 0
        self._pending_update = None
        self._update_running = False
        self._update_cancel = threading.Event()
        self._tools_ready_emitted = False
        self._theme_cache = (0.0, c.get("theme", "dark") if c.get("theme") in ("dark", "light") else "dark")

    # 只放真正影响组合排布的字段；分辨率、输出目录这些只影响渲染和文件名，改了不必重排
    _SIG_KEYS = ("count", "mode", "min", "max", "seg",
                 "formula_type", "custom_formula", "type_limit", "opener_only")
    # 只影响预计输出文件名的字段，单独比对，避免混进组合指纹里造成无谓重排
    _NAME_KEYS = ("project", "output", "naming_mode", "name_with_type")

    def _preview_sig(self, cfg, dirs):
        d = {k: cfg.get(k) for k in self._SIG_KEYS}
        d["_dirs"] = list(dirs or [])
        try:
            d["_hist"] = os.path.getmtime(core.history_file)
        except Exception:
            d["_hist"] = 0
        return json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)

    def _name_sig(self, cfg):
        d = {k: cfg.get(k) for k in self._NAME_KEYS}
        d["_date"] = datetime.now().strftime("%m.%d")
        return json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)

    # ---------- 前端就绪 ----------

    def frontend_ready(self):
        _ready.set()
        logger.log_info("[启动] frontend_ready 已收到")
        return True

    def get_theme(self):
        """按 config.json mtime 缓存读取主题，避免空闲轮询反复读盘解析 JSON"""
        try:
            mt = os.path.getmtime(core.config_file) if os.path.exists(core.config_file) else 0.0
            if mt == self._theme_cache[0]:
                return self._theme_cache[1]
            t = (core._load_config() or {}).get("theme", "dark")
            t = t if t in ("dark", "light") else "dark"
            self._theme_cache = (mt, t)
            return t
        except Exception:
            return self._theme_cache[1]

    # ---------- 初始状态 ----------

    def get_init(self):
        c = core.cfg or {}
        return {
            "app": {"name": core.APP_NAME, "version": core.APP_VERSION, "repo": updater.repo_slug(),
                    "today": core.today_md()},
            "projects": core.list_projects(),
            "dirs": list(self.dirs),
            "cfg": {
                "output": c.get("output_dir", ""),
                "project": c.get("project", "项目"),
                "count": c.get("count", 4),
                "mode": c.get("stitch_mode", "time"),
                "min": c.get("min_dur", 120),
                "max": c.get("max_dur", 200),
                "seg": c.get("seg_count", 4),
                "format": c.get("format_mode", "smart"),
                "res": c.get("resolution", "1920x1080"),
                "fps": str(c.get("fps", 30)),
                "formula_type": c.get("formula_type", "A"),
                "enable_speed": bool(c.get("enable_speed", False)),
                "enable_crop": bool(c.get("enable_crop", False)),
                "enable_bgm": bool(c.get("enable_bgm", False)),
                "type_limit": bool(c.get("type_limit", False)),
                "opener_only": bool(c.get("opener_only", False)),
                "naming_mode": c.get("naming_mode", "default"),
                "name_with_type": bool(c.get("name_with_type", False)),
                "dedup_by_project": bool(c.get("dedup_by_project", False)),
            },
            "theme": c.get("theme", "dark"),
            "custom_formula": list(c.get("custom_formula", []) or []),
            "formula_a": [core._TYPE_CN.get(t, t) for t in core.FORMULA_A],
            "formula_b": [core._TYPE_CN.get(t, t) for t in core.FORMULA_B],
            "formula_custom": [core._TYPE_CN.get(t, t) for t in core.FORMULA_CUSTOM],
            "encoder": core.GPU_MODE,
            "formula_types": list(core.FORMULA_TYPES.keys()),
            "formula_options": [[cn, en] for cn, en in core.FORMULA_TYPES.items()],
            "type_cn": core._TYPE_CN,
            "changelog": CHANGELOG,
            "running": _running,
        }

    # ---------- 选目录 ----------

    def pick_dirs(self):
        try:
            r = _window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=True) or []
            return [str(p) for p in r]
        except Exception:
            return []

    def pick_files(self):
        try:
            r = _window.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=True,
                file_types=("视频文件 (*.mp4;*.mov;*.mkv)", "所有文件 (*.*)")) or []
            return [str(p) for p in r]
        except Exception:
            return []

    def add_dropped(self):
        """接收从资源管理器拖进窗口的文件 / 文件夹。

        前端在 drop 时用 chrome.webview.postMessageWithAdditionalObjects 把
        File 对象交给 WebView2，pywebview 会把完整路径塞进 _dnd_state['paths']。
        这里把它取走并清空（同一批拖拽只处理一次）。
        """
        try:
            from webview.dom import _dnd_state
        except Exception:
            return []
        # 消息是先后两条（FilesDropped → 本次调用），极小概率还没到齐，等一会儿
        paths = []
        for _ in range(15):
            try:
                paths = list(_dnd_state.get("paths") or [])
            except Exception:
                paths = []
            if paths:
                break
            time.sleep(0.02)
        if not paths:
            return []
        try:
            _dnd_state["paths"] = []
        except Exception:
            pass

        out = []
        seen = set()
        for item in paths:
            try:
                # pywebview 存的是 (文件名, 完整路径)
                p = item[1] if isinstance(item, (list, tuple)) and len(item) >= 2 else str(item)
            except Exception:
                continue
            p = os.path.normpath(str(p))
            if not p or p in seen:
                continue
            seen.add(p)
            out.append(p)
        return out

    def pick_output(self):
        try:
            r = _window.create_file_dialog(webview.FileDialog.FOLDER) or []
            return str(r[0]) if r else ""
        except Exception:
            return ""

    # ---------- 保存配置 ----------

    def save_state(self, cfg, dirs, theme=None):
        try:
            cur = core._load_config() or {}
            cur.update({
                "input_dirs": list(dirs),
                "output_dir": cfg.get("output", ""),
                "project": cfg.get("project", "项目"),
                "count": int(cfg.get("count", 4) or 4),
                "stitch_mode": cfg.get("mode", "time"),
                "min_dur": int(cfg.get("min", 120) or 120),
                "max_dur": int(cfg.get("max", 200) or 200),
                "seg_count": int(cfg.get("seg", 4) or 4),
                "format_mode": cfg.get("format", "smart"),
                "resolution": cfg.get("res", "1920x1080"),
                "fps": cfg.get("fps", 30),
                "formula_type": cfg.get("formula_type", "A"),
                "enable_speed": bool(cfg.get("enable_speed", False)),
                "enable_crop": bool(cfg.get("enable_crop", False)),
                "enable_bgm": bool(cfg.get("enable_bgm", False)),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "naming_mode": cfg.get("naming_mode", "default"),
                "name_with_type": bool(cfg.get("name_with_type", False)),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
            })
            if theme in ("dark", "light"):
                cur["theme"] = theme
            if isinstance(cfg.get("custom_formula"), list):
                cf = [str(x) for x in cfg["custom_formula"] if x]
                cur["custom_formula"] = cf
                core.FORMULA_CUSTOM[:] = cf
            core._save_config(cur, quiet=True)
            core.cfg.update(cur)
            self.dirs = list(dirs)
            return True
        except Exception:
            core.log_error("[config] save_state 失败:\n" + traceback.format_exc())
            return False

    # ---------- 扫描素材 + 预估 ----------

    def analyze(self, cfg, dirs):
        if isinstance(cfg.get("custom_formula"), list):
            core.FORMULA_CUSTOM[:] = [str(x) for x in cfg["custom_formula"] if x]
        threading.Thread(target=self._analyze_worker,
                         args=(dict(cfg), list(dirs)), daemon=True).start()
        return True

    def _analyze_worker(self, cfg, dirs):
        try:
            _emit("analyze_start", None)
            if not dirs:
                # 素材目录被清空：扫描结果一起清掉，别留着旧数字
                self._last_mats = []
                self._mats = None
                self._mats_dirs = None
                self._preview = None
                _emit("analyze_done", {"empty": True, "total_files": 0})
                return

            files = core.scan_files_with_cache(dirs)
            if not files:
                self._last_mats = []
                self._mats = None
                self._mats_dirs = None
                self._preview = None
                _emit("analyze_done", {"empty": True, "total_files": 0})
                return

            probe = core.scan_materials_parallel(files, with_hash=True)
            mats = _mk_mats(files, probe, roots=dirs)
            with self._lock:
                self._mats = mats
                self._mats_dirs = list(dirs)

            type_count = {}
            total_bytes = 0
            for f in files:
                try:
                    total_bytes += os.path.getsize(f)
                except OSError:
                    pass
            for m in mats:
                type_count[m["type"]] = type_count.get(m["type"], 0) + 1

            # 缺失类型按当前模式/激活公式动态计算，避免公式 A 齐备时误报缺 2 类
            req_formula = core._active_formula(cfg)
            if req_formula:
                req_types = list(dict.fromkeys(req_formula))
            elif cfg.get("opener_only", False) and cfg.get("mode") in ("seg", "time"):
                req_types = ["opener"]
            else:
                req_types = []
            missing = [core._TYPE_CN.get(k, k) for k in req_types if type_count.get(k, 0) <= 0]

            est, dmu, health, desc = _estimate(mats, cfg)

            with self._lock:
                self._last_mats = [{
                    "name": m["name"],
                    "type": core._TYPE_CN.get(m["type"], m["type"]),
                    "dur": round(m["dur"], 1),
                    "weight": m["weight"],
                    "path": m["path"],
                } for m in mats]

            _emit("analyze_done", {
                "empty": False,
                "total_files": len(files),
                "valid": len(mats),
                "type_count": {core._TYPE_CN.get(k, k): v for k, v in type_count.items()},
                "missing": missing,
                "size": total_bytes,
                "est": est,
                "max_use": dmu,
                "health": health,
                "health_desc": desc,
            })
        except Exception:
            _emit("analyze_done", {"error": traceback.format_exc()})
            _emit("log", traceback.format_exc())

    # ---------- 本次拼接预览 ----------

    def preview(self, cfg, dirs):
        """按当前设置先排一遍组合（不写文件、不写历史），返回给界面画「本次拼接预览」。
        结果会缓存，点「开始生成」时若设置和历史都没变，就直接按这份组合出片。"""
        if isinstance(cfg.get("custom_formula"), list):
            core.FORMULA_CUSTOM[:] = [str(x) for x in cfg["custom_formula"] if x]
        try:
            if not dirs:
                self._preview = None
                return {"empty": True, "combos": [], "total": 0, "hint": "还没有素材目录"}

            with self._lock:
                mats = self._mats if (self._mats is not None and self._mats_dirs == list(dirs)) else None
            if mats is None:
                files = core.scan_files_with_cache(dirs)
                mats = _mk_mats(files, core.scan_materials_parallel(files, with_hash=True), roots=dirs) if files else []
                with self._lock:
                    self._mats = mats
                    self._mats_dirs = list(dirs)

            if not mats:
                self._preview = None
                return {"empty": True, "combos": [], "total": 0, "hint": "素材目录里没有扫到视频文件"}

            work = {
                "mode": cfg.get("mode", "time"),
                "min": int(cfg.get("min", 120) or 120),
                "max": int(cfg.get("max", 200) or 200),
                "seg": int(cfg.get("seg", 4) or 4),
                "formula_type": cfg.get("formula_type", "A"),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "count": max(1, int(cfg.get("count", 4) or 4)),
                "project": str(cfg.get("project", "") or ""),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
                "profile_id": str(cfg.get("profile_id", "") or ""),
            }
            hist = core.history_for_cfg(work)
            est, dmu, health, desc = _estimate(mats, work)
            work["max_use"] = dmu

            combos, stats = core.build_combos(mats, work, dmu, history_data=hist)
            rows = self._preview_rows(combos, cfg)
            self._preview = {
                "sig": self._preview_sig(cfg, dirs),
                "name_sig": self._name_sig(cfg),
                "combos": combos,
                "stats": stats,
            }
            return {
                "empty": False,
                "total": len(rows),
                "wanted": work["count"],
                "combos": rows,
                "stats": stats,
                "est": est,
                "max_use": dmu,
                "health": health,
                "health_desc": desc,
            }
        except Exception:
            return {"error": traceback.format_exc(), "combos": [], "total": 0}

    def _preview_rows(self, combos, cfg):
        """把组合转成前端画片段带要用的数据（含预计输出文件名）"""
        rows = []
        try:
            date = datetime.now().strftime("%m.%d")
        except Exception:
            date = ""
        used = set()
        naming = cfg.get("naming_mode", "default")
        project = str(cfg.get("project", "") or "")
        output = str(cfg.get("output", "") or "")
        for i, c in enumerate(combos):
            items = c.get("list") or []
            segs = []
            for m in items:
                tp = m.get("type", "normal")
                segs.append({
                    "k": tp,
                    "t": core._TYPE_CN.get(tp, tp),
                    "n": os.path.splitext(m.get("name", ""))[0],
                    "d": round(float(m.get("dur", 0) or 0), 1),
                })
            name = ""
            try:
                authors = []
                for m in items:
                    for a in core.get_author(m.get("name", "")):
                        if a not in authors:
                            authors.append(a)
                author = "+".join(authors) if authors else "公用"
                if naming == "smart":
                    name = core.build_smart_out_name(
                        project, items, author, date, output,
                        used_names=used,
                        with_type=bool(cfg.get("name_with_type", False)),
                    )
                elif naming == "full":
                    name = f"{project}_{i + 1:03d}.mp4"
                else:
                    name = f"{date}-{author}-{project} ({i + 1}).mp4"
            except Exception:
                name = ""
            rows.append({
                "i": i + 1,
                "dur": round(sum(float(m.get("dur", 0) or 0) for m in items), 1),
                "name": os.path.basename(name) if name else "",
                "segs": segs,
            })
        return rows

    # ---------- 开始 / 停止生成 ----------

    def start(self, cfg, dirs):
        global _running
        with _run_lock:
            if _running:
                _emit("dialog", {"level": "warning", "title": "提示",
                                 "msg": "正在生成中，请等待完成后再点击"})
                return False
            if self._update_running or deps.get_state().get("running"):
                _emit("dialog", {"level": "warning", "title": "提示",
                                 "msg": "当前正在下载组件或更新程序，请完成后再开始生成"})
                return False
            if not dirs:
                _emit("dialog", {"level": "error", "title": "错误",
                                 "msg": "请至少添加一个素材目录或视频文件"})
                return False
            if not str(cfg.get("output", "")).strip():
                _emit("dialog", {"level": "error", "title": "错误",
                                 "msg": "请先选择输出目录"})
                return False
            if cfg.get("mode") == "formula" and cfg.get("formula_type") == "CUSTOM":
                if isinstance(cfg.get("custom_formula"), list):
                    core.FORMULA_CUSTOM[:] = [str(x) for x in cfg["custom_formula"] if x]
                if not core.FORMULA_CUSTOM:
                    _emit("dialog", {"level": "error", "title": "错误",
                                     "msg": "自定义公式还没有添加结构段，请先添加至少一段"})
                    return False
            pre = self._preview
            if not pre or not pre.get("combos"):
                _emit("dialog", {"level": "error", "title": "提示",
                                 "msg": "当前没有可用的拼接预览，请先添加素材或调整拼接方式后再开始"})
                return False
            _running = True
            _stop_event.clear()
            self._preview = None
        threading.Thread(target=self._run_worker,
                         args=(dict(cfg), list(dirs), pre), daemon=True).start()
        return True

    def _run_worker(self, cfg, dirs, precomputed=None):
        global _running
        try:
            work = {
                "input_dirs": dirs,
                "output": str(cfg.get("output", "")),
                "project": str(cfg.get("project", "")),
                "count": int(cfg.get("count", 4) or 4),
                "mode": cfg.get("mode", "time"),
                "min": int(cfg.get("min", 120) or 120),
                "max": int(cfg.get("max", 200) or 200),
                "seg": int(cfg.get("seg", 4) or 4),
                "format": cfg.get("format", "smart"),
                "res": cfg.get("res", "1920x1080"),
                "fps": cfg.get("fps", 30),
                "formula_type": cfg.get("formula_type", "A"),
                "custom_formula": list(core.FORMULA_CUSTOM),
                "enable_speed": bool(cfg.get("enable_speed", False)),
                "enable_crop": bool(cfg.get("enable_crop", False)),
                "enable_bgm": bool(cfg.get("enable_bgm", False)),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "naming_mode": cfg.get("naming_mode", "default"),
                "name_with_type": bool(cfg.get("name_with_type", False)),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
                "profile_id": str(cfg.get("profile_id", "") or ""),
            }

            with self._lock:
                cached_mats = self._mats if (self._mats is not None and self._mats_dirs == list(dirs)) else None

            if cached_mats is not None and precomputed:
                mats = cached_mats
                work["_prescan_files"] = [m["path"] for m in mats]
                work["_prescan_probe"] = [core.probe_file(m["path"]) for m in mats]
                est, dmu, health, desc = _estimate(mats, work)
                work["max_use"] = dmu
                _emit("log", f"[预检] 复用缓存素材 {len(mats)} 个 / 复用上限 {dmu} / 预估 {est} 条")
            else:
                files = core.scan_files_with_cache(dirs)
                probe = core.scan_materials_parallel(files, with_hash=True)
                work["_prescan_files"] = files
                work["_prescan_probe"] = probe

                mats = _mk_mats(files, probe, roots=dirs)
                est, dmu, health, desc = _estimate(mats, work)
                work["max_use"] = dmu
                _emit("log", f"[预检] 文件 {len(files)} 个 / 有效 {len(mats)} 个 / "
                             f"复用上限 {dmu} / 预估 {est} 条")

            core.run(work, stop_event=_stop_event, precomputed=precomputed)
        except Exception:
            _emit("log", traceback.format_exc())
            _emit("dialog", {"level": "error", "title": "错误",
                             "msg": "生成过程出错，详情看日志"})
        finally:
            with _run_lock:
                _running = False
            _emit("done", None)

    def stop(self):
        _stop_event.set()
        _emit("log", "收到停止指令…")
        try:
            with core._FFMPEG_PROC_LOCK:
                proc = getattr(core, "_current_ffmpeg_proc", None)
                if proc is not None and proc.poll() is None:
                    proc.kill()
        except Exception:
            pass
        return True

    # ---------- 历史 / 其它 ----------

    def check_dirs(self, dirs):
        """每个素材来源能不能访问到（换机/拔盘后会失效）+ 文件夹内可扫描的视频文件数量"""
        out = []
        for d in (dirs or []):
            try:
                exists = os.path.exists(d)
                is_file = bool(exists and os.path.isfile(d))
                if not exists:
                    count = 0
                elif is_file:
                    count = 1 if core.is_video_file(d) else 0
                else:
                    # 和实际扫描用同一套规则（递归、按 VIDEO_EXTS 过滤），数量才对得上
                    count = len(core.scan_files_with_cache([d]))
                out.append({
                    "path": d,
                    "exists": exists,
                    "is_file": is_file,
                    "count": count,
                })
            except Exception:
                out.append({"path": d, "exists": False, "is_file": False, "count": 0})
        return out

    def get_material_detail(self):
        """最近一次扫描的素材明细（名称 / 类型 / 时长 / 权重）"""
        return list(self._last_mats)

    def clear_history(self):
        try:
            with open(core.history_file, "w", encoding="utf-8") as f:
                f.write("")
            return True
        except Exception:
            return False

    def open_copywriting(self):
        """打开 AI 文案中心（旧版 Tk 窗口，另起一个进程）"""
        global _cw_proc
        try:
            if _cw_proc is not None and _cw_proc.poll() is None:
                return {"ok": True, "msg": "文案中心已打开"}
            exe = os.path.abspath(sys.argv[0])
            if exe.lower().endswith((".py", ".pyw")):
                cmd = [sys.executable, exe, "--copywriting"]
            else:
                cmd = [exe, "--copywriting"]
            _cw_proc = subprocess.Popen(cmd, cwd=HERE,
                                          creationflags=getattr(core, "_NO_WINDOW", 0))
            return {"ok": True, "msg": ""}
        except Exception:
            return {"ok": False, "msg": traceback.format_exc()}

    def get_history(self, project_id=""):
        """历史记录：汇总统计 + 最近明细行；可按项目档案筛选（project_id 为空=全部）"""
        try:
            rows = core.build_history_records()
        except Exception:
            rows = []

        projs = []
        try:
            for a in (core.list_projects().get("projects") or []):
                projs.append({"id": a.get("id"), "name": a.get("name", "")})
        except Exception:
            projs = []

        pid = str(project_id or "")
        arch = None
        if pid:
            try:
                arch = (core._load_projects().get("projects") or {}).get(pid)
            except Exception:
                arch = None
            if not isinstance(arch, dict):
                arch = None

        kept = []
        for i, r in enumerate(rows):
            if arch is not None:
                if r.get("profile_id"):
                    if str(r.get("profile_id")) != str(arch.get("id")):
                        continue
                elif not core._record_matches_archive(r, arch):
                    continue
            kept.append((i, r))

        def _dist(key):
            cnt = {}
            for _i, r in kept:
                v = r.get(key) or ""
                if key == "segs":
                    try:
                        v = int(v or 0)
                    except Exception:
                        v = 0
                else:
                    v = v or "—"
                cnt[v] = cnt.get(v, 0) + 1
            if key == "segs":
                return [[str(k), v] for k, v in sorted(cnt.items())]
            return [[str(k), v] for k, v in sorted(cnt.items(), key=lambda x: -x[1])]

        kept_rows = [r for _i, r in kept]
        rich = [r for r in kept_rows if r.get("ts")]
        dates = sorted(str(r.get("ts") or "") for r in rich if r.get("ts"))
        summary = {
            "total": len(kept_rows),
            "rich": len(rich),
            "old": len(kept_rows) - len(rich),
            "date_from": dates[0][:10] if dates else "",
            "date_to": dates[-1][:10] if dates else "",
            "segs": _dist("segs"),
            "projects": _dist("project")[:8],
            "stitch": _dist("stitch"),
            "fmt": _dist("fmt"),
        }
        detail = []
        for i, r in kept[-300:][::-1]:
            d = dict(r)
            d["rid"] = i
            detail.append(d)
        fname = ""
        if arch is not None:
            fname = str(arch.get("name") or "")
        return {"total": len(kept_rows), "total_all": len(rows), "summary": summary,
                "rows": detail, "projects": projs, "filter": pid, "filter_name": fname}

    # ---------- 项目档案 ----------

    def list_projects(self):
        try:
            return core.list_projects()
        except Exception:
            return {"projects": [], "last_active": ""}

    def save_archive(self, payload, pid=None):
        try:
            arch = core.save_archive(dict(payload or {}), pid or None)
            return {"ok": True, "archive": arch, "list": core.list_projects()}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def delete_archive(self, pid):
        try:
            ok = core.delete_archive(str(pid or ""))
            if ok:
                self._preview = None
            return {"ok": bool(ok), "list": core.list_projects()}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def apply_archive(self, pid):
        try:
            r = core.apply_archive(str(pid or ""))
            self.dirs = list(r.get("dirs") or [])
            self._preview = None
            self._mats = None
            self._mats_dirs = None
            return {"ok": True, "result": r, "dirs": list(self.dirs),
                    "list": core.list_projects()}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    # ---------- 生成前检查 ----------

    def precheck(self, cfg, dirs, project_id=""):
        try:
            return core.precheck_generate(dict(cfg or {}), list(dirs or []),
                                          str(project_id or ""))
        except Exception:
            return {"ok": False, "error": traceback.format_exc(),
                    "warnings": [], "sources": [], "date_fix": None}

    # ---------- GPU 诊断 ----------

    def diagnose_gpu(self):
        try:
            return core.diagnose_gpu()
        except Exception:
            return {"ok": False, "report": traceback.format_exc(), "file": "",
                    "hints": ["诊断过程出错，详情看日志"],
                    "encoder": getattr(core, "GPU_MODE", "cpu")}

    def open_data_dir(self):
        try:
            os.makedirs(core.DATA_DIR, exist_ok=True)
            os.startfile(core.DATA_DIR)  # noqa: 仅 Windows
            return True
        except Exception:
            return False

    # ---------- 按历史记录再生成 ----------

    def regenerate_from_history(self, rid, cfg):
        """把某条历史记录的素材组合原样放回「本次拼接预览」；确认后开始生成就是出这一组"""
        try:
            recs = core.build_history_records()
            try:
                rid = int(rid)
            except Exception:
                return {"ok": False, "error": "记录编号不对"}
            if rid < 0 or rid >= len(recs):
                return {"ok": False, "error": "找不到这条历史记录（可能历史已被清空）"}
            rec = recs[rid]
            ids = list(rec.get("ids") or [])
            if not ids:
                return {"ok": False, "error": "这条历史记录里没有素材明细"}
            dirs = list(cfg.get("dirs") or self.dirs or [])
            if not dirs:
                return {"ok": False, "error": "请先添加素材目录，再按历史记录再生成"}
            files = core.scan_files_with_cache(dirs)
            if not files:
                return {"ok": False, "error": "素材目录里没有扫到视频文件"}
            probe = core.scan_materials_parallel(files)
            mats = _mk_mats(files, probe)
            by_hash = {}
            for m in mats:
                by_hash.setdefault(m["hash"], m)
            combo, missing = [], 0
            for h in ids:
                m = by_hash.get(h)
                if m is None:
                    missing += 1
                else:
                    combo.append(m)
            if missing:
                return {"ok": False, "error": "这条记录有 %d 段素材在当前素材目录里找不到（文件被移动/删除，或素材目录没加全）" % missing}
            combos = [{"list": combo, "ids": ids}]
            self._mats = mats
            self._mats_dirs = dirs
            work = {
                "mode": cfg.get("mode", "time"),
                "min": int(cfg.get("min", 120) or 120),
                "max": int(cfg.get("max", 200) or 200),
                "seg": int(cfg.get("seg", 4) or 4),
                "formula_type": cfg.get("formula_type", "A"),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "count": 1,
                "project": str(cfg.get("project", "") or ""),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
                "profile_id": str(cfg.get("profile_id", "") or ""),
            }
            est, dmu, health, desc = _estimate(mats, work)
            stats = {"duplicate": 0, "history": 0, "similar": 0, "hist_similar": 0,
                     "overuse": 0, "exposure": 0, "invalid": 0, "duration": 0, "opener": 0}
            rows = self._preview_rows(combos, cfg)
            self._preview = {
                "sig": self._preview_sig(cfg, dirs),
                "name_sig": self._name_sig(cfg),
                "combos": combos,
                "stats": stats,
            }
            return {"ok": True, "empty": False, "total": len(rows), "wanted": len(rows),
                    "combos": rows, "stats": stats, "est": est, "max_use": dmu,
                    "health": health, "health_desc": desc, "from_history": True,
                    "record": {"ts": rec.get("ts", ""), "project": rec.get("project", ""),
                               "segs": len(ids)}}
        except Exception:
            return {"ok": False, "error": traceback.format_exc()}

    # ---------- 批量改名 ----------

    def batch_rename(self, folder, mode="date", find="", replace="", dry_run=True):
        """批量改文件名：把名称里的日期改成今天（mode=date）或替换文字（mode=text）。
        只处理所选文件夹第一层的视频文件；目标名已存在会跳过，不覆盖。"""
        try:
            folder = str(folder or "").strip()
            if not folder or not os.path.isdir(folder):
                return {"ok": False, "error": "文件夹不存在：" + folder}
            now_dt = datetime.now()
            names = sorted(n for n in os.listdir(folder)
                           if os.path.isfile(os.path.join(folder, n)) and core.is_video_file(n))
            f_txt = str(find or "")
            r_txt = str(replace or "")
            plan = []
            for n in names:
                if mode == "date":
                    nb = core._replace_dates(n, now_dt)
                    new = n if (not nb or nb == n) else nb
                else:
                    if not f_txt:
                        return {"ok": False, "error": "请填写要替换的文字"}
                    new = n.replace(f_txt, r_txt)
                if new and new != n:
                    plan.append({"old": n, "new": new, "ok": True, "reason": ""})
            taken = {n.lower() for n in names}
            seen_new = set()
            for p in plan:
                key = p["new"].lower()
                if key == p["old"].lower():
                    p["ok"] = False
                    p["reason"] = "新名字和原名一样"
                elif key in taken:
                    p["ok"] = False
                    p["reason"] = "目标文件名已存在"
                elif key in seen_new:
                    p["ok"] = False
                    p["reason"] = "和本批另一条新名字重复"
                elif not p["new"].strip() or any(c in p["new"] for c in '<>:"/\\|?*'):
                    p["ok"] = False
                    p["reason"] = "新名字含非法字符"
                if p["ok"]:
                    seen_new.add(key)
            changed = 0
            errors = 0
            if not dry_run:
                for p in plan:
                    if not p["ok"]:
                        continue
                    try:
                        os.rename(os.path.join(folder, p["old"]),
                                  os.path.join(folder, p["new"]))
                        changed += 1
                    except Exception as e:
                        p["ok"] = False
                        p["reason"] = "改名失败：" + str(e)
                        errors += 1
            return {"ok": True, "folder": folder, "dry_run": bool(dry_run),
                    "rows": plan, "total": len(names), "will": sum(1 for p in plan if p["ok"]),
                    "changed": changed, "errors": errors}
        except Exception:
            return {"ok": False, "error": traceback.format_exc()}

    def get_changelog(self):
        return CHANGELOG

    # ---------- ffmpeg / ffprobe 组件检查与下载（开源版首次启动） ----------

    def get_tools_status(self):
        miss = core.missing_tools()
        tdir = os.path.dirname(core.resource_path("ffmpeg.exe"))
        try:
            tdir = os.path.realpath(tdir)
        except Exception:
            pass
        return {
            "ok": not miss,
            "missing": miss,
            "dir": tdir,
            "sources": [{"name": s["name"], "label": s["label"]} for s in deps.SOURCES],
            "state": deps.get_state(),
        }

    def download_tools(self):
        with _run_lock:
            if _running:
                return {"ok": False, "message": "正在生成视频，请先停止生成再下载组件", "state": deps.get_state()}
            if self._update_running:
                return {"ok": False, "message": "正在更新程序，请稍候", "state": deps.get_state()}
        target = os.path.dirname(core.resource_path("ffmpeg.exe"))
        self._tools_ready_emitted = False

        def _on_change(st):
            _emit("tool_progress", st)
            if st.get("phase") == "done" and not self._tools_ready_emitted:
                self._tools_ready_emitted = True
                try:
                    enc = core.refresh_tools_status()
                except Exception:
                    enc = getattr(core, "GPU_MODE", "cpu")
                _emit("tools_ready", {"encoder": enc})

        ok = deps.start_download(target, _on_change)
        return {"ok": ok, "state": deps.get_state()}

    def cancel_download_tools(self):
        return deps.cancel_download()

    def import_local_tools(self):
        """用本机已有的 ffmpeg.exe / ffprobe.exe（例如旧版 V13/V12 程序目录里自带的）：
        选文件夹 → 先对那份 ffmpeg 试编 nvenc → 能跑才复制到程序目录（覆盖）→ 重新检测编码器。"""
        with _run_lock:
            if _running or self._update_running:
                return {"ok": False, "message": "正在生成视频或更新程序，请先停止后再导入组件"}
        try:
            r = _window.create_file_dialog(webview.FileDialog.FOLDER) or []
        except Exception as e:
            return {"ok": False, "message": "打开选择框失败：%s" % e}
        if not r:
            return {"ok": False, "canceled": True}
        src = str(r[0])
        pair = None
        for d in (src, os.path.join(src, "bin")):
            ff, fp = os.path.join(d, "ffmpeg.exe"), os.path.join(d, "ffprobe.exe")
            if os.path.isfile(ff) and os.path.isfile(fp):
                pair = (ff, fp)
                break
        if not pair:
            return {"ok": False, "message": "这个文件夹里没有同时找到 ffmpeg.exe 和 ffprobe.exe（选旧版程序目录，例如 V13 文件夹）"}
        ff, fp = pair
        st, dt = "na", ""
        try:
            st, dt = deps._nvenc_probe(ff)
        except Exception as e:
            st, dt = "bad", str(e)
        if st in ("driver", "bad"):
            why = "要求更高的显卡驱动" if st == "driver" else "显卡编码试编失败"
            return {"ok": False, "message": "这份 FFmpeg 不能用（%s：%s）" % (why, (dt or "").strip()[:160])}
        target = os.path.dirname(core.resource_path("ffmpeg.exe"))
        try:
            os.makedirs(target, exist_ok=True)
            for s, name in ((ff, "ffmpeg.exe"), (fp, "ffprobe.exe")):
                dst = os.path.join(target, name)
                if os.path.realpath(s) != os.path.realpath(dst):
                    tmp = dst + ".importing"
                    shutil.copy2(s, tmp)
                    os.replace(tmp, dst)
        except Exception as e:
            return {"ok": False, "message": "复制失败（文件可能被占用，先关掉正在运行的生成任务再试）：%s" % e}
        ok, why = deps.verify_tools(target)
        if not ok:
            return {"ok": False, "message": "复制后的组件无法运行：%s" % why}
        ver = ""
        try:
            p = subprocess.run([os.path.join(target, "ffmpeg.exe"), "-hide_banner", "-version"],
                               capture_output=True, timeout=20, creationflags=deps._no_window(),
                               env=net_utils.clean_env())
            lines = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace").splitlines()
            ver = lines[0].strip() if lines else ""
        except Exception:
            ver = ""
        try:
            enc = core.refresh_tools_status()
        except Exception:
            enc = getattr(core, "GPU_MODE", "cpu")
        try:
            logger.log_info("[组件] 已用本机 FFmpeg 覆盖：%s（nvenc 试编 %s）→ 当前编码器 %s" % (ver[:120], st, enc))
        except Exception:
            pass
        return {"ok": True, "encoder": enc, "version": ver, "nvenc": st}

    def recheck_tools(self):
        """手动放入 ffmpeg.exe / ffprobe.exe 后点「重新检测」"""
        miss = core.missing_tools()
        if miss:
            return {"ok": False, "missing": miss}
        target = os.path.dirname(core.resource_path("ffmpeg.exe"))
        ok, why = deps.verify_tools(target)
        if not ok:
            return {"ok": False, "missing": [], "message": why}
        try:
            enc = core.refresh_tools_status()
        except Exception:
            enc = getattr(core, "GPU_MODE", "cpu")
        return {"ok": True, "encoder": enc}

    def open_tools_dir(self):
        try:
            target = os.path.dirname(core.resource_path("ffmpeg.exe"))
            os.startfile(target)  # noqa: 仅 Windows
            return True
        except Exception:
            return False

    # ---------- 检查更新（GitHub Releases） ----------

    def open_external(self, url):
        try:
            u = str(url or "").strip()
            if not u.lower().startswith(("http://", "https://")):
                return False
            import webbrowser
            webbrowser.open(u)
            return True
        except Exception:
            return False

    def check_update(self):
        res = updater.check_update(core.APP_VERSION, force=True)
        if isinstance(res, dict):
            res["can_self_update"] = bool(self._install_exe_path())
        self._pending_update = res if (res.get("ok") and res.get("has_update") and res.get("asset")) else None
        return res

    def ignore_update(self, tag):
        updater.ignore_version(tag)
        return True

    def check_update_silent(self):
        """启动后在后台静默检查新版本（遵守 12h 冷却与 ETag 缓存，尊重跳过版本）"""
        if os.environ.get("FISSION_SKIP_AUTO_UPDATE"):
            return {"ok": False, "skipped": True}

        def _work():
            try:
                res = updater.check_update(core.APP_VERSION, force=False)
                if not (isinstance(res, dict) and res.get("ok") and res.get("has_update")):
                    logger.log_info("[更新] 启动自动检查：%s" % (
                        ("已是最新版本（%s）" % res.get("current")) if isinstance(res, dict) and res.get("ok")
                        else (res or {}).get("message", "检查失败")))
                    return
                if res.get("ignored"):
                    logger.log_info("[更新] 启动自动检查：版本 %s 已被用户跳过" % res.get("latest"))
                    return
                res["can_self_update"] = bool(self._install_exe_path())
                if res.get("asset"):
                    self._pending_update = res
                logger.log_info("[更新] 启动自动检查：发现新版本 %s（当前 %s）" % (
                    res.get("latest"), res.get("current")))
                _emit("update_available", res)
            except Exception as e:
                try:
                    logger.log_info("[更新] 启动自动检查异常：%s" % e)
                except Exception:
                    pass

        threading.Thread(target=_work, daemon=True).start()
        return {"ok": True}

    def _install_exe_path(self):
        """打包后主程序 exe 的绝对路径；源码方式运行返回空串"""
        for cand in (sys.argv[0], sys.executable):
            p = os.path.abspath(cand or "")
            if not p.lower().endswith(".exe"):
                continue
            if os.path.basename(p).lower() in ("python.exe", "pythonw.exe"):
                continue
            if os.path.exists(p):
                return p
        return ""

    def start_update(self):
        with _run_lock:
            if _running:
                return {"ok": False, "message": "正在生成视频，请先停止生成后再更新"}
            if deps.get_state().get("running"):
                return {"ok": False, "message": "正在下载 FFmpeg 组件，请完成后再更新"}
            if self._update_running:
                return {"ok": False, "message": "更新正在进行中"}
            info = self._pending_update
            if not info or not info.get("asset"):
                return {"ok": False, "message": "没有可用的更新包，请先点「检查更新」"}
            exe_path = self._install_exe_path()
            if not exe_path:
                return {"ok": False, "message": "源码方式运行不支持自动更新，请使用打包后的程序"}
            dst_root = os.path.dirname(exe_path)
            ok_w, err_w = net_utils.check_dir_writable(dst_root)
            if not ok_w:
                return {
                    "ok": False,
                    "message": "程序目录不可写（请勿将软件放在 C:\\Program Files 等只读目录，或手动下载覆盖）：%s" % err_w,
                }
            self._update_running = True
            self._update_cancel.clear()
        threading.Thread(target=self._update_worker, args=(info, exe_path), daemon=True).start()
        return {"ok": True}

    def cancel_update(self):
        self._update_cancel.set()
        return True

    def _update_worker(self, info, exe_path):
        work = None
        try:
            asset = info.get("asset") or {}
            work = tempfile.mkdtemp(prefix="fission_update_")
            _emit("update_progress", {
                "phase": "downloading", "percent": 0.0, "downloaded": 0,
                "total": int(asset.get("size") or 0), "message": "正在下载更新包…",
            })
            zip_path, _sha = updater.download_asset(
                asset, work,
                on_progress=lambda st: _emit("update_progress", st),
                cancel_event=self._update_cancel,
            )
            _emit("update_progress", {
                "phase": "extracting", "percent": 100.0, "message": "下载完成，正在解压更新包…",
            })
            exe_name = os.path.basename(exe_path)
            src_root, exe_name = updater.prepare_update(
                zip_path, os.path.join(work, "pkg"), exe_name)
            try:
                os.remove(zip_path)
            except Exception:
                pass
            dst_root = os.path.dirname(exe_path)
            _emit("update_progress", {
                "phase": "applying", "percent": 100.0,
                "message": "准备替换程序文件，程序将自动退出并重启…",
            })
            updater.launch_applier(src_root, dst_root, exe_name, os.getpid(), work)
            _emit("update_ready", {"version": info.get("latest") or ""})
            time.sleep(1.2)
            # 先优雅关闭文案中心子进程与主窗口，释放文件句柄
            try:
                if _cw_proc is not None and _cw_proc.poll() is None:
                    _cw_proc.terminate()
            except Exception:
                pass
            try:
                if _window is not None:
                    _window.destroy()
            except Exception:
                pass
            time.sleep(0.5)
            os._exit(0)
        except net_utils.DownloadCancelled:
            self._update_running = False
            _emit("update_progress", {
                "phase": "error", "message": "已取消更新下载", "error": "已取消更新下载",
            })
        except Exception as e:
            self._update_running = False
            _emit("update_progress", {
                "phase": "error", "message": str(e), "error": str(e),
            })


# =========================================================
# 启动
# =========================================================

def run():
    global _window
    import logger
    logger.log_info("[启动] run() 开始")
    api = Api()
    logger.log_info("[启动] Api 创建完成")
    _install_bridge()
    # 新版本正常启动后后台静默清理上次更新留下的 *_old / *_staging 目录
    threading.Thread(
        target=updater.cleanup_old_backups,
        args=(os.path.dirname(core.resource_path("ffmpeg.exe")),),
        daemon=True,
    ).start()
    # 开源版：ffmpeg / ffprobe 不再随包分发，缺失时由前端显示下载遮罩
    # （见 Api.get_tools_status / download_tools），这里不再阻塞退出

    # 允许接收资源管理器拖进来的文件：pywebview 只在 dom 注册过 drop 监听时
    # 才收集拖拽路径，我们不走 dom 那一套（前端直接读 chrome.webview），
    # 所以这里把计数拨到 1，让它照常把路径收进 _dnd_state['paths']。
    try:
        from webview.dom import _dnd_state
        _dnd_state["num_listeners"] = max(1, int(_dnd_state.get("num_listeners", 0) or 0))
    except Exception:
        pass

    import pathlib
    url = pathlib.Path(WEB_INDEX).as_uri()   # 中文/空格路径会转成 %XX，WebView2 更稳
    logger.log_info("[启动] create_window url=" + url)
    _window = webview.create_window(
        f"{core.APP_NAME} {core.APP_VERSION}",
        url=url,
        js_api=api, width=1320, height=880, min_size=(1000, 660),
        text_select=True,
    )
    threading.Thread(target=_flush_loop, daemon=True).start()
    logger.log_info("[启动] 即将 webview.start()")
    try:
        webview.start(gui="edgechromium", debug=False)
        logger.log_info("[启动] webview.start() 正常返回")
    except Exception:
        logger.log_error("[启动] webview.start() 异常:\n" + traceback.format_exc())
        raise
