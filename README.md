# Video Transcoder Studio

基于 **Python + pywebview + FFmpeg** 构建的跨平台（macOS / Windows）本地视频转码桌面应用。  
无本地 HTTP 服务器依赖，前端通过 `pywebview` `js_api` 直连 Python 后端，使用系统原生文件/目录选择框零拷贝读取大文件。

---

## 核心功能

- **多码率控制模式**：支持 **CRF 恒定画质**、**1-pass ABR（单次平均码率）**、**1-pass CBR（单次恒定码率 + VBV）** 以及 **2-pass ABR（二次平均码率）**，双阶段自动隔离并清理临时 passlog，实时推送 `Pass 1/2` 与 `Pass 2/2` 进度。
- **多格式、无损音频与快捷预设**：支持 MP4 / MKV / MOV / WebM / GIF；视频音轨编码新增 **FLAC / ALAC / PCM 16-bit / PCM 24-bit** 无损格式并具备容器兼容性校验。
- **独立音频压制工作区**：支持纯音频或视频抽轨压制，覆盖 MP3 (CBR/VBR) / M4A (AAC) / Opus / OGG Vorbis / FLAC / ALAC / WAV (16/24-bit) / WavPack，支持采样率、声道数、音轨选择、EBU R128 响度标准化 (`loudnorm`)、音量增益与时间裁剪。
- **视频封装工作区（MP4 / MKV）**：零重编码流复制合并主视频、多条外挂音频与多条外挂字幕（`.srt` / `.ass` / `.ssa` / `.vtt` / `.sup`），支持轨道语言、标题、默认轨与毫秒级音画偏移（`-itsoffset`），MP4 自动将文本字幕转为 `mov_text`。
- **原生文件拖放导入**：基于 `pywebview` 原生 DOM 事件桥接直读磁盘绝对路径，支持拖拽单/多文件及文件夹，并按当前工作区与落区自动分类导入。
- **跨平台硬件加速**：自动检测并验证本机可用的硬件编码器，不可用时平滑回退至 CPU 软编：
  - **macOS**：Apple VideoToolbox（`h264_videotoolbox` / `hevc_videotoolbox`）
  - **Windows**：NVIDIA NVENC / Intel QSV / AMD AMF
  - **CPU 软编**：`libx264` / `libx265` / `libvpx-vp9` / `libsvtav1`
- **批量目录与统一并行队列**：支持多选文件、拖拽或递归扫描目录批量导入（输出自动保留目录结构），视频转码 / 音频压制 / 视频封装统一进入并行队列（1–8 并发），实时推送进度、速度、FPS 与剩余时间。
- **进阶编辑能力**：时间裁剪（`HH:MM:SS` 或秒数）、字幕压制（外挂或内嵌）、压缩到目标体积（支持搭配 2-pass ABR 精准控码）、实时 FFmpeg 命令预览与 `ffprobe` 媒体检测。

---

## 项目结构

```text
.
├── main.py                  # pywebview 桌面应用入口与 Api 桥接层
├── requirements.txt         # Python 依赖（pywebview、pyinstaller）
├── static/                  # 前端界面（无第三方框架依赖）
│   ├── index.html
│   ├── app.js
│   └── styles.css
└── transcoder/              # 核心转码引擎
    ├── paths.py             # 开发模式 / PyInstaller (_MEIPASS) 路径解析
    ├── probe.py             # ffprobe 媒体检测与 FFmpeg 二进制查找
    ├── hardware.py          # 跨平台硬件编码器自动检测与验证
    ├── presets.py           # 格式、编码器与快捷预设定义
    ├── command_builder.py   # FFmpeg 命令构建（画质/硬件加速/裁剪/字幕/目标体积）
    └── queue_manager.py     # 线程安全并行任务队列与实时进度解析
```

---

## 环境要求

- **Python 3.10+**
- **FFmpeg & FFprobe**（已加入系统 `PATH`，或放置在项目/应用同级 `bin/` 目录中）

---

## 快速开始（源码运行）

### macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

### Windows (PowerShell / CMD)

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

---

## 打包为独立桌面应用（PyInstaller）

> 打包前可将对应平台的静态版 `ffmpeg` / `ffprobe`（Windows 为 `ffmpeg.exe` / `ffprobe.exe`）放入项目根目录的 `bin/` 文件夹，一并打入应用包实现开箱即用。

### macOS（生成 `.app`）

```bash
source .venv/bin/activate
pyinstaller \
  --noconfirm \
  --clean \
  --windowed \
  --onedir \
  --name "VideoTranscoderStudio" \
  --add-data "static:static" \
  --add-binary "bin/ffmpeg:bin" \
  --add-binary "bin/ffprobe:bin" \
  main.py
```

产物位于 `dist/VideoTranscoderStudio.app`（若不内置 FFmpeg，去掉两行 `--add-binary` 参数即可）。

### Windows（生成 `.exe`）

```bat
.venv\Scripts\activate
pyinstaller ^
  --noconfirm ^
  --clean ^
  --windowed ^
  --onedir ^
  --name "VideoTranscoderStudio" ^
  --add-data "static;static" ^
  --add-binary "bin\ffmpeg.exe;bin" ^
  --add-binary "bin\ffprobe.exe;bin" ^
  main.py
```

产物位于 `dist\VideoTranscoderStudio\VideoTranscoderStudio.exe`（若需单文件 `.exe`，将 `--onedir` 替换为 `--onefile`）。

---

## 运行时目录与 FFmpeg 查找顺序

- **FFmpeg 查找优先级**：
  1. 应用包内置 `bin/` 目录（`sys._MEIPASS/bin`）
  2. 可执行文件 / `.app` 同级 `bin/` 目录
  3. 系统 `PATH`（macOS 自动兜底检查 `/opt/homebrew/bin` 与 `/usr/local/bin`）
- **默认输出目录**：
  - 源码开发模式：项目根目录下的 `outputs/`
  - 独立打包应用模式：`~/VideoTranscoderStudio/outputs/`（避免写入只读的应用包内部，也可在界面中随时修改）
