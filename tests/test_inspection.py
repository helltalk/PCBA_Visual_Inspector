"""检验引擎：零误报、漏件/偏移检出、三级判定、护栏、能力边界、报告导出。

v0.2（2026-11）更新：
  - 每次场景用全新的 ComponentDB，避免 run_inspection 的 ROI 回写副作用串扰；
  - 判定阈值按「测量能力护栏」更新：U≈0.211mm 以内的位移判 PASS，
    >1.2×U 才 FAIL（规格公差未改，见 docs/缺陷判定标准.md）；
  - 基准护栏改为双通道后，标准图自检不再有批量 SKIP。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.component_db import ComponentDB  # noqa: E402
from core.image_registration import (CalibrationSet,  # noqa: E402
                                     map_components)
from core.imutil import imread  # noqa: E402
from core.inspection_engine import run_inspection  # noqa: E402
from core.roi_generator import RuleBook, generate_rois  # noqa: E402
from core import simulation as sim  # noqa: E402
from core.report import export_excel, export_csv, export_pdf  # noqa: E402
from core.paths import config_path  # noqa: E402

P = ROOT / "projects" / "OTM500"


def main():
    book = RuleBook()
    cfg = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
    img = imread(P / "reference" / "top_backlight.bmp")
    assert img is not None
    wh = (img.shape[1], img.shape[0])
    tmp = tempfile.mkdtemp(prefix="pvi_test_")
    U = float(book.rules["three_level"]["noise_floor_px"]) / 17.069

    def fresh():
        """每个场景独立加载，避免上一次检验的 ROI 回写影响下一次。"""
        db = ComponentDB.load(P / "components.json")
        cs = CalibrationSet.load(P / "calibration" / "calibration.json")
        map_components(db, cs, "top", image_wh=wh)
        generate_rois(db, cs, "top", book, image_wh=wh, cfg=cfg)
        return db, cs

    def run(cur, limit=40, save_crops=False):
        db, cs = fresh()
        return run_inspection(img, cur, db, cs, "top", book=book, cfg=cfg,
                              out_dir=tmp, auto_align=False, limit=limit,
                              save_crops=save_crops)

    # 1) 同一张图做待检：不得有任何误报
    r0 = run(img)
    assert r0.summary["FAIL"] == 0 and r0.summary["REVIEW"] == 0
    assert r0.summary["SKIP"] == 0, "双通道护栏后标准图自检不应再有批量跳过"
    print(f"[零误报] 标准图自检 {r0.summary['PASS']} PASS / "
          f"{r0.summary['SKIP']} SKIP / 0 FAIL：OK")

    # 2) 模拟漏件必须判「漏件」而不是「位置偏移」
    db0, _ = fresh()
    idx = db0.by_designator()
    cur = img.copy()
    for d in ("C5", "C8"):
        cur = sim.apply_missing(cur, idx[d])
    r1 = run(cur)
    m = {i.designator: i for i in r1.items}
    assert m["C5"].verdict == "FAIL" and "漏件" in m["C5"].defect_type
    assert m["C8"].verdict == "FAIL" and "漏件" in m["C8"].defect_type
    assert m["C11"].verdict == "PASS", "未改动位号不得被误伤"
    print("[漏件] C5(强通道)/C8(弱通道) 均判漏件，邻位 C11 不受影响：OK")

    # 3) 能力护栏下的分级偏移：U 以内 PASS，超过 1.2×U FAIL
    seen = {}
    for mm in (0.05, 0.10, 0.20, 0.30, 0.50):
        db1, _ = fresh()
        rr = run(sim.apply_offset(img, db1.by_designator()["C5"], dx_mm=mm))
        i = {x.designator: x for x in rr.items}["C5"]
        seen[mm] = (i.verdict, i.dist_mm)
    assert seen[0.05][0] == "PASS" and seen[0.10][0] == "PASS"
    assert seen[0.20][0] == "PASS", f"0.20mm 仍在 U={U:.3f}mm 内：{seen[0.20]}"
    assert seen[0.30][0] == "FAIL" and seen[0.50][0] == "FAIL"
    assert seen[0.50][1] > seen[0.05][1]
    print("[分级偏移] " + "  ".join(f"{k:.2f}mm→{v[0]}({v[1]:.3f})"
                                 for k, v in seen.items()) + "：OK")

    # 4) 90° 错向：整板低倍率图下不能可靠自动检出，属能力边界（如实声明）
    db2, _ = fresh()
    rr = run(sim.apply_rotation(img, db2.by_designator()["C5"], 90))
    i = {x.designator: x for x in rr.items}["C5"]
    assert "对称片式" in " ".join(rr.capability_notes), \
        "须如实声明 90° 错向的能力边界"
    print(f"[旋转边界] 90° 对称片式错向本通道不自动判缺陷"
          f"（当前 {i.verdict}），已在能力边界声明：OK")

    # 5) 护栏：真实空白 ROI 仍应跳过（用纯色合成块验证）
    from vision.component_detection import golden_has_component
    import numpy as np
    ok, _ = golden_has_component(np.zeros((40, 40, 3), np.uint8),
                                 "surface", rules=book.rules)
    assert not ok
    print("[护栏] 纯色空白 ROI 仍被拒绝、真实元件不再被误跳过：OK")

    # 6) 能力边界必须写进结果
    notes = " ".join(r0.capability_notes)
    for kw in ("0.05", "BGA", "背光", "假设值", "测量不确定度"):
        assert kw in notes, kw
    print("[能力边界] 分辨力/背光/BGA/公差假设值/不确定度均如实声明：OK")

    # 7) 报告导出
    x = export_excel(r0, Path(tmp) / "t.xlsx")
    c = export_csv(r0, Path(tmp) / "t.csv")
    p = export_pdf(r0, Path(tmp) / "t.pdf")
    assert x.exists() and c.exists() and p.exists()
    print("[报告] Excel / CSV / PDF 三件套导出成功：OK")
    print("INSPECTION_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
