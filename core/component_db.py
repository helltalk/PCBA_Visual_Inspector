"""统一元件档案：BOM × Pick&Place 合并与交叉核对。

产出每个位号一条唯一的数字化检验记录，作为后续坐标映射、ROI、检验与报告的唯一数据源。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .bom_parser import BomResult
from .pickplace_parser import PnpResult, side_of


def norm_text(s) -> str:
    """标准化用于差异比较：去空格/下划线/连字符、统一大小写。"""
    return re.sub(r"[\s_\-]+", "", str(s or "")).lower()


@dataclass
class Component:
    designator: str
    # BOM 侧
    comment_bom: str = ""
    description: str = ""
    footprint_bom: str = ""
    libref: str = ""
    quantity: int = 0
    bom_row: int = 0
    # 坐标侧
    comment_pnp: str = ""
    footprint_pnp: str = ""
    layer: str = ""
    side: str = "unknown"
    cad_x: float = 0.0            # 设计单位原值（mil）
    cad_y: float = 0.0
    x_mm: float = 0.0
    y_mm: float = 0.0
    rotation: float = 0.0
    cad_description: str = ""
    pnp_row: int = 0
    # 映射与 ROI（由标定层填充）
    pixel_x: float = 0.0
    pixel_y: float = 0.0
    roi: tuple = ()
    body_mm: tuple = ()
    pad_center_mm: tuple = ()      # PcbLib 信号焊盘阵列中心（封装局部 mm）
    cad_center_px: tuple = ()      # PnP + PcbLib + 标定重建的 ROI 中心
    roi_source: str = ""           # CAD_PNP_PCBLIB / LEGACY_PNP / MANUAL
    family: str = ""
    size_estimated: bool = True
    tol_pos_mm: float = 0.15
    tol_ang_deg: float = 3.0
    symmetry_deg: int = 180
    # 可检验性
    inspectable: bool = True
    skip_reason: str = ""
    notes: list = field(default_factory=list)

    def to_dict(self):
        d = asdict(self)
        d["roi"] = list(self.roi)
        d["body_mm"] = list(self.body_mm)
        d["pad_center_mm"] = list(self.pad_center_mm)
        d["cad_center_px"] = list(self.cad_center_px)
        return d

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        d["roi"] = tuple(d.get("roi") or ())
        d["body_mm"] = tuple(d.get("body_mm") or ())
        d["pad_center_mm"] = tuple(d.get("pad_center_mm") or ())
        d["cad_center_px"] = tuple(d.get("cad_center_px") or ())
        return cls(**d)


@dataclass
class CrossCheck:
    bom_count: int = 0
    pnp_count: int = 0
    merged_count: int = 0
    bom_only: list = field(default_factory=list)
    pnp_only: list = field(default_factory=list)
    duplicates_bom: list = field(default_factory=list)
    duplicates_pnp: list = field(default_factory=list)
    footprint_diff: list = field(default_factory=list)
    comment_diff: list = field(default_factory=list)
    minor_format_diff: list = field(default_factory=list)
    top_count: int = 0
    bottom_count: int = 0

    def report_lines(self):
        return [
            f"BOM 展开位号 {self.bom_count} / 坐标记录 {self.pnp_count} / 合并档案 {self.merged_count}",
            f"BOM 缺失位号 {len(self.bom_only)} · 坐标缺失位号 {len(self.pnp_only)} · "
            f"BOM 重复 {len(self.duplicates_bom)} · 坐标重复 {len(self.duplicates_pnp)}",
            f"封装差异 实质 {len(self.footprint_diff)} / 纯格式 {len(self.minor_format_diff)}",
            f"型号文本差异 {len(self.comment_diff)}",
            f"TopLayer {self.top_count} / BottomLayer {self.bottom_count}",
        ]


@dataclass
class ComponentDB:
    model: str = ""
    bom_path: str = ""
    pnp_path: str = ""
    units: str = "mil"
    components: list = field(default_factory=list)   # List[Component]
    check: CrossCheck = field(default_factory=CrossCheck)
    sources: dict = field(default_factory=dict)      # sha256 等追溯信息

    def by_designator(self):
        return {c.designator: c for c in self.components}

    def of_side(self, side):
        return [c for c in self.components if c.side == side]

    def inspectable_of_side(self, side):
        return [c for c in self.components if c.side == side and c.inspectable]

    def save(self, path):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "format": "PVI_COMPONENT_DB",
            "version": "0.1.0",
            "model": self.model,
            "bom_path": self.bom_path,
            "pnp_path": self.pnp_path,
            "units": self.units,
            "sources": self.sources,
            "check": asdict(self.check),
            "components": [c.to_dict() for c in self.components],
        }
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path):
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        db = cls(
            model=d.get("model", ""), bom_path=d.get("bom_path", ""),
            pnp_path=d.get("pnp_path", ""), units=d.get("units", "mil"),
            sources=d.get("sources", {}),
            check=CrossCheck(**d.get("check", {})),
            components=[Component.from_dict(x) for x in d.get("components", [])],
        )
        return db


def merge(bom: BomResult, pnp: PnpResult, model="", sources=None) -> ComponentDB:
    """按位号合并，并做确定性交叉核对。"""
    bm = bom.by_designator()
    pm = pnp.by_designator()
    ck = CrossCheck(
        bom_count=len(bm), pnp_count=len(pm),
        duplicates_bom=list(dict.fromkeys(bom.duplicates)),
        duplicates_pnp=list(dict.fromkeys(pnp.duplicates)),
    )
    # bom_only：仅存在于 BOM（坐标无该项）；pnp_only：仅存在于 PnP（BOM 无登记）
    ck.bom_only = sorted(set(bm) - set(pm))
    ck.pnp_only = sorted(set(pm) - set(bm))

    comps = []
    for des in sorted(set(bm) | set(pm), key=_des_key):
        b = bm.get(des)
        p = pm.get(des)
        c = Component(designator=des)
        if b:
            c.comment_bom = b.comment
            c.description = b.description
            c.footprint_bom = b.footprint
            c.libref = b.libref
            c.quantity = b.quantity
            c.bom_row = b.source_row
        if p:
            c.comment_pnp = p.comment
            c.footprint_pnp = p.footprint
            c.layer = p.layer
            c.side = side_of(p.layer)
            c.cad_x, c.cad_y = p.cad_x, p.cad_y
            c.x_mm, c.y_mm = p.x_mm, p.y_mm
            c.rotation = p.rotation
            c.cad_description = p.description
            c.pnp_row = p.source_row
        if not b:
            c.notes.append("坐标有、BOM 无")
            c.inspectable = False
            c.skip_reason = "BOM 未登记该位号"
        if not p:
            c.notes.append("BOM 有、坐标无")
            c.inspectable = False
            c.skip_reason = "无 Pick&Place 坐标，无法定位"
        # 文本差异（区分「纯格式差异」与「实质差异」）
        if b and p:
            raw_b, raw_p = b.footprint, p.footprint
            norm_b, norm_p = norm_text(raw_b), norm_text(raw_p)
            if norm_b != norm_p:
                # 实质差异：归一化后仍不同（封装型号 / 尺寸不同）
                ck.footprint_diff.append((des, raw_b, raw_p))
            elif raw_b != raw_p:
                # 纯格式差异：仅大小写 / 空格 / 下划线不同，语义相同
                ck.minor_format_diff.append((des, raw_b, raw_p))
            if norm_text(b.comment) != norm_text(p.comment):
                ck.comment_diff.append((des, b.comment, p.comment))
        if c.side == "top":
            ck.top_count += 1
        elif c.side == "bottom":
            ck.bottom_count += 1
            # 背面无图时不参与正面检验，由项目层决定是否可检
        comps.append(c)
    ck.merged_count = len(comps)
    return ComponentDB(
        model=model, bom_path=bom.path, pnp_path=pnp.path, units=pnp.units,
        components=comps, check=ck, sources=sources or {},
    )


def _des_key(d):
    m = re.match(r"([A-Za-z]+)(\d+)", str(d))
    return (m.group(1).upper(), int(m.group(2))) if m else (str(d), 0)
