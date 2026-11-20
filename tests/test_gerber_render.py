"""Gerber 状态机回归：防止 G36/G37 区域桥接伪影复发。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.gerber_render import parse_gerber, render_geometry  # noqa: E402

GTO = Path(
    r"E:\AI应用\PCBA\Project Outputs for OTM_500_Data acquisition"
    r"\Project Outputs for OTM_500_Data acquisition\Data acquisition.GTO"
)
REPORT_JSON = (ROOT / "reports" / "Altium输出目录评估_20261110"
               / "gto_ncc_recalc.json")
CAL_PATH = ROOT / "projects" / "OTM500" / "calibration" / "calibration.json"


def _max_component_width(mask: np.ndarray) -> int:
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(
        (mask > 0).astype(np.uint8), 8)
    if n <= 1:
        return 0
    return int(np.max(stats[1:, cv2.CC_STAT_WIDTH]))


def test_region_contours_are_independent():
    """两个独立 G36/G37 区域之间不得出现任何连线。

    旧一次性脚本在 G36 后先把“上一个点”追加进 rp，使每个区域首顶点变成
    上一区域末点；fillPoly 闭合后就产生跨板蓝线。这个测试直接锁死该 bug。
    """
    text = """%FSLAX25Y25*%
%MOIN*%
G01*
%ADD10C,0.005*%
G36*
X10000Y10000D02*
X20000D01*
Y20000D01*
X10000D01*
Y10000D01*
D02*
G37*
G36*
X50000Y10000D02*
X60000D01*
Y20000D01*
X50000D01*
Y10000D01*
D02*
G37*
M02*
"""
    geom = parse_gerber(text)
    summary = geom.summary()
    assert summary["regions"] == 2, summary
    assert summary["contours"] == 2, summary

    mask, stats = render_geometry(geom, 700, 300,
                                  lambda x, y: (x * 1000.0, y * 1000.0))
    assert mask[150, 150] > 0, "左矩形未渲染"
    assert mask[150, 550] > 0, "右矩形未渲染"
    assert mask[150, 350] == 0, "两个区域之间出现桥接伪影"
    assert _max_component_width(mask) < 200, _max_component_width(mask)
    assert stats.geometry["contours"] == 2
    print("[Gerber] 两个 G36/G37 区域各自闭合、无跨区域连线：OK")


def test_modal_coordinates_and_bare_move():
    """D01/D02 是模态的；X/Y 可省略；裸 D02 只收笔不画线；D>=10 仅选 aperture。"""
    text = """%FSLAX25Y25*%
%MOIN*%
G01*
%ADD10C,0.01*%
D10*
X10000Y10000D02*
X20000D01*
Y20000D01*
D02*
X30000Y20000D01*
M02*
"""
    geom = parse_gerber(text)
    assert len(geom.segments) == 3, [s.points for s in geom.segments]
    assert all(s.aperture == 10 for s in geom.segments)
    first = geom.segments[0].points
    second = geom.segments[1].points
    third = geom.segments[2].points
    assert first[0] == (0.1, 0.1) and first[-1] == (0.2, 0.1), first
    assert second[0] == (0.2, 0.1) and second[-1] == (0.2, 0.2), second
    # 裸 D02 之后线段必须从收笔点重新起笔，而不是画一条零位移段
    assert third[0] == (0.2, 0.2) and third[-1] == (0.3, 0.2), third
    print("[Gerber] 模态 D / 省略坐标 / 裸 D02 / D10 选 aperture：OK")


def test_arc_with_ij_offsets():
    """G03 圆弧用 I/J 相对圆心采样，不能退化成直线。"""
    text = """%FSLAX25Y25*%
%MOIN*%
G75*
G01*
%ADD10C,0.005*%
X10000Y10000D02*
G03X20000Y20000I0J10000D01*
M02*
"""
    geom = parse_gerber(text)
    assert geom.arcs == 1, geom.summary()
    seg = geom.segments[0]
    assert len(seg.points) > 8, len(seg.points)
    assert abs(seg.points[0][0] - 0.1) < 1e-9
    assert abs(seg.points[-1][0] - 0.2) < 1e-9
    assert abs(seg.points[-1][1] - 0.2) < 1e-9
    # 圆心 (0.1,0.2)、半径 0.1：弧上点应满足圆方程
    for px, py in seg.points:
        assert abs((px - 0.1) ** 2 + (py - 0.2) ** 2 - 0.01) < 1e-6
    print("[Gerber] G03 + I/J 圆弧采样：OK")


def test_real_gto_clean_render_has_no_full_board_component():
    """真实 GTO 的干净渲染不得再出现跨板连通域（若源文件存在）。"""
    if not GTO.exists() or not CAL_PATH.exists():
        print("[Gerber] 外部 GTO / 标定文件不存在，跳过真实数据回归")
        return
    cal = json.loads(CAL_PATH.read_text(encoding="utf-8"))
    a, b, c, d, tx, ty = cal["top"]["transform"]["params"]

    def to_px(x_inch, y_inch):
        x_mm, y_mm = x_inch * 25.4, y_inch * 25.4
        return a * x_mm + c * y_mm + tx, b * x_mm + d * y_mm + ty

    geom = parse_gerber(GTO)
    assert geom.summary()["regions"] == 2574, geom.summary()
    assert geom.summary()["contours"] == 2574, geom.summary()
    assert geom.summary()["warnings"] == [], geom.summary()
    mask, stats = render_geometry(geom, 3680, 2280, to_px)
    max_w = _max_component_width(mask)
    assert max_w < 400, f"仍存在跨板连通域，最大宽度 {max_w}px"
    assert 0.07 < stats.ink_ratio < 0.10, stats.ink_ratio
    print(f"[Gerber] 真实 GTO 干净渲染最大连通域宽 {max_w}px、墨占比 "
          f"{stats.ink_ratio:.2%}：OK")


def test_gto_ncc_report_conclusions():
    """审计 JSON 的结论必须仍然成立（若已生成）。"""
    if not REPORT_JSON.exists():
        print("[Gerber] gto_ncc_recalc.json 不存在，跳过报告一致性回归")
        return
    d = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    art = d["artifact_analysis"]
    assert art["legacy"]["largest_width_px"] > 3000, art["legacy"]
    assert art["clean"]["largest_width_px"] < 400, art["clean"]
    assert art["clean"]["max_component_width_px"] < 400, art["clean"]
    assert art["old_only_ink_pixels_removed"] > 100000, art
    summary = d["correlation"]["summary"]
    assert (summary["clean_gto_x_current_mean"]
            < summary["clean_reference_x_current_mean"]), summary
    assert d["orientation_gain"]["max_clean_gain"] < 0.15, d["orientation_gain"]
    assert d["conclusion"]["blue_lines"].find("渲染伪影") >= 0
    print("[Gerber] 蓝线伪影量化 / 丝印提权不可行结论一致：OK")


if __name__ == "__main__":
    test_region_contours_are_independent()
    test_modal_coordinates_and_bare_move()
    test_arc_with_ij_offsets()
    test_real_gto_clean_render_has_no_full_board_component()
    test_gto_ncc_report_conclusions()
    print("GERBER_RENDER_OK")
