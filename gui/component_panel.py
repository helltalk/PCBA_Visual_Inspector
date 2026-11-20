"""右侧元件属性面板：位号属性 + 标准/当前局部放大图 + 判定理由 + 人工复核。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal, QPointF
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QTableWidget, QTableWidgetItem, QPushButton,
                               QGroupBox, QSizePolicy, QHeaderView)

from core.inspection_engine import VERDICT_CN, VERDICT_SYMBOL
from vision.image_preprocess import safe_crop
from gui.compare_view import ZoomCompareView


def _context_crop(img, comp, margin=0.55):
    """返回 (完整元件 + 周边上下文切片, ROI 在该切片中的精确位置)。

    细框不再画进像素：放大后由 ZoomCompareView 按当前倍率实时重绘，
    避免插值把 2px 细线糊成一大块颜色。坐标与 safe_crop 的取整保持一致，
    保证主视图红框与右侧细框严格表示同一个 ROI。
    """
    if img is None or not comp.roi or len(comp.roi) != 4:
        return None, ()
    x, y, w, h = comp.roi
    dx, dy = w * margin, h * margin
    rect = [int(round(v)) for v in (x - dx, y - dy, x + w + dx, y + h + dy)]
    patch = safe_crop(img, rect, border_value=0)
    if patch is None:
        return None, ()
    rx, ry = int(round(x)) - rect[0], int(round(y)) - rect[1]
    focus = (rx, ry, int(round(w)), int(round(h)))
    return patch, focus


class ComponentPanel(QWidget):
    reviewRequested = Signal(str, str)        # designator, decision
    zoomRequested = Signal(float, QPointF)    # 右侧滚轮 → 请求全局联动
    resetRequested = Signal()                 # 右侧双击 → 请求复位

    def __init__(self, parent=None):
        super().__init__(parent)
        self.golden = None
        self.current = None
        self.comp = None
        self.result = None
        self._zoom = 1.0                      # 相对「适应窗口」的倍率
        self._rot = 0                         # 顺时针角度，与主视图一致
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)

        self.title = QLabel("【元件属性】 未选择位号")
        self.title.setStyleSheet("font-weight:bold;color:#7dd3fc;font-size:13px;")
        lay.addWidget(self.title)

        self.tbl = QTableWidget(0, 2)
        self.tbl.setHorizontalHeaderLabels(["字段", "值"])
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl.setMinimumHeight(210)
        lay.addWidget(self.tbl)

        cmp = QGroupBox("局部对比（细框 = 判定 ROI，与主视图同倍率 / 同角度）")
        hb = QHBoxLayout(cmp)
        self.lbl_g = ZoomCompareView("标准首件")
        self.lbl_c = ZoomCompareView("当前待检")
        for v in (self.lbl_g, self.lbl_c):
            v.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            v.zoomRequested.connect(self.zoomRequested.emit)
            v.resetRequested.connect(self.resetRequested.emit)
        hb.addWidget(self.lbl_g)
        hb.addWidget(self.lbl_c)
        lay.addWidget(cmp, 1)

        self.verdict = QLabel("系统判定：—")
        self.verdict.setWordWrap(True)
        self.verdict.setStyleSheet("font-weight:bold;font-size:12px;")
        lay.addWidget(self.verdict)

        self.reason = QLabel("判定依据：—")
        self.reason.setWordWrap(True)
        self.reason.setStyleSheet("color:#cbd5e1;font-size:11px;")
        self.reason.setMinimumHeight(52)
        lay.addWidget(self.reason)

        rb = QHBoxLayout()
        for text, dec in (("✓ 判合格", "PASS"), ("✗ 确认异常", "FAIL"),
                          ("? 保留待复核", "REVIEW")):
            b = QPushButton(text)
            b.clicked.connect(lambda _on, d=dec: self._review(d))
            rb.addWidget(b)
        lay.addLayout(rb)

    def set_images(self, golden, current):
        self.golden, self.current = golden, current
        self.refresh()

    def set_component(self, comp, result=None):
        self.comp, self.result = comp, result
        self.refresh()

    def set_view_state(self, zoom, rotation):
        """主视图统一广播倍率/角度；切换位号时保持当前视图状态。"""
        self._zoom, self._rot = float(zoom), int(rotation)
        self.lbl_g.set_view_state(self._zoom, self._rot)
        self.lbl_c.set_view_state(self._zoom, self._rot)

    def view_state(self):
        return self._zoom, self._rot

    def refresh(self):
        c, r = self.comp, self.result
        if c is None:
            self.title.setText("【元件属性】 未选择位号")
            self.tbl.setRowCount(0)
            self.lbl_g.clear_source("标准首件切片")
            self.lbl_c.clear_source("当前待检切片")
            self.verdict.setText("系统判定：—")
            self.reason.setText("判定依据：—")
            return
        self.title.setText(f"【元件属性】 {c.designator}"
                          f"  ·  {c.footprint_pnp or c.footprint_bom}")
        rows = [
            ("位号", c.designator),
            ("型号 / Comment", c.comment_bom or c.comment_pnp),
            ("封装", c.footprint_pnp or c.footprint_bom),
            ("分类", c.family + ("（估算尺寸）" if c.size_estimated else "")),
            ("层 / 面", f"{c.layer} / {c.side}"),
            ("设计坐标 (mil)", f"({c.cad_x:.2f}, {c.cad_y:.2f})"),
            ("物理坐标 (mm)", f"({c.x_mm:.3f}, {c.y_mm:.3f})"),
            ("图片坐标 (px)", f"({c.pixel_x:.1f}, {c.pixel_y:.1f})"),
            ("贴装角度", f"{c.rotation:.0f}°"),
            ("本体参考尺寸", f"{c.body_mm[0]:.2f} × {c.body_mm[1]:.2f} mm"
             if c.body_mm else "—"),
            ("ROI (px, x/y/w/h)", ", ".join(f"{v:.1f}" for v in c.roi) if c.roi else "—"),
            ("位置公差 / 角度公差", f"{c.tol_pos_mm:.2f} mm / {c.tol_ang_deg:.1f}°"),
            ("等效对称角", f"{c.symmetry_deg}°"),
            ("可检性", "可检" if c.inspectable else c.skip_reason or "跳过"),
        ]
        if r is not None:
            rows += [
                ("判定", f"{VERDICT_SYMBOL.get(r.verdict, '')} "
                         f"{VERDICT_CN.get(r.verdict, r.verdict)}"),
                ("缺陷类型", r.defect_type or "—"),
                ("ΔX / ΔY (mm)", f"{r.dx_mm:.3f} / {r.dy_mm:.3f}"),
                ("综合偏移 (mm)", f"{r.dist_mm:.3f}"),
                ("角度偏差 (°)", f"{r.dtheta_deg:.1f}"),
                ("NCC / 置信度", f"{r.ncc:.2f} / {r.confidence:.2f}"),
            ]
        self.tbl.setRowCount(len(rows))
        for i, (k, v) in enumerate(rows):
            self.tbl.setItem(i, 0, QTableWidgetItem(str(k)))
            self.tbl.setItem(i, 1, QTableWidgetItem(str(v)))
            self.tbl.item(i, 0).setForeground(QColor("#7dd3fc"))
        self.tbl.resizeColumnToContents(0)

        gp, gf = _context_crop(self.golden, c)
        cp, cf = _context_crop(self.current, c)
        bad = bool(r is not None and r.verdict in ("FAIL", "REVIEW"))
        # 基准侧固定中性黄框；待检侧按判定着色，避免两张都画红框造成误读
        cur_color = "#ef4444" if bad else "#38bdf8"
        for view, patch, focus, color, text in (
                (self.lbl_g, gp, gf, "#facc15", "标准首件切片"),
                (self.lbl_c, cp, cf, cur_color, "当前待检切片")):
            if patch is None:
                view.clear_source(text)
            else:
                view.set_source(patch, focus=focus, zoom=self._zoom,
                                rotation=self._rot, focus_color=color,
                                placeholder=text)
        if r is not None:
            color = {"FAIL": "#fca5a5", "REVIEW": "#fde68a",
                     "PASS": "#86efac", "SKIP": "#cbd5e1"}.get(r.verdict, "#e2e8f0")
            self.verdict.setText(
                f"系统判定：{VERDICT_SYMBOL.get(r.verdict, '')} "
                f"{VERDICT_CN.get(r.verdict, r.verdict)}"
                f"   {r.defect_type}")
            self.verdict.setStyleSheet(f"font-weight:bold;font-size:12px;color:{color};")
            self.reason.setText("判定依据：" + r.reason)
        else:
            self.verdict.setText("系统判定：尚未运行检验")
            self.verdict.setStyleSheet("font-weight:bold;font-size:12px;color:#94a3b8;")
            self.reason.setText("判定依据：导入待检图并点击【运行检验】后显示。")

    def _review(self, decision):
        if self.comp:
            self.reviewRequested.emit(self.comp.designator, decision)
