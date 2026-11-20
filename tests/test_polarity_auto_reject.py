"""回归：v0.4「有极性件反向自动判退」与三态极性分类。

用户口径（2026-11-10）：有极性/方向性器件（IC、二极管、LED、电解电容、
连接器等）一旦检测到与标准图方向不一致，直接判退（FAIL），不再只转人工复核；
对称两端片式 180° 电气等效，维持原口径（默认人工复核 / 可配置放行）。

锁定的性质：
  1. 极性分类不能只看 symmetry_deg —— 封装库未命中的 IC 也必须判为极性件；
  2. LED / CN / RN 等前缀必须精确匹配，不能被 L / C / R 抢走；
  3. 自动判退要求四项证据同时成立，证据不足只转 REVIEW，绝不误判退；
  4. 极性待确认（unknown）一律不自动判退；
  5. 老口径 polar_reverse_policy=review 仍可用，行为向后兼容；
  6. 遵守档案级检验项目口径；需要极性红线覆盖限项时有显式开关；
  7. 报告 CSV / XLSX / JSON 记录极性属性与判退依据，可审计。
"""
from __future__ import annotations

import copy
import csv
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import polarity  # noqa: E402
from core.inspection_scope import default_scope  # noqa: E402

RULES = json.loads((ROOT / "config" / "inspection_rules.json").read_text(encoding="utf-8"))
REF = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
CUR = Path(r"Q:/电路板扫描20261105/UP2606otm500-0016正面.bmp")
_CACHE = {}


def test_polarity_classification():
    c = lambda d, fp="", fam="", sym=180: polarity.classify(
        d, footprint=fp, family=fam, symmetry_deg=sym, rules=RULES)

    # 封装库未命中的 IC / 三极管也不能因 defaults.symmetry_deg=180 变成对称件
    assert c("U26", "QFN-32", "ESTIMATED", 180)["kind"] == polarity.POLAR
    assert c("Q3", "SOT-23", "ESTIMATED", 180)["kind"] == polarity.POLAR
    assert c("P7", "HDR", "ESTIMATED", 180)["kind"] == polarity.POLAR
    assert c("D19", "SOD-123", "DIODE", 0)["kind"] == polarity.POLAR

    # 精确字母段：LED / CN / RN 不能被 L / C / R 抢走
    assert c("LED1", "LED0603")["kind"] == polarity.POLAR
    assert c("CN1", "XH-2")["kind"] == polarity.POLAR
    assert c("RN1", "R0603")["kind"] == polarity.POLAR
    assert c("R99", "R0603")["kind"] == polarity.NONPOLAR
    assert c("C160", "C0603")["kind"] == polarity.NONPOLAR
    assert c("FB1", "F0603")["kind"] == polarity.NONPOLAR

    # C 位号但电解/钽电容封装 → 例外升级为极性件
    assert c("C200", "RB7.6-15", "ELECTROLYTIC", 0)["kind"] == polarity.POLAR
    assert c("C201", "CAP_8X10.5MM", "ESTIMATED", 180)["kind"] == polarity.POLAR
    # 短关键字 RB 只在词首命中，避免 CORBA 之类误命中
    assert c("C202", "CORBA-2", "ESTIMATED", 180)["kind"] == polarity.NONPOLAR

    # 极性未登记 → 保守转复核，绝不自动判退
    assert c("Y1", "3225", "CRYSTAL", 180)["kind"] == polarity.UNKNOWN

    # 客户按位号/前缀强制指定，理由留痕
    ov = copy.deepcopy(RULES)
    ov["polarity"]["overrides"] = {"C160": "polar", "Y": "unknown"}
    assert polarity.classify("C160", "C0603", rules=ov)["kind"] == polarity.POLAR
    assert "overrides" in polarity.classify("C160", "C0603", rules=ov)["reason"]
    assert polarity.classify("Y1", rules=ov)["kind"] == polarity.UNKNOWN
    assert polarity.classify("U1", rules=ov)["kind"] == polarity.POLAR

    # 老规则没有结构化 polarity 段时也不能静默放宽
    assert polarity.classify("U1", rules={})["kind"] == polarity.POLAR
    assert polarity.classify("R1", rules={})["kind"] == polarity.NONPOLAR
    print("[分类] 三态极性 / 精确前缀 / 电解例外 / overrides / 老规则兜底：OK")


def test_rules_contract():
    assert RULES["meta"]["version"] == "rules-0.5.1"
    o = RULES["orientation"]
    assert o["polar_reverse_policy"] == "fail"
    assert o["polar_fail_min_ncc_best"] >= 0.55
    assert o["polar_fail_min_gain"] >= 0.12
    assert "180" in o["polar_fail_angles"]
    assert o["polar_override_scope"] is False
    assert o["symmetric_180_accept"] is False
    assert RULES["polarity"]["polar_prefixes"]
    print("[配置] 默认自动判退 + 证据护栏 + 对称件口径未变：OK")


# ── 真实板回放：R99 本身就是 180° 焊反，改位号前缀即可切换极性属性 ────────
def _images():
    if "aligned" in _CACHE:
        return _CACHE["g"], _CACHE["aligned"], _CACHE["cfg"]
    from core.imutil import imread
    from core.image_registration import align_current
    cfg = json.loads((ROOT / "config" / "system_config.json").read_text(encoding="utf-8"))
    g, cur = imread(str(REF)), imread(str(CUR))
    al = align_current(g, cur, cfg["alignment"]["method_priority"],
                       cfg["alignment"]["ecc_max_iterations"],
                       cfg["alignment"]["ecc_termination_eps"])
    _CACHE.update(g=g, aligned=al["aligned_bgr"], cfg=cfg)
    return g, _CACHE["aligned"], cfg


def _replay(des, rules=None, scope=None, save_crops=False):
    from core.image_registration import CalibrationSet, map_components
    from core.component_db import ComponentDB
    from core.roi_generator import RuleBook, generate_rois
    from core.inspection_engine import run_inspection
    g, aligned, cfg = _images()
    book = RuleBook()
    wh = (g.shape[1], g.shape[0])
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    cal = CalibrationSet.load(ROOT / "projects" / "OTM500" /
                              "calibration" / "calibration.json")
    map_components(db, cal, "top", image_wh=wh)
    generate_rois(db, cal, "top", book, image_wh=wh, cfg=cfg)
    comp = next(x for x in db.components if x.designator == "R99")
    comp.designator = des
    db.components = [comp]
    res = run_inspection(g, aligned, db, cal, "top", book=book, cfg=cfg,
                         rules=rules or book.rules, out_dir=None,
                         auto_align=False, image_wh=wh, light="surface",
                         save_crops=save_crops, scope=scope)
    return res, res.items[0]


def test_engine_polar_auto_reject_real_board():
    if not REF.is_file() or not CUR.is_file():
        print("[整板] 真实扫描件不可用，跳过（不影响其余用例）")
        return
    res_r, r = _replay("R99")
    assert r.verdict == "REVIEW" and "焊反" in r.defect_type, (r.verdict, r.reason)
    assert r.polarity == polarity.LABEL_CN[polarity.NONPOLAR]
    assert res_r.summary["polarity_auto_reject"] == 0

    res_d, d = _replay("D99")
    assert d.verdict == "FAIL", (d.verdict, d.reason)
    assert "自动判退" in d.defect_type, d.defect_type
    assert d.polarity == polarity.LABEL_CN[polarity.POLAR]
    assert "四项证据全部成立" in d.reason, d.reason
    assert any("极性属性" in n for n in d.notes) and any("自动判退证据" in n for n in d.notes)
    assert res_d.summary["polarity_auto_reject"] == 1
    assert res_d.summary["polarity_policy"] == "fail"
    assert any("极性/方向性件方向异常" in n for n in res_d.capability_notes)
    print(f"[整板] R99→{r.verdict}（对称件不判退），D99→{d.verdict}"
          f"（极性件自动判退）：OK")


def test_engine_evidence_guard_and_compat():
    if not REF.is_file() or not CUR.is_file():
        return
    # 证据不足：把变体 NCC 门槛抬到不可能达到，必须只转 REVIEW
    strict = copy.deepcopy(RULES)
    strict["orientation"]["polar_fail_min_ncc_best"] = 0.99
    res, i = _replay("D99", rules=strict)
    assert i.verdict == "REVIEW" and "证据不足" in i.defect_type, (i.verdict, i.reason)
    assert res.summary["polarity_review_weak_evidence"] == 1
    assert res.summary["polarity_auto_reject"] == 0

    # 老口径：review 仍可用，不自动判退
    old = copy.deepcopy(RULES)
    old["orientation"]["polar_reverse_policy"] = "review"
    _, j = _replay("D99", rules=old)
    assert j.verdict == "REVIEW" and "疑似焊反" in j.defect_type, (j.verdict, j.reason)

    # 极性待确认：保守转复核
    _, k = _replay("Y99")
    assert k.verdict == "REVIEW" and "极性待确认" in k.defect_type, (k.verdict, k.reason)

    # 对称 180° 放行开关不受本次改动影响
    accept = copy.deepcopy(RULES)
    accept["orientation"]["symmetric_180_accept"] = True
    _, s = _replay("R99", rules=accept)
    assert s.verdict == "PASS" and not s.defect_type, (s.verdict, s.reason)
    print("[引擎] 弱证据/老口径/极性待确认均不误判退；对称件放行开关保持：OK")


def test_scope_boundary_and_override():
    if not REF.is_file() or not CUR.is_file():
        return
    ov = copy.deepcopy(RULES)
    ov["polarity"]["overrides"] = {"C99": "polar"}   # 电解电容位号是 C
    scope = default_scope("recommended")             # 电容只查缺件
    res, i = _replay("C99", rules=ov, scope=scope)
    assert i.checks == ["missing"] and i.verdict != "FAIL", (i.verdict, i.reason)
    assert any("未启用方向" in n for n in i.notes)
    assert res.summary["polarity_auto_reject"] == 0

    force = copy.deepcopy(ov)
    force["orientation"]["polar_override_scope"] = True
    res2, j = _replay("C99", rules=force, scope=scope)
    assert j.verdict == "FAIL" and "自动判退" in j.defect_type, (j.verdict, j.reason)
    assert res2.summary["polarity_auto_reject"] == 1
    print("[口径] 默认遵守档案限项；polar_override_scope=true 才覆盖：OK")


def test_report_is_auditable():
    if not REF.is_file() or not CUR.is_file():
        return
    from core.report import export_csv, export_excel
    res, i = _replay("D99")
    with tempfile.TemporaryDirectory() as td:
        p = export_csv(res, Path(td) / "r.csv")
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        assert "极性属性" in rows[0]
        assert rows[0]["极性属性"] == polarity.LABEL_CN[polarity.POLAR], rows[0]
        xp = export_excel(res, Path(td) / "r.xlsx")
        assert xp.is_file() and xp.stat().st_size > 0
        js = res.save(Path(td) / "r.json")
        d = json.loads(js.read_text(encoding="utf-8"))
        assert d["items"][0]["polarity"] == polarity.LABEL_CN[polarity.POLAR]
        assert d["items"][0]["polarity_reason"]
        assert d["summary"]["polarity_auto_reject"] == 1
    print("[报告] CSV/XLSX/JSON 均记录极性属性与判退依据：OK")


def main():
    test_polarity_classification()
    test_rules_contract()
    test_engine_polar_auto_reject_real_board()
    test_engine_evidence_guard_and_compat()
    test_scope_boundary_and_override()
    test_report_is_auditable()
    print("POLARITY_AUTO_REJECT_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
