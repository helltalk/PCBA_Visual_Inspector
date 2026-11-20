"""PCBA Visual Inspector 主窗口：四区工业检测布局。

左：BOM 位号树 / 中：整板图与位号标注 / 右：元件属性与局部放大 / 下：结果与日志
"""
from __future__ import annotations

import json
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                               QLabel, QPushButton, QComboBox, QCheckBox,
                               QSplitter, QTreeWidget, QTreeWidgetItem,
                               QLineEdit, QFileDialog, QMessageBox, QInputDialog,
                               QApplication, QSizePolicy, QMenu, QDialog)

from core.paths import (ensure_user_dirs, project_dir, config_path,
                        absolute_path, PROJECTS_DIR, REPORTS_DIR)
from core.component_db import ComponentDB
from core.image_registration import (CalibrationSet, map_components,
                                     align_current, consistency_check,
                                     AffineTransform)
from core.roi_generator import RuleBook, generate_rois, override_roi
from core.imutil import imread
from core.inspection_engine import run_inspection
from core.inspection_scope import Scope
from core.report import export_bundle
from core import simulation as sim
from core import roi_align
from gui.board_view import BoardView
from gui.component_panel import ComponentPanel
from gui.result_panel import ResultPanel
from gui.calibration_dialog import CalibrationDialog
from gui.project_dialog import ProjectDialog, list_projects
from gui.roi_align_dialog import RoiAlignDialog


class MainWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PCBA Visual Inspector 0.1.0  ·  离线 PCBA 来料视觉检验系统")
        self.resize(1500, 940)
        ensure_user_dirs()
        self.book = RuleBook()
        self.cfg = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
        self.rules = self.book.rules

        self.model = ""
        self.project = {}
        self.db = None
        self.cal = None
        self.golden = None
        self.current = None          # 当前面已导入的待检图（raw BGR）
        self.aligned = None          # 当前面已配准待检图
        self.current_path = None     # 当前面待检图路径/来源
        # 正/背面待检图分面持久存储，避免「导入正面」被「切到背面」覆盖
        self.current_top = None
        self.aligned_top = None
        self.current_path_top = None
        self.current_bottom = None
        self.aligned_bottom = None
        self.current_path_bottom = None
        self._last_img_dir = ""      # 记住上次导入目录，提升导入便利性
        self.result = None
        self.side = "top"
        self.overrides = {}
        self._last_refine = None
        self.inspection_id = None
        # 三视图联动状态：主视图 ↔ 右侧 Golden / 当前对比图
        self._sync_on = True
        self._syncing = False            # 防信号回环
        self._zoom_rel = 1.0            # 主视图相对适应窗口的倍率
        self._rot_deg = 0               # 主视图顺时针角度
        self._cmp_zoom = 1.0            # 右侧两张对比图的倍率
        self._cmp_rot = 0               # 右侧两张对比图的角度
        # ROI 对齐
        self._align_base = {}           # 对齐前的原始 ROI 快照
        self._align_vals = (0.0, 0.0, 1.0)
        self._anchor_pts = []
        self._anchor_active = False
        # 非交互/自动化自测时可置 True，跳过「标定未验证」等强制确认弹窗
        self.auto_confirm = False

        self._build_ui()
        projects = list_projects()
        if projects:
            self._load_project(projects[0].get("model", ""))

    # ---------------- UI ----------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 6)

        # 顶部流程条
        top = QHBoxLayout()
        self.btn_project = QPushButton("① 项目管理")
        self.btn_calib = QPushButton("② 坐标标定")
        self.btn_refine = QPushButton("③ ROI 精修")
        self.btn_run = QPushButton("⑤ 运行检验")
        self.btn_export = QPushButton("⑥ 导出报告")
        self.btn_sim = QPushButton("缺陷模拟")
        self.btn_help = QPushButton("能力边界说明")
        for b in (self.btn_project, self.btn_calib, self.btn_refine,
                  self.btn_run, self.btn_export,
                  self.btn_sim, self.btn_help):
            b.setMinimumHeight(32)
            top.addWidget(b)
        self.btn_run.setStyleSheet("font-weight:bold;background:#1d4ed8;color:white;")
        # ④ 导入待检图：拆为「正面 / 背面」两个独立按钮，直观区分
        self.btn_import_top = QPushButton("④ 导入正面待检图")
        self.btn_import_bottom = QPushButton("④ 导入背面待检图")
        self.btn_import_top.setMinimumHeight(32)
        self.btn_import_bottom.setMinimumHeight(32)
        self.btn_import_top.setStyleSheet(
            "font-weight:bold;background:#0e7490;color:white;")   # 青蓝=正面 Top
        self.btn_import_bottom.setStyleSheet(
            "font-weight:bold;background:#b45309;color:white;")   # 琥珀=背面 Bottom
        self.btn_import_top.setToolTip("导入正面(Top)待检 PCBA 位图并自动配准到正面标准图；"
                                      "导入后自动切到正面视图")
        self.btn_import_bottom.setToolTip("导入背面(Bottom)待检 PCBA 位图并自动配准到标准图；"
                                          "导入后自动切到背面视图")
        top.addWidget(self.btn_import_top)
        top.addWidget(self.btn_import_bottom)
        # 导入状态指示：正面/背面是否已导入待检图
        self.lbl_import = QLabel("正面待检图 —   |   背面待检图 —")
        self.lbl_import.setStyleSheet("color:#94a3b8;font-size:11px;padding:0 4px;")
        top.addWidget(self.lbl_import)
        # 双光源通道切换（背光轮廓 / 表面光丝印）
        top.addWidget(QLabel("通道"))
        self.cb_light = QComboBox()
        self.cb_light.addItems(["背光 Backlight", "表面光 Surface"])
        default_light = self.cfg["image"].get("default_light", "backlight")
        self.cb_light.setCurrentIndex(0 if default_light == "backlight" else 1)
        self.cb_light.setToolTip("切换检测通道：背光看轮廓/漏件，表面光看丝印/极性；"
                                 "切换后下次运行检验生效")
        self.cb_light.currentIndexChanged.connect(self._on_light_changed)
        top.addWidget(self.cb_light)
        top.addStretch(1)
        root.addLayout(top)

        self.hint = QLabel(
            "流程：选型号 → 标定坐标 → 导入正面/背面待检图 → 运行检验 → 导出报告   |   "
            "顶部「④」两个按钮分别导入正面/背面待检图，导入后自动切到对应视图；"
            "整板放大/缩小/旋转与右侧两张对比图同步；【ROI 对齐】可把检测框移到元件丝印框上")
        self.hint.setStyleSheet("color:#94a3b8;font-size:11px;")
        root.addWidget(self.hint)

        # 主体四区
        vs = QSplitter(Qt.Vertical)
        hs = QSplitter(Qt.Horizontal)

        # 左：位号树
        left = QWidget(); ll = QVBoxLayout(left)
        ll.setContentsMargins(2, 2, 2, 2)
        ll.addWidget(QLabel("【BOM 位号树】"))
        self.ed_search = QLineEdit(); self.ed_search.setPlaceholderText("输入位号 / 封装搜索")
        self.ed_search.textChanged.connect(self._refresh_tree)
        ll.addWidget(self.ed_search)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["分类 / 位号", "数量"])
        self.tree.itemClicked.connect(self._on_tree_click)
        ll.addWidget(self.tree, 1)
        self.lbl_tree = QLabel("—")
        self.lbl_tree.setStyleSheet("color:#94a3b8;font-size:11px;")
        ll.addWidget(self.lbl_tree)
        left.setMinimumWidth(210)
        hs.addWidget(left)

        # 中：整板视图
        mid = QWidget(); ml = QVBoxLayout(mid)
        ml.setContentsMargins(2, 2, 2, 2)
        self.board = BoardView()
        self.board.componentSelected.connect(self._select_component)
        bar = QHBoxLayout()
        self.cb_side = QComboBox()
        self.cb_side.addItems(["正面 TopLayer", "背面 BottomLayer"])
        self.cb_side.currentIndexChanged.connect(self._on_side_changed)
        bar.addWidget(QLabel("检验面")); bar.addWidget(self.cb_side)
        for text, fn in (("＋", lambda: self.board.zoom_in()),
                         ("－", lambda: self.board.zoom_out()),
                         ("适应", lambda: self.board.fit()),
                         ("↺ 90°", lambda: self.board.rotate(-1)),
                         ("↻ 90°", lambda: self.board.rotate(1)),
                         ("归零", lambda: self.board.reset_view())):
            b = QPushButton(text); b.setMaximumWidth(66); b.clicked.connect(fn)
            bar.addWidget(b)
        self.chk_labels = QCheckBox("位号"); self.chk_labels.setChecked(True)
        self.chk_labels.toggled.connect(self.board.set_show_labels)
        self.chk_boxes = QCheckBox("ROI 框"); self.chk_boxes.setChecked(True)
        self.chk_boxes.toggled.connect(self.board.set_show_boxes)
        self.chk_pass = QCheckBox("显示合格项框"); self.chk_pass.setChecked(False)
        self.chk_pass.toggled.connect(self.board.set_show_pass)
        for c in (self.chk_labels, self.chk_boxes, self.chk_pass):
            bar.addWidget(c)
        bar.addStretch(1)
        ml.addLayout(bar)

        # 第二行：三视图联动 + ROI 对齐
        bar2 = QHBoxLayout()
        self.chk_sync = QCheckBox("主视图 ↔ 对比图同步")
        self.chk_sync.setChecked(True)
        self.chk_sync.setToolTip("开启后，整板图的放大/缩小/旋转与右侧两张局部对比图完全一致")
        self.chk_sync.toggled.connect(self._on_sync_toggled)
        self.lbl_zoom = QLabel("三视图同步 100% · 0°")
        self.lbl_zoom.setStyleSheet("color:#7dd3fc;font-size:11px;")
        self.chk_edit_roi = QCheckBox("编辑 ROI 框")
        self.chk_edit_roi.setToolTip("选中位号后：框内拖动可移动，拖右下角黄色方块可改尺寸（与丝印框对齐）")
        self.chk_edit_roi.toggled.connect(self.board.set_edit_roi)
        self.btn_align = QPushButton("ROI 对齐…")
        self.btn_align.clicked.connect(self._on_align_roi)
        for w in (self.chk_sync, self.lbl_zoom, self.chk_edit_roi, self.btn_align):
            bar2.addWidget(w)
        bar2.addStretch(1)
        ml.addLayout(bar2)
        ml.addWidget(self.board, 1)
        mid.setMinimumWidth(520)
        hs.addWidget(mid)

        # 右：元件属性
        self.panel = ComponentPanel()
        self.panel.reviewRequested.connect(self._on_review)
        self.panel.setMinimumWidth(300)
        hs.addWidget(self.panel)

        hs.setStretchFactor(0, 0); hs.setStretchFactor(1, 1); hs.setStretchFactor(2, 0)
        vs.addWidget(hs)

        # 下：结果区
        self.results = ResultPanel()
        self.results.itemSelected.connect(self._select_component)
        self.results.itemActivated.connect(self.board.focus_on)
        self.results.setMinimumHeight(210)
        vs.addWidget(self.results)
        vs.setStretchFactor(0, 1); vs.setStretchFactor(1, 0)
        root.addWidget(vs, 1)

        # 状态栏
        self.status = QLabel("—")
        self.status.setStyleSheet("color:#cbd5e1;font-size:11px;")
        root.addWidget(self.status)

        # 三视图联动信号
        self.board.zoomChanged.connect(self._on_board_zoom)
        self.board.rotationChanged.connect(self._on_board_rotation)
        self.board.roiEdited.connect(self._on_roi_edited)
        self.board.roiEditFinished.connect(self._on_roi_edit_finished)
        self.board.fiducialPicked.connect(self._on_anchor_picked)
        self.panel.zoomRequested.connect(self._on_compare_zoom)
        self.panel.resetRequested.connect(self._on_view_reset)

        # 信号
        self.btn_project.clicked.connect(self._on_project)
        self.btn_calib.clicked.connect(self._on_calibration)
        self.btn_refine.clicked.connect(self._on_refine)
        self.btn_import_top.clicked.connect(lambda: self._import_for_side("top"))
        self.btn_import_bottom.clicked.connect(lambda: self._import_for_side("bottom"))
        self.btn_run.clicked.connect(self._on_run)
        self.btn_export.clicked.connect(self._on_export)
        self.btn_sim.clicked.connect(self._on_simulation)
        self.btn_help.clicked.connect(self._on_help)

    # ---------------- 项目加载 ----------------
    def _load_project(self, model):
        if not model:
            return
        root = project_dir(model)
        pf = root / "project.json"
        if not pf.is_file():
            self.results.log_line(f"找不到工程：{pf}")
            return
        try:
            self.project = json.loads(pf.read_text(encoding="utf-8"))
            self.model = model
            f = self.project.get("files", {})
            gp = absolute_path(f.get("reference_top_backlight", ""))
            self.golden = imread(gp) if gp.exists() else None
            if self.golden is None:
                self.results.log_line("标准图读取失败：" + str(gp))
            self.db = ComponentDB.load(root / "components.json")
            cp = root / "calibration" / "calibration.json"
            self.cal = CalibrationSet.load(cp) if cp.is_file() else CalibrationSet(model=model)
            ov = root / "roi" / "overrides.json"
            self.overrides = json.loads(ov.read_text(encoding="utf-8")) if ov.is_file() else {}
            self._apply_calibration()
            self._apply_overrides()
            self.result = None
            self.inspection_id = None
            self.aligned = None
            self.current = None
            self.current_path = None
            self.aligned_top = self.current_top = self.current_path_top = None
            self.aligned_bottom = self.current_bottom = self.current_path_bottom = None
            self.board.set_image(self.golden)
            self.board.reset_view()
            self.board.set_components(self._current_components())
            self.panel.set_component(None)
            self.panel.set_images(self.golden, None)
            self._align_base = roi_align.snapshot(self.db, self.side)
            self._align_vals = (0.0, 0.0, 1.0)
            self._anchor_active = False
            self._anchor_pts = []
            self.board.set_pick_mode(False)
            self.board.set_fiducials([])
            self._reset_view_state()
            self.results.clear()
            self._refresh_tree()
            self._update_status()
            self._update_import_status()
            self.results.log_line(f"已加载型号 {model}：{self.project.get('pcba_name', '')}")
            self.results.log_line("检验项目口径：" +
                                  Scope(self.project.get("inspection_scope")).text())
            self.results.log_line("\n".join(self.db.check.report_lines()))
            if not self.cal.side("top").transform:
                self.results.log_line("⚠ 该型号尚未标定，整板图不显示位号；请先打开【坐标标定】。")
            elif not self.cal.side("top").verified:
                self.results.log_line(
                    "⚠ 当前检测框基于「未经 ≥3 基准点验证」的参考标定，与板上元件"
                    "可能明显错位（实测偏移方向随区域变化，不是单一平移）。"
                    "请先用【ROI 对齐】做显示层对齐（两点锚点 / 整体平移 / 尺寸调整 / "
                    "直接拖框），并在正式放行前用【② 坐标标定】采集定位孔基准点重新拟合。"
                    "在此之前检验结果仅用于坐标映射演示。")
        except Exception as e:
            self.results.log_line("加载工程失败：\n" + traceback.format_exc())
            QMessageBox.critical(self, "加载失败", f"{type(e).__name__}: {e}")

    def _apply_calibration(self):
        """标定存在时重新映射位号并生成 ROI；不存在则清空映射。"""
        if self.golden is None or self.db is None or self.cal is None:
            return
        wh = (self.golden.shape[1], self.golden.shape[0])
        for side in ("top", "bottom"):
            c = self.cal.side(side)
            if not c.transform:
                continue
            try:
                map_components(self.db, self.cal, side, image_wh=wh)
                generate_rois(self.db, self.cal, side, self.book,
                              image_wh=wh, cfg=self.cfg)
            except Exception as e:
                self.results.log_line(f"{side} 面映射失败：{e}")

    def _apply_overrides(self):
        for des, ov in (self.overrides or {}).items():
            if not isinstance(ov, dict):
                continue
            c = self.db.by_designator().get(des)
            if not c:
                continue
            if ov.get("roi"):
                c.roi = tuple(ov["roi"])
            if "pixel_x" in ov:
                c.pixel_x, c.pixel_y = ov["pixel_x"], ov["pixel_y"]
            c.notes.append("ROI 人工/自动修正（已持久化）")

    def _current_components(self):
        if not self.db:
            return []
        return [c for c in self.db.components if c.side == self.side]

    def _refresh_tree(self):
        self.tree.clear()
        if not self.db:
            return
        kw = self.ed_search.text().strip().lower()
        groups = {}
        for c in self._current_components():
            if kw and kw not in c.designator.lower() and \
                    kw not in (c.footprint_pnp or "").lower() and \
                    kw not in c.family.lower():
                continue
            groups.setdefault(c.family or "OTHER", []).append(c)
        for fam in sorted(groups):
            comps = groups[fam]
            top = QTreeWidgetItem([fam, str(len(comps))])
            self.tree.addTopLevelItem(top)
            for c in sorted(comps, key=lambda x: x.designator):
                child = QTreeWidgetItem([c.designator,
                                         c.footprint_pnp or c.footprint_bom])
                child.setData(0, Qt.UserRole, c.designator)
                top.addChild(child)
        self.lbl_tree.setText(
            f"当前面 {len(self._current_components())} 个位号 · "
            f"按封装分类 {len(groups)} 组")

    def _apply_active_image(self):
        """把当前面的待检图（raw / 已配准 / 来源）从对应分面槽位同步到活动字段。"""
        if self.side == "bottom":
            self.current = self.current_bottom
            self.aligned = self.aligned_bottom
            self.current_path = self.current_path_bottom
        else:
            self.current = self.current_top
            self.aligned = self.aligned_top
            self.current_path = self.current_path_top
        self.panel.set_images(self.golden, self.aligned)

    def _update_import_status(self):
        """刷新顶部『正面/背面待检图』导入状态标签。"""
        t = "✓ 已导入" if self.aligned_top is not None else "— 未导入"
        b = "✓ 已导入" if self.aligned_bottom is not None else "— 未导入"
        self.lbl_import.setText(f"正面待检图 {t}   |   背面待检图 {b}")

    def _update_status(self):
        if not self.project:
            self.status.setText("— 未加载工程 —")
            return
        cal = self.cal.side(self.side) if self.cal else None
        s = "未标定"
        px = "—"
        if cal and cal.transform:
            t = AffineTransform.from_dict(cal.transform)
            sx, sy = t.scale_px_per_mm()
            s = "标定已验证" if cal.verified else "⚠ 参考标定（未经基准点验证）"
            px = f"Sx={sx:.3f} Sy={sy:.3f} px/mm  ·  1px≈{1 / sx:.4f} mm"
        n = len(self._current_components())
        self.status.setText(
            f"型号 {self.model}  |  面 {self.side}  |  位号 {n}  |  {s}  |  {px}  |  "
            f"通道 {self.cfg['image']['default_light']}  |  规则 {self.rules['meta']['version']}")

    # ---------------- 三视图联动 ----------------
    def _update_zoom_label(self):
        tag = "三视图同步" if self._sync_on else "主/对比独立"
        self.lbl_zoom.setText(
            f"{tag}  {int(round(self._cmp_zoom * 100))}%  ·  {self._cmp_rot}°")

    def _reset_view_state(self):
        """换型号 / 换图时把三视图统一复位到 100% / 0°。"""
        self._syncing = True
        self._zoom_rel = self._cmp_zoom = 1.0
        self._rot_deg = self._cmp_rot = 0
        self.panel.set_view_state(1.0, 0)
        self._syncing = False
        self._update_zoom_label()

    def _on_sync_toggled(self, on):
        self._sync_on = bool(on)
        if on:
            self._cmp_zoom = self.board.relative_zoom()
            self._cmp_rot = self._rot_deg
            self.panel.set_view_state(self._cmp_zoom, self._cmp_rot)
            self.results.log_line("已开启三视图同步：右侧对比图对齐主视图倍率与角度。")
        else:
            self.results.log_line("已关闭同步：主视图与右侧对比图可各自独立缩放。")
        self._update_zoom_label()

    def _on_board_zoom(self, _abs_scale):
        if self._syncing:
            return
        rel = self.board.relative_zoom()
        self._zoom_rel = rel
        if self._sync_on:
            self._syncing = True
            self._cmp_zoom = rel
            self.panel.set_view_state(rel, self._cmp_rot)
            self._syncing = False
        self._update_zoom_label()

    def _on_board_rotation(self, deg):
        self._rot_deg = int(deg)
        if self._syncing or not self._sync_on:
            self._update_zoom_label()
            return
        self._syncing = True
        self._cmp_rot = self._rot_deg
        self.panel.set_view_state(self._cmp_zoom, self._cmp_rot)
        self._syncing = False
        self._update_zoom_label()

    def _on_compare_zoom(self, factor, _anchor):
        if self._syncing:
            return
        self._syncing = True
        new = max(0.25, min(20.0, self._cmp_zoom * float(factor)))
        self._cmp_zoom = new
        if self._sync_on:
            self._zoom_rel = new
            self.board.set_relative_zoom(new)   # 回发信号被 _syncing 挡住
        self.panel.set_view_state(self._cmp_zoom, self._cmp_rot)
        self._syncing = False
        self._update_zoom_label()

    def _on_view_reset(self):
        if self._syncing:
            return
        self._syncing = True
        self._cmp_zoom = 1.0
        if self._sync_on:
            self._zoom_rel = 1.0
            self.board.fit()
        self.panel.set_view_state(1.0, self._cmp_rot)
        self._syncing = False
        self._update_zoom_label()

    # ---------------- ROI 框编辑 ----------------
    def _on_roi_edited(self, des, roi):
        """拖动过程中实时更新：主视图框、右侧两张对比图同步变化。"""
        if not self.db or self.golden is None:
            return
        c = self.db.by_designator().get(des)
        if not c:
            return
        H, W = self.golden.shape[:2]
        x, y, w, h = (float(v) for v in roi)
        w = max(8.0, min(float(W), w))
        h = max(8.0, min(float(H), h))
        x = max(0.0, min(W - w, x))
        y = max(0.0, min(H - h, y))
        c.roi = (round(x, 2), round(y, 2), round(w, 2), round(h, 2))
        c.pixel_x, c.pixel_y = x + w / 2.0, y + h / 2.0
        self.overrides[des] = {"roi": list(c.roi),
                               "pixel_x": c.pixel_x, "pixel_y": c.pixel_y}
        r = None
        if self.result:
            r = next((i for i in self.result.items if i.designator == des), None)
        self.board.update()
        self.panel.set_component(c, r)

    def _on_roi_edit_finished(self):
        self._save_overrides()
        self.results.log_line("ROI 框已更新并保存；右侧对比图与主视图使用同一 ROI。")

    def _save_overrides(self):
        if not self.model:
            return
        ov = project_dir(self.model) / "roi" / "overrides.json"
        ov.parent.mkdir(parents=True, exist_ok=True)
        ov.write_text(json.dumps(self.overrides, ensure_ascii=False, indent=2),
                      encoding="utf-8")

    def _refresh_current_component(self):
        des = getattr(self.panel.comp, "designator", None)
        if des:
            self._select_component(des)
        else:
            self.board.update()

    # ---------------- ROI 对齐 ----------------
    def _image_wh(self):
        if self.golden is None:
            return (3680, 2280)
        return (self.golden.shape[1], self.golden.shape[0])

    def _on_align_roi(self):
        if not self.db or self.golden is None:
            QMessageBox.information(self, "请先加载工程", "请先选择有标准图的 PCBA 型号")
            return
        menu = QMenu(self)
        a1 = menu.addAction("① 整体平移 / 尺寸调整…（把框对到丝印框）")
        a2 = menu.addAction("② 两点锚点对齐（在整板图拾取 2 个元件中心）")
        a3 = menu.addAction("③ 恢复标定默认（清除全部 ROI 修正）")
        act = menu.exec(self.btn_align.mapToGlobal(
            self.btn_align.rect().bottomLeft()))
        if act == a1:
            self._open_align_dialog()
        elif act == a2:
            self._start_anchor_pick()
        elif act == a3:
            self._reset_align()

    def _open_align_dialog(self):
        # 每次以「当前状态」为基准做增量调整，避免重复叠加旧参数
        self._align_base = roi_align.snapshot(self.db, self.side)
        dlg = RoiAlignDialog(0.0, 0.0, 1.0, self)
        dlg.changed.connect(self._preview_align)
        dlg.resetRequested.connect(lambda: self._preview_align(0.0, 0.0, 1.0))
        ok = dlg.exec()
        if ok == QDialog.Accepted:
            dx, dy, f = dlg.values()
            self._preview_align(dx, dy, f)
            self.overrides.update(
                roi_align.overrides_from(self.db, self._align_base, self.side))
            self._save_overrides()
            self._align_base = roi_align.snapshot(self.db, self.side)
            self.results.log_line(
                f"ROI 对齐已保存：平移 ({dx:+.1f}, {dy:+.1f})px、尺寸系数 {f:.2f}。"
                "仅显示层调整，仍需 ≥3 基准点正式标定。")
        else:
            roi_align.restore(self.db, self._align_base)
            self.board.update()
            self._refresh_current_component()
            self.results.log_line("已取消 ROI 对齐，检测框恢复调整前状态。")

    def _preview_align(self, dx, dy, factor):
        if not self._align_base:
            return
        roi_align.apply_simple(self.db, self._align_base, self.side,
                               dx, dy, factor, image_wh=self._image_wh())
        self.board.update()
        self._refresh_current_component()

    def _start_anchor_pick(self):
        self._align_base = roi_align.snapshot(self.db, self.side)
        self._anchor_pts = []
        self._anchor_active = True
        self.board.set_pick_mode(True)
        self.board.set_fiducials([])
        self.results.log_line(
            "【两点锚点对齐】① 先在左侧位号树（或整板框）选中一个位号；"
            "② 在整板图上点击该元件真实中心。请选两个相距较远的位号。"
            "第 2 个点落下去后自动拟合平移/旋转/缩放并应用。")

    def _on_anchor_picked(self, x, y):
        if not self._anchor_active:
            return
        comp = self.panel.comp
        if comp is None:
            self.results.log_line("⚠ 请先选中一个位号，再点击该元件在整板图上的真实中心。")
            return
        des = comp.designator
        if any(d == des for d, _, _ in self._anchor_pts):
            self.results.log_line("⚠ 请换一个相距较远的位号作为第 2 个锚点。")
            return
        base = self._align_base.get(des)
        if not base:
            self.results.log_line(f"⚠ 位号 {des} 不在当前检验面，请重新选择。")
            return
        _, nx, ny = base
        self._anchor_pts.append((des, (nx, ny), (float(x), float(y))))
        self.board.set_fiducials(
            [(f"A{i + 1}", a[0], a[1])
             for i, (_, _, a) in enumerate(self._anchor_pts)])
        self.results.log_line(
            f"锚点 {len(self._anchor_pts)}/2：{des} 标称 ({nx:.0f},{ny:.0f}) "
            f"→ 实点 ({x:.0f},{y:.0f})")
        if len(self._anchor_pts) >= 2:
            self._finish_anchor_pick()

    def _finish_anchor_pick(self):
        nom = [n for _, n, _ in self._anchor_pts]
        act = [a for _, _, a in self._anchor_pts]
        try:
            params = roi_align.fit_similarity(nom, act)
        except ValueError as e:
            self.results.log_line(f"锚点拟合失败：{e}；已保留已拾取点，可重新点选。")
            return
        scale, rot = params["scale"], params["rot_deg"]
        if not (0.70 <= scale <= 1.40) or abs(rot) > 25:
            self.results.log_line(
                f"⚠ 拟合出缩放 {scale:.3f}、旋转 {rot:.1f}°，超出合理范围，"
                "多半是锚点点到了别的元件；本次不应用，请重新拾取两个点。")
            return
        st = roi_align.apply_similarity(self.db, self._align_base, self.side,
                                        params, image_wh=self._image_wh())
        self.overrides.update(
            roi_align.overrides_from(self.db, self._align_base, self.side))
        self._save_overrides()
        self._align_base = roi_align.snapshot(self.db, self.side)
        self._anchor_active = False
        self.board.set_pick_mode(False)
        self.board.set_fiducials([])
        self.board.update()
        self._refresh_current_component()
        self.results.log_line(
            f"两点锚点对齐完成：{st['applied']} 项，缩放 {scale:.4f}、"
            f"旋转 {rot:.2f}°、平移 ({params['tx']:.1f},{params['ty']:.1f})px，"
            f"残差 {params['residual_max_px']}px。已保存。"
            "⚠ 仅显示层对齐，仍需 ≥3 基准点正式标定后方可放行。")

    def _reset_align(self):
        self.overrides = {}
        self._save_overrides()
        self._apply_calibration()
        self._align_base = roi_align.snapshot(self.db, self.side)
        self._align_vals = (0.0, 0.0, 1.0)
        self._last_refine = None
        self.btn_refine.setText("③ ROI 精修")
        self._anchor_active = False
        self.board.set_pick_mode(False)
        self.board.set_fiducials([])
        self.board.set_components(self._current_components())
        self.board.update()
        self._refresh_current_component()
        self.results.log_line("已清除全部 ROI 修正，检测框恢复为标定默认值。")

    # ---------------- 交互 ----------------
    def _on_tree_click(self, item, _col):
        d = item.data(0, Qt.UserRole)
        if d:
            self._select_component(d)

    def _select_component(self, des):
        if not self.db:
            return
        c = self.db.by_designator().get(des)
        if not c:
            return
        r = None
        if self.result:
            r = next((i for i in self.result.items if i.designator == des), None)
        self.board.set_selected(des)
        self.panel.set_component(c, r)

    def _on_side_changed(self, idx):
        self.side = "top" if idx == 0 else "bottom"
        if self.side == "bottom":
            f = self.project.get("files", {})
            if not f.get("reference_bottom_backlight"):
                self.results.log_line(
                    "⚠ 该型号没有背面标准图：背面 129 个元件只登记坐标，不参与视觉检验，"
                    "不得计入正面缺件。请在【项目管理】新建型号时补背面 BMP。")
        self.board.set_components(self._current_components())
        self._align_base = roi_align.snapshot(self.db, self.side)
        # 切换面时同步该面已导入的待检图（分面存储，互不覆盖）
        self._apply_active_image()
        self._update_import_status()
        # 检验结果是单面的，切到另一面时不能沿用旧面的判定框
        if self.result and self.result.side != self.side:
            self.board.set_results({})
            self.results.log_line("已切换检验面；上一次检验结果属于另一面，"
                                 "整板判定框已清空。")
        else:
            self.board.set_results({i.designator: i for i in self.result.items}
                                   if self.result else {})
        self._refresh_tree()
        self._update_status()

    def _on_project(self):
        dlg = ProjectDialog(self.model, self)
        if dlg.exec() == ProjectDialog.Accepted and dlg.selected_model:
            self._load_project(dlg.selected_model)

    def _on_calibration(self):
        if not self.model or self.golden is None:
            QMessageBox.information(self, "请先加载工程", "请先选择有标准图的 PCBA 型号")
            return
        dlg = CalibrationDialog(self.model, self.cal, self.golden,
                                (self.golden.shape[1], self.golden.shape[0]), self)
        dlg.imageReplaced.connect(self._on_calib_image_replaced)
        if dlg.exec() == CalibrationDialog.Accepted:
            cp = project_dir(self.model) / "calibration" / "calibration.json"
            self.cal = CalibrationSet.load(cp)
            self._apply_calibration()
            self._apply_overrides()
            self.board.set_components(self._current_components())
            self._refresh_tree()
            self._update_status()
            self.results.log_line("标定已更新，位号与 ROI 已按新变换重新映射。")

    def _on_calib_image_replaced(self, img):
        """预留：整图被替换时刷新主窗口（当前标定链不再摆正整图）。"""
        if img is None:
            return
        self.golden = img
        self.board.set_image(self.golden)
        self._apply_calibration()
        self.board.set_components(self._current_components())
        self.results.log_line("已载入摆正后的整图（本会话内有效，未覆盖工程原始 BMP）。")

    def _on_refine(self):
        if self.golden is None or not self.db:
            return
        from core.roi_refine import refine_rois, revert_refine
        if self._last_refine:
            n = revert_refine(self.db, self._last_refine["records"])
            self.overrides = {}
            self._last_refine = None
            self.btn_refine.setText("③ ROI 精修")
            self.results.log_line(f"已撤销上一次 ROI 精修（{n} 项）")
        else:
            self._last_refine = refine_rois(self.db, self.golden, self.side)
            self.overrides = {}
            for r in self._last_refine["records"]:
                if r["accepted"]:
                    c = self.db.by_designator()[r["designator"]]
                    self.overrides[r["designator"]] = {
                        "roi": list(c.roi), "pixel_x": c.pixel_x, "pixel_y": c.pixel_y}
            self.btn_refine.setText("↩ 撤销 ROI 精修")
            self.results.log_line(
                f"ROI 精修：检查 {self._last_refine['examined']} 项，"
                f"移动 {self._last_refine['moved']} 项（仅调整 ROI，不改标定矩阵）")
        self._save_overrides()
        self._align_base = roi_align.snapshot(self.db, self.side)
        self.board.set_components(self._current_components())
        self.board.update()
        self._refresh_current_component()

    def _import_for_side(self, side):
        if self.golden is None:
            QMessageBox.information(self, "请先加载标准图", "请先选择 PCBA 型号")
            return
        label = "正面" if side == "top" else "背面"
        p, _ = QFileDialog.getOpenFileName(
            self, f"导入{label}待检 PCBA 位图", self._last_img_dir,
            "位图 (*.bmp *.png *.jpg *.jpeg *.tif *.tiff)")
        if not p:
            return
        self._last_img_dir = str(Path(p).parent)   # 记住目录，下次导入更顺手
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            img = imread(p)
            if img is None:
                QMessageBox.warning(self, "读取失败", "无法读取该图片：" + p)
                return
            al = align_current(self.golden, img,
                               self.cfg["alignment"]["method_priority"],
                               self.cfg["alignment"]["ecc_max_iterations"],
                               self.cfg["alignment"]["ecc_termination_eps"])
            # 写入对应分面槽位（正面/背面互不覆盖）
            if side == "bottom":
                self.current_bottom, self.aligned_bottom = img, al["aligned_bgr"]
                self.current_path_bottom = p
            else:
                self.current_top, self.aligned_top = img, al["aligned_bgr"]
                self.current_path_top = p
            self.results.log_line(
                f"已导入{label}待检图 {Path(p).name}  {img.shape[1]}×{img.shape[0]}；"
                f"配准 {al['method']} 得分 {al['score']:.3f}：{al['note']}")
            if not al["ok"]:
                self.results.log_line("⚠ 自动配准未通过，检验结果仅供人工复核。")
            # 背面标准图缺失时给提示，避免误以为背面已具备视觉检验条件
            if side == "bottom" and not self.project.get("files", {}).get(
                    "reference_bottom_backlight"):
                self.results.log_line(
                    "⚠ 该型号没有背面标准图，背面元件仅登记坐标、不参与视觉检验，"
                    "导入的背面待检图仅作坐标演示。请在【项目管理】补背面 BMP。")
            # 导入后自动切到对应视图，所见即所导入
            self.cb_side.setCurrentIndex(1 if side == "bottom" else 0)
            self._apply_active_image()
            self._update_import_status()
        finally:
            QApplication.restoreOverrideCursor()

    def _on_run(self):
        if self.aligned is None:
            side_label = "正面" if self.side == "top" else "背面"
            QMessageBox.information(
                self, "请先导入待检图",
                f"当前『{side_label}』尚未导入待检图，\n"
                f"请点击顶部【④ 导入{side_label}待检图】后再运行检验。")
            return
        if not self.cal or not self.cal.side(self.side).transform:
            QMessageBox.warning(self, "尚未标定",
                                "该面还没有 CAD→像素变换，请先在【坐标标定】采集 ≥3 个基准点。")
            return
        # 配准不合格硬拦截：残差超过 reject 阈值的标定不可用于自动检验
        cal = self.cal.side(self.side)
        cal_status = (cal.evaluation or {}).get("status")
        if cal_status == "REJECT":
            QMessageBox.critical(self, "配准不合格，已拦截",
                                 "当前标定残差超过 reject 阈值（REJECT），坐标不可用，"
                                 "禁止自动检验。\n请回到【② 坐标标定】重新采集 ≥3 个不共线"
                                 "的基准点（建议 ≥4 个并查看 LOOCV 留一残差）后再次拟合。")
            return
        # 标定未验证：强制人工确认，结果不可直接作为放行依据
        if not cal.verified and not self.auto_confirm:
            ans = QMessageBox.warning(
                self, "标定未验证，请确认",
                "当前标定为参考值（未经 ≥3 基准点验证），检测框/位置可能与板上元件明显错位，"
                "本次检验结果仅用于坐标映射演示，不可作为放行依据。\n\n是否仍要继续运行自动检验？",
                QMessageBox.Yes | QMessageBox.No)
            if ans != QMessageBox.Yes:
                return
        f = self.project.get("files", {})
        ref_key = ("reference_bottom_backlight" if self.side == "bottom"
                   else "reference_top_backlight")
        if not f.get(ref_key):
            QMessageBox.warning(
                self, "缺少该面标准图",
                "背面尚无标准板 BMP，背面元件只登记坐标、不参与视觉检验；"
                "请在【项目管理】新建型号时补背面图并单独标定。")
            return
        # 确保右侧「当前待检切片」跟随本次参与判定的已配准图
        self.panel.set_images(self.golden, self.aligned)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            out = REPORTS_DIR / f"{self.model}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            self.result = run_inspection(
                self.golden, self.aligned, self.db, self.cal, self.side,
                book=self.book, cfg=self.cfg, rules=self.rules,
                out_dir=str(out), auto_align=False,
                current_path=getattr(self, "current_path", ""),
                golden_path=str(absolute_path(f.get(ref_key, ""))),
                image_wh=(self.golden.shape[1], self.golden.shape[0]),
                light=self.cfg["image"]["default_light"],
                scope=self.project.get("inspection_scope"),
                save_crops=True)
            self.results.set_results(self.result)
            self.board.set_results({i.designator: i for i in self.result.items})
            self.board.update()
            self.results.log_line(
                "检验完成：" + self.results.stats.text())
            if not self.result.calibration_verified:
                self.results.log_line(
                    "⚠ 当前为参考标定（未经 ≥3 基准点验证），本结果仅用于坐标映射演示，"
                    "不可作为放行依据。")
            self._select_component(self.result.items[0].designator)
        except Exception as e:
            self.results.log_line("检验失败：\n" + traceback.format_exc())
            QMessageBox.critical(self, "检验失败", f"{type(e).__name__}: {e}")
        finally:
            QApplication.restoreOverrideCursor()

    def _on_light_changed(self, idx):
        light = "backlight" if idx == 0 else "surface"
        self.cfg["image"]["default_light"] = light
        self._update_status()
        self.results.log_line(
            f"检测通道已切换为「{'背光' if light == 'backlight' else '表面光'}」；"
            "下次【运行检验】生效。背光看轮廓/漏件，表面光看丝印/极性；"
            "若当前标准图为背光而切到表面光，请配套提供表面光标准图以获得可靠结果。")

    def _on_export(self):
        if self.result is None:
            QMessageBox.information(self, "暂无结果", "请先运行检验")
            return
        try:
            files = export_bundle(self.result, golden_bgr=self.golden,
                                  out_dir=self.result.out_dir)
            self.inspection_id = files.get("inspection_id")
            self.results.log_line("报告已导出：")
            for k, v in files.items():
                self.results.log_line(f"  {k}: {v}")
            try:
                from core.database import InspectionDB
                d = InspectionDB()
                self.results.refresh_history(d.list_inspections())
                d.close()
            except Exception:
                pass
            QMessageBox.information(self, "导出完成",
                                    f"报告目录：\n{self.result.out_dir}")
        except Exception as e:
            self.results.log_line("导出失败：\n" + traceback.format_exc())
            QMessageBox.critical(self, "导出失败", f"{type(e).__name__}: {e}")

    def _on_simulation(self):
        if self.golden is None or not self.db:
            QMessageBox.information(self, "请先加载工程", "请先选择 PCBA 型号")
            return
        kinds = ["漏件（删除当前位号元件）", "偏移 0.10mm", "偏移 0.20mm",
                 "偏移 0.30mm", "旋转 90°", "错件（换成另一位号外观）"]
        kind, ok = QInputDialog.getItem(self, "缺陷模拟（POC 验证）",
                                        "选择要模拟的缺陷：", kinds, 0, False)
        if not ok:
            return
        des = ""
        sel = next((i.text(0) for i in self.tree.selectedItems()
                    if i.data(0, Qt.UserRole)), "")
        if sel:
            des = sel
        else:
            des, ok2 = QInputDialog.getText(self, "位号", "输入要模拟的位号：", text="C5")
            if not ok2 or not des.strip():
                return
            des = des.strip()
        c = self.db.by_designator().get(des)
        if not c:
            QMessageBox.warning(self, "位号不存在", f"找不到 {des}")
            return
        base = self.golden.copy()
        idx = self.db.by_designator()
        if kind.startswith("漏件"):
            cur = sim.apply_missing(base, c)
        elif kind.startswith("旋转"):
            cur = sim.apply_rotation(base, c, 90)
        elif kind.startswith("错件"):
            donor = next((x for x in idx.values()
                          if x.designator != des and x.side == self.side
                          and x.family == c.family), None)
            cur = sim.apply_wrong_part(base, c, donor) if donor else base
        else:
            mm = float(kind.split()[1].replace("mm", ""))
            # 用当前面标定矩阵的真实像素比例换算偏移像素，替换默认 (16.69, 16.69)
            sx, sy = 16.69, 16.69
            cal = self.cal.side(self.side) if self.cal else None
            if cal and cal.transform:
                t = AffineTransform.from_dict(cal.transform)
                sx, sy = t.scale_px_per_mm()
            cur = sim.apply_offset(base, c, dx_mm=mm, px_per_mm=(sx, sy))
        self.current = cur
        self.aligned = cur
        self.current_path = f"[模拟] {kind} @ {des}"
        if self.side == "bottom":
            self.current_bottom, self.aligned_bottom = cur, cur
            self.current_path_bottom = self.current_path
        else:
            self.current_top, self.aligned_top = cur, cur
            self.current_path_top = self.current_path
        self.panel.set_images(self.golden, self.aligned)
        self._update_import_status()
        self.results.log_line(f"已生成模拟样本：{des} / {kind}；请点【⑤ 运行检验】验证检出。")

    def _on_review(self, des, decision):
        if self.inspection_id is None:
            self.results.log_line(f"人工复核 {des} → {decision}（尚未导出/落库，仅本地记录）")
            return
        try:
            from core.database import InspectionDB
            d = InspectionDB()
            d.add_review(self.inspection_id, des, "OP001", decision,
                         note="界面人工复核")
            d.close()
            self.results.log_line(f"人工复核已入库：{des} → {decision}")
        except Exception as e:
            self.results.log_line(f"复核入库失败：{e}")

    def _on_help(self):
        lines = ["【首版能力边界 — 请务必阅读】", ""]
        lines += [f"{i + 1}. {n}" for i, n in
                  enumerate(self.rules.get("capability_boundary", []))]
        lines += [
            "", "【坐标标定】",
            "Level 1：VMS 实测视场长宽 → px/mm；Level 2：≥3 个不共线基准点 → "
            "CAD(mm)→BMP(px) 仿射变换，输出逐点残差。",
            "出厂 OTM500 带的是历史粗标定参考值，未经基准点验证，界面已醒目标注。",
            "背面 BottomLayer 必须独立标定；镜像方向需实测定位孔确认。",
            "", "【三级判定】",
            "PASS < 0.8×公差；0.8~1.2×公差或置信度不足 → REVIEW；"
            "> 1.2×公差 → FAIL；基准未见元件 / 无背面图 → SKIP（不计异常）。",
            "", "【检测框错位与 ROI 对齐】",
            "出厂 OTM500 的参考标定未经基准点验证，检测框可能与元件/白色丝印框明显错位。",
            "实测偏移方向随区域变化（线性拟合 R²≈0.03~0.05），CAD 点密度图与"
            "图像元件密度图的相位相关响应仅 0.0078，不存在可信的整体平移峰，"
            "所以软件不会擅自套用一个全局平移。",
            "可用【ROI 对齐】：① 整体平移 + 尺寸系数（把框调到丝印框大小）；"
            "② 两点锚点（选中位号后点图上元件真实中心，拟合平移/旋转/缩放）；"
            "③ 勾选【编辑 ROI 框】后，框内拖动移动、拖右下角黄块改尺寸。",
            "正式放行前仍须用【② 坐标标定】采集 ≥3 个不共线定位孔基准点。",
            "", "【公差来源】",
            self.rules["meta"]["warning"],
        ]
        QMessageBox.information(self, "能力边界与使用说明", "\n".join(lines))
