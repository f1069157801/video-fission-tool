# -*- coding: utf-8 -*-
"""ffmpeg / ffprobe 自动下载器（开源版不随仓库/安装包分发这两个大文件）

首次启动时如果程序目录里没有 ffmpeg.exe / ffprobe.exe，界面会弹出一层遮罩，
显示下载进度，下载完解压到程序目录（与主程序 exe 同级），之后启动直接检测到，
不再联网。

下载源（都是主流第三方 Windows 静态构建，包内含 ffmpeg.exe 和 ffprobe.exe）：
  1. gyan.dev 官方构建站  essentials 版（约 114 MB）
  2. BtbN / GitHub Releases  GPL 版（约 150 MB，备用）
可以用环境变量 FISSION_FFMPEG_URL 指定自建镜像（放在最前面优先尝试）。
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

SOURCES = [
    {
        "name": "gyan.dev 官方构建",
        "label": "essentials 版（约 114 MB）",
        "url": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    },
    {
        "name": "BtbN / GitHub Releases",
        "label": "GPL 版（约 150 MB）",
        "url": "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    },
]

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) XuyangFissionToolsDownloader/1.0"
_TARGET_FILES = ("ffmpeg.exe", "ffprobe.exe")

_STATE_LOCK = threading.Lock()
_STATE = {
    "running": False,
    "phase": "idle",       # idle / downloading / extracting / verifying / done / error
    "percent": 0.0,
    "downloaded": 0,
    "total": 0,
    "speed": 0.0,
    "source": "",
    "message": "",
    "error": "",
}


def _sources():
    """自定义源优先级：环境变量 FISSION_FFMPEG_URL > 程序目录下 ffmpeg_source.txt > 内置源"""
    urls = []
    try:
        cfg_file = os.path.join(tool_dir(), "ffmpeg_source.txt")
        if os.path.exists(cfg_file):
            with open(cfg_file, "r", encoding="utf-8") as f:
                for line in f:
                    u = line.strip()
                    if u and not u.startswith("#"):
                        urls.append(u)
    except Exception:
        pass
    custom = (os.environ.get("FISSION_FFMPEG_URL") or "").strip()
    if custom:
        urls.insert(0, custom)
    out = [{"name": "自定义下载源", "label": "自建镜像", "url": u} for u in urls]
    out.extend(SOURCES)
    return out


def get_state():
    with _STATE_LOCK:
        st = dict(_STATE)
    if st["total"] > 0:
        st["percent"] = round(min(100.0, st["downloaded"] * 100.0 / st["total"]), 1)
    return st


def _set(on_change=None, **kw):
    with _STATE_LOCK:
        _STATE.update(kw)
    if on_change:
        try:
            on_change(get_state())
        except Exception:
            pass


def tool_dir():
    """ffmpeg.exe / ffprobe.exe 应放置的目录：与主程序 exe 同级"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    base = getattr(sys.modules.get("core"), "BASE_DIR", None)
    if base:
        return base
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def missing_tools(directory=None):
    d = directory or tool_dir()
    return [name for name in _TARGET_FILES if not os.path.exists(os.path.join(d, name))]


def verify_tools(directory=None):
    """两个文件存在且能正常执行才返回成功"""
    d = directory or tool_dir()
    ff = os.path.join(d, "ffmpeg.exe")
    fp = os.path.join(d, "ffprobe.exe")
    if not (os.path.exists(ff) and os.path.exists(fp)):
        return False, "缺少 ffmpeg.exe 或 ffprobe.exe"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        r = subprocess.run(
            [ff, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags, timeout=20,
        )
        if r.returncode != 0 or b"ffmpeg version" not in r.stdout.lower():
            return False, "ffmpeg.exe 无法正常运行"
        r2 = subprocess.run(
            [fp, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags, timeout=20,
        )
        if r2.returncode != 0 or b"ffprobe version" not in r2.stdout.lower():
            return False, "ffprobe.exe 无法正常运行"
    except Exception as e:
        return False, str(e)
    return True, ""


def start_download(target_dir, on_change=None):
    """在后台线程开始下载；已有任务进行中时返回 False"""
    with _STATE_LOCK:
        if _STATE["running"]:
            return False
        _STATE.update({
            "running": True, "phase": "downloading", "percent": 0.0,
            "downloaded": 0, "total": 0, "speed": 0.0,
            "source": "", "message": "准备下载…", "error": "",
        })
    t = threading.Thread(target=_worker, args=(target_dir, on_change), daemon=True)
    t.start()
    return True


def _extract_tools(zip_path, target_dir):
    """从 zip 里挑出 bin/ffmpeg.exe 与 bin/ffprobe.exe，解压到 target_dir"""
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        picked = {}
        for want in _TARGET_FILES:
            cands = [
                n for n in names
                if os.path.basename(n.replace("\\", "/")).lower() == want
                and "/bin/" in ("/" + n.replace("\\", "/").lower())
            ]
            if not cands:
                cands = [
                    n for n in names
                    if os.path.basename(n.replace("\\", "/")).lower() == want
                ]
            if not cands:
                raise RuntimeError("压缩包里没有 " + want)
            cands.sort(key=len)
            picked[want] = cands[0]

        parts = []
        try:
            for want, member in picked.items():
                tmp = os.path.join(target_dir, want + ".part")
                with z.open(member) as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                parts.append((tmp, os.path.join(target_dir, want)))
            for tmp, final in parts:
                os.replace(tmp, final)
        finally:
            for tmp, _ in parts:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except Exception:
                        pass


def _worker(target_dir, on_change):
    try:
        os.makedirs(target_dir, exist_ok=True)
    except Exception as e:
        _set(on_change, running=False, phase="error",
             error="无法写入程序目录：%s" % e, message="下载失败")
        return

    last_err = ""
    for idx, src in enumerate(_sources()):
        tmp_dir = None
        try:
            _set(on_change, phase="downloading", source=src["name"], downloaded=0,
                 total=0, percent=0.0, speed=0.0, error="",
                 message="正在从 %s 下载…" % src["name"])
            req = urllib.request.Request(src["url"], headers={"User-Agent": _UA})
            tmp_dir = tempfile.mkdtemp(prefix="fftools_")
            zip_path = os.path.join(tmp_dir, "ffmpeg.zip")
            total = 0
            dl = 0
            t0 = time.time()
            last_emit = 0.0
            with urllib.request.urlopen(req, timeout=30) as resp:
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except Exception:
                    total = 0
                with open(zip_path, "wb") as f:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        dl += len(chunk)
                        now = time.time()
                        if now - last_emit >= 0.2:
                            last_emit = now
                            _set(on_change, downloaded=dl, total=total,
                                 speed=dl / max(0.001, now - t0),
                                 message="正在从 %s 下载…" % src["name"])

            if not zipfile.is_zipfile(zip_path):
                raise RuntimeError("下载到的文件不是有效的 zip 压缩包")

            _set(on_change, phase="extracting", downloaded=dl, total=total or dl,
                 message="下载完成，正在解压 ffmpeg.exe / ffprobe.exe…")
            _extract_tools(zip_path, target_dir)

            _set(on_change, phase="verifying", message="正在验证组件能否运行…")
            ok, why = verify_tools(target_dir)
            if not ok:
                raise RuntimeError(why)

            _set(on_change, running=False, phase="done", percent=100.0,
                 downloaded=dl, total=total or dl, message="组件已就绪")
            try:
                if tmp_dir and os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            return
        except Exception as e:
            last_err = "%s：%s" % (src["name"], e)
            try:
                if tmp_dir and os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            tmp_dir = None
            if idx + 1 < len(_sources()):
                _set(on_change, phase="downloading", downloaded=0, total=0, percent=0.0,
                     message="%s 不可用，正在切换备用源…" % src["name"])
            continue

    _set(on_change, running=False, phase="error", error=last_err or "全部下载源都失败了",
         message="下载失败")


def cleanup_temp():
    """兼容用：正常流程里临时目录已在下载后清理"""
    pass
