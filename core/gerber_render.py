"""RS-274X Gerber 矢量渲染器（用于 CAD 真值证据图）。

这个模块不是为了替代专业 Gerber 查看器，而是为本项目的“CAD 丝印真值 vs 表面光图”
判决性实验提供可复现、可审计的渲染口径。它重点解决旧一次性脚本的两个硬伤：

1. `G36/G37` 区域轮廓不能跨区域串接。旧脚本在 `G36` 后写 `rp=[]`，但坐标解析
   先把“上一个点”追加进多边形，导致每个区域的首顶点其实是**上一区域的末点**；
   `fillPoly` 自动闭合后，就在全板产生大量跨板直线。这不是 PCB 缺陷，也不是检测
   标注，而是渲染伪影。
2. D01/D02/D03 是**模态**指令，且 X/Y/I/J/R 可以省略。规范状态机必须区分
   “带坐标的 D02（开始新轮廓/移动）”与“裸 D02（结束当前轮廓）”，并支持圆弧。

支持范围：
- `%FS` 坐标格式（前导/后导零省略、绝对/增量）
- `%MOIN` / `%MOMM`、`G70` / `G71`
- `%LPC` / `%LPD` 极性（clear 会擦除，dark 会绘制）
- `%ADD` 圆形/矩形/长圆/多边形 aperture；宏 aperture 以默认直径降级并告警
- `G01` 直线、`G02/G03` 圆弧（I/J 或 R）、`G36/G37` 区域、`D01/D02/D03`
- `G74/G75` 单/多象限圆弧

不支持 step-and-repeat（`%SR`）和 aperture macro 的内部几何；遇到时记录 warning，
不静默猜测。对本项目 GTO 丝印层，这两类均未被使用。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

import cv2
import numpy as np

# 坐标块里的字母+数值，例如 X322012Y166522D01、I-1234、R0.05
_TOKEN_RE = re.compile(r"([A-Za-z])([-+]?(?:\d+\.?\d*|\.\d+))")
_FS_RE = re.compile(r"^%FS([LT])([AI])X(\d)(\d)Y(\d)(\d)\*%$")
_MO_RE = re.compile(r"^%MO([A-Z]+)\*%$")
_ADD_RE = re.compile(r"^%ADD(\d+)([^,]+?)(?:,(.*?))?\*%$")

Coord = tuple[float, float]
ToPx = Callable[[float, float], tuple[float, float]]


@dataclass
class Aperture:
    """一个 aperture 的几何描述；所有尺寸统一换算为 inch。"""

    code: int
    shape: str
    params: tuple[float, ...]
    known: bool = True

    def size_inch(self) -> float:
        """用于线宽/flash 的代表尺寸（inch）。"""
        if not self.params:
            return 0.01
        return max(float(v) for v in self.params[:2])


@dataclass
class Segment:
    """已展开为折线的绘制段；坐标为 inch。"""

    points: tuple[Coord, ...]
    aperture: int
    polarity: int  # 1=dark, 0=clear


@dataclass
class Flash:
    """一次 D03 曝光；坐标为 inch。"""

    x: float
    y: float
    aperture: int
    polarity: int


@dataclass
class GerberGeometry:
    """解析后的 Gerber 几何。"""

    apertures: dict[int, Aperture] = field(default_factory=dict)
    segments: list[Segment] = field(default_factory=list)
    flashes: list[Flash] = field(default_factory=list)
    regions: list[list[tuple[Coord, ...]]] = field(default_factory=list)
    arcs: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def contour_count(self) -> int:
        return sum(len(region) for region in self.regions)

    def summary(self) -> dict:
        return {
            "apertures": len(self.apertures),
            "segments": len(self.segments),
            "flashes": len(self.flashes),
            "regions": len(self.regions),
            "contours": self.contour_count,
            "arcs": self.arcs,
            "warnings": list(self.warnings),
        }


@dataclass
class RenderStats:
    """渲染统计，写进审计报告，便于复核画笔/区域是否按预期落盘。"""

    geometry: dict
    image_size: tuple[int, int]
    ink_ratio: float
    px_per_mm: float
    aperture_sizes_px: dict[int, float]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "geometry": self.geometry,
            "image_size": list(self.image_size),
            "ink_ratio": round(float(self.ink_ratio), 6),
            "px_per_mm": round(float(self.px_per_mm), 4),
            "aperture_sizes_px": {str(k): round(v, 3)
                                  for k, v in self.aperture_sizes_px.items()},
            "warnings": list(self.warnings),
        }


def _warn_once(geom: GerberGeometry, msg: str) -> None:
    if msg not in geom.warnings:
        geom.warnings.append(msg)


def _parse_number(raw: str, *, zero_omission: str, int_digits: int,
                  decimals: int) -> float:
    """按 %FS 声明解析一个坐标值，返回原始单位数值（未换算 inch）。"""
    sign = -1.0 if raw.startswith("-") else 1.0
    digits = raw.lstrip("+-")
    # 少数文件把 aperture/R 参数写成十进制小数；不套用 %FS 的整数缩放
    if "." in digits:
        return round(sign * float(digits), 9)
    if zero_omission == "T":
        total = int(int_digits) + int(decimals)
        digits = digits.ljust(total, "0")
    # 固定小数位后 round，避免 30000*1e-5 变成 0.30000000000000004
    return round(sign * int(digits or "0") * (10.0 ** (-int(decimals))), 9)


def _sample_arc(start: Coord, end: Coord, center: Coord, ccw: bool,
                single_quadrant: bool, step_inch: float = 0.0005
                ) -> tuple[Coord, ...]:
    """把圆弧采样成折线。center 已是绝对中心，坐标单位 inch。"""
    sx, sy = start
    ex, ey = end
    cx, cy = center
    r = math.hypot(sx - cx, sy - cy)
    if r <= 0 or step_inch <= 0:
        return (start, end)

    a0 = math.atan2(sy - cy, sx - cx)
    a1 = math.atan2(ey - cy, ex - cx)
    delta = a1 - a0
    if ccw:
        while delta <= 0:
            delta += 2.0 * math.pi
        if single_quadrant and delta > math.pi / 2 + 1e-9:
            delta -= 2.0 * math.pi
    else:
        while delta >= 0:
            delta -= 2.0 * math.pi
        if single_quadrant and delta < -math.pi / 2 - 1e-9:
            delta += 2.0 * math.pi

    n = max(8, int(math.ceil(abs(delta) * r / step_inch)))
    n = min(n, 4096)
    pts: list[Coord] = []
    for i in range(n + 1):
        ang = a0 + delta * i / n
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return tuple(pts)


def _arc_center_from_radius(start: Coord, end: Coord, radius: float,
                            ccw: bool) -> Coord | None:
    """由 R 指令反推圆心；R<0 取大弧。解析失败返回 None。"""
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    d = math.hypot(dx, dy)
    r = abs(radius)
    if d <= 1e-12 or r < d / 2:
        return None
    h2 = r * r - (d / 2) ** 2
    h = math.sqrt(max(0.0, h2))
    mx, my = (sx + ex) / 2, (sy + ey) / 2
    # 垂直于弦的两个圆心候选
    ux, uy = (-dy / d, dx / d)
    candidates = [(mx + h * ux, my + h * uy), (mx - h * ux, my - h * uy)]
    major = radius < 0

    def sweep(c: Coord) -> float:
        a0 = math.atan2(sy - c[1], sx - c[0])
        a1 = math.atan2(ey - c[1], ex - c[0])
        delta = a1 - a0
        if ccw:
            while delta <= 0:
                delta += 2 * math.pi
        else:
            while delta >= 0:
                delta -= 2 * math.pi
        return delta

    ok = [c for c in candidates
          if (abs(sweep(c)) > math.pi) == major]
    return ok[0] if ok else candidates[0]


def parse_gerber(source: str | Path | bytes | Iterable[str]) -> GerberGeometry:
    """解析 RS-274X，返回统一为 inch 坐标的几何对象。"""
    if isinstance(source, bytes):
        lines = source.decode("latin-1").splitlines()
    elif isinstance(source, Path):
        lines = source.read_bytes().decode("latin-1").splitlines()
    elif isinstance(source, str) and "\n" in source:
        lines = source.splitlines()
    elif isinstance(source, str):
        lines = Path(source).read_bytes().decode("latin-1").splitlines()
    else:
        lines = list(source)

    geom = GerberGeometry()
    zero_omission = "L"
    absolute = True
    int_digits = {"X": 2, "Y": 2, "I": 2, "J": 2, "R": 2}
    decimals = 5
    units = "inch"
    format_seen = False
    polarity = 1  # 1=dark, 0=clear
    default_aperture = Aperture(0, "C", (0.01,), known=True)
    aperture: Aperture = default_aperture
    op = 2  # 模态 D 码：1=draw, 2=move, 3=flash
    interp = "linear"  # linear / cw / ccw
    single_quadrant = False
    cur: Coord = (0.0, 0.0)
    in_region = False
    region_contours: list[tuple[Coord, ...]] = []
    contour: list[Coord] = []

    def to_inch(v: float) -> float:
        return v / 25.4 if units == "mm" else v

    def finish_contour() -> None:
        nonlocal contour
        if in_region and len(contour) >= 3:
            region_contours.append(tuple(contour))
        contour = []

    def finish_region() -> None:
        nonlocal region_contours, in_region
        finish_contour()
        if region_contours:
            geom.regions.append(list(region_contours))
        region_contours = []
        in_region = False

    def parse_value(token: str, axis: str) -> float:
        return _parse_number(token, zero_omission=zero_omission,
                             int_digits=int_digits.get(axis, 2),
                             decimals=decimals)

    def add_point(pt: Coord) -> None:
        """把新点加入当前区域轮廓；空轮廓时先补起点。"""
        nonlocal contour
        if not contour:
            contour.append(cur)
        contour.append(pt)

    for line in lines:
        raw = line.strip()
        if not raw:
            continue

        # 扩展指令 %...%；宏定义内部也有 *，整体跳过
        if raw.startswith("%"):
            bodies = re.findall(r"%([^%]*)%", raw)
            for body in bodies:
                for cmd in body.split("*"):
                    cmd = cmd.strip()
                    if not cmd:
                        continue
                    if cmd.startswith("AM"):
                        # 宏体是纯数字原语，不含 X/Y/D 字母；跳过定义块本身即可，
                        # 不设跨行状态，避免误吞后面的正常指令。
                        _warn_once(geom, "aperture macro 定义被跳过；宏 aperture 以 0.01inch 默认圆降级")
                        continue
                    m = _FS_RE.match(raw if raw.startswith("%FS") else f"%{cmd}*%")
                    if m and cmd.startswith("FS"):
                        zero_omission, mode = m.group(1), m.group(2)
                        absolute = mode == "A"
                        int_digits = {
                            "X": int(m.group(3)), "Y": int(m.group(5)),
                            "I": int(m.group(3)), "J": int(m.group(5)),
                            "R": int(m.group(3)),
                        }
                        decimals = int(m.group(4))
                        format_seen = True
                        continue
                    m = _MO_RE.match(f"%{cmd}*%")
                    if m:
                        units = "mm" if m.group(1) == "MM" else "inch"
                        continue
                    if cmd == "LPD":
                        polarity = 1
                        continue
                    if cmd == "LPC":
                        polarity = 0
                        continue
                    m = _ADD_RE.match(f"%{cmd}*%")
                    if m:
                        code = int(m.group(1))
                        shape = m.group(2).strip()
                        param_txt = (m.group(3) or "").strip()
                        if shape in {"C", "R", "O", "P"} and param_txt:
                            vals = tuple(
                                to_inch(float(v))
                                for v in re.split(r"[Xx]", param_txt) if v
                            )
                            geom.apertures[code] = Aperture(code, shape, vals, True)
                        else:
                            geom.apertures[code] = Aperture(code, "MACRO", (0.01,), False)
                            _warn_once(geom, f"D{code} 使用未展开的 aperture macro，按 0.01inch 圆降级")
                        continue
                    if cmd.startswith("SR"):
                        _warn_once(geom, "step-and-repeat (%SR) 未展开；证据图不保证重复图形完整")
                        continue
                    if cmd.startswith("TF") or cmd.startswith("TA") or cmd in {"TD", "AB", "LN"}:
                        continue
                    # 其他扩展指令（IN 等）忽略，不猜测
                    continue
            continue

        # 普通指令块
        for cmd in raw.split("*"):
            cmd = cmd.strip()
            if not cmd or cmd.startswith("G04"):
                continue
            if cmd == "M02":
                break

            tokens = [(m.group(1).upper(), m.group(2))
                      for m in _TOKEN_RE.finditer(cmd)]
            if not tokens:
                continue
            g_codes = [int(float(v)) for k, v in tokens if k == "G"]
            d_codes = [int(float(v)) for k, v in tokens if k == "D"]
            coords = {k: v for k, v in tokens if k in {"X", "Y", "I", "J", "R"}}

            # G 码先处理；G36/G37 是轮廓边界，不与坐标块混算
            changed_state = False
            for g in g_codes:
                if g == 36:
                    in_region = True
                    region_contours = []
                    contour = []
                    changed_state = True
                    break
                if g == 37:
                    if in_region:
                        finish_region()
                    changed_state = True
                    break
                if g == 1:
                    interp = "linear"
                elif g == 2:
                    interp = "cw"
                elif g == 3:
                    interp = "ccw"
                elif g == 70:
                    if not format_seen:
                        units = "inch"
                elif g == 71:
                    if not format_seen:
                        units = "mm"
                elif g == 74:
                    single_quadrant = True
                elif g == 75:
                    single_quadrant = False
                elif g == 90:
                    absolute = True
                elif g == 91:
                    absolute = False
            if changed_state:
                continue

            aperture_selected = False
            if d_codes:
                d = d_codes[-1]
                if d <= 3:
                    op = d
                else:
                    # D>=10 只选 aperture，不应触发一次零位移/零长度操作
                    aperture_selected = True
                    aperture = geom.apertures.get(d, Aperture(
                        d, "MACRO", (0.01,), False))
                    if d not in geom.apertures:
                        _warn_once(geom, f"D{d} 未见 %ADD 定义，按 0.01inch 圆降级")

            has_coord = any(k in coords for k in ("X", "Y", "I", "J", "R"))
            if aperture_selected and not has_coord:
                continue
            if op not in (1, 2, 3):
                continue
            # 裸 D01 不产生零长度线段；裸 D02 在区域内必须结束轮廓；裸 D03 在当前点曝光
            if op == 1 and not has_coord:
                continue
            if op == 2 and not has_coord and not d_codes:
                continue

            old: Coord = cur
            if "X" in coords:
                vx = parse_value(coords["X"], "X")
                cur = (vx if absolute else cur[0] + vx, cur[1])
            if "Y" in coords:
                vy = parse_value(coords["Y"], "Y")
                cur = (cur[0], vy if absolute else cur[1] + vy)
            new: Coord = (to_inch(cur[0]), to_inch(cur[1]))
            old_inch: Coord = (to_inch(old[0]), to_inch(old[1]))

            if op == 2:
                # 规范语义：区域内 D02（无论是否带坐标）结束当前轮廓；
                # 带坐标时同时从新点开始一条新轮廓。绝不把 old 追加进新轮廓。
                finish_contour()
                if in_region and has_coord and ("X" in coords or "Y" in coords):
                    contour.append(new)
                continue

            if op == 3:
                if not in_region:
                    geom.flashes.append(Flash(new[0], new[1], aperture.code, polarity))
                continue

            # op == 1：直线或圆弧
            if interp == "linear":
                pts: tuple[Coord, ...] = (old_inch, new)
            else:
                ccw = interp == "ccw"
                if "I" in coords or "J" in coords:
                    io = parse_value(coords.get("I", "0"), "I")
                    jo = parse_value(coords.get("J", "0"), "J")
                    center = (old[0] + to_inch(io), old[1] + to_inch(jo))
                elif "R" in coords:
                    radius = parse_value(coords["R"], "R")
                    center = _arc_center_from_radius(old_inch, new, to_inch(radius), ccw)
                else:
                    center = None
                if center is None:
                    _warn_once(geom, "圆弧缺少 I/J/R 或半径过小，已降级为直线")
                    pts = (old_inch, new)
                else:
                    pts = _sample_arc(old_inch, new, center, ccw,
                                      single_quadrant)
                    geom.arcs += 1

            if in_region:
                if not contour:
                    contour.append(old_inch)
                contour.extend(pts[1:])
            else:
                geom.segments.append(Segment(pts, aperture.code, polarity))

    if in_region:
        # 文件结束时仍在区域内：按规范收尾，不丢最后一个轮廓
        finish_region()
    if not format_seen:
        geom.warnings.append("未见 %FS 坐标格式声明，按 2.5 / 前导零省略 / 绝对坐标解析")
    return geom


def _estimate_px_per_mm(to_px: ToPx) -> float:
    """用变换在 1mm 处的局部尺度估计 px/mm，供 aperture 线宽换算。"""
    try:
        u0, v0 = to_px(0.0, 0.0)
        ux, vx = to_px(1.0 / 25.4, 0.0)
        uy, vy = to_px(0.0, 1.0 / 25.4)
        sx = math.hypot(ux - u0, vx - v0)
        sy = math.hypot(uy - u0, vy - v0)
        if sx > 1e-6 and sy > 1e-6:
            return (sx + sy) / 2.0
    except Exception:
        pass
    return 17.069  # 本项目四孔标定的历史 px/mm，仅作降级默认


def _aperture_px(aperture: Aperture, px_per_mm: float) -> tuple[str, float, float]:
    size = aperture.size_inch() * 25.4 * px_per_mm
    if aperture.shape == "R" and len(aperture.params) >= 2:
        w = aperture.params[0] * 25.4 * px_per_mm
        h = aperture.params[1] * 25.4 * px_per_mm
        return "R", max(1.0, w), max(1.0, h)
    if aperture.shape == "O" and len(aperture.params) >= 2:
        w = aperture.params[0] * 25.4 * px_per_mm
        h = aperture.params[1] * 25.4 * px_per_mm
        return "O", max(1.0, w), max(1.0, h)
    return "C", max(1.0, size), max(1.0, size)


def _px_points(points: Sequence[Coord], to_px: ToPx) -> np.ndarray:
    arr = np.asarray([to_px(x, y) for x, y in points], dtype=np.float64)
    return np.rint(arr).astype(np.int32)


def _fill_region(canvas: np.ndarray,
                 contours_px: list[np.ndarray], polarity: int) -> None:
    """填充区域；多轮廓按 even-odd 处理（外框+孔）。"""
    valid = [c.reshape(-1, 1, 2) for c in contours_px if len(c) >= 3]
    if not valid:
        return
    if len(valid) == 1:
        cv2.fillPoly(canvas, valid, 255 if polarity else 0, cv2.LINE_AA)
        return
    xor = np.zeros_like(canvas)
    for contour in valid:
        one = np.zeros_like(canvas)
        cv2.fillPoly(one, [contour], 255)
        xor = cv2.bitwise_xor(xor, one)
    if polarity:
        cv2.bitwise_or(canvas, xor, dst=canvas)
    else:
        cv2.bitwise_and(canvas, cv2.bitwise_not(xor), dst=canvas)


def render_geometry(geom: GerberGeometry, width: int, height: int,
                    to_px: ToPx) -> tuple[np.ndarray, RenderStats]:
    """把解析后的几何渲染为 8-bit 灰度 mask（0=空，255=曝光）。

    `to_px(x_inch, y_inch) -> (u_px, v_px)` 由调用方提供，通常来自四孔标定。
    """
    width, height = int(width), int(height)
    if width <= 0 or height <= 0:
        raise ValueError("width/height 必须为正整数")
    canvas = np.zeros((height, width), dtype=np.uint8)
    px_per_mm = _estimate_px_per_mm(to_px)
    rect = (0, 0, width, height)
    sizes: dict[int, float] = {}

    for code, ap in geom.apertures.items():
        sizes[code] = _aperture_px(ap, px_per_mm)[1]
    default_px = sizes.get(0, max(1.0, 0.01 * 25.4 * px_per_mm))

    for seg in geom.segments:
        pts = _px_points(seg.points, to_px)
        color = 255 if seg.polarity else 0
        thickness = int(round(sizes.get(seg.aperture, default_px)))
        thickness = max(1, thickness)
        for p1, p2 in zip(pts[:-1], pts[1:]):
            a = (int(p1[0]), int(p1[1]))
            b = (int(p2[0]), int(p2[1]))
            ok, q1, q2 = cv2.clipLine(rect, a, b)
            if ok:
                cv2.line(canvas, q1, q2, color, thickness, cv2.LINE_AA)

    for flash in geom.flashes:
        u, v = to_px(flash.x, flash.y)
        center = (int(round(u)), int(round(v)))
        if not (0 <= center[0] < width and 0 <= center[1] < height):
            continue
        ap = geom.apertures.get(flash.aperture, Aperture(flash.aperture, "C", (0.01,)))
        shape, w, h = _aperture_px(ap, px_per_mm)
        color = 255 if flash.polarity else 0
        if shape == "R":
            x1 = max(0, center[0] - int(round(w / 2)))
            y1 = max(0, center[1] - int(round(h / 2)))
            x2 = min(width - 1, center[0] + int(round(w / 2)))
            y2 = min(height - 1, center[1] + int(round(h / 2)))
            if x2 >= x1 and y2 >= y1:
                cv2.rectangle(canvas, (x1, y1), (x2, y2), color, -1)
        else:
            cv2.circle(canvas, center, max(1, int(round(max(w, h) / 2))),
                       color, -1, cv2.LINE_AA)

    for region in geom.regions:
        contours = [_px_points(list(c), to_px) for c in region]
        _fill_region(canvas, contours, 1)

    stats = RenderStats(
        geometry=geom.summary(),
        image_size=(width, height),
        ink_ratio=float(canvas.mean()) / 255.0,
        px_per_mm=px_per_mm,
        aperture_sizes_px=sizes,
        warnings=list(geom.warnings),
    )
    return canvas, stats


def render_gerber(source: str | Path | bytes | Iterable[str], width: int,
                  height: int, to_px: ToPx
                  ) -> tuple[np.ndarray, RenderStats]:
    """解析并渲染 Gerber 的便捷入口。"""
    geom = parse_gerber(source)
    return render_geometry(geom, width, height, to_px)
