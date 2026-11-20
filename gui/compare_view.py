"""右侧局部对比视图：与主视图共用放大倍率与旋转角度。

设计要点
--------
* 只保存「原始上下文切片 + 判定 ROI 坐标」，缩放/旋转都在 paintEvent 里实时绘制，
  绝不把结果烧进位图；放大到 20× 时 ROI 细框仍是清晰细线，不会糊成色块。
* ``zoom`` 是相对「适应窗口」的倍率（1.0 = 整张切片刚好铺满视图），
  这样主视图 3680×2280 的绝对缩放（约 0.2）与几十像素的局部切片可以共用同一倍率。
* ``rotation`` 用顺时针 90° 的次数 k 表示，与 BoardView 的 k 完全一致，
  框坐标通过 board_view.to_display 变换，旋转后点击命中仍然正确。
* 视图只发信号，不自己决定全局倍率；由 MainWindow 的联动控制器统一广播，
  避免三视图互相触发造成信号回环。
"""
from __future__ import annotations

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from gui.board_view import rotated_bgr, to_display

MIN_ZOOM = 0.25
MAX_ZOOM = 20.0


def clamp_zoom(z):
    return max(MIN_ZOOM, min(MAX_ZOOM, float(z)))


def _bgr_to_pixmap(bgr):
    if bgr is None or bgr.size == 0:
        return QPixmap()
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    q = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
    return QPixmap.fromImage(q.copy())


class ZoomCompareView(QWidget):
    """一张可缩放 / 可旋转 / 可拖动的局部对比图。"""

    zoomRequested = Signal(float, QPointF)   # factor, anchor（视图内坐标）
    resetRequested = Signal()

    def __init__(self, title="", parent=None):
        super().__init__(parent)
        self.setMinimumSize(180, 140)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self._title = title
        self._src = None             # 原始（未旋转）BGR 切片
        self._pix = QPixmap()        # 旋转后的 pixmap
        self._focus = QRectF()       # ROI 细框，原始切片坐标
        self._focus_color = QColor("#facc15")
        self._zoom = 1.0
        self._k = 0
        self._last_k = 0
        self._center = QPointF()     # 视窗中心，旋转后图像坐标
        self._drag = None
        self._moved = False
        self._placeholder = title or "暂无切片"

    # ---------------- 数据 ----------------
    def set_source(self, bgr, focus=(), zoom=1.0, rotation=0,
                   focus_color=None, placeholder=None):
        """换到某个位号的上下文切片，保持当前联动倍率/角度。"""
        self._src = None if bgr is None else bgr.copy()
        if placeholder:
            self._placeholder = placeholder
        if self._src is None:
            self._pix = QPixmap()
            self._focus = QRectF()
            self._placeholder = placeholder or self._title or "暂无切片"
            self.update()
            return
        h, w = self._src.shape[:2]
        if focus and len(focus) == 4:
            x, y, fw, fh = (float(v) for v in focus)
            x = max(0.0, min(w - 1.0, x))
            y = max(0.0, min(h - 1.0, y))
            self._focus = QRectF(x, y, max(1.0, min(fw, w - x)),
                                 max(1.0, min(fh, h - y)))
        else:
            self._focus = QRectF()
        self._focus_color = QColor(focus_color) if focus_color else QColor("#facc15")
        self._zoom = clamp_zoom(zoom)
        self._k = (int(rotation) // 90) % 4
        self._last_k = self._k
        self._rebuild()
        # 视窗中心落在判定 ROI 上，没有 ROI 时落在切片中心
        self._center = self._focus_display().center() \
            if not self._focus.isNull() else QPointF(self._pix.width() / 2.0,
                                                     self._pix.height() / 2.0)
        self.update()

    def clear_source(self, placeholder=None):
        self._src = None
        self._pix = QPixmap()
        self._focus = QRectF()
        self._placeholder = placeholder or self._title or "暂无切片"
        self.update()

    def has_source(self):
        return not self._pix.isNull()

    def _rebuild(self):
        self._pix = _bgr_to_pixmap(rotated_bgr(self._src, self._k))

    def _focus_display(self):
        if self._src is None or self._focus.isNull():
            return QRectF()
        h, w = self._src.shape[:2]
        x, y, fw, fh = (self._focus.x(), self._focus.y(),
                        self._focus.width(), self._focus.height())
        d1 = to_display(x, y, self._k, w, h)
        d2 = to_display(x + fw, y + fh, self._k, w, h)
        return QRectF(min(d1[0], d2[0]), min(d1[1], d2[1]),
                      abs(d2[0] - d1[0]), abs(d2[1] - d1[1]))

    # ---------------- 联动接口 ----------------
    def set_view_state(self, zoom, rotation):
        """由 MainWindow 统一下发倍率/角度；不反向发信号。"""
        z = clamp_zoom(zoom)
        k = (int(rotation) // 90) % 4
        zoom_changed = abs(z - self._zoom) > 1e-9
        rot_changed = k != self._k
        if not zoom_changed and not rot_changed:
            return
        self._zoom = z
        self._k = k
        if rot_changed and self._src is not None:
            # 旋转后宽高互换，视窗回到判定 ROI 中心，保证元件始终在画面里
            self._rebuild()
            self._center = self._focus_display().center() \
                if not self._focus.isNull() else \
                QPointF(self._pix.width() / 2.0, self._pix.height() / 2.0)
        self._last_k = k
        self.update()

    def zoom(self):
        return self._zoom

    def rotation(self):
        return self._k * 90

    def base_scale(self):
        if self._pix.isNull():
            return 1.0
        return min(self.width() / max(1, self._pix.width()),
                   self.height() / max(1, self._pix.height()))

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0f172a"))
        if self._pix.isNull():
            p.setPen(QColor("#64748b"))
            p.setFont(QFont("Microsoft YaHei", 9))
            p.drawText(self.rect(), Qt.AlignCenter, self._placeholder)
            p.end()
            return
        s = self.base_scale() * self._zoom
        p.save()
        # 裁剪必须在缩放矩阵之前，用设备坐标设置
        p.setClipRect(self.rect())
        p.translate(self.width() / 2.0, self.height() / 2.0)
        p.scale(s, s)
        p.translate(-self._center)
        p.drawPixmap(0, 0, self._pix)
        fr = self._focus_display()
        if not fr.isNull():
            # 画笔处于已缩放坐标系：线宽必须按 1/s 抵消，屏幕宽度才恒为 ~1.6px。
            # 若加 max(0.6, …) 下限，放大 3× 后线宽会变成 0.6×s ≈ 粗条。
            p.setPen(QPen(self._focus_color, max(1e-4, 1.6 / s)))
            p.drawRect(fr)
        p.restore()

        p.setPen(QColor("#cbd5e1"))
        p.setFont(QFont("Microsoft YaHei", 8))
        p.drawText(8, self.height() - 8,
                   f"{self._title}  ·  {int(round(self._zoom * 100))}%  ·  "
                   f"旋转 {self._k * 90}°  ·  滚轮缩放 / 拖动 / 双击复位")
        p.end()

    # ---------------- 交互 ----------------
    def wheelEvent(self, ev):
        d = ev.angleDelta().y()
        if d:
            self.zoomRequested.emit(1.15 if d > 0 else 1 / 1.15,
                                    QPointF(ev.position()))
        ev.accept()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._drag = QPointF(ev.position())
            self._moved = False
        ev.accept()

    def mouseMoveEvent(self, ev):
        if self._drag is not None and (ev.buttons() & Qt.LeftButton) \
                and not self._pix.isNull():
            d = QPointF(ev.position()) - self._drag
            if abs(d.x()) + abs(d.y()) > 1:
                self._moved = True
                s = self.base_scale() * self._zoom
                self._center -= QPointF(d.x() / s, d.y() / s)
                self.update()
            self._drag = QPointF(ev.position())
        ev.accept()

    def mouseReleaseEvent(self, ev):
        self._drag = None
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        if not self._moved:
            self.resetRequested.emit()
        ev.accept()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self.update()
