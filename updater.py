# -*- coding: utf-8 -*-
"""程序内检查更新 / 下载更新包 / 原子替换程序目录（基于 GitHub Releases）

安全与稳定性增强：
  1. 严格 SemVer 比较：正确处理预发布标签（14.2.0-beta.1 < 14.2.0）与尾部补零（14.2 == 14.2.0）。
  2. ETag 条件请求 + 12 小时静默冷却 + 「跳过此版本」持久化（data/update_state.json），避免触 60/h 限流。
  3. 强制 SHA256 校验：优先取 GitHub API asset.digest，其次取同 Release 的 latest.json；
     缺少 SHA256 时禁止通过第三方镜像自动安装，防止 MITM 投毒。
  4. 严格 Zip-Slip 校验（含 Windows 盘符绕过防护）。
  5. 目录级原子切换（Rename-Swap）+ 失败自动回滚 + 启动后静默清理 *_old 备份。
  6. 共享 net_utils：并发测速早停、urllib 代理支持、末线失速保护、支持取消。
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile

import net_utils

GITHUB_REPO = "f1069157801/video-fission-tool"

_API_LATEST = "https://api.github.com/repos/{repo}/releases/latest"
_UA = "XuyangFissionUpdater/2.0"

GITHUB_MIRRORS = [
    ("gh-proxy.org 镜像", "https://gh-proxy.org/"),
    ("gh-proxy 镜像", "https://gh-proxy.com/"),
]
_PROBE_SECONDS = 3.0
_PROBE_BYTES = 4 * 1024 * 1024
_EARLY_STOP_SPEED = 3 * 1024 * 1024
_SILENT_COOLDOWN_SEC = 12 * 3600


def _log(msg):
    try:
        import logger
        logger.log_info(msg)
    except Exception:
        pass


def repo_slug():
    return (os.environ.get("FISSION_UPDATE_REPO") or GITHUB_REPO or "").strip()


def _state_path():
    base = os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
        "旭阳的裂变工具", "data",
    )
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "update_state.json")


def _load_state():
    try:
        p = _state_path()
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _save_state(st):
    try:
        p = _state_path()
        tmp = "%s.%d.tmp" % (p, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception:
        pass


def ignore_version(tag):
    """记住用户选择「跳过此版本」的 tag"""
    st = _load_state()
    st["ignored_version"] = str(tag or "").strip()
    _save_state(st)


def clear_ignored_version():
    st = _load_state()
    if "ignored_version" in st:
        st.pop("ignored_version", None)
        _save_state(st)


_SEMVER_RE = re.compile(
    r"^\s*[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.\-]+))?(?:\+[0-9A-Za-z.\-]+)?\s*$"
)
_PRE_KEYWORDS = ("alpha", "beta", "rc", "pre", "dev", "preview", "snapshot")


def _parse_version(v):
    """严格 SemVer 解析，返回 (nums_tuple_trimmed, is_prerelease, prerelease_key)。
    - 尾部零等价：14.2 == 14.2.0
    - 预发布版低于正式版：14.2.0-beta.1 < 14.2.0
    - 忽略非预发布后缀（如 -win64）避免误判为更高版本
    """
    s = str(v or "").strip()
    m = _SEMVER_RE.match(s)
    if not m:
        nums = [int(x) for x in re.findall(r"\d+", s)]
        while len(nums) > 1 and nums[-1] == 0:
            nums.pop()
        return (tuple(nums) if nums else (0,), False, ())
    nums = [int(x) for x in m.group(1).split(".")]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    pre = (m.group(2) or "").strip()
    if not pre:
        return (tuple(nums), False, ())
    low = pre.lower()
    is_pre = any(k in low for k in _PRE_KEYWORDS)
    if not is_pre:
        # 类似 -win64 / -portable 这样的平台后缀，不当作更高版本也不当作预发布
        return (tuple(nums), False, ())
    parts = []
    for tok in re.split(r"[.\-]", low):
        if tok.isdigit():
            parts.append((0, int(tok), ""))
        elif tok:
            parts.append((1, 0, tok))
    return (tuple(nums), True, tuple(parts))


def is_newer(latest, current):
    n1, pre1, pk1 = _parse_version(latest)
    n2, pre2, pk2 = _parse_version(current)
    # 按较长长度补零比较主版本号
    mlen = max(len(n1), len(n2))
    p1 = n1 + (0,) * (mlen - len(n1))
    p2 = n2 + (0,) * (mlen - len(n2))
    if p1 != p2:
        return p1 > p2
    # 主版本号相同：正式版 > 预发布版
    if pre1 != pre2:
        return (not pre1) and pre2
    if pre1 and pre2:
        return pk1 > pk2
    return False


def _fetch_latest_manifest_sha(manifest_url, asset_name):
    """尝试从同 Release 的 latest.json 附件读取 sha256"""
    if not manifest_url:
        return ""
    candidates = [manifest_url]
    if manifest_url.startswith("https://github.com/"):
        for _lbl, prefix in GITHUB_MIRRORS:
            candidates.append(prefix + manifest_url)
    for u in candidates:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                sha = str(data.get("sha256") or "").strip().lower()
                aname = str(data.get("asset_name") or "").strip()
                if re.fullmatch(r"[0-9a-f]{64}", sha):
                    if not aname or not asset_name or aname.lower() == asset_name.lower():
                        return "sha256:" + sha
        except Exception:
            continue
    return ""


def _parse_release_data(data, repo, cur):
    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV")
    assets = []
    manifest_url = ""
    for a in data.get("assets") or []:
        name = str(a.get("name") or "")
        dl_url = str(a.get("browser_download_url") or "")
        if not (name and dl_url):
            continue
        if name.lower() == "latest.json":
            manifest_url = dl_url
            continue
        if not name.lower().endswith(".zip"):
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

    if asset and not (asset.get("digest") or "").strip() and manifest_url:
        sha = _fetch_latest_manifest_sha(manifest_url, asset["name"])
        if sha:
            asset["digest"] = sha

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


def check_update(current_version, force=False):
    """查询 GitHub 最新 Release（支持 ETag 缓存、12h 静默冷却与跳过版本）"""
    repo = repo_slug()
    cur = str(current_version or "")
    if not repo:
        return {
            "ok": False, "configured": False, "current": cur, "repo": "",
            "message": "还没有配置更新仓库：请在 updater.py 里填写 GITHUB_REPO（格式：用户名/仓库名）",
        }

    st = _load_state()
    ignored = str(st.get("ignored_version") or "").strip()
    now = time.time()

    # 非强制（启动静默检查）命中 12h 冷却缓存时直接复用，减少 API 消耗
    if not force and st.get("repo") == repo and isinstance(st.get("cached_release"), dict):
        last_ts = float(st.get("last_check_ts") or 0.0)
        if now - last_ts < _SILENT_COOLDOWN_SEC:
            res = _parse_release_data(st["cached_release"], repo, cur)
            res["cached"] = True
            res["ignored"] = bool(ignored and res.get("latest") == ignored)
            return res

    url = _API_LATEST.format(repo=repo)
    headers = {"User-Agent": _UA, "Accept": "application/vnd.github+json"}
    if st.get("repo") == repo and st.get("etag"):
        headers["If-None-Match"] = str(st["etag"])

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            etag = resp.headers.get("ETag") or ""
        st.update({
            "repo": repo,
            "etag": etag,
            "last_check_ts": now,
            "cached_release": data,
        })
        _save_state(st)
    except urllib.error.HTTPError as e:
        if e.code == 304 and isinstance(st.get("cached_release"), dict):
            st["last_check_ts"] = now
            _save_state(st)
            res = _parse_release_data(st["cached_release"], repo, cur)
            res["cached"] = True
            res["ignored"] = bool(ignored and res.get("latest") == ignored)
            return res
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

    res = _parse_release_data(data, repo, cur)
    res["ignored"] = bool(ignored and res.get("latest") == ignored)
    return res


def _asset_candidates(url, allow_mirrors=True):
    out = []
    if allow_mirrors and url.startswith("https://github.com/"):
        for label, prefix in GITHUB_MIRRORS:
            out.append((label, prefix + url))
    out.append(("GitHub 源站", url))
    return out


def _route_variants(url, allow_mirrors=True):
    pairs = _asset_candidates(url, allow_mirrors=allow_mirrors)
    proxies = net_utils.http_proxies()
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


def _report(on_progress, st):
    if on_progress:
        try:
            on_progress(st)
        except Exception:
            pass


def download_asset(asset, dest_dir, on_progress=None, cancel_event=None):
    """下载 Release 附件到 dest_dir，返回 (本地路径, sha256)。
    强制安全策略：必须存在合法 SHA256（来自 GitHub asset.digest 或 latest.json）；
    缺失 SHA256 时拒绝自动安装，防止第三方镜像 MITM 投毒。
    """
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, asset.get("name") or "update.zip")
    total = int(asset.get("size") or 0)

    want = ""
    digest = (asset.get("digest") or "").strip().lower()
    if digest.startswith("sha256:"):
        want = digest.split(":", 1)[1].strip()
    elif re.fullmatch(r"[0-9a-f]{64}", digest):
        want = digest

    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise RuntimeError(
            "该版本发布信息缺少 SHA256 校验值（请确认 Release 包含 latest.json 或 GitHub 摘要），"
            "为保障安全已停止自动下载，请点击「打开发布页」手动下载更新。"
        )

    routes = _route_variants(asset["url"], allow_mirrors=True)
    curl = net_utils.find_curl()
    ordered = routes
    if curl and len(routes) > 1:
        _report(on_progress, {"phase": "probing", "message": "正在并发检测更新包下载线路…"})
        with ThreadPoolExecutor(max_workers=min(4, len(routes))) as ex:
            fut_map = {
                ex.submit(
                    net_utils.probe_url_speed,
                    r["url"], r["mode"], r["proxy"], curl, _UA,
                    _PROBE_SECONDS, _PROBE_BYTES, cancel_event
                ): r for r in routes
            }
            for fut in as_completed(fut_map):
                r = fut_map[fut]
                try:
                    res = fut.result()
                    r["speed"] = float(res.get("speed") or 0.0)
                except Exception:
                    r["speed"] = 0.0
                _log("[更新] 测速 %s → %.0f KB/s" % (_route_name(r), r["speed"] / 1024.0))
        good = sorted([r for r in routes if r["speed"] > 0], key=lambda r: (-r["speed"], r["idx"]))
        bad = [r for r in routes if r["speed"] <= 0]
        ordered = good + bad
        _log("[更新] 测速排序：" + " > ".join(
            "%s(%s)" % (_route_name(r), ("%.0f KB/s" % (r["speed"] / 1024.0)) if r["speed"] > 0 else "没测通")
            for r in ordered))

    last_err = ""
    for k, r in enumerate(ordered):
        if cancel_event is not None and cancel_event.is_set():
            raise net_utils.DownloadCancelled("已取消更新下载")
        t0 = time.time()
        try:
            _log("[更新] 第 %d/%d 条线路开始：%s" % (k + 1, len(ordered), _route_name(r)))

            def _on_prog(dl, tot, spd):
                eff_tot = tot or total
                _report(on_progress, {
                    "phase": "downloading", "downloaded": dl, "total": eff_tot,
                    "percent": round(min(100.0, dl * 100.0 / eff_tot), 1) if eff_tot else 0.0,
                    "speed": spd,
                })

            _dl, _tot, got = net_utils.download_file(
                url=r["url"], dest=dest,
                mode=r["mode"], proxy=r["proxy"],
                curl=curl, ua=_UA, total=total,
                on_progress=_on_prog,
                guard=(k + 1 < len(ordered)),
                guard_limit=150000, guard_time=15,
                last_stall_limit=50 * 1024, last_stall_time=30,
                cancel_event=cancel_event,
            )
            if want != got:
                raise RuntimeError("更新包校验失败（SHA256 不一致），已放弃安装")
            _log("[更新] 下载成功：%s（用时 %.1fs）" % (_route_name(r), time.time() - t0))
            return dest, got
        except net_utils.DownloadCancelled:
            raise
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
    """安全解压更新包（防 Windows 盘符 Zip-Slip），返回 (程序根目录, exe 文件名)"""
    os.makedirs(extract_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        for m in z.infolist():
            if m.is_dir():
                continue
            target = net_utils.safe_zip_target(extract_dir, m.filename)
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


# 目录级原子切换（Rename-Swap）+ 失败回滚；若目录被外部占用无法重命名则降级为带校验的 robocopy /MIR
_APPLY_SCRIPT = r"""param(
    [int]$OldPid,
    [string]$Src,
    [string]$Dst,
    [string]$ExeName,
    [string]$WorkDir
)
$ErrorActionPreference = 'Stop'
$Dst = $Dst.TrimEnd('\', '/')
$Src = $Src.TrimEnd('\', '/')
$backup = $Dst + '_old'
$staging = $Dst + '_staging'
$logFile = Join-Path $WorkDir 'apply_update.log'

function Write-Log($m) {
    try { Add-Content -Path $logFile -Value ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $m) -Encoding UTF8 } catch {}
}

# 1. 等旧进程退出（最多 60 秒）
for ($i = 0; $i -lt 120; $i++) {
    if (-not (Get-Process -Id $OldPid -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 800

# 2. 清理历史残留的 _old / _staging
foreach ($d in @($backup, $staging)) {
    if (Test-Path $d) {
        try { Remove-Item -Recurse -Force $d -ErrorAction SilentlyContinue } catch {}
    }
}

# 3. 准备同卷 staging，并把需要保留的本地文件（ffmpeg/ffprobe/自定义源配置）复制进 staging
$swapped = $false
try {
    New-Item -ItemType Directory -Path $staging -Force | Out-Null
    robocopy $Src $staging /E /R:2 /W:1 | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "staging copy failed: $LASTEXITCODE" }

    foreach ($keep in @('ffmpeg.exe', 'ffprobe.exe', 'ffmpeg_source.txt', 'ffmpeg_manifest.json')) {
        $kp = Join-Path $Dst $keep
        if (Test-Path $kp) {
            Copy-Item -Path $kp -Destination (Join-Path $staging $keep) -Force
        }
    }

    # 4. 优先尝试原子目录 Rename-Swap
    $leafOld = Split-Path $backup -Leaf
    $leafDst = Split-Path $Dst -Leaf
    Rename-Item -Path $Dst -NewName $leafOld -ErrorAction Stop
    try {
        Rename-Item -Path $staging -NewName $leafDst -ErrorAction Stop
        $swapped = $true
        Write-Log "Rename-Swap succeeded"
    } catch {
        Write-Log "Second rename failed, rolling back: $_"
        if (Test-Path $backup) {
            Rename-Item -Path $backup -NewName $leafDst -ErrorAction SilentlyContinue
        }
        throw
    }
} catch {
    Write-Log "Rename-Swap unavailable, falling back to robocopy: $_"
    if (Test-Path $staging) { Remove-Item -Recurse -Force $staging -ErrorAction SilentlyContinue }
    # 降级路径：先备份再 /MIR 覆盖，失败时从备份回滚
    robocopy $Dst $backup /E /XF ffmpeg.exe ffprobe.exe /R:1 /W:1 | Out-Null
    if ($LASTEXITCODE -lt 8) {
        robocopy $Src $Dst /MIR /XF ffmpeg.exe ffprobe.exe ffmpeg_source.txt ffmpeg_manifest.json /R:3 /W:1 | Out-Null
        if ($LASTEXITCODE -ge 8) {
            Write-Log "robocopy /MIR failed ($LASTEXITCODE), restoring backup"
            robocopy $backup $Dst /E /XF ffmpeg.exe ffprobe.exe /R:2 /W:1 | Out-Null
        } else {
            $swapped = $true
            Write-Log "robocopy /MIR succeeded"
        }
    }
}

# 5. 启动新版本
$exe = Join-Path $Dst $ExeName
if (Test-Path $exe) {
    Start-Process -FilePath $exe -WorkingDirectory $Dst
}

# 6. 清理临时目录（含 WorkDir 本身）
Start-Sleep -Milliseconds 500
Remove-Item -Recurse -Force $Src -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force $WorkDir -ErrorAction SilentlyContinue
"""


def launch_applier(src_root, dst_root, exe_name, old_pid, work_dir):
    """写入并启动 PowerShell 替换脚本（隐藏窗口）；调用方随后应尽快优雅退出当前进程"""
    os.makedirs(work_dir, exist_ok=True)
    ps1 = os.path.join(work_dir, "apply_update.ps1")
    with open(ps1, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(_APPLY_SCRIPT)
    flags = net_utils.no_window()
    if os.name == "nt":
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    cmd = [
        "powershell.exe", "-NoProfile", "-WindowStyle", "Hidden",
        "-ExecutionPolicy", "Bypass", "-File", ps1,
        "-OldPid", str(int(old_pid)),
        "-Src", src_root,
        "-Dst", dst_root.rstrip("\\/"),
        "-ExeName", exe_name,
        "-WorkDir", work_dir,
    ]
    subprocess.Popen(cmd, creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return ps1


def cleanup_old_backups(app_dir):
    """新版本正常启动后，静默清理上次更新留下的 *_old 与 *_staging 目录"""
    if not app_dir:
        return
    base = os.path.abspath(app_dir).rstrip("\\/")
    for suffix in ("_old", "_staging"):
        cand = base + suffix
        if os.path.isdir(cand):
            try:
                shutil.rmtree(cand, ignore_errors=True)
                _log("[更新] 已清理历史更新目录：%s" % cand)
            except Exception:
                pass
