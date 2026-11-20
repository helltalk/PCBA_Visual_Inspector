"""Pick & Place 坐标解析：兼容 Altium Designer 导出格式。

真实文件头部含设计信息、日期、路径与 `Units used: mil` 声明，
正式表头在中间（本例为第 13 行），因此必须扫描定位表头而不是固定行号。
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

MIL2MM = 0.0254

_FIELD_ALIASES = {
    "designator": ("designator", "ref", "refdes", "ref_des", "component"),
    "comment": ("comment", "value", "partnumber"),
    "layer": ("layer", "side"),
    "footprint": ("footprint", "package", "pattern"),
    "x": ("centerx", "centerxmil", "centerymm", "x", "xmm", "xmil", "midx"),
    "y": ("centery", "centerymil", "centerymm", "y", "ymm", "ymil", "midy"),
    "rotation": ("rotation", "rot", "angle"),
    "description": ("description",),
}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


@dataclass
class PnpRow:
    designator: str
    comment: str = ""
    layer: str = ""
    footprint: str = ""
    cad_x: float = 0.0          # 设计单位原值
    cad_y: float = 0.0
    x_mm: float = 0.0
    y_mm: float = 0.0
    rotation: float = 0.0
    description: str = ""
    source_row: int = 0


@dataclass
class PnpResult:
    path: str = ""
    units: str = "mil"
    header_row: int = -1
    rows: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    layers: dict = field(default_factory=dict)
    bbox: tuple = ()

    @property
    def count(self):
        return len(self.rows)

    def by_designator(self):
        return {r.designator: r for r in self.rows}

    def summary(self):
        return {
            "units": self.units,
            "header_row": self.header_row + 1,
            "records": self.count,
            "layers": self.layers,
            "duplicates": len(self.duplicates),
            "bbox_design_units": list(self.bbox),
            "issues": self.issues,
        }


def _decode(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "gbk", "utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _find_header(rows):
    for i, row in enumerate(rows[:60]):
        norm = [_norm(c) for c in row]
        cols = {}
        for key, aliases in _FIELD_ALIASES.items():
            for j, n in enumerate(norm):
                if n in aliases or any(n.startswith(a) and len(n) - len(a) <= 5 for a in aliases
                                       if a in ("centerx", "centery")):
                    cols[key] = j
                    break
        if "designator" in cols and "x" in cols and "y" in cols:
            return i, cols
    return -1, {}


def _num(v, default=0.0):
    s = str(v).strip().strip('"')
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else default


def parse_pickplace(path) -> PnpResult:
    path = Path(path)
    res = PnpResult(path=str(path))
    head = path.read_bytes()[:8]
    if head.startswith(b"\xd0\xcf\x11\xe0") or head.startswith(b"PK\x03\x04"):
        res.issues.append("该文件是 Excel 二进制/xlsx 压缩包（BOM 常见格式），"
                          "不是文本 Pick & Place 坐标文件；请在「BOM 文件」处导入")
        return res
    txt = _decode(path)
    # 单位声明
    m = re.search(r"Units\s+used\s*:\s*(mil|mm|inch)", txt, re.I)
    if m:
        res.units = m.group(1).lower()
    sample = txt[:4096]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        delim = ","
    rows = [list(r) for r in csv.reader(io.StringIO(txt), delimiter=delim)]
    hi, cols = _find_header(rows)
    if hi < 0:
        res.issues.append("未找到 Pick & Place 表头（需要 Designator / Center-X / Center-Y）")
        flat = " ".join(c.lower() for r in rows[:20] for c in r)
        if "quantity" in flat and "libref" in flat:
            res.issues.append("该文件看起来是 BOM 清单，请在「BOM 文件」处导入")
        return res
    res.header_row = hi

    def cell(row, key):
        j = cols.get(key, -1)
        return str(row[j]).strip().strip('"') if 0 <= j < len(row) else ""

    factor = MIL2MM if res.units == "mil" else (25.4 if res.units == "inch" else 1.0)
    seen = set()
    xs, ys = [], []
    for i, row in enumerate(rows[hi + 1:], start=hi + 2):
        des = cell(row, "designator")
        if not des:
            continue
        if des in seen:
            res.duplicates.append(des)
        seen.add(des)
        cx, cy = _num(cell(row, "x")), _num(cell(row, "y"))
        rot = _num(cell(row, "rotation")) % 360.0
        layer = cell(row, "layer") or "Unknown"
        pr = PnpRow(
            designator=des,
            comment=cell(row, "comment"),
            layer=layer,
            footprint=cell(row, "footprint"),
            cad_x=cx, cad_y=cy,
            x_mm=cx * factor, y_mm=cy * factor,
            rotation=rot,
            description=cell(row, "description"),
            source_row=i,
        )
        res.rows.append(pr)
        res.layers[layer] = res.layers.get(layer, 0) + 1
        xs.append(cx); ys.append(cy)
    if xs:
        res.bbox = (min(xs), min(ys), max(xs), max(ys))
    if res.units != "mil":
        res.issues.append(f"坐标单位为 {res.units}，已按 {factor} 换算为 mm")
    unknown = {k: v for k, v in res.layers.items()
               if k.lower() not in ("toplayer", "bottomlayer", "top", "bottom")}
    if unknown:
        res.issues.append(f"存在无法识别的层名：{unknown}")
    return res


def side_of(layer: str) -> str:
    l = str(layer).lower()
    if "bottom" in l:
        return "bottom"
    if "top" in l:
        return "top"
    return "unknown"


if __name__ == "__main__":
    import json
    import sys
    r = parse_pickplace(sys.argv[1])
    print(json.dumps(r.summary(), ensure_ascii=False, indent=2))
    print("first 3:", [(x.designator, x.cad_x, x.cad_y, x.rotation, x.layer) for x in r.rows[:3]])
