"""从机械层 / 坐标表导入四安装孔的 CAD 坐标，做到标定零手敲。

支持的源文件（按扩展名 + 内容自动判别）：
  - CSV / TSV / TXT 坐标表：Altium「孔位表」、通用 x,y[,直径] 文本均可。
  - DXF：机械层 / 板框图里的 CIRCLE 实体（圆心 + 半径 → 直径）。
  - Gerber 机械层 / NPTH 层（.gbr/.gm1/.gko/.gml 等）：圆型 aperture 的 D03 闪孔。
  - Excellon 钻孔文件（.txt/.drl/.drd，如 Altium 的 NC Drill `*.TXT`）：解析 M48 头、
    T 刀具直径、INCH/METRIC 与 2:5 坐标格式，自动从全部孔中挑出 4 个最大直径的安装孔
    （OTM500 实测即为 T14，Φ3.5mm，四角各一）。

对外主入口：
  import_mounting_holes(path) -> {"ok", "holes":[{name,x_mm,y_mm,diameter_mm}], "note"}
  save_mounting_holes(holes, path) / load_mounting_holes(path)
  match_and_fit_four_holes(pixel_holes, cad_holes, ...) -> 最佳仿射变换 + 残差

像素孔来自 vision.hole_detection.detect_mounting_holes；CAD 孔来自本模块导入。
两者各 4 个，自动按全排列（4!=24）匹配求最小残差，对排序 / Y 镜像方向完全容错。
"""
from __future__ import annotations

import csv
import itertools
import json
import re
from pathlib import Path

from core.coordinate_transform import Fiducial, fit_transform, evaluate
from vision.hole_detection import _assign_numbers


# ---------------- 统一数据结构 ----------------
def _hole(name, x_mm, y_mm, diameter_mm=None):
    return {"name": str(name), "x_mm": float(x_mm), "y_mm": float(y_mm),
            "diameter_mm": (float(diameter_mm) if diameter_mm is not None else None)}


# ---------------- 格式判别 ----------------
_GERBER_EXT = (".gbr", ".ger", ".gm1", ".gm2", ".gko", ".gml", ".gtl", ".gto",
               ".gtp", ".gbo", ".gbl", ".gbp", ".gbs", ".pho", ".art")
_EXCELLON_EXT = (".drl", ".drd", ".txt")


def _looks_excellon(head: str):
    h = head.upper()
    if "M48" in h or "M30" in h:
        return True
    if re.search(r"INCH|METRIC", h) and ("LZ" in h or "TZ" in h or "FILE_FORMAT" in h):
        return True
    # 形如 T1C0.00787 或 T1F00S00C0.00787 的刀具定义
    if re.search(r"T\d+(?:F\d+S\d+)?C[\d.]+", h):
        return True
    return False


def _detect_format(path: str):
    ext = Path(path).suffix.lower()
    if ext == ".dxf":
        return "dxf"
    if ext in _GERBER_EXT:
        return "gerber"
    # .txt / 无扩展名：内容嗅探，Excellon 优先（否则易误判为坐标表）
    try:
        head = Path(path).read_text(encoding="utf-8", errors="ignore")[:4000]
    except Exception:
        return "table"
    if _looks_excellon(head):
        return "excellon"
    if "SECTION" in head.upper() and "ENTITIES" in head.upper():
        return "dxf"
    if "G04" in head or re.search(r"%FS[LA]X", head) or "%MO" in head or "M02" in head:
        return "gerber"
    return "table"


# ---------------- CSV / TSV / TXT 坐标表 ----------------
# 列角色：0 名称 / 1 X / 2 Y / 3 直径。覆盖常见表头写法（含括号、方括号、单位）。
_COL_ROLE = [
    (r"(?i)(name|designator|ref|标识|名称|位号|标号)"),
    (r"(?i)(^x$|x\s*\(?\s*m?\s*m?\s*\)?|x[\s_]*坐标|cad[\s_]*x|位置\s*x|横坐标|pos[\s_]*x)"),
    (r"(?i)(^y$|y\s*\(?\s*m?\s*m?\s*\)?|y[\s_]*坐标|cad[\s_]*y|位置\s*y|纵坐标|pos[\s_]*y)"),
    (r"(?i)(dia|diameter|直径|孔径|Ø|phi|r\.?|半径|size)"),
]


def _role_of(header: str):
    for i, pat in enumerate(_COL_ROLE):
        if re.search(pat, header):
            return i  # 0 name, 1 x, 2 y, 3 diameter
    return -1


def _parse_table(path: str):
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    # 探测分隔符
    delim = ","
    for cand in (",", ";", "\t", r"\s+"):
        cols = [len(re.split(cand, ln.rstrip())) for ln in text.splitlines() if ln.strip()]
        if cols and max(cols) >= 3 and max(cols) == min(cols):
            delim = cand
            break
    rows = list(csv.reader(text.splitlines(), delimiter=delim if delim != r"\s+" else None,
                           skipinitialspace=True)) if delim != r"\s+" else \
        [ln.split() for ln in text.splitlines() if ln.strip()]
    rows = [r for r in rows if r and any(c.strip() for c in r)]
    if not rows:
        return [], "未解析到任何数据行"

    header = rows[0]
    has_header = any(_role_of(h) >= 0 for h in header)
    if has_header:
        roles = [_role_of(h) for h in header]
        data = rows[1:]
    else:
        # 无表头：假设列序为 [name?] x y [dia]，靠数值性推断
        roles = []
        data = rows
        # 先统计各列是否全数值
        ncol = max(len(r) for r in rows)
        numeric = [all(re.match(r"^-?\d+(\.\d+)?$", (r[c].strip() if c < len(r) else ""))
                       for r in rows if c < len(r) and r[c].strip()) for c in range(ncol)]
        # 选两个数值列作 x,y（优先中间列），其余作 name / dia
        num_idx = [c for c in range(ncol) if numeric[c]]
        if len(num_idx) >= 2:
            xc, yc = num_idx[0], num_idx[1]
            dia_c = num_idx[2] if len(num_idx) > 2 else -1
            name_c = next((c for c in range(ncol) if not numeric[c]), -1)
            roles = []
            for c in range(ncol):
                if c == xc:
                    roles.append(1)
                elif c == yc:
                    roles.append(2)
                elif c == dia_c:
                    roles.append(3)
                elif c == name_c:
                    roles.append(0)
                else:
                    roles.append(-1)
        else:
            roles = [-1] * ncol

    holes = []
    for r in data:
        if len(r) < 2:
            continue
        name = x = y = dia = None
        for c, role in enumerate(roles):
            if c >= len(r):
                continue
            val = r[c].strip()
            if role == 0:
                name = val
            elif role == 1:
                try:
                    x = float(val.replace(",", "."))
                except ValueError:
                    continue
            elif role == 2:
                try:
                    y = float(val.replace(",", "."))
                except ValueError:
                    continue
            elif role == 3:
                try:
                    dia = float(val.replace(",", "."))
                except ValueError:
                    pass
        if x is None or y is None:
            continue
        holes.append(_hole(name or f"H{len(holes) + 1}", x, y, dia))
    return holes, f"坐标表解析 {len(holes)} 个孔"


# ---------------- DXF ----------------
def _parse_dxf(path: str):
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    lines = [ln.strip() for ln in text.splitlines()]
    holes = []
    i = 0
    n = len(lines)
    while i < n:
        if lines[i] in ("CIRCLE", "CIRCLE "):
            # 后续实体：组码 8(层) 10(x) 20(y) 40(半径)
            layer = None
            cx = cy = r = None
            j = i + 1
            while j < n and lines[j] not in ("0", "EOF") or (j < n and lines[j] == "0" and j > i + 1 and lines[j - 1] != "SEQEND" and False):
                code = lines[j]
                if j + 1 >= n:
                    break
                val = lines[j + 1]
                if code == "8":
                    layer = val
                elif code == "10":
                    try:
                        cx = float(val)
                    except ValueError:
                        pass
                elif code == "20":
                    try:
                        cy = float(val)
                    except ValueError:
                        pass
                elif code == "40":
                    try:
                        r = float(val)
                    except ValueError:
                        pass
                j += 2
                if code == "0" and lines[j - 2] != "CIRCLE":
                    break
            if cx is not None and cy is not None and r is not None:
                holes.append(_hole(f"H{len(holes) + 1}", cx, cy, 2 * r))
            i = j
        else:
            i += 1
    # 若未读到半径（非标准），退化为仅圆心
    if not holes:
        i = 0
        while i < n:
            if lines[i] == "10":
                try:
                    cx = float(lines[i + 1])
                except (ValueError, IndexError):
                    cx = None
                if i + 3 < n and lines[i + 2] == "20":
                    try:
                        cy = float(lines[i + 3])
                    except ValueError:
                        cy = None
                if cx is not None and cy is not None:
                    holes.append(_hole(f"H{len(holes) + 1}", cx, cy, None))
            i += 1
    return holes, f"DXF 解析 {len(holes)} 个圆"


# ---------------- Gerber（尽力而为） ----------------
def _parse_gerber(path: str):
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    # 单位
    unit_mm = True
    if re.search(r"%MOIN", text):
        unit_mm = False
    # 坐标格式 %FSLAX24Y24*% → 2 整数位 4 小数位
    fs = re.search(r"%FSLAX(\d)(\d)Y(\d)(\d)", text)
    if fs:
        x_int, x_dec, y_int, y_dec = map(int, fs.groups())
        x_scale = 10 ** (-x_dec)
        y_scale = 10 ** (-y_dec)
    else:
        # 常见缺省：mm 2.4 / inch 3.5
        x_scale = y_scale = (10 ** -4 if unit_mm else 10 ** -5)

    # 圆型 aperture：%ADD10C,0.5*% 或 %ADD10C 0.5*%
    apertures = {}
    for m in re.finditer(r"%ADD(\d+)[Cc][,\s]*([\d.]+)", text):
        apertures[m.group(1)] = float(m.group(2))  # 直径（同单位）

    # 闪孔坐标：X..Y..D03
    holes = []
    cur_aperture = None
    # 记录当前 aperture（D10..D99 选择）
    for m in re.finditer(r"(X([+-]?\d+))?(Y([+-]?\d+))?D0*(\d+)", text):
        dcode = m.group(5)
        if dcode.isdigit() and 10 <= int(dcode) <= 99 and not m.group(1) and not m.group(2) \
           and m.group(3) is None:
            cur_aperture = dcode
            continue
        if dcode == "3" or dcode == "03":
            xs, ys = m.group(2), m.group(4)
            if xs is None or ys is None:
                continue
            # 可能只给增量？Gerber 坐标可省略未变轴；此处按绝对处理
            if xs is not None and ys is not None:
                x = int(xs) * x_scale
                y = int(ys) * y_scale
                dia = apertures.get(cur_aperture)
                if dia is not None:
                    if not unit_mm:
                        dia *= 25.4
                        x *= 25.4
                        y *= 25.4
                    holes.append(_hole(f"H{len(holes) + 1}", x, y, dia))
    return holes, f"Gerber 解析 {len(holes)} 个闪孔"


# ---------------- Excellon 钻孔文件（Altium NC Drill *.TXT 等） ----------------
def _parse_excellon(path: str):
    """解析 Excellon 钻孔文件，返回全部孔（含各孔直径 mm）。

    支持：M48 头、INCH/METRIC 单位、LZ/TZ 补零、FILE_FORMAT=2:5 或 FS 坐标格式、
    TnC<直径> 刀具定义、Tn 选刀、X..Y.. 绝对坐标（缺省轴沿用上值）。
    """
    text = Path(path).read_text(encoding="utf-8", errors="ignore")
    lines = [ln.strip() for ln in text.splitlines()]
    inch = True
    lz = True                      # 前导零抑制（坐标右对齐）
    int_digits, dec_digits = 2, 5  # 默认 2:5
    tool_dia = {}                  # 刀具号 -> 直径 mm
    current_tool = None
    holes = []
    in_header = True
    x = y = None

    def parse_coord(s: str):
        width = int_digits + dec_digits
        s2 = s.rjust(width, "0") if lz else s.ljust(width, "0")
        return float(s2[:int_digits] + "." + s2[int_digits:])

    for ln in lines:
        if not ln or ln.startswith(";"):
            continue
        up = ln.upper()
        if in_header:
            if "M48" in up or up == "%" or up == "M95":
                if up in ("%", "M95"):
                    in_header = False
                continue
            if "INCH" in up:
                inch = True
            if "METRIC" in up:
                inch = False
            if "LZ" in up:
                lz = True
            if "TZ" in up:
                lz = False
            fm = re.search(r"FILE_FORMAT[=:](\d+):(\d+)", ln)
            if fm:
                int_digits, dec_digits = int(fm.group(1)), int(fm.group(2))
            fs = re.search(r"FS[LA]X(\d)(\d)", ln)
            if fs:
                int_digits, dec_digits = int(fs.group(1)), int(fs.group(2))
            tm = re.match(r"T(\d+)(?:F\d+S\d+)?C([\d.]+)", ln)
            if tm:
                d = float(tm.group(2))
                tool_dia[int(tm.group(1))] = d * (25.4 if inch else 1.0)
                continue
            if up in ("M30", "M00"):
                in_header = False
            continue
        # 数据段
        if up in ("M30", "M00"):
            break
        sm = re.match(r"^T(\d+)$", ln)          # 选刀（无 C）
        if sm:
            current_tool = int(sm.group(1))
            continue
        xm = re.search(r"X([+-]?\d+)", ln)
        ym = re.search(r"Y([+-]?\d+)", ln)
        if xm or ym:
            if xm:
                x = parse_coord(xm.group(1))
            if ym:
                y = parse_coord(ym.group(1))
            if x is not None and y is not None:
                scale = 25.4 if inch else 1.0
                dia = tool_dia.get(current_tool) if current_tool is not None else None
                holes.append(_hole(f"H{len(holes) + 1}", x * scale, y * scale, dia))
    return holes, f"Excellon 钻孔解析 {len(holes)} 个孔"


def _pick_four_mounting_holes(holes: list):
    """从钻孔全部孔里挑出 4 个安装孔：优先取『数量恰好 4 且直径最大』的一组
    （安装孔特征：数量少、直径大）；退化时取直径最大的 4 个孔。"""
    from collections import defaultdict
    groups = defaultdict(list)
    for h in holes:
        if h["diameter_mm"] is None:
            continue
        groups[round(h["diameter_mm"], 4)].append(h)
    four_groups = sorted([(d, g) for d, g in groups.items() if len(g) == 4],
                         key=lambda kv: kv[0], reverse=True)
    if four_groups:
        return four_groups[0][1]
    return sorted(holes, key=lambda h: (h["diameter_mm"] or 0), reverse=True)[:4]


# ---------------- 统一入口 ----------------
def import_mounting_holes(path: str):
    p = Path(path)
    if not p.exists():
        return {"ok": False, "holes": [], "note": f"文件不存在：{path}"}
    fmt = _detect_format(path)
    try:
        if fmt == "dxf":
            holes, note = _parse_dxf(str(p))
        elif fmt == "gerber":
            holes, note = _parse_gerber(str(p))
        elif fmt == "excellon":
            holes, note = _parse_excellon(str(p))
        else:
            holes, note = _parse_table(str(p))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "holes": [], "note": f"解析失败：{e}"}

    # Excellon 含全部钻孔（含大量过孔），自动挑出 4 个安装孔
    if fmt == "excellon":
        holes = _pick_four_mounting_holes(holes)
        note += f"（自动选取 {len(holes)} 个最大直径安装孔）"
    else:
        # 物理口径合理性过滤（安装孔通常 1.0~8.0mm）
        if holes and all(h["diameter_mm"] is not None for h in holes):
            holes = [h for h in holes if 1.0 <= h["diameter_mm"] <= 8.0]
    if not holes:
        return {"ok": False, "holes": [], "note": f"{note}；未找到可用的安装孔坐标"}
    # 排序：先按 y 再按 x，方便人工核对（保留源文件里的原始位号名称）
    holes.sort(key=lambda h: (round(h["y_mm"], 3), round(h["x_mm"], 3)))
    return {"ok": True, "holes": holes, "note": note, "format": fmt}


# ---------------- 工程内存取 ----------------
def mounting_holes_path(model: str):
    from core.paths import project_dir
    return project_dir(model) / "calibration" / "mounting_holes.json"


def save_mounting_holes(model: str, holes: list, source_file: str = ""):
    out = mounting_holes_path(model)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"holes": holes, "source_file": str(source_file),
                               "note": "四安装孔 CAD 坐标，由机械层/坐标表导入"},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def load_mounting_holes(model: str):
    out = mounting_holes_path(model)
    if not out.exists():
        return []
    try:
        return json.loads(out.read_text(encoding="utf-8")).get("holes", [])
    except Exception:
        return []


# ---------------- 像素孔 ↔ CAD 孔 自动匹配拟合 ----------------
def match_and_fit_four_holes(pixel_holes, cad_holes, warn_px=3.0, reject_px=12.0,
                             mode="affine", expect_mirrored=None):
    """pixel_holes: 4×(u,v)；cad_holes: 4×{name,x_mm,y_mm}。

    返回 {"ok", "transform", "eval", "fiducials", "perm", "assignment", "mirrored"}。
    对 4! 种对应关系全枚举，取残差 RMS 最小者 → 自动容错排序/镜像。

    expect_mirrored: 镜像方向先验（None=纯 RMS 最小；True/False=在残差相当的候选里
    优先该方向）。矩形四孔存在「镜像二义性」：把 CAD 上下翻转对应，仿射残差同样接近
    0，仅看 RMS 有一半概率选到把整板上下颠倒的错解（实测 OTM500 两解 RMS 都是
    0.079px，但错解让 440 个元件中心命中率从 100% 掉到 81%）。Altium/Protel 的 PCB
    坐标 Y 向上、相机图像 Y 向下，顶面标定必然是镜像，调用方应显式传 True。
    """
    MIRROR_TIE_PX = 0.5
    # 整板一次成像只允许小角度歪斜；90°/180° 的等价解是矩形对称性带来的伪解
    MAX_PLAUSIBLE_ROT_DEG = 45.0
    if len(pixel_holes) != 4 or len(cad_holes) != 4:
        return {"ok": False, "reason": "需要恰好 4 个像素孔与 4 个 CAD 孔"}
    px_numbered = _assign_numbers([(float(p[0]), float(p[1])) for p in pixel_holes])
    slots = ["P1", "P2", "P3", "P4"]  # TL, TR, BR, BL
    px_by_slot = [px_numbered[s] for s in slots]

    cands = []
    for perm in itertools.permutations(range(4)):
        fids = []
        for slot_idx, cad_idx in enumerate(perm):
            u, v = px_by_slot[slot_idx]
            c = cad_holes[cad_idx]
            fids.append(Fiducial(name=c.get("name", f"H{cad_idx + 1}"),
                                x_mm=float(c["x_mm"]), y_mm=float(c["y_mm"]),
                                u=float(u), v=float(v)))
        try:
            t = fit_transform(fids, mode=mode)
            ev = evaluate(fids, t, warn_px, reject_px, mode=mode)
        except ValueError:
            continue
        geo = t.describe()
        cands.append({"perm": perm, "fids": fids, "transform": t, "eval": ev,
                      "mirrored": bool(geo.get("mirrored", False)),
                      "rot_deg": float(geo.get("rotation_deg", 0.0))})
    if not cands:
        return {"ok": False, "reason": "无法拟合（点共线或不足）"}

    best_rms = min(c["eval"]["rms_px"] for c in cands)
    pool = [c for c in cands if c["eval"]["rms_px"] <= best_rms + MIRROR_TIE_PX]
    if expect_mirrored is not None:
        # 矩形四孔有 8 个近零残差等价解（-92°/-2°/87°/177° × 镜像/非镜像），
        # 先用镜像方向、再用「小角度歪斜」两级约束唯一确定物理正解。
        pref = [c for c in pool if c["mirrored"] == bool(expect_mirrored)]
        if pref:
            pool = pref
        small = [c for c in pool if abs(c["rot_deg"]) <= MAX_PLAUSIBLE_ROT_DEG]
        if small:
            pool = small
        best = min(pool, key=lambda c: (abs(c["rot_deg"]), c["eval"]["rms_px"]))
    else:
        best = min(pool, key=lambda c: c["eval"]["rms_px"])

    # 生成可读的对应关系
    assign = []
    for slot_idx, cad_idx in enumerate(best["perm"]):
        u, v = px_by_slot[slot_idx]
        assign.append({"slot": slots[slot_idx], "cad_name": cad_holes[cad_idx].get("name"),
                       "pixel": [round(u, 1), round(v, 1)],
                       "cad": [round(float(cad_holes[cad_idx]["x_mm"]), 3),
                               round(float(cad_holes[cad_idx]["y_mm"]), 3)]})
    return {"ok": True, "transform": best["transform"], "eval": best["eval"],
            "fiducials": best["fids"], "perm": best["perm"],
            "mirrored": best["mirrored"], "assignment": assign}
