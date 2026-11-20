"""回归：档案级检验项目口径（按位号前缀限定参与判定的检测通道）。

锁定四个必须守住的性质：
  1. 老档案 / 坏档案没有 inspection_scope 时退回四项全检，不改 v0.3 行为；
  2. 只查缺件的电阻电容不因位置 / 角度 / 方向 / 置信度产生异常或待复核；
  3. 方向变体 NCC 是「元件在位」证据，关掉方向判定也不能复活 R99 假漏件；
  4. 该档案启用了缺件判定时，真实漏件仍必须检出，且报告写明每项检了什么。
"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.inspection_scope import (ALL_CHECKS, Scope, checks_for,  # noqa: E402
                                   checks_text, default_scope, normalize)

REF = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
CUR = Path(r"Q:/电路板扫描20261105/UP2606otm500-0016正面.bmp")
RECOMMENDED = default_scope("recommended")
_CACHE = {}


def test_contract_and_compat():
    assert Scope(None).is_full and checks_for(None, "R99") == ALL_CHECKS
    assert Scope({}).is_full, "空契约必须退回全检，不能静默放宽检验"
    assert Scope({"groups": []}).is_full
    assert "全检" in Scope(None).text()

    s = Scope(RECOMMENDED)
    assert s.checks_for("R99") == ["missing"]
    assert s.checks_for("C160") == ["missing"]
    assert s.checks_for("U26") == ALL_CHECKS
    assert s.checks_for("D19") == ALL_CHECKS
    assert s.group_name("CN1") == "连接器", "CN 是连接器，不能被 C 抢先归成电容"
    assert s.checks_for("CN1") == ALL_CHECKS
    assert s.group_name("LED1") == "未分类"
    assert not s.is_full

    dirty = normalize({"groups": [
        {"name": "杂项", "prefixes": ["x", ""],
         "checks": ["missing", "not_a_check"]}]})
    assert dirty["groups"][0]["prefixes"] == ["X"]
    assert dirty["groups"][0]["checks"] == ["missing"]
    assert checks_text(["missing"]) == "缺件"
    print("[契约] 前缀最长匹配 / 老档案兼容 / 脏数据兜底：OK")


def _images():
    """整板图与配准结果只算一次，多次回放复用。"""
    if "aligned" in _CACHE:
        return _CACHE["g"], _CACHE["aligned"], _CACHE["cfg"]
    from core.imutil import imread
    from core.image_registration import align_current
    cfg = json.loads((ROOT / "config" / "system_config.json").read_text(encoding="utf-8"))
    g, c = imread(str(REF)), imread(str(CUR))
    al = align_current(g, c, cfg["alignment"]["method_priority"],
                       cfg["alignment"]["ecc_max_iterations"],
                       cfg["alignment"]["ecc_termination_eps"])
    _CACHE.update(g=g, aligned=al["aligned_bgr"], cfg=cfg)
    return g, _CACHE["aligned"], cfg


def _replay(scope, aligned=None):
    """每次重建 db / 标定，避免 ROI 回写副作用串扰。"""
    from core.image_registration import CalibrationSet, map_components
    from core.component_db import ComponentDB
    from core.roi_generator import RuleBook, generate_rois
    from core.inspection_engine import run_inspection
    g, base, cfg = _images()
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    cal = CalibrationSet.load(ROOT / "projects" / "OTM500" /
                              "calibration" / "calibration.json")
    book = RuleBook()
    wh = (g.shape[1], g.shape[0])
    map_components(db, cal, "top", image_wh=wh)
    generate_rois(db, cal, "top", book, image_wh=wh, cfg=cfg)
    res = run_inspection(g, base if aligned is None else aligned, db, cal, "top",
                         book=book, cfg=cfg, rules=book.rules, out_dir=None,
                         auto_align=False, image_wh=wh, light="surface",
                         save_crops=False, scope=scope)
    return res, db, wh


def test_engine_scope_real_board():
    if not REF.is_file() or not CUR.is_file():
        print("[整板] 真实扫描件不可用，跳过（不影响其余用例）")
        return
    import collections
    res, _, _ = _replay(RECOMMENDED)
    by = {i.designator: i for i in res.items}
    cnt = collections.Counter(i.verdict for i in res.items)
    print("[整板] 推荐口径判定分布:", dict(cnt))

    assert res.inspection_scope["preset"] == "recommended"
    assert res.summary["scope_limited_items"] > 300, res.summary["scope_limited_items"]
    assert any("按器件类别限定" in n for n in res.capability_notes)

    rc = [i for i in res.items if i.designator.startswith(("R", "C"))]
    assert rc and all(i.checks == ["missing"] for i in rc)
    bad = [i.designator for i in rc
           if any(k in i.defect_type for k in ("位置偏移", "角度", "方向", "疑似漏件"))]
    assert not bad, f"限项类别不应再出现位置/角度/方向结论：{bad[:10]}"
    # IC 仍是四项全检
    ic = [i for i in res.items if i.designator.startswith("U") and i.checks]
    assert ic and all(i.checks == ALL_CHECKS for i in ic)
    assert all(i.category == "IC / 集成电路" for i in ic)

    # 关键回归：R99 是焊反而不是漏件；关闭方向判定后仍不能判漏件
    r99 = by.get("R99")
    assert r99 is not None
    assert "漏件" not in r99.defect_type, f"方向变体在位证据被跳过：{r99.reason}"
    assert any("方向观测" in n and "未启用方向检验" in n for n in r99.notes), r99.notes
    assert any("位置观测" in n for n in r99.notes)
    print(f"[整板] R99 → {r99.verdict} / {r99.defect_type or '无缺陷'}，"
          "方向变体仍作在位证据：OK")
    print("[整板] 限项类别无假偏移/假方向异常，IC 保持四项全检：OK")


def test_missing_still_detected_under_narrow_scope():
    """只查缺件的电阻，真的被拿掉时必须判漏件——不能把「简化」做成「免检」。"""
    if not REF.is_file() or not CUR.is_file():
        return
    from core.image_registration import CalibrationSet, map_components
    from core.component_db import ComponentDB
    from core.roi_generator import RuleBook, generate_rois
    from core import simulation as sim
    g, base, cfg = _images()
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    cal = CalibrationSet.load(ROOT / "projects" / "OTM500" /
                              "calibration" / "calibration.json")
    book = RuleBook(); wh = (g.shape[1], g.shape[0])
    map_components(db, cal, "top", image_wh=wh)
    generate_rois(db, cal, "top", book, image_wh=wh, cfg=cfg)
    target = next(c for c in db.of_side("top")
                  if c.designator.startswith("R") and c.roi)
    damaged = sim.apply_missing(base.copy(), target)
    res, _, _ = _replay(RECOMMENDED, aligned=damaged)
    got = next(i for i in res.items if i.designator == target.designator)
    assert got.checks == ["missing"]
    assert "漏件" in got.defect_type, f"{target.designator} 未检出漏件：{got.reason}"
    print(f"[漏件] {target.designator} 在「只查缺件」口径下仍判 {got.verdict}：OK")


def test_report_marks_scope():
    if not REF.is_file() or not CUR.is_file():
        return
    from core.report import export_csv, export_excel
    res, _, _ = _replay(RECOMMENDED)
    with tempfile.TemporaryDirectory() as td:
        p = export_csv(res, Path(td) / "r.csv")
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        assert "器件类别" in rows[0] and "检验项目" in rows[0]
        r = next(x for x in rows if x["位号"].startswith("R") and x["检验项目"] != "—")
        u = next(x for x in rows if x["位号"].startswith("U") and x["检验项目"] != "—")
        assert r["检验项目"] == "缺件", r
        assert "偏移" in u["检验项目"], u
        xp = export_excel(res, Path(td) / "r.xlsx")
        assert xp.is_file() and xp.stat().st_size > 0
        js = res.save(Path(td) / "r.json")
        d = json.loads(js.read_text(encoding="utf-8"))
        assert d["inspection_scope"]["preset"] == "recommended"
        assert all("checks" in i and "category" in i for i in d["items"])
    print("[报告] CSV/XLSX/JSON 均标明检验项目与类别：OK")


def main():
    test_contract_and_compat()
    test_engine_scope_real_board()
    test_missing_still_detected_under_narrow_scope()
    test_report_marks_scope()
    print("INSPECTION_SCOPE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
