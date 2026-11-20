"""BOM / Pick&Place 解析与交叉核对（使用出厂真实文件）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.bom_parser import parse_bom, detect_format  # noqa: E402
from core.pickplace_parser import parse_pickplace, side_of  # noqa: E402
from core.component_db import merge, norm_text  # noqa: E402

ROOT_P = ROOT / "projects" / "OTM500"
BOM = ROOT_P / "bom" / "1.xlsx"
PNP = ROOT_P / "coordinates" / "Pick Place for Data acquisition.csv"


def main():
    assert detect_format(BOM) == "xls", "1.xlsx 实际是 OLE2 .xls，必须按魔数识别"
    b = parse_bom(BOM)
    assert b.fmt == "xls" and b.count == 569 and b.declared_quantity == 569
    assert not b.issues and not b.duplicates
    print("[BOM] 569 位号 / 137 物料行 / Quantity 合计一致：OK")

    p = parse_pickplace(PNP)
    assert p.count == 569 and p.units == "mil"
    assert p.layers.get("TopLayer") == 440 and p.layers.get("BottomLayer") == 129
    assert not p.duplicates and p.header_row == 12
    print("[PnP] Altium 元数据跳过 / 569 坐标 / Top440 Bottom129：OK")

    r = p.rows[0]
    assert abs(r.x_mm - r.cad_x * 0.0254) < 1e-9
    assert side_of("TopLayer") == "top" and side_of("BottomLayer") == "bottom"
    print("[单位] mil→mm 换算 / 层归属：OK")

    db = merge(b, p, model="OTM500")
    assert db.check.merged_count == 569
    assert not db.check.bom_only and not db.check.pnp_only
    assert not db.check.duplicates_bom and not db.check.duplicates_pnp
    assert db.check.top_count == 440 and db.check.bottom_count == 129
    assert all(c.inspectable for c in db.components)
    print("[交叉核对] 0 缺失 / 0 多余 / 0 重复 / 569 条统一档案：OK")

    # 误投提示：把坐标文件当 BOM、把 BOM 当坐标
    wrong = parse_bom(PNP)
    assert wrong.count == 0 and any("Pick & Place" in x for x in wrong.issues)
    wrong2 = parse_pickplace(BOM)
    assert wrong2.count == 0 and any("BOM" in x for x in wrong2.issues)
    print("[误投保护] BOM/坐标互相投错时给出明确提示：OK")

    assert norm_text("SOP 4") == norm_text("SOP_4")
    assert norm_text("1K/1%") == norm_text("1k/1%")
    print("[标准化] 封装空格/下划线与型号大小写归一：OK")
    print("PARSERS_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
