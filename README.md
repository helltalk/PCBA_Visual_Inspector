# PCBA Visual Inspector v3 (0.1.0)

离线运行的 PCBA 来料视觉检验软件（POC 0.1 + 0.2 + 0.3）。**独立工程，与同目录下 `pcba_iqc/` 完全隔离**，不共享代码、不读写对方数据。

按既定技术路线：**方案三（传统视觉 + AI 混合）作为长期架构，第一阶段只落地方案一的核心能力** —— 计量坐标标定 + BOM/Pick&Place 规则引擎 + OpenCV，不使用深度学习模型、不需要 GPU、不联网、不调用任何云端 API。

---

## 1. 已实现什么

| 层次 | 能力 |
| --- | --- |
| 数据解析 | BOM（XLS/XLSX/CSV，按文件魔数识别真实格式）、Altium Pick & Place（跳过元数据定位表头、mil→mm、Top/Bottom 分层、角度归一化）、BOM×坐标交叉核对 |
| 坐标标定 | 两级标定：① VMS 像素/mm 比例（视场实测长宽或两段已知距离）② ≥3 个不共线基准点拟合 CAD(mm)→BMP(px) 仿射变换，输出逐点残差 RMS/max、旋转/镜像/剪切解释、两级一致性警告；正反面独立参数；标定版本与 SHA-256 追溯 |
| 整板显示 | 3680×2280 原图缩放 / 拖动 / 每次 90° 旋转，440 个正面位号叠加标注，点击位号联动右侧属性与局部放大图；缺陷位号红框、待复核黄框 |
| **三视图联动**（本次新增） | 整板主视图的放大/缩小/旋转实时同步到右侧 Golden 与当前两张局部对比图，双向联动；共用「相对适应窗口」倍率，切换位号保持倍率/角度，换图/换型号复位；可一键关闭同步各自独立；判定 ROI 细框每次实时重绘，放大到 20× 也不会糊成色块 |
| 元件 ROI | 封装库（54 种真实封装）+ 封装名尺寸代码解析 → 本体尺寸 mm → 像素 ROI；默认尺寸系数 1.25（与板上白色丝印轮廓框相当）；rot 90/270 交换宽高；逐元件自动精修与人工修正（持久化、可撤销） |
| **ROI 对齐**（本次新增） | 【ROI 对齐】菜单：① 整体平移 + 尺寸系数（实时预览、可取消）；② 两点锚点拟合平移/旋转/缩放（带跨度与共线性护栏）；③ 恢复标定默认。勾选【编辑 ROI 框】后可在整板图上直接拖动框移动、拖右下角黄块改尺寸，右侧两张对比图实时同步 |
| 检验判定 | 漏件、位置偏移（ΔX/ΔY/综合 mm）、旋转角度，三级 PASS / REVIEW / FAIL + SKIP；基准未见元件护栏；公差按封装族分级，单位统一 mm / ° |
| 结果输出 | Excel（4 工作表）、CSV、PDF、缺陷标注图、检验结果 JSON；SQLite 保存项目/标定/检验/结果/人工复核记录 |
| POC 验证 | 内置缺陷样本模拟（漏件 / 0.10~0.30mm 偏移 / 90° 旋转 / 错件），可直接验证检出与误判 |

未实现（按阶段规划，不是遗漏）：YOLO/ONNX 元件识别、丝印型号 OCR、**Pin1 丝印 / 字符极性的绝对方向判定**（已实现「与标准图方向一致性」的有极性件反向自动判退，但读不出丝印字符，绝对极性仍需丝印图或 CAD 极性数据确认）、焊点缺陷判定、批量检验、背面检验（需用户提供背面 BMP）。

---

## 2. 出厂示例工程（真实数据）

`projects/OTM500/`：

- `bom/1.xlsx` —— **实际是 Excel 97-2003 (.xls)，扩展名写成了 .xlsx**，软件按魔数自动识别；137 物料行 / 569 个位号。
- `coordinates/Pick Place for Data acquisition.csv` —— Altium 导出，单位 mil，569 条坐标。
- `reference/top_backlight.bmp` —— 3680×2280 RGB 整板图。
- `components.json` / `calibration/calibration.json` / `project.json` —— 统一元件档案、标定参数、项目追溯信息。

解析结果：**569 / 569 位号完全匹配，0 缺失 / 0 多余 / 0 重复；TopLayer 440、BottomLayer 129**。

### 两个必须知道的事实

1. **这张样例图是彩色表面光图**（可见绿阻焊、白丝印、银焊盘），不是纯背光轮廓图。实测本体检测在表面光通道命中 75/120，背光通道仅 29/120，因此软件默认按 `surface` 通道处理。你确认设备可切换背光；切换后应另存通道参数并重新标定。
2. **标定已由四安装孔重算并通过验证**（`verified=true`，含旋转 -2.4174°、`17.069 px/mm`、RMS 0.079px），CAD 孔位来自 `Data acquisition.TXT`（Excellon T14 Φ3.5mm）。历史出厂示例标定（`rotation_deg=0`、`16.69 px/mm`、`UNVERIFIED`）已备份为 `calibration_pre_4hole_*.json.bak`，不要再使用。

   > 若换型号或重拍标准图，请走【② 坐标标定】：🔍自动检测四孔 → 📂导入机械层/钻孔文件 → ↻一键标定 → 保存。判定链 v0.2 的双通道基准护栏已消除「基准 ROI 未见完整元件」造成的批量 SKIP（真实板实测 121 → 0），详见 `docs/缺陷判定标准.md`。

> **该偏差不是全局平移，也不能靠自动平移修好。** 实测：
> - 邻域最佳窗口偏移方向随图幅位置变化（3×3 网格 dy 上排 −6~−32、下排 +22~+57），dx/dy 对 (x,y) 的线性拟合 R² 仅 0.03~0.05；
> - CAD 点密度图与图像元件密度图的 `phaseCorrelate` 响应仅 **0.0078**，`matchTemplate` 最高 NCC 仅 **0.0649** 且前 5 个峰几乎等高，**不存在可信的整体平移峰**。
>
> 因此软件**不会擅自套用一个全局平移**（那样只会把一部分框对齐、把另一部分推得更偏）。位置层给的是「两点锚点拟合 + 整体平移 + 尺寸系数 + 逐框拖拽」，尺寸层把默认 `margin_ratio` 从 1.6 收紧到 **1.25**（与白色丝印框相当），并让主视图红框与右侧细框严格共用同一个 ROI 数据。正式放行仍必须用 ≥3 基准点重新标定。

---

## 3. 使用流程

1. 双击 `dist/PCBA_Visual_Inspector_v3/PCBA_Visual_Inspector.exe`（首次启动会把出厂示例工程复制到 exe 同目录 `projects/`，约 33MB）。
2. **① 项目管理**：确认已选中 OTM500，或新建型号并导入 BMP / BOM / Pick&Place。新工程不会臆造标定，必须继续下一步。
3. **② 坐标标定**（已简化为单页面，四安装孔一键标定为主线）：
   - **最简路径（整板歪斜 / 明显不正时首选）**：标定向导打开即停在「四安装孔一键标定」区，全程无需手敲坐标：
     1. 点 **🔍 自动检测四安装孔** → 四角的圆心像素坐标自动填入四孔表（五步稳健识别，抗电解电容/过孔/fiducial 误判）。
     2. 点 **📂 导入安装孔 CAD 坐标** → 选择机械层 / 坐标表 / NC 钻孔文件（支持 CSV/TSV/TXT 坐标表、**Excellon 钻孔 `.TXT`**、DXF 板框、Gerber 机械层，按扩展名+内容自动判别；钻孔文件会自动从全部孔中挑出 4 个最大直径的安装孔），四孔的 CAD X/Y 自动填入并存入工程（下次免导入）。
     3. 点 **↻ 一键标定** → 四孔像素与 CAD 孔做 4!=24 全排列匹配，用「镜像方向 + 小角度歪斜」两级约束排除矩形对称性伪解，拟合含旋转的仿射；点【保存标定参数】后主窗口自动重建全部 ROI。结果 RMS / 最大残差 / 旋转角一目了然。
     > **不再旋转原始标准图**：含旋转的仿射本身就能把 CAD 坐标映射到歪斜的图上。若预先 `warpAffine` 摆正，标定会绑定「摆正图坐标系」，而工程标准图文件仍是原图，重启加载后必然再次错位。
     > 文件里找不到机械层时，也可点 **🖱 鼠标拾取四孔** 人工指定；CAD 坐标填错可在表中直接改。
   - **手动兜底（四孔不可用 / 特殊板）**：展开「高级」区，可做 Level 1 像素/mm 比例（视场实测长宽或两段已知距离）、≥3 不共线基准点配准、一致性检查；背面镜像须用实测定位孔验证。
   - 保存后位号与 ROI 自动按新变换重新映射。
4. **③ ROI 精修**（可选）：逐元件在 ±36px 邻域内把 ROI 对准本体；可一键撤销。该操作只移动 ROI，不改 CAD 坐标、标定矩阵与判定规则。
   > **若检测框与板上元件/白色丝印框明显错位**（出厂未验证标定会出现）：点【ROI 对齐】→ ① 整体平移 + 尺寸系数（实时预览，把框调到丝印框大小）；② 或【两点锚点对齐】，先在位号树选中一个位号、再在整板图上点击该元件真实中心，用两个相距较远的位号拟合平移/旋转/缩放；也可勾选【编辑 ROI 框】直接拖动框移动、拖右下角黄块改尺寸。改动自动存入 `roi/overrides.json`，菜单③ 可恢复默认。
   >
   > 整板主视图放大/缩小/旋转时，右侧「标准首件 / 当前待检」两张局部对比图会按同一倍率与角度同步变化；在右侧任一图上滚轮缩放也会反向联动主视图。判定 ROI 细框实时重绘，不烧进位图。
5. **④ 导入正面/背面待检图**（两个独立按钮，青蓝=正面、琥珀=背面）→ 选图后自动 ECC/ORB 配准到标准图坐标系，并**自动切到对应视图**；正面与背面的待检图分面存储、互不覆盖，顶部状态条实时显示「正面/背面待检图 已导入/未导入」。导入时记住上次目录，下次更快。背面若无标准 BMP 会提示「仅登记坐标、不参与视觉检验」。
6. **⑤ 运行检验** → 下方结果表、整板缺陷框、右侧局部对比图同步更新；点击结果行可定位位号。需注意：运行的是「当前视图所在面」的待检图，若提示未导入，请先点对应面的 ④ 按钮。
7. **⑥ 导出报告** → Excel / CSV / PDF / 缺陷标注图 / JSON，并写入 SQLite 历史记录；右侧可对单个位号做人工复核。

【缺陷模拟】按钮可生成漏件/偏移/旋转/错件样本，直接跑一次检验验证算法行为。

---

## 4. 实测验证结果（合成样本，不是量产检出率）

| 样本 | 结果 |
| --- | --- |
| 标准图自身作为待检图（440 项，`--selftest`） | `SELFTEST: PASS`，`calibration_verified=True`，零误报 |
| **真实板回放**：标准图=`0010正面.bmp`，待检图=`0016正面.bmp`（440 项，v0.2） | **PASS 406 / REVIEW 24 / FAIL 10 / SKIP 0**（修复前 PASS 186 / REVIEW 64 / FAIL 69 / SKIP 121） |
| **同一真实板回放（v0.3，OTM500 工程）** | **PASS 405 / REVIEW 34 / FAIL 1 / SKIP 0**；`offset_outlier_floor_mm=0.386`（高置信样本 p99=0.351） |
| **同一真实板回放（v0.3，Otm600 工程）** | **PASS 403 / REVIEW 36 / FAIL 1 / SKIP 0**；R99 由「漏件」改判「方向异常（疑似焊反）」 |
| **同一真实板回放（v0.4 推荐口径，OTM500）** | **PASS 429 / REVIEW 10 / FAIL 1 / SKIP 0**；IC 类四项全检、电阻电容只查缺件，未启用通道的观测值留备注 |
| **同一真实板回放（v0.4 推荐口径，Otm600 用户工程）** | **PASS 430 / REVIEW 9 / FAIL 1 / SKIP 0**（全检 403 / 36 / 1 / 0）；314 个阻容位号 REVIEW/FAIL 清零，IC 仍四项全检，`P7` 仍是唯一异常 |
| **同一真实板回放（v0.5 / P1 全检，OTM500）** | **PASS 406 / REVIEW 34 / FAIL 0 / SKIP 0**（P1 关闭 404/35/1/0）；48 项取得焊盘判据权威，U46 `FAIL→PASS`、U42 `REVIEW→PASS`，无新增 FAIL；报表样例 `reports/Altium输出目录评估_20261110/P1报表样例_20261110/` |
| 模拟漏件 C5、C8 | 两项均判 `✗ 漏件`，相邻未改动位号保持 PASS；v0.3 加方向不变在位证据后仍检出 |
| 推荐口径下合成漏件 R2（电阻，只启用缺件） | 仍判 `✗ 漏件`；R99 焊反不判漏件；见 `tests/test_inspection_scope.py` |
| 分级偏移 0.05 / 0.10 / 0.20 / 0.30 / 0.50 mm | PASS / PASS / PASS / FAIL / FAIL（v0.2 能力护栏口径） |
| 合成 180° 焊反 0603 + 真实 R99 切片 | 判「元件在位 + 方向异常」，绝不判漏件；见 `tests/test_orientation_and_offset.py` |
| 对称片式 90° 错向 | 整板低倍率图轮廓近似、角度区分度不足，属能力边界，需高倍率表面光或人工复核 |

### 能力边界（软件内【能力边界说明】按钮同款）

- **像素分辨力硬限制**：当前四孔标定 S≈17.07 px/mm，**1 px ≈ 0.0586 mm**，因此 0.05 mm 级位移无法由低倍率整板图可靠分辨；要验证 0.02/0.05 mm 级精度必须改用局部高倍率成像。0.20mm 只测出 0.18mm 就是像素量化所致，不是算法错误。
- 二维顶视图**不能**判定 BGA 底部焊点、隐藏焊点、内部虚焊，需 X-Ray。
- 背光图只给外轮廓，**不能**判定少锡/连锡/虚焊等焊点缺陷；丝印型号文字需表面光 + OCR，首版不做型号级核验。
- `config/inspection_rules.json` 里的公差是**工程验证用假设值**，必须由焊盘尺寸、封装数据手册、贴装工艺与质量规范重新制定。
- 无背面 BMP 时，129 个 BottomLayer 元件只登记坐标、不参与视觉检验、不计入正面缺件。
- 投影仪示值误差 ≠ BMP 图像测量精度 ≠ 整机检验不确定度，三者需分别验证。

---

## 5. 目录结构

```
PCBA_Visual_Inspector/
├── main.py                    入口 + --selftest
├── config/
│   ├── system_config.json     系统参数（标定/配准/ROI/通道）
│   ├── inspection_rules.json  封装级 mm/° 公差、三级判定、能力边界
│   └── footprint_library.json 封装→本体尺寸 mm 参考库
├── core/
│   ├── paths.py              冻结/源码路径、出厂资源 vs 用户数据、SHA-256
│   ├── bom_parser.py / pickplace_parser.py / component_db.py
│   ├── coordinate_transform.py / image_registration.py
│   ├── roi_generator.py / roi_refine.py / roi_align.py / simulation.py
│   ├── inspection_engine.py / report.py / database.py / imutil.py
├── vision/                    预处理 / 本体 / 缺件 / 偏移 / 旋转 / 模板匹配
├── gui/                       board_view / compare_view / main_window /
│                              component_panel / roi_align_dialog /
│                              result_panel / calibration_dialog / project_dialog
├── projects/OTM500/            出厂示例工程（用户数据）
├── reports/ / database/        运行时生成
├── tests/                      6 组回归测试
└── build/pcba_visual_inspector_v3.spec
```

---

## 6. 构建与测试

```bash
python -m PyInstaller build/pcba_visual_inspector_v3.spec --noconfirm
python main.py --selftest
QT_QPA_PLATFORM=offscreen python tests/test_parsers.py
QT_QPA_PLATFORM=offscreen python tests/test_calibration.py
QT_QPA_PLATFORM=offscreen python tests/test_inspection.py
QT_QPA_PLATFORM=offscreen python tests/test_gui.py
QT_QPA_PLATFORM=offscreen python tests/test_sync_view.py
QT_QPA_PLATFORM=offscreen python tests/test_roi_align.py
```

交付为 onedir：**必须连同 `_internal\` 整个文件夹一起拷贝**，不能只拷 exe。用户数据（projects / reports / database / calibration / roi）都在 exe 同目录，可整体搬迁；登记里存相对文件名而非绝对路径。

依赖：Python 3.11+ / PySide6 / OpenCV / NumPy / openpyxl / xlrd / Pillow / reportlab / PyInstaller；`scipy`、`pandas`、OCR 权重均非必需。

---

## 7. 版本变更

### v3（本交付）
在 v2（三视图同步缩放/旋转 + ROI 对齐与框编辑）基础上，集成 7 项缺陷修复与功能增强：
- **交叉核对 Bug 修复**：修正 `bom_only`/`pnp_only` 差集写反；修正 `minor_format_diff` 永远为 0 的死代码。
- **安装孔自动寻心 + 4 点留一验证**：`FiducialPicker` 点击安装孔时局部圆孔轮廓检测 + `cv2.fitEllipse` 圆心拟合；`evaluate()` 在 ≥4 点时输出逐点留一交叉验证（LOOCV）残差。
- **配准不合格硬拦截**：`_on_run()` 中标定状态 `REJECT` 禁止运行；`verified=False` 时弹窗强制确认。
- **缺陷模拟像素比例修正**：`sim.apply_offset()` 传入当前标定矩阵真实 `(sx, sy)`，替换硬编码 `(16.69, 16.69)`。
- **亚像素位置偏移检测**：`matchTemplate` 峰值 3×3 邻域二维抛物线插值，保留浮点 `dx_px/dy_px`，结合最小外接矩形中心，位移分辨力优于 0.02 mm。
- **细角度旋转检测 + 对称元件修复**：正交角度匹配后读取 `fine_range_deg`（±8°）做细角度 NCC 搜索；去掉 `inspection_engine` 中错误的 `and c.symmetry_deg == 0` 限制。
- **漏件焊盘容忍度放宽 + 双光源切换**：`body_absent_ratio` 按基准本体占比抬升阈值，避免裸露焊盘误杀；主界面工具栏新增「背光 / 表面光」通道切换。

- **四安装孔自动 XY 校准（五步稳健识别）**：`vision/hole_detection.py` 实现四角分区搜索 + 背光/表面光自适应分割 + 物理尺寸/圆度/凸度/轴比三级过滤 + **全局矩形拓扑组合优选** + 抗毛刺亚像素椭圆拟合（掩膜质心复核）+ 四孔编号与矩形自检。组合优选替代了早期「每角各挑一个 + 孔径一致性」策略——后者在真实板上会把左上/左下角选成 fiducial 和大焊盘（OTM500 实测）；新策略枚举四角全部候选，用对角线中点重合 / 对边平行等长 / CAD 宽高比打分，实测对边倾角差 0.0002°、对角线差 0.87px。单孔圆心精度约 0.1~0.2px。

- **ROI 框吸附到真实元件（解决「框对不上」）**：`run_inspection` 在位置检测有效且置信度≥0.5（且非漏件）时，将 `c.pixel_x/y` 与 `c.roi` 回写到检测到的真实元件中心，使主视图显示框直接吸附在元件本体上（`board_view` 据此重绘）。回写只影响显示与报告 ROI，判定结论仍基于相对标称位置的偏移 dx/dy，不受影响。
- **小器件自适应 ROI + 放大检测搜索窗**：`roi.margin_ratio` 1.25→1.4，并新增 `small_margin_ratio=1.5`/`small_body_mm_max=2.0mm`——本体最大边 ≤2.0mm 的电阻电容等小器件用更宽松框倍率，抵消同样的像素级标定偏差对小框的相对影响；`inspection_rules.json` 的 `missing.search_margin_ratio` 0.75→1.0，使位置/漏件检测窗口更大，足以覆盖标定偏差导致的中等偏移（约 20px）。
- **坐标标定精简为单页面 + 四安装孔一键标定**：原三级页签（Level1/Level2/一致性）收敛为「四安装孔一键标定」主线 + 可折叠「高级（手动兜底）」。`core/mounting_hole_import.py` 从机械层 / 坐标表 / **Excellon 钻孔**导入四安装孔 CAD 坐标（CSV/TSV/TXT 坐标表、DXF CIRCLE、Gerber 圆闪孔、NC 钻孔 `TnC` 刀具，按扩展名+内容自动判别；钻孔文件自动挑 4 个最大直径孔），存入 `projects/<型号>/calibration/mounting_holes.json`。`match_and_fit_four_holes()` 做 4!=24 全排列匹配，对排序完全容错；**但不能只取最小残差**——矩形四孔有 8 个近零残差等价解（-92°/-2°/87°/177° × 镜像/非镜像），实测会选到把整板上下颠倒或转 87° 的错解，故新增 `expect_mirrored` 镜像先验 + 45° 小角度约束唯一确定物理正解。向导三步（🔍检测 → 📂导入 → ↻一键标定 → 保存）即可完成，无需手敲坐标。

- **判定链 v0.2：消除「大量跳过 / 待复核」（真实板实测）**：① `vision/component_detection.py` 基准护栏改为「强暗/亮轮廓 OR 中心纹理+异色 OR 中心边缘密度」双通道，修复表面光 0603 与深色 QFN 被误判「基准图没元件」→ **SKIP 121 → 0**；② `vision/missing_detection.py` 要求基准本体证据 `body_min_valid=0.02` 才允许判漏件，`found_ncc_min` 0.75→0.60，消除 9 个假漏件；③ `vision/position_detection.py` 只在名义位置 ±`max_search_px`=14px 内匹配模板，消除电解电容/连接器错锁相邻同类件造成的 8~11mm 假偏移；④ `core/inspection_engine.py` 引入**测量能力护栏**：`U = noise_floor_px / S ≈ 0.211mm`（1px≈0.0586mm，实测 σ≈1.3~1.6px），PASS 阈值 `max(0.8×tol, U)`、FAIL 阈值 `max(1.2×tol, 1.2×U)` 且置信度 ≥0.65，>1.0mm 的位移只转 REVIEW；角度「区分度不足」改记 `notes` 不再污染每条判定依据。规格公差本身未改，`three_level.capability_guard=false` 可回到严格口径。详见 `docs/缺陷判定标准.md` 与回归 `tests/test_judgment_noise.py`（含整板回放，Q: 盘不可用时自动跳过）。

- **修正「ROI 大面积对不上」根因（OTM500 实测）**：出厂示例标定是退化标定（`rotation_deg=0`、纯缩放+Y 镜像、`16.69 px/mm`、`UNVERIFIED`），而真实整板有 **-2.417° 倾斜**、比例应为 **17.069 px/mm**。旧参数把 CAD 四孔映射偏差平均 89.9px，440 个正面元件中心只有 81.1% 落在元件本体区；用四安装孔重算含旋转仿射后四孔残差 0.079px、命中率 **100%**。已备份旧标定并写入 `projects/OTM500/calibration/calibration.json`（`verified=true`）。回归测试 `tests/test_four_hole_calib.py` 增加真实整板闭环，锁死误检与镜像错解两类退化。

- **判定链 v0.3：纠正「焊反被判漏件」与「无明显差异却判偏移」**（用户截图实证）：① 新增 `vision/orientation_detection.py`，把 Golden 中心模板做 0/90/180/270 + 镜像变体，在名义位置 ±8px 内分别做 NCC；`vision/missing_detection.py` 融合「0° 邻域 NCC / 方向不变 NCC / 中心纹理+边缘密度」三路在位证据，**任一成立即绝不判漏件**。真实 R99（0603 180° 焊反）：0° NCC 0.47、180° NCC 0.67、强通道本体占比 0.029→0.000，但中心纹理 0.758→0.628、边缘 0.360→0.380 → 改判「方向异常（疑似焊反）」转人工复核。② 引擎新增第三种状态，对称片式 180° 与有极性件反向分别按 `orientation.symmetric_180_accept` / `polar_reverse_policy` 配置（v0.3 默认都只转人工复核；**v0.4 增补已把有极性件改为「证据充分时自动判退」，对称件口径未变**）。③ 位置偏移加**跨板重复性离群闸门**：用本次检验全部高置信样本的位移分布 `p99×1.10` 自适应设下限（实测 0.386mm），未超下限的 0.28~0.37mm 表观位移改判 PASS 并留观察备注；9 个「看不出差异」的假偏移被消除，唯一 0.94mm 的 P7 仍保留。④ `summary` 新增 `offset_outlier_floor_mm / offset_scatter_p99_mm`，`capability_notes` 写明阈值来源。回归见 `tests/test_orientation_and_offset.py`，标准表格见 `docs/缺陷判定标准.md` 表 3A。

- **档案级检验项目口径 v0.4（2026-11-09）**：每个工程的 `project.json["inspection_scope"]` 独立配置「按器件类别检哪些项目」，与全局 `inspection_rules.json` 解耦。① 新增 `core/inspection_scope.py`：按位号字母段精确分组（U=IC、R=电阻、C=电容、L=电感、D/Q=分立半导体、P/J/CN=连接器、Y/Z/F=其他），四项检验 `missing / offset / rotation / orientation`，三套模板（全检 / 推荐：IC 全检+阻容只查缺件 / 仅缺件）；老档案无该字段自动退回四项全检。② `gui/scope_editor.py` + `gui/project_dialog.py`：新建型号页签可直接勾选或套模板，已有型号在「选择已有型号」页签点【检验项目设置】随时改，保存后下次运行检验生效。③ `core/inspection_engine.py`：未启用的通道**照常测量但不参与判定**，观测值写 `notes`；置信度总闸与离群统计只作用于启用 `offset` 的位号；方向变体 NCC 始终计算（它是「元件在位」证据，关掉会复活 R99 假漏件）。④ 报告 CSV/XLSX/PDF 增加「器件类别 / 检验项目」列，`summary` 与 `capability_notes` 写明口径，JSON 保存完整契约供追溯。真实板回放：全检 405/34/1/0 → 推荐口径 **429/10/1/0**；合成 R2 漏件在「只查缺件」下仍判 FAIL。回归 `tests/test_inspection_scope.py`，口径表见 `docs/缺陷判定标准.md` 表 9。

- **有极性件反向自动判退 v0.4 增补（2026-11-10，规则版本 `rules-0.4.0`）**：① 新增 `core/polarity.py` 三态极性分类（polar / nonpolar / unknown），按位号字母段精确匹配 → 封装/型号关键字 → 封装族 `symmetry_deg` 依次判定；修掉「封装库未命中的 IC 因 `defaults.symmetry_deg=180` 被当成对称件」的漏洞，并支持 `polarity.overrides` 按位号/前缀强制指定（理由写进报告备注）。② `orientation.polar_reverse_policy` 默认 `review` → **`fail`**：有极性/方向性件（U/D/Q/LED、电解/钽电容、P/J/CN、RN 等）与标准图方向不一致且证据充分时直接判 **FAIL「极性反向（自动判退）」**，不再只转人工复核；判退必须同时满足四项护栏（变体 NCC≥0.60、增益≥0.15、0°NCC<0.55、变体在 `polar_fail_angles`），证据不足或极性属性 `unknown` 一律只转 REVIEW，避免误判退。③ 对称两端片式 180° 仍由 `symmetric_180_accept` 决定（默认人工复核），档案级检验项目口径默认仍优先（`polar_override_scope=true` 才让极性红线覆盖限项）。④ 报告 CSV/XLSX 新增「极性属性」列，主界面结果表也新增「极性属性 / 检验项目」两列并高亮自动判退项、状态条显示判退项数；XLSX 汇总 / PDF 信息表 / JSON `summary.polarity_*` 与每条的 `polarity / polarity_reason / notes` 完整记录判据与证据，判退项自动保存标准/待检切片。真实板全检回放 **405/34/1/0 与 v0.3 完全一致**（12 个方向异常全是对称电阻，不判退）；像素级模拟 D18/P1/P2 反向 → 3 项自动判退，D17 增益 0.13<0.15 只转复核，D19 近似对称不触发。回归 `tests/test_polarity_auto_reject.py`（全套 14 个测试文件全绿），口径表见 `docs/缺陷判定标准.md` 表 3A / 3A-1，演示报告 `reports/OTM500_20261110_polarity_demo/`。

- **P1 焊盘相对位移判据 v0.5（2026-11-10，规则版本 `rules-0.5.0`）**：① 新增 `core/pad_reference.py`，把 `.PcbLib` 逐焊盘真值（**54 封装 / 403 信号焊盘**，`tools/build_pad_truth.py` 固化并校验）按 PnP + 四孔标定投影到图像，用**梯度幅值 NCC** 逐脚测量待检板焊盘位移；脚距限幅（`≤0.45×最小脚距`）、最大一致簇、离群脚计数与本体自适应掩码共同防止 QFN 相邻脚错锁和本体纹理污染。② 只有 ≥4 顶层贴片信号焊盘且 NCC/一致性成立时才取得**判据权威**，位置被测值从「本体 vs CAD 名义」改为「**本体位移 − 自身 PCB 焊盘位移**」，对整图配准残差免疫；证据不足静默回退 v0.4，`system_config.json[pad_reference].enabled=false` 可整体关闭。③ 真实板 440 项开/关回放：开 **406/0/34/0**、关 **404/1/35/0**；U46 本体表观 `0.606mm` 但焊盘同移 `(-1.3,-9.6)px`、相对仅 `0.143mm` → `FAIL→PASS`，U42 `REVIEW→PASS`，无新增 FAIL。④ 报表 CSV/XLSX 新增「焊盘位移(px) / 相对偏移(mm) / 焊盘判据」三列，XLSX 汇总与 PDF 信息表写入 P1 覆盖数、权威数、消除表观偏移数；JSON 补齐 `pad_shift_* / pad_relative_* / body_mask_used` 审计字段。⑤ 新增 `tests/test_pad_reference.py` 8 项回归（含「仅本体偏 10px 仍 FAIL」反向用例），全套 **18/18** 测试通过，`main.py --selftest` PASS。详见 `docs/缺陷判定标准.md` 表 3.1；证据 `reports/Altium输出目录评估_20261110/P1回放/`，样例报表 `reports/Altium输出目录评估_20261110/P1报表样例_20261110/`。**已重建并部署 v3b10**：`dist/PCBA_Visual_Inspector_v3/`，部署后 `--selftest` **11 项 OK**、PYZ 含 `core.pad_reference`、包内配置 `rules-0.5.0` / 403 信号焊盘，用户数据目录保留。

> 能力边界：软件判定的是「与标准图的方向一致性」，**无法读出 Pin1 丝印或字符极性标记**；绝对极性是否正确仍需表面光丝印图 / CAD 极性数据确认，自动判退项建议出货前按切片复核。

构建产物：`dist/PCBA_Visual_Inspector_v3/`（exe + `_internal\`，须整体拷贝）。当前 v3b11 冻结包自检 `PCBA_Visual_Inspector.exe --selftest` 通过（**12 项 OK**，含 v0.5.1 策略开关与 29 列报表审计，检验引擎零误报）。

**v0.2 判定链已部署（2026-11-09 14:03）**：构建在 `dist/_v3b6/PCBA_Visual_Inspector_v3/`，覆盖进日常运行目录时保留了 `projects/`、`calibration/`、`database/`、`reports/`；旧版备份 `PCBA_Visual_Inspector.exe.v3b5.bak` 与 `_internal_v3b5_bak/`。复验报告 `reports/OTM500_20261109_140411_v02/`：440 项 PASS 406 / REVIEW 24 / FAIL 10 / SKIP 0。

**v0.3 判定链已部署（2026-11-09）**：构建在 `dist/_v3b7/PCBA_Visual_Inspector_v3/`，`rules_version=rules-0.3.0`；`--selftest` PASS。真实板回放（Otm600 工程）PASS 403 / REVIEW 36 / FAIL 1 / SKIP 0，R99 不再判漏件，9 个无明显差异的假偏移不再判 NG。

**v0.4 档案级检验项目已部署（2026-11-09 17:08）**：构建在 `dist/_v3b8/PCBA_Visual_Inspector_v3/`，已把 `exe + _internal` 覆盖进日常运行目录，`projects/`、`calibration/`、`database/`、`reports/` 全部保留；旧版备份 `PCBA_Visual_Inspector.exe.v3b7.bak` 与 `_internal_v3b7_bak/`。新冻结包与部署后 `--selftest` 均 PASS，Analysis/PYZ toc 确认 `core.inspection_scope`、`gui.scope_editor` 已打包。**新建档案默认仍是四项全检**，需要限项请在【项目管理】选模板并保存；演示报告 `reports/Otm600_20261109_170854_v04_scope_demo/` 用推荐口径生成，未改动任何 `project.json`。

**v0.4 增补（有极性件反向自动判退）已部署（2026-11-10）**：构建在 `dist/_v3b9/PCBA_Visual_Inspector_v3/`，已把 `exe + _internal` 覆盖进日常运行目录，`projects/`、`calibration/`、`database/`、`reports/`、`tmp/` 全部保留；旧版备份 `PCBA_Visual_Inspector.exe.v3b8.bak` 与 `_internal_v3b8_bak/`。新冻结包与部署后 `--selftest` 均 **10 项 OK**，PYZ toc 确认 `core.polarity` 已打包，出厂规则 `rules-0.4.0 / fail`。**需要重启 `dist/PCBA_Visual_Inspector_v3/PCBA_Visual_Inspector.exe` 才是新代码**。演示报告 `reports/OTM500_20261110_polarity_demo/`（D18/P1/P2 三项自动判退、D17 证据不足转复核）。

**P1 v0.5 已部署（2026-11-10 15:53）**：构建在 `dist/_v3b10/PCBA_Visual_Inspector_v3/`，已把 `exe + _internal` 覆盖进日常运行目录 `dist/PCBA_Visual_Inspector_v3/`，`projects/`、`calibration/`、`database/`、`reports/`、`tmp/` 全部保留；旧版备份 `PCBA_Visual_Inspector.exe.v3b9.bak` 与 `_internal_v3b9_bak/`。新冻结包与部署后 `--selftest` 均 **11 项 OK**，PYZ toc 确认 `core.pad_reference` 已打包，包内规则 `rules-0.5.0 / fail`、`footprints-0.3.0 / pad-truth-0.1.0 / 403 信号焊盘`，`system_config.json[pad_reference].enabled=true`。**需要重启 `dist/PCBA_Visual_Inspector_v3/PCBA_Visual_Inspector.exe` 才是新代码**。最终源码配置真实板回放再次确认为 **406/0/34/0**（P1 关 404/1/35/0），样例报表 25 列含 `body_mask_used` 审计。

**v0.5.1 复核误报修复已部署（2026-11-11 修订 / 2026-11-20 构建，v3b11）**：出厂规则升为 `rules-0.5.1`，OTM500 档案改为 `recommended`（IC 四项全检、R/C 只查缺件）。三处修复：① **置信度证据回退**——P1 焊盘权威 + 梯度 NCC ≥0.70 + 本体中心物理实体证据 + presence 合理时，用焊盘梯度置信度满足总闸，灰度原值完整保留；U2/U26~U29 五颗 IC 由 REVIEW 改 PASS。② **保护带离群闸门**——保护带项登记「位置偏移」并进入本板 p99 离群闸门，消除「小的被拦、大的放过」倒挂。③ **缺件安全护栏**——合成缺件板 U2/U26/U46/U52 仍全部 FAIL「漏件」，回退未放行。真实板推荐口径 **438/0/2/0**（仅 D19、P7 人工复核，限项 314 项）；全检 P1 开 **419/0/21/0**、关 **413/1/26/0**。报表 25→**29 列**，新增「置信度来源 / 灰度置信度 / 置信度回退 / 本体中心证据」。一键产线验收 `PCBA_Visual_Inspector.exe --acceptance`（或 `python tools/replay_pad_reference.py --acceptance`）**13/13 断言 PASS**，结论见 `reports/Altium输出目录评估_20261110/V051_产线放行回放/验收结论.json`；19 个测试文件与 `--selftest` 全绿。**需要重启 exe 才是新代码**。

> 改质量口径不要直接改 `_internal`（下次部署会被覆盖）：在 **exe 同目录新建 `config/inspection_rules.json`**（从 `_internal/config/` 复制后修改）即可覆盖出厂规则，`config_path()` 优先读用户目录。常用开关：`orientation.polar_reverse_policy`（fail/review/pass）、`polar_fail_min_ncc_best`、`polar_fail_min_gain`、`polar_override_scope`、`polarity.overrides`、`offset.pad_relative.confidence_gate_override.enabled`、`offset.pad_relative.protection_band_gate.enabled`。

完整版本脉络（含每版证据文件与验证数据）见 `CHANGELOG.md`。

### v2
三视图同步缩放/旋转 + ROI 对齐与框编辑；出厂未验证标定需用户用 ≥3 基准点重新标定。
