"""专项：ROI 与丝印框对齐（平移/尺寸系数/两点锚点/框编辑联动）。"""
from __future__ import annotations

import cmath
import math
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import roi_align  # noqa: E402
from core.component_db import ComponentDB  # noqa: E402


def test_simple():
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    snap = roi_align.snapshot(db, "top")
    assert len(snap) == 440
    c = db.by_designator()["C5"]
    r0, p0 = tuple(c.roi), (c.pixel_x, c.pixel_y)

    st = roi_align.apply_simple(db, snap, "top", dx=10, dy=-6,
                                factor=0.8, image_wh=(3680, 2280))
    assert st["applied"] == 440
    assert abs(c.roi[2] - r0[2] * 0.8) < 0.02
    assert abs(c.roi[0] - (r0[0] + 0.1 * r0[2] + 10)) < 0.02
    assert abs(c.pixel_x - (p0[0] + 10)) < 0.02
    print("[对齐] 整体平移 + 尺寸系数（中心为锚点）：OK")

    roi_align.restore(db, snap)
    assert tuple(c.roi) == r0 and abs(c.pixel_x - p0[0]) < 1e-9
    print("[对齐] snapshot/restore 可完整还原：OK")

    # 多次调整不得累积误差：始终以 snap 为基准重算
    for _ in range(5):
        roi_align.apply_simple(db, snap, "top", dx=7, dy=3, factor=1.1)
    assert abs(c.pixel_x - (p0[0] + 7)) < 0.02
    print("[对齐] 重复调整无累积误差：OK")
    roi_align.restore(db, snap)


def test_similarity():
    db = ComponentDB.load(ROOT / "projects" / "OTM500" / "components.json")
    snap = roi_align.snapshot(db, "top")
    c = db.by_designator()["C5"]
    p0 = (c.pixel_x, c.pixel_y)

    nom = [(100.0, 100.0), (1000.0, 500.0)]
    a = 1.02 * cmath.exp(1j * math.radians(3.0))
    b = complex(17.0, -9.0)
    act = []
    for x, y in nom:
        q = a * complex(x, y) + b
        act.append((q.real, q.imag))
    par = roi_align.fit_similarity(nom, act)
    assert abs(par["scale"] - 1.02) < 1e-6
    assert abs(par["rot_deg"] - 3.0) < 1e-6
    assert par["residual_max_px"] < 1e-6
    print("[对齐] 两点拟合平移+旋转+缩放精确解：OK")

    # 构造真实位号基准下的变换并检查映射结果
    nom2 = [(p0[0], p0[1]),
            (p0[0] + 800.0, p0[1] + 400.0)]
    act2 = []
    for x, y in nom2:
        q = a * complex(x, y) + b
        act2.append((q.real, q.imag))
    par2 = roi_align.fit_similarity(nom2, act2)
    st = roi_align.apply_similarity(db, snap, "top", par2,
                                    image_wh=(3680, 2280))
    assert st["applied"] == 440
    expect = a * complex(p0[0], p0[1]) + b
    assert abs(c.pixel_x - expect.real) < 0.02
    assert abs(c.pixel_y - expect.imag) < 0.02
    assert abs(c.roi[2] - snap["C5"][0][2] * 1.02) < 0.02
    print("[对齐] 相似变换应用到 440 项并等比缩放 ROI：OK")

    ov = roi_align.overrides_from(db, snap, "top")
    assert len(ov) == 440 and "C5" in ov
    print("[对齐] 结果可转成持久化 overrides：OK")

    for bad in ([(1.0, 1.0)], [(0, 0), (10, 10), (20, 20)]):
        try:
            roi_align.fit_similarity(bad, bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"应拒绝共线/不足点：{bad}")
    print("[对齐] 不足 2 点 / 共线点被拒绝：OK")
    roi_align.restore(db, snap)


def test_gui_edit():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from gui.main_window import MainWindow
    w = MainWindow()
    w.resize(1500, 940)
    w.show()
    app.processEvents()
    w._select_component("C5")
    app.processEvents()
    c = w.db.by_designator()["C5"]
    old = tuple(c.roi)

    # 主视图选中框可命中（编辑入口）
    w.board.set_edit_roi(True)
    sr = w.board._selected_screen_rect()
    assert sr is not None and sr.width() > 0
    print("[对齐] 主视图选中框可拖拽命中：OK")

    # 拖动改 ROI → 右侧两张对比图使用同一个 ROI
    new = (old[0] + 6, old[1] + 4, old[2] * 0.9, old[3] * 0.9)
    w._on_roi_edited("C5", new)
    app.processEvents()
    assert c.roi != old and abs(c.roi[2] - new[2]) < 0.05
    assert w.panel.lbl_g.has_source()
    f = w.panel.lbl_g._focus
    assert abs(f.width() - c.roi[2]) < 1.0
    assert abs(f.height() - c.roi[3]) < 1.0
    assert "C5" in w.overrides
    print("[对齐] 框编辑实时同步右侧细框（尺寸一致）：OK")

    # 复位到标定默认（测试会写 overrides.json，跑完必须还原现场数据）
    from core.paths import project_dir
    ov_path = project_dir("OTM500") / "roi" / "overrides.json"
    bak = ov_path.read_bytes() if ov_path.exists() else None
    try:
        w._reset_align()
        app.processEvents()
        assert w.overrides == {}
        assert tuple(w.db.by_designator()["C5"].roi) == old
        print("[对齐] 恢复标定默认：OK")
    finally:
        if bak is None:
            if ov_path.exists():
                ov_path.unlink()
        else:
            ov_path.write_bytes(bak)
    return 0


def main():
    test_simple()
    test_similarity()
    test_gui_edit()
    print("ROI_ALIGN_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
