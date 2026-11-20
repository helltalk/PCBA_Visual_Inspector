"""ROI 对齐对话框：整体平移与尺寸系数，实时预览不落盘。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
                               QLabel, QDoubleSpinBox, QDialogButtonBox,
                               QPushButton, QGroupBox)


class RoiAlignDialog(QDialog):
    """调整全部 ROI 的整体平移与尺寸系数，让框贴合板上丝印轮廓。"""

    changed = Signal(float, float, float)   # dx, dy, factor
    resetRequested = Signal()

    def __init__(self, dx=0.0, dy=0.0, factor=1.0, parent=None):
        super().__init__(parent)
        self.setWindowTitle("ROI 对齐 — 整体平移 / 尺寸调整")
        self.resize(420, 300)
        lay = QVBoxLayout(self)

        tip = QLabel(
            "用整板图放大后观察：把所有检测框整体平移到元件上，再调尺寸系数，\n"
            "使框与元件外围的白色丝印框大致一样大。\n"
            "调整实时预览，点【确定】才保存；点【取消】恢复原状。\n\n"
            "注意：这只是显示层对齐，不改 CAD 坐标与标定矩阵，\n"
            "不能替代 ≥3 个不共线基准点的正式坐标标定。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#cbd5e1;font-size:11px;")
        lay.addWidget(tip)

        g = QGroupBox("对齐参数")
        form = QFormLayout(g)
        self.sp_x = self._spin(-300, 300, 1.0, dx)
        self.sp_y = self._spin(-300, 300, 1.0, dy)
        self.sp_f = self._spin(0.40, 2.50, 0.05, factor, 2)
        form.addRow("整体平移 X (px)", self.sp_x)
        form.addRow("整体平移 Y (px)", self.sp_y)
        form.addRow("ROI 尺寸系数", self.sp_f)
        lay.addWidget(g)

        hb = QHBoxLayout()
        btn_reset = QPushButton("归零")
        btn_reset.clicked.connect(self._on_reset)
        hb.addWidget(btn_reset)
        hb.addStretch(1)
        lay.addLayout(hb)

        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText("确定（保存）")
        self.bb.button(QDialogButtonBox.Cancel).setText("取消（恢复）")
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        lay.addWidget(self.bb)

        for s in (self.sp_x, self.sp_y, self.sp_f):
            s.valueChanged.connect(self._emit_changed)

    @staticmethod
    def _spin(lo, hi, step, val, decimals=1):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setSingleStep(step)
        s.setDecimals(decimals)
        s.setValue(float(val))
        return s

    def _on_reset(self):
        for s in (self.sp_x, self.sp_y):
            s.setValue(0.0)
        self.sp_f.setValue(1.0)
        self.resetRequested.emit()

    def _emit_changed(self, _v=None):
        self.changed.emit(self.sp_x.value(), self.sp_y.value(),
                          self.sp_f.value())

    def values(self):
        return self.sp_x.value(), self.sp_y.value(), self.sp_f.value()
