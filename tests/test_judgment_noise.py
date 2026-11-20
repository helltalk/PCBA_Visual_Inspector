"""回归：2026-11 判定链修复。

锁定三类曾把好板判成「跳过 / 待复核 / 异常」的真实缺陷：
  1. 基准护栏用 2.5×MAD + 3×3 开运算的暗轮廓判据，表面光 0603 与深色
     QFN 的本体证据被抹成 0 → 121 个位号被误跳过；
  2. 基准本体证据为 0 时仍断言「漏件」→ 9 个假漏件；
  3. 位置模板在 3×ROI 的整个邻域里搜，重复外观元件错锁到几毫米外的
     相邻同类件 → 8~11mm 假偏移；且 0.1mm 公差低于成像噪声 floor。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vision.component_detection import (body_stats, golden_has_component,  # noqa: E402
                                        weak_evidence)
from vision import missing_detection, position_detection  # noqa: E402

RULES = json.loads((ROOT / "config" / "inspection_rules.json").read_text(encoding="utf-8"))


def _surface_0603():
    """模拟表面光 0603：绿板底 + 浅色本体 + 两端金属帽。"""
    p = np.zeros((41, 20, 3), np.uint8)
    p[:, :] = (60, 100, 72)                       # BGR 绿板
    p[6:35, 4:16] = (120, 128, 132)              # 浅灰本体
    p[6:35, 4:8] = (215, 220, 225)               # 金属端帽
    p[6:35, 12:16] = (215, 220, 225)
    # 加一点细节，避免被判纯色
    p[18:22, 8:12] = (40, 45, 50)
    return p


def _blank_board():
    p = np.zeros((41, 20, 3), np.uint8)
    p[:, :] = (60, 100, 72)
    return p


def _qfn_like():
    """深色均匀本体几乎填满 ROI，外圈背景估计被本体污染。"""
    p = np.zeros((119, 119, 3), np.uint8)
    p[:, :] = (60, 100, 72)
    p[10:109, 10:109] = (72, 78, 80)
    cv2.rectangle(p, (12, 12), (107, 107), (150, 155, 158), 1)
    cv2.putText(p, "3240", (35, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.8,
                (170, 175, 178), 1)
    for x in range(14, 106, 8):                  # 引脚
        cv2.line(p, (x, 8), (x, 12), (200, 205, 210), 1)
        cv2.line(p, (x, 107), (x, 111), (200, 205, 210), 1)
    return p


def test_baseline_guard():
    guard = RULES["baseline_guard"]
    # 0603：强轮廓证据可能为 0，但弱证据（纹理+异色）必须放行
    ok, s = golden_has_component(_surface_0603(), "surface", rules=RULES)
    assert ok, f"表面光 0603 不应被跳过：{s}"
    assert s["evidence"] in ("strong", "weak")

    # 深色 QFN：明暗/异色通道失效，边缘密度通道必须放行
    ok2, s2 = golden_has_component(_qfn_like(), "surface", rules=RULES)
    assert ok2, f"深色 QFN 不应被跳过：{s2}"

    # 纯色空白板仍必须拒绝
    ok3, s3 = golden_has_component(_blank_board(), "surface", rules=RULES)
    assert not ok3, f"空白板不应通过护栏：{s3}"
    print("[护栏] 0603/QFN 通过、空白板拒绝：OK")


def test_real_qfn_rois_not_skipped():
    """真实标准图上 U26~U29 四个 TQFN-32：本体几乎填满 ROI，
    外圈背景估计被本体污染，必须靠「中心边缘密度」通道放行。"""
    ref = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
    if not ref.is_file():
        print("[QFN] 标准图不可用，跳过")
        return
    from core.imutil import imread
    from core.image_registration import CalibrationSet, map_components
    from core.component_db import ComponentDB
    from core.roi_generator import RuleBook, generate_rois, roi_rect
    from vision.image_preprocess import safe_crop
    cfg = json.loads((ROOT / "config" / "system_config.json").read_text(encoding="utf-8"))
    g = imread(str(ref))
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    cal = CalibrationSet.load(ROOT / "projects" / "OTM500" /
                              "calibration" / "calibration.json")
    wh = (g.shape[1], g.shape[0])
    map_components(db, cal, "top", image_wh=wh)
    generate_rois(db, cal, "top", RuleBook(), image_wh=wh, cfg=cfg)
    byd = {c.designator: c for c in db.components}
    for des in ("U26", "U27", "U28", "U29"):
        patch = safe_crop(g, roi_rect(byd[des]), border_value=0)
        ok, s = golden_has_component(patch, "surface", rules=RULES)
        assert ok, f"{des} 不应被跳过：{s}"
        assert s["body_ratio"] < 0.01, f"{des} 强轮廓证据应接近 0：{s}"
        assert s["center_edge_ratio"] >= RULES["baseline_guard"]["center_edge_min"]
    print("[QFN] 4 个深色 IC 靠边缘密度通道通过护栏：OK")


def test_body_stats_keeps_strong_semantics():
    s = body_stats(_surface_0603(), "surface", RULES["baseline_guard"])
    for k in ("body_ratio", "dark_ratio", "bright_ratio", "pixels", "valid",
              "center_deviation", "center_color_ratio", "center_edge_ratio"):
        assert k in s, k
    w = weak_evidence(_blank_board(), RULES["baseline_guard"])
    assert w["center_deviation"] < 0.05 and w["center_edge_ratio"] < 0.05
    print("[本体] 强/弱双通道字段完整、空白区弱证据接近 0：OK")


def test_missing_needs_baseline_evidence():
    """基准本体证据为 0 时不能断言漏件（曾有 9 个假漏件）。"""
    golden = np.full((30, 30, 3), 100, np.uint8)   # 低对比、强证据为 0
    golden[10:20, 10:20] = 105
    search = np.full((90, 90, 3), 100, np.uint8)
    r = missing_detection.assess(golden, search, (30, 30),
                                 light="surface", rules=RULES)
    assert not r["baseline_valid"], r
    assert not r["likely_missing"], "基准证据不足时不得判漏件"
    assert r["weak_baseline"] is True
    print("[漏件] 基准证据不足 → 不判漏件：OK")


def test_position_search_is_local():
    """远处一个完全相同的元件不能被当成目标（曾有 8~11mm 假偏移）。"""
    tpl = np.zeros((24, 40, 3), np.uint8)
    tpl[:, :] = (60, 100, 72)
    tpl[4:20, 6:34] = (120, 128, 132)
    tpl[4:20, 6:12] = (215, 220, 225)
    tpl[4:20, 28:34] = (215, 220, 225)
    golden = np.zeros((34, 56, 3), np.uint8)
    golden[:, :] = (60, 100, 72)
    golden[5:29, 8:48] = tpl
    # 放大邻域：名义位置 (80,60)，另放一个相同元件在 (80, 240)
    search = np.full((300, 400, 3), 60, np.uint8)
    search[:, :] = (60, 100, 72)
    search[60:84, 80:120] = tpl
    search[240:264, 80:120] = tpl
    # core 在 golden 内偏移 (8,5)，故名义 ROI 左上角应为 (72,55)
    p = position_detection.measure(golden, search, (72, 55),
                                   mm_per_px=(1 / 17.069, 1 / 17.069),
                                   rules=RULES)
    assert p["valid"], p
    assert abs(p["dx_px"]) < 3 and abs(p["dy_px"]) < 3, \
        f"位置匹配不应跳到远处相邻元件：{p}"
    assert p["max_search_px"] == RULES["offset"]["max_search_px"]
    print(f"[位置] 局部搜索窗 ±{p['max_search_px']}px，"
          f"dx={p['dx_px']} dy={p['dy_px']}：OK")


def test_real_board_replay_optional():
    """若真实扫描件可访问，回放整板检验并锁定判定分布（回归基线）。"""
    cur = Path(r"Q:/电路板扫描20261105/UP2606otm500-0016正面.bmp")
    ref = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
    if not cur.is_file() or not ref.is_file():
        print("[整板] 真实扫描件不可用，跳过（不影响本套其余用例）")
        return
    import collections
    from core.imutil import imread
    from core.image_registration import (align_current, CalibrationSet,
                                         map_components)
    from core.component_db import ComponentDB
    from core.roi_generator import RuleBook, generate_rois
    from core.inspection_engine import run_inspection
    cfg = json.loads((ROOT / "config" / "system_config.json").read_text(encoding="utf-8"))
    g, c = imread(str(ref)), imread(str(cur))
    al = align_current(g, c, cfg["alignment"]["method_priority"],
                       cfg["alignment"]["ecc_max_iterations"],
                       cfg["alignment"]["ecc_termination_eps"])
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    cal = CalibrationSet.load(ROOT / "projects" / "OTM500" /
                              "calibration" / "calibration.json")
    book = RuleBook(); wh = (g.shape[1], g.shape[0])
    map_components(db, cal, "top", image_wh=wh)
    generate_rois(db, cal, "top", book, image_wh=wh, cfg=cfg)
    res = run_inspection(g, al["aligned_bgr"], db, cal, "top", book=book,
                         cfg=cfg, rules=book.rules, out_dir=None,
                         auto_align=False, image_wh=wh, light="surface",
                         save_crops=False)
    cnt = collections.Counter(i.verdict for i in res.items)
    print("[整板] 判定分布:", dict(cnt))
    # 修复前：PASS=186 FAIL=69 REVIEW=64 SKIP=121
    assert cnt["SKIP"] == 0, f"不应再出现基准护栏误跳过：{cnt}"
    assert cnt["PASS"] >= 390, f"合格数应显著提升：{cnt}"
    assert cnt["REVIEW"] <= 35, f"待复核应显著下降：{cnt}"
    assert cnt["FAIL"] <= 3, f"无明显差异的假偏移应被离群闸门消除：{cnt}"
    assert not any("漏件" in i.defect_type for i in res.items), "不应再有假漏件"
    # v0.3：跨板贴装散布/配准残差用整板位移分布自适应设阈值
    floor = float(res.summary.get("offset_outlier_floor_mm", 0.0))
    p99 = float(res.summary.get("offset_scatter_p99_mm", 0.0))
    assert floor > 0.30 and p99 > 0.25, (floor, p99)
    assert any("跨板贴装散布" in n for n in res.capability_notes)
    print(f"[整板] 离群阈值 {floor:.3f}mm（高置信样本 p99={p99:.3f}mm）")
    print("[整板] 真实板回放回归：OK")


def main():
    test_baseline_guard()
    test_real_qfn_rois_not_skipped()
    test_body_stats_keeps_strong_semantics()
    test_missing_needs_baseline_evidence()
    test_position_search_is_local()
    test_real_board_replay_optional()
    print("JUDGMENT_NOISE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
