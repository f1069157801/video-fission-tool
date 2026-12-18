# 第三方组件声明

本项目自身代码以 MIT 许可证开源（见根目录 `LICENSE`）。运行或打包时使用的第三方组件如下，均保留其各自许可证：

| 组件 | 用途 | 许可证 | 项目地址 |
|---|---|---|---|
| FFmpeg（运行时下载，不随仓库分发） | 视频拼接、转码、探测 | GPLv3（常见 Windows 构建） | https://ffmpeg.org/ |
| pywebview | 桌面窗口（WebView2） | BSD-3-Clause | https://github.com/r0x0r/pywebview |
| pythonnet / clr-loader | pywebview 的 .NET 桥接 | MIT | https://github.com/pythonnet/pythonnet |
| CustomTkinter | 旧版 Tk 文案中心回退界面 | MIT | https://github.com/TomSchimansky/CustomTkinter |
| Pillow | 图标 / 图像处理 | MIT-CMU | https://github.com/python-pillow/Pillow |
| darkdetect | CustomTkinter 依赖 | BSD-3-Clause | https://github.com/albertosottile/darkdetect |
| Nuitka（仅打包工具） | 生成独立可执行程序 | Apache-2.0 | https://nuitka.net/ |
| Python / Tcl-Tk | 运行时 | PSF License / Tcl-Tk License | https://www.python.org/ |

说明：
- FFmpeg 的合规说明与源码获取方式见 `docs/FFMPEG_COMPLIANCE.md`，GPLv3 全文见 `docs/LICENSES/GPLv3.txt`。
- 通过 `pip install -r requirements.txt` 安装时，各依赖包自带 LICENSE 文件随包分发。
