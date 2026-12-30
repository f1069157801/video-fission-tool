# FFmpeg 合规说明（Source Offer）

本软件（旭阳的裂变工具 开源版）的视频处理功能依赖 **FFmpeg** 的命令行程序 `ffmpeg.exe` 与 `ffprobe.exe`。

## 一、分发方式

从 V14.0.0 起，本仓库与安装包**不再包含** `ffmpeg.exe`、`ffprobe.exe` 二进制文件：

- 程序首次启动时会检测程序目录是否存在这两个文件，不存在时提示用户从第三方构建站或公共镜像下载：
  - 清华 PyPI `imageio-ffmpeg`（封装 gyan.dev essentials 构建）：<https://pypi.tuna.tsinghua.edu.cn/simple/imageio-ffmpeg/>
  - npmmirror `@ffprobe-installer/win32-x64`：<https://registry.npmmirror.com/@ffprobe-installer/win32-x64>
  - gyan.dev / GyanD GitHub Releases：<https://www.gyan.dev/ffmpeg/builds/> 、<https://github.com/GyanD/codexffmpeg/releases>
  - BtbN / GitHub Releases：<https://github.com/BtbN/FFmpeg-Builds/releases>
- 下载得到的文件保存在用户自己的程序目录中，仅本机使用。
- 本软件未对 FFmpeg 作任何修改，也未将 FFmpeg 代码以静态或动态链接方式并入本软件自身代码，仅通过独立进程调用。

## 二、许可证

FFmpeg 的 Windows 常见构建（gyan.dev 的 full / essentials、BtbN 的 gpl）启用了 `--enable-gpl`（多数还启用了 `--enable-version3`），因此这些二进制受 **GNU General Public License version 3（GPLv3）** 约束。

- GPLv3 全文：`docs/LICENSES/GPLv3.txt`，或 <https://www.gnu.org/licenses/gpl-3.0.txt>
- FFmpeg 官网：<https://ffmpeg.org/> ；法律说明：<https://ffmpeg.org/legal.html>

## 三、源码获取

如果你从本软件获得了或通过本软件的引导下载了 FFmpeg 二进制，对应的完整源代码可以从以下渠道获取：

1. FFmpeg 官方源码仓库：<https://git.ffmpeg.org/ffmpeg.git> 或 <https://github.com/FFmpeg/FFmpeg>
2. 构建发布方页面（可查到对应版本的版本号与构建信息）：
   - <https://www.gyan.dev/ffmpeg/builds/>
   - <https://github.com/BtbN/FFmpeg-Builds/releases>
3. 如上述渠道因网络等原因无法访问，可通过本项目的 GitHub 仓库 Issue 联系维护者索取对应源代码副本（<https://github.com/f1069157801/video-fission-tool/issues>，收到请求后 30 日内提供）。

> 说明：FFmpeg 的具体版本由用户下载时的构建站决定（例如 gyan.dev 的 `ffmpeg-release-essentials.zip` 会随上游更新）。若你对外重新分发包含 FFmpeg 二进制的打包文件，请自行附上对应版本的源代码获取方式与 GPLv3 全文，以履行 GPLv3 义务。

## 四、重新编译

获取对应版本的 FFmpeg 源码后，可按 FFmpeg 官方文档编译：

```bash
./configure --enable-gpl --enable-version3 <其它参数按需>
make -j
```

## 五、边界说明

FFmpeg 与本软件是两个相互独立的程序，本软件通过命令行参数调用 `ffmpeg.exe` / `ffprobe.exe` 完成视频处理。若你不希望使用 GPLv3 组件，可以自行替换为符合你要求的 FFmpeg 构建（例如 LGPL 配置的构建，但可能缺少本软件用到的某些编码器/滤镜），将可执行文件放在程序目录即可。
