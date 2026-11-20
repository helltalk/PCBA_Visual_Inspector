"""专项：主视图 ↔ 右侧 Golden/当前 两张对比图的同步缩放与旋转。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402


def main():
    app = QApplication([])
    from gui.main_window import MainWindow
    w = MainWindow()
    w.resize(1500, 940)
    w.show()
    app.processEvents()
    w._select_component("C5")
    app.processEvents()

    assert w.panel.lbl_g.has_source(), "标准切片应显示"
    r0 = w.board.relative_zoom()
    assert abs(r0 - 1.0) < 1e-6, f"初始应为适应窗口 100%，实际 {r0}"
    print("[联动] 初始三视图 100% / 0°：OK")

    # 主视图放大 → 两张对比图同倍率
    w.board.zoom_in()
    app.processEvents()
    r1 = w.board.relative_zoom()
    assert r1 > 1.1
    assert abs(w.panel.lbl_g.zoom() - r1) < 1e-6
    assert abs(w.panel.lbl_c.zoom() - r1) < 1e-6
    assert abs(w._cmp_zoom - r1) < 1e-6
    print(f"[联动] 主视图放大 → 右侧 {int(r1 * 100)}% 同步：OK")

    # 右侧滚轮 → 主视图与另一张对比图同倍率（双向、无回环）
    w._on_compare_zoom(1.25, QPointF(20, 20))
    app.processEvents()
    r2 = w.board.relative_zoom()
    assert abs(r2 - r1 * 1.25) < 0.02, f"反向联动失败 {r2} vs {r1 * 1.25}"
    assert abs(w.panel.lbl_g.zoom() - r2) < 1e-6
    assert abs(w.panel.lbl_c.zoom() - r2) < 1e-6
    print("[联动] 右侧滚轮 → 主视图与另一张同步：OK")

    # 主视图旋转 → 两张对比图同角度，4 次归零
    w.board.rotate(1)
    app.processEvents()
    assert w.panel.lbl_g.rotation() == 90
    assert w.panel.lbl_c.rotation() == 90
    for _ in range(3):
        w.board.rotate(1)
    app.processEvents()
    assert w.board._k == 0 and w.panel.lbl_g.rotation() == 0
    print("[联动] 90° 旋转同步 / 4 次归零：OK")

    # 切换位号保持倍率与角度
    w.board.rotate(1)
    app.processEvents()
    z = w.board.relative_zoom()
    w._select_component("U6")
    app.processEvents()
    assert w.panel.lbl_g.has_source()
    assert abs(w.panel.lbl_g.zoom() - z) < 1e-6
    assert w.panel.lbl_g.rotation() == 90
    print("[联动] 切换位号保持倍率/角度：OK")

    # 关闭同步后主视图缩放不再影响右侧；重开自动对齐
    w.chk_sync.setChecked(False)
    app.processEvents()
    keep = w.panel.lbl_g.zoom()
    w.board.zoom_in()
    app.processEvents()
    assert abs(w.panel.lbl_g.zoom() - keep) < 1e-6
    w.chk_sync.setChecked(True)
    app.processEvents()
    assert abs(w.panel.lbl_g.zoom() - w.board.relative_zoom()) < 1e-6
    print("[联动] 同步开关关闭/重开对齐：OK")

    # 双击复位只复位倍率，不改变角度
    rot = w.panel.lbl_g.rotation()
    w._on_view_reset()
    app.processEvents()
    assert abs(w.board.relative_zoom() - 1.0) < 1e-6
    assert abs(w.panel.lbl_g.zoom() - 1.0) < 1e-6
    assert w.panel.lbl_g.rotation() == rot
    print("[联动] 双击复位倍率（角度保留）：OK")

    # 真实重绘：paintEvent 后的截图必须有图像内容，而非纯背景
    img = w.panel.lbl_g.grab().toImage()
    assert not img.isNull()
    colors = {img.pixelColor(x, y).rgb()
              for x in range(10, img.width() - 10, 17)
              for y in range(10, img.height() - 10, 17)}
    assert len(colors) > 8, "局部对比图应渲染出真实图像纹理"
    print(f"[联动] 离屏真实重绘：{len(colors)} 种像素色：OK")

    # 主视图红框与右侧细框严格表示同一 ROI（大小一致）
    c = w.db.by_designator()["U6"]
    f = w.panel.lbl_g._focus
    assert not f.isNull()
    assert abs(f.width() - c.roi[2]) < 1.0 and abs(f.height() - c.roi[3]) < 1.0
    print("[联动] 主视图 ROI 框与右侧细框尺寸一致：OK")

    print("SYNC_VIEW_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
