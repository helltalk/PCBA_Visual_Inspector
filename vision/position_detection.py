"""位置偏移检测：中心块模板在邻域窗口内做 NCC 平移搜索，输出 mm 偏移。

升级：cv2.matchTemplate 主峰周围 3×3 邻域做二维抛物线亚像素插值得到浮点像素偏移
dx_px/dy_px；并叠加「本体轮廓最小外接矩形中心」做交叉验证，使位移分辨力优于 0.02 mm
（取决于像素比例 Sx/Sy：本工程 S≈16.69 px/mm 时单像素约 0.060 mm，亚像素可达 0.006 mm）。
"""
from __future__ import annotations

import cv2
import math
import numpy as np

from .template_matching import (core_of, core_offset, match,
                                match_subpixel)
from .image_preprocess import to_gray


def _body_center(patch):
    """取 ROI 内本体（暗/亮，取面积更大者）轮廓的最小外接矩形中心，相对 patch 左上角。

    用于与模板匹配峰值互为交叉验证：两者估出的位移一致时取平均，抑制丝印/引脚纹理噪声。
    """
    g = to_gray(patch)
    if g is None or g.size == 0 or g.shape[0] < 6 or g.shape[1] < 6:
        return None
    best = None
    for thr in (cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU,
                cv2.THRESH_BINARY | cv2.THRESH_OTSU):
        t, bw = cv2.threshold(g, 0, 255, thr)
        bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        c = max(cnts, key=cv2.contourArea)
        if cv2.contourArea(c) < 4:
            continue
        cx, cy = cv2.minAreaRect(c)[0]
        if best is None or cv2.contourArea(c) > best[2]:
            best = (float(cx), float(cy), cv2.contourArea(c))
    return (best[0], best[1]) if best else None


def measure(golden_patch, current_search, nominal_topleft, mm_per_px=(1.0, 1.0),
            rules=None, light="backlight"):
    """nominal_topleft: Golden ROI 左上角在 current_search 中的名义位置 (x,y)。

    返回 dx/dy（mm）、综合距离、NCC 与置信度。NCC 过低时不给偏移数值结论。
    dx_px/dy_px 为亚像素浮点像素偏移，模板法与本体轮廓中心法一致时取平均。
    """
    rules = rules or {}
    off = rules.get("offset", {})
    core = core_of(golden_patch, float(off.get("template_core_ratio", 0.70)),
                   int(off.get("min_template_px", 8)))
    if core is None:
        return {"valid": False, "reason": "无法生成中心模板",
                "dx_px": 0.0, "dy_px": 0.0}
    ch, cw = core.shape[:2]
    cox, coy = core_offset(golden_patch, float(off.get("template_core_ratio", 0.70)),
                           int(off.get("min_template_px", 8)))
    exp_x = nominal_topleft[0] + cox
    exp_y = nominal_topleft[1] + coy
    # 只在名义位置附近的物理合理窗口内搜索。此前直接在整个放大邻域（3×ROI）里
    # matchTemplate，电解电容阵列 / 连接器等重复外观元件会锁到几毫米外的相邻同类
    # 元件上（NCC 还很高），报出 8~11mm 的假"位置偏移"。
    half = int(off.get("max_search_px", 14))
    x0 = max(0, int(round(exp_x - half)))
    y0 = max(0, int(round(exp_y - half)))
    x1 = min(current_search.shape[1], int(round(exp_x + cw + half)))
    y1 = min(current_search.shape[0], int(round(exp_y + ch + half)))
    local = current_search[y0:y1, x0:x1]
    ncc, loc, (sdx, sdy) = match_subpixel(local, core)
    valid_ncc = float(off.get("ncc_min_valid", 0.30))
    if loc is None or ncc < valid_ncc:
        return {"valid": False, "ncc": round(ncc, 4),
                "reason": "名义位置附近未找到可信匹配，不给偏移数值",
                "confidence": round(max(0.0, ncc), 3),
                "dx_px": 0.0, "dy_px": 0.0,
                "max_search_px": half}
    loc_x, loc_y = loc[0] + x0, loc[1] + y0
    # 模板匹配主峰亚像素位移（相对名义位置）
    dx_tpl = loc_x + sdx - exp_x
    dy_tpl = loc_y + sdy - exp_y
    # 本体轮廓最小外接矩形中心交叉验证：以「Golden 本体中心」为基准，比较当前本体中心，
    # 抵消 Golden 自身在 core 内的偏心，避免 ROI 未严格套准元件时引入系统偏置。
    g_body = _body_center(core)
    body = _body_center(current_search[loc_y:loc_y + ch, loc_x:loc_x + cw]) \
        if (0 <= loc_y and 0 <= loc_x and loc_y + ch <= current_search.shape[0]
            and loc_x + cw <= current_search.shape[1]) else None
    if g_body is not None and body is not None:
        dx_body = (loc_x + body[0]) - (exp_x + g_body[0])
        dy_body = (loc_y + body[1]) - (exp_y + g_body[1])
        # 两者一致（偏差 < 3px）时取平均，抑制单一方法受纹理/引脚噪声影响
        if abs(dx_tpl - dx_body) < 3 and abs(dy_tpl - dy_body) < 3:
            dx_px = 0.5 * (dx_tpl + dx_body)
            dy_px = 0.5 * (dy_tpl + dy_body)
        else:
            dx_px, dy_px = dx_tpl, dy_tpl
        body_used = True
    else:
        dx_px, dy_px = dx_tpl, dy_tpl
        body_used = False
    dx_mm = dx_px * float(mm_per_px[0])
    dy_mm = dy_px * float(mm_per_px[1])
    dist = math.hypot(dx_mm, dy_mm)
    return {
        "valid": True,
        "dx_px": round(float(dx_px), 3), "dy_px": round(float(dy_px), 3),
        "dx_mm": round(dx_mm, 4), "dy_mm": round(dy_mm, 4),
        "dist_mm": round(dist, 4),
        "ncc": round(ncc, 4),
        "confidence": round(min(1.0, ncc), 3),
        "template_dx_px": round(float(dx_tpl), 3),
        "template_dy_px": round(float(dy_tpl), 3),
        "body_used": body_used,
        "max_search_px": half,
        "reason": "",
    }
