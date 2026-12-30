# -*- coding: utf-8 -*-
"""把 Nuitka standalone 产物打成 GitHub Release 用的发布 zip，并生成 latest.json 校验清单。

用法：
    python pack_release.py [build_out 目录] [release 目录]

说明：
  - zip 根目录直接放程序文件（解压即用目录里的全部内容），更新程序会按这个结构替换
  - 自动排除 ffmpeg.exe / ffprobe.exe（这两个由程序首次启动时下载）
  - 输出：
      1) release/xuyang-fission-tool-win64.zip
      2) release/latest.json（含 version / asset_name / size / sha256，供程序强制校验）
"""

import datetime
import hashlib
import json
import os
import re
import sys
import zipfile

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

APP_NAME = "旭阳的裂变工具"
RELEASE_ZIP_NAME = "xuyang-fission-tool-win64.zip"


def read_app_version(root):
    """从 core.py 解析 APP_VERSION，避免打包脚本导入 GUI 依赖"""
    core_py = os.path.join(root, "core.py")
    try:
        with open(core_py, "r", encoding="utf-8") as f:
            txt = f.read(8192)
        m = re.search(r'^\s*APP_VERSION\s*=\s*["\']([^"\']+)["\']', txt, re.M)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return "0.0.0"


def find_dist(build_out):
    """在 build_out 下找包含 exe 和 web/index.html 的目录"""
    if os.path.isfile(os.path.join(build_out, APP_NAME + ".exe")):
        return build_out
    for name in sorted(os.listdir(build_out)):
        d = os.path.join(build_out, name)
        if os.path.isdir(d) and os.path.isfile(os.path.join(d, APP_NAME + ".exe")):
            return d
    raise SystemExit("没在 %s 下找到 %s.exe，打包可能失败了" % (build_out, APP_NAME))


def main():
    root = os.path.dirname(os.path.abspath(__file__))
    build_out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "build_out")
    release_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(root, "release")
    dist = find_dist(build_out)
    os.makedirs(release_dir, exist_ok=True)
    out_zip = os.path.join(release_dir, RELEASE_ZIP_NAME)

    skip = {"ffmpeg.exe", "ffprobe.exe"}
    n = 0
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dp, _dn, fn in os.walk(dist):
            for f in sorted(fn):
                if f.lower() in skip:
                    continue
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, dist).replace("\\", "/")
                z.write(p, rel)
                n += 1

    size = os.path.getsize(out_zip)
    h = hashlib.sha256()
    with open(out_zip, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    sha256 = h.hexdigest().lower()

    version = read_app_version(root)
    manifest = {
        "version": version,
        "asset_name": RELEASE_ZIP_NAME,
        "size": size,
        "sha256": sha256,
        "built_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    manifest_path = os.path.join(release_dir, "latest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print("发布包：%s" % out_zip)
    print("校验清单：%s" % manifest_path)
    print("版本号：%s  文件数：%d  大小：%.2f MB" % (version, n, size / 1048576.0))
    print("SHA256：%s" % sha256)
    print("提示：上传 GitHub Release 时请同时上传 %s 和 latest.json" % RELEASE_ZIP_NAME)


if __name__ == "__main__":
    main()
