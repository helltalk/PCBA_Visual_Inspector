"""Altium 生成的 .Net 网表导入（引脚级设计真值）。

文件格式（Protel/Altium "Generated xxx.Net"，Windows-1252/GB18030 文本）：
  [                      元件段开始
  DESIGNATOR             位号
  FOOTPRINT              封装名
  Comment / Value        型号或参数
  ...                    其余属性（可空行）
  ]
  (                      网络段开始
  NET_NAME               网络名
  U1-1                   引脚：位号-编号
  R2-2
  )

用途：
  1. 给 PcbLib 的封装提供【已连接引脚数】旁证；**不能**用它过滤物理 pad。
     实测 .Net 只列已接网络的脚，NC 脚缺失；散热过孔共用编号 33 还会把计数抬高。
     物理 pad 数只能来自 .PcbLib。
  2. 位号 ↔ 封装 ↔ 型号 的设计真值绑定（可核对 BOM / Pick&Place）
  3. 引脚级连接，配合 PcbLib 焊盘局部坐标 + 四孔标定，可做"焊盘↔设计网络"审计
     —— 这是 Gerber（无属性）和 Pick&Place（只有中心点）都给不了的信息。

对外主入口：
  load_netlist(path) -> NetlistResult
  NetlistResult.components / .nets / .pins_of / .footprint_connected_pin_counts / .save
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .pcblib_import import normalize_name

_PIN_RE = re.compile(r"^([A-Za-z]+[0-9A-Za-z_]*)-([0-9A-Za-z]+)$")


@dataclass
class NetComponent:
    designator: str
    footprint: str = ""
    value: str = ""
    attributes: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


@dataclass
class Net:
    name: str
    pins: list = field(default_factory=list)   # [{"designator","pin","raw"}]

    def to_dict(self):
        return asdict(self)


@dataclass
class NetlistResult:
    path: str
    components: list = field(default_factory=list)  # List[NetComponent]
    nets: list = field(default_factory=list)        # List[Net]
    parse_notes: list = field(default_factory=list)

    def by_designator(self):
        return {c.designator: c for c in self.components}

    def pins_of(self, designator):
        out = []
        for net in self.nets:
            for p in net.pins:
                if p["designator"] == designator:
                    out.append({"net": net.name, "pin": p["pin"]})
        return out

    def pins_by_designator(self):
        out = defaultdict(list)
        for net in self.nets:
            for p in net.pins:
                out[p["designator"]].append({"net": net.name, "pin": p["pin"]})
        return dict(out)

    def footprint_name_collisions(self):
        """归一化后指向多个原始封装名的情况，例如 SO-8_N / SO8_N。"""
        by_norm = defaultdict(set)
        for c in self.components:
            by_norm[normalize_name(c.footprint)].add(c.footprint)
        return {k: sorted(v) for k, v in by_norm.items() if len(v) > 1}

    def footprint_connected_pin_counts(self):
        """每个封装在网表中出现的最大【已连接引脚数】。

        注意：这不是物理 pad 数，不能用于剔除 PcbLib 的 NC 脚或散热过孔。
        输出同时保留原始封装名键与无歧义的归一化别名键，避免 SO-8_N / SO8_N 碰撞。
        """
        pb = self.pins_by_designator()
        variants = defaultdict(set)
        for c in self.components:
            variants[normalize_name(c.footprint)].add(c.footprint)
        counts, norm_counts = {}, defaultdict(int)
        for c in self.components:
            n = len(pb.get(c.designator, []))
            raw = c.footprint
            counts[raw] = max(counts.get(raw, 0), n)
            key = normalize_name(raw)
            norm_counts[key] = max(norm_counts[key], n)
        for key, n in norm_counts.items():
            if len(variants[key]) == 1:  # 碰撞时不写归一化别名
                counts[key] = max(counts.get(key, 0), n)
        return counts

    def footprint_pin_counts(self):
        """兼容旧名；返回值语义是"已连接引脚数"，不是物理 pad 数。"""
        return self.footprint_connected_pin_counts()

    def pin_count_histogram(self):
        pb = self.pins_by_designator()
        return dict(sorted(Counter(len(v) for v in pb.values()).items()))

    def to_dict(self):
        connected = self.footprint_connected_pin_counts()
        return {
            "format": "CAD_TRUTH_NETLIST",
            "version": "0.1.1",
            "source_path": self.path,
            "component_count": len(self.components),
            "net_count": len(self.nets),
            "pin_count_histogram": self.pin_count_histogram(),
            "footprint_connected_pin_counts": connected,
            "footprint_pin_counts": connected,  # deprecated alias，语义同上
            "footprint_name_collisions": self.footprint_name_collisions(),
            "components": [c.to_dict() for c in self.components],
            "nets": [n.to_dict() for n in self.nets],
            "parse_notes": self.parse_notes,
        }

    def save(self, path):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                     encoding="utf-8")
        return p


def _decode(raw: bytes) -> str:
    for enc in ("gb18030", "cp1252", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def parse_netlist_text(text: str, path=""):
    """按 [元件] / (网络) 块解析。空行不影响。"""
    res = NetlistResult(path=path)
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if line == "[":
            i += 1
            fields = []
            while i < n and lines[i] != "]":
                fields.append(lines[i])
                i += 1
            i += 1  # skip ]
            if not fields or not fields[0]:
                continue
            # 清洗尾部空行
            while fields and not fields[-1]:
                fields.pop()
            res.components.append(NetComponent(
                designator=fields[0],
                footprint=fields[1] if len(fields) > 1 else "",
                value=fields[2] if len(fields) > 2 else "",
                attributes=fields[3:],
            ))
            continue
        if line == "(":
            i += 1
            fields = []
            while i < n and lines[i] != ")":
                fields.append(lines[i])
                i += 1
            i += 1  # skip )
            fields = [f for f in fields if f]
            if not fields:
                continue
            name, pins = fields[0], []
            for raw in fields[1:]:
                m = _PIN_RE.match(raw)
                if m:
                    pins.append({"designator": m.group(1), "pin": m.group(2),
                                 "raw": raw})
                else:
                    res.parse_notes.append(f"网络 {name} 中无法解析的引脚项: {raw}")
            res.nets.append(Net(name=name, pins=pins))
            continue
        i += 1
    if not res.components and not res.nets:
        res.parse_notes.append("未识别到任何 [元件] 或 (网络) 块，请确认是 Altium Generated Netlist")
    return res


def load_netlist(path):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    return parse_netlist_text(_decode(p.read_bytes()), path=str(p))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="解析 Altium .Net 网表设计真值")
    ap.add_argument("netlist", help=".Net 路径")
    ap.add_argument("-o", "--output", help="输出 JSON 路径")
    args = ap.parse_args()
    nl = load_netlist(args.netlist)
    data = json.dumps(nl.to_dict(), ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(data, encoding="utf-8")
        print(f"已写出 {out}：{len(nl.components)} 个元件 / {len(nl.nets)} 条网络")
    else:
        print(data[:8000])
