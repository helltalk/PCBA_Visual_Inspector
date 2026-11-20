"""坐标标定：仿射拟合、残差、共线拒绝、两级一致性、旋转坐标逆变换。"""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.coordinate_transform import (Fiducial, fit_transform, evaluate,  # noqa: E402
                                       AffineTransform, transform_from_scale_origin)
from core.image_registration import (CalibrationSet, Level1Calibration,  # noqa: E402
                                     consistency_check, make_reference_calibration,
                                     map_components, fit_side)
from core.component_db import ComponentDB  # noqa: E402
from gui.board_view import to_display, from_display  # noqa: E402


def main():
    # 造一个已知变换，反推基准点，再拟合回来
    truth = AffineTransform(16.7, 0.3, -0.2, -16.6, 207.7, 2238.0)
    xs = [(100, 50), (3000, 60), (120, 4200), (7200, 4900), (4200, 2400)]
    pts = []
    for i, (xm, ym) in enumerate(xs):
        u, v = truth.apply(xm * 0.0254, ym * 0.0254)
        pts.append(Fiducial(name=f"F{i + 1}", x_mm=xm * 0.0254,
                            y_mm=ym * 0.0254, u=u, v=v))
    t = fit_transform(pts, "affine")
    ev = evaluate(pts, t)
    assert ev["rms_px"] < 0.01 and ev["status"] == "OK", ev
    for f in pts:
        u, v = t.apply(f.x_mm, f.y_mm)
        assert math.hypot(u - f.u, v - f.v) < 0.01
    print(f"[仿射] 5 点最小二乘还原变换，RMS {ev['rms_px']} px：OK")

    # 共线点必须拒绝
    col = [Fiducial("A", 0, 0, 10, 20), Fiducial("B", 1, 1, 30, 40),
           Fiducial("C", 2, 2, 50, 60)]
    try:
        fit_transform(col, "affine")
        raise AssertionError("共线点应被拒绝")
    except ValueError:
        pass
    sim = fit_transform(col[:2], "similarity")
    assert sim is not None
    print("[护栏] 共线点拒绝 / 2 点相似变换可用：OK")

    # 逆变换与镜像识别
    bx, by = truth.inverse(*truth.apply(12.3, 45.6))
    assert abs(bx - 12.3) < 1e-9 and abs(by - 45.6) < 1e-9
    assert truth.mirrored()
    print("[几何] 逆变换 / Y 镜像识别：OK")

    # 旋转坐标正逆变换（4 个角度）
    w, h = 3680, 2280
    for k in range(4):
        for x, y in ((0, 0), (123, 456), (3679, 2279), (1000, 2000)):
            dx, dy = to_display(x, y, k, w, h)
            bx, by = from_display(dx, dy, k, w, h)
            assert (bx, by) == (x, y), (k, x, y, bx, by)
    print("[界面] 0/90/180/270° 显示坐标与原始坐标互逆：OK")

    # 四安装孔重算后的标定（verified=true）→ 440 个正面位号全部落在图内
    # 旧断言 `not cs.top.verified` 针对的是历史出厂示例标定，已被替换。
    pdir = ROOT / "projects" / "OTM500"
    db = ComponentDB.load(pdir / "components.json")
    cs = CalibrationSet.load(pdir / "calibration" / "calibration.json")
    assert cs.top.verified, "四安装孔标定应已通过验证（verified=true）"
    r = map_components(db, cs, "top", image_wh=(3680, 2280))
    assert r["mapped"] == 440 and not r["outside"]
    print("[真实映射] 440 正面位号全部落在 3680×2280 内（标定已验证）：OK")

    # 两级一致性
    cc = consistency_check(cs.top)
    assert cc["status"] == "OK"
    cs.top.level1.px_per_mm_x *= 1.12
    assert consistency_check(cs.top)["status"] == "WARN"
    print("[一致性] Level1/Level2 一致→OK，偏差 12%→WARN：OK")

    # 标定结果拟合后写入并标记已验证
    cal = CalibrationSet(model="T", top=cs.top)
    fit_side(cal.top, pts, "affine")
    assert cal.top.verified and len(cal.top.fiducials) == 5
    assert cal.top.evaluation["rms_px"] < 0.01
    print("[落盘] fit_side 写入基准点/残差/验证状态：OK")

    # 背面独立（不套用正面变换）
    assert not cs.bottom.transform
    print("[双面] 背面默认无独立标定，不套用正面参数：OK")
    print("CALIBRATION_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
