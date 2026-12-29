# -*- coding: utf-8 -*-
"""一键修复并自检：04 清理误删输入、43 取消仍写新文件、46 复合后缀重复拼接。

放在项目根目录运行：python -B 一键修复.py
旧代码幂等补齐修复后自检；已修代码跳过修改直接自检。只用相对脚本目录，不写死路径。
"""
import ast
import importlib.util
import io
import json
import sys
import tempfile
import types
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
APP_FILE = ROOT / "文件分块器.py"

PERFORM_SPLIT_BLOCK = r'''def perform_split(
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
'''


def _one(text, old, new, label):
    if text.count(old) != 1:
        raise RuntimeError(f"{label} 锚点数量异常：{text.count(old)}")
    return text.replace(old, new, 1)


def apply_fixes():
    src = APP_FILE.read_text(encoding="utf-8")
    changed = []

    if "import contextlib\n" not in src:
        src = _one(
            src,
            "import hashlib\nimport json\nimport math\nimport os\nimport queue\nimport re\n"
            "import shutil\nimport subprocess\nimport sys\nimport threading\n",
            "import contextlib\nimport hashlib\nimport json\nimport math\nimport os\nimport queue\nimport re\n"
            "import shutil\nimport subprocess\nimport sys\nimport tempfile\nimport threading\n",
            "导入 contextlib/tempfile",
        )
        changed.append("导入")

    if "def default_chunk_name(" not in src:
        anchor = "    return path.suffix\n\n\ndef validate_chunk_sizes"
        helper = (
            "    return path.suffix\n\n\n"
            "def default_chunk_name(path: Path) -> str:\n"
            '    """界面默认名称：去掉完整原扩展名（含 .tar.gz / .7z.001），避免还原时拼两遍。"""\n'
            "    ext = original_file_ext(path)\n"
            "    name = path.name\n"
            "    if ext and name.lower().endswith(ext.lower()):\n"
            "        return name[:-len(ext)]\n"
            "    return path.stem\n\n\n"
            "def _snapshot_for_overwrite(src: Path):\n"
            '    """仅在输出块会覆盖源文件本身时使用：先复制到独立临时目录再读，退出自动清理。"""\n'
            "    @contextlib.contextmanager\n"
            "    def _ctx():\n"
            '        with tempfile.TemporaryDirectory(prefix="chunker_src_") as td:\n'
            '            snap = Path(td) / "source_snapshot.bin"\n'
            "            shutil.copyfile(src, snap)\n"
            "            yield snap\n"
            "    return _ctx()\n\n\n"
            "def validate_chunk_sizes"
        )
        src = _one(src, anchor, helper, "默认名/快照辅助函数")
        changed.append("默认名与源快照辅助函数")

    if "read_src_ctx" not in src:
        tree = ast.parse(src)
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "perform_split"]
        if len(nodes) != 1:
            raise RuntimeError("perform_split 定位失败")
        n = nodes[0]
        lines = src.splitlines(keepends=True)
        src = ("".join(lines[:n.lineno - 1]) + PERFORM_SPLIT_BLOCK.rstrip("\n")
               + "\n\n\n" + "".join(lines[n.end_lineno:]))
        changed.append("perform_split 源文件保护")

    old_tail = '''    if ans is True:
        return target
    if ans is False:
        return _next_renamed_target(target.parent, base_name, ext)
    if ans is None and sys.stdin is not None and sys.stdin.isatty():
        print(msg)
        choice = input("请输入 O(覆盖) / R(自动改名) / C(取消)，直接回车默认自动改名：").strip().upper()
        if choice in ("O", "Y", "YES"):
            return target
        if choice in ("C", "N", "NO"):
            return None
        return _next_renamed_target(target.parent, base_name, ext)
    # 既无图形界面又不是交互终端：绝不静默覆盖，自动改名保护旧文件
    return _next_renamed_target(target.parent, base_name, ext)


def _next_renamed_target(parent: Path, base_name: str, ext: str) -> Path:
    idx = 2
    while True:
        cand = parent / f"{base_name}_还原{idx}{ext}"
        if not cand.exists():
            return cand
        idx += 1
'''
    new_tail = '''    if ans is True:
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
    m = re.search(r"\\.(7z|zip|rar|tar)\\.\\d{3}$", lower)
    if m:
        return filename[m.start():]
    return Path(filename).suffix
'''
    if new_tail not in src:
        src = _one(src, old_tail, new_tail, "冲突弹窗取消与扩展名辅助函数")
        changed.append("还原冲突取消逻辑")

    old_target = '''    # 3) 目标同名文件处理
    base_name = manifest.get("base_name") or Path(target_filename).stem
    ext = "".join(Path(target_filename).suffixes) or ""
    target_path = _confirm_existing_target(base_dir / target_filename, base_name, ext, args)
    if target_path is None:
        _info("已取消还原，未改动任何文件。", args)
        return 0
'''
    new_target = '''    # 3) 目标同名文件处理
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
'''
    if new_target not in src:
        src = _one(src, old_target, new_target, "还原目标命名与取消返回")
        changed.append("冲突改名扩展名与取消返回码")

    if "default_name = default_chunk_name(path)" not in src:
        src = _one(
            src,
            "            # 原名超过 10 字时如实填入原名并弹窗提示，让用户在输入框里改，不悄悄截断\n"
            "            self.name_var.set(path.stem)\n",
            "            # 默认名去掉完整原扩展名（demo.tar.gz → demo，a.7z.001 → a），超过 10 字时如实提示\n"
            "            default_name = default_chunk_name(path)\n"
            "            self.name_var.set(default_name)\n",
            "load_file 默认名",
        )
        src = _one(
            src,
            "            # 如果原文件名超过 10 个字，按需求明确弹窗提示\n"
            "            ok, msg = validate_name(path.stem)\n"
            "            if not ok and len(path.stem) > MAX_NAME_LEN:\n",
            "            # 如果默认名超过长度上限，按需求明确弹窗提示\n"
            "            ok, msg = validate_name(default_name)\n"
            "            if not ok and len(default_name) > MAX_NAME_LEN:\n",
            "load_file 默认名校验",
        )
        changed.append("界面默认名")

    tree = ast.parse(src)
    # 同时静态取出模板字符串并检查其自身语法（不执行 GUI 代码）
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "RESTORE_PY_TEMPLATE" for t in node.targets):
            tmpl = ast.literal_eval(node.value)
            ast.parse(tmpl.replace("@@EMBEDDED_MANIFEST_JSON@@", "{}"))
    if changed:
        APP_FILE.write_text(src, encoding="utf-8")
        print("[一键修复] 已应用：" + "、".join(changed))
    else:
        print("[一键修复] 三处修复均已存在，跳过修改")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Args:
    overwrite = False
    rename = False
    yes = False
    quiet = True


def run_checks():
    m = _load(APP_FILE, "_fc_check")
    assert m.default_chunk_name(Path("demo.tar.gz")) == "demo"
    assert m.default_chunk_name(Path("a.7z.001")) == "a"
    assert m.default_chunk_name(Path("demo.zip")) == "demo"

    with tempfile.TemporaryDirectory(prefix="fc_fix_check_") as td:
        root = Path(td)

        # ── 04：源文件是旧分块3，分成两份覆盖原目录；源文件不删且切分成功 ──
        xdir = root / "x"
        xdir.mkdir()
        src = xdir / "分块3-x.block"
        src.write_bytes(b"abcd")
        # 预放一个真正无关的旧块，确认非源旧块仍会被正常清理
        stale_other = xdir / "分块9-other.block"
        stale_other.write_bytes(b"zz")
        out = m.perform_split(src, xdir, "x", [2, 2])
        assert out == xdir.resolve()
        assert src.exists() and src.read_bytes() == b"abcd", "源文件被误删或内容改变"
        assert (xdir / "分块1-x.block").read_bytes() == b"ab"
        assert (xdir / "分块2-x.block").read_bytes() == b"cd"
        assert stale_other.exists()  # 名称不是 x，不属于本次清理范围
        # 若输出块本身与源文件同名（分块1），快照保证读到完整原内容
        src1 = xdir / "分块1-y.block"
        src1.write_bytes(b"abcdef")
        m.perform_split(src1, xdir, "y", [3, 3])
        assert (xdir / "分块1-y.block").read_bytes() == b"abc"
        assert (xdir / "分块2-y.block").read_bytes() == b"def"

        # ── 43 & 46：运行生成脚本的完整还原函数 ──
        def make_restore_case(filename: str, payload: bytes, folder: str):
            sdir = root / folder
            src_file = sdir / ("src_" + filename)
            src_file.parent.mkdir(parents=True, exist_ok=True)
            src_file.write_bytes(payload)
            m.perform_split(src_file, sdir, Path(filename).name[:-len(m.original_file_ext(src_file))], [len(payload) // 2, len(payload) - len(payload) // 2])
            # 注意：若源放在 sdir 内且名不是分块样式，不影响清单；把生成脚本单独复制到干净目录跑还原
            clean = root / (folder + "_clean")
            clean.mkdir()
            import shutil as _sh
            for item in m.json.loads((sdir / m.MANIFEST_NAME).read_text(encoding="utf-8"))["chunks"]:
                _sh.copy2(sdir / item["filename"], clean / item["filename"])
            for extra in (m.MANIFEST_NAME, m.RESTORE_PY_NAME):
                _sh.copy2(sdir / extra, clean / extra)
            gen = _load(clean / m.RESTORE_PY_NAME, "_gen_" + folder)
            return clean, gen

        cdir, gen = make_restore_case("a.zip", b"0123456789", "case43")
        target = cdir / "a.zip"
        old_stdin = sys.stdin
        try:
            sys.stdin = io.StringIO("")  # 非交互流（isatty=False）
            # 是 -> 覆盖
            target.write_bytes(b"OLD")
            gen._show_dialog = lambda *a, **k: True
            assert gen.restore(cdir, _Args) == 0 and target.read_bytes() == b"0123456789"
            # 否 -> 自动改名
            target.write_bytes(b"OLD")
            renamed = cdir / "a_还原2.zip"
            if renamed.exists():
                renamed.unlink()
            gen._show_dialog = lambda *a, **k: False
            assert gen.restore(cdir, _Args) == 0
            assert target.read_bytes() == b"OLD" and renamed.read_bytes() == b"0123456789"
            # 取消（_show_dialog 返回 None）-> 不生成新文件、旧文件不变、返回码非 0
            renamed.unlink()
            gen._show_dialog = lambda *a, **k: None
            rc_cancel = gen.restore(cdir, _Args)
            assert rc_cancel != 0 and target.read_bytes() == b"OLD" and not renamed.exists()

            # 直接走未修改的 _show_dialog，模拟 messagebox.askyesnocancel 点“取消”返回 None
            gen2 = _load(cdir / m.RESTORE_PY_NAME, "_gen_real_dialog")
            class _FakeRoot:
                def withdraw(self): pass
                def attributes(self, *a): pass
                def destroy(self): pass
            fake_tk = types.ModuleType("tkinter")
            fake_mb = types.ModuleType("tkinter.messagebox")
            fake_mb.askyesnocancel = lambda **kw: None
            fake_tk.Tk = lambda: _FakeRoot()
            fake_tk.messagebox = fake_mb
            old_tk = sys.modules.get("tkinter")
            old_mb = sys.modules.get("tkinter.messagebox")
            sys.modules["tkinter"] = fake_tk
            sys.modules["tkinter.messagebox"] = fake_mb
            try:
                rc_real_cancel = gen2.restore(cdir, _Args)
            finally:
                if old_tk is not None:
                    sys.modules["tkinter"] = old_tk
                else:
                    sys.modules.pop("tkinter", None)
                if old_mb is not None:
                    sys.modules["tkinter.messagebox"] = old_mb
                else:
                    sys.modules.pop("tkinter.messagebox", None)
            assert rc_real_cancel != 0 and not renamed.exists() and target.read_bytes() == b"OLD"
        finally:
            sys.stdin = old_stdin

        # 46 默认名生成的目标名不重复拼接
        for fname, expect_target, expect_name in [
            ("demo.tar.gz", "demo.tar.gz", "demo"),
            ("a.7z.001", "a.7z.001", "a"),
            ("demo.zip", "demo.zip", "demo"),
        ]:
            p = root / fname
            p.write_bytes(b"1234")
            sdir = root / ("sp_" + expect_name)
            name = m.default_chunk_name(p)
            assert name == expect_name
            m.perform_split(p, sdir, name, [2, 2])
            manifest = json.loads((sdir / m.MANIFEST_NAME).read_text(encoding="utf-8"))
            assert manifest["target_filename"] == expect_target
            # 直接传 path.stem 的旧式默认名调用也不重复拼接
            sdir_legacy = root / ("sp_stem_" + expect_name)
            m.perform_split(p, sdir_legacy, p.stem, [2, 2])
            manifest_legacy = json.loads((sdir_legacy / m.MANIFEST_NAME).read_text(encoding="utf-8"))
            assert manifest_legacy["target_filename"] == expect_target
            assert manifest_legacy["base_name"] == expect_name

        # 46 v1.2.zip 冲突改名为 v1.2_还原2.zip（含无 base_name/original_ext 的兜底路径）
        vdir, vgen = make_restore_case("v1.2.zip", b"abcdefghij", "case46v")
        vtarget = vdir / "v1.2.zip"
        vtarget.write_bytes(b"KEEP_OLD")
        vgen._show_dialog = lambda *a, **k: False
        assert vgen.restore(vdir, _Args) == 0
        assert (vdir / "v1.2_还原2.zip").read_bytes() == b"abcdefghij"
        assert vtarget.read_bytes() == b"KEEP_OLD"

        # 无 base_name / original_ext 时也从文件名正确推导出 v1.2 与 .zip
        mp = vdir / m.MANIFEST_NAME
        data = json.loads(mp.read_text(encoding="utf-8"))
        data.pop("base_name", None)
        data.pop("original_ext", None)
        mp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        assert vgen.restore(vdir, _Args) == 0
        assert (vdir / "v1.2_还原3.zip").read_bytes() == b"abcdefghij"

    print("[自检通过] 04 源块保护、43 取消不写文件且返回非0、46 复合后缀与数字点号命名全部通过")


if __name__ == "__main__":
    apply_fixes()
    run_checks()
