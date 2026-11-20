# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir 打包：dist/PCBA_Visual_Inspector_v2/

v2：三视图同步缩放/旋转 + ROI 对齐与框编辑。旧版 exe 若仍在运行会锁住
dist/PCBA_Visual_Inspector/，因此换用新输出目录，不覆盖用户正在使用的旧版。


出厂只读资源（config/、projects/）放在 _internal/；
用户可写数据（projects/、reports/、database/、calibration/）在 exe 同目录，
首次启动由 core.paths.seed_example_projects() 复制示例工程。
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
        "cv2", "numpy", "sqlite3", "csv", "hashlib",
    ]
)

datas = [
    (str(ROOT / "config"), "config"),
    (str(ROOT / "projects"), "projects"),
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
    name="PCBA_Visual_Inspector_v2",
)
