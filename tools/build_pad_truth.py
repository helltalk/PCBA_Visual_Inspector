"""P1：把 .PcbLib 的信号焊盘几何固化进封装库配置（pad truth）。

输入是 PcbLibResult.to_dict() 的全量解析结果（含每个封装的全部 pads），
输出写回 config/footprint_library.json 的 pcblib_truth.footprints[*]：
  - signal_pads[]          信号焊盘局部坐标 / 尺寸 / 层（已剔除散热过孔与中心裸露焊盘）
  - signal_pad_center_mm   信号焊盘阵列中心（与既有 pad_center_mm 交叉校验）
  - pad_truth_version / pad_truth_source_sha256 / pad_truth_note

这样运行时只需要 JSON，不依赖 olefile、也不依赖 E: 盘上的 .PcbLib 原件。

用法：
  python tools/build_pad_truth.py [--detail tmp/cad_truth/pcblib.json]
                                  [--config config/footprint_library.json]
                                  [--check-only]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.pcblib_import import FootprintGeometry, Pad  # noqa: E402

DEFAULT_DETAIL = ROOT / "tmp" / "cad_truth" / "pcblib.json"
DEFAULT_CONFIG = ROOT / "config" / "footprint_library.json"
VERSION = "pad-truth-0.1.0"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _reconstruct(entry: dict):
    """用与 P0 完全相同的 signal_pads() 逻辑重建，不另写过滤规则。"""
    pads = [Pad(**p) for p in entry.get("pads", [])]
    fg = FootprintGeometry(
        name=entry.get("name", ""), pads=pads,
        segments=[], primitive_types=entry.get("primitive_types", {}),
        parse_error=entry.get("parse_error", ""),
    )
    pin_count = int(entry.get("net_connected_pins", 0) or 0)
    return fg, fg.signal_pads(pin_count), pin_count


def build(detail_path: Path, cfg_path: Path, write: bool = True):
    detail_path, cfg_path = Path(detail_path), Path(cfg_path)
    detail = json.loads(detail_path.read_text(encoding="utf-8"))
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    truth = cfg.get("pcblib_truth")
    if not truth or not isinstance(truth.get("footprints"), dict):
        raise ValueError("footprint_library.json 缺少 pcblib_truth.footprints")
    fps = truth["footprints"]
    detail_fps = detail.get("footprints", {})
    if not detail_fps:
        raise ValueError("全量 PcbLib 解析结果为空")

    stats = {"footprints": 0, "signal_pads": 0, "skipped": [], "center_mismatch": []}
    for name, entry in detail_fps.items():
        if name not in fps:
            stats["skipped"].append((name, "封装库真值中无此精确名"))
            continue
        fg, signal, pin_count = _reconstruct(entry)
        if not signal:
            stats["skipped"].append((name, "signal_pads() 返回空"))
            continue
        center = fg.pad_center(pin_count)
        old_center = entry.get("pad_center_mm") or [0.0, 0.0]
        if len(old_center) == 2 and any(abs(a - b) > 1e-3
                                        for a, b in zip(center, old_center)):
            stats["center_mismatch"].append((name, center, old_center))
        counted = int(entry.get("signal_pad_count", 0))
        if counted and counted != len(signal):
            stats["center_mismatch"].append((name, len(signal), counted))

        fps[name]["signal_pads"] = [
            {
                "number": str(p.number),
                "x_mm": round(float(p.x_mm), 5),
                "y_mm": round(float(p.y_mm), 5),
                "w_mm": round(float(p.w_mm), 5),
                "h_mm": round(float(p.h_mm), 5),
                "layer": int(p.layer),
            }
            for p in signal
        ]
        fps[name]["signal_pad_center_mm"] = [round(float(v), 4) for v in center]
        stats["footprints"] += 1
        stats["signal_pads"] += len(signal)

    truth["pad_truth_version"] = VERSION
    truth["pad_truth_source_sha256"] = _sha256(detail_path)
    truth["pad_truth_note"] = (
        "P1 焊盘相对位移判据用：signal_pads 由 .PcbLib 全量解析结果经 "
        "FootprintGeometry.signal_pads() 重建，已剔除散热过孔与中心裸露焊盘；"
        "坐标是 Altium 库局部 mm（Y 向上，原点=封装原点），绝不使用 .Net 已连接引脚数过滤物理 pad。"
    )
    meta = cfg.setdefault("meta", {})
    meta["version"] = "footprints-0.3.0"
    meta["pad_truth"] = VERSION

    if write:
        backup = cfg_path.with_name(
            cfg_path.name + ".bak_pad_truth_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
        shutil.copy2(cfg_path, backup)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        stats["backup"] = str(backup)
        stats["written"] = str(cfg_path)
    return cfg, stats


def main():
    ap = argparse.ArgumentParser(description="固化 PcbLib 信号焊盘真值到封装库配置")
    ap.add_argument("--detail", default=str(DEFAULT_DETAIL))
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--check-only", action="store_true",
                    help="只校验现有配置里的 signal_pads，不写文件")
    args = ap.parse_args()

    if args.check_only:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        fps = cfg["pcblib_truth"]["footprints"]
        detail = json.loads(Path(args.detail).read_text(encoding="utf-8"))
        errors = []
        total = 0
        for name, entry in detail["footprints"].items():
            sig = fps.get(name, {}).get("signal_pads")
            if sig is None:
                errors.append((name, "缺 signal_pads"))
                continue
            fg, expect, _ = _reconstruct(entry)
            total += len(expect)
            if len(sig) != len(expect):
                errors.append((name, f"数量 {len(sig)} != {len(expect)}"))
                continue
            for a, b in zip(sig, expect):
                if (a.get("number") != str(b.number)
                        or abs(float(a.get("x_mm", 0)) - b.x_mm) > 1e-5
                        or abs(float(a.get("y_mm", 0)) - b.y_mm) > 1e-5
                        or abs(float(a.get("w_mm", 0)) - b.w_mm) > 1e-5
                        or abs(float(a.get("h_mm", 0)) - b.h_mm) > 1e-5):
                    errors.append((name, f"焊盘几何不一致 {a} != {b}"))
                    break
        print(f"[校验] {len(detail['footprints'])} 封装 / {total} 信号焊盘 / "
              f"错误 {len(errors)}")
        for e in errors[:20]:
            print("  ", e)
        return 1 if errors else 0

    cfg, st = build(Path(args.detail), Path(args.config), write=True)
    print(f"[生成] {st['footprints']} 封装 / {st['signal_pads']} 信号焊盘")
    print(f"[配置] {st.get('written')}")
    print(f"[备份] {st.get('backup')}")
    if st["skipped"]:
        print(f"[跳过] {len(st['skipped'])} 项：{st['skipped'][:5]}")
    if st["center_mismatch"]:
        print(f"[警告] {len(st['center_mismatch'])} 项中心/数量不一致："
              f"{st['center_mismatch'][:5]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
