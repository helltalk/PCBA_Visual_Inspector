"""方向不变的「在位 / 疑似焊反」检测。

背景（2026-11-09 真实板实证）：标准图与待检图是两块不同实物板时，片式元件可能
被贴装成 180°（字模、端头明暗分布整体反过来）。此时 0° 灰度模板的 NCC 与
`body_ratio` 会一起塌到 0，旧链路把它解释成「元件消失」→ 误判漏件；同时 NCC
主峰漂移几像素 → 又被解释成「位置偏移」。实测 R99（0603）：0° NCC 0.475、
180° NCC 0.670，本体强通道 0.029→0.000，但中心纹理 0.758→0.628、中心边缘
0.360→0.380 —— 元件明明在位，只是方向不同。

本模块把 Golden 中心模板按 0/90/180/270 与镜像变体，在名义位置附近的小窗口里
各做一次 NCC，用来回答两个彼此独立的问题：
  1) 元件在不在：任一变体高相关即在位（方向不该影响「存在性」）；
  2) 是不是贴反：最佳变体不是 0° 且明显优于 0°。

它只提供证据，不替代质量口径：对称两端元件 180° 是否算缺陷、有极性件反向是否
自动判 NG，由 `inspection_rules.json` 的 `orientation` 段与检验引擎决定。
"""
from __future__ import annotations

import numpy as np

from .template_matching import core_of, match

DEFAULT_ORIENTATION = {
    "enabled": True,
    "angles": [0, 90, 180, 270],
    "mirrors": True,
    "ncc_in_place_min": 0.55,
    "gain_min": 0.12,
    "allow_shift_px": 8,
    "template_core_ratio": 0.70,
    "min_template_px": 8,
}


def _variants(core, angles, mirrors):
    """生成正交旋转 + 镜像模板；返回 {名称: BGR 模板}。"""
    out = {}
    for a in angles:
        k = int(round(float(a) / 90.0)) % 4
        out[str(int(a))] = np.rot90(core, k).copy() if k else core.copy()
    if mirrors:
        out["mirror_lr"] = np.fliplr(core).copy()
        out["mirror_ud"] = np.flipud(core).copy()
    return out


def assess(golden_patch, current_search, nominal_topleft, rules=None):
    """在名义位置附近做方向不变匹配。

    current_search 是放大后的邻域窗口，nominal_topleft 是 Golden 中心块模板在
    该窗口中的名义左上角 (x, y)。每个变体只在名义位置 ±allow_shift_px 内搜索，
    避免把相邻同类元件当成目标。
    """
    cfg = dict(DEFAULT_ORIENTATION)
    cfg.update((rules or {}).get("orientation") or {})
    core = core_of(golden_patch, float(cfg["template_core_ratio"]),
                   int(cfg["min_template_px"]))
    empty = {
        "enabled": bool(cfg["enabled"]), "scores": {}, "ncc_0": 0.0,
        "ncc_best": 0.0, "best_orientation": "0", "orientation_gain": 0.0,
        "in_place": False, "reversed_suspect": False,
        "ncc_in_place_min": float(cfg["ncc_in_place_min"]),
    }
    if not cfg["enabled"] or core is None or core.size == 0 \
            or current_search is None or current_search.size == 0:
        return empty

    variants = _variants(core, cfg["angles"], bool(cfg["mirrors"]))
    shift = max(0, int(cfg["allow_shift_px"]))
    nx, ny = int(nominal_topleft[0]), int(nominal_topleft[1])
    H, W = current_search.shape[:2]
    scores = {}
    for name, tpl in variants.items():
        th, tw = tpl.shape[:2]
        x0 = max(0, nx - shift)
        y0 = max(0, ny - shift)
        x1 = min(W, nx + tw + shift)
        y1 = min(H, ny + th + shift)
        win = current_search[y0:y1, x0:x1]
        if win.size == 0 or win.shape[0] < th or win.shape[1] < tw:
            scores[name] = 0.0
            continue
        ncc, _ = match(win, tpl)
        scores[name] = float(ncc)

    n0 = float(scores.get("0", 0.0))
    best = max(scores, key=scores.get) if scores else "0"
    nb = float(scores.get(best, 0.0))
    gain = nb - n0
    in_place = nb >= float(cfg["ncc_in_place_min"])
    # 只有在「0° 匹配本来就不可信」时才需要把方向差异单独成类：若 0° NCC
    # 已经过线，说明方向差异并不影响在位/位移判定，按正常流程走即可，否则
    # 0603 这类近似对称元件会因字模噪声被整批误标成「疑似焊反」。
    zero_trustworthy = n0 >= float(cfg["ncc_in_place_min"])
    reversed_suspect = bool(best != "0" and in_place and not zero_trustworthy
                            and gain >= float(cfg["gain_min"]))
    return {
        "enabled": True,
        "scores": {k: round(v, 4) for k, v in scores.items()},
        "ncc_0": round(n0, 4),
        "ncc_best": round(nb, 4),
        "best_orientation": best,
        "orientation_gain": round(gain, 4),
        "in_place": bool(in_place),
        "reversed_suspect": reversed_suspect,
        "ncc_in_place_min": float(cfg["ncc_in_place_min"]),
    }
