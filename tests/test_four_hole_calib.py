"""四安装孔「一键标定」在标定对话框中的集成冒烟测试（离屏）。

验证两段：
  A. 合成板：自动检测填表；Altium 风格 CAD（Y 向上）一键标定得到含旋转的镜像仿射，
     且不旋转原图（预先 warpAffine 会让标定绑定到摆正图坐标系，重启后失效）。
  B. 真实 OTM500 板：四孔自动检测能避开 fiducial / 大焊盘，拟合结果与已落盘标定
     一致；锁死「四角各挑一个」误检与「全排列选到镜像错解」两个历史 bug。
"""
from __future__ import annotations

import math
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402


def _silence_boxes():
    # 离屏无事件循环，弹窗会阻塞
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)


def main():
    app = QApplication([])
    import json
    import numpy as np

    from core.image_registration import CalibrationSet  # noqa: E402
    from gui.calibration_dialog import CalibrationDialog  # noqa: E402
    from tests.test_hole_detection import _make_board  # noqa: E402

    cal_path = ROOT / "projects" / "OTM500" / "calibration" / "calibration.json"

    # ================= A. 合成板 =================
    cs = CalibrationSet.load(cal_path)
    img, gt, px = _make_board()
    W, H = img.shape[1], img.shape[0]
    d = CalibrationDialog("OTM500", cs, img, (W, H), None)

    d._auto_detect_holes()
    assert d._last_hole_res["found"] == 4, f"应检出 4 孔，实际 {d._last_hole_res['found']}"
    for r in range(4):
        assert d.tbl_h.item(r, 0) and d.tbl_h.item(r, 1) and d.tbl_h.item(r, 2), \
            f"第{r+1}行像素列未填"
        assert float(d.tbl_h.item(r, 1).text()) > 0, "u 像素应已填"
    assert "四安装孔检测" in d.holes_out.toPlainText(), "应报告四孔检测"
    det = [(h["u"], h["v"]) for h in d._last_hole_res["holes"]]
    max_err0 = max(min(math.hypot(p[0] - g[0], p[1] - g[1]) for g in gt) for p in det)
    assert max_err0 < 12.0, f"检测孔位与真值偏差过大：{max_err0}"
    print("[A] 自动检测四孔 → tbl_h 填入像素坐标（与真值吻合）：OK")

    # CAD 用 Altium 习惯：Y 轴向上（与图像 Y 向下相反，故拟合应为镜像）
    cx, cy = W / 2.0, H / 2.0
    a, b = 560.0, 360.0
    cad_rect = [(cx + a, cy + b), (cx - a, cy + b), (cx - a, cy - b), (cx + a, cy - b)]
    d._cad_holes = [{"name": f"H{i + 1}", "x_mm": x / px, "y_mm": (H - y) / px,
                     "diameter_mm": 3.0} for i, (x, y) in enumerate(cad_rect)]

    _silence_boxes()
    d._oneclick_calibrate()
    assert d.pending_eval is not None, "应产生评估结果"
    assert d.pending_eval["status"] in ("OK", "WARN"), d.pending_eval["status"]
    assert d.pending_eval["rms_px"] < 3.0, d.pending_eval["rms_px"]
    assert d.golden is img, "一键标定不应替换/旋转原标准图"
    geo = d.pending_t.describe()
    assert geo["mirrored"] is True, "Altium Y 向上 → 顶面标定应为镜像"
    assert abs(abs(geo["rotation_deg"]) - 2.5) < 1.0, \
        f"应还原合成板 2.5° 倾斜，实际 {geo['rotation_deg']}"
    assert d.cal.side("top").verified is True, "应标记为已验证"
    print(f"[A] 一键标定 → RMS={d.pending_eval['rms_px']}px 状态={d.pending_eval['status']}，"
          f"旋转 {geo['rotation_deg']}° / 镜像，原图未被摆正替换：OK")

    # ================= B. 真实 OTM500 整板闭环 =================
    ref = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
    mh = ROOT / "projects" / "OTM500" / "calibration" / "mounting_holes.json"
    if not (ref.is_file() and mh.is_file()):
        print("[B] 真实板数据缺失，跳过")
    else:
        from core.imutil import imread  # noqa: E402
        from core.mounting_hole_import import load_mounting_holes  # noqa: E402
        real = imread(str(ref))
        cs2 = CalibrationSet.load(cal_path)
        d2 = CalibrationDialog("OTM500", cs2, real,
                               (real.shape[1], real.shape[0]), None)
        d2._cad_holes = load_mounting_holes("OTM500")
        d2._auto_detect_holes()
        r = d2._last_hole_res
        assert r["found"] == 4, f"真实板应检出 4 孔，实际 {r['found']}"
        assert r.get("rect_picked") is True, "应由矩形拓扑优选选出"
        assert r["selfcheck"]["valid"], f"矩形自检应通过：{r['selfcheck']}"
        # 真实四安装孔（白圈黑环）像素真值，防止 fiducial/大焊盘误入
        truth = [(258.0, 194.9), (3378.8, 63.1), (3464.3, 2074.7), (343.3, 2206.5)]
        for h in r["holes"]:
            assert min(math.hypot(h["u"] - t[0], h["v"] - t[1]) for t in truth) < 15.0, \
                f"检出位置 {h['u']},{h['v']} 不在真实安装孔上"
        print("[B] 真实板四孔检测避开 fiducial → 矩形自检 "
              f"对边倾角差 {r['selfcheck']['angle_diff_deg']}°：OK")

        d2._oneclick_calibrate()
        assert d2.pending_eval["status"] in ("OK", "WARN"), d2.pending_eval["status"]
        saved = np.array(json.loads(cal_path.read_text(encoding="utf-8"))
                         ["top"]["transform"]["params"], dtype=float)
        got = np.array(d2.pending_t.p, dtype=float)
        diff = float(np.max(np.abs(got - saved)))
        assert diff < 1.0, f"闭环拟合应与已落盘标定一致，实际差 {diff}px"
        assert d2.pending_t.describe()["mirrored"] is True, "不得选到非镜像错解"
        print(f"[B] 真实板检测→拟合闭环与落盘标定最大差 {diff:.4f}px：OK")

    print("FOUR_HOLE_CALIB_OK")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.exit(rc)
