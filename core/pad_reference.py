"""P1：焊盘参考中心 + 图像侧焊盘位移测量（本体相对自身焊盘判位置偏移）。

为什么需要这一层
----------------
P0 已把 ROI 中心重建到 CAD 真值（Pick&Place + PcbLib pad_center + 四孔标定），
但标准图(0010)与待检图(0016)是两块不同实物板，局部对位残差会让「本体模板峰」
相对 CAD 名义位置漂移 10px 以上。U46 实测：上下两排焊盘与本体**同时**移动
+10px（梯度幅值互相关，各脚 NCC 0.44→0.57），芯片相对焊盘并无净位移；
当时只有「本体 vs CAD 名义」一个口径，于是 0.586mm 假偏移被判 REVIEW，
把 ROI 放宽后甚至会升级成自动 FAIL（误杀）。

P1 的判据因此改成两步：
  1. 用 PcbLib signal_pads() 的逐焊盘几何 + PnP rotation + 四孔标定，算出每个
     焊盘在图像上的窗口（不依赖 Gerber 就近猜，也不用 .Net 已连接引脚数过滤）；
  2. 在标准图/待检图同一窗口上做**梯度幅值**归一化互相关，量出焊盘自身的
     局部位移；位置偏移最终取「本体位移 − 焊盘位移」。

这样，整图 ECC 配准后的残余局部平移/翘曲会同时出现在本体和焊盘上，相减即消掉；
只有本体真的相对 PCB 焊盘偏了才会留下残差。

边界（必须写清楚，别拿它当万能判据）
------------------------------------
* 只对**顶层铜（layer=1）贴片焊盘**生效。Multi-Layer(layer=74) 的 XH/DO-41/RJ45
  等通孔件被本体遮挡，焊盘窗口看不到可靠焊盘，默认排除。
* 默认要求 ≥4 个信号焊盘、≥40% 焊盘梯度匹配成功且彼此位移一致(≤3px)才取得
  「判据权威」。2~3 脚片式阻容仍照常测量并写审计字段，但不覆盖本体-NCC 判据：
  整板低倍率下阻容端头与 PCB 焊盘 inseparable，不能假装分得清。
* 焊盘证据不足时**静默回退**到 v0.2~v0.4 的本体判据，并在备注里说明回退原因，
  绝不因为「P1 开着」就凭空放行。
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

from vision.template_matching import peak_subpixel


@dataclass
class PadSite:
    """一个信号焊盘在图像坐标系中的名义窗口。"""
    number: str
    u_px: float
    v_px: float
    w_px: float
    h_px: float
    layer: int = 0

    def to_dict(self):
        return {
            "number": self.number,
            "u_px": round(float(self.u_px), 2), "v_px": round(float(self.v_px), 2),
            "w_px": round(float(self.w_px), 2), "h_px": round(float(self.h_px), 2),
            "layer": int(self.layer),
        }


@dataclass
class PadLayout:
    designator: str = ""
    footprint: str = ""
    side: str = ""
    pads: list = field(default_factory=list)          # List[PadSite]
    center_px: tuple = ()                              # 与 P0 cad_center_px 同口径
    body_rect_px: tuple = ()                           # 本体投影外接矩形，匹配时掩码掉
    origin_semantics: str = ""
    source: str = ""
    note: str = ""

    def to_dict(self):
        return {
            "designator": self.designator, "footprint": self.footprint,
            "side": self.side, "pads": [p.to_dict() for p in self.pads],
            "center_px": [round(float(v), 2) for v in self.center_px],
            "body_rect_px": [round(float(v), 2) for v in self.body_rect_px],
            "origin_semantics": self.origin_semantics,
            "source": self.source, "note": self.note,
        }


@dataclass
class PadShiftResult:
    """焊盘自身在标准图→待检图之间的位移（局部对位残差估计）。"""
    valid: bool = False
    dx_px: float = 0.0
    dy_px: float = 0.0
    ncc: float = 0.0                  # 匹配成功焊盘的平均梯度 NCC
    matched_pads: int = 0
    total_pads: int = 0
    agreement_px: float = 0.0         # 一致簇内位移的最大差
    min_pitch_px: float = 0.0         # 该封装最小脚距（决定搜索上限）
    search_px: float = 0.0            # 实际生效的搜索半径
    consensus_pads: int = 0           # 一致簇内焊盘数
    outlier_pads: int = 0             # 被一致簇排除的离群焊盘数
    body_mask_used: bool = True       # 小封装焊盘压在本体内时自动关闭掩码
    per_pad: list = field(default_factory=list)
    reason: str = ""

    @property
    def shift_px(self):
        return (round(float(self.dx_px), 3), round(float(self.dy_px), 3))

    def to_dict(self):
        d = asdict(self)
        d["shift_px"] = list(self.shift_px)
        return d


def gradient_magnitude(bgr, blur_ksize=3):
    """梯度幅值图（float32）。对两块不同实物板的明度差异远不如灰度 NCC 敏感。"""
    if bgr is None:
        return None
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    g = np.ascontiguousarray(g, dtype=np.uint8)
    if blur_ksize and blur_ksize >= 3:
        g = cv2.GaussianBlur(g, (int(blur_ksize), int(blur_ksize)), 0)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return np.ascontiguousarray(cv2.magnitude(gx, gy), dtype=np.float32)


def _pad_layers(component_side, cfg):
    key = "pad_layers_bottom" if component_side == "bottom" else "pad_layers_top"
    layers = cfg.get(key, (1,))
    # 显式空列表 = 该面禁用 P1（Bottom 尚未独立四孔标定，不能拿顶面几何硬套）
    if not layers:
        return set()
    return {int(v) for v in layers}


def pad_layout(component, book, transform, cfg=None, image_wh=None):
    """按 PnP 原点语义 + rotation + 四孔标定，把信号焊盘投影到图像像素。

    与 P0 的 `cad_center_px` 严格同口径：
      * pnp_is_footprint_origin → PnP 是封装原点，焊盘局部坐标直接旋转；
        焊盘阵列中心 = PnP + R(theta)·pad_center_mm
      * pnp_is_pad_center / unknown → PnP 已是焊盘阵列中心，焊盘局部坐标先减
        pad_center_mm 再旋转；焊盘阵列中心 = PnP
    """
    cfg = cfg or {}
    name = component.footprint_pnp or component.footprint_bom
    info = book.footprint_info(name)
    layers = _pad_layers(component.side, cfg)
    pads_local = [p for p in (info.signal_pads or ())
                  if layers is None or int(p.get("layer", 0)) in layers]
    if not pads_local:
        return PadLayout(
            designator=component.designator, footprint=name, side=component.side,
            source=info.source, origin_semantics=info.origin_semantics,
            note="无顶层贴片信号焊盘真值（通孔件或封装未命中 PcbLib）")

    sx, sy = transform.scale_px_per_mm()
    theta = math.radians(float(component.rotation) % 360.0)
    ct, st = math.cos(theta), math.sin(theta)
    is_origin = info.origin_semantics == "pnp_is_footprint_origin"
    pad_center = tuple(info.signal_pad_center_mm or ())
    ref = (0.0, 0.0) if is_origin else (
        (pad_center[0], pad_center[1]) if len(pad_center) == 2 else (0.0, 0.0))

    sites = []
    for p in pads_local:
        lx = float(p.get("x_mm", 0.0)) - ref[0]
        ly = float(p.get("y_mm", 0.0)) - ref[1]
        dx = lx * ct - ly * st
        dy = lx * st + ly * ct
        u, v = transform.apply(float(component.x_mm) + dx, float(component.y_mm) + dy)
        sites.append(PadSite(
            number=str(p.get("number", "")), u_px=float(u), v_px=float(v),
            w_px=abs(float(p.get("w_mm", 0.0)) * sx),
            h_px=abs(float(p.get("h_mm", 0.0)) * sy),
            layer=int(p.get("layer", 0)),
        ))

    # 本体投影外接矩形：匹配焊盘时把本体区域掩码掉。否则本体表面纹理/字模
    # 侵入焊盘窗口后，仅本体移动也会被读成「焊盘同移」，把真贴偏误放行。
    body_rect = ()
    body_mm = tuple(getattr(component, "body_mm", ()) or ())
    if len(body_mm) == 2 and body_mm[0] > 0 and body_mm[1] > 0:
        hw, hh = float(body_mm[0]) / 2.0, float(body_mm[1]) / 2.0
        corners = []
        for lx, ly in ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)):
            dx = lx * ct - ly * st
            dy = lx * st + ly * ct
            corners.append(transform.apply(
                float(component.x_mm) + dx, float(component.y_mm) + dy))
        body_rect = (min(p[0] for p in corners), min(p[1] for p in corners),
                     max(p[0] for p in corners), max(p[1] for p in corners))

    if is_origin and len(pad_center) == 2:
        cx = float(component.x_mm) + pad_center[0] * ct - pad_center[1] * st
        cy = float(component.y_mm) + pad_center[0] * st + pad_center[1] * ct
    else:
        cx, cy = float(component.x_mm), float(component.y_mm)
    cu, cv = transform.apply(cx, cy)
    note = ""
    if image_wh and any(s.u_px < 0 or s.v_px < 0
                        or s.u_px >= image_wh[0] or s.v_px >= image_wh[1]
                        for s in sites):
        note = "部分焊盘中心越出图像边界，测量时会跳过"
    return PadLayout(
        designator=component.designator, footprint=name, side=component.side,
        pads=sites, center_px=(round(float(cu), 2), round(float(cv), 2)),
        body_rect_px=tuple(round(float(v), 2) for v in body_rect),
        origin_semantics=info.origin_semantics, source=info.source, note=note)


def _min_pitch_px(layout):
    """封装内任意两焊盘的最小中心距（px）。

    细间距阵列（本项目 TQFN-32 脚距 0.5mm≈8.5px）是**周期性纹理**：位移整整一个
    脚距也能得到很高 NCC。若搜索半径 ≥ 半个脚距，匹配必然可能锁到相邻脚，产生
    ±8~9px 的假位移簇（真实板 U26~U29 已实测到）。最小脚距是限制搜索半径的
    物理依据，不是拍脑袋的阈值。
    """
    pts = [(s.u_px, s.v_px) for s in layout.pads]
    if len(pts) < 2:
        return 0.0
    best = None
    for i, (x1, y1) in enumerate(pts):
        for x2, y2 in pts[i + 1:]:
            d = math.hypot(x1 - x2, y1 - y2)
            if d > 1e-6 and (best is None or d < best):
                best = d
    return float(best or 0.0)


def _window_mask_fraction(site, body_rect, margin, min_win, max_win, ratio):
    """某个焊盘窗口挖掉本体后还剩多少像素（0~1），用于自适应开关。"""
    hw = int(round(site.w_px * 0.5 * (1.0 + ratio)))
    hh = int(round(site.h_px * 0.5 * (1.0 + ratio)))
    hw = max(min_win // 2, min(max_win // 2, hw))
    hh = max(min_win // 2, min(max_win // 2, hh))
    x0, x1 = int(round(site.u_px)) - hw, int(round(site.u_px)) + hw + 1
    y0, y1 = int(round(site.v_px)) - hh, int(round(site.v_px)) + hh + 1
    bx1, by1, bx2, by2 = body_rect
    ix1, iy1 = max(x0, int(math.floor(bx1 - margin))), \
               max(y0, int(math.floor(by1 - margin)))
    ix2, iy2 = min(x1, int(math.ceil(bx2 + margin))), \
               min(y1, int(math.ceil(by2 + margin)))
    covered = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    total = (x1 - x0) * (y1 - y0)
    return 1.0 - covered / total if total > 0 else 0.0


def measure_pad_shift(golden_grad, current_grad, layout, cfg=None):
    """逐焊盘梯度幅值 NCC + 一致性簇，返回焊盘整体位移（含逐脚证据）。

    两级稳健化：
      1. 搜索半径上限 = min(配置值, 0.45×最小脚距)。这样任何单个焊盘都不可能
         锁到相邻脚；U46(SOP_6 脚距 43px) 仍保留 ±12px 能力，U26(QFN 8.5px)
         自动收到 ±3.8px。
      2. 在匹配成功的焊盘里找「最大一致簇」，用 NCC 加权均值作为位移；离群脚
         单独计数。替代旧版「所有脚必须 ≤3px」的脆弱门槛（U42 曾有 1/6 离群
         就把整颗器件判成不可用）。

    保险丝：若一致簇里超过配置比例的脚都顶在搜索边界，说明位移可能被限幅，
    此时判为不可靠并回退本体判据——绝不拿一个被截断的焊盘位移去掩盖真偏移。
    """
    cfg = cfg or {}
    if golden_grad is None or current_grad is None or not layout.pads:
        return PadShiftResult(reason="焊盘布局或梯度图不可用")
    H, W = golden_grad.shape[:2]
    if current_grad.shape[:2] != (H, W):
        return PadShiftResult(reason="标准图与待检图尺寸不一致")

    cfg_search = int(cfg.get("pad_search_px", 12))
    min_win = int(cfg.get("pad_win_min_px", 9))
    max_win = int(cfg.get("pad_win_max_px", 48))
    margin = float(cfg.get("pad_win_margin_ratio", 0.35))
    ncc_min = float(cfg.get("pad_ncc_min", 0.30))
    min_ratio = float(cfg.get("min_matched_ratio", 0.40))
    min_pads = int(cfg.get("min_matched_pads", 2))
    agree_max = float(cfg.get("pad_agreement_px", 3.0))
    consensus_ratio = float(cfg.get("min_consensus_ratio", 0.50))
    clip_ratio = float(cfg.get("pad_boundary_clip_ratio", 0.30))
    mask_body = bool(cfg.get("pad_mask_body", True))
    mask_margin = float(cfg.get("pad_body_mask_margin_px", 12.0))
    min_mask_frac = float(cfg.get("pad_min_mask_fraction", 0.35))
    min_pitch = _min_pitch_px(layout)
    pitch_ratio = float(cfg.get("pad_search_pitch_ratio", 0.45))
    min_search = float(cfg.get("pad_min_search_px", 3.0))
    search = (min(cfg_search, max(min_search, pitch_ratio * min_pitch))
              if min_pitch > 0 else float(cfg_search))
    search = max(1.0, float(search))

    # 自适应掩码：SOT-23-6 这类小封装的焊盘本来就压在本体投影框里，硬挖会把
    # 全部窗口挖空。若多数窗口会被挖空，则整颗器件关闭掩码并留审计标记。
    body_mask_used = mask_body
    if mask_body and layout.body_rect_px:
        fracs = [_window_mask_fraction(s, layout.body_rect_px, mask_margin,
                                       min_win, max_win, margin)
                 for s in layout.pads]
        if sum(f < min_mask_frac for f in fracs) > 0.5 * len(fracs):
            mask_body = False
            body_mask_used = False

    per_pad = []
    for site in layout.pads:
        hw = int(round(site.w_px * 0.5 * (1.0 + margin)))
        hh = int(round(site.h_px * 0.5 * (1.0 + margin)))
        hw = max(min_win // 2, min(max_win // 2, hw))
        hh = max(min_win // 2, min(max_win // 2, hh))
        u, v = int(round(site.u_px)), int(round(site.v_px))
        x0, x1, y0, y1 = u - hw, u + hw + 1, v - hh, v + hh + 1
        base = {"number": site.number, "u_px": round(site.u_px, 1),
                "v_px": round(site.v_px, 1), "ncc": 0.0,
                "dx_px": 0.0, "dy_px": 0.0}
        rad = int(math.ceil(search))
        if (x0 - rad < 0 or y0 - rad < 0
                or x1 + rad > W or y1 + rad > H):
            per_pad.append({**base, "status": "edge"})
            continue
        tpl = np.ascontiguousarray(golden_grad[y0:y1, x0:x1])
        # 本体掩码：焊盘窗口若压到本体，字模/条纹会让「仅本体移动」也产生
        # 高 NCC 的假焊盘位移，进而把真贴偏误判成局部对位残差。这里把本体
        # 投影矩形（含 margin，覆盖合理位移）从模板里挖掉，只留 PCB 焊盘。
        mask = np.ones(tpl.shape[:2], np.uint8)
        if mask_body and layout.body_rect_px:
            bx1, by1, bx2, by2 = layout.body_rect_px
            ix1, iy1 = max(x0, int(math.floor(bx1 - mask_margin))), \
                       max(y0, int(math.floor(by1 - mask_margin)))
            ix2, iy2 = min(x1, int(math.ceil(bx2 + mask_margin))), \
                       min(y1, int(math.ceil(by2 + mask_margin)))
            if ix2 > ix1 and iy2 > iy1:
                mask[iy1 - y0:iy2 - y0, ix1 - x0:ix2 - x0] = 0
        frac = float(mask.mean())
        if tpl.size < 9 or frac < min_mask_frac:
            per_pad.append({**base, "status": "masked"})
            continue
        if float(tpl[mask > 0].std()) < 1.0:
            per_pad.append({**base, "status": "flat"})
            continue
        region = np.ascontiguousarray(
            current_grad[y0 - rad:y1 + rad, x0 - rad:x1 + rad])
        if region.shape[0] < tpl.shape[0] or region.shape[1] < tpl.shape[1]:
            per_pad.append({**base, "status": "edge"})
            continue
        res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED, mask=mask)
        _, mx, _, loc = cv2.minMaxLoc(res)
        sdx, sdy = peak_subpixel(res, loc)
        dx = float(loc[0] + sdx - rad)
        dy = float(loc[1] + sdy - rad)
        ok = float(mx) >= ncc_min
        per_pad.append({
            **base, "status": "ok" if ok else "weak",
            "ncc": round(float(mx), 4),
            "dx_px": round(dx, 3), "dy_px": round(dy, 3),
        })

    matched = [p for p in per_pad if p["status"] == "ok"]
    total = len(layout.pads)
    need = max(min_pads, int(math.ceil(min_ratio * total)))
    meta = {"min_pitch_px": round(min_pitch, 2), "search_px": round(search, 2),
            "total_pads": total, "matched_pads": len(matched),
            "body_mask_used": body_mask_used, "per_pad": per_pad}
    if len(matched) < need:
        return PadShiftResult(
            **meta, reason=(f"可信焊盘 {len(matched)}/{total} < {need} "
                            f"(NCC≥{ncc_min:.2f})，焊盘判据不可用"))

    # 最大一致簇：以每个匹配脚为候选中心，取半径 agree_max 内脚数最多的簇；
    # 同脚数时取 NCC 总和更大的（避免选到噪声簇）。
    best = None
    for cand in matched:
        cl = [p for p in matched
              if math.hypot(p["dx_px"] - cand["dx_px"],
                            p["dy_px"] - cand["dy_px"]) <= agree_max]
        score = (len(cl), sum(p["ncc"] for p in cl))
        if best is None or score > best[0]:
            best = (score, cl)
    cluster = best[1]
    need_cluster = max(min_pads, int(math.ceil(consensus_ratio * len(matched))))
    if len(cluster) < need_cluster:
        return PadShiftResult(
            **meta, consensus_pads=len(cluster),
            outlier_pads=len(matched) - len(cluster),
            reason=(f"焊盘位移无一致簇：最大簇 {len(cluster)}/{len(matched)}"
                    f" < {need_cluster}（半径 {agree_max:.1f}px）"))

    wsum = sum(p["ncc"] for p in cluster)
    mx = sum(p["dx_px"] * p["ncc"] for p in cluster) / wsum
    my = sum(p["dy_px"] * p["ncc"] for p in cluster) / wsum
    agreement = max(math.hypot(p["dx_px"] - mx, p["dy_px"] - my)
                    for p in cluster)
    clipped = sum(1 for p in cluster
                  if max(abs(p["dx_px"]), abs(p["dy_px"])) >= search - 0.5)
    if clipped and clipped / len(cluster) > clip_ratio:
        return PadShiftResult(
            **meta, consensus_pads=len(cluster),
            outlier_pads=len(matched) - len(cluster),
            agreement_px=round(agreement, 3),
            reason=(f"焊盘位移触及搜索边界 {clipped}/{len(cluster)}"
                    f"（±{search:.1f}px），可能被限幅，焊盘判据不可用"))

    return PadShiftResult(
        valid=True, dx_px=round(mx, 3), dy_px=round(my, 3),
        ncc=round(float(np.mean([p["ncc"] for p in cluster])), 4),
        consensus_pads=len(cluster), outlier_pads=len(matched) - len(cluster),
        agreement_px=round(agreement, 3), **meta)


def has_authority(layout, pad_shift, cfg=None):
    """焊盘证据是否足以覆盖「本体 vs CAD 名义」的位置判据。

    2~3 脚片式件仍记录 pad_shift，但不取得判据权威：低倍率图上端头与 PCB 焊盘
    分不开，强行相减会把真偏移也消掉。默认阈值 4 脚，可配置。
    """
    cfg = cfg or {}
    need = int(cfg.get("min_signal_pads_for_authority", 4))
    return bool(pad_shift.valid and len(layout.pads) >= need)


def relative_displacement(body_dx_px, body_dy_px, pad_shift, mm_per_px):
    """本体位移 − 焊盘位移，返回 (dx_mm, dy_mm, dist_mm)；焊盘无效时 None。"""
    if not pad_shift.valid:
        return None
    rx_px = float(body_dx_px) - float(pad_shift.dx_px)
    ry_px = float(body_dy_px) - float(pad_shift.dy_px)
    rx_mm = rx_px * float(mm_per_px[0])
    ry_mm = ry_px * float(mm_per_px[1])
    return (round(rx_mm, 4), round(ry_mm, 4),
            round(math.hypot(rx_mm, ry_mm), 4))
