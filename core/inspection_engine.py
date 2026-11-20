"""检验调度引擎：BOM/坐标决定「应该有什么」，视觉算法测位置与形态，规则统一判定。

三级判定 PASS / REVIEW / FAIL；临界带附近或置信度不足一律 REVIEW，
绝不让测量噪声直接判 FAIL。背光图不参与焊点缺陷判定。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .image_registration import align_current, consistency_check
from .paths import sha256_file, config_path
from .roi_generator import RuleBook, roi_rect
from .inspection_scope import Scope, CHECKS, ALL_CHECKS, checks_text
from . import pad_reference, polarity
from vision.component_detection import golden_has_component
from vision.image_preprocess import safe_crop
from vision import missing_detection, position_detection, rotation_detection

VERDICT_CN = {"PASS": "合格", "FAIL": "异常", "REVIEW": "待复核", "SKIP": "跳过"}
VERDICT_SYMBOL = {"PASS": "✓", "FAIL": "✗", "REVIEW": "?", "SKIP": "—"}


@dataclass
class ItemResult:
    designator: str
    side: str = ""
    layer: str = ""
    footprint: str = ""
    family: str = ""
    comment: str = ""
    pixel_x: float = 0.0
    pixel_y: float = 0.0
    cad_x: float = 0.0
    cad_y: float = 0.0
    rotation: float = 0.0
    roi: tuple = ()
    pad_center_mm: tuple = ()
    cad_center_px: tuple = ()
    roi_source: str = ""
    # P1 焊盘相对位移审计字段（enabled=false 时保持默认空值）
    pad_shift_px: tuple = ()          # 焊盘自身位移 (dx_px, dy_px)
    pad_shift_ncc: float = 0.0        # 匹配成功焊盘的平均梯度 NCC
    pad_shift_pads: int = 0           # 匹配成功焊盘数
    pad_shift_total_pads: int = 0     # 顶层贴片信号焊盘总数
    pad_agreement_px: float = 0.0     # 各焊盘位移最大差
    pad_relative_dx_mm: float = 0.0   # 本体 − 焊盘
    pad_relative_dy_mm: float = 0.0
    pad_relative_dist_mm: float = 0.0
    pad_reference_used: bool = False  # 是否取得判据权威
    pad_reference_reason: str = ""    # 不可用/未取得权威的原因
    # 焊盘窗口是否排除了本体投影；对小封装自适应关闭，P1 未启用时该字段无意义
    body_mask_used: bool = True
    verdict: str = "SKIP"
    defect_type: str = ""
    dx_mm: float = 0.0
    dy_mm: float = 0.0
    dx_px: float = 0.0
    dy_px: float = 0.0
    dist_mm: float = 0.0
    dtheta_deg: float = 0.0
    # 置信度口径（rules-0.5.1）：confidence 是「有效判定置信度」，当 P1 焊盘
    # 判据取得权威并解除灰度总闸时取焊盘梯度 NCC；灰度原值仍留在 gray_confidence，
    # confidence_source 标明来源，pad_conf_override 标记总闸被覆盖，保证可审计。
    confidence: float = 0.0
    gray_confidence: float = 0.0
    confidence_source: str = "gray"
    pad_conf_override: bool = False
    center_evidence_ok: bool = False  # 本体中心物理实体证据（缺件安全护栏）
    ncc: float = 0.0
    presence_ratio: float = 0.0
    tol_pos_mm: float = 0.0
    tol_ang_deg: float = 0.0
    reason: str = ""
    golden_crop: str = ""
    current_crop: str = ""
    notes: list = field(default_factory=list)
    category: str = ""          # 档案口径分组名
    checks: list = field(default_factory=list)   # 本项参与判定的检测通道
    polarity: str = ""          # 极性属性：有极性/方向性 · 对称两端片式 · 极性待确认
    polarity_reason: str = ""   # 极性判据（可审计）

    def to_dict(self):
        d = asdict(self)
        d["roi"] = list(self.roi)
        d["pad_center_mm"] = list(self.pad_center_mm)
        d["cad_center_px"] = list(self.cad_center_px)
        d["pad_shift_px"] = list(self.pad_shift_px)
        return d


@dataclass
class InspectionResult:
    model: str = ""
    side: str = "top"
    light: str = "backlight"
    timestamp: str = ""
    golden_path: str = ""
    golden_sha256: str = ""
    current_path: str = ""
    calibration_verified: bool = False
    calibration_note: str = ""
    alignment: dict = field(default_factory=dict)
    rules_version: str = ""
    items: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    capability_notes: list = field(default_factory=list)
    inspection_scope: dict = field(default_factory=dict)
    out_dir: str = ""

    def save(self, path=None):
        p = Path(path or (Path(self.out_dir) / "inspection_result.json"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "format": "PVI_INSPECTION", "version": "0.1.0",
            "model": self.model, "side": self.side, "light": self.light,
            "timestamp": self.timestamp, "golden_path": self.golden_path,
            "golden_sha256": self.golden_sha256,
            "current_path": self.current_path,
            "calibration_verified": self.calibration_verified,
            "calibration_note": self.calibration_note,
            "alignment": self.alignment, "rules_version": self.rules_version,
            "summary": self.summary, "capability_notes": self.capability_notes,
            "inspection_scope": self.inspection_scope,
            "items": [i.to_dict() for i in self.items],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return p


def _expand(rect, margin_ratio, image_wh):
    x1, y1, x2, y2 = rect
    w, h = x2 - x1, y2 - y1
    dx, dy = int(w * margin_ratio), int(h * margin_ratio)
    return (max(0, x1 - dx), max(0, y1 - dy),
            min(image_wh[0], x2 + dx), min(image_wh[1], y2 + dy))


def body_center_evidence(m, min_edge):
    """本体中心「有物理实体」的证据，跨板灰度 NCC 失效时仍可判定在位。

    取本体中心块（不含四周焊盘）的纹理/边缘/异色三类证据，任一显著成立即认为
    元件本体仍在。这是置信度证据回退的关键安全护栏：缺件板（哪怕焊盘裸露、
    P1 梯度匹配更强）的中心块被抹空，三项证据同时为 0，因此不可能被回退放行。
    返回 (是否成立, 人类可读的证据描述)。
    """
    b = (m or {}).get("current_body") or {}
    dev = float(b.get("center_deviation", 0.0) or 0.0)
    edge = float(b.get("center_edge_ratio", 0.0) or 0.0)
    color = float(b.get("center_color_ratio", 0.0) or 0.0)
    present = bool((m or {}).get("present_in_place"))
    ok = bool(present or edge >= min_edge or dev >= min_edge
              or color >= min_edge)
    desc = (f"center_edge={edge:.3f}/center_dev={dev:.3f}/"
            f"center_color={color:.3f}/in_place={present}")
    return ok, desc


def cad_truth_guard(c, p, use_cad_truth, guard_px):
    """检测中心与 CAD 真值的偏差护栏。

    返回 (dev_px, hit)。CAD 真值重建的 ROI 若被检测中心大幅拉走，
    优先怀疑标定/ROI，而不是元件贴偏；hit=True 时调用方必须冻结 ROI 并转 REVIEW。
    """
    if not (use_cad_truth and getattr(c, "roi_source", "") == "CAD_PNP_PCBLIB"
            and getattr(c, "cad_center_px", None) and p.get("valid")):
        return 0.0, False
    det_x = c.pixel_x + float(p.get("dx_px", 0.0))
    det_y = c.pixel_y + float(p.get("dy_px", 0.0))
    dev = math.hypot(det_x - float(c.cad_center_px[0]),
                     det_y - float(c.cad_center_px[1]))
    return dev, dev > float(guard_px)


def _save_crop(out_dir, designator, tag, patch):
    if patch is None or patch.size == 0:
        return ""
    p = Path(out_dir) / "crops" / f"{designator}_{tag}.png"
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        cv2.imencode(".png", patch)[1].tofile(str(p))
        return str(p)
    except OSError:
        return ""


def run_inspection(golden_bgr, current_bgr, db, cal_set, side="top",
                   book: RuleBook = None, cfg=None, rules=None,
                   out_dir=None, light=None, auto_align=True,
                   current_path="", golden_path="", image_wh=None,
                   save_crops=True, limit=None, scope=None):
    """对一块待检板执行整面检验。

    scope 为档案级检验项目口径（project.json["inspection_scope"]）；
    不传或老档案无该字段时按四项全检，行为与 v0.3 一致。
    """
    book = book or RuleBook()
    scope_resolver = Scope(scope)
    cfg = cfg or json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
    roi_cfg = cfg.get("roi", {})
    use_cad_truth = bool(roi_cfg.get("use_cad_truth", False))
    cad_guard_px = float(roi_cfg.get("cad_truth_guard_px", 12.0))
    cad_guard_hits = 0
    rules = rules or book.rules
    light = light or cfg["image"].get("default_light", "surface")
    if golden_bgr is None or current_bgr is None:
        raise ValueError("标准图或待检图为空")
    if image_wh is None:
        image_wh = (golden_bgr.shape[1], golden_bgr.shape[0])
    cal = cal_set.side(side)
    if not cal.transform:
        raise ValueError(f"{side} 面尚未完成坐标标定")

    out_dir = str(out_dir or (Path("reports") / datetime.now().strftime("%Y%m%d_%H%M%S")))
    Path(out_dir).mkdir(parents=True, exist_ok=True)

    res = InspectionResult(
        model=db.model, side=side, light=light,
        timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        golden_path=golden_path, golden_sha256=sha256_file(golden_path) if golden_path else "",
        current_path=current_path,
        calibration_verified=bool(cal.verified),
        calibration_note=(cal.verified_note or
                          ("已由基准点拟合" if cal.verified else "未经基准点验证")),
        rules_version=rules["meta"]["version"], out_dir=out_dir,
        capability_notes=list(rules.get("capability_boundary", [])),
        inspection_scope=scope_resolver.data,
    )

    # 待检图配准
    if auto_align:
        al = align_current(golden_bgr, current_bgr,
                           cfg["alignment"]["method_priority"],
                           cfg["alignment"]["ecc_max_iterations"],
                           cfg["alignment"]["ecc_termination_eps"])
        aligned = al["aligned_bgr"]
        res.alignment = {k: v for k, v in al.items() if k != "aligned_bgr"}
        res.alignment["warp"] = (al["warp"].tolist() if isinstance(al["warp"], np.ndarray)
                                 else al["warp"])
        if not al["ok"]:
            res.capability_notes.append("自动配准未通过，本次结果仅供人工复核：" + al["note"])
    else:
        aligned = current_bgr
        res.alignment = {"ok": True, "method": "skipped", "score": 1.0,
                         "note": "操作员选择跳过自动配准（假定两图已对齐）"}
    if aligned.shape[:2] != golden_bgr.shape[:2]:
        aligned = cv2.resize(aligned, (golden_bgr.shape[1], golden_bgr.shape[0]))

    # ── P1 焊盘相对位移：初始化与梯度图（每板只算一次）──────────────────
    # 放在配准之后，保证 golden_bgr 与 aligned 是同一坐标系的两张图。
    pad_cfg = cfg.get("pad_reference", {}) or {}
    pad_enabled = bool(pad_cfg.get("enabled", False))
    pad_override = bool(rules.get("offset", {})
                        .get("pad_relative", {}).get("cad_guard_override", True))
    pad_authority_min = int(pad_cfg.get("min_signal_pads_for_authority", 4))
    pad_min_match = int(pad_cfg.get("min_matched_pads", 2))
    # rules-0.5.1 判定策略：置信度总闸的 P1 证据回退 / 保护带离群闸门统一入口
    pad_rel_cfg = rules.get("offset", {}).get("pad_relative", {})
    cfo_cfg = pad_rel_cfg.get("confidence_gate_override", {}) or {}
    conf_override_enabled = bool(cfo_cfg.get("enabled", False))
    conf_override_pad_ncc = float(cfo_cfg.get("min_pad_ncc", 0.70))
    conf_override_center = float(cfo_cfg.get("min_center_evidence", 0.08))
    conf_override_presence_min = float(cfo_cfg.get("min_presence", 0.20))
    conf_override_presence_max = float(cfo_cfg.get("max_presence", 3.0))
    prot_band_cfg = pad_rel_cfg.get("protection_band_gate", {}) or {}
    prot_band_gate_enabled = bool(prot_band_cfg.get("enabled", False))
    pad_measured = pad_authoritative = pad_unavailable = pad_guard_resolved = 0
    pad_resolved = pad_conf_overridden = prot_band_resolved = 0
    g_grad = c_grad = None
    if pad_enabled:
        g_grad = pad_reference.gradient_magnitude(
            golden_bgr, pad_cfg.get("gradient_blur_ksize", 3))
        c_grad = pad_reference.gradient_magnitude(
            aligned, pad_cfg.get("gradient_blur_ksize", 3))

    # 物理换算
    from .coordinate_transform import AffineTransform
    t = AffineTransform.from_dict(cal.transform)
    sx, sy = t.scale_px_per_mm()
    mm_per_px = (1 / sx if sx else 1.0, 1 / sy if sy else 1.0)
    three = rules["three_level"]
    pass_r, fail_r = float(three["pass_ratio"]), float(three["fail_ratio"])
    min_conf = float(three["min_confidence"])
    fail_min_conf = float(three.get("fail_min_confidence", min_conf))
    margin = float(rules["missing"]["search_margin_ratio"])
    off_cfg = rules.get("offset", {})
    offset_ncc_fail_min = float(off_cfg.get("ncc_fail_min", 0.0))
    orient_cfg = rules.get("orientation", {})
    polar_policy = str(orient_cfg.get("polar_reverse_policy", "review")).lower()
    polar_fail_ncc = float(orient_cfg.get("polar_fail_min_ncc_best", 0.60))
    polar_fail_gain = float(orient_cfg.get("polar_fail_min_gain", 0.15))
    polar_fail_angles = {str(a) for a in
                         (orient_cfg.get("polar_fail_angles") or
                          ["180", "mirror_lr", "mirror_ud", "90", "270"])}
    polar_override_scope = bool(orient_cfg.get("polar_override_scope", False))
    polar_auto_reject = 0
    polar_review_weak = 0

    # 测量能力护栏（ISO 14253-1 保护带思路）：整板低倍率成像下，模板匹配的
    # 重复性噪声约 1.2~1.4 px。若规格公差（如 0603 的 0.1mm≈1.7px）小于
    # 测量不确定度，就不可能做出可信的 PASS/FAIL，必须把有效公差抬到可分辨
    # 下限，否则噪声会被当成缺陷。该下限完全可在规则文件里关闭/调整。
    mm_per_px_avg = 0.5 * (mm_per_px[0] + mm_per_px[1])
    noise_floor_px = float(three.get("noise_floor_px", 3.0))
    uncertainty_mm = noise_floor_px * mm_per_px_avg
    capability_guard = bool(three.get("capability_guard", True))
    plausible_mm = float(three.get("plausible_offset_mm", 1.0))
    res.capability_notes.append(
        f"位置判定能力下限：1px≈{mm_per_px_avg:.4f}mm，测量不确定度 U≈"
        f"{uncertainty_mm:.3f}mm（{noise_floor_px:.1f}px）。PASS 阈值取 "
        "max(0.8×规格公差, U)；若需判定更小位移，请提高成像倍率/清晰度并重新做重复性标定。")
    res.capability_notes.append(
        "对称片式元件（0603/0805 等）的 90° 错向在整板低倍率图上无法可靠自动检出："
        "旋转前后轮廓近似，角度通道区分度不足，需表面光高倍率成像或人工复核。")
    res.capability_notes.append(
        f"方向/极性口径（v0.4）：极性按位号/封装三态分类（{polarity.summary(rules)['polar_prefixes']} "
        f"等前缀为有极性件，R/C/L 默认对称）。元件在位证据成立即不判漏件；"
        f"有极性/方向性件方向不一致且证据充分时按 polar_reverse_policy="
        f"{polar_policy} 自动判退（护栏：变体 NCC≥{polar_fail_ncc:.2f}、"
        f"增益≥{polar_fail_gain:.2f}、0°NCC 不可信）；证据不足或极性未确认一律转人工复核。"
        "对称两端片式 180° 电气等效，仍按 symmetric_180_accept 转人工复核或放行，"
        "不因本次策略改变。软件判定的是「与标准图方向一致性」，无法读出 Pin1 丝印或字符极性，"
        "绝对极性正确性仍需表面光丝印图 / CAD 极性数据确认，自动判退项保留切片供复核。")
    if not polar_override_scope:
        res.capability_notes.append(
            "极性自动判退遵守档案级检验项目口径：该类别未启用「方向/极性」检验时"
            "不判退，只在备注里留痕；如需极性红线覆盖档案限项，把 "
            "orientation.polar_override_scope 设为 true。")
    if not scope_resolver.is_full:
        res.capability_notes.insert(
            0, "本档案按器件类别限定了检验项目：" + scope_resolver.text() +
            "。未启用的通道仍测量并把观测值写入结果备注，但不产生异常 / 待复核结论；"
            "报告「检验项目」列标明每项实际参与判定的通道，不能以本报告代替未检项目的放行。")
    weak_baseline_count = 0
    offset_records = []

    comps = [c for c in db.components if c.side == side]
    if limit:
        comps = comps[:limit]
    for c in comps:
        it = ItemResult(
            designator=c.designator, side=c.side, layer=c.layer,
            footprint=c.footprint_pnp or c.footprint_bom, family=c.family,
            comment=c.comment_bom or c.comment_pnp,
            pixel_x=round(c.pixel_x, 1), pixel_y=round(c.pixel_y, 1),
            cad_x=c.cad_x, cad_y=c.cad_y, rotation=c.rotation,
            roi=c.roi, tol_pos_mm=c.tol_pos_mm, tol_ang_deg=c.tol_ang_deg,
            pad_center_mm=tuple(getattr(c, "pad_center_mm", ()) or ()),
            cad_center_px=tuple(getattr(c, "cad_center_px", ()) or ()),
            roi_source=str(getattr(c, "roi_source", "") or ""),
        )
        it.category, enabled = scope_resolver.resolve(c.designator)
        checks = set(enabled)
        it.checks = [k for k in CHECKS if k in checks]
        pol = polarity.classify(
            c.designator, footprint=c.footprint_pnp or c.footprint_bom,
            family=c.family, comment=c.comment_bom or c.comment_pnp,
            symmetry_deg=c.symmetry_deg, rules=rules)
        it.polarity = pol["label"]
        it.polarity_reason = pol["reason"]
        rect = roi_rect(c)
        if rect is None:
            it.reason = "无有效 ROI"
            res.items.append(it); continue
        g_patch = safe_crop(golden_bgr, rect, border_value=0)
        if g_patch is None:
            it.reason = "标准图 ROI 裁剪失败"
            res.items.append(it); continue
        srect = _expand(rect, margin, image_wh)
        c_search = safe_crop(aligned, srect, border_value=0)
        if c_search is None:
            it.reason = "待检图邻域裁剪失败"
            res.items.append(it); continue
        nominal = (rect[0] - srect[0], rect[1] - srect[1])

        # 基准有效性护栏：Golden 里没元件的位号不参与判定
        # （强暗/亮轮廓 OR 中心纹理+异色弱证据，避免表面光小元件被整批误跳过）
        ok, gs = golden_has_component(g_patch, light, rules=rules)
        if not ok:
            it.verdict = "SKIP"
            it.reason = ("基准 ROI 未见完整元件，需复核坐标标定/封装尺寸；"
                         "不判 NG、不计入异常")
            it.notes.append(gs.get("reason", ""))
            res.items.append(it); continue
        if gs.get("evidence") == "weak":
            it.notes.append("基准本体轮廓为弱证据（表面光小元件），漏件判定以模板匹配为准")

        from vision.template_matching import core_offset
        cox, coy = core_offset(g_patch)
        m = missing_detection.assess(g_patch, c_search,
                                     (nominal[0] + cox, nominal[1] + coy),
                                     light=light, rules=rules)
        p = position_detection.measure(g_patch, c_search, nominal,
                                       mm_per_px=mm_per_px, rules=rules)
        # P0 护栏先记「原始命中」；P1 若能用焊盘证据解释成局部对位残差，再解除。
        cad_guard_dev_px, cad_guard_hit_raw = cad_truth_guard(
            c, p, use_cad_truth, cad_guard_px)
        if cad_guard_hit_raw:
            cad_guard_hits += 1
        cad_guard_hit = cad_guard_hit_raw

        # ── P1：焊盘自身位移（局部对位残差估计）────────────────────────
        # 只有 PcbLib 顶层贴片焊盘 + 梯度 NCC 证据一致时才取得判据权威；
        # 证据不足静默回退本体-NCC，原因写入审计字段，绝不凭空放行。
        pad_shift = pad_reference.PadShiftResult()
        p1_authoritative = False
        rel_dx_mm = rel_dy_mm = rel_dist_mm = 0.0
        if pad_enabled:
            layout = pad_reference.pad_layout(c, book, t, pad_cfg,
                                              image_wh=image_wh)
            if len(layout.pads) >= pad_min_match:
                pad_shift = pad_reference.measure_pad_shift(
                    g_grad, c_grad, layout, pad_cfg)
            else:
                pad_shift = pad_reference.PadShiftResult(
                    reason=layout.note or
                    f"仅 {len(layout.pads)} 个可用顶层贴片焊盘")
            if pad_shift.valid:
                pad_measured += 1
            else:
                pad_unavailable += 1
            p1_authoritative = pad_reference.has_authority(
                layout, pad_shift, pad_cfg)
            if p1_authoritative:
                pad_authoritative += 1
                if p.get("valid"):
                    rel = pad_reference.relative_displacement(
                        p.get("dx_px", 0.0), p.get("dy_px", 0.0),
                        pad_shift, mm_per_px)
                    if rel:
                        rel_dx_mm, rel_dy_mm, rel_dist_mm = rel
        # 关闭 P1 时审计字段保持空值，明确表示「本项未测焊盘」，而不是测到 0
        if pad_enabled:
            it.pad_shift_px = pad_shift.shift_px
            it.pad_shift_ncc = round(float(pad_shift.ncc), 4)
            it.pad_shift_pads = pad_shift.matched_pads
            it.pad_shift_total_pads = pad_shift.total_pads
            it.pad_agreement_px = round(float(pad_shift.agreement_px), 3)
            it.pad_relative_dx_mm = rel_dx_mm
            it.pad_relative_dy_mm = rel_dy_mm
            it.pad_relative_dist_mm = rel_dist_mm
            it.pad_reference_used = p1_authoritative
            it.pad_reference_reason = pad_shift.reason
            it.body_mask_used = bool(pad_shift.body_mask_used)

        r = rotation_detection.measure(g_patch, safe_crop(aligned, rect, border_value=0),
                                       symmetry_deg=c.symmetry_deg, rules=rules)
        it.presence_ratio = m["presence_ratio"]
        it.ncc = m["ncc"]
        # 灰度置信度原值先落在 gray_confidence；满足 P1 证据回退条件时，
        # 下面的置信度总闸才把 it.confidence 换成焊盘梯度置信度。
        it.gray_confidence = round(float(p.get("confidence", 0)), 3)
        it.confidence = it.gray_confidence
        if p.get("valid"):
            it.dx_mm, it.dy_mm, it.dist_mm = p["dx_mm"], p["dy_mm"], p["dist_mm"]
            it.dx_px, it.dy_px = float(p.get("dx_px", 0.0)), float(p.get("dy_px", 0.0))
        if r.get("valid"):
            it.dtheta_deg = r["delta_deg"]
        # 档案口径：未启用的通道照常测量，观测值写进备注留痕，只是不参与判定。
        # 方向变体 NCC 同时是 v0.3 的「元件在位」证据，绝不能因未启用方向检验而跳过。
        o = m.get("orientation", {})
        if "offset" not in checks and p.get("valid"):
            obs = (f"Δ={rel_dist_mm:.3f}mm（本体−焊盘，本体表观 "
                   f"{p['dist_mm']:.3f}mm）" if p1_authoritative
                   else f"Δ={p['dist_mm']:.3f}mm")
            it.notes.append(f"位置观测（本档案未启用位置偏移判定）："
                            f"{obs}, NCC={p.get('ncc', 0):.2f}")
        if "rotation" not in checks and r.get("valid"):
            it.notes.append(f"角度观测（本档案未启用角度异常判定）："
                            f"Δθ={r['delta_deg']:.1f}°")
        if "orientation" not in checks:
            it.notes.append(f"方向观测（本档案未启用方向检验，仅作在位证据）："
                            f"0°NCC={o.get('ncc_0', 0):.2f}, 最佳"
                            f"{o.get('best_orientation', '0')}="
                            f"{o.get('ncc_best', 0):.2f}")
        if "missing" not in checks:
            it.notes.append(f"缺件观测（本档案未启用漏件判定）："
                            f"名义位置本体占比 {m['presence_ratio']:.2f}")

        tol, ang_tol = c.tol_pos_mm, c.tol_ang_deg
        # 规格阈值 vs 能力阈值：测量不确定度 U 以内的位移与 0 不可区分，不应
        # 制造人工复核；只有在 U 之上再留 fail_ratio 倍保护带才自动判 FAIL。
        spec_pass, spec_fail = pass_r * float(tol), fail_r * float(tol)
        pass_thr = max(spec_pass, uncertainty_mm) if capability_guard else spec_pass
        fail_thr = (max(spec_fail, fail_r * uncertainty_mm)
                    if capability_guard else spec_fail)

        # ── P1 决策：用焊盘证据解释表观位移 ─────────────────────────────
        # 被测值换成「本体 − 焊盘」；pass/fail 阈值与能力护栏完全沿用 v0.4。
        d_eff = (rel_dist_mm if p1_authoritative and p.get("valid")
                 else (float(p["dist_mm"]) if p.get("valid") else None))
        p1_clears_guard = bool(p1_authoritative and p.get("valid")
                               and rel_dist_mm <= pass_thr)
        if pad_override and p1_clears_guard and cad_guard_hit_raw:
            cad_guard_hit = False
            pad_guard_resolved += 1
        if p1_authoritative and p.get("valid"):
            if rel_dist_mm <= pass_thr:
                if float(p["dist_mm"]) > pass_thr:
                    pad_resolved += 1
                it.notes.append(
                    f"P1 焊盘判据：本体表观 {p['dist_mm']:.3f}mm、焊盘同移 "
                    f"({pad_shift.dx_px:+.1f},{pad_shift.dy_px:+.1f})px"
                    f"（梯度 NCC {pad_shift.ncc:.2f}，{pad_shift.matched_pads}/"
                    f"{pad_shift.total_pads} 脚一致），本体相对焊盘 "
                    f"{rel_dist_mm:.3f}mm ≤ {pass_thr:.3f}mm → "
                    "局部对位残差，不判位置偏移")
            else:
                it.notes.append(
                    f"P1 焊盘判据：本体表观 {p['dist_mm']:.3f}mm、焊盘位移 "
                    f"({pad_shift.dx_px:+.1f},{pad_shift.dy_px:+.1f})px，"
                    f"本体相对焊盘 {rel_dist_mm:.3f}mm > {pass_thr:.3f}mm → "
                    "按真实贴偏判定")
            off_label = "本体相对焊盘偏移"
            off_desc = (f"，{off_label}：本体表观 {p['dist_mm']:.3f}mm，焊盘同移 "
                        f"({pad_shift.dx_px:+.1f},{pad_shift.dy_px:+.1f})px，"
                        f"焊盘 NCC {pad_shift.ncc:.2f}/{pad_shift.matched_pads}脚")
        else:
            off_label = "位置偏移"
            off_desc = ""
        if cad_guard_hit_raw:
            if cad_guard_hit:
                it.notes.append(
                    f"标定/ROI异常：检测中心偏离 CAD 真值 {cad_guard_dev_px:.1f}px"
                    f"（阈值 {cad_guard_px:.1f}px）；已冻结 CAD ROI，不据此判缺陷")
            else:
                it.notes.append(
                    f"P0 护栏命中（检测中心偏离 CAD 真值 {cad_guard_dev_px:.1f}px"
                    f" > {cad_guard_px:.1f}px），但 P1 焊盘证据证实为局部对位残差；"
                    "不判标定/ROI异常，CAD 偏差已留审计字段")

        reasons, defects = [], []
        verdict = "PASS"
        # 先登记本项的位移观测，循环结束后用整板分布统一判定「真离群」还是
        # 「跨板贴装散布/配准残差」。reasons/defects 为可变列表，引用保持有效。
        offset_records.append((it, d_eff, p, reasons, defects, checks))
        rev = bool(o.get("reversed_suspect"))
        if m.get("weak_baseline"):
            weak_baseline_count += 1
            it.notes.append("基准本体轮廓证据不足：本通道不对该位号做漏件判定")

        # ── 方向/极性异常：元件在位但方向不一致（疑似焊反）────────────────
        # 旧链路只有「有 / 没有元件」二值口径，字模或端头明暗反过来时强通道
        # body_ratio 与 0° NCC 同时塌掉，就被误判成漏件，再把 NCC 峰漂移误判
        # 成位置偏移。这里显式增加第三种状态，并保留客户质量口径的可配置性。
        # 档案未启用方向检验时，方向变体仍用于判定「元件在位」，只是不输出方向结论。
        # 档案口径 / 极性红线：默认遵守 scope；polar_override_scope=true 时，
        # 有极性件的方向异常不受该类别限项影响。
        allow_orient = bool(
            "orientation" in checks
            or (polar_override_scope and rev and pol["kind"] == polarity.POLAR))
        if rev and allow_orient:
            tag = str(o.get("best_orientation", "0"))
            angle_txt = (f"{tag}°" if tag.isdigit()
                         else {"mirror_lr": "左右镜像", "mirror_ud": "上下镜像"}
                         .get(tag, tag))
            n_best = float(o.get("ncc_best", 0.0))
            n_zero = float(o.get("ncc_0", 0.0))
            gain = float(o.get("orientation_gain", 0.0))
            in_place_min = float(orient_cfg.get("ncc_in_place_min", 0.55))
            # 自动判退是不可逆的放行动作，必须四项证据同时成立：
            # 最佳变体足够像、增益足够大、0° 匹配明确不可信、角度属于可判退变体。
            evidence_ok = bool(n_best >= polar_fail_ncc
                               and gain >= polar_fail_gain
                               and n_zero < in_place_min
                               and tag in polar_fail_angles)
            reasons.append(
                f"元件在位但方向不一致：{angle_txt} 变体 NCC {n_best:.2f} "
                f"明显优于 0° 的 {n_zero:.2f}（+{gain:.2f}）；在位证据 "
                f"{m.get('in_place_channel', 'n/a')}，不判漏件、不给位置偏移数值")
            it.notes.append(
                "方向不变 NCC：" + "/".join(
                    f"{k}={v:.2f}" for k, v in (o.get("scores") or {}).items()))
            it.notes.append(f"极性属性：{pol['label']}（{pol['reason']}）")
            it.notes.append(
                f"自动判退证据：变体 NCC {n_best:.2f}（≥{polar_fail_ncc:.2f}）、"
                f"增益 {gain:.2f}（≥{polar_fail_gain:.2f}）、0°NCC {n_zero:.2f}"
                f"（需 <{in_place_min:.2f}）、变体 {tag}"
                f"{'∈' if tag in polar_fail_angles else '∉'}可判退角度表；"
                f"综合{'成立' if evidence_ok else '不成立'}")
            if pol["kind"] == polarity.POLAR:
                # ── 有极性 / 有方向性件：反向自动判退 ─────────────────────
                if polar_policy == "pass":
                    it.notes.append("按 orientation.polar_reverse_policy=pass 放行")
                elif polar_policy == "fail" and evidence_ok:
                    verdict = "FAIL"
                    defects.append("极性反向（自动判退）")
                    reasons.append(
                        f"{pol['label']}件方向异常（{angle_txt}），四项证据全部成立，"
                        "按 orientation.polar_reverse_policy=fail 自动判退（FAIL）；"
                        "已保存标准/待检切片供复核，最终极性以丝印图或 CAD 极性数据为准")
                    polar_auto_reject += 1
                elif polar_policy == "fail":
                    verdict = "REVIEW"
                    defects.append("疑似极性反向（证据不足）")
                    reasons.append("方向证据未同时满足自动判退护栏，为避免误判退转人工复核")
                    polar_review_weak += 1
                else:
                    verdict = "REVIEW"
                    defects.append("方向/极性异常（疑似焊反）")
            elif pol["kind"] == polarity.NONPOLAR:
                it.notes.append("对称两端片式元件 180° 电气等效；有极性件"
                                "（二极管/电解电容/IC）反向需核对 Pin1/极性标记")
                if tag == "180" and bool(orient_cfg.get("symmetric_180_accept", False)):
                    it.notes.append("按 orientation.symmetric_180_accept=true 放行")
                elif tag == "180":
                    verdict = "REVIEW"
                    defects.append("方向异常（疑似焊反）")
                    reasons.append("对称片式 180° 反向默认转人工复核；若贵厂判为可接受，"
                                   "把 orientation.symmetric_180_accept 设为 true")
                else:
                    verdict = "REVIEW"
                    defects.append("方向异常（疑似错向）")
                    reasons.append(f"{angle_txt} 错向在整板低倍率图上无法可靠自动判定，"
                                   "转人工复核，不自动判退")
            else:
                verdict = "REVIEW"
                defects.append("方向异常（极性待确认）")
                reasons.append("极性属性未确认，保守转人工复核，绝不自动判退")
        elif rev:
            it.notes.append(
                f"检测到方向差异（最佳 {o.get('best_orientation', '0')}），"
                "但本档案该类别未启用方向/极性检验；方向变体 NCC 已作为在位证据，"
                "本项不判漏件、不判方向异常、不叠加位置偏移")
            if pol["kind"] == polarity.POLAR:
                it.notes.append(
                    f"注意：{c.designator} 属{pol['label']}，方向异常按新口径本应自动判退，"
                    "但本档案关闭了该类别的方向检验；如需极性红线覆盖档案限项，"
                    "把 orientation.polar_override_scope 设为 true")

        # 缺件：置信度取「名义位置本体消失」的证据强度，而非邻域里那个相似物的 NCC
        missing_conf = max(0.0, 1.0 - m["presence_ratio"])
        # 只有档案启用了漏件判定、且确实判成漏件时，才阻断位置/角度结论
        missing_judged = bool("missing" in checks and m["likely_missing"])
        if not rev and missing_judged:
            it.confidence = round(missing_conf, 3)
            if missing_conf >= fail_min_conf:
                verdict = "FAIL"; defects.append("漏件")
            else:
                verdict = "REVIEW"; defects.append("疑似漏件")
            reasons.append(f"名义位置本体占比 {m['presence_ratio']:.2f}（基准证据 "
                           f"{m.get('golden_evidence', m['golden_body']['body_ratio']):.3f}"
                           f"/{m.get('evidence_channel', 'strong')} 通道）、"
                           f"邻域 NCC {m['ncc']:.2f}；"
                           f"三种在位证据（0° 邻域 / 方向不变 / 中心结构）均不成立")
        # 位置偏移：已判漏件或方向异常时不再叠加偏移结论；档案未启用则不判。
        # P1 开启且取得权威时，d 已经是「本体 − 焊盘」的相对位移。
        if not rev and not missing_judged and "offset" in checks:
            if p.get("valid"):
                d = float(d_eff if d_eff is not None else p["dist_mm"])
                # 超出物理合理范围的位移不可能是真实贴装偏差，只可能是模板匹
                # 配歧义（错锁到相邻同类元件）或配准异常，一律转人工复核。
                if d > plausible_mm:
                    if verdict != "FAIL":
                        verdict = "REVIEW"
                    reasons.append(f"偏移 {d:.3f}mm{off_desc} 超出物理合理范围 "
                                   f"({plausible_mm:.2f}mm)，疑似模板匹配歧义，转人工复核")
                elif d > fail_thr:
                    if (it.confidence >= fail_min_conf
                            and float(p.get("ncc", 0.0)) >= offset_ncc_fail_min):
                        verdict = "FAIL"; defects.append("位置偏移")
                        reasons.append(f"偏移 {d:.3f}mm{off_desc} "
                                       f"> {fail_thr:.3f}mm"
                                       f"（规格 {float(tol):.3f}mm / 能力阈值 U={uncertainty_mm:.3f}mm）")
                    else:
                        if verdict != "FAIL":
                            verdict = "REVIEW"
                        reasons.append(f"偏移 {d:.3f}mm{off_desc} 超差但置信度 "
                                       f"{it.confidence:.2f} < {fail_min_conf:.2f} "
                                       f"或 NCC {p.get('ncc', 0):.2f} < "
                                       f"{offset_ncc_fail_min:.2f}，转人工复核")
                elif d > pass_thr:
                    if verdict != "FAIL":
                        verdict = "REVIEW"
                    # v0.5.1 修复「保护带倒挂」：保护带项若不登记「位置偏移」缺陷，
                    # 下方跨板离群闸门（要求 "位置偏移" in defects）就不会复判它，
                    # 于是 0.22mm 卡死 REVIEW，而 >fail_thr 的 0.33mm 却先判 FAIL
                    # 再被闸门降级 PASS —— 偏移小的被拦、偏移大的反而放过。
                    # 这里让保护带项登记同一缺陷、进入同一闸门按本板 p99×1.10 复判；
                    # 未超本板离群下限的按跨板散布处理并留痕，超下限的仍保持 REVIEW。
                    if prot_band_gate_enabled and verdict == "REVIEW":
                        defects.append("位置偏移")
                    reasons.append(f"偏移 {d:.3f}mm{off_desc} 处于保护带 "
                                   f"({pass_thr:.3f}~{fail_thr:.3f}mm)，"
                                   + ("待本板重复性离群闸门复判"
                                      if prot_band_gate_enabled and "位置偏移" in defects
                                      else "转人工复核"))
            else:
                if verdict == "PASS":
                    verdict = "REVIEW"
                reasons.append(p.get("reason", "位置测量置信不足"))
        # 角度：去掉「仅 symmetry_deg==0 才判」的错误限制——对称件(如 180° 对称片式)
        # 若被旋转到非等效角度(如 30°/90°)同样属于错向，应判异常；只有恰好旋转到
        # symmetry_deg 整数倍(如 180°)才由 _angular_diff 折叠为 0 不判错。
        if not rev and not missing_judged and "rotation" in checks \
                and r.get("valid") and r["delta_deg"] > fail_r * ang_tol:
            verdict = "FAIL"; defects.append("角度异常")
            reasons.append(f"角度偏差 {r['delta_deg']:.1f}° > {fail_r * ang_tol:.1f}°")
        elif not r.get("valid") and r.get("reason"):
            # 角度区分度不足是能力说明，不是缺陷证据：只记入备注，
            # 不再污染每一条「判定依据」，让报告可读。
            it.notes.append("角度：" + r["reason"])
        # 置信度总闸：灰度置信度来自位置模板匹配，档案未启用位置判定时不能拿它制造复核。
        # v0.5.1 修复「跨板明暗差异误杀」：两块不同实物板的表面光灰度天然差异让 U2/U26
        # 等 IC 的灰度 NCC 只有 0.35~0.43，虽 P1 已用 32~100 脚梯度证明在位且位置正常，
        # 仍被本闸打回 REVIEW。满足下列**全部**护栏时才用焊盘梯度置信度替代灰度置信度：
        #   ① P1 取得判据权威 ② 焊盘梯度 NCC≥阈值 ③ 本体相对焊盘偏移≤pass_thr
        #   ④ 本体中心物理实体证据成立（center_edge/dev/color/in_place 任一）
        #   ⑤ presence_ratio 落在合理区间（挡住「元件掉了、裸焊盘反而更亮」的虚高）
        #   ⑥ 无方向反转/漏件/角度异常/CAD 护栏命中（这些都应保持各自结论）
        # 缺件安全性经合成实验验证：抹除本体后 P1 权威失效且中心三项证据全为 0，
        # 即使只保留裸焊盘，也不满足「P1 权威 + 中心实体 + presence 区间」组合。
        center_ok, center_desc = body_center_evidence(m, conf_override_center)
        presence = float(m["presence_ratio"])
        it.center_evidence_ok = center_ok
        if verdict == "PASS" and "offset" in checks and it.confidence < min_conf:
            pad_trust = bool(
                conf_override_enabled and p1_authoritative and p.get("valid")
                and pad_shift.valid
                and float(pad_shift.ncc) >= conf_override_pad_ncc
                and rel_dist_mm <= pass_thr
                and center_ok
                and conf_override_presence_min <= presence <= conf_override_presence_max
                and not rev and not missing_judged and not defects
                and not cad_guard_hit)
            if pad_trust:
                it.confidence = round(float(pad_shift.ncc), 3)
                it.confidence_source = "pad_gradient"
                it.pad_conf_override = True
                pad_conf_overridden += 1
                it.notes.append(
                    f"置信度总闸经 P1 焊盘证据回退：灰度置信度 "
                    f"{it.gray_confidence:.2f} < {min_conf:.2f}（跨板明暗/字模差异），"
                    f"但 {pad_shift.matched_pads}/{pad_shift.total_pads} 脚梯度 NCC "
                    f"{pad_shift.ncc:.2f} ≥ {conf_override_pad_ncc:.2f}、"
                    f"本体相对焊盘 {rel_dist_mm:.3f}mm ≤ {pass_thr:.3f}mm，"
                    f"且本体中心实体证据成立（{center_desc}）、占比 {presence:.2f} "
                    f"∈ [{conf_override_presence_min:.2f},"
                    f"{conf_override_presence_max:.2f}]，"
                    "以焊盘置信度满足总闸，不转人工复核")
            else:
                verdict = "REVIEW"
                reasons.append("整体匹配置信度不足，转人工复核")
        if not reasons:
            if "offset" in checks:
                shown = float(d_eff if d_eff is not None else it.dist_mm)
                reasons.append(f"偏移 {shown:.3f}mm{off_desc} ≤ {pass_thr:.3f}mm"
                               f"（规格 {float(tol):.3f}mm / 能力阈值 U={uncertainty_mm:.3f}mm）；"
                               f"NCC {m['ncc']:.2f}；本体占比 {m['presence_ratio']:.2f}")
            else:
                reasons.append(
                    f"仅启用 {checks_text(it.checks)}：在位证据成立"
                    f"（NCC {m['ncc']:.2f}，本体占比 {m['presence_ratio']:.2f}）；"
                    "未启用通道的观测值见备注，不参与判定")

        if cad_guard_hit:
            if verdict == "FAIL":
                it.notes.append("原自动 FAIL 因 ROI/CAD 真值偏差降级为 REVIEW")
            verdict = "REVIEW"
            defects.clear()  # 原位修改，保持 offset_records 里的引用有效
            defects.append("标定/ROI异常")
            reasons.append(
                f"检测中心与 CAD 真值偏差 {cad_guard_dev_px:.1f}px"
                f"（> {cad_guard_px:.1f}px），优先判为标定/ROI异常；"
                "冻结 CAD ROI，不据此判元件缺陷，转人工复核")
        it.verdict = verdict
        it.defect_type = "/".join(defects)
        it.reason = "；".join(reasons)

        # ── 检测后 ROI 回写：把显示框吸附到真实元件位置 ───────────────────────
        # 仅当位置检测有效且置信度足够、且未判漏件时才回写（漏件时元件并不在框内，
        # 回写会把空框挪到一个不存在的“检测中心”，反而误导）。回写只影响显示与报告
        # ROI；判定结论仍基于相对标称位置的偏移 dx/dy，不受影响。
        if (not cad_guard_hit) and (not rev) and (not missing_judged) \
                and p.get("valid") and p.get("confidence", 0.0) >= 0.5:
            corr = _snap_component_roi(c, p, cfg["roi"], sx, sy, image_wh)
            if corr is not None:
                corr_x, corr_y = corr
                it.pixel_x, it.pixel_y = round(corr_x, 1), round(corr_y, 1)
                it.roi = c.roi
                # 报告里的「待检图」切片同步对准真实元件
                if save_crops and verdict in ("FAIL", "REVIEW"):
                    it.current_crop = _save_crop(out_dir, c.designator, "current",
                                                 safe_crop(aligned, roi_rect(c), border_value=0))

        if not cal.verified:
            it.notes.append("标定未验证：结果仅供坐标映射演示，不可用于放行")
        if save_crops and verdict in ("FAIL", "REVIEW"):
            it.golden_crop = _save_crop(out_dir, c.designator, "golden", g_patch)
            it.current_crop = _save_crop(out_dir, c.designator, "current",
                                         safe_crop(aligned, rect, border_value=0))
        res.items.append(it)

    # ── 跨板重复性离群闸门（v0.3）──────────────────────────────────────────
    # 标准图与待检图是两块不同实物板时，正常贴装散布 + ECC 配准局部残差会产生
    # 0.25~0.37mm 的表观位移：肉眼完全看不出，却正好落在 1.2×U 自动判 FAIL 的
    # 区间里。单次 NCC 峰值无法区分「元件真的偏了」和「两块板本来就不一样」，
    # 因此用本板全部高置信样本的位移分布 p99 作为「真离群」下限；未超下限的
    # 只留观察备注，不判 NG。阈值随设备/光源/配准条件逐次自适应。
    stat_enabled = bool(off_cfg.get("statistical_outlier_gate", False))
    stat_ncc_min = float(off_cfg.get("stat_ncc_min", 0.70))
    stat_min_n = int(off_cfg.get("stat_min_samples", 30))
    q = float(off_cfg.get("stat_percentile", 0.99))
    # 离群统计只取「本档案启用了位置判定」的样本，口径外的位号不影响阈值
    dvals = sorted(d for _, d, pp, _, _, chk in offset_records
                   if d is not None and "offset" in chk
                   and float(pp.get("ncc", 0.0)) >= stat_ncc_min)
    stat_floor, pctl = 0.0, 0.0
    if stat_enabled and len(dvals) >= stat_min_n:
        k = (len(dvals) - 1) * q
        lo, hi = math.floor(k), math.ceil(k)
        pctl = (dvals[lo] if lo == hi
                else dvals[lo] * (hi - k) + dvals[hi] * (k - lo))
        stat_floor = max(pctl * float(off_cfg.get("stat_margin", 1.10)),
                         fail_r * uncertainty_mm)
        res.capability_notes.append(
            f"跨板贴装散布/配准残差：{len(dvals)} 个高置信样本位移 "
            f"p{q * 100:.0f}={pctl:.3f}mm，自动判「位置偏移」的离群下限取 "
            f"{stat_floor:.3f}mm；未超下限的表观位移不判 NG，仅留观察备注。")
        downgraded = 0
        for it, d, pp, reasons, defects, chk in offset_records:
            if (d is None or "offset" not in chk
                    or "位置偏移" not in defects or d > stat_floor):
                continue
            # 记录这是从保护带进来的项，供 reason 改写与计数区分
            from_protection_band = any(
                s.startswith("偏移 ") and "保护带" in s for s in reasons)
            defects.remove("位置偏移")
            for idx, s in enumerate(reasons):
                # v0.5.1：原条件只匹配含 ">" 的 FAIL 语句（"偏移 x > fail_thr"），
                # 保护带语句（"偏移 x 处于保护带 …"）不含 ">" 因而不被改写，会留下
                # 「不判位置偏移」与「处于保护带转人工复核」自相矛盾的判定依据。
                # 这里同时接纳三类位置原因：超差(>)、保护带(处于保护带)、
                # 超差低置信(超差但置信度)，统一改写成离群闸门结论。
                if s.startswith("偏移 ") and (
                        ">" in s or "保护带" in s or "超差但置信度" in s):
                    p1_tail = ""
                    if it.pad_reference_used:
                        p1_tail = (
                            f"；P1 焊盘相对位移 {it.pad_relative_dist_mm:.3f}mm、"
                            f"焊盘同移 ({it.pad_shift_px[0]:+.1f},"
                            f"{it.pad_shift_px[1]:+.1f})px")
                    reasons[idx] = (
                        f"偏移 {d:.3f}mm 未超本板重复性离群阈值 {stat_floor:.3f}mm"
                        f"（高置信样本 p{q * 100:.0f}={pctl:.3f}mm），"
                        "属跨板散布/配准局部残差，外观与在位证据一致，不判位置偏移"
                        + p1_tail)
            if not defects:
                # 与置信度总闸同口径：若 P1 焊盘证据已独立证实在位与位置正常，
                # 用其梯度置信度满足本闸，避免刚从保护带复判出来又被灰度总闸拦回。
                gate_conf = it.confidence
                pad_trust_gate = bool(
                    conf_override_enabled and it.pad_reference_used
                    and float(it.pad_shift_ncc) >= conf_override_pad_ncc
                    and float(it.pad_relative_dist_mm) <= pass_thr
                    and it.center_evidence_ok
                    and conf_override_presence_min <= it.presence_ratio
                    <= conf_override_presence_max)
                if pad_trust_gate:
                    gate_conf = max(gate_conf, float(it.pad_shift_ncc))
                    it.confidence = round(gate_conf, 3)
                    it.confidence_source = "pad_gradient"
                    if not it.pad_conf_override:
                        it.pad_conf_override = True
                        pad_conf_overridden += 1
                if "offset" in chk and gate_conf < min_conf:
                    it.verdict = "REVIEW"
                    reasons.append("整体匹配置信度不足，转人工复核")
                else:
                    it.verdict = "PASS"
                    if from_protection_band:
                        prot_band_resolved += 1
            it.defect_type = "/".join(defects)
            it.reason = "；".join(reasons)
            it.notes.append("位移已由整板重复性统计闸门复判为正常散布")
            downgraded += 1
        if downgraded:
            res.capability_notes.append(
                f"本次有 {downgraded} 项表观位移未超离群下限，已由「位置偏移」"
                "复判为正常跨板散布；仍建议同板复拍或局部高倍率成像复核。")

    cnt = {k: sum(1 for i in res.items if i.verdict == k)
           for k in ("PASS", "FAIL", "REVIEW", "SKIP")}
    if weak_baseline_count:
        res.capability_notes.append(
            f"有 {weak_baseline_count} 个位号在基准图上本体轮廓证据不足，"
            "本次不对其做漏件判定（避免把低对比元件误判成缺件）。")
    res.summary = {
        "measurement_uncertainty_mm": round(uncertainty_mm, 4),
        "effective_tol_floor_mm": round(uncertainty_mm, 4) if capability_guard else 0.0,
        "offset_outlier_floor_mm": round(stat_floor, 4),
        "offset_scatter_p99_mm": round(pctl, 4),
        "weak_baseline_count": weak_baseline_count,
        "cad_truth_guard_hits": cad_guard_hits,
        "pad_reference_enabled": pad_enabled,
        "pad_reference_measured": pad_measured,
        "pad_reference_authoritative": pad_authoritative,
        "pad_reference_unavailable": pad_unavailable,
        "pad_reference_resolved_offsets": pad_resolved,
        "pad_reference_guard_resolved": pad_guard_resolved,
        "confidence_gate_overridden": pad_conf_overridden,
        "confidence_gate_enabled": conf_override_enabled,
        "protection_band_gate_enabled": prot_band_gate_enabled,
        "protection_band_resolved": prot_band_resolved,
        "pad_relative_mm_max": round(max(
            [i.pad_relative_dist_mm for i in res.items] + [0.0]), 4),
        "total": len(res.items), **cnt,
        "fail_rate": round(cnt["FAIL"] / max(1, len(res.items)), 4),
        "offset_mm_max": round(max([i.dist_mm for i in res.items] + [0.0]), 4),
        "calibration_verified": bool(cal.verified),
        "alignment": res.alignment.get("method", ""),
        "alignment_score": round(float(res.alignment.get("score", 0)), 4),
        "consistency": consistency_check(cal, cfg["calibration"]["level1_consistency_warn_percent"]),
        "defects": [i.designator for i in res.items if i.verdict == "FAIL"],
        "reviews": [i.designator for i in res.items if i.verdict == "REVIEW"],
        "inspection_scope": scope_resolver.text(),
        "scope_groups": scope_resolver.summary(),
        "scope_limited_items": sum(1 for i in res.items
                                   if i.checks and len(i.checks) < len(ALL_CHECKS)),
        "polarity_policy": polar_policy,
        "polarity_auto_reject": polar_auto_reject,
        "polarity_review_weak_evidence": polar_review_weak,
        "polarity_polar_items": sum(1 for i in res.items
                                    if i.polarity == polarity.LABEL_CN[polarity.POLAR]),
        "polarity_override_scope": polar_override_scope,
    }
    if use_cad_truth:
        resolved_txt = (f"；其中 {pad_guard_resolved} 项经 P1 焊盘证据证实为"
                        "局部对位残差，未降级为 REVIEW" if pad_guard_resolved else "")
        res.capability_notes.append(
            "P0 CAD 真值 ROI：中心由 Pick&Place + PcbLib 焊盘阵列中心 + 四孔标定重建；"
            f"检测中心偏离 CAD 真值 > {cad_guard_px:.1f}px 的 {cad_guard_hits} 项"
            "按标定/ROI异常处理（冻结 CAD 框、转人工复核，不据此判元件缺陷）"
            + resolved_txt + "。")
    if pad_enabled:
        res.capability_notes.append(
            f"P1 焊盘相对位移判据：{pad_authoritative} 项取得判据权威"
            f"（≥{pad_authority_min} 个顶层贴片信号焊盘、梯度 NCC 与逐脚一致性成立），"
            f"{pad_measured} 项焊盘测量有效、{pad_unavailable} 项证据不足而回退本体-NCC 判据；"
            f"{pad_resolved} 项表观偏移经「焊盘与本体同移」判为局部对位残差、不判位置偏移。"
            "位置偏移被测值 = 本体位移 − 自身 PCB 焊盘位移，pass/fail 阈值与能力护栏不变。"
            "焊盘真值来自 .PcbLib signal_pads（54 封装/403 脚，已剔除散热过孔与中心裸露焊盘）；"
            "通孔件(layer 74)、<4 脚片式件以及证据不足者一律不取得判据权威，"
            "其微小贴偏仍需同板复拍或局部高倍率成像确认。")
        if conf_override_enabled:
            res.capability_notes.append(
                f"置信度证据回退（v0.5.1，{pad_conf_overridden} 项生效）：跨板明暗/字模"
                f"差异使整片灰度 NCC 天然偏低，对取得 P1 判据权威、焊盘梯度 NCC≥"
                f"{conf_override_pad_ncc:.2f}、相对偏移在 PASS 带内，且本体中心实体证据"
                f"（center_edge/dev/color ≥ {conf_override_center:.2f} 或 in_place）、"
                f"presence_ratio∈[{conf_override_presence_min:.2f},"
                f"{conf_override_presence_max:.2f}] 独立成立的项，"
                "以焊盘梯度置信度替代灰度置信度满足总闸。灰度原值保留于 gray_confidence，"
                "confidence_source=pad_gradient、pad_conf_override=true；"
                "方向反转/漏件/角度异常/CAD 护栏命中项一律不适用。缺件安全性经合成"
                "实验验证：抹除本体后 P1 权威失效、中心三项证据全为 0，不因本策略放行。")
        if prot_band_gate_enabled:
            res.capability_notes.append(
                f"保护带离群闸门统一入口（v0.5.1，{prot_band_resolved} 项被复判为散布）："
                "保护带项现在与超差项一样登记「位置偏移」缺陷并进入本板 p99 统计闸门，"
                "消除「偏移小的被拦、偏移大的反而放过」的倒挂；"
                "未超本板离群下限的按跨板散布处理并留痕，超下限的仍保持 REVIEW。")
    else:
        res.capability_notes.append(
            "P1 焊盘相对位移判据已关闭（system_config.json[pad_reference].enabled=false），"
            "位置偏移仍按 v0.4「本体 vs CAD 名义」判据，行为与 P0 一致。")
    if polar_auto_reject:
        res.capability_notes.append(
            f"本次有 {polar_auto_reject} 项有极性/方向性件方向异常按 "
            f"polar_reverse_policy={polar_policy} 自动判退（FAIL）；"
            "判退依据（极性判据 + 四项证据）写在各条「判定依据」与备注中，"
            "标准/待检切片已保存，建议出货前按丝印图或 CAD 极性数据复核。")
    return res


def core_w(patch, ratio=0.70):
    return max(8, int(patch.shape[1] * ratio))


def core_h(patch, ratio=0.70):
    return max(8, int(patch.shape[0] * ratio))


def _snap_component_roi(c, p, roi_cfg, sx, sy, image_wh):
    """把元件的检测结果回写到 ROI 与中心点，使显示框吸附到真实元件位置。

    返回 (corr_x, corr_y) 校正后的元件中心；若回写条件不满足返回 None。
    仅在位置检测有效、置信度≥0.5 且非漏件时由 run_inspection 调用。
    """
    if not p.get("valid"):
        return None
    if float(p.get("confidence", 0.0)) < 0.5:
        return None
    corr_x = c.pixel_x + float(p.get("dx_px", 0.0))
    corr_y = c.pixel_y + float(p.get("dy_px", 0.0))
    corr_x = max(0.0, min(image_wh[0], corr_x))
    corr_y = max(0.0, min(image_wh[1], corr_y))
    c.pixel_x, c.pixel_y = corr_x, corr_y
    # 用本体尺寸按标定比例重建框（与 roi_generator.generate_rois 同口径）
    lw_mm, lh_mm = float(c.body_mm[0]), float(c.body_mm[1])
    rot = c.rotation % 360
    if roi_cfg.get("swap_wh_on_rotation", True) \
            and (abs(rot - 90) < 1 or abs(rot - 270) < 1):
        lw_mm, lh_mm = lh_mm, lw_mm
    mratio = float(roi_cfg["margin_ratio"])
    if float(roi_cfg.get("small_body_mm_max", 0)) > 0 \
            and max(lw_mm, lh_mm) <= float(roi_cfg["small_body_mm_max"]):
        mratio = float(roi_cfg.get("small_margin_ratio", mratio))
    rw = max(roi_cfg["min_size_px"], min(roi_cfg["max_size_px"], lw_mm * mratio * sx))
    rh = max(roi_cfg["min_size_px"], min(roi_cfg["max_size_px"], lh_mm * mratio * sy))
    x2, y2 = min(corr_x + rw / 2.0, image_wh[0]), min(corr_y + rh / 2.0, image_wh[1])
    x0, y0 = max(0.0, corr_x - rw / 2.0), max(0.0, corr_y - rh / 2.0)
    rw, rh = max(4.0, x2 - x0), max(4.0, y2 - y0)
    c.roi = (round(x0, 2), round(y0, 2), round(rw, 2), round(rh, 2))
    return corr_x, corr_y
