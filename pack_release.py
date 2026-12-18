# -*- coding: utf-8 -*-
"""把 Nuitka standalone 产物打成 GitHub Release 用的发布 zip。

用法：
    python pack_release.py [build_out 目录] [release 目录]

说明：
  - zip 根目录直接放程序文件（解压即用目录里的全部内容），更新程序会按这个结构覆盖
  - 自动排除 ffmpeg.exe / ffprobe.exe（这两个由程序首次启动时下载）
  - 输出 release/xuyang-fission-tool-win64.zip（纯 ASCII 文件名，GitHub 上传会丢掉中文），同时打印大小与 SHA256
"""

import hashlib
import os
import sys
import zipfile

APP_NAME = "旭阳的裂变工具"
# GitHub 上传附件会把中文名吞掉（只剩 -win64.zip），所以发布包用纯 ASCII 名
RELEASE_ZIP_NAME = "xuyang-fission-tool-win64.zip"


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
    print("发布包：%s" % out_zip)
    print("文件数：%d  大小：%.2f MB" % (n, size / 1048576.0))
    print("SHA256：%s" % h.hexdigest())


if __name__ == "__main__":
    main()
