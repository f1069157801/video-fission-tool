# -*- coding: utf-8 -*-
"""程序内检查更新 / 下载更新包 / 覆盖程序目录（基于 GitHub Releases）

发布新版本时的约定：
  1. 用 build.bat 打包，得到 release/xxx-win64.zip（程序目录整包，不含 ffmpeg/ffprobe）
  2. 在 GitHub 仓库创建 Release，tag 用版本号（如 v14.0.1），把 zip 作为附件上传
  3. 程序会把 tag 和 core.APP_VERSION 比较；有新版本时下载附件、
     校验 SHA256（GitHub API 返回 asset.digest 时）→ 等待主进程退出 →
     备份旧目录 → 覆盖程序文件（保留程序目录里的 ffmpeg.exe / ffprobe.exe）→ 重启

下载更新包走「镜像 / 源站 × 直连 / 系统代理」多条线路：先用 curl 试拉几秒测速，
按速度排先后，优先最快的线路；失败或中途持续变慢自动换下一条。
所有子进程都带 CREATE_NO_WINDOW，不弹黑框。
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

# ★ 发布前改成自己的 GitHub 仓库，格式 "用户名/仓库名"（例如 "yourname/video-fission"）
#   也可以用环境变量 FISSION_UPDATE_REPO 临时覆盖（方便本地测试）
GITHUB_REPO = "f1069157801/video-fission-tool"

_API_LATEST = "https://api.github.com/repos/{repo}/releases/latest"
_UA = "XuyangFissionUpdater/1.0"

# Release 附件下载加速镜像（前缀式：镜像地址 = 前缀 + 原始 GitHub 地址）
# 下载前会先测速：镜像 / 源站、直连 / 代理哪个快走哪个，失败或中途变慢自动换下一条
GITHUB_MIRRORS = [
    ("gh-proxy 镜像", "https://gh-proxy.com/"),
]
_PROBE_SECONDS = 4.0
_PROBE_BYTES = 4 * 1024 * 1024


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _log(msg):
    try:
        import logger
        logger.log_info(msg)
    except Exception:
        pass


def repo_slug():
    return (os.environ.get("FISSION_UPDATE_REPO") or GITHUB_REPO or "").strip()


def _ver_tuple(v):
    nums = []
    cur = ""
    for ch in str(v or ""):
        if ch.isdigit():
            cur += ch
        elif cur:
            nums.append(int(cur))
            cur = ""
    if cur:
        nums.append(int(cur))
    return tuple(nums) if nums else (0,)


def is_newer(latest, current):
    return _ver_tuple(latest) > _ver_tuple(current)


def check_update(current_version):
    """查询 GitHub 最新 Release，返回给界面显示的字典（不抛异常）"""
    repo = repo_slug()
    cur = str(current_version or "")
    if not repo:
        return {
            "ok": False, "configured": False, "current": cur, "repo": "",
            "message": "还没有配置更新仓库：请在 updater.py 里填写 GITHUB_REPO（格式：用户名/仓库名）",
        }
    url = _API_LATEST.format(repo=repo)
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": _UA, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            msg = "仓库里还没有发布版本（Release）"
        elif e.code in (403, 429):
            msg = "GitHub 接口访问受限（网络代理或频率限制），请稍后再试"
        else:
            msg = "GitHub 返回错误：HTTP %s" % e.code
        return {"ok": False, "configured": True, "current": cur, "repo": repo, "message": msg}
    except Exception as e:
        return {
            "ok": False, "configured": True, "current": cur, "repo": repo,
            "message": "检查更新失败（网络原因）：%s" % e,
        }

    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV")
    assets = []
    for a in data.get("assets") or []:
        name = str(a.get("name") or "")
        dl_url = str(a.get("browser_download_url") or "")
        if not (name and dl_url and name.lower().endswith(".zip")):
            continue
        assets.append({
            "name": name,
            "url": dl_url,
            "size": int(a.get("size") or 0),
            "digest": str(a.get("digest") or ""),
        })
    asset = None
    for a in assets:
        low = a["name"].lower()
        if "win64" in low or "windows" in low:
            asset = a
            break
    if asset is None and assets:
        asset = assets[0]

    return {
        "ok": True,
        "configured": True,
        "repo": repo,
        "has_update": is_newer(latest, cur),
        "current": cur,
        "latest": tag or ("v" + latest),
        "notes": str(data.get("body") or ""),
        "html_url": str(data.get("html_url") or ""),
        "published_at": str(data.get("published_at") or ""),
        "asset": asset,
    }


def _asset_candidates(url):
    """更新包候选线路：GitHub 附件「镜像在前、源站在后」，其他地址只有源站"""
    out = []
    if url.startswith("https://github.com/"):
        for label, prefix in GITHUB_MIRRORS:
            out.append((label, prefix + url))
    out.append(("GitHub 源站", url))
    return out


def _clean_env():
    """去掉代理相关环境变量（走代理时用 -x 显式指定，直连时 --noproxy '*'）"""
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


def _route_variants(url):
    """展开「镜像/源站 × 直连/代理」所有线路"""
    pairs = _asset_candidates(url)
    proxies = _http_proxies()
    out = []
    idx = 0
    for label, u in pairs:
        modes = [("direct", "直连", "")]
        for p in proxies:
            modes.append(("proxy", "代理", p))
        for mode, mlabel, proxy in modes:
            out.append({
                "label": label, "mode_label": mlabel, "mode": mode, "proxy": proxy,
                "url": u, "idx": idx, "speed": 0.0,
            })
            idx += 1
    return out


def _route_name(r):
    return "%s（%s）" % (r["label"], r["mode_label"])


def _proxy_args(mode, proxy):
    return ["--noproxy", "*"] if mode == "direct" else ["-x", proxy]


def _find_curl():
    """系统自带 curl.exe（Win10 1803+ 随系统附带）；没有返回空串"""
    p = shutil.which("curl")
    if p:
        return p
    cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    return cand if os.path.exists(cand) else ""


def _kill_quiet(proc):
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _probe_route(route, curl):
    """用 curl 试拉最多 _PROBE_SECONDS 秒（最多 _PROBE_BYTES），返回平均速度（字节/秒）；失败返回 0"""
    if not curl:
        return 0.0
    cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "6", "-A", _UA]
    cmd += _proxy_args(route["mode"], route["proxy"])
    cmd.append(route["url"])
    t0 = time.time()
    got = 0
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, env=_clean_env(), creationflags=_no_window(),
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
                proc.wait(timeout=2)
            except Exception:
                pass
            try:
                proc.stdout.close()
            except Exception:
                pass
    except Exception:
        got = 0
    elapsed = max(0.001, time.time() - t0)
    return got / elapsed if got > 0 else 0.0


def _probe_url(url, curl):
    """兼容旧调用：测单个地址（直连）"""
    return _probe_route({"url": url, "mode": "direct", "proxy": "", "label": "", "mode_label": "直连"}, curl)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def _report(on_progress, st):
    if on_progress:
        try:
            on_progress(st)
        except Exception:
            pass


def _download_one(url, dest, total, on_progress, curl, guard, mode="direct", proxy=""):
    """从单个地址下载到 dest，返回文件 sha256；有 curl 用 curl（带速度兜底），否则用 urllib"""
    if curl:
        cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "20",
               "-o", dest, "-A", _UA]
        if guard:
            # 还有备用线路：连续 15 秒低于 150 KB/s 就中止，换下一条
            cmd += ["--speed-limit", "150000", "--speed-time", "15"]
        else:
            cmd += ["--retry", "2", "--retry-delay", "2"]
        cmd += _proxy_args(mode, proxy)
        cmd.append(url)
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, env=_clean_env(), creationflags=_no_window(),
        )
        t0 = time.time()
        last_emit = 0.0
        while proc.poll() is None:
            now = time.time()
            if now - last_emit >= 0.2:
                last_emit = now
                dl = os.path.getsize(dest) if os.path.exists(dest) else 0
                _report(on_progress, {
                    "phase": "downloading", "downloaded": dl, "total": total,
                    "percent": round(min(100.0, dl * 100.0 / total), 1) if total else 0.0,
                    "speed": dl / max(0.001, now - t0),
                })
            time.sleep(0.1)
        err = ""
        try:
            err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
            proc.stderr.close()
        except Exception:
            pass
        if proc.returncode != 0:
            raise RuntimeError("下载中断（结束码 %s）%s" % (
                proc.returncode, ("：" + err[:120]) if err else ""))
        return _sha256_file(dest)

    req = urllib.request.Request(
        url, headers={"User-Agent": _UA, "Accept": "application/octet-stream"})
    dl = 0
    t0 = time.time()
    last_emit = 0.0
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=30) as resp:
        if not total:
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except Exception:
                total = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                dl += len(chunk)
                now = time.time()
                if now - last_emit >= 0.2:
                    last_emit = now
                    _report(on_progress, {
                        "phase": "downloading", "downloaded": dl, "total": total,
                        "percent": round(min(100.0, dl * 100.0 / total), 1) if total else 0.0,
                        "speed": dl / max(0.001, now - t0),
                    })
    return h.hexdigest().lower()


def download_asset(asset, dest_dir, on_progress=None):
    """下载 Release 附件到 dest_dir，返回 (本地路径, sha256)；有 digest 时校验

    多条线路（镜像/源站 × 直连/代理）先测速排序，再逐条尝试：失败或中途变慢就换下一条。
    """
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, asset.get("name") or "update.zip")
    total = int(asset.get("size") or 0)
    routes = _route_variants(asset["url"])
    curl = _find_curl()
    ordered = routes
    if curl and len(routes) > 1:
        for i, r in enumerate(routes):
            _report(on_progress, {
                "phase": "probing",
                "message": "正在检测更新包下载线路（%d/%d）：%s …" % (i + 1, len(routes), _route_name(r)),
            })
            t0 = time.time()
            r["speed"] = _probe_route(r, curl)
            _log("[更新] 测速 %s → %.0f KB/s（%.2fs）" % (
                _route_name(r), r["speed"] / 1024.0, time.time() - t0))
        good = sorted([r for r in routes if r["speed"] > 0], key=lambda r: (-r["speed"], r["idx"]))
        bad = [r for r in routes if r["speed"] <= 0]
        ordered = good + bad
        _log("[更新] 测速排序：" + " > ".join(
            "%s(%s)" % (_route_name(r), ("%.0f KB/s" % (r["speed"] / 1024.0)) if r["speed"] > 0 else "没测通")
            for r in ordered))
    elif curl:
        ordered = routes
        _log("[更新] 只有一条线路，直接下载：%s" % _route_name(routes[0]))

    want = ""
    digest = (asset.get("digest") or "").strip().lower()
    if digest.startswith("sha256:"):
        want = digest.split(":", 1)[1].strip()

    last_err = ""
    for k, r in enumerate(ordered):
        t0 = time.time()
        try:
            _log("[更新] 第 %d/%d 条线路开始：%s" % (k + 1, len(ordered), _route_name(r)))
            got = _download_one(
                r["url"], dest, total, on_progress, curl,
                guard=(k + 1 < len(ordered)), mode=r["mode"], proxy=r["proxy"])
            if want and want != got:
                raise RuntimeError("更新包校验失败（SHA256 不一致），已放弃安装")
            _log("[更新] 下载成功：%s（用时 %.1fs）" % (_route_name(r), time.time() - t0))
            return dest, got
        except Exception as e:
            last_err = "%s：%s" % (_route_name(r), e)
            _log("[更新] 第 %d 条线路失败（%.1fs）：%s" % (k + 1, time.time() - t0, last_err))
            try:
                if os.path.exists(dest):
                    os.remove(dest)
            except Exception:
                pass
    raise RuntimeError("更新包下载失败（%s）" % (last_err or "没有可用的下载线路"))


def prepare_update(zip_path, extract_dir, exe_name=None):
    """解压更新包，返回 (程序根目录, exe 文件名)；只接受打包发布包"""
    os.makedirs(extract_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            if m.is_dir():
                continue
            name = m.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise RuntimeError("更新包里有非法路径，已放弃安装")
            target = os.path.join(extract_dir, *name.split("/"))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(m) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)

    found = None
    fallback = None
    want = (exe_name or "").lower()
    for dp, _dn, fn in os.walk(extract_dir):
        for f in fn:
            low = f.lower()
            if not low.endswith(".exe") or low in ("ffmpeg.exe", "ffprobe.exe"):
                continue
            if want and low == want:
                found = (dp, f)
                break
            if fallback is None:
                fallback = (dp, f)
        if found:
            break
    if not found:
        found = fallback
    if not found:
        raise RuntimeError("更新包里没有找到主程序 exe，可能下载到的是源码包而不是打包发布包")
    root, exe = found
    if not os.path.exists(os.path.join(root, "web", "index.html")):
        raise RuntimeError("更新包目录结构不完整（缺少 web/index.html），已放弃安装")
    return root, exe


_APPLY_SCRIPT = r"""param(
    [int]$OldPid,
    [string]$Src,
    [string]$Dst,
    [string]$ExeName,
    [string]$WorkDir
)
$ErrorActionPreference = 'SilentlyContinue'

# 1. 等旧进程退出（最多 60 秒）
for ($i = 0; $i -lt 120; $i++) {
    if (-not (Get-Process -Id $OldPid -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 800

# 2. 备份旧目录（不含 ffmpeg / ffprobe，避免再复制上百 MB）
$backup = $Dst + '_old'
robocopy $Dst $backup /E /XF ffmpeg.exe ffprobe.exe /R:1 /W:1 | Out-Null

# 3. 覆盖新文件（保留程序目录里已有的 ffmpeg.exe / ffprobe.exe）
robocopy $Src $Dst /E /XF ffmpeg.exe ffprobe.exe /R:3 /W:1 | Out-Null

# 4. 启动新版本
$exe = Join-Path $Dst $ExeName
if (Test-Path $exe) {
    Start-Process -FilePath $exe -WorkingDirectory $Dst
}

# 5. 清理临时解压目录
Remove-Item -Recurse -Force $Src -ErrorAction SilentlyContinue
Remove-Item -Force (Join-Path $WorkDir 'apply_update.ps1') -ErrorAction SilentlyContinue
"""


def launch_applier(src_root, dst_root, exe_name, old_pid, work_dir):
    """写入并启动 PowerShell 替换脚本（隐藏窗口）；调用方随后应尽快退出当前进程"""
    os.makedirs(work_dir, exist_ok=True)
    ps1 = os.path.join(work_dir, "apply_update.ps1")
    with open(ps1, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(_APPLY_SCRIPT)
    flags = _no_window()
    if os.name == "nt":
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    cmd = [
        "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden",
        "-ExecutionPolicy", "Bypass", "-File", ps1,
        "-OldPid", str(int(old_pid)),
        "-Src", src_root,
        "-Dst", dst_root,
        "-ExeName", exe_name,
        "-WorkDir", work_dir,
    ]
    subprocess.Popen(cmd, creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return ps1
