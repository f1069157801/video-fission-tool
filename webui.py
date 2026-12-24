# -*- coding: utf-8 -*-
"""
V13 网页界面桥接层
- pywebview 开窗，加载 web/index.html
- Api 类暴露给 JS 调用（前端用 window.pywebview.api.xxx()）
- core 的界面回调（ui_status / ui_log / ...）被换成推事件给前端
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime

import webview

import core
import deps
import logger
import updater

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_INDEX = os.path.join(HERE, "web", "index.html")

_window = None
_ready = threading.Event()
_q = []
_q_lock = threading.Lock()

_running = False
_stop_event = threading.Event()
_cw_proc = None          # AI 文案中心子进程

CHANGELOG = [
    ("V14.2.0", "2026-12-24", [
        "主窗口与文案中心统一为同一套石墨中性暗/亮双皮肤工作台风格：石墨灰明度阶梯 + 极细发丝边框 + 单一克制青绿主色，减少多层套框的闷堵感；校准暗/亮皮肤下次级文字、弱化按钮与错误态红字对比度（满足 WCAG AA）；移除顶栏发光圆点、冗余步骤编号与 emoji 标签，导航与分栏选中态统一为「柔和抬升面 + 左侧 3px 主色竖条」，主操作只留一个强调按钮",
        "主窗口（web/）：拼接预览改为剪辑轨道样式（中性表面 + 左侧 3px 类型色条 + 片段内显示单段时长，宽度与时长成比例）；拼接方式「时长 / 段数 / 公式」改为一体式分段切换；统计区去掉彩色、仅在「缺失类型 > 0」时高亮，缺失项折叠为可展开的「缺 N 类 ▾」；长输出路径默认只显示末尾 3 级目录（悬停看全路径）；运行日志默认折叠为底部单行摘要，点「开始生成」时自动展开",
        "文案中心（web_cw/）：侧栏统计整理为 2×2 紧凑数据网格；AI 创作 / AI 入库双栏改为视口等高、各自独立滚动，没有生成结果时空态按钮明确置灰禁用；修复 Prompt 页「检测到的变量」中文等宽混排重叠（中文回退无衬线，变量改用 code 胶囊样式）；精简文案库搜索框占位文字避免截断，datalist 输入框补上下拉箭头",
        "双端弹窗与无障碍：弹窗升级为原生 <dialog> + showModal()，支持焦点锁定、关闭后焦点回收、Esc 关闭与外部点击防误触（兼容不支持 closedby 的旧环境）；右上角统一为 × 图标按钮（配 aria-label），长表单底部操作栏吸底常驻；补全 label 关联及搜索 / 导航 / Tab 列表 / 菜单语义，支持方向键切页、Esc 关闭菜单并还原焦点、Toast 读屏播报；回车搜索 / 添加时判断输入法组合状态，避免中文输入法误触",
        "表单与表格：档案名、文案正文、产品名等必填项改为就地内联校验（required + aria-invalid / aria-describedby + role=alert，自动聚焦首个错误项，输入即清除）；素材明细表补齐 caption / thead / tbody / scope，数值列右对齐等宽数字，表格区域可键盘滚动；补齐 color-scheme、滚动条样式（不支持 scrollbar-color 的环境回退 WebKit 写法）与高对比模式兜底",
    ]),
    ("V14.1.5", "2026-12-22", [
        "改进素材目录归属检测：不再只认项目档案里固定登记的素材目录，改为综合「档案登记目录 / 历史记录用过的目录 / 路径里的项目名或别名 / 母目录关键词 / 同一日期目录下的分类文件夹 / 同一周期目录」动态判断；同一项目新增日期或分类目录（例如旧用 12.21 目录、本次新加 项目/12.22/种草）、原始素材与裂变成片共用日期目录时不会再误报「不在档案里」；确实无关的目录照旧提醒；生成记录会记下本次素材目录供以后识别",
        "修复生成确认 / 生成完成提示框、编辑档案等弹窗打开时顶部信息被卷上去（断头）、内容直接触底的问题：弹窗每次换内容都把内容区滚动位置归零；弹窗标题栏固定不滚动、内容区自适应高度并在内部滚动，整体高度限制在窗口内并留上下边距，内容再多也完整显示顶部信息与底部按钮",
        "目录模板的 {周期} 从「本周一~今天」改为「本周一~本周六」（默认）或「本周一~本周五」（档案里可选）；如果项目目录下已经有本周的周期文件夹（无论周五还是周六写法），自动沿用已有文件夹的名字，不另起新目录",
        "编辑档案页面的示例改成通用示例（项目A / 项目B、简称一 / 简称二、素材库等），移除示例里的真实项目名称、日期和目录信息",
    ]),
    ("V14.1.4", "2026-12-22", [
        "修复旧驱动换用 FFmpeg「下载、试编都成功，最后替换 ffmpeg.exe 失败」的问题：临时解包目录在 C: 盘、程序目录在 F: 盘时，Windows 的 os.replace 不能跨盘（WinError 17「系统无法将文件移到不同的磁盘驱动器」），试编通过的 2026-01-26 / 7.1 都被判失败，最后保留原来要新驱动的 9.0.2；现在跨盘先复制到程序目录的 .new 临时文件再同盘替换，同盘仍直接原子替换",
        "下载完成提示区分两种结果：旧驱动 FFmpeg 换装成功写「组件已就绪（已换用兼容旧驱动的 FFmpeg X）」；全部没换成时写「组件已就绪，但兼容旧驱动的 FFmpeg 没换成（仍用 CPU 编码，原因见下载日志）」，不再只显示「组件已就绪」",
    ]),
    ("V14.1.3", "2026-12-22", [
        "旧驱动兜底第一档换成与 V13 同款的 2026-01-26 构建（GyanD 同提交 essentials zip，108 MB）：这份 ffmpeg 运行时按显卡驱动支持的 NVENC 接口版本自动向下兼容，旧驱动机器上能正常做 GPU 编码；原第二档 7.1（写死最低驱动 551.76）和最后兜底 4.2.2 保留，去掉国内常下不动的 6.1.1 档；GPU 诊断提示同步更新",
        "GitHub 下载镜像从 1 个加到 3 个（gh-proxy.org、ghproxy.net、gh-proxy.com），下载前统一下载测速、按预计耗时选线，镜像慢/挂了自动落回源站或下一条",
        "修复下载卡死：最后一条线路原来不做失速判定，网络卡住（0 字节不动）时 curl 会一直挂着（实测卡在「正在下载兼容旧驱动的 FFmpeg 6.1.1（第 2/3 档）…」不动）；现在最后一条线路也有放宽的失速中止（<50KB/s 持续 30 秒即中止），卡住就换下一线路/下一档，不会无限等待",
        "新增「用本机已有的 FFmpeg」：下载遮罩和 GPU 诊断里都可以选一个已有 ffmpeg.exe / ffprobe.exe 的文件夹（例如旧版 V13 程序目录），先对那份 ffmpeg 试编 nvenc，能用就复制到程序目录并切回 GPU 编码，不用重新下载",
    ]),
    ("V14.1.2", "2026-12-20", [
        "旧驱动换 FFmpeg 从「只换 7.1 一档」改为逐档兜底：7.1 → 6.1.1 → 4.2.2（越往后构建越老、要求的显卡驱动门槛越低），每档都是下载 → 解包 → 单独试编 nvenc → 通过才替换 ffmpeg.exe（ffprobe 沿用主源），7.1 过不了会继续试 6.1.1、4.2.2；全部不过则保留当前版本并在日志写明原因",
        "nvenc 编码/试编参数按 ffmpeg 构建自动切换：ffmpeg 4.4+ 用 -preset p4 -tune hq，4.2.2 这类老版用 -preset medium（老版不认 p4，传 p4 会直接报 Unable to parse option value；降级判定的关键字同步补上这类报错）",
        "启动后自动静默检查新版本：有新版就弹「发现新版本（当前版本 → 新版本）」，可点「立即更新」（自动下载、替换程序目录并重启）或「暂不更新」（关闭，下次启动再提醒），也可打开发布页面；已是最新、检查失败、正在下载组件或已开着别的弹窗时不打扰；源码方式运行时说明不能自更新",
        "修复历史记录弹窗顶部「按项目看：」标签被下拉框挤成两行的问题（下拉框改为按内容自适应宽度、标签与下拉框都不折行），并复查了主界面、历史记录、批量改名、关于、更新日志、GPU 诊断、项目档案、删除/清空确认与更新弹窗的同类文字折行 / 横向溢出",
    ]),
    ("V14.1.1", "2026-12-20", [
        "批量改名弹窗「替换文字」一行：单选圆点、文字与两个输入框分开排版，不再被挤成竖排，弹窗变窄时整组自动换行；点输入框会自动勾上「替换文字」",
        "主界面左栏可拖动调宽：按住左栏和右侧预览之间的分隔条往左/右拖，区块标题、按钮、单选项跟着宽度自动换行；双击分隔条恢复默认宽度，宽度存本机",
        "首次下载 / 重新下载 FFmpeg 组件后自动试编 nvenc：若这份 ffmpeg 要求更新的 NVIDIA 驱动（如 9.0.2 要求驱动 ≥610.00），自动从国内镜像换用兼容旧驱动的 ffmpeg 7.1，试编通过才替换 ffmpeg.exe（ffprobe 不动），重下后 GPU 编码即可恢复；GPU 诊断提示同步说明",
    ]),
    ("V14.1.0", "2026-12-20", [
        "新增「项目档案」：左侧顶部下拉选项目 → 套用，一键带回这个项目上次的素材目录、项目名称模板（{日期} 自动变今天）、输出目录、条数、拼接方式、命名方式、分辨率等；支持别名（如湿无踪↔湿旡踪、猴头菇↔二猴）；档案存在 data/projects.json，不写死任何项目名或目录层级",
        "输出目录可按档案自动生成：输出根 + 项目文件夹（可写多级）+ 周期（本周一~本周五或本周六，自动沿用已有本周文件夹）+ 日期 + 类型（裂变/种草），不绑死任何项目名或固定层级",
        "生成前检查：项目名称里的日期和今天不一致会提醒一键改；素材目录不在档案里、或素材的文件名/所在文件夹里出现别的项目的名称/别名会列出文件提醒（按档案的名称和别名识别，取最长的词为准）；确认框显示输出目录、条数、示例文件名",
        "命名与数量新增可选开关「去重只算同一项目的记录」（默认关＝和以前一样全局去重）；新生成的历史记录会记下所属档案",
        "历史记录支持按项目筛选、按某条历史记录的素材组合重新出片；新增「批量改名」工具（预览确认后把成片文件名里的旧日期等文字批量替换，重名自动跳过）",
        "GPU 诊断：输出设置里可点「GPU 诊断」，逐个用详细日志试编 nvenc/qsv/amf，报告含 ffmpeg 构建版本、NVENC API、显卡驱动、报错原文与判断，保存到 data/gpu_diag.txt；诊断窗口可直接重新下载覆盖 FFmpeg 组件（国内镜像 9.0.2）",
        "更新包下载：探测与下载全部静默（不再弹黑框控制台）；镜像/源站 × 直连/代理都测速排序，测速与每次尝试结果写进日志",
    ]),
    ("V14.0.4", "2026-12-20", [
        "修复下载测速排序：国内镜像的两个文件（ffmpeg、ffprobe）都会测速，缺一个整条线路就记 0；每个候选最多拉 4MB，避免只测到首包突发速度",
        "排序规则从「纯速度」改为「预计耗时 = 文件大小 ÷ 实测速度」，68MB 的国内镜像不会因为测速略低被 205MB 的大包抢到前面；测速明细、预计耗时、每条线路实际下载用时都写进程序日志",
        "下载中途卡慢的判定按最快测速动态收紧：只要还有备用线路，最快测速 ≥1MB/s 时持续 10 秒低于 150~600KB/s 就中止换下一条，不再死等",
    ]),
    ("V14.0.3", "2026-12-19", [
        "GPU 编码器改为「真试编一小段」自检：启动时每个候选编码器（nvenc → qsv → amf）用正式参数试编 0.2 秒，通过才用，失败的原因（驱动过旧等）写进日志；不再只看编码器列表和旧缓存",
        "某条视频 GPU 编码失败降级 CPU 后，本次运行剩余视频直接走 CPU，不再每条都先试一遍 GPU 再失败",
    ]),
    ("V14.0.2", "2026-12-19", [
        "FFmpeg 组件下载新增国内镜像（优先）：ffmpeg 取自清华 PyPI 的 imageio-ffmpeg（9.0.2），ffprobe 取自 npmmirror 的 @ffprobe-installer（5.1.0），两个文件下载后按写死的 sha256 校验；原来的 BtbN / GyanD / gyan.dev 源（含 gh-proxy 镜像线路）保留做后备，照样一起测速",
        "下载测速结果、每次尝试成败都写进程序日志，下载慢/失败时能看出是哪条线路慢了",
        "修复有显卡的机器偶尔会被钉在 CPU 编码的问题：编码器缓存为 cpu 时只要 ffmpeg 在就重新扫描，检测异常不再写死 cpu 缓存；GPU 编码失败降级时把报错原文记进日志",
    ]),
    ("V14.0.1", "2026-12-19", [
        "FFmpeg / ffprobe 下载新增 gh-proxy 镜像线路：GitHub 上的两个源会自动多出一条「镜像地址 = gh-proxy.com/ + 原始地址」，和源站、直连 / 代理一起参与测速，哪个快走哪个",
        "「检查更新」下载更新包同样先测镜像和源站的速度，再走最快的那条；下载失败或中途低于 150 KB/s 自动换下一条线路",
    ]),
    ("V14.0.0", "2026-12-18", [
        "开源版：去掉本机的机器码授权与反调试代码，项目以 MIT 协议开源",
        "打包方式改为目录式（解压即用），安装包从 138 MB 降到 20 MB 出头；不再把 ffmpeg / ffprobe 打进包里",
        "首次启动检测 ffmpeg / ffprobe，缺少时在界面里显示下载进度条，自动下载并解压到程序目录（也可手动放入后重新检测）",
        "「关于」弹窗新增「检查更新」：从 GitHub Releases 检查新版本、下载更新包并自动替换程序目录后重启（保留 ffmpeg 组件和用户数据）",
        "清理界面与注释里残留的真实项目名称，统一替换为通用示例",
        "下载 FFmpeg 前自动给各下载源测速（每个最多 2.5 秒），按速度自动选最快的源 / 线路（直连或代理）；改用系统自带 curl.exe 下载，失败自动换下一个",
    ]),
    ("V13.6.0", "2026-12-17", [
        "素材目录里每个文件夹直接显示里面有多少个视频文件",
        "拼接预览只在调整拼接方式或生成数量时刷新；改命名、输出目录、编码等设置不再重排预览",
        "点「开始生成」直接用当前预览里的组合出片，不会再重算或瞬间换一批预览",
        "修复未勾选「仅限开头素材在开头」时段数模式仍全部以开头素材打头、首段权重和勾选时一样的问题：现在未勾选只有 45% 概率优先开头，其余按常规权重随机挑首段",
        "命名规则里的示例改成不含真实项目信息的通用示例",
    ]),
    ("V13.5.0", "2026-12-15", [
        "修复显卡编码失败时整批判失败：现在会自动换 CPU 重新出片（部分机器之前会全部生成失败）",
        "启动就检查 ffmpeg / ffprobe，缺组件直接提示，不再等到点生成才报错",
        "修复「看到的预览」和「真正出的片」可能是两批的问题：改完设置马上点开始，出的也是当前预览里排好的那批",
        "主界面和文案中心的亮色 / 暗色现在实时同步，另一边切了这边马上跟着变，不用重开窗口",
        "改输出目录 / 分辨率不再把预览判成过期、无谓重排；只改项目名或命名方式时只刷新文件名，组合不变",
        "配置没存上会弹一次提醒并写进日志，不再悄悄回退到旧设置",
        "清理旧代码：删掉没人用的历史读取函数和调试输出，拖拽试验文件归档，打包脚本的版本号集中管理",
    ]),
    ("V13.4.0", "2026-12-14", [
        "亮色皮肤不再刺眼：底色改成灰蓝，所有分区边框加粗并加投影；暗色皮肤同步加强分区边界，卡片和文字不再糊在一片底色里",
        "AI 文案中心新增「换品仿写」按钮：保留原文案的结构与主体内容，只替换产品名 / 配料 / 卖点 / 机制（从历史「只替换产品」工作流程提炼成内置模板）",
        "内置提示词按最新文案经验重写：拆解、仿写、自由创作、产品事实版全部更新；新增「换品复刻」「去 AI 味润色」两个内置模板",
        "把本机去 AI 味 skill 的规则提炼成通用口播约束，注入所有创作提示词；文案卡片「⋯」菜单里可直接对任意文案做去 AI 味润色",
        "AI 创作页增加「创作模板」下拉，换品复刻 / 去 AI 味润色可留空需求直接跑，生成记录会记下所用模板",
        "合规红线补一条：不编造配料、赠品、价格、包装形态、产地、认证，资料里没写的宁可不提",
    ]),
    ("V13.3.0", "2026-12-14", [
        "界面重做（拼片流水线方向）：左侧放设置，右侧「本次拼接预览」把每条成片的每一段素材画成小色块，开头素材高亮；生成时对应行实时变成生成中 / 已完成 / 失败",
        "点「开始生成」会按预览里排好的方案出片，预览看到的就是真正会生成的那几条；改设置或点「重新预览」会重新排",
        "新增亮色皮肤，顶栏可一键切换（主界面和文案中心共用同一套配色，切换后两边同步）",
        "修复清空素材目录后「素材统计」不归零、仍显示旧数据的问题",
        "文案中心优化：侧栏整理、小提示改成右上角轻提示、文案卡片常用按钮常显其余收进「…」菜单、筛选折叠、金句库改成两列并支持批量操作、生成记录详情拆成三段、AI 创作的开始按钮固定在底部、补上空状态提示",
        "悬浮说明改成深色高对比提示框（亮色皮肤下不再和背景糊在一起），并加强亮色模式下按钮悬浮时的底色和边框反馈",
        "修复生成记录过多时左侧列表被压成细线、产品资料等页面输入框被压扁的问题；补充多分辨率布局检查",
        "「还没有添加素材目录」的提示改成「点下面的按钮添加」",
        "说明文字统一到 12px，全界面主按钮只保留「开始生成」一个",
        "更新日志补齐以往版本（V12.6.1 及更早）",
    ]),
    ("V13.2.0", "2026-12-14", [
        "AI 文案中心整体换成网页界面（9 个页面：文案库 / AI 创作 / AI 入库 / Prompt / 产品资料 / 合规词库 / 金句库 / 生成记录 / AI 设置）",
        "文案中心的按钮和选项加了悬浮说明，鼠标停上去能看到这是干什么的（文案库 / AI 创作 / AI 入库 / AI 设置）",
        "主界面支持把文件夹或视频文件直接拖进窗口，松手就加到素材目录",
        "历史记录弹窗改成两个页签：汇总（总生成量、段数分布、项目分布、拼接与编码模式）和单条记录（最近 300 条明细）",
        "拼接模式新增「仅限开头素材在开头」：段数模式 / 时长模式下每条成片的第一段必须是「开头」类型素材，没有可用的开头素材就不生成（公式化用不到，自动置灰）",
        "自定义公式的段落类型补上「普通」，和素材识别出来的类型对齐",
        "修复文案库「只看收藏」复选框被拉成一条的问题",
        "旧版 Tk 文案中心保留为回退：V13.exe --copywriting-legacy",
    ]),
    ("V13.1.0", "2026-12-14", [
        "所有选项和字段加上悬浮说明：鼠标停在上面会弹出这个选项具体是什么、怎么用",
        "补齐旧版主界面功能：自定义公式编辑、查看公式说明、素材明细、清理失效路径、开始前生成确认、清空历史、日志展开/收起",
        "恢复 AI 文案中心入口（旧版界面，单独窗口打开）",
        "素材目录里失效路径会标出来，可一键清理（只移出列表不动文件）",
    ]),
    ("V13.0.0", "2026-12-14", [
        "界面整体换成网页（WebView2 内嵌），保留 V12.7 的全部业务逻辑",
        "主界面：素材目录、拼接模式、输出设置、素材统计、生成进度全部重做",
        "新增：更新日志 / 关于 / 历史记录 弹窗",
    ]),
    ("V12.7.0", "2026-12-14", [
        "新增「智能命名」模式：成片名 = 项目名-素材内容，内容自动从素材原名提取",
        "智能命名可选择在名字里带素材类型（默认不勾）",
        "智能命名自动处理重名，不覆盖已有成片（重名补 _2/_3）",
        "段数模式：首段优先使用「还能用」的开头素材，用完自动退回随机",
        "修复段数模式 1 段时首段被促销素材顶掉的问题",
        "新增「更新日志」弹窗",
    ]),
    ("V12.6.1", "2026-10-18", [
        "修复时长模式设 40~50 秒却产出 2 分多钟的问题：现在只从「加进去不超上限」的素材里挑，凑不进区间的整条丢弃，并在生成不足时说明原因",
        "时长模式凑不进区间时，区分「素材比上限还长」和「素材太短凑不满」给建议",
        "产品下拉只保留产品资料里的标准名，别名不再单独占一项",
    ]),
    ("V12.6.0", "2026-10-13", [
        "新增「产品资料」页：维护产品事实与别名，生成文案时自动带入",
        "AI 创作页新增「本期机制」（价格 / 赠品 / 活动），可一键带出上一期",
        "Prompt 模板接入产品事实与本期机制变量",
    ]),
    ("V12.5.0", "2026-08-29", [
        "新增 AI 文案中心：文案库 / AI 创作 / AI 入库 / Prompt / 产品资料 / 合规词库 / 金句库 / 生成记录 / AI 设置",
        "文案支持收藏、查重、仿写强度、违规词规避、金句提取",
        "AI 入库自动纠正错别字，重复文案拦截",
        "素材来源支持拖放和单个视频文件；打开文案中心提速（11 秒 → 0.5 秒）",
    ]),
    ("V12.3.0", "2026-08-05", [
        "新增命名规则：默认（日期-作者-项目名）/ 完整命名（项目名_序号）",
        "段数模式新增「类型限制」：同一条里每种素材类型最多出现一次",
        "素材类型识别增强：文件夹名也参与类型判断",
    ]),
    ("V12.1 及更早", "—", [
        "多文件夹素材库，可添加多个素材来源",
        "三种拼接方式：时长模式 / 段数模式 / 公式化（公式 A 经典、公式 B 明星背书）",
        "素材权重：按类型、文件名、时间、星期加权挑选",
        "输出设置：编码速度（智能 / 极速 / 稳定）、分辨率、帧率、去重增强（随机变速 / 随机裁切 / BGM 干扰）",
        "历史记录与组合去重：生成过的组合、近似组合不再重复出片",
        "（更早版本只保留概要，V12.3 起为逐版本记录）",
    ]),
]


# =========================================================
# 事件通道：任意线程 → 队列 → 定时批量推给 JS
# =========================================================

def _emit(kind, data=None):
    with _q_lock:
        _q.append({"kind": kind, "data": data})


def _flush_loop():
    while True:
        time.sleep(0.06)
        with _q_lock:
            if not _q:
                continue
            batch = _q[:]
            _q.clear()
        if _window is None or not _ready.is_set():
            continue
        try:
            payload = json.dumps(batch, ensure_ascii=False, default=str)
            _window.evaluate_js(
                "window.__onEvents && window.__onEvents(%s)" % payload
            )
        except Exception:
            pass


def _install_bridge():
    """把 core 里的界面回调换成「推事件给前端」"""
    core.ui_status = lambda text: _emit("status", str(text))
    core.ui_progress = lambda v: _emit("progress", v)
    core.ui_log = lambda msg: _emit("log", str(msg))
    core.ui_progress_detail = lambda cur, total, remain=None: _emit(
        "progress_detail", {"cur": cur, "total": total, "remain": remain})
    core.ui_item = lambda state, i, total=0, extra="": _emit(
        "item", {"state": state, "i": i, "total": total, "extra": extra})

    def _dialog(level):
        def _f(title, msg, category=None, detail=None):
            _emit("dialog", {"level": level, "title": str(title), "msg": str(msg)})
        return _f

    core.ui_error = _dialog("error")
    core.ui_warning = _dialog("warning")
    core.ui_info = _dialog("info")

    core.call_in_main = lambda fn: fn() if callable(fn) else None
    core._reset_progress_detail = lambda: None


# =========================================================
# 素材 / 预估（与 run() 里的算法保持一致）
# =========================================================

def _mk_mats(files, probe):
    try:
        newest = max((os.path.getmtime(f) for f in files if os.path.exists(f)), default=0)
    except Exception:
        newest = 0
    mats = []
    for f, info in zip(files, probe):
        if info is None:
            continue
        t = core.detect_type(f)
        w = max(1, core.get_weight(t) + core.get_name_bonus(f)
                + core.get_time_bonus(f, newest) + core.get_week_bonus(f))
        mats.append({
            "path": f,
            "name": os.path.basename(f),
            "dur": info["dur"],
            "hash": core.file_hash(f),
            "type": t,
            "weight": w,
        })
    return mats


def _estimate(mats, cfg):
    """返回 (预估条数, 动态最大复用, 健康值, 健康说明)"""
    mode = cfg.get("mode", "time")
    hist = core.history_for_cfg(cfg)

    formula = None
    if mode == "formula":
        ft = cfg.get("formula_type", "A")
        if ft == "B":
            formula = core.FORMULA_B
        elif ft == "CUSTOM":
            formula = core.FORMULA_CUSTOM
        else:
            formula = core.FORMULA_A
        avg_segments = len(formula) or 3
    elif mode == "seg":
        avg_segments = int(cfg.get("seg", 4) or 4)
    else:
        avg_segments = 5

    dmu = core.calculate_dynamic_max_use(
        int(cfg.get("count", 4) or 4), avg_segments, mats, hist, formula=formula)
    est_cfg = {
        "mode": mode,
        "seg": int(cfg.get("seg", 4) or 4),
        "min": int(cfg.get("min", 120) or 120),
        "max": int(cfg.get("max", 200) or 200),
        "formula_type": cfg.get("formula_type", "A"),
    }
    est = core.estimate_capacity(mats, est_cfg, dmu)
    health, desc = core.get_health_text(dmu)
    return est, dmu, health, desc


# =========================================================
# 暴露给前端的 API
# =========================================================

class Api:
    def __init__(self):
        c = core.cfg or {}
        self.dirs = list(c.get("input_dirs", []) or [])
        self._last_mats = []      # 最近一次扫描的素材明细（给「查看详情」用）
        self._mats = None         # 最近一次扫描的完整 mats（拼接预览复用，避免重复扫描）
        self._mats_dirs = None
        self._preview = None      # 最近一次预览结果 {sig, combos, stats}
        self._pending_update = None
        self._update_running = False
        self._tools_ready_emitted = False

    # 只放真正影响组合排布的字段；分辨率、输出目录这些只影响渲染和文件名，改了不必重排
    _SIG_KEYS = ("count", "mode", "min", "max", "seg",
                 "formula_type", "custom_formula", "type_limit", "opener_only")
    # 只影响预计输出文件名的字段，单独比对，避免混进组合指纹里造成无谓重排
    _NAME_KEYS = ("project", "output", "naming_mode", "name_with_type")

    def _preview_sig(self, cfg, dirs):
        d = {k: cfg.get(k) for k in self._SIG_KEYS}
        d["_dirs"] = list(dirs or [])
        try:
            d["_hist"] = os.path.getmtime(core.history_file)
        except Exception:
            d["_hist"] = 0
        return json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)

    def _name_sig(self, cfg):
        d = {k: cfg.get(k) for k in self._NAME_KEYS}
        d["_date"] = datetime.now().strftime("%m.%d")
        return json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)

    # ---------- 前端就绪 ----------

    def frontend_ready(self):
        _ready.set()
        return True

    def get_theme(self):
        """实时读磁盘上的主题，给两个窗口低频同步用"""
        try:
            t = (core._load_config() or {}).get("theme", "dark")
            return t if t in ("dark", "light") else "dark"
        except Exception:
            return "dark"

    # ---------- 初始状态 ----------

    def get_init(self):
        c = core.cfg or {}
        return {
            "app": {"name": core.APP_NAME, "version": core.APP_VERSION, "repo": updater.repo_slug(),
                    "today": core.today_md()},
            "projects": core.list_projects(),
            "dirs": list(self.dirs),
            "cfg": {
                "output": c.get("output_dir", ""),
                "project": c.get("project", "项目"),
                "count": c.get("count", 4),
                "mode": c.get("stitch_mode", "time"),
                "min": c.get("min_dur", 120),
                "max": c.get("max_dur", 200),
                "seg": c.get("seg_count", 4),
                "format": c.get("format_mode", "smart"),
                "res": c.get("resolution", "1920x1080"),
                "fps": str(c.get("fps", 30)),
                "formula_type": c.get("formula_type", "A"),
                "enable_speed": bool(c.get("enable_speed", False)),
                "enable_crop": bool(c.get("enable_crop", False)),
                "enable_bgm": bool(c.get("enable_bgm", False)),
                "type_limit": bool(c.get("type_limit", False)),
                "opener_only": bool(c.get("opener_only", False)),
                "naming_mode": c.get("naming_mode", "default"),
                "name_with_type": bool(c.get("name_with_type", False)),
                "dedup_by_project": bool(c.get("dedup_by_project", False)),
            },
            "theme": c.get("theme", "dark"),
            "custom_formula": list(c.get("custom_formula", []) or []),
            "formula_a": [core._TYPE_CN.get(t, t) for t in core.FORMULA_A],
            "formula_b": [core._TYPE_CN.get(t, t) for t in core.FORMULA_B],
            "formula_custom": [core._TYPE_CN.get(t, t) for t in core.FORMULA_CUSTOM],
            "encoder": core.GPU_MODE,
            "formula_types": list(core.FORMULA_TYPES.keys()),
            "formula_options": [[cn, en] for cn, en in core.FORMULA_TYPES.items()],
            "type_cn": core._TYPE_CN,
            "changelog": CHANGELOG,
            "running": _running,
        }

    # ---------- 选目录 ----------

    def pick_dirs(self):
        try:
            r = _window.create_file_dialog(webview.FileDialog.FOLDER, allow_multiple=True) or []
            return [str(p) for p in r]
        except Exception:
            return []

    def pick_files(self):
        try:
            r = _window.create_file_dialog(
                webview.FileDialog.OPEN, allow_multiple=True,
                file_types=("视频文件 (*.mp4;*.mov;*.mkv)", "所有文件 (*.*)")) or []
            return [str(p) for p in r]
        except Exception:
            return []

    def add_dropped(self):
        """接收从资源管理器拖进窗口的文件 / 文件夹。

        前端在 drop 时用 chrome.webview.postMessageWithAdditionalObjects 把
        File 对象交给 WebView2，pywebview 会把完整路径塞进 _dnd_state['paths']。
        这里把它取走并清空（同一批拖拽只处理一次）。
        """
        try:
            from webview.dom import _dnd_state
        except Exception:
            return []
        # 消息是先后两条（FilesDropped → 本次调用），极小概率还没到齐，等一会儿
        paths = []
        for _ in range(15):
            try:
                paths = list(_dnd_state.get("paths") or [])
            except Exception:
                paths = []
            if paths:
                break
            time.sleep(0.02)
        if not paths:
            return []
        try:
            _dnd_state["paths"] = []
        except Exception:
            pass

        out = []
        seen = set()
        for item in paths:
            try:
                # pywebview 存的是 (文件名, 完整路径)
                p = item[1] if isinstance(item, (list, tuple)) and len(item) >= 2 else str(item)
            except Exception:
                continue
            p = os.path.normpath(str(p))
            if not p or p in seen:
                continue
            seen.add(p)
            out.append(p)
        return out

    def pick_output(self):
        try:
            r = _window.create_file_dialog(webview.FileDialog.FOLDER) or []
            return str(r[0]) if r else ""
        except Exception:
            return ""

    # ---------- 保存配置 ----------

    def save_state(self, cfg, dirs, theme=None):
        try:
            cur = core._load_config() or {}
            cur.update({
                "input_dirs": list(dirs),
                "output_dir": cfg.get("output", ""),
                "project": cfg.get("project", "项目"),
                "count": int(cfg.get("count", 4) or 4),
                "stitch_mode": cfg.get("mode", "time"),
                "min_dur": int(cfg.get("min", 120) or 120),
                "max_dur": int(cfg.get("max", 200) or 200),
                "seg_count": int(cfg.get("seg", 4) or 4),
                "format_mode": cfg.get("format", "smart"),
                "resolution": cfg.get("res", "1920x1080"),
                "fps": cfg.get("fps", 30),
                "formula_type": cfg.get("formula_type", "A"),
                "enable_speed": bool(cfg.get("enable_speed", False)),
                "enable_crop": bool(cfg.get("enable_crop", False)),
                "enable_bgm": bool(cfg.get("enable_bgm", False)),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "naming_mode": cfg.get("naming_mode", "default"),
                "name_with_type": bool(cfg.get("name_with_type", False)),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
            })
            if theme in ("dark", "light"):
                cur["theme"] = theme
            if isinstance(cfg.get("custom_formula"), list):
                cf = [str(x) for x in cfg["custom_formula"] if x]
                cur["custom_formula"] = cf
                core.FORMULA_CUSTOM[:] = cf
            core._save_config(cur, quiet=True)
            core.cfg.update(cur)
            self.dirs = list(dirs)
            return True
        except Exception:
            core.log_error("[config] save_state 失败:\n" + traceback.format_exc())
            return False

    # ---------- 扫描素材 + 预估 ----------

    def analyze(self, cfg, dirs):
        if isinstance(cfg.get("custom_formula"), list):
            core.FORMULA_CUSTOM[:] = [str(x) for x in cfg["custom_formula"] if x]
        threading.Thread(target=self._analyze_worker,
                         args=(dict(cfg), list(dirs)), daemon=True).start()
        return True

    def _analyze_worker(self, cfg, dirs):
        try:
            _emit("analyze_start", None)
            if not dirs:
                # 素材目录被清空：扫描结果一起清掉，别留着旧数字
                self._last_mats = []
                self._mats = None
                self._mats_dirs = None
                self._preview = None
                _emit("analyze_done", {"empty": True, "total_files": 0})
                return

            files = core.scan_files_with_cache(dirs)
            if not files:
                self._last_mats = []
                self._mats = None
                self._mats_dirs = None
                self._preview = None
                _emit("analyze_done", {"empty": True, "total_files": 0})
                return

            probe = core.scan_materials_parallel(files)
            mats = _mk_mats(files, probe)
            self._mats = mats
            self._mats_dirs = list(dirs)

            type_count = {}
            total_bytes = 0
            for f in files:
                try:
                    total_bytes += os.path.getsize(f)
                except OSError:
                    pass
            for m in mats:
                type_count[m["type"]] = type_count.get(m["type"], 0) + 1

            all_types = [k for k in core._TYPE_CN if k != "normal"]
            missing = [core._TYPE_CN[k] for k in all_types if type_count.get(k, 0) <= 0]

            est, dmu, health, desc = _estimate(mats, cfg)

            self._last_mats = [{
                "name": m["name"],
                "type": core._TYPE_CN.get(m["type"], m["type"]),
                "dur": round(m["dur"], 1),
                "weight": m["weight"],
                "path": m["path"],
            } for m in mats]

            _emit("analyze_done", {
                "empty": False,
                "total_files": len(files),
                "valid": len(mats),
                "type_count": {core._TYPE_CN.get(k, k): v for k, v in type_count.items()},
                "missing": missing,
                "size": total_bytes,
                "est": est,
                "max_use": dmu,
                "health": health,
                "health_desc": desc,
            })
        except Exception:
            _emit("analyze_done", {"error": traceback.format_exc()})
            _emit("log", traceback.format_exc())

    # ---------- 本次拼接预览 ----------

    def preview(self, cfg, dirs):
        """按当前设置先排一遍组合（不写文件、不写历史），返回给界面画「本次拼接预览」。
        结果会缓存，点「开始生成」时若设置和历史都没变，就直接按这份组合出片。"""
        if isinstance(cfg.get("custom_formula"), list):
            core.FORMULA_CUSTOM[:] = [str(x) for x in cfg["custom_formula"] if x]
        try:
            if not dirs:
                self._preview = None
                return {"empty": True, "combos": [], "total": 0, "hint": "还没有素材目录"}

            mats = None
            if self._mats is not None and self._mats_dirs == list(dirs):
                mats = self._mats
            else:
                files = core.scan_files_with_cache(dirs)
                mats = _mk_mats(files, core.scan_materials_parallel(files)) if files else []
                self._mats = mats
                self._mats_dirs = list(dirs)

            if not mats:
                self._preview = None
                return {"empty": True, "combos": [], "total": 0, "hint": "素材目录里没有扫到视频文件"}

            work = {
                "mode": cfg.get("mode", "time"),
                "min": int(cfg.get("min", 120) or 120),
                "max": int(cfg.get("max", 200) or 200),
                "seg": int(cfg.get("seg", 4) or 4),
                "formula_type": cfg.get("formula_type", "A"),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "count": max(1, int(cfg.get("count", 4) or 4)),
                "project": str(cfg.get("project", "") or ""),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
                "profile_id": str(cfg.get("profile_id", "") or ""),
            }
            hist = core.history_for_cfg(work)
            est, dmu, health, desc = _estimate(mats, work)
            work["max_use"] = dmu

            combos, stats = core.build_combos(mats, work, dmu, history_data=hist)
            rows = self._preview_rows(combos, cfg)
            self._preview = {
                "sig": self._preview_sig(cfg, dirs),
                "name_sig": self._name_sig(cfg),
                "combos": combos,
                "stats": stats,
            }
            return {
                "empty": False,
                "total": len(rows),
                "wanted": work["count"],
                "combos": rows,
                "stats": stats,
                "est": est,
                "max_use": dmu,
                "health": health,
                "health_desc": desc,
            }
        except Exception:
            return {"error": traceback.format_exc(), "combos": [], "total": 0}

    def _preview_rows(self, combos, cfg):
        """把组合转成前端画片段带要用的数据（含预计输出文件名）"""
        rows = []
        try:
            date = datetime.now().strftime("%m.%d")
        except Exception:
            date = ""
        used = set()
        naming = cfg.get("naming_mode", "default")
        project = str(cfg.get("project", "") or "")
        output = str(cfg.get("output", "") or "")
        for i, c in enumerate(combos):
            items = c.get("list") or []
            segs = []
            for m in items:
                tp = m.get("type", "normal")
                segs.append({
                    "k": tp,
                    "t": core._TYPE_CN.get(tp, tp),
                    "n": os.path.splitext(m.get("name", ""))[0],
                    "d": round(float(m.get("dur", 0) or 0), 1),
                })
            name = ""
            try:
                authors = []
                for m in items:
                    for a in core.get_author(m.get("name", "")):
                        if a not in authors:
                            authors.append(a)
                author = "+".join(authors) if authors else "公用"
                if naming == "smart":
                    name = core.build_smart_out_name(
                        project, items, author, date, output,
                        used_names=used,
                        with_type=bool(cfg.get("name_with_type", False)),
                    )
                elif naming == "full":
                    name = f"{project}_{i + 1:03d}.mp4"
                else:
                    name = f"{date}-{author}-{project} ({i + 1}).mp4"
            except Exception:
                name = ""
            rows.append({
                "i": i + 1,
                "dur": round(sum(float(m.get("dur", 0) or 0) for m in items), 1),
                "name": os.path.basename(name) if name else "",
                "segs": segs,
            })
        return rows

    # ---------- 开始 / 停止生成 ----------

    def start(self, cfg, dirs):
        global _running
        if _running:
            _emit("dialog", {"level": "warning", "title": "提示",
                             "msg": "正在生成中，请等待完成后再点击"})
            return False
        if not dirs:
            _emit("dialog", {"level": "error", "title": "错误",
                             "msg": "请至少添加一个素材目录或视频文件"})
            return False
        if not str(cfg.get("output", "")).strip():
            _emit("dialog", {"level": "error", "title": "错误",
                             "msg": "请先选择输出目录"})
            return False
        if cfg.get("mode") == "formula" and cfg.get("formula_type") == "CUSTOM":
            if isinstance(cfg.get("custom_formula"), list):
                core.FORMULA_CUSTOM[:] = [str(x) for x in cfg["custom_formula"] if x]
            if not core.FORMULA_CUSTOM:
                _emit("dialog", {"level": "error", "title": "错误",
                                 "msg": "自定义公式还没有添加结构段，请先添加至少一段"})
                return False
        # V13.6：开始生成直接使用「本次拼接预览」里当前显示的组合，
        # 不再在这里重排或偷偷刷新预览
        pre = self._preview
        if not pre or not pre.get("combos"):
            _emit("dialog", {"level": "error", "title": "提示",
                             "msg": "当前没有可用的拼接预览，请先添加素材或调整拼接方式后再开始"})
            return False
        _running = True
        _stop_event.clear()
        self._preview = None
        threading.Thread(target=self._run_worker,
                         args=(dict(cfg), list(dirs), pre), daemon=True).start()
        return True

    def _run_worker(self, cfg, dirs, precomputed=None):
        global _running
        try:
            work = {
                "input_dirs": dirs,
                "output": str(cfg.get("output", "")),
                "project": str(cfg.get("project", "")),
                "count": int(cfg.get("count", 4) or 4),
                "mode": cfg.get("mode", "time"),
                "min": int(cfg.get("min", 120) or 120),
                "max": int(cfg.get("max", 200) or 200),
                "seg": int(cfg.get("seg", 4) or 4),
                "format": cfg.get("format", "smart"),
                "res": cfg.get("res", "1920x1080"),
                "fps": cfg.get("fps", 30),
                "formula_type": cfg.get("formula_type", "A"),
                "custom_formula": list(core.FORMULA_CUSTOM),
                "enable_speed": bool(cfg.get("enable_speed", False)),
                "enable_crop": bool(cfg.get("enable_crop", False)),
                "enable_bgm": bool(cfg.get("enable_bgm", False)),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "naming_mode": cfg.get("naming_mode", "default"),
                "name_with_type": bool(cfg.get("name_with_type", False)),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
                "profile_id": str(cfg.get("profile_id", "") or ""),
            }

            files = core.scan_files_with_cache(dirs)
            probe = core.scan_materials_parallel(files)
            work["_prescan_files"] = files
            work["_prescan_probe"] = probe

            mats = _mk_mats(files, probe)
            est, dmu, health, desc = _estimate(mats, work)
            work["max_use"] = dmu

            _emit("log", f"[预检] 文件 {len(files)} 个 / 有效 {len(mats)} 个 / "
                         f"复用上限 {dmu} / 预估 {est} 条")

            core.run(work, stop_event=_stop_event, precomputed=precomputed)
        except Exception:
            _emit("log", traceback.format_exc())
            _emit("dialog", {"level": "error", "title": "错误",
                             "msg": "生成过程出错，详情看日志"})
        finally:
            _running = False
            _emit("done", None)

    def stop(self):
        _stop_event.set()
        _emit("log", "收到停止指令…")
        try:
            proc = getattr(core, "_current_ffmpeg_proc", None)
            if proc is not None and proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        return True

    # ---------- 历史 / 其它 ----------

    def check_dirs(self, dirs):
        """每个素材来源能不能访问到（换机/拔盘后会失效）+ 文件夹内可扫描的视频文件数量"""
        out = []
        for d in (dirs or []):
            try:
                exists = os.path.exists(d)
                is_file = bool(exists and os.path.isfile(d))
                if not exists:
                    count = 0
                elif is_file:
                    count = 1 if core.is_video_file(d) else 0
                else:
                    # 和实际扫描用同一套规则（递归、按 VIDEO_EXTS 过滤），数量才对得上
                    count = len(core.scan_files_with_cache([d]))
                out.append({
                    "path": d,
                    "exists": exists,
                    "is_file": is_file,
                    "count": count,
                })
            except Exception:
                out.append({"path": d, "exists": False, "is_file": False, "count": 0})
        return out

    def get_material_detail(self):
        """最近一次扫描的素材明细（名称 / 类型 / 时长 / 权重）"""
        return list(self._last_mats)

    def clear_history(self):
        try:
            with open(core.history_file, "w", encoding="utf-8") as f:
                f.write("")
            return True
        except Exception:
            return False

    def open_copywriting(self):
        """打开 AI 文案中心（旧版 Tk 窗口，另起一个进程）"""
        global _cw_proc
        try:
            if _cw_proc is not None and _cw_proc.poll() is None:
                return {"ok": True, "msg": "文案中心已打开"}
            exe = os.path.abspath(sys.argv[0])
            if exe.lower().endswith((".py", ".pyw")):
                cmd = [sys.executable, exe, "--copywriting"]
            else:
                cmd = [exe, "--copywriting"]
            _cw_proc = subprocess.Popen(cmd, cwd=HERE,
                                          creationflags=getattr(core, "_NO_WINDOW", 0))
            return {"ok": True, "msg": ""}
        except Exception:
            return {"ok": False, "msg": traceback.format_exc()}

    def get_history(self, project_id=""):
        """历史记录：汇总统计 + 最近明细行；可按项目档案筛选（project_id 为空=全部）"""
        try:
            rows = core.build_history_records()
        except Exception:
            rows = []

        projs = []
        try:
            for a in (core.list_projects().get("projects") or []):
                projs.append({"id": a.get("id"), "name": a.get("name", "")})
        except Exception:
            projs = []

        pid = str(project_id or "")
        arch = None
        if pid:
            try:
                arch = (core._load_projects().get("projects") or {}).get(pid)
            except Exception:
                arch = None
            if not isinstance(arch, dict):
                arch = None

        kept = []
        for i, r in enumerate(rows):
            if arch is not None:
                if r.get("profile_id"):
                    if str(r.get("profile_id")) != str(arch.get("id")):
                        continue
                elif not core._record_matches_archive(r, arch):
                    continue
            kept.append((i, r))

        def _dist(key):
            cnt = {}
            for _i, r in kept:
                v = r.get(key) or ""
                if key == "segs":
                    try:
                        v = int(v or 0)
                    except Exception:
                        v = 0
                else:
                    v = v or "—"
                cnt[v] = cnt.get(v, 0) + 1
            if key == "segs":
                return [[str(k), v] for k, v in sorted(cnt.items())]
            return [[str(k), v] for k, v in sorted(cnt.items(), key=lambda x: -x[1])]

        kept_rows = [r for _i, r in kept]
        rich = [r for r in kept_rows if r.get("ts")]
        dates = sorted(str(r.get("ts") or "") for r in rich if r.get("ts"))
        summary = {
            "total": len(kept_rows),
            "rich": len(rich),
            "old": len(kept_rows) - len(rich),
            "date_from": dates[0][:10] if dates else "",
            "date_to": dates[-1][:10] if dates else "",
            "segs": _dist("segs"),
            "projects": _dist("project")[:8],
            "stitch": _dist("stitch"),
            "fmt": _dist("fmt"),
        }
        detail = []
        for i, r in kept[-300:][::-1]:
            d = dict(r)
            d["rid"] = i
            detail.append(d)
        fname = ""
        if arch is not None:
            fname = str(arch.get("name") or "")
        return {"total": len(kept_rows), "total_all": len(rows), "summary": summary,
                "rows": detail, "projects": projs, "filter": pid, "filter_name": fname}

    # ---------- 项目档案 ----------

    def list_projects(self):
        try:
            return core.list_projects()
        except Exception:
            return {"projects": [], "last_active": ""}

    def save_archive(self, payload, pid=None):
        try:
            arch = core.save_archive(dict(payload or {}), pid or None)
            return {"ok": True, "archive": arch, "list": core.list_projects()}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def delete_archive(self, pid):
        try:
            ok = core.delete_archive(str(pid or ""))
            if ok:
                self._preview = None
            return {"ok": bool(ok), "list": core.list_projects()}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    def apply_archive(self, pid):
        try:
            r = core.apply_archive(str(pid or ""))
            self.dirs = list(r.get("dirs") or [])
            self._preview = None
            self._mats = None
            self._mats_dirs = None
            return {"ok": True, "result": r, "dirs": list(self.dirs),
                    "list": core.list_projects()}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    # ---------- 生成前检查 ----------

    def precheck(self, cfg, dirs, project_id=""):
        try:
            return core.precheck_generate(dict(cfg or {}), list(dirs or []),
                                          str(project_id or ""))
        except Exception:
            return {"ok": False, "error": traceback.format_exc(),
                    "warnings": [], "sources": [], "date_fix": None}

    # ---------- GPU 诊断 ----------

    def diagnose_gpu(self):
        try:
            return core.diagnose_gpu()
        except Exception:
            return {"ok": False, "report": traceback.format_exc(), "file": "",
                    "hints": ["诊断过程出错，详情看日志"],
                    "encoder": getattr(core, "GPU_MODE", "cpu")}

    def open_data_dir(self):
        try:
            os.makedirs(core.DATA_DIR, exist_ok=True)
            os.startfile(core.DATA_DIR)  # noqa: 仅 Windows
            return True
        except Exception:
            return False

    # ---------- 按历史记录再生成 ----------

    def regenerate_from_history(self, rid, cfg):
        """把某条历史记录的素材组合原样放回「本次拼接预览」；确认后开始生成就是出这一组"""
        try:
            recs = core.build_history_records()
            try:
                rid = int(rid)
            except Exception:
                return {"ok": False, "error": "记录编号不对"}
            if rid < 0 or rid >= len(recs):
                return {"ok": False, "error": "找不到这条历史记录（可能历史已被清空）"}
            rec = recs[rid]
            ids = list(rec.get("ids") or [])
            if not ids:
                return {"ok": False, "error": "这条历史记录里没有素材明细"}
            dirs = list(cfg.get("dirs") or self.dirs or [])
            if not dirs:
                return {"ok": False, "error": "请先添加素材目录，再按历史记录再生成"}
            files = core.scan_files_with_cache(dirs)
            if not files:
                return {"ok": False, "error": "素材目录里没有扫到视频文件"}
            probe = core.scan_materials_parallel(files)
            mats = _mk_mats(files, probe)
            by_hash = {}
            for m in mats:
                by_hash.setdefault(m["hash"], m)
            combo, missing = [], 0
            for h in ids:
                m = by_hash.get(h)
                if m is None:
                    missing += 1
                else:
                    combo.append(m)
            if missing:
                return {"ok": False, "error": "这条记录有 %d 段素材在当前素材目录里找不到（文件被移动/删除，或素材目录没加全）" % missing}
            combos = [{"list": combo, "ids": ids}]
            self._mats = mats
            self._mats_dirs = dirs
            work = {
                "mode": cfg.get("mode", "time"),
                "min": int(cfg.get("min", 120) or 120),
                "max": int(cfg.get("max", 200) or 200),
                "seg": int(cfg.get("seg", 4) or 4),
                "formula_type": cfg.get("formula_type", "A"),
                "type_limit": bool(cfg.get("type_limit", False)),
                "opener_only": bool(cfg.get("opener_only", False)),
                "count": 1,
                "project": str(cfg.get("project", "") or ""),
                "dedup_by_project": bool(cfg.get("dedup_by_project", False)),
                "profile_id": str(cfg.get("profile_id", "") or ""),
            }
            est, dmu, health, desc = _estimate(mats, work)
            stats = {"duplicate": 0, "history": 0, "similar": 0, "hist_similar": 0,
                     "overuse": 0, "exposure": 0, "invalid": 0, "duration": 0, "opener": 0}
            rows = self._preview_rows(combos, cfg)
            self._preview = {
                "sig": self._preview_sig(cfg, dirs),
                "name_sig": self._name_sig(cfg),
                "combos": combos,
                "stats": stats,
            }
            return {"ok": True, "empty": False, "total": len(rows), "wanted": len(rows),
                    "combos": rows, "stats": stats, "est": est, "max_use": dmu,
                    "health": health, "health_desc": desc, "from_history": True,
                    "record": {"ts": rec.get("ts", ""), "project": rec.get("project", ""),
                               "segs": len(ids)}}
        except Exception:
            return {"ok": False, "error": traceback.format_exc()}

    # ---------- 批量改名 ----------

    def batch_rename(self, folder, mode="date", find="", replace="", dry_run=True):
        """批量改文件名：把名称里的日期改成今天（mode=date）或替换文字（mode=text）。
        只处理所选文件夹第一层的视频文件；目标名已存在会跳过，不覆盖。"""
        try:
            folder = str(folder or "").strip()
            if not folder or not os.path.isdir(folder):
                return {"ok": False, "error": "文件夹不存在：" + folder}
            now_dt = datetime.now()
            names = sorted(n for n in os.listdir(folder)
                           if os.path.isfile(os.path.join(folder, n)) and core.is_video_file(n))
            f_txt = str(find or "")
            r_txt = str(replace or "")
            plan = []
            for n in names:
                if mode == "date":
                    nb = core._replace_dates(n, now_dt)
                    new = n if (not nb or nb == n) else nb
                else:
                    if not f_txt:
                        return {"ok": False, "error": "请填写要替换的文字"}
                    new = n.replace(f_txt, r_txt)
                if new and new != n:
                    plan.append({"old": n, "new": new, "ok": True, "reason": ""})
            taken = {n.lower() for n in names}
            seen_new = set()
            for p in plan:
                key = p["new"].lower()
                if key == p["old"].lower():
                    p["ok"] = False
                    p["reason"] = "新名字和原名一样"
                elif key in taken:
                    p["ok"] = False
                    p["reason"] = "目标文件名已存在"
                elif key in seen_new:
                    p["ok"] = False
                    p["reason"] = "和本批另一条新名字重复"
                elif not p["new"].strip() or any(c in p["new"] for c in '<>:"/\\|?*'):
                    p["ok"] = False
                    p["reason"] = "新名字含非法字符"
                if p["ok"]:
                    seen_new.add(key)
            changed = 0
            errors = 0
            if not dry_run:
                for p in plan:
                    if not p["ok"]:
                        continue
                    try:
                        os.rename(os.path.join(folder, p["old"]),
                                  os.path.join(folder, p["new"]))
                        changed += 1
                    except Exception as e:
                        p["ok"] = False
                        p["reason"] = "改名失败：" + str(e)
                        errors += 1
            return {"ok": True, "folder": folder, "dry_run": bool(dry_run),
                    "rows": plan, "total": len(names), "will": sum(1 for p in plan if p["ok"]),
                    "changed": changed, "errors": errors}
        except Exception:
            return {"ok": False, "error": traceback.format_exc()}

    def get_changelog(self):
        return CHANGELOG

    # ---------- ffmpeg / ffprobe 组件检查与下载（开源版首次启动） ----------

    def get_tools_status(self):
        miss = core.missing_tools()
        tdir = os.path.dirname(core.resource_path("ffmpeg.exe"))
        try:
            tdir = os.path.realpath(tdir)
        except Exception:
            pass
        return {
            "ok": not miss,
            "missing": miss,
            "dir": tdir,
            "sources": [{"name": s["name"], "label": s["label"]} for s in deps.SOURCES],
            "state": deps.get_state(),
        }

    def download_tools(self):
        target = os.path.dirname(core.resource_path("ffmpeg.exe"))
        self._tools_ready_emitted = False

        def _on_change(st):
            _emit("tool_progress", st)
            if st.get("phase") == "done" and not self._tools_ready_emitted:
                self._tools_ready_emitted = True
                try:
                    enc = core.refresh_tools_status()
                except Exception:
                    enc = getattr(core, "GPU_MODE", "cpu")
                _emit("tools_ready", {"encoder": enc})

        ok = deps.start_download(target, _on_change)
        return {"ok": ok, "state": deps.get_state()}

    def import_local_tools(self):
        """用本机已有的 ffmpeg.exe / ffprobe.exe（例如旧版 V13/V12 程序目录里自带的）：
        选文件夹 → 先对那份 ffmpeg 试编 nvenc → 能跑才复制到程序目录（覆盖）→ 重新检测编码器。"""
        try:
            r = _window.create_file_dialog(webview.FileDialog.FOLDER) or []
        except Exception as e:
            return {"ok": False, "message": "打开选择框失败：%s" % e}
        if not r:
            return {"ok": False, "canceled": True}
        src = str(r[0])
        pair = None
        for d in (src, os.path.join(src, "bin")):
            ff, fp = os.path.join(d, "ffmpeg.exe"), os.path.join(d, "ffprobe.exe")
            if os.path.isfile(ff) and os.path.isfile(fp):
                pair = (ff, fp)
                break
        if not pair:
            return {"ok": False, "message": "这个文件夹里没有同时找到 ffmpeg.exe 和 ffprobe.exe（选旧版程序目录，例如 V13 文件夹）"}
        ff, fp = pair
        st, dt = "na", ""
        try:
            st, dt = deps._nvenc_probe(ff)
        except Exception as e:
            st, dt = "bad", str(e)
        if st in ("driver", "bad"):
            why = "要求更高的显卡驱动" if st == "driver" else "显卡编码试编失败"
            return {"ok": False, "message": "这份 FFmpeg 不能用（%s：%s）" % (why, (dt or "").strip()[:160])}
        target = os.path.dirname(core.resource_path("ffmpeg.exe"))
        try:
            os.makedirs(target, exist_ok=True)
            for s, name in ((ff, "ffmpeg.exe"), (fp, "ffprobe.exe")):
                dst = os.path.join(target, name)
                if os.path.realpath(s) != os.path.realpath(dst):
                    tmp = dst + ".importing"
                    shutil.copy2(s, tmp)
                    os.replace(tmp, dst)
        except Exception as e:
            return {"ok": False, "message": "复制失败（文件可能被占用，先关掉正在运行的生成任务再试）：%s" % e}
        ok, why = deps.verify_tools(target)
        if not ok:
            return {"ok": False, "message": "复制后的组件无法运行：%s" % why}
        ver = ""
        try:
            p = subprocess.run([os.path.join(target, "ffmpeg.exe"), "-hide_banner", "-version"],
                               capture_output=True, timeout=20, creationflags=deps._no_window(),
                               env=deps._clean_env())
            lines = ((p.stdout or b"") + (p.stderr or b"")).decode("utf-8", "replace").splitlines()
            ver = lines[0].strip() if lines else ""
        except Exception:
            ver = ""
        try:
            enc = core.refresh_tools_status()
        except Exception:
            enc = getattr(core, "GPU_MODE", "cpu")
        try:
            logger.log_info("[组件] 已用本机 FFmpeg 覆盖：%s（nvenc 试编 %s）→ 当前编码器 %s" % (ver[:120], st, enc))
        except Exception:
            pass
        return {"ok": True, "encoder": enc, "version": ver, "nvenc": st}

    def recheck_tools(self):
        """手动放入 ffmpeg.exe / ffprobe.exe 后点「重新检测」"""
        miss = core.missing_tools()
        if miss:
            return {"ok": False, "missing": miss}
        target = os.path.dirname(core.resource_path("ffmpeg.exe"))
        ok, why = deps.verify_tools(target)
        if not ok:
            return {"ok": False, "missing": [], "message": why}
        try:
            enc = core.refresh_tools_status()
        except Exception:
            enc = getattr(core, "GPU_MODE", "cpu")
        return {"ok": True, "encoder": enc}

    def open_tools_dir(self):
        try:
            target = os.path.dirname(core.resource_path("ffmpeg.exe"))
            os.startfile(target)  # noqa: 仅 Windows
            return True
        except Exception:
            return False

    # ---------- 检查更新（GitHub Releases） ----------

    def open_external(self, url):
        try:
            u = str(url or "").strip()
            if not u.lower().startswith(("http://", "https://")):
                return False
            import webbrowser
            webbrowser.open(u)
            return True
        except Exception:
            return False

    def check_update(self):
        res = updater.check_update(core.APP_VERSION)
        if isinstance(res, dict):
            res["can_self_update"] = bool(self._install_exe_path())
        self._pending_update = res if (res.get("ok") and res.get("has_update") and res.get("asset")) else None
        return res

    def check_update_silent(self):
        """启动后在后台静默检查新版本：有更新就推 update_available 事件，由前端弹出
        「发现新版本（立即更新 / 暂不更新）」；没更新 / 检查失败都不打扰。"""
        if os.environ.get("FISSION_SKIP_AUTO_UPDATE"):
            return {"ok": False, "skipped": True}

        def _work():
            try:
                res = updater.check_update(core.APP_VERSION)
                if not (isinstance(res, dict) and res.get("ok") and res.get("has_update")):
                    logger.log_info("[更新] 启动自动检查：%s" % (
                        ("已是最新版本（%s）" % res.get("current")) if isinstance(res, dict) and res.get("ok")
                        else (res or {}).get("message", "检查失败")))
                    return
                res["can_self_update"] = bool(self._install_exe_path())
                if res.get("asset"):
                    self._pending_update = res
                logger.log_info("[更新] 启动自动检查：发现新版本 %s（当前 %s）" % (
                    res.get("latest"), res.get("current")))
                _emit("update_available", res)
            except Exception as e:
                try:
                    logger.log_info("[更新] 启动自动检查异常：%s" % e)
                except Exception:
                    pass

        threading.Thread(target=_work, daemon=True).start()
        return {"ok": True}

    def _install_exe_path(self):
        """打包后主程序 exe 的绝对路径；源码方式运行返回空串"""
        for cand in (sys.argv[0], sys.executable):
            p = os.path.abspath(cand or "")
            if not p.lower().endswith(".exe"):
                continue
            if os.path.basename(p).lower() in ("python.exe", "pythonw.exe"):
                continue
            if os.path.exists(p):
                return p
        return ""

    def start_update(self):
        if self._update_running:
            return {"ok": False, "message": "更新正在进行中"}
        info = self._pending_update
        if not info or not info.get("asset"):
            return {"ok": False, "message": "没有可用的更新包，请先点「检查更新」"}
        exe_path = self._install_exe_path()
        if not exe_path:
            return {"ok": False, "message": "源码方式运行不支持自动更新，请使用打包后的程序"}
        self._update_running = True
        threading.Thread(target=self._update_worker, args=(info, exe_path), daemon=True).start()
        return {"ok": True}

    def _update_worker(self, info, exe_path):
        work = None
        try:
            asset = info.get("asset") or {}
            work = tempfile.mkdtemp(prefix="fission_update_")
            _emit("update_progress", {
                "phase": "downloading", "percent": 0.0, "downloaded": 0,
                "total": int(asset.get("size") or 0), "message": "正在下载更新包…",
            })
            zip_path, _sha = updater.download_asset(
                asset, work, on_progress=lambda st: _emit("update_progress", st))
            _emit("update_progress", {
                "phase": "extracting", "percent": 100.0, "message": "下载完成，正在解压更新包…",
            })
            exe_name = os.path.basename(exe_path)
            src_root, exe_name = updater.prepare_update(
                zip_path, os.path.join(work, "pkg"), exe_name)
            try:
                os.remove(zip_path)
            except Exception:
                pass
            dst_root = os.path.dirname(exe_path)
            _emit("update_progress", {
                "phase": "applying", "percent": 100.0,
                "message": "准备替换程序文件，程序将自动退出并重启…",
            })
            updater.launch_applier(src_root, dst_root, exe_name, os.getpid(), work)
            _emit("update_ready", {"version": info.get("latest") or ""})
            time.sleep(1.5)
            os._exit(0)
        except Exception as e:
            self._update_running = False
            _emit("update_progress", {
                "phase": "error", "message": str(e), "error": str(e),
            })


# =========================================================
# 启动
# =========================================================

def run():
    global _window
    import logger
    logger.log_info("[启动] run() 开始")
    api = Api()
    logger.log_info("[启动] Api 创建完成")
    _install_bridge()
    # 开源版：ffmpeg / ffprobe 不再随包分发，缺失时由前端显示下载遮罩
    # （见 Api.get_tools_status / download_tools），这里不再阻塞退出

    # 允许接收资源管理器拖进来的文件：pywebview 只在 dom 注册过 drop 监听时
    # 才收集拖拽路径，我们不走 dom 那一套（前端直接读 chrome.webview），
    # 所以这里把计数拨到 1，让它照常把路径收进 _dnd_state['paths']。
    try:
        from webview.dom import _dnd_state
        _dnd_state["num_listeners"] = max(1, int(_dnd_state.get("num_listeners", 0) or 0))
    except Exception:
        pass

    import pathlib
    url = pathlib.Path(WEB_INDEX).as_uri()   # 中文/空格路径会转成 %XX，WebView2 更稳
    logger.log_info("[启动] create_window url=" + url)
    _window = webview.create_window(
        f"{core.APP_NAME} {core.APP_VERSION}",
        url=url,
        js_api=api, width=1320, height=880, min_size=(1000, 660),
        text_select=True,
    )
    threading.Thread(target=_flush_loop, daemon=True).start()
    logger.log_info("[启动] 即将 webview.start()")
    try:
        webview.start(gui="edgechromium", debug=False)
        logger.log_info("[启动] webview.start() 正常返回")
    except Exception:
        logger.log_error("[启动] webview.start() 异常:\n" + traceback.format_exc())
        raise
