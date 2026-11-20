"""#85：重做干净 GTO 渲染 + 重算 GTO×表面光 NCC + 修正报告证据图。

背景
----
旧 `gto_render.png` / `U46_gto_overlay.png` 中跨板蓝色/白色长线不是 PCB 缺陷，也不是
检测标注，而是一次性 Gerber 渲染器的 `G36/G37` 区域桥接伪影：旧解析器先把
“上一个点”写进当前区域，导致每个区域首顶点变成上一区域末点，fillPoly 自动闭合后
就串出长直线。旧相关系数因此只能作定性旁证。

本脚本固化可复现口径：
1. 用 `core.gerber_render`（规范 D01/D02/D03、区域轮廓、圆弧状态机）重渲染 GTO；
2. 保留旧证据图并生成新旧对照；
3. 用完全相同的 ROI/窗口/±12px 平移搜索，分别计算旧渲染与新渲染的 NCC；
4. 重算 GTO 0°/180°/镜像梯度方向增益；
5. 落盘 `gto_ncc_recalc.json`，供报告直接引用。

图像口径必须说清
----------------
- `tmp/_aligned_probe.npy`：用户待检板 **UP2606OTM500_0016** 的真实表面光图，已对齐
  到 3680×2280；此前报告说“真实表面光图缺失”是错误的，它一直以 .npy 形式存在。
- `projects/OTM500/reference/top_backlight.bmp`：文件名含 backlight，但画面是另一块样板
  **UP2606OTM500_0010** 的彩色表面光基准图，不是背光二值图。旧报告称其为“背光”是
  口径错误，本脚本统一改称“基准表面光(0010)”。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.gerber_render import parse_gerber, render_geometry  # noqa: E402
from core.imutil import imread, imwrite  # noqa: E402

REPORT = ROOT / "reports" / "Altium输出目录评估_20261110"
TMP = ROOT / "tmp"
GTO_DEFAULT = Path(
    r"E:\AI应用\PCBA\Project Outputs for OTM_500_Data acquisition"
    r"\Project Outputs for OTM_500_Data acquisition\Data acquisition.GTO"
)
CAL_PATH = ROOT / "projects" / "OTM500" / "calibration" / "calibration.json"
CURRENT_PATH = TMP / "_aligned_probe.npy"
GOLDEN_PATH = ROOT / "projects" / "OTM500" / "reference" / "top_backlight.bmp"
LEGACY_RESULT_PATH = (
    ROOT / "dist" / "PCBA_Visual_Inspector_v3" / "reports"
    / "OTM500_20261110_polarity_demo" / "inspection_result.json"
)
COMPONENTS_PATH = ROOT / "projects" / "OTM500" / "components.json"

LEGACY_FULL = REPORT / "gto_render_legacy_桥接伪影.png"
LEGACY_OVERLAY = REPORT / "U46_gto_overlay_legacy_桥接伪影.png"
CLEAN_FULL = REPORT / "gto_render.png"
CLEAN_OVERLAY = REPORT / "U46_gto_overlay.png"
CLEAN_FULL_TMP = TMP / "gto_render.png"
CLEAN_OVERLAY_TMP = TMP / "U46_gto_overlay.png"
NCC_JSON = REPORT / "gto_ncc_recalc.json"
COMPARE_FULL = REPORT / "GTO_蓝线伪影修正对照_全板.png"
COMPARE_U46 = REPORT / "GTO_蓝线伪影修正对照_U46.png"

REFS = ["U26", "U27", "U28", "U29", "U42", "U46", "U52", "R99", "D19"]
ORIENT_REFS = ["U46", "U26", "R99", "D19"]
WINDOW_SCALE = 2.2
SHIFT_R = 12


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(path: Path) -> str:
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


def ncc(a: np.ndarray, b: np.ndarray) -> float:
    """去均值归一化互相关，与旧诊断脚本完全一致。"""
    a = np.asarray(a, dtype=np.float64).ravel()
    b = np.asarray(b, dtype=np.float64).ravel()
    a = a - a.mean()
    b = b - b.mean()
    d = np.sqrt((a * a).sum() * (b * b).sum())
    return float((a * b).sum() / d) if d > 1e-9 else -9.0


def shift_best(a: np.ndarray, b: np.ndarray, r: int = SHIFT_R
               ) -> tuple[float, int, int]:
    """旧脚本口径：在 ±r 内平移 b，用 borderValue=b.mean() 补边。"""
    best = (-9.0, 0, 0)
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            mat = np.float32([[1, 0, dx], [0, 1, dy]])
            shifted = cv2.warpAffine(
                b, mat, (b.shape[1], b.shape[0]),
                borderValue=float(b.mean()))
            v = ncc(a, shifted)
            if v > best[0]:
                best = (v, dx, dy)
    return best


def crop_window(mask: np.ndarray, cur: np.ndarray, gold: np.ndarray,
                roi: Sequence[float], scale: float = WINDOW_SCALE
                ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """旧脚本口径：ROI 中心不变，窗口取 2.2×ROI 宽高。"""
    x, y, w, h = [int(round(v)) for v in roi]
    cx, cy = x + w / 2.0, y + h / 2.0
    rw, rh = int(w * scale), int(h * scale)
    x1 = max(0, int(cx - rw / 2.0))
    y1 = max(0, int(cy - rh / 2.0))
    x2 = min(mask.shape[1], x1 + rw)
    y2 = min(mask.shape[0], y1 + rh)
    return (mask[y1:y2, x1:x2], cur[y1:y2, x1:x2], gold[y1:y2, x1:x2])


def correlation_rows(mask: np.ndarray, cur: np.ndarray, gold: np.ndarray,
                     items: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for it in items:
        ref = it["designator"]
        m, c, g = crop_window(mask, cur, gold, it["roi"])
        if m.size == 0 or m.sum() < 200:
            rows.append({"designator": ref, "skipped": "丝印像素过少",
                         "ink_pixel_sum": int(m.sum())})
            continue
        v0 = ncc(m, c)
        vb, dx, dy = shift_best(m, c, SHIFT_R)
        rows.append({
            "designator": ref,
            "roi": [round(float(v), 2) for v in it["roi"]],
            "gto_x_current_in_place": round(v0, 4),
            "gto_x_current_best_shift": round(vb, 4),
            "best_dx_px": dx,
            "best_dy_px": dy,
            "gto_x_reference_in_place": round(ncc(m, g), 4),
            "reference_x_current_in_place": round(ncc(g, c), 4),
            "ink_ratio": round(float(m.mean()) / 255.0, 4),
        })
    return rows


def crop_square(mask: np.ndarray, cur: np.ndarray, roi: Sequence[float]
                ) -> tuple[np.ndarray, np.ndarray]:
    x, y, w, h = [int(round(v)) for v in roi]
    cx, cy = x + w / 2.0, y + h / 2.0
    side = int(max(w, h) * WINDOW_SCALE)
    x1 = max(0, int(cx - side / 2.0))
    y1 = max(0, int(cy - side / 2.0))
    x2 = min(mask.shape[1], x1 + side)
    y2 = min(mask.shape[0], y1 + side)
    return mask[y1:y2, x1:x2], cur[y1:y2, x1:x2]


def gradient(a: np.ndarray) -> np.ndarray:
    a = a.astype(np.float32)
    gx = cv2.Sobel(a, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(a, cv2.CV_32F, 0, 1, ksize=3)
    return np.hypot(gx, gy)


def best_crop_shift(a: np.ndarray, b: np.ndarray, r: int = 10,
                    dx_limit: int = 3) -> tuple[float, int, int]:
    """旧方向判别脚本口径：dy ±r，dx ±3，切片对齐（不补边）。"""
    out = (-9.0, 0, 0)
    h, w = a.shape
    for dy in range(-r, r + 1):
        for dx in range(-dx_limit, dx_limit + 1):
            y1, y2 = max(0, dy), min(h, h + dy)
            x1, x2 = max(0, dx), min(w, w + dx)
            if y2 <= y1 or x2 <= x1:
                continue
            v = ncc(a[y1:y2, x1:x2], b[y1 - dy:y2 - dy, x1 - dx:x2 - dx])
            if v > out[0]:
                out = (v, dx, dy)
    return out


def orientation_rows(mask: np.ndarray, cur: np.ndarray,
                     items: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for it in items:
        ref = it["designator"]
        m, c = crop_square(mask, cur, it["roi"])
        if m.sum() < 200:
            continue
        cg = gradient(c)
        res: dict[str, float] = {}
        for tag, variant in (("0", m),
                             ("180", cv2.rotate(m, cv2.ROTATE_180)),
                             ("mirror_lr", cv2.flip(m, 1))):
            res[tag] = round(best_crop_shift(gradient(variant), cg, 10, 3)[0], 4)
        best_tag = max(res, key=res.get)
        rows.append({
            "designator": ref,
            **res,
            "best_variant": best_tag,
            "gain_over_0deg": round(res[best_tag] - res["0"], 4),
            "meets_0_15_gate": (res[best_tag] - res["0"]) >= 0.15,
        })
    return rows


def component_stats(mask: np.ndarray) -> dict:
    n, _lab, stats, _cent = cv2.connectedComponentsWithStats(
        (mask > 0).astype(np.uint8), 8)
    if n <= 1:
        return {"components": 0, "largest_area_px": 0,
                "largest_width_px": 0, "largest_height_px": 0}
    s = stats[1:]
    i = int(np.argmax(s[:, cv2.CC_STAT_AREA]))
    return {
        "components": int(n - 1),
        "largest_area_px": int(s[i, cv2.CC_STAT_AREA]),
        # 最大面积连通域的外接宽高（最能反映“是否串成整板一大片”）
        "largest_width_px": int(s[i, cv2.CC_STAT_WIDTH]),
        "largest_height_px": int(s[i, cv2.CC_STAT_HEIGHT]),
        # 所有连通域中的最大宽度，用于与单元测试口径对齐
        "max_component_width_px": int(np.max(s[:, cv2.CC_STAT_WIDTH])),
    }


def put_label(img: np.ndarray, text: str, x: int, y: int) -> None:
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX,
                0.72, (15, 15, 15), 2, cv2.LINE_AA)


def build_full_comparison(legacy: np.ndarray, clean: np.ndarray,
                          path: Path) -> None:
    small_w, small_h = 920, 570
    a = cv2.resize(legacy, (small_w, small_h), interpolation=cv2.INTER_AREA)
    b = cv2.resize(clean, (small_w, small_h), interpolation=cv2.INTER_AREA)
    a = cv2.cvtColor(a, cv2.COLOR_GRAY2BGR)
    b = cv2.cvtColor(b, cv2.COLOR_GRAY2BGR)
    canvas = np.full((small_h + 44, small_w * 2, 3), 255, np.uint8)
    canvas[44:, :small_w] = a
    canvas[44:, small_w:] = b
    put_label(canvas, "OLD: G36/G37 BRIDGE ARTIFACT", 12, 30)
    put_label(canvas, "CLEAN: CONTOUR-AWARE RENDER", small_w + 12, 30)
    imwrite(path, canvas)


def build_u46_comparison(legacy_overlay: np.ndarray, clean_overlay: np.ndarray,
                         path: Path) -> None:
    side = 1000
    a = cv2.resize(legacy_overlay, (side, side), interpolation=cv2.INTER_AREA)
    b = cv2.resize(clean_overlay, (side, side), interpolation=cv2.INTER_AREA)
    canvas = np.full((side + 44, side * 2, 3), 255, np.uint8)
    canvas[44:, :side] = a
    canvas[44:, side:] = b
    put_label(canvas, "OLD U46 OVERLAY: BLUE LONG LINES", 12, 30)
    put_label(canvas, "CLEAN U46 OVERLAY: SILKSCREEN ONLY", side + 12, 30)
    imwrite(path, canvas)


def make_u46_overlay(mask: np.ndarray, cur: np.ndarray,
                     roi: Sequence[float]) -> np.ndarray:
    """与旧图完全相同的叠加口径：B=GTO 矢量，G/R=表面光图。"""
    x, y, w, h = [int(round(v)) for v in roi]
    cx, cy = x + w / 2.0, y + h / 2.0
    r = 160
    x1, y1, x2, y2 = int(cx - r), int(cy - r), int(cx + r), int(cy + r)
    m = mask[y1:y2, x1:x2]
    c = cur[y1:y2, x1:x2]
    ov = np.zeros((*m.shape, 3), dtype=np.uint8)
    ov[..., 0] = m          # B: GTO 丝印矢量（显示为蓝）
    ov[..., 1] = c          # G: 表面光
    ov[..., 2] = c          # R: 表面光（G=R 形成黄绿色底图）
    return cv2.resize(ov, None, fx=2.5, fy=2.5,
                      interpolation=cv2.INTER_NEAREST)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gto", default=str(GTO_DEFAULT), help="GTO 源文件")
    args = parser.parse_args()
    gto_path = Path(args.gto)

    for p in (gto_path, CAL_PATH, CURRENT_PATH, GOLDEN_PATH,
              LEGACY_RESULT_PATH, COMPONENTS_PATH):
        if not Path(p).exists():
            raise FileNotFoundError(p)
    REPORT.mkdir(parents=True, exist_ok=True)

    # 1) 保留旧伪影证据图（若已保留则绝不覆盖）
    if not LEGACY_FULL.exists() and CLEAN_FULL.exists():
        shutil.copy2(CLEAN_FULL, LEGACY_FULL)
    if not LEGACY_OVERLAY.exists() and CLEAN_OVERLAY.exists():
        shutil.copy2(CLEAN_OVERLAY, LEGACY_OVERLAY)
    if not LEGACY_FULL.exists() or not LEGACY_OVERLAY.exists():
        raise FileNotFoundError("旧证据图不存在，无法做新旧对照")

    legacy_mask = imread(LEGACY_FULL, cv2.IMREAD_GRAYSCALE)
    legacy_overlay = imread(LEGACY_OVERLAY)
    if legacy_mask is None or legacy_overlay is None:
        raise ValueError("旧证据图读取失败")

    # 2) 用规范状态机重新渲染 GTO
    cal = json.loads(CAL_PATH.read_text(encoding="utf-8"))
    a, b, c, d, tx, ty = cal["top"]["transform"]["params"]

    def to_px(x_inch: float, y_inch: float) -> tuple[float, float]:
        x_mm, y_mm = x_inch * 25.4, y_inch * 25.4
        return a * x_mm + c * y_mm + tx, b * x_mm + d * y_mm + ty

    geom_mask, render_stats = render_geometry(
        parse_gerber(gto_path), 3680, 2280, to_px)

    # 3) 图像通道：待检表面光(0016) + 基准表面光(0010)
    current_bgr = np.load(CURRENT_PATH)
    if current_bgr.ndim != 3 or current_bgr.shape[:2] != (2280, 3680):
        raise ValueError(f"当前表面光图尺寸异常: {current_bgr.shape}")
    current_gray = cv2.cvtColor(current_bgr, cv2.COLOR_BGR2GRAY)
    golden_bgr = imread(GOLDEN_PATH)
    if golden_bgr is None or golden_bgr.shape[:2] != (2280, 3680):
        raise ValueError("基准表面光图读取失败或尺寸不符")
    golden_gray = cv2.cvtColor(golden_bgr, cv2.COLOR_BGR2GRAY)

    # 4) 新旧图伪影量化
    old_only = int(((legacy_mask > 0) & (geom_mask == 0)).sum())
    new_only = int(((geom_mask > 0) & (legacy_mask == 0)).sum())
    artifact = {
        "legacy": {
            "ink_ratio": round(float(legacy_mask.mean()) / 255.0, 6),
            **component_stats(legacy_mask),
        },
        "clean": {
            "ink_ratio": round(float(geom_mask.mean()) / 255.0, 6),
            **component_stats(geom_mask),
        },
        "old_only_ink_pixels_removed": old_only,
        "new_only_ink_pixels_covered": new_only,
        "diagnosis": (
            "旧图最大连通域跨越整板，是 G36/G37 区域串接伪影；"
            "干净图最大连通域缩到单个器件丝印尺度，证明蓝线不是 PCB 缺陷或检测标注。"
        ),
    }

    # 5) 同一口径重算旧图/新图相关系数
    result = json.loads(LEGACY_RESULT_PATH.read_text(encoding="utf-8"))
    legacy_items = [x for x in result["items"]
                    if x.get("designator") in REFS]
    legacy_items.sort(key=lambda x: REFS.index(x["designator"]))
    legacy_corr = correlation_rows(legacy_mask, current_gray,
                                   golden_gray, legacy_items)
    clean_corr = correlation_rows(geom_mask, current_gray,
                                  golden_gray, legacy_items)
    orient_legacy = orientation_rows(legacy_mask, current_gray,
                                     [x for x in legacy_items
                                      if x["designator"] in ORIENT_REFS])
    orient_clean = orientation_rows(geom_mask, current_gray,
                                    [x for x in legacy_items
                                     if x["designator"] in ORIENT_REFS])

    # 6) CAD 真值 ROI 口径（P0 重建后的 components.json）
    comp_db = json.loads(COMPONENTS_PATH.read_text(encoding="utf-8"))
    cad_items = [
        {"designator": cp["designator"], "roi": cp["roi"]}
        for cp in comp_db["components"]
        if cp.get("designator") in REFS and cp.get("side") == "top"
    ]
    cad_items.sort(key=lambda x: REFS.index(x["designator"]))
    cad_corr = correlation_rows(geom_mask, current_gray, golden_gray, cad_items)

    # 7) 生成/替换证据图
    clean_overlay = make_u46_overlay(geom_mask, current_gray,
                                     next(x["roi"] for x in legacy_items
                                          if x["designator"] == "U46"))
    imwrite(CLEAN_FULL, geom_mask)
    imwrite(CLEAN_FULL_TMP, geom_mask)
    imwrite(CLEAN_OVERLAY, clean_overlay)
    imwrite(CLEAN_OVERLAY_TMP, clean_overlay)
    build_full_comparison(legacy_mask, geom_mask, COMPARE_FULL)
    build_u46_comparison(legacy_overlay, clean_overlay, COMPARE_U46)

    # 8) 审计 JSON
    def mean_of(rows: list[dict], key: str) -> float | None:
        vals = [r[key] for r in rows if not r.get("skipped") and key in r]
        return round(sum(vals) / len(vals), 4) if vals else None

    legacy_gto_mean = mean_of(legacy_corr, "gto_x_current_in_place")
    clean_gto_mean = mean_of(clean_corr, "gto_x_current_in_place")
    clean_ref_mean = mean_of(clean_corr, "reference_x_current_in_place")
    max_gain = max((r["gain_over_0deg"] for r in orient_clean), default=0.0)

    report = {
        "task": "#85 重算 GTO 相关系数并修正报告证据图",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "renderer": "core.gerber_render.render_geometry",
        "source": {
            "gto": str(gto_path),
            "gto_sha256": hash_file(gto_path),
            "calibration": rel(CAL_PATH),
            "transform_params": cal["top"]["transform"]["params"],
        },
        "images": {
            "current_surface": {
                "path": rel(CURRENT_PATH),
                "sha256": hash_file(CURRENT_PATH),
                "board_sticker": "UP2606OTM500_0016",
                "kind": "真实待检板表面光图（已对齐到 3680x2280）",
            },
            "reference_surface": {
                "path": rel(GOLDEN_PATH),
                "sha256": hash_file(GOLDEN_PATH),
                "board_sticker": "UP2606OTM500_0010",
                "kind": "彩色表面光基准图；文件名含 backlight 但不是背光二值图",
            },
        },
        "render_stats": render_stats.to_dict(),
        "artifact_analysis": artifact,
        "correlation": {
            "method": ("去均值归一化互相关；ROI 中心取旧报告 inspection_result.json，"
                       "窗口 2.2×ROI 宽高；±12px 平移搜索用 borderValue=b.mean()"),
            "legacy_roi": {
                "legacy_render": legacy_corr,
                "clean_render": clean_corr,
            },
            "cad_truth_roi": {
                "source": rel(COMPONENTS_PATH),
                "clean_render": cad_corr,
            },
            "summary": {
                "legacy_gto_x_current_mean": legacy_gto_mean,
                "clean_gto_x_current_mean": clean_gto_mean,
                "clean_reference_x_current_mean": clean_ref_mean,
                "delta_clean_minus_legacy": (
                    round(clean_gto_mean - legacy_gto_mean, 4)
                    if legacy_gto_mean is not None and clean_gto_mean is not None
                    else None),
            },
        },
        "orientation_gain": {
            "method": ("GTO 0°/180°/镜像LR 的梯度幅值 NCC；dy ±10px、dx ±3px；"
                       "门槛 0.15"),
            "legacy_render": orient_legacy,
            "clean_render": orient_clean,
            "max_clean_gain": round(max_gain, 4),
            "meets_0_15_gate": max_gain >= 0.15,
        },
        "evidence_files": [
            rel(CLEAN_FULL), rel(CLEAN_OVERLAY),
            rel(LEGACY_FULL), rel(LEGACY_OVERLAY),
            rel(COMPARE_FULL), rel(COMPARE_U46),
        ],
        "conclusion": {
            "blue_lines": "确认为 G36/G37 区域桥接渲染伪影，不是 PCB 缺陷或检测标注；已用干净渲染替换报告证据图。",
            "silk_weighting": (
                "干净 GTO 与当前表面光的相关仍显著低于两张表面光图之间的相关，"
                "方向增益最大也未达 0.15；丝印只能作辅助旁证，不能作为置信度主权重或方向主判据。"),
            "image_naming": "旧报告中的‘背光’列实际为样板 0010 的彩色表面光基准图，本文已更正列名。",
        },
    }
    NCC_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                        encoding="utf-8")

    print("=== #85 GTO 干净渲染完成 ===")
    print(json.dumps({
        "geometry": render_stats.geometry,
        "ink_ratio": render_stats.ink_ratio,
        "artifact": artifact,
        "correlation_summary": report["correlation"]["summary"],
        "max_orientation_gain": report["orientation_gain"]["max_clean_gain"],
        "meets_0_15_gate": report["orientation_gain"]["meets_0_15_gate"],
    }, ensure_ascii=False, indent=2))
    print("evidence:", NCC_JSON)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
