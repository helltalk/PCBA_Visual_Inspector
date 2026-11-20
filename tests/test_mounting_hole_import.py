"""安装孔 CAD 坐标导入器 + 像素/CAD 自动匹配拟合测试（纯算法，无需 GUI）。"""
from __future__ import annotations

import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _make_pixels(cad, sx=16.69, ang_deg=5.0, tx=300.0, ty=200.0):
    a = math.radians(ang_deg)
    out = []
    for c in cad:
        u = sx * math.cos(a) * c["x_mm"] - sx * math.sin(a) * c["y_mm"] + tx
        v = sx * math.sin(a) * c["x_mm"] + sx * math.cos(a) * c["y_mm"] + ty
        out.append((u, v))
    return out


def main():
    from core.mounting_hole_import import (import_mounting_holes,
                                          match_and_fit_four_holes,
                                          save_mounting_holes, load_mounting_holes)

    cad = [
        {"name": "MH1", "x_mm": 10.0, "y_mm": 10.0, "diameter_mm": 3.0},
        {"name": "MH2", "x_mm": 110.0, "y_mm": 10.0, "diameter_mm": 3.0},
        {"name": "MH3", "x_mm": 110.0, "y_mm": 90.0, "diameter_mm": 3.0},
        {"name": "MH4", "x_mm": 10.0, "y_mm": 90.0, "diameter_mm": 3.0},
    ]
    pix = _make_pixels(cad)
    tmp = tempfile.mkdtemp()

    # CSV（带表头 + 乱序 + 直径列）
    csvp = os.path.join(tmp, "holes.csv")
    with open(csvp, "w") as f:
        f.write("designator,X(mm),Y(mm),diameter\n")
        for nm in ["MH3", "MH1", "MH4", "MH2"]:
            c = next(x for x in cad if x["name"] == nm)
            f.write(f'{nm},{c["x_mm"]},{c["y_mm"]},{c["diameter_mm"]}\n')
    r = import_mounting_holes(csvp)
    assert r["ok"] and len(r["holes"]) == 4, r
    print("[导入] CSV（乱序表头）解析 4 孔：OK")

    # DXF
    dxfp = os.path.join(tmp, "board.dxf")
    with open(dxfp, "w") as f:
        f.write("0\nSECTION\n2\nENTITIES\n")
        for c in cad:
            f.write(f'0\nCIRCLE\n8\nM\n10\n{c["x_mm"]}\n20\n{c["y_mm"]}\n40\n{c["diameter_mm"]/2}\n')
        f.write("0\nENDSEC\n0\nEOF\n")
    r2 = import_mounting_holes(dxfp)
    assert r2["ok"] and len(r2["holes"]) == 4, r2
    print("[导入] DXF CIRCLE 解析 4 孔：OK")

    # Gerber
    gbr = os.path.join(tmp, "mech.gbr")
    with open(gbr, "w") as f:
        f.write("%MOMM*%\n%FSLAX24Y24*%\n%ADD10C,3.0*%\n")
        for c in cad:
            x = int(round(c["x_mm"] / 1e-4)); y = int(round(c["y_mm"] / 1e-4))
            f.write(f"D10*\nX{x}Y{y}D03*\n")
        f.write("M02*\n")
    r3 = import_mounting_holes(gbr)
    assert r3["ok"] and len(r3["holes"]) == 4, r3
    print("[导入] Gerber 闪孔解析 4 孔：OK")

    # 匹配拟合：乱序 CSV 孔 ↔ 旋转后像素孔
    m = match_and_fit_four_holes(pix, r["holes"])
    assert m["ok"], m
    assert m["eval"]["rms_px"] < 0.01, m["eval"]
    assert abs(m["eval"]["geometry"]["rotation_deg"] - 5.0) < 1e-3, \
        m["eval"]["geometry"]["rotation_deg"]
    print(f"[匹配] 全排列最小残差拟合 RMS={m['eval']['rms_px']}px "
          f"旋转={m['eval']['geometry']['rotation_deg']:.3f}°：OK")

    # 容错：故意把 CAD 顺序打乱，仍能找到正确对应
    import random
    shuffled = cad[:]
    random.seed(7); random.shuffle(shuffled)
    m2 = match_and_fit_four_holes(pix, shuffled)
    assert m2["ok"] and m2["eval"]["rms_px"] < 0.01, m2["eval"]
    print("[匹配] CAD 乱序仍正确对应（RMS<0.01）：OK")

    # 工程内存取往返
    save_mounting_holes("TESTMOD", r["holes"], csvp)
    back = load_mounting_holes("TESTMOD")
    assert len(back) == 4, back
    print("[存取] 安装孔 CAD 坐标存盘/读回：OK")

    # ---- Excellon 钻孔文件（Altium NC Drill *.TXT 风格）----
    # 大量小直径过孔(T1) + 恰好 4 个最大直径安装孔(T9, Φ3.5mm)
    exf = os.path.join(tmp, "drill.TXT")
    lines = ["M48", ";FILE_FORMAT=2:5", "INCH,LZ",
             "T1C0.00787", "T9C0.13780", "%", "T1"]
    for i in range(6):  # 6 个小孔
        lines.append(f"X{100000 + i*5000:07d}Y{100000:07d}")
    lines.append("T9")
    # 四角安装孔（与真实 OTM500 同尺度：0.23622~7.44095 inch）
    for cx, cy in [("0023622", "0023622"), ("0744095", "0023622"),
                   ("0744095", "0488189"), ("0023622", "0488189")]:
        lines.append(f"X{cx}Y{cy}")
    lines.append("M30")
    with open(exf, "w") as f:
        f.write("\n".join(lines) + "\n")
    re_ = import_mounting_holes(exf)
    assert re_["ok"], re_
    assert re_["format"] == "excellon", re_["format"]
    assert len(re_["holes"]) == 4, re_["holes"]
    assert all(abs(h["diameter_mm"] - 3.5) < 0.01 for h in re_["holes"]), re_["holes"]
    xs = [h["x_mm"] for h in re_["holes"]]; ys = [h["y_mm"] for h in re_["holes"]]
    assert abs(min(xs) - 6.0) < 1e-2 and abs(max(xs) - 189.0) < 1e-2, (min(xs), max(xs))
    assert abs(min(ys) - 6.0) < 1e-2 and abs(max(ys) - 124.0) < 1e-2, (min(ys), max(ys))
    print("[导入] Excellon 钻孔解析：从 940→自动选 4 个 Φ3.5mm 安装孔，坐标 (6/189)×(6/124)mm：OK")

    # ---- 真实文件实测（仅当该路径存在时）----
    real = (r"E:/AI应用/PCBA/Project Outputs for OTM_500_Data acquisition/"
            r"Project Outputs for OTM_500_Data acquisition/Data acquisition.TXT")
    if os.path.exists(real):
        rr = import_mounting_holes(real)
        assert rr["ok"] and rr["format"] == "excellon" and len(rr["holes"]) == 4, rr
        assert all(abs(h["diameter_mm"] - 3.5) < 0.01 for h in rr["holes"]), rr["holes"]
        print("[导入] 真实 OTM500 钻孔文件实测：4 个安装孔 ⌀3.5mm 解析正确：OK")

    print("MOUNTING_HOLE_IMPORT_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
