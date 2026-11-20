"""PCBA Visual Inspector — 离线 Windows 桌面软件入口。

用法：
    python main.py              启动图形界面
    python main.py --selftest   运行核心链路自检（不写用户数据库）
    python main.py --acceptance 运行 v0.5.1 产线放行验收（源码/冻结均可）
"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def selftest():
    """用出厂 OTM500 真实文件跑通 解析 → 标定 → ROI → 检验 → 报告 全链路。"""
    import csv
    import json
    import tempfile
    from core.bom_parser import parse_bom
    from core.pickplace_parser import parse_pickplace
    from core.component_db import merge
    from core.image_registration import CalibrationSet, map_components
    from core.roi_generator import RuleBook, generate_rois
    from core.imutil import imread
    from core.inspection_engine import run_inspection
    from core.report import export_excel, export_csv, export_pdf
    from core.paths import config_path, project_dir, FROZEN, RES_DIR

    ok = []
    def check(name, cond, detail=""):
        ok.append(bool(cond))
        print(f"  [{'OK' if cond else 'FAIL'}] {name} {detail}")

    print("PCBA Visual Inspector — 核心链路自检")
    root = project_dir("OTM500")
    # 冻结包尚未 seed 用户数据目录时，自检直接读 _internal 里的出厂资源
    if FROZEN and not (root / "project.json").is_file():
        root = RES_DIR / "projects" / "OTM500"
    bom = parse_bom(root / "bom" / "1.xlsx")
    pnp = parse_pickplace(root / "coordinates" / "Pick Place for Data acquisition.csv")
    check("BOM 解析", bom.count == 569 and not bom.issues, f"{bom.count} 位号 / {bom.fmt}")
    check("坐标解析", pnp.count == 569 and pnp.units == "mil",
          f"{pnp.count} 记录 / Top {pnp.layers.get('TopLayer')}")
    db = merge(bom, pnp, model="OTM500")
    check("交叉核对", not db.check.bom_only and not db.check.pnp_only
          and not db.check.duplicates_bom, db.check.report_lines()[1])
    cs = CalibrationSet.load(root / "calibration" / "calibration.json")
    check("标定加载", bool(cs.top.transform), cs.top.verified_note)
    cfg = json.loads(config_path("system_config.json").read_text(encoding="utf-8"))
    from core import polarity
    rules = json.loads(config_path("inspection_rules.json").read_text(encoding="utf-8"))
    check("极性自动判退口径",
          rules["meta"]["version"] == "rules-0.5.1"
          and rules["orientation"]["polar_reverse_policy"] == "fail"
          and polarity.classify("U26", footprint="QFN-32", family="ESTIMATED",
                                symmetry_deg=180, rules=rules)["kind"] == "polar"
          and polarity.classify("R99", footprint="R0603", family="CHIP_0603",
                                symmetry_deg=180, rules=rules)["kind"] == "nonpolar",
          f"{rules['meta']['version']} / {rules['orientation']['polar_reverse_policy']}")
    mapped = map_components(db, cs, "top", image_wh=(3680, 2280))
    check("位号映射", mapped["mapped"] == 440 and not mapped["outside"],
          f"{mapped['mapped']} 个正面位号 / 越界 {len(mapped['outside'])}")
    book = RuleBook()
    st = generate_rois(db, cs, "top", book, image_wh=(3680, 2280), cfg=cfg)
    check("ROI 生成", st["generated"] == 440, f"估算尺寸 {st['estimated']} 项")
    pad_cfg = cfg.get("pad_reference", {})
    sop6 = book.footprint_info("SOP 6")
    check("P1 焊盘真值",
          pad_cfg.get("enabled") is True
          and len(sop6.signal_pads) == 6
          and rules["offset"]["pad_relative"]["cad_guard_override"] is True,
          f"{len(sop6.signal_pads)} 焊盘 / 顶层 {pad_cfg.get('pad_layers_top')}")
    pr = rules["offset"]["pad_relative"]
    cfo = pr.get("confidence_gate_override", {}) or {}
    check("v0.5.1 复核修复开关",
          bool(cfo.get("enabled"))
          and float(cfo.get("min_pad_ncc", 0)) >= 0.70
          and float(cfo.get("min_center_evidence", 0)) > 0
          and bool((pr.get("protection_band_gate", {}) or {}).get("enabled")),
          "置信度证据回退 + 保护带离群闸门均为 enabled")
    img = imread(root / "reference" / "top_backlight.bmp")
    check("标准图读取", img is not None and img.shape[1] == 3680,
          "" if img is None else f"{img.shape[1]}×{img.shape[0]}")

    if img is not None:
        with tempfile.TemporaryDirectory(prefix="pvi_selftest_") as td:
            res = run_inspection(img, img, db, cs, "top", book=book, cfg=cfg,
                                 out_dir=td, auto_align=False,
                                 golden_path=str(root / "reference" / "top_backlight.bmp"),
                                 limit=30, save_crops=False)
            check("检验引擎", res.summary["FAIL"] == 0 and len(res.items) == 30,
                  f"自检图零误报 / {res.summary}")
            excel = export_excel(res, Path(td) / "t.xlsx")
            csvf = export_csv(res, Path(td) / "t.csv")
            pdf = export_pdf(res, Path(td) / "t.pdf")
            with open(csvf, encoding="utf-8-sig", newline="") as f:
                header = next(csv.reader(f))
            from openpyxl import load_workbook
            wb = load_workbook(excel, read_only=True, data_only=True)
            try:
                ws = wb["全量结果"]
                ncols = ws.max_column
            finally:
                wb.close()
            need = ("置信度来源", "灰度置信度", "置信度回退", "本体中心证据",
                    "焊盘位移(px)", "相对偏移(mm)", "焊盘判据")
            check("报告 v0.5.1 审计列",
                  len(header) == 29 and ncols == 29
                  and all(k in header for k in need),
                  f"CSV {len(header)} 列 / XLSX {ncols} 列")
            check("报告导出", excel.exists() and csvf.exists() and pdf.exists())
    print("SELFTEST:", "PASS" if all(ok) else "FAIL")
    return 0 if all(ok) else 1


def _run_acceptance():
    """让源码与冻结 exe 共用 tools/replay_pad_reference.py --acceptance。"""
    import runpy
    from core.paths import RES_DIR, REPORTS_DIR, TMP_DIR

    candidates = [RES_DIR / "tools" / "replay_pad_reference.py",
                  ROOT / "tools" / "replay_pad_reference.py"]
    script = next((p for p in candidates if p.is_file()), None)
    if script is None:
        raise FileNotFoundError(
            "找不到产线放行验收脚本，请确认冻结包包含 "
            "_internal/tools/replay_pad_reference.py："
            + " / ".join(str(p) for p in candidates))

    # 只创建用户可写目录；工程档案与配准图由脚本自行优先用户目录、回退出厂资源。
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    extra = [a for a in sys.argv[2:] if a != "--acceptance"]
    old_argv = sys.argv
    sys.argv = [str(script), "--acceptance"] + extra
    try:
        runpy.run_path(str(script), run_name="__main__")
        return 0
    except SystemExit as e:
        code = e.code
        if code is None or code is False:
            return 0
        if isinstance(code, int):
            return code
        print(f"[验收] 非整数退出码：{code}")
        return 1
    finally:
        sys.argv = old_argv


def main():
    if "--acceptance" in sys.argv:
        # 冻结为 windowed 程序时 stdout 不可用，把验收日志写到 exe 同目录。
        if getattr(sys, "frozen", False):
            log = Path(sys.executable).resolve().parent / "acceptance.log"
            with open(log, "w", encoding="utf-8") as f:
                old_out, old_err = sys.stdout, sys.stderr
                sys.stdout = sys.stderr = f
                try:
                    return _run_acceptance()
                except Exception:
                    traceback.print_exc(file=f)
                    return 1
                finally:
                    sys.stdout, sys.stderr = old_out, old_err
        try:
            return _run_acceptance()
        except Exception:
            traceback.print_exc()
            return 1

    if "--selftest" in sys.argv:
        # 冻结为 windowed 程序时 stdout 不可用，把自检结果写到 exe 同目录日志
        if getattr(sys, "frozen", False):
            log = Path(sys.executable).resolve().parent / "selftest.log"
            with open(log, "w", encoding="utf-8") as f:
                old_out, old_err = sys.stdout, sys.stderr
                sys.stdout = sys.stderr = f
                try:
                    return selftest()
                except Exception:
                    traceback.print_exc(file=f)
                    return 1
                finally:
                    sys.stdout, sys.stderr = old_out, old_err
        try:
            return selftest()
        except Exception:
            traceback.print_exc()
            return 1
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QFont
    from gui.main_window import MainWindow
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # 界面含大量中文标签，显式指定中文字体避免部分环境回退成方块
    app.setFont(QFont("Microsoft YaHei", 9))
    app.setApplicationName("PCBA Visual Inspector")
    w = MainWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
