"""P1 焊盘相对位移判据回归：真值、布局自洽、双方向判决、回退与开关。

关键回归点：
  1. .PcbLib 逐焊盘真值已固化，TQFN-32 必须是 32 信号脚（不是 58 pad、不是网表 53）；
  2. 焊盘布局与 P0 cad_center_px 严格同口径（原点语义 A/B 都正确）；
  3. 本体与焊盘**同移** → PASS + 局部对位残差（U46 真实案例）；
  4. 只有**本体**移动、焊盘不动 → 仍然 FAIL，P1 不得变成"免死金牌"；
  5. 细脚距搜索半径自动 ≤0.45×脚距，防止 QFN 锁到相邻脚；
  6. 证据不足 / 开关关闭 → 静默回退 v0.4 本体判据。
"""
from __future__ import annotations

import copy
import csv
import json
import math
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import pad_reference  # noqa: E402
from core.component_db import Component, ComponentDB  # noqa: E402
from core.coordinate_transform import AffineTransform  # noqa: E402
from core.image_registration import CalibrationSet, SideCalibration  # noqa: E402
from core.inspection_engine import ItemResult, run_inspection  # noqa: E402
from core.paths import config_path  # noqa: E402
from core.roi_generator import RuleBook, generate_rois  # noqa: E402

CFG = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
RULES = json.loads(config_path("inspection_rules.json").read_text(encoding="utf-8"))
PAD_CFG = CFG["pad_reference"]
BOOK = RuleBook()
REAL_GOLDEN = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
REAL_CURRENT = ROOT / "tmp" / "_aligned_probe.npy"


def _cfg(enabled=True):
    c = copy.deepcopy(CFG)
    c["pad_reference"]["enabled"] = enabled
    return c


def _cal_set():
    # 20 px/mm、Y 镜像：1mm CAD 向上 = 图像向上 20px
    t = AffineTransform(a=20.0, b=0.0, c=0.0, d=-20.0, tx=0.0, ty=500.0)
    cal = SideCalibration(side="top", transform=t.to_dict(), verified=True)
    return CalibrationSet(model="TEST", top=cal), t


def _db():
    comps = [Component(
        designator="U90", side="top", layer="TopLayer",
        footprint_pnp="SOP 6", footprint_bom="SOP 6",
        x_mm=10.0, y_mm=10.0, rotation=0.0,
    )]
    return ComponentDB(model="TEST", components=comps)


def _draw_pair(c, layout, body_shift, pads_shift, wh=(800, 600)):
    """标准图 + 待检图：本体/焊盘可独立平移，用来构造同移与真贴偏两种板。"""
    W, H = wh
    g = np.full((H, W, 3), (60, 100, 72), np.uint8)
    cur = np.full((H, W, 3), (60, 100, 72), np.uint8)
    cx, cy = int(round(c.pixel_x)), int(round(c.pixel_y))
    bw, bh = int(c.body_mm[0] * 20 / 2), int(c.body_mm[1] * 20 / 2)

    def draw(img, dx, dy, pdx, pdy):
        for s in layout.pads:
            x, y = int(round(s.u_px + pdx)), int(round(s.v_px + pdy))
            hw, hh = max(2, int(s.w_px / 2)), max(2, int(s.h_px / 2))
            cv2.rectangle(img, (x - hw, y - hh), (x + hw, y + hh),
                          (215, 215, 215), -1)
        bx, by = cx + dx, cy + dy
        cv2.rectangle(img, (bx - bw, by - bh), (bx + bw, by + bh),
                      (28, 30, 38), -1)
        # 本体必须有纹理：纯色块的模板标准差 <1，position_detection 会按
        # 「无可匹配纹理」拒绝给偏移数值，合成对照就走不到偏移判据。
        for k in range(7):
            v = 45 + k * 22
            x0 = bx - bw + 14 + k * 22
            cv2.rectangle(img, (x0, by - bh + 12), (x0 + 10, by + bh - 12),
                          (v, v + 2, min(255, v + 8)), -1)
        cv2.circle(img, (bx - bw + 24, by - bh + 24), 8, (225, 225, 225), -1)

    draw(g, 0, 0, 0, 0)
    draw(cur, body_shift[0], body_shift[1], pads_shift[0], pads_shift[1])
    return g, cur


def _inspect(g, cur, db, cs, enabled):
    return run_inspection(
        g, cur, db, cs, "top", book=BOOK, cfg=_cfg(enabled), rules=RULES,
        out_dir=str(ROOT / "tmp" / f"p1_test_{'on' if enabled else 'off'}"),
        auto_align=False, save_crops=False, image_wh=(800, 600))


def test_pad_truth_integrity():
    lib = json.loads((ROOT / "config/footprint_library.json").read_text(
        encoding="utf-8"))
    truth = lib["pcblib_truth"]
    fps = truth["footprints"]
    assert truth.get("pad_truth_version") == "pad-truth-0.1.0"
    assert len(fps) == 54
    total = sum(len(v.get("signal_pads") or ()) for v in fps.values())
    assert total == 403, total
    tqfn = fps["TQFN-32"]
    assert tqfn["pad_count"] == 58
    assert len(tqfn["signal_pads"]) == 32, "32 信号脚 + 25 散热过孔 + 1 中心焊盘"
    assert tqfn["thermal_via_count"] == 25
    assert len(fps["SOP 6"]["signal_pads"]) == 6
    fp_signal = BOOK.footprint_info("SOP 6").signal_pads
    assert fp_signal and len(fp_signal) == 6
    assert len(BOOK.footprint_info("TQFN-32").signal_pads) == 32
    print(f"[真值] 54 封装 / {total} 信号焊盘 / TQFN-32=32 脚（58 pad 不误算）：OK")


def test_pad_layout_matches_p0_cad_center():
    cs, t = _cal_set()
    for fp, x, y, rot in (("SOP 6", 10.0, 10.0, 0.0),
                          ("C1206", 12.0, 9.0, 0.0),
                          ("SOP 4", 8.0, 8.0, 180.0),
                          ("TQFN-32", 5.0, 7.0, 90.0)):
        db = ComponentDB(model="TEST", components=[Component(
            designator="X1", side="top", footprint_pnp=fp,
            x_mm=x, y_mm=y, rotation=rot)])
        generate_rois(db, cs, "top", BOOK, image_wh=(800, 600), cfg=CFG)
        c = db.components[0]
        layout = pad_reference.pad_layout(c, BOOK, t, PAD_CFG, (800, 600))
        assert layout.pads, fp
        # P1 焊盘阵列中心必须与 P0 的 cad_center_px 同口径
        assert layout.center_px == tuple(c.cad_center_px), (fp, layout, c)
        # 原点语义 A：C1206 的 PnP 是封装原点，焊盘应整体平移 pad_center
        if fp == "C1206":
            expected = t.apply(x + 1.7145, y)
            assert abs(layout.center_px[0] - expected[0]) < 0.02
        # 旋转 180/90 后焊盘必须真的转过去
        if rot == 180.0:
            u0 = t.apply(x, y)[0]
            us = [s.u_px for s in layout.pads]
            assert abs((min(us) + max(us)) / 2 - u0) < 0.02
    print("[布局] A/B 原点语义 + rotation + 四孔标定，与 P0 CAD 中心自洽：OK")


def test_synthetic_common_shift_is_passed():
    """本体与焊盘同移 10px（0.5mm）→ P1 必须判 PASS，P0 会误判 FAIL。"""
    cs, t = _cal_set()
    db = _db()
    generate_rois(db, cs, "top", BOOK, image_wh=(800, 600), cfg=CFG)
    c = db.components[0]
    layout = pad_reference.pad_layout(c, BOOK, t, PAD_CFG, (800, 600))
    g, cur = _draw_pair(c, layout, (0, 10), (0, 10))

    ps = pad_reference.measure_pad_shift(
        pad_reference.gradient_magnitude(g),
        pad_reference.gradient_magnitude(cur), layout, PAD_CFG)
    assert ps.valid, ps
    assert abs(ps.dy_px - 10) < 1.5, (ps.dy_px, ps.reason)
    assert pad_reference.has_authority(layout, ps, PAD_CFG)
    assert pad_reference.relative_displacement(
        0.0, 10.0, ps, (1 / 20, 1 / 20))[2] < 0.12

    off = _inspect(g, cur, _rebuilt_db(cs), cs, False)
    on = _inspect(g, cur, _rebuilt_db(cs), cs, True)
    a = on.items[0]
    assert a.pad_reference_used, (a.verdict, a.pad_reference_reason)
    assert a.pad_relative_dist_mm < 0.12, a
    assert a.verdict == "PASS", (a.verdict, a.reason, a.notes)
    assert off.items[0].verdict != "PASS", (off.items[0].verdict, off.items[0].reason)
    print(f"[同移] 本体+焊盘同移 10px：P0 {off.items[0].verdict} → "
          f"P1 {a.verdict}，相对 {a.pad_relative_dist_mm:.3f}mm：OK")


def _rebuilt_db(cs):
    db = _db()
    generate_rois(db, cs, "top", BOOK, image_wh=(800, 600), cfg=CFG)
    return db


def test_synthetic_body_only_shift_is_rejected():
    """只有本体偏 10px、焊盘原位 → P1 不得放行（不能变成免死金牌）。"""
    cs, t = _cal_set()
    db = _db()
    generate_rois(db, cs, "top", BOOK, image_wh=(800, 600), cfg=CFG)
    c = db.components[0]
    layout = pad_reference.pad_layout(c, BOOK, t, PAD_CFG, (800, 600))
    g, cur = _draw_pair(c, layout, (0, 10), (0, 0))
    on = _inspect(g, cur, _rebuilt_db(cs), cs, True)
    a = on.items[0]
    assert a.pad_reference_used, (a.verdict, a.pad_reference_reason)
    assert a.pad_relative_dist_mm > 0.4, a  # 10px / 20px/mm = 0.5mm
    assert a.verdict in ("FAIL", "REVIEW"), (a.verdict, a.reason)
    print(f"[真偏] 仅本体偏 10px、焊盘原位：P1 {a.verdict}，"
          f"相对 {a.pad_relative_dist_mm:.3f}mm，未误放行：OK")


def test_pitch_cap_and_consensus():
    """QFN 脚距 8.5px 时搜索半径必须 ≤0.45×脚距；U42 单脚离群不得废掉整颗。"""
    cs, t = _cal_set()
    for fp, x, y in (("TQFN-32", 5.0, 5.0), ("SOP 6", 10.0, 10.0)):
        c = Component(designator="X2", side="top", footprint_pnp=fp,
                      x_mm=x, y_mm=y)
        layout = pad_reference.pad_layout(c, BOOK, t, PAD_CFG, (800, 600))
        pitch = pad_reference._min_pitch_px(layout)
        assert pitch > 0
        g = np.full((600, 800, 3), (60, 100, 72), np.uint8)
        ps = pad_reference.measure_pad_shift(
            pad_reference.gradient_magnitude(g),
            pad_reference.gradient_magnitude(g.copy()), layout, PAD_CFG)
        assert ps.min_pitch_px > 0 and ps.search_px > 0, ps
        assert ps.search_px <= max(PAD_CFG["pad_min_search_px"],
                                   0.45 * pitch) + 1e-6, (fp, ps.search_px, pitch)
        print(f"[脚距] {fp}: 最小脚距 {pitch:.1f}px → 搜索 ±{ps.search_px:.1f}px：OK")

    # 真实 U42：6 脚里 1 脚离群，仍应形成 5 脚一致簇并取得权威
    if not (REAL_GOLDEN.is_file() and REAL_CURRENT.is_file()):
        print("[一致簇] 真实图不可用，跳过")
        return
    from core.imutil import imread
    g, cur = imread(REAL_GOLDEN), np.load(REAL_CURRENT)
    real_cs = CalibrationSet.load(
        ROOT / "projects/OTM500/calibration/calibration.json")
    db = ComponentDB.load(ROOT / "projects/OTM500/components.json")
    c = db.by_designator()["U42"]
    t2 = AffineTransform.from_dict(real_cs.top.transform)
    layout = pad_reference.pad_layout(c, BOOK, t2, PAD_CFG,
                                      (g.shape[1], g.shape[0]))
    ps = pad_reference.measure_pad_shift(
        pad_reference.gradient_magnitude(g),
        pad_reference.gradient_magnitude(cur), layout, PAD_CFG)
    assert ps.valid, ps
    assert ps.consensus_pads >= 5 and ps.outlier_pads >= 1, ps
    assert pad_reference.has_authority(layout, ps, PAD_CFG)
    print(f"[一致簇] 真实 U42：{ps.consensus_pads} 脚一致 / "
          f"{ps.outlier_pads} 脚离群 → still authoritative：OK")


def test_real_u46_and_u26_common_shift():
    """真实板 0010→0016：U46 本体假偏 ~10px，必须被焊盘同移解释掉。"""
    if not (REAL_GOLDEN.is_file() and REAL_CURRENT.is_file()):
        print("[真实板] 图像不可用，跳过")
        return
    from core.imutil import imread
    g, cur = imread(REAL_GOLDEN), np.load(REAL_CURRENT)
    cs = CalibrationSet.load(
        ROOT / "projects/OTM500/calibration/calibration.json")
    db = ComponentDB.load(ROOT / "projects/OTM500/components.json")
    book = BOOK
    t = AffineTransform.from_dict(cs.top.transform)
    g_grad, c_grad = (pad_reference.gradient_magnitude(g),
                      pad_reference.gradient_magnitude(cur))
    results = {}
    for des in ("U46", "U26", "U27", "U28", "U29", "U42", "U52"):
        c = db.by_designator()[des]
        layout = pad_reference.pad_layout(c, book, t, PAD_CFG,
                                          (g.shape[1], g.shape[0]))
        ps = pad_reference.measure_pad_shift(g_grad, c_grad, layout, PAD_CFG)
        assert ps.valid, (des, ps.reason)
        assert pad_reference.has_authority(layout, ps, PAD_CFG), des
        results[des] = ps
    u46 = results["U46"]
    # 真实 U46：本体 dy≈-10px、焊盘 dy≈-9.6px，相对远小于 P0 的表观 0.6mm
    assert abs(u46.dy_px) > 6, u46
    assert abs(abs(u46.dy_px) - 10) < 4, u46
    for des, ps in results.items():
        assert ps.ncc >= PAD_CFG["pad_ncc_min"], (des, ps.ncc)
    print("[真实板] U46/U26~U29/U42/U52 七颗均取得 P1 权威；"
          f"U46 焊盘同移 ({u46.dx_px:+.1f},{u46.dy_px:+.1f})px、"
          f"NCC {u46.ncc:.2f}：OK")


def test_report_exposes_p1_audit():
    """CSV/XLSX/PDF/JSON 必须把 P1 的测量、权威、相对位移和掩码状态写清楚。"""
    cs, t = _cal_set()
    layout_db = _rebuilt_db(cs)
    c = layout_db.components[0]
    layout = pad_reference.pad_layout(c, BOOK, t, PAD_CFG, (800, 600))
    g, cur = _draw_pair(c, layout, (0, 10), (0, 10))
    on = _inspect(g, cur, layout_db, cs, True)
    a = on.items[0]
    assert a.pad_reference_used and isinstance(a.body_mask_used, bool)

    from core.report import _HEADERS, export_csv, export_excel, export_pdf
    assert len(_HEADERS) == 29
    report_res = copy.deepcopy(on)
    # 反向用例：灰度总闸经 P1 证据回退，报告必须同时保留灰度原值与来源
    overridden = copy.deepcopy(report_res.items[0])
    overridden.designator = "U99"
    overridden.gray_confidence = 0.37
    overridden.confidence = 0.81
    overridden.confidence_source = "pad_gradient"
    overridden.pad_conf_override = True
    overridden.center_evidence_ok = True
    report_res.items.append(overridden)
    report_res.items.append(ItemResult(
        designator="J99",
        pad_reference_reason="无顶层贴片信号焊盘真值（通孔件或封装未命中 PcbLib）"))
    with tempfile.TemporaryDirectory() as td:
        p = export_csv(report_res, Path(td) / "r.csv")
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        assert set(rows[0]) == set(_HEADERS)
        assert rows[0]["焊盘位移(px)"] not in ("", "—")
        assert rows[0]["相对偏移(mm)"] != "—"
        assert "权威" in rows[0]["焊盘判据"]
        na = next(x for x in rows if x["位号"] == "J99")
        assert na["焊盘判据"].startswith("P1 不适用")
        assert na["相对偏移(mm)"] == "—"
        ov = next(x for x in rows if x["位号"] == "U99")
        assert ov["置信度来源"] == "焊盘梯度NCC"
        assert ov["灰度置信度"] == "0.37"
        assert ov["置信度回退"] == "是"
        assert ov["本体中心证据"] == "成立"
        assert float(ov["置信度"]) > float(ov["灰度置信度"])

        xp = export_excel(report_res, Path(td) / "r.xlsx")
        from openpyxl import load_workbook
        wb = load_workbook(xp, data_only=True)
        sh = wb["全量结果"]
        assert sh.max_column == 29, sh.max_column
        assert sh.cell(1, 13).value == "焊盘位移(px)"
        assert sh.cell(1, 14).value == "相对偏移(mm)"
        assert sh.cell(1, 15).value == "焊盘判据"
        assert sh.cell(1, 18).value == "置信度来源"
        assert sh.cell(1, 21).value == "本体中心证据"
        assert sh.column_dimensions["O"].width >= 30
        labels = [ws_cell.value for ws_cell in wb["检验汇总"]["A"]]
        assert "P1 焊盘判据" in labels
        assert "P1 测量覆盖" in labels
        assert "P1 消除表观偏移" in labels
        assert "最大本体相对焊盘偏移(mm)" in labels
        assert "置信度证据回退(v0.5.1)" in labels
        assert "保护带离群闸门(v0.5.1)" in labels

        pp = export_pdf(report_res, Path(td) / "r.pdf")
        assert pp.is_file() and pp.stat().st_size > 0

        js = report_res.save(Path(td) / "r.json")
        d = json.loads(js.read_text(encoding="utf-8"))
        assert "body_mask_used" in d["items"][0]
        assert d["summary"]["pad_reference_enabled"] is True
        assert d["summary"]["pad_reference_authoritative"] >= 1
        assert d["summary"]["confidence_gate_enabled"] is True
        assert d["summary"]["protection_band_gate_enabled"] is True
    print("[报告] CSV/XLSX/PDF/JSON 均记录 P1 + v0.5.1 置信度审计：OK")


def test_switch_off_fallback():
    cs, t = _cal_set()
    db = _db()
    generate_rois(db, cs, "top", BOOK, image_wh=(800, 600), cfg=CFG)
    c = db.components[0]
    layout = pad_reference.pad_layout(c, BOOK, t, PAD_CFG, (800, 600))
    g, cur = _draw_pair(c, layout, (0, 0), (0, 0))
    off = _inspect(g, cur, _rebuilt_db(cs), cs, False)
    assert off.summary["pad_reference_enabled"] is False
    assert off.summary["pad_reference_measured"] == 0
    assert off.summary["pad_relative_mm_max"] == 0.0
    assert all(not i.pad_reference_used and not i.pad_shift_px
               for i in off.items)
    assert RULES["offset"]["pad_relative"]["cad_guard_override"] is True
    print("[开关] enabled=false 完全回退 P0，审计字段为空：OK")


def main():
    test_pad_truth_integrity()
    test_pad_layout_matches_p0_cad_center()
    test_synthetic_common_shift_is_passed()
    test_synthetic_body_only_shift_is_rejected()
    test_pitch_cap_and_consensus()
    test_real_u46_and_u26_common_shift()
    test_report_exposes_p1_audit()
    test_switch_off_fallback()
    print("PAD_REFERENCE_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
