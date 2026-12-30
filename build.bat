@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ============================================================
rem  打包脚本（Nuitka standalone 目录式，不打包 ffmpeg/ffprobe）
rem  产物：build_out\<程序目录>\ 和 release\xuyang-fission-tool-win64.zip
rem ============================================================

rem 本机 Python（找不到则用 PATH 里的 python）
set "PY=python"
if exist "C:\Python314\python.exe" set "PY=C:\Python314\python.exe"

rem Visual Studio BuildTools 的 vcvars64.bat（按本机安装位置调整）
set "VCVARS="
if exist "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat" set "VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if not defined VCVARS if exist "C:\Program Files\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" set "VCVARS=C:\Program Files\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if not defined VCVARS if exist "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" set "VCVARS=C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"

rem Windows SDK 版本（按本机已安装的版本调整，默认 10.0.26100.0）
set "KITS=C:\Program Files (x86)\Windows Kits\10"
set "SDKVER=10.0.26100.0"

title 打包 旭阳的裂变工具
echo ============================================================
echo   打包 旭阳的裂变工具（目录式 standalone）
echo ============================================================
echo.

echo [1/5] 初始化 Visual Studio 编译环境
if defined VCVARS (
    call "!VCVARS!" >nul 2>&1
    echo       vcvars64.bat 已执行
) else (
    echo       警告：找不到 vcvars64.bat，请手动修改本脚本里的 VCVARS 路径
)

echo [2/5] 固定 Windows SDK 版本
set WindowsSDKVersion=%SDKVER%\
set WindowsSDKLibVersion=%SDKVER%\
echo       WindowsSDKVersion = [!WindowsSDKVersion!]

echo [3/5] 补齐 INCLUDE / LIB 里的 SDK 头文件与库路径
if defined INCLUDE (
    set "INCLUDE=!INCLUDE!;%KITS%\Include\%SDKVER%\ucrt;%KITS%\Include\%SDKVER%\shared;%KITS%\Include\%SDKVER%\um;%KITS%\Include\%SDKVER%\winrt"
) else (
    set "INCLUDE=%KITS%\Include\%SDKVER%\ucrt;%KITS%\Include\%SDKVER%\shared;%KITS%\Include\%SDKVER%\um;%KITS%\Include\%SDKVER%\winrt"
)
if defined LIB (
    set "LIB=!LIB!;%KITS%\Lib\%SDKVER%\ucrt\x64;%KITS%\Lib\%SDKVER%\um\x64"
) else (
    set "LIB=%KITS%\Lib\%SDKVER%\ucrt\x64;%KITS%\Lib\%SDKVER%\um\x64"
)
set "PATH=!PATH!;%KITS%\bin\%SDKVER%\x64"

echo [4/5] 开始编译（几分钟，请勿关闭窗口）
echo.
"%PY%" -m nuitka --standalone --windows-console-mode=disable ^
--windows-icon-from-ico=icon.ico ^
--include-data-dir=web=web ^
--include-data-dir=web_cw=web_cw ^
--include-data-dir=docs=docs ^
--include-data-files=LICENSE=LICENSE ^
--disable-plugin=pywebview ^
--include-package-data=webview ^
--include-module=webview.platforms.winforms ^
--include-module=webview.platforms.edgechromium ^
--include-module=webview.platforms.win32 ^
--include-package=pythonnet ^
--include-package-data=pythonnet ^
--include-package=clr_loader ^
--include-module=clr ^
--jobs=16 ^
--output-dir=build_out ^
--output-filename=旭阳的裂变工具.exe V13.py

if errorlevel 1 (
    echo.
    echo ============================================================
    echo   打包失败 —— 请把上面的报错内容截图或复制出来
    echo ============================================================
    pause
    exit /b 1
)

echo [5/5] 打成发布 zip
"%PY%" pack_release.py build_out release
if errorlevel 1 (
    echo 打包发布 zip 失败
    pause
    exit /b 1
)

echo.
echo ============================================================
echo   打包完成
echo   - 程序目录：build_out\ 下的 .dist 目录（解压即用）
echo   - 发布包  ：release\xuyang-fission-tool-win64.zip
echo   - 上传到 GitHub Releases 时 tag 用 v14.0.0 这样的版本号
echo ============================================================
pause
exit /b 0
