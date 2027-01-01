#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
文件分块器（带一键还原脚本输出）
- 仅依赖 Python 标准库，图形界面使用 tkinter。
- 内部一律按“整数字节”计算与存储大小，避免浮点/单位换算丢字节。
- 默认平均分配可直接输出；一旦手动改过滑块或输入框，绝不静默调整其他分块，
  总和不足或超出时只弹出提示，由用户自行修改。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Callable, Optional

APP_TITLE = "文件分块器"
RESTORE_PY_NAME = "（运行我）一键合成原文件.py"
RESTORE_BAT_NAME = "（运行我）一键合成原文件.bat"
MANIFEST_NAME = "manifest.json"
RESTORE_README_NAME = "还原说明.txt"
DEFAULT_SUFFIX = ".block"
MAX_NAME_LEN = 200  # Windows 单文件名上限 255 字符（含扩展名），预留 200 字安全够用

UNITS = {
    "GB": 1024 ** 3,
    "MB": 1024 ** 2,
    "KB": 1024,
    "B": 1,
}
UNIT_LABELS = {
    "AUTO": "自动（推荐）",
    "GB": "GB",
    "MB": "MB",
    "KB": "KB",
    "B": "字节(B)",
}

ILLEGAL_NAME_CHARS = set('\\/:*?"<>|')
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
CHUNK_INDEX_RE = re.compile(r"^分块(\d+)-")


# ─────────────────────────────────────────────────────────────────────────────
# 纯逻辑函数（不依赖 GUI，便于独立测试与复用）
# ─────────────────────────────────────────────────────────────────────────────

def average_sizes(total_bytes: int, count: int) -> list[int]:
    """把 total_bytes 平均分成 count 份，差额最多 1 字节，总和严格等于 total_bytes。"""
    if count < 1:
        raise ValueError("分块数量必须大于等于 1")
    if total_bytes < 0:
        raise ValueError("文件大小不能为负数")
    base, rem = divmod(total_bytes, count)
    return [base + (1 if i < rem else 0) for i in range(count)]


def format_bytes_human(num_bytes: int, unit: Optional[str] = None) -> str:
    """友好体积字符串；未指定 unit 时按大小自动选 B/KB/MB/GB。"""
    if unit is None:
        abs_n = abs(num_bytes)
        if abs_n >= 1024 ** 3:
            unit = "GB"
        elif abs_n >= 1024 ** 2:
            unit = "MB"
        elif abs_n >= 1024:
            unit = "KB"
        else:
            return f"{num_bytes} 字节"
    if unit == "GB":
        val = Decimal(num_bytes) / Decimal(1024 ** 3)
        return f"{val:.2f} GB"
    if unit == "MB":
        val = Decimal(num_bytes) / Decimal(1024 ** 2)
        return f"{val:.2f} MB"
    if unit == "KB":
        val = Decimal(num_bytes) / Decimal(1024)
        return f"{val:.2f} KB"
    return f"{num_bytes} 字节"


def auto_unit_for_size(total_bytes: int) -> str:
    """按原文件大小自动选普通人最顺手的单位：≥1GB用GB，≥1MB用MB，≥1KB用KB，否则用字节。"""
    if total_bytes >= 1024 ** 3:
        return "GB"
    if total_bytes >= 1024 ** 2:
        return "MB"
    if total_bytes >= 1024:
        return "KB"
    return "B"


def nice_slider_step_bytes(total_bytes: int, unit: str) -> int:
    """
    计算滑块每次跳动对应的整齐字节步长：让滑块大概 50~100 格拉满全量程，
    且换算成当前显示单位时是 1 / 2 / 2.5 / 5 × 10^n 这种干净数字（最多两位小数）。
    """
    if total_bytes <= 0:
        return 1
    mult = UNITS[unit]
    # 单格最小显示量不小于 0.01 个当前单位，避免出现 0 刻度
    target_div = Decimal(100)
    if (Decimal(total_bytes) / Decimal(mult)) / Decimal(100) < Decimal("0.01"):
        target_div = (Decimal(total_bytes) / Decimal(mult)) / Decimal("0.01")
        target_div = min(max(target_div, Decimal(1)), Decimal(100))
    raw_disp = (Decimal(total_bytes) / Decimal(mult)) / target_div
    if raw_disp <= 0:
        return 1
    # 找数量级 10^k，再匹配最近的 1 / 2 / 2.5 / 5 系数
    import math as _math
    exp = _math.floor(_math.log10(float(raw_disp)))
    base = Decimal(10) ** exp
    candidates = [Decimal("1") * base, Decimal("2") * base, Decimal("2.5") * base, Decimal("5") * base, Decimal("10") * base]
    best = min(candidates, key=lambda c: abs(c - raw_disp))
    # 若步长太小导致每格小于 1 字节，则按整字节取整
    step_b = (best * Decimal(mult)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return max(int(step_b), 1)


def snap_bytes_to_nice_step(val_bytes: int, total_bytes: int, unit: str) -> int:
    """把滑块拖动出的字节数吸附到整齐刻度（显示最多两位小数）。"""
    if val_bytes <= 0:
        return 0
    if val_bytes >= total_bytes:
        return total_bytes
    step = nice_slider_step_bytes(total_bytes, unit)
    snapped = int(round(val_bytes / step)) * step
    return max(0, min(total_bytes, snapped))


def format_size_with_exact(num_bytes: int, unit: str) -> str:
    return f"{format_bytes_human(num_bytes, unit)}（{num_bytes:,} 字节）"


def display_str_from_bytes(num_bytes: int, unit: str) -> str:
    """输入框显示文本：干净简洁，非字节单位最多保留 2 位小数；精确字节由右侧标签与内部状态保证。"""
    mult = UNITS[unit]
    if unit == "B":
        return str(num_bytes)
    val = (Decimal(num_bytes) / Decimal(mult)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    s = format(val, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s if s and s != "-0" else "0"


def bytes_from_display_text(text: str, unit: str) -> Optional[int]:
    """
    把用户输入换算为整数字节（四舍五入到最近字节）。
    空字符串、非数字、负数或换算后小于 1 字节（且非 0 输入）返回 None，交由上层报错。
    0 是合法数字输入（返回 0），但分块为 0 会在大小校验中提示。
    """
    if text is None:
        return None
    t = str(text).strip().replace(",", "")
    if not t:
        return None
    try:
        dec = Decimal(t)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    try:
        exact = dec * Decimal(UNITS[unit])
        rounded = exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        return int(rounded)
    except (InvalidOperation, ValueError, OverflowError):
        return None


def validate_name(name: str) -> tuple[bool, str]:
    if name is None or not name.strip():
        return False, "分块名称不能为空，请在名称输入框里填写一个名字。"
    if len(name) > MAX_NAME_LEN:
        return False, f"这个文件名太长了，请在输入框里面把名字改成别的{MAX_NAME_LEN}个字以内"
    if any(ch in ILLEGAL_NAME_CHARS or ord(ch) < 32 for ch in name):
        return False, '名称里不能包含这些字符：\\ / : * ? " < > |'
    if name.endswith(" ") or name.endswith("."):
        return False, "名称不能以空格或英文句点（.）结尾。"
    if name.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
        return False, "这个名称是 Windows 系统保留名（如 CON、PRN、COM1 等），请换一个名字。"
    return True, ""


def normalize_suffix(suffix: str) -> tuple[Optional[str], str]:
    s = (suffix or "").strip()
    if not s:
        s = DEFAULT_SUFFIX
    s = "." + s.lstrip(".")
    if len(s) < 2 or len(s) > 20:
        return None, "分块后缀长度不合适（建议 2～20 个字符，例如 .block）。"
    if any(ch in ILLEGAL_NAME_CHARS or ch.isspace() or ord(ch) < 32 for ch in s[1:]):
        return None, '分块后缀里不能包含空格或特殊符号 \\ / : * ? " < > |。'
    if s.endswith("."):
        return None, "分块后缀不能以英文句点结尾。"
    return s, ""


_COMPOUND_TAR_EXTS = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tar.lz4", ".tar.lzma")
_VOLUME_EXT_RE = re.compile(r"\.(7z|zip|rar|tar)\.\d{3}$", re.IGNORECASE)


def original_file_ext(path: Path) -> str:
    """取原文件的完整扩展名：保留 .tar.gz 等复合压缩后缀与分卷后缀，普通文件只取最后一段（如 .zip）。"""
    name = path.name
    lower = name.lower()
    for ce in _COMPOUND_TAR_EXTS:
        if lower.endswith(ce):
            return name[-len(ce):]
    if _VOLUME_EXT_RE.search(lower):
        # 如 backup.7z.001 -> .7z.001
        idx = lower.rfind(".", 0, lower.rfind("."))
        if idx >= 0:
            return name[idx:]
    return path.suffix


def default_chunk_name(path: Path) -> str:
    """界面默认名称：去掉完整原扩展名（含 .tar.gz / .7z.001），避免还原时拼两遍。"""
    ext = original_file_ext(path)
    name = path.name
    if ext and name.lower().endswith(ext.lower()):
        return name[:-len(ext)]
    return path.stem


def _snapshot_for_overwrite(src: Path):
    """仅在输出块会覆盖源文件本身时使用：先复制到独立临时目录再读，退出自动清理。"""
    @contextlib.contextmanager
    def _ctx():
        with tempfile.TemporaryDirectory(prefix="chunker_src_") as td:
            snap = Path(td) / "source_snapshot.bin"
            shutil.copyfile(src, snap)
            yield snap
    return _ctx()


def validate_chunk_sizes(sizes: list[Optional[int]], total_bytes: int, edited: bool, unit_label_for_msg: str = "MB") -> tuple[bool, str]:
    """
    校验分块大小。
    - 任何块输入无效（非数字、负数）或 <=0 字节：报错。
    - 未手动编辑（默认平均态）：总和与文件大小一致即可直接分。
    - 手动编辑过：绝不改别的块；总和不足或超出时给出指定提示。
    """
    bad_indices = [i + 1 for i, s in enumerate(sizes) if s is None or s < 1]
    if bad_indices:
        shown = "、".join(f"分块{i}" for i in bad_indices[:10])
        more = f" 等共 {len(bad_indices)} 块" if len(bad_indices) > 10 else ""
        return False, f"以下分块的大小不是有效正整数（或换算后不足 1 字节）：\n{shown}{more}\n\n请在对应输入框里填入大于 0 的数字。"

    assert all(s is not None for s in sizes)
    real_sizes = [int(s) for s in sizes]  # type: ignore[arg-type]
    current_sum = sum(real_sizes)

    if current_sum == total_bytes:
        return True, ""

    if not edited:
        # 理论上只有手动改过才会不一致；防御性兜底也绝不静默改数。
        edited = True

    sum_str = format_size_with_exact(current_sum, unit_label_for_msg)
    total_str = format_size_with_exact(total_bytes, unit_label_for_msg)
    if current_sum < total_bytes:
        diff = total_bytes - current_sum
        msg = (
            f"当前分的大小不合理：\n"
            f"全部加起来才 {sum_str}，根本就不够 {total_str}！\n"
            f"还差：{format_size_with_exact(diff, unit_label_for_msg)}。\n\n"
            f"程序不会自动把其他块调成平均，请您自己在输入框或滑块里重新调整。"
        )
    else:
        diff = current_sum - total_bytes
        msg = (
            f"当前分的大小不合理：\n"
            f"全部加起来已经有 {sum_str}，比原文件大小 {total_str} 多出了 {format_size_with_exact(diff, unit_label_for_msg)}！\n"
            f"多出来的大小没有对应的数据可切，分出来会对不上原文件。\n\n"
            f"程序不会自动把其他块调成平均，请您自己在输入框或滑块里重新调整。"
        )
    return False, msg


def find_non_conflicting_dir(parent: Path, base_name: str) -> Path:
    """返回 parent/base_name 或 parent/base_name(2) 等第一个不存在的路径。"""
    candidate = parent / base_name
    idx = 2
    while candidate.exists():
        candidate = parent / f"{base_name}({idx})"
        idx += 1
    return candidate


def sha256_file(path: Path, chunk_size: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


# ─────────────────────────────────────────────────────────────────────────────
# 一键还原脚本模板（.py 跨平台 + .bat Windows 入口含 PowerShell 兜底）
# ─────────────────────────────────────────────────────────────────────────────

RESTORE_PY_TEMPLATE = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# CHUNKER_RESTORE_SCRIPT_MARKER_V1
"""
一键合成原文件（跨平台：Windows / macOS / Linux，仅需 Python 3 标准库）

把本脚本与全部分块、manifest.json 放在同一个文件夹里运行即可：
  - 双击运行（或在终端执行 python "（运行我）一键合成原文件.py"）
  - 合成后的原文件会生成在本脚本所在的文件夹（输出文件夹的根目录）里
  - 严格按 manifest.json 中的分块顺序拼接，并逐块 + 整文件核对大小与 SHA-256
  - 缺块、多块、错序、改名错位或内容损坏都会拒绝合成并明确提示

可选命令行参数（便于无人值守调用）：
  --dir PATH     指定分块所在文件夹（默认：本脚本所在文件夹）
  --overwrite    目标文件已存在时直接覆盖
  --rename       目标文件已存在时自动改名为“名称_还原2.后缀”
  --yes          非交互模式：已存在同名文件时自动改名，不弹窗也不等待键盘输入
"""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

EMBEDDED_MANIFEST_JSON = r"""@@EMBEDDED_MANIFEST_JSON@@"""

CHUNK_INDEX_RE = re.compile(r"^分块(\d+)-")


def _load_manifest(base_dir: Path) -> dict:
    embedded = json.loads(EMBEDDED_MANIFEST_JSON)
    mpath = base_dir / "manifest.json"
    if mpath.is_file():
        try:
            data = json.loads(mpath.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and isinstance(data.get("chunks"), list) and data.get("target_filename"):
                return data
        except Exception as exc:
            print(f"[提示] manifest.json 读取失败（{exc}），改用脚本内置清单继续核对。")
    return embedded


def _show_dialog(kind: str, title: str, message: str, allow_three_choice: bool = False):
    """尽量用系统弹窗提示；无图形环境时退回控制台。返回 True/False/None 或 None(普通弹窗)。"""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        if allow_three_choice:
            ans = messagebox.askyesnocancel(title=title, message=message, parent=root)
        elif kind == "error":
            messagebox.showerror(title=title, message=message, parent=root)
            ans = None
        elif kind == "warn":
            messagebox.showwarning(title=title, message=message, parent=root)
            ans = None
        else:
            messagebox.showinfo(title=title, message=message, parent=root)
            ans = None
        root.destroy()
        return ans
    except Exception:
        return None


def _confirm_existing_target(target: Path, base_name: str, ext: str, args) -> Path | None:
    if not target.exists():
        return target
    if args.overwrite:
        return target
    if args.rename or args.yes:
        return _next_renamed_target(target.parent, base_name, ext)

    msg = (
        f"还原位置已存在同名文件：\n{target}\n\n"
        "请选择如何处理：\n"
        "  · “是”：覆盖这个已存在的文件\n"
        "  · “否”：保留旧文件，自动改名为新名字（推荐）\n"
        "  · “取消”：不还原"
    )
    ans = _show_dialog("warn", "还原位置存在同名文件", msg, allow_three_choice=True)
    if ans is True:
        return target
    if ans is False:
        return _next_renamed_target(target.parent, base_name, ext)
    # 点“取消”（或无法弹窗）时一律中止，绝不擅自改名继续写文件；改名须用 --rename / --yes 明确指定
    return None


def _next_renamed_target(parent: Path, base_name: str, ext: str) -> Path:
    idx = 2
    while True:
        cand = parent / f"{base_name}_还原{idx}{ext}"
        if not cand.exists():
            return cand
        idx += 1


def _target_ext(filename: str) -> str:
    lower = filename.lower()
    for ce in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tar.lz4", ".tar.lzma"):
        if lower.endswith(ce):
            return filename[-len(ce):]
    m = re.search(r"\.(7z|zip|rar|tar)\.\d{3}$", lower)
    if m:
        return filename[m.start():]
    return Path(filename).suffix


def restore(base_dir: Path, args) -> int:
    if not base_dir.is_dir():
        return _fail(f"分块文件夹不存在：\n{base_dir}", args)

    manifest = _load_manifest(base_dir)
    chunks = manifest["chunks"]
    suffix = manifest.get("suffix", ".block")
    target_filename = manifest["target_filename"]

    # 防目录穿越：还原文件名必须是纯文件名
    if Path(target_filename).name != target_filename or target_filename in (".", ".."):
        return _fail(f"清单中的目标文件名不安全：{target_filename}", args)

    # 1) 按清单序号严格排序核对：分块1、分块2 …… 不依赖系统字符串排序
    try:
        sorted_chunks = sorted(chunks, key=lambda c: int(c["index"]))
    except Exception as exc:
        return _fail(f"清单中的分块序号无效：{exc}", args)

    missing = []
    size_bad = []
    hash_bad = []
    expected_names = set()

    for pos, item in enumerate(sorted_chunks, start=1):
        idx = int(item["index"])
        fname = item["filename"]
        expected_names.add(fname)
        if idx != pos or Path(fname).name != fname or not fname.startswith(f"分块{pos}-"):
            return _fail(
                f"分块顺序或编号异常：第 {pos} 个位置对应的却是「{fname}」。\n"
                "请检查分块是否被改名、漏块或混入了别的文件。",
                args,
            )
        fpath = base_dir / fname
        if not fpath.is_file():
            missing.append(fname)
            continue

    # 检查是否多出了同后缀的“分块N-...”文件（例如旧分块残留、别的分块混入）
    extra = []
    for p in sorted(base_dir.iterdir()):
        if not p.is_file():
            continue
        if p.name in expected_names:
            continue
        m = CHUNK_INDEX_RE.match(p.name)
        if m and p.name.endswith(suffix):
            extra.append(p.name)

    if missing or extra:
        parts = ["分块不完整或存在多余分块，为避免拼出损坏文件，已停止还原："]
        if missing:
            parts.append("\n【缺少以下分块】（请找齐放回本文件夹）：")
            parts.extend(f"  - {n}" for n in missing)
        if extra:
            parts.append("\n【多出以下同后缀分块】（请移走不属于本次分块的文件）：")
            parts.extend(f"  - {n}" for n in extra)
        parts.append(f"\n当前文件夹：{base_dir}")
        return _fail("\n".join(parts), args)

    # 2) 合成前逐块核对大小与 SHA-256（能抓出错序、篡改、坏块）
    for pos, item in enumerate(sorted_chunks, start=1):
        fpath = base_dir / item["filename"]
        actual_size = fpath.stat().st_size
        if actual_size != int(item["size"]):
            size_bad.append(f"{item['filename']}（应为 {item['size']} 字节，实际 {actual_size} 字节）")
            continue
        h = hashlib.sha256()
        with open(fpath, "rb") as f:
            while True:
                buf = f.read(4 * 1024 * 1024)
                if not buf:
                    break
                h.update(buf)
        if h.hexdigest() != item["sha256"]:
            hash_bad.append(item["filename"])

    if size_bad or hash_bad:
        parts = ["分块完整性校验失败，未合成文件（分块可能被修改、损坏或内容放错位置）："]
        if size_bad:
            parts.append("\n【大小不符】")
            parts.extend(f"  - {s}" for s in size_bad)
        if hash_bad:
            parts.append("\n【内容哈希 SHA-256 不符】")
            parts.extend(f"  - {n}" for n in hash_bad)
        return _fail("\n".join(parts), args)

    # 3) 目标同名文件处理
    ext = manifest.get("original_ext") or _target_ext(target_filename)
    base_name = manifest.get("base_name")
    if not base_name:
        if ext and target_filename.lower().endswith(ext.lower()):
            base_name = target_filename[:-len(ext)]
        else:
            base_name = Path(target_filename).stem
    target_path = _confirm_existing_target(base_dir / target_filename, base_name, ext, args)
    if target_path is None:
        print("[已取消] 已取消还原，未改动任何文件。")
        return 1

    # 4) 先写入临时文件并再次核对整文件大小 + SHA-256，全部通过后原子替换
    tmp_path = base_dir / f".{target_filename}.merging.{os.getpid()}.tmp"
    total_hasher = hashlib.sha256()
    total_written = 0
    try:
        with open(tmp_path, "wb") as out:
            for item in sorted_chunks:
                with open(base_dir / item["filename"], "rb") as inp:
                    while True:
                        buf = inp.read(4 * 1024 * 1024)
                        if not buf:
                            break
                        out.write(buf)
                        total_hasher.update(buf)
                        total_written += len(buf)
            out.flush()
            os.fsync(out.fileno())

        expected_total = int(manifest["total_bytes"])
        expected_hash = manifest["whole_sha256"]
        if total_written != expected_total or total_hasher.hexdigest() != expected_hash:
            return _fail(
                f"合成后的文件完整性校验未通过（期望 {expected_total} 字节，实际 {total_written} 字节），已删除临时文件。",
                args,
            )
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    ok_msg = (
        f"还原成功！已按 1～{len(sorted_chunks)} 的正确顺序拼合并通过 SHA-256 校验。\n\n"
        f"还原后的文件：\n{target_path}\n"
        f"文件大小：{total_written:,} 字节"
    )
    _info(ok_msg, args)
    return 0


def _fail(msg: str, args) -> int:
    print("[失败] " + msg)
    if not args.quiet and not args.yes:
        _show_dialog("error", "一键合成原文件 - 失败", msg)
    return 2


def _info(msg: str, args) -> None:
    print("[成功] " + msg)
    if not args.quiet and not args.yes:
        _show_dialog("info", "一键合成原文件 - 完成", msg)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="一键合成原文件（自动校验顺序与 SHA-256 完整性）")
    parser.add_argument("--dir", default=None, help="分块所在文件夹，默认本脚本所在文件夹")
    parser.add_argument("--overwrite", action="store_true", help="同名文件存在时直接覆盖")
    parser.add_argument("--rename", action="store_true", help="同名文件存在时自动改名")
    parser.add_argument("--yes", action="store_true", help="非交互模式（同名自动改名，不弹窗）")
    parser.add_argument("--quiet", action="store_true", help="只输出到控制台，不弹窗")
    args = parser.parse_args(argv)

    if args.dir:
        base_dir = Path(args.dir).resolve()
    else:
        try:
            base_dir = Path(__file__).resolve().parent
        except NameError:
            base_dir = Path.cwd().resolve()

    print(f"正在从文件夹还原：{base_dir}")
    try:
        return restore(base_dir, args)
    except Exception as exc:
        return _fail(f"还原过程中发生未预期的错误：{exc}", args)


if __name__ == "__main__":
    sys.exit(main())
'''


# PowerShell 兜底：对方电脑完全没装 Python 时使用。
# 本段保持 100% 纯 ASCII，追加在 .bat 后半段（__PS_CODE_BELOW__ 标记之后），
# 由 PowerShell 读取自身 .bat 并执行，既不产生额外 .ps1 文件，也彻底避免编码与转义问题。
POWERSHELL_FALLBACK = r"""
$ErrorActionPreference = 'Stop'
$base = $args[0]
if (-not $base) { $base = $env:RESTORE_BASE_DIR }
try {
    $manifestPath = Join-Path $base 'manifest.json'
    $m = [System.IO.File]::ReadAllText($manifestPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
    $suffix = [string]$m.suffix
    $targetName = [string]$m.target_filename
    if ([System.IO.Path]::GetFileName($targetName) -ne $targetName) { throw "Unsafe target filename in manifest." }
    $ordered = @($m.chunks | Sort-Object {[int]$_.index})
    for ($i = 0; $i -lt $ordered.Count; $i++) {
        if ([int]$ordered[$i].index -ne ($i + 1)) { throw "Chunk index sequence broken in manifest at position $($i+1)." }
        $fn = [string]$ordered[$i].filename
        if ([System.IO.Path]::GetFileName($fn) -ne $fn) { throw "Unsafe chunk path in manifest: $fn" }
    }
    $expected = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    foreach ($c in $ordered) { [void]$expected.Add([string]$c.filename) }
    $missing = New-Object 'System.Collections.Generic.List[string]'
    foreach ($c in $ordered) {
        $p = Join-Path $base ([string]$c.filename)
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { $missing.Add([string]$c.filename) }
    }
    $extra = New-Object 'System.Collections.Generic.List[string]'
    foreach ($f in (Get-ChildItem -LiteralPath $base -File)) {
        if ($f.Name.EndsWith($suffix, [StringComparison]::OrdinalIgnoreCase) -and -not $expected.Contains($f.Name)) {
            $extra.Add($f.Name)
        }
    }
    if ($missing.Count -gt 0 -or $extra.Count -gt 0) {
        Write-Host "[FAIL] Missing or extra chunk files detected. Nothing was merged."
        $missing | ForEach-Object { Write-Host "  MISSING: $_" }
        $extra | ForEach-Object { Write-Host "  EXTRA:   $_" }
        exit 2
    }
    foreach ($c in $ordered) {
        $p = Join-Path $base ([string]$c.filename)
        $len = (Get-Item -LiteralPath $p).Length
        if ($len -ne [long]$c.size) { throw "Size mismatch on $($c.filename): expected $($c.size), got $len" }
        $hash = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($hash -ne ([string]$c.sha256).ToLowerInvariant()) { throw "SHA-256 mismatch on $($c.filename) (content changed or wrong order)" }
    }
    $target = Join-Path $base $targetName
    if (Test-Path -LiteralPath $target) {
        $stem = [string]$m.base_name
        $ext = [System.IO.Path]::GetExtension($targetName)
        $idx = 2
        do {
            $target = Join-Path $base ($stem + '_restored' + $idx + $ext)
            $idx++
        } while (Test-Path -LiteralPath $target)
        Write-Host "[INFO] Target already existed; saving as: $target"
    }
    $tmp = Join-Path $base ('.merging_' + $PID + '.tmp')
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $out = [System.IO.File]::Open($tmp, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
        $total = [long]0
        try {
            # Stream with a fixed 4 MiB buffer instead of ReadAllBytes: a single byte[]
            # cannot exceed ~2 GiB in .NET, which would fail for allowed 3 GiB chunks.
            $buf = New-Object byte[] (4 * 1024 * 1024)
            foreach ($c in $ordered) {
                $inStream = [System.IO.File]::Open((Join-Path $base ([string]$c.filename)), [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read)
                try {
                    while ($true) {
                        $n = $inStream.Read($buf, 0, $buf.Length)
                        if ($n -le 0) { break }
                        $out.Write($buf, 0, $n)
                        $sha.TransformBlock($buf, 0, $n, $null, 0) | Out-Null
                        $total += $n
                    }
                } finally { $inStream.Close() }
            }
            $sha.TransformFinalBlock([byte[]]@(), 0, 0) | Out-Null
        } finally { $out.Close() }
        $finalHash = ([BitConverter]::ToString($sha.Hash) -replace '-', '').ToLowerInvariant()
        if ($total -ne [long]$m.total_bytes -or $finalHash -ne ([string]$m.whole_sha256).ToLowerInvariant()) {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            throw "Final merged file verification failed."
        }
        Move-Item -LiteralPath $tmp -Destination $target -Force
    } finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
        $sha.Dispose()
    }
    Write-Host "[OK] Restore succeeded and SHA-256 verified: $target"
    exit 0
} catch {
    Write-Host "[FAIL] $($_.Exception.Message)"
    exit 2
}
"""


def build_restore_bat_file(py_path: Path) -> None:
    """
    写入「CMD 启动器 + PowerShell 兜底代码」一体 .bat（纯 ASCII、CRLF 换行，任何系统代码页均不乱码）：
    - 通过还原脚本内部的专属标记 CHUNKER_RESTORE_SCRIPT_MARKER_V1 定位还原 .py（哪怕用户改了 .py 名字也能认准），
      绝不误执行同目录无关的 a.py 等其他脚本；
    - 某个 Python 命令不存在或启动失败时自动降级尝试下一个，全失败再走 PowerShell 兜底；
    - PowerShell 兜底同样做完整性检查与 SHA-256 校验、同名自动改名保护。
    """
    lines = [
        "@echo off",
        "setlocal enabledelayedexpansion",
        "rem One-click restore launcher for Windows (GBK-safe, CRLF).",
        "set \"SCRIPT_DIR=%~dp0\"",
        "set \"RESTORE_PY=\"",
        'for /f "delims=" %%F in (\'dir /b /a-d "%SCRIPT_DIR%*.py" 2^>nul\') do (',
        '    findstr /m /c:"CHUNKER_RESTORE_SCRIPT_MARKER_V1" "%SCRIPT_DIR%%%F" >nul 2>nul && if not defined RESTORE_PY set "RESTORE_PY=%%F"',
        ")",
        "",
        'if not defined RESTORE_PY (',
        "    echo [FAIL] Restore .py script was not found in this folder.",
        "    echo [FAIL] Keep the restore .py file in the same folder as this .bat file.",
        "    exit /b 2",
        ")",
        "",
        "set \"PY_OK=\"",
        "call py -3 -c \"pass\" >nul 2>nul",
        "if !errorlevel! equ 0 set \"PY_OK=py -3\"",
        "if not defined PY_OK (",
        "    call python -c \"pass\" >nul 2>nul",
        "    if !errorlevel! equ 0 set \"PY_OK=python\"",
        ")",
        "if not defined PY_OK (",
        "    call python3 -c \"pass\" >nul 2>nul",
        "    if !errorlevel! equ 0 set \"PY_OK=python3\"",
        ")",
        "if defined PY_OK (",
        "    call !PY_OK! \"%SCRIPT_DIR%%RESTORE_PY%\" %*",
        "    exit /b !errorlevel!",
        ")",
        "",
        ":USE_POWERSHELL",
        "echo [INFO] Python not found; running built-in PowerShell restore fallback...",
        'set "RESTORE_BASE_DIR=%SCRIPT_DIR%"',
        "powershell -NoProfile -ExecutionPolicy Bypass -Command \"$self = Get-Content -LiteralPath '%~f0' -Raw -Encoding ASCII; $idx = $self.LastIndexOf('#__PS_BODY_START__'); Invoke-Expression $self.Substring($idx + 19)\"",
        "exit /b %errorlevel%",
        "",
        "#__PS_BODY_START__",
    ]
    ps_lines = [l for l in POWERSHELL_FALLBACK.strip("\n").splitlines() if l.strip()]
    raw = ("\r\n".join(lines + ps_lines) + "\r\n").encode("ascii")
    py_path.write_bytes(raw)

def build_restore_py_content(manifest: dict) -> str:
    embedded_json = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
    # 防止嵌入 JSON 中出现三引号闭合序列（正常文件名不会含，但稳妥替换）
    embedded_json = embedded_json.replace('"""', '\\"\\"\\"')
    return RESTORE_PY_TEMPLATE.replace("@@EMBEDDED_MANIFEST_JSON@@", embedded_json)


RESTORE_README_TEMPLATE = """【一键还原说明】

把这一整个文件夹（{folder_name}）完整拷贝给对方或拷到目标电脑，里面的分块不要单独改名字。

方式一（Windows 最简单）：双击「{bat_name}」
方式二（Windows / macOS / Linux 通用，需电脑装有 Python 3）：
  在本文件夹中运行：python "{py_name}"
  （Mac/Linux 若 python 命令不存在，请用 python3）

还原结果：
  在本文件夹（{folder_name}）根目录生成「{target_filename}」。
  还原脚本会严格按 分块1 → 分块2 → … 的顺序拼接，并逐块与整文件核对 SHA-256。
  如果缺块、多块、顺序错了、某块被改过，或者目标位置已有同名文件，都会明确提示，
  不会悄悄拼出一个损坏的文件，也不会默认覆盖掉你已有的同名文件。

清单文件 {manifest_name} 记录了每个分块的大小与哈希，请不要删掉；万一删掉，.py 脚本里也有备份清单。
"""


def perform_split(
    source_path: Path | str,
    out_dir: Path | str,
    name: str,
    sizes: list[int],
    suffix: str = DEFAULT_SUFFIX,
    cleanup_stale_chunks: bool = True,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Path:
    """
    执行分块并写出还原脚本与清单。
    out_dir 即最终的输出文件夹本身（如 所选路径/名称）。
    """
    src = Path(source_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"源文件不存在：{src}")

    ok_name, name_err = validate_name(name)
    if not ok_name:
        raise ValueError(name_err)

    # 兼容直接传 path.stem 的旧式默认名调用：demo.tar + .tar.gz → demo，避免拼成 demo.tar.tar.gz
    original_ext = original_file_ext(src)
    if name == src.stem and original_ext != src.suffix:
        name = default_chunk_name(src)

    norm_suffix, suf_err = normalize_suffix(suffix)
    if not norm_suffix:
        raise ValueError(suf_err)

    total_bytes = src.stat().st_size
    ok_size, size_err = validate_chunk_sizes(sizes, total_bytes, edited=True)
    if not ok_size:
        raise ValueError(size_err)

    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)

    src_key = os.path.normcase(str(src))
    expected_names = {f"分块{i}-{name}{norm_suffix}" for i in range(1, len(sizes) + 1)}
    # 源文件本身绝不作为“多余旧块”清理；若源文件正是本次要覆盖的某个分块名，则先快照再覆盖
    target_keys = {
        os.path.normcase(str((out / fname).resolve()))
        for fname in expected_names
    }
    read_src_ctx = _snapshot_for_overwrite(src) if src_key in target_keys else contextlib.nullcontext(src)

    with read_src_ctx as read_src:
        if cleanup_stale_chunks:
            # 仅清理与本次“名称+后缀”完全一致、但序号超出本次块数且非本次源文件的旧分块
            prefix_pat = re.compile(r"^分块(\d+)-" + re.escape(name) + re.escape(norm_suffix) + r"$")
            for existing in list(out.iterdir()):
                if (existing.is_file()
                        and os.path.normcase(str(existing.resolve())) != src_key
                        and existing.name not in expected_names
                        and prefix_pat.match(existing.name)):
                    existing.unlink()

        target_filename = f"{name}{original_ext}"
        whole_hasher = hashlib.sha256()
        chunk_entries = []
        chunk_size_read = 4 * 1024 * 1024
        total_written = 0
        start_time = time.time()

        # 使用单一共享读取流顺序写入，避免大文件频繁开关源文件与偏移误差
        with open(read_src, "rb") as src_f:
            for idx, chunk_bytes in enumerate(sizes, start=1):
                fname = f"分块{idx}-{name}{norm_suffix}"
                fpath = out / fname
                part_hasher = hashlib.sha256()
                part_written = 0
                remaining = chunk_bytes
                with open(fpath, "wb") as out_f:
                    while remaining > 0:
                        to_read = min(remaining, chunk_size_read)
                        buf = src_f.read(to_read)
                        if not buf:
                            raise IOError(f"源文件读取提前结束：已读 {total_written} 字节，预期 {total_bytes} 字节")
                        out_f.write(buf)
                        part_hasher.update(buf)
                        whole_hasher.update(buf)
                        part_written += len(buf)
                        total_written += len(buf)
                        remaining -= len(buf)
                entry = {
                    "index": idx,
                    "filename": fname,
                    "size": part_written,
                    "sha256": part_hasher.hexdigest(),
                }
                chunk_entries.append(entry)
                if progress_cb:
                    progress_cb(total_written / max(total_bytes, 1), f"正在写入 {fname}（{format_bytes_human(part_written)}）")

        if total_written != total_bytes:
            raise IOError(f"分块总字节数（{total_written}）与源文件大小（{total_bytes}）不一致，已中止。")

        manifest = {
            "format_version": 1,
            "base_name": name,
            "original_ext": original_ext,
            "target_filename": target_filename,
            "suffix": norm_suffix,
            "total_bytes": total_bytes,
            "whole_sha256": whole_hasher.hexdigest(),
            "chunk_count": len(sizes),
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "chunks": chunk_entries,
        }

        (out / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / RESTORE_PY_NAME).write_text(build_restore_py_content(manifest), encoding="utf-8", newline="\n")
        build_restore_bat_file(out / RESTORE_BAT_NAME)
        (out / RESTORE_README_NAME).write_text(
            RESTORE_README_TEMPLATE.format(
                folder_name=out.name,
                bat_name=RESTORE_BAT_NAME,
                py_name=RESTORE_PY_NAME,
                target_filename=target_filename,
                manifest_name=MANIFEST_NAME,
            ),
            encoding="utf-8",
        )

        if progress_cb:
            progress_cb(1.0, f"完成！耗时 {time.time() - start_time:.1f} 秒")
        return out


# ─────────────────────────────────────────────────────────────────────────────
# Windows 原生文件拖拽支持（不依赖第三方库）
# ─────────────────────────────────────────────────────────────────────────────

def enable_windows_file_drop(widget, on_files_dropped: Callable[[list[str]], None]) -> Optional[Callable[[], None]]:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32

    GWL_WNDPROC = -4
    WM_DROPFILES = 0x0233
    WM_NCDESTROY = 0x0082

    is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8
    LongPtr = ctypes.c_int64 if is_64bit else ctypes.c_long

    user32.GetWindowLongPtrW.restype = LongPtr
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = LongPtr
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LongPtr]
    user32.CallWindowProcW.restype = LongPtr
    user32.CallWindowProcW.argtypes = [LongPtr, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragFinish.argtypes = [wintypes.HANDLE]

    hwnd = wintypes.HWND(widget.winfo_id())
    old_wndproc = user32.GetWindowLongPtrW(hwnd, GWL_WNDPROC)

    WNDPROC = ctypes.WINFUNCTYPE(LongPtr, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    def _wnd_proc(hWnd, msg, wParam, lParam):
        if msg == WM_DROPFILES:
            h_drop = wParam
            try:
                count = shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0)
                paths = []
                for i in range(count):
                    length = shell32.DragQueryFileW(h_drop, i, None, 0)
                    buf = ctypes.create_unicode_buffer(length + 1)
                    shell32.DragQueryFileW(h_drop, i, buf, length + 1)
                    paths.append(buf.value)
                # 通过 after 切回 Tk 主线程执行
                widget.after(0, lambda p=paths: on_files_dropped(p))
            finally:
                shell32.DragFinish(h_drop)
            return 0
        if msg == WM_NCDESTROY:
            user32.SetWindowLongPtrW(hWnd, GWL_WNDPROC, old_wndproc)
        return user32.CallWindowProcW(old_wndproc, hWnd, msg, wParam, lParam)

    callback = WNDPROC(_wnd_proc)
    user32.SetWindowLongPtrW(hwnd, GWL_WNDPROC, ctypes.cast(callback, ctypes.c_void_p).value)
    shell32.DragAcceptFiles(hwnd, True)

    def cleanup():
        try:
            user32.SetWindowLongPtrW(hwnd, GWL_WNDPROC, old_wndproc)
        except Exception:
            pass
        _ = callback  # 保持引用

    widget._drop_callback_ref = callback  # type: ignore[attr-defined]
    return cleanup


# ─────────────────────────────────────────────────────────────────────────────
# 图形界面
# ─────────────────────────────────────────────────────────────────────────────

def launch_gui() -> None:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title(APP_TITLE)
            self.geometry("640x500")
            self.minsize(560, 420)

            style = ttk.Style(self)
            if "vista" in style.theme_names():
                style.theme_use("vista")
            elif "clam" in style.theme_names():
                style.theme_use("clam")

            self.source_path: Optional[Path] = None
            self.total_bytes: int = 0
            self.sizes_bytes: list[int] = []
            self.edited: bool = False
            self._syncing: bool = False
            self._worker_running: bool = False

            self.chunk_count_var = tk.IntVar(value=3)
            self.unit_var = tk.StringVar(value=UNIT_LABELS["AUTO"])
            self.name_var = tk.StringVar(value="")
            self.suffix_var = tk.StringVar(value=DEFAULT_SUFFIX)
            self.summary_var = tk.StringVar(value="请先选择要分块的文件")
            self.preview_var = tk.StringVar(value="还原后的文件名预览：—")
            self.status_var = tk.StringVar(value="就绪")
            self.progress_var = tk.DoubleVar(value=0.0)

            self.row_entries: list[tk.Entry] = []
            self.row_scales: list[ttk.Scale] = []
            self.row_byte_labels: list[ttk.Label] = []

            self._build_ui()

            self.name_var.trace_add("write", lambda *_: self._update_preview())
            self.suffix_var.trace_add("write", lambda *_: self._update_preview())
            self.unit_var.trace_add("write", lambda *_: self._on_unit_changed())

            self._drop_cleanup = enable_windows_file_drop(self, self._on_files_dropped)
            self.protocol("WM_DELETE_WINDOW", self._on_close)

        # ── UI 构建 ───────────────────────────────────────────────
        def _build_ui(self):
            pad = {"padx": 8, "pady": 3}

            # 1. 文件选择区
            file_box = ttk.LabelFrame(self, text="1. 选择要分块的文件")
            file_box.pack(fill="x", **pad)

            top_row = ttk.Frame(file_box)
            top_row.pack(fill="x", padx=8, pady=(4, 2))
            ttk.Button(top_row, text="选择文件…", command=self._choose_file).pack(side="left")
            ttk.Label(
                top_row,
                text="  也可以直接把文件拖进窗口任意位置",
                foreground="#666666",
            ).pack(side="left", padx=6)

            self.file_info_label = ttk.Label(file_box, text="尚未选择文件", font=("", 9, "bold"), wraplength=580, justify="left")
            self.file_info_label.pack(anchor="w", padx=8, pady=(0, 6))

            # 2. 块数与分块大小区
            size_box = ttk.LabelFrame(self, text="2. 块数与各分块大小（内部按整数字节计算）")
            size_box.pack(fill="both", expand=True, **pad)

            ctrl_row = ttk.Frame(size_box)
            ctrl_row.pack(fill="x", padx=8, pady=(4, 2))

            ttk.Label(ctrl_row, text="块数").pack(side="left")
            self.count_spin = ttk.Spinbox(ctrl_row, from_=1, to=999, width=3, textvariable=self.chunk_count_var, command=self._apply_chunk_count)
            self.count_spin.pack(side="left", padx=(2, 6))
            self.count_spin.bind("<Return>", lambda _e: self._apply_chunk_count())
            ttk.Button(ctrl_row, text="确定", command=self._apply_chunk_count).pack(side="left", padx=(0, 8))

            ttk.Label(ctrl_row, text="单位").pack(side="left")
            unit_cb = ttk.Combobox(ctrl_row, textvariable=self.unit_var, values=list(UNIT_LABELS.values()), state="readonly", width=13)
            unit_cb.pack(side="left", padx=(2, 6))

            ttk.Button(ctrl_row, text="恢复平均分配", command=lambda: self._reset_average(keep_count=True)).pack(side="right")

            # 表头
            header = ttk.Frame(size_box)
            header.pack(fill="x", padx=8)
            ttk.Label(header, text="分块", width=6).pack(side="left")
            ttk.Label(header, text="拖动滑块调整", width=16, anchor="center").pack(side="left", padx=4)
            ttk.Label(header, text="输入数值", width=12, anchor="center").pack(side="left", padx=2)
            ttk.Label(header, text="精确字节数").pack(side="left", padx=4)

            # 可滚动分块行容器
            list_container = ttk.Frame(size_box)
            list_container.pack(fill="both", expand=True, padx=10, pady=4)

            self.canvas = tk.Canvas(list_container, highlightthickness=0, height=120)
            scrollbar = ttk.Scrollbar(list_container, orient="vertical", command=self.canvas.yview)
            self.rows_frame = ttk.Frame(self.canvas)

            self.rows_frame.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
            self._canvas_window = self.canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
            self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._canvas_window, width=e.width))
            self.canvas.configure(yscrollcommand=scrollbar.set)

            self.canvas.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")

            self.canvas.bind("<Enter>", lambda _e: self.canvas.bind_all("<MouseWheel>", self._on_mousewheel))
            self.canvas.bind("<Leave>", lambda _e: self.canvas.unbind_all("<MouseWheel>"))

            self.summary_label = ttk.Label(size_box, textvariable=self.summary_var, font=("", 9, "bold"), wraplength=580, justify="left")
            self.summary_label.pack(anchor="w", padx=8, pady=(2, 4))

            # 3. 命名与输出区
            out_box = ttk.LabelFrame(self, text="3. 分块命名与输出")
            out_box.pack(fill="x", **pad)

            name_row = ttk.Frame(out_box)
            name_row.pack(fill="x", padx=8, pady=(4, 2))
            ttk.Label(name_row, text=f"名称(≤{MAX_NAME_LEN}字)：").pack(side="left")
            self.name_entry = ttk.Entry(name_row, textvariable=self.name_var, width=28)
            self.name_entry.pack(side="left", padx=(4, 12))
            ttk.Label(name_row, text="后缀：").pack(side="left")
            ttk.Entry(name_row, textvariable=self.suffix_var, width=10).pack(side="left", padx=(4, 0))

            self.preview_label = ttk.Label(out_box, textvariable=self.preview_var, foreground="#444444", font=("", 8), wraplength=580, justify="left")
            self.preview_label.pack(anchor="w", padx=8, pady=(0, 2))

            action_row = ttk.Frame(out_box)
            action_row.pack(fill="x", padx=8, pady=(2, 6))
            self.output_btn = ttk.Button(action_row, text="输出分块…", command=self._start_output_flow)
            self.output_btn.pack(side="left")

            self.progress_bar = ttk.Progressbar(action_row, variable=self.progress_var, maximum=100.0)
            self.progress_bar.pack(side="left", padx=10, fill="x", expand=True)
            ttk.Label(action_row, textvariable=self.status_var, font=("", 8), width=10, anchor="e").pack(side="left")

        def _on_mousewheel(self, event):
            self.canvas.yview_scroll(int(-event.delta / 120), "units")

        # ── 文件载入 ──────────────────────────────────────────────
        def _choose_file(self):
            path = filedialog.askopenfilename(title="选择要分块的文件")
            if path:
                self.load_file(Path(path))

        def _on_files_dropped(self, paths: list[str]):
            if not paths:
                return
            p = Path(paths[0])
            if p.is_dir():
                messagebox.showwarning(APP_TITLE, "拖入的是文件夹，请拖入一个具体文件。")
                return
            self.load_file(p)

        def load_file(self, path: Path):
            if not path.is_file():
                messagebox.showerror(APP_TITLE, f"文件不存在：\n{path}")
                return
            try:
                size = path.stat().st_size
            except OSError as exc:
                messagebox.showerror(APP_TITLE, f"无法读取文件大小：{exc}")
                return

            self.source_path = path.resolve()
            self.total_bytes = size
            # 默认名去掉完整原扩展名（demo.tar.gz → demo，a.7z.001 → a），超过 10 字时如实提示
            default_name = default_chunk_name(path)
            self.name_var.set(default_name)
            self.suffix_var.set(self.suffix_var.get() or DEFAULT_SUFFIX)

            self.file_info_label.configure(
                text=f"{self.source_path}\n总大小：{format_bytes_human(size)}（{size:,} 字节）"
            )
            try:
                count = int(self.chunk_count_var.get())
            except Exception:
                count = 3
            if count < 1:
                count = 3
            self.chunk_count_var.set(count)
            self._reset_average(keep_count=True)

            # 如果默认名超过长度上限，按需求明确弹窗提示
            ok, msg = validate_name(default_name)
            if not ok and len(default_name) > MAX_NAME_LEN:
                self.name_entry.focus_set()
                self.name_entry.selection_range(0, "end")
                messagebox.showwarning(APP_TITLE, msg)

            self._update_preview()

        def _apply_chunk_count(self):
            if self.total_bytes == 0 and self.source_path is None:
                messagebox.showinfo(APP_TITLE, "请先选择要分块的文件，再设置块数。")
                return
            try:
                count = int(self.chunk_count_var.get())
            except Exception:
                messagebox.showwarning(APP_TITLE, "块数请填写 1～999 之间的整数。")
                return
            if count < 1 or count > 999:
                messagebox.showwarning(APP_TITLE, "块数请在 1～999 之间。")
                return
            if self.edited:
                ans = messagebox.askyesno(
                    APP_TITLE,
                    f"您已经手动调整过分块大小。\n重新按 {count} 块平均分配会覆盖这些调整，确定继续吗？",
                )
                if not ans:
                    self._syncing = True
                    try:
                        self.chunk_count_var.set(len(self.sizes_bytes))
                    finally:
                        self._syncing = False
                    return
            self._reset_average(keep_count=True)

        def _reset_average(self, keep_count: bool = True):
            if self.source_path is None:
                return
            try:
                count = int(self.chunk_count_var.get())
            except Exception:
                messagebox.showwarning(APP_TITLE, "块数请填写 1～999 之间的整数。")
                return
            if count < 1 or count > 999:
                messagebox.showwarning(APP_TITLE, "块数请在 1～999 之间。")
                return
            self.sizes_bytes = average_sizes(self.total_bytes, count)
            self.edited = False
            self._rebuild_rows()
            self._refresh_summary()

        def _current_unit(self) -> str:
            label = self.unit_var.get()
            if label == UNIT_LABELS["AUTO"]:
                return auto_unit_for_size(self.total_bytes)
            for k, v in UNIT_LABELS.items():
                if k != "AUTO" and label == v:
                    return k
            return auto_unit_for_size(self.total_bytes)

        def _on_unit_changed(self):
            if self._syncing:
                return
            self._syncing = True
            try:
                for row in self.rows_frame.winfo_children():
                    row.destroy()
                self._build_row_widgets()
            finally:
                self._syncing = False
            self._refresh_summary()

        def _rebuild_rows(self):
            self._syncing = True
            try:
                for row in self.rows_frame.winfo_children():
                    row.destroy()
                self._build_row_widgets()
            finally:
                self._syncing = False

        def _build_row_widgets(self):
            self.row_entries = []
            self.row_scales = []
            self.row_byte_labels = []
            unit = self._current_unit()
            total = self.total_bytes

            for i, size_b in enumerate(self.sizes_bytes):
                row = ttk.Frame(self.rows_frame)
                row.pack(fill="x", pady=2)

                ttk.Label(row, text=f"分块{i + 1}", width=6).pack(side="left")

                scale = ttk.Scale(
                    row,
                    from_=0,
                    to=max(total, 1),
                    length=170,
                    command=lambda val, idx=i: self._on_scale_change(idx, val),
                )
                scale.set(size_b)
                scale.pack(side="left", padx=(2, 8), fill="x", expand=True)

                entry = tk.Entry(row, width=11, font=("", 9))
                entry.insert(0, display_str_from_bytes(size_b, unit))
                entry.bind("<KeyRelease>", lambda _e, idx=i: self._on_entry_change(idx))
                entry.bind("<FocusOut>", lambda _e, idx=i: self._on_entry_change(idx))
                entry.pack(side="left", padx=4)

                ttk.Label(row, text=unit, width=4).pack(side="left")
                lbl = ttk.Label(row, text=f"= {size_b:,} 字节", width=18, anchor="w", font=("", 8))
                lbl.pack(side="left", padx=(4, 2))

                self.row_scales.append(scale)
                self.row_entries.append(entry)
                self.row_byte_labels.append(lbl)

        def _on_scale_change(self, idx: int, val_str: str):
            if self._syncing or idx >= len(self.sizes_bytes):
                return
            unit = self._current_unit()
            raw_bytes = int(round(float(val_str)))
            val_bytes = snap_bytes_to_nice_step(raw_bytes, self.total_bytes, unit)
            self.sizes_bytes[idx] = val_bytes
            self.edited = True

            self._syncing = True
            try:
                entry = self.row_entries[idx]
                entry.delete(0, "end")
                entry.insert(0, display_str_from_bytes(val_bytes, unit))
                self.row_scales[idx].set(val_bytes)
            finally:
                self._syncing = False
            self.row_byte_labels[idx].configure(text=f"= {val_bytes:,} 字节")
            self._refresh_summary()

        def _on_entry_change(self, idx: int):
            if self._syncing or idx >= len(self.sizes_bytes):
                return
            unit = self._current_unit()
            cur_text = self.row_entries[idx].get()
            # 文本与当前值对应的显示文本一致（例如只是点进输入框又切走焦点，未改字）：
            # 不把 2 位小数舍入后的近似值写回精确字节数，也不误标为手动修改。
            if cur_text.strip() == display_str_from_bytes(self.sizes_bytes[idx], unit) and self.sizes_bytes[idx] > 0:
                return
            parsed = bytes_from_display_text(cur_text, unit)
            # 标记为手动编辑：即使输入暂时无效也绝不静默改成平均
            self.edited = True
            if parsed is None:
                self.row_byte_labels[idx].configure(text="（输入无效）")
                # 用一个哨兵值 -1 表示该块无效
                self.sizes_bytes[idx] = -1
            else:
                self.sizes_bytes[idx] = parsed
                self.row_byte_labels[idx].configure(text=f"= {parsed:,} 字节")
                self._syncing = True
                try:
                    self.row_scales[idx].set(parsed)
                finally:
                    self._syncing = False
            self._refresh_summary()

        def _refresh_summary(self):
            valid_sum = sum(s for s in self.sizes_bytes if s and s > 0)
            has_invalid = any(s is None or s <= 0 for s in self.sizes_bytes)
            if self.source_path is None:
                self.summary_var.set("请先选择要分块的文件")
                return
            unit = self._current_unit()
            sum_part = f"{format_bytes_human(valid_sum, unit)}（{valid_sum:,} 字节）"
            total_part = f"{format_bytes_human(self.total_bytes, unit)}（{self.total_bytes:,} 字节）"
            state_text = "手动调整中" if self.edited else "默认平均分配"
            if has_invalid:
                check_text = "  ⚠ 存在无效输入"
            elif valid_sum == self.total_bytes:
                check_text = "  ✔ 合计与原文件一致"
            elif valid_sum < self.total_bytes:
                check_text = "  ⚠ 合计小于原文件（点输出时会提示，不会自动改其他块）"
            else:
                check_text = "  ⚠ 合计大于原文件（点输出时会提示，不会自动改其他块）"
            self.summary_var.set(f"状态：{state_text}   |   当前合计：{sum_part}   /   原文件：{total_part}{check_text}")

        def _update_preview(self):
            name = self.name_var.get()
            suffix = self.suffix_var.get() or DEFAULT_SUFFIX
            ext = original_file_ext(self.source_path) if self.source_path else ".zip"
            self.preview_var.set(f"输出文件夹名预览：{name or '（未填写名称）'}    |    还原后文件名预览：{name}{ext}    |    分块样式：分块1-{name}{suffix}")

        # ── 输出流程 ──────────────────────────────────────────────
        def _start_output_flow(self):
            if self._worker_running:
                return
            if self.source_path is None or not self.source_path.is_file():
                messagebox.showwarning(APP_TITLE, "请先选择要分块的文件。")
                return

            name = self.name_var.get()
            ok_name, name_err = validate_name(name)
            if not ok_name:
                self.name_entry.focus_set()
                if len(name) > MAX_NAME_LEN:
                    self.name_entry.selection_range(0, "end")
                messagebox.showwarning(APP_TITLE, name_err)
                return

            norm_suffix, suf_err = normalize_suffix(self.suffix_var.get())
            if not norm_suffix:
                messagebox.showwarning(APP_TITLE, suf_err)
                return

            unit = self._current_unit()
            ok_size, size_err = validate_chunk_sizes(list(self.sizes_bytes), self.total_bytes, self.edited, unit_label_for_msg=unit)
            if not ok_size:
                messagebox.showwarning(APP_TITLE, size_err)
                return

            chosen_parent = filedialog.askdirectory(title=f"请选择输出位置（将在所选位置创建「{name}」文件夹）")
            if not chosen_parent:
                return
            parent = Path(chosen_parent)

            target_dir = parent / name
            cleanup_stale = True
            if target_dir.exists():
                if target_dir.is_file():
                    use_alt = messagebox.askyesno(
                        APP_TITLE,
                        f"输出位置已存在同名【文件】：\n{target_dir}\n\n"
                        f"程序不会删除您的这个文件。是否改为在旁边的「{name}(2)」文件夹输出？",
                    )
                    if not use_alt:
                        return
                    target_dir = find_non_conflicting_dir(parent, name)
                    cleanup_stale = False
                else:
                    choice = self._ask_folder_conflict(target_dir)
                    if choice == "cancel":
                        return
                    if choice == "new":
                        target_dir = find_non_conflicting_dir(parent, name)
                        cleanup_stale = False
                    elif choice == "overwrite":
                        cleanup_stale = True

            self._run_split_worker(target_dir, name, [int(s) for s in self.sizes_bytes], norm_suffix, cleanup_stale)

        def _ask_folder_conflict(self, target_dir: Path) -> str:
            win = tk.Toplevel(self)
            win.title("输出文件夹已存在")
            win.transient(self)
            win.grab_set()
            win.resizable(False, False)

            result = {"v": "cancel"}
            ttk.Label(
                win,
                text=f"所选位置已经存在同名文件夹：\n{target_dir}\n\n请选择处理方式：",
                wraplength=460,
                justify="left",
            ).pack(padx=20, pady=(18, 10))

            def choose(v: str):
                result["v"] = v
                win.destroy()

            ttk.Button(win, text="自动新建带序号文件夹（如 名称(2)）（推荐，最稳妥）", command=lambda: choose("new")).pack(fill="x", padx=20, pady=4)
            ttk.Button(win, text="在此文件夹内写入（覆盖同名文件，不删除无关文件）", command=lambda: choose("overwrite")).pack(fill="x", padx=20, pady=4)
            ttk.Button(win, text="取消", command=lambda: choose("cancel")).pack(fill="x", padx=20, pady=(4, 16))

            win.protocol("WM_DELETE_WINDOW", lambda: choose("cancel"))
            self.wait_window(win)
            return result["v"]

        def _run_split_worker(self, target_dir: Path, name: str, sizes: list[int], suffix: str, cleanup_stale: bool):
            self._worker_running = True
            self.output_btn.configure(state="disabled")
            self.progress_var.set(0)
            self.status_var.set("准备中…")
            msg_queue: queue.Queue = queue.Queue()

            def progress_cb(fraction: float, text: str):
                msg_queue.put(("progress", (fraction, text)))

            def worker():
                try:
                    out = perform_split(
                        self.source_path, target_dir, name, sizes, suffix,
                        cleanup_stale_chunks=cleanup_stale,
                        progress_cb=progress_cb,
                    )
                    msg_queue.put(("done", out))
                except Exception as exc:
                    msg_queue.put(("error", str(exc)))

            threading.Thread(target=worker, daemon=True).start()

            def poll():
                try:
                    while True:
                        kind, payload = msg_queue.get_nowait()
                        if kind == "progress":
                            frac, text = payload
                            self.progress_var.set(frac * 100)
                            self.status_var.set(text)
                        elif kind == "done":
                            self._worker_running = False
                            self.output_btn.configure(state="normal")
                            self.progress_var.set(100)
                            self.status_var.set("输出完成")
                            out_dir: Path = payload
                            open_now = messagebox.askyesno(
                                APP_TITLE,
                                f"分块完成！\n\n输出文件夹：{out_dir}\n"
                                f"共 {len(sizes)} 个分块，并已生成一键还原脚本（.py 和 .bat）。\n\n"
                                "是否现在打开这个输出文件夹查看？",
                            )
                            if open_now:
                                open_folder_in_os(out_dir)
                            return
                        elif kind == "error":
                            self._worker_running = False
                            self.output_btn.configure(state="normal")
                            self.status_var.set("输出失败")
                            messagebox.showerror(APP_TITLE, f"分块输出失败：\n{payload}")
                            return
                except queue.Empty:
                    pass
                self.after(100, poll)

            self.after(100, poll)

        def _on_close(self):
            if self._worker_running:
                if not messagebox.askyesno(APP_TITLE, "正在分块写入文件，确定要退出吗？（未完成的分块文件可能残留）"):
                    return
            if self._drop_cleanup:
                self._drop_cleanup()
            self.destroy()

    app = App()
    app.mainloop()


def open_folder_in_os(path: Path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:
        pass


def main() -> None:
    launch_gui()


if __name__ == "__main__":
    main()
