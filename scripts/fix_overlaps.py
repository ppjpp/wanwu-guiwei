#!/usr/bin/env python3
"""
《万物归位》临界微遮挡 (0.5%-9.0%) 自动化检查与星级守护修复工具 (Gate 8D 配套)

用法：
  python3 scripts/fix_overlaps.py --all --dry-run       # 只读扫描全部关卡（不修改 index.html）
  python3 scripts/fix_overlaps.py --levels 3 43 --dry-run # 只读扫描指定关卡
  python3 scripts/fix_overlaps.py --levels 55 56 57      # 清理指定新关卡并保星级写入 index.html
  python3 scripts/fix_overlaps.py --all                  # 全量清理并保星级写入 index.html
"""

import argparse
import math
import os
import re
import sys
import time
from PIL import Image

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPT_DIR)
HTML_PATH = os.path.join(ROOT, "index.html")

sys.path.insert(0, SCRIPT_DIR)
import surface_grounding as sg
import validate_levels as vl

SPHERICAL_RE = re.compile(
    r"(?:soccer|basketball|beachball|volleyball|tennis_ball|baseball|bowling|yarn_ball|globe|marble|balloon|apple|orange|peach|tomato|pumpkin|gacha|ball\b)",
    re.I,
)

LOW_TH = 0.005
HIGH_TH = 0.090


def parse_anchors(html):
    hang = {}
    mh = re.search(r"const HANG_ANCHORS\s*=\s*\{(.*?)\};", html, re.S)
    if mh:
        for m in re.finditer(r"(\w+):\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\]", mh.group(1)):
            hang[m.group(1)] = (float(m.group(2)), float(m.group(3)))
    edge = {}
    me = re.search(r"const EDGE_ANCHORS\s*=\s*\{(.*?)\};", html, re.S)
    if me:
        for m in re.finditer(r"(\w+):\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*'([^']+)'\s*\]", me.group(1)):
            edge[m.group(1)] = (float(m.group(2)), float(m.group(3)), m.group(4))
    return hang, edge


def load_html_assets(html, color_variants=None):
    m_assets = re.search(r"const ASSETS_SRC\s*=\s*\{(.*?)\};", html, re.S)
    assets = {}
    for m in re.finditer(r"(\w+):\s*'([^']+)'", m_assets.group(1)):
        assets[m.group(1)] = os.path.join(ROOT, m.group(2).split("?")[0])
    for vk, vcfg in (color_variants or {}).items():
        bk = vcfg.get("base") if isinstance(vcfg, dict) else None
        if bk and bk in assets and vk not in assets:
            assets[vk] = assets[bk]
    return assets


def parse_level_items(lvl_block):
    items = []
    for m in re.finditer(r"\{[^}]+\}", lvl_block):
        s = m.group(0)
        id_m = re.search(r"id:\s*'([^']+)'", s)
        img_m = re.search(r"img:\s*'([^']+)'", s)
        w_m = re.search(r"\bw:\s*([-\d.]+)", s)
        if not id_m or not img_m or not w_m:
            continue
        x_m = re.search(r"\bx:\s*([-\d.]+)", s)
        y_m = re.search(r"\by:\s*([-\d.]+)", s)
        hx_m = re.search(r"\bhookX:\s*([-\d.]+)", s)
        hy_m = re.search(r"\bhookY:\s*([-\d.]+)", s)
        ex_m = re.search(r"\bedgeX:\s*([-\d.]+)", s)
        ey_m = re.search(r"\bedgeY:\s*([-\d.]+)", s)
        ed_m = re.search(r"\bedgeDir:\s*'([^']+)'", s)
        rot_m = re.search(r"\brot:\s*([-\d.]+)", s)
        sy_m = re.search(r"\bsy:\s*([-\d.]+)", s)
        z_m = re.search(r"\bz:\s*([-\d.]+)", s)
        cat_m = re.search(r"\bcat:\s*'([^']+)'", s)
        ik = img_m.group(1)
        items.append({
            "raw": s,
            "start": m.start(),
            "end": m.end(),
            "id": id_m.group(1),
            "cat": cat_m.group(1) if cat_m else "",
            "img": ik,
            "x": float(x_m.group(1)) if x_m else 0.0,
            "y": float(y_m.group(1)) if y_m else 0.0,
            "w": float(w_m.group(1)),
            "rot": float(rot_m.group(1)) if rot_m else 0.0,
            "sy": 1.0 if SPHERICAL_RE.search(ik) else (float(sy_m.group(1)) if sy_m else 1.0),
            "raw_sy": float(sy_m.group(1)) if sy_m else 1.0,
            "z": float(z_m.group(1)) if z_m else 1.0,
            "orig_z": float(z_m.group(1)) if z_m else 1.0,
            "flipX": "flipX: true" in s,
            "bgAligned": "bgAligned: false" not in s,
            "anchored": bool(hx_m or ex_m),
            "hookX": float(hx_m.group(1)) if hx_m else None,
            "hookY": float(hy_m.group(1)) if hy_m else None,
            "edgeX": float(ex_m.group(1)) if ex_m else None,
            "edgeY": float(ey_m.group(1)) if ey_m else None,
            "edgeDir": ed_m.group(1) if ed_m else None,
        })
    return items


class MaskCache:
    def __init__(self, assets):
        self.assets = assets
        self.masks = {}
        self.dims = {}
        self.samples = {}

    def ensure(self, key):
        if key in self.masks:
            return
        im = Image.open(self.assets[key]).convert("RGBA")
        w, h = im.size
        self.dims[key] = (w, h)
        alpha = im.tobytes("raw", "A")
        self.masks[key] = alpha
        pts = []
        steps = 18
        for gx in range(steps):
            u_f = (gx + 0.5) / steps
            u = min(w - 1, int(u_f * w))
            for gy in range(steps):
                v_f = (gy + 0.5) / steps
                v = min(h - 1, int(v_f * h))
                if alpha[v * w + u] > 25:
                    pts.append((u_f - 0.5, v_f - 0.5))
        self.samples[key] = pts


def compute_metrics(it, dw, dh, mcache, hang_anchors, edge_anchors):
    w_i, h_i = mcache.dims[it["img"]]
    asp = h_i / max(1, w_i)
    pw = (it["w"] / 100.0) * dw
    ph = pw * asp
    if it["hookX"] is not None and it["hookY"] is not None:
        hx, hy = hang_anchors.get(it["img"], (0.5, 0.07))
        ax = (1.0 - hx) if it["flipX"] else hx
        cx = (it["hookX"] / 100.0) * dw + (0.5 - ax) * pw
        cy = (it["hookY"] / 100.0) * dh + (0.5 - hy) * ph * it["sy"]
    elif it["edgeX"] is not None and it["edgeY"] is not None:
        ex, ey, nat_dir = edge_anchors.get(it["img"], (0.54, 0.37, "/"))
        eff_flip = (it["edgeDir"] != nat_dir) if it["edgeDir"] else it["flipX"]
        ax = (1.0 - ex) if eff_flip else ex
        cx = (it["edgeX"] / 100.0) * dw + (0.5 - ax) * pw
        cy = (it["edgeY"] / 100.0) * dh + (0.5 - ey) * ph * it["sy"]
    else:
        cx = (it["x"] / 100.0) * dw
        cy = (it["y"] / 100.0) * dh
    rad = math.radians(it["rot"])
    return {
        "cx": cx,
        "cy": cy,
        "w": pw,
        "h": ph,
        "cos": math.cos(rad),
        "sin": math.sin(rad),
        "cos_n": math.cos(-rad),
        "sin_n": math.sin(-rad),
        "fx": -1.0 if it["flipX"] else 1.0,
        "sy": it["sy"],
        "size": max(pw, ph),
    }


def hit_sprite(it, m, px, py, mcache):
    dx = px - m["cx"]
    dy = py - m["cy"]
    ux = (dx * m["cos_n"] - dy * m["sin_n"]) * m["fx"]
    uy = (dx * m["sin_n"] + dy * m["cos_n"]) / m["sy"]
    w, h = m["w"], m["h"]
    if abs(ux) <= w * 0.5 and abs(uy) <= h * 0.5:
        wi, hi = mcache.dims[it["img"]]
        u = int(((ux + w * 0.5) / w) * wi)
        v = int(((uy + h * 0.5) / h) * hi)
        if 0 <= u < wi and 0 <= v < hi:
            return mcache.masks[it["img"]][v * wi + u] > 25
    return False


def item_overlap_ratio(idx, items, metrics, mcache):
    it = items[idx]
    m = metrics[idx]
    uppers = []
    for oidx, o in enumerate(items):
        if oidx == idx:
            continue
        if not (o["z"] > it["z"] or (o["z"] == it["z"] and oidx > idx)):
            continue
        om = metrics[oidx]
        if math.hypot(om["cx"] - m["cx"], om["cy"] - m["cy"]) < (m["size"] + om["size"]) * 0.80:
            uppers.append((o, om))
    if not uppers:
        return 0.0, []
    pts = mcache.samples[it["img"]]
    if not pts:
        return 0.0, []
    ov = 0
    touching = set()
    for u_off, v_off in pts:
        lx0 = u_off * m["w"] * m["fx"]
        ly0 = v_off * m["h"] * m["sy"]
        sx = m["cx"] + lx0 * m["cos"] - ly0 * m["sin"]
        sy = m["cy"] + lx0 * m["sin"] + ly0 * m["cos"]
        for uo, um in uppers:
            if hit_sprite(uo, um, sx, sy, mcache):
                ov += 1
                touching.add(uo["id"])
                break
    return ov / len(pts), [u for u in uppers if u[0]["id"] in touching]


def neighbors_indices(idx, items, metrics):
    m = metrics[idx]
    res = []
    for oidx, _o in enumerate(items):
        if oidx == idx:
            continue
        om = metrics[oidx]
        if math.hypot(om["cx"] - m["cx"], om["cy"] - m["cy"]) < (m["size"] + om["size"]) * 0.90:
            res.append(oidx)
    return res


def update_item_raw(raw, new_x, new_y, new_z):
    s = re.sub(r"(\bx:\s*)[-\d.]+", rf"\g<1>{new_x:.2f}", raw, count=1)
    s = re.sub(r"(\by:\s*)[-\d.]+", rf"\g<1>{new_y:.2f}", s, count=1)
    if new_z is not None:
        iz = int(round(new_z))
        s = re.sub(r"(\bz:\s*)[-\d.]+", rf"\g<1>{iz}", s, count=1)
    return s


_SIM_CTX = {}


def sim_lvl_diff(lv_dict, items, bg_size, sprite_sizes, runs=15):
    lv_copy = dict(lv_dict)
    lv_copy["items"] = [
        {
            "id": it["id"],
            "cat": it["cat"],
            "img": it["img"],
            "x": it["x"],
            "y": it["y"],
            "w": it["w"],
            "rot": it["rot"],
            "sy": it["raw_sy"],
            "z": it["z"],
            "flipX": it["flipX"],
            "bgAligned": it["bgAligned"],
            "hookX": it["hookX"],
            "hookY": it["hookY"],
            "edgeX": it["edgeX"],
            "edgeY": it["edgeY"],
            "edgeDir": it["edgeDir"],
        }
        for it in items
    ]
    mc = _SIM_CTX["mcache"]
    res = vl.simulate_level_difficulty(
        lv_copy,
        bg_size,
        sprite_sizes,
        sp_mask_cache=(mc.masks, mc.dims, mc.samples, mc.ensure),
        hang_anchors=_SIM_CTX["hang"],
        edge_anchors=_SIM_CTX["edge"],
        runs_2b=runs,
        runs_3b=runs,
    )
    return res["norm_avg_pk"], res["stars"]


def main():
    ap = argparse.ArgumentParser(description="《万物归位》临界微遮挡 (0.5%-9.0%) 自动化检查与修复")
    ap.add_argument("--levels", nargs="+", type=int, help="仅扫描或修复指定关卡 ID")
    ap.add_argument("--all", action="store_true", help="扫描或修复全部关卡")
    ap.add_argument("--dry-run", action="store_true", help="只读审计：发现残余灰区返回非零退出码，不写回 index.html")
    ap.add_argument("--fast", action="store_true", help="仅清灰区不做慢速星级重排（适合后续紧跟 tune_difficulty.py）")
    args = ap.parse_args()

    if not args.all and not args.levels:
        ap.error("请显式指定 --levels <id...> 或 --all")

    target_set = set(args.levels) if args.levels else None

    html = open(HTML_PATH, encoding="utf-8").read()
    _ok, _jdata, _jerr = vl.run_jsc_syntax_and_extract(vl.find_jsc(), vl.extract_script_from_html(html))
    assert _ok, _jerr
    levels_meta = _jdata["LEVELS"]
    assets = load_html_assets(html, _jdata.get("COLOR_VARIANTS"))
    hang_anchors, edge_anchors = parse_anchors(html)
    mcache = MaskCache(assets)
    _SIM_CTX.update({"mcache": mcache, "hang": hang_anchors, "edge": edge_anchors})
    surfaces = sg.load_surfaces()

    lvl_matches = [
        m for m in re.finditer(r"\b(\d+):\s*\{(.*?)bg:\s*'([^']+)'.*?items:\s*\[(.*?)\]\s*\}", html, re.S)
        if target_set is None or int(m.group(1)) in target_set
    ]
    if not lvl_matches:
        print("[FAIL] 未匹配到指定关卡")
        sys.exit(1)

    needed_sp = set()
    for m in lvl_matches:
        for im_m in re.finditer(r"img:\s*'([^']+)'", m.group(4)):
            needed_sp.add(im_m.group(1))
    for k in needed_sp:
        mcache.ensure(k)
    sprite_sizes = {k: mcache.dims[k] for k in needed_sp}
    fp_map = None if args.dry_run else sg.ensure_footprints(assets, needed_sp)

    changes_by_level = {}
    summary = []
    dry_hits = []

    for m in lvl_matches:
        lid = int(m.group(1))
        bg_key = m.group(3)
        bg_size = Image.open(assets[bg_key]).size
        bg_w, bg_h = bg_size
        dh = 1000.0
        dw = dh * (bg_w / bg_h)
        cfg = surfaces.get(str(lid))
        lvl_block = m.group(4)
        items = parse_level_items(lvl_block)
        metrics = [compute_metrics(it, dw, dh, mcache, hang_anchors, edge_anchors) for it in items]

        if args.dry_run:
            lv_hits = []
            for idx, it in enumerate(items):
                r, uppers = item_overlap_ratio(idx, items, metrics, mcache)
                if LOW_TH < r < HIGH_TH and not (it["anchored"] and all(u[0]["anchored"] for u in uppers)):
                    lv_hits.append((it["id"], round(r * 100, 1)))
            if lv_hits:
                dry_hits.append((lid, lv_hits))
            continue

        for it in items:
            if cfg:
                ok, surf_name, _ = sg.check_item_pos(it, cfg, fp_map, bg_w, bg_h)
                it["orig_surf"] = surf_name if ok else None
            else:
                it["orig_surf"] = None

        lv_dict = levels_meta[str(lid)]
        orig_peak, orig_stars = sim_lvl_diff(lv_dict, items, bg_size, sprite_sizes)

        def pos_legal(j, nx, ny):
            it = items[j]
            if nx < 3.0 or nx > 97.0 or ny < 6.0 or ny > 95.0:
                return False
            wi, hi = mcache.dims[it["img"]]
            half_w = it["w"] * 0.5
            half_h = (it["w"] * (hi / max(1, wi)) * it["sy"] * (bg_w / max(1.0, bg_h))) * 0.5
            if nx - half_w < 0.0 or nx + half_w > 100.0 or ny - half_h < 0.0 or ny + half_h > 100.0:
                return False
            if cfg and it["orig_surf"] is not None:
                cand = dict(it)
                cand["x"] = nx
                cand["y"] = ny
                ok, sname, _ = sg.check_item_pos(cand, cfg, fp_map, bg_w, bg_h)
                if not ok or sname != it["orig_surf"]:
                    return False
            return True

        def core_blocks_for(k_idx):
            mk = metrics[k_idx]
            zk = items[k_idx]["z"]
            total = 0
            for oidx, om in enumerate(metrics):
                if oidx == k_idx:
                    continue
                if math.hypot(om["cx"] - mk["cx"], om["cy"] - mk["cy"]) >= (mk["size"] + om["size"]) * 0.65:
                    continue
                zo = items[oidx]["z"]
                lo_m, hi_m = (mk, om) if (zo > zk or (zo == zk and oidx > k_idx)) else (om, mk)
                hw = hi_m["w"] * 0.39
                hh = hi_m["h"] * 0.39 * hi_m["sy"]
                hits = 0
                for gx in range(5):
                    lx = ((gx + 0.5) / 5.0 - 0.5) * lo_m["w"] * 0.78
                    for gy in range(5):
                        ly = ((gy + 0.5) / 5.0 - 0.5) * lo_m["h"] * 0.78
                        sx = lo_m["cx"] + lx * lo_m["cos"] - ly * lo_m["sin"]
                        sy_p = lo_m["cy"] + (lx * lo_m["sin"] + ly * lo_m["cos"]) * lo_m["sy"]
                        dx_h = sx - hi_m["cx"]
                        dy_h = sy_p - hi_m["cy"]
                        ux_h = dx_h * hi_m["cos_n"] - dy_h * hi_m["sin_n"]
                        uy_h = dx_h * hi_m["sin_n"] + dy_h * hi_m["cos_n"]
                        if abs(ux_h) <= hw and abs(uy_h) <= hh:
                            hits += 1
                            if hits >= 2:
                                break
                    if hits >= 2:
                        break
                if hits >= 2:
                    total += 1
            return total

        def local_ambig_count(watch_indices):
            cnt = 0
            for wi_idx in watch_indices:
                r, _ = item_overlap_ratio(wi_idx, items, metrics, mcache)
                if LOW_TH < r < HIGH_TH:
                    cnt += 1
            return cnt

        def solve_level(force_mode=None, check_diff=False):
            star_cap = {2: 2.15, 3: 3.25, 4: 4.02}.get(orig_stars, 4.05)
            star_min = {2: 0.0, 3: 2.25, 4: 3.35}.get(orig_stars, 0.0)
            stuck = set()
            for _pass in range(5):
                ambig = []
                for idx in range(len(items)):
                    if idx in stuck:
                        continue
                    r, _ = item_overlap_ratio(idx, items, metrics, mcache)
                    if LOW_TH < r < HIGH_TH:
                        ambig.append((idx, r))
                if not ambig:
                    break
                any_moved = False
                for idx, _r0 in ambig:
                    r_cur, uppers = item_overlap_ratio(idx, items, metrics, mcache)
                    if not (LOW_TH < r_cur < HIGH_TH):
                        continue
                    it = items[idx]
                    watch = [idx] + neighbors_indices(idx, items, metrics)

                    candidates_j = []
                    if not it["anchored"]:
                        candidates_j.append(("self", idx))
                    for uo, _um in uppers:
                        if not uo["anchored"]:
                            uidx = next(k for k, x in enumerate(items) if x["id"] == uo["id"])
                            candidates_j.append(("upper", uidx))
                    if not candidates_j:
                        stuck.add(idx)
                        continue

                    if force_mode == "separate":
                        prefer_occlude = False
                    elif force_mode == "occlude":
                        prefer_occlude = True
                    else:
                        prefer_occlude = (r_cur >= 0.055)

                    cands = []
                    step_dists = [0.6, 1.0, 1.5, 2.0, 2.6, 3.3, 4.2, 5.4, 6.8]
                    for role, j in candidates_j:
                        ox, oy = items[j]["x"], items[j]["y"]
                        base_core = core_blocks_for(j)
                        dirs = []
                        if role == "self" and uppers:
                            um_x = sum(u[0]["x"] for u in uppers) / len(uppers)
                            um_y = sum(u[0]["y"] for u in uppers) / len(uppers)
                            vx, vy = ox - um_x, oy - um_y
                            norm = math.hypot(vx, vy) or 1.0
                            dirs.extend([(vx / norm, vy / norm), (-vx / norm, -vy / norm)])
                        elif uppers:
                            vx, vy = it["x"] - ox, it["y"] - oy
                            norm = math.hypot(vx, vy) or 1.0
                            dirs.extend([(vx / norm, vy / norm), (-vx / norm, -vy / norm)])
                        for ang_deg in range(0, 360, 45):
                            ar = math.radians(ang_deg)
                            dirs.append((math.cos(ar), math.sin(ar)))

                        watch_j = sorted(set(watch + [j] + neighbors_indices(j, items, metrics)))
                        base_j_amb = local_ambig_count(watch_j)

                        role_cands = 0
                        for dist in step_dists:
                            for dx_u, dy_u in dirs:
                                nx = round(ox + dx_u * dist, 2)
                                ny = round(oy + dy_u * dist, 2)
                                if not pos_legal(j, nx, ny):
                                    continue
                                items[j]["x"], items[j]["y"] = nx, ny
                                metrics[j] = compute_metrics(items[j], dw, dh, mcache, hang_anchors, edge_anchors)
                                new_r, _ = item_overlap_ratio(idx, items, metrics, mcache)
                                if not (LOW_TH < new_r < HIGH_TH):
                                    new_j_amb = local_ambig_count(watch_j)
                                    if new_j_amb < base_j_amb:
                                        hit_goal = (new_r >= HIGH_TH) if prefer_occlude else (new_r <= LOW_TH)
                                        new_core = core_blocks_for(j)
                                        core_inc = max(0, new_core - base_core)
                                        geom_score = (new_j_amb, core_inc, 0 if hit_goal else 1, dist + (0.4 if role == "upper" else 0.0))
                                        cands.append((geom_score, j, nx, ny))
                                        role_cands += 1
                                        if not check_diff and new_j_amb == 0 and core_inc == 0 and hit_goal:
                                            items[j]["x"], items[j]["y"] = ox, oy
                                            metrics[j] = compute_metrics(items[j], dw, dh, mcache, hang_anchors, edge_anchors)
                                            break
                                items[j]["x"], items[j]["y"] = ox, oy
                                metrics[j] = compute_metrics(items[j], dw, dh, mcache, hang_anchors, edge_anchors)
                            if (not check_diff and any(c[0][0] == 0 and c[0][1] == 0 and c[0][2] == 0 for c in cands)) or role_cands >= (8 if check_diff else 2):
                                break
                        if not check_diff and any(c[0][0] == 0 and c[0][1] == 0 and c[0][2] == 0 for c in cands):
                            break

                    if cands:
                        cands.sort(key=lambda c: c[0])
                        if not check_diff:
                            _, j, nx, ny = cands[0]
                            items[j]["x"], items[j]["y"] = nx, ny
                            metrics[j] = compute_metrics(items[j], dw, dh, mcache, hang_anchors, edge_anchors)
                            any_moved = True
                        else:
                            seen_c = set()
                            best_pick = None
                            for geom_score, j, nx, ny in cands:
                                if (j, nx, ny) in seen_c:
                                    continue
                                seen_c.add((j, nx, ny))
                                ox, oy = items[j]["x"], items[j]["y"]
                                items[j]["x"], items[j]["y"] = nx, ny
                                cand_peak, cand_stars = sim_lvl_diff(lv_dict, items, bg_size, sprite_sizes, runs=4)
                                items[j]["x"], items[j]["y"] = ox, oy
                                exact_band = (cand_stars == orig_stars and star_min <= cand_peak <= star_cap)
                                no_spike = (cand_stars <= orig_stars and cand_peak <= 4.02)
                                diff_pen = (
                                    0 if exact_band else (1 if no_spike else 10 + abs(cand_stars - orig_stars) * 5),
                                    abs(cand_peak - orig_peak) if cand_stars != orig_stars else max(0.0, cand_peak - star_cap),
                                )
                                total_key = (diff_pen, geom_score)
                                if best_pick is None or total_key < best_pick[0]:
                                    best_pick = (total_key, j, nx, ny)
                                if exact_band and geom_score[0] == 0:
                                    break
                                if len(seen_c) >= 12:
                                    break
                            if best_pick is not None:
                                _, j, nx, ny = best_pick
                                items[j]["x"], items[j]["y"] = nx, ny
                                metrics[j] = compute_metrics(items[j], dw, dh, mcache, hang_anchors, edge_anchors)
                                any_moved = True
                    else:
                        stuck.add(idx)
                if not any_moved:
                    break

        t_lv = time.time()
        solve_level(check_diff=False)

        new_peak, new_stars = sim_lvl_diff(lv_dict, items, bg_size, sprite_sizes)
        if (not args.fast) and (new_stars != orig_stars) and lid >= 3:
            snap = [(it["x"], it["y"]) for it in items]
            items_orig = parse_level_items(lvl_block)
            bias_order = [None, "occlude", "separate"] if (new_stars > orig_stars or new_peak > 4.05) else ["occlude", None, "separate"]
            best_lv = (abs(new_stars - orig_stars), 1 if new_peak > 4.05 else 0, abs(new_peak - orig_peak), snap, new_peak, new_stars)
            for bmode in bias_order:
                for k in range(len(items)):
                    items[k]["x"], items[k]["y"] = items_orig[k]["x"], items_orig[k]["y"]
                    metrics[k] = compute_metrics(items[k], dw, dh, mcache, hang_anchors, edge_anchors)
                solve_level(force_mode=bmode, check_diff=True)
                np2, ns2 = sim_lvl_diff(lv_dict, items, bg_size, sprite_sizes)
                cand_lv = (abs(ns2 - orig_stars), 1 if np2 > 4.05 else 0, abs(np2 - orig_peak), [(it["x"], it["y"]) for it in items], np2, ns2)
                if cand_lv[:3] < best_lv[:3]:
                    best_lv = cand_lv
                if ns2 == orig_stars and np2 <= 4.05:
                    break
            for k in range(len(items)):
                items[k]["x"], items[k]["y"] = best_lv[3][k]
                metrics[k] = compute_metrics(items[k], dw, dh, mcache, hang_anchors, edge_anchors)
            new_peak, new_stars = best_lv[4], best_lv[5]

        rem_ambig = []
        for idx in range(len(items)):
            r, uppers = item_overlap_ratio(idx, items, metrics, mcache)
            if LOW_TH < r < HIGH_TH:
                if items[idx]["anchored"] and all(u[0]["anchored"] for u in uppers):
                    continue
                fixed = False
                if not items[idx]["anchored"] and uppers:
                    same_surf_uppers = [u for u in uppers if u[0]["orig_surf"] == items[idx]["orig_surf"]]
                    if same_surf_uppers and len(same_surf_uppers) == len(uppers):
                        max_uz = max(u[0]["z"] for u in uppers)
                        oz = items[idx]["z"]
                        items[idx]["z"] = max_uz + 1
                        r_test, _ = item_overlap_ratio(idx, items, metrics, mcache)
                        upper_bad = any(
                            LOW_TH < item_overlap_ratio(next(k for k, x in enumerate(items) if x["id"] == u[0]["id"]), items, metrics, mcache)[0] < HIGH_TH
                            for u in uppers
                        )
                        p_test, s_test = sim_lvl_diff(lv_dict, items, bg_size, sprite_sizes)
                        if not (LOW_TH < r_test < HIGH_TH) and not upper_bad and s_test == orig_stars and p_test <= 4.05:
                            fixed = True
                        else:
                            items[idx]["z"] = oz
                if not fixed:
                    rem_ambig.append((items[idx]["id"], round(r * 100, 1)))

        moved_cnt = sum(
            1 for k, orig in enumerate(parse_level_items(lvl_block))
            if abs(items[k]["x"] - orig["x"]) > 1e-4 or abs(items[k]["y"] - orig["y"]) > 1e-4 or items[k]["z"] != orig["z"]
        )
        print(f"L{lid:02d}: moved={moved_cnt}, {orig_stars}*({orig_peak:.2f}) -> {new_stars}*({new_peak:.2f}), rem={len(rem_ambig)} [{time.time()-t_lv:.2f}s]", flush=True)
        summary.append((lid, moved_cnt, rem_ambig, orig_stars, new_stars, orig_peak, new_peak))
        if moved_cnt > 0:
            changes_by_level[lid] = (m.start(4), m.end(4), lvl_block, items)

    if args.dry_run:
        tot_bad = sum(len(x[1]) for x in dry_hits)
        if dry_hits:
            for lid, items_bad in dry_hits:
                print(f"[FAIL] L{lid:02d} 存在 {len(items_bad)} 处 0.5%-9.0% 灰区: {items_bad[:8]}")
            print(f"[FAIL] 共 {len(dry_hits)} 关、{tot_bad} 处临界微遮挡灰区（可运行不带 --dry-run 修复）")
            sys.exit(1)
        print(f"[PASS] Gate 8D 只读审计通过：所检 {len(lvl_matches)} 关均为 0 处临界微遮挡灰区 (0.5%-9.0%)")
        return

    tot_rem = sum(len(r[2]) for r in summary)
    tot_moved = sum(r[1] for r in summary)
    if tot_moved > 0:
        new_html = html
        for lid in sorted(changes_by_level.keys(), key=lambda x: changes_by_level[x][0], reverse=True):
            st, en, orig_block, items = changes_by_level[lid]
            parts = []
            pos = 0
            for it in items:
                parts.append(orig_block[pos:it["start"]])
                nz = it["z"] if it["z"] != it["orig_z"] else None
                parts.append(update_item_raw(it["raw"], it["x"], it["y"], nz))
                pos = it["end"]
            parts.append(orig_block[pos:])
            new_html = new_html[:st] + "".join(parts) + new_html[en:]
        with open(HTML_PATH, "w", encoding="utf-8") as f:
            f.write(new_html)

    star_shifts = [(r[0], f"{r[3]}*->{r[4]}*", f"{r[5]:.2f}->{r[6]:.2f}") for r in summary if r[3] != r[4] or r[6] > 4.05]
    print(f"Done! Total items moved={tot_moved}, remaining ambiguous (0.5%-9.0%)={tot_rem}")
    print("Star shifts or >4.05 peak:", star_shifts)
    for lid, mv, rem, os_, ns_, op_, np_ in summary:
        if rem:
            print(f"  REMAINING L{lid:02d}: {rem}")
    if tot_rem > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
