# -*- coding: utf-8 -*-
"""共享网络下载、代理探测、测速与安全校验工具（供 deps.py 与 updater.py 共用）"""

import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request


class DownloadCancelled(RuntimeError):
    """用户主动取消下载/测速"""


def no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def find_curl():
    """系统自带 curl.exe（Win10 1803+ 随系统附带）；没有返回空串"""
    p = shutil.which("curl")
    if p:
        return p
    cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    return cand if os.path.exists(cand) else ""


def clean_env():
    """去掉代理相关环境变量（走代理时用 -x 显式指定，直连时 --noproxy '*'）"""
    env = os.environ.copy()
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy"):
            env.pop(k, None)
    return env


def http_proxies():
    """当前机器配置的代理（环境变量 + Windows 系统代理），去重并正确关闭注册表句柄"""
    out = []
    for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        v = (os.environ.get(k) or "").strip()
        if v and v not in out:
            out.append(v)
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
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


def proxy_args(mode, proxy):
    if mode == "direct" or not proxy:
        return ["--noproxy", "*"]
    return ["-x", proxy]


def urllib_opener(mode, proxy):
    if mode == "direct" or not proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def kill_quiet(proc):
    try:
        if proc is not None and proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def safe_zip_target(base_dir, member_name):
    """校验 zip 条目路径防止 Zip-Slip（含 Windows 盘符绕过如 C:/... 或 D:evil.exe）。
    返回规范化后的安全目标路径；非法路径抛出 RuntimeError。
    """
    raw = str(member_name or "").replace("\\", "/")
    if not raw or raw.startswith("/") or ":" in raw:
        raise RuntimeError("压缩包包含非法路径：%s" % member_name)
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise RuntimeError("压缩包包含非法上级路径：%s" % member_name)
    real_base = os.path.realpath(base_dir)
    real_target = os.path.realpath(os.path.join(real_base, *parts))
    try:
        common = os.path.commonpath([real_base, real_target])
    except ValueError:
        raise RuntimeError("压缩包路径跨盘符越界：%s" % member_name)
    if common != real_base or real_target == real_base:
        raise RuntimeError("压缩包路径越界：%s" % member_name)
    return real_target


def check_dir_writable(path):
    """预检目录是否可写（防止装在 C:\\Program Files 等只读目录下载完才失败）。
    返回 (ok: bool, err_msg: str)。
    """
    try:
        os.makedirs(path, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".write_test_", dir=path)
        os.close(fd)
        os.remove(probe)
        return True, ""
    except Exception as e:
        return False, str(e)


def probe_url_speed(url, mode="direct", proxy="", curl="", ua="Mozilla/5.0",
                    max_seconds=2.5, max_bytes=4 * 1024 * 1024, cancel_event=None):
    """测单个地址的下载速度，返回 {ok, speed, bytes, elapsed}。支持 cancel_event 中断。"""
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "speed": 0.0, "bytes": 0, "elapsed": 0.0}
    t0 = time.time()
    got = 0
    try:
        if curl:
            cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "4"]
            cmd += proxy_args(mode, proxy)
            cmd += ["-A", ua, url]
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL, env=clean_env(), creationflags=no_window(),
            )
            timer = threading.Timer(max_seconds, kill_quiet, args=(proc,))
            timer.start()
            try:
                while got < max_bytes:
                    if cancel_event is not None and cancel_event.is_set():
                        kill_quiet(proc)
                        break
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    got += len(chunk)
            finally:
                timer.cancel()
                kill_quiet(proc)
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        else:
            opener = urllib_opener(mode, proxy)
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            deadline = t0 + max_seconds
            with opener.open(req, timeout=5) as resp:
                while got < max_bytes and time.time() < deadline:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    got += len(chunk)
    except Exception:
        got = 0
    elapsed = max(0.001, time.time() - t0)
    if got <= 0 or (cancel_event is not None and cancel_event.is_set()):
        return {"ok": False, "speed": 0.0, "bytes": 0, "elapsed": elapsed}
    return {"ok": True, "speed": got / elapsed, "bytes": got, "elapsed": elapsed}


def download_file(url, dest, mode="direct", proxy="", curl="", ua="Mozilla/5.0",
                  total=0, on_progress=None, guard=False,
                  guard_limit=150000, guard_time=15,
                  last_stall_limit=50 * 1024, last_stall_time=30,
                  cancel_event=None):
    """下载单个文件到 dest，返回 (downloaded, total, sha256_hex)。
    - 有 curl 用 curl（均启用失速中止：有备用线路用 guard_limit/guard_time，末线用放宽阈值）
    - 无 curl 退回 urllib（正确应用代理设置 + 手动失速检测）
    - 全程响应 cancel_event，取消时抛 DownloadCancelled
    """
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("已取消下载")

    def _emit(dl, tot, spd):
        if on_progress:
            try:
                on_progress(dl, tot, spd)
            except Exception:
                pass

    if curl:
        cmd = [curl, "-sS", "-L", "--fail", "--connect-timeout", "20",
               "-o", dest, "-A", ua]
        if guard:
            cmd += ["--speed-limit", str(int(guard_limit)), "--speed-time", str(int(guard_time))]
        else:
            stall_limit = min(int(guard_limit), int(last_stall_limit))
            stall_time = max(int(guard_time), int(last_stall_time))
            cmd += ["--speed-limit", str(stall_limit), "--speed-time", str(stall_time),
                    "--retry", "2", "--retry-delay", "2"]
        cmd += proxy_args(mode, proxy)
        cmd.append(url)
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, env=clean_env(), creationflags=no_window(),
        )
        t0 = time.time()
        last_emit = 0.0
        cancelled = False
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                kill_quiet(proc)
                break
            now = time.time()
            if now - last_emit >= 0.2:
                last_emit = now
                try:
                    size = os.path.getsize(dest)
                except OSError:
                    size = 0
                _emit(size, total, size / max(0.001, now - t0))
            time.sleep(0.1)
        err = ""
        try:
            err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
            proc.stderr.close()
        except Exception:
            pass
        if cancelled:
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            raise DownloadCancelled("已取消下载")
        if proc.returncode != 0:
            raise RuntimeError("下载中断（退出码 %s）%s" % (
                proc.returncode, ("：" + err[:140]) if err else ""))
        try:
            size = os.path.getsize(dest)
        except OSError:
            size = 0
        final_total = total or size
        _emit(size, final_total, size / max(0.001, time.time() - t0))
        return size, final_total, sha256_file(dest)

    # urllib 兜底：正确携带代理 + 失速保护 + 取消支持
    opener = urllib_opener(mode, proxy)
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    dl = 0
    t0 = time.time()
    last_emit = 0.0
    stall_limit = int(guard_limit) if guard else min(int(guard_limit), int(last_stall_limit))
    stall_time = int(guard_time) if guard else max(int(guard_time), int(last_stall_time))
    win_start = t0
    win_bytes = 0
    h = hashlib.sha256()
    with opener.open(req, timeout=30) as resp:
        if not total:
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except Exception:
                total = 0
        with open(dest, "wb") as f:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelled("已取消下载")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                dl += len(chunk)
                win_bytes += len(chunk)
                now = time.time()
                if now - win_start >= stall_time:
                    win_speed = win_bytes / max(0.001, now - win_start)
                    if win_speed < stall_limit:
                        raise RuntimeError("下载持续过慢（%.0f KB/s < %d KB/s），已中止换线" % (
                            win_speed / 1024.0, stall_limit // 1024))
                    win_start = now
                    win_bytes = 0
                if now - last_emit >= 0.2:
                    last_emit = now
                    _emit(dl, total, dl / max(0.001, now - t0))
    final_total = total or dl
    _emit(dl, final_total, dl / max(0.001, time.time() - t0))
    return dl, final_total, h.hexdigest().lower()
