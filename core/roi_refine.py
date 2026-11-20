"""ROI 逐元件精修：把按 CAD 坐标生成的 ROI 对准标准图里真实的元件本体。

为什么需要：Pick & Place 给的是**贴装中心**，不一定等于视觉外观中心；
有引脚、非对称封装、丝印偏移都会造成逐点差异。实测本板邻域偏移方向并不一致，
因此不能用单一全局平移「修正」标定，只能逐元件在邻域内寻找本体证据最强的窗口。

这是纯几何、可解释的操作：只移动 ROI，不改标定矩阵、不改 CAD 坐标、不改判定结果；
每次移动都记录位移供人工复核，界面可一键撤销。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .roi_generator import roi_rect


def _energy_integral(bgr):
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    lap = np.abs(cv2.Laplacian(blur, cv2.CV_32F))
    # 轻微平滑，抑制单点噪声
    lap = cv2.boxFilter(lap, cv2.CV_32F, (3, 3), normalize=True)
    return cv2.integral(lap)


def _win(integ, x, y, w, h):
    x, y, w, h = int(round(x)), int(round(y)), int(round(w)), int(round(h))
    H, W = integ.shape[0] - 1, integ.shape[1] - 1
    x1, y1 = max(0, x), max(0, y)
    x2, y2 = min(W, x + w), min(H, y + h)
    if x2 <= x1 or y2 <= y1:
        return 0.0
    return float(integ[y2, x2] - integ[y1, x2] - integ[y2, x1] + integ[y1, x1])


@dataclass
class RefineRecord:
    designator: str
    old_roi: tuple = ()
    new_roi: tuple = ()
    dx: int = 0
    dy: int = 0
    energy_before: float = 0.0
    energy_after: float = 0.0
    accepted: bool = False


def refine_rois(db, golden_bgr, side="top", search_px=36, step=4,
                min_improvement=1.6, max_move_px=34, only_estimated=False):
    """在标准图上逐元件精修 ROI，返回统计与明细。"""
    integ = _energy_integral(golden_bgr)
    H, W = golden_bgr.shape[:2]
    records, moved = [], 0
    for c in db.components:
        if c.side != side or not c.roi:
            continue
        if only_estimated and not c.size_estimated:
            continue
        x, y, w, h = c.roi
        if x < 0 or y < 0 or x + w > W or y + h > H:
            continue
        base = _win(integ, x, y, w, h)
        best_e, best_dx, best_dy = base, 0, 0
        for dx in range(-search_px, search_px + 1, step):
            for dy in range(-search_px, search_px + 1, step):
                e = _win(integ, x + dx, y + dy, w, h)
                if e > best_e:
                    best_e, best_dx, best_dy = e, dx, dy
        rec = RefineRecord(
            designator=c.designator,
            old_roi=tuple(c.roi),
            new_roi=(round(x + best_dx, 2), round(y + best_dy, 2),
                     round(w, 2), round(h, 2)),
            dx=best_dx, dy=best_dy,
            energy_before=round(base, 1), energy_after=round(best_e, 1),
        )
        gain = best_e / max(1.0, base)
        if (best_dx or best_dy) and gain >= min_improvement \
                and math.hypot(best_dx, best_dy) <= max_move_px:
            c.roi = rec.new_roi
            c.pixel_x += best_dx
            c.pixel_y += best_dy
            c.notes.append(f"ROI 自动精修 ({best_dx:+d},{best_dy:+d})px")
            rec.accepted = True
            moved += 1
        records.append(rec)
    return {
        "side": side, "examined": len(records), "moved": moved,
        "search_px": search_px, "step": step,
        "min_improvement": min_improvement, "max_move_px": max_move_px,
        "note": "仅移动 ROI 与显示坐标；CAD 坐标、标定矩阵、检验规则均未改动。"
                "精修不能替代 ≥3 基准点的正式标定。",
        "records": [r.__dict__ for r in records],
    }


def revert_refine(db, records):
    """撤销一次精修（按记录还原 ROI 与显示坐标）。"""
    idx = db.by_designator()
    n = 0
    for r in records:
        if not r.get("accepted"):
            continue
        c = idx.get(r["designator"])
        if not c:
            continue
        c.roi = tuple(r["old_roi"])
        c.pixel_x -= r["dx"]
        c.pixel_y -= r["dy"]
        c.notes = [x for x in c.notes if not x.startswith("ROI 自动精修")]
        n += 1
    return n
