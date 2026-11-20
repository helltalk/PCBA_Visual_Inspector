"""Altium .PcbLib（OLE2 复合文档）封装几何真值导入。

解决的核心问题：Gerber 只有"画出来的几何"、没有属性；Pick&Place 只有位号与坐标。
.PcbLib 是唯一同时带有【焊盘编号 + 局部坐标 + 尺寸 + 层 + 丝印/机械外框 + Pin1】的设计真值源。

给出的数据可直接用于：
  1. 修正 footprint_library.json 里错的 body_mm（本项目 SOP 6 实测 8.8x6.4mm，旧库写 4.0x3.0）
  2. P0：CAD 真值重建 ROI 中心（把 Pick&Place 原点换算到焊盘阵列几何中心）
  3. P1：焊盘判据——"本体相对自身焊盘"的位移，对整图对位残差免疫
  4. 极性判定：Pin1 局部坐标 + 元件旋转 → 图像上 Pin1 的绝对位置

记录格式（Altium PCB 6.0 Binary Library File，OLE v3 512B 扇区）：
  每个封装是 OLE 顶层 storage，内含 Data / Header / Parameters / WideStrings 流。
  Data 流 = [u32 name_len][pascal 名] 后接若干记录：
    - 0x02 Pad   : 6 个 [u32 len][block]，第 1 块=编号 pascal，第 5 块=主数据
                   主数据[13:17]=x(i32)、[17:21]=y(i32)、[21:29]=x/y size(u32)、
                   [45:49]=hole(u32)、[49:52]=shape、flag=0x0c 时[52:60]=rotation(f64)
    - 0x05 Text  : 2 个 [u32 len][block]
    - 0x01/03/04/06/0b/0c : [u32 len][payload]（Arc/Via/Track/Fill/Region/Body）
  坐标单位 = 1/10000 mil = 2.54e-6 mm，Altium Y 轴向上。

对外主入口：
  load_pcblib(path) -> PcbLibResult
  PcbLibResult.by_name / .by_norm / .variants_by_norm / .to_dict() / .save(path, pin_counts)
  by_norm 只暴露无歧义的归一化名；SO-8_N / SO8_N 这类碰撞由 variants_by_norm 明确列出。
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field, asdict
from pathlib import Path

UNIT_MM = 2.54e-6  # 1 unit = 1/10000 mil
PAD, ARC, VIA, TRACK, TEXT, FILL, REGION, BODY = (
    0x02, 0x01, 0x03, 0x04, 0x05, 0x06, 0x0b, 0x0c)

# Altium 标准层号（本项目 REP 已核对）
LAYER_TOP_COPPER = 1
LAYER_TOP_OVERLAY = 33     # GTO 丝印
LAYER_BOTTOM_OVERLAY = 34  # GBO
LAYER_MECHANICAL = set(range(57, 73))  # Mechanical 1..16（Courtyard / Assembly 常放这里）
COURTYARD_CANDIDATES = (69, 71, 57, 70, 58)  # 常见 Courtyard/Assembly 机械层，按优先级


def _need_olefile():
    try:
        import olefile  # noqa: F401
    except ImportError as e:  # pragma: no cover
        raise RuntimeError(
            "解析 .PcbLib 需要 olefile，请先执行: python -m pip install olefile"
        ) from e
    return olefile


def normalize_name(s) -> str:
    """把 BOM / PnP / Net / PcbLib 的封装名归一到同一比较键。

    Altium OLE storage 名不能含 `*` `/` 等，导出时常把 `*` 换成 `_`：
    Net `Cap 8*10.5` → PcbLib `Cap 8_10.5`，必须归一后才能匹配。
    """
    return re.sub(r"[\s_\-*()]+", "", str(s or "")).lower()


@dataclass
class Pad:
    number: str
    x_mm: float          # 封装局部坐标（Altium Y-up，原点=封装原点）
    y_mm: float
    w_mm: float
    h_mm: float
    layer: int
    hole_mm: float
    shape: list = field(default_factory=list)
    rotation_deg: float = 0.0

    @property
    def is_smd(self):
        return self.hole_mm <= 0


@dataclass
class Segment:
    layer: int
    x1_mm: float
    y1_mm: float
    x2_mm: float
    y2_mm: float
    width_mm: float = 0.0


@dataclass
class FootprintGeometry:
    name: str
    pads: list = field(default_factory=list)       # List[Pad]
    segments: list = field(default_factory=list)   # List[Segment]
    primitive_types: dict = field(default_factory=dict)
    parse_error: str = ""

    # ---- 几何测量 ----
    def bbox(self, layers=None, pads_only=False):
        if pads_only:
            pts = [(p.x_mm - p.w_mm / 2, p.y_mm - p.h_mm / 2,
                    p.x_mm + p.w_mm / 2, p.y_mm + p.h_mm / 2) for p in self.pads]
        else:
            ss = [s for s in self.segments if layers is None or s.layer in layers]
            if not ss:
                return None
            pts = [(min(s.x1_mm, s.x2_mm), min(s.y1_mm, s.y2_mm),
                    max(s.x1_mm, s.x2_mm), max(s.y1_mm, s.y2_mm)) for s in ss]
        if not pts:
            return None
        return (min(p[0] for p in pts), min(p[1] for p in pts),
                max(p[2] for p in pts), max(p[3] for p in pts))

    @property
    def silk_bbox(self):
        return self.bbox({LAYER_TOP_OVERLAY, LAYER_BOTTOM_OVERLAY})

    @property
    def courtyard_bbox(self):
        for layer in COURTYARD_CANDIDATES:
            b = self.bbox({layer})
            if b and (b[2] - b[0]) > 0.5 and (b[3] - b[1]) > 0.5:
                return b
        return None

    @property
    def pin1(self):
        for p in self.pads:
            if str(p.number).strip() == "1":
                return p
        return None

    def thermal_vias(self):
        """散热过孔：小尺寸、带孔、且与同编号的大焊盘面积相差 ≥3 倍。

        真实数据：TQFN-32 的 25 个编号 33 的 0.5×0.5mm 带孔 pad（layer 74，
        面积恰好 0.25mm²）与 3.15×3.15mm 的中心裸露焊盘（编号 33，layer 1）同号。
        因此这里不能用 `area < 0.25` 这种边界条件，而用「最大边 ≤0.7mm」。
        判据基于几何，不依赖编号连续性或网表；同编号但不同几何的屏蔽脚不会被合并。
        """
        max_area = {}
        for p in self.pads:
            num = str(p.number).strip()
            max_area[num] = max(max_area.get(num, 0.0), p.w_mm * p.h_mm)
        out = []
        for p in self.pads:
            a = p.w_mm * p.h_mm
            small = max(p.w_mm, p.h_mm) <= 0.7
            same_number_large = max_area.get(str(p.number).strip(), 0.0) >= a * 3.0
            if p.hole_mm > 0 and small and same_number_large:
                out.append(p)
        return out

    def signal_pads(self, pin_count=0):
        """功能性引脚（物理几何判定，**绝不用网表 pin_count 截断**）。

        2026-11-10 修正的三条铁律：
          1) 不用网表"已接引脚数"过滤物理 pad。实测 .Net 只列已接网络的脚，
             NC 脚缺失（SO-8C_N 物理 8 脚、网表仅 3）；散热过孔共用编号 33
             使 TQFN-32 网表统计 53 条连接而物理信号脚仅 32。旧实现用
             1<=编号<=pin_count 过滤，把 LQFP100 砍到 65 脚、SO-8C_N 砍到 3 脚，
             pad_center() 严重偏移，直接污染 P0 的 ROI 中心重建。
          2) 不按编号去重。SMB_V-RJ45 的多个屏蔽角脚共用编号 2，若去重会把
             pad_center 从 (0,0) 拉偏。
          3) 只剔除几何上可证的两类：散热过孔（thermal_vias()）+ 中心裸露大焊盘
             （≥8 脚封装里面积/边长显著超过中位数且位于阵列中心）。
        pin_count 现在只作旁证写入 to_dict() 的 net_connected_pins 字段。
        """
        vias = self.thermal_vias()
        via_ids = {id(p) for p in vias}
        base = [p for p in self.pads if id(p) not in via_ids]
        if not base:
            return list(self.pads)
        # 中心裸露焊盘：≥8 脚、面积 >1mm²、最大边长 > max(2.0mm, 2.5×中位)，
        # 且必须靠近焊盘阵列中心。D2PAK 的散热大 tab 只有 3 脚、SOT223 的 tab 只有 4 脚，
        # 都是真实引脚，不会被误删；RJ45 边缘屏蔽大脚也不会被当成中心焊盘。
        if len(base) >= 8:
            x0 = min(p.x_mm - p.w_mm / 2 for p in base)
            x1 = max(p.x_mm + p.w_mm / 2 for p in base)
            y0 = min(p.y_mm - p.h_mm / 2 for p in base)
            y1 = max(p.y_mm + p.h_mm / 2 for p in base)
            cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
            span = max(x1 - x0, y1 - y0)
            dims = sorted(max(p.w_mm, p.h_mm) for p in base)
            med = dims[len(dims) // 2]
            exposed = []
            for p in base:
                dx, dy = p.x_mm - cx, p.y_mm - cy
                near_center = (dx * dx + dy * dy) <= (0.35 * span) ** 2
                if (p.w_mm * p.h_mm > 1.0
                        and max(p.w_mm, p.h_mm) > max(2.0, med * 2.5)
                        and near_center):
                    exposed.append(p)
            if exposed and len(exposed) < len(base):
                exposed_ids = {id(p) for p in exposed}
                base = [p for p in base if id(p) not in exposed_ids]
        return base

    def pad_center(self, pin_count=0):
        """焊盘阵列几何中心（封装局部坐标），供 Pick&Place 原点 → 器件中心补偿。"""
        ps = self.signal_pads(pin_count)
        if not ps:
            return (0.0, 0.0)
        x0 = min(p.x_mm - p.w_mm / 2 for p in ps)
        x1 = max(p.x_mm + p.w_mm / 2 for p in ps)
        y0 = min(p.y_mm - p.h_mm / 2 for p in ps)
        y1 = max(p.y_mm + p.h_mm / 2 for p in ps)
        return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)

    def body_candidates(self, pin_count=0):
        """返回本体尺寸候选，标注来源；不擅自替代理由，需与规格/实物交叉核对。

        经验：Top Overlay 丝印框对 SOP/继电器贴本体外沿（SOP 6 = 8.8x6.4 实测正确），
        但对片式阻容往往画的是"避让框"（CR1608-0603 丝印 3.6x1.8，真实本体 1.6x0.8）。
        所以丝印框只能作为候选，最终 body_mm 仍需 EIA 代码 / 规格书 / 实物三者取一致。
        """
        out = {}
        for key, b in (("courtyard", self.courtyard_bbox), ("silk", self.silk_bbox)):
            if b:
                out[key] = [round(b[2] - b[0], 3), round(b[3] - b[1], 3)]
        ps = self.signal_pads(pin_count)
        if ps:
            x0 = min(p.x_mm - p.w_mm / 2 for p in ps)
            x1 = max(p.x_mm + p.w_mm / 2 for p in ps)
            y0 = min(p.y_mm - p.h_mm / 2 for p in ps)
            y1 = max(p.y_mm + p.h_mm / 2 for p in ps)
            out["pad_bbox"] = [round(x1 - x0, 3), round(y1 - y0, 3)]
        return out

    def to_dict(self, pin_count=0):
        bx = self.bbox(pads_only=True)
        p1 = self.pin1
        signal = self.signal_pads(pin_count)
        vias = self.thermal_vias()
        center = self.pad_center(pin_count)
        return {
            "name": self.name,
            "pad_count": len(self.pads),
            "signal_pad_count": len(signal),
            "thermal_via_count": len(vias),
            "net_connected_pins": int(pin_count or 0),  # 旁证，不参与物理 pad 过滤
            "pads": [asdict(p) for p in self.pads],
            "segments": [asdict(s) for s in self.segments],
            "primitive_types": self.primitive_types,
            "pin1_local_mm": [p1.x_mm, p1.y_mm] if p1 else None,
            "pad_bbox_mm": ([round(bx[2] - bx[0], 3), round(bx[3] - bx[1], 3)]
                            if bx else None),
            "pad_center_mm": [round(v, 4) for v in center],
            "signal_pad_center_mm": [round(v, 4) for v in center],
            "body_candidates_mm": self.body_candidates(pin_count),
            "parse_error": self.parse_error,
        }


@dataclass
class PcbLibResult:
    path: str
    footprints: dict = field(default_factory=dict)  # name -> FootprintGeometry

    @property
    def by_name(self):
        return self.footprints

    @property
    def variants_by_norm(self):
        """归一化名 -> 原始封装名列表。用于暴露 SO-8_N / SO8_N 这类碰撞。"""
        out = {}
        for name in self.footprints:
            out.setdefault(normalize_name(name), []).append(name)
        return {k: sorted(v) for k, v in out.items()}

    def normalization_collisions(self):
        return {k: v for k, v in self.variants_by_norm.items() if len(v) > 1}

    @property
    def by_norm(self):
        """只返回无歧义的归一化映射；碰撞名必须通过精确名或 variants_by_norm 处理。"""
        return {k: self.footprints[v[0]]
                for k, v in self.variants_by_norm.items() if len(v) == 1}

    def get(self, name):
        """精确名优先；归一化名仅在无碰撞时才允许回退。"""
        if name in self.footprints:
            return self.footprints[name]
        variants = self.variants_by_norm.get(normalize_name(name), [])
        if len(variants) == 1:
            return self.footprints[variants[0]]
        return None

    def to_dict(self, pin_counts=None):
        pin_counts = pin_counts or {}
        footprints = {}
        for k, v in sorted(self.footprints.items()):
            # 网表键优先用精确封装名；没有精确名时才用归一化名。
            n = pin_counts.get(k, pin_counts.get(normalize_name(k), 0))
            footprints[k] = v.to_dict(n)
        return {
            "format": "CAD_TRUTH_PCBLIB",
            "version": "0.1.1",
            "source_path": self.path,
            "unit": "mm",
            "coordinate_system": "Altium 库局部坐标，Y 向上，原点=封装原点",
            "name_collisions": self.normalization_collisions(),
            "footprints": footprints,
        }

    def save(self, path, pin_counts=None):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(__import__("json").dumps(
            self.to_dict(pin_counts), ensure_ascii=False, indent=2),
            encoding="utf-8")
        return p


# ---- 底层二进制解析 ----
def _pascal(b):
    if not b:
        return ""
    n = b[0]
    return b[1:1 + n].decode("cp1252", errors="replace")


def _read_block(d, p):
    if p + 4 > len(d):
        raise EOFError(f"block header at {p}")
    length = struct.unpack_from("<I", d, p)[0]
    p += 4
    if length > len(d) - p:
        raise ValueError(f"block overrun: len={length} at {p}")
    return d[p:p + length], p + length


def _i32mm(b, off):
    return struct.unpack_from("<i", b, off)[0] * UNIT_MM


def _u32mm(b, off):
    return struct.unpack_from("<I", b, off)[0] * UNIT_MM


def parse_footprint_data(name, d):
    """解析单个封装的 Data 流。"""
    fp = FootprintGeometry(name=name)
    try:
        _, p = _read_block(d, 0)  # 名称块
        counts = {}
        while p < len(d):
            t = d[p]
            p += 1
            counts[hex(t)] = counts.get(hex(t), 0) + 1
            if t == PAD:
                blocks = []
                for _ in range(6):
                    blk, p = _read_block(d, p)
                    blocks.append(blk)
                main = blocks[4]
                if len(main) >= 49:
                    flag = main[1]
                    rot = (struct.unpack_from("<d", main, 52)[0]
                           if flag == 0x0c and len(main) >= 60 else 0.0)
                    fp.pads.append(Pad(
                        number=_pascal(blocks[0]),
                        x_mm=round(_i32mm(main, 13), 5),
                        y_mm=round(_i32mm(main, 17), 5),
                        w_mm=round(_u32mm(main, 21), 5),
                        h_mm=round(_u32mm(main, 25), 5),
                        layer=int(main[0]),
                        hole_mm=round(_u32mm(main, 45), 5),
                        shape=list(main[49:52]),
                        rotation_deg=round(rot, 3),
                    ))
            elif t == TEXT:
                for _ in range(2):
                    _, p = _read_block(d, p)
            elif t in (ARC, VIA, TRACK, FILL, REGION, BODY):
                payload, p = _read_block(d, p)
                if t == TRACK and len(payload) >= 29:
                    fp.segments.append(Segment(
                        layer=int(payload[0]),
                        x1_mm=round(_i32mm(payload, 13), 5),
                        y1_mm=round(_i32mm(payload, 17), 5),
                        x2_mm=round(_i32mm(payload, 21), 5),
                        y2_mm=round(_i32mm(payload, 25), 5),
                        width_mm=round(_u32mm(payload, 29), 5) if len(payload) >= 33 else 0.0,
                    ))
            else:
                fp.parse_error = f"未知记录类型 {hex(t)}，于 offset {p - 1}"
                break
        fp.primitive_types = counts
    except Exception as e:
        fp.parse_error = f"{type(e).__name__}: {e}"
    return fp


def load_pcblib(path):
    """解析 .PcbLib，返回 PcbLibResult。"""
    olefile = _need_olefile()
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    ole = olefile.OleFileIO(str(p))
    try:
        result = PcbLibResult(path=str(p))
        for entry in ole.listdir():
            if len(entry) != 2 or entry[1] != "Data":
                continue
            name = entry[0]
            if name in ("FileVersionInfo", "Library"):
                continue
            data = ole.openstream(entry).read()
            result.footprints[name] = parse_footprint_data(name, data)
    finally:
        ole.close()
    return result


if __name__ == "__main__":
    import argparse
    import json
    ap = argparse.ArgumentParser(description="解析 Altium .PcbLib 封装几何真值")
    ap.add_argument("pcblib", help=".PcbLib 路径")
    ap.add_argument("-o", "--output", help="输出 JSON 路径")
    ap.add_argument("--net", help="可选：.Net 网表，用于提供每个封装的已连接引脚数旁证")
    args = ap.parse_args()
    lib = load_pcblib(args.pcblib)
    pin_counts = {}
    if args.net:
        from collections import defaultdict
        from .netlist_import import load_netlist
        nl = load_netlist(args.net)
        variants = defaultdict(set)
        for c in nl.components:
            variants[normalize_name(c.footprint)].add(c.footprint)
        for c in nl.components:
            n = len(nl.pins_of(c.designator))
            raw = c.footprint
            pin_counts[raw] = max(pin_counts.get(raw, 0), n)
            norm = normalize_name(raw)
            if len(variants[norm]) == 1:  # 只在无碰撞时写归一化别名
                pin_counts[norm] = max(pin_counts.get(norm, 0), n)
    data = lib.to_dict(pin_counts)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"已写出 {out}：{len(lib.footprints)} 个封装")
    else:
        print(text[:8000])
