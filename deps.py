# -*- coding: utf-8 -*-
"""ffmpeg / ffprobe 自动下载器（开源版不随仓库/安装包分发这两个大文件）

首次启动时如果程序目录里没有 ffmpeg.exe / ffprobe.exe，界面会弹出一层遮罩，
显示下载进度，下载完解压到程序目录（与主程序 exe 同级），之后启动直接检测到，
不再联网。

下载前会先做一次快速测速（探针）：对「每个下载源 × 每条线路（直连 / 系统代理）」
各拉一小段数据（约 1.5 MB、最多 2.5 秒），按实际速度从快到慢排序，自动选最快的；
最快的失败时再按顺序换下一个。下载引擎优先用系统自带 curl.exe（Win10 1803+ 都有），
没有 curl 时退回 Python urllib。

下载源：
  1. 国内镜像（清华 PyPI + npmmirror，实测几十 MB/s）：
       ffmpeg.exe  ← 清华 PyPI 的 imageio-ffmpeg wheel（9.0.2，gyan.dev essentials 构建）
       ffprobe.exe ← npmmirror 的 @ffprobe-installer/win32-x64 tgz（5.1.0）
     两个文件都按写死的 sha256 校验
  2. BtbN / GitHub Releases   GPL 版（约 205 MB，单 zip 含两个 exe）
  3. GyanD / GitHub Releases  essentials 版（约 119 MB，单 zip 含两个 exe）
  4. gyan.dev 官方构建        essentials 版（约 119 MB，单 zip 含两个 exe）

下完先试编 0.2 秒 nvenc：若报「minimum required nvidia driver / nvenc api version」，
说明这份构建的 NVENC 要求比本机显卡驱动新，按 LEGACY_SOURCES 逐档换用兼容旧驱动的构建：
  1) ffmpeg 2026-01-26（GyanD 同提交构建，与 V13 自带 ffmpeg 同代；运行时按驱动支持的 NVENC 接口版本自动向下兼容）
  2) ffmpeg 7.1（国内镜像 wheel）
  3) ffmpeg 4.2.2（国内镜像 wheel，最后兜底）
每一档都单独下载并试编 nvenc，哪一档通过就替换 ffmpeg.exe（ffprobe 沿用主源的），全不通过则保留主版本。
老版 ffmpeg（4.2.2）的 nvenc 不认 p4 preset，参数由 nvenc_args() 按构建自动切换。

其中 GitHub 地址会自动多出几条加速镜像线路（镜像地址 = 镜像前缀 + 原始地址：gh-proxy.org、ghproxy.net、gh-proxy.com），
测速探针会把它们和源站、直连/代理一起比，哪个快走哪个；镜像挂了/慢了自动落回源站/下一条。
下载中途持续低于阈值会中止换线；最后一条线路也设有放宽的失速中止（<50KB/s 持续 30 秒），不会无限挂住。

可以用环境变量 FISSION_FFMPEG_URL 或程序目录下 ffmpeg_source.txt 指定自建镜像（单个 zip，含两个 exe）。
"""

import errno
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipfile

# 国内镜像：两个文件分开下（sha256 写死，下载后校验）
DOMESTIC_SOURCE = {
    "kind": "pair",
    "name": "国内镜像（清华 + npmmirror）",
    "label": "ffmpeg 9.0.2 + ffprobe 5.1.0（约 68 MB）",
    "url": "https://pypi.tuna.tsinghua.edu.cn/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl",
    "url2": "https://registry.npmmirror.com/@ffprobe-installer/win32-x64/-/win32-x64-5.1.0.tgz",
    "sha256": "c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7",
    "sha256_2": "97992b5e3b651c7df625831fd369eecc5ec0e9532ac98921138b1c4fbc8de96e",
    # 两个包的实际总大小（字节）：用来按「预计耗时 = 大小 ÷ 实测速度」排先后
    "size_hint": 38893844 + 28822426,
}

SOURCES = [
    DOMESTIC_SOURCE,
    {
        "name": "BtbN / GitHub Releases",
        "label": "GPL 版（约 205 MB）",
        "size_hint": 205 * 1024 * 1024,
        "url": "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    },
    {
        "name": "GyanD / GitHub Releases",
        "label": "essentials 版（约 119 MB）",
        "size_hint": 119 * 1024 * 1024,
        "url": "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
    },
    {
        "name": "gyan.dev 官方构建",
        "label": "essentials 版（约 119 MB）",
        "size_hint": 119 * 1024 * 1024,
        "url": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    },
]

# 旧显卡驱动兜底：新版 ffmpeg 的 nvenc 对 NVIDIA 驱动版本有门槛
# （实测 gyan 9.0.2 构建要求驱动 ≥610.00，旧驱动上 nvenc 直接报 minimum required nvidia driver）。
# 主源下载完会先试编一次 nvenc：报驱动要求不够就按下面顺序逐档换用，每档都「下载 → 解包单独试编
# 0.2 秒 nvenc → 通过才替换 ffmpeg.exe（ffprobe 沿用主源下的）」，不通过继续下一档；全部不通过保留主版本。
# 顺序：
#  1) ffmpeg 2026-01-26 ← GyanD GitHub Release「2026-01-26-git-fe0813d6e2」essentials zip（108 MB）
#                        与 V13 自带 ffmpeg（同提交 full_build）同代：工作机实测 V13/V12 这份旧驱动能正常用，
#                        因为 2026-01 的代码按驱动支持的 NVENC 接口版本自动向下兼容（二进制里已无写死的
#                        "最低驱动 551.76" 这类映射表），而 7.1 wheel 里写死了 551.76，旧驱动直接被拒。
#  2) ffmpeg 7.1        ← imageio-ffmpeg 0.6.0 wheel（31 MB，清华 + 腾讯镜像）
#  3) ffmpeg 4.2.2      ← imageio-ffmpeg 0.5.1 wheel（23 MB，清华 + 腾讯镜像；老版 preset 不认 p4，参数见 nvenc_args()）
# 已去掉 6.1.1：GitHub 87MB 整包在国内常下不动，且比 2026-01 更老、兼容性不如第 1 档。
LEGACY_SOURCES = [
    {
        "kind": "zip",
        "version": "2026-01-26",
        "name": "GyanD / GitHub Releases 2026-01-26（与 V13 同款构建）",
        "label": "ffmpeg 2026-01-26 essentials（与 V13 同款构建，约 108 MB）",
        "url": "https://github.com/GyanD/codexffmpeg/releases/download/2026-01-26-git-fe0813d6e2/ffmpeg-2026-01-26-git-fe0813d6e2-essentials_build.zip",
        "sha256": "53d675939066e66bff0e2e9aa69d5573caac227d8c934bd6059600225d7a4d7b",
        "size_hint": 108335350,
    },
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
    },
]

# GitHub 下载加速镜像（前缀式：镜像地址 = 前缀 + 原始 GitHub 地址）
# 只对 https://github.com/ 开头的地址生效；镜像不通或慢时，测速探针会把流量排回源站
GITHUB_MIRRORS = [
    ("gh-proxy.org 镜像", "https://gh-proxy.org/"),
    ("ghproxy.net 镜像", "https://ghproxy.net/"),
    ("gh-proxy 镜像", "https://gh-proxy.com/"),
]

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) XuyangFissionToolsDownloader/1.0"
_TARGET_FILES = ("ffmpeg.exe", "ffprobe.exe")
_PROBE_SECONDS = 2.5
_PROBE_BYTES = 4 * 1024 * 1024  # 每个候选最多拉 4MB（2.5 秒内拉多少算多少），避免只测到首包突发
# 最后一条下载线路的失速中止阈值（bytes/s、秒）：低于它持续这么久就中止，避免网络卡死时无限等待
_LAST_STALL_LIMIT = 50 * 1024
_LAST_STALL_TIME = 30

_STATE_LOCK = threading.Lock()
_STATE = {
    "running": False,
    # idle / probing（测速选线） / downloading / extracting / verifying / done / error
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
    """写进程序日志（方便下载慢/失败时排查；logger 不可用就静默跳过）"""
    try:
        import logger
        logger.log_info(msg)
    except Exception:
        pass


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


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _find_curl():
    """系统自带 curl.exe（Win10 1803+ 随系统附带）；没有返回空串"""
    p = shutil.which("curl")
    if p:
        return p
    cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    return cand if os.path.exists(cand) else ""


def _clean_env():
    """去掉代理相关的环境变量（需要走代理时由命令行参数显式指定）"""
    env = os.environ.copy()
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy"):
            env.pop(k, None)
    return env


def _http_proxies():
    """当前机器配置的代理（环境变量 + Windows 系统代理），去重"""
    out = []
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = (os.environ.get(k) or "").strip()
        if v and v not in out:
            out.append(v)
    if os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            )
            enable, _t = winreg.QueryValueEx(key, "ProxyEnable")
            if enable:
                server, _t = winreg.QueryValueEx(key, "ProxyServer")
                server = str(server or "").strip()
                if "=" in server:
                    kv = dict(x.split("=", 1) for x in server.split(";") if "=" in x)
                    server = kv.get("https") or kv.get("http") or ""
                server = server.strip()
                if server:
                    if "://" not in server:
                        server = "http://" + server
                    if server not in out:
                        out.append(server)
        except Exception:
            pass
    return out


def _routes(url):
    """给一个下载地址生成线路：GitHub 地址「镜像在前、源站在后」，其他地址只有源站"""
    out = []
    if url.startswith("https://github.com/"):
        for label, prefix in GITHUB_MIRRORS:
            out.append((label, prefix + url))
    out.append(("", url))
    return out


def _source_urls(s):
    """同一个源可以有多条下载地址（例如同一个 wheel 同时放清华、腾讯镜像）"""
    if s.get("url"):
        return [s["url"]]
    return list(s.get("urls") or [])


def _candidates(sources=None):
    """展开所有「源 × 线路（镜像 / 源站）× 直连或代理」组合"""
    srcs = sources if sources is not None else _sources()
    modes = [("direct", "直连", "")]
    for p in _http_proxies():
        modes.append(("proxy", "代理", p))
    out = []
    for s in srcs:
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
            for route_label, url in _routes(raw):
                if host_lbl:
                    route_label = (host_lbl + "·" + route_label) if route_label else host_lbl
                for mode, mlabel, proxy in modes:
                    c = {
                        "name": s["name"], "label": s.get("label", ""), "url": url,
                        "route_label": route_label,
                        "mode": mode, "mode_label": mlabel, "proxy": proxy,
                        "speed": 0.0, "size_hint": s.get("size_hint", 0),
                        "version": s.get("version", ""),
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


def _curl_proxy_args(c):
    if c["mode"] == "direct":
        return ["--noproxy", "*"]
    return ["-x", c["proxy"]]


def _urllib_opener(c):
    if c["mode"] == "direct":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    p = c["proxy"]
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": p, "https": p}))


def _kill_quiet(proc):
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _probe_url(c, url, curl):
    """测一个具体地址的下载速度：返回 {ok, speed, bytes, elapsed}；没拉到数据 speed=0"""
    t0 = time.time()
    got = 0
    try:
        if curl:
            cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "4"]
            cmd += _curl_proxy_args(c)
            cmd += ["-A", _UA, url]
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=_clean_env(), creationflags=_no_window(),
            )
            timer = threading.Timer(_PROBE_SECONDS, _kill_quiet, args=(proc,))
            timer.start()
            try:
                while got < _PROBE_BYTES:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    got += len(chunk)
            finally:
                timer.cancel()
                _kill_quiet(proc)
                try:
                    proc.stdout.close()
                    proc.stderr.close()
                except Exception:
                    pass
        else:
            opener = _urllib_opener(c)
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            deadline = t0 + _PROBE_SECONDS
            with opener.open(req, timeout=5) as resp:
                while got < _PROBE_BYTES and time.time() < deadline:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    got += len(chunk)
    except Exception:
        got = 0
    elapsed = max(0.001, time.time() - t0)
    if got <= 0:
        return {"ok": False, "speed": 0.0, "bytes": 0, "elapsed": elapsed}
    return {"ok": True, "speed": got / elapsed, "bytes": got, "elapsed": elapsed}


def _probe_candidate(c, curl):
    """测一个候选线路的下载速度（字节/秒）。
    国内镜像是两个文件（ffmpeg wheel + ffprobe tgz），两个都要测；任一个不通整条线路记为 0，
    免得测速只看第一个文件很快、下载到第二个文件才卡住/失败。失败返回 0。
    """
    if c.get("kind") == "pair" and c.get("url2"):
        r1 = _probe_url(c, c["url"], curl)
        r2 = _probe_url(c, c["url2"], curl)
        c["probe"] = {"parts": [r1, r2]}
        if not (r1["ok"] and r2["ok"]):
            return 0.0
        total_b = r1["bytes"] + r2["bytes"]
        total_t = r1["elapsed"] + r2["elapsed"]
        return total_b / max(0.001, total_t)
    r = _probe_url(c, c["url"], curl)
    c["probe"] = {"parts": [r]}
    return r["speed"]


# 各源解压后需要下载的总大小（字节），用来算「预计耗时」；自定义源未知，按 120MB 估
_DEFAULT_ZIP_SIZE = 120 * 1024 * 1024
_DEFAULT_PAIR_SIZE = 68 * 1024 * 1024


def _size_hint(c):
    size = c.get("size_hint") or 0
    if size > 0:
        return float(size)
    return float(_DEFAULT_PAIR_SIZE if c.get("kind") == "pair" else _DEFAULT_ZIP_SIZE)


def _probe_text(c):
    """日志里展示的测速明细：单文件给速率；国内镜像给两个文件各自的速率"""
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


def _rank_candidates(cands, curl, on_change=None):
    """逐个测速，按「预计耗时 = 大小 ÷ 实测速度」从短到长排序。
    这样 68MB 的国内镜像即使测速略低于 205MB 的 BtbN，也会因为总耗时更短排前面；
    没测通的排最后（仍会作为兜底尝试，不会丢）。
    """
    total = len(cands)
    for i, c in enumerate(cands):
        _set(on_change, phase="probing",
             message="正在测速（%d/%d）：%s …" % (i + 1, total, _display(c)))
        t0 = time.time()
        c["speed"] = _probe_candidate(c, curl)
        spent = time.time() - t0
        if c["speed"] > 0:
            c["eta"] = _size_hint(c) / c["speed"]
            _log("[下载] 测速 %s → %s（耗时 %.2fs，共约 %.0f MB，预计 %.1f 秒完成）" % (
                _display(c), _probe_text(c), spent, _size_hint(c) / 1048576.0, c["eta"]))
        else:
            c["eta"] = 0.0
            _log("[下载] 测速 %s → 没测通（%s，耗时 %.2fs）" % (_display(c), _probe_text(c), spent))

    good = sorted([c for c in cands if c["speed"] > 0], key=lambda x: (x["eta"], -x["speed"]))
    bad = [c for c in cands if c["speed"] <= 0]
    _log("[下载] 测速排序（按预计耗时从短到长）：" + " > ".join(
        "%s(%s, 约%.1fs)" % (_display(c), _probe_text(c), c.get("eta") or 0.0)
        if c["speed"] > 0 else "%s(没测通)" % _display(c)
        for c in good + bad))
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
            stdin=subprocess.DEVNULL,
        )
        if r.returncode != 0 or b"ffmpeg version" not in r.stdout.lower():
            return False, "ffmpeg.exe 无法正常运行"
        r2 = subprocess.run(
            [fp, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=flags, timeout=20,
            stdin=subprocess.DEVNULL,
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
    """按这份 ffmpeg 构建返回 nvenc 编码 / 试编参数（core 和 deps 共用）。
    ffmpeg 4.4+ 的 preset 是 p1~p7、支持 -tune hq；4.2 这类老版 preset 是编号/老名字，
    传 p4 会直接报 Unable to parse option value "p4"，所以要按构建自动切换。"""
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


def _has_nvidia_gpu():
    """本机是否装了 NVIDIA 显卡驱动（有 nvidia-smi 就认为有 N 卡）"""
    try:
        if shutil.which("nvidia-smi"):
            return True
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        return os.path.exists(p)
    except Exception:
        return False


def _nvenc_probe(ffmpeg_path):
    """试编 0.2 秒黑屏，返回 (状态, 报错原文)。
    状态：ok＝nvenc 可用；driver＝这份 ffmpeg 的 nvenc 要求更高的 NVIDIA 驱动；
    bad＝其他原因失败；na＝不是 N 卡 / 没有该程序（不做判断）。"""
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


def _extract_single_tool(zip_path, out_path):
    """从 zip / wheel 里取出 ffmpeg.exe（不含 ffprobe）写到 out_path（.part 写完再替换）。
    兼容：imageio-ffmpeg wheel（imageio_ffmpeg/binaries/ffmpeg-win64-v7.1.exe）、
    GyanD 发布 zip（ffmpeg-8.0.1-essentials_build/bin/ffmpeg.exe）。"""
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        cands = [
            n for n in names
            if os.path.basename(n.replace("\\", "/")).lower().startswith("ffmpeg")
            and n.lower().endswith(".exe")
        ]
        if not cands:
            raise RuntimeError("压缩包里没有 ffmpeg.exe")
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
    """把 src 换成 dst。Windows 的 os.replace 不能跨卷（临时目录在 C:、程序目录在 F: 时报
    WinError 17「系统无法将文件移到不同的磁盘驱动器」）——跨卷时先复制到 dst 同目录的 .new
    临时文件，再同卷原子替换；同卷仍走一次 os.replace。"""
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
    """兼容旧调用：从 wheel 里取出 ffmpeg.exe 写到 out_path"""
    _extract_single_tool(wheel_path, out_path)


def _try_legacy_ffmpeg(target_dir, on_change, curl, guard_limit, guard_time, detail=""):
    """主 ffmpeg 的 nvenc 报「要求更高驱动」时，按 LEGACY_SOURCES 从新到老逐档换用旧版 ffmpeg：
    每档都下载 → 解包单独试编 0.2 秒 nvenc → 通过才替换程序目录里的 ffmpeg.exe（ffprobe 不动）。
    成功返回该档版本号（如 "7.1"）；全部不通过返回空串（保留当前版本）。"""
    tiers = [s for s in LEGACY_SOURCES if s and _source_urls(s)]
    if not tiers:
        return ""
    _log("[下载] 当前 ffmpeg 的 nvenc 要求更高驱动（%s），开始逐档尝试兼容旧驱动的旧版 ffmpeg（共 %d 档）" % (
        (detail or "原因未明")[:200], len(tiers)))
    last = ""
    for ti, s in enumerate(tiers):
        version = str(s.get("version") or s.get("label") or "旧版")
        label = s.get("label", "旧版")
        try:
            ranked = _rank_candidates(_candidates([s]), curl, None)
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
                _set(on_change, phase="probing",
                     source="%s（兼容旧驱动 %s，第 %d/%d 档）" % (_display(c), version, ti + 1, len(tiers)),
                     downloaded=0, total=c.get("size_hint") or 0, percent=0.0, speed=0.0, error="",
                     message="当前显卡驱动较旧，正在下载兼容旧驱动的 FFmpeg %s（第 %d/%d 档）…" % (
                         version, ti + 1, len(tiers)))
                _log("[下载] 旧驱动兜底下载：%s（第 %d/%d 档 %s）" % (
                    _display(c), ti + 1, len(tiers), version))
                _download_one_file(c, pkg, curl, on_change, idx + 1 < len(ranked),
                                   guard_limit=guard_limit, guard_time=guard_time)
                want = c.get("sha256") or ""
                if want and _sha256_file(pkg) != want:
                    raise RuntimeError("兼容版校验失败（sha256 不一致）")
                if not zipfile.is_zipfile(pkg):
                    raise RuntimeError("下载到的兼容版不是有效的 zip")
                stage = os.path.join(tmp_dir, "ffmpeg_stage.exe")
                _extract_single_tool(pkg, stage)
                st, dt = _nvenc_probe(stage)
                if st != "ok":
                    raise RuntimeError("该档 nvenc 试编未通过（%s）" % ((dt or st or "原因未明")[:160]))
                _replace_file(stage, os.path.join(target_dir, "ffmpeg.exe"))
                _log("[下载] 旧驱动兜底成功：已换用兼容旧驱动的 ffmpeg %s（%s，nvenc 试编通过）" % (
                    version, _display(c)))
                return version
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
        _STATE.update({
            "running": True, "phase": "probing", "percent": 0.0,
            "downloaded": 0, "total": 0, "speed": 0.0,
            "source": "", "message": "准备检测下载源…", "error": "",
        })
    t = threading.Thread(target=_worker, args=(target_dir, on_change), daemon=True)
    t.start()
    return True


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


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


def _extract_pair(wheel_path, tgz_path, target_dir):
    """国内镜像解包：wheel（zip）里取 ffmpeg.exe，tgz 里取 ffprobe.exe"""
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


def _head_size(c, curl):
    """用 HEAD 取压缩包总大小（拿不到返回 0，界面就只显示已下载多少）"""
    try:
        cmd = [curl, "-sS", "-I", "-L", "--max-time", "12", "-A", _UA]
        cmd += _curl_proxy_args(c)
        cmd.append(c["url"])
        r = subprocess.run(cmd, capture_output=True, timeout=25,
                           env=_clean_env(), creationflags=_no_window(),
                           stdin=subprocess.DEVNULL)
        txt = (r.stdout or b"").decode("latin-1", "replace")
        sizes = [int(m.group(1)) for m in re.finditer(r"(?im)^content-length:\s*(\d+)\s*$", txt)]
        return max(sizes) if sizes else 0
    except Exception:
        return 0


def _download_with_curl(c, zip_path, curl, total, on_change, guard=False,
                        guard_limit=150000, guard_time=15):
    cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "20",
           "-o", zip_path, "-A", _UA]
    if guard:
        # 还有备用线路时：持续低于阈值就中止，交给下一线路重试
        # （下载速度会抽风，探针选中时快、下载中途变慢的情况要能自愈）。
        # 这里不加 --retry：否则中止后还会在同一个慢源上白等重试。
        cmd += ["--speed-limit", str(int(guard_limit)), "--speed-time", str(int(guard_time))]
    else:
        # 最后一条线路也必须有失速中止：之前这里不限速，curl 遇到网络卡住（0 字节不动）会一直挂到天荒地老
        # （工作机实测卡在「正在下载 FFmpeg 6.1.1（第 2/3 档）…」不动）。放宽到 <50KB/s 持续 30 秒才中止，
        # 慢但在走的下载不受影响。
        stall_limit = min(int(guard_limit), _LAST_STALL_LIMIT)
        stall_time = max(int(guard_time), _LAST_STALL_TIME)
        cmd += ["--speed-limit", str(stall_limit), "--speed-time", str(stall_time),
                "--retry", "2", "--retry-delay", "2"]
    cmd += _curl_proxy_args(c)
    cmd.append(c["url"])
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env=_clean_env(), creationflags=_no_window(), stdin=subprocess.DEVNULL,
    )
    t0 = time.time()
    last_emit = 0.0
    while proc.poll() is None:
        now = time.time()
        if now - last_emit >= 0.2:
            last_emit = now
            try:
                size = os.path.getsize(zip_path)
            except OSError:
                size = 0
            _set(on_change, downloaded=size, total=total,
                 speed=size / max(0.001, now - t0))
        time.sleep(0.1)
    err = ""
    try:
        err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
        proc.stderr.close()
    except Exception:
        pass
    if proc.returncode != 0:
        raise RuntimeError("curl 下载失败（退出码 %s）%s" % (
            proc.returncode, ("：" + err[:140]) if err else ""))
    try:
        size = os.path.getsize(zip_path)
    except OSError:
        size = 0
    _set(on_change, downloaded=size, total=total or size,
         speed=size / max(0.001, time.time() - t0))
    return size, (total or size)


def _download_with_urllib(c, zip_path, on_change):
    opener = _urllib_opener(c)
    req = urllib.request.Request(c["url"], headers={"User-Agent": _UA})
    dl = 0
    total = 0
    t0 = time.time()
    last_emit = 0.0
    with opener.open(req, timeout=30) as resp:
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
                         speed=dl / max(0.001, now - t0))
    return dl, total or dl


def _download_one_file(part_c, path, curl, on_change, guard, guard_limit=150000, guard_time=15):
    """下单个文件（curl 或 urllib 兜底），返回 (已下载字节, 总字节)"""
    total = _head_size(part_c, curl) if curl else 0
    if curl:
        return _download_with_curl(part_c, path, curl, total, on_change, guard=guard,
                                   guard_limit=guard_limit, guard_time=guard_time)
    return _download_with_urllib(part_c, path, on_change)


def _worker(target_dir, on_change):
    try:
        os.makedirs(target_dir, exist_ok=True)
    except Exception as e:
        _set(on_change, running=False, phase="error",
             error="无法写入程序目录：%s" % e, message="下载失败")
        return

    curl = _find_curl()
    cands = _candidates()
    if not cands:
        _set(on_change, running=False, phase="error",
             error="没有可用的下载源", message="下载失败")
        return

    _set(on_change, phase="probing", message="正在检测各下载源的下载速度…")
    ranked = _rank_candidates(cands, curl, on_change)

    # 还有备用线路时，下载中持续慢于阈值就中止换线：
    # 最快测速够快（>=1MB/s）时阈值跟着抬到 150~600KB/s，10 秒就判慢；测速都很慢时仍用 150KB/s / 15 秒兜底
    best_speed = max([(c.get("speed") or 0.0) for c in ranked] or [0.0])
    guard_limit, guard_time = 150000, 15
    if best_speed >= 1024 * 1024:
        guard_limit = int(min(600000, max(150000, best_speed * 0.2)))
        guard_time = 10
    _log("[下载] 开始尝试最快的线路：%s（可切换线路 %d 条；变慢阈值 %d KB/s / %d 秒）" % (
        _display(ranked[0]), len(ranked), guard_limit // 1000, guard_time))

    last_err = ""
    for idx, c in enumerate(ranked):
        tmp_dir = None
        attempt_t0 = time.time()
        try:
            tmp_dir = tempfile.mkdtemp(prefix="fftools_")
            guard = (idx + 1 < len(ranked))
            eta_txt = ("，预计 %.1f 秒" % c["eta"]) if c.get("eta") else ""
            _log("[下载] 第 %d/%d 条线路开始：%s%s" % (idx + 1, len(ranked), _display(c), eta_txt))

            if c.get("kind") == "pair":
                # 国内镜像：ffmpeg（wheel）和 ffprobe（tgz）分两个文件下，逐个校验 sha256
                parts = [
                    ("ffmpeg 组件", c["url"], os.path.join(tmp_dir, "ffmpeg.whl"), c.get("sha256") or ""),
                    ("ffprobe 组件", c["url2"], os.path.join(tmp_dir, "ffprobe.tgz"), c.get("sha256_2") or ""),
                ]
                _log("[下载] 开始：%s" % _display(c))
                dl, total = 0, 0
                for pi, (label, url, path, want_sha) in enumerate(parts):
                    _set(on_change, phase="downloading",
                         source="%s · %s（%d/%d）" % (_display(c), label, pi + 1, len(parts)),
                         downloaded=0, total=0, percent=0.0, speed=0.0, error="",
                         message="正在从 %s 下载%s…" % (_display(c), label))
                    part_c = dict(c, url=url)
                    d, t = _download_one_file(part_c, path, curl, on_change, guard,
                                              guard_limit=guard_limit, guard_time=guard_time)
                    if want_sha:
                        got_sha = _sha256_file(path)
                        if got_sha != want_sha:
                            raise RuntimeError("%s 校验失败（sha256 不一致）" % label)
                    dl += d
                    total += (t or d)
                _set(on_change, phase="extracting", downloaded=dl, total=total or dl,
                     message="下载完成，正在解压 ffmpeg.exe / ffprobe.exe…")
                _extract_pair(parts[0][2], parts[1][2], target_dir)
            else:
                _log("[下载] 开始：%s" % _display(c))
                _set(on_change, phase="downloading", source=_display(c), downloaded=0,
                     total=0, percent=0.0, speed=0.0, error="",
                     message="正在从 %s 下载…" % _display(c))
                zip_path = os.path.join(tmp_dir, "ffmpeg.zip")
                dl, total = _download_one_file(c, zip_path, curl, on_change, guard,
                                               guard_limit=guard_limit, guard_time=guard_time)

                if not zipfile.is_zipfile(zip_path):
                    raise RuntimeError("下载到的文件不是有效的 zip 压缩包")

                _set(on_change, phase="extracting", downloaded=dl, total=total or dl,
                     message="下载完成，正在解压 ffmpeg.exe / ffprobe.exe…")
                _extract_tools(zip_path, target_dir)

            _set(on_change, phase="verifying", message="正在验证组件能否运行…")
            ok, why = verify_tools(target_dir)
            if not ok:
                raise RuntimeError(why)

            # 显卡编码兼容性：主 ffmpeg 的 nvenc 若要求更高驱动，逐档换用更老的 ffmpeg 并试编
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
                legacy_ver = _try_legacy_ffmpeg(target_dir, on_change, curl, guard_limit, guard_time, nv_dt)
                if not legacy_ver:
                    _log("[下载] 兼容旧驱动的 ffmpeg 各档都未成功，保留当前版本（显卡编码不可用时用 CPU）")

            took = time.time() - attempt_t0
            if legacy_ver:
                done_msg = "组件已就绪（已换用兼容旧驱动的 FFmpeg %s）" % legacy_ver
            elif legacy_tried:
                done_msg = "组件已就绪，但兼容旧驱动的 FFmpeg 没换成（仍用 CPU 编码，原因见下载日志）"
            else:
                done_msg = "组件已就绪"
            _log("[下载] 成功：%s（%.1f MB，用时 %.1fs，均速 %.0f KB/s）%s" % (
                _display(c), (dl or 0) / 1048576.0, took, (dl or 0) / 1024.0 / max(0.1, took),
                ("；最终 ffmpeg %s" % legacy_ver) if legacy_ver else ""))
            _set(on_change, running=False, phase="done", percent=100.0,
                 downloaded=dl, total=total or dl, message=done_msg)
            try:
                if tmp_dir and os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            return
        except Exception as e:
            last_err = "%s：%s" % (_display(c), e)
            _log("[下载] 失败（用时 %.1fs）：%s：%s" % (time.time() - attempt_t0, _display(c), e))
            try:
                if tmp_dir and os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            tmp_dir = None
            if idx + 1 < len(ranked):
                _set(on_change, phase="downloading", downloaded=0, total=0, percent=0.0,
                     message="%s 下载失败，正在尝试下一个线路…" % _display(c))
            continue

    _set(on_change, running=False, phase="error", error=last_err or "全部下载源都失败了",
         message="下载失败")


def cleanup_temp():
    """兼容用：正常流程里临时目录已在下载后清理"""
    pass
