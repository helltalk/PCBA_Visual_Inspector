"""下方结果区：统计条 + 缺陷/全量结果表 + 检验日志 + 历史记录。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QTableWidget, QTableWidgetItem, QPushButton,
                               QButtonGroup, QTabWidget, QPlainTextEdit,
                               QHeaderView, QAbstractItemView)

from core.inspection_engine import VERDICT_CN, VERDICT_SYMBOL
from core.inspection_scope import checks_text

_COLS = ["位号", "判定", "缺陷类型", "极性属性", "检验项目",
         "ΔX(mm)", "ΔY(mm)", "偏移(mm)", "Δθ(°)", "NCC", "置信度",
         "封装", "判定依据"]


class ResultPanel(QWidget):
    itemSelected = Signal(str)
    itemActivated = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)

        self.stats = QLabel("尚未运行检验")
        self.stats.setStyleSheet("font-weight:bold;color:#7dd3fc;font-size:12px;")
        lay.addWidget(self.stats)

        bar = QHBoxLayout()
        self.filters = QButtonGroup(self)
        for i, (text, key) in enumerate((("全部", "ALL"), ("仅异常 ✗", "FAIL"),
                                         ("待复核 ?", "REVIEW"), ("跳过 —", "SKIP"))):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setProperty("filter_key", key)
            self.filters.addButton(b, i)
            bar.addWidget(b)
        bar.addStretch(1)
        self.lbl_note = QLabel("")
        self.lbl_note.setStyleSheet("color:#94a3b8;font-size:11px;")
        bar.addWidget(self.lbl_note)
        lay.addLayout(bar)

        self.tabs = QTabWidget()
        self.tbl = QTableWidget(0, len(_COLS))
        self.tbl.setHorizontalHeaderLabels(_COLS)
        self.tbl.horizontalHeader().setSectionResizeMode(len(_COLS) - 1,
                                                         QHeaderView.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.itemClicked.connect(self._on_click)
        self.tbl.itemDoubleClicked.connect(self._on_dblclick)
        self.tabs.addTab(self.tbl, "检验结果")

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(600)
        self.tabs.addTab(self.log, "检验日志")

        self.history = QTableWidget(0, 6)
        self.history.setHorizontalHeaderLabels(
            ["ID", "型号", "面", "时间", "异常", "标定"])
        self.history.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tabs.addTab(self.history, "历史记录")
        lay.addWidget(self.tabs, 1)

        self.filters.buttonClicked.connect(lambda _b: self._apply_filter())
        self._all_items = []

    def log_line(self, text):
        self.log.appendPlainText(str(text))

    def set_results(self, res):
        self._all_items = list(res.items)
        s = res.summary
        self.stats.setText(
            f"总项 {s.get('total', 0)}  |  ✓ PASS {s.get('PASS', 0)}  |  "
            f"✗ FAIL {s.get('FAIL', 0)}  |  ? REVIEW {s.get('REVIEW', 0)}  |  "
            f"— SKIP {s.get('SKIP', 0)}  |  最大偏移 {s.get('offset_mm_max', 0):.3f} mm")
        cal = "已验证" if res.calibration_verified else "⚠ 参考标定未验证"
        polar_n = int(s.get("polarity_auto_reject", 0) or 0)
        self.lbl_note.setText(
            f"{cal}  ·  配准 {res.alignment.get('method', '-')} "
            f"{s.get('alignment_score', 0)}  ·  规则 {res.rules_version}"
            + (f"  ·  极性自动判退 {polar_n} 项" if polar_n else ""))
        self._apply_filter()

    def refresh_history(self, rows):
        self.history.setRowCount(len(rows))
        for i, r in enumerate(rows):
            import json
            try:
                sm = json.loads(r.get("summary_json") or "{}")
            except Exception:
                sm = {}
            vals = [r.get("id", ""), r.get("model", ""), r.get("side", ""),
                    r.get("timestamp", ""), sm.get("FAIL", ""),
                    "已验证" if r.get("calibration_verified") else "未验证"]
            for j, v in enumerate(vals):
                self.history.setItem(i, j, QTableWidgetItem(str(v)))

    def _apply_filter(self):
        btn = self.filters.checkedButton()
        key = btn.property("filter_key") if btn else "ALL"
        items = [i for i in self._all_items
                 if key == "ALL" or i.verdict == key]
        self.tbl.setRowCount(len(items))
        colors = {"FAIL": QColor("#7f1d1d"), "REVIEW": QColor("#78350f"),
                  "PASS": QColor("#14532d"), "SKIP": QColor("#334155")}
        for row, i in enumerate(items):
            vals = [i.designator,
                    f"{VERDICT_SYMBOL.get(i.verdict, '')} "
                    f"{VERDICT_CN.get(i.verdict, i.verdict)}",
                    i.defect_type or "—",
                    getattr(i, "polarity", "") or "—",
                    checks_text(i.checks) if getattr(i, "checks", None) else "—",
                    f"{i.dx_mm:.3f}", f"{i.dy_mm:.3f}", f"{i.dist_mm:.3f}",
                    f"{i.dtheta_deg:.1f}", f"{i.ncc:.2f}",
                    f"{i.confidence:.2f}", i.footprint, i.reason]
            for col, v in enumerate(vals):
                cell = QTableWidgetItem(str(v))
                if col == 1:
                    cell.setBackground(colors.get(i.verdict, colors["SKIP"]))
                if col == 2 and "自动判退" in (i.defect_type or ""):
                    cell.setForeground(QColor("#fca5a5"))
                    f = cell.font()
                    f.setBold(True)
                    cell.setFont(f)
                if col == 0:
                    cell.setData(Qt.UserRole, i.designator)
                self.tbl.setItem(row, col, cell)

    def _des(self, item):
        if item is None:
            return ""
        c = self.tbl.item(item.row(), 0)
        return c.data(Qt.UserRole) if c else ""

    def _on_click(self, item):
        d = self._des(item)
        if d:
            self.itemSelected.emit(d)

    def _on_dblclick(self, item):
        d = self._des(item)
        if d:
            self.itemActivated.emit(d)

    def clear(self):
        self._all_items = []
        self.tbl.setRowCount(0)
        self.stats.setText("尚未运行检验")
