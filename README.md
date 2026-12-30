# 旭阳的信息流短视频裂变工具（开源版）

一个 Windows 桌面端**信息流短视频批量裂变 / 拼接工具**：把多条素材按权重随机组合成新的短视频，支持时长模式、段数模式、公式化三种拼接方式，带拼接预览、去重增强（随机变速 / 随机裁切 / BGM 干扰）、GPU 硬编加速，以及一个 AI 文案中心（文案库、仿写、Prompt 模板、产品资料、合规词库、金句库等）。

界面使用 WebView2（pywebview）+ 原生 HTML/CSS/JS，本地运行，数据全部保存在本机。

- 开源协议：MIT（见 `LICENSE`）
- 程序版本：`V14.3.0`

---

## 功能概览

**视频裂变（主界面）**
- 素材目录支持多文件夹 / 单文件，自动识别素材类型（开头、种草、口播促销、赠品、机制等）
- 三种拼接方式：时长（最短~最长区间）、段数（固定 N 段）、公式化（A 经典 / B 明星背书 / 自定义）
- 本次拼接预览：开启生成前就能看到每条成片由哪些素材、哪些类型组成
- 输出设置：分辨率 / 帧率 / 编码速度（智能·极速·稳定）/ 去重增强
- 命名规则：默认（日期-作者-项目名）、完整命名（项目名_序号）、智能命名（项目名-素材内容）
- 历史记录与组合去重，自动记录生成历史
- 自动检测 NVIDIA NVENC / Intel QSV / AMD AMF 硬件编码，失败自动回退 CPU
- **自动挑 FFmpeg 构建**：下载组件后先试编 nvenc，当前 ffmpeg 要求更新的显卡驱动时，自动按 ffmpeg 2026-01-26（与 V13 同款构建，按驱动支持的 NVENC 接口版本自动向下兼容）→ 7.1 → 4.2.2 逐档换用兼容旧驱动的版本（每档都下载、试编 nvenc，通过才替换 ffmpeg.exe，ffprobe 不动；程序目录不在 C: 盘时跨盘替换也走「复制到程序目录临时文件再同盘替换」，不会报 WinError 17；nvenc 参数按构建自动切换：新版 p4/-tune hq，4.2.2 用 medium）；GitHub 下载走多条加速镜像并测速选线；也可在下载遮罩 / GPU 诊断里点「用本机已有的 FFmpeg」直接选旧版程序目录（如 V13 文件夹）复用；主界面左栏宽度可拖动（分隔条，双击复位）
- **项目档案**：一个项目一份档案（存成 `data/projects.json`），记住素材目录、项目名称模板（`{日期}` 自动变当天）、输出目录、条数、拼接与命名方式；支持别名。不写死任何项目名或目录层级，换项目只是新建一份档案
- **自动建目录**（档案可选开关）：输出目录 = 输出根目录 \ 项目文件夹（可多级）\ 周期 \ 日期 \ 类型（裂变 / 种草）；`{周期}` 默认「本周一~本周六」，档案里也可选「本周一~本周五」；如果该目录下已有本周的周期文件夹（周五或周六写法）会自动沿用，不另起新目录
- **生成前检查**：项目名称里的日期不是今天会提醒一键改；素材目录是否属于本项目按「档案登记 / 历史用过的目录 / 项目名或别名关键词 / 母目录关键词 / 同一日期目录下的分类文件夹 / 同一周期目录」动态判断，同一项目新增日期目录、原始素材与裂变成片共用日期目录不会误报；无关目录、素材作者标签属于别的项目或不在档案里会列出文件提醒；确认框标明输出目录、条数、示例文件名
- **去重按项目分开**（可选开关，默认关＝所有项目共用历史）：打开后只拿同一项目档案的历史记录参与去重，新记录自动记下所属档案和本次素材目录
- **弹窗**：标题栏固定，内容区在窗口内自适应滚动，切换弹窗自动回到顶部（生成确认 / 生成完成提示 / 编辑档案等长内容不会截断顶部或顶到底部）
- **历史记录**：可按项目筛选；每条记录可「按这条再生成」（原样放回预览确认后出片）；顶栏「批量改名」把成片文件名里的旧日期改成今天或替换文字（先预览、不覆盖重名文件）
- **GPU 诊断**：输出设置里一键试编 nvenc / qsv / amf 并给出 ffmpeg 版本、显卡驱动、报错原文和判断（存 `data/gpu_diag.txt`），可当场重新下载覆盖 FFmpeg 组件

**AI 文案中心（单独窗口）**
- 文案库 / AI 创作 / AI 入库 / Prompt 模板 / 产品资料 / 合规词库 / 金句库 / 生成记录 / AI 设置
- 兼容 OpenAI 接口的任意服务商；API Key 使用 Windows DPAPI 本地加密保存，不上传

**开源版新增**
- **不再随仓库 / 安装包分发 FFmpeg**：首次启动如果在程序目录里找不到 `ffmpeg.exe` / `ffprobe.exe`，界面会弹出下载遮罩，自动下载并显示进度，解压到程序目录后即可使用；也可以手动放入后点「重新检测」
- **程序内检查更新**：启动后自动静默检查新版本（约 1.5 秒后开始，不阻塞界面），发现新版会弹出「发现新版本」窗口，可选「立即更新」（下载更新包、替换程序目录并自动重启，保留 `ffmpeg.exe` / `ffprobe.exe` 和用户数据）或「暂不更新」（下次启动再提醒），也可打开发布页面；没有新版、检查失败、正在下载组件或开着别的弹窗时不会打扰。也可以从「关于」→「检查更新」手动检查
- **更新下载不再弹黑框**：测速、下载、替换全程静默；镜像 / 源站 × 直连 / 代理全部测速后按最快线路下载，测速明细与每次尝试结果写进程序日志

---

## 快速开始

### 方式一：下载 Release 压缩包（推荐普通用户）

1. 到本仓库的 **Releases** 页面下载最新 `xuyang-fission-tool-win64.zip`
2. 解压到任意目录（例如 `D:\tools\旭阳的裂变工具`，**不要放在 `C:\Program Files` 等需要管理员权限的目录**）
3. 双击 `旭阳的裂变工具.exe`
4. 首次启动会提示下载 FFmpeg 组件（约 68~205 MB），点击下载后会先自动测速、选最快的下载源，等待完成即可

> 首次启动也可以手动准备组件：下载 Windows 版 FFmpeg（如 [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) 或 [BtbN](https://github.com/BtbN/FFmpeg-Builds/releases)），把其中的 `ffmpeg.exe`、`ffprobe.exe` 放到 `旭阳的裂变工具.exe` 旁边，再点界面上的「重新检测」。

### 方式二：从源码运行（开发者）

要求：Windows 10/11 x64、Python 3.10+（WebView2 Runtime 系统一般自带）。

```bat
pip install -r requirements.txt
python V13.py
```

源码运行同样会在程序目录（项目根目录）检测或下载 `ffmpeg.exe` / `ffprobe.exe`（已加入 `.gitignore`，不会进仓库）。

---

## 打包发布

打包使用 **Nuitka standalone（目录式）**，不再使用单文件模式：

```bat
build.bat
```

完成后得到：
- `build_out\` 下的程序目录（解压即用的全部文件，不含 ffmpeg / ffprobe，约 57 MB / 1000 个文件）
- `release\xuyang-fission-tool-win64.zip`（约 20 MB 出头，GitHub Releases 附件用）
- `release\latest.json`（含版本号、大小与 SHA256，随 zip 一并上传供客户端强制校验）

脚本会打印 zip 的 SHA256。上传 Release 时把 `xuyang-fission-tool-win64.zip` 与 `latest.json` 一并作为附件，tag 用版本号，例如 `v14.3.0`；同时把 `core.py` 里 `APP_VERSION` 改成对应版本号再打包（或直接推送 `v*` 标签由 GitHub Actions 自动云端打包发布）。

> 打包环境需要：Visual Studio Build Tools（C++ 工具链）、Windows SDK。`build.bat` 顶部的 Python / vcvars / SDK 路径可按本机情况修改。

### 让「检查更新」指向你的仓库

打开 `updater.py`，把开头的 `GITHUB_REPO` 改成自己的仓库：

```python
GITHUB_REPO = "你的GitHub用户名/仓库名"
```

程序会读取 `https://api.github.com/repos/<仓库>/releases/latest`，比较 `tag_name` 与 `APP_VERSION`，并下载 Release 里名字包含 `win64`（或第一个 `.zip`）的附件。GitHub API 返回 `digest` 时会校验 SHA256。

> 发布新版本流程：改版本号 → `build.bat` → 新建 Release（tag `v14.0.x`）→ 上传 `release\xuyang-fission-tool-win64.zip`。更新替换时会保留程序目录里已有的 `ffmpeg.exe` / `ffprobe.exe`，旧目录备份在旁边的 `*_old` 文件夹。

---

## 数据目录

所有用户数据保存在 `%LOCALAPPDATA%\旭阳的裂变工具\data\`：

| 文件 | 说明 |
|---|---|
| `config.json` | 界面设置、AI 接口配置（API Key 经 DPAPI 加密） |
| `history.json` | 生成历史（组合去重） |
| `probe_cache.json` | 素材探测缓存（时长 / 分辨率 / 帧率等） |
| `copywriting.db` | AI 文案中心数据库（SQLite WAL 模式） |
| `logs\` | 按日期保存的运行日志 |

程序目录与数据目录分离，覆盖更新程序不会丢配置和文案库。迁移机器可使用仓库里的 `backup_tool.py` 做数据备份/恢复。

---

## 目录结构

```
V13.py              程序入口（pywebview 主窗口）
core.py             核心逻辑：扫描、选材、组合、ffmpeg 处理、命名、历史
webui.py            主界面桥接层（pywebview JS API、事件推送、工具下载、更新）
deps.py             ffmpeg / ffprobe 检测与自动下载
updater.py          GitHub Releases 检查更新与自动替换
cw_webui.py         AI 文案中心网页界面桥接
cw_window.py        文案中心窗口入口（支持旧版 Tk 回退）
copywriting/        AI 文案中心（数据库、AI 客户端、Prompt、合规词库等）
web/                主界面前端（index.html / app.js / style.css）
web_cw/             文案中心前端
backup_tool.py      数据备份 / 恢复独立脚本
build.bat           Nuitka standalone 打包脚本
pack_release.py     把打包产物压成 Release zip
icon.ico            程序图标
docs/               FFmpeg 合规说明、第三方组件声明
```

## 常见问题

- **打不开 / 白屏**：确认系统已安装 Microsoft Edge WebView2 Runtime；程序启动时设置了 `--no-sandbox` 以兼容部分环境，若仍有问题请提 issue。
- **下载组件很慢或失败**：优先走国内镜像 —— `ffmpeg.exe` 取自清华 PyPI 的 `imageio-ffmpeg`（9.0.2），`ffprobe.exe` 取自 npmmirror 的 `@ffprobe-installer`（5.1.0），两个文件都按写死的 sha256 校验，国内实测几十 MB/s。点击下载后程序会先给所有下载源逐一测速（每个最多 2.5 秒、最多拉 4 MB；国内镜像的两个文件都会测，缺一个整条不用），按「预计耗时 = 文件大小 ÷ 实测速度」从短到长排序，自动选最快的那条线路下载，下载用系统自带的 curl.exe；最快的失败了或中途持续 10 秒低于阈值，会自动按顺序换下一条（测速 ≥1MB/s 时阈值会收到 150~600KB/s）。GitHub 上的两个源会自动多出一条 `gh-proxy.com` 镜像线路（镜像地址 = `https://gh-proxy.com/` + 原始地址），和源站、直连 / 代理一起比速度；如果国内直连 GitHub 很慢，测速会自动把流量切到镜像。也可以手动下载后把 `ffmpeg.exe`、`ffprobe.exe` 放到程序目录，再点「重新检测」。想用自己的镜像源，可以在程序目录放一个 `ffmpeg_source.txt`（一行一个 zip 直链），或设置环境变量 `FISSION_FFMPEG_URL`，它们也会一起参与测速。
- **检查更新失败 / 更新包下载慢**：国内访问 GitHub API 可能不稳定，稍后重试；检查更新不是启动必须功能，失败不影响使用。更新包下载同样先测 `gh-proxy.com` 镜像和 GitHub 源站的速度，再走最快的那条，失败或中途低于 150 KB/s 会自动换下一条线路（有 SHA256 校验，换线路不影响安装包完整性）。
- **从浏览器下载解压后启动闪退**：压缩包从网上下载会带上「来自 Internet」标记（Mark of the Web），不解锁时 .NET 会拒绝加载组件导致启动即退出。程序每次启动会自动清掉解压目录里这些标记，无需手动右键「解除锁定」；若仍异常，查看 `%LOCALAPPDATA%\旭阳的裂变工具\data\startup_error.log` 里的报错堆栈。
- **更新后快捷方式失效**：exe 文件名固定为 `旭阳的裂变工具.exe`（不带版本号），正常不会失效；若手动移动了目录请重新建快捷方式。

## 第三方组件与许可证

- FFmpeg（不随本项目分发，由用户运行时下载，GPLv3）——见 `docs/FFMPEG_COMPLIANCE.md`
- 其他组件（pywebview、CustomTkinter、pythonnet、Pillow、Nuitka 等）声明见 `docs/THIRD_PARTY.md`
