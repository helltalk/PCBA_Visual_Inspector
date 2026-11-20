"""检验项目设置控件：按位号前缀给每类器件勾选参与判定的检测通道。

新建档案与已有档案编辑共用同一控件，保证两处的数据契约完全一致。
"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QDialog, QVBoxLayout, QHBoxLayout,
                               QLabel, QPushButton, QComboBox, QTableWidget,
                               QTableWidgetItem, QCheckBox, QMessageBox,
                               QHeaderView)

from core.inspection_scope import (CHECKS, ALL_CHECKS, CHECK_SHORT, PRESET_CN,
                                   default_scope, normalize)

_HEADERS = ["器件类别", "位号前缀", *[CHECK_SHORT[k] for k in CHECKS]]
_TEMPLATE_KEYS = ["full", "recommended", "missing_only"]


class ScopeWidget(QWidget):
    def __init__(self, raw=None, parent=None):
        super().__init__(parent)
        self._preset = "full"
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel(
            "按位号前缀分组设置检验项目。未勾选的项目仍会测量并把数值写入备注，"
            "但不产生异常 / 待复核结论；报告会注明该项未检。"))

        row = QHBoxLayout()
        row.addWidget(QLabel("快速模板"))
        self.cb_tpl = QComboBox()
        for k in _TEMPLATE_KEYS:
            self.cb_tpl.addItem(PRESET_CN[k], k)
        self.cb_tpl.addItem("自定义（手动勾选）", "custom")
        row.addWidget(self.cb_tpl, 1)
        b_apply = QPushButton("套用模板")
        b_apply.clicked.connect(self._apply_template)
        row.addWidget(b_apply)
        lay.addLayout(row)

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        for c in range(2, len(_HEADERS)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        lay.addWidget(self.table, 1)

        brow = QHBoxLayout()
        b_add = QPushButton("+ 添加类别")
        b_add.clicked.connect(self._add_group)
        b_del = QPushButton("− 删除选中")
        b_del.clicked.connect(self._del_group)
        brow.addWidget(b_add); brow.addWidget(b_del); brow.addStretch(1)
        lay.addLayout(brow)
        lay.addWidget(QLabel("至少勾选一项；位号前缀用 / 或逗号分隔，多个字母按最长匹配。"))

        self.load(raw)

    # ---------------- 载入 / 导出 ----------------
    def load(self, raw):
        data = normalize(raw)
        self._preset = data.get("preset", "full")
        i = self.cb_tpl.findData(self._preset)
        self.cb_tpl.setCurrentIndex(i if i >= 0 else self.cb_tpl.count() - 1)
        self.table.setRowCount(0)
        for g in data["groups"]:
            self._append_row(g["name"], "/".join(g["prefixes"]), g["checks"])

    def _append_row(self, name, prefixes, checks):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(str(name)))
        self.table.setItem(r, 1, QTableWidgetItem(str(prefixes)))
        for col, key in enumerate(CHECKS, start=2):
            cb = QCheckBox()
            cb.setChecked(key in checks)
            cb.stateChanged.connect(self._on_manual_change)
            holder = QWidget()
            h = QHBoxLayout(holder)
            h.setContentsMargins(0, 0, 0, 0)
            h.setAlignment(Qt.AlignCenter)
            h.addWidget(cb)
            self.table.setCellWidget(r, col, holder)

    def _on_manual_change(self, *_):
        if not getattr(self, "_loading", False):
            self._preset = "custom"
            i = self.cb_tpl.findData("custom")
            self.cb_tpl.setCurrentIndex(i)

    def get_scope(self):
        groups = []
        for r in range(self.table.rowCount()):
            name = (self.table.item(r, 0).text().strip()
                    if self.table.item(r, 0) else "") or "未命名"
            raw_p = (self.table.item(r, 1).text()
                     if self.table.item(r, 1) else "")
            prefixes = [p.strip().upper() for p in
                        re.split(r"[,，/;、\s]+", raw_p) if p.strip()]
            checks = []
            for col, key in enumerate(CHECKS, start=2):
                holder = self.table.cellWidget(r, col)
                cb = holder.findChild(QCheckBox) if holder else None
                if cb is not None and cb.isChecked():
                    checks.append(key)
            if prefixes:
                groups.append({"name": name, "prefixes": prefixes,
                               "checks": checks})
        return normalize({"version": "scope-0.1.0",
                          "mode": "designator_prefix",
                          "preset": self._preset,
                          "default_checks": list(ALL_CHECKS),
                          "groups": groups,
                          "note": "由检验项目设置界面保存"})

    def validate(self):
        scope = self.get_scope()
        if not scope["groups"]:
            return False, "至少要保留一个器件类别", None
        for g in scope["groups"]:
            if not g["checks"]:
                return False, f"类别「{g['name']}」未勾选任何检验项目", None
        return True, "", scope

    # ---------------- 交互 ----------------
    def _apply_template(self):
        key = self.cb_tpl.currentData()
        if key == "custom":
            QMessageBox.information(self, "自定义", "请直接勾选表格里的检验项目。")
            return
        self._loading = True
        data = default_scope(key)
        self._preset = key
        self.table.setRowCount(0)
        for g in data["groups"]:
            self._append_row(g["name"], "/".join(g["prefixes"]), g["checks"])
        self._loading = False

    def _add_group(self):
        self._append_row("新类别", "X", ["missing"])
        self._on_manual_change()

    def _del_group(self):
        r = self.table.currentRow()
        if r < 0:
            QMessageBox.information(self, "未选中", "请先点选要删除的类别所在行")
            return
        self.table.removeRow(r)
        self._on_manual_change()


class ScopeDialog(QDialog):
    """已有档案编辑检验项目。"""

    def __init__(self, raw=None, model="", parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"检验项目设置 — {model or '本档案'}")
        self.resize(700, 420)
        lay = QVBoxLayout(self)
        self.widget = ScopeWidget(raw, self)
        lay.addWidget(self.widget, 1)
        brow = QHBoxLayout()
        brow.addStretch(1)
        b_ok = QPushButton("保存到档案")
        b_ok.setStyleSheet("font-weight:bold;background:#1d4ed8;color:white;padding:6px 14px;")
        b_ok.clicked.connect(self.accept)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        brow.addWidget(b_ok); brow.addWidget(b_cancel)
        lay.addLayout(brow)
        self._scope = None

    def accept(self):
        ok, msg, scope = self.widget.validate()
        if not ok:
            QMessageBox.warning(self, "设置不完整", msg)
            return
        self._scope = scope
        super().accept()

    def scope(self):
        return self._scope
