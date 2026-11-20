"""v0.5.1 人工复核误报修复回归。

锁定三个真实 bug 的修复，以及最重要的缺件安全护栏：
  1. 灰度置信度总闸误杀：U2/U26~U29 跨板灰度 NCC 0.35~0.43 < 0.45，
     虽 P1 已用 32~100 脚梯度证明在位、位置正常，仍被无谓打回 REVIEW。
     修复后在满足「P1 权威 + 中心实体证据 + presence 区间 + 无其它异常」时
     以焊盘梯度置信度满足总闸，改判 PASS，并保留灰度原值与审计字段。
  2. 保护带倒挂：保护带项原先不登记「位置偏移」缺陷，进不了本板 p99 离群
     闸门，0.22mm 卡 REVIEW 而 0.33mm 却先 FAIL 再被降级 PASS。修复后
     统一进闸门复判，消除倒挂。
  3. 档案 R/C 只查缺件：OTM500 档案 recommended 口径下 314 项阻容仅缺件
     判定，13 项无极性电阻 180° 方向歧义复核消失。
  4. 缺件安全（关键反向用例）：抹除 IC 本体的合成缺件板必须仍判 FAIL「漏件」，
     不得因置信度证据回退而放行——缺件板恰是「P1 匹配更强」的反向场景。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.component_db import ComponentDB  # noqa: E402
from core.image_registration import CalibrationSet  # noqa: E402
from core.imutil import imread  # noqa: E402
from core.inspection_engine import run_inspection  # noqa: E402
from core.inspection_scope import Scope, default_scope  # noqa: E402
from core.paths import config_path  # noqa: E402
from core.roi_generator import RuleBook, generate_rois, roi_rect  # noqa: E402

CFG = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
RULES = json.loads(config_path("inspection_rules.json").read_text(encoding="utf-8"))
PROJECT = ROOT / "projects" / "OTM500"
GOLDEN = PROJECT / "reference" / "top_backlight.bmp"
CURRENT = ROOT / "tmp" / "_aligned_probe.npy"
REPLAY = (ROOT / "reports" / "Altium输出目录评估_20261110"
          / "P1回放" / "pad_replay_p1_on.json")


def _real_board(scope=None, current=None, cfg=None):
    cs = CalibrationSet.load(PROJECT / "calibration" / "calibration.json")
    book = RuleBook()
    g = imread(GOLDEN)
    c = np.load(CURRENT) if current is None else current
    db = ComponentDB.load(PROJECT / "components.json")
    return run_inspection(
        g, c, db, cs, "top", book=book, cfg=cfg or CFG, rules=RULES,
        out_dir=str(ROOT / "tmp" / "p1_test_review_fixes"),
        auto_align=False, save_crops=False, scope=scope,
        golden_path=str(GOLDEN), current_path=str(CURRENT))


def test_rules_version_and_switches():
    assert RULES["meta"]["version"] == "rules-0.5.1", RULES["meta"]["version"]
    pr = RULES["offset"]["pad_relative"]
    assert pr["confidence_gate_override"]["enabled"] is True
    assert pr["confidence_gate_override"]["min_pad_ncc"] == 0.70
    assert 0.0 < pr["confidence_gate_override"]["min_center_evidence"] < 0.3
    assert pr["protection_band_gate"]["enabled"] is True
    print("[规则] rules-0.5.1 / 置信度回退 + 保护带闸门均已开启：OK")


def test_real_board_replay_confidence_gate():
    """真实回放 JSON：5 颗 IC 必须由 REVIEW 变 PASS，且带审计字段。"""
    d = json.loads(REPLAY.read_text(encoding="utf-8"))
    by = {x["designator"]: x for x in d["items"]}
    for des in ("U2", "U26", "U27", "U28", "U29"):
        it = by[des]
        assert it["verdict"] == "PASS", (des, it["verdict"], it["reason"])
        assert it.get("pad_conf_override") is True, des
        assert it.get("confidence_source") == "pad_gradient", des
        assert it.get("center_evidence_ok") is True, des
        # 灰度原值必须保留（跨板 NCC 0.35~0.43），不能抹掉
        assert 0.0 < it.get("gray_confidence", 0) < 0.5, (des, it.get("gray_confidence"))
        # 有效置信度取焊盘梯度，显著高于灰度
        assert it["confidence"] >= 0.70, (des, it["confidence"])
        assert it["pad_relative_dist_mm"] <= 0.211, des
    s = d["summary"]
    assert s["confidence_gate_overridden"] >= 5, s["confidence_gate_overridden"]
    assert s["protection_band_resolved"] >= 8, s["protection_band_resolved"]
    assert s["FAIL"] == 0 and s["REVIEW"] <= 21, s
    # P7 真异常不得被任何修复放行
    assert by["P7"]["verdict"] == "REVIEW", by["P7"]["verdict"]
    print(f"[真实板] U2/U26~U29 五颗 REVIEW→PASS，灰度原值保留、焊盘置信度生效；"
          f"conf_override={s['confidence_gate_overridden']} "
          f"prot_band={s['protection_band_resolved']}；P7 仍复核：OK")


def test_confidence_gate_switch_off_falls_back():
    """关闭置信度回退后，U2/U26~U29 应回到旧的灰度总闸 REVIEW。"""
    cfg_off = copy.deepcopy(CFG)
    # 关闭策略开关（rules 层），其余完全一致
    rules_off = copy.deepcopy(RULES)
    rules_off["offset"]["pad_relative"]["confidence_gate_override"]["enabled"] = False
    cs = CalibrationSet.load(PROJECT / "calibration" / "calibration.json")
    book = RuleBook()
    g = imread(GOLDEN)
    c = np.load(CURRENT)
    db = ComponentDB.load(PROJECT / "components.json")
    res = run_inspection(
        g, c, db, cs, "top", book=book, cfg=cfg_off, rules=rules_off,
        out_dir=str(ROOT / "tmp" / "p1_test_gate_off"),
        auto_align=False, save_crops=False)
    by = {i.designator: i for i in res.items}
    for des in ("U2", "U26", "U27", "U28", "U29"):
        assert by[des].verdict == "REVIEW", (des, by[des].verdict)
        assert by[des].pad_conf_override is False, des
    print("[开关] 关闭置信度回退后五颗 IC 回到灰度总闸 REVIEW：OK")


def test_recommended_scope_narrows_rc():
    """推荐口径：R/C 仅缺件，U 全检；314 项阻容限项留痕。"""
    scope = default_scope("recommended")
    sc = Scope(scope)
    assert sc.checks_for("R12") == ["missing"]
    assert sc.checks_for("C34") == ["missing"]
    assert set(sc.checks_for("U2")) == {"missing", "offset", "rotation", "orientation"}
    assert set(sc.checks_for("D1")) == {"missing", "offset", "rotation", "orientation"}
    # 工程档案已落盘为 recommended
    proj = json.loads((PROJECT / "project.json").read_text(encoding="utf-8"))
    assert proj["inspection_scope"]["preset"] == "recommended", proj.get("inspection_scope")
    print("[档案] OTM500 recommended：R/C 仅缺件、IC 全检：OK")


def test_missing_board_not_released_by_confidence_gate():
    """合成缺件板：抹除 IC 本体，必须仍判 FAIL 漏件，绝不被置信度回退放行。"""
    cs = CalibrationSet.load(PROJECT / "calibration" / "calibration.json")
    book = RuleBook()
    g = imread(GOLDEN)
    cur = np.load(CURRENT)
    db = ComponentDB.load(PROJECT / "components.json")
    generate_rois(db, cs, "top", book, image_wh=(g.shape[1], g.shape[0]), cfg=CFG)
    by = db.by_designator()
    targets = ["U2", "U26", "U46", "U52"]
    miss = cur.copy()
    for des in targets:
        c0 = by[des]
        x1, y1, x2, y2 = [int(v) for v in roi_rect(c0)]
        band = cur[max(0, y1 - 12):y1, x1:x2]
        bg = (np.median(band.reshape(-1, 3), axis=0) if band.size
              else np.median(cur[y1:y2, max(0, x1 - 12):x1].reshape(-1, 3), axis=0))
        cv2.rectangle(miss, (x1, y1), (x2, y2),
                      tuple(int(v) for v in bg.astype(np.uint8)), -1)
    scope = json.loads((PROJECT / "project.json").read_text(
        encoding="utf-8"))["inspection_scope"]
    res = run_inspection(
        g, miss, db, cs, "top", book=book, cfg=CFG, rules=RULES, scope=scope,
        out_dir=str(ROOT / "tmp" / "p1_test_missing_board"),
        auto_align=False, save_crops=False)
    rb = {i.designator: i for i in res.items}
    for des in targets:
        it = rb[des]
        assert it.verdict == "FAIL", (des, it.verdict, it.reason)
        assert "漏件" in it.defect_type, (des, it.defect_type)
        assert it.pad_conf_override is False, des  # 缺件项绝不能触发置信度回退
    print(f"[缺件安全] {len(targets)} 颗合成缺件全部 FAIL 漏件，置信度回退未放行：OK")


def main():
    test_rules_version_and_switches()
    test_real_board_replay_confidence_gate()
    test_confidence_gate_switch_off_falls_back()
    test_recommended_scope_narrows_rc()
    test_missing_board_not_released_by_confidence_gate()
    print("REVIEW_FIXES_OK")


if __name__ == "__main__":
    main()
