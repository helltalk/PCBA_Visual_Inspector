"""回归：v0.3「在位但方向不一致」与「跨板散布误判偏移」。

真实案例（2026-11-09，Otm600 工程）：
- R99（0603）明明在位，只是 180° 焊反，旧链路因 0° NCC=0.47 < 0.60 且
  本体强通道 0.029→0.000，判成「漏件」；
- D19、C160 等外观几乎一致却被判「位置偏移 0.28~0.37mm」：标准图与待检图
  是两块不同实物板，跨板贴装散布 + ECC 配准残差正好落在自动判 NG 区间。

本文件锁定：方向不变在位检测、反向单独成类、真漏件仍可检出、0° 匹配可信时
不误标反向、统计离群闸门可关闭。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vision import orientation_detection, missing_detection  # noqa: E402
from vision.template_matching import core_offset  # noqa: E402

RULES = json.loads((ROOT / "config" / "inspection_rules.json").read_text(encoding="utf-8"))


def _chip():
    """左右明显不对称的 0603：绿色板底 + 浅色本体 + 两端金属帽 + 偏心字模。"""
    p = np.zeros((41, 20, 3), np.uint8)
    p[:, :] = (60, 100, 72)                # 绿板底
    # 本体带强左右亮度渐变 / 偏心字模：180° 反转后明暗完全互换，
    # 0° NCC 变负，只有旋转变体才能把「元件」找回来。
    for x in range(20):
        v = int(30 + 210 * x / 19)
        p[4:37, x] = (v, min(255, v + 6), min(255, v + 12))
    return p


def _blank():
    p = np.zeros((41, 20, 3), np.uint8)
    p[:, :] = (60, 100, 72)
    return p


def _search(cur, pad=10):
    """把当前切片补边成邻域窗口，返回 (窗口, 核心模板名义左上角)。"""
    win = np.pad(cur, ((pad, pad), (pad, pad), (0, 0)), mode="edge")
    cox, coy = core_offset(_chip())
    return win, (pad + cox, pad + coy)


def test_reversed_chip_is_in_place():
    g = _chip()
    cur = np.rot90(g, 2).copy()
    win, nominal = _search(cur)
    o = orientation_detection.assess(g, win, nominal, rules=RULES)
    assert o["best_orientation"] == "180", o
    assert o["ncc_best"] >= RULES["orientation"]["ncc_in_place_min"], o
    assert o["ncc_0"] < RULES["orientation"]["ncc_in_place_min"], o
    assert o["reversed_suspect"], o
    assert o["in_place"], o

    m = missing_detection.assess(g, win, nominal, light="surface", rules=RULES)
    assert not m["likely_missing"], f"180° 焊反的在位元件不得判漏件：{m}"
    assert m["present_in_place"], m
    assert m["in_place_channel"] != "none", m
    assert m["orientation"]["reversed_suspect"], m["orientation"]
    print(f"[方向] 180° 焊反：0°NCC {o['ncc_0']:.2f} → 180°NCC "
          f"{o['ncc_best']:.2f}，在位证据 {m['in_place_channel']}，不判漏件：OK")


def test_real_r99_crops():
    """真实 R99 切片（若构建目录存在）：必须识别为「在位 + 疑似焊反」。"""
    d = ROOT / "dist" / "PCBA_Visual_Inspector_v3" / "reports" / \
        "Otm600_20261109_154103" / "crops"
    gp, cp = d / "R99_golden.png", d / "R99_current.png"
    if not (gp.is_file() and cp.is_file()):
        print("[方向] 真实 R99 切片不可用，跳过（不影响本套其余用例）")
        return
    g = cv2.imread(str(gp))
    cur = cv2.imread(str(cp))
    assert g is not None and cur is not None
    pad = 10
    win = np.pad(cur, ((pad, pad), (pad, pad), (0, 0)), mode="edge")
    cox, coy = core_offset(g)
    nominal = (pad + cox, pad + coy)
    o = orientation_detection.assess(g, win, nominal, rules=RULES)
    assert o["best_orientation"] == "180", o
    assert o["reversed_suspect"], o
    m = missing_detection.assess(g, win, nominal, light="surface", rules=RULES)
    assert not m["likely_missing"], m
    assert m["orientation"]["reversed_suspect"], m["orientation"]
    print(f"[方向] 真实 R99：0°NCC {o['ncc_0']:.2f} → 180°NCC "
          f"{o['ncc_best']:.2f}，基准证据 {m['golden_evidence']:.3f}、"
          f"本体占比 {m['presence_ratio']:.2f}，但判为在位：OK")


def test_real_missing_still_detected():
    """加了方向不变在位证据后，真实缺件仍必须检出。"""
    g = _chip()
    win, nominal = _search(_blank())
    m = missing_detection.assess(g, win, nominal, light="surface", rules=RULES)
    assert m["baseline_valid"], m
    assert m["likely_missing"], f"空白板必须仍判漏件：{m}"
    assert not m["present_in_place"], m
    print("[缺件] 空白板仍检出，方向护栏未削弱漏件能力：OK")


def test_trustworthy_zero_degree_is_not_reverse():
    """0° 匹配本来就过线时，不因近似对称件的字模噪声误标「疑似焊反」。"""
    g = _chip()
    win, nominal = _search(g.copy())
    o = orientation_detection.assess(g, win, nominal, rules=RULES)
    assert not o["reversed_suspect"], o
    assert o["ncc_0"] >= RULES["orientation"]["ncc_in_place_min"], o
    print(f"[方向] 0°NCC {o['ncc_0']:.2f} 可信时不误标反向：OK")


def test_rules_expose_policy_switches():
    o = RULES["orientation"]
    off = RULES["offset"]
    assert RULES["meta"]["version"] == "rules-0.5.1"
    assert o["enabled"] and 180 in o["angles"]
    assert "symmetric_180_accept" in o and "polar_reverse_policy" in o
    assert o["polar_reverse_policy"] == "fail"
    assert "polar_fail_min_ncc_best" in o and "polar_fail_angles" in o
    assert "polar_prefixes" in RULES["polarity"]
    assert off["statistical_outlier_gate"] and off["stat_percentile"] >= 0.95
    assert off["stat_margin"] >= 1.0 and off["stat_ncc_min"] >= 0.6
    print("[配置] 方向口径与跨板离群闸门均可配置：OK")


def main():
    test_reversed_chip_is_in_place()
    test_real_r99_crops()
    test_real_missing_still_detected()
    test_trustworthy_zero_degree_is_not_reverse()
    test_rules_expose_policy_switches()
    print("ORIENTATION_OFFSET_OK")


if __name__ == "__main__":
    main()
