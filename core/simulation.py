"""POC 缺陷样本模拟：用于验证漏件 / 偏移 / 旋转 / 错件算法，不改动原始标准图。

长文本 POC 验收要求「人工制作漏件与已知偏移样本验证检出率」；本模块提供
可复现的合成样本生成，正式验收仍应以实物改制板为准。
"""
from __future__ import annotations

import cv2
import numpy as np

from .roi_generator import roi_rect


def _background(img, rect):
    """取 ROI 外圈像素中位数，作为「该位置无元件」时的替代背景。"""
    x1, y1, x2, y2 = rect
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    k = max(2, min(10, (x2 - x1) // 4, (y2 - y1) // 4))
    ring = np.concatenate([
        img[max(0, y1 - k):y1, x1:x2].reshape(-1, 3),
        img[y2:min(h, y2 + k), x1:x2].reshape(-1, 3),
        img[y1:y2, max(0, x1 - k):x1].reshape(-1, 3),
        img[y1:y2, x2:min(w, x2 + k)].reshape(-1, 3),
    ]) if min(x2 - x1, y2 - y1) > 4 else img[y1:y2, x1:x2].reshape(-1, 3)
    if ring.size == 0:
        return np.array([0, 0, 0], dtype=np.uint8)
    return np.median(ring, axis=0).astype(np.uint8)


def _fill(img, rect, color):
    x1, y1, x2, y2 = rect
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    img[y1:y2, x1:x2] = color


def apply_missing(img, comp):
    """删除该位号的元件：ROI 用邻域背景填充。"""
    out = img.copy()
    r = roi_rect(comp)
    if not r:
        return out
    _fill(out, r, _background(img, r))
    return out


def apply_offset(img, comp, dx_mm=0.15, dy_mm=0.0, px_per_mm=(16.69, 16.69)):
    """把 ROI 内的元件平移指定 mm，原位置填背景。"""
    out = img.copy()
    r = roi_rect(comp)
    if not r:
        return out
    x1, y1, x2, y2 = r
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    patch = img[y1:y2, x1:x2].copy()
    bg = _background(img, r)
    _fill(out, r, bg)
    dx, dy = int(round(dx_mm * px_per_mm[0])), int(round(dy_mm * px_per_mm[1]))
    nx1, ny1 = x1 + dx, y1 + dy
    nx2, ny2 = min(w, nx1 + (x2 - x1)), min(h, ny1 + (y2 - y1))
    if nx1 >= w or ny1 >= h or nx2 <= 0 or ny2 <= 0 or nx2 <= nx1 or ny2 <= ny1:
        return out
    sx1, sy1 = max(0, -nx1), max(0, -ny1)
    pw, ph = nx2 - nx1, ny2 - ny1
    out[max(0, ny1):ny2, max(0, nx1):nx2] = patch[sy1:sy1 + ph, sx1:sx1 + pw]
    return out


def apply_rotation(img, comp, deg=90):
    """把 ROI 内元件旋转 90/180/270 度（外形不变的 180° 用于对称性测试）。"""
    out = img.copy()
    r = roi_rect(comp)
    if not r:
        return out
    x1, y1, x2, y2 = r
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    patch = img[y1:y2, x1:x2].copy()
    _fill(out, r, _background(img, r))
    k = int(round(deg / 90.0)) % 4
    rot = np.rot90(patch, k).copy()
    if rot.shape[0] == patch.shape[0] and rot.shape[1] == patch.shape[1]:
        out[y1:y2, x1:x2] = rot
    else:
        rs = cv2.resize(rot, (patch.shape[1], patch.shape[0]),
                        interpolation=cv2.INTER_LINEAR)
        out[y1:y2, x1:x2] = rs
    return out


def apply_wrong_part(img, comp, donor_comp):
    """用另一个位号的外观替换，模拟错件。"""
    out = img.copy()
    r, d = roi_rect(comp), roi_rect(donor_comp)
    if not r or not d:
        return out
    h, w = img.shape[:2]
    dx1, dy1, dx2, dy2 = (max(0, d[0]), max(0, d[1]), min(w, d[2]), min(h, d[3]))
    donor = img[dy1:dy2, dx1:dx2].copy()
    x1, y1, x2, y2 = (max(0, r[0]), max(0, r[1]), min(w, r[2]), min(h, r[3]))
    _fill(out, r, _background(img, r))
    if donor.size:
        donor = cv2.resize(donor, (x2 - x1, y2 - y1), interpolation=cv2.INTER_LINEAR)
        out[y1:y2, x1:x2] = donor
    return out
