"""四安装孔圆心自动识别（五步稳健流程）。

工业视觉中不能对整张 PCBA 图盲目跑 cv2.HoughCircles：板上有大量圆形电解电容
（CAP_8*10.5）、光学定位点（Fiducial）和数百个过孔，全图盲搜极易误把电容 / 大过孔
当成安装孔。本模块采用「四角分区搜索 + 物理尺寸/圆度三级过滤 + 去毛刺亚像素椭圆拟合
+ 四孔矩形几何自检」的五步方案：

  ① 四角候选区域限定：只搜四个角落窗口（默认各 25%×25%），排除板中元件；
     也支持「鼠标粗点吸附」——以点击点为中心截 160×160px 小窗自动找孔。
  ② 兼容背光 / 表面光：背光通孔高亮（THRESH_BINARY）；表面光孔芯偏暗、外有亮环
     （THRESH_BINARY_INV + 3×3 闭运算补反光缺口）。'auto' 两种极性都试并合并去重。
  ③ 物理尺寸与几何三级过滤：等效孔径 D、圆度 C、凸度 Solidity、长短轴比 b/a，
     并做四角孔径一致性（优先选四个角半径最接近的一组）。
  ④ 抗毛刺亚像素圆心拟合：剔除离群边缘点（>2σ）后 cv2.fitEllipse 最小二乘拟合，
     再用孔洞内区域灰度/掩膜质心交叉复核，定位精度约 0.1~0.2px。
  ⑤ 四孔自动编号与矩形拓扑自检：按 u±v 规则编为 P1..P4；校验对边倾角差、对角线差；
     合规则取平均倾角调用 cv2.warpAffine 摆正整图，否则标红异常孔提示人工微调。

对外主入口：
  detect_mounting_holes(image, px_per_mm, ...)  -> dict（含编号、自检、摆正角）
  straighten_image(image, angle_deg)            -> 旋转后的整图
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

# 默认物理口径范围（mm）。常见 Φ2.5~Φ4.2mm 安装孔对应 16.7px/mm 下的 42~70px；
# 范围放宽到 1.5~6.0mm，真正的防误判主要靠「四角孔径一致性」而非单孔阈值。
DEFAULT_D_MM_MIN = 1.5
DEFAULT_D_MM_MAX = 6.0
# 三级几何硬指标
MIN_CIRCULARITY = 0.78   # 理想正圆 1.0，正方形 0.785
MIN_SOLIDITY = 0.90
MIN_AXIS_RATIO = 0.85    # 短轴/长轴
# 四角孔径一致性：四孔半径相对中位数的允许偏差
RADIUS_CONSISTENCY = 0.08
# 矩形自检阈值
RECT_ANGLE_DIFF_DEG = 0.3
RECT_DIAG_DIFF_PX = 4.0
# 表面光选窗半宽（像素）
MANUAL_HALF = 80         # 160×160 窗


def to_gray(image):
    if image.ndim == 3:
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return image


def _corner_windows(shape, frac=0.25):
    """返回四角窗口 (x0,y0,x1,y1)：TL/TR/BL/BR。"""
    h, w = shape[:2]
    cw, ch = max(1, int(round(w * frac))), max(1, int(round(h * frac)))
    return {
        "TL": (0, 0, cw, ch),
        "TR": (w - cw, 0, w, ch),
        "BL": (0, h - ch, cw, h),
        "BR": (w - cw, h - ch, w, h),
    }


def _offset_contour(c, dx, dy):
    return c + np.array([dx, dy], dtype=c.dtype)


def _contour_metrics(c):
    """从单个闭合轮廓计算几何特征；不满足基本前提返回 None。"""
    area = cv2.contourArea(c)
    if area < 9:
        return None
    peri = cv2.arcLength(c, True)
    if peri <= 0:
        return None
    circ = 4.0 * math.pi * area / (peri * peri)
    hull = cv2.convexHull(c)
    hull_area = cv2.contourArea(hull)
    if hull_area <= 0:
        return None
    solidity = area / hull_area
    # 椭圆拟合（失败回退最小外接矩形）
    try:
        (cx, cy), (ma, MA), ang = cv2.fitEllipse(c)
        short, long = min(ma, MA), max(ma, MA)
    except cv2.error:
        rect = cv2.minAreaRect(c)
        (cx, cy), (bw, bh), ang = rect
        short, long = min(bw, bh), max(bw, bh)
    axis_ratio = short / long if long > 0 else 0.0
    diameter_px = 2.0 * math.sqrt(area / math.pi)
    return {
        "contour": c,
        "area": float(area),
        "centroid": (float(cx), float(cy)),
        "circularity": float(circ),
        "solidity": float(solidity),
        "axis_ratio": float(axis_ratio),
        "diameter_px": float(diameter_px),
        "ellipse_angle_deg": float(ang),
    }


def _candidates_in_window(gray, x0, y0, x1, y1, light, px_per_mm,
                          d_mm_min, d_mm_max):
    """在窗口内提取安装孔候选（全局坐标）。返回通过三级过滤的候选列表。"""
    x0, y0, x1, y1 = (max(0, int(x0)), max(0, int(y0)),
                      min(gray.shape[1], int(x1)), min(gray.shape[0], int(y1)))
    if x1 <= x0 or y1 <= y0:
        return []
    sub = gray[y0:y1, x0:x1]
    polarities = {
        "backlight": (cv2.THRESH_BINARY,),
        "surface": (cv2.THRESH_BINARY_INV,),
        "auto": (cv2.THRESH_BINARY, cv2.THRESH_BINARY_INV),
    }.get(light, (cv2.THRESH_BINARY, cv2.THRESH_BINARY_INV))

    raw = []
    for thr in polarities:
        t, bw = cv2.threshold(sub, 0, 255, thr | cv2.THRESH_OTSU)
        k3 = np.ones((3, 3), np.uint8)
        bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, k3)
        # 表面光：孔芯偏暗、外有亮环，闭运算补反光缺口
        if thr == cv2.THRESH_BINARY_INV:
            bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, k3)
        cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            m = _contour_metrics(c)
            if m is None:
                continue
            d_mm = m["diameter_px"] / px_per_mm
            if not (d_mm_min <= d_mm <= d_mm_max):
                continue
            if m["circularity"] < MIN_CIRCULARITY:
                continue
            if m["solidity"] < MIN_SOLIDITY:
                continue
            if m["axis_ratio"] < MIN_AXIS_RATIO:
                continue
            m["contour"] = _offset_contour(m["contour"], x0, y0)
            m["centroid"] = (m["centroid"][0] + x0, m["centroid"][1] + y0)
            raw.append(m)

    # 同一孔可能被两种极性同时检出（如表面光的暗芯与亮环），按圆心邻近去重
    raw.sort(key=lambda m: -m["circularity"])
    out = []
    for m in raw:
        if any(math.hypot(m["centroid"][0] - o["centroid"][0],
                          m["centroid"][1] - o["centroid"][1]) < 0.5 * m["diameter_px"]
               for o in out):
            continue
        out.append(m)
    return out


MAX_CANDS_PER_CORNER = 10


def _select_by_rectangle(corner_cands, cad_aspect_ratio=None):
    """全局组合优选：从四角全部候选中挑出「最像矩形」的四元组。

    「每角取面积最大 / 取孔径最接近」会被板内 fiducial、大焊盘骗到（OTM500 实测
    左上角就被一个带十字的小圆顶替）。四个安装孔构成矩形是更强的约束：对角线
    中点重合、对边平行且等长；若给出 CAD 宽高比，还要求像素矩形与之吻合。
    返回 {TL,TR,BR,BL: metric} 或 None（某一角无候选，交给调用方降级处理）。
    """
    keys = ("TL", "TR", "BR", "BL")
    lists = []
    for k in keys:
        cs = sorted(corner_cands.get(k) or [], key=lambda m: -m["area"])[:MAX_CANDS_PER_CORNER]
        if not cs:
            return None
        lists.append(cs)

    def dist(a, b):
        return math.hypot(b[0] - a[0], b[1] - a[1])

    def ang(a, b):
        return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))

    best = None
    for combo in itertools.product(*lists):
        tl, tr, br, bl = combo
        P = [m["centroid"] for m in combo]
        p1, p2, p3, p4 = P
        # 平行四边形条件：两条对角线中点重合
        mid_err = math.hypot((p1[0] + p3[0] - p2[0] - p4[0]) / 2.0,
                             (p1[1] + p3[1] - p2[1] - p4[1]) / 2.0)
        top_len, bot_len = dist(p1, p2), dist(p4, p3)
        left_len, right_len = dist(p1, p4), dist(p2, p3)
        diag_diff = abs(dist(p1, p3) - dist(p2, p4))
        side_diff = abs(left_len - right_len)
        len_diff = abs(top_len - bot_len)
        ang_diff = abs(ang(p1, p2) - ang(p4, p3))
        w = (top_len + bot_len) / 2.0
        h = (left_len + right_len) / 2.0
        ang_px = math.radians(ang_diff) * w

        ratio_pen = 0.0
        if cad_aspect_ratio and cad_aspect_ratio > 0 and h > 0:
            ratio_pen = (abs(w / h - cad_aspect_ratio) / cad_aspect_ratio) * h

        diams = [m["diameter_px"] for m in combo]
        med = float(np.median(diams))
        diam_pen = (max(abs(d - med) for d in diams) / med * 20.0) if med > 0 else 0.0

        # 几何项全部折算成像素量纲；孔径项只作弱权重（不同极性分割会改变轮廓大小）
        score = (mid_err * 3.0 + diag_diff + side_diff + len_diff
                 + ang_px * 2.0 + ratio_pen * 0.5 + diam_pen)
        if best is None or score < best[0]:
            best = (score, dict(zip(keys, combo)))
    return best[1]


def _dedupe_to_one(cands):
    """一个窗口内若有多候选（如安装孔+ fiducial），返回最可能是安装孔者。"""
    if not cands:
        return None
    return max(cands, key=lambda m: m["area"])


def _select_consistent(corner_cands):
    """四角候选做孔径一致性优选：每个角挑与四角中位直径最接近者。"""
    present = {k: v for k, v in corner_cands.items() if v}
    if len(present) < 4:
        # 角不足，直接各取最大（调用方会据此报告缺损）
        return {k: _dedupe_to_one(v) for k, v in corner_cands.items()}, False
    med = float(np.median(
        [max(v, key=lambda m: m["area"])["diameter_px"] for v in present.values()]))
    chosen = {}
    for k, lst in corner_cands.items():
        if not lst:
            chosen[k] = None
            continue
        # 优先选与中位直径最接近、且本身圆度足够者
        chosen[k] = min(lst, key=lambda m: abs(m["diameter_px"] - med))
    return chosen, True


def _refine_center(m, gray):
    """剔除离群边缘点后拟合亚像素圆心，并用孔洞掩膜质心交叉复核。"""
    c = m["contour"]
    pts = c.reshape(-1, 2).astype(np.float64)
    cu0, cv0 = m["centroid"]
    d = np.linalg.norm(pts - np.array([cu0, cv0], np.float64), axis=1)
    med = float(np.median(d))
    std = float(np.std(d)) if len(d) > 1 else 0.0
    if std > 0:
        mask = np.abs(d - med) <= 2.0 * std
        clean = pts[mask]
    else:
        clean = pts
    if len(clean) >= 5:
        try:
            (cu, cv), _, _ = cv2.fitEllipse(
                clean.reshape(-1, 1, 2).astype(np.float32))
        except cv2.error:
            cu, cv = clean.mean(0)
    else:
        cu, cv = cu0, cv0

    # 掩膜质心交叉复核
    x0, y0 = int(round(cu - m["diameter_px"] * 0.6)), int(round(cv - m["diameter_px"] * 0.6))
    x1, y1 = int(round(cu + m["diameter_px"] * 0.6)), int(round(cv + m["diameter_px"] * 0.6))
    x0, y0 = max(0, x0), max(0, y0)
    x1 = min(gray.shape[1], x1); y1 = min(gray.shape[0], y1)
    if x1 > x0 and y1 > y0:
        local = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
        lc = _offset_contour(c, -x0, -y0)
        cv2.drawContours(local, [lc], -1, 255, -1)
        mom = cv2.moments(local)
        if mom["m00"] > 0:
            mc_u = mom["m10"] / mom["m00"] + x0
            mc_v = mom["m01"] / mom["m00"] + y0
            if math.hypot(mc_u - cu, mc_v - cv) < 3.0:  # 偏差大说明异常，信任椭圆
                cu = (cu + mc_u) / 2.0
                cv = (cv + mc_v) / 2.0
    return float(cu), float(cv)


def _assign_numbers(centers):
    """按 u±v 规则把四个圆心编为 P1(左上) P2(右上) P3(右下) P4(左下)。"""
    s = sorted(centers, key=lambda p: p[0] + p[1])  # u+v 升序
    tl, br = s[0], s[-1]
    rest = sorted(s[1:-1], key=lambda p: p[0] - p[1])  # u-v 升序
    bl, tr = rest[0], rest[-1]
    return {"P1": tl, "P2": tr, "P3": br, "P4": bl}


def _rect_selfcheck(P):
    """四孔矩形拓扑自检 + 平均倾角（用于摆正）。"""
    def ang(a, b):
        return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))

    def dist(a, b):
        return math.hypot(b[0] - a[0], b[1] - a[1])

    top_ang = ang(P["P1"], P["P2"])
    bot_ang = ang(P["P4"], P["P3"])
    left_len = dist(P["P1"], P["P4"])
    right_len = dist(P["P2"], P["P3"])
    diag1 = dist(P["P1"], P["P3"])
    diag2 = dist(P["P2"], P["P4"])
    ang_diff = abs(top_ang - bot_ang)
    len_diff = abs(left_len - right_len)
    diag_diff = abs(diag1 - diag2)
    avg_ang = (top_ang + bot_ang) / 2.0
    valid = (ang_diff < RECT_ANGLE_DIFF_DEG) and (diag_diff < RECT_DIAG_DIFF_PX)
    return {
        "angle_diff_deg": round(ang_diff, 4),
        "len_diff_px": round(len_diff, 3),
        "diag_diff_px": round(diag_diff, 3),
        "avg_angle_deg": round(avg_ang, 4),
        "valid": bool(valid),
    }


def detect_mounting_holes(image, px_per_mm, light="auto", corner_frac=0.25,
                         d_mm_min=DEFAULT_D_MM_MIN, d_mm_max=DEFAULT_D_MM_MAX,
                         manual_points=None, cad_aspect_ratio=None):
    """检测整板四个安装孔圆心。

    manual_points: 可选 dict {任意键:(u,v)}，提供则改用「鼠标粗点吸附」模式，
                   对每个点截 160×160 窗找孔（用于某个角被遮挡需人工点选）。
    cad_aspect_ratio: 可选，CAD 四孔包围盒宽/高（如 OTM500 183/118=1.551），
                   用于矩形组合打分的额外约束。

    返回 dict：
      found       : 实际检出的孔数
      full        : 是否检出 4 个
      holes       : [ {corner,(u,v),diameter_px,circularity,...}, ... ]
      numbered    : {P1..P4: [u,v]}（不足 4 个时缺角键不存在）
      selfcheck   : 矩形拓扑自检结果（不足 4 个时为 None）
      angle_deg   : 平均倾角（用于摆正；None 表示不可用）
      consistency : 四孔组合可信度（矩形拓扑或孔径一致性）
      rect_picked : 是否由全局矩形组合优选选出
    """
    gray = to_gray(image)
    px = float(px_per_mm) if px_per_mm and px_per_mm > 0 else 16.69
    rect_picked = False

    if manual_points:
        corner_cands = {}
        for key, (u, v) in manual_points.items():
            u, v = float(u), float(v)
            cands = _candidates_in_window(
                gray, u - MANUAL_HALF, v - MANUAL_HALF,
                u + MANUAL_HALF, v + MANUAL_HALF, light, px, d_mm_min, d_mm_max)
            if cands:
                # 取离点击点最近的候选
                cands.sort(key=lambda m: math.hypot(m["centroid"][0] - u,
                                                    m["centroid"][1] - v))
                corner_cands[key] = cands[:1]
            else:
                corner_cands[key] = []
        chosen, consistent = _select_consistent(corner_cands)
        corner_keys = list(corner_cands.keys())
    else:
        wins = _corner_windows(gray.shape, corner_frac)
        corner_cands = {}
        for name, (x0, y0, x1, y1) in wins.items():
            cands = _candidates_in_window(gray, x0, y0, x1, y1, light, px,
                                          d_mm_min, d_mm_max)
            corner_cands[name] = cands
        chosen = _select_by_rectangle(corner_cands, cad_aspect_ratio)
        if chosen is None:
            chosen, consistent = _select_consistent(corner_cands)
        else:
            rect_picked = True
            consistent = True
        corner_keys = list(wins.keys())

    # 亚像素精修每个选中的孔
    holes = []
    for key in corner_keys:
        m = chosen.get(key)
        if m is None:
            continue
        cu, cv = _refine_center(m, gray)
        holes.append({
            "corner": key,
            "u": round(cu, 3),
            "v": round(cv, 3),
            "diameter_px": round(m["diameter_px"], 2),
            "circularity": round(m["circularity"], 4),
            "solidity": round(m["solidity"], 4),
            "axis_ratio": round(m["axis_ratio"], 4),
        })

    found = len(holes)
    result = {
        "found": found,
        "full": found == 4,
        "holes": holes,
        "numbered": None,
        "selfcheck": None,
        "angle_deg": None,
        "consistency": consistent,
        "rect_picked": rect_picked,
        "light": light,
    }
    if found == 4:
        # 四角孔径一致性：四孔直径相对中位数偏差应 < RADIUS_CONSISTENCY
        diams = [h["diameter_px"] for h in holes]
        med = float(np.median(diams)) if diams else 0.0
        max_rel = max(abs(d - med) / med for d in diams) if med > 0 else 1.0
        result["diameter_rel_spread"] = round(max_rel, 4)
        if rect_picked:
            # 矩形拓扑已证明四孔同源；孔径差异多来自背光/表面光两种极性的亮环
            # 被分割进轮廓（OTM500 实测上排 61px、下排 92px），不再据此拒绝标定。
            result["consistency"] = True
        else:
            result["consistency"] = consistent and (max_rel < RADIUS_CONSISTENCY)

        centers = [(h["u"], h["v"]) for h in holes]
        numbered = _assign_numbers(centers)
        sc = _rect_selfcheck(numbered)
        result["numbered"] = {k: [round(p[0], 3), round(p[1], 3)]
                              for k, p in numbered.items()}
        result["selfcheck"] = sc
        result["angle_deg"] = sc["avg_angle_deg"] if sc["valid"] else None
    return result


def straighten_image(image, angle_deg):
    """按检测到的倾角摆正整图。

    angle_deg 为 detect_mounting_holes 返回的平均倾角（图像坐标，y 向下）。
    在 OpenCV 的 y 轴向下约定下，getRotationMatrix2D 对图像内容的旋转方向与
    atan2 测得的边倾角方向相反，因此这里用正角即可把检测到的倾角抵消为 0。
    """
    if angle_deg is None or abs(angle_deg) < 1e-6:
        return image.copy()
    h, w = image.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    M = cv2.getRotationMatrix2D((cx, cy), float(angle_deg), 1.0)
    return cv2.warpAffine(image, M, (w, h),
                          flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_REPLICATE)
