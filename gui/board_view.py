"""整板图视图：3680×2280 原图缩放 / 拖动 / 90° 旋转 / 位号叠加 / 点击命中。

符合 POC 0.1 的核心验收：把 440 个正面位号显示在整板图上，
点击任意位号即可在右侧查看该元件的局部放大图与属性。
"""
from __future__ import annotations

import math

import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal, QPointF, QRectF
from PySide6.QtGui import (QColor, QFont, QImage, QPainter, QPen, QPixmap)
from PySide6.QtWidgets import QWidget

VERDICT_COLOR = {
    "FAIL": QColor("#ef4444"),
    "REVIEW": QColor("#facc15"),
    "PASS": QColor("#38bdf8"),
    "SKIP": QColor("#94a3b8"),
}


def rotated_bgr(img, k):
    k %= 4
    if k == 0:
        return img
    if k == 1:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if k == 2:
        return cv2.rotate(img, cv2.ROTATE_180)
    return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)


def to_display(x, y, k, w, h):
    """原始图坐标 → 顺时针旋转 k×90° 后的显示图坐标。"""
    k %= 4
    if k == 0:
        return x, y
    if k == 1:
        return h - 1 - y, x
    if k == 2:
        return w - 1 - x, h - 1 - y
    return y, w - 1 - x


def from_display(dx, dy, k, w, h):
    """显示图坐标 → 原始图坐标（点击命中用）。"""
    k %= 4
    if k == 0:
        return dx, dy
    if k == 1:
        return dy, h - 1 - dx
    if k == 2:
        return w - 1 - dx, h - 1 - dy
    return w - 1 - dy, dx


def _bgr_to_pixmap(img):
    if img is None or img.size == 0:
        return QPixmap()
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    q = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
    return QPixmap.fromImage(q.copy())


class BoardView(QWidget):
    """整板画布。

    zoomChanged 发出的是「绝对像素倍率」（适应窗口时约 0.2），
    右侧局部切片尺寸只有几十像素，不能直接用它；联动控制器应改用
    relative_zoom() 这个相对适应窗口的倍率（1.0 = 刚铺满）。
    """
    componentSelected = Signal(str)
    fiducialPicked = Signal(float, float)
    zoomChanged = Signal(float)
    rotationChanged = Signal(int)
    roiEdited = Signal(str, tuple)        # designator, (x, y, w, h) 原始图坐标
    roiEditFinished = Signal()            # 松开鼠标，主窗口此时持久化

    MIN_SCALE = 0.02
    MAX_SCALE = 20.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(420, 320)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self._src = None                 # 原始 BGR
        self._pix = QPixmap()            # 当前旋转后的 pixmap
        self._k = 0
        self._scale = 1.0
        self._fit_scale = 1.0            # 适应窗口时的绝对倍率，联动基准
        self._offset = QPointF(0, 0)
        self._edit_roi = False           # 允许拖动/缩放选中 ROI 框
        self._edit_mode = ""
        self._edit_start = None
        self._edit_roi0 = ()
        self._components = []
        self._results = {}
        self._selected = ""
        self._fiducials = []             # [(name,u,v)]
        self._pick_mode = False
        self._show_labels = True
        self._show_boxes = True
        self._show_pass = False
        self._drag = None
        self._moved = False
        self._user_adjusted = False
        self._placeholder = "请在【项目管理】中选择 PCBA 型号并加载标准板 BMP"

    # ---------------- 数据 ----------------
    def set_image(self, bgr):
        self._src = None if bgr is None else bgr.copy()
        self._rebuild_pixmap()
        self._user_adjusted = False
        self.fit()

    def _rebuild_pixmap(self):
        self._pix = _bgr_to_pixmap(rotated_bgr(self._src, self._k)) \
            if self._src is not None else QPixmap()
        self.update()

    def set_components(self, comps):
        self._components = list(comps or [])
        self.update()

    def set_results(self, results):
        self._results = dict(results or {})
        self.update()

    def set_selected(self, designator):
        self._selected = str(designator or "")
        self.update()

    def set_fiducials(self, points):
        self._fiducials = list(points or [])
        self.update()

    def set_pick_mode(self, on):
        self._pick_mode = bool(on)
        self.setCursor(Qt.CrossCursor if on else Qt.ArrowCursor)

    def set_show_labels(self, on):
        self._show_labels = bool(on); self.update()

    def set_show_boxes(self, on):
        self._show_boxes = bool(on); self.update()

    def set_show_pass(self, on):
        self._show_pass = bool(on); self.update()

    def set_edit_roi(self, on):
        """开启后，可在选中框内拖动移动 ROI、拖右下角方块改尺寸。"""
        self._edit_roi = bool(on)
        self._edit_mode = ""
        self.setCursor(Qt.SizeAllCursor if on else Qt.ArrowCursor)
        self.update()

    def edit_roi_enabled(self):
        return self._edit_roi

    def clear(self):
        self._src = None; self._pix = QPixmap()
        self._components = []; self._results = {}
        self._selected = ""; self._fiducials = []
        self._k = 0; self._scale = 1.0; self._fit_scale = 1.0
        self._edit_mode = ""
        self.update()

    # ---------------- 视图 ----------------
    def image_wh(self):
        if self._src is None:
            return 0, 0
        h, w = self._src.shape[:2]
        return (w if self._k % 2 == 0 else h, h if self._k % 2 == 0 else w)

    def fit(self):
        if self._pix.isNull():
            self.update(); return
        w, h = self._pix.width(), self._pix.height()
        self._scale = max(self.MIN_SCALE,
                          min(self.MAX_SCALE, min(self.width() / max(1, w),
                                                  self.height() / max(1, h))))
        self._offset = QPointF((self.width() - w * self._scale) / 2,
                               (self.height() - h * self._scale) / 2)
        self._fit_scale = self._scale
        self._user_adjusted = False
        self.zoomChanged.emit(self._scale)
        self.update()

    def relative_zoom(self):
        """相对适应窗口的倍率，供右侧局部对比图共用。"""
        return self._scale / max(1e-9, self._fit_scale)

    def set_relative_zoom(self, rel):
        """右侧联动反向设置主视图倍率（保持视窗中心不动）。"""
        if self._pix.isNull():
            return
        new = max(self.MIN_SCALE, min(self.MAX_SCALE, self._fit_scale * float(rel)))
        if abs(new - self._scale) < 1e-9:
            return
        anchor = QPointF(self.width() / 2, self.height() / 2)
        old = self._scale
        self._offset = anchor - (anchor - self._offset) * (new / old)
        self._scale = new
        self._user_adjusted = True
        self.zoomChanged.emit(new)
        self.update()

    def zoom_by(self, factor, anchor=None):
        if self._pix.isNull():
            return
        old = self._scale
        new = max(self.MIN_SCALE, min(self.MAX_SCALE, old * factor))
        if abs(new - old) < 1e-9:
            return
        a = anchor or QPointF(self.width() / 2, self.height() / 2)
        self._offset = a - (a - self._offset) * (new / old)
        self._scale = new
        self._user_adjusted = True
        self.zoomChanged.emit(new)
        self.update()

    def zoom_in(self):
        self.zoom_by(1.25)

    def zoom_out(self):
        self.zoom_by(1 / 1.25)

    def rotate(self, step=1):
        if self._src is None:
            return
        self._k = (self._k + int(step)) % 4
        self._rebuild_pixmap()
        self.rotationChanged.emit(self._k * 90)
        if not self._user_adjusted:
            self.fit()
        self.update()

    def reset_view(self):
        self._k = 0
        self._rebuild_pixmap()
        self.rotationChanged.emit(0)
        self.fit()

    def focus_on(self, designator):
        c = next((x for x in self._components if x.designator == designator), None)
        if not c or self._src is None:
            return
        w, h = self._src.shape[:2]
        dx, dy = to_display(c.pixel_x, c.pixel_y, self._k, w, h)
        cx = dx * self._scale + self._offset.x()
        cy = dy * self._scale + self._offset.y()
        self._offset += QPointF(self.width() / 2 - cx, self.height() / 2 - cy)
        self._user_adjusted = True
        self.set_selected(designator)
        self.update()

    def screen_to_image(self, pos):
        """屏幕坐标 → 原始图坐标。"""
        if self._src is None:
            return None
        dx = (pos.x() - self._offset.x()) / self._scale
        dy = (pos.y() - self._offset.y()) / self._scale
        w, h = self._src.shape[:2]
        return from_display(dx, dy, self._k, w, h)

    # ---------------- 绘制 ----------------
    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#111827"))
        if self._pix.isNull():
            p.setPen(QColor("#94a3b8"))
            p.setFont(QFont("Microsoft YaHei", 10))
            p.drawText(self.rect(), Qt.AlignCenter, self._placeholder)
            p.end(); return
        p.save()
        # 裁剪必须在设置缩放矩阵之前用设备坐标完成；QPainter 本身也会裁到窗口边界，
        # 这里显式设置只是避免超大图在极端倍率下的无效绘制。
        p.setClipRect(self.rect())
        p.translate(self._offset)
        p.scale(self._scale, self._scale)
        p.drawPixmap(0, 0, self._pix)

        w, h = self._src.shape[:2]
        # 同样按 1/scale 抵消，保证放大时判定框始终是 1.2px 细线
        line_w = 1.2 / max(self._scale, 1e-4)
        f = QFont("Microsoft YaHei", 9)
        f.setPointSizeF(max(6.0, 8.0 / max(self._scale, 0.15)))
        p.setFont(f)

        for c in self._components:
            if not c.roi or len(c.roi) != 4:
                continue
            x, y, rw, rh = c.roi
            verdict = (self._results.get(c.designator).verdict
                       if c.designator in self._results else "")
            if verdict == "PASS" and not self._show_pass:
                # 未检验/合格的项只画一个小十字，不铺满整板
                self._draw_cross(p, c.pixel_x, c.pixel_y, w, h,
                                 QColor("#38bdf8"), line_w)
                if self._show_labels and self._scale >= 1.2:
                    self._draw_label(p, c, w, h, QColor("#7dd3fc"))
                continue
            color = VERDICT_COLOR.get(verdict, QColor("#38bdf8"))
            if self._show_boxes:
                dx1, dy1 = to_display(x, y, self._k, w, h)
                dx2, dy2 = to_display(x + rw, y + rh, self._k, w, h)
                rx, ry = min(dx1, dx2), min(dy1, dy2)
                rwidth, rheight = abs(dx2 - dx1), abs(dy2 - dy1)
                pen = QPen(QColor("#ef4444") if verdict == "FAIL" else color,
                           line_w * (2 if verdict == "FAIL" else 1))
                p.setPen(pen)
                p.drawRect(QRectF(rx, ry, rwidth, rheight))
            if verdict == "SKIP":
                continue
            self._draw_cross(p, c.pixel_x, c.pixel_y, w, h, color, line_w)
            if self._show_labels and (self._scale >= 0.55 or verdict in ("FAIL", "REVIEW")):
                self._draw_label(p, c, w, h, color)

        # 选中项：加粗黄框 + 十字线
        sel = next((c for c in self._components if c.designator == self._selected), None)
        if sel and sel.roi and len(sel.roi) == 4:
            x, y, rw, rh = sel.roi
            dx1, dy1 = to_display(x, y, self._k, w, h)
            dx2, dy2 = to_display(x + rw, y + rh, self._k, w, h)
            srx, sry = min(dx1, dx2), min(dy1, dy2)
            srw, srh = abs(dx2 - dx1), abs(dy2 - dy1)
            p.setPen(QPen(QColor("#fbbf24"), line_w * 3))
            p.drawRect(QRectF(srx, sry, srw, srh))
            if self._edit_roi and self._k == 0:
                # 右下角缩放手柄：明确提示「框可以拉到与丝印框一样大」
                hs = 6 / self._scale
                p.fillRect(QRectF(srx + srw - hs, sry + srh - hs,
                                  2 * hs, 2 * hs), QColor("#fbbf24"))
            cx, cy = to_display(sel.pixel_x, sel.pixel_y, self._k, w, h)
            p.setPen(QPen(QColor("#fbbf24"), line_w))
            p.drawLine(QPointF(cx - 30 / self._scale, cy),
                       QPointF(cx + 30 / self._scale, cy))
            p.drawLine(QPointF(cx, cy - 30 / self._scale),
                       QPointF(cx, cy + 30 / self._scale))

        # 基准点
        for name, u, v in self._fiducials:
            dx, dy = to_display(u, v, self._k, w, h)
            r = 7 / self._scale
            p.setPen(QPen(QColor("#f472b6"), line_w * 2))
            p.drawEllipse(QPointF(dx, dy), r, r)
            p.setPen(QColor("#fbcfe8"))
            p.drawText(QPointF(dx + r + 3, dy - r), str(name))
        p.restore()

        # 状态条
        p.setPen(QColor("#cbd5e1"))
        p.setFont(QFont("Microsoft YaHei", 9))
        edit_hint = ("  ·  ROI 编辑中：框内拖动移动 / 拖右下角方块改尺寸"
                     if self._edit_roi else "")
        p.drawText(10, self.height() - 10,
                   f"缩放 {int(self.relative_zoom() * 100)}%（联动）  ·  "
                   f"旋转 {self._k * 90}°  ·  "
                   f"显示 {len(self._components)} 个位号" + edit_hint +
                   "  ·  滚轮缩放 / 按住拖动 / 点击位号看局部 / 双击适应窗口")
        p.end()

    def _draw_cross(self, p, x, y, w, h, color, lw):
        dx, dy = to_display(x, y, self._k, w, h)
        r = 3 / max(self._scale, 0.1)
        p.setPen(QPen(color, lw))
        p.drawLine(QPointF(dx - r, dy), QPointF(dx + r, dy))
        p.drawLine(QPointF(dx, dy - r), QPointF(dx, dy + r))

    def _draw_label(self, p, c, w, h, color):
        dx, dy = to_display(c.pixel_x, c.pixel_y, self._k, w, h)
        p.setPen(color)
        fs = max(7.0, 9.0 / max(self._scale, 0.25))
        p.drawText(QPointF(dx + 5 / max(self._scale, 0.1), dy - 4 / max(self._scale, 0.1)),
                   c.designator)

    # ---------------- ROI 框编辑 ----------------
    def _selected_screen_rect(self):
        sel = next((c for c in self._components
                    if c.designator == self._selected), None)
        if sel is None or self._src is None or not sel.roi or len(sel.roi) != 4:
            return None
        h, w = self._src.shape[:2]
        x, y, rw, rh = sel.roi
        d1 = to_display(x, y, self._k, w, h)
        d2 = to_display(x + rw, y + rh, self._k, w, h)
        return QRectF(min(d1[0], d2[0]) * self._scale + self._offset.x(),
                      min(d1[1], d2[1]) * self._scale + self._offset.y(),
                      abs(d2[0] - d1[0]) * self._scale,
                      abs(d2[1] - d1[1]) * self._scale)

    def _emit_roi_edit(self, new_roi):
        self.roiEdited.emit(self._selected, tuple(round(float(v), 2)
                                                  for v in new_roi))
        self.update()

    # ---------------- 交互 ----------------
    def wheelEvent(self, ev):
        if self._pix.isNull():
            return
        delta = ev.angleDelta().y()
        if delta == 0:
            return
        self.zoom_by(1.15 if delta > 0 else 1 / 1.15, QPointF(ev.position()))
        ev.accept()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            if self._edit_roi and self._selected and not self._pick_mode:
                sr = self._selected_screen_rect()
                if sr and sr.contains(QPointF(ev.position())):
                    hp = QPointF(sr.right(), sr.bottom())
                    pos = QPointF(ev.position())
                    near_handle = math.hypot(pos.x() - hp.x(),
                                             pos.y() - hp.y()) <= 14
                    # 旋转状态下宽高语义会互换，只允许移动，避免出现反向缩放
                    self._edit_mode = "resize" if (near_handle and self._k == 0) \
                        else "move"
                    self._edit_start = self.screen_to_image(pos)
                    sel = next((c for c in self._components
                                if c.designator == self._selected), None)
                    self._edit_roi0 = tuple(sel.roi) if sel else ()
                    self._moved = False
                    ev.accept()
                    return
            self._drag = QPointF(ev.position())
            self._moved = False
        ev.accept()

    def mouseMoveEvent(self, ev):
        if self._edit_mode and self._edit_start is not None:
            if not (ev.buttons() & Qt.LeftButton):
                ev.accept()
                return
            pt = self.screen_to_image(QPointF(ev.position()))
            if pt is None or not self._edit_roi0:
                ev.accept()
                return
            dx = pt[0] - self._edit_start[0]
            dy = pt[1] - self._edit_start[1]
            if abs(dx) + abs(dy) < 0.5:
                ev.accept()
                return
            self._moved = True
            x, y, w, h = self._edit_roi0
            if self._edit_mode == "move":
                new = (x + dx, y + dy, w, h)
            else:
                new = (x, y, max(8.0, w + dx), max(8.0, h + dy))
            self._emit_roi_edit(new)
            ev.accept()
            return
        if self._drag is not None and (ev.buttons() & Qt.LeftButton):
            d = QPointF(ev.position()) - self._drag
            if abs(d.x()) + abs(d.y()) > 2:
                self._moved = True
                self._offset += d
                self._user_adjusted = True
                self.update()
            self._drag = QPointF(ev.position())
        ev.accept()

    def mouseReleaseEvent(self, ev):
        if self._edit_mode:
            self._edit_mode = ""
            self._edit_start = None
            self._edit_roi0 = ()
            if self._moved:
                self.roiEditFinished.emit()
            self._drag = None
            ev.accept()
            return
        if ev.button() == Qt.LeftButton and not self._moved:
            pt = self.screen_to_image(QPointF(ev.position()))
            if pt is not None:
                if self._pick_mode:
                    self.fiducialPicked.emit(float(pt[0]), float(pt[1]))
                else:
                    hit = self._hit_test(pt[0], pt[1])
                    if hit:
                        self.set_selected(hit)
                        self.componentSelected.emit(hit)
        self._drag = None
        ev.accept()

    def mouseDoubleClickEvent(self, ev):
        if not self._edit_roi:
            self.fit()
        ev.accept()

    def _hit_test(self, x, y):
        best, best_d = None, 1e18
        for c in self._components:
            if c.roi and len(c.roi) == 4:
                rx, ry, rw, rh = c.roi
                if rx - 6 <= x <= rx + rw + 6 and ry - 6 <= y <= ry + rh + 6:
                    d = math.hypot(x - (rx + rw / 2), y - (ry + rh / 2))
                    if d < best_d:
                        best, best_d = c.designator, d
        if best:
            return best
        # 没落在框内则找最近中心（容差 25 原始图像像素）
        for c in self._components:
            d = math.hypot(x - c.pixel_x, y - c.pixel_y)
            if d < best_d and d <= 25:
                best, best_d = c.designator, d
        return best

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if not self._user_adjusted:
            self.fit()
