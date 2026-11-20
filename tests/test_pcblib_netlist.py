"""Altium .PcbLib / .Net 设计真值解析回归（合成样例，不依赖 E: 盘）。"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.pcblib_import import (  # noqa: E402
    FootprintGeometry, Pad, PcbLibResult, normalize_name,
)
from core.netlist_import import parse_netlist_text  # noqa: E402


def _tqfn_like():
    fp = FootprintGeometry("TQFN-32-like")
    # 32 个信号脚，阵列原点故意不是 (0,0)，复现 TQFN-32 封装原点偏移
    ox, oy = -2.5, 1.75
    for i in range(32):
        ang = 2.0 * 3.141592653589793 * i / 32.0
        fp.pads.append(Pad(
            number=str(i + 1),
            x_mm=round(ox + 2.3 * __import__("math").cos(ang), 4),
            y_mm=round(oy + 2.3 * __import__("math").sin(ang), 4),
            w_mm=0.7, h_mm=0.35, layer=1, hole_mm=0.0,
        ))
    # 中心裸露焊盘 + 25 个 0.5×0.5 / 0.3mm 孔散热过孔，共用编号 33
    fp.pads.append(Pad("33", ox, oy, 3.15, 3.15, 1, 0.0))
    for gy in range(5):
        for gx in range(5):
            fp.pads.append(Pad(
                number="33", x_mm=round(ox - 1.2 + 0.6 * gx, 4),
                y_mm=round(oy - 1.2 + 0.6 * gy, 4),
                w_mm=0.5, h_mm=0.5, layer=74, hole_mm=0.3,
            ))
    return fp


def _rj45_like():
    # 4 个屏蔽角脚共用编号 2：按编号去重会把 pad_center 拉偏
    return FootprintGeometry("RJ45-like", pads=[
        Pad("1", 0.0, 0.0, 1.0, 1.0, 1, 0.0),
        Pad("2", -3.0, -3.0, 1.0, 1.0, 1, 0.0),
        Pad("2", +3.0, -3.0, 1.0, 1.0, 1, 0.0),
        Pad("2", -3.0, +3.0, 1.0, 1.0, 1, 0.0),
        Pad("2", +3.0, +3.0, 1.0, 1.0, 1, 0.0),
    ])


def main():
    # 1) 0.25mm² 边界的散热过孔必须被识别；中心大焊盘只保留 32 个信号脚参与中心计算
    fp = _tqfn_like()
    assert len(fp.pads) == 58
    assert len(fp.thermal_vias()) == 25, "0.5×0.5mm / 0.3mm 孔的过孔面积恰好 0.25mm²"
    assert len(fp.signal_pads(pin_count=53)) == 32, "网表 53 条连接绝不能截断物理 pad"
    cx, cy = fp.pad_center(pin_count=53)
    assert abs(cx - (-2.5)) < 0.5 and abs(cy - 1.75) < 0.5, \
        f"信号脚阵列中心异常: {(cx, cy)}"
    print("[PcbLib] 58=32+25+1 / 网表 53 不参与过滤 / 阵列中心正常：OK")

    # 2) 同编号屏蔽脚不能按编号去重
    rj = _rj45_like()
    assert len(rj.signal_pads()) == 5
    assert rj.pad_center() == (0.0, 0.0), "共享编号的屏蔽脚被错误合并"
    print("[PcbLib] 同编号屏蔽脚保留 / pad_center 不被拉偏：OK")

    # 3) 归一化碰撞必须显式暴露；精确名始终可取，歧义归一化名不静默覆盖
    res = PcbLibResult(path="synthetic", footprints={
        "SO-8_N": FootprintGeometry("SO-8_N"),
        "SO8_N": FootprintGeometry("SO8_N"),
        "SOP 6": FootprintGeometry("SOP 6"),
    })
    assert normalize_name("SO-8_N") == normalize_name("SO8_N") == "so8n"
    assert res.normalization_collisions() == {"so8n": ["SO-8_N", "SO8_N"]}
    assert res.by_norm.get("so8n") is None
    assert res.get("SO-8_N") is not None and res.get("SO8_N") is not None
    print("[PcbLib] SO-8_N / SO8_N 碰撞显式记录，精确名不丢：OK")

    # 4) .Net 的引脚数是"已连接引脚数"旁证，不是物理 pad 数
    net_text = """
[
U46
SOP 6
AQV252GAX
]
[
U34
SO-8C_N
LMV321
]
(
GND
U46-5
U34-4
)
(
+3.3V
U46-1
)
(
SIG
U34-2
)
"""
    nl = parse_netlist_text(net_text)
    counts = nl.footprint_connected_pin_counts()
    assert counts["SOP 6"] == 2 and counts["SO-8C_N"] == 2
    assert nl.footprint_pin_counts()["SO-8C_N"] == 2, "旧字段也必须是'已连接'语义"
    assert "footprint_connected_pin_counts" in nl.to_dict()
    print("[Netlist] 已连接引脚数旁证 / 旧字段兼容 / 不冒充物理 pad 数：OK")

    # 5) save() 必须带上网表旁证，且精确名优先于归一化名
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "pcblib.json"
        res.save(out, {"SO-8_N": 8, "SO8_N": 5, "sop6": 5})
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["footprints"]["SO-8_N"]["net_connected_pins"] == 8
        assert data["footprints"]["SO8_N"]["net_connected_pins"] == 5
        assert data["footprints"]["SOP 6"]["net_connected_pins"] == 5
        assert data["name_collisions"]["so8n"] == ["SO-8_N", "SO8_N"]
    print("[Save] pin_counts 随档案落盘 / 精确名不被碰撞污染：OK")

    print("PCBLIB_NETLIST_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
