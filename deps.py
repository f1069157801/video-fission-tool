# -*- coding: utf-8 -*-
"""ffmpeg / ffprobe 自动下载器（开源版不随仓库/安装包分发这两个大文件）

核心特性：
  1. 共享 net_utils：统一 curl/urllib 代理与失速保护，支持取消下载（cancel_download）。
  2. 显卡驱动预检：先通过 nvidia-smi 快速读取驱动版本，旧驱动直达兼容档位（如 2026-01-26），
     避免先下 68MB 的 9.0.2 失败后再重复下载；下载后仍执行 0.2s NVENC 试编兜底。
  3. 并发测速 + 早停：国内高速源优先并发探测，命中高速线路（>=3MB/s 或预计 <=15s）立即开下，
     不再串行等完 10~20 条慢线。
  4. 供应链安全：带 SHA256 的源强制校验；无 SHA256 的上游兜底源绝不经过第三方加速镜像，
     仅允许直连/用户代理访问官方源站。支持 ffmpeg_manifest.json 扩展配置。
  5. 同源配对：当旧驱动兜底下载了包含 ffprobe.exe 的完整 zip（如 2026-01-26）时，
     同时更新 ffmpeg.exe 与 ffprobe.exe，避免跨版本割裂。
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import errno
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile

import net_utils

# 国内镜像：两个文件分开下（sha256 写死，下载后强制校验）
DOMESTIC_SOURCE = {
    "kind": "pair",
    "name": "国内镜像（清华 + npmmirror）",
    "label": "ffmpeg 9.0.2 + ffprobe 5.1.0（约 68 MB）",
    "url": "https://pypi.tuna.tsinghua.edu.cn/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl",
    "url2": "https://registry.npmmirror.com/@ffprobe-installer/win32-x64/-/win32-x64-5.1.0.tgz",
    "sha256": "c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7",
    "sha256_2": "97992b5e3b651c7df625831fd369eecc5ec0e9532ac98921138b1c4fbc8de96e",
    "size_hint": 38893844 + 28822426,
    "min_nvidia_driver": (570, 0),
    "tier": 0,
}

# 2026-01-26（与 V13 同款构建，含配套 ffmpeg + ffprobe，带完整 SHA256，可走镜像）
VERIFIED_GYAND_2026 = {
    "kind": "zip",
    "version": "2026-01-26",
    "name": "GyanD / GitHub Releases 2026-01-26（与 V13 同款构建）",
    "label": "ffmpeg 2026-01-26 essentials（含配套 ffprobe，约 108 MB）",
    "url": "https://github.com/GyanD/codexffmpeg/releases/download/2026-01-26-git-fe0813d6e2/ffmpeg-2026-01-26-git-fe0813d6e2-essentials_build.zip",
    "sha256": "53d675939066e66bff0e2e9aa69d5573caac227d8c934bd6059600225d7a4d7b",
    "size_hint": 108335350,
    "tier": 1,
}

SOURCES = [
    DOMESTIC_SOURCE,
    VERIFIED_GYAND_2026,
    # 以下无写死 sha256 的源仅允许直连/用户代理走官方源站，绝不走第三方 gh-proxy 镜像
    {
        "name": "BtbN / GitHub Releases",
        "label": "GPL 版（官方源站，约 205 MB）",
        "size_hint": 205 * 1024 * 1024,
        "url": "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
        "tier": 2,
    },
    {
        "name": "gyan.dev 官方构建",
        "label": "essentials 版（官方源站，约 119 MB）",
        "size_hint": 119 * 1024 * 1024,
        "url": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        "tier": 2,
    },
]

LEGACY_SOURCES = [
    VERIFIED_GYAND_2026,
    {
        "kind": "wheel",
        "version": "7.1",
        "name": "国内镜像旧版（兼容旧显卡驱动）",
        "label": "ffmpeg 7.1（约 31 MB）",
        "urls": [
            "https://pypi.tuna.tsinghua.edu.cn/packages/2c/c6/fa760e12a2483469e2bf5058c5faff664acf66cadb4df2ad6205b016a73d/imageio_ffmpeg-0.6.0-py3-none-win_amd64.whl",
            "https://mirrors.cloud.tencent.com/pypi/packages/2c/c6/fa760e12a2483469e2bf5058c5faff664acf66cadb4df2ad6205b016a73d/imageio_ffmpeg-0.6.0-py3-none-win_amd64.whl",
        ],
        "sha256": "02fa47c83703c37df6bfe4896aab339013f62bf02c5ebf2dce6da56af04ffc0a",
        "size_hint": 31246824,
        "tier": 0,
    },
    {
        "kind": "wheel",
        "version": "4.2.2",
        "name": "国内镜像老版（很老的显卡驱动）",
        "label": "ffmpeg 4.2.2（约 23 MB）",
        "urls": [
            "https://pypi.tuna.tsinghua.edu.cn/packages/a9/1c/1b9c72bf839def47626436ea5ebaf643404f7850482c5fafd71a3deeaa94/imageio_ffmpeg-0.5.1-py3-none-win_amd64.whl",
            "https://mirrors.cloud.tencent.com/pypi/packages/a9/1c/1b9c72bf839def47626436ea5ebaf643404f7850482c5fafd71a3deeaa94/imageio_ffmpeg-0.5.1-py3-none-win_amd64.whl",
        ],
        "sha256": "1521e79e253bedbdd36a547e0cbd94a025ba0b558e17f08fea687d805a0e4698",
        "size_hint": 22619891,
        "tier": 0,
    },
]

# GitHub 下载加速镜像（仅对带有强 SHA256 校验的 GitHub 地址生效）
GITHUB_MIRRORS = [
    ("gh-proxy.org 镜像", "https://gh-proxy.org/"),
    ("ghproxy.net 镜像", "https://ghproxy.net/"),
    ("gh-proxy 镜像", "https://gh-proxy.com/"),
]

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) XuyangFissionToolsDownloader/2.0"
_TARGET_FILES = ("ffmpeg.exe", "ffprobe.exe")
_PROBE_SECONDS = 2.5
_PROBE_BYTES = 4 * 1024 * 1024
_EARLY_STOP_SPEED = 3 * 1024 * 1024  # >= 3 MB/s 且 ETA <= 15s 即早停
_EARLY_STOP_ETA = 15.0
_LAST_STALL_LIMIT = 50 * 1024
_LAST_STALL_TIME = 30
_DEFAULT_ZIP_SIZE = 120 * 1024 * 1024
_DEFAULT_PAIR_SIZE = 68 * 1024 * 1024

_STATE_LOCK = threading.Lock()
_CANCEL_EVENT = threading.Event()
_STATE = {
    "running": False,
    "phase": "idle",
    "percent": 0.0,
    "downloaded": 0,
    "total": 0,
    "speed": 0.0,
    "source": "",
    "message": "",
    "error": "",
}


def _log(msg):
    try:
        import logger
        logger.log_info(msg)
    except Exception:
        pass


def _no_window():
    return net_utils.no_window()


def tool_dir():
    """ffmpeg.exe / ffprobe.exe 应放置的目录：与主程序 exe 同级"""
    base = getattr(sys.modules.get("core"), "BASE_DIR", None)
    if base:
        return base
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def _load_manifest_sources():
    """支持程序目录 ffmpeg_manifest.json 或环境变量 FISSION_FFMPEG_MANIFEST 自定义源清单"""
    paths = []
    env_p = (os.environ.get("FISSION_FFMPEG_MANIFEST") or "").strip()
    if env_p:
        paths.append(env_p)
    paths.append(os.path.join(tool_dir(), "ffmpeg_manifest.json"))
    for p in paths:
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("sources"), list):
                return [s for s in data["sources"] if isinstance(s, dict) and (s.get("url") or s.get("urls"))]
        except Exception as e:
            _log("[下载] 读取 ffmpeg_manifest.json 失败（忽略）：%s" % e)
    return []


def _sources(nvidia_drv=None):
    """自定义源优先级：环境变量 > ffmpeg_source.txt > ffmpeg_manifest.json > 内置源。
    若检测到旧版 NVIDIA 驱动（<570.0），自动把 2026-01-26 兼容构建提到最前，避免先下 9.0.2 再试错。
    """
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
    out = [{"name": "自定义下载源", "label": "自建镜像", "url": u, "tier": 0, "custom": True} for u in urls]
    out.extend(_load_manifest_sources())

    builtin = list(SOURCES)
    min_drv = DOMESTIC_SOURCE.get("min_nvidia_driver")
    if nvidia_drv and min_drv and nvidia_drv < min_drv:
        _log("[下载] 预检到 NVIDIA 驱动版本 %s.%s < %s.%s，优先选用兼容旧驱动的 2026-01-26 构建" % (
            nvidia_drv[0], nvidia_drv[1], min_drv[0], min_drv[1]))
        builtin = [VERIFIED_GYAND_2026, DOMESTIC_SOURCE] + [
            s for s in SOURCES if s is not DOMESTIC_SOURCE and s is not VERIFIED_GYAND_2026
        ]
    out.extend(builtin)
    return out


def _routes(url, allow_mirrors=True):
    """生成候选线路：仅当 allow_mirrors=True（即具备 SHA256 校验）时才启用第三方 GitHub 加速镜像"""
    out = []
    if allow_mirrors and url.startswith("https://github.com/"):
        for label, prefix in GITHUB_MIRRORS:
            out.append((label, prefix + url))
    out.append(("", url))
    return out


def _source_urls(s):
    if s.get("url"):
        return [s["url"]]
    return list(s.get("urls") or [])


def _candidates(sources=None, nvidia_drv=None):
    srcs = sources if sources is not None else _sources(nvidia_drv=nvidia_drv)
    modes = [("direct", "直连", "")]
    for p in net_utils.http_proxies():
        modes.append(("proxy", "代理", p))
    out = []
    for s in srcs:
        has_sha = bool((s.get("sha256") or "").strip())
        # 无 SHA256 的非自定义源禁止走第三方加速镜像，防止 MITM 投毒
        allow_mirrors = has_sha
        raws = _source_urls(s)
        for raw in raws:
            host_lbl = ""
            if len(raws) > 1:
                try:
                    from urllib.parse import urlparse
                    host = urlparse(raw).netloc.lower()
                    host_lbl = ("清华镜像" if "tsinghua" in host
                                else "腾讯镜像" if "tencent" in host else host)
                except Exception:
                    host_lbl = ""
            for route_label, url in _routes(raw, allow_mirrors=allow_mirrors):
                if host_lbl:
                    route_label = (host_lbl + "·" + route_label) if route_label else host_lbl
                for mode, mlabel, proxy in modes:
                    c = {
                        "name": s["name"], "label": s.get("label", ""), "url": url,
                        "route_label": route_label,
                        "mode": mode, "mode_label": mlabel, "proxy": proxy,
                        "speed": 0.0, "size_hint": s.get("size_hint", 0),
                        "version": s.get("version", ""),
                        "tier": int(s.get("tier", 1)),
                        "custom": bool(s.get("custom", False)),
                    }
                    if s.get("kind") == "pair":
                        c["kind"] = "pair"
                        c["url2"] = s["url2"]
                        c["sha256"] = s["sha256"]
                        c["sha256_2"] = s["sha256_2"]
                    elif s.get("kind") == "wheel":
                        c["kind"] = "wheel"
                        c["sha256"] = s.get("sha256", "")
                    elif s.get("kind") == "zip":
                        c["kind"] = "zip"
                        c["sha256"] = s.get("sha256", "")
                    out.append(c)
    return out


def _display(c):
    via = "·".join(x for x in (c.get("route_label", ""), c["mode_label"]) if x)
    return "%s（%s）" % (c["name"], via)


def _size_hint(c):
    size = c.get("size_hint") or 0
    if size > 0:
        return float(size)
    return float(_DEFAULT_PAIR_SIZE if c.get("kind") == "pair" else _DEFAULT_ZIP_SIZE)


def _probe_candidate(c, curl, cancel_event=None):
    if c.get("kind") == "pair" and c.get("url2"):
        r1 = net_utils.probe_url_speed(
            c["url"], c["mode"], c["proxy"], curl, _UA,
            _PROBE_SECONDS, _PROBE_BYTES, cancel_event=cancel_event)
        if not r1["ok"]:
            c["probe"] = {"parts": [r1, {"ok": False, "speed": 0.0, "bytes": 0, "elapsed": 0.0}]}
            return 0.0
        r2 = net_utils.probe_url_speed(
            c["url2"], c["mode"], c["proxy"], curl, _UA,
            _PROBE_SECONDS, _PROBE_BYTES, cancel_event=cancel_event)
        c["probe"] = {"parts": [r1, r2]}
        if not r2["ok"]:
            return 0.0
        return (r1["bytes"] + r2["bytes"]) / max(0.001, r1["elapsed"] + r2["elapsed"])
    r = net_utils.probe_url_speed(
        c["url"], c["mode"], c["proxy"], curl, _UA,
        _PROBE_SECONDS, _PROBE_BYTES, cancel_event=cancel_event)
    c["probe"] = {"parts": [r]}
    return r["speed"]


def _probe_text(c):
    parts = ((c.get("probe") or {}).get("parts") or [])
    if len(parts) == 2:
        a, b = parts
        if a.get("ok") and b.get("ok"):
            return "ffmpeg %.0f KB/s + ffprobe %.0f KB/s" % (a["speed"] / 1024.0, b["speed"] / 1024.0)
        if a.get("ok") and not b.get("ok"):
            return "ffprobe 第二个文件没测通（ffmpeg 有 %.0f KB/s）" % (a["speed"] / 1024.0)
        if b.get("ok") and not a.get("ok"):
            return "ffmpeg 第一个文件没测通（ffprobe 有 %.0f KB/s）" % (b["speed"] / 1024.0)
        return "两个文件都没测通"
    if c.get("speed", 0) > 0:
        return "%.0f KB/s" % (c["speed"] / 1024.0)
    return "没测通"


def _rank_candidates(cands, curl, on_change=None, cancel_event=None):
    """按优先级分层并发测速（最多 4 并发）+ 早停：
    优先测国内/高优层；一旦命中高速线路（>=3MB/s 且 ETA<=15s），立刻跳过后续慢层直接开始下载。
    """
    if not cands:
        return []
    tiers = sorted(set(c.get("tier", 1) for c in cands))
    probed = []
    skipped = []
    early_stopped = False
    done_cnt = 0
    total = len(cands)

    for tier in tiers:
        batch = [c for c in cands if c.get("tier", 1) == tier]
        if early_stopped:
            skipped.extend(batch)
            continue
        if cancel_event is not None and cancel_event.is_set():
            raise net_utils.DownloadCancelled("已取消测速")

        _set(on_change, phase="probing",
             message="正在并发测速（%d/%d）：%s …" % (done_cnt + 1, total, _display(batch[0])))

        with ThreadPoolExecutor(max_workers=min(4, max(1, len(batch)))) as ex:
            fut_map = {ex.submit(_probe_candidate, c, curl, cancel_event): c for c in batch}
            for fut in as_completed(fut_map):
                c = fut_map[fut]
                done_cnt += 1
                try:
                    c["speed"] = float(fut.result() or 0.0)
                except Exception:
                    c["speed"] = 0.0
                if c["speed"] > 0:
                    c["eta"] = _size_hint(c) / c["speed"]
                    _log("[下载] 测速 %s → %s（约 %.0f MB，预计 %.1fs）" % (
                        _display(c), _probe_text(c), _size_hint(c) / 1048576.0, c["eta"]))
                    if c["speed"] >= _EARLY_STOP_SPEED and c["eta"] <= _EARLY_STOP_ETA:
                        early_stopped = True
                else:
                    c["eta"] = 0.0
                    _log("[下载] 测速 %s → 没测通（%s）" % (_display(c), _probe_text(c)))
                probed.append(c)
                _set(on_change, phase="probing",
                     message="正在并发测速（%d/%d）…" % (done_cnt, total))

        if early_stopped:
            _log("[下载] 已命中高速线路，跳过剩余低优先级线路测速")

    good = sorted([c for c in probed if c["speed"] > 0], key=lambda x: (x["eta"], -x["speed"]))
    bad = [c for c in probed if c["speed"] <= 0] + skipped
    _log("[下载] 测速排序：" + " > ".join(
        "%s(%s, 约%.1fs)" % (_display(c), _probe_text(c), c.get("eta") or 0.0)
        if c["speed"] > 0 else "%s(备用)" % _display(c)
        for c in (good + bad)[:8]))
    return good + bad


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
    flags = _no_window()
    try:
        r = subprocess.run(
            [ff, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags, timeout=20, stdin=subprocess.DEVNULL,
        )
        if r.returncode != 0 or b"ffmpeg version" not in r.stdout.lower():
            return False, "ffmpeg.exe 无法正常运行"
        r2 = subprocess.run(
            [fp, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags, timeout=20, stdin=subprocess.DEVNULL,
        )
        if r2.returncode != 0 or b"ffprobe version" not in r2.stdout.lower():
            return False, "ffprobe.exe 无法正常运行"
    except Exception as e:
        return False, str(e)
    return True, ""


_NVENC_ARGS_MODERN = ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-b:v", "6M"]
_NVENC_ARGS_LEGACY = ["-c:v", "h264_nvenc", "-preset", "medium", "-b:v", "6M"]
_NVENC_ARGS_CACHE = {}


def nvenc_args(ffmpeg_path=None):
    p = ffmpeg_path or os.path.join(tool_dir(), "ffmpeg.exe")
    try:
        st = os.stat(p)
        key = (os.path.abspath(p), st.st_size, int(st.st_mtime))
    except Exception:
        return list(_NVENC_ARGS_MODERN)
    hit = _NVENC_ARGS_CACHE.get(key)
    if hit:
        return list(hit)
    args = list(_NVENC_ARGS_MODERN)
    try:
        r = subprocess.run(
            [p, "-hide_banner", "-h", "encoder=h264_nvenc"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=_no_window(), stdin=subprocess.DEVNULL, timeout=15,
        )
        txt = (r.stdout or b"").decode("utf-8", "replace").lower()
        if "p4" not in txt or "-tune" not in txt:
            args = list(_NVENC_ARGS_LEGACY)
    except Exception:
        pass
    _NVENC_ARGS_CACHE[key] = tuple(args)
    return args


def _find_nvidia_smi():
    p = shutil.which("nvidia-smi")
    if p:
        return p
    cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    return cand if os.path.exists(cand) else ""


def _has_nvidia_gpu():
    try:
        return bool(_find_nvidia_smi())
    except Exception:
        return False


def _nvidia_driver_version():
    """快速查询本机 NVIDIA 显卡驱动版本号，返回 (major, minor) 如 (551, 76)，失败返回 None"""
    smi = _find_nvidia_smi()
    if not smi:
        return None
    try:
        r = subprocess.run(
            [smi, "--query-gpu=driver_version", "--format=csv,noheader"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=_no_window(), stdin=subprocess.DEVNULL, timeout=5,
        )
        if r.returncode != 0:
            return None
        line = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()[0].strip()
        m = re.match(r"^(\d+)(?:\.(\d+))?", line)
        if m:
            return (int(m.group(1)), int(m.group(2) or 0))
    except Exception:
        pass
    return None


def _nvenc_probe(ffmpeg_path):
    if not ffmpeg_path or not os.path.exists(ffmpeg_path):
        return "na", ""
    if not _has_nvidia_gpu():
        return "na", ""
    cmd = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.2:r=30",
           *nvenc_args(ffmpeg_path), "-pix_fmt", "yuv420p", "-f", "null", "-"]
    try:
        p = subprocess.run(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=_no_window(), stdin=subprocess.DEVNULL, timeout=20,
        )
    except Exception as e:
        return "bad", str(e)
    err = (p.stderr or b"").decode("utf-8", errors="replace")
    if p.returncode == 0:
        return "ok", ""
    low = err.lower()
    tail = " | ".join(l.strip() for l in err.splitlines() if l.strip())[-300:]
    if ("minimum required" in low or "nvenc api version" in low
            or "driver does not support" in low):
        return "driver", tail
    return "bad", tail


def _extract_single_tool(zip_path, out_path, prefix="ffmpeg"):
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        cands = [
            n for n in names
            if os.path.basename(n.replace("\\", "/")).lower().startswith(prefix)
            and n.lower().endswith(".exe")
        ]
        if not cands:
            raise RuntimeError("压缩包里没有 %s.exe" % prefix)
        pref = [
            n for n in cands
            if "/bin/" in ("/" + n.replace("\\", "/").lower())
            or "/binaries/" in ("/" + n.replace("\\", "/").lower())
        ]
        cands = pref or cands
        cands.sort(key=len)
        tmp = out_path + ".part"
        with z.open(cands[0]) as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst)
    os.replace(tmp, out_path)


def _replace_file(src, dst):
    try:
        os.replace(src, dst)
        return
    except OSError as e:
        cross = (getattr(e, "winerror", None) == 17) or (e.errno == errno.EXDEV)
        if not cross:
            raise
    tmp = dst + ".new"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _extract_wheel_ffmpeg(wheel_path, out_path):
    _extract_single_tool(wheel_path, out_path, prefix="ffmpeg")


def _extract_tools(zip_path, target_dir):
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


def _extract_pair(wheel_path, tgz_path, target_dir):
    parts = []
    try:
        with zipfile.ZipFile(wheel_path) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
            cands = [
                n for n in names
                if n.replace("\\", "/").lower().startswith("imageio_ffmpeg/binaries/")
                and os.path.basename(n).lower().startswith("ffmpeg")
                and n.lower().endswith(".exe")
            ]
            if not cands:
                cands = [
                    n for n in names
                    if os.path.basename(n).lower().startswith("ffmpeg") and n.lower().endswith(".exe")
                ]
            if not cands:
                raise RuntimeError("wheel 里没有 ffmpeg.exe")
            cands.sort(key=len)
            tmp = os.path.join(target_dir, "ffmpeg.exe.part")
            with z.open(cands[0]) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            parts.append((tmp, os.path.join(target_dir, "ffmpeg.exe")))

        with tarfile.open(tgz_path, "r:gz") as t:
            fp = [m for m in t.getmembers() if m.isfile()
                  and os.path.basename(m.name.replace("\\", "/")).lower() == "ffprobe.exe"]
            if not fp:
                raise RuntimeError("ffprobe 压缩包里没有 ffprobe.exe")
            fp.sort(key=lambda m: len(m.name))
            src = t.extractfile(fp[0])
            if src is None:
                raise RuntimeError("ffprobe 压缩包无法读取")
            tmp = os.path.join(target_dir, "ffprobe.exe.part")
            with src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            parts.append((tmp, os.path.join(target_dir, "ffprobe.exe")))

        for tmp, final in parts:
            os.replace(tmp, final)
    finally:
        for tmp, _ in parts:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass


def _download_one_file(part_c, path, curl, on_change, guard,
                       guard_limit=150000, guard_time=15, cancel_event=None):
    total_hint = int(part_c.get("size_hint") or 0)

    def _on_prog(dl, tot, spd):
        _set(on_change, downloaded=dl, total=tot or total_hint, speed=spd)

    dl, tot, got_sha = net_utils.download_file(
        url=part_c["url"],
        dest=path,
        mode=part_c.get("mode", "direct"),
        proxy=part_c.get("proxy", ""),
        curl=curl,
        ua=_UA,
        total=total_hint,
        on_progress=_on_prog,
        guard=guard,
        guard_limit=guard_limit,
        guard_time=guard_time,
        last_stall_limit=_LAST_STALL_LIMIT,
        last_stall_time=_LAST_STALL_TIME,
        cancel_event=cancel_event,
    )
    return dl, tot, got_sha


def _try_legacy_ffmpeg(target_dir, on_change, curl, guard_limit, guard_time,
                       detail="", skip_versions=None, cancel_event=None):
    skip = set(skip_versions or ())
    tiers = [s for s in LEGACY_SOURCES if s and _source_urls(s) and s.get("version") not in skip]
    if not tiers:
        return ""
    _log("[下载] 当前 ffmpeg 的 nvenc 要求更高驱动（%s），开始逐档尝试兼容旧驱动的旧版 ffmpeg（共 %d 档）" % (
        (detail or "原因未明")[:200], len(tiers)))
    last = ""
    for ti, s in enumerate(tiers):
        if cancel_event is not None and cancel_event.is_set():
            raise net_utils.DownloadCancelled("已取消下载")
        version = str(s.get("version") or s.get("label") or "旧版")
        label = s.get("label", "旧版")
        try:
            ranked = _rank_candidates(_candidates([s]), curl, on_change, cancel_event=cancel_event)
        except net_utils.DownloadCancelled:
            raise
        except Exception:
            ranked = _candidates([s])
        if not ranked:
            continue
        _log("[下载] 旧驱动兜底第 %d/%d 档：%s（%s）" % (ti + 1, len(tiers), label, version))
        for idx, c in enumerate(ranked):
            tmp_dir = None
            try:
                tmp_dir = tempfile.mkdtemp(prefix="fflegacy_")
                pkg = os.path.join(tmp_dir, "legacy.pkg")
                _set(on_change, phase="downloading",
                     source="%s（兼容旧驱动 %s，第 %d/%d 档）" % (_display(c), version, ti + 1, len(tiers)),
                     downloaded=0, total=c.get("size_hint") or 0, percent=0.0, speed=0.0, error="",
                     message="当前显卡驱动较旧，正在下载兼容旧驱动的 FFmpeg %s（第 %d/%d 档）…" % (
                         version, ti + 1, len(tiers)))
                _dl, _tot, got_sha = _download_one_file(
                    c, pkg, curl, on_change, idx + 1 < len(ranked),
                    guard_limit=guard_limit, guard_time=guard_time, cancel_event=cancel_event)
                want = (c.get("sha256") or "").strip().lower()
                if want and got_sha != want:
                    raise RuntimeError("兼容版校验失败（sha256 不一致）")
                if not zipfile.is_zipfile(pkg):
                    raise RuntimeError("下载到的兼容版不是有效的 zip")
                stage = os.path.join(tmp_dir, "ffmpeg_stage.exe")
                _extract_single_tool(pkg, stage, prefix="ffmpeg")
                st, dt = _nvenc_probe(stage)
                if st != "ok":
                    raise RuntimeError("该档 nvenc 试编未通过（%s）" % ((dt or st or "原因未明")[:160]))
                _replace_file(stage, os.path.join(target_dir, "ffmpeg.exe"))
                # 如果 zip 里也带了配套 ffprobe.exe（如 2026-01-26），同步替换保持同源一致
                if c.get("kind") == "zip":
                    try:
                        stage_fp = os.path.join(tmp_dir, "ffprobe_stage.exe")
                        _extract_single_tool(pkg, stage_fp, prefix="ffprobe")
                        _replace_file(stage_fp, os.path.join(target_dir, "ffprobe.exe"))
                    except Exception:
                        pass
                _log("[下载] 旧驱动兜底成功：已换用兼容旧驱动的 ffmpeg %s（%s，nvenc 试编通过）" % (
                    version, _display(c)))
                return version
            except net_utils.DownloadCancelled:
                raise
            except Exception as e:
                last = str(e)
                _log("[下载] 旧驱动兜底失败（%s，第 %d/%d 档 %s）：%s" % (
                    _display(c), ti + 1, len(tiers), version, e))
            finally:
                try:
                    if tmp_dir and os.path.isdir(tmp_dir):
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:
                    pass
    _log("[下载] 旧驱动兜底全部失败（%s）：保留当前 ffmpeg（显卡编码不可用时用 CPU）" % (last or "无可用线路"))
    return ""


def start_download(target_dir, on_change=None):
    """在后台线程开始下载；已有任务进行中时返回 False"""
    with _STATE_LOCK:
        if _STATE["running"]:
            return False
        _CANCEL_EVENT.clear()
        _STATE.update({
            "running": True, "phase": "probing", "percent": 0.0,
            "downloaded": 0, "total": 0, "speed": 0.0,
            "source": "", "message": "准备检测下载源…", "error": "",
        })
    t = threading.Thread(target=_worker, args=(target_dir, on_change), daemon=True)
    t.start()
    return True


def cancel_download():
    """取消正在进行的 FFmpeg 下载或测速"""
    _CANCEL_EVENT.set()
    return True


def _worker(target_dir, on_change):
    ok_w, err_w = net_utils.check_dir_writable(target_dir)
    if not ok_w:
        _set(on_change, running=False, phase="error",
             error="无法写入程序目录（请勿放在 Program Files 等只读目录）：%s" % err_w,
             message="下载失败")
        return

    curl = net_utils.find_curl()
    nvidia_drv = _nvidia_driver_version()
    cands = _candidates(nvidia_drv=nvidia_drv)
    if not cands:
        _set(on_change, running=False, phase="error",
             error="没有可用的下载源", message="下载失败")
        return

    try:
        _set(on_change, phase="probing", message="正在并发检测下载源速度…")
        ranked = _rank_candidates(cands, curl, on_change, cancel_event=_CANCEL_EVENT)
    except net_utils.DownloadCancelled:
        _set(on_change, running=False, phase="idle", percent=0.0,
             downloaded=0, total=0, speed=0.0, error="", message="已取消下载")
        return

    best_speed = max([(c.get("speed") or 0.0) for c in ranked] or [0.0])
    guard_limit, guard_time = 150000, 15
    if best_speed >= 1024 * 1024:
        guard_limit = int(min(600000, max(150000, best_speed * 0.2)))
        guard_time = 10
    _log("[下载] 开始尝试最快线路：%s（候选 %d 条；变慢阈值 %d KB/s / %d 秒）" % (
        _display(ranked[0]), len(ranked), guard_limit // 1000, guard_time))

    last_err = ""
    for idx, c in enumerate(ranked):
        if _CANCEL_EVENT.is_set():
            _set(on_change, running=False, phase="idle", percent=0.0,
                 downloaded=0, total=0, speed=0.0, error="", message="已取消下载")
            return
        tmp_dir = None
        attempt_t0 = time.time()
        try:
            tmp_dir = tempfile.mkdtemp(prefix="fftools_")
            guard = (idx + 1 < len(ranked))
            eta_txt = ("，预计 %.1f 秒" % c["eta"]) if c.get("eta") else ""
            _log("[下载] 第 %d/%d 条线路开始：%s%s" % (idx + 1, len(ranked), _display(c), eta_txt))

            if c.get("kind") == "pair":
                parts = [
                    ("ffmpeg 组件", c["url"], os.path.join(tmp_dir, "ffmpeg.whl"), c.get("sha256") or "", 38893844),
                    ("ffprobe 组件", c["url2"], os.path.join(tmp_dir, "ffprobe.tgz"), c.get("sha256_2") or "", 28822426),
                ]
                dl, total = 0, 0
                for pi, (label, url, path, want_sha, hint) in enumerate(parts):
                    _set(on_change, phase="downloading",
                         source="%s · %s（%d/%d）" % (_display(c), label, pi + 1, len(parts)),
                         downloaded=0, total=hint, percent=0.0, speed=0.0, error="",
                         message="正在从 %s 下载%s…" % (_display(c), label))
                    part_c = dict(c, url=url, size_hint=hint)
                    d, t, got_sha = _download_one_file(
                        part_c, path, curl, on_change, guard,
                        guard_limit=guard_limit, guard_time=guard_time, cancel_event=_CANCEL_EVENT)
                    if want_sha and got_sha != want_sha.lower():
                        raise RuntimeError("%s 校验失败（sha256 不一致）" % label)
                    dl += d
                    total += (t or d)
                _set(on_change, phase="extracting", downloaded=dl, total=total or dl,
                     message="下载完成，正在解压 ffmpeg.exe / ffprobe.exe…")
                _extract_pair(parts[0][2], parts[1][2], target_dir)
            else:
                _set(on_change, phase="downloading", source=_display(c), downloaded=0,
                     total=int(c.get("size_hint") or 0), percent=0.0, speed=0.0, error="",
                     message="正在从 %s 下载…" % _display(c))
                zip_path = os.path.join(tmp_dir, "ffmpeg.zip")
                dl, total, got_sha = _download_one_file(
                    c, zip_path, curl, on_change, guard,
                    guard_limit=guard_limit, guard_time=guard_time, cancel_event=_CANCEL_EVENT)
                want_sha = (c.get("sha256") or "").strip().lower()
                if want_sha and got_sha != want_sha:
                    raise RuntimeError("压缩包校验失败（sha256 不一致）")
                if not zipfile.is_zipfile(zip_path):
                    raise RuntimeError("下载到的文件不是有效的 zip 压缩包")
                _set(on_change, phase="extracting", downloaded=dl, total=total or dl,
                     message="下载完成，正在解压 ffmpeg.exe / ffprobe.exe…")
                _extract_tools(zip_path, target_dir)

            _set(on_change, phase="verifying", message="正在验证组件能否运行…")
            ok, why = verify_tools(target_dir)
            if not ok:
                raise RuntimeError(why)

            legacy_ver = ""
            legacy_tried = False
            try:
                nv_st, nv_dt = _nvenc_probe(os.path.join(target_dir, "ffmpeg.exe"))
            except Exception:
                nv_st, nv_dt = "na", ""
            if nv_st == "driver":
                legacy_tried = True
                _set(on_change, phase="probing",
                     message="当前显卡驱动较旧，正在自动换用兼容旧驱动的 FFmpeg 版本…")
                skip_vers = {c.get("version")} if c.get("version") else set()
                legacy_ver = _try_legacy_ffmpeg(
                    target_dir, on_change, curl, guard_limit, guard_time,
                    nv_dt, skip_versions=skip_vers, cancel_event=_CANCEL_EVENT)

            took = time.time() - attempt_t0
            if legacy_ver:
                done_msg = "组件已就绪（已换用兼容旧驱动的 FFmpeg %s）" % legacy_ver
            elif legacy_tried:
                done_msg = "组件已就绪，但兼容旧驱动的 FFmpeg 没换成（仍用 CPU 编码，原因见下载日志）"
            else:
                done_msg = "组件已就绪"
            _log("[下载] 成功：%s（%.1f MB，用时 %.1fs）%s" % (
                _display(c), (dl or 0) / 1048576.0, took,
                ("；最终 ffmpeg %s" % legacy_ver) if legacy_ver else ""))
            _set(on_change, running=False, phase="done", percent=100.0,
                 downloaded=dl, total=total or dl, message=done_msg)
            return
        except net_utils.DownloadCancelled:
            _log("[下载] 用户已取消下载")
            _set(on_change, running=False, phase="idle", percent=0.0,
                 downloaded=0, total=0, speed=0.0, error="", message="已取消下载")
            return
        except Exception as e:
            last_err = "%s：%s" % (_display(c), e)
            _log("[下载] 失败（用时 %.1fs）：%s：%s" % (time.time() - attempt_t0, _display(c), e))
            if idx + 1 < len(ranked):
                _set(on_change, phase="downloading", downloaded=0, total=0, percent=0.0,
                     message="%s 下载失败，正在尝试下一条线路…" % _display(c))
            continue
        finally:
            try:
                if tmp_dir and os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass

    _set(on_change, running=False, phase="error", error=last_err or "全部下载源都失败了",
         message="下载失败")


def cleanup_temp():
    """兼容旧调用"""
    pass
