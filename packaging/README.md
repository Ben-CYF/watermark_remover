# 打包说明

本项目使用 **PyInstaller** 生成免安装程序目录，再用 **Inno Setup** 生成 Windows 安装包。

## 依赖

- Python 3.11 + 项目 `requirements.txt`
- `pip install pyinstaller`
- [Inno Setup 6](https://jrsoftware.org/isinfo.php)（安装后提供 `ISCC.exe`）
- FFmpeg（默认 `D:\ffmpeg\bin`，可用环境变量 `WM_FFMPEG_SOURCE` 指定其 `bin` 目录）

## 一键打包

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

产物：

- `dist\WatermarkRemover\`：免安装目录（已内置 `ffmpeg\bin\ffmpeg.exe`、`ffprobe.exe`）
- `release\WatermarkRemover-Setup-1.0.0.exe`：安装包

## 目录结构

```
assets/app.ico              应用/安装包图标（packaging/make_icon.py 生成）
packaging/app.spec          PyInstaller 配置
packaging/version_info.txt  EXE 版本信息
packaging/installer.iss     Inno Setup 安装脚本
packaging/ChineseSimplified.isl  安装向导简体中文语言文件
packaging/安装说明.txt      安装向导“安装前说明”页
```

## 说明

- 安装包默认按当前用户安装到 `%LOCALAPPDATA%\Programs\WatermarkRemover`，无需管理员权限；安装界面可选择为所有用户安装。
- 程序会优先使用安装目录下的 `ffmpeg\bin\ffmpeg.exe`，用户仍可通过菜单“工具 → 指定 FFmpeg…”改用其他版本。
- 自检命令：`WatermarkRemover.exe --selftest %TEMP%\report.txt`，会把内置 FFmpeg 的定位与版本写入报告文件。
