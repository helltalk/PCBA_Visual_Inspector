"""检验报告导出：Excel（多工作表）+ CSV + 缺陷标注图 + 简版 PDF。

报告明确写出能力边界与追溯信息（原始图/BOM/坐标 SHA-256、标定版本、规则版本），
不把「图像比对通过」写成「丝印型号已核验」。
"""
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .imutil import imwrite
from .inspection_engine import VERDICT_CN, VERDICT_SYMBOL
from .inspection_scope import checks_text

# v0.5.1：P1 判据列仍保持第 13~15 列，新增 4 列置信度证据审计；
# confidence 是「有效判定置信度」，灰度原值与来源必须一并留痕，避免把
# 焊盘梯度置信度误读成整片灰度 NCC。
_HEADERS = ["位号", "层", "封装", "型号", "器件类别", "检验项目", "极性属性", "判定", "缺陷类型",
            "ΔX(mm)", "ΔY(mm)", "本体偏移(mm)", "焊盘位移(px)", "相对偏移(mm)", "焊盘判据",
            "Δθ(°)", "置信度", "置信度来源", "灰度置信度", "置信度回退", "本体中心证据",
            "NCC", "位置公差(mm)", "角度公差(°)", "像素坐标", "ROI(px)",
            "判定依据", "标准切片", "当前切片"]


def _scope_text(i):
    return checks_text(i.checks) if getattr(i, "checks", None) else "—"


def _pad_shift_text(i):
    if not getattr(i, "pad_shift_total_pads", 0):
        return "—"
    p = getattr(i, "pad_shift_px", ()) or ()
    return f"({p[0]:+.1f},{p[1]:+.1f})" if len(p) == 2 else "—"


def _pad_evidence_text(i):
    total = int(getattr(i, "pad_shift_total_pads", 0) or 0)
    if not total:
        # P1 开启但该项无顶层贴片焊盘时，必须写「不适用 + 原因」；
        # 只有完全关闭 P1 且无审计原因时才写「未启用」。
        reason = str(getattr(i, "pad_reference_reason", "") or "").strip()
        return f"P1 不适用（{reason}）" if reason else "P1 未启用"
    head = f"{i.pad_shift_pads}/{total}脚 NCC{i.pad_shift_ncc:.2f}"
    if not getattr(i, "pad_reference_used", False):
        return head + " · 不具权威（回退本体判据）"
    return (head + f" · 一致±{i.pad_agreement_px:.1f}px · 权威"
            + (" · 本体掩码已关" if getattr(i, "body_mask_used", True) is False else ""))


def _pad_relative_text(i):
    """未取得 P1 权威时不把默认 0.0 写成「测到零偏移」。"""
    total = int(getattr(i, "pad_shift_total_pads", 0) or 0)
    if not total or not getattr(i, "pad_reference_used", False):
        return "—"
    return round(float(i.pad_relative_dist_mm), 4)


def _confidence_source_text(i):
    """置信度来源必须显式写出，不能让人把焊盘梯度当成灰度 NCC。"""
    src = getattr(i, "confidence_source", "gray") or "gray"
    return {"gray": "灰度NCC", "pad_gradient": "焊盘梯度NCC"}.get(src, str(src))


def _confidence_override_text(i):
    return "是" if getattr(i, "pad_conf_override", False) else "否"


def _center_evidence_text(i):
    return "成立" if getattr(i, "center_evidence_ok", False) else "未成立"


def _row(i):
    return [i.designator, i.layer, i.footprint, i.comment,
            getattr(i, "category", "") or "—", _scope_text(i),
            getattr(i, "polarity", "") or "—",
            f"{VERDICT_SYMBOL.get(i.verdict, '')} {VERDICT_CN.get(i.verdict, i.verdict)}",
            i.defect_type, i.dx_mm, i.dy_mm, i.dist_mm,
            _pad_shift_text(i), _pad_relative_text(i), _pad_evidence_text(i),
            i.dtheta_deg, i.confidence, _confidence_source_text(i),
            i.gray_confidence, _confidence_override_text(i), _center_evidence_text(i),
            i.ncc, i.tol_pos_mm, i.tol_ang_deg,
            f"({i.pixel_x:.0f},{i.pixel_y:.0f})",
            ",".join(str(round(v, 1)) for v in i.roi) if i.roi else "",
            i.reason, i.golden_crop, i.current_crop]


def export_csv(res, path):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(_HEADERS)
        for i in res.items:
            w.writerow(_row(i))
    return p


def export_excel(res, path):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    bold = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F4E79")
    fills = {"FAIL": PatternFill("solid", fgColor="F8CBAD"),
             "REVIEW": PatternFill("solid", fgColor="FFF2CC"),
             "PASS": PatternFill("solid", fgColor="E2EFDA"),
             "SKIP": PatternFill("solid", fgColor="EDEDED")}

    # 1) 汇总
    ws = wb.active
    ws.title = "检验汇总"
    s = res.summary
    rows = [
        ["PCBA 来料视觉检验报告", ""],
        ["软件", "PCBA Visual Inspector 0.1.0（离线）"],
        ["PCBA 型号", res.model],
        ["检验面", "TopLayer（正面）" if res.side == "top" else "BottomLayer（背面）"],
        ["成像通道", res.light],
        ["检验时间", res.timestamp],
        ["标准图 SHA-256", res.golden_sha256],
        ["待检图", res.current_path],
        ["规则版本", res.rules_version],
        ["标定状态", "已由基准点验证" if res.calibration_verified else "未验证（参考值）"],
        ["标定说明", res.calibration_note],
        ["配准方法", res.alignment.get("method", "")],
        ["配准得分", s.get("alignment_score", "")],
        ["两级标定一致性", s.get("consistency", {}).get("status", "")],
        ["", ""],
        ["总项数", s.get("total", 0)],
        ["✓ PASS 合格", s.get("PASS", 0)],
        ["✗ FAIL 异常", s.get("FAIL", 0)],
        ["? REVIEW 待人工", s.get("REVIEW", 0)],
        ["— SKIP 跳过", s.get("SKIP", 0)],
        ["异常位号", ", ".join(s.get("defects", [])[:40])],
        ["待复核位号", ", ".join(s.get("reviews", [])[:40])],
        ["检验项目口径", s.get("inspection_scope", "全部类别四项全检")],
        ["按口径限项的位号数", s.get("scope_limited_items", 0)],
        ["极性反向口径", f"polar_reverse_policy={s.get('polarity_policy', 'review')}；"
         f"本板有极性/方向性件 {s.get('polarity_polar_items', 0)} 项；"
         f"自动判退 {s.get('polarity_auto_reject', 0)} 项；"
         f"证据不足转复核 {s.get('polarity_review_weak_evidence', 0)} 项"],
        ["极性覆盖档案限项", "是" if s.get("polarity_override_scope") else
         "否（遵守档案检验项目口径）"],
        ["最大测得偏移(mm)", s.get("offset_mm_max", "")],
        ["P1 焊盘判据", "启用" if s.get("pad_reference_enabled") else
         "关闭（回退 v0.4 本体判据）"],
        ["P1 测量覆盖", f"有效测量 {s.get('pad_reference_measured', 0)} 项；"
         f"取得权威 {s.get('pad_reference_authoritative', 0)} 项；"
         f"证据不足回退 {s.get('pad_reference_unavailable', 0)} 项"],
        ["P1 消除表观偏移", f"{s.get('pad_reference_resolved_offsets', 0)} 项；"
         f"解除 P0 护栏 {s.get('pad_reference_guard_resolved', 0)} 项"],
        ["最大本体相对焊盘偏移(mm)", s.get("pad_relative_mm_max", "")],
        ["置信度证据回退(v0.5.1)",
         ("启用" if s.get("confidence_gate_enabled") else "关闭")
         + f"；本板 {s.get('confidence_gate_overridden', 0)} 项由焊盘梯度置信度满足总闸"
         + "（灰度原值、来源与中心实体证据见明细）"],
        ["保护带离群闸门(v0.5.1)",
         ("启用" if s.get("protection_band_gate_enabled") else "关闭")
         + f"；本板 {s.get('protection_band_resolved', 0)} 项保护带表观偏移复判为散布"],
        ["", ""],
        ["重要提示", "SKIP（基准未见元件/无背面图）不计入异常，需重新标定或补充图片后重检。"],
    ]
    for r in rows:
        ws.append(r)
    ws["A1"].font = Font(bold=True, size=15)
    for i in range(1, len(rows) + 1):
        ws.cell(i, 1).font = Font(bold=True) if ws.cell(i, 1).value else Font()
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 92

    # 2) 缺陷明细
    def sheet_with_items(title, items):
        sh = wb.create_sheet(title)
        sh.append(_HEADERS)
        for c in range(1, len(_HEADERS) + 1):
            sh.cell(1, c).font = bold
            sh.cell(1, c).fill = head_fill
            sh.cell(1, c).alignment = Alignment(horizontal="center", wrap_text=True)
        for i in items:
            sh.append(_row(i))
            row = sh.max_row
            sh.cell(row, 8).fill = fills.get(i.verdict, fills["SKIP"])
        widths = [12, 12, 18, 18, 16, 20, 16, 14, 16, 11, 11, 14, 16, 14, 34,
                  10, 10, 16, 14, 14, 16, 9, 14, 13, 16, 22, 62, 32, 32]
        for c, w in enumerate(widths, start=1):
            sh.column_dimensions[get_column_letter(c)].width = w
        sh.freeze_panes = "A2"
        return sh

    sheet_with_items("缺陷与复核",
                     [i for i in res.items if i.verdict in ("FAIL", "REVIEW")])
    sheet_with_items("全量结果", res.items)

    # 3) 能力与追溯
    cap = wb.create_sheet("能力边界与追溯")
    cap.append(["类别", "说明"])
    for c in (1, 2):
        cap.cell(1, c).font = bold
        cap.cell(1, c).fill = head_fill
    for n in res.capability_notes:
        cap.append(["能力边界", n])
    cap.append(["判定口径", "PASS / REVIEW / FAIL / SKIP 四级；临界带与低置信一律转人工复核"])
    cap.append(["规则单位", "位置 mm、角度 °；不是像素阈值，换倍率后规则无需重写"])
    cap.append(["追溯", "标准图、BOM、坐标文件 SHA-256 与标定/规则版本均写入 SQLite"])
    cap.append(["报告生成", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    cap.column_dimensions["A"].width = 20
    cap.column_dimensions["B"].width = 108
    for r in range(2, cap.max_row + 1):
        cap.cell(r, 2).alignment = Alignment(wrap_text=True, vertical="top")

    wb.save(str(p))
    return p


def annotate_image(golden_bgr, res, path, scale=1.0):
    """在标准图上标出 FAIL/REVIEW 的 ROI 与位号。"""
    img = golden_bgr.copy()
    if scale != 1.0:
        img = cv2.resize(img, None, fx=scale, fy=scale,
                         interpolation=cv2.INTER_AREA)
    for i in res.items:
        if i.verdict not in ("FAIL", "REVIEW") or not i.roi or len(i.roi) != 4:
            continue
        x, y, w, h = (float(v) * scale for v in i.roi)
        color = (0, 0, 255) if i.verdict == "FAIL" else (0, 200, 255)
        cv2.rectangle(img, (int(x), int(y)), (int(x + w), int(y + h)), color, 2)
        cv2.putText(img, f"{i.designator} {VERDICT_SYMBOL.get(i.verdict, '')}",
                    (int(x), max(14, int(y) - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    cv2.putText(img, f"{res.model}  FAIL={res.summary.get('FAIL', 0)} "
                     f"REVIEW={res.summary.get('REVIEW', 0)}  {res.timestamp}",
                (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    ok = imwrite(path, img, ".png")
    return Path(path) if ok else None


def export_pdf(res, path):
    """简版 PDF（reportlab 内置 STSong-Light 中文字体，无需外部字体文件）。"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                    TableStyle)

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        font = "STSong-Light"
    except Exception:
        font = "Helvetica"
    from copy import copy as _shallow_copy
    ss = getSampleStyleSheet()
    body = _shallow_copy(ss["BodyText"])
    body.fontName = font
    body.fontSize = 9
    title = _shallow_copy(ss["Title"])
    title.fontName = font
    title.fontSize = 16

    story = [Paragraph("PCBA 来料视觉检验报告", title), Spacer(1, 6)]
    s = res.summary
    info = [
        ["型号", res.model, "检验面", "正面" if res.side == "top" else "背面"],
        ["时间", res.timestamp, "通道", res.light],
        ["总项", s.get("total", 0), "异常", s.get("FAIL", 0)],
        ["待复核", s.get("REVIEW", 0), "跳过", s.get("SKIP", 0)],
        ["标定", "已验证" if res.calibration_verified else "未验证（参考值）",
         "规则", res.rules_version],
        ["检验口径", "按档案限定" if s.get("scope_limited_items") else "全部四项全检",
         "限项位号", s.get("scope_limited_items", 0)],
        ["极性反向", f"{s.get('polarity_policy', 'review')} / 判退 "
         f"{s.get('polarity_auto_reject', 0)} 项", "极性件",
         s.get("polarity_polar_items", 0)],
        ["P1 焊盘判据", "启用" if s.get("pad_reference_enabled") else "关闭",
         "权威 / 回退", f"{s.get('pad_reference_authoritative', 0)} / "
         f"{s.get('pad_reference_unavailable', 0)}"],
        ["消除表观偏移", f"{s.get('pad_reference_resolved_offsets', 0)} 项",
         "最大相对偏移", f"{s.get('pad_relative_mm_max', 0)} mm"],
        ["置信度回退", f"{s.get('confidence_gate_overridden', 0)} 项",
         "保护带复判", f"{s.get('protection_band_resolved', 0)} 项"],
    ]
    t = Table(info, colWidths=[22 * mm, 52 * mm, 22 * mm, 62 * mm])
    t.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EEF3F8")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#EEF3F8")),
    ]))
    story += [t, Spacer(1, 8),
              Paragraph("缺陷与待复核明细（偏移=本体表观；相对=本体−焊盘）", body),
              Spacer(1, 4)]
    data = [["位号", "类别", "检验项目", "判定", "缺陷", "偏移(mm)",
             "相对(mm)", "焊盘判据", "依据"]]
    for i in [x for x in res.items if x.verdict in ("FAIL", "REVIEW")][:40]:
        data.append([i.designator, getattr(i, "category", "") or "-",
                     _scope_text(i), VERDICT_CN.get(i.verdict, i.verdict),
                     i.defect_type or "-", f"{i.dist_mm:.3f}",
                     str(_pad_relative_text(i)), _pad_evidence_text(i),
                     i.reason[:46]])
    if len(data) == 1:
        data.append(["—", "—", "—", "无异常项", "—", "—", "—", "—", "—"])
    t2 = Table(data, colWidths=[14 * mm, 14 * mm, 17 * mm, 12 * mm,
                                17 * mm, 14 * mm, 13 * mm, 26 * mm, 47 * mm])
    t2.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), font),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story += [t2, Spacer(1, 10), Paragraph("能力边界与追溯", body)]
    for n in res.capability_notes[:6]:
        story.append(Paragraph("• " + n, body))
    story.append(Spacer(1, 6))
    story.append(Paragraph("标准图 SHA-256: " + (res.golden_sha256 or "-"), body))
    SimpleDocTemplate(str(p), pagesize=A4,
                      leftMargin=16 * mm, rightMargin=16 * mm).build(story)
    return p


def export_bundle(res, golden_bgr=None, out_dir=None, operator="OP001"):
    """一次性导出 Excel / CSV / 标注图 / PDF / JSON，并写入 SQLite。"""
    out = Path(out_dir or res.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    files = {
        "excel": export_excel(res, out / f"检验报告_{res.model}_{stamp}.xlsx"),
        "csv": export_csv(res, out / f"检验结果_{res.model}_{stamp}.csv"),
        "pdf": export_pdf(res, out / f"检验报告_{res.model}_{stamp}.pdf"),
        "json": res.save(out / "inspection_result.json"),
    }
    if golden_bgr is not None:
        files["annotated"] = annotate_image(
            golden_bgr, res, out / f"缺陷标注图_{res.model}_{stamp}.png", scale=0.5)
    try:
        from .database import InspectionDB
        db = InspectionDB()
        iid = db.save_inspection(res, operator=operator,
                                 result_json_path=str(files["json"]))
        db.close()
        files["inspection_id"] = iid
    except Exception as e:
        files["db_warning"] = f"{type(e).__name__}: {e}"
    return files
