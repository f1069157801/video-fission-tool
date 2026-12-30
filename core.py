import os
import glob
import random
import subprocess
import hashlib
import re
import json
import threading
import math
import tempfile
import traceback
import unicodedata
import bisect
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, date, timedelta
import time
import sys
import uuid
import queue as _queue_module

# =========================================================
# Windows 子进程隐藏控制台窗口
# 所有 ffmpeg / ffprobe 调用必须带上 _NO_WINDOW，
# 否则每次调用都会短暂弹出黑色 cmd 窗口，造成闪烁和焦点抢夺。
# =========================================================

_NO_WINDOW = 0
if sys.platform == "win32":
    _NO_WINDOW = subprocess.CREATE_NO_WINDOW  # = 0x08000000


def _run(*args, **kwargs):
    """subprocess.run 的封装，Windows 下自动隐藏控制台。"""
    kwargs.setdefault("creationflags", _NO_WINDOW)
    return subprocess.run(*args, **kwargs)


def _check_output(*args, **kwargs):
    """subprocess.check_output 的封装，Windows 下自动隐藏控制台。"""
    kwargs.setdefault("creationflags", _NO_WINDOW)
    return subprocess.check_output(*args, **kwargs)


# =========================================================
# 基础参数与线程安全锁
# =========================================================

SIM_LIMIT = 0.6

_CONFIG_LOCK = threading.RLock()
_PROJECTS_LOCK = threading.RLock()
_HISTORY_LOCK = threading.RLock()
_GLOB_CACHE_LOCK = threading.Lock()
_FFMPEG_PROC_LOCK = threading.Lock()

# 用户选择的素材来源列表（每项可以是文件夹或单个视频文件）
input_dirs: list = []

# glob 扫描结果缓存：{dir_path: {"sig": float, "files": list}}
_glob_cache: dict = {}
# 当前正在执行的 ffmpeg 进程，供停止按钮强制终止
_current_ffmpeg_proc: "subprocess.Popen | None" = None
MAX_USE = 3

# =========================================================
# 版本信息
# =========================================================

APP_NAME = "旭阳的裂变工具"
APP_VERSION = "V14.3.1"

AUTHOR = "旭阳"

BUILD = "2026.08 Optimized Edition"

OFFICIAL = "旭阳个人开发"

# 可选的界面回调：由外壳（webui.py）注入。生成每一条的开始 / 成功 / 失败 / 中断时调用，
# 让界面能把「本次拼接预览」里的对应行标成进行中 / 已完成。未注入时为 None。
ui_item = None


# =========================================================
# 路径初始化
# =========================================================

def _resolve_base_dir():
    """定位资源目录 —— ffmpeg.exe / ffprobe.exe 就在这个目录里。

    三种环境，顺序不能乱：

    1. 打包成 exe（Nuitka onefile，就是本项目在用的方式）
       Nuitka 在 onefile 模式下把 __file__ 设成"运行时自己的位置"，
       也就是启动时解压出来的临时目录 %TEMP%\\onefile_xxxx。
       而 --include-data-files=ffmpeg.exe=ffmpeg.exe 打进去的 ffmpeg.exe
       也解压在这个目录里，两边正好对上。
       ★ 注意：Nuitka 不设置 sys.frozen，所以老代码里那句
         getattr(sys, "frozen", False) 在 Nuitka 下恒为 False，
         实际一直走的都是 __file__ 这一支 —— v12.5 就是这么跑的，
         能正常用，说明这个方向本来就是对。

    2. 直接跑源码（python V12.7.py）
       __file__ 就是脚本路径，资源就在脚本旁边，同样命中。

    3. PyInstaller（万一以后换工具）
       资源在 sys._MEIPASS 指向的目录。

    所以第一优先永远是 __file__ 所在目录；只有当那里找不到 ffmpeg.exe
    时（比如有人把 exe 单独拷走、资源改成外置到 exe 旁边），
    才回头去试 exe 自己的目录，最后才试 PyInstaller 的 _MEIPASS。
    全都没命中就返回 __file__ 目录，由 check_ffmpeg_tools 去提示缺文件。
    """
    file_dir = os.path.dirname(os.path.abspath(__file__))
    cands = [file_dir]

    argv0 = os.path.abspath(sys.argv[0]) if getattr(sys, "argv", None) else ""
    if argv0.lower().endswith(".exe"):
        d = os.path.dirname(argv0)
        if d and d not in cands:
            cands.append(d)

    exe = os.path.abspath(sys.executable) if sys.executable else ""
    if exe.lower().endswith(".exe") and \
            os.path.basename(exe).lower() not in ("python.exe", "pythonw.exe"):
        d = os.path.dirname(exe)
        if d and d not in cands:
            cands.append(d)

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and meipass not in cands:
        cands.append(meipass)

    for c in cands:
        if os.path.exists(os.path.join(c, "ffmpeg.exe")):
            return c
    return file_dir

BASE_DIR = _resolve_base_dir()

# =========================================================
# 数据目录（避免 onefile 临时目录丢失）
# =========================================================

local_app = os.getenv("LOCALAPPDATA")

if not local_app:

    local_app = os.path.expanduser("~")

APP_DATA_DIR = os.path.join(
    local_app,
    APP_NAME
)

DATA_DIR = os.path.join(
    APP_DATA_DIR,
    "data"
)

LOG_DIR = os.path.join(
    DATA_DIR,
    "logs"
)

TEMP_DIR = os.path.join(
    DATA_DIR,
    "temp"
)

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(TEMP_DIR, exist_ok=True)

history_file = os.path.join(DATA_DIR, "history.json")
# JSONL 格式：不需要预先写入 []，append 时自动创建

config_file = os.path.join(
    DATA_DIR,
    "config.json"
)

# 项目档案（每个项目上次用的素材目录 / 输出位置 / 命名模板 / 参数）
PROJECTS_FILE = os.path.join(DATA_DIR, "projects.json")

if not os.path.exists(config_file):

    with open(
        config_file,
        "w",
        encoding="utf-8"
    ) as f:

        json.dump({}, f)

from logger import log_info, log_error


def _load_config():
    """直接从 DATA_DIR 下的 config.json 读取配置，不依赖外部模块路径。"""
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception:
        # 文件损坏时别静默返回空配置——那是把用户的设置全丢掉。
        # 先把坏文件留个副本，人和日志都能查到。
        try:
            import shutil
            bad = config_file + ".corrupt_" + time.strftime("%Y%m%d_%H%M%S")
            shutil.copy2(config_file, bad)
            log_error(f"[config] 配置文件损坏，已备份到 {bad}")
        except Exception:
            pass
        return {}


def _atomic_write_json(path, data, indent=2):
    """线程/多进程安全的原子 JSON 写入：使用 pid+tid 唯一临时文件，fsync 后 os.replace。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def _save_config(data, quiet=False):
    """直接写入 DATA_DIR 下的 config.json，加锁 + 唯一临时文件原子替换。"""
    try:
        with _CONFIG_LOCK:
            _atomic_write_json(config_file, data, indent=2)
    except Exception as e:
        log_error(f"[config] 保存失败: {e}")
        if not quiet:
            try:
                ui_error("配置保存失败", f"无法保存配置文件:\n{e}\n\n请检查磁盘空间和权限后重试。")
            except Exception:
                pass
        raise

# =========================================================
# 项目档案（通用，不写死任何项目；所有项目名/目录/模板都只是数据）
# =========================================================

DEFAULT_DIR_TEMPLATE = "{周期}\\{日期}\\{类型}"


def _load_projects():
    """读取 data/projects.json；损坏时先备份 .corrupt_* 再从空开始"""
    empty = {"projects": {}, "last_active": ""}
    with _PROJECTS_LOCK:
        if not os.path.exists(PROJECTS_FILE):
            return empty
        try:
            with open(PROJECTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("projects.json 顶层不是 JSON 对象")
            if not isinstance(data.get("projects"), dict):
                data["projects"] = {}
            data.setdefault("last_active", "")
            return data
        except Exception as e:
            log_error(f"[档案] projects.json 读取失败：{e}")
            try:
                import shutil
                bad = PROJECTS_FILE + ".corrupt_" + time.strftime("%Y%m%d_%H%M%S")
                shutil.copy2(PROJECTS_FILE, bad)
                log_error(f"[档案] 损坏的 projects.json 已备份到 {bad}")
            except Exception:
                pass
            return empty


def _save_projects(data):
    try:
        with _PROJECTS_LOCK:
            _atomic_write_json(PROJECTS_FILE, data, indent=2)
    except Exception as e:
        log_error(f"[档案] projects.json 保存失败：{e}")
        raise


def today_md(now=None):
    """成片命名用的今天日期：12.20 这种（和 run() 里的 date 一致）"""
    now = now or datetime.now()
    return f"{now.month:02d}.{now.day:02d}"


def _fmt_date_like(now, style, padded=False, year=0):
    m, d = now.month, now.day
    mm = f"{m:02d}" if padded else str(m)
    dd = f"{d:02d}" if padded else str(d)
    if style == "dot":
        return f"{mm}.{dd}"
    if style == "dash":
        return f"{mm}-{dd}"
    if style == "cn":
        return f"{m}月{d}日"
    if style == "compact":
        return f"{year or now.year}{m:02d}{d:02d}"
    return f"{mm}.{dd}"


def find_date_tokens(text, now=None):
    """在文字里找日期写法（12.16 / 12-16 / 12月16日 / 20261216），返回出现位置列表"""
    text = str(text or "")
    base_year = (now or datetime.now()).year
    raw = []
    pats = [
        (r"(?<!\d)(\d{1,2})\.(\d{1,2})(?!\d)", "dot"),
        (r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)", "dash"),
        (r"(?<!\d)(\d{1,2})月(\d{1,2})[日号]?", "cn"),
        (r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)", "compact"),
    ]
    for pat, style in pats:
        for m in re.finditer(pat, text):
            try:
                if style == "compact":
                    y, mo, da = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    year = y
                else:
                    year = base_year
                    mo, da = int(m.group(1)), int(m.group(2))
                if not (1 <= mo <= 12 and 1 <= da <= 31):
                    continue
                raw.append({"start": m.start(), "end": m.end(), "raw": m.group(0),
                            "month": mo, "day": da, "style": style, "year": year,
                            "padded": len(m.group(1)) == 2 and m.group(1).startswith("0")})
            except Exception:
                continue
    raw.sort(key=lambda x: (x["start"], -(x["end"] - x["start"])))
    out, last_end = [], -1
    for t in raw:
        if t["start"] >= last_end:
            out.append(t)
            last_end = t["end"]
    return out


def _replace_dates(text, now=None):
    """把文字里的日期全换成今天；没有日期返回 None"""
    now = now or datetime.now()
    toks = find_date_tokens(text, now)
    if not toks:
        return None
    s = str(text)
    for t in reversed(toks):
        rep = _fmt_date_like(now, t["style"], padded=t["padded"], year=t["year"])
        s = s[:t["start"]] + rep + s[t["end"]:]
    return s


def date_mismatch_info(project_text, now=None):
    """项目名称里的日期和今天不一致就返回 {found, today, fixed}，否则 None"""
    now = now or datetime.now()
    toks = find_date_tokens(project_text, now)
    bad = [t for t in toks if (t["month"], t["day"]) != (now.month, now.day)]
    if not bad:
        return None
    return {
        "found": bad[0]["raw"],
        "today": today_md(now),
        "fixed": _replace_dates(project_text, now) or project_text,
        "count": len(bad),
    }


def template_from_project(project_text, now=None):
    """把项目名称里「今天的日期」换成 {日期}，以后套用自动跟着日期走"""
    now = now or datetime.now()
    s = str(project_text or "")
    toks = [t for t in find_date_tokens(s, now)
            if (t["month"], t["day"]) == (now.month, now.day)]
    for t in reversed(toks):
        s = s[:t["start"]] + "{日期}" + s[t["end"]:]
    return s


def expand_template(tpl, now=None):
    """把模板里的 {日期} 换成今天"""
    return str(tpl or "").replace("{日期}", today_md(now))


PERIOD_ENDS = ("fri", "sat")
DEFAULT_PERIOD_END = "sat"


def period_text(now=None, end=DEFAULT_PERIOD_END):
    """本周期：本周一 ~ 周几（end="fri" 到周五，end="sat" 默认到周六）。
    例：周一 12.21 → 12.21-12.25（周五）或 12.21-12.26（周六）。"""
    now = now or datetime.now()
    monday = now - timedelta(days=now.weekday())
    offset = 4 if str(end or "").strip().lower() == "fri" else 5
    last = monday + timedelta(days=offset)
    a = f"{monday.month}.{monday.day}"
    b = f"{last.month}.{last.day}"
    return a if a == b else f"{a}-{b}"


def _period_dir_match(name, now):
    """文件夹名是不是本周的周期文件夹（如 12.21-12.25 / 12.21-12.26 / 12.21），
    是就返回结束日距本周一的天数（0~6），不是返回 None。"""
    raw = unicodedata.normalize("NFKC", str(name or "")).strip()
    if not raw:
        return None
    toks = find_date_tokens(raw)
    if not toks or toks[0]["start"] != 0:
        return None
    monday = now - timedelta(days=now.weekday())
    t0 = toks[0]
    if (t0["month"], t0["day"]) != (monday.month, monday.day):
        return None
    if len(toks) == 1:
        return 0 if t0["end"] == len(raw) else None
    if len(toks) != 2:
        return None
    t1 = toks[1]
    if re.sub(r"[\s._\-~—–至到]", "", raw[t0["end"]:t1["start"]]) or raw[t1["end"]:].strip():
        return None
    for off in range(0, 7):
        d = monday + timedelta(days=off)
        if (t1["month"], t1["day"]) == (d.month, d.day):
            return off
    return None


def _find_existing_period_dir(parent, now, prefer_end=DEFAULT_PERIOD_END):
    """在 parent 下找本周已有的周期文件夹（周一~周五 / 周一~周六 / 周一单日），
    有就返回它的文件夹名，没有返回空串。多个并存时优先配置的结束日，其次周六、周五。"""
    try:
        if not parent or not os.path.isdir(parent):
            return ""
        names = [n for n in os.listdir(parent) if os.path.isdir(os.path.join(parent, n))]
    except Exception:
        return ""
    cands = []
    for n in names:
        off = _period_dir_match(n, now)
        if off is not None:
            cands.append((n, off))
    if not cands:
        return ""
    prefer_off = 4 if str(prefer_end or "").strip().lower() == "fri" else 5
    def _rank(it):
        _n, off = it
        return (0 if off == prefer_off else 1, 0 if off == 5 else (1 if off == 4 else 2), len(_n), _n)
    cands.sort(key=_rank)
    return cands[0][0]


def _norm_path(p):
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(str(p))))
    except Exception:
        return os.path.normcase(str(p or ""))


def _is_within(child, parent):
    child, parent = _norm_path(child), _norm_path(parent)
    if not child or not parent:
        return False
    return child == parent or child.startswith(parent + os.sep)


def _is_abs_win(p):
    return bool(re.match(r"^([A-Za-z]:[\\/]|\\\\)", str(p or "")))


def compute_output_dir(archive, now=None, detect_period=True):
    """按档案计算自动输出目录：输出根 \\ 项目文件夹 \\ 周期 \\ 日期 \\ 类型

    {周期} 默认算本周一~本周六（档案 period_end="fri" 时本周一~本周五）；
    开启 detect_period 时会先看 {周期} 所在目录下有没有本周已有的周期文件夹
    （例如上周沿用下来的 周一~周五 / 周一~周六 写法），有就直接沿用它的名字，不另起新文件夹。"""
    now = now or datetime.now()
    root = str(archive.get("output_root") or "").strip()
    folder_raw = str(archive.get("output_folder") or "").strip()
    folder = folder_raw.replace("/", "\\").strip("\\")
    tpl = str(archive.get("dir_template") or DEFAULT_DIR_TEMPLATE)
    if folder and _is_abs_win(folder):
        base = folder
    elif folder and "{文件夹}" not in tpl:
        base = os.path.join(root, folder) if root else folder
    else:
        # 模板自己会用 {文件夹} 决定放哪儿，这里不再先拼一层
        base = root
    end = str(archive.get("period_end") or DEFAULT_PERIOD_END).strip().lower()
    if end not in PERIOD_ENDS:
        end = DEFAULT_PERIOD_END
    period = period_text(now, end)
    if detect_period and "{周期}" in tpl and base:
        prefix_raw = tpl.split("{周期}", 1)[0]
        prefix = (prefix_raw.replace("{日期}", today_md(now))
                             .replace("{类型}", str(archive.get("kind") or "裂变"))
                             .replace("{文件夹}", folder)
                             .replace("{项目}", str(archive.get("name") or "")))
        prefix = prefix.replace("/", os.sep).replace("\\", os.sep).strip(os.sep)
        scan_dir = os.path.normpath(os.path.join(base, prefix)) if prefix else base
        found = _find_existing_period_dir(scan_dir, now, end)
        if found:
            period = found
    sub = (tpl.replace("{周期}", period)
              .replace("{日期}", today_md(now))
              .replace("{类型}", str(archive.get("kind") or "裂变"))
              .replace("{文件夹}", folder)
              .replace("{项目}", str(archive.get("name") or "")))
    sub = sub.replace("/", os.sep).replace("\\", os.sep).strip(os.sep)
    if base and sub:
        return os.path.normpath(os.path.join(base, sub))
    return os.path.normpath(base or sub) if (base or sub) else ""


def _norm_tag(s):
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"\d+$", "", s)
    return s.casefold()


def _project_key(text):
    """去掉日期、空白、末尾序号后的项目标识，用来对上新旧历史记录"""
    s = str(text or "")
    toks = find_date_tokens(s)
    for t in reversed(toks):
        s = s[:t["start"]] + "" + s[t["end"]:]
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[（(]\s*\d+\s*[)）]$", "", s)
    s = re.sub(r"\d+$", "", s)
    return s.strip("-_ .")


def _project_identity_terms(archive):
    """项目的身份词：档案名、别名、名称模板里最后一个项目词（去掉通用前缀和日期）"""
    terms = set()
    if not isinstance(archive, dict):
        return terms
    for raw in [archive.get("name", "")] + list(archive.get("aliases") or []):
        t = _norm_tag(raw)
        if t:
            terms.add(t)
    tpl = archive.get("name_template") or ""
    if tpl:
        key = _project_key(expand_template(tpl))
        parts = [p for p in re.split(r"[-_/\\\s]+", key) if p]
        if parts:
            t = _norm_tag(parts[-1])
            if t:
                terms.add(t)
    return terms


def resolve_archive(project_text, data=None, project_id=""):
    """按档案 id 或项目名称找一个档案；找不到返回 None"""
    data = data if data is not None else _load_projects()
    projects = data.get("projects") or {}
    if project_id and project_id in projects:
        return projects[project_id]
    proj = str(project_text or "")
    if not proj:
        return None
    key = _project_key(proj)
    tokens = [t for t in re.split(r"[-_/\\\s]+", key) if t]
    for a in projects.values():
        if not isinstance(a, dict):
            continue
        akey = _project_key(expand_template(a.get("name_template") or ""))
        if key and akey and key == akey:
            return a
        if key and key == _project_key(a.get("name", "")):
            return a
        terms = _project_identity_terms(a)
        for tok in tokens:
            nt = _norm_tag(tok)
            if nt and nt in terms:
                return a
    return None


def _archive_record(pid, payload, existing=None):
    """整理一条档案数据（settings 只保留已知字段）"""
    existing = existing or {}
    cfg = payload.get("cfg") or {}
    keep = ("output", "project", "count", "mode", "min", "max", "seg", "format", "res",
            "fps", "formula_type", "enable_speed", "enable_crop", "enable_bgm",
            "type_limit", "opener_only", "naming_mode", "name_with_type")
    settings = {}
    for k in keep:
        if k in cfg:
            settings[k] = cfg.get(k)
        elif k in (existing.get("settings") or {}):
            settings[k] = existing["settings"][k]

    def _aliases(v):
        if isinstance(v, str):
            parts = re.split(r"[,，;；\n]+", v)
        else:
            parts = list(v or [])
        out = []
        for a in parts:
            a = str(a).strip()
            if a and a not in out:
                out.append(a)
        return out

    name = str(payload.get("name") or existing.get("name") or "").strip()
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    arch = {
        "id": pid,
        "name": name,
        "aliases": _aliases(payload.get("aliases") if "aliases" in payload else existing.get("aliases")),
        "input_dirs": list(payload.get("input_dirs") if "input_dirs" in payload else (existing.get("input_dirs") or [])),
        "output_root": str(payload.get("output_root") if "output_root" in payload else existing.get("output_root") or "").strip(),
        "output_folder": str(payload.get("output_folder") if "output_folder" in payload else existing.get("output_folder") or "").strip(),
        "auto_dir": bool(payload.get("auto_dir") if "auto_dir" in payload else existing.get("auto_dir", False)),
        "dir_template": str(payload.get("dir_template") if "dir_template" in payload else existing.get("dir_template") or DEFAULT_DIR_TEMPLATE).strip() or DEFAULT_DIR_TEMPLATE,
        "kind": str(payload.get("kind") if "kind" in payload else existing.get("kind") or "裂变").strip() or "裂变",
        "period_end": (lambda v: v if v in PERIOD_ENDS else DEFAULT_PERIOD_END)(
            str(payload.get("period_end") if "period_end" in payload else existing.get("period_end") or DEFAULT_PERIOD_END).strip().lower()),
        "name_template": str(payload.get("name_template") if "name_template" in payload else existing.get("name_template") or "").strip(),
        "settings": settings,
        "output_dir_saved": str(payload.get("output_dir_saved") if "output_dir_saved" in payload else existing.get("output_dir_saved") or cfg.get("output") or ""),
        "updated_at": now_iso,
        "created_at": existing.get("created_at") or now_iso,
        "last_used_at": existing.get("last_used_at") or "",
    }
    if not arch["name_template"]:
        arch["name_template"] = template_from_project(settings.get("project", ""))
    return arch


def list_projects():
    """返回档案列表（最近用过的排前面）+ 上次用的档案 id"""
    data = _load_projects()
    items = []
    for pid, a in (data.get("projects") or {}).items():
        if not isinstance(a, dict):
            continue
        auto_out = compute_output_dir(a, detect_period=False) if (a.get("auto_dir") and (a.get("output_root") or a.get("output_folder"))) else ""
        items.append({
            "id": pid, "name": a.get("name", ""), "aliases": list(a.get("aliases") or []),
            "input_dirs": list(a.get("input_dirs") or []),
            "output_root": a.get("output_root", ""), "output_folder": a.get("output_folder", ""),
            "auto_dir": bool(a.get("auto_dir")), "dir_template": a.get("dir_template") or DEFAULT_DIR_TEMPLATE,
            "kind": a.get("kind") or "裂变", "period_end": a.get("period_end") or DEFAULT_PERIOD_END,
            "name_template": a.get("name_template", ""),
            "settings": dict(a.get("settings") or {}),
            "output_dir_saved": a.get("output_dir_saved", ""),
            "updated_at": a.get("updated_at", ""), "last_used_at": a.get("last_used_at", ""),
            "auto_output": auto_out,
        })
    items.sort(key=lambda x: (x.get("last_used_at") or "", x.get("updated_at") or ""), reverse=True)
    return {"projects": items, "last_active": data.get("last_active") or ""}


def save_archive(payload, pid=None):
    """新建或修改一条项目档案，返回保存后的档案"""
    data = _load_projects()
    projects = data.setdefault("projects", {})
    if not pid:
        pid = payload.get("id") or ("p" + uuid.uuid4().hex[:8])
    existing = projects.get(pid) if isinstance(projects.get(pid), dict) else None
    arch = _archive_record(pid, payload or {}, existing)
    if not arch["name"]:
        raise ValueError("档案名不能为空")
    projects[pid] = arch
    _save_projects(data)
    return arch


def delete_archive(pid):
    data = _load_projects()
    if pid in (data.get("projects") or {}):
        data["projects"].pop(pid, None)
        if data.get("last_active") == pid:
            data["last_active"] = ""
        _save_projects(data)
        return True
    return False


def apply_archive(pid, now=None):
    """套用档案：返回展开后的当前设置（日期按今天生成）、素材目录、输出目录"""
    now = now or datetime.now()
    data = _load_projects()
    a = (data.get("projects") or {}).get(pid)
    if not isinstance(a, dict):
        raise KeyError("档案不存在")
    cfg = dict(a.get("settings") or {})
    project = expand_template(a.get("name_template") or "", now)
    if not project:
        project = expand_template(cfg.get("project", ""), now)
    cfg["project"] = project
    auto_dir = bool(a.get("auto_dir"))
    if auto_dir and (a.get("output_root") or a.get("output_folder")):
        cfg["output"] = compute_output_dir(a, now)
    else:
        cfg["output"] = a.get("output_dir_saved") or cfg.get("output") or ""
    a["last_used_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    data["last_active"] = pid
    _save_projects(data)
    return {"id": pid, "cfg": cfg, "dirs": list(a.get("input_dirs") or []),
            "project": project, "output": cfg["output"], "auto_dir": auto_dir,
            "name_template": a.get("name_template", "")}


def _norm_text(s):
    """比对文件名 / 文件夹名用：NFKC + 去空白 + casefold（保留数字）"""
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = re.sub(r"\s+", "", s)
    return s.casefold()


def _file_text(f, base_dir):
    """素材的比对文字：相对素材目录的路径（含子文件夹名和文件名）+ 文件名本身"""
    try:
        rel = os.path.relpath(f, base_dir)
    except Exception:
        rel = os.path.basename(f)
    return _norm_text(rel), os.path.basename(f)


def _term_in_part(term, part):
    if not term or not part:
        return False
    if len(term) >= 2:
        return term in part
    return part == term or bool(re.match(r"^\d+[.、_\-]?" + re.escape(term) + r"$", part))


def _term_in_path(terms, norm_parts):
    for t in terms:
        for part in norm_parts:
            if _term_in_part(t, part):
                return True
    return False


def _date_dir_kind(name):
    """文件夹名是不是纯日期 / 纯周期：返回 'date'（12.22）、'range'（12.21-12.26）或 ''"""
    raw = unicodedata.normalize("NFKC", str(name or "")).strip()
    toks = find_date_tokens(raw)
    if not toks:
        return ""
    rest = list(raw)
    for t in reversed(toks):
        for i in range(t["start"], min(t["end"], len(rest))):
            rest[i] = ""
    if re.sub(r"[\s._\-~—–至到]", "", "".join(rest)):
        return ""
    return "range" if len(toks) >= 2 else "date"


def _path_norm_parts(p):
    raw = os.path.abspath(str(p)) if p else ""
    _drive, tail = os.path.splitdrive(raw)
    return [_norm_text(x) for x in re.split(r"[\\/]+", tail) if x]


def _date_ancestor(p):
    """路径里离自身最近的「纯日期」文件夹（如 ...\\12.22\\口播 → ...\\12.22）；没有返回空串"""
    cur = _norm_path(p)
    if not cur:
        return ""
    while True:
        name = os.path.basename(cur)
        parent = os.path.dirname(cur)
        if not name or parent == cur:
            return ""
        if _date_dir_kind(name) == "date":
            return cur
        cur = parent


def _common_ancestor(a, b):
    try:
        return os.path.commonpath([_norm_path(a), _norm_path(b)])
    except Exception:
        return ""


def _child_after(anc, p):
    """p 在共同父目录 anc 下面的第一层目录名（没有返回空串）"""
    try:
        rel = os.path.relpath(_norm_path(p), _norm_path(anc))
    except Exception:
        return ""
    parts = [x for x in re.split(r"[\\/]+", rel) if x and x != "."]
    return parts[0] if parts else ""


def _archive_dir_match(arch, path, history_dirs=(), output_dirs=(), other_terms=()):
    """判断素材目录 path 是否属于项目档案 arch → (True/False, 依据)。

    依据依次为：archive（档案登记的目录，含子目录/上级目录）、history（历史记录用过的目录）、
    keyword（路径里出现项目名或别名）、same_date（同一日期目录下的分类文件夹）、
    parent_keyword（母目录含项目词）、same_period（同一周期目录下的子目录）。
    路径里明确出现别的项目名且没出现本项目名时，不按目录结构硬认。
    """
    np = _norm_path(path)
    if not np:
        return False, ""
    for d in (arch.get("input_dirs") or []):
        if d and (_is_within(np, d) or _is_within(d, np)):
            return True, "archive"
    for d in history_dirs:
        if d and (_is_within(np, d) or _is_within(d, np)):
            return True, "history"
    terms = [t for t in (_norm_text(x) for x in _project_identity_terms(arch)) if t]
    parts = _path_norm_parts(np)
    if _term_in_path(terms, parts):
        return True, "keyword"
    other_clean = [t for t in (_norm_text(x) for x in other_terms) if t]
    if other_clean and _term_in_path(other_clean, parts):
        return False, ""
    p_date = _date_ancestor(np)
    for d in list(arch.get("input_dirs") or []) + list(history_dirs) + list(output_dirs):
        if not d:
            continue
        nd = _norm_path(d)
        if p_date and _date_ancestor(nd) == p_date:
            return True, "same_date"
        anc = _common_ancestor(np, nd)
        if anc:
            base = os.path.basename(anc)
            if base:
                if _term_in_path(terms, [_norm_text(base)]):
                    return True, "parent_keyword"
                if _date_dir_kind(base) == "range":
                    return True, "same_period"
                # 同一个母目录下各自放日期文件夹（如 母目录/12.21 与 母目录/12.22/种草）
                if _date_dir_kind(base) == "":
                    ck, cn = _child_after(anc, nd), _child_after(anc, np)
                    if (ck and cn and _date_dir_kind(ck) in ("date", "range")
                            and _date_dir_kind(cn) in ("date", "range")):
                        return True, "same_parent"
    return False, ""


_HIST_DIR_RECORDS_CACHE = {"sig": None, "items": []}


def _history_dir_records():
    """历史记录里记过的素材目录：[(profile_id, project, [dirs...])]，按文件修改时间缓存。"""
    try:
        st = os.stat(history_file)
        sig = (st.st_mtime_ns, st.st_size)
    except Exception:
        return []
    if _HIST_DIR_RECORDS_CACHE.get("sig") == sig:
        return _HIST_DIR_RECORDS_CACHE.get("items") or []
    items = []
    try:
        with open(history_file, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if content and not content.startswith("[["):
            for line in content.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict) and obj.get("dirs"):
                    dirs = [str(x) for x in obj.get("dirs") if str(x).strip()]
                    if dirs:
                        items.append((str(obj.get("profile_id") or ""), str(obj.get("project") or ""), dirs))
    except Exception:
        items = []
    _HIST_DIR_RECORDS_CACHE["sig"] = sig
    _HIST_DIR_RECORDS_CACHE["items"] = items
    return items


def _history_dirs_for_archive(arch):
    if not isinstance(arch, dict):
        return []
    aid = str(arch.get("id") or "")
    out = []
    for pid, proj, dirs in _history_dir_records():
        hit = (pid and pid == aid) or ((not pid) and proj and _record_matches_archive({"project": proj}, arch))
        if hit:
            for d in dirs:
                if d not in out:
                    out.append(d)
    return out


def precheck_generate(cfg, dirs, project_id="", now=None):
    """生成前检查：日期、素材是否串项目、输出目录；全部返回给界面提示。

    判断素材属于哪个项目，看「文件名 + 所在子文件夹名」里出现的项目名称 / 别名
    （取自项目档案，不写死任何项目），一条素材命中多个词时取最长那个。
    素材目录是否属于本项目则按档案登记目录、历史目录、项目关键词、母目录关键词、
    同一日期目录下的分类文件夹、同一周期目录动态判断，项目新增日期目录不会被误判。
    """
    now = now or datetime.now()
    proj = str(cfg.get("project", "") or "")
    date_fix = date_mismatch_info(proj, now)
    data = _load_projects()
    arch = None
    if project_id:
        arch = (data.get("projects") or {}).get(project_id)
        if not isinstance(arch, dict):
            arch = None
    if arch is None:
        arch = resolve_archive(proj, data)
    own_terms = sorted((t for t in _project_identity_terms(arch) if t), key=len, reverse=True) if arch else []
    others = []
    for a2 in (data.get("projects") or {}).values():
        if not isinstance(a2, dict) or (arch and a2.get("id") == arch.get("id")):
            continue
        ts = sorted((t for t in _project_identity_terms(a2) if t), key=len, reverse=True)
        if ts:
            others.append((a2, ts))
    other_terms_all = sorted({t for _a, ts in others for t in ts})

    history_dirs, output_dirs = [], []
    if arch:
        try:
            history_dirs = _history_dirs_for_archive(arch)
        except Exception:
            history_dirs = []
        for od in (cfg.get("output"), arch.get("output_dir_saved")):
            if od and str(od).strip():
                output_dirs.append(str(od))
        if arch.get("auto_dir") and (arch.get("output_root") or arch.get("output_folder")):
            try:
                od = compute_output_dir(arch, now)
                if od:
                    output_dirs.append(od)
            except Exception:
                pass

    sources, warnings = [], []
    total_files = 0
    own_cnt, own_samples = {}, {}
    foreign = {}      # (archive_name, term) -> {"count","samples","archive"}
    unknown_cnt, unknown_samples = 0, []

    for d in (dirs or []):
        exists = os.path.exists(d)
        base = os.path.dirname(os.path.abspath(d)) if os.path.isfile(d) else os.path.abspath(d)
        files = scan_files_with_cache([d]) if exists else []
        cnt = len(files) if exists else 0
        total_files += cnt
        tag_cnt, tag_samples = {}, {}
        if arch:
            belongs, belong_reason = _archive_dir_match(arch, d, history_dirs, output_dirs, other_terms_all)
        else:
            belongs, belong_reason = True, ""
        # 靠动态匹配认出来的目录（关键词/母目录/日期目录/周期目录/历史目录）里，
        # 文件名没带项目词的素材不再按“来源不明”提醒——目录本身已经说明它属于这个项目
        dynamic_ok = belong_reason in ("keyword", "parent_keyword", "same_parent", "same_date", "same_period", "history")

        def _bump(dct, key, name, cap=3):
            _it = dct.setdefault(key, {"count": 0, "samples": []})
            _it["count"] += 1
            if len(_it["samples"]) < cap and name not in _it["samples"]:
                _it["samples"].append(name)

        for f in files:
            txt, name = _file_text(f, base)
            # 命中候选： (词长, 是否自己项目, 词, 档案名)
            hits = []
            for t in own_terms:
                if t in txt:
                    hits.append((len(t), 1, t, arch.get("name", "") if arch else ""))
                    break
            for a2, ts in others:
                for t in ts:
                    if t in txt:
                        hits.append((len(t), 0, t, a2.get("name", "")))
                        break
            if hits:
                hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
                _l, is_own, term, arch_name = hits[0]
                if is_own:
                    _bump(own_cnt, term, name)
                    _bump(tag_samples, term, name)
                    _bump(tag_cnt, term, name)
                else:
                    ft = foreign.setdefault((arch_name, term),
                                            {"count": 0, "samples": [], "archive": arch_name})
                    ft["count"] += 1
                    if len(ft["samples"]) < 4 and name not in ft["samples"]:
                        ft["samples"].append(name)
                    _bump(tag_samples, term, name)
            else:
                if not dynamic_ok:
                    unknown_cnt += 1
                    if len(unknown_samples) < 6 and name not in unknown_samples:
                        unknown_samples.append(name)

        sources.append({
            "path": d, "exists": exists, "count": cnt,
            "belongs": bool(belongs), "belong_reason": belong_reason,
            "tags": sorted([[t, v["count"]] for t, v in tag_cnt.items()], key=lambda x: -x[1])[:6],
            "samples": {t: v["samples"] for t, v in tag_samples.items()},
        })

    # 1) 素材目录不在当前档案登记的素材目录里（动态匹配到的项目目录不算）
    if arch and (arch.get("input_dirs") or history_dirs):
        outside = [s for s in sources if s["exists"] and not s.get("belongs")]
        if outside:
            txt = "这些素材目录不在项目「%s」的档案里：\n" % arch.get("name", "")
            txt += "\n".join("  · %s（%d 个文件）" % (s["path"], s["count"]) for s in outside[:6])
            warnings.append({"kind": "source_outside", "text": txt})

    # 2) 文件名 / 文件夹里出现其他项目的名称或别名
    if foreign:
        lines = []
        for (_an, term), info in sorted(foreign.items(), key=lambda x: -x[1]["count"]):
            lines.append("  · 出现「%s」%d 个（属于项目「%s」）例：%s" % (
                term, info["count"], info["archive"], "、".join(info["samples"][:2]) or "—"))
        head = "当前项目是「%s」，但素材的文件名或所在文件夹里出现了别的项目的词：" % (
            arch.get("name") if arch else "（未建档）")
        warnings.append({"kind": "source_foreign",
                         "text": head + "\n" + "\n".join(lines[:8]) +
                                 "\n如果是同一个项目（例如两个项目共用素材 / 账号），确认无误可继续；否则请把别的项目素材移出素材目录。"})

    # 3) 有档案时：既没出现本项目词、也没出现别的项目词的素材
    if arch and own_terms and unknown_cnt >= 3 and total_files and unknown_cnt >= total_files * 0.3:
        warnings.append({
            "kind": "source_unknown",
            "text": ("有 %d 个（占 %d/%d）素材的文件名和所在文件夹里都没出现项目「%s」的名称或别名（%s）。\n例：%s\n"
                     "如果这些确实是本项目的素材（比如放在公共目录、名字里没带项目词），确认后可继续；"
                     "如果里面有别的项目的素材，请把它移出素材目录，或把它的叫法补进别的项目的档案。"
                     % (unknown_cnt, unknown_cnt, total_files, arch.get("name", ""),
                        "、".join((arch.get("aliases") or [])[:4]) or "无别名",
                        "、".join(unknown_samples[:3]) or "—")),
        })

    out_dir = str(cfg.get("output", "") or "")
    return {
        "ok": True,
        "today": today_md(now),
        "project": proj,
        "date_fix": date_fix,
        "archive": ({"id": arch.get("id"), "name": arch.get("name")} if arch else None),
        "sources": sources,
        "total_files": total_files,
        "warnings": warnings,
        "out": {"dir": out_dir, "count": int(cfg.get("count", 0) or 0),
                "auto_dir": bool(arch and arch.get("auto_dir"))},
    }


def _record_matches_archive(rec, arch):
    proj = str((rec or {}).get("project") or "")
    if not proj or not isinstance(arch, dict):
        return False
    key = _project_key(proj)
    if not key:
        return False
    akey = _project_key(expand_template(arch.get("name_template") or ""))
    if akey and key == akey:
        return True
    if key == _project_key(arch.get("name", "")):
        return True
    terms = _project_identity_terms(arch)
    tokens = [t for t in re.split(r"[-_/\\\s]+", key) if t]
    return any(_norm_tag(tok) in terms for tok in tokens)


def history_for_cfg(cfg, project_id=""):
    """取当前任务用的历史 ids 列表；cfg.dedup_by_project=True 时只取同一项目的记录"""
    records = build_history_records()
    if not (cfg or {}).get("dedup_by_project"):
        return [r.get("ids") or [] for r in records]
    projects = (_load_projects().get("projects") or {})
    arch = None
    for aid in (project_id, (cfg or {}).get("profile_id")):
        if aid and isinstance(projects.get(aid), dict):
            arch = projects[aid]
            break
    if arch is None:
        arch = resolve_archive((cfg or {}).get("project", ""), {"projects": projects})
    if arch is None:
        return [r.get("ids") or [] for r in records]
    out = []
    for r in records:
        if r.get("profile_id"):
            if r.get("profile_id") == arch.get("id"):
                out.append(r.get("ids") or [])
            continue
        if _record_matches_archive(r, arch):
            out.append(r.get("ids") or [])
    log_info("[去重] 按项目「%s」筛选历史：%d / %d 条参与去重" % (
        arch.get("name", ""), len(out), len(records)))
    return out


# =========================================================
# ffmpeg / ffprobe 校验
# =========================================================

def missing_tools():
    """返回当前缺失的 ffmpeg / ffprobe 文件名列表（开源版首次启动由界面引导下载）"""
    missing = []
    if not os.path.exists(resource_path("ffmpeg.exe")):
        missing.append("ffmpeg.exe")
    if not os.path.exists(resource_path("ffprobe.exe")):
        missing.append("ffprobe.exe")
    return missing


def check_ffmpeg_tools():
    """检查 ffmpeg / ffprobe 是否齐全，缺了给出提示（不退出进程，由界面负责下载）"""
    missing = missing_tools()
    if missing:
        ui_error(
            "缺少核心组件",
            "以下文件不存在：\n\n"
            + "\n".join(missing)
            + "\n\n缺少组件时无法生成视频，请在界面里下载组件后重试。"
        )
    return not missing


def refresh_tools_status():
    """ffmpeg / ffprobe 下载补齐后调用：清掉旧的编码器缓存并重新检测，返回新编码器"""
    global GPU_MODE
    try:
        data = _load_config()
        data.pop("gpu_encoder", None)
        _save_config(data, quiet=True)
    except Exception as e:
        # 清缓存失败也要继续重新检测，不能因为写配置出错就一直用旧的 cpu
        log_info(f"[GPU] 清除编码器缓存失败（继续重新检测）：{e}")
    GPU_MODE = detect_gpu_encoder()
    try:
        cfg.update(_load_config())
    except Exception:
        pass
    log_info(f"[工具] ffmpeg/ffprobe 已就绪，编码器检测为：{GPU_MODE}")
    return GPU_MODE

def resource_path(relative_path):
    """
    同时兼容三种运行环境：
    - PyInstaller onefile：sys._MEIPASS 指向临时解压目录
    - Nuitka onefile：sys.executable 指向临时解压目录
    - 开发模式：BASE_DIR 即脚本所在目录
    """
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return os.path.join(meipass, relative_path)
        return os.path.join(
            os.path.dirname(sys.executable),
            relative_path
        )
    return os.path.join(BASE_DIR, relative_path)

# =========================================================
# 工具
# =========================================================

# 三个硬件编码器在正式编码时用的参数（自检用同一套，自检通过 = 正式编码这套参数可用）
_ENCODER_TEST_ARGS = {
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-b:v", "6M"],
    "qsv":   ["-c:v", "h264_qsv", "-preset", "veryfast", "-b:v", "6M"],
    "amf":   ["-c:v", "h264_amf", "-quality", "balanced", "-b:v", "6M"],
}


def _encoder_test_args(name, ffmpeg):
    """按本机 ffmpeg 构建返回试编参数（nvenc 老版 ffmpeg 4.2 不认 p4 preset，由 deps.nvenc_args 判断）"""
    if name == "nvenc":
        try:
            import deps
            return deps.nvenc_args(ffmpeg)
        except Exception:
            pass
    return list(_ENCODER_TEST_ARGS[name])


def _probe_encoder(ffmpeg, name):
    """用 0.2 秒黑屏试编一次，确认该硬件编码器真的能出帧。
    返回 (是否通过, 耗时秒, 报错末尾 300 字)。
    编码器清单里列着 h264_nvenc 只说明 ffmpeg 编进了这个模块，显卡/驱动不支持时照样会失败。"""
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.2:r=30",
        *_encoder_test_args(name, ffmpeg),
        "-pix_fmt", "yuv420p", "-f", "null", "-",
    ]
    t0 = time.time()
    try:
        p = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW, timeout=15,
        )
    except Exception as e:
        return False, time.time() - t0, str(e)
    tail = " | ".join(
        l.strip() for l in p.stderr.decode(errors="ignore").splitlines() if l.strip()
    )[-300:]
    return p.returncode == 0, time.time() - t0, tail


def detect_gpu_encoder():
    """
    以「实际试编一小段」的结果决定用哪个编码器，结果缓存到 config.json。

    为什么不能只看缓存或 -encoders 列表：清单里有 h264_nvenc 只说明 ffmpeg 带了这个模块，
    驱动版本过旧/显卡不支持时正式编码会每条都失败再降级 CPU（V14.0.0 工作机就是这样）。
    这里每个候选都真编 0.2 秒（约 0.2~0.4 秒），通过的才用。

    规则：
    - 缓存是 nvenc / qsv / amf：先拿它试编一次，通过继续用，不通过就进入完整扫描自检。
    - 缓存是 cpu 或没有缓存：只要 ffmpeg.exe 在就重新扫描并逐个自检。
    - 自检顺序 nvenc → qsv → amf，全部失败才用 CPU，并把每个失败原因写进日志。
    """
    try:
        ffmpeg = resource_path("ffmpeg.exe")

        if not os.path.exists(ffmpeg):
            log_info(f"[GPU] ffmpeg.exe 不存在：{ffmpeg}")
            # 开源版首次启动时 ffmpeg 还没下载，这里不写缓存，下载补齐后 refresh_tools_status 会重新检测
            return "cpu"

        failed = set()
        cached = _load_config().get("gpu_encoder")
        if cached in ("nvenc", "qsv", "amf"):
            ok, cost, err = _probe_encoder(ffmpeg, cached)
            if ok:
                log_info(f"[GPU] 缓存 {cached} 自检通过（{cost:.2f}s），继续使用")
                return cached
            failed.add(cached)
            log_info(f"[GPU] 缓存 {cached} 自检失败（{cost:.2f}s）：{err}")

        out = _check_output(
            [ffmpeg, "-encoders"], stderr=subprocess.STDOUT
        ).decode(errors="ignore").lower()

        has_nvenc = "h264_nvenc" in out
        has_qsv   = "h264_qsv"   in out
        has_amf   = "h264_amf"   in out

        log_info(f"[GPU] 编码器扫描：nvenc={has_nvenc}  qsv={has_qsv}  amf={has_amf}")

        candidates = [
            n for n, ok in (("nvenc", has_nvenc), ("qsv", has_qsv), ("amf", has_amf))
            if ok and n not in failed
        ]
        for name in candidates:
            ok, cost, err = _probe_encoder(ffmpeg, name)
            if ok:
                log_info(f"[GPU] 自检通过：{name}（{cost:.2f}s），选用 {name}")
                _save_gpu_cache(name)
                return name
            log_info(f"[GPU] 自检失败：{name}（{cost:.2f}s）：{err}")

        if not candidates and not failed:
            log_info("[GPU] ffmpeg 未包含硬件编码器，使用 CPU")
        else:
            log_info("[GPU] 硬件编码器自检均未通过，使用 CPU（显卡驱动可能过旧或显卡不支持，原因见上面的自检失败行）")
        _save_gpu_cache("cpu")
        return "cpu"

    except Exception as e:
        # 检测临时出异常（被杀软拦、文件占用等）：本次先用 CPU，但不写缓存，下次启动还会重试
        log_info(f"[GPU] 检测异常（不写缓存，下次启动重试）：{e}")
        return "cpu"


def _save_gpu_cache(mode):
    """将 GPU 检测结果写入配置文件缓存"""
    try:
        cfg = _load_config()
        cfg["gpu_encoder"] = mode
        _save_config(cfg)
        log_info(f"[GPU] 已缓存：{mode}")
    except Exception as e:
        log_info(f"[GPU] 缓存写入失败：{e}")


def _diag_capture(cmd, timeout=15):
    """跑一条诊断命令，返回 (退出码, 合并输出文本)"""
    try:
        p = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW, timeout=timeout, stdin=subprocess.DEVNULL,
        )
        return p.returncode, (p.stdout or b"").decode("utf-8", errors="replace")
    except Exception as e:
        return -1, str(e)


def diagnose_gpu():
    """GPU 诊断：逐个用详细日志试编 nvenc/qsv/amf，收集 ffmpeg 构建、驱动版本与报错原文。
    结果写入 DATA_DIR/gpu_diag.txt，返回 {ok, report, file, hints, encoder}。"""
    import shutil
    now = datetime.now()
    out = []
    hints = []
    add = out.append
    add("旭阳的裂变工具 GPU 诊断报告")
    add("时间：%s    程序版本：%s" % (now.strftime("%Y-%m-%d %H:%M:%S"), APP_VERSION))
    add("系统：%s" % (sys.platform,))
    ffmpeg = resource_path("ffmpeg.exe")
    add("ffmpeg.exe：%s（%s）" % (ffmpeg, "存在" if os.path.exists(ffmpeg) else "不存在"))
    ffprobe = resource_path("ffprobe.exe")
    add("ffprobe.exe：%s（%s）" % (ffprobe, "存在" if os.path.exists(ffprobe) else "不存在"))
    add("")

    if not os.path.exists(ffmpeg):
        report = "\n".join(out)
        hints.append("程序目录里没有 ffmpeg.exe，请先下载组件")
        return {"ok": False, "report": report, "file": "", "hints": hints, "encoder": GPU_MODE}

    add("── 1. FFmpeg 版本 ──")
    rc, ver = _diag_capture([ffmpeg, "-version"], 10)
    for line in [l.strip() for l in ver.splitlines() if l.strip()][:4]:
        add("  " + line)
    add("")

    add("── 2. 编码器清单（-encoders） ──")
    rc, enc_txt = _diag_capture([ffmpeg, "-hide_banner", "-encoders"], 15)
    low_enc = enc_txt.lower()
    for name in ("nvenc", "qsv", "amf"):
        key = "h264_" + name
        add("  %s：%s" % (key, "在清单里" if key in low_enc else "不在清单里"))
    add("")

    add("── 3. 显卡 / 驱动（nvidia-smi） ──")
    smi = shutil.which("nvidia-smi") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    smi_text = ""
    if os.path.exists(smi):
        rc, smi_text = _diag_capture(
            [smi, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"], 10)
        smi_text = smi_text.strip()
        if rc == 0 and smi_text:
            for line in smi_text.splitlines()[:6]:
                add("  " + line.strip())
        else:
            add("  运行 nvidia-smi 失败（退出码 %s）：%s" % (rc, smi_text[:200] or "无输出"))
    else:
        add("  未找到 nvidia-smi（可能不是 NVIDIA 显卡，或驱动没装全）")
    add("")

    add("── 4. 逐个编码器试编 0.2 秒（详细日志关键行） ──")
    all_err = []
    keys = ("nvenc", "nvencapi", "nvenc api", "driver", "cuda", "openencodesession",
            "minimum required", "does not support", "error", "failed", "cannot",
            "compute sm", "supports nvenc", "initialized", "nvcuda", "mfx", "qsv",
            "amf", "d3d11", "device", "not found", "no such", "invalid", "unable")
    junk = ("stream mapping", "output #", "input #", "press [q]", "frame=", "size=",
            "video:", "audio:", "metadata:", "encoder         :", "side data", "chapter")
    results = {}
    for name in ("nvenc", "qsv", "amf"):
        add("")
        add("  【%s】" % name)
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "verbose", "-y",
               "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.2:r=30",
               *_encoder_test_args(name, ffmpeg), "-pix_fmt", "yuv420p", "-f", "null", "-"]
        rc, txt = _diag_capture(cmd, 20)
        results[name] = (rc == 0)
        add("    退出码：%s（%s）" % (rc, "成功" if rc == 0 else "失败"))
        picked = []
        for line in txt.splitlines():
            s = line.strip()
            low = s.lower()
            if not s or len(s) > 500 or any(j in low for j in junk):
                continue
            if any(k in low for k in keys):
                if s not in picked:
                    picked.append(s)
        if rc != 0:
            all_err.append(txt)
        for line in picked[:16]:
            add("    " + line)
        if not picked and rc != 0:
            tail = [l.strip() for l in txt.splitlines() if l.strip()][-6:]
            for line in tail:
                add("    " + line[:300])
    add("")

    low_all = "\n".join(all_err).lower()
    if results.get("nvenc"):
        hints.append("nvenc 试编通过：当前 ffmpeg 的 GPU 编码在这里可用。如果界面还是显示 CPU，请把这份报告发回。")
    else:
        m = re.search(r"minimum required nvidia driver[^\r\n]*", low_all)
        m2 = re.search(r"driver does not support the required nvenc api version[^\r\n]*", low_all)
        if m or m2 or "nvenc api version" in low_all:
            detail = (m.group(0) if m else "") or (m2.group(0) if m2 else "")
            hints.append("当前 ffmpeg 构建的 nvenc 要求更高的 NVIDIA 驱动（原文：%s）。不是显卡或驱动坏了，是这份构建的门槛更高：点「重新下载并覆盖 FFmpeg 组件」会先装新版并试编 nvenc，驱动不够时自动按 ffmpeg 2026-01-26（与 V13 同款构建）→ 7.1 → 4.2.2 逐档换用兼容旧驱动的构建（每档都先试编，通过才换）；也可以更新 NVIDIA 驱动，或用「用本机已有的 FFmpeg」选旧版本程序目录（如 V13 文件夹）直接复用。" % (detail.strip()[:160] or "nvenc API version 不满足"))
        if "nvcuda" in low_all or "cannot load nvcuda" in low_all:
            hints.append("ffmpeg 加载不了 nvcuda.dll：NVIDIA 驱动安装不完整、被安全软件拦截，或设备管理器里显卡被禁用。")
        if "no nvenc capable devices" in low_all or "no capable devices" in low_all or "cannot find any nvenc" in low_all:
            hints.append("系统里找不到支持 NVENC 的显卡：可能是显卡不支持/驱动异常，或当前跑在远程桌面/虚拟显卡下。")
            if not (results.get("qsv") or results.get("amf")):
                hints.append("如果用的是老显卡（如 GTX 10 系以前），NVENC 可能本身不支持，用 CPU 编码即可。")
        if not hints:
            hints.append("三个硬件编码器试编都没通过，具体原因看上面每段的报错原文；把这份报告发回来进一步判断。")
    if not results.get("nvenc") and results.get("qsv"):
        hints.append("nvenc 不可用但 qsv 可用：如果驱动没法升级，可以先看 Intel 核显编码是否够用。")

    add("── 5. 当前程序记录 ──")
    add("  GPU_MODE：%s" % GPU_MODE)
    try:
        add("  config.gpu_encoder：%s" % (_load_config().get("gpu_encoder"),))
    except Exception:
        pass
    add("")
    add("── 结论提示 ──")
    for h in hints:
        add("  · " + h)
    report = "\n".join(out)
    path = os.path.join(DATA_DIR, "gpu_diag.txt")
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(report + "\n")
    except Exception as e:
        log_error("[GPU] 诊断报告写入失败：%s" % e)
        path = ""
    try:
        log_info("[GPU] 诊断完成：nvenc=%s qsv=%s amf=%s；提示：%s" % (
            results.get("nvenc"), results.get("qsv"), results.get("amf"), " / ".join(hints)))
    except Exception:
        pass
    return {"ok": True, "report": report, "file": path, "hints": hints, "encoder": GPU_MODE}


GPU_MODE = detect_gpu_encoder()
log_info(f"[编码器] 检测完成，当前使用：{GPU_MODE}")

# =========================================================
# 素材信息磁盘缓存
# key  = "路径_文件大小"，value = 完整 probe 结果 dict
# 文件重命名/替换时大小变化自动失效，无需手动清理
# =========================================================

_PROBE_CACHE_FILE = os.path.join(DATA_DIR, "probe_cache.json")
_PROBE_CACHE: dict = {}
_PROBE_CACHE_LOCK = threading.Lock()


def _load_probe_cache():
    global _PROBE_CACHE
    try:
        if os.path.exists(_PROBE_CACHE_FILE):
            with open(_PROBE_CACHE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            # key 格式为 "路径|大小"，取竖线前的部分判断文件是否还存在
            cleaned = {
                k: v for k, v in raw.items()
                if os.path.exists(k.split("|")[0])
            }
            _PROBE_CACHE = cleaned
            if len(cleaned) < len(raw):
                _save_probe_cache()
    except Exception:
        _PROBE_CACHE = {}


def _save_probe_cache():
    try:
        with _PROBE_CACHE_LOCK:
            snapshot = dict(_PROBE_CACHE)
        _atomic_write_json(_PROBE_CACHE_FILE, snapshot, indent=None)
    except Exception:
        pass


# 启动时加载素材探针磁盘缓存（函数定义后立即执行）
_load_probe_cache()


def _probe_cache_key(path):
    try:
        size = os.path.getsize(path)
    except Exception:
        size = 0
    return f"{path}|{size}"


# =========================================================
# 单次 ffprobe 获取所有信息（时长 + 视频流 + 音频流）
# 使用 -of json 按 codec_type 精确区分视频流与音频流，避免正则误抓封面流/音频流
# =========================================================

def probe_file(path):
    """
    一次 ffprobe 同时拿到：
      dur, width, height, fps, codec, audio_codec, sample_rate, channels, pix_fmt, has_audio
    结果写入内存 + 磁盘缓存，重复调用直接命中缓存，0 进程开销。
    """
    key = _probe_cache_key(path)

    with _PROBE_CACHE_LOCK:
        cached = _PROBE_CACHE.get(key)
        if isinstance(cached, dict) and "dur" in cached and "width" in cached:
            return cached

    try:
        out = _check_output([
            resource_path("ffprobe.exe"),
            "-v", "error",
            "-show_entries",
            "format=duration"
            ":stream=codec_type,codec_name,width,height,"
            "r_frame_rate,avg_frame_rate,sample_rate,channels,pix_fmt",
            "-of", "json",
            path
        ], timeout=15).decode("utf-8", errors="ignore")
        payload = json.loads(out)
    except Exception:
        return None

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}

    v_stream = None
    a_stream = None
    for s in streams:
        ct = str(s.get("codec_type") or "").lower()
        if ct == "video" and v_stream is None:
            # 跳过内嵌封面图（mjpeg/png attached_pic），优先选真实视频轨
            if str(s.get("codec_name") or "").lower() not in ("mjpeg", "png", "bmp"):
                v_stream = s
        elif ct == "audio" and a_stream is None:
            a_stream = s
    if v_stream is None:
        for s in streams:
            if str(s.get("codec_type") or "").lower() == "video":
                v_stream = s
                break

    try:
        dur = float(fmt.get("duration") or 0.0)
    except Exception:
        dur = 0.0

    w = int((v_stream or {}).get("width") or 0)
    h = int((v_stream or {}).get("height") or 0)
    codec = str((v_stream or {}).get("codec_name") or "unknown")
    pix_fmt = str((v_stream or {}).get("pix_fmt") or "unknown")

    fps = 30.0
    fps_str = str((v_stream or {}).get("avg_frame_rate") or (v_stream or {}).get("r_frame_rate") or "")
    if fps_str and "/" in fps_str:
        try:
            n, d = fps_str.split("/", 1)
            dn = float(d)
            if dn > 0:
                val = float(n) / dn
                if 1.0 <= val <= 240.0:
                    fps = val
        except Exception:
            pass

    audio_flag = a_stream is not None
    audio_codec = str((a_stream or {}).get("codec_name") or "none")
    sample_rate = str((a_stream or {}).get("sample_rate") or "0")
    channels = str((a_stream or {}).get("channels") or "0")

    result = {
        "dur":         dur,
        "width":       w,
        "height":      h,
        "fps":         round(fps),
        "codec":       codec,
        "audio_codec": audio_codec,
        "sample_rate": sample_rate,
        "channels":    channels,
        "pix_fmt":     pix_fmt,
        "has_audio":   audio_flag,
    }

    with _PROBE_CACHE_LOCK:
        old = _PROBE_CACHE.get(key)
        if isinstance(old, dict) and "content_hash" in old:
            result["content_hash"] = old["content_hash"]
        _PROBE_CACHE[key] = result

    return result


# =========================================================
# 兼容旧接口（其余代码无需改动）
# =========================================================

VIDEO_INFO_CACHE = {}
AUDIO_CACHE = {}
_VIDEO_AUDIO_CACHE_LOCK = threading.Lock()


def get_duration(path):
    info = probe_file(path)
    return info["dur"] if info else 0


def get_video_info(path):
    with _VIDEO_AUDIO_CACHE_LOCK:
        if path in VIDEO_INFO_CACHE:
            return VIDEO_INFO_CACHE[path]
    info = probe_file(path)
    if not info or info.get("width", 0) == 0:
        return None
    tup = (
        info["width"], info["height"], info["fps"],
        info["codec"], info.get("has_audio", False),
        info.get("audio_codec", "none"),
        info["sample_rate"], info["channels"], info["pix_fmt"]
    )
    with _VIDEO_AUDIO_CACHE_LOCK:
        VIDEO_INFO_CACHE[path] = tup
    return tup


def has_audio(path):
    with _VIDEO_AUDIO_CACHE_LOCK:
        if path in AUDIO_CACHE:
            return AUDIO_CACHE[path]
    info = probe_file(path)
    result = info["has_audio"] if info else False
    with _VIDEO_AUDIO_CACHE_LOCK:
        AUDIO_CACHE[path] = result
    return result

# =========================================================
# 并发批量扫描素材
# 对一批文件路径并发执行 probe_file，UI 回调实时更新进度
# =========================================================

def scan_materials_parallel(files, on_progress=None, max_workers=8, with_hash=False):
    """
    files       : 文件路径列表
    on_progress : 可选回调 fn(done, total)
    max_workers : 并发线程数，默认 8（IO 密集型）
    with_hash   : 是否在工作线程中顺带并发计算 file_hash，避免主线程串行读盘
    返回 list[dict | None]，顺序与 files 一致。
    """

    total = len(files)
    results = [None] * total
    done_count = 0
    lock = threading.Lock()

    def _probe(idx, path):
        info = probe_file(path)
        if with_hash and info is not None and info.get("dur", 0) > 0 and info.get("width", 0) > 0:
            try:
                file_hash(path)
            except Exception:
                pass
        return idx, info

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(_probe, i, f): i
            for i, f in enumerate(files)
        }
        for fut in as_completed(futures):
            idx, info = fut.result()
            results[idx] = info
            with lock:
                done_count += 1
                if on_progress:
                    on_progress(done_count, total)
                if done_count % 50 == 0:
                    try:
                        _save_probe_cache()
                    except Exception:
                        pass

    _save_probe_cache()
    return results

# =========================================================
# 带目录 mtime 缓存的 glob 扫描
# 目录未变化时直接复用上次结果，避免大目录重复扫盘
# =========================================================

def _dir_tree_signature(d):
    """
    目录树签名：根目录 + 所有子目录 mtime 的最大值。

    在 Windows / 多数文件系统上，新增或删除文件会更新其所在目录的 mtime，
    因此该签名能感知「子目录内新增素材」，解决仅看根目录 mtime
    导致批次子目录加文件后列表不刷新的问题。

    只遍历目录（不 stat 文件），开销远小于重新 glob 所有文件。
    """
    latest = 0.0
    try:
        latest = os.path.getmtime(d)
    except Exception:
        return None
    try:
        for root, subdirs, _files in os.walk(d):
            for sub in subdirs:
                try:
                    m = os.path.getmtime(os.path.join(root, sub))
                    if m > latest:
                        latest = m
                except Exception:
                    pass
    except Exception:
        pass
    return latest


# 支持的视频扩展名。素材来源既可以是目录，也可以是单个文件，
# 判定只用这一份，避免两处改漏导致「列表里有但扫不出来」。
VIDEO_EXTS = {".mp4", ".mov", ".mkv"}


def is_video_file(path: str) -> bool:
    return os.path.splitext(path or "")[1].lower() in VIDEO_EXTS


def scan_files_with_cache(dirs: list) -> list:
    """
    扫描素材来源下的视频文件，利用目录树签名缓存避免重复 glob。
    dirs : 来源列表，目录和单个视频文件混在一起也可以
    返回去重后的文件路径列表。
    """
    global _glob_cache

    all_files = []

    for d in dirs:

        if not d:
            continue

        # 单个视频文件：直接收录，不用走 glob
        if os.path.isfile(d):
            if is_video_file(d):
                all_files.append(d)
            continue

        if not os.path.isdir(d):
            continue

        current_sig = _dir_tree_signature(d)

        with _GLOB_CACHE_LOCK:
            cached = _glob_cache.get(d)

        # 目录树签名未变化（含所有子目录），直接复用
        if cached and cached.get("sig") == current_sig:
            all_files.extend(cached["files"])
            continue

        # 重新扫描（扩展名统一从 VIDEO_EXTS 派生，别再写死一份）
        found = []
        for ext in sorted(VIDEO_EXTS):
            found += glob.glob(
                os.path.join(d, "**", "*" + ext),
                recursive=True
            )

        with _GLOB_CACHE_LOCK:
            _glob_cache[d] = {
                "sig": current_sig,
                "files": found
            }

        all_files.extend(found)

    # 去重（Windows 路径大小写不敏感，统一 normcase + normpath）
    seen = set()
    result = []
    for f in all_files:
        norm = os.path.normcase(os.path.normpath(f))
        if norm not in seen:
            seen.add(norm)
            result.append(f)

    return result

def is_uniform(mats):

    base = None

    for m in mats:

        info = get_video_info(m["path"])

        if not info:
            return False

        if base is None:
            base = info

        elif info != base:
            return False

    return True

def file_hash(path):
    """
    基于文件内容计算 hash，与路径/文件名无关。
    只读取头部 + 中部 + 尾部各 64KB，足以区分不同视频，
    避免读取整个大文件。结果缓存在 probe_cache 里，
    同一个文件只计算一次。
    """
    # 优先从 probe_cache 取已缓存的内容 hash
    key = _probe_cache_key(path)
    with _PROBE_CACHE_LOCK:
        cached = _PROBE_CACHE.get(key)
        if cached and "content_hash" in cached:
            return cached["content_hash"]

    try:
        size = os.path.getsize(path)
        h = hashlib.md5()
        chunk = 65536  # 64KB

        with open(path, "rb") as f:
            # 头部
            h.update(f.read(chunk))
            # 中部（文件足够大时）
            if size > chunk * 2:
                f.seek(size // 2)
                h.update(f.read(chunk))
            # 尾部（文件足够大时）
            if size > chunk:
                f.seek(max(0, size - chunk))
                h.update(f.read(chunk))
            # 把文件大小也混入，防止极少数碰撞
            h.update(str(size).encode())

            # 混入时长和分辨率，防止同模板短视频误判为相同文件
            info = probe_file(path)
            if info:
                meta = f"{info['dur']:.3f}_{info['width']}_{info['height']}"
                h.update(meta.encode())

        result = h.hexdigest()

    except Exception:
        # 读取失败时回退到路径 hash（降级，不崩溃）
        result = hashlib.md5(path.encode()).hexdigest()

    # 回写进 probe_cache（仅在已有完整 probe 条目时附加，避免写入残缺字典污染 probe_file 缓存）
    with _PROBE_CACHE_LOCK:
        entry = _PROBE_CACHE.get(key)
        if isinstance(entry, dict) and "dur" in entry:
            entry["content_hash"] = result

    return result

def similarity(a, b):
    """计算两个 tuple 的 Jaccard 相似度。
    传入的 a, b 已是排序好的 tuple（如 combo ids），
    利用有序性做快速交集/并集计算，避免重复构造 set。
    """
    if not a and not b:
        return 0.0
    # 利用有序 tuple 做归并遍历，O(n) 且无 set 分配开销
    i = j = 0
    inter = 0
    while i < len(a) and j < len(b):
        if a[i] < b[j]:
            i += 1
        elif a[i] > b[j]:
            j += 1
        else:
            inter += 1
            i += 1
            j += 1
    union = len(a) + len(b) - inter
    if union == 0:
        return 0.0
    return inter / union


# =========================================================
# 单素材出现率（本批次 + 历史）
# 衡量某个素材在所有已生成视频中"占了多少席位"
# 返回值：[0, 1]，越高表示该素材越泛滥
# =========================================================

def material_exposure_rate(mat_hash, use_count, history_use_count, total_slots, extra_count=0):
    """
    mat_hash         : 素材 hash
    use_count        : 本批次使用次数 dict {hash: count}
    history_use_count: 历史使用次数 dict {hash: count}（可传空 dict）
    total_slots      : 本批次 + 历史 总"槽位数"（所有视频的段数总和）
    extra_count      : 当前待校验组合内该素材的出现次数（默认 0，校验候选组合时应传入 >=1）
    """
    if total_slots <= 0:
        return 0.0
    cur = use_count.get(mat_hash, 0) + int(extra_count or 0)
    his = history_use_count.get(mat_hash, 0)
    return (cur + his) / total_slots


def build_history_use_count(history_data):
    """
    把历史 JSON 里每条记录的 hash 列表统计成
    {hash: 出现次数} 字典，供后续 exposure_rate 使用。
    """
    counter = {}
    for record in history_data:
        for h in record:
            counter[h] = counter.get(h, 0) + 1
    return counter


# 忽略名单：这些"作者"不计入制作人统计与成片署名
# 中文关键词允许前缀匹配（运营A、公用组 等）；英文关键词要求词边界，避免误伤 opera 等
_IGNORED_AUTHORS_CN = ("运营", "公共", "公用")
_IGNORED_AUTHORS_EN = ("common", "op")
# 兼容旧引用
IGNORED_AUTHORS = set(_IGNORED_AUTHORS_CN) | set(_IGNORED_AUTHORS_EN)


def _normalize_author(a):
    """
    作者名归一化：NFKC（全角→半角，含全角＋、全角空格、全角字母数字）
    + 去除所有内部空白，避免「张 三 / 张三」「ＡＢＣ / ABC」被当成不同人。
    """
    a = unicodedata.normalize("NFKC", a)
    a = re.sub(r"\s+", "", a)
    return a.strip()


def _is_ignored_author(a):
    """判断归一化后的作者名是否属于忽略名单。"""
    al = a.lower()
    if not al:
        return True
    for kw in _IGNORED_AUTHORS_CN:
        if al.startswith(kw):           # 运营 / 运营A / 公用组
            return True
    for kw in _IGNORED_AUTHORS_EN:
        # 完全相等，或关键词后跟非字母数字（op组、common部门），但不误伤 opera
        if al == kw or re.match(rf"^{kw}[^a-z0-9]", al):
            return True
    return False


def get_author(name):
    """
    从文件名解析制作人，返回制作人列表（已归一化、去重、剔除忽略名单），无有效制作人返回 []。

    命名规范：月.日-制作人-分类-编号
        示例：6.13-张三-开头-001.mp4          -> ["张三"]
        多人协作：6.13-张三+李四-口播机制-001  -> ["张三", "李四"]
        公用素材：6.13-公用-机制-001           -> []（忽略名单）

    忽略名单（运营/公共/公用/COMMON/OP，支持前缀与词边界）不计入制作人，不参与绩效统计。
    """
    result = []
    try:
        stem = os.path.splitext(name)[0]
        # 先整体 NFKC，并把全角破折号统一为半角 -，避免分隔失败
        stem = unicodedata.normalize("NFKC", stem)
        stem = re.sub(r"[－—−–]", "-", stem)
        parts = stem.split("-")
        if len(parts) >= 2:
            raw = parts[1].strip()
            for a in raw.split("+"):
                a = _normalize_author(a)
                # 跳过空、纯数字（普通文件序号）、忽略名单
                if not a or a.isdigit():
                    continue
                if _is_ignored_author(a):
                    continue
                if a not in result:
                    result.append(a)
    except Exception:
        pass
    return result  # 空列表表示公用 / 无有效制作人


# =========================================================
# V12.7 智能命名（smart）
# 从素材原名里提取「内容段」，拼成 前缀-内容.mp4
# =========================================================

_NAME_TYPE_WORDS = sorted([
    "口播促销", "口播机制", "口播赠品", "明星背书", "爆款开头",
    "口播", "开头", "赠品", "促销", "种草", "机制",
    "明星", "背书", "达人", "怀旧", "混剪", "展示", "测评", "普通",
], key=len, reverse=True)

_NAME_TAIL_PARTICLE = "啊呀吧呢哈啦哦嘛咯呗"

_NAME_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')

# 名字里带类型时的字头
_NAME_TYPE_HEAD = {
    "opener": "开头", "speech_promo": "口播", "speech_mechanism": "口播",
    "speech_gift": "口播", "seed": "种草", "promo": "促销", "gift": "赠品",
    "mechanism": "机制", "celebrity": "明星", "nostalgia": "怀旧", "normal": "",
}

_NAME_PIECE_MAX = 12   # 单条素材内容取多少字
_NAME_TOTAL_MAX = 32   # 整条成片名里内容段最多多少字


def _clean_name_piece(txt):
    """剥掉内容段尾巴上的：标点 → 序号 → 分类词 → 语气词，循环到不再变化。"""
    txt = re.sub(r"\s+", "", txt or "")
    for _ in range(8):
        before = txt
        txt = re.sub(r"[！？!?。，,、~～…\.]+$", "", txt)
        txt = re.sub(r"\d+$", "", txt)
        for w in _NAME_TYPE_WORDS:
            if txt.endswith(w):
                txt = txt[:-len(w)]
                break
        if txt and txt[-1] in _NAME_TAIL_PARTICLE and len(txt) > 1:
            txt = txt[:-1]
        txt = txt.strip("-_ ")
        if txt == before:
            break
    return txt


def extract_name_content(stem):
    """从素材名取内容段。

    素材命名常见有三种式样（以下均为通用示例，不含真实项目数据）：
      A 式 3 段  示例品牌 12.8-项目A3-开头示例项目A种草
      B 式 4 段  示例品牌 12.8-项目A-7-活动只做一次1
      C 式 5 段  示例品牌 12.9-项目A-7-这一段可省略-1

    规则：只看第 3 段起；从右往左挑第一个洗得干净的段，纯数字段（序号）跳过。
    """
    if not stem:
        return ""
    s = stem.replace("－", "-").replace("—", "-").replace("−", "-")
    parts = s.split("-")
    if len(parts) < 3:
        return ""
    for seg in reversed(parts[2:]):
        if re.fullmatch(r"[\d\s]*", seg):
            continue
        c = _clean_name_piece(seg)
        if len(c) >= 2:
            return c
    return ""


def sanitize_name_stem(name):
    """文件名净化：全角转半角，非法字符换下划线，首尾不留分隔符。"""
    s = unicodedata.normalize("NFKC", name or "")
    s = _NAME_ILLEGAL.sub("_", s)
    s = re.sub(r"[-_ ]{2,}", "-", s)
    return s.strip("-_ .")


def build_smart_out_name(prefix, items, author, date, out_dir,
                         used_names=None, with_type=False):
    """智能命名：{前缀}-{素材内容}.mp4

    前缀为空时退回「日期-作者-素材内容」。
    重名自动补 _2/_3，不覆盖已有文件。
    """
    base = sanitize_name_stem(prefix)
    if not base:
        base = sanitize_name_stem(f"{date}-{author}")

    contents, heads, seen = [], [], set()
    for m in items:
        c = extract_name_content(os.path.splitext(m.get("name", ""))[0])
        if not c:
            continue
        c = c[:_NAME_PIECE_MAX]
        if c in seen:
            continue
        seen.add(c)
        contents.append(c)
        h = _NAME_TYPE_HEAD.get(m.get("type", ""), "")
        if h:
            heads.append(h)

    seg = []
    if with_type and heads:
        seg.append("".join(dict.fromkeys(heads)))
    body = "".join(contents)[:_NAME_TOTAL_MAX]
    if body:
        seg.append(body)

    # 类型字头与内容直接相连（示例：…-口播种草内容段示例）
    tail = "".join(seg)
    if tail:
        stem = sanitize_name_stem(f"{base}-{tail}")
    else:
        stem = sanitize_name_stem(base)
    if not stem:
        stem = sanitize_name_stem(f"{date}-{author}")

    fn = stem + ".mp4"
    if used_names is not None:
        n = 2
        while fn in used_names or os.path.exists(os.path.join(out_dir, fn)):
            fn = f"{stem}_{n}.mp4"
            n += 1
        used_names.add(fn)
    return fn


# =========================================================
# 素材类型识别
# =========================================================

def _category_dir_segments(path, roots):
    """
    返回用于分类匹配的目录段（小写，从浅到深）。

    为避免被「输入根目录的上级路径」误伤（例如根目录恰好位于
    D:/促销活动项目/... 之下），只截取【输入根目录基名 ~ 文件父目录】
    这一段；上级目录一律忽略。

    若 path 不在任何已知 roots 之下（roots 为空或不匹配），
    则退化为「最靠近文件的若干级目录」（默认 4 级）作为安全兜底。
    """
    dir_path = os.path.dirname(os.path.normpath(path))

    best_parent = None  # 命中根目录的「上一级」，需被裁掉
    for d in (roots or []):
        if not d:
            continue
        dn = os.path.normpath(d)
        # 素材来源里可能混着单个视频文件，它不可能作为某个文件所属的根目录
        if not os.path.isdir(dn):
            continue
        # path 是否位于 dn 之下（或等于 dn）
        if dir_path == dn or dir_path.startswith(dn + os.sep):
            parent = os.path.dirname(dn)
            # 取匹配最深（路径最长）的根，结果最精确
            if best_parent is None or len(parent) > len(best_parent):
                best_parent = parent

    if best_parent is not None and dir_path.startswith(best_parent):
        rel = dir_path[len(best_parent):]
        segs = [p.lower() for p in rel.replace("\\", "/").split("/") if p]
    else:
        # 兜底：仅取最靠近文件的 4 级目录，降低祖先误判概率
        all_segs = [p.lower() for p in dir_path.replace("\\", "/").split("/") if p]
        segs = all_segs[-4:]

    return segs


def detect_type(path, roots=None):
    """
    素材类型识别（V12.3 增强版）。

    优先级（从高到低）：
      1. 文件夹类型识别：若素材所在文件夹或祖先文件夹命名包含明确类型关键词
         （如"种草"、"口播"、"促销"等），则该文件夹内所有素材均判定为该类型。
         从最靠近文件的子目录向上回溯，命中即止。
      2. 文件名类型兜底：若目录未命中，则按文件名关键词匹配。
      3. 默认 "normal"：以上均未命中时返回。

    支持「分类文件夹 + 批次子目录」结构：
        种草/6.15-6.19/xxx.mp4  → 识别为 seed
    """

    # =================================================
    # 文件名（用于兜底匹配）
    # =================================================

    filename = os.path.basename(path).lower()

    # =================================================
    # 路径目录段（从浅到深）
    # 仅在「输入根目录及其子目录」范围内回溯，避免被上级路径误伤。
    # =================================================

    if roots is None:
        roots = input_dirs

    dir_segs = _category_dir_segments(path, roots)

    # =================================================
    # 分类映射（顺序敏感：复合词必须在单字词之前）
    # =================================================

    mapping = {

        # ===== 三段口播（必须在"促销"之前）=====
        "口播促销":     "speech_promo",
        "口播机制":     "speech_mechanism",
        "口播赠品":     "speech_gift",

        # ===== 口播（独立，必须在"促销"之前以保证"口播促销"优先匹配）=====
        "口播":         "speech_promo",  # "口播"=口播促销，包含口播话术+促销引导内容

        # ===== 明星（复合词优先）=====
        "明星背书":     "celebrity",
        "明星":         "celebrity",
        "背书":         "celebrity",
        "达人":         "celebrity",
        "KOL":          "celebrity",

        # ===== 主结构 =====
        "开头":         "opener",
        "赠品":         "gift",
        "促销":         "promo",      # 单独的"促销"放在口播之后
        "种草":         "seed",
        "机制":         "mechanism",

        # ===== 其他 =====
        "怀旧":         "nostalgia",
        "普通":         "normal",

        # ===== V12.3 新增文件夹类型关键词（与上方有交集，作为文件夹场景的兜底补充）=====
        "混剪":         "normal",
        "展示":         "normal",
        "测评":         "normal",
    }

    # =================================================
    # 优先级 1：文件夹类型识别（从最靠近文件的子目录向上回溯）
    # 若某个目录段直接等于映射中的某个 key（精确匹配），则该文件夹
    # 内所有素材无条件判定为该 key 对应的类型。
    # 其次才做 contains 匹配作为兜底。
    # =================================================

    for seg in reversed(dir_segs):
        seg_lower = seg.lower()

        # 精确匹配：目录名完全等于映射 key
        for k, v in mapping.items():
            if seg_lower == k.lower():
                return v

    # 宽松匹配：目录名包含映射 key
    for seg in reversed(dir_segs):
        seg_lower = seg.lower()
        for k, v in mapping.items():
            if k.lower() in seg_lower:
                return v

    # =================================================
    # 优先级 2：文件名分类兜底
    # =================================================

    for k, v in mapping.items():

        if k.lower() in filename:

            return v

    # =================================================
    # 优先级 3：默认类型
    # =================================================

    return "normal"

# =========================================================
# 概率权重
# =========================================================

def get_weight(t):

    weights = {

        "opener": 6,

        "gift": 5,

        "promo": 7,

        # ===== 三段口播 =====

        "speech_promo": 8,

        "speech_mechanism": 8,

        "speech_gift": 8,

        # ===== 后半段 =====

        "nostalgia": 4,

        "mechanism": 5,

        "seed": 6,

        "celebrity": 6,

        "normal": 3
    }

    return weights.get(t, 1)


# =========================================================
# 文件名关键词附加权重
# 用于在同类型素材之间区分优先级，关键词在文件名或父文件夹名中
# 均可识别，大小写不敏感。
#
# 规则：
#   优先类  (+6)：优先、必选、主推、精选、best、top、featured
#   新素材类(+4)：新、new、最新、新版、v2、v3...（v+数字）
#   普通     (+0)：无关键词，不加也不减
#   旧/备用 (-2)：旧、备用、废弃、old、bak、backup、backup
#
# 最终 weight = get_weight(type) + get_name_bonus(name)
# =========================================================

def get_name_bonus(name):
    """
    从文件名（含父文件夹名）识别优先级关键词，返回权重加成。
    传入完整路径，同时识别文件名和父文件夹名。
    """

    # 只取文件名（不含扩展名）+ 直接父文件夹名，避免路径深层目录误匹配
    basename = os.path.splitext(os.path.basename(name))[0].lower()
    folder   = os.path.basename(os.path.dirname(name)).lower()
    text     = basename + " " + folder

    # =====================================================
    # 优先级最高：强制优先类 (+6)
    # 用词边界匹配英文关键词，避免误匹配路径中的无关单词
    # =====================================================

    cn_priority = ["优先", "必选", "主推", "精选"]
    en_priority = [r"\bbest\b", r"\bfeatured\b", r"\btop\b"]

    for kw in cn_priority:
        if kw in text:
            return 6

    for pattern in en_priority:
        if re.search(pattern, text):
            return 6

    # =====================================================
    # 新素材类 (+4)
    # 中文"新"要求独立出现（前后非汉字），避免"创新""新鲜"误触
    # =====================================================

    if re.search(r"(?<![^\W\d_\u4e00-\u9fff])新(?![^\W\d_\u4e00-\u9fff])", text):
        return 4
    for kw in ["最新", "新版"]:
        if kw in text:
            return 4
    if re.search(r"\bnew\b", text):
        return 4
    # v + 纯数字（如 v2、v3）视为新版本
    if re.search(r"\bv\d+\b", text):
        return 4

    # =====================================================
    # 旧/备用类 (-2)
    # =====================================================

    cn_old = ["旧", "备用", "废弃", "暂停"]
    en_old = [r"\bold\b", r"\bbak\b", r"\bbackup\b"]

    for kw in cn_old:
        if kw in text:
            return -2

    for pattern in en_old:
        if re.search(pattern, text):
            return -2

    return 0


# =========================================================
# 文件时间权重加成
# 相对素材库最新文件的新旧程度分级加成
# 30天内 +4 / 90天内 +2 / 180天内 +1 / 180天以上 +0
# =========================================================

def get_time_bonus(path, newest_mtime):
    """
    newest_mtime : 当前素材库中 mtime 最大值（秒），
                   由调用方一次性计算传入，避免重复 stat
    """
    try:
        mtime = os.path.getmtime(path)
        age_days = (newest_mtime - mtime) / 86400

        if age_days <= 30:
            return 4
        elif age_days <= 90:
            return 2
        elif age_days <= 180:
            return 1
        else:
            return 0
    except Exception:
        return 0


# =========================================================
# 本周新素材权重加成（建设期：优先消耗本周投产素材）
# 命中本自然周（ISO 周一~周日）才加成：
#   1) 优先解析命名中的「月.日」（如 6.13-张三-开头-001）→ +5
#   2) 命名无日期时，回退到文件 mtime 是否落在本周   → +3
# 与 get_time_bonus（30 天广义新素材）叠加，互为补充
# =========================================================

_WEEK_DATE_RE = re.compile(r"^\s*(\d{1,2})\.(\d{1,2})(?!\d)")


def get_week_bonus(path):
    """
    返回本周新素材加成：命名日期命中本周 +5；否则 mtime 命中本周 +3；都未命中 0。
    """
    today = date.today()
    cur_iso = today.isocalendar()[:2]  # (ISO 年, ISO 周)

    name = os.path.splitext(os.path.basename(path))[0]
    m = _WEEK_DATE_RE.match(name)
    if m:
        mm, dd = int(m.group(1)), int(m.group(2))
        # 文件名无年份，取「不晚于今天」的最近一个合理日期（处理跨年）
        for y in (today.year, today.year - 1):
            try:
                cand = date(y, mm, dd)
            except ValueError:
                continue
            if cand <= today:
                return 5 if cand.isocalendar()[:2] == cur_iso else 0
        # 命名日期非法 → 落到 mtime 判断

    try:
        mt = datetime.fromtimestamp(os.path.getmtime(path)).date()
        if mt.isocalendar()[:2] == cur_iso:
            return 3
    except Exception:
        pass
    return 0


def weighted_pick(pool):

    if not pool:
        return None

    # 前缀和数组：O(n) 构建，O(log n) 二分查找
    weights = [max(m.get("weight", 1), 0) for m in pool]
    total = sum(weights)

    # =================================================
    # 防止 total = 0
    # =================================================

    if total <= 0:
        return random.choice(pool)

    # 构建前缀和
    prefix = [0] * len(weights)
    acc = 0
    for i, w in enumerate(weights):
        acc += w
        prefix[i] = acc

    r = random.uniform(0, total)

    # 二分查找：找到第一个 prefix[i] >= r 的位置
    idx = bisect.bisect_left(prefix, r)

    return pool[idx]

# =========================================================
# 预估
# =========================================================

def _unique_mats(mats):
    """按内容 hash 去重素材列表（无 hash 时退回路径去重），用于容量与复用统计。"""
    seen = set()
    out = []
    for m in (mats or []):
        k = m.get("hash") or os.path.normcase(os.path.normpath(str(m.get("path") or "")))
        if k not in seen:
            seen.add(k)
            out.append(m)
    return out


def estimate_capacity(mats, cfg, dynamic_max_use=None):
    """
    预估可生成条数（按去重后的唯一素材计算）：
    - formula 模式：受最弱必需分类 (have * max_use // count) 与曝光下限约束；自定义公式为空返回 0
    - seg 模式：受 (n_mats * max_use // seg) 约束；n_mats < 3 时单素材曝光率必 > 35% 返回 0；
                勾选 opener_only 时再按 (opener_have * max_use) 封顶
    - time 模式：过滤 0 < dur <= max 后，总可用时长 = sum(dur) * max_use，除以 min_dur；
                勾选 opener_only 时再按 (opener_have * max_use) 封顶
    """
    effective_max_use = dynamic_max_use if dynamic_max_use is not None else MAX_USE

    uniq = _unique_mats(mats)
    if not uniq:
        return 0

    MATERIAL_EXPOSURE_LIMIT = 0.35
    n_mats = len(uniq)
    opener_have = sum(1 for m in uniq if m.get("type") == "opener")
    opener_only = bool(cfg.get("opener_only", False))

    if cfg.get("mode") == "formula":
        formula = _active_formula(cfg)
        if not formula:
            return 0

        avg_seg = len(formula)
        type_count = {}
        for m in uniq:
            t = m.get("type", "normal")
            type_count[t] = type_count.get(t, 0) + 1

        need = {}
        for t in formula:
            need[t] = need.get(t, 0) + 1

        caps = []
        for t, count in need.items():
            have = type_count.get(t, 0)
            caps.append((have * effective_max_use) // count)

        if not caps:
            return 0

        formula_cap = min(caps)

        for t, count in need.items():
            have = type_count.get(t, 0)
            if have == 0 or (count / have) > (MATERIAL_EXPOSURE_LIMIT * avg_seg):
                return 0

        return formula_cap

    if cfg.get("mode") == "seg":
        seg = int(cfg.get("seg") or 0)
        if seg <= 0:
            return 0
        # 均匀使用下每个素材至少占 1/n_mats 的槽位，若 1/n_mats > 0.35 (即 n_mats < 3) 则曝光必超限
        if n_mats < 3:
            return 0
        cap = (n_mats * effective_max_use) // seg
        if opener_only:
            cap = min(cap, opener_have * effective_max_use)
        return max(0, cap)

    # time 模式
    lo = float(cfg.get("min") or 0)
    hi = float(cfg.get("max") or 0)
    if lo <= 0:
        return 0
    if hi > 0 and hi < lo:
        lo, hi = hi, lo
    usable = [m for m in uniq if m.get("dur", 0) > 0 and (hi <= 0 or m["dur"] <= hi)]
    if not usable:
        return 0
    total_usable_dur = sum(m["dur"] for m in usable) * effective_max_use
    cap = int(total_usable_dur // lo)
    if opener_only:
        usable_openers = sum(1 for m in usable if m.get("type") == "opener")
        cap = min(cap, usable_openers * effective_max_use)
    return max(0, cap)

# =========================================================
# 历史记录（JSONL 格式，一行一条，追加写入）
# 兼容旧版 JSON 数组格式，自动迁移
# =========================================================

HISTORY_MAX_LINES = 50000  # 最多保留条数

def save_history(ids, *, project="", stitch="", fmt="", segs=0, seg_types="",
                 authors=None, author_stats=None, profile_id="", dirs=None):
    """追加单条记录（JSONL），超过上限时截断旧记录。
    格式：{"ts":..., "project":..., "stitch":..., "fmt":..., "segs":..., "seg_types":...,
          "authors":[...], "author_stats":{作者:{分类:次数}}, "ids":[...], "profile_id":...}
    authors/author_stats 用于制作人贡献统计、月度排行、爆款归因、绩效考核。
    profile_id 是项目档案 id（套用档案生成时记下，供「去重按项目分开」筛选）。
    dirs 是这次用的素材目录（供生成前检查把以前用过的目录也算作本项目历史目录）。
    """
    record = {
        "ts":           datetime.now().strftime("%Y-%m-%d %H:%M"),
        "project":      project,
        "stitch":       stitch,
        "fmt":          fmt,
        "segs":         segs,
        "seg_types":    seg_types,
        "authors":      authors or [],
        "author_stats": author_stats or {},
        "ids":          list(ids),
    }
    if profile_id:
        record["profile_id"] = profile_id
    if dirs:
        clean_dirs = []
        for d in dirs:
            ds = str(d or "").strip()
            if ds and ds not in clean_dirs:
                clean_dirs.append(ds)
        if clean_dirs:
            record["dirs"] = clean_dirs
    new_line = json.dumps(record, ensure_ascii=False)
    with _HISTORY_LOCK:
        # 检查行数，超限时原子截断，避免并发写损坏历史文件
        if os.path.exists(history_file):
            try:
                with open(history_file, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                rewrote = False
                if lines and lines[0].strip().startswith("[["):
                    old_data = json.loads("".join(lines))
                    lines = [
                        json.dumps(row, ensure_ascii=False) + "\n"
                        for row in old_data
                    ]
                    rewrote = True
                if len(lines) >= HISTORY_MAX_LINES:
                    lines = lines[-(HISTORY_MAX_LINES // 2):]
                    rewrote = True
                    log_info(f"[历史] 历史记录达到上限 {HISTORY_MAX_LINES}，已保留最新 {len(lines)} 条")
                if rewrote:
                    tmp = f"{history_file}.{os.getpid()}.{threading.get_ident()}.tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.writelines(lines)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp, history_file)
            except Exception:
                pass
        with open(history_file, "a", encoding="utf-8") as f:
            f.write(new_line + "\n")


def build_history_data_raw():
    """供 run() 使用，返回原始列表 list of list（仅 ids 部分，兼容旧格式）"""
    if not os.path.exists(history_file):
        return []
    try:
        result = []
        with open(history_file, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content:
            return []
        # 旧版格式是 [[...],[...]] 整体 JSON 数组，JSONL 每行是 ["hash",...] 不能混淆
        if content.startswith("[["):
            return json.loads(content)
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            # 新格式 dict → 取 ids；旧 JSONL list → 直接用
            result.append(obj["ids"] if isinstance(obj, dict) else obj)
        return result
    except Exception:
        return []


def build_history_records():
    """供历史面板使用，返回完整记录列表（dict），含元数据"""
    if not os.path.exists(history_file):
        return []
    try:
        result = []
        with open(history_file, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content:
            return []
        if content.startswith("[["):
            # 极旧格式：仅 ids，无元数据
            for ids in json.loads(content):
                result.append({"ts": "", "project": "", "stitch": "", "fmt": "",
                               "segs": len(ids), "seg_types": "", "ids": ids})
            return result
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                result.append(obj)
            else:
                # 旧 JSONL 格式：plain list of hashes
                result.append({"ts": "", "project": "", "stitch": "", "fmt": "",
                               "segs": len(obj), "seg_types": "", "ids": obj})
        return result
    except Exception:
        return []

# =========================================================
# 公式化模式
# =========================================================

FORMULA_A = [

    "opener",

    "gift",

    "promo",

    "speech_promo",

    "speech_mechanism",

    "speech_gift",

    "seed",

    "mechanism"
]

FORMULA_B = [

    "opener",

    "gift",

    "promo",

    "speech_promo",

    "speech_mechanism",

    "speech_gift",

    "seed",

    "celebrity",

    "mechanism"
]

# =========================================================
# 自定义公式
# =========================================================

FORMULA_CUSTOM = []

# 时长模式段数范围
TIME_SEG_RANGE = (3, 6)

# =========================================================
# 可选结构类型
# =========================================================

FORMULA_TYPES = {

    "开头": "opener",

    "赠品": "gift",

    "促销": "promo",

    "口播促销": "speech_promo",

    "口播机制": "speech_mechanism",

    "口播赠品": "speech_gift",

    "种草": "seed",

    "机制": "mechanism",

    "怀旧": "nostalgia",

    "明星背书": "celebrity",

    "普通": "normal"
}

# =========================================================
# 类型中英文映射（全局统一，避免多处重复定义）
# =========================================================
_TYPE_CN = {
    "opener":           "开头",
    "gift":             "赠品",
    "promo":            "促销",
    "speech_promo":     "口播促销",
    "speech_mechanism": "口播机制",
    "speech_gift":      "口播赠品",
    "seed":             "种草",
    "mechanism":        "机制",
    "nostalgia":        "怀旧",
    "celebrity":        "明星背书",
    "normal":           "普通",
}

# 反向映射：英文 → 中文（基于 FORMULA_TYPES，只算一次）
_TYPE_CN_REV = {v: k for k, v in FORMULA_TYPES.items()}
# 补充 normal（FORMULA_TYPES 中没有）
_TYPE_CN_REV["normal"] = "普通"

def build_formula_combo(mats, formula, use_count=None, max_use=None):

    combo = []
    used = set()

    for t in formula:
        if use_count is not None and max_use is not None:
            pool = [
                m for m in mats
                if m["type"] == t
                and m["path"] not in used
                and use_count.get(m["hash"], 0) < max_use
            ]
        else:
            pool = [
                m for m in mats
                if m["type"] == t
                and m["path"] not in used
            ]

        if not pool:
            return []

        pick = weighted_pick(pool) or random.choice(pool)
        combo.append(pick)
        used.add(pick["path"])

    return combo

# =========================================================
# 素材库阶段自适应（建设期 / 中期 / 稳定期）
# 同时校验公式涉及分类的「平均每类唯一素材数 C」与「短板分类最小值 min_c」，
# 避免某一类素材极多掩盖另一类仅有寥寥数条的严重短板。
# =========================================================

def library_stage(mats, formula):
    """
    返回当前素材库阶段的自适应参数：
      sim_limit    组合相似度阈值（越小越严，> 阈值即判重复）
      hist_window  与最近 N 条历史比对相似度；0 表示关闭
      max_use_cap  单素材本批次复用次数封顶
      stage        阶段名（用于展示/日志）
    """
    if formula:
        uniq = _unique_mats(mats)
        cats = set(formula)
        type_count = {}
        for m in uniq:
            t = m.get("type", "normal")
            if t in cats:
                type_count[t] = type_count.get(t, 0) + 1
        counts = [type_count.get(t, 0) for t in cats]
        c = sum(counts) / max(len(cats), 1)
        min_c = min(counts) if counts else 0
    else:
        return {
            "sim_limit": SIM_LIMIT,
            "hist_window": 0,
            "max_use_cap": 999,
            "stage": "—",
        }

    # 短板保护：均值达标但最弱类严重偏少时降档处理
    if c < 50 or min_c < 10:
        return {"sim_limit": 0.55, "hist_window": 150, "max_use_cap": 3, "stage": "建设期"}
    elif c <= 100 or min_c < 30:
        return {"sim_limit": 0.60, "hist_window": 400, "max_use_cap": 4, "stage": "中期"}
    else:
        return {"sim_limit": 0.65, "hist_window": 0, "max_use_cap": 6, "stage": "稳定期"}


def _active_formula(cfg):
    """根据 cfg 解析当前生效的公式；非公式模式返回 None。"""
    if cfg.get("mode") != "formula":
        return None
    ft = cfg.get("formula_type")
    if ft == "B":
        return FORMULA_B
    if ft == "CUSTOM":
        return FORMULA_CUSTOM
    return FORMULA_A

# =========================================================
# 动态复用限制（仅按本批次需求与有效唯一素材数计算，不再混入历史总量导致永久“危险”）
# =========================================================

def calculate_dynamic_max_use(
    target_count,
    avg_segments,
    all_materials,
    history_data=None,
    formula=None
):
    uniq = _unique_mats(all_materials)
    if formula:
        cats = set(formula)
        eff_mats = [m for m in uniq if m.get("type", "normal") in cats]
        effective_count = len(eff_mats)
    else:
        effective_count = len(uniq)

    if effective_count == 0:
        return 3

    seg_f = float(avg_segments or 0)
    if seg_f <= 0:
        seg_f = 5.0

    # 本批次每素材理论均摊使用次数 + 1 余量
    new_task_demand = max(1.0, float(target_count or 1)) * seg_f
    dynamic_limit = math.ceil(new_task_demand / effective_count) + 1
    base = max(3, dynamic_limit)

    cap = library_stage(uniq, formula)["max_use_cap"]
    capped = min(base, cap)

    feasibility_floor = 3
    if formula:
        need = {}
        for t in formula:
            need[t] = need.get(t, 0) + 1
        type_count = {}
        for m in uniq:
            tt = m.get("type", "normal")
            if tt in need:
                type_count[tt] = type_count.get(tt, 0) + 1
        floors = []
        for t, cnt in need.items():
            have = type_count.get(t, 0)
            if have > 0:
                floors.append(math.ceil(target_count * cnt / have))
        if floors:
            feasibility_floor = max(floors)

    return max(3, capped, feasibility_floor)

# =========================================================
# 健康值
# =========================================================

def get_health_text(max_use):

    if max_use <= 3:

        return (
            "优秀",
            "素材库状态极佳，原创度高"
        )

    elif max_use <= 6:

        return (
            "一般",
            "素材复用率开始升高，建议补充素材"
        )

    else:

        return (
            "危险",
            "素材库严重透支，重复风险较高"
        )

# =========================================================
# 核心组合逻辑
# =========================================================

def build_combos(mats, cfg, max_use, history_data=None):
    """
    history_data: 原始历史记录列表（list of list），用于计算
                  单素材历史曝光率。若不传则退化为原有行为。

    新增约束：MATERIAL_EXPOSURE_LIMIT
        某个素材在（历史 + 本批次）全部槽位中出现的比例
        不得超过该阈值，防止个别素材霸占大量成片。
        推荐值 0.35（即最多出现在 35% 的总槽位里）。
    """

    # 单素材在所有槽位中最大曝光比例（含历史）
    MATERIAL_EXPOSURE_LIMIT = 0.35

    combos = []

    used = set()

    # 本批次各素材使用次数（按 hash）
    use_count = {}

    # -------------------------------------------------------
    # 历史数据（由调用方传入，避免重复读盘）
    # 精确去重集合直接由 history_data 构建
    # -------------------------------------------------------

    history_data = history_data or []

    history = set(tuple(sorted(r)) for r in history_data)

    history_use_count = build_history_use_count(history_data)

    history_total_slots = sum(len(r) for r in history_data)

    # -------------------------------------------------------
    # 素材库阶段自适应：相似度阈值 + 历史相似度窗口
    # -------------------------------------------------------

    _stage = library_stage(mats, _active_formula(cfg))
    sim_limit = _stage["sim_limit"]
    hist_window = _stage["hist_window"]

    # 仅在建设期/中期启用：与最近 N 条历史比对相似度，建立倒排索引避免 O(n^2) 全表扫
    recent_history = (
        [tuple(sorted(r)) for r in history_data[-hist_window:]]
        if hist_window > 0 else []
    )
    _hist_inv = {}
    for _hi, _hr in enumerate(recent_history):
        for _hh in set(_hr):
            _hist_inv.setdefault(_hh, []).append(_hi)
    _combo_inv = {}

    log_info(
        f"[阶段] {_stage['stage']}  相似度阈值={sim_limit}  "
        f"历史相似窗口={hist_window}  复用上限={max_use}"
    )

    attempts = 0

    # =================================================
    # 连续失败熔断
    # =================================================

    fail_streak = 0

    # =================================================
    # 降低无意义空转
    # =================================================

    MAX_ATTEMPTS_DYNAMIC = max(cfg["count"] * 400, 2000)

    stats = {

        "duplicate": 0,

        "history": 0,

        "similar": 0,

        "hist_similar": 0,

        "overuse": 0,

        "exposure": 0,

        "invalid": 0,

        # 时长模式：凑不进 min~max 区间被丢弃的次数（V12.6 修复新增）
        "duration": 0,

        # V13.2：勾了「只用开头素材打头」但拿不到可用开头素材的次数
        "opener": 0
    }

    # V13.2：勾了「仅限开头素材在开头」，但素材库里压根没有「开头」类型素材
    # → 直接返回空结果，不用空转几千次
    if (
        cfg.get("opener_only", False)
        and cfg.get("mode", "time") in ("seg", "time")
        and not any(m["type"] == "opener" for m in mats)
    ):
        stats["opener"] += 1
        log_info(
            "[提示] 已勾选「仅用开头素材打头」，但素材里没有识别到「开头」类型素材，本次不生成"
        )
        return combos, stats

    while (
        len(combos) < cfg["count"]
        and attempts < MAX_ATTEMPTS_DYNAMIC
    ):

        # =================================================
        # 熔断：组合空间耗尽
        # =================================================

        if fail_streak > 3000:

            log_info(
                "组合空间疑似耗尽，提前终止生成"
            )

            break

        attempts += 1

        combo = []

        # =================================================
        # formula 模式
        # =================================================

        if cfg["mode"] == "formula":

            formula = _active_formula(cfg)
            if not formula:
                stats["invalid"] += 1
                break

            combo = build_formula_combo(
                mats,
                formula,
                use_count=use_count,
                max_use=max_use,
            )

            if len(combo) != len(formula):

                stats["invalid"] += 1

                fail_streak += 1

                continue

        # =================================================
        # 普通模式
        # =================================================

        else:

            # =================================================
            # 时长模式：按目标时长正向累积，上限先卡死
            # =================================================
            # 旧逻辑是「先按 TIME_SEG_RANGE 随机拼 3~6 段打底，
            # 不够再用 while 补」：
            #   段数跟 min/max 完全无关；
            #   补段又是「加完再看超没超」，超了只 break、不撤销。
            # 于是 min/max 只决定要不要补，不决定要不要砍——
            # 界面上填 40~50 秒，实际能出 2 分钟。
            # 现在改成从空组合开始，只往「加进去还不超上限」的素材里挑，
            # 最后总时长不在区间内就整条丢弃：宁可少出一条，不出超长片。

            if cfg["mode"] == "time":

                lo = int(cfg["min"])
                hi = int(cfg["max"])

                if hi < lo:
                    lo, hi = hi, lo

                # 目标在区间内随机取，避免每条都刚好卡在最小值上
                target = random.uniform(lo, hi)

                # 单条素材就超过上限的直接排除（永远塞不进去）
                pool = [
                    m for m in mats
                    if m.get("dur", 0) > 0 and m["dur"] <= hi
                ]

                random.shuffle(pool)

                total = 0.0

                # 段数只做异常兜底（正常素材不会碰到）：碎片素材凑时长
                # 段数会自然变多，那是数学结果，不该被人为砍断
                MAX_TIME_SEGS = 60

                # V13.2：本条的「开头素材」是否缺席（勾了 opener_only 才会用到）
                opener_fail = False

                while pool and len(combo) < MAX_TIME_SEGS:

                    fit = [
                        m for m in pool
                        if total + m["dur"] <= hi
                    ]

                    if not fit:
                        break

                    # 开场段优先 opener（只在第一段生效，不影响时长合规）
                    if not combo:
                        openers = [m for m in fit if m["type"] == "opener"]
                        if cfg.get("opener_only", False):
                            # 仅限开头素材打头：第一段不是开头就作废这一条
                            if not openers:
                                opener_fail = True
                                break
                            fit = openers
                        elif openers and random.random() < 0.45:
                            fit = openers

                    # V12.3 类型限制模式：同一条中每种素材类型最多出现一次
                    if cfg.get("type_limit", False):
                        used_types = {m["type"] for m in combo}
                        typed = [m for m in fit if m["type"] not in used_types]
                        if typed:
                            fit = typed

                    pick = weighted_pick(fit)

                    if not pick:
                        break

                    combo.append(pick)

                    total += pick["dur"]

                    pool.remove(pick)

                    if total >= target:
                        break

                # 勾了 opener_only 却挑不到开头素材（比如剩下的开头素材时长放不下）
                if opener_fail:

                    stats["opener"] += 1

                    fail_streak += 1

                    continue

                # 凑不进区间就不要这条
                if not (lo <= total <= hi):

                    stats["duration"] += 1

                    fail_streak += 1

                    continue

            # =================================================
            # 段数模式
            # =================================================

            else:

                target_seg = cfg["seg"]

                pool = mats[:]

                random.shuffle(pool)

                # V12.7：首段优先用「还能用」的开头素材
                # 还能用 = 本批次使用次数还没到 max_use
                # 都用完了自然退回后面的随机补段，不会拖垮产能
                #
                # V13.2：勾了「仅限开头素材在开头」后不再退回随机：
                # 没有可用开头素材就整条作废，素材耗尽时直接停手
                #
                # V13.6：未勾选时和时长模式保持同一口径——只有 45% 概率优先
                # 挑开头素材，其余情况按常规权重从全部素材里随机挑首段；
                # 不再无条件全部以开头素材打头，也不再沿用勾选时的剩余次数权重。
                if target_seg >= 1:
                    _opener_pool = [
                        m for m in mats
                        if m["type"] == "opener"
                        and use_count.get(m["hash"], 0) < max_use
                    ]
                    _first = None
                    if cfg.get("opener_only", False):
                        if _opener_pool:
                            # 强制开头：按剩余可用次数加权，让开头素材消耗更均匀
                            _weights = [
                                max(1, max_use - use_count.get(m["hash"], 0))
                                for m in _opener_pool
                            ]
                            _first = random.choices(_opener_pool, weights=_weights)[0]
                        else:
                            # 开头素材已经全部用满复用上限，后面的尝试也不会有结果
                            stats["opener"] += 1
                            log_info(
                                "[提示] 已勾选「仅用开头素材打头」，可用的「开头」素材已经用满复用上限，提前结束生成"
                            )
                            break
                    elif _opener_pool and random.random() < 0.45:
                        # 未勾选：优先挑开头素材，但使用常规权重，且不是必选
                        _first = weighted_pick(_opener_pool)

                    if _first is not None:
                        combo.append(_first)
                        if _first in pool:
                            pool.remove(_first)

                while len(combo) < target_seg:

                    remain = [

                        m for m in pool
                        if m not in combo
                    ]

                    # V12.3 类型限制模式：同一条中每种素材类型最多出现一次
                    if remain and cfg.get("type_limit", False):
                        used_types = {m["type"] for m in combo}
                        remain = [m for m in remain if m["type"] not in used_types]

                    if not remain:
                        break

                    pick = weighted_pick(remain)

                    if not pick:
                        break

                    combo.append(pick)

                # =================================================
                # promo 倾向
                # 注意 len(combo) >= 2：只有 1 段时 combo[-1] 就是首段，
                # 不能被 promo 顶掉（V12.7 修复）
                # =================================================

                if len(combo) >= 2 and random.random() < 0.5:

                    used_types_no_last = {m["type"] for m in combo[:-1]}
                    promos = [
                        m for m in mats
                        if m["type"] == "promo"
                        and m not in combo
                        and use_count.get(m["hash"], 0) < max_use
                        and (not cfg.get("type_limit", False) or "promo" not in used_types_no_last)
                    ]

                    if promos:
                        combo[-1] = weighted_pick(promos)

        # =================================================
        # 核心段数完整性校验
        # =================================================
        # 空组合一律丢弃
        if len(combo) < 1:
            stats["invalid"] += 1
            fail_streak += 1
            continue

        # V13.2：勾了「仅限开头素材在开头」，首段必须是「开头」类型（兜底校验）
        if (
            cfg.get("opener_only", False)
            and cfg.get("mode") in ("seg", "time")
            and combo[0].get("type") != "opener"
        ):
            stats["opener"] += 1
            fail_streak += 1
            continue

        # 段数模式：必须凑满目标段数，否则丢弃，防止生成劣质短视频
        # （公式模式长度已在上方按公式校验；时长模式以总时长为准，不限段数）
        if cfg["mode"] == "seg":
            target_segs = cfg.get("seg", 3)
            if len(combo) < target_segs:
                stats["invalid"] += 1
                fail_streak += 1
                continue

        # =================================================
        # 禁止连续重复
        # =================================================

        bad = False

        for i in range(1, len(combo)):

            if combo[i]["path"] == combo[i - 1]["path"]:

                bad = True
                break

        if bad:

            stats["duplicate"] += 1

            fail_streak += 1

            continue

        # =================================================
        # 组合 hash
        # =================================================

        ids = tuple(sorted(
            m["hash"]
            for m in combo
        ))

        # =================================================
        # 本轮重复
        # =================================================

        if ids in used:

            stats["duplicate"] += 1

            fail_streak += 1

            continue

        # =================================================
        # 历史重复
        # =================================================

        if ids in history:

            stats["history"] += 1

            fail_streak += 1

            continue

        # =================================================
        # 历史相似度限制（倒排索引仅比对有交集的候选）
        # =================================================

        if recent_history:
            _cand_hi = set()
            for _hh in ids:
                _cand_hi.update(_hist_inv.get(_hh, ()))
            if any(similarity(ids, recent_history[_hi]) > sim_limit for _hi in _cand_hi):
                stats["hist_similar"] += 1
                fail_streak += 1
                continue

        # =================================================
        # 组合级相似度限制（本批次，倒排索引加速）
        # =================================================

        if combos:
            _cand_ci = set()
            for _hh in ids:
                _cand_ci.update(_combo_inv.get(_hh, ()))
            if any(similarity(ids, combos[_ci]["ids"]) > sim_limit for _ci in _cand_ci):
                stats["similar"] += 1
                fail_streak += 1
                continue

        # =================================================
        # 单素材使用次数上限（本批次，含同组合内重复次数）
        # =================================================

        combo_hash_cnt = {}
        for m in combo:
            mh = m["hash"]
            combo_hash_cnt[mh] = combo_hash_cnt.get(mh, 0) + 1

        over = False
        for mh, add_cnt in combo_hash_cnt.items():
            if use_count.get(mh, 0) + add_cnt > max_use:
                over = True
                break

        if over:
            stats["overuse"] += 1
            fail_streak += 1
            continue

        # =================================================
        # 单素材曝光率限制（修正：分子计入本条 +1 与同组重复次数；
        # 同时校验「历史+本批」与「本批次」曝光率，槽位数 >= 3 时生效）
        # =================================================

        current_slots = sum(len(c["list"]) for c in combos) + len(combo)
        total_slots = history_total_slots + current_slots

        exposure_bad = False
        for mh, add_cnt in combo_hash_cnt.items():
            if total_slots >= 3:
                rate = material_exposure_rate(
                    mh, use_count, history_use_count, total_slots, extra_count=add_cnt
                )
                if rate > MATERIAL_EXPOSURE_LIMIT:
                    exposure_bad = True
                    break
            if current_slots >= 3 and len(combos) >= 1:
                batch_rate = (use_count.get(mh, 0) + add_cnt) / current_slots
                if batch_rate > MATERIAL_EXPOSURE_LIMIT:
                    exposure_bad = True
                    break

        if exposure_bad:
            stats["exposure"] += 1
            fail_streak += 1
            continue

        # =================================================
        # 记录使用次数与倒排索引
        # =================================================

        for mh, add_cnt in combo_hash_cnt.items():
            use_count[mh] = use_count.get(mh, 0) + add_cnt

        _new_ci = len(combos)
        combos.append({
            "list": combo,
            "ids": ids
        })
        for _hh in set(ids):
            _combo_inv.setdefault(_hh, []).append(_new_ci)

        used.add(ids)

        fail_streak = 0

    return combos, stats

# =========================================================
# 拼接
# =========================================================

def process_video(paths, out, mode, res, fps,
                  enable_speed=False,
                  enable_crop=False,
                  enable_bgm=False,
                  stop_event=None):
    global GPU_MODE

    # 创建临时文件列表
    txt = os.path.join(TEMP_DIR, f"tmp_{uuid.uuid4().hex}.txt")
    with open(txt, "w", encoding="utf-8") as f:
        for p in paths:
            # 处理路径中的特殊字符
            safe = p.replace("\\", "/").replace("'", r"'\''")
            f.write(f"file '{safe}'\n")

    encoder = GPU_MODE  # 启动时已检测，直接复用，避免每条视频重复枚举
    w, h = res.split("x")
    W, H = int(w), int(h)

    # =========================
    # FAST（不转码拼接）
    # 开启任意去重功能时强制转为 safe 模式
    # =========================
    if mode == "fast" and not (enable_speed or enable_crop or enable_bgm):
        cmd = [
            resource_path("ffmpeg.exe"),
            "-y", "-f", "concat", "-safe", "0",
            "-i", txt, "-c", "copy", out
        ]

    # =========================
    # SAFE / SMART（深度合成）
    # =========================
    else:
        inputs = []
        filter_parts = []
        concat_inputs = ""

        for i, p in enumerate(paths):
            inputs += ["-i", p]

            # --------------------------------------------------
            # 随机变速（每片段独立）
            # 候选倍率：轻微，人耳几乎无感
            # --------------------------------------------------
            if enable_speed:
                speed = random.choice([0.97, 0.98, 1.0, 1.02, 1.03, 1.05])
                pts   = round(1.0 / speed, 6)
                # setpts 控制视频速度，atempo 控制音频速度（范围 0.5~2.0）
                v_speed = f"setpts={pts}*PTS,"
                a_speed = f"atempo={speed},"
            else:
                v_speed = ""
                a_speed = ""

            # --------------------------------------------------
            # 随机裁切+偏移（每片段独立）
            # 先缩放到目标尺寸 * 放大系数，再随机偏移裁回目标尺寸
            # --------------------------------------------------
            if enable_crop:
                scale_factor = round(random.uniform(1.03, 1.08), 3)
                sw = int(W * scale_factor)
                sh = int(H * scale_factor)
                # H.264 要求宽高均为偶数，向上对齐
                sw = sw + (sw % 2)
                sh = sh + (sh % 2)
                # 随机偏移量：放大后多出来的像素范围内随机
                max_dx = sw - W
                max_dy = sh - H
                dx = random.randint(0, max_dx)
                dy = random.randint(0, max_dy)
                # 确保裁切区域为偶数（H.264 要求）
                dx = dx - (dx % 2)
                dy = dy - (dy % 2)
                crop_filter = (
                    f"scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                    f"crop={W}:{H}:{dx}:{dy},"
                )
            else:
                crop_filter = (
                    f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                    f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,"
                )

            # 视频滤镜组合
            v_filter = (
                f"[{i}:v]{v_speed}{crop_filter}"
                f"setsar=1,fps=fps={fps}:round=near,format=yuv420p[v{i}]"
            )
            filter_parts.append(v_filter)

            # 音频滤镜
            if has_audio(p):
                a_filter = (
                    f"[{i}:a]{a_speed}"
                    f"aresample=44100,aformat=sample_rates=44100:channel_layouts=stereo[a{i}]"
                )
            else:
                dur = get_duration(p)
                if enable_speed and speed != 1.0:
                    dur = round(dur / speed, 6)
                a_filter = (
                    f"anullsrc=channel_layout=stereo:sample_rate=44100,"
                    f"atrim=duration={dur:.6f}[a{i}]"
                )
            filter_parts.append(a_filter)

            concat_inputs += f"[v{i}][a{i}]"

        # concat 所有片段
        filter_complex = (
            ";".join(filter_parts)
            + f";{concat_inputs}concat=n={len(paths)}:v=1:a=1[outv][outam]"
        )

        # --------------------------------------------------
        # BGM 混入（整条视频统一，音量极低仅干扰音频指纹）
        # 使用 ffmpeg 内置噪声源，无需额外音频文件
        # 可选类型：白噪音 / 粉噪音 / 褐噪音
        # --------------------------------------------------
        if enable_bgm:
            bgm_type  = random.choice(["white", "pink", "brown"])
            bgm_vol   = round(random.uniform(0.008, 0.018), 4)  # 0.8%~1.8% 音量
            # anoisesrc 生成无限长噪声，amix 混合后 duration=first 跟随主音频长度
            filter_complex += (
                f";anoisesrc=color={bgm_type}:sample_rate=44100:amplitude=1[bgm]"
                f";[outam][bgm]amix=inputs=2:duration=first:weights=1 {bgm_vol}[outa]"
            )
            audio_out = "[outa]"
        else:
            # 无 BGM 时直接重命名输出标签
            filter_complex += ";[outam]acopy[outa]"
            audio_out = "[outa]"

        cmd = [
            resource_path("ffmpeg.exe"),
            "-y",
            *inputs,
            "-filter_complex", filter_complex,
            "-map", "[outv]",
            "-map", audio_out,
        ]

        # GPU 加速编码器选择
        if encoder == "nvenc":
            try:
                import deps
                cmd += deps.nvenc_args(resource_path("ffmpeg.exe"))
            except Exception:
                cmd += ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-b:v", "6M"]
        elif encoder == "qsv":
            cmd += ["-c:v", "h264_qsv", "-preset", "veryfast", "-b:v", "6M"]
        elif encoder == "amf":
            cmd += ["-c:v", "h264_amf", "-quality", "balanced", "-b:v", "6M"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]

        cmd += [
            "-pix_fmt", "yuv420p", "-r", str(int(float(fps))),
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart", out
        ]

    # 执行 FFmpeg 命令，GPU 编码失败时自动降级 CPU 重试
    def _build_cpu_cmd():
        """构造 CPU 版本的命令（替换编码器部分）"""
        if mode == "fast":
            return cmd  # fast 模式不涉及编码器
        # 找到 -c:v 的位置，替换编码器参数
        cpu_cmd = list(cmd)
        try:
            idx = cpu_cmd.index("-c:v")
            # 编码器参数一直连到 -pix_fmt 之前（-preset / -tune / -b:v / -quality 等），要整段替换。
            # 原来只换掉 -c:v 后一个词，nvenc 的 "-preset p4 -tune hq" 会留下来，libx264 不认 p4 直接报错。
            try:
                end = cpu_cmd.index("-pix_fmt", idx)
            except ValueError:
                end = idx + 2
                while end < len(cpu_cmd) and not cpu_cmd[end].startswith("-"):
                    end += 1
            # 替换为 CPU 编码器
            cpu_cmd[idx:end] = ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
        except ValueError:
            pass
        return cpu_cmd

    def _run_ffmpeg(run_cmd):
        """执行 ffmpeg，持锁登记进程并二次校验 stop_event，避免停止竞态漏杀"""
        global _current_ffmpeg_proc
        with _FFMPEG_PROC_LOCK:
            if stop_event and stop_event.is_set():
                raise RuntimeError("__STOPPED__")
            proc = subprocess.Popen(
                run_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_NO_WINDOW
            )
            _current_ffmpeg_proc = proc
        try:
            _, stderr_bytes = proc.communicate(timeout=3600)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise Exception("FFmpeg 超时被终止")
        finally:
            with _FFMPEG_PROC_LOCK:
                if _current_ffmpeg_proc is proc:
                    _current_ffmpeg_proc = None
        return proc.returncode, stderr_bytes.decode(errors="ignore")

    try:
        returncode, stderr_text = _run_ffmpeg(cmd)

        # GPU 编码失败时自动降级 CPU 重试
        # 用户主动停止时不触发降级
        if (returncode != 0
                and encoder != "cpu"
                and not (stop_event and stop_event.is_set())):
            gpu_errors = [
                "Function not implemented",
                "Could not open encoder",
                "nvcuda", "nvenc", "No CUDA",
                "out of memory", "Driver does not support",
                "nvenc API version", "minimum required Nvidia driver",
                "unsupported param", "preset configuration",
                "error setting option preset",
            ]
            is_gpu_error = any(
                e.lower() in stderr_text.lower() for e in gpu_errors
            )
            if is_gpu_error:
                log_info(f"[GPU] {encoder} 编码失败，自动降级 CPU 重试")
                _gpu_err_tail = " | ".join(
                    l.strip() for l in stderr_text.splitlines() if l.strip())[-400:]
                log_info(f"[GPU] GPU 编码报错：{_gpu_err_tail}")
                ui_log("编码器：CPU (libx264) — GPU 不可用已自动切换")
                # 本次运行后续视频直接用 CPU，不再逐条重试 GPU（每条都白等一次失败）
                GPU_MODE = "cpu"
                log_info("[GPU] 本次运行剩余任务改用 CPU 编码，不再重试 GPU")
                returncode, stderr_text = _run_ffmpeg(_build_cpu_cmd())

        if returncode != 0:
            stderr_lines = stderr_text.splitlines()
            error_lines = [
                l for l in stderr_lines
                if l.strip() and "Unknown cover type" not in l
            ]
            err = "\n".join(error_lines[-30:]) if error_lines \
                else "FFmpeg 任务执行异常"
            raise Exception(err)

    finally:
        if os.path.exists(txt):
            try:
                os.remove(txt)
            except Exception:
                pass

# =========================================================
# 主流程
# =========================================================

def run(cfg, stop_event=None, precomputed=None):

    try:

        log_info("开始生成视频")

        start_time = time.time()

        ui_status("读取素材...")

        # =================================================
        # 预先加载历史数据（供 build_combos 计算曝光率）
        # =================================================

        # 去重用的历史：默认全部历史；勾了「去重只算同一项目的记录」按项目档案筛选
        _hist_profile_id = str(cfg.get("profile_id") or "")
        if not _hist_profile_id:
            try:
                _arch_hit = resolve_archive(cfg.get("project", ""))
                if _arch_hit:
                    _hist_profile_id = str(_arch_hit.get("id") or "")
            except Exception:
                _hist_profile_id = ""
        history_data_raw = history_for_cfg(cfg)

        # 复用 start() 预扫描结果，避免重复扫描+probe
        _prescan_files = cfg.pop("_prescan_files", None)
        _prescan_probe = cfg.pop("_prescan_probe", None)

        if _prescan_files is not None and _prescan_probe is not None:
            files = _prescan_files
            probe_results = _prescan_probe
            ui_status("读取素材（复用预扫描）...")
            ui_progress(20)
            log_info(f"[RUN] 复用预扫描结果：{len(files)} 个文件")
        else:
            files = scan_files_with_cache(cfg.get("input_dirs", []))

            # =================================================
            # 并发 probe：进度实时回写进度条
            # =================================================

            def _on_scan_progress(done, total):
                ui_status(f"读取素材 {done}/{total}...")
                ui_progress(done / total * 20)   # 前 20% 给扫描

            probe_results = scan_materials_parallel(
                files,
                on_progress=_on_scan_progress,
                with_hash=True,
            )

        mats = []
        _roots = cfg.get("input_dirs", []) or []

        # 素材库中最新文件的 mtime，一次性计算，供 get_time_bonus 使用
        newest_mtime = max(
            (os.path.getmtime(f) for f in files if os.path.exists(f)),
            default=0
        )

        for f, info in zip(files, probe_results):

            if info is None or info.get("dur", 0) <= 0 or info.get("width", 0) <= 0:
                continue

            t = detect_type(f, roots=_roots)

            base_w    = get_weight(t)
            name_bonus = get_name_bonus(f)
            time_bonus = get_time_bonus(f, newest_mtime)
            week_bonus = get_week_bonus(f)
            final_w   = max(1, base_w + name_bonus + time_bonus + week_bonus)

            mats.append({
                "path": f,
                "name": os.path.basename(f),
                "dur": info["dur"],
                "hash": file_hash(f),
                "type": t,
                "weight": final_w
            })

        # =================================================
        # 智能格式
        # =================================================

        mode = cfg["format"]

        # =================================================
        # FAST 模式兼容性检测
        # =================================================

        if mode == "fast":

            uniform = is_uniform(mats)

            # =================================================
            # FAST 强制严格一致
            # =================================================

            if not uniform:

                log_info(
                    "FAST 模式要求素材完全一致，已自动切换 SAFE"
                )

                ui_warning(

                    "模式切换",

                    "检测到素材编码参数不统一。\n\n"

                    "FAST 模式仅适用于：\n"

                    "• 相同分辨率\n"
                    "• 相同编码\n"
                    "• 相同帧率\n"
                    "• 相同音频参数\n\n"

                    "已自动切换为 SAFE 模式。"
                )

                mode = "safe"

        if mode == "smart":
            # 智能模式\uff1a检测素材帧率、分辨率、编码是否完全一致
            # 一致 \u2192 fast\uff08直接拷贝不转码\uff0c最快\uff09
            # 不一致 \u2192 safe\uff08自动转码统一帧率）
            if is_uniform(mats):
                mode = "fast"
            else:
                mode = "safe"

        if precomputed:
            # V13.3：界面「本次拼接预览」已经排好的组合，直接拿来用，
            # 保证预览看到的行就是真正会生成的行
            combos = precomputed.get("combos") or []
            stats = precomputed.get("stats") or {
                "duplicate": 0, "history": 0, "similar": 0, "hist_similar": 0,
                "overuse": 0, "exposure": 0, "invalid": 0, "duration": 0, "opener": 0,
            }
            log_info(f"[RUN] 复用预览组合：{len(combos)} 条")
            ui_log(f"按预览里排好的 {len(combos)} 条组合出片（不重新随机）")
        else:
            combos, stats = build_combos(
                mats,
                cfg,
                cfg["max_use"],
                history_data=history_data_raw
            )

        os.makedirs(
            cfg["output"],
            exist_ok=True
        )

        date = datetime.now().strftime("%m.%d")

        # V12.7 智能命名：本批次已用过的文件名，用于重名补号
        _smart_used_names = set()

        total_count = len(combos)

        total_duration = 0
        total_segments = 0
        success_count = 0
        stopped_by_user = False
        failed_videos = []
        loop_start_time = time.time()

        for i, c in enumerate(combos):

            if stop_event and stop_event.is_set():
                stopped_by_user = True
                log_info("用户中断生成")
                ui_status(f"已停止（完成 {success_count}/{total_count}）")
                call_in_main(_reset_progress_detail)
                if ui_item:
                    ui_item("stop", i + 1, total_count)
                break

            # 预计剩余时间
            elapsed = time.time() - loop_start_time
            if i > 0:
                avg_per = elapsed / i
                remain_sec = int(avg_per * (total_count - i))
                if remain_sec >= 60:
                    remain_str = f"{remain_sec // 60}分{remain_sec % 60}秒"
                else:
                    remain_str = f"{remain_sec}秒"
                ui_status(f"生成 {i+1}/{total_count}  ·  预计剩余 {remain_str}")
                ui_progress_detail(i+1, total_count, remain_str)
            else:
                ui_status(f"生成 {i+1}/{total_count}")
                ui_progress_detail(i+1, total_count)

            # 单调递增进度：前 20% 为扫描，后 80% 按已完成进度推进
            ui_progress(20.0 + (i / max(total_count, 1)) * 80.0)

            if ui_item:
                ui_item("start", i + 1, total_count)

            # =================================================
            # 提取制作人（保留全部作者，剔除忽略名单）
            # 同时按「作者 × 分类」统计本条贡献 → author_stats
            # =================================================

            authors = []
            author_stats = {}

            for m in c["list"]:

                cn_type = _TYPE_CN.get(m["type"], m["type"])

                for a in get_author(m["name"]):

                    if a not in authors:
                        authors.append(a)

                    slot = author_stats.setdefault(a, {})
                    slot[cn_type] = slot.get(cn_type, 0) + 1

            # =================================================
            # 成片署名：保留全部制作人；公用素材标注为公用
            # =================================================

            author = "+".join(authors) if authors else "公用"

            # V12.3 命名模式：完整命名 vs 默认；V12.7 新增 smart（智能命名）
            if cfg.get("naming_mode") == "smart":
                out = os.path.join(
                    cfg["output"],
                    build_smart_out_name(
                        cfg.get("project", ""),
                        c["list"],
                        author,
                        date,
                        cfg["output"],
                        used_names=_smart_used_names,
                        with_type=cfg.get("name_with_type", False),
                    )
                )
            elif cfg.get("naming_mode") == "full":
                out = os.path.join(
                    cfg["output"],
                    f"{cfg['project']}_{i+1:03d}.mp4"
                )
            else:
                out = os.path.join(
                    cfg["output"],
                    f"{date}-{author}-{cfg['project']} ({i+1}).mp4"
                )

            # 写入日志区：显示本条用了哪些素材类型
            _seg_types = " → ".join(
                _TYPE_CN.get(m["type"], m["type"])
                for m in c["list"]
            )
            ui_log(f"[{i+1}/{total_count}] 生成中  {_seg_types}")

            try:
                process_video(
                    [m["path"] for m in c["list"]],
                    out,
                    mode,
                    cfg["res"],
                    cfg["fps"],
                    enable_speed=cfg.get("enable_speed", False),
                    enable_crop=cfg.get("enable_crop", False),
                    enable_bgm=cfg.get("enable_bgm", False),
                    stop_event=stop_event,
                )
            except Exception as video_err:
                # 清理可能生成的残缺文件
                if os.path.exists(out):
                    try:
                        os.remove(out)
                    except Exception:
                        pass
                # 用户主动中断：不记为失败，立即退出循环
                if (stop_event and stop_event.is_set()) or str(video_err) == "__STOPPED__":
                    stopped_by_user = True
                    log_info(f"[第{i+1}条] 用户中断生成，已清理未完成文件")
                    ui_log(f"[{i+1}/{total_count}] ⏹ 已停止")
                    if ui_item:
                        ui_item("stop", i + 1, total_count)
                    break
                fail_msg = str(video_err)
                log_error(
                    f"[第{i+1}条] 生成失败：{fail_msg}"
                )
                failed_videos.append({
                    "index": i + 1,
                    "reason": fail_msg[:120]
                })
                ui_log(f"[{i+1}/{total_count}] ❌ 失败：{fail_msg[:50]}")
                if ui_item:
                    ui_item("fail", i + 1, total_count, fail_msg[:80])
                ui_progress(20.0 + ((i + 1) / max(total_count, 1)) * 80.0)
                continue

            success_count += 1
            total_duration += sum(
                m["dur"] for m in c["list"]
            )
            total_segments += len(c["list"])

            _stitch_name = {"time": "时长模式", "seg": "段数模式", "formula": "公式化"}.get(
                cfg.get("mode", ""), cfg.get("mode", ""))
            _fmt_name = {"fast": "极速", "safe": "稳定", "smart": "智能"}.get(
                cfg.get("format", ""), cfg.get("format", ""))
            _seg_type_str = " → ".join(
                _TYPE_CN.get(m["type"], m["type"]) for m in c["list"]
            )
            save_history(
                c["ids"],
                project   = cfg.get("project", ""),
                stitch    = _stitch_name,
                fmt       = _fmt_name,
                segs      = len(c["list"]),
                seg_types = _seg_type_str,
                authors      = authors,
                author_stats = author_stats,
                profile_id   = _hist_profile_id,
                dirs         = cfg.get("input_dirs") or [],
            )

            _seg_types = " → ".join(
                _TYPE_CN.get(m["type"], m["type"])
                for m in c["list"]
            )
            ui_log(f"[{i+1}/{total_count}] ✅ {_seg_types}")
            if ui_item:
                ui_item("ok", i + 1, total_count, os.path.basename(out))
            ui_progress(20.0 + ((i + 1) / max(total_count, 1)) * 80.0)

        # =================================================
        # 统计与结果弹窗（区分「用户停止」「0条可生成」「生成完成」）
        # =================================================

        elapsed = int(time.time() - start_time)
        mins = elapsed // 60
        secs = elapsed % 60
        mode_cn = {"fast": "极速（无损拷贝）", "safe": "稳定（转码统一）", "smart": "智能"}.get(mode, mode)

        avg_duration = int(total_duration / success_count) if success_count > 0 else 0
        avg_segments = round(total_segments / success_count, 1) if success_count > 0 else 0

        if stopped_by_user:
            ui_status(f"已停止（完成 {success_count}/{total_count}）")
            call_in_main(_reset_progress_detail)
            log_info(f"用户中断生成：已完成 {success_count}/{total_count} 条，失败 {len(failed_videos)} 条")
            ui_info(
                "已停止生成",
                f"""计划数量：{total_count} 条
已完成：{success_count} 条
跳过失败：{len(failed_videos)} 条

已用耗时：{mins}分{secs}秒"""
            )
            return

        if success_count < cfg["count"]:

            reason_lines = []
            suggest_lines = []

            if len(failed_videos) > 0:
                reason_lines.append(f"• ffmpeg 渲染失败：{len(failed_videos)} 条")
                suggest_lines.append("• 查看日志确认 ffmpeg 报错原因")

            if stats.get("duplicate", 0) > 0:
                reason_lines.append(f"• 本轮重复组合/连续重复：{stats['duplicate']} 次")
                suggest_lines.append("• 增加素材数量，扩大组合空间")

            if stats["history"] > 0:
                reason_lines.append(f"• 历史组合重复：{stats['history']} 次")
                suggest_lines.append(f"• 清理历史记录文件：{history_file}")

            if stats["similar"] > 0:
                reason_lines.append(f"• 组合相似度过高：{stats['similar']} 次")
                suggest_lines.append("• 增加素材种类，提升组合多样性")

            if stats.get("hist_similar", 0) > 0:
                reason_lines.append(f"• 与近期历史过于相似：{stats['hist_similar']} 次")
                suggest_lines.append("• 补充新素材，或待素材量提升后阈值自动放宽")

            if stats["overuse"] > 0:
                reason_lines.append(f"• 素材复用次数超限：{stats['overuse']} 次")
                suggest_lines.append("• 补充同类素材数量")

            if stats["exposure"] > 0:
                reason_lines.append(f"• 单素材曝光率过高：{stats['exposure']} 次")
                suggest_lines.append("• 增加素材总量，分散使用频率")

            if stats["invalid"] > 0:
                reason_lines.append(f"• 素材不足/无法凑满公式或目标段数：{stats['invalid']} 次")
                suggest_lines.append("• 补充缺失分类素材，或调低目标段数/检查自定义公式")

            if stats.get("opener", 0) > 0:
                reason_lines.append(f"• 勾了「只用开头素材打头」，但拿不到可用的「开头」素材：{stats['opener']} 次")
                suggest_lines.append("• 补充「开头」类型的素材，或把「仅限开头素材在开头」取消勾选")

            if stats.get("duration", 0) > 0:
                reason_lines.append(f"• 时长凑不进 {cfg['min']}~{cfg['max']} 秒：{stats['duration']} 次")
                _shortest = min((m["dur"] for m in mats), default=0)
                if _shortest > cfg["max"]:
                    suggest_lines.append(
                        f"• 最短的素材 {_shortest:.1f} 秒，已经超过最大时长 {cfg['max']} 秒：把最大时长调大，或者先把素材切短"
                    )
                else:
                    suggest_lines.append(
                        f"• 素材太短凑不满最小时长 {cfg['min']} 秒：把最小时长调小，或者多加素材"
                    )

            if not reason_lines:
                reason_lines.append("• 组合空间不足")
                suggest_lines.append("• 增加素材数量或放宽时长限制")

            seen_s = set()
            unique_suggests = []
            for s in suggest_lines:
                if s not in seen_s:
                    seen_s.add(s)
                    unique_suggests.append(s)

            reasons_txt   = "\n".join(reason_lines)
            suggests_txt  = "\n".join(unique_suggests)

            ui_warning(
                "生成不足",
                f"""目标：{cfg['count']} 条
实际成功：{success_count} 条

原因分析：
{reasons_txt}

建议：
{suggests_txt}"""
            )

        ui_status("完成")
        ui_progress(100)
        call_in_main(_reset_progress_detail)

        log_info(
            f"生成完成，成功输出 {success_count} 条，失败 {len(failed_videos)} 条"
        )

        # 0 条可生成时已弹出「生成不足」，不再重复弹「生成完成（0条）」
        if total_count == 0:
            return

        if failed_videos:
            fail_detail = "\n失败明细：\n" + "\n".join(
                f"  第{v['index']}条：{v['reason']}"
                for v in failed_videos
            )
        else:
            fail_detail = ""

        ui_info(
            "生成完成",
            f"""目标数量：{cfg['count']}
成功生成：{success_count}
跳过失败：{len(failed_videos)} 条{fail_detail}

平均视频时长：{avg_duration} 秒
平均拼接段数：{avg_segments} 段

输出模式：{mode_cn}

总耗时：{mins}分{secs}秒"""
        )

    except Exception as e:

        err = traceback.format_exc()

        log_error(err)

        ui_error(
            "错误",
            err
        )

        ui_status("发生错误")

# =========================================================
# UI
# =========================================================

cfg = _load_config()

FORMULA_CUSTOM.extend(

    cfg.get(
        "custom_formula",
        []
    )
)
