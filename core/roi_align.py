"""ROI 对齐工具：把按 CAD 坐标生成的检测框对准标准图上的元件/丝印轮廓。

严格边界
--------
* 只改「显示层」的 ROI 与图片坐标（pixel_x/y），**不改 CAD 坐标、不改标定矩阵、
  不改检验规则、不改已生成的检验结果**。
* 用于现场把框拖到与白色丝印框一致的位置与大小；它**不能替代** ≥3 个
  不共线基准点的正式坐标标定。未经基准点验证的对齐结果不得作为放行依据。
* 所有变换都以 ``snapshot()`` 保存的原始状态为基准重算，避免多次调整累积误差。
"""
from __future__ import annotations

import cmath
import math


def snapshot(db, side="top"):
    """保存某一面所有元件的 (roi, pixel_x, pixel_y)，作为对齐基准。"""
    return {c.designator: (tuple(c.roi), float(c.pixel_x), float(c.pixel_y))
            for c in db.components if c.side == side and c.roi}


def restore(db, snap):
    n = 0
    idx = db.by_designator()
    for des, (roi, px, py) in snap.items():
        c = idx.get(des)
        if c is None:
            continue
        c.roi = tuple(roi)
        c.pixel_x, c.pixel_y = px, py
        n += 1
    return n


def _clamp_roi(c, x, y, w, h, image_wh):
    """把 ROI 限幅在图内，并保证最小尺寸；同时同步位号显示中心。"""
    W, H = image_wh
    w = max(8.0, min(float(W), float(w)))
    h = max(8.0, min(float(H), float(h)))
    x = max(0.0, min(W - w, float(x)))
    y = max(0.0, min(H - h, float(y)))
    c.roi = (round(x, 2), round(y, 2), round(w, 2), round(h, 2))
    c.pixel_x, c.pixel_y = x + w / 2.0, y + h / 2.0


def apply_simple(db, snap, side="top", dx=0.0, dy=0.0, factor=1.0,
                 image_wh=(3680, 2280)):
    """整体平移 + 以各自中心为基准缩放尺寸（贴合丝印框）。

    factor < 1 缩小框、> 1 放大框；位置以框中心为锚点不变。
    """
    restore(db, snap)
    n = 0
    for c in db.components:
        if c.side != side or not c.roi:
            continue
        x, y, w, h = snap[c.designator][0]
        nw, nh = w * float(factor), h * float(factor)
        cx, cy = x + w / 2.0 + dx, y + h / 2.0 + dy
        _clamp_roi(c, cx - nw / 2.0, cy - nh / 2.0, nw, nh, image_wh)
        n += 1
    return {"applied": n, "dx": dx, "dy": dy, "factor": factor,
            "note": "整体平移与尺寸系数只影响显示层 ROI。"}


def fit_similarity(nominal, actual):
    """2+ 组 (标称点, 图上真实点) 拟合相似变换 w = a·z + b（复数最小二乘）。

    2 点给出精确解（平移 + 旋转 + 均匀缩放），≥3 点时给出最小二乘解并报告残差。
    nominal / actual: [(x, y), ...]
    """
    z = [complex(float(a), float(b)) for a, b in nominal]
    w = [complex(float(a), float(b)) for a, b in actual]
    n = len(z)
    if n < 2 or n != len(w):
        raise ValueError("至少需要 2 组对应的锚点")
    # 护栏①：锚点分布范围太小，旋转/缩放会被点击误差放大成乱转
    xs = [v.real for v in z]
    ys = [v.imag for v in z]
    span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
    if span < 50.0:
        raise ValueError(f"锚点分布范围仅 {span:.0f}px，太近；请选择相距更远的两个位号")
    # 护栏②：≥3 点时若几乎共线，垂直于该直线的自由度不可确定
    if n >= 3:
        max_area = 0.0
        for i in range(n):
            for j in range(i + 1, n):
                for k in range(j + 1, n):
                    u, v = z[j] - z[i], z[k] - z[i]
                    max_area = max(max_area, abs(u.real * v.imag - u.imag * v.real))
        if max_area < 1000.0:
            raise ValueError("锚点几乎共线，无法稳定解出二维变换，请换一组点")
    sz, sw = sum(z), sum(w)
    szz = sum(v * v.conjugate() for v in z).real
    szw = sum(zi.conjugate() * wi for zi, wi in zip(z, w))
    den = n * szz - abs(sz) ** 2
    if abs(den) < 1e-9:
        raise ValueError("锚点几乎共线/重合，无法解出变换，请换两个相距更远的位号")
    a = (n * szw - sz.conjugate() * sw) / den
    b = (sw - a * sz) / n
    residuals = [abs(a * zi + b - wi) for zi, wi in zip(z, w)]
    return {
        "a": a,
        "b": b,
        "scale": abs(a),
        "rot_deg": math.degrees(cmath.phase(a)),
        "tx": b.real,
        "ty": b.imag,
        "residual_max_px": round(max(residuals), 3),
        "residual_rms_px": round(math.sqrt(sum(r * r for r in residuals) / n), 3),
        "n": n,
    }


def apply_similarity(db, snap, side="top", params=None,
                     image_wh=(3680, 2280)):
    """把相似变换应用到某一面所有元件的显示坐标与 ROI。

    相似变换是均匀缩放，因此 ROI 宽高按 scale 等比调整；小幅旋转不改变
    轴对齐检测框的宽高（只有整 90° 才需要交换，正式标定里另行处理）。
    """
    if not params:
        raise ValueError("缺少相似变换参数")
    restore(db, snap)
    a, b = params["a"], params["b"]
    scale = abs(a)
    n = 0
    for c in db.components:
        if c.side != side or not c.roi:
            continue
        x, y, w, h = snap[c.designator][0]
        cx, cy = x + w / 2.0, y + h / 2.0
        p = a * complex(cx, cy) + b
        nw, nh = w * scale, h * scale
        _clamp_roi(c, p.real - nw / 2.0, p.imag - nh / 2.0, nw, nh, image_wh)
        n += 1
    return {"applied": n, "scale": round(scale, 6),
            "rot_deg": round(params["rot_deg"], 3),
            "tx": round(params["tx"], 2), "ty": round(params["ty"], 2),
            "residual_max_px": params["residual_max_px"],
            "note": "两点锚点用于显示层对齐；正式放行仍需 ≥3 基准点标定。"}


def overrides_from(db, snap, side="top"):
    """把当前对齐结果转成可持久化的 overrides 字典。"""
    out = {}
    for des in snap:
        c = db.by_designator().get(des)
        if c is None or c.side != side or not c.roi:
            continue
        out[des] = {"roi": list(c.roi),
                    "pixel_x": c.pixel_x, "pixel_y": c.pixel_y}
    return out
