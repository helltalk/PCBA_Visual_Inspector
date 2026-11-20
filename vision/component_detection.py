"""元件本体检测：在 ROI 内估计「存在元件」的像素证据。

背光投影图中元件遮挡光线呈暗轮廓；表面光图中元件本体可能更亮。
因此这里同时给出暗/亮偏离占比，由检验引擎按光源通道选用，不做单一硬假设。

2026-11 修复：原「基准有效性护栏」只认 2.5×MAD + 3×3 开运算后的强暗/亮轮廓，
在表面光整板图上，0603 等小片式元件的金属端头与浅色本体被开运算抹掉、
亮偏离也不足阈值，导致 121 个位号被误判为「基准 ROI 未见完整元件」而跳过。
现改为「强证据 OR 中心弱证据」双通道：
  - 强证据：原有口径，保留给缺件检测的 presence_ratio 使用，语义不变；
  - 弱证据：中心区相对板底外圈的明暗偏离 + 彩色异色覆盖 + 纹理方差，
            只用于判断「这个 ROI 里到底有没有东西」，不参与缺件比例计算。
"""
from __future__ import annotations

import cv2
import numpy as np

from .image_preprocess import local_background, to_gray

# 弱证据默认阈值（可由 inspection_rules.json 的 baseline_guard 覆盖）
DEFAULT_GUARD = {
    "min_std": 12.0,            # ROI 灰度标准差下限：排除纯色空板
    "center_deviation_min": 0.12,  # 中心区偏离板底灰度的像素占比下限
    "center_color_min": 0.25,      # 中心区与外圈板底颜色明显不同的像素占比下限
    "center_edge_min": 0.08,       # 中心区边缘密度下限（大面积深色 IC 的兜底通道）
    "center_fraction": 0.70,       # 中心区边长占比
    "deviation_mad_factor": 1.2,   # 弱证据阈值 = max(8, factor × MAD)
    "deviation_min_gray": 8.0,
    "color_distance_min": 35.0,    # BGR 欧氏距离判定「异色」
}


def _center_slices(shape, frac):
    h, w = int(shape[0]), int(shape[1])
    m = (1.0 - frac) / 2.0
    y0, y1 = int(h * m), max(int(h * m) + 1, int(h * (1.0 - m)))
    x0, x1 = int(w * m), max(int(w * m) + 1, int(w * (1.0 - m)))
    return slice(y0, y1), slice(x0, x1)


def weak_evidence(patch, guard=None):
    """中心弱证据：不依赖单一明暗极性，也不对细窄金属端头做毁灭性开运算。"""
    cfg = {**DEFAULT_GUARD, **(guard or {})}
    g = to_gray(patch)
    if g is None or g.size == 0 or g.shape[0] < 4 or g.shape[1] < 4:
        return {"std": 0.0, "center_deviation": 0.0,
                "center_color_ratio": 0.0, "center_edge_ratio": 0.0}
    sy, sx = _center_slices(g.shape, float(cfg["center_fraction"]))
    bg, mad = local_background(g)
    thr = max(float(cfg["deviation_min_gray"]),
              float(cfg["deviation_mad_factor"]) * mad)
    dev = (np.abs(g.astype(np.float32) - bg) > thr)
    center_dev = float(dev[sy, sx].mean())
    # 大面积深色 IC：本体颜色均匀、几乎填满 ROI，外圈背景估计会被本体污染，
    # 明暗/异色两条通道都会失效；此时用中心区边缘密度（丝印、引脚、封装边界）判定。
    edges = cv2.Canny(g, 30, 90).astype(np.float32) / 255.0
    center_edge = float(edges[sy, sx].mean())

    color_ratio = 0.0
    if patch.ndim == 3 and patch.shape[2] >= 3:
        p = patch.astype(np.float32)
        ring = np.concatenate([
            p[:sy.start, :, :].reshape(-1, 3),
            p[sy.stop:, :, :].reshape(-1, 3),
            p[sy.start:sy.stop, :sx.start, :].reshape(-1, 3),
            p[sy.start:sy.stop, sx.stop:, :].reshape(-1, 3),
        ], axis=0) if (sy.start > 0 and sy.stop < p.shape[0]
                       and sx.start > 0 and sx.stop < p.shape[1]) else p.reshape(-1, 3)
        bg_bgr = np.median(ring, axis=0)
        dist = np.linalg.norm(p[sy, sx, :] - bg_bgr, axis=2)
        color_ratio = float((dist > float(cfg["color_distance_min"])).mean())
    return {"std": round(float(np.std(g)), 2),
            "center_deviation": round(center_dev, 4),
            "center_color_ratio": round(color_ratio, 4),
            "center_edge_ratio": round(center_edge, 4)}


def body_stats(patch, light="backlight", guard=None):
    """返回 ROI 内本体证据，供缺件检测与基准有效性护栏使用。

    body_ratio 仍为「强暗/亮轮廓占比」，语义保持不变（缺件检测的
    presence_ratio 依赖它）；新增中心弱证据字段供护栏兜底。
    """
    g = to_gray(patch)
    empty = {"valid": False, "body_ratio": 0.0, "dark_ratio": 0.0,
             "bright_ratio": 0.0, "pixels": 0, "std": 0.0,
             "center_deviation": 0.0, "center_color_ratio": 0.0,
             "center_edge_ratio": 0.0, "evidence": "none"}
    if g is None or g.size == 0 or g.shape[0] < 4 or g.shape[1] < 4:
        return {**empty, "reason": "ROI 为空或过小"}
    std = float(np.std(g))
    weak = weak_evidence(patch, guard)
    if std < 2.0:
        return {**empty, **weak, "reason": "ROI 几乎为纯色，未见元件纹理"}
    bg, mad = local_background(g)
    gf = g.astype(np.float32)
    thr = max(10.0, 2.5 * mad)
    dark = (gf < bg - thr).astype(np.uint8)
    bright = (gf > bg + thr).astype(np.uint8)
    kernel = np.ones((3, 3), np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_OPEN, kernel)
    bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, kernel)
    # 背光以暗轮廓为主；表面光两者都算本体证据
    if light == "backlight":
        combined = np.maximum(dark, bright // 2)
    else:
        combined = np.maximum(dark, bright)
    return {
        "valid": True,
        "body_ratio": round(float(combined.mean()), 4),
        "dark_ratio": round(float(dark.mean()), 4),
        "bright_ratio": round(float(bright.mean()), 4),
        "pixels": int(combined.sum()),
        "std": round(std, 2),
        "background_median": round(bg, 1),
        "threshold": round(thr, 1),
        "light": light,
        "center_deviation": weak["center_deviation"],
        "center_color_ratio": weak["center_color_ratio"],
        "center_edge_ratio": weak["center_edge_ratio"],
        "evidence": "strong",
        "reason": "",
    }


def golden_has_component(golden_patch, light="backlight", min_ratio=0.012,
                         min_pixels=20, rules=None):
    """基准有效性护栏：基准 ROI 里必须明显有元件，否则该位号不参与判定。

    强证据（暗/亮轮廓）通过即可；表面光小元件强证据常为 0，此时用
    「中心纹理 + 中心明暗偏离 + 中心异色覆盖」三个独立弱证据联合兜底，
    避免把确实存在的 0603 误判成「基准图没元件」而整批跳过。
    """
    guard = (rules or {}).get("baseline_guard") if rules else None
    s = body_stats(golden_patch, light, guard)
    strong = bool(s["valid"] and s["body_ratio"] >= min_ratio
                  and s["pixels"] >= min_pixels)
    cfg = {**DEFAULT_GUARD, **(guard or {})}
    texture_ok = (s["center_deviation"] >= float(cfg["center_deviation_min"])
                  and s["center_color_ratio"] >= float(cfg["center_color_min"]))
    edge_ok = s["center_edge_ratio"] >= float(cfg["center_edge_min"])
    weak = bool(s["valid"] and s["std"] >= float(cfg["min_std"])
                and (texture_ok or edge_ok))
    s["evidence"] = "strong" if strong else ("weak" if weak else "none")
    if not strong and not weak:
        s["reason"] = (s.get("reason") or
                       "中心区未见元件证据（std=%.1f, dev=%.3f, color=%.3f, edge=%.3f）"
                       % (s["std"], s["center_deviation"],
                          s["center_color_ratio"], s["center_edge_ratio"]))
    return strong or weak, s
