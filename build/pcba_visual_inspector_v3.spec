# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包：dist/PCBA_Visual_Inspector_v3/

v3：在 v2（三视图同步缩放/旋转 + ROI 对齐与框编辑）基础上，集成 7 项缺陷修复
与功能增强（交叉核对差集修正、安装孔自动寻心 + 4 点留一验证、配准 REJECT 硬拦截、
缺陷模拟真实像素比例、亚像素位置检测、细角度旋转检测 + 对称元件修复、漏件焊盘
容忍度放宽 + 双光源切换）。

v3b11：新增 v0.5.1 复核修复（置信度证据回退 / 保护带离群闸门 / 推荐档案
口径）、29 列审计报表，以及 main.py --acceptance 一键产线放行验收。验收脚本
与已配准待检图作为只读出厂资源放入 _internal/tools、_internal/tmp；报告一律
写入 exe 同目录 reports/，不污染 _internal。

出厂只读资源（config/、projects/、tools/、tmp/_aligned_probe.npy）放在 _internal/；
用户可写数据（projects/、reports/、database/、calibration/）在 exe 同目录，
首次启动由 core.paths.seed_example_projects() 复制示例工程。

构建：python -m PyInstaller build/pcba_visual_inspector_v3.spec --noconfirm
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

ROOT = Path(SPECPATH).resolve().parent
block_cipher = None

hidden = (
    collect_submodules("core")
    + collect_submodules("vision")
    + collect_submodules("gui")
    + [
        "xlrd", "openpyxl", "PIL.Image",
        "reportlab", "reportlab.pdfbase", "reportlab.pdfbase.cidfonts",
        "cv2", "numpy", "sqlite3", "csv", "hashlib", "runpy", "argparse",
        "tempfile",
    ]
)

datas = [
    (str(ROOT / "config"), "config"),
    (str(ROOT / "projects"), "projects"),
    (str(ROOT / "tools" / "replay_pad_reference.py"), "tools"),
    (str(ROOT / "tmp" / "_aligned_probe.npy"), "tmp"),
] + collect_data_files("reportlab", includes=["fonts/**", "*.pdf"])

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["scipy", "pandas", "matplotlib", "tkinter", "jupyter"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PCBA_Visual_Inspector",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # Windows GUI 程序；--selftest 结果写 selftest.log
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PCBA_Visual_Inspector_v3",
)
