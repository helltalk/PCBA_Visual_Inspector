"""图像标定与配准：两级标定模型 + 正/反面独立参数 + 待检图预配准。

第一级（VMS 图像标定）：由 PCB 实测长宽或已知距离得到 px/mm，用于把 ROI 尺寸(mm)
    与位置测量结果(px) 换算为物理单位。
第二级（板级配准）：由 ≥3 个不共线基准点拟合 CAD(mm) → BMP(px) 仿射变换。
两级结果做一致性校验；不一致时给出警告，不静默采用。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .coordinate_transform import (AffineTransform, Fiducial, evaluate,
                                   fit_transform, transform_from_scale_origin)
from .paths import sha256_file


@dataclass
class Level1Calibration:
    """像素 ↔ 物理尺寸标定。"""
    method: str = "board_size"          # board_size | known_distance | direct
    px_per_mm_x: float = 0.0
    px_per_mm_y: float = 0.0
    image_width_px: int = 0
    image_height_px: int = 0
    board_width_mm: float = 0.0
    board_height_mm: float = 0.0
    measured_segments: list = field(default_factory=list)
    note: str = ""

    def valid(self):
        return self.px_per_mm_x > 0 and self.px_per_mm_y > 0

    def mm_per_px(self):
        return (1.0 / self.px_per_mm_x, 1.0 / self.px_per_mm_y)

    @classmethod
    def from_board_size(cls, width_mm, height_mm, image_w, image_h):
        return cls(method="board_size",
                   px_per_mm_x=image_w / width_mm if width_mm else 0,
                   px_per_mm_y=image_h / height_mm if height_mm else 0,
                   image_width_px=image_w, image_height_px=image_h,
                   board_width_mm=width_mm, board_height_mm=height_mm,
                   note="按整板实测长宽估算；建议再用跨区域的两段已知距离复核")


@dataclass
class SideCalibration:
    """某一面的完整标定参数。"""
    side: str = "top"
    level1: Level1Calibration = field(default_factory=Level1Calibration)
    fiducials: list = field(default_factory=list)     # List[dict]
    mode: str = "affine"
    transform: dict = field(default_factory=dict)
    evaluation: dict = field(default_factory=dict)
    verified: bool = False
    verified_note: str = ""
    mirror_x_estimate: bool = False
    created_at: str = ""
    reference_image: str = ""
    reference_sha256: str = ""
    version: str = "cal-0.1.0"

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        c = cls()
        c.__dict__.update({k: v for k, v in d.items() if k in c.__dict__})
        c.level1 = Level1Calibration(**d.get("level1", {}))
        return c


class CalibrationSet:
    """一个 PCBA 型号的正/反面标定集合。"""

    def __init__(self, model="", top=None, bottom=None, cad_units="mil",
                 sources=None, notes=""):
        self.model = model
        self.top = top or SideCalibration(side="top")
        self.bottom = bottom or SideCalibration(side="bottom")
        self.cad_units = cad_units
        self.sources = sources or {}
        self.notes = notes
        self.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def side(self, name):
        return self.top if name == "top" else self.bottom

    def save(self, path):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "format": "PVI_CALIBRATION", "version": "0.1.0",
            "model": self.model, "cad_units": self.cad_units,
            "sources": self.sources, "notes": self.notes,
            "updated_at": self.updated_at,
            "top": self.top.to_dict(), "bottom": self.bottom.to_dict(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path):
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        s = cls(model=d.get("model", ""), cad_units=d.get("cad_units", "mil"),
                sources=d.get("sources", {}), notes=d.get("notes", ""))
        s.top = SideCalibration.from_dict(d.get("top", {}))
        s.bottom = SideCalibration.from_dict(d.get("bottom", {}))
        s.updated_at = d.get("updated_at", s.updated_at)
        return s


def fit_side(cal: SideCalibration, fiducials, mode="affine",
             warn_px=3.0, reject_px=12.0, mark_verified=True):
    """用基准点拟合并写入某一面的变换，返回评估结果。"""
    t = fit_transform(fiducials, mode=mode)
    ev = evaluate(fiducials, t, warn_px=warn_px, reject_px=reject_px, mode=mode)
    cal.fiducials = [f.as_dict() for f in fiducials]
    cal.mode = mode
    cal.transform = t.to_dict()
    cal.evaluation = ev
    cal.verified = bool(mark_verified and ev["status"] != "REJECT")
    cal.verified_note = ("由基准点拟合" if mark_verified else "参考值，未经基准点验证")
    cal.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return ev


def consistency_check(cal: SideCalibration, warn_percent=5.0):
    """Level1 与 Level2 的比例一致性；不一致时给警告而非覆盖。"""
    if not cal.level1.valid() or not cal.transform:
        return {"status": "SKIP", "reason": "缺少 Level1 比例或 Level2 变换"}
    t = AffineTransform.from_dict(cal.transform)
    sx, sy = t.scale_px_per_mm()
    l1x, l1y = cal.level1.px_per_mm_x, cal.level1.px_per_mm_y
    dx = abs(sx - l1x) / l1x * 100 if l1x else 999
    dy = abs(sy - l1y) / l1y * 100 if l1y else 999
    worst = max(dx, dy)
    return {
        "status": "OK" if worst <= warn_percent else "WARN",
        "level1_px_per_mm": [round(l1x, 4), round(l1y, 4)],
        "level2_px_per_mm": [round(sx, 4), round(sy, 4)],
        "diff_percent": [round(dx, 2), round(dy, 2)],
        "warn_percent": warn_percent,
        "advice": ("两级一致" if worst <= warn_percent else
                   "两级比例差异较大：检查 PCB 实测长宽是否为「图片对应视场」而非整板外形尺寸，"
                   "或重新采集不共线基准点。"),
    }


def make_reference_calibration(model, image_path, px_per_mm, origin_px,
                               flip_y=True, image_wh=(3680, 2280),
                               board_wh_mm=None):
    """构造出厂示例标定（来自历史粗标定，明确标注未经基准点验证）。"""
    t = transform_from_scale_origin(px_per_mm, origin_px, flip_y=flip_y)
    l1 = (Level1Calibration.from_board_size(board_wh_mm[0], board_wh_mm[1],
                                            image_wh[0], image_wh[1])
          if board_wh_mm else Level1Calibration(
              method="direct", px_per_mm_x=px_per_mm, px_per_mm_y=px_per_mm,
              image_width_px=image_wh[0], image_height_px=image_wh[1],
              note="由 px/mm 直接给出，未做独立尺寸标定"))
    cal = SideCalibration(
        side="top", level1=l1, transform=t.to_dict(),
        verified=False,
        verified_note="参考值：由历史工程粗标定导入，未经 ≥3 基准点验证，禁止作为正式检验依据",
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        reference_image=Path(image_path).name,
        reference_sha256=sha256_file(image_path),
        version="cal-0.1.0-reference",
    )
    cal.evaluation = {"status": "UNVERIFIED", "rms_px": None,
                      "max_px": None, "points": 0, "per_point": []}
    return CalibrationSet(model=model, top=cal,
                          sources={"reference_image": Path(image_path).name},
                          notes="出厂示例参考标定，请用【坐标标定】向导采集真实基准点后替换。")


def map_components(db, cal_set: CalibrationSet, side="top",
                   image_wh=(3680, 2280)):
    """把某一面的元件设计坐标映射到 BMP 像素坐标，并标记越界项。"""
    cal = cal_set.side(side)
    if not cal.transform:
        raise ValueError(f"{side} 面尚未标定：缺少 CAD→像素变换")
    t = AffineTransform.from_dict(cal.transform)
    w, h = image_wh
    mapped, outside = 0, []
    for c in db.components:
        if c.side != side:
            continue
        x, y = c.x_mm, c.y_mm
        if side == "bottom" and cal.mirror_x_estimate:
            x = -x
        u, v = t.apply(x, y)
        c.pixel_x, c.pixel_y = float(u), float(v)
        mapped += 1
        if not (0 <= u < w and 0 <= v < h):
            outside.append(c.designator)
            c.inspectable = False
            c.skip_reason = "映射后落在图片范围外（标定可能有误）"
    return {"mapped": mapped, "outside": outside,
            "geometry": t.describe(), "verified": cal.verified}


# ---------------- 待检图与标准图的预配准 ----------------

def _to_gray(im):
    if im is None:
        return None
    if im.ndim == 3:
        return cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    return im


def align_current(golden_bgr, current_bgr, method_priority=None,
                  max_iter=200, eps=1e-6):
    """把待检图配准到标准图坐标系。

    返回 dict：{ok, method, score, warp(2x3), aligned_bgr, note}
    全尺寸 ECC 很慢，先在 1/4 缩略图上求变换再按尺度还原平移量。
    """
    methods = method_priority or ["ecc_affine", "orb_homography", "none"]
    g = _to_gray(golden_bgr)
    c = _to_gray(current_bgr)
    if g is None or c is None:
        return {"ok": False, "method": "none", "score": 0.0,
                "warp": None, "aligned_bgr": current_bgr, "note": "图像为空"}
    if c.shape[:2] != g.shape[:2]:
        current_bgr = cv2.resize(current_bgr, (g.shape[1], g.shape[0]),
                                 interpolation=cv2.INTER_AREA)
        c = _to_gray(current_bgr)

    scale = 0.25
    gs = cv2.resize(g, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    cs = cv2.resize(c, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gs = cv2.GaussianBlur(gs, (5, 5), 0)
    cs = cv2.GaussianBlur(cs, (5, 5), 0)

    if "ecc_affine" in methods:
        try:
            warp = np.eye(2, 3, dtype=np.float32)
            criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT,
                        int(max_iter), float(eps))
            cc, warp = cv2.findTransformECC(gs, cs, warp,
                                            cv2.MOTION_AFFINE, criteria)
            full = warp.copy()
            full[0, 2] /= scale
            full[1, 2] /= scale
            aligned = cv2.warpAffine(current_bgr, full, (g.shape[1], g.shape[0]),
                                     flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                                     borderMode=cv2.BORDER_REPLICATE)
            return {"ok": cc > 0.35, "method": "ecc_affine",
                    "score": float(cc), "warp": full,
                    "aligned_bgr": aligned,
                    "note": "ECC 仿射配准（1/4 缩略图求解）"}
        except cv2.error:
            pass

    if "orb_homography" in methods:
        try:
            orb = cv2.ORB_create(nfeatures=2500)
            k1, d1 = orb.detectAndCompute(gs, None)
            k2, d2 = orb.detectAndCompute(cs, None)
            if d1 is not None and d2 is not None and len(k1) > 12 and len(k2) > 12:
                matches = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d2, d1, k=2)
                good = [m for m, n in matches if m.distance < 0.75 * n.distance]
                if len(good) >= 12:
                    src = np.float32([k2[m.queryIdx].pt for m in good]) / scale
                    dst = np.float32([k1[m.trainIdx].pt for m in good]) / scale
                    H, mask = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
                    if H is not None:
                        ratio = float(mask.sum()) / len(mask)
                        aligned = cv2.warpPerspective(current_bgr, H,
                                                      (g.shape[1], g.shape[0]))
                        return {"ok": ratio > 0.45, "method": "orb_homography",
                                "score": ratio, "warp": H,
                                "aligned_bgr": aligned,
                                "note": f"ORB 特征点单应配准（内点率 {ratio:.2f}）"}
        except cv2.error:
            pass

    return {"ok": False, "method": "none", "score": 0.0, "warp": None,
            "aligned_bgr": current_bgr,
            "note": "自动配准失败；请确认待检图与标准图为同面、同倍率、同视场，或改用人工对齐"}
