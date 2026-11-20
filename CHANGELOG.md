# 版本变更历史

> **重建声明**：本项目在 2026-11-20 之前未纳入 Git 管理。本文件依据现存源码、配置、测试、正式报告、构建产物与文件时间戳重建版本脉络，用于维护与审计追溯。
> 它不是原始逐笔提交记录。Git 中各版本 Tag 指向**里程碑标记提交**（提交信息写明该版变更与证据），**不包含该版本当时的源码快照**；唯一完整源码基线是最后一次提交 `feat: 导入当前源码基线`。
> 早期 v3b1~v3b4 未留存可核验证据，故不列入；日期以现存 exe / 报告 / 备份文件时间戳为准。

## 版本时间线

| 版本 | 日期 | 规则版本 | 冻结包 | 定位 |
|---|---|---|---|---|
| v3-initial | 2026-11-06 ~ 11-09 | 早期 | v3b5 | 三视图、ROI 编辑、四孔标定、ROI 吸附、机械层导入 |
| v0.2.0 | 2026-11-09 14:03 | 早期判定链 | v3b6 | 消除大量 SKIP / 假漏件 / 假偏移 |
| v0.3.0 | 2026-11-09 16:14 | `rules-0.3.0` | v3b7 | 方向不变证据、离群闸门，修焊反误判漏件 |
| v0.4.0 | 2026-11-09 17:08 | `rules-0.4.0`* | v3b8 | 档案级检验项目；\*极性策略于 v0.4.1 引入 |
| v0.4.1 | 2026-11-10 09:03 | `rules-0.4.0` | v3b9 | 有极性件反向自动判退 |
| v0.5.0 | 2026-11-10 15:53 | `rules-0.5.0` | v3b10 | P0 CAD 真值 ROI + P1 焊盘相对位移判据 |
| v0.5.1 | 2026-11-11 修订 / 11-20 构建部署 | `rules-0.5.1` | v3b11 | 修复灰度置信度总闸误杀、保护带倒挂，档案推荐口径 |

---

## v0.5.1 — 复核误报修复与产线放行验收（当前基线）

**日期**：2026-11-11 源码修订，2026-11-20 重建冻结包并部署
**规则版本**：`rules-0.5.1`　**冻结包**：v3b11

### 修复

1. **灰度置信度总闸误杀**（P0）
   - 现象：U2、U26~U29 的灰度 NCC 仅 0.35~0.43，被 `< 0.45` 总闸无条件打回 REVIEW；但 P1 焊盘梯度 NCC 0.78~0.88、32~100 脚全匹配、相对偏移 0.01~0.04mm，目视清晰。
   - 第一次方案要求 `present_in_place=True` 失败：该字段与灰度置信度同源，跨板差异下五颗 IC 同为 False，REVIEW 仅 34→26。
   - 最终方案：新增 `body_center_evidence()`，用本体中心 `center_edge_ratio / center_deviation / center_color_ratio` 与 `presence_ratio ∈ [0.20, 3.0]` 作为**独立物理实体护栏**，满足 P1 权威 + 焊盘 NCC ≥0.70 + 相对偏移在 PASS 带 + 无其它异常时，用焊盘梯度置信度替代灰度置信度满足总闸。灰度原值完整保留在报表。
   - 结果：`confidence_gate_overridden=5`，五颗 IC 全部 REVIEW→PASS。

2. **保护带离群闸门倒挂**（P0）
   - 现象：保护带分支只设 `verdict=REVIEW` 不登记「位置偏移」缺陷，进不了本板 p99 离群闸门；出现 0.22mm 被拦、0.33mm 被放过的倒挂。
   - 修复：保护带项登记缺陷、进入同一闸门复判；理由文本兼容「处于保护带」分支；新增 `protection_band_resolved` 计数。
   - 结果：全检口径 8 项、推荐口径 2 项表观偏移复判为跨板散布。

3. **档案推荐口径**
   - `projects/OTM500/project.json["inspection_scope"].preset = "recommended"`：IC 四项全检，R/C 只查缺件。
   - `scope_limited_items=314`。

### 验证

| 场景 | PASS | FAIL | REVIEW | SKIP |
|---|---:|---:|---:|---:|
| 推荐口径真实板（440 项） | 438 | 0 | 2（D19、P7） | 0 |
| 全检口径 P1 开 | 419 | 0 | 21 | 0 |
| 全检口径 P1 关 | 413 | 1 | 26 | 0 |
| 合成缺件板（U2/U26/U46/U52） | — | 4（全部漏件） | — | — |

- 缺件安全：置信度回退**未**放行任何缺件；裸焊盘高对比 + 中心无实体的反向场景被组合护栏拦住。
- 一键验收：`python main.py --acceptance` / `python tools/replay_pad_reference.py --acceptance`，**13/13 断言 PASS**。
- 报表从 25 列扩到 **29 列**，新增「置信度来源 / 灰度置信度 / 置信度回退 / 本体中心证据」；XLSX/PDF 汇总写入两条 v0.5.1 策略指标。
- 回归：19 个测试文件全部通过，`main.py --selftest` PASS（CSV/XLSX 均 29 列）。

**证据**：`config/inspection_rules.json`、`core/inspection_engine.py`、`core/report.py`、`tests/test_review_fixes.py`、`tools/replay_pad_reference.py`、`reports/Altium输出目录评估_20261110/V051_产线放行回放/验收结论.json`、`tmp/v051_full_regression_after_pathfix.log`

---

## v0.5.0 — P0 CAD 真值 ROI + P1 焊盘相对位移（v3b10）

**日期**：2026-11-10 15:53　**规则版本**：`rules-0.5.0`

- `.PcbLib` 解析固化为 `config/footprint_library.json`：54 封装 / 403 信号焊盘；`TQFN-32` 正确识别为 32 信号脚 + 25 散热过孔 + 1 中心焊盘。
- 新增 `core/pad_reference.py`：按 PnP + 四孔标定投影焊盘真值，用梯度幅值 NCC 逐脚测位移；脚距限幅 `≤0.45×最小脚距`、最大一致簇、离群脚计数、本体自适应掩码。
- 位置主判据从「本体 vs CAD 名义」改为「**本体位移 − 自身 PCB 焊盘位移**」，对整图配准残差免疫；≥4 顶层贴片信号焊盘且证据成立才取得权威，否则回退 v0.4。
- 修复 `signal_pads()` 用网表 pin count 截断物理 pad 的错误；`SO-8C_N / LQFP100` 不再偏移；归一化碰撞改为 `variants_by_norm()` 显式处理。
- 修正 GTO 蓝线伪影：旧渲染器把多个 `G36/G37` 区域串接成跨板长线；新增规范状态机 `core/gerber_render.py` 并重算 NCC。
- 真实板 440 项：开 **406/0/34/0**，关 **404/1/35/0**；U46 `0.606mm→0.143mm` 由 FAIL 改 PASS，U42 由 REVIEW 改 PASS，无新增 FAIL。
- 报表 22→25 列，新增「焊盘位移(px) / 相对偏移(mm) / 焊盘判据」；19 个测试中 18 个通过（当时规模）。

**证据**：`core/pad_reference.py`、`core/pcblib_import.py`、`core/netlist_import.py`、`core/gerber_render.py`、`tests/test_pad_reference.py`、`reports/Altium输出目录评估_20261110/P1回放/`

---

## v0.4.1 — 有极性件反向自动判退（v3b9）

**日期**：2026-11-10 09:03　**规则版本**：`rules-0.4.0`

- 新增 `core/polarity.py` 三态分类（polar / nonpolar / unknown），修掉「封装库未命中的 IC 因默认 `symmetry_deg=180` 被当对称件」的漏洞。
- `orientation.polar_reverse_policy` 由 `review` 改为 `fail`：证据充分（变体 NCC≥0.60、增益≥0.15、0°NCC<0.55）时直接判 **FAIL「极性反向（自动判退）」**；证据不足或 `unknown` 仍转 REVIEW。
- 报告新增「极性属性」列，表格高亮判退项，JSON `summary.polarity_*` 完整留痕。
- 全检回放与 v0.3 一致 **405/34/1/0**；模拟 D18/P1/P2 反向三项自动判退，D17 增益不足转复核。

**证据**：`core/polarity.py`、`tests/test_polarity_auto_reject.py`、`reports/OTM500_20261110_polarity_demo/`

---

## v0.4.0 — 档案级检验项目（v3b8）

**日期**：2026-11-09 17:08

- 新增 `core/inspection_scope.py`，按位号字母段精确分组；三套模板：全检 / 推荐（IC 全检 + 阻容只查缺件） / 仅缺件。
- 新增 `gui/scope_editor.py`，新建档案可直接选模板，已有档案随时改。
- 未启用通道**照常测量但不参与判定**，观测值写 `notes`；方向变体 NCC 始终计算，避免复活 R99 假漏件。
- 真实板推荐口径 **429/10/1/0**（Otm600 430/9/1/0），314 个阻容 REVIEW/FAIL 清零。

**证据**：`core/inspection_scope.py`、`tests/test_inspection_scope.py`、`docs/缺陷判定标准.md` 表 9

---

## v0.3.0 — 方向与离群闸门（v3b7）

**日期**：2026-11-09 16:14　**规则版本**：`rules-0.3.0`

- 新增 `vision/orientation_detection.py`：0/90/180/270° + 镜像变体 NCC；漏件判定融合「0° / 方向不变 / 中心纹理+边缘」三路证据，任一成立绝不判漏件。
- R99（0603 焊反）由「漏件」改判「方向异常」，用户反馈「眼睛都能看明白，为啥会识别错」直接推动此项。
- 位置偏移加跨板重复性离群闸门：高置信样本 `p99×1.10` 自适应设下限（实测 0.386mm），9 个「看不出差异」的假偏移改 PASS，0.94mm 的 P7 保留。
- OTM500 **405/34/1/0**，Otm600 **403/36/1/0**。

**证据**：`vision/orientation_detection.py`、`tests/test_orientation_and_offset.py`

---

## v0.2.0 — 判定链测量能力护栏（v3b6）

**日期**：2026-11-09 14:03

- 基准护栏改双通道（强轮廓 OR 中心纹理+异色+边缘密度），表面光 0603 与深色 QFN 不再误判「基准图没元件」：**SKIP 121→0**。
- 漏件判定加 `body_min_valid=0.02`，`found_ncc_min` 0.75→0.60，消除 9 个假漏件。
- 位置匹配限制在名义位置 ±14px，消除电解电容/连接器错锁相邻件造成的 8~11mm 假偏移。
- 引入测量能力护栏：`U=noise_floor_px/S≈0.211mm`，PASS `max(0.8×tol,U)`、FAIL `max(1.2×tol,1.2×U)`。
- 真实板 **406/24/10/0**（修复前 186/64/69/121）。

**证据**：`vision/component_detection.py`、`vision/missing_detection.py`、`vision/position_detection.py`、`tests/test_judgment_noise.py`

---

## v3-initial — 视觉检验基础能力（v3b5 及更早）

**日期**：2026-11-06 ~ 11-09

- 三视图同步缩放/旋转、ROI 对齐与框编辑；交叉核对差集方向与死代码修复。
- 安装孔自动寻心 + LOOCV 残差；配准 `REJECT` 硬拦截；缺陷模拟像素比例修正；亚像素位置偏移与细角度旋转检测。
- **四安装孔自动 XY 校准**：四角分区 + 自适应分割 + 尺寸/几何过滤 + `fitEllipse` + 全局矩形拓扑组合 + 四孔编号自检；对边倾角差 0.0002°、对角线差 0.87px，单孔圆心精度 0.1~0.2px。
- **ROI 纠偏**：出厂退化标定（16.69 px/mm、0°、UNVERIFIED）使四孔平均偏差 89.9px、命中率 81.1%；重算含 -2.417° 旋转仿射后残差 0.079px、命中率 100%。
- 小器件自适应 ROI（`small_margin_ratio=1.5`）、ROI 吸附到真实本体、机械层/钻孔四孔导入与单页一键标定向导、正背面导入按钮。
- GTO 蓝线伪影根因定位与重渲染（规范 `G36/G37` 区域状态机）。

**证据**：`vision/hole_detection.py`、`core/mounting_hole_import.py`、`core/coordinate_transform.py`、`core/roi_generator.py`、`tests/test_four_hole_calib.py`、`reports/诊断_U类IC复核原因_20261110/`

---

## 已知边界（当前基线）

- Bottom 面未独立四孔标定，P1 焊盘判据对背面禁用（`pad_layers_bottom=[]`），背面 129 项未做 P0 ROI 重建。
- P2 未做：位置主判据尚未全面换梯度 NCC；低置信二级复核未实现；GTO 丝印仅作旁证。
- OCR 暂缓：0.7X 整板约 17.07 px/mm，IC 本体印字仅 3~5px 高，OCR 稳定识别需 ≥20px；如做需局部 3~4X 补拍立专项。
- IPC-356 未导入。
