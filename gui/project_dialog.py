"""项目管理：新建 PCBA 型号 / 导入 BMP + BOM + Pick&Place / 选择已有型号。"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QTabWidget, QWidget,
                               QComboBox, QFileDialog, QMessageBox,
                               QPlainTextEdit, QGroupBox)

from core.bom_parser import parse_bom
from core.pickplace_parser import parse_pickplace
from core.component_db import merge
from core.image_registration import CalibrationSet, SideCalibration
from core.roi_generator import RuleBook, generate_rois
from core.paths import (PROJECTS_DIR, project_dir, sha256_file, portable_path,
                        ensure_user_dirs, config_path)
from core.imutil import image_size
from core.inspection_scope import Scope, default_scope
from gui.scope_editor import ScopeWidget, ScopeDialog


def list_projects():
    """扫描用户数据目录里的 project.json。"""
    ensure_user_dirs()
    out = []
    for d in sorted(PROJECTS_DIR.iterdir()):
        f = d / "project.json"
        if not f.is_file():
            continue
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            pass
    return out


class ProjectDialog(QDialog):
    def __init__(self, current_model="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("PCBA 项目管理")
        self.resize(820, 820)
        self.selected_model = current_model
        lay = QVBoxLayout(self)
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._tab_select(), "选择已有型号")
        self.tabs.addTab(self._tab_new(), "新建型号 / 导入三份文件")
        btns = QHBoxLayout()
        btns.addStretch(1)
        b_ok = QPushButton("加载所选型号")
        b_ok.setStyleSheet("font-weight:bold;background:#1d4ed8;color:white;padding:6px 14px;")
        b_ok.clicked.connect(self._select)
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_ok); btns.addWidget(b_cancel)
        lay.addLayout(btns)
        self._refresh_list()

    # ---------------- 选择 ----------------
    def _tab_select(self):
        w = QWidget(); lay = QVBoxLayout(w)
        lay.addWidget(QLabel("出厂示例工程 OTM500 已内置真实 BOM / Altium 坐标 / "
                            "VMS 3020H 整板图（参考标定，待现场验证）。"))
        row = QHBoxLayout()
        self.cb_model = QComboBox()
        row.addWidget(QLabel("型号")); row.addWidget(self.cb_model, 1)
        b = QPushButton("刷新"); b.clicked.connect(self._refresh_list)
        row.addWidget(b)
        lay.addLayout(row)
        self.info = QPlainTextEdit(); self.info.setReadOnly(True)
        lay.addWidget(self.info, 1)
        hb = QHBoxLayout()
        b_scope = QPushButton("检验项目设置（编辑本档案）")
        b_scope.clicked.connect(self._edit_scope)
        hb.addWidget(b_scope); hb.addStretch(1)
        lay.addLayout(hb)
        self.cb_model.currentIndexChanged.connect(self._show_info)
        return w

    def _refresh_list(self):
        self._projects = list_projects()
        self.cb_model.blockSignals(True)
        self.cb_model.clear()
        for p in self._projects:
            self.cb_model.addItem(f"{p.get('model', '')}  —  {p.get('pcba_name', '')}",
                                  p.get("model", ""))
        if self.selected_model:
            i = self.cb_model.findData(self.selected_model)
            if i >= 0:
                self.cb_model.setCurrentIndex(i)
        self.cb_model.blockSignals(False)
        self._show_info()

    def _show_info(self):
        i = self.cb_model.currentIndex()
        if i < 0 or i >= len(self._projects):
            self.info.setPlainText("暂无工程，请先在「新建型号」导入文件。")
            return
        p = self._projects[i]
        s = p.get("sources", {}); f = p.get("files", {})
        self.info.setPlainText(json.dumps({
            "型号": p.get("model"), "名称": p.get("pcba_name"),
            "档案编号": p.get("archive_id"),
            "元件": s.get("total"), "正面": s.get("top_layer"),
            "背面": s.get("bottom_layer"), "CAD 单位": s.get("units"),
            "设备": p.get("imaging", {}),
            "BOM SHA-256": f.get("bom_sha256"),
            "坐标 SHA-256": f.get("pickplace_sha256"),
            "标准图 SHA-256": f.get("reference_sha256"),
            "规则版本": p.get("rules_version"),
            "检验项目": Scope(p.get("inspection_scope")).text(),
            "说明": p.get("note"),
        }, ensure_ascii=False, indent=2))

    def _edit_scope(self):
        """已有档案也能改检验项目：否则用户手上现成的型号用不上这个能力。"""
        i = self.cb_model.currentIndex()
        if i < 0 or i >= len(self._projects):
            QMessageBox.information(self, "无型号", "请先选择或新建一个型号")
            return
        p = self._projects[i]
        model, fp = p.get("model", ""), project_dir(p.get("model", "")) / "project.json"
        dlg = ScopeDialog(p.get("inspection_scope"), model, self)
        if dlg.exec() != QDialog.Accepted or not dlg.scope():
            return
        try:
            cur = json.loads(fp.read_text(encoding="utf-8"))
            cur["inspection_scope"] = dlg.scope()
            cur["scope_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            fp.write_text(json.dumps(cur, ensure_ascii=False, indent=2),
                          encoding="utf-8")
            self._refresh_list()
            QMessageBox.information(
                self, "已保存",
                f"{model} 的检验项目已更新：\n{Scope(cur['inspection_scope']).text()}"
                "\n\n下次点【⑤ 运行检验】生效，历史报告不变。")
        except Exception as e:
            QMessageBox.critical(self, "保存失败", f"{type(e).__name__}: {e}")

    def _select(self):
        m = self.cb_model.currentData()
        if not m:
            QMessageBox.information(self, "无型号", "请先新建一个 PCBA 型号")
            return
        self.selected_model = m
        self.accept()

    # ---------------- 新建 ----------------
    def _tab_new(self):
        w = QWidget(); lay = QVBoxLayout(w)
        g = QGroupBox("基本信息与文件（BOM 支持 XLS/XLSX/CSV；坐标支持 Altium Pick & Place）")
        gl = QVBoxLayout(g)
        self.ed_model = QLineEdit(); self.ed_model.setPlaceholderText("例如 OTM500_V2")
        self.ed_name = QLineEdit(); self.ed_name.setPlaceholderText("PCBA 名称")
        for lb, ed in (("型号", self.ed_model), ("PCBA 名称", self.ed_name)):
            r = QHBoxLayout(); r.addWidget(QLabel(lb)); r.addWidget(ed, 1); gl.addLayout(r)
        self.paths = {}
        for key, label in (("bom", "BOM 文件"), ("pnp", "Pick & Place 坐标文件"),
                           ("top", "正面标准图 BMP（必需）"),
                           ("bottom", "背面标准图 BMP（可选）"),
                           ("surface", "表面光标准图（可选）")):
            r = QHBoxLayout()
            ed = QLineEdit(); ed.setReadOnly(True)
            b = QPushButton(f"选择 {label}")
            b.clicked.connect(lambda _on, k=key: self._choose(k))
            r.addWidget(QLabel(label)); r.addWidget(ed, 1); r.addWidget(b)
            gl.addLayout(r)
            self.paths[key] = ed
        lay.addWidget(g)

        sg = QGroupBox("检验项目（按器件类别；建档后仍可在「选择已有型号」里修改）")
        sl = QVBoxLayout(sg)
        self.scope_widget = ScopeWidget(default_scope("full"), self)
        self.scope_widget.setMinimumHeight(240)
        sl.addWidget(self.scope_widget)
        lay.addWidget(sg)

        hb = QHBoxLayout()
        b_create = QPushButton("解析并建档")
        b_create.clicked.connect(self._create)
        hb.addWidget(b_create); hb.addStretch(1)
        lay.addLayout(hb)
        self.new_out = QPlainTextEdit(); self.new_out.setReadOnly(True)
        lay.addWidget(self.new_out, 1)
        lay.addWidget(QLabel(
            "建档后不会自动生成坐标标定：请在【坐标标定】向导采集 ≥3 个不共线基准点，"
            "拟合 CAD→像素变换后，整板图才会显示位号。"))
        return w

    def _choose(self, key):
        filt = ("Excel/CSV (*.xls *.xlsx *.csv)" if key == "bom" else
                "CSV (*.csv *.txt)" if key == "pnp" else
                "位图 (*.bmp *.png *.jpg *.tif)")
        path, _ = QFileDialog.getOpenFileName(self, "选择文件", "", filt)
        if path:
            self.paths[key].setText(path)

    def _create(self):
        model = self.ed_model.text().strip()
        if not model:
            QMessageBox.warning(self, "缺少型号", "请填写型号")
            return
        bom_p = self.paths["bom"].text().strip()
        pnp_p = self.paths["pnp"].text().strip()
        top_p = self.paths["top"].text().strip()
        if not (bom_p and pnp_p and top_p):
            QMessageBox.warning(self, "文件不全", "BOM、坐标文件与正面标准图都是必需的")
            return
        ok, msg, scope = self.scope_widget.validate()
        if not ok:
            QMessageBox.warning(self, "检验项目设置不完整", msg)
            return
        root = project_dir(model)
        if (root / "project.json").exists():
            QMessageBox.warning(self, "型号已存在", f"{model} 已存在，请换一个型号")
            return
        try:
            for sub in ("bom", "coordinates", "reference", "calibration", "roi"):
                (root / sub).mkdir(parents=True, exist_ok=True)
            bom = parse_bom(bom_p)
            pnp = parse_pickplace(pnp_p)
            if bom.issues or pnp.issues or not bom.rows or not pnp.rows:
                self.new_out.setPlainText(
                    "解析发现问题：\n" + "\n".join(bom.issues + pnp.issues))
                QMessageBox.warning(self, "解析未通过", "请查看下方解析输出")
                return
            db = merge(bom, pnp, model=model)
            files = {}
            for key, src, dst in (
                ("bom", bom_p, root / "bom" / Path(bom_p).name),
                ("pickplace", pnp_p, root / "coordinates" / Path(pnp_p).name),
                ("reference_top_backlight", top_p, root / "reference" / "top_backlight.bmp"),
            ):
                if not Path(src).resolve().exists():
                    continue
                shutil.copy2(src, dst)
                files[key] = portable_path(dst)
                files[key + "_sha256"] = sha256_file(dst)
            for key, dst_name in (("bottom", "bottom_backlight.bmp"),
                                  ("surface", "top_surface.bmp")):
                src = self.paths[key].text().strip()
                if src and Path(src).exists():
                    dst = root / "reference" / dst_name
                    shutil.copy2(src, dst)
                    files["reference_" + key] = portable_path(dst)
            w, h = image_size(files.get("reference_top_backlight", ""))
            if not w:
                w, h = 3680, 2280
            # 新工程不臆造标定：只建空框架，必须由标定向导采集基准点
            cs = CalibrationSet(model=model, cad_units=pnp.units,
                                notes="新建工程：尚未标定，请采集 ≥3 个不共线基准点")
            cs.save(root / "calibration" / "calibration.json")
            db.save(root / "components.json")
            proj = {
                "format": "PVI_PROJECT", "version": "0.1.0", "model": model,
                "pcba_name": self.ed_name.text().strip() or model,
                "archive_id": "",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "note": "由项目管理向导建档；标定待现场采集基准点",
                "files": {**files, "calibration": "calibration/calibration.json",
                          "components": "components.json"},
                "imaging": {"device": "万濠 VMS 3020H", "resolution": [w, h],
                            "mode": "低倍率整板一次成像", "stitching": False},
                "sources": {"units": pnp.units,
                            "top_layer": db.check.top_count,
                            "bottom_layer": db.check.bottom_count,
                            "total": db.check.merged_count},
                "rules_version": RuleBook().rules["meta"]["version"],
                "inspection_scope": scope,
            }
            (root / "project.json").write_text(
                json.dumps(proj, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                from core.database import InspectionDB
                d = InspectionDB(); d.save_project(proj); d.close()
            except Exception:
                pass
            lines = ["建档成功："] + db.check.report_lines() + [
                "", f"BOM：{bom.summary()}", f"坐标：{pnp.summary()}",
                "", f"检验项目：{Scope(scope).text()}",
                "", "下一步：打开【坐标标定】向导采集基准点并保存，然后回到主界面刷新。"]
            self.new_out.setPlainText("\n".join(str(x) for x in lines))
            self.selected_model = model
            self._refresh_list()
            QMessageBox.information(self, "建档完成",
                                    f"{model} 已建档，共 {db.check.merged_count} 个位号。\n"
                                    "请继续完成坐标标定。")
        except Exception as e:
            import traceback
            self.new_out.setPlainText(traceback.format_exc())
            QMessageBox.critical(self, "建档失败", f"{type(e).__name__}: {e}")
