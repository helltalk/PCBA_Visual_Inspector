"""P0 CAD 真值 ROI 重建 + 偏差护栏回归测试。"""
from __future__ import annotations

import copy
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.component_db import Component  # noqa: E402
from core.coordinate_transform import AffineTransform  # noqa: E402
from core.image_registration import CalibrationSet, SideCalibration  # noqa: E402
from core.inspection_engine import cad_truth_guard  # noqa: E402
from core.roi_generator import RuleBook, generate_rois  # noqa: E402


def _cfg():
    return json.loads((ROOT / "config/system_config.json").read_text(encoding="utf-8"))


def _cal_set():
    # 1mm → 1px，Y 翻转并下沉 1000px，便于直接验证 CAD mm → 图像 px
    t = AffineTransform(a=1.0, b=0.0, c=0.0, d=-1.0, tx=0.0, ty=1000.0)
    cal = SideCalibration(side="top", transform=t.to_dict(), verified=True)
    return CalibrationSet(model="TEST", top=cal)


def test_pcblib_truth_dimensions_and_origin_policy():
    book = RuleBook()
    assert book.footprint_info("SOP_6").body_mm == (8.8, 6.4)
    assert book.footprint_info("SOP_4").body_mm == (5.08, 6.35)
    assert book.footprint_info("DBV6").body_mm == (1.753, 3.048)
    assert book.footprint_info("TQFN-32").body_mm == (5.0, 5.0)

    c1206 = book.footprint_info("C1206")
    assert c1206.origin_semantics == "pnp_is_footprint_origin"
    assert c1206.pad_center_mm == (1.7145, 0.0)
    assert c1206.cad_truth

    # 这几类已由真实图判决为 PnP=焊盘中心，不能做 pad_center 补偿
    for name in ("TQFN-32", "SOP_4", "XH-2", "JS-1391"):
        info = book.footprint_info(name)
        assert info.origin_semantics == "pnp_is_pad_center", (name, info)
    assert book.footprint_info("TQFN-32").pad_center_mm == (-2.5, 1.75)

    # 归一化碰撞的两种 SO8 封装都必须能命中各自的 PcbLib 真值
    assert book.footprint_info("SO-8_N").cad_truth
    assert book.footprint_info("SO8_N").cad_truth
    print("[配置] 4 个本体覆盖 / 3 个原点补偿 / SO8 碰撞不丢：OK")


def test_generate_rois_rebuilds_center_with_pad_center():
    cfg = _cfg()
    assert cfg["roi"].get("use_cad_truth") is True
    book = RuleBook()
    comps = [
        Component(designator="C240", side="top", footprint_pnp="C1206",
                  x_mm=100.0, y_mm=200.0, rotation=0.0),
        Component(designator="U26", side="top", footprint_pnp="TQFN-32",
                  x_mm=300.0, y_mm=300.0, rotation=0.0),
        Component(designator="U52", side="top", footprint_pnp="SOP_4",
                  x_mm=500.0, y_mm=400.0, rotation=180.0),
    ]
    db = types.SimpleNamespace(components=comps)
    st = generate_rois(db, _cal_set(), "top", book,
                       image_wh=(2000, 2000), cfg=cfg)
    assert st["cad_truth"] == 3, st

    by = {c.designator: c for c in comps}
    c = by["C240"]
    assert abs(c.pixel_x - 101.7145) < 0.01, c.pixel_x
    assert abs(c.pixel_y - 800.0) < 0.01, c.pixel_y
    assert c.roi_source == "CAD_PNP_PCBLIB"
    assert c.cad_center_px and abs(c.cad_center_px[0] - c.pixel_x) < 0.01

    u = by["U26"]
    assert abs(u.pixel_x - 300.0) < 0.01, "TQFN-32 不能做 pad_center 补偿"
    assert abs(u.pixel_y - 700.0) < 0.01

    s = by["U52"]
    assert abs(s.pixel_x - 500.0) < 0.01, "SOP_4 不能做 pad_center 补偿"
    assert abs(s.pixel_y - 600.0) < 0.01
    assert s.body_mm == (5.08, 6.35)
    print("[ROI] C1206 原点补偿 / TQFN/SOP4 不补偿 / CAD 中心落盘：OK")


def test_generate_rois_respects_disable_switch():
    cfg = copy.deepcopy(_cfg())
    cfg["roi"]["use_cad_truth"] = False
    c = Component(designator="C240", side="top", footprint_pnp="C1206",
                  x_mm=100.0, y_mm=200.0, rotation=0.0,
                  pixel_x=999.0, pixel_y=999.0)
    db = types.SimpleNamespace(components=[c])
    st = generate_rois(db, _cal_set(), "top", RuleBook(),
                       image_wh=(2000, 2000), cfg=cfg)
    assert st["cad_truth"] == 0
    assert c.pixel_x == 999.0 and c.pixel_y == 999.0
    assert c.roi_source == "LEGACY_PNP"
    print("[开关] use_cad_truth=false 保持旧中心并标记 LEGACY_PNP，可安全回退：OK")


def test_cad_truth_guard():
    c = Component(designator="U46", side="top", footprint_pnp="SOP_6",
                  pixel_x=100.0, pixel_y=100.0,
                  cad_center_px=(100.0, 100.0), roi_source="CAD_PNP_PCBLIB")
    p = {"valid": True, "dx_px": 20.0, "dy_px": 0.0}
    dev, hit = cad_truth_guard(c, p, True, 12.0)
    assert dev == 20.0 and hit, (dev, hit)

    p_small = {"valid": True, "dx_px": 5.0, "dy_px": 0.0}
    dev, hit = cad_truth_guard(c, p_small, True, 12.0)
    assert dev == 5.0 and not hit

    assert cad_truth_guard(c, p, False, 12.0) == (0.0, False)
    c.roi_source = "MANUAL"
    assert cad_truth_guard(c, p, True, 12.0) == (0.0, False)
    c.roi_source = "CAD_PNP_PCBLIB"
    c.cad_center_px = ()
    assert cad_truth_guard(c, p, True, 12.0) == (0.0, False)
    print("[护栏] 大偏差命中 / 小偏差放行 / 关闭或人工框不误触发：OK")


def test_cad_truth_deliverable():
    p = ROOT / "projects/OTM500/cad_truth.json"
    assert p.exists(), "cad_truth.json 未生成"
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["validation"]["pcblib_footprint_count"] == 54
    assert d["validation"]["pcblib_parse_error_count"] == 0
    assert d["validation"]["net_component_count"] == 569
    assert d["validation"]["net_count"] == 392
    assert d["validation"]["pnp_component_count"] == 569
    assert d["validation"]["component_binding_check"] == {"OK": 569}
    assert len(d["footprints"]) == 54
    assert len(d["components"]) == 569
    assert len(d["nets"]) == 392
    assert d["validation"]["body_override_count"] == 4
    assert d["validation"]["pad_center_compensated_footprints"] == [
        "C1206", "D0603", "R1206"]
    print("[交付物] 54 封装 / 569 位号 / 392 网络 / 569 绑定 OK：OK")


def main():
    test_pcblib_truth_dimensions_and_origin_policy()
    test_generate_rois_rebuilds_center_with_pad_center()
    test_generate_rois_respects_disable_switch()
    test_cad_truth_guard()
    test_cad_truth_deliverable()
    print("CAD_TRUTH_ROI_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
