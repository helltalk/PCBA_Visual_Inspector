"""CAD 设计坐标 → BMP 像素坐标的二维仿射变换。

三个坐标系：
  1) Pick & Place 设计坐标（本工程为 mil）
  2) PCB 物理坐标（mm）
  3) VMS 3020H 导出 BMP 的像素坐标（px）

变换模型（可处理缩放差异、旋转、原点偏移、轻微轴向不正交与镜像）：
    [u]   [a b] [x_mm]   [tx]
    [v] = [c d] [y_mm] + [ty]

≥3 个不共线基准点用最小二乘解 6 参数；点更多时以残差评估精度。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict

import numpy as np

MIL2MM = 0.0254


@dataclass
class Fiducial:
    """一个基准点：设计坐标 (mm) ↔ 图片像素坐标 (px)。"""
    name: str = ""
    x_mm: float = 0.0
    y_mm: float = 0.0
    u: float = 0.0
    v: float = 0.0
    note: str = ""

    def as_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: d.get(k, v) for k, v in cls().__dict__.items()})


class AffineTransform:
    """[u,v] = A·[x,y] + t，x/y 单位 mm，u/v 单位 px。"""

    def __init__(self, a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0):
        self.p = np.array([float(a), float(b), float(c), float(d),
                           float(tx), float(ty)], dtype=np.float64)

    # ---- 基本运算 ----
    @property
    def matrix(self):
        a, b, c, d, tx, ty = self.p
        return np.array([[a, b, tx], [c, d, ty], [0, 0, 1]], dtype=np.float64)

    def apply(self, x, y):
        """支持标量或 numpy 数组，返回 (u, v)。"""
        a, b, c, d, tx, ty = self.p
        return a * x + b * y + tx, c * x + d * y + ty

    def apply_mil(self, x_mil, y_mil, mil2mm=MIL2MM):
        return self.apply(np.asarray(x_mil) * mil2mm,
                          np.asarray(y_mil) * mil2mm)

    def inverse(self, u, v):
        m = self.matrix[:2, :2]
        if abs(np.linalg.det(m)) < 1e-12:
            return float("nan"), float("nan")
        xy = np.linalg.solve(m, np.array([u, v], dtype=np.float64) - self.p[4:6])
        return float(xy[0]), float(xy[1])

    # ---- 几何解释 ----
    def scale_px_per_mm(self):
        a, b, c, d = self.p[:4]
        return float(math.hypot(a, c)), float(math.hypot(b, d))

    def determinant(self):
        a, b, c, d = self.p[:4]
        return float(a * d - b * c)

    def mirrored(self):
        return self.determinant() < 0

    def rotation_deg(self):
        a, b, c, d = self.p[:4]
        return float(math.degrees(math.atan2(c, a)))

    def describe(self):
        sx, sy = self.scale_px_per_mm()
        return {
            "a_b_c_d_tx_ty": [round(float(v), 8) for v in self.p],
            "scale_px_per_mm_x": round(sx, 5),
            "scale_px_per_mm_y": round(sy, 5),
            "rotation_deg": round(self.rotation_deg(), 4),
            "determinant": round(self.determinant(), 6),
            "mirrored": self.mirrored(),
            "mm_per_pixel_x": round(1 / sx, 6) if sx else None,
            "mm_per_pixel_y": round(1 / sy, 6) if sy else None,
        }

    def residuals(self, fiducials):
        out = []
        for f in fiducials:
            u, v = self.apply(f.x_mm, f.y_mm)
            out.append({"name": f.name,
                        "fit_u": round(float(u), 2), "fit_v": round(float(v), 2),
                        "measured_u": round(f.u, 2), "measured_v": round(f.v, 2),
                        "residual_px": round(float(math.hypot(u - f.u, v - f.v)), 3)})
        return out

    def to_dict(self):
        return {"model": "affine", "params": [float(v) for v in self.p],
                "geometry": self.describe()}

    @classmethod
    def from_dict(cls, d):
        return cls(*d["params"])


def fit_transform(fiducials, mode="affine"):
    """由基准点拟合变换。

    mode:
      'affine'     — 6 参数，可表达剪切/各向异性/镜像（需 ≥3 不共线点）
      'similarity' — 4 参数，等比缩放 + 旋转 + 平移（需 ≥2 点）
    """
    pts = [f for f in fiducials if f is not None]
    if mode == "similarity":
        need = 2
    else:
        need = 3
    if len(pts) < need:
        raise ValueError(f"{mode} 变换至少需要 {need} 个基准点，当前 {len(pts)} 个")

    A, B = [], []
    for f in pts:
        x, y = f.x_mm, f.y_mm
        if mode == "similarity":
            # u = a*x - b*y + tx ; v = b*x + a*y + ty
            A.append([x, -y, 1, 0]); B.append(f.u)
            A.append([y, x, 0, 1]); B.append(f.v)
        else:
            A.append([x, y, 1, 0, 0, 0]); B.append(f.u)
            A.append([0, 0, 0, x, y, 1]); B.append(f.v)
    A = np.asarray(A, dtype=np.float64)
    B = np.asarray(B, dtype=np.float64)
    sol, _, rank, _ = np.linalg.lstsq(A, B, rcond=None)
    if rank < (4 if mode == "similarity" else 6):
        raise ValueError("基准点共线或分布不足，无法唯一确定变换；请增加不共线的基准点")

    if mode == "similarity":
        a, b, tx, ty = sol
        t = AffineTransform(a, -b, b, a, tx, ty)
    else:
        # 设计矩阵按行交替存放 u 与 v 的方程，最小二乘解的顺序是
        # [a, b, tx, c, d, ty]，而 AffineTransform 的构造顺序是
        # [a, b, c, d, tx, ty]。这里必须显式重排，不能直接 *sol。
        a, b, tx, c, d, ty = sol
        t = AffineTransform(a, b, c, d, tx, ty)
    return t


def evaluate(fiducials, transform, warn_px=3.0, reject_px=12.0, mode="affine"):
    """标定精度评估：残差 RMS / 最大值 / 每点明细 / 是否可接受。

    当基准点 ≥4 个时，额外做逐点留一交叉验证（LOOCV）：每个点用它余点重新拟合后
    预测，残差越大说明该点越不可靠（点错、量错或非线性畸变）。
    """
    rs = transform.residuals(fiducials)
    vals = [r["residual_px"] for r in rs]
    rms = float(np.sqrt(np.mean(np.square(vals)))) if vals else 0.0
    mx = float(max(vals)) if vals else 0.0
    ev = {
        "rms_px": round(rms, 3),
        "max_px": round(mx, 3),
        "points": len(rs),
        "per_point": rs,
        "warn_px": warn_px,
        "reject_px": reject_px,
        "status": ("OK" if mx <= warn_px else
                   "WARN" if mx <= reject_px else "REJECT"),
        "geometry": transform.describe(),
    }
    # 逐点留一交叉验证：每点用它余点重新拟合后预测，残差反映单点可靠性
    if len(fiducials) >= 4:
        loo = {"per_point": [], "max_px": 0.0, "mean_px": 0.0, "n": 0}
        s = 0.0
        for i, f in enumerate(fiducials):
            train = [x for j, x in enumerate(fiducials) if j != i]
            try:
                tt = fit_transform(train, mode=mode)
            except ValueError:
                continue
            u, v = tt.apply(f.x_mm, f.y_mm)
            res = float(math.hypot(u - f.u, v - f.v))
            loo["per_point"].append({"name": f.name,
                                     "loo_predicted_u": round(u, 2),
                                     "loo_predicted_v": round(v, 2),
                                     "measured_u": round(f.u, 2),
                                     "measured_v": round(f.v, 2),
                                     "loo_residual_px": round(res, 3)})
            s += res
            loo["n"] += 1
            loo["max_px"] = max(loo["max_px"], res)
        loo["mean_px"] = round(s / loo["n"], 3) if loo["n"] else 0.0
        loo["max_px"] = round(loo["max_px"], 3)
        ev["loocv"] = loo
    return ev


def transform_from_scale_origin(px_per_mm, origin_px, flip_y=True, rotation_deg=0.0):
    """由「像素比例 + 原点」构造参考变换（用于导入历史粗标定 / 快速预览）。"""
    th = math.radians(rotation_deg)
    ca, sa = math.cos(th), math.sin(th)
    s = float(px_per_mm)
    sign = -1.0 if flip_y else 1.0
    # x_mm 方向 (ca, sa)，y_mm 方向 (-sign*sa, sign*ca)
    a, c = s * ca, s * sa
    b, d = -sign * s * sa, sign * s * ca
    return AffineTransform(a, b, c, d, float(origin_px[0]), float(origin_px[1]))
