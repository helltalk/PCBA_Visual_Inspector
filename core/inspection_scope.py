"""档案级检验项目口径：按位号前缀为不同器件类别配置参与判定的检测通道。

契约落在每个工程的 project.json["inspection_scope"]，与全局 inspection_rules.json 解耦：
规则文件决定「怎么判」，档案口径决定「判不判」。老档案没有该字段时按四项全检，
行为与 v0.3 完全一致，无需迁移数据。
"""
from __future__ import annotations

import re

CHECKS = ("missing", "offset", "rotation", "orientation")
ALL_CHECKS = list(CHECKS)
CHECK_CN = {"missing": "缺件", "offset": "位置偏移",
            "rotation": "角度异常", "orientation": "方向/极性"}
CHECK_SHORT = {"missing": "缺件", "offset": "偏移",
               "rotation": "角度", "orientation": "方向"}
VERSION = "scope-0.1.0"

# 位号的「字母段」就是完整类别前缀，按精确匹配：LED1 不会误命中 L（电感），
# CN1 也不会误命中 C（电容）；CN 作为常见连接器缩写单独登记。
_CATEGORY_DEFS = [
    ("IC / 集成电路", ["U"]),
    ("电阻", ["R"]),
    ("电容", ["C"]),
    ("电感", ["L"]),
    ("二极管 / 分立半导体", ["D", "Q"]),
    ("连接器", ["P", "J", "CN"]),
    ("晶振 / 其他", ["Y", "Z", "F"]),
]

PRESET_CN = {
    "full": "全检（四项全开）",
    "recommended": "推荐（IC 全检，电阻电容只查缺件）",
    "missing_only": "仅缺件",
    "custom": "自定义",
}


def _clean(v, fallback):
    if not isinstance(v, (list, tuple)):
        return list(fallback)
    return [k for k in CHECKS if k in v]


def _groups_for(preset):
    if preset == "recommended":
        narrow = {"电阻", "电容"}
    elif preset == "missing_only":
        narrow = {name for name, _ in _CATEGORY_DEFS}
    else:
        narrow = set()
    return [{"name": n, "prefixes": list(p),
             "checks": (["missing"] if n in narrow else list(ALL_CHECKS))}
            for n, p in _CATEGORY_DEFS]


def default_scope(preset="full"):
    if preset not in PRESET_CN or preset == "custom":
        preset = "full"
    return {
        "version": VERSION, "mode": "designator_prefix", "preset": preset,
        "default_checks": list(ALL_CHECKS), "groups": _groups_for(preset),
        "note": "按位号前缀分组；关闭的检验项仍测量并把观测值写入备注，但不参与判定。",
    }


def normalize(raw):
    """容错规范化：字段缺失、类型错误、组为空都退回全检，不让坏档案把检验静默放宽。"""
    if not isinstance(raw, dict) or not raw:
        return default_scope("full")
    preset = raw.get("preset") if raw.get("preset") in PRESET_CN else "custom"
    dflt = _clean(raw.get("default_checks"), ALL_CHECKS)
    groups = []
    for g in raw.get("groups") or []:
        if not isinstance(g, dict):
            continue
        prefixes = [str(x).strip().upper() for x in (g.get("prefixes") or [])
                    if str(x).strip()]
        if not prefixes:
            continue
        groups.append({"name": str(g.get("name") or "未命名").strip(),
                       "prefixes": prefixes,
                       "checks": _clean(g.get("checks"), dflt)})
    if not groups:
        return default_scope("full")
    return {"version": VERSION, "mode": "designator_prefix", "preset": preset,
            "default_checks": dflt, "groups": groups,
            "note": str(raw.get("note") or "")}


def checks_text(checks, short=True):
    m = CHECK_SHORT if short else CHECK_CN
    return "/".join(m[k] for k in CHECKS if k in checks) or "未启用"


class Scope:
    """一次检验内复用：预编译前缀表，避免每个位号重复解析契约。"""

    def __init__(self, raw=None):
        self.data = normalize(raw)
        self._pairs = []
        for g in self.data["groups"]:
            for p in g["prefixes"]:
                self._pairs.append((p, g["name"], tuple(g["checks"])))
        self._dflt = tuple(self.data["default_checks"])

    def resolve(self, designator):
        m = re.match(r"^([A-Za-z]+)", str(designator or ""))
        head = m.group(1).upper() if m else ""
        for prefix, name, checks in self._pairs:
            if head == prefix:
                return name, list(checks)
        return "未分类", list(self._dflt)

    def group_name(self, designator):
        return self.resolve(designator)[0]

    def checks_for(self, designator):
        return self.resolve(designator)[1]

    @property
    def is_full(self):
        return all(set(g["checks"]) == set(ALL_CHECKS)
                   for g in self.data["groups"])

    def summary(self):
        return [{"name": g["name"], "prefixes": "/".join(g["prefixes"]),
                 "checks": list(g["checks"]),
                 "checks_cn": checks_text(g["checks"])}
                for g in self.data["groups"]]

    def text(self):
        narrow = [g for g in self.data["groups"]
                  if set(g["checks"]) != set(ALL_CHECKS)]
        if not narrow:
            return "全部类别四项全检"
        return "；".join(f"{g['name']}({'/'.join(g['prefixes'])})→"
                        f"{checks_text(g['checks'])}" for g in narrow)


def checks_for(raw, designator):
    """便捷入口，供外部脚本与测试直接调用。"""
    return Scope(raw).checks_for(designator)
