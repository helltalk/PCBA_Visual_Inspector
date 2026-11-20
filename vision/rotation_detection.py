"""旋转角度检测：正交粗匹配 + 细角度搜索（首版）。

正交 0/90/180/270 粗匹配定位窗口后，在 ±fine_range_deg（默认 ±8°）内以细步距旋转模板做
NCC 搜索，得到连续角偏差；另取当前切片本体轮廓最小外接矩形主轴角作为交叉验证。
对称元件按 symmetry_deg 折叠等效角度（180° 对称件旋转 180° 视为 0°）。背光轮廓只给候选
角度，不给型号级结论；丝印型号/极性仍须表面光或丝印图验证。
"""
from __future__ import annotations

import cv2
import numpy as np

from .image_preprocess import to_gray
from .template_matching import core_of, match


def _angular_diff(a, b=0.0, symmetry=180):
    d = abs(a - b) % 360.0
    d = min(d, 360.0 - d)
    if symmetry and symmetry > 0:
        d = min(d, abs(symmetry - d))
    return d


def _rotate_patch(patch, angle_deg):
    """绕中心旋转，保持尺寸不变（边缘复制），用于细角度模板生成。"""
    if abs(float(angle_deg)) < 1e-6:
        return patch
    h, w = patch.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), float(angle_deg), 1.0)
    return cv2.warpAffine(patch, M, (w, h), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REPLICATE)


def _rect_main_angle(patch):
    """当前切片本体轮廓最小外接矩形主轴角（度，归一到 (-90, 90]），无本体返回 None。"""
    g = to_gray(patch)
    if g is None or g.size == 0 or g.shape[0] < 8 or g.shape[1] < 8:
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
        if cv2.contourArea(c) < 9:
            continue
        ang = cv2.minAreaRect(c)[2]
        if best is None or cv2.contourArea(c) > best[1]:
            best = (ang, cv2.contourArea(c))
    if best is None:
        return None
    ang = best[0]
    if ang > 90:
        ang -= 180
    elif ang < -90:
        ang += 180
    return float(ang)


def measure(golden_patch, current_patch, symmetry_deg=180, rules=None):
    """返回 {delta_deg, confidence, candidates, valid, ...}。"""
    rules = rules or {}
    cfg = rules.get("rotation", {})
    angles = list(cfg.get("candidate_angles", [0, 90, 180, 270]))
    core = core_of(golden_patch, 0.70, 8)
    if core is None or current_patch is None or current_patch.size == 0:
        return {"valid": False, "reason": "模板或当前切片为空"}
    g = to_gray(core)
    cur = to_gray(current_patch)
    # 给当前切片留边，避免旋转模板比搜索区还大
    pad = max(g.shape) // 2 + 4
    if cur.ndim == 2:
        cur = np.pad(cur, ((pad, pad), (pad, pad)), mode="edge")
    # 正交粗匹配
    ortho = []
    for a in angles:
        k = int(round(a / 90.0)) % 4
        t = np.rot90(g, k).copy()
        if t.shape[0] > cur.shape[0] or t.shape[1] > cur.shape[1]:
            continue
        ncc, _ = match(cur, t)
        ortho.append((float(a), float(ncc)))
    if not ortho:
        return {"valid": False, "reason": "无可用旋转模板"}
    ortho.sort(key=lambda x: x[1], reverse=True)
    best_angle, best_ncc = ortho[0]
    second_ncc = ortho[1][1] if len(ortho) > 1 else 0.0
    # 细角度搜索（±fine_range_deg）
    fine_range = float(cfg.get("fine_range_deg", 8))
    fine_step = float(cfg.get("fine_step_deg", 1.0))
    lo = best_angle - fine_range
    hi = best_angle + fine_range
    fine = []
    a = lo
    while a <= hi + 1e-6:
        a = float(a)
        t = _rotate_patch(g, a)
        if not (t.shape[0] > cur.shape[0] or t.shape[1] > cur.shape[1]):
            ncc, _ = match(cur, t)
            fine.append((a, float(ncc)))
        a += fine_step
    if fine:
        fine.sort(key=lambda x: x[1], reverse=True)
        fine_angle, fine_ncc = fine[0]
        nxt = fine[1][1] if len(fine) > 1 else 0.0
        margin = fine_ncc - nxt
    else:
        fine_angle, fine_ncc, margin = best_angle, best_ncc, (best_ncc - second_ncc)
    delta = _angular_diff(fine_angle, 0.0, symmetry_deg)
    rect_ang = _rect_main_angle(current_patch)
    low_conf = (fine_ncc < 0.35) or (margin < 0.03)
    return {
        "valid": not low_conf,
        "delta_deg": round(float(delta), 2),
        "best_angle": round(float(fine_angle), 2),
        "confidence": round(min(1.0, max(0.0, fine_ncc * 0.6 + margin)), 3),
        "score_margin": round(margin, 4),
        "candidates": [{"angle": a, "ncc": round(n, 4)} for a, n in ortho],
        "fine_range_deg": fine_range,
        "fine_best_angle_deg": round(float(fine_angle), 2),
        "rect_main_angle_deg": round(rect_ang, 2) if rect_ang is not None else None,
        "symmetry_deg": symmetry_deg,
        "reason": ("区分度不足，角度仅作参考，不自动判 FAIL" if low_conf else ""),
    }
