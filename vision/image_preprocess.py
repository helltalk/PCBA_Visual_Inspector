"""图像预处理：灰度、局部对比增强、安全裁剪。

面向 VMS 3020H 背光投影图：元件/引脚遮挡光线呈暗轮廓，PCB 基材透光较亮；
表面光图则以本体反射为主。两套通道不使用同一套二值化假设。
"""
from __future__ import annotations

import cv2
import numpy as np


def to_gray(im):
    if im is None:
        return None
    if im.ndim == 3:
        return cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    return im


def clahe(im, clip=2.0, grid=(8, 8)):
    g = to_gray(im)
    if g is None:
        return None
    return cv2.createCLAHE(clipLimit=clip, tileGridSize=grid).apply(g)


def safe_crop(im, rect, border=0, border_value=0):
    """按 (x1,y1,x2,y2) 裁剪；越界部分用常量/复制边界补齐，保证返回尺寸稳定。"""
    if im is None:
        return None
    x1, y1, x2, y2 = (int(round(v)) for v in rect)
    if x2 <= x1 or y2 <= y1:
        return None
    h, w = im.shape[:2]
    crop = im[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
    if crop.size == 0:
        return None
    pad_l, pad_t = max(0, -x1), max(0, -y1)
    pad_r, pad_b = max(0, x2 - w), max(0, y2 - h)
    if border:
        pad_l += border; pad_r += border; pad_t += border; pad_b += border
    if any((pad_l, pad_r, pad_t, pad_b)):
        btype = cv2.BORDER_REPLICATE if border_value is None else cv2.BORDER_CONSTANT
        crop = cv2.copyMakeBorder(crop, pad_t, pad_b, pad_l, pad_r,
                                  btype, value=border_value)
    return crop


def local_background(gray):
    """以 ROI 外圈作为局部背景，返回 (背景中值, 绝对偏差中位数)。"""
    if gray is None or gray.size == 0:
        return 128.0, 10.0
    h, w = gray.shape[:2]
    k = max(1, int(min(h, w) * 0.15))
    ring = np.concatenate([
        gray[:k, :].ravel(), gray[-k:, :].ravel(),
        gray[:, :k].ravel(), gray[:, -k:].ravel(),
    ]) if h > 2 * k and w > 2 * k else gray.ravel()
    bg = float(np.median(ring))
    mad = float(np.median(np.abs(ring.astype(np.float32) - bg)))
    return bg, max(3.0, mad)


def downscale_for_display(im, max_side=1600):
    h, w = im.shape[:2]
    if max(h, w) <= max_side:
        return im
    s = max_side / max(h, w)
    return cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
