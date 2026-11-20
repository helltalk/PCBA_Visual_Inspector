"""P1 真实板回放：验证「本体相对自身焊盘」判据能否消除 U46 类假偏移。

图像口径（别再搞错）：
  golden = projects/OTM500/reference/top_backlight.bmp  → 基准板 UP2606OTM500_0010 彩色表面光
  current = tmp/_aligned_probe.npy                      → 待检板 UP2606OTM500_0016 已配准表面光

用法：
  python tools/replay_pad_reference.py --probe-only
  python tools/replay_pad_reference.py --full
  python tools/replay_pad_reference.py --full --designators U46,U26
  python tools/replay_pad_reference.py --acceptance
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

# 源码运行：ROOT=项目根，USER_ROOT=项目根；
# 冻结运行：ROOT=_internal（只读出厂资源），USER_ROOT=exe 同目录（可写）。
# 报告/用户数据一律写 USER_DIR，避免把验收产物写进 _internal。
_PKG_ROOT = Path(__file__).resolve().parents[1]
if str(_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_PKG_ROOT))

from core.paths import (FROZEN, RES_DIR, TMP_DIR, USER_DIR, config_path,  # noqa: E402
                        sha256_file)
from core.component_db import ComponentDB  # noqa: E402
from core.coordinate_transform import AffineTransform  # noqa: E402
from core.image_registration import CalibrationSet  # noqa: E402
from core.imutil import imread, imwrite  # noqa: E402
from core.inspection_engine import _expand, run_inspection  # noqa: E402
from core.inspection_scope import ALL_CHECKS, Scope  # noqa: E402
from core import pad_reference  # noqa: E402
from core.report import (_HEADERS, annotate_image, export_csv,  # noqa: E402
                         export_excel, export_pdf)
from core.roi_generator import RuleBook, generate_rois, roi_rect  # noqa: E402
from vision import position_detection  # noqa: E402
from vision.image_preprocess import safe_crop  # noqa: E402

ROOT = RES_DIR if FROZEN else _PKG_ROOT
USER_ROOT = USER_DIR

# 工程档案优先用用户目录，缺失时回退到出厂只读资源；不复制 33MB 参考图。
_USER_PROJECT = USER_ROOT / "projects" / "OTM500"
_RES_PROJECT = ROOT / "projects" / "OTM500"
PROJECT = (_USER_PROJECT if (_USER_PROJECT / "project.json").is_file()
           else _RES_PROJECT)
GOLDEN = PROJECT / "reference" / "top_backlight.bmp"

# 已配准待检图优先取用户 tmp；冻结包首次运行时回退到出厂 _internal/tmp。
_USER_CURRENT = TMP_DIR / "_aligned_probe.npy"
_RES_CURRENT = ROOT / "tmp" / "_aligned_probe.npy"
CURRENT = (_USER_CURRENT if _USER_CURRENT.is_file() else _RES_CURRENT)

REPORT_DIR = USER_ROOT / "reports" / "Altium输出目录评估_20261110"
ACCEPT_DIR = REPORT_DIR / "V051_产线放行回放"
RECOMMENDED_DIR = ACCEPT_DIR / "推荐口径"
MISSING_DIR = ACCEPT_DIR / "缺件安全"
DEFAULT_DES = ["U26", "U27", "U28", "U29", "U42", "U46", "U52",
               "R99", "D19", "C240"]
KEY_DES = ["U2", "U26", "U27", "U28", "U29", "D19", "P7"]
MISSING_TARGETS = ["U2", "U26", "U46", "U52"]


def _load():
    cfg = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
    rules = json.loads(config_path("inspection_rules.json").read_text(encoding="utf-8"))
    if not GOLDEN.is_file():
        raise RuntimeError(f"基准图不存在：{GOLDEN}")
    if not CURRENT.is_file():
        raise RuntimeError(
            f"已配准待检图不存在：{CURRENT}。请先运行一次 GUI 检验生成 "
            "USER_DIR/tmp/_aligned_probe.npy，或确认冻结包出厂资源包含该文件。")
    db = ComponentDB.load(PROJECT / "components.json")
    cs = CalibrationSet.load(PROJECT / "calibration" / "calibration.json")
    book = RuleBook()
    golden = imread(GOLDEN)
    current = np.load(CURRENT)
    if golden is None or current is None:
        raise RuntimeError("真实板图像读取失败")
    if golden.shape[:2] != current.shape[:2]:
        raise RuntimeError(f"两图尺寸不一致 {golden.shape} vs {current.shape}")
    return cfg, rules, db, cs, book, golden, current


def probe(cfg, rules, db, cs, book, golden, current, designators):
    """快速逐位号探查：本体位移 / 焊盘位移 / 相对位移。"""
    pad_cfg = cfg.get("pad_reference", {}) or {}
    t = AffineTransform.from_dict(cs.top.transform)
    sx, sy = t.scale_px_per_mm()
    mm_per_px = (1 / sx, 1 / sy)
    g_grad = pad_reference.gradient_magnitude(
        golden, pad_cfg.get("gradient_blur_ksize", 3))
    c_grad = pad_reference.gradient_magnitude(
        current, pad_cfg.get("gradient_blur_ksize", 3))
    margin = float(cfg["roi"]["margin_ratio"])
    by = db.by_designator()
    out = {}
    print(f"{'位号':<6}{'pad':>4}{'本体dx,dy':>16}{'焊盘dx,dy':>16}"
          f"{'相对mm':>9}{'NCC':>7}{'权威':>6}  说明")
    print("-" * 100)
    for des in designators:
        c = by.get(des)
        if c is None:
            print(f"{des:<6}  位号不存在")
            continue
        rect = roi_rect(c)
        layout = pad_reference.pad_layout(c, book, t, pad_cfg,
                                          image_wh=(golden.shape[1], golden.shape[0]))
        ps = pad_reference.measure_pad_shift(g_grad, c_grad, layout, pad_cfg)
        p = {"valid": False, "dx_px": 0.0, "dy_px": 0.0, "dist_mm": 0.0, "ncc": 0.0}
        if rect:
            srect = _expand(rect, margin, (golden.shape[1], golden.shape[0]))
            gp = safe_crop(golden, rect, border_value=0)
            cs_patch = safe_crop(current, srect, border_value=0)
            p = position_detection.measure(
                gp, cs_patch, (rect[0] - srect[0], rect[1] - srect[1]),
                mm_per_px=mm_per_px, rules=rules)
        rel = pad_reference.relative_displacement(
            p.get("dx_px", 0.0), p.get("dy_px", 0.0), ps, mm_per_px)
        auth = pad_reference.has_authority(layout, ps, pad_cfg)
        out[des] = {
            "layout": layout.to_dict(), "pad_shift": ps.to_dict(),
            "body": {k: p.get(k) for k in
                     ("valid", "dx_px", "dy_px", "dx_mm", "dy_mm", "dist_mm", "ncc")},
            "relative_mm": rel, "authoritative": auth,
        }
        body_s = f"{p.get('dx_px', 0):+.1f},{p.get('dy_px', 0):+.1f}" if p.get("valid") else "n/a"
        print(f"{des:<6}{len(layout.pads):>4}{body_s:>16}"
              f"{f'{ps.dx_px:+.1f},{ps.dy_px:+.1f}' if ps.valid else 'invalid':>16}"
              f"{f'{rel[2]:.3f}' if rel else 'n/a':>9}"
              f"{ps.ncc:>7.3f}{str(auth):>6}  {ps.reason or '证据一致'}")
    return out


def _draw_evidence(golden, current, c, layout, ps, p, des, out_png):
    """并排画标准/待检局部：青框=焊盘窗口，红箭头=实测焊盘位移，黄/紫=本体名义/实测中心。"""
    import cv2
    # roi_rect 返回 (x1,y1,x2,y2)，不是 (x,y,w,h)
    rx1, ry1, rx2, ry2 = roi_rect(c)
    x, y, w, h = rx1, ry1, rx2 - rx1, ry2 - ry1
    pad = max(140, int(max(w, h) * 0.9))
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(golden.shape[1], x + w + pad), min(golden.shape[0], y + h + pad)
    tiles = []
    for img in (golden, current):
        tile = img[y0:y1, x0:x1].copy()
        for s in layout.pads:
            hw, hh = max(4, int(s.w_px * 0.7)), max(4, int(s.h_px * 0.7))
            u, v = int(round(s.u_px)) - x0, int(round(s.v_px)) - y0
            cv2.rectangle(tile, (u - hw, v - hh), (u + hw, v + hh), (255, 255, 0), 2)
            if ps.valid:
                cv2.arrowedLine(tile, (u, v),
                                (int(round(u + ps.dx_px)), int(round(v + ps.dy_px))),
                                (0, 0, 255), 2, tipLength=0.4)
        cv2.rectangle(tile, (x - x0, y - y0), (x - x0 + w, y - y0 + h),
                      (0, 255, 255), 2)
        cv2.circle(tile, (int(round(c.pixel_x)) - x0, int(round(c.pixel_y)) - y0),
                   6, (0, 255, 255), -1)
        if p.get("valid"):
            cv2.circle(tile,
                       (int(round(c.pixel_x + p["dx_px"])) - x0,
                        int(round(c.pixel_y + p["dy_px"])) - y0),
                       6, (255, 0, 255), -1)
        tiles.append(tile)
    out = np.vstack(tiles)
    cv2.putText(out, "GOLDEN 0010   CYAN=body/ROI  YELLOW=pad window  RED=pad shift  MAGENTA=body peak",
                (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.putText(out, "CURRENT 0016", (12, tiles[0].shape[0] + 26),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2, cv2.LINE_AA)
    imwrite(out_png, out)
    return out_png


def full(cfg, rules, cs, book, golden, current, designators, out_dir):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = {}
    for tag, enabled in (("p1_on", True), ("p1_off", False)):
        c2 = copy.deepcopy(cfg)
        c2["pad_reference"]["enabled"] = enabled
        # run_inspection 会把检测中心回写进 Component，必须每次重新加载档案
        db = ComponentDB.load(PROJECT / "components.json")
        t0 = time.time()
        res = run_inspection(
            golden, current, db, cs, "top", book=book, cfg=c2, rules=rules,
            out_dir=str(out_dir / tag), auto_align=False, save_crops=False,
            golden_path=str(GOLDEN), current_path=str(CURRENT))
        res.save(str(out_dir / f"pad_replay_{tag}.json"))
        results[tag] = res
        s = res.summary
        print(f"[{tag}] {time.time() - t0:.1f}s  "
              f"PASS {s['PASS']} / FAIL {s['FAIL']} / REVIEW {s['REVIEW']} / SKIP {s['SKIP']}；"
              f"pad auth={s['pad_reference_authoritative']} "
              f"resolved={s['pad_reference_resolved_offsets']} "
              f"guard_resolved={s['pad_reference_guard_resolved']} "
              f"unavailable={s['pad_reference_unavailable']}")
    by_on = {i.designator: i for i in results["p1_on"].items}
    by_off = {i.designator: i for i in results["p1_off"].items}
    print("\n" + "=" * 104)
    print(f"{'位号':<7}{'P0/P1off':>22}{'P1on':>22}{'本体mm':>9}{'相对mm':>9}"
          f"{'焊盘px':>16}{'NCC':>7}{'脚':>7}")
    print("-" * 104)
    rows = []
    for des in designators:
        a, b = by_on.get(des), by_off.get(des)
        if a is None or b is None:
            continue
        row = {
            "designator": des,
            "p1_off": {"verdict": b.verdict, "defect": b.defect_type,
                       "dist_mm": b.dist_mm, "reason": b.reason},
            "p1_on": {"verdict": a.verdict, "defect": a.defect_type,
                      "dist_mm": a.dist_mm,
                      "relative_mm": a.pad_relative_dist_mm,
                      "pad_shift_px": list(a.pad_shift_px),
                      "pad_ncc": a.pad_shift_ncc,
                      "pad_pads": f"{a.pad_shift_pads}/{a.pad_shift_total_pads}",
                      "authoritative": a.pad_reference_used,
                      "reason": a.reason, "notes": a.notes},
        }
        rows.append(row)
        print(f"{des:<7}{b.verdict + '/' + (b.defect_type or '-'):>22}"
              f"{a.verdict + '/' + (a.defect_type or '-'):>22}"
              f"{a.dist_mm:>9.3f}{a.pad_relative_dist_mm:>9.3f}"
              f"{f'({a.pad_shift_px[0]:+.1f},{a.pad_shift_px[1]:+.1f})' if a.pad_shift_px else '-':>16}"
              f"{a.pad_shift_ncc:>7.2f}{a.pad_shift_pads:>4}/"
              f"{a.pad_shift_total_pads:<3}")
    (out_dir / "pad_reference_key_items.json").write_text(
        json.dumps({"rows": rows,
                    "summary_on": results["p1_on"].summary,
                    "summary_off": results["p1_off"].summary},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    # 生成 U46 / U26 证据图
    t = AffineTransform.from_dict(cs.top.transform)
    pad_cfg = cfg.get("pad_reference", {}) or {}
    db = ComponentDB.load(PROJECT / "components.json")
    by = db.by_designator()
    g_grad = pad_reference.gradient_magnitude(golden)
    c_grad = pad_reference.gradient_magnitude(current)
    for des in ("U46", "U26", "U52"):
        c = by.get(des)
        if not c:
            continue
        layout = pad_reference.pad_layout(c, book, t, pad_cfg,
                                          image_wh=(golden.shape[1], golden.shape[0]))
        ps = pad_reference.measure_pad_shift(g_grad, c_grad, layout, pad_cfg)
        a = by_on.get(des)
        p = {"valid": bool(a and a.pad_reference_used),
             "dx_px": a.dx_px if a else 0.0, "dy_px": a.dy_px if a else 0.0}
        png = out_dir / f"P1_焊盘位移证据_{des}.png"
        _draw_evidence(golden, current, c, layout, ps, p, des, png)
        print(f"[证据] {png}")
    return results


def _item_view(i):
    """把关键 ItemResult 压成验收 JSON 可读字段。"""
    if i is None:
        return None
    return {
        "verdict": i.verdict, "defect_type": i.defect_type,
        "reason": i.reason, "dist_mm": round(float(i.dist_mm), 4),
        "pad_relative_dist_mm": round(float(i.pad_relative_dist_mm), 4),
        "confidence": round(float(i.confidence), 4),
        "gray_confidence": round(float(i.gray_confidence), 4),
        "confidence_source": i.confidence_source,
        "pad_conf_override": bool(i.pad_conf_override),
        "center_evidence_ok": bool(i.center_evidence_ok),
        "pad_shift_ncc": round(float(i.pad_shift_ncc), 4),
        "pad_shift_pads": f"{i.pad_shift_pads}/{i.pad_shift_total_pads}",
        "checks": list(i.checks), "category": i.category,
        "polarity": i.polarity,
    }


def _export_bundle(res, golden, out_dir, prefix):
    """按固定文件名导出完整报表，不写 SQLite（验收产物不污染运行数据库）。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "json": res.save(out_dir / f"{prefix}_inspection_result.json"),
        "csv": export_csv(res, out_dir / f"{prefix}_检验结果.csv"),
        "xlsx": export_excel(res, out_dir / f"{prefix}_检验报告.xlsx"),
        "pdf": export_pdf(res, out_dir / f"{prefix}_检验报告.pdf"),
        "annotated": annotate_image(
            golden, res, out_dir / f"{prefix}_缺陷标注图.png", scale=0.5),
    }
    return {k: str(v) if v else None for k, v in files.items()}


def _check(checks, name, ok, detail=""):
    item = {"name": name, "ok": bool(ok), "detail": str(detail)}
    checks.append(item)
    print(f"[验收] {'OK' if ok else 'FAIL'} {name}"
          + (f"：{detail}" if detail else ""))
    return bool(ok)


def _verify_report(files, label, checks):
    from openpyxl import load_workbook
    csv_path = Path(files["csv"])
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f))
    wb = load_workbook(Path(files["xlsx"]), read_only=True, data_only=True)
    try:
        cols = [c.value for c in next(wb["全量结果"].iter_rows(max_row=1))]
        labels = [r[0] for r in wb["检验汇总"].iter_rows(min_col=1, max_col=1,
                                                      values_only=True)]
    finally:
        wb.close()
    need = {"置信度来源", "灰度置信度", "置信度回退", "本体中心证据",
            "焊盘位移(px)", "相对偏移(mm)", "焊盘判据"}
    ok = (header == _HEADERS and cols == _HEADERS and need.issubset(header)
          and "置信度证据回退(v0.5.1)" in labels
          and "保护带离群闸门(v0.5.1)" in labels
          and all(Path(files[k]).is_file() and Path(files[k]).stat().st_size > 0
                  for k in ("json", "csv", "xlsx", "pdf", "annotated")))
    _check(checks, f"{label}报表 29 列审计与文件完整性", ok,
           f"CSV/XLSX={len(header)}/{len(cols)} 列，"
           f"5 类交付物齐全，JSON/Excel/PDF/CSV/标注图均非空")


def acceptance(cfg, rules, cs, book, golden, current, full_results,
               p1_replay_dir):
    """v0.5.1 产线放行验收：推荐口径 + 缺件安全 + P1 开/关 + 报表审计。"""
    ACCEPT_DIR.mkdir(parents=True, exist_ok=True)
    RECOMMENDED_DIR.mkdir(parents=True, exist_ok=True)
    MISSING_DIR.mkdir(parents=True, exist_ok=True)

    proj = json.loads((PROJECT / "project.json").read_text(encoding="utf-8"))
    scope = proj.get("inspection_scope")
    if not scope:
        raise RuntimeError("OTM500 档案缺少 inspection_scope，拒绝按老口径验收")
    sc = Scope(scope)
    fp = json.loads(config_path("footprint_library.json").read_text(
        encoding="utf-8"))
    checks = []
    t0 = time.time()

    # 1) 配置与口径
    pr = rules["offset"]["pad_relative"]
    cfo = pr.get("confidence_gate_override", {}) or {}
    pbg = pr.get("protection_band_gate", {}) or {}
    _check(checks, "规则版本与修复开关",
           rules["meta"]["version"] == "rules-0.5.1"
           and bool(cfo.get("enabled")) and float(cfo.get("min_pad_ncc", 0)) >= 0.70
           and float(cfo.get("min_center_evidence", 0)) > 0
           and bool(pbg.get("enabled")),
           f"{rules['meta']['version']}；置信度回退 + 保护带闸门 enabled")
    _check(checks, "OTM500 推荐档案口径",
           scope.get("preset") == "recommended"
           and sc.checks_for("R12") == ["missing"]
           and sc.checks_for("C12") == ["missing"]
           and set(sc.checks_for("U2")) == set(ALL_CHECKS),
           Scope(scope).text())
    _check(checks, "CAD 真值与 P1 配置",
           fp["meta"]["version"] == "footprints-0.3.0"
           and fp["meta"]["pad_truth"] == "pad-truth-0.1.0"
           and fp["pcblib_truth"]["version"] == "pcblib-truth-0.1.0"
           and len(fp["pcblib_truth"]["footprints"]) == 54
           and bool(cfg["pad_reference"]["enabled"]),
           f"{fp['meta']['version']} / {fp['meta']['pad_truth']} / "
           f"{fp['pcblib_truth']['version']} / "
           f"{len(fp['pcblib_truth']['footprints'])} 封装 / P1 enabled")

    # 2) 推荐口径真实板回放（440 项）
    db = ComponentDB.load(PROJECT / "components.json")
    rec = run_inspection(
        golden, current, db, cs, "top", book=book, cfg=cfg, rules=rules,
        out_dir=str(RECOMMENDED_DIR), auto_align=False, save_crops=True,
        light="surface", scope=scope, image_wh=(golden.shape[1], golden.shape[0]),
        golden_path=str(GOLDEN), current_path=str(CURRENT))
    rec.save(RECOMMENDED_DIR / "inspection_result_recommended.json")
    rec_files = _export_bundle(rec, golden, RECOMMENDED_DIR, "推荐口径_OTM500_V051")
    rec_by = {i.designator: i for i in rec.items}
    s = rec.summary
    _check(checks, "推荐口径 440 项判定分布",
           (s["PASS"], s["FAIL"], s["REVIEW"], s["SKIP"]) == (438, 0, 2, 0)
           and sorted(s["reviews"]) == ["D19", "P7"] and not s["defects"],
           f"PASS {s['PASS']} / FAIL {s['FAIL']} / REVIEW {s['REVIEW']} / "
           f"SKIP {s['SKIP']}，复核 {s['reviews']}")
    _check(checks, "推荐口径限项与策略生效",
           s["scope_limited_items"] >= 300
           and s["confidence_gate_overridden"] >= 5
           and bool(s["protection_band_gate_enabled"]),
           f"限项 {s['scope_limited_items']} 项，置信度回退 "
           f"{s['confidence_gate_overridden']} 项，保护带闸门复判 "
           f"{s['protection_band_resolved']} 项")
    bad_key = []
    for des in KEY_DES[:5]:  # U2/U26~U29 必须靠 P1 证据解除灰度总闸
        it = rec_by.get(des)
        if not (it and it.verdict == "PASS" and it.pad_conf_override
                and it.confidence_source == "pad_gradient"
                and it.center_evidence_ok
                and it.confidence > it.gray_confidence >= 0):
            bad_key.append(des)
    _check(checks, "U2/U26~U29 灰度总闸误杀已修复", not bad_key,
           "五颗 IC 均 PASS，保留灰度原值并以焊盘梯度置信度满足总闸"
           if not bad_key else f"异常位号 {bad_key}")
    _check(checks, "D19/P7 真异常/弱证据仍保留人工复核",
           rec_by.get("D19") and rec_by["D19"].verdict == "REVIEW"
           and rec_by.get("P7") and rec_by["P7"].verdict == "REVIEW",
           f"D19={rec_by.get('D19').defect_type if rec_by.get('D19') else '-'}；"
           f"P7={rec_by.get('P7').defect_type if rec_by.get('P7') else '-'}")
    _verify_report(rec_files, "推荐口径", checks)

    # 3) 合成缺件板安全对照（与推荐口径同档案、同规则）
    db_m = ComponentDB.load(PROJECT / "components.json")
    generate_rois(db_m, cs, "top", book, image_wh=(golden.shape[1], golden.shape[0]),
                  cfg=cfg)
    by_m = db_m.by_designator()
    missing_img = current.copy()
    erased = []
    for des in MISSING_TARGETS:
        c = by_m.get(des)
        rect = roi_rect(c) if c else None
        if not rect:
            raise RuntimeError(f"合成缺件板目标 {des} 无有效 ROI")
        x1, y1, x2, y2 = [int(v) for v in rect]
        band = current[max(0, y1 - 12):y1, x1:x2]
        if not band.size:
            band = current[y1:y2, max(0, x1 - 12):x1]
        bg = np.median(band.reshape(-1, 3), axis=0)
        cv2.rectangle(missing_img, (x1, y1), (x2, y2),
                      tuple(int(v) for v in bg.astype(np.uint8)), -1)
        erased.append(des)
    missing_png = MISSING_DIR / "合成缺件板_0016.png"
    imwrite(str(missing_png), missing_img)
    np.save(MISSING_DIR / "合成缺件板_0016.npy", missing_img)
    mis = run_inspection(
        golden, missing_img, db_m, cs, "top", book=book, cfg=cfg, rules=rules,
        out_dir=str(MISSING_DIR), auto_align=False, save_crops=True,
        light="surface", scope=scope,
        image_wh=(golden.shape[1], golden.shape[0]),
        golden_path=str(GOLDEN), current_path=str(missing_png))
    mis.save(MISSING_DIR / "inspection_result.json")
    mis_files = _export_bundle(mis, golden, MISSING_DIR, "缺件安全_OTM500_V051")
    mis_by = {i.designator: i for i in mis.items}
    bad_missing = []
    for des in MISSING_TARGETS:
        it = mis_by.get(des)
        if not (it and it.verdict == "FAIL" and "漏件" in it.defect_type
                and not it.pad_conf_override):
            bad_missing.append(des)
    _check(checks, "合成缺件板未被置信度回退放行", not bad_missing,
           f"抹除 {erased} 后全部 FAIL/漏件，且不触发 pad_conf_override"
           if not bad_missing else f"被误放行或漏检 {bad_missing}")
    _verify_report(mis_files, "缺件安全", checks)

    # 4) P1 开/关回归（full() 已在本模式前执行）
    on, off = full_results["p1_on"], full_results["p1_off"]
    so, sf = on.summary, off.summary
    _check(checks, "P1 开/关 440 项回归",
           (so["PASS"], so["FAIL"], so["REVIEW"], so["SKIP"]) == (419, 0, 21, 0)
           and (sf["PASS"], sf["FAIL"], sf["REVIEW"], sf["SKIP"]) == (413, 1, 26, 0)
           and so["confidence_gate_overridden"] >= 5
           and so["protection_band_resolved"] >= 8,
           f"开 {so['PASS']}/{so['FAIL']}/{so['REVIEW']}/{so['SKIP']}；"
           f"关 {sf['PASS']}/{sf['FAIL']}/{sf['REVIEW']}/{sf['SKIP']}")
    on_by = {i.designator: i for i in on.items}
    off_by = {i.designator: i for i in off.items}
    key = [d for d in KEY_DES[:5]]
    _check(checks, "关键 IC 在 P1 开关下证据一致",
           all(on_by.get(d) and on_by[d].verdict == "PASS" for d in key)
           and all(off_by.get(d) and off_by[d].verdict == "REVIEW" for d in key),
           "P1 on 五颗 PASS；P1 off 回到灰度总闸 REVIEW，证明修复由 P1 证据驱动")
    full_dir = Path(p1_replay_dir)
    full_files = {
        "p1_on_json": str(full_dir / "pad_replay_p1_on.json"),
        "p1_off_json": str(full_dir / "pad_replay_p1_off.json"),
        "key_items": str(full_dir / "pad_reference_key_items.json"),
        "evidence_U46": str(full_dir / "P1_焊盘位移证据_U46.png"),
        "evidence_U26": str(full_dir / "P1_焊盘位移证据_U26.png"),
        "evidence_U52": str(full_dir / "P1_焊盘位移证据_U52.png"),
    }
    _check(checks, "P1 回放证据文件完整",
           all(Path(v).is_file() and Path(v).stat().st_size > 0
               for v in full_files.values()),
           "开/关 JSON + 关键位号对照 + U46/U26/U52 证据图")

    all_ok = all(c["ok"] for c in checks)
    report = {
        "format": "PVI_V051_ACCEPTANCE",
        "version": "v3b11-candidate",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": round(time.time() - t0, 2),
        "all_ok": all_ok,
        "rules_version": rules["meta"]["version"],
        "config_versions": {
            "footprints": fp["meta"]["version"],
            "pad_truth": fp["meta"]["pad_truth"],
            "pcblib_truth": fp["pcblib_truth"]["version"],
            "scope_preset": scope.get("preset"),
        },
        "source_images": {
            "golden": str(GOLDEN), "golden_sha256": sha256_file(str(GOLDEN)),
            "current": str(CURRENT), "current_sha256": sha256_file(str(CURRENT)),
            "note": "golden=0010 彩色表面光；current=0016 已配准表面光",
        },
        "checks": checks,
        "recommended": {
            "summary": s, "reviews": s["reviews"], "defects": s["defects"],
            "key_items": {d: _item_view(rec_by.get(d)) for d in KEY_DES},
            "files": rec_files,
        },
        "missing_safety": {
            "summary": mis.summary, "targets": erased,
            "items": {d: _item_view(mis_by.get(d)) for d in MISSING_TARGETS},
            "files": {**mis_files, "synthetic_board_png": str(missing_png),
                      "synthetic_board_npy": str(MISSING_DIR / "合成缺件板_0016.npy")},
        },
        "p1_replay": {
            "on": {"summary": so, "reviews": so["reviews"],
                   "key_items": {d: _item_view(on_by.get(d)) for d in KEY_DES}},
            "off": {"summary": sf, "reviews": sf["reviews"],
                    "key_items": {d: _item_view(off_by.get(d)) for d in KEY_DES}},
            "files": full_files,
        },
    }
    out = ACCEPT_DIR / "验收结论.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"[验收] 结论文件：{out}")
    print(f"[验收] {'PASS' if all_ok else 'FAIL'} "
          f"{sum(c['ok'] for c in checks)}/{len(checks)} 项断言通过，"
          f"耗时 {report['elapsed_sec']}s")
    if not all_ok:
        raise AssertionError("V051 产线放行验收未通过，详见 " + str(out))
    return 0


def main():
    ap = argparse.ArgumentParser(description="P1 焊盘相对位移真实板回放")
    ap.add_argument("--probe-only", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--acceptance", action="store_true",
                    help="v0.5.1 产线放行验收：推荐口径 + 缺件安全 + P1 开/关 + 报表审计")
    ap.add_argument("--designators", default=",".join(DEFAULT_DES))
    ap.add_argument("--out-dir", default=str(REPORT_DIR / "P1回放"))
    args = ap.parse_args()
    des = [s.strip() for s in args.designators.split(",") if s.strip()]
    cfg, rules, db, cs, book, golden, current = _load()
    print(f"图像：golden={GOLDEN.name} {golden.shape} / current={CURRENT.name} {current.shape}")
    probe_data = probe(cfg, rules, db, cs, book, golden, current, des)
    (Path(args.out_dir)).mkdir(parents=True, exist_ok=True)
    (Path(args.out_dir) / "pad_probe.json").write_text(
        json.dumps(probe_data, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.acceptance:
        full_results = full(cfg, rules, cs, book, golden, current, des,
                            args.out_dir)
        return acceptance(cfg, rules, cs, book, golden, current,
                          full_results, args.out_dir)
    if args.full:
        full(cfg, rules, cs, book, golden, current, des, args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
