"""坐标标定对话框（单页面 · 四安装孔一键标定为主线）。

最简流程：
  ① 加载标准板 BMP（主窗口已传入）
  ② 🔍 自动检测四安装孔（像素 u/v 自动填入）
  ③ 📂 导入安装孔 CAD 坐标（机械层 / 坐标表 / DXF / Gerber，零手敲）
  ④ ↻ 一键标定（自动匹配 4! 组合 → 锁定镜像方向 → 拟合含旋转仿射 → 写盘）

手动基准点 / Level1 比例 / 一致性检查 / 背面镜像 收进「高级」，作为四孔不可用时的兜底。
两面独立；背面镜像关系必须用实测定位孔验证，不能只把 X 取负。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QGroupBox, QMessageBox,
                               QHeaderView, QPlainTextEdit, QCheckBox,
                               QRadioButton, QFileDialog, QScrollArea, QWidget,
                               QTableWidget, QTableWidgetItem, QComboBox,
                               QDoubleSpinBox)
from PySide6.QtGui import QFont

from vision.hole_detection import detect_mounting_holes, straighten_image
from core.coordinate_transform import (Fiducial, fit_transform, evaluate,
                                       AffineTransform, MIL2MM)
from core.image_registration import (Level1Calibration, fit_side,
                                     consistency_check, CalibrationSet)
from core.mounting_hole_import import (import_mounting_holes, save_mounting_holes,
                                       load_mounting_holes, match_and_fit_four_holes)
from core.paths import config_path, project_dir
from gui.board_view import BoardView


def _snap_to_hole(bgr, u, v, radius=40):
    """在安装孔 / Fiducial 局部窗口内做圆孔轮廓检测与圆心拟合，自动吸附到圆心。"""
    h, w = bgr.shape[:2]
    u, v = int(round(u)), int(round(v))
    x0, x1 = max(0, u - radius), min(w, u + radius + 1)
    y0, y1 = max(0, v - radius), min(h, v + radius + 1)
    if x1 <= x0 or y1 <= y0:
        return float(u), float(v)
    patch = bgr[y0:y1, x0:x1]
    g = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
    best = None
    for thr in (cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU,
                cv2.THRESH_BINARY | cv2.THRESH_OTSU):
        t, bw = cv2.threshold(g, 0, 255, thr)
        bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            area = cv2.contourArea(c)
            if area < 9:
                continue
            peri = cv2.arcLength(c, True)
            if peri <= 0:
                continue
            circ = 4.0 * np.pi * area / (peri * peri)
            if circ < 0.5:
                continue
            try:
                (cx, cy), _, _ = cv2.fitEllipse(c)
            except cv2.error:
                continue
            cu, cv_ = float(cx + x0), float(cy + y0)
            d = math.hypot(cu - u, cv_ - v)
            if d > radius:
                continue
            score = circ - 0.05 * d / radius
            if best is None or score > best[0]:
                best = (score, cu, cv_)
    if best is None:
        return float(u), float(v)
    return best[1], best[2]


class FiducialPicker(QDialog):
    """在整板图上点选一个基准点，返回图片像素坐标。"""

    def __init__(self, bgr, name, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"在整板图上拾取基准点：{name}（单击后自动关闭）")
        self.resize(1100, 720)
        self.bgr = None if bgr is None else bgr.copy()
        self.picked = None
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("请放大到定位孔 / Fiducial / 板框角点中心后单击；"
                            "点击后会自动吸附到最近的圆孔圆心。"
                            "滚轮缩放、按住拖动、双击适应窗口。"))
        self.view = BoardView()
        self.view.set_image(bgr)
        self.view.set_components([])
        self.view.set_show_labels(False)
        self.view.set_pick_mode(True)
        lay.addWidget(self.view, 1)
        self.lbl = QLabel("尚未拾取")
        lay.addWidget(self.lbl)
        self.view.fiducialPicked.connect(self._on_pick)

    def _on_pick(self, u, v):
        if self.bgr is not None:
            u, v = _snap_to_hole(self.bgr, u, v)
        self.picked = (round(float(u), 2), round(float(v), 2))
        self.lbl.setText(f"已拾取（圆孔吸附）：u={self.picked[0]}, v={self.picked[1]}")
        self.accept()


class CalibrationDialog(QDialog):
    imageReplaced = Signal(object)   # 预留：整图被外部替换时回传新图像给主窗口（标定链不再摆正）

    def __init__(self, model, cal_set: CalibrationSet, golden_bgr=None,
                 image_wh=(3680, 2280), parent=None):
        super().__init__(parent)
        self.setWindowTitle("坐标标定 · 四安装孔一键标定")
        self.resize(900, 760)
        self.model = model
        self.cal = cal_set
        self.golden = golden_bgr
        self.image_wh = tuple(image_wh)
        self.pending_eval = None
        self.pending_t = None
        self._last_hole_res = None
        self._cad_holes = []          # 导入的安装孔 CAD 坐标
        cfg = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
        self.cfg = cfg["calibration"]
        self._side = "top"

        # 主滚动容器
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root = QWidget()
        lay = QVBoxLayout(root)
        scroll.setWidget(root)
        outer = QVBoxLayout(self)
        outer.addWidget(scroll, 1)

        head = QLabel(f"PCBA 型号：{model}   图片：{image_wh[0]}×{image_wh[1]} px   "
                      f"CAD 单位：{cal_set.cad_units}")
        head.setStyleSheet("font-weight:bold;color:#7dd3fc;")
        lay.addWidget(head)

        lay.addWidget(self._build_four_hole_section())
        lay.addWidget(self._build_advanced())
        lay.addStretch(1)

        # 底部按钮
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_save = QPushButton("保存标定参数")
        b_save.setStyleSheet("font-weight:bold;background:#1d4ed8;color:white;padding:6px 14px;")
        b_save.clicked.connect(self._save)
        b_close = QPushButton("关闭")
        b_close.clicked.connect(self.reject)
        btns.addWidget(b_save)
        btns.addWidget(b_close)
        outer.addLayout(btns)

        # 载入已有安装孔 CAD 坐标（若此前导入过）
        self._cad_holes = load_mounting_holes(self.model)
        self._load_current()

    # ============ 四安装孔主线 ============
    def _build_four_hole_section(self):
        g = QGroupBox("四安装孔一键标定（推荐 · 零手敲）")
        g.setStyleSheet("QGroupBox{font-weight:bold;font-size:13px;}")
        v = QVBoxLayout(g)
        tip = QLabel("整板歪斜 / ROI 对不上时，用四角安装孔做 XY 校准："
                     "自动检测像素坐标 → 导入机械层/坐标表得到 CAD 坐标 → 一键拟合含旋转的仿射。"
                     "仿射会直接校正倾斜，无需旋转原始标准图。")
        tip.setWordWrap(True)
        v.addWidget(tip)

        row_l = QHBoxLayout()
        row_l.addWidget(QLabel("光源模式"))
        self.cb_hole_light = QComboBox()
        self.cb_hole_light.addItems(["自动", "背光 Backlight", "表面光 Surface"])
        row_l.addWidget(self.cb_hole_light)
        row_l.addStretch(1)
        v.addLayout(row_l)

        hb = QHBoxLayout()
        for text, fn in (("🔍 自动检测四安装孔", self._auto_detect_holes),
                         ("🖱 鼠标拾取四孔", self._pick_holes),
                         ("📂 导入安装孔 CAD 坐标", self._import_holes),
                         ("↻ 一键标定", self._oneclick_calibrate)):
            b = QPushButton(text)
            if fn is self._oneclick_calibrate:
                b.setStyleSheet("font-weight:bold;background:#16a34a;color:white;padding:6px 12px;")
            b.clicked.connect(fn)
            hb.addWidget(b)
        v.addLayout(hb)

        # 四孔表：孔 | 图片u | 图片v | CAD X | CAD Y | Φ
        self.tbl_h = QTableWidget(4, 6)
        self.tbl_h.setHorizontalHeaderLabels(
            ["孔", "图片 u(px)", "图片 v(px)", "CAD X(mm)", "CAD Y(mm)", "Φ(mm)"])
        self.tbl_h.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl_h.setColumnWidth(0, 40)
        v.addWidget(self.tbl_h)

        self.holes_out = QPlainTextEdit()
        self.holes_out.setReadOnly(True)
        self.holes_out.setMaximumHeight(150)
        v.addWidget(self.holes_out)
        return g

    def _hole_light(self):
        return ("auto", "backlight", "surface")[self.cb_hole_light.currentIndex()]

    def _current_px_per_mm(self):
        l1 = self.cal.side(self._side).level1
        if l1 is not None and l1.valid() and l1.px_per_mm_x > 0:
            return l1.px_per_mm_x
        return 16.69

    def _cad_aspect_ratio(self):
        """CAD 四孔包围盒宽/高，作为矩形组合优选约束。"""
        if len(self._cad_holes) != 4:
            return None
        xs = [float(h["x_mm"]) for h in self._cad_holes]
        ys = [float(h["y_mm"]) for h in self._cad_holes]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        return w / h if h > 0 else None

    def _auto_detect_holes(self):
        if self.golden is None:
            QMessageBox.information(self, "无标准图", "请先加载标准板 BMP")
            return
        px = self._current_px_per_mm()
        res = detect_mounting_holes(self.golden, px, light=self._hole_light(),
                                    corner_frac=0.25,
                                    cad_aspect_ratio=self._cad_aspect_ratio())
        self._last_hole_res = res
        self._fill_holes_report(res)

    def _pick_holes(self):
        if self.golden is None:
            QMessageBox.information(self, "无标准图", "请先加载标准板 BMP")
            return
        pts = {}
        for i in range(4):
            dlg = FiducialPicker(self.golden, f"安装孔{i + 1}（在孔中心附近单击）", self)
            if dlg.exec() != QDialog.Accepted or not dlg.picked:
                QMessageBox.information(self, "已取消", "四孔拾取未完成，已中止")
                return
            pts[f"k{i}"] = dlg.picked
        px = self._current_px_per_mm()
        res = detect_mounting_holes(self.golden, px, light=self._hole_light(),
                                    manual_points=pts)
        self._last_hole_res = res
        self._fill_holes_report(res)

    def _fill_holes_report(self, res):
        px = self._current_px_per_mm()
        self._fill_pixel_table(res)  # 把检测到的 u/v/Φ 写进表
        if res["found"] != 4:
            self.holes_out.setPlainText(
                f"⚠ 仅检出 {res['found']}/4 个安装孔，无法完成四孔标定。\n"
                f"检查四角遮挡/反光；或改用「鼠标拾取四孔」人工指定。")
            return
        names = ["P1(左上)", "P2(右上)", "P3(右下)", "P4(左下)"]
        picked = bool(res.get("rect_picked"))
        lines = [f"四安装孔检测：{res['found']}/4"
                 + ("（矩形拓扑优选）" if picked else "")
                 + f"，组合可信={res['consistency']}"]
        if not res["consistency"]:
            lines.append("  ⚠ 四孔组合未通过一致性检查，可能为电容/过孔误入；"
                         "建议改用「鼠标拾取四孔」。")
        elif picked and res.get("diameter_rel_spread", 0) > 0.08:
            lines.append(f"  注：孔径分割差异 {res['diameter_rel_spread'] * 100:.0f}%"
                         "（背光/表面光亮环），矩形拓扑已确认四孔同源，不影响标定。")
        for i, h in enumerate(res["holes"]):
            d_mm = h["diameter_px"] / px
            lines.append(f"  {names[i]:<8s} u={h['u']:.1f} v={h['v']:.1f} "
                         f"Φ≈{d_mm:.2f}mm 圆度{h['circularity']:.3f}")
        if res["selfcheck"]:
            sc = res["selfcheck"]
            lines.append(f"矩形自检：{'合法' if sc['valid'] else '不合法'} | "
                         f"对边倾角差 {sc['angle_diff_deg']}° | "
                         f"对角线差 {sc['diag_diff_px']}px")
            if sc["valid"]:
                lines.append(f"   平均倾角 {sc['avg_angle_deg']}° → 可「一键标定」")
            else:
                lines.append("   孔偏离矩形关系，请检查是否点错/遮挡，或改用「鼠标拾取四孔」。")
        if not self._cad_holes:
            lines.append("下一步：点「📂 导入安装孔 CAD 坐标」读取四孔设计坐标。")
        self.holes_out.setPlainText("\n".join(lines))

    def _fill_pixel_table(self, res):
        """把检测到的 u/v/Φ 写进四孔表前 3 列（CAD 列保留）。"""
        px = self._current_px_per_mm()
        for r in range(4):
            self.tbl_h.setItem(r, 0, QTableWidgetItem(f"H{r + 1}"))
            if res and r < len(res["holes"]):
                h = res["holes"][r]
                self.tbl_h.setItem(r, 1, QTableWidgetItem(f"{h['u']:.1f}"))
                self.tbl_h.setItem(r, 2, QTableWidgetItem(f"{h['v']:.1f}"))
                self.tbl_h.setItem(r, 5, QTableWidgetItem(f"{h['diameter_px'] / px:.2f}"))
            else:
                for c in (1, 2, 5):
                    if not self.tbl_h.item(r, c):
                        self.tbl_h.setItem(r, c, QTableWidgetItem(""))

    def _import_holes(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择安装孔 CAD 坐标文件", "",
            "支持的文件 (*.csv *.tsv *.txt *.dxf *.gbr *.gm1 *.gko *.gml);;"
            "CSV/TSV/TXT (*.csv *.tsv *.txt);;DXF (*.dxf);;"
            "Gerber 机械层 (*.gbr *.gm1 *.gko *.gml);;所有文件 (*.*)")
        if not path:
            return
        r = import_mounting_holes(path)
        if not r["ok"]:
            QMessageBox.warning(self, "导入失败", r["note"])
            return
        if len(r["holes"]) != 4:
            QMessageBox.information(
                self, "孔数不为 4",
                f"导入到 {len(r['holes'])} 个孔（需恰好 4 个）。\n"
                f"已加载前 4 个；若不正确请在源文件中只保留 4 个安装孔。\n{r['note']}")
        self._cad_holes = r["holes"][:4]
        save_mounting_holes(self.model, self._cad_holes, path)  # 存入工程，下次免导入
        # 写进表 CAD 列
        for i, h in enumerate(self._cad_holes):
            self.tbl_h.setItem(i, 3, QTableWidgetItem(f"{h['x_mm']:.3f}"))
            self.tbl_h.setItem(i, 4, QTableWidgetItem(f"{h['y_mm']:.3f}"))
            if h.get("diameter_mm") and not (self.tbl_h.item(i, 5) and self.tbl_h.item(i, 5).text()):
                self.tbl_h.setItem(i, 5, QTableWidgetItem(f"{h['diameter_mm']:.2f}"))
        self.holes_out.setPlainText(
            f"已导入 {len(self._cad_holes)} 个安装孔 CAD 坐标（{r['format']}），"
            f"已存入工程，下次免导入。\n{r['note']}\n下一步：点「↻ 一键标定」。\n"
            + "\n".join(f"  {h['name']}: X={h['x_mm']:.3f} Y={h['y_mm']:.3f}"
                        f"{(' Φ='+format(h['diameter_mm'],'.2f')+'mm') if h.get('diameter_mm') else ''}"
                        for h in self._cad_holes))

    def _read_table_holes(self):
        """从四孔表读出像素孔与 CAD 孔。返回 (pixel_holes, cad_holes, ok, msg)。"""
        pixel, cad = [], []
        for r in range(4):
            def cell(c):
                it = self.tbl_h.item(r, c)
                return it.text().strip() if it else ""
            try:
                u, v = float(cell(1)), float(cell(2))
                x, y = float(cell(3)), float(cell(4))
            except ValueError:
                return None, None, False, f"第 {r + 1} 行像素 u/v 或 CAD X/Y 不完整"
            pixel.append((u, v))
            cad.append({"name": cell(0) or f"H{r + 1}", "x_mm": x, "y_mm": y,
                        "diameter_mm": float(cell(5)) if cell(5) else None})
        return pixel, cad, True, ""

    def _oneclick_calibrate(self):
        if self.golden is None:
            QMessageBox.information(self, "无标准图", "请先加载标准板 BMP")
            return
        # 确保已检测四孔
        res = self._last_hole_res
        if res is None or res.get("found") != 4:
            self._auto_detect_holes()
            res = self._last_hole_res
        if res is None or res.get("found") != 4:
            QMessageBox.warning(self, "检测不足", "未能检出 4 个安装孔，无法一键标定。\n"
                                "请检查四角遮挡/反光，或改用「鼠标拾取四孔」。")
            return
        pixel_holes = [(h["u"], h["v"]) for h in res["holes"]]

        # CAD 孔：优先用导入的；否则读表
        cad = self._cad_holes if len(self._cad_holes) == 4 else None
        if cad is None:
            _, tbl_cad, ok, msg = self._read_table_holes()
            if not ok:
                QMessageBox.warning(self, "缺少 CAD 坐标",
                                    "尚未导入安装孔 CAD 坐标，且表中 CAD X/Y 不完整。\n"
                                    "请先点「📂 导入安装孔 CAD 坐标」。")
                return
            cad = tbl_cad

        # 镜像方向先验：Altium/Protel 的 PCB 坐标 Y 向上、相机图像 Y 向下。
        # 矩形四孔存在 8 个近零残差的等价解，不锁定方向会选到把整板上下颠倒的错解。
        m = match_and_fit_four_holes(pixel_holes, cad,
                                     self.cfg["max_residual_px_warn"],
                                     self.cfg["max_residual_px_reject"],
                                     mode="affine", expect_mirrored=True)
        if not m["ok"]:
            QMessageBox.warning(self, "拟合失败", m.get("reason", "无法拟合变换"))
            return

        # 不旋转原图：含旋转的仿射本身就能把 CAD 坐标映射到歪斜图上，ROI 会自动对齐。
        # 若预先 warpAffine 摆正，标定就绑定「摆正图坐标系」，而标准图文件仍是原图，
        # 重启后加载原图 + 摆正图标定 → 再次错位。故摆正不进标定链。
        tilt = 0.0
        if res.get("selfcheck") and res["selfcheck"]["valid"]:
            tilt = res["selfcheck"]["avg_angle_deg"]

        # 写入当前面
        cal = self.cal.side(self._side)
        fit_side(cal, m["fiducials"], mode="affine",
                 warn_px=self.cfg["max_residual_px_warn"],
                 reject_px=self.cfg["max_residual_px_reject"], mark_verified=True)
        # Level1 比例总是同步为四孔拟合尺度，避免旧粗估值造成两级比例不一致
        sx, sy = m["transform"].scale_px_per_mm()
        cal.level1 = Level1Calibration(
            method="from_four_holes",
            px_per_mm_x=float(sx), px_per_mm_y=float(sy),
            image_width_px=self.image_wh[0], image_height_px=self.image_wh[1],
            note="由四安装孔拟合得到的尺度（含旋转校正）")
        cal.mirror_x_estimate = bool(self.chk_mirror.isChecked()) if self._side == "bottom" else False
        cal.verified_note = (f"四安装孔自动标定：含旋转 "
                             f"{m['eval']['geometry']['rotation_deg']}° 的镜像仿射，"
                             f"RMS {m['eval']['rms_px']}px")
        self.pending_t = m["transform"]
        self.pending_eval = m["eval"]

        # 展示结果
        ev = m["eval"]
        assign = "\n".join(f"  {a['slot']} ← {a['cad_name']}  "
                           f"(图{u[0]:.1f},{u[1]:.1f}) ↔ CAD({c[0]},{c[1]})"
                           for a, u, c in
                           [(x, x["pixel"], x["cad"]) for x in m["assignment"]])
        msg = (f"✅ 标定完成（四安装孔）\n"
               f"状态 {ev['status']} | RMS {ev['rms_px']} px | 最大残差 {ev['max_px']} px\n"
               f"尺度 Sx={ev['geometry']['scale_px_per_mm_x']} Sy={ev['geometry']['scale_px_per_mm_y']} px/mm\n"
               f"旋转 {ev['geometry']['rotation_deg']}° | 镜像 {ev['geometry']['mirrored']}\n"
               f"整板倾角 {tilt}° 已由仿射吸收（无需旋转原图）\n对应关系：\n{assign}\n\n"
               f"已写入内存，请点【保存标定参数】落盘。")
        self.holes_out.setPlainText(msg)
        QMessageBox.information(self, "已标定",
            f"四安装孔标定完成：RMS {ev['rms_px']} px，{ev['status']}。"
            "点【保存标定参数】生效。")

    # ============ 高级（手动兜底 / Level1 / 一致性） ============
    def _build_advanced(self):
        g = QGroupBox("高级（四孔不可用时的手动兜底 / 比例 / 一致性）")
        g.setCheckable(True)
        g.setChecked(False)
        g.toggled.connect(lambda v: g.setFixedHeight(g.sizeHint().height()) if v
                          else g.setFixedHeight(g.titleSizeHint().height() + 8))
        v = QVBoxLayout(g)

        # Level1
        g1 = QGroupBox("Level 1：像素/毫米比例")
        gl = QVBoxLayout(g1)
        row = QHBoxLayout()
        self.ed_w = QDoubleSpinBox(); self.ed_w.setRange(0.1, 2000); self.ed_w.setDecimals(3)
        self.ed_h = QDoubleSpinBox(); self.ed_h.setRange(0.1, 2000); self.ed_h.setDecimals(3)
        for lb, ed in (("视场宽度(mm)", self.ed_w), ("视场高度(mm)", self.ed_h)):
            row.addWidget(QLabel(lb)); row.addWidget(ed)
        b = QPushButton("计算 Sx/Sy"); b.clicked.connect(self._calc_board_size)
        row.addWidget(b); gl.addLayout(row)
        gl.addWidget(QLabel("填「这张 BMP 覆盖视场」实测长宽（非整板外形），或用下方已知距离复核。"))
        self.dist_rows = []
        for i in range(2):
            r = QHBoxLayout()
            r.addWidget(QLabel(f"第{i + 1}段"))
            axis = QComboBox(); axis.addItems(["X 方向", "Y 方向"])
            px = QDoubleSpinBox(); px.setRange(1, 100000); px.setDecimals(1)
            mm = QDoubleSpinBox(); mm.setRange(0.001, 2000); mm.setDecimals(3)
            r.addWidget(axis); r.addWidget(QLabel("像素")); r.addWidget(px)
            r.addWidget(QLabel("实际mm")); r.addWidget(mm)
            gl.addLayout(r)
            self.dist_rows.append((axis, px, mm))
        b2 = QPushButton("按已知距离计算"); b2.clicked.connect(self._calc_known_distance)
        gl.addWidget(b2)
        self.l1_info = QPlainTextEdit(); self.l1_info.setReadOnly(True)
        self.l1_info.setMaximumHeight(90); gl.addWidget(self.l1_info)
        b3 = QPushButton("应用为当前面 Level1"); b3.clicked.connect(self._apply_level1)
        gl.addWidget(b3)
        v.addWidget(g1)

        # 手动基准点表
        g2 = QGroupBox("手动基准点配准（≥3 不共线点）")
        gl2 = QVBoxLayout(g2)
        top = QHBoxLayout()
        top.addWidget(QLabel("标定面"))
        self.cb_side = QComboBox(); self.cb_side.addItems(["top（正面）", "bottom（背面）"])
        self.cb_side.currentIndexChanged.connect(self._change_side)
        top.addWidget(self.cb_side)
        top.addWidget(QLabel("CAD单位"))
        self.cb_units = QComboBox(); self.cb_units.addItems(["mil", "mm"])
        if self.cal.cad_units == "mm":
            self.cb_units.setCurrentIndex(1)
        top.addWidget(self.cb_units)
        top.addWidget(QLabel("模型"))
        self.cb_mode = QComboBox(); self.cb_mode.addItems(["affine（≥3点）", "similarity（≥2点）"])
        top.addWidget(self.cb_mode)
        top.addStretch(1)
        gl2.addLayout(top)

        self.tbl_f = QTableWidget(0, 6)
        self.tbl_f.setHorizontalHeaderLabels(
            ["基准点名称", "CAD X", "CAD Y", "图片 u(px)", "图片 v(px)", "备注"])
        self.tbl_f.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        gl2.addWidget(self.tbl_f, 1)
        hb = QHBoxLayout()
        for text, fn in (("＋ 添加", self._add_fiducial),
                         ("－ 删除选中", self._del_fiducial),
                         ("◎ 拾取 u/v", self._pick_fiducial),
                         ("⚙ 拟合评估", self._fit)):
            b = QPushButton(text); b.clicked.connect(fn); hb.addWidget(b)
        hb.addStretch(1); gl2.addLayout(hb)
        self.eval_out = QPlainTextEdit(); self.eval_out.setReadOnly(True)
        self.eval_out.setMaximumHeight(140); gl2.addWidget(self.eval_out)
        hb2 = QHBoxLayout()
        self.chk_mirror = QCheckBox("背面：对设计 X 做镜像（仅估算，需实测定位孔验证）")
        hb2.addWidget(self.chk_mirror); hb2.addStretch(1); gl2.addLayout(hb2)
        gl2.addWidget(QLabel("⚠ 背面须用独立基准点与标定；Altium BottomLayer 镜像方向须结合"
                             "板厂坐标定义与实测定位孔确认，不能简单把 X 取负。"))
        v.addWidget(g2)

        # 一致性检查
        g3 = QGroupBox("一致性检查与边界")
        gl3 = QVBoxLayout(g3)
        self.chk_out = QPlainTextEdit(); self.chk_out.setReadOnly(True)
        gl3.addWidget(self.chk_out, 1)
        b = QPushButton("刷新一致性检查"); b.clicked.connect(self._refresh_check)
        gl3.addWidget(b)
        v.addWidget(g3)
        return g

    # ---- Level1 ----
    def _calc_board_size(self):
        wmm, hmm = self.ed_w.value(), self.ed_h.value()
        if wmm <= 0 or hmm <= 0:
            QMessageBox.warning(self, "输入不完整", "请填写视场实测宽度和高度（mm）")
            return None
        l1 = Level1Calibration.from_board_size(wmm, hmm, *self.image_wh)
        self._pending_l1 = l1
        self._show_l1(l1)
        return l1

    def _calc_known_distance(self):
        xs, ys = [], []
        for axis, px, mm in self.dist_rows:
            if px.value() <= 0 or mm.value() <= 0:
                continue
            val = px.value() / mm.value()
            (xs if axis.currentIndex() == 0 else ys).append(val)
        if not xs or not ys:
            QMessageBox.warning(self, "输入不完整", "X 与 Y 方向各至少一段有效「像素距离+实际mm」")
            return None
        l1 = Level1Calibration(
            method="known_distance",
            px_per_mm_x=float(np.mean(xs)), px_per_mm_y=float(np.mean(ys)),
            image_width_px=self.image_wh[0], image_height_px=self.image_wh[1],
            measured_segments=[{"axis": "X" if a.currentIndex() == 0 else "Y",
                                "px": p.value(), "mm": m.value()}
                               for a, p, m in self.dist_rows if p.value() > 0 and m.value() > 0],
            note="由两段已知距离分别标定 X/Y 比例")
        self._pending_l1 = l1
        self._show_l1(l1)
        return l1

    def _show_l1(self, l1):
        sx, sy = l1.px_per_mm_x, l1.px_per_mm_y
        self.l1_info.setPlainText(
            f"方法：{l1.method}\nSx={sx:.5f} Sy={sy:.5f} px/mm\n"
            f"1/Sx={1/sx:.6f} mm/px  1/Sy={1/sy:.6f} mm/px\n{l1.note}")

    def _apply_level1(self):
        l1 = getattr(self, "_pending_l1", None)
        if l1 is None:
            QMessageBox.information(self, "请先计算", "请先在上方任一方法点击「计算」")
            return
        self.cal.side(self._side).level1 = l1
        QMessageBox.information(self, "已应用", "Level 1 已应用到当前面。保存后生效。")

    # ---- 手动基准点 ----
    def _change_side(self, idx):
        self._side = "top" if idx == 0 else "bottom"
        self.chk_mirror.setEnabled(self._side == "bottom")
        self._load_current()

    def _add_fiducial(self, vals=None):
        r = self.tbl_f.rowCount()
        self.tbl_f.insertRow(r)
        for c, v in enumerate(vals or ["", "", "", "", "", ""]):
            self.tbl_f.setItem(r, c, QTableWidgetItem(str(v)))

    def _del_fiducial(self):
        r = self.tbl_f.currentRow()
        if r >= 0:
            self.tbl_f.removeRow(r)

    def _pick_fiducial(self):
        if self.golden is None:
            QMessageBox.information(self, "无标准图", "请先加载标准板 BMP")
            return
        r = self.tbl_f.currentRow()
        if r < 0:
            self._add_fiducial(); r = self.tbl_f.rowCount() - 1
        name = self.tbl_f.item(r, 0)
        name = name.text() if name else f"F{r + 1}"
        dlg = FiducialPicker(self.golden, name, self)
        if dlg.exec() == QDialog.Accepted and dlg.picked:
            self.tbl_f.setItem(r, 3, QTableWidgetItem(str(dlg.picked[0])))
            self.tbl_f.setItem(r, 4, QTableWidgetItem(str(dlg.picked[1])))

    def _collect_fiducials(self):
        pts = []
        factor = MIL2MM if self.cb_units.currentIndex() == 0 else 1.0
        for r in range(self.tbl_f.rowCount()):
            def cell(c):
                it = self.tbl_f.item(r, c)
                return it.text().strip() if it else ""
            try:
                x, y = float(cell(1)), float(cell(2))
                u, v = float(cell(3)), float(cell(4))
            except ValueError:
                continue
            pts.append(Fiducial(name=cell(0) or f"F{r + 1}",
                                x_mm=x * factor, y_mm=y * factor,
                                u=u, v=v, note=cell(5)))
        return pts

    def _fit(self):
        pts = self._collect_fiducials()
        mode = "similarity" if self.cb_mode.currentIndex() == 1 else "affine"
        need = 2 if mode == "similarity" else 3
        if len(pts) < need:
            QMessageBox.warning(self, "基准点不足",
                                f"{mode} 至少需要 {need} 个有效且不共线基准点，当前 {len(pts)}。")
            return
        try:
            t = fit_transform(pts, mode=mode)
            ev = evaluate(pts, t, self.cfg["max_residual_px_warn"],
                          self.cfg["max_residual_px_reject"], mode=mode)
        except ValueError as e:
            QMessageBox.warning(self, "拟合失败", str(e))
            return
        self.pending_t, self.pending_eval = t, ev
        self.eval_out.setPlainText(
            f"模型 {mode} | {len(pts)} 点 | {ev['status']} | "
            f"RMS {ev['rms_px']} px | 最大 {ev['max_px']} px\n"
            f"变换 {ev['geometry']}\n\n拟合结果尚未写入工程，请点【保存标定参数】。")

    # ---- 一致性 ----
    def _refresh_check(self):
        cal = self.cal.side(self._side)
        cc = consistency_check(cal, self.cfg["level1_consistency_warn_percent"])
        ev = cal.evaluation or {}
        lines = [
            "【两级标定一致性】", json.dumps(cc, ensure_ascii=False, indent=2), "",
            "【当前面标定状态】",
            f"面：{self._side} | 已验证：{cal.verified} | {cal.verified_note}",
            f"模型：{cal.mode} | 变换：{cal.transform.get('params', [])}",
            f"残差 RMS：{ev.get('rms_px')} px | 最大：{ev.get('max_px')} px",
            "", "【必须先确认的边界】",
            "1. 投影仪示值误差 ≠ BMP 测量精度 ≠ 整机检验不确定度，需分别验证。",
            "2. 低倍率整板图的 mm/px 决定位移分辨力，不能凭设备数显宣称 0.02mm 级。",
            "3. 背光只给轮廓；丝印/极性/焊点缺陷需表面光或 X-Ray。",
            "4. 背面须独立标定并单独提供背面 BMP；无图只登记不检验。",
            "5. 标定后须重新生成 ROI，并用已知位移/漏件样本测检出率与误判率。",
        ]
        self.chk_out.setPlainText("\n".join(lines))

    # ---- 载入当前已保存 ----
    def _load_current(self):
        cal = self.cal.side(self._side)
        l1 = cal.level1
        self.ed_w.setValue(l1.board_width_mm or 0)
        self.ed_h.setValue(l1.board_height_mm or 0)
        if l1.valid():
            self._show_l1(l1)
        self.tbl_f.setRowCount(0)
        for f in cal.fiducials or []:
            factor = (1 / MIL2MM) if self.cb_units.currentIndex() == 0 else 1.0
            self._add_fiducial([f.get("name", ""),
                                f"{f.get('x_mm', 0) * factor:.3f}",
                                f"{f.get('y_mm', 0) * factor:.3f}",
                                f"{f.get('u', 0):.1f}", f"{f.get('v', 0):.1f}",
                                f.get("note", "")])
        if cal.evaluation:
            ev = cal.evaluation
            self.eval_out.setPlainText(
                f"当前已保存：{cal.version} | 验证={cal.verified}\n"
                f"状态 {ev.get('status')} | RMS {ev.get('rms_px')} | "
                f"最大 {ev.get('max_px')} | 点数 {ev.get('points')}\n"
                f"几何：{ev.get('geometry', {})}")
        self.chk_mirror.setChecked(bool(cal.mirror_x_estimate))
        self.chk_mirror.setEnabled(self._side == "bottom")
        # 已导入的 CAD 孔回填四孔表
        if self._cad_holes:
            for i, h in enumerate(self._cad_holes[:4]):
                self.tbl_h.setItem(i, 3, QTableWidgetItem(f"{h['x_mm']:.3f}"))
                self.tbl_h.setItem(i, 4, QTableWidgetItem(f"{h['y_mm']:.3f}"))

    # ---- 保存 ----
    def _save(self):
        side = self._side
        cal = self.cal.side(side)
        cal.mirror_x_estimate = bool(self.chk_mirror.isChecked()) if side == "bottom" else False
        if self.pending_t is not None and self.pending_eval is not None:
            pts = self._collect_fiducials()
            # 若手动表也有点，则用手动点（覆盖四孔）；否则保留四孔 fit_side 已写入
            if len(pts) >= 2:
                fit_side(cal, pts,
                         mode="similarity" if self.cb_mode.currentIndex() == 1 else "affine",
                         warn_px=self.cfg["max_residual_px_warn"],
                         reject_px=self.cfg["max_residual_px_reject"],
                         mark_verified=True)
                cal.verified_note = ("由基准点拟合" if cal.verified else
                                     "拟合残差超限，未通过验证：" + cal.verified_note)
            # 四孔路径：保留 _oneclick_calibrate 写入的四孔标定说明
        l1 = getattr(self, "_pending_l1", None)
        if l1 is not None:
            cal.level1 = l1
        self.cal.updated_at = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        out = project_dir(self.model) / "calibration" / "calibration.json"
        self.cal.save(out)
        try:
            from core.database import InspectionDB
            db = InspectionDB()
            db.save_calibration(self.model, side, cal.to_dict(), note=cal.verified_note)
            db.close()
        except Exception:
            pass
        self._refresh_check()
        QMessageBox.information(self, "已保存", f"标定参数已写入：\n{out}")
        self.accept()
