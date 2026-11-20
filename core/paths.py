"""统一路径解析：兼容源码运行与 PyInstaller onedir 冻结运行。

设计口径（与 pcba_iqc 完全独立）：
- RES_DIR  : 出厂只读资源（config/、示例工程），冻结时 = sys._MEIPASS
- USER_DIR : 用户可写数据（projects/、reports/、database/、calibration/），冻结时 = exe 同目录
- 首次启动若 USER_DIR/projects 为空，自动从 RES_DIR/projects 复制示例工程。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    RES_DIR = Path(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
    USER_DIR = Path(sys.executable).resolve().parent
else:
    RES_DIR = Path(__file__).resolve().parent.parent
    USER_DIR = RES_DIR


def _pick(*pairs):
    """优先用户目录，缺失时回退到出厂资源目录。"""
    for user, res in pairs:
        u = Path(user)
        if u.exists():
            return u
        r = Path(res)
        if r.exists():
            return r
    return Path(pairs[0][0])


CONFIG_DIR = _pick((USER_DIR / "config", RES_DIR / "config"))
PROJECTS_DIR = USER_DIR / "projects"
REPORTS_DIR = USER_DIR / "reports"
DATABASE_DIR = USER_DIR / "database"
DB_PATH = DATABASE_DIR / "pvi.db"
CALIB_DIR = USER_DIR / "calibration"
TMP_DIR = USER_DIR / "tmp"


def ensure_user_dirs():
    for d in (PROJECTS_DIR, REPORTS_DIR, DATABASE_DIR, CALIB_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
    seed_example_projects()


def seed_example_projects():
    """首次运行把出厂示例工程复制到用户数据目录（不覆盖已有文件）。"""
    src = RES_DIR / "projects"
    if not src.is_dir() or src.resolve() == PROJECTS_DIR.resolve():
        return []
    copied = []
    for item in src.iterdir():
        dst = PROJECTS_DIR / item.name
        if dst.exists():
            continue
        try:
            if item.is_dir():
                shutil.copytree(item, dst)
            else:
                shutil.copy2(item, dst)
            copied.append(item.name)
        except OSError:
            pass
    return copied


def config_path(name: str) -> Path:
    p = USER_DIR / "config" / name
    if p.exists():
        return p
    return RES_DIR / "config" / name


def project_dir(model: str) -> Path:
    return PROJECTS_DIR / model


def sha256_file(path) -> str:
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def portable_path(path) -> str:
    """用户数据内部一律存相对文件名/POSIX 相对路径，保证整个 data 目录可搬迁。"""
    try:
        return Path(path).resolve().relative_to(USER_DIR.resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).name


def absolute_path(rel_or_abs: str) -> Path:
    p = Path(str(rel_or_abs))
    if p.is_absolute() and p.exists():
        return p
    cand = USER_DIR / p
    if cand.exists():
        return cand
    cand2 = RES_DIR / p
    if cand2.exists():
        return cand2
    return cand
