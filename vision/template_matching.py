"""归一化互相关模板匹配封装。"""
from __future__ import annotations

import cv2
import numpy as np

from .image_preprocess import to_gray


def match(search, template, mask=None):
    """在 search 中找 template，返回 (best_ncc, (x,y))；失败返回 (0.0, None)。"""
    s = to_gray(search)
    t = to_gray(template)
    if s is None or t is None or s.size == 0 or t.size == 0:
        return 0.0, None
    if t.shape[0] > s.shape[0] or t.shape[1] > s.shape[1]:
        # 模板比搜索区还大：等比缩小模板后匹配
        f = min(s.shape[0] / t.shape[0], s.shape[1] / t.shape[1])
        t = cv2.resize(t, (max(1, int(t.shape[1] * f)),
                           max(1, int(t.shape[0] * f))),
                       interpolation=cv2.INTER_AREA)
    if t.shape[0] < 3 or t.shape[1] < 3:
        return 0.0, None
    # 纯色模板没有相关性可言
    if float(np.std(t)) < 1.0:
        return 0.0, None
    try:
        res = cv2.matchTemplate(s, t, cv2.TM_CCOEFF_NORMED, mask=mask)
        _, mx, _, loc = cv2.minMaxLoc(res)
        return float(mx), (int(loc[0]), int(loc[1]))
    except cv2.error:
        return 0.0, None


def _parabolic_1d(vals):
    """一维三点抛物线插值，返回相对中心点的亚像素偏移（范围约 (-1, 1)）。"""
    a, b, c = float(vals[0]), float(vals[1]), float(vals[2])
    denom = (a - 2.0 * b + c)
    if abs(denom) < 1e-12:
        return 0.0
    return 0.5 * (a - c) / denom


def peak_subpixel(res, loc):
    """在 correlation 图上对主峰做 3×3 邻域二维抛物线亚像素插值。

    返回 (dx, dy)：相对于整像素峰值的亚像素修正量（浮点，像素单位）。
    峰值位于边缘时无法取三点，回退 (0.0, 0.0)。
    """
    x, y = int(loc[0]), int(loc[1])
    H, W = res.shape[:2]
    if x <= 0 or y <= 0 or x >= W - 1 or y >= H - 1:
        return 0.0, 0.0
    vx = [res[y, x - 1], res[y, x], res[y, x + 1]]
    vy = [res[y - 1, x], res[y, x], res[y + 1, x]]
    return float(_parabolic_1d(vx)), float(_parabolic_1d(vy))


def match_subpixel(search, template, mask=None):
    """match 的亚像素版本：返回 (best_ncc, (x,y), (dx_sub, dy_sub))。

    (x,y) 为整像素峰值，(dx_sub, dy_sub) 为抛物线插值得到的亚像素修正；
    精修后的峰值位置为 (x + dx_sub, y + dy_sub)。失败返回 (0.0, None, (0.0, 0.0))。
    """
    s = to_gray(search)
    t = to_gray(template)
    if s is None or t is None or s.size == 0 or t.size == 0:
        return 0.0, None, (0.0, 0.0)
    if t.shape[0] > s.shape[0] or t.shape[1] > s.shape[1]:
        f = min(s.shape[0] / t.shape[0], s.shape[1] / t.shape[1])
        t = cv2.resize(t, (max(1, int(t.shape[1] * f)),
                           max(1, int(t.shape[0] * f))),
                       interpolation=cv2.INTER_AREA)
    if t.shape[0] < 3 or t.shape[1] < 3:
        return 0.0, None, (0.0, 0.0)
    if float(np.std(t)) < 1.0:
        return 0.0, None, (0.0, 0.0)
    try:
        res = cv2.matchTemplate(s, t, cv2.TM_CCOEFF_NORMED, mask=mask)
        _, mx, _, loc = cv2.minMaxLoc(res)
        dx, dy = peak_subpixel(res, loc)
        return float(mx), (int(loc[0]), int(loc[1])), (dx, dy)
    except cv2.error:
        return 0.0, None, (0.0, 0.0)


def core_of(patch, ratio=0.70, min_px=8):
    """取 ROI 中心块作为模板，避开四周绿板/相邻元件。"""
    if patch is None or patch.size == 0:
        return None
    h, w = patch.shape[:2]
    cw = max(min_px, int(w * ratio))
    ch = max(min_px, int(h * ratio))
    cw, ch = min(cw, w), min(ch, h)
    x, y = (w - cw) // 2, (h - ch) // 2
    return patch[y:y + ch, x:x + cw]


def core_offset(patch, ratio=0.70, min_px=8):
    """中心块相对 patch 左上角的偏移 (x,y)。"""
    if patch is None or patch.size == 0:
        return 0, 0
    h, w = patch.shape[:2]
    cw = min(w, max(min_px, int(w * ratio)))
    ch = min(h, max(min_px, int(h * ratio)))
    return (w - cw) // 2, (h - ch) // 2
