# 文件分块器 · FileChunker

> **把任意文件按你想要的块数与每块大小切开，自动生成双击即可一键还原的脚本 —— 纯 Python + tkinter，零第三方依赖。**

![Python](https://img.shields.io/badge/Python-3.8%2B-blue?logo=python&logoColor=white)
![tkinter](https://img.shields.io/badge/GUI-tkinter-informational)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-2563eb?logo=windows&logoColor=windowsbg)
![Dependencies](https://img.shields.io/badge/Dependencies-none-brightgreen)
![License](https://img.shields.io/badge/License-MIT-green)

![界面](screenshot.png)

[English README](README.en.md) ｜ [详细使用说明](使用说明.md)

## 这是什么

有时候一个 30 MB 的压缩包因为各种限制发不出去，你想把它切成 3 个 10 MB 的小块，或者**自己决定**第一块大一点、第二块小一点，再发给朋友；朋友收齐后双击一下就还原回原来的压缩包。

市面上很多切分工具都有两个让人不放心的地方：
- **自作主张改数字**：你把分块1调大了，它悄悄把其他块调小去凑数，结果和预期对不上；
- **还原出错还拼出坏文件**：分块顺序错了、少拷了一块、某块被改过，拼出来一个打不开的文件还不告诉你。

「文件分块器」就是针对这两点做的：**手动调过的大小绝不被静默改平；还原时严格按顺序拼接，并对每一块和整文件核对 SHA-256。**

## 功能特性

- **选文件 & 定块数**：按钮选文件，或直接把文件拖进窗口；输入块数后立即生成每一块的滑块与输入框。
- **每块大小独立可调，绝不静默调平**：
  - 默认平均分配可直接输出；
  - 一旦手动动过滑块或改过输入框，当总和不够或超出原文件时，只弹出提示（如「全部加起来才 XX，根本就不够 XX」），由你自己调，或主动点「恢复平均分配」。
- **单位自动匹配 + 干净滑块刻度**：默认「自动（推荐）」按文件大小选 GB / MB / KB / 字节，也可手动指定；滑块自动吸附整齐刻度（如 `10`、`17.75`），不蹦长串小数，内部始终按整数字节精确切分。
- **整块文件夹式输出**：弹出 Windows 原生目录选择框，在所选位置生成一个以名称命名的文件夹，内含 `分块1-名称.block`、`分块2-名称.block`…… 以及还原脚本与清单。
- **名称上限 200 字**：默认用原文件名（不含扩展名），可改名；文件夹名、分块文件名与最终还原出来的文件名始终保持一致。
- **双一键还原脚本**：
  - `（运行我）一键合成原文件.py`：Windows / macOS / Linux 通用，仅需 Python 3 标准库；
  - `（运行我）一键合成原文件.bat`：Windows 双击即用；电脑没装 Python 时自动降级用系统自带 PowerShell 还原，同样带完整校验。
- **防漏块、防错序、防损坏**：严格按 `分块1 → 分块2 → …` 数字顺序拼接；缺块、多块、内容错序、改名错位或单字节篡改都会被拦截，绝不产出损坏文件。
- **同名冲突有提示、不偷删**：输出文件夹已存在时可选「自动新建带序号文件夹」「仅覆盖同名生成物」「取消」；还原目标同名文件已存在时可选「覆盖」「自动改名保留旧文件」「取消」。

## 运行与打包

本仓库只保留源码，不附带编译好的二进制文件。

### 直接用 Python 运行（零安装第三方库）

需要电脑装有 Python 3（自带 tkinter）：

```bash
python 文件分块器.py
```

### 打包成单文件 EXE（可选）

在 Windows 上双击 `一键打包EXE.bat`，或在已安装 `pyinstaller` 的环境执行：

```bash
python -m PyInstaller --onefile --windowed --name "文件分块器" "文件分块器.py"
```

## 输出与还原示例

假设把 `你好呀.zip`（30 MB）分成 3 块、名称保持 `你好呀`，选输出位置为 `D:\输出`，最终生成：

```text
D:\输出\你好呀\
├─ 分块1-你好呀.block
├─ 分块2-你好呀.block
├─ 分块3-你好呀.block
├─ manifest.json
├─ （运行我）一键合成原文件.py
├─ （运行我）一键合成原文件.bat
└─ 还原说明.txt
```

把整个 `你好呀` 文件夹拷给接收方，双击里面的 `.bat`（或运行 `.py`），还原后的 `你好呀.zip` 就会出现在 `你好呀\` 文件夹根目录。

## 目录结构

```text
.
├─ 文件分块器.py           # 主程序源码（GUI、滑块逻辑、分块与脚本生成）
├─ 一键打包EXE.bat         # 一键调用 PyInstaller 打包为单文件 exe
├─ 使用说明.md             # 详细中文使用说明
├─ README.md              # 中文说明（本文件）
├─ README.en.md           # English README
└─ screenshot.png         # 界面截图
```

## License

MIT License（见 [LICENSE](LICENSE)）。
