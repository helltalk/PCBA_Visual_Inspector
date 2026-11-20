# PcbLib 与网表接入报告（CAD 真值链 P0 完成）

**日期**：2026-11-10
**项目**：OTM500 数据采集板
**性质**：承接《目录评估与判定链方案.md》。用户后来补交 `.PcbLib` 与 `.Net`，本报告取代旧报告中“缺 PcbLib / Net”的结论，并给出 P0 实际落地结果。
**关键产物**：`projects/OTM500/cad_truth.json`（1.36 MB）、已更新的 `projects/OTM500/components.json`、本报告目录下的 4 张 P0 证据图，#85 新增的干净 GTO 图、新旧对照图与 `gto_ncc_recalc.json`，以及 P1 真实板回放 `P1回放/`、样例报表 `P1报表样例_20261110/`。

---

## 0. 先给结论

1. **`.PcbLib` 和 `.Net` 已经补齐并成功解析**。旧报告写“缺 PcbLib / IPC-356 / Gerber X2-X3”，现在应改为：**当前仍缺 IPC-356 与带属性的 Gerber X2/X3；`.PcbLib`、`.Net` 已到位**。
2. **PcbLib 不是只有 56 个封装**：OLE2 顶层 storage 有 56 个，其中 `FileVersionInfo`、`Library` 不是封装；正式解析得到 **54 个真实封装，`parse_error=0`**。
3. **`.Net` 的 pin count 绝不能当物理 pad 数**。`.Net` 只列“已接网络”的脚，NC 脚不出现，散热过孔还会共用编号。旧逻辑用网表计数截断 PcbLib pad，曾把 `LQFP100` 砍到 65 脚、`SO-8C_N` 砍到 3 脚，是 ROI/极性链被污染的重要原因。
4. **P0 已完成并落盘**：Top 面 440 个元件的 ROI 中心由 `Pick&Place + PcbLib pad_center（仅高置信封装）+ 四孔标定` 重建；检测中心偏离 CAD 真值超过 12px 时冻结 CAD 框、转 REVIEW、判为“标定/ROI异常”，**不据此判元件缺陷**。
5. **U46 / U52 / U26 等的 ROI 错位已按 CAD 真值纠正**。U46 的 ROI 从 `107×80px` 扩大到 `210×153px`，中心从 `(2677.4,1915.7)` 移到 `(2754.5,1877.4)`，现在能覆盖完整 SOP-6 芯片。
6. **“只改 body_mm 会误杀 U46”的护栏已实现**：不再让 `_snap_component_roi()` 用低置信检测峰静默覆盖 CAD 真值中心；大偏差只转人工复核，不自动 FAIL。
7. **封装库尺寸修正生效**：`SOP 6=8.8×6.4mm`、`SOP 4=5.08×6.35mm`、`DBV6=1.753×3.048mm`、`TQFN-32=5×5mm`（保持并补充焊盘真值），均标注 `source=PcbLib`。
8. **原点补偿只启用 3 个封装**：`C1206 / R1206 / D0603`。`TQFN-32 / SOP 4 / XH / JS` 等经真实图 A/B 判决为“PnP 已是焊盘中心”，**不做补偿**，否则会把 U26/U52 推偏。
9. **18 项测试全部通过**（含新增 `test_pcblib_netlist.py`、`test_cad_truth_roi.py`、`test_gerber_render.py` 与 P1 的 `test_pad_reference.py`）。
10. **#85 GTO 证据链已完成**：蓝/白长线确认为 `G36/G37` 区域桥接渲染伪影；报告证据图已替换为干净渲染，旧图另存为 `*_legacy_桥接伪影.png`；重算后 GTO×待检表面光均值 0.295，仍低于基准表面光×待检 0.634，方向增益最大 0.000（门槛 0.15），丝印继续只作辅助旁证。同时更正图像口径：`tmp/_aligned_probe.npy` 是待检板 0016 的真实表面光图，`top_backlight.bmp` 是基准板 0010 的彩色表面光图（不是背光）。
11. **P1 焊盘相对位移判据已完成并回放**：逐焊盘真值固化为 **54 封装 / 403 信号焊盘**（`footprints-0.3.0` / `pad-truth-0.1.0`）；新增 `core/pad_reference.py` 并接入引擎，规则升到 `rules-0.5.0`。真实板 440 项 P1 开/关回放：开 `PASS 406 / FAIL 0 / REVIEW 34 / SKIP 0`，关 `PASS 404 / FAIL 1 / REVIEW 35 / SKIP 0`；U46 `FAIL→PASS`、U42 `REVIEW→PASS`，无新增 FAIL。

---

## 1. 数据清点与真值链

| 数据源 | 文件 | 解析结果 | 用途 |
|---|---|---|---|
| 封装几何 | `Data acquisition.PcbLib` | 54 真实封装 / 0 解析错误 | 物理 pad 数、Pin1、焊盘局部坐标、丝印/机械外框 |
| 设计连接 | `Generated Data acquisition.Net` | 569 元件 / 392 网络 | 位号↔封装↔型号、已连接引脚数旁证 |
| 贴装坐标 | `Pick Place for Data acquisition.csv` | 569 条（Top 440 / Bottom 129），单位 mil | 位号坐标/角度/层 |
| 四孔标定 | `projects/OTM500/calibration/calibration.json` | affine，RMS 0.079px，LOOCV max 0.316px，`mirrored=true` | CAD mm → 图像 px |
| 基准表面光图 | `projects/OTM500/reference/top_backlight.bmp` | 3680×2280 | 样板 **UP2606OTM500_0010** 的彩色表面光基准图；文件名含 backlight 但不是背光二值图；用于 A/B 判决与 GTO 相关性 |
| 待检表面光图 | `tmp/_aligned_probe.npy` | 3680×2280 | 用户真实样板 **UP2606OTM500_0016** 的彩色表面光图（已对齐）；此前报告称“真实表面光图缺失”是错误结论 |
| 顶层丝印 | `Data acquisition.GTO` | 2574 区域 / 2901 线段 / 92 圆弧 | 干净渲染后用于丝印辅助旁证与审计，见 `gto_ncc_recalc.json` |

统一产物：`projects/OTM500/cad_truth.json`，含：

- `footprints`：54 个封装的 pad_count / signal_pad_count / thermal_via_count / pin1 / pad_center / body_candidates / selected_body / origin_semantics；
- `components`：569 个位号的 BOM↔PnP↔Net↔PcbLib 绑定、新旧 ROI 中心、ROI 尺寸、net_pins；
- `nets`：392 条网络的完整引脚级连接；
- `validation`：绑定检查、解析错误、碰撞、本体覆盖数、原点补偿封装列表。

校验结果：**569/569 位号的封装绑定为 OK**；`pcblib_parse_error_count=0`；`SO-8_N / SO8_N` 的归一化碰撞被显式记录，精确名仍分别可取。

---

## 2. PcbLib 解析的关键修复

### 2.1 从“网表截断”改为“物理几何判定”

旧实现用 `.Net` 的 `pin_count` 过滤 PcbLib pad，导致：

| 封装 | 物理 pad | 旧 sig | 新 sig | 说明 |
|---|---:|---:|---:|---|
| `SOP 6` | 6 | 5 | 6 | U46 网表仅接 5 脚，第 6 脚 NC |
| `SO-8C_N` | 8 | 3 | 8 | U34 网表只列 3 个已连接脚 |
| `LQFP100-14x14mm` | 100 | 65 | 100 | 大量 NC 脚被旧逻辑砍掉 |
| `TQFN-32` | 58 | 57 | 32 | 25 个散热过孔 + 1 个中心焊盘被误算为信号脚 |

修复后的规则：

1. **绝不按网表 pin_count 截断物理 pad**；网表只写入 `net_connected_pins` 旁证。
2. **不按编号去重**。`SMB_V-RJ45` 的多个屏蔽角脚共用编号 2，按编号去重会把 `pad_center` 从 `(0,0)` 拉偏。
3. 只按几何剔除两类非信号焊盘：
   - `thermal_vias()`：小尺寸（最大边 ≤0.7mm）、带孔、与同编号大焊盘面积相差 ≥3 倍；
   - 中心裸露大焊盘：≥8 脚封装中，面积 >1mm²、最大边 > `max(2.0mm, 2.5×中位)`、且靠近焊盘阵列中心。

### 2.2 一个边界 bug：`0.25mm²` 过孔被漏掉

`TQFN-32` 的 25 个散热过孔是 `0.5×0.5mm / hole=0.3mm`，**面积恰好 0.25mm²**。第一版 `thermal_vias()` 写成 `area < 0.25`，把这些过孔全部漏掉，结果 `58 pads / 57 sig / 0 via`。改成“最大边 ≤0.7mm”后恢复为：

```
TQFN-32  pads=58  sig=32  via=25  pad_center=(-2.5, 1.75)mm
```

这也纠正了 `pad_center()`：中心不再被 25 个过孔和 1 个中心大焊盘污染。

### 2.3 封装名碰撞

`SO-8_N` 与 `SO8_N` 归一化后都变成 `so8n`，旧 `by_norm` 会静默覆盖其中一个。现在：

- `variants_by_norm` / `normalization_collisions()` 显式记录碰撞；
- `by_norm` 只返回无歧义项；
- `get()` 精确名优先，碰撞时不做归一化猜测。

---

## 3. Pick&Place 原点语义：不是所有封装都能补偿

做了两种假设的图像判决：

- **A（RED）**：`PnP` 点是封装原点/首焊盘，`pad = PnP + R(rotation)·local`；
- **B（GREEN）**：`PnP` 点已是焊盘阵列中心，`pad = PnP + R(rotation)·(local - pad_center)`。

用真实 `top_backlight.bmp` + 四孔标定，把 PcbLib 焊盘投影到图像，做 overlay、7×7 灰度评分、Canny 边缘评分和目视复核。结论如下：

| 封装/族 | 样本 | 结论 | 是否启用 `pad_center` 补偿 |
|---|---:|---|---|
| `D0603` | 11 个 Top 位号 | A 胜 11/11，平均亮度差 +38 | **启用** |
| `C1206` | 2 个 | A 胜 2/2，平均 +26 | **启用** |
| `R1206` | 2 个 | A 胜 2/2，平均 +20 | **启用** |
| `TQFN-32` | 4 个 | 亮度评分偏 A，但放大图与边缘评分明确支持 B；A 会整体左上偏约 44px | 不启用 |
| `SOP 4` | 3 个 | B 胜 3/3，平均 -121；红点落在芯片左侧板面，绿点贴合焊盘 | 不启用 |
| `XH-2` | 16 个 | B 胜 10/16；`XH-3` 9/9 B | 不启用 |
| `JS-1391` | 3 个 | B 胜 3/3 | 不启用 |
| `3216` / `3528(B)` | 2 / 2 | B 胜，或证据分歧 | 不启用，标 unknown |
| `SO-8_N` / `SO8_N`、连接器、功率器件等 | — | 未做图像判决或样本不足 | 不启用，标 unknown |

**因此只启用 3 个补偿封装：`C1206 / R1206 / D0603`。** 这不是保守，而是因为错误补偿会制造 20~50px 的新偏移，比不补偿更危险。

证据图：

- `原点假设_A_B_关键封装.png`
- `原点假设_A_B_两脚件.png`
- `U26_原点假设放大.png`

---

## 4. P0 实现：CAD 真值重建 ROI + 偏差护栏

### 4.1 代码与配置改动

| 文件 | 改动 |
|---|---|
| `core/pcblib_import.py` | 修复 `thermal_vias()` / `signal_pads()`；`to_dict()` 增 `thermal_via_count`、`net_connected_pins`；`save(path, pin_counts)`；`variants_by_norm` / `normalization_collisions` |
| `core/netlist_import.py` | 明确“已连接引脚数”语义；新增 `footprint_connected_pin_counts()` / `footprint_name_collisions()`；旧字段保留兼容别名 |
| `core/roi_generator.py` | `RuleBook` 读取 `pcblib_truth`；`FootprintInfo` 增 `pad_center_mm/body_source/origin_semantics/cad_truth`；`generate_rois()` 用 PnP+PcbLib+标定重建 Top 面 ROI 中心；`override_roi()` 标记 `MANUAL` |
| `core/component_db.py` | `Component` 增 `pad_center_mm / cad_center_px / roi_source`，支持新旧档案读写 |
| `core/inspection_engine.py` | `ItemResult` 增相同审计字段；新增 `cad_truth_guard()`；大偏差时冻结 CAD 框、转 REVIEW、清空原缺陷类型并写“标定/ROI异常”；summary 增 `cad_truth_guard_hits` |
| `config/footprint_library.json` | 升到 `footprints-0.2.0`；写入 54 封装 PcbLib 真值；4 个 `selected_body_mm`；3 个 `pnp_is_footprint_origin` |
| `config/system_config.json` | `roi.use_cad_truth=true`、`cad_truth_guard_px=12.0` |
| `projects/OTM500/components.json` | Top 面 440 项 ROI/body/中心按 P0 重建；原档备份 `components_pre_cad_truth_20261110.json.bak` |

### 4.2 护栏行为

当 `roi_source == "CAD_PNP_PCBLIB"` 且 `cad_center_px` 存在时：

```
dev_px = hypot((pixel_x + dx_px) - cad_center_px.x,
               (pixel_y + dy_px) - cad_center_px.y)
```

- `dev_px ≤ 12px`：视为正常贴装散布/局部配准残差，允许后续判定；
- `dev_px > 12px`：**不把检测中心回写 ROI**，结果转 `REVIEW`，缺陷类型改为 `标定/ROI异常`，原 FAIL 降级为 REVIEW。理由写进报告，避免“检测峰锁错 → 自动判 FAIL”。

这条护栏正是针对“只改 SOP_6 body 会把 U46 从 REVIEW 变 FAIL”的误杀路径。

---

## 5. 关键位号改善对照

`RED=legacy ROI`，`CYAN=CAD 真值 ROI`，品红十字 = 重建中心。见 `P0_ROI重建对照.png`。

| 位号 | 封装 | 旧中心 px | 新中心 px | 位移 | 旧 ROI | 新 ROI | 本体尺寸 |
|---|---|---:|---:|---:|---|---|---|
| U26 | TQFN-32 | (762.6, 923.8) | (755.4, 947.0) | 24.3px | `134×134` | `119×119` | `5.0×5.0` |
| U27 | TQFN-32 | (764.3, 1233.5) | (770.5, 1263.2) | 30.4px | `134×134` | `119×119` | `5.0×5.0` |
| U28 | TQFN-32 | (764.3, 1530.3) | (783.4, 1566.4) | 40.8px | `134×134` | `119×119` | `5.0×5.0` |
| U29 | TQFN-32 | (764.3, 1833.5) | (796.5, 1876.0) | 53.3px | `134×134` | `119×119` | `5.0×5.0` |
| U42 | DBV6 | (2787.2, 1879.7) | (2865.1, 1835.9) | 89.4px | `43×77` | `73×42` | `1.753×3.048` |
| **U46** | **SOP 6** | **(2677.4, 1915.7)** | **(2754.5, 1877.4)** | **86.1px** | **`107×80`** | **`210×153`** | **`8.8×6.4`** |
| U52 | SOP 4 | (2409.8, 1960.3) | (2483.1, 1934.5) | 77.7px | `107×80` | `121×152` | `5.08×6.35` |
| U53 | SOP 4 | (2505.2, 1960.3) | (2580.6, 1930.4) | 81.1px | `107×80` | `121×152` | `5.08×6.35` |
| R99 | CR1608-0603 | (2599.8, 174.8) | (2599.8, 102.8) | 72.0px | `43×21` | `41×20` | `1.6×0.8` |
| C240 | C1206 | (427.8, 2174.6) | (496.8, 2237.6) | 93.4px | `85×43` | `76×38` | `3.2×1.6` |
| R187 | R1206 | (427.4, 2136.5) | (494.7, 2198.8) | 91.6px | `85×43` | `76×38` | `3.2×1.6` |
| D19 | D0603 | (1306.8, 1447.2) | (1349.2, 1457.5) | 43.6px | `43×21` | `41×20` | `1.6×0.8` |

目视结论：

- **U46 新框完整覆盖整颗继电器/IC 本体及两侧引脚**，旧框只覆盖中间一部分；
- U52/U53 新框覆盖 SOP-4 本体与引脚，未做错误的原点补偿；
- U26~U29 新框回到 QFN 本体中心，不再整体偏上；
- C240/R187/D19 经原点补偿后，框落在真实焊盘/本体中心，而不是旧框所在的板面空区；
- R99 旧中心明显偏下约 72px，新中心回到丝印区域；其原点语义仍为 unknown，未做补偿，后续需结合更高清图确认。

---

## 6. 对 P0 / P1 / P2 方案的影响

### P0（已完成）：CAD 真值重建 ROI

- Pick&Place + PcbLib `pad_center` + 四孔标定 → Top 440 项 ROI 中心重建；
- `body_mm` 只在 4 个经丝印/实物核对的封装上由 PcbLib 覆盖；
- `_snap_component_roi()` 不再静默覆盖 CAD 真值；大偏差转 REVIEW；
- 验收：`cad_truth.json` 569/569 绑定 OK，Top 440 项 `roi_source=CAD_PNP_PCBLIB`，0 项越界裁剪。

### P1（已完成，2026-11-10）：焊盘相对位移判据

PcbLib 已提供焊盘几何，**无需等 Gerber 焊盘归属解析**；实际落地与最初设想有两处升级：

1. 用 `pcblib_truth.footprints[*].signal_pads` 的局部坐标 + PnP rotation + 四孔标定，生成每个元件的**逐焊盘图像窗口**；不是只取一个「焊盘参考中心」。已固化 **54 封装 / 403 信号焊盘**，TQFN-32 只保留 32 信号脚（25 散热过孔 + 1 中心裸露焊盘已剔除）。
2. 位置偏移主判据改为：**本体模板位移 − 自身 PCB 焊盘位移**。焊盘位移用**梯度幅值 NCC** 逐脚匹配，比灰度 NCC 更抗两块实物板的明暗差异；脚距限幅 `min(12px, 0.45×最小脚距)` 防止 QFN 锁到相邻脚。
3. 不是要求全部焊盘一致，而是取**最大一致簇**并单独计离群脚（U42 5/6 脚一致仍取得权威）；本体投影矩形外扩 12px 后从焊盘模板掩码掉，若多数窗口被挖空（SOT-23-6/U42）则自动关闭并留 `body_mask_used=false`。
4. ≥4 个顶层贴片信号焊盘、≥40% 匹配脚 NCC≥0.30、最大一致簇覆盖 ≥50% 才取得**判据权威**；2~3 脚片式件、通孔件、Bottom 面、未命中 PcbLib 一律回退 v0.4 本体判据，不凭空放行。
5. 真实板 440 项开/关回放：开 `406/0/34/0`、关 `404/1/35/0`；U46 本体 `0.606mm`、焊盘同移 `(-1.3,-9.6)px`、相对 `0.143mm` → `FAIL→PASS`；U42 `REVIEW→PASS`；无新增 FAIL。证据图 `P1回放/P1_焊盘位移证据_U46.png`（另含 U26/U52）。

### P2（下一步，未做）：梯度 NCC + 二级复核

- `vision/position_detection.py` 主判据从中心 70% 灰度 NCC 改为梯度幅值 NCC；
- 低置信度触发 ≤1.5× 受限二级复核，换梯度/相位相关/焊盘相对位移判据，并记录放大倍数；
- GTO 丝印**仍只作辅助旁证**，不参与方向主判、不给置信度主加权。#85 已完成干净渲染与重算：GTO×待检表面光均值 0.295，低于基准表面光×待检 0.634；0°/180°/镜像方向增益最大 0.000（门槛 0.15）。真实待检板 0016 的表面光图已以 `tmp/_aligned_probe.npy` 存在，并非缺失；`top_backlight.bmp` 实为基准板 0010 的彩色表面光图。

---

## 7. 仍缺什么、风险边界

1. **IPC-356 / Gerber X2-X3 仍缺**。PcbLib+Net+PnP 已解决绝大多数几何与语义真值，但 IPC-356 仍是最适合产线审计的“位号+焊盘坐标+尺寸”标准文本，建议补导。
2. **Bottom 面未标定**。当前 `calibration.json` 的 bottom 为空，背面 129 项没有完成 ROI 重建；背面图与独立四孔标定必须补上。
3. **未做图像判决的 31 个封装保持 unknown**。它们仍使用 PnP 原值，不做 `pad_center` 补偿；若后续发现某类小器件系统性错位，应按本报告第 3 节方法补做 A/B 判决，而不是全局打开补偿。
4. **`.Net` 只代表设计连接，不代表实贴**。它可以证明“设计上哪只脚接哪个网络”，不能证明焊点质量、虚焊、错料。
5. **极性绝对方向仍需独立证据**。PcbLib 给出 Pin1 局部坐标，但本报告尚未把 Pin1 投影接入极性判退；现有极性自动判退仍基于“与标准图方向一致性 + 证据护栏”。
6. **GTO 蓝线伪影已在 #85 完成修正**。旧 `gto_render.png` / `U46_gto_overlay.png` 的蓝/白长线确认为 `G36/G37` 区域桥接渲染伪影，不是板缺陷或检测标注；报告证据图已替换为干净渲染，旧图另存为 `*_legacy_桥接伪影.png`，重算数值见 `gto_ncc_recalc.json`。
7. **P1 只对 Top 面顶层贴片信号焊盘生效**。`pad_layers_bottom=[]`，背面未独立四孔标定前禁用；通孔件与未命中 PcbLib 的 46 个 Top 位号走「P1 不适用」分支，不取得判据权威，仍按 v0.4 本体判据。P1 是「局部对位残差免疫」，不是所有微小贴偏的免死金牌——合成「仅本体偏 10px、焊盘原位」用例仍判 FAIL（相对 `0.483mm`）。

---

## 8. 验证与交付清单

- `python tests/test_pcblib_netlist.py`：`PCBLIB_NETLIST_OK`
- `python tests/test_cad_truth_roi.py`：`CAD_TRUTH_ROI_OK`
- `python tests/test_gerber_render.py`：`GERBER_RENDER_OK`
- `python tests/test_pad_reference.py`：`PAD_REFERENCE_OK`（8 项，含报告审计与开关回退）
- 全量 18 项测试：**18 / 18 通过**；`python main.py --selftest` **PASS**
- 冻结包：`python -m PyInstaller build/pcba_visual_inspector_v3.spec --noconfirm --distpath dist/_v3b10 --workpath build/_work_v3b10` 成功；已部署到 `dist/PCBA_Visual_Inspector_v3/`（v3b10），旧版备份 `PCBA_Visual_Inspector.exe.v3b9.bak` / `_internal_v3b9_bak/`。部署后 `PCBA_Visual_Inspector.exe --selftest` **11 项 OK / PASS**，PYZ 含 `core.pad_reference`，包内配置 `rules-0.5.0`、`footprints-0.3.0`、`403` 信号焊盘、`pad_reference.enabled=true`。
- 新增/修改文件：
  - `core/pcblib_import.py`
  - `core/netlist_import.py`
  - `core/roi_generator.py`
  - `core/component_db.py`
  - `core/inspection_engine.py`
  - `config/system_config.json`
  - `config/footprint_library.json`
  - `projects/OTM500/cad_truth.json`
  - `projects/OTM500/components.json`
  - `projects/OTM500/components_pre_cad_truth_20261110.json.bak`
  - `tests/test_pcblib_netlist.py`
  - `tests/test_cad_truth_roi.py`
  - `reports/Altium输出目录评估_20261110/PcbLib与网表接入报告.md`
  - `reports/Altium输出目录评估_20261110/P0_ROI重建对照.png`
  - `reports/Altium输出目录评估_20261110/原点假设_A_B_关键封装.png`
  - `reports/Altium输出目录评估_20261110/原点假设_A_B_两脚件.png`
  - `reports/Altium输出目录评估_20261110/U26_原点假设放大.png`
  - `core/gerber_render.py`
  - `tools/recompute_gto_evidence.py`
  - `tests/test_gerber_render.py`
  - `reports/Altium输出目录评估_20261110/gto_render.png`（干净版，覆盖旧伪影图）
  - `reports/Altium输出目录评估_20261110/U46_gto_overlay.png`（干净版，覆盖旧伪影图）
  - `reports/Altium输出目录评估_20261110/gto_render_legacy_桥接伪影.png`
  - `reports/Altium输出目录评估_20261110/U46_gto_overlay_legacy_桥接伪影.png`
  - `reports/Altium输出目录评估_20261110/GTO_蓝线伪影修正对照_全板.png`
  - `reports/Altium输出目录评估_20261110/GTO_蓝线伪影修正对照_U46.png`
  - `reports/Altium输出目录评估_20261110/gto_ncc_recalc.json`
  - `tools/build_pad_truth.py`（PcbLib 逐焊盘真值固化/校验）
  - `core/pad_reference.py`（P1 焊盘布局与位移测量）
  - `tests/test_pad_reference.py`（P1 专项回归）
  - `tools/replay_pad_reference.py`（P1 真实板开/关回放）
  - `config/system_config.json`（`pad_reference` 配置）
  - `config/footprint_library.json`（`footprints-0.3.0` / `pad-truth-0.1.0` / 403 信号焊盘）
  - `config/inspection_rules.json`（`rules-0.5.0` / `offset.pad_relative`）
  - `core/inspection_engine.py`（P1 接入、审计字段、summary、capability_notes）
  - `core/report.py`（25 列报表、P1 汇总与 PDF 信息表）
  - `reports/Altium输出目录评估_20261110/P1回放/pad_replay_p1_on.json` / `pad_replay_p1_off.json` / `pad_reference_key_items.json`
  - `reports/Altium输出目录评估_20261110/P1回放/P1_焊盘位移证据_U46.png` / `U26.png` / `U52.png`
  - `reports/Altium输出目录评估_20261110/P1报表样例_20261110/`（Excel / CSV / PDF / JSON / 标注图）

**下一步建议顺序**：P0、#85、P1 已完成；v0.5.1 复核误报修复与产线放行验收已完成并部署 v3b11 冻结包（见下方状态更新）。后续是 P2 梯度 NCC + ≤1.5× 受限二级复核、Bottom 独立四孔标定与 129 项 ROI 重建、IPC-356 补导。不要跳过 P0/P1 直接调丝印权重。

---

## v0.5.1 状态更新（2026-11-20）

- 规则版本 `rules-0.5.0` → **`rules-0.5.1`**；冻结包 v3b10 → **v3b11**，已覆盖 `dist/PCBA_Visual_Inspector_v3/`，exe 与 `_internal` SHA256/内容一致，`--selftest` 12 项 OK。
- 修复两处判定链缺陷：灰度置信度总闸误杀（U2/U26~U29 由焊盘梯度置信度独立满足总闸，灰度原值保留）；保护带项未进离群闸门造成的倒挂（8 项表观偏移复判为跨板散布）。
- OTM500 档案改 `recommended`（IC 四项全检、R/C 只查缺件）。真实板推荐口径 **438/0/2/0**，仅 D19、P7 人工复核；全检 P1 开 419/0/21/0、关 413/1/26/0。
- 合成缺件板 U2/U26/U46/U52 仍全部 `FAIL/漏件`，置信度回退未放行，缺件安全性已验证。
- 一键验收 `PCBA_Visual_Inspector.exe --acceptance` **13/13 断言 PASS**；报表 25→29 列，新增置信度来源/灰度置信度/置信度回退/本体中心证据。
- 权威证据：`V051_产线放行回放/验收结论.json`、`tmp/v051_full_regression_after_pathfix.log`；完整版本脉络见项目根目录 `CHANGELOG.md`。
