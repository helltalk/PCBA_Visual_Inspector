"""元件 ROI 自动生成：封装尺寸(mm) → 像素检测区域。

尺寸来源优先级：
  ① 封装库中的精确规则（最长关键字匹配）
  ② 从封装名解析公制/英制尺寸代码（1608、8*10.5、14x14mm、0603…）
  ③ 默认值并标记 ESTIMATED

所有尺寸都是「本体参考尺寸」，正式检验应导入 Altium 封装库 / Gerber / IPC-356 的真实
本体与焊盘尺寸；本模块提供 override_roi() 支持逐个位号人工修正并持久化。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from .paths import config_path
from .image_registration import AffineTransform
from .pcblib_import import normalize_name

# 英制封装代码 → 公制本体尺寸 mm
IMPERIAL = {
    "0402": (1.0, 0.5), "0603": (1.6, 0.8), "0805": (2.0, 1.25),
    "1206": (3.2, 1.6), "1210": (3.2, 2.5), "1812": (4.5, 3.2),
    "2010": (5.0, 2.5), "2512": (6.4, 3.2), "0201": (0.6, 0.3),
}


@dataclass
class FootprintInfo:
    body_mm: tuple
    family: str
    estimated: bool
    source: str
    matched_pattern: str = ""
    pad_center_mm: tuple = ()      # CAD 焊盘阵列中心（PnP 原点 → 本体中心补偿量）
    body_source: str = ""          # silk / courtyard / spec / EIA 等
    origin_semantics: str = ""     # pnp_is_footprint_origin / pnp_is_pad_center / unknown
    cad_truth: bool = False        # 是否命中 .PcbLib 设计真值
    # P1 焊盘相对位移判据用的逐焊盘几何（来自 .PcbLib signal_pads()）：
    # tuple[dict]，每项 number/x_mm/y_mm/w_mm/h_mm/layer，封装局部坐标、Y 向上。
    signal_pads: tuple = ()
    # 信号焊盘阵列中心（封装局部 mm），供 PnP 原点语义换算；与 pad_center_mm 同源但
    # 不受 apply_pad_center 开关影响，P1 必须无条件拿到它才能定位焊盘窗口。
    signal_pad_center_mm: tuple = ()


class RuleBook:
    """封装库 + 检验规则 + .PcbLib 设计真值。"""

    def __init__(self, fp_path=None, rules_path=None):
        fp = json.loads(config_path("footprint_library.json").read_text(encoding="utf-8")
                        if fp_path is None else open(fp_path, encoding="utf-8").read())
        rl = json.loads(config_path("inspection_rules.json").read_text(encoding="utf-8")
                        if rules_path is None else open(rules_path, encoding="utf-8").read())
        self.fp_meta = fp.get("meta", {})
        self.fp_default = fp["default"]
        self.fp_rules = fp["rules"]
        self.rules = rl
        # .PcbLib 真值（可选）。精确名优先；归一化名仅在无歧义时回退。
        self.truth_cfg = fp.get("pcblib_truth") or {}
        self.truth_by_name = self.truth_cfg.get("footprints") or {}
        self.truth_by_norm = {}
        for raw, entry in self.truth_by_name.items():
            self.truth_by_norm.setdefault(normalize_name(raw), []).append((raw, entry))

    def _truth_for(self, name):
        if name in self.truth_by_name:
            return self.truth_by_name[name]
        variants = self.truth_by_norm.get(normalize_name(name), [])
        if len(variants) == 1:
            return variants[0][1]
        return None

    # ---- 尺寸 ----
    def footprint_info(self, name: str) -> FootprintInfo:
        key = str(name or "").upper().replace(" ", "")
        # ① 库中最长关键字匹配
        best, best_len = None, -1
        for rule in self.fp_rules:
            for pat in rule["patterns"]:
                p = pat.upper().replace(" ", "")
                if p in key and len(p) > best_len:
                    best, best_len = rule, len(p)

        body = tuple(best["body_mm"]) if best is not None else None
        family = best["family"] if best is not None else "GENERIC"
        estimated = bool(best.get("estimated", True)) if best is not None else True
        if best is None:
            source = "默认估算值 ESTIMATED"
        else:
            source = best.get("source") or (
                "封装库精确规则" if best_len >= 6 else "封装库关键字规则")
        matched = best["patterns"][0] if best is not None else ""
        body_source = str(best.get("body_source", "")) if best is not None else ""
        origin_semantics = str(best.get("origin_semantics", "")) if best is not None else ""
        pad_center = tuple(best.get("pad_center_mm") or ()) if best is not None else ()
        cad_truth = False
        signal_pads = ()
        signal_pad_center = ()

        # ② .PcbLib 设计真值：只对显式 selected_body_mm 的封装覆盖尺寸；
        #    pad_center 只对图像判决为「PnP=封装原点」的封装启用补偿。
        truth = self._truth_for(name)
        if truth and self.truth_cfg.get("enabled", False):
            cad_truth = True
            # P1：逐焊盘真值无条件读取，不受 apply_pad_center 影响。
            # apply_pad_center 只决定 P0 的 ROI 中心是否补偿，不能决定 P1 能否拿到焊盘。
            signal_pads = tuple(truth.get("signal_pads") or ())
            signal_pad_center = tuple(
                float(v) for v in
                (truth.get("signal_pad_center_mm") or truth.get("pad_center_mm") or ()))
            if truth.get("apply_body") and truth.get("selected_body_mm"):
                body = tuple(float(v) for v in truth["selected_body_mm"])
                estimated = False
                source = "PcbLib 设计真值"
                body_source = str(truth.get("body_source", body_source))
            if (self.truth_cfg.get("apply_pad_center", False)
                    and truth.get("origin_semantics") == "pnp_is_footprint_origin"):
                pad_center = tuple(float(v) for v in
                                   (truth.get("pad_center_mm") or (0.0, 0.0)))
                origin_semantics = "pnp_is_footprint_origin"
            elif truth.get("origin_semantics"):
                origin_semantics = str(truth["origin_semantics"])

        # ③ 从封装名解析尺寸代码（仅在未被 PcbLib 真值覆盖时）
        if body is None:
            parsed = self._parse_name(key)
            if parsed:
                return FootprintInfo(parsed, "PARSED", True, "封装名尺寸代码解析",
                                     pad_center_mm=pad_center,
                                     body_source=body_source,
                                     origin_semantics=origin_semantics,
                                     cad_truth=cad_truth,
                                     signal_pads=signal_pads,
                                     signal_pad_center_mm=signal_pad_center)
        if body is None:
            body = tuple(self.fp_default["body_mm"])
            family = self.fp_default["family"]
            estimated = True
            source = "默认估算值 ESTIMATED"
        return FootprintInfo(body, family, estimated, source, matched,
                             pad_center_mm=pad_center, body_source=body_source,
                             origin_semantics=origin_semantics, cad_truth=cad_truth,
                             signal_pads=signal_pads,
                             signal_pad_center_mm=signal_pad_center)

    @staticmethod
    def _parse_name(key):
        # 8*10.5 / 8X10.5MM
        m = re.search(r"(\d+(?:\.\d+)?)\s*[*X]\s*(\d+(?:\.\d+)?)\s*MM", key)
        if not m:
            m = re.search(r"CAP_(\d+(?:\.\d+)?)\*(\d+(?:\.\d+)?)", key)
        if m:
            return (float(m.group(1)), float(m.group(2)))
        # 14x14mm（无 CAP_ 前缀）
        m = re.search(r"(\d+(?:\.\d+)?)\s*[X×]\s*(\d+(?:\.\d+)?)\s*MM", key)
        if m:
            return (float(m.group(1)), float(m.group(2)))
        # 4 位公制/英制代码
        for code in re.findall(r"(?<!\d)(\d{4})(?!\d)", key):
            if code in IMPERIAL:
                return IMPERIAL[code]
            d = re.match(r"(\d)(\d)(\d)(\d)", code)
            if d:
                l = int(d.group(1)) + int(d.group(2)) / 10.0
                w = int(d.group(3)) + int(d.group(4)) / 10.0
                if 0.3 <= l <= 20 and 0.2 <= w <= 20:
                    return (l, w)
        return None

    # ---- 公差 ----
    def tolerances(self, family: str, footprint: str = ""):
        key = str(footprint or "").upper() + " " + str(family or "").upper()
        best, best_len = None, -1
        for fam in self.rules["families"]:
            for pat in fam["patterns"]:
                p = pat.upper()
                if p in key and len(p) > best_len:
                    best, best_len = fam, len(p)
        d = self.rules["defaults"]
        if best is None:
            return (d["pos_tol_mm"], d["ang_tol_deg"], d["symmetry_deg"], "默认公差")
        return (best["pos_tol_mm"], best["ang_tol_deg"],
                best["symmetry_deg"], best["family"])


def generate_rois(db, cal_set, side="top", book: RuleBook = None,
                  image_wh=(3680, 2280), cfg=None):
    """为某一面所有可检元件生成 ROI，并把公差写回档案。"""
    book = book or RuleBook()
    cfg = cfg or json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
    roi_cfg = cfg["roi"]
    cal = cal_set.side(side)
    t = AffineTransform.from_dict(cal.transform)
    sx, sy = t.scale_px_per_mm()
    w, h = image_wh
    stats = {"generated": 0, "estimated": 0, "clipped": 0,
             "cad_truth": 0, "families": {}}
    use_cad_truth = bool(roi_cfg.get("use_cad_truth", False))
    for c in db.components:
        if c.side != side:
            continue
        info = book.footprint_info(c.footprint_pnp or c.footprint_bom)
        c.body_mm = info.body_mm
        c.family = info.family
        c.size_estimated = info.estimated
        c.pad_center_mm = tuple(info.pad_center_mm or ())
        c.tol_pos_mm, c.tol_ang_deg, c.symmetry_deg, _ = book.tolerances(
            info.family, c.footprint_pnp or c.footprint_bom)

        # P0：CAD 真值重建 ROI 中心。map_components() 给出的 c.pixel_x/y 仍是
        # PnP 点；对已证实「PnP=封装原点」的封装，必须按 R(rotation) 补偿到
        # 焊盘阵列几何中心，再经四孔标定映射成图像像素。
        c.cad_center_px = ()
        c.roi_source = "LEGACY_PNP"
        if use_cad_truth and info.cad_truth:
            theta = math.radians(float(c.rotation) % 360.0)
            pcx, pcy = ((float(info.pad_center_mm[0]), float(info.pad_center_mm[1]))
                        if len(info.pad_center_mm) == 2 else (0.0, 0.0))
            if info.origin_semantics == "pnp_is_footprint_origin" \
                    and (abs(pcx) > 1e-9 or abs(pcy) > 1e-9):
                dx = pcx * math.cos(theta) - pcy * math.sin(theta)
                dy = pcx * math.sin(theta) + pcy * math.cos(theta)
                cx_mm, cy_mm = c.x_mm + dx, c.y_mm + dy
            else:
                cx_mm, cy_mm = c.x_mm, c.y_mm
            u, v = t.apply(cx_mm, cy_mm)
            c.pixel_x, c.pixel_y = float(u), float(v)
            c.cad_center_px = (round(float(u), 2), round(float(v), 2))
            c.roi_source = "CAD_PNP_PCBLIB"
            stats["cad_truth"] += 1
            if info.origin_semantics == "pnp_is_footprint_origin" \
                    and (abs(pcx) > 1e-9 or abs(pcy) > 1e-9):
                c.notes.append(
                    "ROI 中心由 PnP + PcbLib pad_center 旋转补偿 + 四孔标定重建")
            else:
                c.notes.append("ROI 中心由 PnP + 四孔标定重建（该封装不做原点补偿）")

        lw_mm, lh_mm = info.body_mm
        rot = c.rotation % 360
        if roi_cfg.get("swap_wh_on_rotation", True) and (abs(rot - 90) < 1 or abs(rot - 270) < 1):
            lw_mm, lh_mm = lh_mm, lw_mm
        margin = float(roi_cfg["margin_ratio"])
        # 小器件（本体最大边长低于阈值）用更大的框倍率，抵消标定误差对小框的相对影响，
        # 避免电阻电容这类小元件因同样的像素级标定偏差就被甩出框外。
        small_max = float(roi_cfg.get("small_body_mm_max", 0.0))
        if small_max > 0 and max(lw_mm, lh_mm) <= small_max:
            margin = float(roi_cfg.get("small_margin_ratio", margin))
        rw = lw_mm * margin * sx
        rh = lh_mm * margin * sy
        rw = max(roi_cfg["min_size_px"], min(roi_cfg["max_size_px"], rw))
        rh = max(roi_cfg["min_size_px"], min(roi_cfg["max_size_px"], rh))
        x = c.pixel_x - rw / 2.0
        y = c.pixel_y - rh / 2.0
        # 越界裁剪：ROI 必须完整落在图内，否则后续模板比对会取到空白
        x2, y2 = min(x + rw, w), min(y + rh, h)
        x, y = max(0.0, x), max(0.0, y)
        rw, rh = max(4.0, x2 - x), max(4.0, y2 - y)
        if x + rw > w or y + rh > h:
            stats["clipped"] += 1
        c.roi = (round(x, 2), round(y, 2), round(rw, 2), round(rh, 2))
        stats["generated"] += 1
        if info.estimated:
            stats["estimated"] += 1
        stats["families"][info.family] = stats["families"].get(info.family, 0) + 1
    return stats


def override_roi(db, designator, roi):
    """人工修正某个位号的 ROI（px, x/y/w/h）。"""
    c = db.by_designator().get(designator)
    if not c:
        return False
    x, y, w, h = (float(v) for v in roi)
    if w <= 0 or h <= 0:
        return False
    c.roi = (round(x, 2), round(y, 2), round(w, 2), round(h, 2))
    c.roi_source = "MANUAL"
    c.notes.append("ROI 已人工修正")
    return True


def roi_rect(c):
    """返回整数裁剪矩形 (x1,y1,x2,y2)。"""
    if not c.roi or len(c.roi) != 4:
        return None
    x, y, w, h = c.roi
    return (int(round(x)), int(round(y)),
            int(round(x + w)), int(round(y + h)))
