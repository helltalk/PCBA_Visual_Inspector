"""器件极性 / 方向性分类：决定「方向异常」能不能自动判退。

背景（2026-11-10）：v0.3 只靠 `symmetry_deg` 间接区分「对称片式」与「有极性件」，
而 `inspection_rules.json` 的 defaults.symmetry_deg=180 —— 凡是封装名没命中
families.patterns 的 IC / 二极管 / 连接器都会被当成「180° 电气等效」的对称件，
一旦极性反向自动判 NG 就会漏判这些最不该漏的元件。

本模块把极性判据显式化，优先级从强到弱：
  1. 规则里的按位号精确 overrides（客户指定的特例，留审计痕迹）；
  2. 位号字母段（与 inspection_scope 的精确前缀匹配同口径）：U/D/Q/LED/CP/P/J/CN…
     属有极性或有方向性；R/C/L 属对称两端片式；
  3. 「R/C/L 但封装/型号命中电解电容、钽电容、二极管、IC 封装」等关键字 → 例外升级为极性件
     （例如 CP1、C160 用 RB7.6-15 电解封装，位号是 C 却有极性）；
  4. 封装族或 symmetry_deg==0 → 有极性/方向性（兼容 v0.3 的旧口径）；
  5. 都判不出来 → unknown，保守转人工复核，绝不自动判退。

「自动判退」是产线放行动作，宁可少判不可错判：unknown 一律不自动 NG。
"""
from __future__ import annotations

import re

POLAR = "polar"
NONPOLAR = "nonpolar"
UNKNOWN = "unknown"

LABEL_CN = {
    POLAR: "有极性/方向性",
    NONPOLAR: "对称两端片式",
    UNKNOWN: "极性待确认",
}

# 有极性或有明确方向性（Pin1 / 防呆 / 极性标记）的位号字母段。
# 注意：LED、CN、RN 必须与 L、C、R 精确区分，不能按首字符截断。
DEFAULT_POLAR_PREFIXES = [
    "U", "IC", "D", "Q", "LED", "CP", "EC", "P", "J", "CN",
    "RN", "K", "S", "SW", "BT", "BAT", "T",
]

# 两端对称、180° 电气等效的默认类别。
DEFAULT_NONPOLAR_PREFIXES = ["R", "C", "L", "FB", "FL", "F", "Z", "MOV"]

# 命中即视为有极性/方向性的封装、型号、注释关键字（用于 C/L/R 的例外）。
DEFAULT_KEYWORDS = [
    "CP_", "CAP_", "ELEC", "TANTAL", "POLAR", "+/-", "6032", "3528", "3224",
    "RB", "DIODE", "SOD", "SMA", "SMB", "SMC", "DO-", "SOT-", "TO-",
    "SOIC", "SO-8", "SO-16", "SOP", "TSSOP", "SSOP", "QFP", "QFN", "BGA",
    "RJ45", "USB", "HDMI", "PIN1", "LED_",
]

DEFAULT_POLARITY = {
    "polar_prefixes": list(DEFAULT_POLAR_PREFIXES),
    "nonpolar_prefixes": list(DEFAULT_NONPOLAR_PREFIXES),
    "keywords": list(DEFAULT_KEYWORDS),
    "polar_families": [],          # 其余从 rules["families"] 中 symmetry_deg==0 动态补齐
    "polar_symmetry_deg": [0],
    "overrides": {},
}


def config(rules=None):
    """取极性配置；老规则没有结构化字段时用内置默认，不因缺配置而放宽判定。"""
    cfg = {k: list(v) if isinstance(v, list) else dict(v)
           for k, v in DEFAULT_POLARITY.items()}
    raw = (rules or {}).get("polarity")
    if isinstance(raw, dict):
        for key in ("polar_prefixes", "nonpolar_prefixes", "keywords",
                    "polar_families", "polar_symmetry_deg"):
            v = raw.get(key)
            if not isinstance(v, (list, tuple)):
                continue
            vals = [str(x).strip().upper() for x in v if str(x).strip()]
            if key == "polar_symmetry_deg":
                nums = []
                for x in vals:
                    try:
                        nums.append(int(float(x)))
                    except ValueError:
                        continue
                vals = nums
            cfg[key] = vals
        ov = raw.get("overrides")
        if isinstance(ov, dict):
            cfg["overrides"] = {str(k).strip().upper(): str(v).strip().lower()
                                for k, v in ov.items()
                                if str(v).strip().lower() in LABEL_CN.values()
                                or str(v).strip().lower() in (POLAR, NONPOLAR, UNKNOWN)}
    for fam in (rules or {}).get("families", []):
        try:
            if int(fam.get("symmetry_deg", 180)) == 0:
                name = str(fam.get("family", "")).strip().upper()
                if name and name not in cfg["polar_families"]:
                    cfg["polar_families"].append(name)
        except (TypeError, ValueError):
            continue
    return cfg


def _result(kind, reason, prefix=""):
    return {"kind": kind, "label": LABEL_CN[kind], "reason": reason,
            "prefix": prefix}


def _hit(keyword, text):
    """短关键字（如电解电容的 RB 封装）只认词首，避免 CORBA 之类误命中。"""
    if len(keyword) > 2:
        return keyword in text
    for m in re.finditer(re.escape(keyword), text):
        s = m.start()
        if s == 0 or not text[s - 1].isalnum():
            return True
    return False


def classify(designator, footprint="", family="", comment="",
             symmetry_deg=None, rules=None):
    """返回 {kind, label, reason, prefix}；kind ∈ polar / nonpolar / unknown。"""
    cfg = config(rules)
    des = str(designator or "").strip().upper()
    m = re.match(r"^([A-Za-z]+)", des)
    prefix = m.group(1).upper() if m else ""

    ov = cfg["overrides"].get(des)
    if ov in (POLAR, NONPOLAR, UNKNOWN, *LABEL_CN.values()):
        mapped = {v: k for k, v in LABEL_CN.items()}.get(ov, ov)
        return _result(mapped, f"按 polarity.overrides 指定「{des}」为{LABEL_CN[mapped]}",
                       prefix)
    ov = cfg["overrides"].get(prefix)
    if ov in (POLAR, NONPOLAR, UNKNOWN, *LABEL_CN.values()):
        mapped = {v: k for k, v in LABEL_CN.items()}.get(ov, ov)
        return _result(mapped, f"按 polarity.overrides 指定前缀「{prefix}」为{LABEL_CN[mapped]}",
                       prefix)

    if prefix in cfg["polar_prefixes"]:
        return _result(POLAR, f"位号前缀 {prefix} 属有极性/方向性器件（Pin1、极性标记或防呆方向）",
                       prefix)

    text = " ".join(str(x or "") for x in (footprint, family, comment)).upper()
    hits = [k for k in cfg["keywords"] if _hit(k, text)]
    if prefix in cfg["nonpolar_prefixes"]:
        if hits:
            return _result(POLAR, f"位号前缀 {prefix} 默认对称，但封装/型号命中极性关键字 "
                                  f"{'/'.join(hits[:4])}，按有极性件处理", prefix)
        return _result(NONPOLAR, f"位号前缀 {prefix} 属两端对称片式，180° 电气等效", prefix)

    fam = str(family or "").strip().upper()
    if fam and fam in cfg["polar_families"]:
        return _result(POLAR, f"封装族 {fam} 的等效对称角为 0°（有方向性）", prefix)
    try:
        if symmetry_deg is not None and int(symmetry_deg) in cfg["polar_symmetry_deg"]:
            return _result(POLAR, f"symmetry_deg={int(symmetry_deg)} 表示无等效对称角", prefix)
    except (TypeError, ValueError):
        pass
    if hits:
        return _result(POLAR, f"封装/型号命中极性关键字 {'/'.join(hits[:4])}", prefix)
    return _result(UNKNOWN, f"位号前缀 {prefix} 未登记极性属性且封装族无极性证据，"
                            "保守转人工复核、不自动判退", prefix)


def is_polar(designator, **kw):
    return classify(designator, **kw)["kind"] == POLAR


def summary(rules=None):
    cfg = config(rules)
    return {"polar_prefixes": list(cfg["polar_prefixes"]),
            "nonpolar_prefixes": list(cfg["nonpolar_prefixes"]),
            "polar_families": list(cfg["polar_families"]),
            "keyword_count": len(cfg["keywords"]),
            "overrides": dict(cfg["overrides"])}
