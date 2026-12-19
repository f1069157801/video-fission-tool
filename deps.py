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

其中 GitHub 上的两个源会自动多出一组「gh-proxy 镜像」线路（镜像地址 = gh-proxy.com/ + 原始地址），
测速探针会把它和源站、直连/代理一起比，哪个快走哪个；镜像挂了/慢了自动落回源站。

可以用环境变量 FISSION_FFMPEG_URL 或程序目录下 ffmpeg_source.txt 指定自建镜像（单个 zip，含两个 exe）。
"""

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
}

SOURCES = [
    DOMESTIC_SOURCE,
    {
        "name": "BtbN / GitHub Releases",
        "label": "GPL 版（约 205 MB）",
        "url": "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    },
    {
        "name": "GyanD / GitHub Releases",
        "label": "essentials 版（约 119 MB）",
        "url": "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
    },
    {
        "name": "gyan.dev 官方构建",
        "label": "essentials 版（约 119 MB）",
        "url": "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    },
]

# GitHub 下载加速镜像（前缀式：镜像地址 = 前缀 + 原始 GitHub 地址）
# 只对 https://github.com/ 开头的地址生效；镜像不通或慢时，测速探针会把流量排回源站
GITHUB_MIRRORS = [
    ("gh-proxy 镜像", "https://gh-proxy.com/"),
]

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) XuyangFissionToolsDownloader/1.0"
_TARGET_FILES = ("ffmpeg.exe", "ffprobe.exe")
_PROBE_SECONDS = 2.5
_PROBE_BYTES = 1536 * 1024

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


def _candidates(sources=None):
    """展开所有「源 × 线路（镜像 / 源站）× 直连或代理」组合"""
    srcs = sources if sources is not None else _sources()
    modes = [("direct", "直连", "")]
    for p in _http_proxies():
        modes.append(("proxy", "代理", p))
    out = []
    for s in srcs:
        for route_label, url in _routes(s["url"]):
            for mode, mlabel, proxy in modes:
                c = {
                    "name": s["name"], "label": s.get("label", ""), "url": url,
                    "route_label": route_label,
                    "mode": mode, "mode_label": mlabel, "proxy": proxy,
                    "speed": 0.0,
                }
                if s.get("kind") == "pair":
                    c["kind"] = "pair"
                    c["url2"] = s["url2"]
                    c["sha256"] = s["sha256"]
                    c["sha256_2"] = s["sha256_2"]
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


def _probe_candidate(c, curl):
    """快速测一个候选线路的下载速度（字节/秒）；失败返回 0"""
    t0 = time.time()
    got = 0
    try:
        if curl:
            cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "4"]
            cmd += _curl_proxy_args(c)
            cmd += ["-A", _UA, c["url"]]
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
            return got / max(0.001, time.time() - t0) if got > 0 else 0.0
        opener = _urllib_opener(c)
        req = urllib.request.Request(c["url"], headers={"User-Agent": _UA})
        deadline = t0 + _PROBE_SECONDS
        with opener.open(req, timeout=5) as resp:
            while got < _PROBE_BYTES and time.time() < deadline:
                chunk = resp.read(65536)
                if not chunk:
                    break
                got += len(chunk)
        return got / max(0.001, time.time() - t0) if got > 0 else 0.0
    except Exception:
        return 0.0


def _rank_candidates(cands, curl, on_change=None):
    """逐个测速，按速度从快到慢排序；没测通的排在最后（仍会作为兜底尝试）"""
    total = len(cands)
    for i, c in enumerate(cands):
        _set(on_change, phase="probing",
             message="正在测速（%d/%d）：%s …" % (i + 1, total, _display(c)))
        c["speed"] = _probe_candidate(c, curl)
        _log("[下载] 测速 %s → %s" % (
            _display(c),
            ("%.1f KB/s" % (c["speed"] / 1024.0)) if c["speed"] > 0 else "没测通"))
    good = sorted([c for c in cands if c["speed"] > 0], key=lambda x: -x["speed"])
    bad = [c for c in cands if c["speed"] <= 0]
    _log("[下载] 测速排序：" + " > ".join(
        "%s(%s)" % (_display(c), ("%.0fKB/s" % (c["speed"] / 1024.0)) if c["speed"] > 0 else "0")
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


def _download_with_curl(c, zip_path, curl, total, on_change, guard=False):
    cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "20",
           "-o", zip_path, "-A", _UA]
    if guard:
        # 还有备用线路时：连续 15 秒低于 150 KB/s 就中止，交给下一线路重试
        # （GitHub 下载速度会抽风，探针选中时快、下载中途变慢的情况要能自愈）。
        # 这里不加 --retry：否则中止后还会在同一个慢源上白等重试。
        cmd += ["--speed-limit", "150000", "--speed-time", "15"]
    else:
        cmd += ["--retry", "2", "--retry-delay", "2"]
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


def _download_one_file(part_c, path, curl, on_change, guard):
    """下单个文件（curl 或 urllib 兜底），返回 (已下载字节, 总字节)"""
    total = _head_size(part_c, curl) if curl else 0
    if curl:
        return _download_with_curl(part_c, path, curl, total, on_change, guard=guard)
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

    last_err = ""
    for idx, c in enumerate(ranked):
        tmp_dir = None
        try:
            tmp_dir = tempfile.mkdtemp(prefix="fftools_")
            guard = (idx + 1 < len(ranked))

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
                    d, t = _download_one_file(part_c, path, curl, on_change, guard)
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
                dl, total = _download_one_file(c, zip_path, curl, on_change, guard)

                if not zipfile.is_zipfile(zip_path):
                    raise RuntimeError("下载到的文件不是有效的 zip 压缩包")

                _set(on_change, phase="extracting", downloaded=dl, total=total or dl,
                     message="下载完成，正在解压 ffmpeg.exe / ffprobe.exe…")
                _extract_tools(zip_path, target_dir)

            _set(on_change, phase="verifying", message="正在验证组件能否运行…")
            ok, why = verify_tools(target_dir)
            if not ok:
                raise RuntimeError(why)

            _log("[下载] 成功：%s（%.1f MB）" % (_display(c), (dl or 0) / 1048576.0))
            _set(on_change, running=False, phase="done", percent=100.0,
                 downloaded=dl, total=total or dl, message="组件已就绪")
            try:
                if tmp_dir and os.path.isdir(tmp_dir):
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                pass
            return
        except Exception as e:
            last_err = "%s：%s" % (_display(c), e)
            _log("[下载] 失败：%s：%s" % (_display(c), e))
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
