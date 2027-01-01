#!/usr/bin/env python3
"""
《万物归位》离线脚本唯一几何变换真源 (item_geometry.py)

与 index.html 运行时渲染保持 100% 同口径：
  1. SPHERICAL_SPRITE_RE 强锁 sy = 1.0
  2. hookX/hookY + HANG_ANCHORS（含 flipX）中心反推
  3. edgeX/edgeY/edgeDir + EDGE_ANCHORS（含 edgeDir != ndir 翻转）中心反推
  4. z 稳定排序键 (z, orig_idx)
"""

import re

SPHERICAL_SPRITE_RE = re.compile(
    r"(?:soccer|basketball|beachball|volleyball|tennis_ball|baseball|bowling|"
    r"yarn_ball|globe|marble|balloon|apple|orange|peach|tomato|pumpkin|gacha|ball\b)",
    re.I,
)


def load_hang_anchors(source_text):
    """Parse const HANG_ANCHORS = { key: [hx, hy], ... } from index.html or script text."""
    out = {}
    m = re.search(r"const HANG_ANCHORS\s*=\s*\{(.*?)\};", source_text, re.S)
    if not m:
        return out
    for mk in re.finditer(r"(\w+):\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\]", m.group(1)):
        out[mk.group(1)] = (float(mk.group(2)), float(mk.group(3)))
    return out


def load_edge_anchors(source_text):
    """Parse const EDGE_ANCHORS = { key: [ex, ey, dir], ... } from index.html or script text."""
    out = {}
    m = re.search(r"const EDGE_ANCHORS\s*=\s*\{(.*?)\};", source_text, re.S)
    if not m:
        return out
    for mk in re.finditer(r"(\w+):\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*'([^']+)'\s*\]", m.group(1)):
        out[mk.group(1)] = (float(mk.group(2)), float(mk.group(3)), mk.group(4).replace("\\\\", "\\"))
    return out


def resolve_sy(img_key, raw_sy=1.0):
    """Enforce spherical sprite lock sy = 1.0."""
    return 1.0 if SPHERICAL_SPRITE_RE.search(img_key) else float(raw_sy)


def resolve_item_transform(it, sp_w, sp_h, bg_w, bg_h, hang_anchors=None, edge_anchors=None, default_z=1.0):
    """
    Resolve item center & draw transform in percentage coordinates (0..100).
    Returns dict with keys:
      cx_pct, cy_pct, w_pct, h_pct (unscaled by sy), sy, eff_flip, rot, z, anchored
    """
    ik = it["img"]
    w_pct = float(it["w"])
    h_pct = w_pct * (float(sp_h) / max(1.0, float(sp_w))) * (float(bg_w) / max(1.0, float(bg_h)))
    sy_eff = resolve_sy(ik, it.get("sy", 1.0))

    if it.get("hookX") is not None and it.get("hookY") is not None:
        hx, hy = (hang_anchors or {}).get(ik, (0.5, 0.07))
        eff_flip = bool(it.get("flipX", False))
        ax = (1.0 - hx) if eff_flip else hx
        cx_pct = float(it["hookX"]) + (0.5 - ax) * w_pct
        cy_pct = float(it["hookY"]) + (0.5 - hy) * h_pct * sy_eff
        anchored = True
    elif it.get("edgeX") is not None and it.get("edgeY") is not None:
        ex, ey, ndir = (edge_anchors or {}).get(ik, (0.54, 0.37, "/"))
        eff_flip = (it.get("edgeDir") != ndir) if it.get("edgeDir") else bool(it.get("flipX", False))
        ax = (1.0 - ex) if eff_flip else ex
        cx_pct = float(it["edgeX"]) + (0.5 - ax) * w_pct
        cy_pct = float(it["edgeY"]) + (0.5 - ey) * h_pct * sy_eff
        anchored = True
    else:
        eff_flip = bool(it.get("flipX", False))
        cx_pct = float(it["x"])
        cy_pct = float(it["y"])
        anchored = False

    return {
        "cx_pct": cx_pct,
        "cy_pct": cy_pct,
        "w_pct": w_pct,
        "h_pct": h_pct,
        "sy": sy_eff,
        "eff_flip": eff_flip,
        "rot": float(it.get("rot", 0.0)),
        "z": float(it.get("z", default_z)),
        "anchored": anchored,
    }


def resolve_item_1000(it, sp_w, sp_h, dw, dh=1000.0, hang_anchors=None, edge_anchors=None, default_z=1.0):
    """
    Resolve item center & dimensions in normalized dh=1000 pixel space (used by Gate 4 / 8D / 9).
    """
    tr = resolve_item_transform(
        it, sp_w, sp_h, bg_w=dw, bg_h=dh,
        hang_anchors=hang_anchors, edge_anchors=edge_anchors, default_z=default_z,
    )
    pw = (tr["w_pct"] / 100.0) * dw
    ph = pw * (float(sp_h) / max(1.0, float(sp_w)))
    return {
        "cx": (tr["cx_pct"] / 100.0) * dw,
        "cy": (tr["cy_pct"] / 100.0) * dh,
        "w": pw,
        "h": ph,
        "sy": tr["sy"],
        "eff_flip": tr["eff_flip"],
        "fx": -1.0 if tr["eff_flip"] else 1.0,
        "rot": tr["rot"],
        "z": tr["z"],
        "anch": tr["anchored"],
    }


def stable_z_sort(items, default_z=1.0):
    """Return list of (orig_idx, item) sorted stably by (z, orig_idx)."""
    return sorted(
        enumerate(items),
        key=lambda pair: (float(pair[1].get("z", default_z)), pair[0]),
    )
