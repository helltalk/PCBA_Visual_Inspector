"""BOM 解析：XLS / XLSX / CSV，按文件魔数识别真实格式。

现场实测：用户提供的 `1.xlsx` 实际是 OLE2 的 Excel 97-2003 (.xls)，
只是扩展名写成了 .xlsx；因此这里不能信任扩展名，必须按文件头分支读取。
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

MIL2MM = 0.0254

_HEAD_KEYS = ("comment", "description", "designator", "footprint", "libref", "quantity")
_DESIGNATOR_RE = re.compile(r"^[A-Za-z]{1,4}\d{1,5}[A-Za-z]?$")


@dataclass
class BomRow:
    designator: str
    comment: str = ""
    description: str = ""
    footprint: str = ""
    libref: str = ""
    quantity: int = 0
    source_row: int = 0


@dataclass
class BomResult:
    path: str = ""
    fmt: str = ""
    sheet: str = ""
    header_row: int = -1
    line_rows: int = 0
    declared_quantity: int = 0
    rows: list = field(default_factory=list)          # List[BomRow]
    issues: list = field(default_factory=list)        # List[str]
    duplicates: list = field(default_factory=list)    # 重复位号

    @property
    def count(self):
        return len(self.rows)

    def by_designator(self):
        return {r.designator: r for r in self.rows}

    def summary(self):
        return {
            "format": self.fmt,
            "sheet": self.sheet,
            "header_row": self.header_row + 1,
            "bom_lines": self.line_rows,
            "declared_quantity": self.declared_quantity,
            "expanded_designators": self.count,
            "duplicates": len(self.duplicates),
            "issues": self.issues,
        }


def detect_format(path) -> str:
    """返回 'xlsx' | 'xls' | 'csv' | 'unknown'。"""
    with open(path, "rb") as f:
        head = f.read(8)
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "xls"
    return "csv"


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _read_rows(path, fmt):
    """统一返回 list[list[str]]，并给出 sheet 名。"""
    if fmt == "xls":
        import xlrd
        book = xlrd.open_workbook(str(path))
        sh = book.sheet_by_index(0)
        return [[_text(sh.cell_value(i, j)) for j in range(sh.ncols)]
                for i in range(sh.nrows)], sh.name
    if fmt == "xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        sh = wb[wb.sheetnames[0]]
        rows = [[_text(c) for c in row] for row in sh.iter_rows(values_only=True)]
        wb.close()
        return rows, sh.title
    # 文本 CSV：尝试常见编码
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "gbk", "utf-8", "latin-1"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        txt = raw.decode("utf-8", errors="replace")
    sample = txt[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delim = dialect.delimiter
    except csv.Error:
        delim = ","
    return [list(r) for r in csv.reader(io.StringIO(txt), delimiter=delim)], "CSV"


def _find_header(rows):
    """BOM 表头必须含 BOM 特有列（Quantity 或 LibRef）。

    Altium Pick & Place 表头同样含 Designator / Comment / Footprint / Description，
    只按「命中 3 列」判断会把坐标文件静默解析成一份看似正常的假 BOM。
    """
    for i, row in enumerate(rows[:40]):
        norm = [re.sub(r"[^a-z]", "", c.lower()) for c in row]
        hits = sum(1 for k in _HEAD_KEYS if k in norm)
        has_bom_only_col = "quantity" in norm or "libref" in norm
        looks_like_pnp = any("centerx" in n or "centery" in n for n in norm) or \
            ("layer" in norm and "rotation" in norm)
        if hits >= 3 and "designator" in norm and has_bom_only_col and not looks_like_pnp:
            return i, {k: norm.index(k) for k in _HEAD_KEYS if k in norm}
    return -1, {}


def _split_designators(cell: str):
    """Designator 单元格可能是 `C1, C2, C3`，也可能带换行/分号/空格分隔。"""
    raw = re.split(r"[,，;；\n\r]+|\s{2,}", str(cell).strip())
    out = []
    for tok in raw:
        tok = tok.strip().strip('"').strip()
        if not tok:
            continue
        # 处理 "R10-R15" 这类范围写法
        m = re.fullmatch(r"([A-Za-z]{1,4})(\d+)\s*[-~]\s*([A-Za-z]{1,4})(\d+)", tok)
        if m and m.group(1).upper() == m.group(3).upper():
            lo, hi = int(m.group(2)), int(m.group(4))
            if 0 < hi - lo < 500:
                out.extend(f"{m.group(1)}{n}" for n in range(lo, hi + 1))
                continue
        if _DESIGNATOR_RE.match(tok):
            out.append(tok)
        elif tok:
            # 保留非法 token 供问题报告，不静默丢弃
            out.append(tok)
    return out


def parse_bom(path) -> BomResult:
    path = Path(path)
    fmt = detect_format(path)
    res = BomResult(path=str(path), fmt=fmt)
    if fmt == "unknown":
        res.issues.append("无法识别文件格式")
        return res
    try:
        rows, sheet = _read_rows(path, fmt)
    except Exception as e:
        res.issues.append(f"读取失败：{type(e).__name__}: {e}")
        return res
    res.sheet = sheet
    hi, cols = _find_header(rows)
    if hi < 0:
        res.issues.append("未找到 BOM 表头（需要 Comment / Designator / Footprint / Quantity 等列）")
        # 常见误投：把 Pick & Place 坐标文件当 BOM
        flat = " ".join(c.lower() for r in rows[:20] for c in r)
        if "center-x" in flat or "pick and place" in flat:
            res.issues.append("该文件看起来是 Pick & Place 坐标文件，请在「坐标文件」处导入")
        return res
    res.header_row = hi

    def cell(row, key, default=""):
        idx = cols.get(key, -1)
        if idx < 0 or idx >= len(row):
            return default
        return _text(row[idx])

    seen = {}
    for i, row in enumerate(rows[hi + 1:], start=hi + 2):
        if not any(c.strip() for c in row):
            continue
        des_cell = cell(row, "designator")
        if not des_cell:
            continue
        res.line_rows += 1
        try:
            qty = int(float(cell(row, "quantity", "0") or 0))
        except ValueError:
            qty = 0
        res.declared_quantity += qty
        des_list = _split_designators(des_cell)
        if qty and len(des_list) != qty:
            res.issues.append(
                f"第 {i} 行：Quantity={qty}，但展开位号 {len(des_list)} 个（{des_cell[:38]}）")
        for d in des_list:
            if not _DESIGNATOR_RE.match(d):
                res.issues.append(f"第 {i} 行位号格式可疑：{d!r}")
            if d in seen:
                res.duplicates.append(d)
            br = BomRow(
                designator=d,
                comment=cell(row, "comment"),
                description=cell(row, "description"),
                footprint=cell(row, "footprint"),
                libref=cell(row, "libref"),
                quantity=qty,
                source_row=i,
            )
            seen[d] = br
            res.rows.append(br)
    if res.count != res.declared_quantity:
        res.issues.append(
            f"展开位号总数 {res.count} 与 BOM 声明数量合计 {res.declared_quantity} 不一致")
    return res


if __name__ == "__main__":
    import json
    import sys
    r = parse_bom(sys.argv[1])
    print(json.dumps(r.summary(), ensure_ascii=False, indent=2))
    print("first 5:", [(x.designator, x.comment, x.footprint) for x in r.rows[:5]])
