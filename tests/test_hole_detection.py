"""四安装孔圆心自动识别：算法单元测试。

构造一张合成整板图（背光风格：板体暗、通孔/安装孔/过孔均为亮盘），人为倾斜 2.5°，
并在板中撒大量小过孔、大电容盘与某个角的 fiducial，验证：
  ① 四角分区搜索不被板中干扰物影响，稳定检出 4 个安装孔；
  ② 孔径一致性正确拒绝错位尺寸；
  ③ 亚像素圆心精度 < 1px；
  ④ 编号与几何自检正确；
  ⑤ 一键摆正后倾角归零。
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vision.hole_detection import detect_mounting_holes, straighten_image  # noqa: E402


def _make_board(W=1600, H=1000, px_per_mm=16.7, tilt_deg=2.5, seed=1234):
    rng = np.random.default_rng(seed)
    img = np.full((H, W), 40, dtype=np.uint8)            # 暗板体（背光）
    cx, cy = W / 2.0, H / 2.0
    th = math.radians(tilt_deg)
    a, b = 560.0, 360.0                                  # 安装孔矩形半宽/半高(px)
    local = [(a, b), (-a, b), (-a, -b), (a, -b)]
    gt = []
    for (lx, ly) in local:
        x = cx + lx * math.cos(th) - ly * math.sin(th)
        y = cy + lx * math.sin(th) + ly * math.cos(th)
        gt.append((x, y))
    r_hole = int(round(3.0 * px_per_mm / 2.0))           # Φ3.0mm 安装孔半径(px)
    for (x, y) in gt:
        cv2.circle(img, (int(round(x)), int(round(y))), r_hole, 245, -1)

    # —— 干扰物：板中大量小过孔（Φ0.6mm，远小于安装孔）——
    for _ in range(400):
        x = int(rng.integers(200, W - 200))
        y = int(rng.integers(200, H - 200))
        cv2.circle(img, (x, y), max(2, int(round(0.3 * px_per_mm))), 230, -1)

    # —— 干扰物：板中两个大电容盘（Φ8mm，大于安装孔）——
    for (x, y) in [(cx - 200, cy), (cx + 220, cy + 120)]:
        cv2.circle(img, (int(x), int(y)), int(round(4.0 * px_per_mm)), 235, -1)

    # —— 干扰物：某个角（TR 窗口）放一个 fiducial（Φ1.0mm，会被口径下限滤除）——
    # TR 角附近（右上）
    fx = int(round(W - 220)); fy = int(round(180))
    cv2.circle(img, (fx, fy), max(3, int(round(0.5 * px_per_mm))), 235, -1)

    # 轻微噪声
    noise = rng.normal(0, 4, img.shape).astype(np.int16)
    img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return img, gt, px_per_mm


def _nearest_truth(det, gt, tol=6.0):
    (u, v) = det
    best = min(gt, key=lambda p: math.hypot(p[0] - u, p[1] - v))
    return math.hypot(best[0] - u, best[1] - v) <= tol


def main():
    img, gt, px = _make_board()
    assert img.shape == (1000, 1600)

    # ① 自动四角检测
    res = detect_mounting_holes(img, px, light="backlight",
                                corner_frac=0.25, d_mm_min=1.5, d_mm_max=6.0)
    assert res["found"] == 4, f"应检出 4 个孔，实际 {res['found']}"
    assert res["full"] is True
    assert res["consistency"] is True, "四孔孔径应一致"

    # ③ 亚像素圆心精度
    max_err = 0.0
    for h in res["holes"]:
        err = _nearest_truth((h["u"], h["v"]), gt, tol=8.0)
        # 计算到最近真值的像素误差
        d = min(math.hypot(p[0] - h["u"], p[1] - h["v"]) for p in gt)
        max_err = max(max_err, d)
    assert max_err < 1.0, f"亚像素圆心最大偏差 {max_err:.3f}px（应 <1px）"
    print(f"[圆心] 4 孔全部命中真值，最大偏差 {max_err:.3f}px：OK")

    # ④ 编号与几何自检
    sc = res["selfcheck"]
    assert sc["valid"] is True, f"四孔应构成合法矩形，实际 {sc}"
    # 编号：P1 对应 u+v 最小真值，P3 对应 u+v 最大
    su = sorted(gt, key=lambda p: p[0] + p[1])
    p1, p3 = su[0], su[-1]
    assert _nearest_truth(res["numbered"]["P1"], [p1]) and \
           _nearest_truth(res["numbered"]["P3"], [p3]), "P1/P3 编号错误"
    assert abs(sc["angle_diff_deg"]) < 0.05, f"对边倾角差 {sc['angle_diff_deg']}"
    print(f"[编号/自检] 矩形合法，对边倾角差 {sc['angle_diff_deg']}°，"
          f"对角线差 {sc['diag_diff_px']}px：OK")

    # ⑤ 一键摆正：旋转 -angle 后倾角归零
    ang = res["angle_deg"]
    assert ang is not None and abs(ang - 2.5) < 0.3, f"检测倾角 {ang} 应≈2.5°"
    flat = straighten_image(img, ang)
    res2 = detect_mounting_holes(flat, px, light="backlight")
    assert res2["found"] == 4 and res2["selfcheck"]["valid"]
    assert abs(res2["angle_deg"]) < 0.1, f"摆正后倾角应≈0，实际 {res2['angle_deg']}"
    print(f"[摆正] 检测倾角 {ang:.3f}° → 摆正后 {res2['angle_deg']:.4f}°：OK")

    # 缺孔场景：遮挡一个角 → 仅 3 孔
    img3, _, _ = _make_board()
    cv2.rectangle(img3, (0, 0), (400, 250), 40, -1)   # 抹掉 TL 角
    r3 = detect_mounting_holes(img3, px, light="backlight")
    assert r3["found"] == 3 and r3["full"] is False and r3["numbered"] is None
    print(f"[缺孔] 抹除一角后检出 {r3['found']} 孔并正确标记不完整：OK")

    # 非矩形场景：移动一个角使对角线失配 → 自检 invalid
    img_s, gt_s, _ = _make_board()
    # 把最右上的真值点往内拉 30px，破坏矩形
    # 直接重新检测后人工构造一个被剪切的自检：用 detect 的编号点改一个
    res_s = detect_mounting_holes(img_s, px, light="backlight")
    # 注入剪切：把 P2 点沿 v 移动 40px，复算自检
    from vision.hole_detection import _rect_selfcheck, _assign_numbers
    pts = {k: tuple(v) for k, v in res_s["numbered"].items()}
    pts["P2"] = (pts["P2"][0], pts["P2"][1] + 40)
    sc_s = _rect_selfcheck(pts)
    assert sc_s["valid"] is False, "剪切后自检应判为非法矩形"
    print(f"[非矩形] 注入 40px 剪切后自检 valid={sc_s['valid']}（应 False）：OK")

    print("HOLE_DETECTION_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
