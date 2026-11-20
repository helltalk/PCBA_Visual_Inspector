"""ROI 回写 + 小器件自适应 margin 回归测试。

覆盖：
  1) _snap_component_roi：检测有效且置信度≥0.5 时，把 c.roi 中心移到检测到的真实元件中心；
     置信度不足或无效则不回写。
  2) generate_rois：小器件（本体最大边 ≤ small_body_mm_max=2.0）使用 small_margin_ratio(1.5)，
     大器件使用全局 margin_ratio(1.4)。
  3) inspection_rules.json 的 missing.search_margin_ratio == 1.0（检测搜索窗放大）。
  4) 合成整检：golden 元件在标称位、current 元件平移 (dx,dy) 后，run_inspection 后
     c.pixel_x/y 与 c.roi 中心应吸附到平移后的真实位置（误差 < 2px）。
"""
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import cv2

from core import inspection_engine as ie
from core.roi_generator import generate_rois
from core.component_db import Component
from core.image_registration import CalibrationSet, SideCalibration
from core.coordinate_transform import AffineTransform


def _cfg():
    return json.loads(open("config/system_config.json", encoding="utf-8").read())


def _rules():
    return json.loads(open("config/inspection_rules.json", encoding="utf-8").read())


# ── 1) _snap_component_roi 单元 ─────────────────────────────────────────────
def test_snap_moves_roi_to_detection():
    cfg = _cfg()
    c = Component(designator="R1", side="top", footprint_pnp="R0402",
                  pixel_x=150.0, pixel_y=100.0, rotation=0,
                  body_mm=(1.0, 0.5))
    # 检测到的偏移：真实元件在标称 +(+9, -6) px 处
    p = {"valid": True, "confidence": 0.92, "dx_px": 9.0, "dy_px": -6.0,
         "dx_mm": 0.54, "dy_mm": -0.36}
    sx = sy = 16.69
    out = ie._snap_component_roi(c, p, cfg["roi"], sx, sy, (3680, 2280))
    assert out is not None
    cx, cy = out
    assert abs(cx - 159.0) < 1e-6, cx
    assert abs(cy - 94.0) < 1e-6, cy
    # 中心对齐：roi 中心应等于 pixel 中心（四舍五入引入 ≤0.01px，放宽容忍度）
    x, y, w, h = c.roi
    assert abs((x + w / 2) - cx) < 0.05
    assert abs((y + h / 2) - cy) < 0.05
    # 小器件用了 small_margin(1.5)：rw ≈ 1.0*1.5*16.69 = 25.0
    assert abs(w - 25.0) < 0.6, w


def test_snap_skipped_when_low_confidence():
    cfg = _cfg()
    c = Component(designator="R2", side="top", footprint_pnp="R0402",
                  pixel_x=150.0, pixel_y=100.0, rotation=0, body_mm=(1.0, 0.5))
    p = {"valid": True, "confidence": 0.3, "dx_px": 9.0, "dy_px": -6.0}
    out = ie._snap_component_roi(c, p, cfg["roi"], 16.69, 16.69, (3680, 2280))
    assert out is None
    # 未改动
    assert c.pixel_x == 150.0 and c.pixel_y == 100.0
    assert c.roi == ()


def test_snap_skipped_when_invalid():
    cfg = _cfg()
    c = Component(designator="R3", side="top", footprint_pnp="R0402",
                  pixel_x=150.0, pixel_y=100.0, rotation=0, body_mm=(1.0, 0.5))
    p = {"valid": False, "confidence": 0.0}
    out = ie._snap_component_roi(c, p, cfg["roi"], 16.69, 16.69, (3680, 2280))
    assert out is None


# ── 2) generate_rois 自适应 margin ─────────────────────────────────────────
def _cal_set():
    t = AffineTransform(a=16.69, b=0.0, c=0.0, d=-16.69, tx=0.0, ty=0.0)
    cal = SideCalibration(side="top", transform=t.to_dict(), verified=True)
    return CalibrationSet(model="TEST", top=cal)


def test_adaptive_margin_small_vs_large():
    cfg = _cfg()
    # 用 IMPERIAL 代码确保本体尺寸已知：0402→(1.0,0.5) 小，2512→(6.4,3.2) 大
    small = Component(designator="R1", side="top", footprint_pnp="R0402",
                      pixel_x=500.0, pixel_y=500.0, rotation=0)
    large = Component(designator="U1", side="top", footprint_pnp="R2512",
                      pixel_x=1000.0, pixel_y=1000.0, rotation=0)
    db = types.SimpleNamespace(components=[small, large])
    generate_rois(db, _cal_set(), side="top", cfg=cfg, image_wh=(3680, 2280))

    # 小器件（本体最大边 ≤ 2.0）应走 small_margin_ratio(1.5)
    sx = sy = 16.69
    expected_small = small.body_mm[0] * 1.5 * sx
    x, y, w, h = small.roi
    assert abs(w - expected_small) < 0.6, (w, expected_small)
    # 同时确认它没有走全局 1.4（1.5 > 1.4，框应更大）
    assert w > small.body_mm[0] * 1.4 * sx - 0.5

    # 大器件（本体最大边 > 2.0）应走全局 margin_ratio(1.4)
    expected_large = large.body_mm[0] * 1.4 * sx
    x2, y2, w2, h2 = large.roi
    assert abs(w2 - expected_large) < 1.0, (w2, expected_large)


# ── 3) search_margin_ratio 已放大 ───────────────────────────────────────────
def test_search_margin_ratio():
    rules = _rules()
    assert rules["missing"]["search_margin_ratio"] == 1.0


# ── 4) 合成整检：框吸附到平移后真实位置 ────────────────────────────────────
def _draw_component(img, cx, cy, w=24, h=12):
    cv2.rectangle(img, (cx - w // 2, cy - h // 2), (cx + w // 2, cy + h // 2),
                  (200, 200, 200), -1)
    cv2.rectangle(img, (cx - w // 4, cy - h // 4), (cx + w // 4, cy + h // 4),
                  (80, 80, 80), -1)
    return img


def test_run_inspection_snaps_to_shifted_component():
    W, H = 400, 300
    golden = np.full((H, W, 3), 90, np.uint8)
    current = np.full((H, W, 3), 90, np.uint8)
    nom = (150, 100)
    shift = (9, -6)  # current 元件相对标称平移
    _draw_component(golden, *nom)
    _draw_component(current, nom[0] + shift[0], nom[1] + shift[1])

    c = Component(designator="R1", side="top", footprint_pnp="R0402",
                  cad_x=10.0, cad_y=10.0, rotation=0,
                  pixel_x=float(nom[0]), pixel_y=float(nom[1]),
                  body_mm=(1.0, 0.5), family="CHIP_0402", symmetry_deg=180,
                  tol_pos_mm=0.10, tol_ang_deg=3.0)
    db = types.SimpleNamespace(model="TEST", components=[c])
    cal = _cal_set()
    # 先生成 ROI（与真实流程一致：标定点 → 本体尺寸 → 框）
    generate_rois(db, cal, side="top", cfg=_cfg(), image_wh=(W, H))
    assert c.roi, "ROI 未生成"

    res = ie.run_inspection(golden, current, db, cal, side="top",
                            cfg=_cfg(), rules=_rules(),
                            image_wh=(W, H), save_crops=False,
                            auto_align=False, current_path="", golden_path="")
    # 检测成功 → 框应吸附到平移后真实位置
    assert res.items, "无检验结果"
    it = res.items[0]
    assert abs(it.pixel_x - (nom[0] + shift[0])) < 2.0, it.pixel_x
    assert abs(it.pixel_y - (nom[1] + shift[1])) < 2.0, it.pixel_y
    # 组件对象本身也被回写（board_view 显示据此刷新）
    assert abs(c.pixel_x - (nom[0] + shift[0])) < 2.0, c.pixel_x
    assert abs(c.pixel_y - (nom[1] + shift[1])) < 2.0, c.pixel_y
    # roi 中心对齐 pixel 中心（四舍五入引入 ≤0.01px，放宽容忍度）
    rx, ry, rw, rh = c.roi
    assert abs((rx + rw / 2) - c.pixel_x) < 0.05
    assert abs((ry + rh / 2) - c.pixel_y) < 0.05


if __name__ == "__main__":
    test_snap_moves_roi_to_detection()
    test_snap_skipped_when_low_confidence()
    test_snap_skipped_when_invalid()
    test_adaptive_margin_small_vs_large()
    test_search_margin_ratio()
    test_run_inspection_snaps_to_shifted_component()
    print("ROI_SNAP_OK")
