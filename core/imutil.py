"""Unicode 安全的图像读写（Windows 中文路径下 cv2.imread/imwrite 会失败）。"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imread(path, flags=cv2.IMREAD_COLOR):
    p = str(path)
    try:
        buf = np.fromfile(p, dtype=np.uint8)
        if buf.size:
            img = cv2.imdecode(buf, flags)
            if img is not None:
                return img
    except (OSError, ValueError):
        pass
    try:
        from PIL import Image
        with Image.open(p) as im:
            arr = np.array(im.convert("RGB"))
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    except Exception:
        return None


def imwrite(path, img, ext=".png"):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        return False
    try:
        buf.tofile(str(p))
        return True
    except OSError:
        return False


def image_size(path):
    try:
        from PIL import Image
        with Image.open(str(path)) as im:
            return im.size
    except Exception:
        img = imread(path)
        return (img.shape[1], img.shape[0]) if img is not None else (0, 0)
