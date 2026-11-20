"""离屏渲染 GUI 自检：四区布局、440 位号、点击联动、旋转、标定弹窗。"""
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
    w.auto_confirm = True   # 自动化自测：跳过「标定未验证」强制确认弹窗
    w.show()
    app.processEvents()

    assert w.model == "OTM500", f"应加载出厂示例工程，实际 {w.model}"
    assert w.golden is not None and w.golden.shape[1] == 3680
    assert len(w._current_components()) == 440
    assert w.tree.topLevelItemCount() > 0, "位号树应有分组"
    assert w.board._pix.width() == 3680, "整板图像素应正确"
    print("[GUI] 出厂工程 / 440 位号 / 位号树 / 整板图：OK")

    # 点击联动
    w._select_component("C5")
    app.processEvents()
    assert "C5" in w.panel.title.text()
    assert w.panel.lbl_g.has_source(), "标准切片应显示"
    assert w.board._selected == "C5"
    print("[GUI] 点击位号 → 属性 + 标准局部放大图联动：OK")

    # 导入模拟样本并跑检验
    w.aligned = w.golden.copy()
    w.current = w.golden.copy()
    w.current_path = "[test] identical"
    w._on_run()
    app.processEvents()
    assert w.result is not None and len(w.result.items) == 440
    assert w.result.summary["FAIL"] == 0, "同一张图不得有异常"
    assert w.results.tbl.rowCount() > 0
    from gui.result_panel import _COLS
    hdr = [w.results.tbl.horizontalHeaderItem(c).text()
           for c in range(w.results.tbl.columnCount())]
    assert hdr == _COLS, f"结果表列应与 _COLS 一致：{hdr}"
    assert "极性属性" in hdr and "检验项目" in hdr
    pcol = hdr.index("极性属性")
    assert any(w.results.tbl.item(r, pcol) and
               w.results.tbl.item(r, pcol).text() != "—"
               for r in range(min(20, w.results.tbl.rowCount()))), \
        "结果表应显示每项极性属性，便于产线核对判退对象"
    print("[GUI] 结果表含「极性属性 / 检验项目」列：OK")
    print(f"[GUI] 全量检验 440 项：PASS={w.result.summary['PASS']} "
          f"REVIEW={w.result.summary['REVIEW']} SKIP={w.result.summary['SKIP']} FAIL=0：OK")

    # 结果联动到视图
    assert len(w.board._results) == 440
    w._select_component("C5")
    app.processEvents()
    assert w.panel.lbl_c.has_source(), "当前切片应显示"
    print("[GUI] 检验结果 → 整板框 + 当前切片联动：OK")

    # 旋转 4 次归零、缩放
    for _ in range(4):
        w.board.rotate(1)
    app.processEvents()
    assert w.board._k == 0
    w.board.rotate(1)
    assert w.board._k == 1 and w.board.image_wh() == (2280, 3680)
    w.board.reset_view()
    assert w.board._k == 0
    w.board.zoom_in(); w.board.zoom_out()
    print("[GUI] 90° 旋转 4 次归零 / 缩放：OK")

    # 标定向导能打开且显示当前几何
    from gui.calibration_dialog import CalibrationDialog
    d = CalibrationDialog(w.model, w.cal, w.golden, (3680, 2280), w)
    d._refresh_check()
    assert "两级标定一致性" in d.chk_out.toPlainText()
    print("[GUI] 标定向导一致性检查：OK")

    # 项目对话框
    from gui.project_dialog import ProjectDialog
    pd = ProjectDialog(w.model, w)
    assert pd.cb_model.count() >= 1
    print("[GUI] 项目管理对话框：OK")

    out = ROOT / "tmp" / "gui_main.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    w.grab().save(str(out))
    print("[GUI] 截图:", out)
    print("GUI_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
