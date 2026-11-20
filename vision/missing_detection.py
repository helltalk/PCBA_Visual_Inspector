"""缺件检测：模板差异 + 本体轮廓证据交叉验证，并带邻域搜索防偏移误判。"""
from __future__ import annotations

import numpy as np

from .component_detection import body_stats, golden_has_component
from .template_matching import core_of, match
from . import orientation_detection


def assess(golden_patch, current_search, golden_core_topleft_in_search,
           light="backlight", rules=None):
    """返回缺件证据。

    current_search 是放大后的邻域窗口；元件若只是偏移，模板仍能在邻域内找到，
    就不会被误判成缺件。
    """
    rules = rules or {}
    miss = rules.get("missing", {})
    guard = (rules or {}).get("baseline_guard")
    core = core_of(golden_patch)
    if core is None or core.size == 0:
        return {"golden_body": {"valid": False, "body_ratio": 0.0},
                "current_body": {"valid": False, "body_ratio": 0.0},
                "presence_ratio": 0.0, "ncc": 0.0, "best_loc": None,
                "nominal_loc": golden_core_topleft_in_search,
                "found_in_neighbourhood": False, "likely_missing": False,
                "baseline_valid": False, "weak_baseline": True,
                "evidence_channel": "none", "orientation": {},
                "present_in_place": False, "in_place_channel": "none"}
    g = body_stats(core, light, guard)
    ncc, loc = match(current_search, core)
    nominal = golden_core_topleft_in_search
    # 「在邻域里找回目标」必须同时满足：高 NCC + 位移接近名义位置。
    # 否则相邻同类元件（0603 阵列很常见）会被当成目标，把真漏件误判成偏移。
    found_ncc_min = float(miss.get("found_ncc_min", 0.75))
    dist_ratio = float(miss.get("found_dist_ratio", 0.35))
    tol_x = max(4, core.shape[1] * dist_ratio)
    tol_y = max(4, core.shape[0] * dist_ratio)
    found_off = bool(loc is not None and ncc >= found_ncc_min and
                     abs(loc[0] - nominal[0]) <= tol_x and
                     abs(loc[1] - nominal[1]) <= tol_y)

    # 当前名义位置的中心块本体证据（与模板同尺寸，比例才可比）
    ch, cw = core.shape[:2]
    cx, cy = int(nominal[0]), int(nominal[1])
    cur_core = current_search[max(0, cy):max(0, cy) + ch,
                              max(0, cx):max(0, cx) + cw]
    empty_c = {"body_ratio": 0.0, "center_color_ratio": 0.0,
               "center_deviation": 0.0, "valid": False}
    c = (body_stats(cur_core, light, guard) if cur_core.size else empty_c)

    body_ng = float(miss.get("body_ratio_ng", 0.28))
    body_absent_ratio = float(miss.get("body_absent_ratio", 0.015))
    body_absent_fraction = float(miss.get("body_absent_fraction", 0.15))
    body_min_valid = float(miss.get("body_min_valid", 0.02))
    weak_min = float(miss.get("weak_evidence_min_valid", 0.15))

    # 两条可比的本体证据通道：
    #   strong = 2.5×MAD 暗/亮轮廓占比（背光/高对比表面光）；
    #   weak   = max(中心异色覆盖率, 中心明暗偏离)（表面光低对比 0603：强通道常为 0）。
    # 强通道不足时改用弱通道，既不会把「基准本来就看不见」当成漏件，
    # 也不会因为加了护栏而丢掉真实漏件检出能力。
    def _weak(s):
        return max(float(s.get("center_color_ratio", 0.0)),
                   float(s.get("center_deviation", 0.0)))
    g_ev_weak, c_ev_weak = _weak(g), _weak(c)
    use_weak = bool(g["valid"] and g["body_ratio"] < body_min_valid
                    and g_ev_weak >= weak_min)
    channel = "weak" if use_weak else "strong"
    baseline_valid = bool(g["valid"] and (g["body_ratio"] >= body_min_valid
                                          or use_weak))
    g_ev = (g_ev_weak if use_weak else g["body_ratio"])
    c_ev = (c_ev_weak if use_weak else c["body_ratio"])
    ratio = float(min(3.0, c_ev / max(g_ev, 0.01))) if baseline_valid else 0.0
    # 裸露焊盘/低对比本体：把「本体消失」阈值按基准证据抬升，避免误杀。
    absent_thr = max(body_absent_ratio, g_ev * body_absent_fraction)
    body_absent = c_ev <= absent_thr

    # ── 方向不变的在位证据（v0.3）────────────────────────────────────────
    # 元件被贴成 180° 时，字模/端头明暗反过来，强通道 body_ratio 会塌到 0，
    # 0° 模板 NCC 也会掉到 0.4~0.5，但旋转变体 NCC、中心纹理与中心边缘密度
    # 都还在。旧链路只看「像不像 0° 标准件」，于是把明显在位的元件判成漏件。
    o = orientation_detection.assess(golden_patch, current_search, nominal,
                                     rules=rules)
    structure_weak_min = float(miss.get("structure_weak_min", 0.30))
    structure_ratio_min = float(miss.get("structure_ratio_min", 0.50))
    structure_ncc_min = float(miss.get("structure_ncc_min", 0.40))
    g_edge = float(g.get("center_edge_ratio", 0.0))
    c_edge = float(c.get("center_edge_ratio", 0.0))
    structural_ok = bool(
        c["valid"] and c_ev_weak >= structure_weak_min
        and c_ev_weak >= structure_ratio_min * max(g_ev_weak, 0.01)
        and (g_edge <= 0.01 or c_edge >= structure_ratio_min * g_edge)
        and o.get("ncc_best", 0.0) >= structure_ncc_min)
    if found_off:
        in_place_channel = "ncc_0"
    elif o.get("in_place"):
        in_place_channel = "orientation_invariant_ncc"
    elif structural_ok:
        in_place_channel = "center_structure"
    else:
        in_place_channel = "none"
    present_in_place = in_place_channel != "none"

    # 只有「本体确实消失」且「所有在位证据都不成立」才允许判漏件。
    likely_missing = bool(baseline_valid and ratio <= body_ng and body_absent
                          and not present_in_place)
    return {
        "golden_body": g,
        "current_body": c,
        "presence_ratio": round(ratio, 3),
        "ncc": round(ncc, 4),
        "best_loc": loc,
        "nominal_loc": nominal,
        "found_in_neighbourhood": found_off,
        "likely_missing": likely_missing,
        "baseline_valid": baseline_valid,
        "weak_baseline": not baseline_valid,
        "evidence_channel": channel,
        "golden_evidence": round(float(g_ev), 4),
        "current_evidence": round(float(c_ev), 4),
        "orientation": o,
        "present_in_place": present_in_place,
        "in_place_channel": in_place_channel,
        "structural_ok": structural_ok,
    }


def baseline_guard(golden_patch, light="backlight", rules=None):
    """基准图未见完整元件时，该位号不参与判定（记为跳过）。"""
    return golden_has_component(golden_patch, light,
                                rules=(rules or {}))
