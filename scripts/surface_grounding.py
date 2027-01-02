#!/usr/bin/env python3
"""
《万物归位》2.5D 承重面精准落位与视觉巡检工具 (surface_grounding.py)

用法：
  python3 scripts/surface_grounding.py grid --levels 12 23 --out /tmp/sg
  python3 scripts/surface_grounding.py audit --levels 12 23
  python3 scripts/surface_grounding.py audit --all-configured
  python3 scripts/surface_grounding.py fix --levels 12 23 --rebalance-z
  python3 scripts/surface_grounding.py render --levels 12 23 --overlay --out /tmp/sg
"""

import argparse
import copy
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
SURFACES_JSON = os.path.join(SCRIPT_DIR, "level_surfaces.json")
FOOTPRINT_CACHE = os.path.join(SCRIPT_DIR, ".footprint_cache.json")

sys.path.insert(0, SCRIPT_DIR)
import item_geometry as ig
import validate_levels as vl


def clean_asset_path(rel_path):
    return os.path.join(ROOT_DIR, rel_path.split("?", 1)[0])


def load_game_data():
    with open(vl.INDEX_HTML, "r", encoding="utf-8") as f:
        html = f.read()
    ok, data, err = vl.run_jsc_syntax_and_extract(vl.find_jsc(), vl.extract_script_from_html(html))
    if not ok:
        raise RuntimeError(f"JSC parse failed: {err}")
    return html, data["ASSETS_SRC"], data["LEVELS"]


def load_surfaces():
    if not os.path.exists(SURFACES_JSON):
        return {}
    with open(SURFACES_JSON, "r", encoding="utf-8") as f:
        return json.load(f).get("levels", {})


def ensure_footprints(assets, needed_sprites):
    cache = {}
    if os.path.exists(FOOTPRINT_CACHE):
        try:
            cache = json.load(open(FOOTPRINT_CACHE, "r", encoding="utf-8"))
        except Exception:
            cache = {}

    missing = {}
    for sp in needed_sprites:
        p = clean_asset_path(assets[sp])
        mtime = os.path.getmtime(p) if os.path.exists(p) else 0
        if sp not in cache or cache[sp].get("mtime") != mtime:
            missing[sp] = (p, mtime)

    if missing:
        swift_code = r"""
import Foundation
import CoreGraphics
import ImageIO

let inputPath = CommandLine.arguments[1]
let outputPath = CommandLine.arguments[2]
let req = try JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: inputPath))) as! [String: String]
var out: [String: [String: Double]] = [:]

for (name, path) in req {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else { continue }
    let w = cg.width, h = cg.height
    let cs = CGColorSpaceCreateDeviceRGB()
    var buf = [UInt8](repeating: 0, count: w * h * 4)
    let ctx = CGContext(data: &buf, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))

    var minY = h, maxY = -1, minX = w, maxX = -1
    for y in 0..<h {
        for x in 0..<w {
            if buf[(y * w + x) * 4 + 3] > 25 {
                if y < minY { minY = y }
                if y > maxY { maxY = y }
                if x < minX { minX = x }
                if x > maxX { maxX = x }
            }
        }
    }
    if maxY < minY { continue }
    let visH = max(1, maxY - minY + 1)
    let bandTop = max(minY, maxY - Int(Double(visH) * 0.16))
    var fMinX = w, fMaxX = -1
    for y in bandTop...maxY {
        for x in 0..<w {
            if buf[(y * w + x) * 4 + 3] > 25 {
                if x < fMinX { fMinX = x }
                if x > fMaxX { fMaxX = x }
            }
        }
    }
    if fMaxX < fMinX { fMinX = minX; fMaxX = maxX }
    out[name] = [
        "w_px": Double(w), "h_px": Double(h),
        "top_frac": Double(minY) / Double(h),
        "bot_frac": Double(maxY) / Double(h),
        "left_frac": Double(minX) / Double(w),
        "right_frac": Double(maxX) / Double(w),
        "foot_left_frac": Double(fMinX) / Double(w),
        "foot_right_frac": Double(fMaxX) / Double(w)
    ]
}
try JSONSerialization.data(withJSONObject: out).write(to: URL(fileURLWithPath: outputPath))
"""
        with tempfile.TemporaryDirectory() as td:
            in_p = os.path.join(td, "in.json")
            out_p = os.path.join(td, "out.json")
            sw_p = os.path.join(td, "scan.swift")
            with open(in_p, "w", encoding="utf-8") as f:
                json.dump({k: v[0] for k, v in missing.items()}, f)
            with open(sw_p, "w", encoding="utf-8") as f:
                f.write(swift_code)
            subprocess.run(["swift", sw_p, in_p, out_p], check=True)
            scanned = json.load(open(out_p, "r", encoding="utf-8"))
            for k, metrics in scanned.items():
                metrics["mtime"] = missing[k][1]
                cache[k] = metrics
        with open(FOOTPRINT_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    return cache


def point_in_poly(x, y, poly):
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_in_shape(x, y, shape):
    st = shape.get("type", "rect" if "x_min" in shape else "poly")
    if st == "poly":
        return point_in_poly(x, y, shape["pts"])
    if st == "ellipse":
        return ((x - shape["cx"]) / shape["rx"]) ** 2 + ((y - shape["cy"]) / shape["ry"]) ** 2 <= 1.0
    if st == "rect":
        return shape["x_min"] <= x <= shape["x_max"] and shape["y_min"] <= y <= shape["y_max"]
    return False


SHELF_EXACT_KW = (
    "shelf", "rack", "cubby", "pantry", "alcove", "ledge", "tier",
    "bookcase", "bookshelf", "locker", "upper_c", "lower_c", "cab_t",
    "cabinet_mid", "cabinet_bot", "glass_case_mid", "display_mid",
    "display_bot", "case_mid", "case_bot", "shelf_t", "wall_unit",
)


def is_shelf_surface(s):
    nl = str(s.get("name", "")).lower()
    if s.get("type", "poly") != "poly":
        return False
    if s.get("max_h_pct") is not None:
        if any(k in nl for k in ("counter", "island", "table", "bench", "desk", "bed", "sofa", "couch", "podium", "glass_case_top", "agv_")):
            return False
        return True
    if any(k in nl for k in ("cabinet_top", "nightstand_top", "cubby_top", "shelf_top", "rack_top", "closet_alcove_floor", "window_shelf")):
        return False
    return any(k in nl for k in SHELF_EXACT_KW)


def is_top_shelf_surface(s):
    nl = str(s.get("name", "")).lower()
    if s.get("type", "poly") != "poly" or is_shelf_surface(s):
        return False
    return any(k in nl for k in ("shelf_top", "rack_top", "cubby_top", "cabinet_top"))


def shelf_front_back_x_bounds(s):
    """For a 4-pt quad shelf, return (fx_min, fx_max, bx_min, bx_max) from the 2 longest edges (front=larger mid_y)."""
    pts = s.get("pts", [])
    if len(pts) != 4:
        return None
    edges = []
    for i in range(4):
        p1, p2 = pts[i], pts[(i + 1) % 4]
        edges.append((math.hypot(p1[0] - p2[0], p1[1] - p2[1]), p1, p2))
    edges.sort(key=lambda e: -e[0])
    e1, e2 = edges[0], edges[1]
    m1y = 0.5 * (e1[1][1] + e1[2][1])
    m2y = 0.5 * (e2[1][1] + e2[2][1])
    front, back = (e1, e2) if m1y >= m2y else (e2, e1)
    return (
        min(front[1][0], front[2][0]), max(front[1][0], front[2][0]),
        min(back[1][0], back[2][0]), max(back[1][0], back[2][0]),
    )


def has_upper_shelf_above(s, cfg):
    pts = s.get("pts", [])
    if not pts:
        return False
    mx = sum(p[0] for p in pts) / len(pts)
    return find_upper_shelf_ceiling_y(s, cfg, mx) is not None


def poly_y_range_at_x(pts, x):
    """Return (y_min, y_max) where vertical line X=x intersects polygon edges."""
    ys = []
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if (x1 <= x <= x2) or (x2 <= x <= x1):
            if abs(x2 - x1) < 1e-9:
                ys.extend([y1, y2])
            else:
                t = (x - x1) / (x2 - x1)
                if 0.0 <= t <= 1.0:
                    ys.append(y1 + t * (y2 - y1))
    if not ys:
        return None
    return min(ys), max(ys)


def find_upper_shelf_ceiling_y(cur_surf, cfg, x):
    """If another elevated poly sits directly above cur_surf at X=x (within 2..26% vertically), return its bottom y."""
    yr_cur = poly_y_range_at_x(cur_surf.get("pts", []), x)
    if not yr_cur:
        return None
    best_bot = None
    best_name = None
    for other in cfg.get("elevated", []):
        if other.get("name") == cur_surf.get("name") or other.get("type") != "poly":
            continue
        yr_oth = poly_y_range_at_x(other.get("pts", []), x)
        if not yr_oth:
            continue
        if yr_oth[1] < yr_cur[0] - 2.0 and (yr_cur[0] - yr_oth[1]) < 26.0:
            if best_bot is None or yr_oth[1] > best_bot:
                best_bot = yr_oth[1]
                best_name = other.get("name")
    return (best_bot, best_name) if best_bot is not None else None


def shelf_plank_metrics(s):
    """Compute (x_min, x_max, span_x, depth_y, plank_len) for a polygonal shelf."""
    pts = s.get("pts", [])
    if len(pts) < 3:
        return 0.0, 0.0, 0.0, 0.0, 0.0
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x_min, x_max = min(xs), max(xs)
    span_x = x_max - x_min
    span_y = max(ys) - min(ys)
    area = 0.5 * abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts))))
    depth_y = area / max(0.1, span_x)
    plank_len = math.hypot(span_x, max(0.0, span_y - depth_y))
    return x_min, x_max, span_x, depth_y, plank_len


def is_special_layered(it, cfg):
    sp = it["img"]
    return (
        "edgeX" in it
        or "hookX" in it
        or sp.startswith("draped_")
        or "draped" in sp
        or "hung" in sp
        or "_rack_" in sp
        or sp in cfg.get("hang_sprites", [])
    )


def is_exempt(it, cfg):
    sp = it["img"]
    if sp.startswith("draped_"):
        return "draped"
    if sp in cfg.get("hang_sprites", []):
        return "hang_sprite"
    for hz in cfg.get("hang_zones", []):
        if hz["x_min"] <= it["x"] <= hz["x_max"] and hz["y_min"] <= it["y"] <= hz["y_max"]:
            return "hang_zone"
    return None


load_hang_anchors = ig.load_hang_anchors
load_edge_anchors = ig.load_edge_anchors


def _dist_to_poly_boundary(px, py, pts):
    best = 1e9
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        t = 0.0 if l2 < 1e-12 else max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
        d = math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))
        if d < best:
            best = d
    return best


def compute_footprint(it, fp_map, bg_w, bg_h, x=None, y=None, hang_anchors=None, edge_anchors=None):
    m = fp_map[it["img"]]
    w_pct = it["w"]
    is_hung = (x is None and y is None and it.get("hookX") is not None and it.get("hookY") is not None)
    is_edge = (x is None and y is None and it.get("edgeX") is not None and it.get("edgeY") is not None)
    if is_hung or is_edge:
        tr = ig.resolve_item_transform(it, m["w_px"], m["h_px"], bg_w, bg_h, hang_anchors=hang_anchors, edge_anchors=edge_anchors)
        h_pct = tr["h_pct"] * tr["sy"]
        x, y = tr["cx_pct"], tr["cy_pct"]
        eff_flip = bool(tr["eff_flip"])
    else:
        h_pct = w_pct * (m["h_px"] / m["w_px"]) * (bg_w / bg_h)
        x = it["x"] if x is None else x
        y = it["y"] if y is None else y
        eff_flip = bool(it.get("flipX"))
    fl, fr = m["foot_left_frac"], m["foot_right_frac"]
    lf, rf = m["left_frac"], m["right_frac"]
    if eff_flip:
        fl, fr = 1.0 - fr, 1.0 - fl
        lf, rf = 1.0 - rf, 1.0 - lf
    foot_y = y + h_pct * (m["bot_frac"] - 0.5)
    foot_l = x + w_pct * (fl - 0.5)
    foot_r = x + w_pct * (fr - 0.5)
    foot_c = 0.5 * (foot_l + foot_r)
    half_span = 0.36 * (foot_r - foot_l)
    top_y = y - h_pct * (0.5 - m["top_frac"])
    left_x = x - w_pct * (0.5 - lf)
    right_x = x + w_pct * (rf - 0.5)
    return foot_c, foot_y, half_span, top_y, left_x, right_x


def compute_rotated_bbox(it, fp_map, bg_w, bg_h, x=None, y=None, hang_anchors=None, min_rot=15.0):
    """Return rotation-aware (lx, top_y, rx, bot_y, rot_fc) in % coords using 10-point inset envelope."""
    fc, fy, _, top_y, lx, rx = compute_footprint(it, fp_map, bg_w, bg_h, x, y, hang_anchors=hang_anchors)
    is_hung = (x is None and y is None and it.get("hookX") is not None and it.get("hookY") is not None)
    rot_deg = float(it.get("rot", 0) or 0)
    if is_hung or abs(rot_deg) < min_rot:
        return lx, top_y, rx, fy, fc
    m = fp_map[it["img"]]
    w_pct = it["w"]
    h_pct = w_pct * (m["h_px"] / m["w_px"]) * (bg_w / bg_h)
    cx_i = it["x"] if x is None else x
    cy_i = it["y"] if y is None else y
    fl, fr = m["foot_left_frac"], m["foot_right_frac"]
    lf, rf = m["left_frac"], m["right_frac"]
    tf, bf = m["top_frac"], m["bot_frac"]
    if it.get("flipX"):
        fl, fr = 1.0 - fr, 1.0 - fl
        lf, rf = 1.0 - rf, 1.0 - lf
    w_px = bg_w * w_pct / 100.0
    h_px = bg_h * h_pct / 100.0
    cx_loc = 0.5 * (lf + rf) - 0.5
    cy_loc = 0.5 * (tf + bf) - 0.5
    hx = 0.5 * (rf - lf)
    hy = 0.5 * (bf - tf)
    env_pts = [
        (cx_loc, tf - 0.5), (cx_loc, bf - 0.5),
        (lf - 0.5, cy_loc), (rf - 0.5, cy_loc),
        (cx_loc - 0.90 * hx, cy_loc - 0.90 * hy),
        (cx_loc + 0.90 * hx, cy_loc - 0.90 * hy),
        (cx_loc + 0.90 * hx, cy_loc + 0.90 * hy),
        (cx_loc - 0.90 * hx, cy_loc + 0.90 * hy),
        (fl - 0.5, bf - 0.5), (fr - 0.5, bf - 0.5),
    ]
    rad = math.radians(rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    rpts = []
    for ux, uy in env_pts:
        px, py = ux * w_px, uy * h_px
        rpts.append((cx_i + (px * ca - py * sa) / bg_w * 100.0, cy_i + (px * sa + py * ca) / bg_h * 100.0))
    rlx = min(p[0] for p in rpts)
    rrx = max(p[0] for p in rpts)
    rty = min(p[1] for p in rpts)
    rby = max(p[1] for p in rpts)
    rot_h = max(0.2, rby - rty)
    bot_xs = [p[0] for p in rpts if p[1] >= rby - 0.22 * rot_h]
    rot_fc = 0.5 * (min(bot_xs) + max(bot_xs)) if bot_xs else 0.5 * (rlx + rrx)
    return rlx, rty, rrx, rby, rot_fc


def _check_wall_barriers(cfg, lx, top_y, rx, fy, scope, dense=False):
    barriers = cfg.get("wall_barriers", [])
    if not barriers:
        return None
    bw_x = max(0.2, rx - lx)
    bh_y = max(0.2, fy - top_y)
    if dense:
        xs = [lx + f * bw_x for f in (0.12, 0.31, 0.50, 0.69, 0.88)]
        ys = [top_y + f * bh_y for f in (0.08, 0.29, 0.50, 0.72, 0.94)]
    else:
        xs = [lx + 0.12 * bw_x, 0.5 * (lx + rx), rx - 0.12 * bw_x]
        ys = [top_y + 0.08 * bh_y, top_y + 0.50 * bh_y, fy - 0.05 * bh_y]
    body_pts = [(bx, by) for bx in xs for by in ys]
    for wb in barriers:
        applies = wb.get("applies_to", "floor")
        if applies == "floor" and scope != "floor":
            continue
        if any(point_in_shape(bx, by, wb) for bx, by in body_pts):
            return wb["name"]
    return None


def _check_hang_bounds(it, cfg, lx, top_y, rx, fy):
    bounds = cfg.get("hang_bounds", [])
    if not bounds:
        return True, None
    vis_h = max(0.2, fy - top_y)
    y_shoulder = top_y + 0.35 * vis_h
    pts = [
        (lx, y_shoulder),
        (rx, y_shoulder),
        (lx, fy),
        (rx, fy),
        (0.5 * (lx + rx), fy),
    ]
    if it.get("hookX") is not None and it.get("hookY") is not None:
        pts.append((float(it["hookX"]), float(it["hookY"])))
    for hb in bounds:
        if all(point_in_shape(px, py, hb) for px, py in pts):
            return True, hb.get("name", "hang_bound")
    names = ",".join(hb.get("name", "hang_bound") for hb in bounds)
    return False, f"HANG_BOUNDS_BREACH({names}:lx={lx:.1f},rx={rx:.1f},fy={fy:.1f})"


def check_item_pos(it, cfg, fp_map, bg_w, bg_h, x=None, y=None, is_autofix=False, container_counts=None, hang_anchors=None, edge_anchors=None, strict_shelf=False):
    fc, fy, hs, top_y, lx, rx = compute_footprint(it, fp_map, bg_w, bg_h, x, y, hang_anchors=hang_anchors, edge_anchors=edge_anchors)
    ex = is_exempt(it, cfg)
    if ex and x is None and y is None:
        if (ex in ("hang_sprite", "hang_zone") or it.get("hookX") is not None) and cfg.get("hang_bounds"):
            ok_hb, hb_info = _check_hang_bounds(it, cfg, lx, top_y, rx, fy)
            if not ok_hb:
                return False, hb_info, (fc, fy, hs)
        if it.get("edgeX") is not None and it.get("edgeY") is not None:
            if top_y < 0.2 or fy > 99.6 or lx < 0.2 or rx > 99.8:
                return False, f"EDGE_OUT_OF_BOUNDS(top={top_y:.1f},bot={fy:.1f},lx={lx:.1f},rx={rx:.1f})", (fc, fy, hs)
            ex_x, ex_y = float(it["edgeX"]), float(it["edgeY"])
            for s in cfg.get("elevated", []):
                if s.get("type", "poly") == "poly" and s.get("pts") and point_in_shape(ex_x, ex_y, s):
                    d_edge = _dist_to_poly_boundary(ex_x, ex_y, s["pts"])
                    if d_edge > 2.0:
                        return False, f"EDGE_INSIDE_SURFACE({s['name']}:d={d_edge:.1f}%)", (fc, fy, hs)
        if ex != "hang_zone" and "hookX" not in it:
            wb_hit = _check_wall_barriers(cfg, lx, top_y, rx, fy, scope="draped")
            if wb_hit:
                return False, f"WALL_BARRIER({wb_hit})", (fc, fy, hs)
        # Verify non-edgeX draped items (e.g. chair-back scarves) lie inside configured draped_zones
        draped_zones = cfg.get("draped_zones", [])
        if draped_zones and it["img"].startswith("draped_") and "edgeX" not in it:
            if not any(point_in_shape(it["x"], it["y"], dz) for dz in draped_zones):
                return False, "DRAPED_OFF_SUPPORT", (fc, fy, hs)
        return True, f"exempt:{ex}", (fc, fy, hs)
    if top_y < 1.0 or fy > 98.8 or lx < 1.0 or rx > 99.0:
        return False, "OUT_OF_BOUNDS", (fc, fy, hs)
    pts = [(fc - hs, fy), (fc, fy), (fc + hs, fy)]

    elevated_rejection = None
    vis_h = fy - top_y
    half_vis_w = 0.5 * (rx - lx)
    for s in cfg.get("elevated", []):
        if all(point_in_shape(px, py, s) for px, py in pts):
            if s.get("inset_check") or s.get("strict_base_contain"):
                if s.get("strict_base_contain"):
                    y_waist = fy - min(1.8, 0.20 * vis_h)
                    inset_hw = max(0.55 * hs, 0.65 * half_vis_w)
                    waist_pts = [
                        (fc - inset_hw, fy),
                        (fc + inset_hw, fy),
                        (fc - inset_hw, y_waist),
                        (fc, y_waist),
                        (fc + inset_hw, y_waist),
                    ]
                    if "_lying" in it["img"]:
                        y_flat_top = top_y + 0.15 * vis_h
                        waist_pts.extend([
                            (fc - 0.5 * inset_hw, y_flat_top),
                            (fc, y_flat_top),
                            (fc + 0.5 * inset_hw, y_flat_top),
                        ])
                else:
                    y_waist = fy - min(2.0, 0.18 * vis_h)
                    waist_pts = [(fc - 0.55 * hs, y_waist), (fc, y_waist), (fc + 0.55 * hs, y_waist)]
                if not all(point_in_shape(wx, wy, s) for wx, wy in waist_pts):
                    elevated_rejection = f"BACK_EDGE_OVERHANG({s['name']})"
                    continue
            if s.get("contain_top"):
                y_upper = top_y + 0.20 * vis_h
                if not point_in_shape(fc, y_upper, s):
                    elevated_rejection = f"TOP_BODY_OVERHANG({s['name']})"
                    continue
            p_sil = s.get("parent_silhouette")
            if p_sil:
                sil_shape = next((ex for ex in cfg.get("floor_exclusions", []) if ex["name"] == p_sil), None)
                if sil_shape and not point_in_shape(fc, top_y, sil_shape):
                    elevated_rejection = f"SHELF_ROOF_ESCAPE({s['name']})"
                    continue
            allow_fix = s.get("allow_autofix", not s.get("is_container", False))
            if is_autofix and not allow_fix:
                elevated_rejection = f"AUTOFIX_LOCKED({s['name']})"
                continue
            max_w = s.get("max_w_pct")
            if max_w is not None and it["w"] > max_w:
                elevated_rejection = f"CONTAINER_OVERSIZED({s['name']}:{it['w']:.1f}%>{max_w:.1f}%)"
                continue
            max_n = s.get("max_items")
            if container_counts is not None and max_n is not None and container_counts.get(s["name"], 0) >= max_n:
                elevated_rejection = f"CONTAINER_OVERFLOW({s['name']}>{max_n})"
                continue
            is_sh = is_shelf_surface(s)
            is_top_sh = is_top_shelf_surface(s)
            rlx, rty, rrx, rby, rot_fc = compute_rotated_bbox(it, fp_map, bg_w, bg_h, x, y, hang_anchors=hang_anchors, min_rot=15.0)
            eff_vis_h = (rby - rty) if abs(float(it.get("rot", 0) or 0)) >= 15.0 else vis_h
            max_h = s.get("max_h_pct")
            if max_h is not None and eff_vis_h > max_h:
                elevated_rejection = f"SHELF_CEILING_BREACH({s['name']}:{eff_vis_h:.1f}%>{max_h:.1f}%)"
                continue
            if strict_shelf and (is_sh or is_top_sh):
                # 1. Strict 84% outer foot containment + rotated bottom-lip guard (|rot|>=20°)
                hs_strict = hs * (0.42 / 0.36)
                if not (point_in_shape(fc - hs_strict, fy, s) and point_in_shape(fc + hs_strict, fy, s)):
                    elevated_rejection = f"SHELF_LIP_OVERHANG({s['name']})"
                    continue
                if abs(float(it.get("rot", 0) or 0)) >= 20.0 and not point_in_shape(rot_fc, rby, s):
                    elevated_rejection = f"SHELF_LIP_OVERHANG({s['name']}:rot={it.get('rot',0)}°)"
                    continue
                if is_sh:
                    # 2. True upper-plank anti-pierce check across center + slanted left/right top shoulders
                    w_span = max(0.2, rrx - rlx)
                    pierce_hit = None
                    for probe_x, margin in (
                        (fc, 0.55),
                        (rlx + 0.14 * w_span, 0.05),
                        (rrx - 0.14 * w_span, 0.05),
                    ):
                        up_info = find_upper_shelf_ceiling_y(s, cfg, probe_x)
                        if up_info is not None:
                            up_bot_y, up_name = up_info
                            if rty < up_bot_y + margin:
                                pierce_hit = f"SHELF_PIERCE_UPPER({s['name']}->{up_name}:top={rty:.1f}<{up_bot_y+margin:.1f}@x={probe_x:.1f})"
                                break
                    if pierce_hit:
                        elevated_rejection = pierce_hit
                        continue
                    # 3. 2.5D slanted-shelf front-corner-post & side-frame end-triangle guard (auto-derived from front vs back edges)
                    # Skip any end that already has an explicit elevated wall_barrier so recessed cubbies aren't double-clamped.
                    if not s.get("open_ends", False) and has_upper_shelf_above(s, cfg):
                        fb = shelf_front_back_x_bounds(s)
                        if fb is not None:
                            fx_min, fx_max, bx_min, bx_max = fb
                            sy_mid = sum(p[1] for p in s["pts"]) / len(s["pts"])
                            elev_wbs = [wb for wb in cfg.get("wall_barriers", []) if wb.get("applies_to", "floor") != "floor"]
                            def _has_wb_near(x_ref):
                                for wb in elev_wbs:
                                    bb = _shape_bbox(wb)
                                    if bb and bb[0] - 2.5 <= x_ref <= bb[2] + 2.5 and bb[1] - 6.0 <= sy_mid <= bb[3] + 6.0:
                                        return True
                                return False
                            has_r_wb = _has_wb_near(fx_max) or _has_wb_near(bx_max)
                            has_l_wb = _has_wb_near(fx_min) or _has_wb_near(bx_min)
                            if bx_max - fx_max >= 1.5 and not s.get("open_right", False) and not has_r_wb and rrx > fx_max - 0.35:
                                elevated_rejection = f"SHELF_FRONT_POST_BREACH({s['name']}:R-post rx={rrx:.1f}>front_x={fx_max-0.35:.1f})"
                                continue
                            if bx_min - fx_min >= 1.5 and not s.get("open_left", False) and not has_l_wb and rlx < fx_min + 0.35:
                                elevated_rejection = f"SHELF_FRONT_POST_BREACH({s['name']}:L-post lx={rlx:.1f}<front_x={fx_min+0.35:.1f})"
                                continue
                            if fx_min - bx_min >= 1.5 and not s.get("open_left", False) and not has_l_wb and rlx < fx_min + 0.35:
                                elevated_rejection = f"SHELF_FRONT_POST_BREACH({s['name']}:L-post lx={rlx:.1f}<front_x={fx_min+0.35:.1f})"
                                continue
                            if fx_max - bx_max >= 1.5 and not s.get("open_right", False) and not has_r_wb and rrx > fx_max - 0.35:
                                elevated_rejection = f"SHELF_FRONT_POST_BREACH({s['name']}:R-post rx={rrx:.1f}>front_x={fx_max-0.35:.1f})"
                                continue
                # 4. Full (rotation-aware) visual-body side-wall containment
                sx_min = min(p[0] for p in s["pts"])
                sx_max = max(p[0] for p in s["pts"])
                if rlx < sx_min - 0.75 or rrx > sx_max + 0.75:
                    elevated_rejection = f"SHELF_SIDE_WALL_BREACH({s['name']}:x=[{rlx:.1f},{rrx:.1f}] vs [{sx_min:.1f},{sx_max:.1f}])"
                    continue
            if strict_shelf and (is_sh or is_top_sh):
                wb_hit = _check_wall_barriers(cfg, rlx, rty, rrx, rby, scope="elevated", dense=True)
            else:
                wb_hit = _check_wall_barriers(cfg, lx, top_y, rx, fy, scope="elevated")
            if wb_hit:
                elevated_rejection = f"WALL_BARRIER({wb_hit})"
                continue
            return True, s["name"], (fc, fy, hs)

    exclusions = cfg.get("floor_exclusions", [])
    floor_wb_breach = None
    for s in cfg.get("floor", []):
        if all(point_in_shape(px, py, s) for px, py in pts):
            if not any(point_in_shape(px, py, ex_s) for px, py in pts for ex_s in exclusions):
                wb_hit = _check_wall_barriers(cfg, lx, top_y, rx, fy, scope="floor")
                if wb_hit:
                    floor_wb_breach = f"WALL_BARRIER({wb_hit})"
                    break
                return True, s["name"], (fc, fy, hs)

    if floor_wb_breach:
        return False, floor_wb_breach, (fc, fy, hs)
    if elevated_rejection:
        return False, elevated_rejection, (fc, fy, hs)
    for s in cfg.get("elevated", []):
        if any(point_in_shape(px, py, s) for px, py in pts):
            return False, f"EDGE_OVERHANG({s['name']})", (fc, fy, hs)
    if any(point_in_shape(px, py, ex_s) for px, py in pts for ex_s in exclusions):
        return False, "ON_SIDE_PANEL_OR_RIM", (fc, fy, hs)
    return False, "ON_WALL_OR_OUTSIDE", (fc, fy, hs)


def get_level_span(html, lid):
    m1 = re.search(r"\n\s{4,8}" + str(lid) + r":\s*\{\s*\n\s*id:\s*" + str(lid) + r",", html)
    m2 = re.search(r"\n\s{4,8}" + str(lid + 1) + r":\s*\{\s*\n\s*id:\s*" + str(lid + 1) + r",", html)
    if not m1:
        raise RuntimeError(f"Could not find LEVELS[{lid}] block in index.html")
    end = m2.start() if m2 else html.find("\n};", m1.end())
    return m1.start(), end


def patch_item_in_block(block, iid, x=None, y=None, z=None):
    pat = re.compile(r"(\{[^\{\}]*?\bid\s*:\s*['\"]" + re.escape(iid) + r"['\"][^\{\}]*?\})")
    m = pat.search(block)
    if not m:
        raise RuntimeError(f"Item {iid} not found inside scoped level block")
    s = m.group(1)
    if x is not None:
        s = re.sub(r"(\bx\s*:\s*)(-?\d+(?:\.\d+)?)", lambda mm: f"{mm.group(1)}{x}", s, count=1)
    if y is not None:
        s = re.sub(r"(\by\s*:\s*)(-?\d+(?:\.\d+)?)", lambda mm: f"{mm.group(1)}{y}", s, count=1)
    if z is not None:
        if re.search(r"\bz\s*:\s*-?\d+", s):
            s = re.sub(r"(\bz\s*:\s*)(-?\d+)", lambda mm: f"{mm.group(1)}{z}", s, count=1)
        else:
            s = s[:-1] + f", z: {z} }}"
    return block[:m.start(1)] + s + block[m.end(1):]


def run_swift_renderer(mode, jobs):
    swift_code = r"""
import Foundation
import AppKit
import ImageIO

let mode = CommandLine.arguments[1]
let cfgPath = CommandLine.arguments[2]
let jobs = try JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: cfgPath))) as! [[String: Any]]

func loadCG(_ path: String) -> CGImage? {
    let clean = path.components(separatedBy: "?").first!
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: clean) as CFURL, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(src, 0, nil)
}

func saveJPG(_ ctx: CGContext, to path: String) {
    let rep = NSBitmapImageRep(cgImage: ctx.makeImage()!)
    let data = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.90])!
    try! data.write(to: URL(fileURLWithPath: path))
}

for job in jobs {
    let bgPath = job["bg_path"] as! String
    let outPath = job["out_path"] as! String
    let w = job["bg_w"] as! Int
    let h = job["bg_h"] as! Int
    let cs = CGColorSpaceCreateDeviceRGB()
    let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    if let bg = loadCG(bgPath) { ctx.draw(bg, in: CGRect(x: 0, y: 0, width: w, height: h)) }

    if mode == "grid" {
        for p in stride(from: 2, through: 98, by: 2) {
            let isMajor = (p % 10 == 0), isMid = (p % 5 == 0)
            let x = CGFloat(w) * CGFloat(p) / 100.0
            ctx.setStrokeColor(isMajor ? CGColor(red: 0, green: 1, blue: 1, alpha: 0.85) : (isMid ? CGColor(red: 1, green: 1, blue: 0, alpha: 0.55) : CGColor(red: 1, green: 1, blue: 1, alpha: 0.22)))
            ctx.setLineWidth(isMajor ? 1.5 : 0.7)
            ctx.move(to: CGPoint(x: x, y: 0)); ctx.addLine(to: CGPoint(x: x, y: CGFloat(h))); ctx.strokePath()
            let y = CGFloat(h) * (1.0 - CGFloat(p) / 100.0)
            ctx.move(to: CGPoint(x: 0, y: y)); ctx.addLine(to: CGPoint(x: CGFloat(w), y: y)); ctx.strokePath()
        }
        let nsCtx = NSGraphicsContext(cgContext: ctx, flipped: false)
        NSGraphicsContext.saveGraphicsState(); NSGraphicsContext.current = nsCtx
        let attrs: [NSAttributedString.Key: Any] = [.font: NSFont.boldSystemFont(ofSize: 13), .foregroundColor: NSColor.white, .backgroundColor: NSColor.black.withAlphaComponent(0.75)]
        for p in stride(from: 5, through: 95, by: 5) {
            let x = CGFloat(w) * CGFloat(p) / 100.0
            NSString(string: "\(p)").draw(at: NSPoint(x: x - 8, y: CGFloat(h) - 18), withAttributes: attrs)
            NSString(string: "\(p)").draw(at: NSPoint(x: x - 8, y: 4), withAttributes: attrs)
            let y = CGFloat(h) * (1.0 - CGFloat(p) / 100.0)
            NSString(string: "\(p)").draw(at: NSPoint(x: 4, y: y - 7), withAttributes: attrs)
            NSString(string: "\(p)").draw(at: NSPoint(x: CGFloat(w) - 24, y: y - 7), withAttributes: attrs)
        }
        NSGraphicsContext.restoreGraphicsState()
    } else {
        let items = job["items"] as! [[String: Any]]
        let indexed = items.enumerated().sorted { a, b in
            let za = (a.element["z"] as? Double) ?? Double((a.element["z"] as? Int) ?? 10)
            let zb = (b.element["z"] as? Double) ?? Double((b.element["z"] as? Int) ?? 10)
            return za != zb ? za < zb : a.offset < b.offset
        }
        var cache: [String: CGImage] = [:]
        for (_, it) in indexed {
            let p = it["path"] as! String
            let sp: CGImage
            if let c = cache[p] { sp = c }
            else if let l = loadCG(p) { cache[p] = l; sp = l }
            else { continue }
            let xPct = (it["x"] as? Double) ?? Double(it["x"] as! Int)
            let yPct = (it["y"] as? Double) ?? Double(it["y"] as! Int)
            let wPct = (it["w"] as? Double) ?? Double(it["w"] as! Int)
            let rot = (it["rot"] as? Double) ?? Double((it["rot"] as? Int) ?? 0)
            let flipX = (it["flipX"] as? Bool) ?? false
            let sy = (it["sy"] as? Double) ?? 1.0
            let drawW = CGFloat(w) * CGFloat(wPct) / 100.0
            let drawH = drawW * CGFloat(sp.height) / max(CGFloat(sp.width), 1.0)
            let cx = CGFloat(w) * CGFloat(xPct) / 100.0
            let cy = CGFloat(h) * (1.0 - CGFloat(yPct) / 100.0)
            ctx.saveGState()
            ctx.translateBy(x: cx, y: cy)
            ctx.rotate(by: -CGFloat(rot) * .pi / 180.0)
            ctx.scaleBy(x: flipX ? -1.0 : 1.0, y: CGFloat(sy))
            ctx.draw(sp, in: CGRect(x: -drawW/2, y: -drawH/2, width: drawW, height: drawH))
            ctx.restoreGState()
        }
        if let overlay = job["overlay"] as? [String: Any] {
            func drawShapes(_ list: [[String: Any]], stroke: CGColor, fill: CGColor) {
                for s in list {
                    ctx.setStrokeColor(stroke); ctx.setFillColor(fill); ctx.setLineWidth(2.0)
                    if (s["type"] as! String) == "poly" {
                        let pts = s["pts"] as! [[Double]]
                        guard let first = pts.first else { continue }
                        ctx.beginPath()
                        ctx.move(to: CGPoint(x: CGFloat(w)*CGFloat(first[0])/100.0, y: CGFloat(h)*(1.0 - CGFloat(first[1])/100.0)))
                        for pt in pts.dropFirst() {
                            ctx.addLine(to: CGPoint(x: CGFloat(w)*CGFloat(pt[0])/100.0, y: CGFloat(h)*(1.0 - CGFloat(pt[1])/100.0)))
                        }
                        ctx.closePath(); ctx.drawPath(using: .fillStroke)
                    } else if (s["type"] as! String) == "ellipse" {
                        let cx = CGFloat(w) * CGFloat(s["cx"] as! Double) / 100.0
                        let cy = CGFloat(h) * (1.0 - CGFloat(s["cy"] as! Double) / 100.0)
                        let rx = CGFloat(w) * CGFloat(s["rx"] as! Double) / 100.0
                        let ry = CGFloat(h) * CGFloat(s["ry"] as! Double) / 100.0
                        ctx.addEllipse(in: CGRect(x: cx - rx, y: cy - ry, width: rx*2, height: ry*2))
                        ctx.drawPath(using: .fillStroke)
                    }
                }
            }
            if let fl = overlay["floor"] as? [[String: Any]] {
                drawShapes(fl, stroke: CGColor(red: 0, green: 0.9, blue: 0.3, alpha: 0.8), fill: CGColor(red: 0, green: 0.9, blue: 0.3, alpha: 0.10))
            }
            if let ex = overlay["floor_exclusions"] as? [[String: Any]] {
                drawShapes(ex, stroke: CGColor(red: 1, green: 0.7, blue: 0, alpha: 0.85), fill: CGColor(red: 1, green: 0.7, blue: 0, alpha: 0.08))
            }
            if let wb = overlay["wall_barriers"] as? [[String: Any]] {
                drawShapes(wb, stroke: CGColor(red: 0.95, green: 0.15, blue: 0.55, alpha: 0.9), fill: CGColor(red: 0.95, green: 0.15, blue: 0.55, alpha: 0.12))
            }
            if let el = overlay["elevated"] as? [[String: Any]] {
                drawShapes(el, stroke: CGColor(red: 0, green: 0.8, blue: 1, alpha: 0.9), fill: CGColor(red: 0, green: 0.8, blue: 1, alpha: 0.14))
            }
            if let hb = overlay["hang_bounds"] as? [[String: Any]] {
                drawShapes(hb, stroke: CGColor(red: 0.65, green: 0.30, blue: 1.0, alpha: 0.9), fill: CGColor(red: 0.65, green: 0.30, blue: 1.0, alpha: 0.10))
            }
            if let good = overlay["valid_footprints"] as? [[Double]] {
                ctx.setStrokeColor(CGColor(red: 0.15, green: 0.95, blue: 0.35, alpha: 0.9)); ctx.setLineWidth(2.0)
                for fp in good {
                    let y = CGFloat(h) * (1.0 - CGFloat(fp[1]) / 100.0)
                    let x1 = CGFloat(w) * CGFloat(fp[0] - fp[2]) / 100.0
                    let x2 = CGFloat(w) * CGFloat(fp[0] + fp[2]) / 100.0
                    ctx.move(to: CGPoint(x: x1, y: y)); ctx.addLine(to: CGPoint(x: x2, y: y)); ctx.strokePath()
                }
            }
            if let caps = overlay["elevated_top_caps"] as? [[Double]] {
                ctx.setStrokeColor(CGColor(red: 1.0, green: 0.55, blue: 0.0, alpha: 0.9)); ctx.setLineWidth(2.0)
                for tc in caps {
                    let y = CGFloat(h) * (1.0 - CGFloat(tc[1]) / 100.0)
                    let x1 = CGFloat(w) * CGFloat(tc[0] - tc[2]) / 100.0
                    let x2 = CGFloat(w) * CGFloat(tc[0] + tc[2]) / 100.0
                    ctx.move(to: CGPoint(x: x1, y: y)); ctx.addLine(to: CGPoint(x: x2, y: y)); ctx.strokePath()
                }
            }
            if let bad = overlay["failing_footprints"] as? [[Double]] {
                ctx.setStrokeColor(CGColor(red: 1, green: 0.1, blue: 0.1, alpha: 1.0)); ctx.setLineWidth(3.5)
                for fp in bad {
                    let y = CGFloat(h) * (1.0 - CGFloat(fp[1]) / 100.0)
                    let x1 = CGFloat(w) * CGFloat(fp[0] - fp[2]) / 100.0
                    let x2 = CGFloat(w) * CGFloat(fp[0] + fp[2]) / 100.0
                    ctx.move(to: CGPoint(x: x1, y: y)); ctx.addLine(to: CGPoint(x: x2, y: y)); ctx.strokePath()
                }
            }
        }
    }
    saveJPG(ctx, to: outPath)
}
"""
    with tempfile.TemporaryDirectory() as td:
        sw_p = os.path.join(td, "render.swift")
        cfg_p = os.path.join(td, "jobs.json")
        with open(sw_p, "w", encoding="utf-8") as f:
            f.write(swift_code)
        with open(cfg_p, "w", encoding="utf-8") as f:
            json.dump(jobs, f)
        subprocess.run(["swift", sw_p, mode, cfg_p], check=True)


def _parse_roi(roi_str):
    parts = [float(v.strip()) for v in roi_str.split(",")]
    if len(parts) != 4:
        raise ValueError(f"Invalid --roi '{roi_str}', expected x0,y0,x1,y1 (percent 0..100)")
    x0, y0, x1, y1 = parts
    return max(0.0, min(99.0, x0)), max(0.0, min(99.0, y0)), max(1.0, min(100.0, x1)), max(1.0, min(100.0, y1))


def _write_roi_ruler(bg_path, roi, out_path):
    from PIL import Image, ImageDraw
    x0, y0, x1, y1 = roi
    im = Image.open(bg_path).convert("RGB")
    w, h = im.size
    im3 = im.resize((w * 3, h * 3), Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(im3)
    cx0, cy0 = int(x0 / 100.0 * w * 3), int(y0 / 100.0 * h * 3)
    cx1, cy1 = int(x1 / 100.0 * w * 3), int(y1 / 100.0 * h * 3)
    for p in range(max(1, int(x0)), min(100, int(x1) + 1)):
        px = int(p / 100.0 * w * 3)
        col = (0, 220, 255) if p % 5 == 0 else (255, 220, 0)
        draw.line([(px, cy0), (px, cy1)], fill=col, width=2 if p % 5 == 0 else 1)
        if p % 2 == 0 and px + 14 < cx1:
            draw.text((px + 2, cy0 + 4), str(p), fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
    for p in range(max(1, int(y0)), min(100, int(y1) + 1)):
        py = int(p / 100.0 * h * 3)
        col = (0, 220, 255) if p % 5 == 0 else (255, 220, 0)
        draw.line([(cx0, py), (cx1, py)], fill=col, width=2 if p % 5 == 0 else 1)
        if p % 2 == 0 and py + 12 < cy1:
            draw.text((cx0 + 4, py + 1), str(p), fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
    im3.crop((cx0, cy0, cx1, cy1)).save(out_path, quality=92)


def cmd_grid(args):
    _, assets, levels = load_game_data()
    os.makedirs(args.out, exist_ok=True)
    if args.roi:
        roi = _parse_roi(args.roi)
        for lid in args.levels:
            lvl = levels[str(lid)]
            bg_p = clean_asset_path(assets[lvl["bg"]])
            out_p = os.path.join(args.out, f"l{lid}_ruler_roi.jpg")
            _write_roi_ruler(bg_p, roi, out_p)
            print(f"[OK] Generated 3x labeled ROI ruler: {out_p}")
        return
    jobs = []
    for lid in args.levels:
        lvl = levels[str(lid)]
        bg_p = clean_asset_path(assets[lvl["bg"]])
        bw, bh = vl.get_image_size(bg_p)
        out_p = os.path.join(args.out, f"l{lid}_bg_grid.jpg")
        jobs.append({"bg_path": bg_p, "bg_w": bw, "bg_h": bh, "out_path": out_p})
    run_swift_renderer("grid", jobs)
    for j in jobs:
        print(f"[OK] Generated grid: {j['out_path']}")


def audit_floor_upper_intrusions(it, floor_shape, cfg, fp_map, bw, bh, hang_anchors=None, wall_climb_thresh=8.0):
    """Detect tall floor items whose upper body pierces an elevated table/desk/counter or climbs far above the floor's back baseboard."""
    rlx, rty, rrx, rby, rot_fc = compute_rotated_bbox(it, fp_map, bw, bh, hang_anchors=hang_anchors, min_rot=15.0)
    vis_h = max(0.2, rby - rty)
    table_kw = ("table", "desk", "counter", "island", "bench")
    upper_probes = [
        (rot_fc, rty + 0.18 * vis_h),
        (rot_fc, rty + 0.35 * vis_h),
        (0.5 * (rlx + rot_fc), rty + 0.25 * vis_h),
        (0.5 * (rrx + rot_fc), rty + 0.25 * vis_h),
    ]
    for s in cfg.get("elevated", []):
        if s.get("type", "poly") != "poly" or not s.get("pts"):
            continue
        if not any(k in s.get("name", "").lower() for k in table_kw):
            continue
        yr_s = poly_y_range_at_x(s["pts"], rot_fc)
        if yr_s and rby > yr_s[1] + 1.0:
            if any(point_in_shape(px, py, s) for px, py in upper_probes):
                return f"FLOOR_PIERCES_TABLE({s['name']})"
    if floor_shape and floor_shape.get("type", "poly") == "poly" and floor_shape.get("pts"):
        yr_fl = poly_y_range_at_x(floor_shape["pts"], rot_fc)
        if yr_fl is not None:
            above = yr_fl[0] - rty
            if above > wall_climb_thresh:
                return f"FLOOR_WALL_CLIMB({floor_shape['name']}:above={above:.1f}%>{wall_climb_thresh:.0f}%)"
    return None


def cmd_audit(args):
    html, assets, levels = load_game_data()
    hang_anch = load_hang_anchors(html)
    edge_anch = load_edge_anchors(html)
    surfaces = load_surfaces()
    strict_shelf = not getattr(args, "loose_shelf", False)
    lids = [int(k) for k in sorted(surfaces.keys(), key=int)] if args.all_configured else args.levels
    needed = set()
    for lid in lids:
        for it in levels[str(lid)]["items"]:
            needed.add(it["img"])
    fp_map = ensure_footprints(assets, needed)

    total_fails = 0
    for lid in lids:
        if str(lid) not in surfaces:
            print(f"[SKIP] L{lid}: not configured in scripts/level_surfaces.json")
            continue
        cfg = surfaces[str(lid)]
        lvl = levels[str(lid)]
        bw, bh = vl.get_image_size(clean_asset_path(assets[lvl["bg"]]))
        floor_by_name = {s["name"]: s for s in cfg.get("floor", [])}
        fails = []
        container_counts = Counter()
        for it in lvl["items"]:
            ok, reason, fp = check_item_pos(it, cfg, fp_map, bw, bh, container_counts=container_counts, hang_anchors=hang_anch, edge_anchors=edge_anch, strict_shelf=strict_shelf)
            if ok:
                container_counts[reason] += 1
                if strict_shelf and reason in floor_by_name:
                    intr = audit_floor_upper_intrusions(it, floor_by_name[reason], cfg, fp_map, bw, bh, hang_anchors=hang_anch)
                    if intr:
                        fails.append((it, intr, fp))
            else:
                fails.append((it, reason, fp))
        total_fails += len(fails)
        c = Counter(r.split("(")[0] for _, r, _ in fails)
        status = "PASS" if not fails else "FAIL"
        print(f"[{status}] L{lid} {lvl.get('title','')}: {len(fails)}/{len(lvl['items'])} failing {dict(c) if fails else ''}")
        empty_elevs = [
            s["name"] for s in cfg.get("elevated", [])
            if not s.get("allow_empty", False) and container_counts.get(s["name"], 0) == 0
        ]
        # Structural surface-config hazard check: wide thin slanted shelves without elevated wall_barriers
        elev_barriers = [wb for wb in cfg.get("wall_barriers", []) if wb.get("applies_to", "floor") != "floor"]
        thin_wide_warnings = []
        for s in cfg.get("elevated", []):
            bb = _shape_bbox(s)
            if not bb or s.get("type") != "poly":
                continue
            xs = sorted(p[0] for p in s["pts"])
            span_x = bb[2] - bb[0]
            # Estimate vertical slice height at midpoint x
            mx = 0.5 * (bb[0] + bb[2])
            ys_mid = [round(y_i, 1) for y_i in [p * 0.5 for p in range(200)] if point_in_shape(mx, y_i, s)]
            mid_h = (max(ys_mid) - min(ys_mid)) if ys_mid else (bb[3] - bb[1])
            if span_x >= 18.0 and mid_h <= 5.5 and not elev_barriers:
                thin_wide_warnings.append(f"{s['name']}(宽{span_x:.0f}%×纵深{mid_h:.1f}%)")
        if args.verbose and thin_wide_warnings:
            print(f"    [WARN] L{lid} 长条薄隔板未按立板分仓或缺少 elevated wall_barriers: {', '.join(thin_wide_warnings)}")
        for s in cfg.get("elevated", []):
            if s.get("type") == "poly" and s.get("strict_base_contain") and len(s.get("pts", [])) >= 3:
                pts = s["pts"]
                area = 0.5 * abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts))))
                span_x = max(p[0] for p in pts) - min(p[0] for p in pts)
                my_d = (area / span_x) if span_x > 0 else 99.0
                if my_d <= 2.60:
                    print(f"    [WARN] L{lid} 窄条隔板 {s['name']}(纵深{my_d:.2f}%) 开启 strict_base_contain 易把架上物品踢空")
        # Check stacked shelves headroom vs max_h_pct & parent_silhouette roof height
        elev_polys = [s for s in cfg.get("elevated", []) if s.get("type") == "poly"]
        for s in elev_polys:
            mh = s.get("max_h_pct")
            if mh is None:
                continue
            bb = _shape_bbox(s)
            cx = 0.5 * (bb[0] + bb[2])
            s_floor_y = sum(p[1] for p in s["pts"]) / len(s["pts"])
            for other in elev_polys:
                if other["name"] == s["name"]:
                    continue
                ob = _shape_bbox(other)
                if min(bb[2], ob[2]) - max(bb[0], ob[0]) > 4.0:
                    o_y = sum(p[1] for p in other["pts"]) / len(other["pts"])
                    gap = s_floor_y - o_y
                    if 4.0 < gap < mh - 2.0 and args.verbose:
                        print(f"    [WARN] L{lid} {s['name']} max_h_pct={mh}% > 与上层 {other['name']} 间距({gap:.1f}%)，可能穿透上层隔板")
        floor_wbs = [wb for wb in cfg.get("wall_barriers", []) if wb.get("applies_to", "floor") == "floor"]
        table_no_wb = [s["name"] for s in cfg.get("elevated", []) if any(k in s["name"].lower() for k in ("table", "desk", "island")) and not floor_wbs]
        if args.verbose and table_no_wb:
            print(f"    [CFG-WARN] L{lid} 独立桌面缺少 floor wall_barriers（地面件易爬桌腿/穿桌边）: {', '.join(table_no_wb)}")
        if args.verbose and empty_elevs:
            print(f"    [INFO] L{lid} 空置可利用台面/格位: {', '.join(empty_elevs)}")
        if args.verbose:
            for it, reason, fp in fails:
                print(f"    {it['id']:8s} {it['img']:24s} xy=({it['x']:4.1f},{it['y']:4.1f}) foot=({fp[0]:4.1f},{fp[1]:4.1f}) -> {reason}")
    sys.exit(1 if total_fails > 0 else 0)


def cmd_fix(args):
    html, assets, levels = load_game_data()
    hang_anch = ig.load_hang_anchors(html)
    edge_anch = ig.load_edge_anchors(html)
    surfaces = load_surfaces()
    needed = set()
    for lid in args.levels:
        for it in levels[str(lid)]["items"]:
            needed.add(it["img"])
    fp_map = ensure_footprints(assets, needed)
    grid_pts = [(gx, gy) for gx in [round(2 + i * 0.8, 1) for i in range(120)]
                         for gy in [round(4 + j * 0.8, 1) for j in range(118)]]

    for lid in args.levels:
        if str(lid) not in surfaces:
            raise RuntimeError(f"L{lid} missing in scripts/level_surfaces.json")
        cfg = surfaces[str(lid)]
        lvl = copy.deepcopy(levels[str(lid)])
        bw, bh = vl.get_image_size(clean_asset_path(assets[lvl["bg"]]))
        floor_names = {s["name"] for s in cfg.get("floor", [])}
        placed, failing, special_pts = [], [], []
        container_counts = Counter()
        for it in lvl["items"]:
            if is_special_layered(it, cfg):
                special_pts.append((it["x"], it["y"]))
            ok, reason, _ = check_item_pos(it, cfg, fp_map, bw, bh, container_counts=container_counts, hang_anchors=hang_anch, edge_anchors=edge_anch)
            if ok:
                placed.append((it["x"], it["y"]))
                container_counts[reason] += 1
            elif reason.startswith("HANG_BOUNDS_BREACH"):
                print(f"    [SKIP-HANG] L{lid} {it['id']} ({it['img']}): {reason} — 挂件请沿挂杆手动微调 hookX/hookY，不自动落地")
            elif reason.startswith("EDGE_OUT_OF_BOUNDS") or reason.startswith("EDGE_INSIDE_SURFACE"):
                print(f"    [SKIP-EDGE] L{lid} {it['id']} ({it['img']}): {reason} — 90°搭放件请沿家具边缘手动微调 edgeX/edgeY，不自动落地")
            else:
                failing.append((it, reason))

        sL, eL = get_level_span(html, lid)
        blk = html[sL:eL]
        ejected_to_floor = 0
        for it, fail_reason in failing:
            ox, oy = it["x"], it["y"]
            best, best_surf, best_score = None, None, 1e9
            for max_d in (26.0, 42.0):
                for gx, gy in grid_pts:
                    dist = math.hypot(gx - ox, gy - oy)
                    if dist > max_d:
                        continue
                    ok, sname, _ = check_item_pos(it, cfg, fp_map, bw, bh, gx, gy, is_autofix=True, container_counts=container_counts, strict_shelf=True)
                    if not ok:
                        continue
                    crowd = 0.0
                    for px, py in placed:
                        d2 = (gx - px) ** 2 + (gy - py) ** 2
                        if d2 < 9.0:
                            crowd += (9.0 - d2) * 1.8
                        elif d2 < 20.0:
                            crowd += (20.0 - d2) * 0.25
                    for sx, sy in special_pts:
                        ds = math.hypot(gx - sx, gy - sy)
                        if ds < 6.0:
                            crowd += (6.0 - ds) * 3.5
                        if ds < 3.5:
                            crowd += 12.0
                    # Edge-clearance penalty: prefer interior points comfortably away from shelf/table rims & dividers
                    edge_pen = 0.0
                    for edx, edy in ((-0.8, 0.0), (0.8, 0.0), (0.0, -0.8), (0.0, 0.8)):
                        n_ok, _, _ = check_item_pos(it, cfg, fp_map, bw, bh, gx + edx, gy + edy, is_autofix=True, container_counts=container_counts, strict_shelf=True)
                        if not n_ok:
                            edge_pen += 2.2
                    if dist + crowd + edge_pen < best_score:
                        best_score = dist + crowd + edge_pen
                        best = (gx, gy)
                        best_surf = sname
                if best is not None:
                    break
            if best is None:
                raise RuntimeError(f"No valid surface spot found for {it['id']} in L{lid}")
            nx, ny = round(best[0], 1), round(best[1], 1)
            it["x"], it["y"] = nx, ny
            placed.append((nx, ny))
            if best_surf:
                container_counts[best_surf] += 1
                if best_surf in floor_names and any(tag in fail_reason for tag in ("BACK_EDGE_OVERHANG", "SHELF_CEILING_BREACH", "CONTAINER_", "SHELF_ROOF_ESCAPE")):
                    ejected_to_floor += 1
            blk = patch_item_in_block(blk, it["id"], x=nx, y=ny)

        eject_note = f" (ejected_to_floor={ejected_to_floor})" if ejected_to_floor > 0 else ""
        print(f"[FIXED] L{lid} {lvl.get('title','')}: grounded {len(failing)} items strictly inside LEVELS[{lid}]{eject_note}")
        if ejected_to_floor >= 8:
            print(f"    [WARN] [ANTI-WASHOUT] L{lid} 单次 fix 把 {ejected_to_floor} 件台面/货架物品踢到地面！请立即检查 strict_base_contain / max_h_pct / 多边形缩边，严禁静默接受洗空结果。")

        if args.rebalance_z and "target_stars" in cfg:
            t_stars = cfg["target_stars"]
            bands = {2: (0.0, 2.15, 1.5), 3: (2.50, 3.18, 2.85), 4: (3.48, 3.92, 3.70)}
            lo, hi, mid = bands[t_stars]
            sp_sizes = {it["img"]: vl.get_image_size(clean_asset_path(assets[it["img"]])) for it in lvl["items"]}
            cur_avg, _, _, cur_stars = vl.simulate_level_difficulty(lvl, (bw, bh), sp_sizes, runs_2b=20, runs_3b=12)
            cat_order = [c["id"] for c in lvl["categories"]]
            early_cats = set(cat_order[:max(3, int(len(cat_order) * 0.55))])
            late_cats = set(cat_order[max(3, int(len(cat_order) * 0.45)):])
            z_done = {}
            min_z = min(it.get("z", 10) for it in lvl["items"])
            max_z = max(it.get("z", 10) for it in lvl["items"])
            # Lock 4-layer spec z order for hung (z=5) & draped/edge items (z=16-17) before tuning
            edge_slot = 0
            for sit in lvl["items"]:
                if "hookX" in sit and sit.get("z") != 5:
                    sit["z"] = 5
                    z_done[sit["id"]] = 5
                    blk = patch_item_in_block(blk, sit["id"], z=5)
                elif ("edgeX" in sit or sit["img"].startswith("draped_") or "draped" in sit["img"]):
                    nz_d = 16 + (edge_slot % 2)
                    edge_slot += 1
                    if sit.get("z") != nz_d:
                        sit["z"] = nz_d
                        z_done[sit["id"]] = nz_d
                        blk = patch_item_in_block(blk, sit["id"], z=nz_d)
            for step in range(25):
                if lo <= cur_avg <= hi:
                    break
                cands = [
                    it for it in lvl["items"]
                    if it["id"] not in z_done and not is_special_layered(it, cfg)
                ]
                if cur_avg < lo:
                    pool = [(it, min_z - step - 1) for it in cands if it["cat"] in early_cats][:20] + \
                           [(it, max_z + step + 1) for it in cands if it["cat"] in late_cats][:20]
                else:
                    # Prefer unblocking geometrically occluded early-box items and lowering their upper late blockers
                    early_blocked = []
                    blocker_hits = Counter()
                    early_items = [x for x in lvl["items"] if x["cat"] in early_cats]
                    for ei in early_items:
                        max_blk_z = None
                        for up in lvl["items"]:
                            if up["id"] == ei["id"] or up.get("z", 10) <= ei.get("z", 10):
                                continue
                            if abs(up["x"] - ei["x"]) < (up["w"] + ei["w"]) * 0.55 and abs(up["y"] - ei["y"]) < (up["w"] + ei["w"]) * 0.8:
                                max_blk_z = up.get("z", 10) if max_blk_z is None else max(max_blk_z, up.get("z", 10))
                                if not is_special_layered(up, cfg) and up["id"] not in z_done:
                                    blocker_hits[up["id"]] += 1
                        if max_blk_z is not None and not is_special_layered(ei, cfg) and ei["id"] not in z_done:
                            early_blocked.append((ei, max_blk_z + 1))
                    by_id = {x["id"]: x for x in lvl["items"]}
                    top_blockers = [(by_id[bid], min_z - step - 1) for bid, _ in blocker_hits.most_common(20)]
                    pool = early_blocked[:20] + top_blockers + [(it, max_z + step + 1) for it in cands if it["cat"] in early_cats][:15]
                best_c, best_d = None, 999
                for it, nz in pool:
                    oz = it.get("z", 10)
                    it["z"] = nz
                    r_avg, _, _, _ = vl.simulate_level_difficulty(lvl, (bw, bh), sp_sizes, runs_2b=10, runs_3b=6)
                    it["z"] = oz
                    d = abs(r_avg - mid) + (5.0 if r_avg > 4.02 else 0.0)
                    if d < best_d:
                        best_d, best_c = d, (it, nz)
                if not best_c:
                    break
                it, nz = best_c
                it["z"] = nz
                z_done[it["id"]] = nz
                blk = patch_item_in_block(blk, it["id"], z=nz)
                cur_avg, _, _, cur_stars = vl.simulate_level_difficulty(lvl, (bw, bh), sp_sizes, runs_2b=20, runs_3b=12)
            print(f"[Z-TUNE] L{lid}: avg_peak={cur_avg:.2f} ({cur_stars}★), adjusted {len(z_done)} z-values")

        html = html[:sL] + blk + html[eL:]

    with open(vl.INDEX_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[OK] Saved {vl.INDEX_HTML}")


def _shape_bbox(shape):
    if shape["type"] == "poly":
        xs = [p[0] for p in shape["pts"]]
        ys = [p[1] for p in shape["pts"]]
        return min(xs), min(ys), max(xs), max(ys)
    if shape["type"] == "ellipse":
        return shape["cx"] - shape["rx"], shape["cy"] - shape["ry"], shape["cx"] + shape["rx"], shape["cy"] + shape["ry"]
    return None


def _write_zoom_sheet(cfg, bad_items, img_path, out_zoom_path):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return
    rois = []
    for s in cfg.get("elevated", []):
        bb = _shape_bbox(s)
        if bb:
            rois.append((s["name"], bb[0], bb[1], bb[2], bb[3]))
    for wb in cfg.get("wall_barriers", []):
        bb = _shape_bbox(wb)
        if bb and (bb[2] - bb[0]) * (bb[3] - bb[1]) < 1200:
            rois.append((wb["name"], bb[0], bb[1], bb[2], bb[3]))
    if not rois and not bad_items:
        return

    padded = []
    for name, x0, y0, x1, y1 in rois:
        px0 = max(0.0, min(x0 - 6.0, 0.5 * (x0 + x1) - 11.0))
        py0 = max(0.0, min(y0 - 6.0, 0.5 * (y0 + y1) - 11.0))
        px1 = min(100.0, max(x1 + 6.0, 0.5 * (x0 + x1) + 11.0))
        py1 = min(100.0, max(y1 + 6.0, 0.5 * (y0 + y1) + 11.0))
        merged = False
        for i, (mname, mx0, my0, mx1, my1) in enumerate(padded):
            ix0, iy0 = max(px0, mx0), max(py0, my0)
            ix1, iy1 = min(px1, mx1), min(py1, my1)
            if ix1 > ix0 and iy1 > iy0:
                inter = (ix1 - ix0) * (iy1 - iy0)
                smaller = min((px1 - px0) * (py1 - py0), (mx1 - mx0) * (my1 - my0))
                if inter > 0.35 * max(smaller, 1e-3):
                    padded[i] = (f"{mname}+{name}", min(px0, mx0), min(py0, my0), max(px1, mx1), max(py1, my1))
                    merged = True
                    break
        if not merged:
            padded.append((name, px0, py0, px1, py1))

    im = Image.open(img_path).convert("RGB")
    bw, bh = im.size
    tiles = []
    for name, x0, y0, x1, y1 in padded[:8]:
        crop = im.crop((int(bw * x0 / 100.0), int(bh * y0 / 100.0), int(bw * x1 / 100.0), int(bh * y1 / 100.0)))
        cw, ch = crop.size
        zoom = crop.resize((max(1, cw * 2), max(1, ch * 2)), Image.Resampling.LANCZOS)
        tiles.append((name, zoom))
    if not tiles:
        return
    cols = 2
    cell_w = max(t[1].width for t in tiles)
    cell_h = max(t[1].height for t in tiles) + 28
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell_w + (cols + 1) * 12, rows * cell_h + (rows + 1) * 12), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)
    for idx, (name, tile) in enumerate(tiles):
        r, c = divmod(idx, cols)
        ox = 12 + c * (cell_w + 12)
        oy = 12 + r * (cell_h + 12)
        draw.text((ox + 4, oy + 4), name[:46], fill=(255, 230, 140))
        sheet.paste(tile, (ox, oy + 24))
    sheet.save(out_zoom_path, quality=92)
    print(f"[OK] Rendered zooms: {out_zoom_path}")


def cmd_render(args):
    html, assets, levels = load_game_data()
    hang_anch = ig.load_hang_anchors(html)
    edge_anch = ig.load_edge_anchors(html)
    surfaces = load_surfaces()
    os.makedirs(args.out, exist_ok=True)
    needed = {it["img"] for lid in args.levels for it in levels[str(lid)]["items"]}
    fp_map = ensure_footprints(assets, needed) if (args.overlay or args.zooms) else {}
    sp_size_cache = {}
    for ik in needed:
        sp_size_cache[ik] = vl.get_image_size(clean_asset_path(assets[ik])) or (256, 256)
    jobs = []
    tag_part = f"_{args.tag}" if getattr(args, "tag", None) else ""
    roi = _parse_roi(args.roi) if getattr(args, "roi", None) else None
    for lid in args.levels:
        lvl = levels[str(lid)]
        bg_p = clean_asset_path(assets[lvl["bg"]])
        bw, bh = vl.get_image_size(bg_p)
        resolved_items = []
        for _, it in ig.stable_z_sort(lvl["items"], default_z=10):
            sw, sh = sp_size_cache[it["img"]]
            tr = ig.resolve_item_transform(
                it, sw, sh, bw, bh,
                hang_anchors=hang_anch, edge_anchors=edge_anch, default_z=10,
            )
            resolved_items.append({
                "id": it["id"], "path": clean_asset_path(assets[it["img"]]),
                "x": tr["cx_pct"], "y": tr["cy_pct"], "w": tr["w_pct"],
                "sy": tr["sy"], "rot": tr["rot"], "z": tr["z"], "flipX": tr["eff_flip"],
            })
        job = {
            "lid": lid,
            "bg_path": bg_p, "bg_w": bw, "bg_h": bh,
            "out_path": os.path.join(args.out, f"l{lid}{tag_part}_{'overlay' if args.overlay else 'scene'}.jpg"),
            "items": resolved_items,
        }
        bad_fps = []
        good_fps = []
        top_caps = []
        if args.overlay and str(lid) in surfaces:
            cfg = surfaces[str(lid)]
            elev_names = {s["name"] for s in cfg.get("elevated", [])}
            floor_by_name = {s["name"]: s for s in cfg.get("floor", [])}
            container_counts = Counter()
            for it in lvl["items"]:
                ok, reason, fp = check_item_pos(it, cfg, fp_map, bw, bh, container_counts=container_counts, hang_anchors=hang_anch, edge_anchors=edge_anch, strict_shelf=True)
                if ok and reason in floor_by_name:
                    intr = audit_floor_upper_intrusions(it, floor_by_name[reason], cfg, fp_map, bw, bh, hang_anchors=hang_anch)
                    if intr:
                        ok, reason = False, intr
                fc, fy, hs, top_y, lx, rx = compute_footprint(it, fp_map, bw, bh, hang_anchors=hang_anch, edge_anchors=edge_anch)
                if ok:
                    container_counts[reason] += 1
                    if fp and not reason.startswith("exempt:"):
                        good_fps.append([fp[0], fp[1], fp[2]])
                    if reason in elev_names:
                        top_caps.append([0.5 * (lx + rx), top_y, 0.35 * (rx - lx)])
                elif fp:
                    bad_fps.append([fp[0], fp[1], fp[2]])
                    top_caps.append([0.5 * (lx + rx), top_y, 0.35 * (rx - lx)])
            job["overlay"] = {
                "elevated": cfg.get("elevated", []),
                "hang_bounds": cfg.get("hang_bounds", []),
                "floor_exclusions": cfg.get("floor_exclusions", []),
                "wall_barriers": cfg.get("wall_barriers", []),
                "floor": cfg.get("floor", []),
                "valid_footprints": good_fps,
                "elevated_top_caps": top_caps,
                "failing_footprints": bad_fps
            }
        job["_bad_fps"] = bad_fps
        jobs.append(job)
    run_swift_renderer("render", jobs)
    for j in jobs:
        print(f"[OK] Rendered: {j['out_path']}")
        if roi:
            from PIL import Image, ImageDraw
            rx0, ry0, rx1, ry1 = roi
            im = Image.open(j["out_path"]).convert("RGB")
            iw, ih = im.size
            cx0, cy0 = int(iw * rx0 / 100.0), int(ih * ry0 / 100.0)
            cx1, cy1 = int(iw * rx1 / 100.0), int(ih * ry1 / 100.0)
            crop = im.crop((cx0, cy0, cx1, cy1))
            zoom = crop.resize((max(1, crop.width * 2), max(1, crop.height * 2)), Image.Resampling.LANCZOS)
            if getattr(args, "labels", False):
                draw = ImageDraw.Draw(zoom)
                for rit in j["items"]:
                    if rx0 <= rit["x"] <= rx1 and ry0 <= rit["y"] <= ry1:
                        lx = int((rit["x"] / 100.0 * iw - cx0) * 2)
                        ly = int((rit["y"] / 100.0 * ih - cy0) * 2)
                        short_id = rit["id"].split("_")[-1]
                        draw.text((lx - 8, ly - 6), short_id, fill=(255, 255, 80), stroke_width=2, stroke_fill=(0, 0, 0))
            roi_out = j["out_path"].replace(".jpg", "_roi.jpg")
            zoom.save(roi_out, quality=92)
            print(f"[OK] Rendered ROI 2x zoom: {roi_out}")
        lid_str = str(j["lid"])
        if (args.zooms or args.overlay) and lid_str in surfaces:
            _write_zoom_sheet(surfaces[lid_str], j["_bad_fps"], j["out_path"], os.path.join(args.out, f"l{j['lid']}{tag_part}_zooms.jpg"))
    if getattr(args, "grid", False) and len(jobs) >= 2:
        from PIL import Image, ImageDraw
        cols = 2 if len(jobs) <= 4 else 3
        rows = (len(jobs) + cols - 1) // cols
        tw, th = 688, 344
        sheet = Image.new("RGB", (cols * tw, rows * th), (20, 20, 24))
        draw = ImageDraw.Draw(sheet)
        for idx, j in enumerate(jobs):
            r, c = divmod(idx, cols)
            tile = Image.open(j["out_path"]).convert("RGB").resize((tw, th), Image.Resampling.LANCZOS)
            sheet.paste(tile, (c * tw, r * th))
            draw.rectangle([c * tw + 6, r * th + 6, c * tw + 64, r * th + 28], fill=(0, 0, 0))
            draw.text((c * tw + 12, r * th + 10), f"L{j['lid']}", fill=(255, 240, 160))
        grid_out = os.path.join(args.out, f"grid_l{jobs[0]['lid']}_l{jobs[-1]['lid']}{tag_part}.jpg")
        sheet.save(grid_out, quality=88)
        print(f"[OK] Rendered pure-visual overview grid: {grid_out}")


def _bbox_overlap_ratio(b1, b2):
    ix = max(0.0, min(b1[2], b2[2]) - max(b1[0], b2[0]))
    iy = max(0.0, min(b1[3], b2[3]) - max(b1[1], b2[1]))
    if ix <= 0.0 or iy <= 0.0:
        return 0.0
    a1 = max(1e-6, (b1[2] - b1[0]) * (b1[3] - b1[1]))
    a2 = max(1e-6, (b2[2] - b2[0]) * (b2[3] - b2[1]))
    return (ix * iy) / min(a1, a2)


def audit_shelf_collisions(by_shelf, floor_items, fp_map, bw, bh, hang_anchors=None, sib_thresh=0.50, floor_thresh=0.22):
    """Detect severe same-shelf sibling pileups, tall floor items intruding into shelf items, and same-shelf front/back Z inversions."""
    sib_errs, fl_errs, z_inv_warns = [], [], []
    all_sh = []
    for sname, its in by_shelf.items():
        boxes = []
        for it in its:
            rlx, rty, rrx, rby, _ = compute_rotated_bbox(it, fp_map, bw, bh, hang_anchors=hang_anchors, min_rot=15.0)
            box = (rlx, rty, rrx, rby)
            boxes.append((it, box))
            all_sh.append((sname, it, box))
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                it1, b1 = boxes[i]
                it2, b2 = boxes[j]
                ov = _bbox_overlap_ratio(b1, b2)
                if ov >= sib_thresh:
                    sib_errs.append((it1, f"SHELF_SIBLING_OVERLAP({sname}:{it1['id']}+{it2['id']}={ov*100:.0f}%)"))
                if ov >= 0.15:
                    z1, z2 = it1.get("z", 10), it2.get("z", 10)
                    if b1[3] > b2[3] + 1.2 and z1 < z2:
                        z_inv_warns.append((it1, f"SHELF_Z_INVERSION({sname}:front {it1['id']}[z={z1}]<back {it2['id']}[z={z2}],ov={ov*100:.0f}%)"))
                    elif b2[3] > b1[3] + 1.2 and z2 < z1:
                        z_inv_warns.append((it2, f"SHELF_Z_INVERSION({sname}:front {it2['id']}[z={z2}]<back {it1['id']}[z={z1}],ov={ov*100:.0f}%)"))
    for fl_it in floor_items:
        rlx, rty, rrx, rby, _ = compute_rotated_bbox(fl_it, fp_map, bw, bh, hang_anchors=hang_anchors, min_rot=15.0)
        fb = (rlx, rty, rrx, rby)
        for sname, sh_it, sb in all_sh:
            if rby <= sb[3] + 0.5:
                continue
            ov = _bbox_overlap_ratio(fb, sb)
            if ov >= floor_thresh:
                fl_errs.append((fl_it, f"FLOOR_INTRUDES_SHELF({fl_it['id']}->{sname}:{sh_it['id']}={ov*100:.0f}%)"))
    return sib_errs, fl_errs, z_inv_warns


def cmd_shelf_audit(args):
    """Audit all shelves across levels for upper-plank piercing, front-post occlusion, lip overhang, ceiling breach, side-wall/barrier, sibling pileup, floor intrusion, Z-inversion, and sparsity."""
    html, assets, levels = load_game_data()
    hang_anch = load_hang_anchors(html)
    edge_anch = load_edge_anchors(html)
    surfaces = load_surfaces()
    lids = [int(k) for k in sorted(surfaces.keys(), key=int)] if args.all_configured else args.levels
    needed = {it["img"] for lid in lids for it in levels[str(lid)]["items"]}
    fp_map = ensure_footprints(assets, needed)

    tot_shelves = 0
    tot_pierce = 0
    tot_post = 0
    tot_lip = 0
    tot_ceil = 0
    tot_side = 0
    tot_sib = 0
    tot_fl_int = 0
    tot_z_inv = 0
    tot_empty = 0
    tot_sparse = 0

    for lid in lids:
        cfg = surfaces.get(str(lid))
        if not cfg:
            continue
        lvl = levels[str(lid)]
        shelves = [s for s in cfg.get("elevated", []) if is_shelf_surface(s)]
        top_shelves = [s for s in cfg.get("elevated", []) if is_top_shelf_surface(s)]
        if not shelves and not top_shelves:
            continue
        bw, bh = vl.get_image_size(clean_asset_path(assets[lvl["bg"]]))
        shelf_names = {s["name"] for s in shelves}
        top_shelf_names = {s["name"] for s in top_shelves}
        all_shelf_names = shelf_names | top_shelf_names
        floor_names = {s["name"] for s in cfg.get("floor", [])}
        counts = Counter()
        by_shelf = {s["name"]: [] for s in shelves + top_shelves}
        floor_items = []
        pierce, post, lip, ceil, side = [], [], [], [], []
        cc = Counter()
        for it in lvl["items"]:
            ok, reason, fp = check_item_pos(it, cfg, fp_map, bw, bh, container_counts=cc, hang_anchors=hang_anch, edge_anchors=edge_anch, strict_shelf=True)
            if ok:
                cc[reason] += 1
                if reason in shelf_names:
                    counts[reason] += 1
                    by_shelf[reason].append(it)
                elif reason in top_shelf_names:
                    by_shelf[reason].append(it)
                elif reason in floor_names:
                    floor_items.append(it)
            else:
                ok0, r0, _ = check_item_pos(it, cfg, fp_map, bw, bh, hang_anchors=hang_anch, edge_anchors=edge_anch, strict_shelf=False)
                if reason.startswith("SHELF_PIERCE_UPPER"):
                    pierce.append((it, reason))
                elif reason.startswith("SHELF_FRONT_POST_BREACH"):
                    post.append((it, reason))
                elif reason.startswith("SHELF_LIP_OVERHANG"):
                    lip.append((it, reason))
                elif reason.startswith("SHELF_CEILING_BREACH"):
                    ceil.append((it, reason))
                elif reason.startswith("SHELF_SIDE_WALL_BREACH") or (
                    reason.startswith("WALL_BARRIER(") and ("shelf_side" in reason or (ok0 and r0 in all_shelf_names))
                ):
                    side.append((it, reason))
                if ok0 and r0 in shelf_names:
                    counts[r0] += 1
                    by_shelf[r0].append(it)
                elif ok0 and r0 in top_shelf_names:
                    by_shelf[r0].append(it)
                elif ok0 and r0 in floor_names:
                    floor_items.append(it)

        sib_ov, fl_int, z_inv = audit_shelf_collisions(by_shelf, floor_items, fp_map, bw, bh, hang_anchors=hang_anch)

        empty_list, sparse_list, deep_list = [], [], []
        for s in shelves:
            tot_shelves += 1
            _, _, span_x, depth_y, plank_len = shelf_plank_metrics(s)
            if depth_y > 4.8:
                deep_list.append(f"{s['name']}(纵深{depth_y:.1f}%>4.8%)")
            est_cap = max(1, min(6, int(round(plank_len / 4.2))))
            if s.get("max_items"):
                est_cap = min(est_cap, int(s["max_items"]))
            c = counts[s["name"]]
            if c == 0:
                empty_list.append(f"{s['name']}(0/{est_cap})")
            elif c < est_cap and est_cap >= 2:
                sparse_list.append(f"{s['name']}({c}/{est_cap})")
        for s in top_shelves:
            _, _, _, depth_y, _ = shelf_plank_metrics(s)
            if depth_y > 4.8:
                deep_list.append(f"{s['name']}(顶板纵深{depth_y:.1f}%>4.8%)")

        tot_pierce += len(pierce)
        tot_post += len(post)
        tot_lip += len(lip)
        tot_ceil += len(ceil)
        tot_side += len(side)
        tot_sib += len(sib_ov)
        tot_fl_int += len(fl_int)
        tot_z_inv += len(z_inv)
        tot_empty += len(empty_list)
        tot_sparse += len(sparse_list)

        has_err = bool(pierce or post or lip or ceil or side or sib_ov or fl_int)
        if has_err or empty_list or (args.verbose and (sparse_list or deep_list or z_inv)):
            st = "FAIL" if has_err else ("EMPTY" if empty_list else ("Z-WARN" if z_inv and not sparse_list else "SPARSE"))
            print(
                f"[{st:6s}] L{lid:2d} {lvl.get('title',''):<8s} | shelves={len(shelves):2d} "
                f"pierce={len(pierce)} post={len(post)} lip={len(lip)} ceil={len(ceil)} side={len(side)} "
                f"sib={len(sib_ov)} fl_int={len(fl_int)} z_inv={len(z_inv)} empty={len(empty_list)} sparse={len(sparse_list)}"
            )
            if args.verbose:
                for it, r in pierce + post + lip + ceil + side + sib_ov + fl_int:
                    print(f"    [ERR] {it['id']} ({it['img']}): {r}")
                for it, r in z_inv:
                    print(f"    [Z-WARN] {it['id']} ({it['img']}): {r}")
                if deep_list:
                    print(f"    [CFG-WARN] 多边形过厚(疑似包进竖直格口/背板，易导致半空漂浮): {', '.join(deep_list)}")
                if empty_list:
                    print(f"    [EMPTY] {', '.join(empty_list)}")
                if sparse_list:
                    print(f"    [SPARSE] {', '.join(sparse_list)}")

    print("-" * 96)
    print(
        f"Shelf Audit Summary ({tot_shelves} shelves across {len(lids)} levels): "
        f"pierce={tot_pierce}, post={tot_post}, lip_overhang={tot_lip}, ceiling={tot_ceil}, side_wall={tot_side}, "
        f"sibling_ov={tot_sib}, floor_intrude={tot_fl_int}, z_inv_warn={tot_z_inv}, empty={tot_empty}, sparse={tot_sparse}"
    )
    sys.exit(1 if (tot_pierce or tot_post or tot_lip or tot_ceil or tot_side or tot_sib or tot_fl_int) else 0)


def _sample_shelf_centerline_spots(s, cfg, it, fp_map, bw, bh, existing_pts, existing_w_map, container_counts):
    """Sample candidate (x, y) along the shelf's true 2.5D isometric centerline with strict shelf safety."""
    x_min, x_max, span_x, depth_y, plank_len = shelf_plank_metrics(s)
    if span_x < 1.5:
        return []
    m = fp_map[it["img"]]
    w_pct = it["w"]
    h_pct = w_pct * (m["h_px"] / m["w_px"]) * (bw / bh)
    vis_w = w_pct * (m["right_frac"] - m["left_frac"])
    foot_off_y = h_pct * (m["bot_frac"] - 0.5)
    fl, fr = m["foot_left_frac"], m["foot_right_frac"]
    if it.get("flipX"):
        fl, fr = 1.0 - fr, 1.0 - fl
    foot_off_x = w_pct * (0.5 * (fl + fr) - 0.5)

    n_steps = max(14, int(span_x / 0.45))
    cands = []
    for i in range(1, n_steps):
        fc = x_min + (span_x * i / n_steps)
        yr = poly_y_range_at_x(s["pts"], fc)
        if not yr:
            continue
        y_top, y_bot = yr
        local_d = y_bot - y_top
        if local_d < 0.8:
            continue
        # Try depth fractions centered on mid-plank (0.48, 0.40, 0.56, 0.34) so pointed items never dangle off front apron
        for df in (0.48, 0.40, 0.56, 0.34):
            fy = y_top + local_d * df
            cx = round(fc - foot_off_x, 1)
            cy = round(fy - foot_off_y, 1)
            ok, sname, _ = check_item_pos(
                it, cfg, fp_map, bw, bh, cx, cy,
                is_autofix=True, container_counts=container_counts, strict_shelf=True
            )
            if not ok or sname != s["name"]:
                continue
            # Check spacing & true rotated-bbox overlap against sibling items already on this shelf
            rlx, rty, rrx, rby, _ = compute_rotated_bbox(it, fp_map, bw, bh, cx, cy, min_rot=15.0)
            cand_box = (rlx, rty, rrx, rby)
            too_close = False
            min_gap_score = 99.0
            for ex_entry in existing_pts:
                ex_x, ex_y, ex_vw = ex_entry[0], ex_entry[1], ex_entry[2]
                dx = abs(cx - ex_x)
                dy = abs(cy - ex_y)
                dist = math.hypot(dx, dy)
                min_req = max(2.0, 0.46 * (vis_w + ex_vw))
                if dist < min_req:
                    too_close = True
                    break
                if len(ex_entry) >= 4 and ex_entry[3] is not None:
                    if _bbox_overlap_ratio(cand_box, ex_entry[3]) >= 0.44:
                        too_close = True
                        break
                if dist < min_gap_score:
                    min_gap_score = dist
            if too_close:
                continue
            # Score: prefer well-spaced spots near mid-plank centerline (df=0.48)
            depth_pen = abs(df - 0.48) * 3.0
            # Reward being spaced away from existing items & shelf ends
            end_clear = min(fc - x_min, x_max - fc)
            end_pen = max(0.0, 2.2 - end_clear) * 1.5
            score = -min(min_gap_score, 8.0) + depth_pen + end_pen
            cands.append((score, cx, cy, fc, fy))
            break  # Found best depth at this x
    cands.sort(key=lambda t: t[0])
    return cands


def cmd_pack_shelves(args):
    """Optimize shelf placement across levels:
    1. Fix every SHELF_PIERCE_UPPER / SHELF_LIP_OVERHANG / SHELF_CEILING_BREACH item (re-seat on centerline or move to open surface).
    2. Fill empty & sparse shelves with appropriately-sized items from floor/open surfaces along the 2.5D plank centerline.
    """
    html, assets, levels = load_game_data()
    hang_anch = ig.load_hang_anchors(html)
    surfaces = load_surfaces()
    lids = [int(k) for k in sorted(surfaces.keys(), key=int)] if args.all_configured else args.levels
    needed = {it["img"] for lid in lids for it in levels[str(lid)]["items"]}
    fp_map = ensure_footprints(assets, needed)

    grid_pts = [(gx, gy) for gx in [round(2 + i * 0.8, 1) for i in range(120)]
                         for gy in [round(4 + j * 0.8, 1) for j in range(118)]]

    total_fixed = 0
    total_packed = 0
    levels_touched = 0

    for lid in lids:
        cfg = surfaces.get(str(lid))
        if not cfg:
            continue
        lvl = copy.deepcopy(levels[str(lid)])
        shelves = [s for s in cfg.get("elevated", []) if is_shelf_surface(s)]
        top_shelves = [s for s in cfg.get("elevated", []) if is_top_shelf_surface(s)]
        if not shelves and not top_shelves:
            continue
        bw, bh = vl.get_image_size(clean_asset_path(assets[lvl["bg"]]))
        shelf_by_name = {s["name"]: s for s in shelves}
        top_shelf_by_name = {s["name"]: s for s in top_shelves}
        all_shelf_by_name = {**shelf_by_name, **top_shelf_by_name}
        floor_names = {s["name"] for s in cfg.get("floor", [])}

        sL, eL = get_level_span(html, lid)
        blk = html[sL:eL]
        changed_in_lvl = 0

        # Classify every item's current surface and strict-shelf validity
        shelf_items = {s["name"]: [] for s in shelves + top_shelves}
        before_shelf_total = 0
        bad_shelf_items = []
        floor_pool = []
        all_placed = []
        special_pts = []
        cc = Counter()

        for it in lvl["items"]:
            if is_special_layered(it, cfg):
                special_pts.append((it["x"], it["y"]))
                continue
            ok_strict, r_strict, _ = check_item_pos(it, cfg, fp_map, bw, bh, container_counts=cc, hang_anchors=hang_anch, strict_shelf=True)
            fc, fy, hs, top_y, lx, rx = compute_footprint(it, fp_map, bw, bh, hang_anchors=hang_anch)
            vis_w = rx - lx
            vis_h = fy - top_y
            if ok_strict:
                cc[r_strict] += 1
                all_placed.append((it["x"], it["y"]))
                if r_strict in all_shelf_by_name:
                    shelf_items[r_strict].append((it, vis_w, vis_h))
                    if r_strict in shelf_by_name:
                        before_shelf_total += 1
                elif r_strict in floor_names:
                    floor_pool.append((it, vis_w, vis_h, r_strict))
            else:
                ok_loose, r_loose, _ = check_item_pos(it, cfg, fp_map, bw, bh, hang_anchors=hang_anch, strict_shelf=False)
                # Also catch shelf items failing base-level checks (BACK_EDGE_OVERHANG, EDGE_OVERHANG, SHELF_CEILING_BREACH, etc.)
                target_sh = r_loose if (ok_loose and r_loose in all_shelf_by_name) else None
                if target_sh is None:
                    m_sh = re.search(r"\(([^:)]+)", r_strict)
                    if m_sh:
                        cand_sh = m_sh.group(1).split("->", 1)[0]
                        if cand_sh in all_shelf_by_name:
                            target_sh = cand_sh
                if target_sh is not None:
                    bad_shelf_items.append((it, target_sh, r_strict, vis_w, vis_h))
                    if target_sh in shelf_by_name:
                        before_shelf_total += 1
                else:
                    all_placed.append((it["x"], it["y"]))

        def _ex_pts_with_boxes(sname):
            out = []
            for x_it, x_vw, _ in shelf_items[sname]:
                rlx, rty, rrx, rby, _ = compute_rotated_bbox(x_it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)
                out.append((x_it["x"], x_it["y"], x_vw, (rlx, rty, rrx, rby)))
            return out

        def _all_shelf_boxes(exclude_id=None):
            return [
                compute_rotated_bbox(x_it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)[:4]
                for s_list in shelf_items.values() for x_it, _, _ in s_list
                if exclude_id is None or x_it["id"] != exclude_id
            ]

        _UNWRAPPED_FOOD_RE = re.compile(
            r"(hot_cocoa|gingerbread|cake|bread|croissant|cupcake|toast|sandwich|"
            r"corndog|hotdog|pretzel|popcorn|ice_cream|popsicle|shaved_ice|"
            r"cotton_candy|lollipop|coffee|latte|boba|donut|pastry|waffle|"
            r"pancake|muffin|ramen|sushi|pizza|burger|dumpling|noodle|hot_pot|"
            r"tanghulu|candy_stick|macaron)"
        )
        _SEALED_FOOD_EXEMPT_RE = re.compile(r"^(snack_|drink_|soda_|thermos|kg_milk_box)")
        _UNWRAPPED_FOOD_CATS = {
            "hot_cocoa", "gingerbread", "bakery", "coffee", "ice_treat",
            "park_snack", "sweet", "dessert", "pastry", "cake", "bread",
            "ice_cream", "boba", "breakfast", "dumpling", "noodles",
            "hot_pot", "tanghulu", "rice_cake", "sf_macarons",
        }

        def _is_bare_food(it):
            ik = it.get("img", "")
            if _SEALED_FOOD_EXEMPT_RE.search(ik):
                return False
            return it.get("cat") in _UNWRAPPED_FOOD_CATS or bool(_UNWRAPPED_FOOD_RE.search(ik))

        def _eject_to_open_surface(it, vis_w, vis_h, exclude_id=None):
            """Move item to nearest valid non-shelf open surface (table/floor), never onto shelves, shelf_top, or floor for bare food."""
            all_sh_boxes = _all_shelf_boxes(exclude_id=exclude_id)
            forbid_floor = (lid >= 55 and _is_bare_food(it))
            ox, oy = it["x"], it["y"]
            best, best_surf, best_sc = None, None, 1e9
            for max_d in (32.0, 60.0, 95.0):
                for gx, gy in grid_pts:
                    dist = math.hypot(gx - ox, gy - oy)
                    if dist > max_d:
                        continue
                    ok, sn, _ = check_item_pos(it, cfg, fp_map, bw, bh, gx, gy, is_autofix=True, container_counts=cc, strict_shelf=True)
                    if not ok or sn in all_shelf_by_name:
                        continue
                    if forbid_floor and sn in floor_names:
                        continue
                    if sn in floor_names:
                        fb = compute_rotated_bbox(it, fp_map, bw, bh, gx, gy, min_rot=15.0)[:4]
                        if any(fb[3] > sb[3] + 0.5 and _bbox_overlap_ratio(fb, sb) >= 0.20 for sb in all_sh_boxes):
                            continue
                    crowd = sum((9.0 - ((gx - px) ** 2 + (gy - py) ** 2)) * 1.8 for px, py in all_placed if (gx - px) ** 2 + (gy - py) ** 2 < 9.0)
                    edge_pen = 0.0
                    for edx, edy in ((-0.8, 0.0), (0.8, 0.0), (0.0, -0.8), (0.0, 0.8)):
                        n_ok, n_sn, _ = check_item_pos(it, cfg, fp_map, bw, bh, gx + edx, gy + edy, is_autofix=True, container_counts=cc, strict_shelf=True)
                        if not n_ok or n_sn != sn:
                            edge_pen += 2.2
                    if dist + crowd + edge_pen < best_sc:
                        best_sc, best, best_surf = dist + crowd + edge_pen, (gx, gy), sn
                if best is not None:
                    break
            if best is None:
                return None, None, None
            nx, ny = round(best[0], 1), round(best[1], 1)
            return nx, ny, best_surf

        used_ids = set()
        fixed_here = 0
        packed_here = 0

        # Phase A: Fix every bad shelf / top-shelf item (re-seat on same centerline first; else eject to open surface)
        for it, orig_shelf, fail_reason, vis_w, vis_h in bad_shelf_items:
            s = all_shelf_by_name[orig_shelf]
            ex_pts = _ex_pts_with_boxes(orig_shelf)
            cands = _sample_shelf_centerline_spots(s, cfg, it, fp_map, bw, bh, ex_pts, None, cc)
            placed_ok = False
            if cands:
                cands.sort(key=lambda t: math.hypot(t[1] - it["x"], t[2] - it["y"]))
                _, nx, ny, _, _ = cands[0]
                it["x"], it["y"] = nx, ny
                shelf_items[orig_shelf].append((it, vis_w, vis_h))
                cc[orig_shelf] += 1
                all_placed.append((nx, ny))
                blk = patch_item_in_block(blk, it["id"], x=nx, y=ny)
                placed_ok = True
            if not placed_ok:
                nx, ny, best_surf = _eject_to_open_surface(it, vis_w, vis_h, exclude_id=it["id"])
                if best_surf is not None:
                    it["x"], it["y"] = nx, ny
                    cc[best_surf] += 1
                    all_placed.append((nx, ny))
                    if best_surf in floor_names:
                        floor_pool.append((it, vis_w, vis_h, best_surf))
                    blk = patch_item_in_block(blk, it["id"], x=nx, y=ny)
                    placed_ok = True
            if placed_ok:
                fixed_here += 1
                changed_in_lvl += 1

        # Phase B (de-overlap BEFORE refill): Resolve severe same-shelf / top-shelf sibling pileups (ov>=0.48)
        for sname, s_list in list(shelf_items.items()):
            s = all_shelf_by_name[sname]
            keep = []
            for it, vis_w, vis_h in s_list:
                b_cur = compute_rotated_bbox(it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)[:4]
                overlaps = any(_bbox_overlap_ratio(b_cur, compute_rotated_bbox(k_it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)[:4]) >= 0.48 for k_it, _, _ in keep)
                if not overlaps:
                    keep.append((it, vis_w, vis_h))
                    continue
                ex_pts = [(k_it["x"], k_it["y"], k_vw, compute_rotated_bbox(k_it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)[:4]) for k_it, k_vw, _ in keep]
                cands = _sample_shelf_centerline_spots(s, cfg, it, fp_map, bw, bh, ex_pts, None, cc)
                if cands:
                    cands.sort(key=lambda t: math.hypot(t[1] - it["x"], t[2] - it["y"]))
                    _, nx, ny, _, _ = cands[0]
                    it["x"], it["y"] = nx, ny
                    keep.append((it, vis_w, vis_h))
                    blk = patch_item_in_block(blk, it["id"], x=nx, y=ny)
                    fixed_here += 1
                    changed_in_lvl += 1
                else:
                    nx, ny, best_surf = _eject_to_open_surface(it, vis_w, vis_h, exclude_id=it["id"])
                    if best_surf is not None:
                        it["x"], it["y"] = nx, ny
                        cc[sname] = max(0, cc[sname] - 1)
                        cc[best_surf] += 1
                        all_placed.append((nx, ny))
                        if best_surf in floor_names:
                            floor_pool.append((it, vis_w, vis_h, best_surf))
                        blk = patch_item_in_block(blk, it["id"], x=nx, y=ny)
                        fixed_here += 1
                        changed_in_lvl += 1
                    else:
                        keep.append((it, vis_w, vis_h))
            shelf_items[sname] = keep

        # Phase C: Balanced refill of empty & sparse shelves from floor_pool (runs AFTER de-overlap so shelves stay full)
        if not args.fix_only and lid >= 3 and shelves:
            shelf_order = []
            for s in shelves:
                _, _, span_x, depth_y, plank_len = shelf_plank_metrics(s)
                est_cap = max(1, min(6, int(round(plank_len / 4.0))))
                if s.get("max_items"):
                    est_cap = min(est_cap, int(s["max_items"]))
                cur_n = len(shelf_items[s["name"]])
                if cur_n < est_cap:
                    shelf_order.append((0 if cur_n == 0 else 1, -(est_cap - cur_n), s, est_cap))
            shelf_order.sort(key=lambda t: (t[0], t[1]))

            for _, _, s, est_cap in shelf_order:
                mh = s.get("max_h_pct")
                _, _, span_x, depth_y, _ = shelf_plank_metrics(s)
                max_take_total = max(0, len(floor_pool) - max(12, int(len(floor_pool) * 0.40)))
                while len(shelf_items[s["name"]]) < est_cap and len(used_ids) < max_take_total:
                    existing_cats = Counter(x_it["cat"] for x_it, _, _ in shelf_items[s["name"]])
                    existing_imgs = Counter(x_it["img"] for x_it, _, _ in shelf_items[s["name"]])
                    ex_pts = _ex_pts_with_boxes(s["name"])

                    best_choice = None
                    best_choice_score = 1e9
                    for it, vis_w, vis_h, orig_fl in floor_pool:
                        if it["id"] in used_ids:
                            continue
                        if it["w"] >= 6.4 or vis_w > span_x * 0.72:
                            continue
                        if mh is not None and vis_h > mh - 0.35:
                            continue
                        h_target = (mh * 0.72) if mh is not None else 9.0
                        h_pen = abs(vis_h - h_target) * 0.5
                        div_pen = existing_cats[it["cat"]] * 3.5 + existing_imgs[it["img"]] * 6.0
                        cands = _sample_shelf_centerline_spots(s, cfg, it, fp_map, bw, bh, ex_pts, None, cc)
                        if not cands:
                            continue
                        spot_sc, nx, ny, fc, fy = cands[0]
                        total_sc = spot_sc + h_pen + div_pen
                        if total_sc < best_choice_score:
                            best_choice_score = total_sc
                            best_choice = (it, vis_w, vis_h, nx, ny, fy)
                    if best_choice is None:
                        break
                    it, vis_w, vis_h, nx, ny, fy = best_choice
                    used_ids.add(it["id"])
                    it["x"], it["y"] = nx, ny
                    nz = max(10, min(14, int(10 + round((fy / 100.0) * 4))))
                    it["z"] = nz
                    shelf_items[s["name"]].append((it, vis_w, vis_h))
                    cc[s["name"]] += 1
                    all_placed.append((nx, ny))
                    blk = patch_item_in_block(blk, it["id"], x=nx, y=ny, z=nz)
                    packed_here += 1
                    changed_in_lvl += 1

        # Phase D: Resolve FLOOR_INTRUDES_SHELF (floor items covering >= 30% of any shelf/top-shelf item)
        all_sh_boxes_final = _all_shelf_boxes()
        for fl_it, _, _, _ in floor_pool:
            if fl_it["id"] in used_ids:
                continue
            fb = compute_rotated_bbox(fl_it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)[:4]
            if not any(fb[3] > sb[3] + 0.5 and _bbox_overlap_ratio(fb, sb) >= 0.22 for sb in all_sh_boxes_final):
                continue
            ox, oy = fl_it["x"], fl_it["y"]
            best, best_sc = None, 1e9
            for max_d in (24.0, 48.0):
                for gx, gy in grid_pts:
                    dist = math.hypot(gx - ox, gy - oy)
                    if dist > max_d:
                        continue
                    ok, sn, _ = check_item_pos(fl_it, cfg, fp_map, bw, bh, gx, gy, is_autofix=True, container_counts=cc, strict_shelf=True)
                    if not ok or sn not in floor_names:
                        continue
                    fb2 = compute_rotated_bbox(fl_it, fp_map, bw, bh, gx, gy, min_rot=15.0)[:4]
                    if any(fb2[3] > sb[3] + 0.5 and _bbox_overlap_ratio(fb2, sb) >= 0.20 for sb in all_sh_boxes_final):
                        continue
                    crowd = sum((9.0 - ((gx - px) ** 2 + (gy - py) ** 2)) * 1.8 for px, py in all_placed if (gx - px) ** 2 + (gy - py) ** 2 < 9.0)
                    if dist + crowd < best_sc:
                        best_sc, best = dist + crowd, (gx, gy)
                if best is not None:
                    break
            if best is not None:
                nx, ny = round(best[0], 1), round(best[1], 1)
                fl_it["x"], fl_it["y"] = nx, ny
                all_placed.append((nx, ny))
                blk = patch_item_in_block(blk, fl_it["id"], x=nx, y=ny)
                fixed_here += 1
                changed_in_lvl += 1

        # Phase E: Resolve same-shelf & top-shelf Z-inversions (front bot_y > back bot_y + 1.2 => z_front >= z_back)
        for sname, s_list in shelf_items.items():
            if len(s_list) < 2:
                continue
            entries = []
            for it, _, _ in s_list:
                b = compute_rotated_bbox(it, fp_map, bw, bh, hang_anchors=hang_anch, min_rot=15.0)[:4]
                entries.append([it, b])
            entries.sort(key=lambda e: e[1][3])  # back-to-front by bot_y
            for i in range(len(entries)):
                for j in range(i + 1, len(entries)):
                    it_b, bb = entries[i]
                    it_f, bf = entries[j]
                    if bf[3] > bb[3] + 1.2 and _bbox_overlap_ratio(bb, bf) >= 0.15:
                        zb, zf = it_b.get("z", 10), it_f.get("z", 10)
                        if zf < zb:
                            it_f["z"] = zb
                            blk = patch_item_in_block(blk, it_f["id"], z=zb)
                            changed_in_lvl += 1

        if changed_in_lvl > 0:
            html = html[:sL] + blk + html[eL:]
            levels_touched += 1
            total_fixed += fixed_here
            total_packed += packed_here
            after_shelf_total = sum(len(shelf_items[s["name"]]) for s in shelves)
            print(f"[SHELF-PACK] L{lid:2d} {lvl.get('title',''):<8s}: fixed_bad={fixed_here}, packed_new={packed_here}, shelf_items={before_shelf_total}->{after_shelf_total}")

    if levels_touched > 0 and not args.dry_run:
        with open(vl.INDEX_HTML, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"[OK] Saved {vl.INDEX_HTML} ({levels_touched} levels updated: fixed={total_fixed}, packed={total_packed})")
    else:
        print(f"[INFO] {'Dry-run' if args.dry_run else 'No changes'}: levels={levels_touched}, fixed={total_fixed}, packed={total_packed}")


def main():
    p = argparse.ArgumentParser(description="《万物归位》2.5D 白名单承重面精准落位工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_grid = sub.add_parser("grid", help="生成带百分比坐标网格的纯净底图")
    p_grid.add_argument("--levels", type=int, nargs="+", required=True)
    p_grid.add_argument("--roi", help="可选裁切区 x0,y0,x1,y1 (生成带 2%% 数字标尺的 3x 局部放大图)")
    p_grid.add_argument("--out", default="/tmp/sg")
    p_grid.set_defaults(func=cmd_grid)

    p_aud = sub.add_parser("audit", help="按真实底边脚印和白名单承重面审计关卡")
    p_aud.add_argument("--levels", type=int, nargs="*", default=[])
    p_aud.add_argument("--all-configured", action="store_true")
    p_aud.add_argument("--loose-shelf", action="store_true", help="回退宽松模式（关闭严格层板校验与地面高件爬墙/穿桌检测）")
    p_aud.add_argument("-v", "--verbose", action="store_true")
    p_aud.set_defaults(func=cmd_audit)

    p_fix = sub.add_parser("fix", help="精准落位悬空/探边物品（严格限定关卡作用域）")
    p_fix.add_argument("--levels", type=int, nargs="+", required=True)
    p_fix.add_argument("--rebalance-z", action="store_true")
    p_fix.set_defaults(func=cmd_fix)

    p_ren = sub.add_parser("render", help="渲染实景验收图（支持承重面与红线脚印叠加）")
    p_ren.add_argument("--levels", type=int, nargs="+", required=True)
    p_ren.add_argument("--overlay", action="store_true")
    p_ren.add_argument("--zooms", action="store_true")
    p_ren.add_argument("--roi", help="可选局部 2x 放大裁切区 x0,y0,x1,y1 (同时输出 *_roi.jpg)")
    p_ren.add_argument("--labels", action="store_true", help="仅在 --roi 局部 2x 放大图上叠加短尾号 (如 113)")
    p_ren.add_argument("--grid", action="store_true", help="多关渲染时额外输出无字纯视觉拼版总览图")
    p_ren.add_argument("--tag", help="可选输出文件名前缀标签 (如 before / after)")
    p_ren.add_argument("--out", default="/tmp/sg")
    p_ren.set_defaults(func=cmd_render)

    p_sa = sub.add_parser("shelf-audit", help="专项审计全部置物架：穿板、探边、净高、空置与饱满度")
    p_sa.add_argument("--levels", type=int, nargs="*", default=[])
    p_sa.add_argument("--all-configured", action="store_true")
    p_sa.add_argument("-v", "--verbose", action="store_true")
    p_sa.set_defaults(func=cmd_shelf_audit)

    p_ps = sub.add_parser("pack-shelves", help="优化置物架摆放：先清穿板探边，再沿 2.5D 中线自动丰满空置/稀疏层架")
    p_ps.add_argument("--levels", type=int, nargs="*", default=[])
    p_ps.add_argument("--all-configured", action="store_true")
    p_ps.add_argument("--fix-only", action="store_true", help="仅修复穿板与探边，不自动补货")
    p_ps.add_argument("--dry-run", action="store_true", help="仅模拟打印，不写回 index.html")
    p_ps.set_defaults(func=cmd_pack_shelves)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
