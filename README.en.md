# FileChunker

A lightweight, zero-dependency file splitter and one-click restore tool built with pure Python and tkinter.

Instead of forcing even chunks or silently re-balancing your manual edits, FileChunker lets you control the exact size of every chunk — and ships self-contained restore scripts that verify order and SHA-256 integrity before producing the original file.

![Python](https://img.shields.io/badge/Python-3.8%2B-blue?logo=python&logoColor=white)
![tkinter](https://img.shields.io/badge/GUI-tkinter-informational)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-2563eb?logo=windows&logoColor=windowsbg)
![Dependencies](https://img.shields.io/badge/Dependencies-none-brightgreen)
![License](https://img.shields.io/badge/License-MIT-green)

![Screenshot](screenshot.png)

[中文说明](README.md)

## Features

- **Pick a file & chunk count**: choose via button or drag-and-drop onto the window (Windows native file drop).
- **Per-chunk sliders and numeric inputs — never silently re-balanced**:
  - Default even split can be exported immediately.
  - Once you adjust a slider or edit a value, mismatched totals trigger a clear warning dialog (e.g. *"the total is only XX, which is not enough for XX"*) instead of silently changing other chunks.
- **Auto unit matching & clean slider steps**: automatically picks GB, MB, KB or bytes based on file size; slider positions snap to tidy numbers (like `10` or `17.75`) while internally computing exact integer bytes.
- **Folder-based output**: creates a named folder containing `分块1-<name>.block`, `分块2-<name>.block`, … plus `manifest.json` and restore scripts.
- **Flexible names (up to 200 chars)**: folder name, chunk file names and final restored filename always follow your chosen name.
- **Cross-platform one-click restore scripts**:
  - `（运行我）一键合成原文件.py`: runs on Windows, macOS and Linux with Python 3 stdlib.
  - `（运行我）一键合成原文件.bat`: double-clickable on Windows; falls back to built-in PowerShell with the same SHA-256 checks if Python is not installed.
- **Integrity & order safety**: merges strictly by numeric chunk index; refuses to merge if chunks are missing, extra, swapped, renamed out of order or modified (per-chunk and whole-file SHA-256).
- **Safe conflict handling**: offers "create a new numbered folder" or "overwrite only generated files" on the split side, and "overwrite / auto-rename / cancel" on the restore side — never silently overwrites existing user files.

## Usage

Run directly with Python 3 (tkinter included in standard Python installations):

```bash
python 文件分块器.py
```

Optional: build a standalone single-file Windows executable by double-clicking `一键打包EXE.bat` (requires PyInstaller), or run:

```bash
python -m PyInstaller --onefile --windowed --name "文件分块器" "文件分块器.py"
```

## License

MIT License. See [LICENSE](LICENSE).
