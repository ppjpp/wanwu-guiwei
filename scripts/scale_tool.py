#!/usr/bin/env python3
"""
《万物归位》物理比例（real_cm -> w%）唯一计算器、1:1 排排站尺子图与巡检工具 (v2.1)。

用法：
  python3 scripts/scale_tool.py calc --cm 22 --png assets/sprites/ws_dough.png [--sy 1.0]
  python3 scripts/scale_tool.py neighbors --cm 20 [--tol 2.0]
  python3 scripts/scale_tool.py neighbors --sprite camp_kettle [--tol 2.0]
  python3 scripts/scale_tool.py calc-spec scripts/theme14_spec.json
  python3 scripts/scale_tool.py audit --levels 79 80 81 82 83 84   # 或 --all-new (L67+)
  python3 scripts/scale_tool.py lineup --levels 83 --out scripts/.cache [--sort diag|eq]
  python3 scripts/scale_tool.py theme-audit --theme 14 --out scripts/.cache [--per-level]
  python3 scripts/scale_tool.py registry-audit [--top 20]
"""

import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRIPT_DIR.parent
REGISTRY_PATH = SCRIPT_DIR / "sprite_scale_registry.json"
INDEX_HTML = ROOT_DIR / "index.html"

DEFAULT_META = {
    "ref_bg_w": 1376.0,
    "a": 10.0,
    "gamma": 0.70,
    "min_cm": 10.0,
    "max_cm": 42.0,
    "min_short_side_px": 25.0,
    "inversion_cm_ratio": 1.35,
    "curve_tol_new": 0.22,
    "curve_tol_legacy_t12_t13": 0.28,
    "color_suffixes": [
        "red", "blue", "green", "yellow", "orange", "teal", "pink", "purple",
        "amber", "berry", "copper", "walnut", "gold", "warm", "brown", "navy",
        "olive", "tan", "white", "black", "sage", "silver", "cream", "mint",
        "coral", "grey", "gray", "cyan", "rose", "indigo", "choco", "sunflower", "pine",
    ],
}

# Left-pinned global reference anchors rendered at exact 1:1 physical curve scale (1376px canvas)
GLOBAL_REF_ANCHORS = [
    ("camping_mug", "马克杯(标尺)", 13.0),
    ("kit_teapot", "茶壶(标尺)", 20.0),
    ("cardboard_box", "纸箱(标尺)", 32.0),
]

TIER_COLORS = {
    "XL+": (0x43, 0x38, 0xCA),
    "XL": (0x1D, 0x4E, 0xD8),
    "L":  (0x04, 0x78, 0x57),
    "M":  (0xB4, 0x53, 0x09),
    "SM": (0x7C, 0x3A, 0xED),
    "S":  (0x6B, 0x72, 0x80),
    "?":  (0xDC, 0x26, 0x26),
}

RULER_LINES = [
    (25,  (0xDC, 0x26, 0x26)),  # Min clickable redline
    (50,  (0xB4, 0x9C, 0x7A)),
    (80,  (0x9A, 0x7E, 0x5C)),
    (100, (0x7E, 0x62, 0x42)),
    (125, (0x25, 0x63, 0xEB)),  # XL reference
]


def load_scale_registry(path=None):
    p = Path(path) if path else REGISTRY_PATH
    if not p.exists():
        return {"_meta": dict(DEFAULT_META), "sprites": {}}
    data = json.loads(p.read_text(encoding="utf-8"))
    meta = dict(DEFAULT_META)
    meta.update(data.get("_meta", {}))
    data["_meta"] = meta
    data.setdefault("sprites", {})
    return data


def resolve_sprite_meta(sprite_key, registry, known_keys=None):
    """Exact lookup first, then strip known color suffix to inherit base sprite scale & flags."""
    sprites = registry.get("sprites", {})
    found_key = None
    if sprite_key in sprites:
        found_key = sprite_key
    else:
        suffixes = set(registry.get("_meta", {}).get("color_suffixes", DEFAULT_META["color_suffixes"]))
        parts = sprite_key.split("_")
        if len(parts) >= 2 and parts[-1] in suffixes:
            base = "_".join(parts[:-1])
            if base in sprites and (not known_keys or base in known_keys):
                found_key = base
            elif base in sprites:
                found_key = base
    if found_key is None:
        return {
            "real_cm": None,
            "base": None,
            "recalibrated": False,
            "retire_for_new_themes": False,
            "retire_reason": "",
            "form": "",
        }
    entry = sprites[found_key]
    if isinstance(entry, dict):
        return {
            "real_cm": float(entry["real_cm"]) if entry.get("real_cm") is not None else None,
            "base": found_key,
            "recalibrated": bool(entry.get("recalibrated", False)),
            "retire_for_new_themes": bool(entry.get("retire_for_new_themes", False)),
            "retire_reason": str(entry.get("retire_reason", "")),
            "form": str(entry.get("form", "")),
        }
    return {
        "real_cm": float(entry),
        "base": found_key,
        "recalibrated": False,
        "retire_for_new_themes": False,
        "retire_reason": "",
        "form": "",
    }


def resolve_real_cm(sprite_key, registry, known_keys=None):
    """Exact lookup first, then strip known color suffix to inherit base sprite real_cm."""
    meta = resolve_sprite_meta(sprite_key, registry, known_keys)
    return meta["real_cm"], meta["base"]


def check_retired_in_level(lv, registry):
    """Return list of retired-sprite violations if used in a level."""
    lid = int(lv["id"])
    seen = set()
    hits = []
    for it in lv.get("items", []):
        ik = it.get("img", "")
        if not ik or ik in seen:
            continue
        seen.add(ik)
        meta = resolve_sprite_meta(ik, registry)
        if meta["retire_for_new_themes"]:
            reason = f"({meta['retire_reason']})" if meta["retire_reason"] else ""
            hits.append(f"L{lid}:{ik}{reason}")
    return hits


def expected_diag_px(real_cm, meta=None):
    """Target visible diagonal on 1376px canvas; >max_cm items cap at max_cm (XL+ cap tier)."""
    m = meta or DEFAULT_META
    eff_cm = min(float(real_cm), float(m["max_cm"]))
    return float(m["a"]) * (eff_cm ** float(m["gamma"]))


def classify_tier(real_cm, meta=None):
    """Map real_cm into the physical anchor system (XL+ cap / XL / L / M / SM / S)."""
    if real_cm is None:
        return "?"
    cm = float(real_cm)
    cap_cm = float((meta or DEFAULT_META).get("max_cm", 42.0))
    if cm > cap_cm:
        return "XL+"
    anchors = (meta or {}).get("tier_anchors") or {}
    for tname in ("XL", "L", "M", "SM", "S"):
        cfg = anchors.get(tname)
        if cfg and float(cfg["min_cm"]) <= cm <= float(cfg["max_cm"]):
            return tname
    if cm >= 34:
        return "XL"
    if cm >= 27:
        return "L"
    if cm >= 21:
        return "M"
    if cm >= 15:
        return "SM"
    return "S"


def check_commonsense_pairs(rows, registry, scope_label):
    """Check explicit common-sense inequality pairs [bigger, smaller, min_diag_ratio, reason].
    Enforces both vis_diag ratio and (when both sprites are compact, dens >= 0.55) eq_diam visual-mass ratio.
    """
    pairs = registry.get("_meta", {}).get("commonsense_pairs", [])
    if not pairs:
        return []
    by_base = {}
    for r in rows:
        bk = r.get("base") or r["img"]
        by_base.setdefault(bk, []).append(r)
        if r["img"] != bk:
            by_base.setdefault(r["img"], []).append(r)
    hits = []
    seen_hit = set()
    for big_k, small_k, min_ratio, reason in pairs:
        if big_k not in by_base or small_k not in by_base:
            continue
        rb = min(by_base[big_k], key=lambda x: x["vis_diag"])
        rs = max(by_base[small_k], key=lambda x: x["vis_diag"])
        actual_ratio = rb["vis_diag"] / max(1.0, rs["vis_diag"])
        min_r = float(min_ratio)
        eq_fail = False
        eq_ratio = rb.get("eq_diam", rb["vis_diag"]) / max(1.0, rs.get("eq_diam", rs["vis_diag"]))
        min_eq_r = max(1.12, min_r - 0.10)
        if rb.get("dens", 0.0) >= 0.55 and rs.get("dens", 0.0) >= 0.55 and eq_ratio < min_eq_r:
            eq_fail = True
        if actual_ratio < min_r or eq_fail:
            key = (scope_label, big_k, small_k)
            if key in seen_hit:
                continue
            seen_hit.add(key)
            rb["flag"] = rb["flag"] or ("MASS!" if (eq_fail and actual_ratio >= min_r) else "RULE!")
            rs["flag"] = rs["flag"] or ("MASS!" if (eq_fail and actual_ratio >= min_r) else "RULE!")
            detail = (
                f"diag={actual_ratio:.2f}x<{min_r:.2f}x"
                if actual_ratio < min_r
                else f"实体等效径eq={eq_ratio:.2f}x<{min_eq_r:.2f}x(diag={actual_ratio:.2f}x)"
            )
            hits.append(
                f"{scope_label}:{rb['label']}({big_k},diag={rb['vis_diag']:.0f}/eq={rb.get('eq_diam',0):.0f}px)/"
                f"{rs['label']}({small_k},diag={rs['vis_diag']:.0f}/eq={rs.get('eq_diam',0):.0f}px) "
                f"{detail} [{reason}]"
            )
    return hits


def _opaque_bbox(im):
    """Compute tight visible bbox with alpha > 16."""
    rgba = im.convert("RGBA")
    a = rgba.split()[3]
    mask = a.point(lambda v: 255 if v > 16 else 0)
    return mask.getbbox() or (0, 0, rgba.width, rgba.height)


_PNG_STAT_CACHE = {}


def _get_png_alpha_stats(png_path):
    """Cached (iw, ih, bbox, opaque_px_count) using alpha > 16."""
    key = str(png_path)
    if key in _PNG_STAT_CACHE:
        return _PNG_STAT_CACHE[key]
    with Image.open(png_path) as im:
        rgba = im.convert("RGBA")
        iw, ih = rgba.size
        a = rgba.split()[3]
        mask = a.point(lambda v: 255 if v > 16 else 0)
        bb = mask.getbbox() or (0, 0, iw, ih)
        # Fast C-level byte count of alpha > 16
        hist = a.histogram()
        opaque_px = sum(hist[17:])
    res = (iw, ih, bb, opaque_px)
    _PNG_STAT_CACHE[key] = res
    return res


def measure_sprite_metrics(png_path, w_pct, sy=1.0, bg_w=1376.0):
    """Measure full rendered pixel metrics including opaque visual mass (eq_diam & dens)."""
    iw, ih, bb, opaque_px = _get_png_alpha_stats(png_path)
    fill_w = (bb[2] - bb[0]) / max(1.0, float(iw))
    fill_h = (bb[3] - bb[1]) / max(1.0, float(ih))
    pw = (float(w_pct) / 100.0) * float(bg_w)
    ph = pw * (ih / max(1.0, float(iw))) * float(sy)
    vis_w = pw * fill_w
    vis_h = ph * fill_h
    vis_diag = math.hypot(vis_w, vis_h)
    opaque_area = (opaque_px / max(1.0, float(iw * ih))) * (pw * ph)
    eq_diam = 2.0 * math.sqrt(max(0.0, opaque_area) / math.pi)
    dens = opaque_area / max(1.0, vis_w * vis_h)
    vis_perc = 0.65 * vis_diag + 0.35 * eq_diam
    return {
        "vis_w": vis_w,
        "vis_h": vis_h,
        "vis_diag": vis_diag,
        "fill_w": fill_w,
        "fill_h": fill_h,
        "opaque_area": opaque_area,
        "eq_diam": eq_diam,
        "dens": dens,
        "vis_perc": vis_perc,
    }


def measure_sprite_vis_box(png_path, w_pct, sy=1.0, bg_w=1376.0):
    m = measure_sprite_metrics(png_path, w_pct, sy, bg_w)
    return m["vis_w"], m["vis_h"], m["vis_diag"], m["fill_w"], m["fill_h"]


def recommend_w_pct(png_path, real_cm, sy=1.0, bg_w=1376.0, meta=None):
    """Compute exact w% so rendered visible diagonal hits expected_diag_px(real_cm),
    with both Slender-item guard and Chubby/Compact solid-mass guard (v2.1)."""
    m = meta or DEFAULT_META
    target_diag = expected_diag_px(real_cm, m)
    iw, ih, bb, opaque_px = _get_png_alpha_stats(png_path)
    fill_w = (bb[2] - bb[0]) / max(1.0, float(iw))
    fill_h = (bb[3] - bb[1]) / max(1.0, float(ih))
    unit_w = float(bg_w) / 100.0
    unit_h = unit_w * (ih / max(1.0, float(iw))) * float(sy)
    diag_per_w = math.hypot(unit_w * fill_w, unit_h * fill_h)
    raw_w = target_diag / max(1e-6, diag_per_w)
    # 1. Slender-item guard: prevent tall/wide items (aspect > 1.65) from overshooting compact peers in max visual side
    long_per_w = max(unit_w * fill_w, unit_h * fill_h)
    short_per_w = min(unit_w * fill_w, unit_h * fill_h)
    aspect = long_per_w / max(1e-6, short_per_w)
    min_click_w = float(m["min_short_side_px"]) / max(1e-6, short_per_w)
    if aspect > 1.65:
        cap_w = (target_diag * 0.80) / max(1e-6, long_per_w)
        raw_w = min(raw_w, max(cap_w, min_click_w))
    # 2. Chubby/Compact solid-mass guard (v2.1): prevent dense solid cylinders/jars/boxes (dens>=0.72, aspect<=1.35)
    #    from visually ballooning in opaque eq_diam (> 0.64 * target_diag * 1.15 = 0.736 * target_diag)
    opaque_area_per_w2 = (opaque_px / max(1.0, float(iw * ih))) * (unit_w * unit_h)
    vis_box_area_per_w2 = max(1e-6, (unit_w * fill_w) * (unit_h * fill_h))
    dens = opaque_area_per_w2 / vis_box_area_per_w2
    if dens >= 0.72 and aspect <= 1.35 and float(real_cm) <= float(m["max_cm"]):
        eq_per_w = 2.0 * math.sqrt(max(0.0, opaque_area_per_w2) / math.pi)
        chubby_cap_w = (target_diag * 0.736) / max(1e-6, eq_per_w)
        raw_w = min(raw_w, max(chubby_cap_w, min_click_w))
    clamped_w = round(max(2.6, min(8.8, raw_w)), 1)
    vis_w = clamped_w * unit_w * fill_w
    vis_h = clamped_w * unit_h * fill_h
    vis_diag = math.hypot(vis_w, vis_h)

    warns = []
    if float(real_cm) < float(m["min_cm"]):
        warns.append(f"real_cm={real_cm} < {m['min_cm']:.0f}cm (过小，建议改画成碟/成盒/成板成组造型 >=10cm)")
    if float(real_cm) > float(m["max_cm"]):
        warns.append(f"real_cm={real_cm:g}cm > {m['max_cm']:.0f}cm (XL+大件封顶档：按游戏最大封顶档 ~{target_diag:.0f}px 排版，不强求线性厘米比例)")
    if min(vis_w, vis_h) < float(m["min_short_side_px"]):
        warns.append(f"短边 {min(vis_w, vis_h):.1f}px < {m['min_short_side_px']:.0f}px (太细/太小，需补偿 w% 或重画更饱满轮廓)")
    if abs(raw_w - clamped_w) > 0.15:
        warns.append(f"理论 w%={raw_w:.2f}% 超出 [2.6, 8.8] 边界，已钳位至 {clamped_w:.1f}%")
    return clamped_w, vis_w, vis_h, vis_diag, target_diag, fill_w, fill_h, warns


def _load_game_data():
    sys.path.insert(0, str(SCRIPT_DIR))
    import validate_levels as vl
    html = INDEX_HTML.read_text(encoding="utf-8")
    jsc = vl.find_jsc()
    ok, data, err = vl.run_jsc_syntax_and_extract(jsc, vl.extract_script_from_html(html))
    if not ok:
        raise RuntimeError(f"Failed to extract game data: {err}")
    return data


def _build_legacy_w_map(levels):
    """Map sprite_key -> most common legacy w% in L3-L54 (for Gate 8C <=12% fix guidance)."""
    counts = defaultdict(Counter)
    for k, lv in levels.items():
        lid = int(k)
        if not (3 <= lid <= 54):
            continue
        if float(lv.get("worldWidthRatio", 1)) < 1.8:
            continue
        for it in lv.get("items", []):
            if it.get("hookX") is not None or it.get("edgeX") is not None:
                continue
            counts[it["img"]][round(float(it.get("w", 4.0)), 2)] += 1
    return {ik: cnts.most_common(1)[0][0] for ik, cnts in counts.items()}


def _load_font(size):
    candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def analyze_level_scale_full(lv, assets_src, registry, strict_all=False):
    """Return (rows, missing, inversions, curve_errors, mass_warns) for a single level.
    When strict_all=True (used by audit/theme-audit/lineup), disables legacy level exemptions
    for SLENDER+ (lid>=67) and MASS! (lid>=79) so all 84 levels are audited uniformly.
    """
    meta = registry["_meta"]
    lid = int(lv["id"])
    tol = float(meta["curve_tol_new"] if lid >= 79 else meta["curve_tol_legacy_t12_t13"])
    inv_ratio = float(meta["inversion_cm_ratio"])
    ref_w = 540.0 if lid <= 2 else float(meta["ref_bg_w"])

    seen = {}
    for it in lv["items"]:
        ik = it["img"]
        if (
            it.get("hookX") is not None
            or it.get("edgeX") is not None
            or ik.startswith(("draped_", "lounge_draped_", "camp_draped_", "sofa_draped_", "l6_chair_", "l6_rack_", "l6_rope_"))
            or "_hung" in ik
        ):
            continue
        if ik in seen:
            continue
        src_rel = assets_src.get(ik, "").split("?")[0]
        p = ROOT_DIR / src_rel
        if not p.exists():
            continue
        sy = float(it.get("sy", 1.0))
        met = measure_sprite_metrics(p, it["w"], sy, ref_w)
        real_cm, base_k = resolve_real_cm(ik, registry, assets_src)
        exp_d = expected_diag_px(real_cm, meta) if real_cm is not None else None
        diff_pct = ((met["vis_diag"] - exp_d) / exp_d * 100.0) if exp_d else None
        seen[ik] = {
            "img": ik,
            "base": base_k,
            "label": it.get("label", ik),
            "w": float(it["w"]),
            "sy": sy,
            "png": p,
            "vis_w": met["vis_w"],
            "vis_h": met["vis_h"],
            "vis_diag": met["vis_diag"],
            "fill_w": met["fill_w"],
            "fill_h": met["fill_h"],
            "opaque_area": met["opaque_area"],
            "eq_diam": met["eq_diam"],
            "dens": met["dens"],
            "vis_perc": met["vis_perc"],
            "real_cm": real_cm,
            "exp_diag": exp_d,
            "diff_pct": diff_pct,
            "flag": None,
            "warn_flag": None,
        }

    rows = sorted(seen.values(), key=lambda r: -r["vis_diag"])
    missing = [r["img"] for r in rows if r["real_cm"] is None]

    # Curve check (plus slender-item max-side guard for L67+)
    cap_cm = float(meta["max_cm"])
    curve_errors = []
    for r in rows:
        is_cap_tier = r["real_cm"] is not None and r["real_cm"] > cap_cm
        # XL+ cap-tier props (>42cm) may be drawn generously large; only flag if shrunk below XL floor
        curve_viol = (
            r["diff_pct"] is not None
            and ((r["diff_pct"] < -tol * 100.0) if is_cap_tier else (abs(r["diff_pct"]) > tol * 100.0))
        )
        if curve_viol:
            r["flag"] = f"CURVE {r['diff_pct']:+.0f}%"
            curve_errors.append(
                f"L{lid}:{r['img']}({r['label']},{r['real_cm']:.0f}cm,实测{r['vis_diag']:.0f}px vs 曲线{r['exp_diag']:.0f}px,{r['diff_pct']:+.1f}%)"
            )
        elif (strict_all or lid >= 67) and not is_cap_tier and r["exp_diag"] is not None:
            _long = max(r["vis_w"], r["vis_h"])
            _short = min(r["vis_w"], r["vis_h"])
            _aspect = _long / max(1.0, _short)
            _is_tall_slender = (r["vis_h"] / max(1.0, r["vis_w"])) > 1.65
            _is_extreme_slender = _aspect > 2.15
            if _short > 28.0 and (_is_tall_slender or _is_extreme_slender) and _long > r["exp_diag"] * 0.90:
                r["flag"] = "SLENDER+"
                curve_errors.append(
                    f"L{lid}:{r['img']}({r['label']},{r['real_cm']:.0f}cm,细长件长边{_long:.0f}px > 曲线上限{r['exp_diag']*0.90:.0f}px)"
                )
            elif r["dens"] >= 0.72 and _aspect <= 1.35 and r["eq_diam"] > r["exp_diag"] * 0.78:
                # v2.1 Chubby/Compact solid-mass inflation guard (eq_diam > 0.64 * exp_diag * 1.22)
                _exp_eq = r["exp_diag"] * 0.64
                _mass_pct = (r["eq_diam"] - _exp_eq) / max(1.0, _exp_eq) * 100.0
                if strict_all or lid >= 79:
                    r["flag"] = "CHUBBY+"
                    curve_errors.append(
                        f"L{lid}:{r['img']}({r['label']},{r['real_cm']:.0f}cm,高实心块体量膨胀 eq={r['eq_diam']:.1f}px vs 期望{_exp_eq:.1f}px,{_mass_pct:+.0f}%,d={int(r['dens']*100)}%)"
                    )
                else:
                    r["warn_flag"] = r["warn_flag"] or "CHUBBY?"

    # Inversion & visual-mass checks (XL+ >42cm items cap at max_cm and do not fight each other)
    inversions = []
    mass_warns = []
    seen_mass_warn = set()
    seen_mass_inv = set()
    with_cm = [r for r in rows if r["real_cm"] is not None]
    for i in range(len(with_cm)):
        for j in range(len(with_cm)):
            if i == j:
                continue
            a, b = with_cm[i], with_cm[j]
            if a["real_cm"] > cap_cm and b["real_cm"] > cap_cm:
                continue
            eff_a = min(a["real_cm"], cap_cm)
            eff_b = min(b["real_cm"], cap_cm)
            if eff_a < inv_ratio * eff_b:
                continue
            # 1. Hard bbox-diagonal inversion
            if a["vis_diag"] <= b["vis_diag"]:
                a["flag"] = a["flag"] or "INVERT!"
                b["flag"] = b["flag"] or "INVERT!"
                inversions.append(
                    f"L{lid}:{a['label']}({a['img']},{a['real_cm']:.0f}cm,{a['vis_diag']:.0f}px)<={b['label']}({b['img']},{b['real_cm']:.0f}cm,{b['vis_diag']:.0f}px)"
                )
                continue
            # 2. Visual-mass (opaque-pixel eq_diam) guard for compact items (immune to thin/hollow tools like saws)
            ab_key = (a["base"] or a["img"], b["base"] or b["img"])
            eq_ratio = a["eq_diam"] / max(1.0, b["eq_diam"])
            if (strict_all or lid >= 79) and a["dens"] >= 0.55 and b["dens"] >= 0.55 and eq_ratio <= 1.00:
                if ab_key not in seen_mass_inv:
                    seen_mass_inv.add(ab_key)
                    a["flag"] = a["flag"] or "MASS!"
                    b["flag"] = b["flag"] or "MASS!"
                    inversions.append(
                        f"L{lid}:实体体量倒挂 {a['label']}({a['img']},{a['real_cm']:.0f}cm,eq={a['eq_diam']:.1f}px,d={a['dens']:.2f})"
                        f"<={b['label']}({b['img']},{b['real_cm']:.0f}cm,eq={b['eq_diam']:.1f}px,d={b['dens']:.2f})"
                    )
            elif eff_a >= 1.45 * eff_b and a["dens"] >= 0.55 and b["dens"] >= 0.55 and eq_ratio < 1.08:
                if ab_key not in seen_mass_warn:
                    seen_mass_warn.add(ab_key)
                    a["warn_flag"] = a["warn_flag"] or "MASS?"
                    b["warn_flag"] = b["warn_flag"] or "MASS?"
                    mass_warns.append(
                        f"L{lid}:{a['label']}({ab_key[0]},{a['real_cm']:.0f}cm,eq={a['eq_diam']:.1f},d={a['dens']:.2f}) vs "
                        f"{b['label']}({ab_key[1]},{b['real_cm']:.0f}cm,eq={b['eq_diam']:.1f},d={b['dens']:.2f}) "
                        f"实体等效径比仅 {eq_ratio:.2f}x (<1.08x)"
                    )

    # Common-sense inequality rules (same-level hard check, enforces both vis_diag and eq_diam)
    cs_errors = check_commonsense_pairs(rows, registry, f"L{lid}")
    inversions.extend(cs_errors)

    return rows, missing, inversions, curve_errors, mass_warns


def analyze_level_scale(lv, assets_src, registry, strict_all=False):
    """Backward-compatible 4-tuple wrapper used by validate_levels.py (gate mode keeps strict_all=False until legacy cleanup completes)."""
    rows, missing, inversions, curve_errors, _ = analyze_level_scale_full(lv, assets_src, registry, strict_all=strict_all)
    return rows, missing, inversions, curve_errors


def _format_fix_advice(r, reg, legacy_w_map):
    """Generate actionable w% recommendation and Gate 8C <=12% compatibility note."""
    if r.get("real_cm") is None or not r.get("png") or not r["png"].exists():
        return None
    rec_w, _, _, rec_d, tgt_d, _, _, _ = recommend_w_pct(
        r["png"], r["real_cm"], r["sy"], reg["_meta"]["ref_bg_w"], reg["_meta"]
    )
    meta = resolve_sprite_meta(r["img"], reg)
    leg_w = legacy_w_map.get(r["img"])
    if leg_w is not None:
        drift = (rec_w - leg_w) / max(0.1, leg_w) * 100.0
        if abs(drift) <= 12.0:
            compat = f"老关基准w={leg_w:g}%，改后漂移{drift:+.1f}% (<=12% 符合Gate 8C)"
        elif meta["recalibrated"]:
            compat = f"已标记 recalibrated=true（豁免老关w={leg_w:g}%）"
        else:
            compat = f"偏离老关w={leg_w:g}%达{drift:+.1f}% (>12%，须同步设 recalibrated:true 或改新图)"
    else:
        compat = "无老关历史锁，可直接调整"
    return f"建议 {r['img']}({r['label']}): w={r['w']:g}% -> {rec_w:.1f}% (目标diag={tgt_d:.0f}px) | {compat}"


def _build_global_anchors(assets_src, meta):
    """Build left-pinned global reference anchor descriptors at exact 1:1 curve scale."""
    anchors = []
    for sk, lbl, cm in GLOBAL_REF_ANCHORS:
        rel = assets_src.get(sk, "").split("?")[0]
        p = ROOT_DIR / rel if rel else None
        if not p or not p.exists():
            continue
        rec_w, vw, vh, vd, _, _, _, _ = recommend_w_pct(p, cm, 1.0, meta["ref_bg_w"], meta)
        met = measure_sprite_metrics(p, rec_w, 1.0, meta["ref_bg_w"])
        anchors.append({
            "img": sk,
            "label": lbl,
            "real_cm": cm,
            "w": rec_w,
            "png": p,
            "vis_w": met["vis_w"],
            "vis_h": met["vis_h"],
            "vis_diag": met["vis_diag"],
            "eq_diam": met["eq_diam"],
            "dens": met["dens"],
        })
    return anchors


def _draw_ruler_lines(draw, x_start, x_end, baseline_y, f_sm, label_x=8):
    for px_h, col in RULER_LINES:
        ry = baseline_y - px_h
        for xx in range(x_start, x_end, 12):
            draw.line([(xx, ry), (min(x_end, xx + 6), ry)], fill=col, width=1)
        draw.text((label_x, ry - 7), f"{px_h}", fill=col, font=f_sm)
    draw.line([(x_start - 4, baseline_y), (x_end, baseline_y)], fill=(0x4A, 0x35, 0x25), width=2)


def _paste_cropped_sprite(canvas, png_path, vis_w, vis_h, center_x, baseline_y):
    with Image.open(png_path).convert("RGBA") as im:
        bb = _opaque_bbox(im)
        crop = im.crop(bb)
        tw = max(1, int(round(vis_w)))
        th = max(1, int(round(vis_h)))
        sp = crop.resize((tw, th), Image.Resampling.LANCZOS)
    px_x = int(round(center_x - tw / 2.0))
    px_y = int(round(baseline_y - th))
    canvas.paste(sp, (px_x, px_y), sp)
    return px_x, px_y, tw, th


def render_single_row_lineup(lid, lv, rows, inv, curve, mass_warns, assets_src, reg, out_dir, sort_by="diag"):
    """Render 1:1 lineup strip with left-pinned global anchors & continuous height rulers.
    v2.3: Automatically splits dense levels (>26 items) into 2 readable rows so labels stay sharp."""
    meta = reg["_meta"]
    f_title = _load_font(20)
    f_lbl = _load_font(12)
    f_sm = _load_font(10)

    ordered = sorted(rows, key=lambda r: -(r["eq_diam"] if sort_by == "eq" else r["vis_diag"]))
    # Keep 1 representative per base sprite if >24 items (always keep flagged/warned items)
    display_rows = []
    seen_base = set()
    for r in ordered:
        bk = r["base"] or r["img"]
        if len(ordered) > 24 and bk in seen_base and not r["flag"] and not r["warn_flag"]:
            continue
        seen_base.add(bk)
        display_rows.append(r)

    anchors = _build_global_anchors(assets_src, meta)
    gap = 18
    pad_x = 42
    anchor_cell_w = 104
    anchor_zone_w = len(anchors) * anchor_cell_w + (20 if anchors else 0)

    # Split into 2 balanced rows if >26 sprites so dense levels (e.g. L3) stay crystal clear
    if len(display_rows) > 26:
        mid = math.ceil(len(display_rows) / 2)
        row_groups = [display_rows[:mid], display_rows[mid:]]
    else:
        row_groups = [display_rows]

    row_cells = [[max(110, int(round(r["vis_w"])) + gap) for r in grp] for grp in row_groups]
    max_row_w = max(sum(cs) for cs in row_cells)
    total_w = max(980, pad_x * 2 + anchor_zone_w + max_row_w)
    row_h = 276
    hdr_h = 56
    total_h = hdr_h + len(row_groups) * row_h + 10

    canvas = Image.new("RGB", (total_w, total_h), (0xF6, 0xF1, 0xE8))
    draw = ImageDraw.Draw(canvas)

    # Header
    sort_lbl = "实体等效径 eq_diam" if sort_by == "eq" else "外接对角线 diag"
    if not (inv or curve):
        st_txt = f"PASS · 0 违规" + (f" · 体量提醒={len(mass_warns)}" if mass_warns else "")
    else:
        st_txt = f"FAIL · 倒挂/体量/常识={len(inv)} 超差={len(curve)}"
    row_lbl = "双行" if len(row_groups) > 1 else "单行"
    draw.text(
        (20, 12),
        f"L{lid} 《{lv['title']}》 {row_lbl} 1:1 排排站尺子图（1376px 原比例 · 按{sort_lbl}排序） · {st_txt}",
        fill=(0x2D, 0x1D, 0x16),
        font=f_title,
    )
    draw.text(
        (20, 38),
        "左侧固定全局实物标尺(13/20/32cm) · 虚线高度标尺：25px(红)/50/80/100/125px(蓝) · 红框=硬违规 / 橙框=实体体量提醒(MASS?)",
        fill=(0x7A, 0x5A, 0x3A),
        font=f_sm,
    )

    for gi, (grp, item_cells) in enumerate(zip(row_groups, row_cells)):
        y_top = hdr_h + gi * row_h
        y_bot = y_top + row_h - 10
        baseline_y = y_top + 160

        if anchors:
            az_x1 = pad_x + len(anchors) * anchor_cell_w + 6
            draw.rectangle([pad_x - 6, y_top, az_x1, y_bot], fill=(0xEB, 0xE3, 0xD3))
            draw.line([(az_x1 + 6, y_top), (az_x1 + 6, y_bot)], fill=(0x9A, 0x7E, 0x5C), width=2)
            draw.text((pad_x, y_top + 4), "全局 1:1 实物参考标尺", fill=(0x5C, 0x43, 0x2C), font=f_sm)

        _draw_ruler_lines(draw, pad_x - 8, total_w - 16, baseline_y, f_sm, label_x=6)

        cur_x = pad_x
        for anc in anchors:
            cx = cur_x + anchor_cell_w // 2
            _paste_cropped_sprite(canvas, anc["png"], anc["vis_w"], anc["vis_h"], cx, baseline_y)
            draw.text((cur_x + 6, baseline_y + 10), anc["label"][:7], fill=(0x4A, 0x35, 0x25), font=f_lbl)
            draw.text((cur_x + 6, baseline_y + 28), f"{anc['real_cm']:.0f}cm 标尺", fill=(0x5C, 0x43, 0x2C), font=f_sm)
            draw.text((cur_x + 6, baseline_y + 44), f"{anc['vis_w']:.0f}×{anc['vis_h']:.0f}px", fill=(0x7A, 0x5A, 0x3A), font=f_sm)
            draw.text((cur_x + 6, baseline_y + 59), f"eq={anc['eq_diam']:.0f} d={int(anc['dens']*100)}%", fill=(0x4A, 0x35, 0x25), font=f_sm)
            cur_x += anchor_cell_w
        if anchors:
            cur_x += 20

        for r, cell_w in zip(grp, item_cells):
            cx = cur_x + cell_w // 2
            _paste_cropped_sprite(canvas, r["png"], r["vis_w"], r["vis_h"], cx, baseline_y)

            tier = classify_tier(r["real_cm"], meta)
            tcol = TIER_COLORS.get(tier, (0x44, 0x44, 0x44))
            draw.rectangle([cur_x + 6, y_top + 6, cur_x + 34, y_top + 22], fill=tcol)
            draw.text((cur_x + 10, y_top + 8), tier, fill=(0xFF, 0xFF, 0xFF), font=f_sm)

            if r["flag"]:
                draw.rectangle([cur_x + 3, y_top + 2, cur_x + cell_w - 3, y_bot], outline=(0xDC, 0x26, 0x26), width=2)
                draw.text((cur_x + 38, y_top + 8), r["flag"], fill=(0xDC, 0x26, 0x26), font=f_sm)
            elif r["warn_flag"]:
                draw.rectangle([cur_x + 3, y_top + 2, cur_x + cell_w - 3, y_bot], outline=(0xD9, 0x77, 0x06), width=2)
                draw.text((cur_x + 38, y_top + 8), r["warn_flag"], fill=(0xB4, 0x53, 0x09), font=f_sm)

            draw.text((cur_x + 6, baseline_y + 10), r["label"][:7], fill=(0x2D, 0x1D, 0x16), font=f_lbl)
            cm_str = f"{r['real_cm']:.0f}cm" if r["real_cm"] is not None else "?cm"
            draw.text((cur_x + 6, baseline_y + 28), f"{cm_str} · w={r['w']:g}%", fill=(0x5C, 0x43, 0x2C), font=f_sm)
            draw.text((cur_x + 6, baseline_y + 44), f"{r['vis_w']:.0f}×{r['vis_h']:.0f}px", fill=(0x7A, 0x5A, 0x3A), font=f_sm)
            diff_str = f"diag {r['vis_diag']:.0f} ({r['diff_pct']:+.0f}%)" if r["diff_pct"] is not None else f"diag {r['vis_diag']:.0f}"
            dcol = (0x04, 0x78, 0x57) if (r["diff_pct"] is not None and abs(r["diff_pct"]) <= 22) else (0xB4, 0x53, 0x09)
            draw.text((cur_x + 6, baseline_y + 59), diff_str, fill=dcol, font=f_sm)
            draw.text((cur_x + 6, baseline_y + 74), f"eq={r['eq_diam']:.0f} d={int(r['dens']*100)}%", fill=(0x37, 0x41, 0x51), font=f_sm)
            cur_x += cell_w

    out_path = Path(out_dir) / f"lineup_l{lid}.png"
    canvas.save(out_path, format="PNG")
    return out_path, len(display_rows), (total_w, total_h)


def cmd_calc(args):
    reg = load_scale_registry()
    png = Path(args.png)
    if not png.is_absolute():
        png = ROOT_DIR / png
    if not png.exists():
        print(f"[ERR] PNG not found: {png}", file=sys.stderr)
        return 1
    w, vw, vh, vd, td, fw, fh, warns = recommend_w_pct(png, args.cm, args.sy, reg["_meta"]["ref_bg_w"], reg["_meta"])
    met = measure_sprite_metrics(png, w, args.sy, reg["_meta"]["ref_bg_w"])
    tier = classify_tier(args.cm, reg["_meta"])
    print(f"PNG: {png.name} | real_cm={args.cm:g}cm ({tier}档) | sy={args.sy:g} | opaque_fill={fw:.2f}x{fh:.2f}")
    print(
        f"  => Recommended w% = {w:.1f}% (1376px 实测: {vw:.1f}×{vh:.1f}px, diag={vd:.1f}px, "
        f"eq_diam={met['eq_diam']:.1f}px, dens={met['dens']:.2f}, 曲线目标={td:.1f}px)"
    )
    for wn in warns:
        print(f"  [WARN] {wn}")
    return 1 if any(args.strict and ("<" in wn or ">" in wn) for wn in warns) else 0


def cmd_neighbors(args):
    """Print ±tol cm real-world neighbors from sprite_scale_registry.json to prevent mis-calibration."""
    reg = load_scale_registry()
    meta = reg["_meta"]
    sprites = reg.get("sprites", {})
    target_cm = args.cm
    target_label = f"{target_cm:g}cm" if target_cm is not None else ""
    if args.sprite:
        sm = resolve_sprite_meta(args.sprite, reg)
        if sm["real_cm"] is None:
            print(f"[ERR] Sprite '{args.sprite}' not found in sprite_scale_registry.json", file=sys.stderr)
            return 1
        target_cm = sm["real_cm"]
        target_label = f"{args.sprite} ({sm['form'] or '无描述'}, {target_cm:g}cm)"
    if target_cm is None:
        print("[ERR] Must provide --cm or --sprite", file=sys.stderr)
        return 1

    tol = float(args.tol)
    matches = []
    for k, v in sprites.items():
        cm = float(v["real_cm"]) if isinstance(v, dict) and v.get("real_cm") is not None else (float(v) if isinstance(v, (int, float)) else None)
        if cm is None:
            continue
        if abs(cm - target_cm) <= tol + 1e-9:
            form = v.get("form", "") if isinstance(v, dict) else ""
            ret = " [已淘汰]" if (isinstance(v, dict) and v.get("retire_for_new_themes")) else ""
            matches.append((cm, k, form + ret))

    matches.sort(key=lambda x: (-x[0], x[1]))
    tier = classify_tier(target_cm, meta)
    print(f"=== 物理尺寸近邻对照：{target_label} | 档位 {tier} | 范围 [{target_cm-tol:g}, {target_cm+tol:g}] cm (共 {len(matches)} 项) ===")
    print(f"{'cm':>5} {'档位':<4} {'目标对角':>8} {'精灵键名':<24} {'实物形态描述'}")
    print("-" * 74)
    for cm, k, form in matches:
        mark = " <--" if (args.sprite and k == args.sprite) else ""
        print(f"{cm:5.1f} {classify_tier(cm, meta):<4} {expected_diag_px(cm, meta):6.1f}px {k:<24} {form}{mark}")
    return 0


def cmd_calc_spec(args):
    reg = load_scale_registry()
    sp_path = Path(args.spec)
    if not sp_path.is_absolute():
        sp_path = ROOT_DIR / sp_path
    spec = json.loads(sp_path.read_text(encoding="utf-8"))
    new_sprites = spec.get("new_sprites", {})
    scales = spec.get("sprite_scales", {})
    vocab_cm = {}
    for v in spec.get("new_vocab", []):
        if isinstance(v, dict) and v.get("img") and v.get("real_cm") is not None:
            vocab_cm[v["img"]] = float(v["real_cm"])

    rows = []
    for sk, rel in new_sprites.items():
        cm = None
        if sk in scales:
            sv = scales[sk]
            cm = float(sv["real_cm"] if isinstance(sv, dict) else sv)
        elif sk in vocab_cm:
            cm = vocab_cm[sk]
        else:
            cm, _ = resolve_real_cm(sk, reg)
        png = ROOT_DIR / rel
        if cm is None or not png.exists():
            print(f"  [SKIP] {sk:24s} cm={cm} png_exists={png.exists()}")
            continue
        w, vw, vh, vd, td, fw, fh, warns = recommend_w_pct(png, cm, 1.0, reg["_meta"]["ref_bg_w"], reg["_meta"])
        met = measure_sprite_metrics(png, w, 1.0, reg["_meta"]["ref_bg_w"])
        rows.append((cm, sk, w, vw, vh, vd, met["eq_diam"], met["dens"], td, warns))

    print(f"=== Physical Size Ladder for {sp_path.name} (1376px canvas) ===")
    for cm, sk, w, vw, vh, vd, eqd, dens, td, warns in sorted(rows, key=lambda x: -x[0]):
        flag = "  [WARN: " + "; ".join(warns) + "]" if warns else ""
        print(
            f"  {sk:24s} | {cm:4.0f}cm | w={w:4.1f}% | {vw:5.1f}×{vh:5.1f}px "
            f"(diag={vd:5.1f}, eq={eqd:4.1f}, d={dens:.2f}, tgt={td:5.1f}){flag}"
        )
    return 0


def cmd_audit(args):
    reg = load_scale_registry()
    data = _load_game_data()
    levels = {int(k): v for k, v in data["LEVELS"].items()}
    legacy_w_map = _build_legacy_w_map(levels)
    if args.all:
        lids = sorted(levels.keys())
    elif args.all_new:
        lids = sorted(lid for lid in levels if lid >= 67)
    else:
        lids = args.levels

    tot_miss, tot_inv, tot_curve = 0, 0, 0
    for lid in lids:
        if lid not in levels:
            print(f"[SKIP] L{lid} not found")
            continue
        rows, miss, inv, curve, mwarns = analyze_level_scale_full(levels[lid], data["ASSETS_SRC"], reg, strict_all=not args.gate_mode)
        tot_miss += len(miss)
        tot_inv += len(inv)
        tot_curve += len(curve)
        status = "PASS" if not (inv or curve or (lid >= 79 and miss)) else "FAIL"
        print(
            f"[{status}] L{lid} {levels[lid]['title']}: {len(rows)} sprites | "
            f"miss={len(miss)} inv/mass/rule={len(inv)} curve={len(curve)} mass_warn={len(mwarns)}"
        )
        if miss:
            print(f"    missing real_cm: {', '.join(miss)}")
        for x in inv:
            print(f"    [FAIL] {x}")
        for x in curve:
            print(f"    [CURVE] {x}")
        for x in mwarns:
            print(f"    [MASS WARN] {x}")
        flagged = [r for r in rows if r["flag"]]
        if flagged:
            seen_adv = set()
            for r in flagged:
                adv = _format_fix_advice(r, reg, legacy_w_map)
                if adv and adv not in seen_adv:
                    seen_adv.add(adv)
                    print(f"    [修复建议] {adv}")
    return 1 if (tot_inv or tot_curve) else 0


def cmd_lineup(args):
    reg = load_scale_registry()
    data = _load_game_data()
    levels = {int(k): v for k, v in data["LEVELS"].items()}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    for lid in args.levels:
        lv = levels[lid]
        rows, miss, inv, curve, mwarns = analyze_level_scale_full(lv, data["ASSETS_SRC"], reg, strict_all=True)
        out_path, cnt, (tw, th) = render_single_row_lineup(
            lid, lv, rows, inv, curve, mwarns, data["ASSETS_SRC"], reg, out_dir, sort_by=args.sort
        )
        print(f"[OK] Saved single-row 1:1 lineup -> {out_path} ({cnt} sprites, {tw}×{th})")
    return 0


def cmd_theme_audit(args):
    """Run full deterministic scale audit + 5-tier anchor ladder + eq_diam mass warnings + 1:1 panorama & optional per-level strips."""
    reg = load_scale_registry()
    meta = reg["_meta"]
    data = _load_game_data()
    levels = {int(k): v for k, v in data["LEVELS"].items()}
    legacy_w_map = _build_legacy_w_map(levels)

    if args.theme is not None:
        t = int(args.theme)
        lids = list(range((t - 1) * 6 + 1, t * 6 + 1))
        scope_title = f"Theme {t} (L{lids[0]}-L{lids[-1]})"
    else:
        lids = sorted(args.levels)
        scope_title = f"Levels {lids[0]}-L{lids[-1]}"

    print("=" * 84)
    print(f"  《万物归位》物理比例工具全量巡检 (v2.0) · {scope_title}")
    print("=" * 84)

    tot_miss, tot_inv, tot_curve, tot_retire = 0, 0, 0, 0
    theme_rows_by_base = {}
    cross_w_drift = []
    all_mass_warns = []
    flagged_rows_for_advice = {}

    for lid in lids:
        if lid not in levels:
            print(f"[SKIP] L{lid} not found")
            continue
        lv = levels[lid]
        rows, miss, inv, curve, mwarns = analyze_level_scale_full(lv, data["ASSETS_SRC"], reg, strict_all=True)
        retire = check_retired_in_level(lv, reg) if lid >= 79 else []
        tot_miss += len(miss)
        tot_inv += len(inv)
        tot_curve += len(curve)
        tot_retire += len(retire)
        all_mass_warns.extend(mwarns)

        st_tag = "PASS" if not (inv or curve or retire or (lid >= 79 and miss)) else "FAIL"
        print(
            f"[{st_tag}] L{lid} 《{lv['title']}》: {len(rows)}种物品 | "
            f"缺登记={len(miss)} 倒挂/体量/常识违规={len(inv)} 曲线超差={len(curve)} 体量提醒={len(mwarns)}"
        )
        if miss:
            print(f"    缺 real_cm 登记: {', '.join(miss)}")
        for x in inv:
            print(f"    [违规] {x}")
        for x in curve:
            print(f"    [超差] {x}")
        for x in retire:
            print(f"    [淘汰图] {x}")
        for x in mwarns:
            print(f"    [MASS WARN] {x}")

        for r in rows:
            bk = r["base"] or r["img"]
            rec = theme_rows_by_base.setdefault(bk, {"row": r, "diags": [], "levels": set()})
            rec["diags"].append((round(r["vis_diag"], 1), r["img"], lid))
            rec["levels"].add(lid)
            if r["flag"] and not rec["row"]["flag"]:
                rec["row"]["flag"] = r["flag"]
            if r["warn_flag"] and not rec["row"]["warn_flag"]:
                rec["row"]["warn_flag"] = r["warn_flag"]
            if r["flag"]:
                flagged_rows_for_advice.setdefault(r["img"], r)

        if args.out and args.per_level:
            out_dir = Path(args.out)
            out_dir.mkdir(parents=True, exist_ok=True)
            lp, lcnt, (lw, lh) = render_single_row_lineup(
                lid, lv, rows, inv, curve, mwarns, data["ASSETS_SRC"], reg, out_dir
            )
            print(f"    [单关尺子图] -> {lp} ({lcnt}种, {lw}×{lh})")

    # Cross-level & cross-variant true visual diagonal consistency inside the theme
    for bk, info in sorted(theme_rows_by_base.items()):
        ds = sorted(d for d, _, _ in info["diags"])
        if len(ds) > 1 and ds[0] > 0:
            drift = (ds[-1] - ds[0]) / ds[0] * 100.0
            if drift > 12.0:
                cross_w_drift.append(f"{bk}(实测对角{ds[0]:.1f}-{ds[-1]:.1f}px, 漂移{drift:.1f}%>12%)")

    # Whole-theme common-sense inequality check
    theme_rows = sorted((v["row"] for v in theme_rows_by_base.values()), key=lambda r: -r["vis_diag"])
    theme_cs_hits = check_commonsense_pairs(theme_rows, reg, f"T{args.theme}" if args.theme else "THEME")

    # Print 5-tier anchor ladder with eq_diam & density
    print("\n--- 五档实物锚点天梯（1376px 扣透明留白真实尺寸 + 实体等效径 eq_diam，从大到小） ---")
    print(f"{'档位':<4} {'对角px':>6} {'等效径':>6} {'实心%':>5} {'宽×高px':>11} {'cm':>4} {'w%':>5} {'曲线差':>6} {'物品名称':<9} {'键名':<21} {'关卡'}")
    print("-" * 104)
    for r in theme_rows:
        bk = r["base"] or r["img"]
        tier = classify_tier(r["real_cm"], meta)
        cm_s = f"{r['real_cm']:.0f}" if r["real_cm"] is not None else "?"
        diff_s = f"{r['diff_pct']:+.0f}%" if r["diff_pct"] is not None else "  -"
        lvls_s = ",".join(f"L{l}" for l in sorted(theme_rows_by_base[bk]["levels"]))
        tag = f" [{r['flag']}]" if r["flag"] else (f" [{r['warn_flag']}]" if r["warn_flag"] else "")
        print(
            f"{tier:<4} {r['vis_diag']:6.1f} {r['eq_diam']:6.1f} {int(r['dens']*100):4d}% "
            f"{r['vis_w']:5.1f}×{r['vis_h']:<5.1f} {cm_s:>4} {r['w']:5.2f} {diff_s:>6} "
            f"{r['label'][:8]:<9} {bk:<21} {lvls_s}{tag}"
        )

    if cross_w_drift:
        print(f"\n[WARN] 同主题跨关实测视觉漂移 (>12%): {', '.join(cross_w_drift)}")
    if theme_cs_hits:
        print(f"\n[FAIL] 同主题跨关常识层级违规 ({len(theme_cs_hits)}处):")
        for h in theme_cs_hits:
            print(f"  ✗ {h}")
    else:
        matched_pairs = sum(
            1 for b, s, _, _ in meta.get("commonsense_pairs", [])
            if b in theme_rows_by_base and s in theme_rows_by_base
        )
        print(f"\n[PASS] 同主题常识大小不等式全部通过（命中并校验 {matched_pairs} 组实物对照规则）")

    if flagged_rows_for_advice:
        print("\n--- 违规项一键修复参考（含 Gate 8C <=12% 兼容性检查） ---")
        for r in flagged_rows_for_advice.values():
            adv = _format_fix_advice(r, reg, legacy_w_map)
            if adv:
                print(f"  -> {adv}")

    # Optional 1:1 whole-theme panorama lineup PNG (with per-row height rulers & left-pinned reference anchor)
    if args.out:
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        f_title = _load_font(20)
        f_lbl = _load_font(12)
        f_sm = _load_font(10)

        anchors = _build_global_anchors(data["ASSETS_SRC"], meta)
        row_ref_anchor = anchors[1] if len(anchors) >= 2 else (anchors[0] if anchors else None)

        per_row = 12
        cell_w = 128
        cell_h = 266
        anchor_col_w = 112 if row_ref_anchor else 0
        pad_x = 40
        top_hdr = 66
        n_rows = max(1, math.ceil(len(theme_rows) / per_row))
        total_w = pad_x * 2 + anchor_col_w + min(len(theme_rows), per_row) * cell_w
        total_h = top_hdr + n_rows * cell_h + 24

        canvas = Image.new("RGB", (total_w, total_h), (0xF6, 0xF1, 0xE8))
        draw = ImageDraw.Draw(canvas)
        ok_all = not (tot_inv or tot_curve or tot_retire or theme_cs_hits)
        st_txt = (
            f"PASS · 0 硬违规" + (f" · 体量提醒={len(all_mass_warns)}" if all_mass_warns else "")
            if ok_all
            else f"FAIL · 倒挂/体量/常识={tot_inv+len(theme_cs_hits)} 超差={tot_curve}"
        )
        draw.text(
            (20, 14),
            f"{scope_title} 1:1 真实物理尺寸全景排排站（1376px 原比例，共 {len(theme_rows)} 种） · {st_txt}",
            fill=(0x2D, 0x1D, 0x16),
            font=f_title,
        )
        draw.text(
            (20, 42),
            "每行左置 20cm 茶壶参考标尺 + 连续虚线高度标尺(25/50/80/100/125px) · 五档：XL(蓝) L(绿) M(棕) SM(紫) S(灰)",
            fill=(0x7A, 0x5A, 0x3A),
            font=f_sm,
        )

        for row_i in range(n_rows):
            y0 = top_hdr + row_i * cell_h
            base_y = y0 + 162
            if row_ref_anchor:
                ax0 = pad_x - 4
                draw.rectangle([ax0, y0 + 4, pad_x + anchor_col_w - 10, y0 + cell_h - 8], fill=(0xEB, 0xE3, 0xD3))
                draw.line([(pad_x + anchor_col_w - 6, y0 + 4), (pad_x + anchor_col_w - 6, y0 + cell_h - 8)], fill=(0x9A, 0x7E, 0x5C), width=2)
            _draw_ruler_lines(draw, pad_x - 8, total_w - pad_x + 12, base_y, f_sm, label_x=6)
            if row_ref_anchor:
                acx = pad_x + (anchor_col_w - 12) // 2
                _paste_cropped_sprite(canvas, row_ref_anchor["png"], row_ref_anchor["vis_w"], row_ref_anchor["vis_h"], acx, base_y)
                draw.text((pad_x + 2, y0 + 8), "20cm 标尺", fill=(0x5C, 0x43, 0x2C), font=f_sm)
                draw.text((pad_x + 2, base_y + 8), "茶壶参考", fill=(0x4A, 0x35, 0x25), font=f_lbl)
                draw.text((pad_x + 2, base_y + 26), f"eq={row_ref_anchor['eq_diam']:.0f}px", fill=(0x5C, 0x43, 0x2C), font=f_sm)

        for idx, r in enumerate(theme_rows):
            row_i = idx // per_row
            col_i = idx % per_row
            x0 = pad_x + anchor_col_w + col_i * cell_w
            y0 = top_hdr + row_i * cell_h
            base_y = y0 + 162

            _paste_cropped_sprite(canvas, r["png"], r["vis_w"], r["vis_h"], x0 + cell_w // 2, base_y)

            tier = classify_tier(r["real_cm"], meta)
            tcol = TIER_COLORS.get(tier, (0x44, 0x44, 0x44))
            draw.rectangle([x0 + 6, y0 + 6, x0 + 36, y0 + 22], fill=tcol)
            draw.text((x0 + 10, y0 + 8), tier, fill=(0xFF, 0xFF, 0xFF), font=f_sm)

            if r["flag"]:
                draw.rectangle([x0 + 3, y0 + 3, x0 + cell_w - 3, y0 + cell_h - 6], outline=(0xDC, 0x26, 0x26), width=2)
                draw.text((x0 + 40, y0 + 8), r["flag"], fill=(0xDC, 0x26, 0x26), font=f_sm)
            elif r["warn_flag"]:
                draw.rectangle([x0 + 3, y0 + 3, x0 + cell_w - 3, y0 + cell_h - 6], outline=(0xD9, 0x77, 0x06), width=2)
                draw.text((x0 + 40, y0 + 8), r["warn_flag"], fill=(0xB4, 0x53, 0x09), font=f_sm)

            draw.text((x0 + 6, base_y + 8), r["label"][:7], fill=(0x2D, 0x1D, 0x16), font=f_lbl)
            cm_s = f"{r['real_cm']:.0f}cm" if r["real_cm"] is not None else "?cm"
            draw.text((x0 + 6, base_y + 26), f"{cm_s} · w={r['w']:g}%", fill=(0x5C, 0x43, 0x2C), font=f_sm)
            draw.text((x0 + 6, base_y + 42), f"{r['vis_w']:.0f}×{r['vis_h']:.0f}px", fill=(0x7A, 0x5A, 0x3A), font=f_sm)
            diff_s = f"diag {r['vis_diag']:.0f} ({r['diff_pct']:+.0f}%)" if r["diff_pct"] is not None else f"diag {r['vis_diag']:.0f}"
            dcol = (0x04, 0x78, 0x57) if (r["diff_pct"] is not None and abs(r["diff_pct"]) <= 22) else (0xB4, 0x53, 0x09)
            draw.text((x0 + 6, base_y + 57), diff_s, fill=dcol, font=f_sm)
            draw.text((x0 + 6, base_y + 72), f"eq={r['eq_diam']:.0f} d={int(r['dens']*100)}%", fill=(0x37, 0x41, 0x51), font=f_sm)

        fname = f"theme{args.theme}_lineup.png" if args.theme else f"levels_{lids[0]}_{lids[-1]}_lineup.png"
        out_path = out_dir / fname
        canvas.save(out_path, format="PNG")
        print(f"[OK] 全主题 1:1 排排站长图已生成 -> {out_path} ({total_w}×{total_h})")

    print("=" * 84)
    failed = bool(tot_inv or tot_curve or tot_retire or theme_cs_hits or cross_w_drift)
    print(f"结论: {'FAIL（发现硬违规项）' if failed else 'PASS（全主题物理比例与常识层级零硬违规）'}")
    return 1 if failed else 0


SEMANTIC_FAMILIES = [
    ("花盆/盆栽", ["花盆", "盆栽", "仙人掌", "多肉", "花瓶"], []),
    ("帽子", ["帽"], ["连帽"]),
    ("杯/壶/瓶/罐", ["马克杯", "茶杯", "咖啡杯", "水杯", "茶壶", "水壶", "玻璃罐", "面霜", "香薰烛", "香水"], ["洒水壶"]),
    ("餐具/锅碗蒸笼", ["蒸笼", "碗", "盘", "烤盘", "汤锅", "平底锅"], ["棋盘", "硬盘", "光盘", "表盘", "调色盘"]),
    ("抱枕/枕头/毛毯", ["抱枕", "枕", "毛毯", "浴巾"], []),
    ("面包/甜点", ["吐司", "面包", "甜甜圈", "马卡龙", "蛋糕", "奶酪"], ["泳圈", "面包篮"]),
    ("遥控/数码小物", ["遥控器", "手机", "相机", "掌机", "像素机"], []),
]


def cmd_registry_audit(args):
    """Audit sprite_scale_registry.json & L3-L84 placements for:
    1) Semantic family real_cm outliers (>1.45x from family median),
    2) Global CHUBBY+ solid-mass inflation outliers (dens>=0.72, aspect<=1.35, eq > 0.78*exp_diag),
    3) Global cross-level w% drift (>12%) across wide levels L3-L84.
    """
    reg = load_scale_registry()
    meta = reg["_meta"]
    sprites = reg.get("sprites", {})
    data = _load_game_data()
    levels = {int(k): v for k, v in data["LEVELS"].items()}
    assets_src = data["ASSETS_SRC"]
    top_n = int(args.top)

    print("=" * 84)
    print("  《万物归位》全库尺寸表自检 (registry-audit · v2.2)")
    print("=" * 84)

    # 1. Semantic family real_cm outlier scan
    print("\n[1] 同类实物 real_cm 语义偏离检查（相对同类中位数 >1.45x 或 <0.68x）")
    fam_hits = 0
    for fam_name, keywords, excludes in SEMANTIC_FAMILIES:
        members = []
        for sk, v in sprites.items():
            if not isinstance(v, dict) or v.get("real_cm") is None:
                continue
            if v.get("retire_for_new_themes"):
                continue
            form = str(v.get("form", ""))
            if any(ex in form for ex in excludes):
                continue
            if any(kw in form for kw in keywords):
                members.append((float(v["real_cm"]), sk, form))
        if len(members) < 3:
            continue
        cms = sorted(m[0] for m in members)
        med = cms[len(cms) // 2]
        outliers = [
            (cm, sk, form, cm / max(1.0, med))
            for cm, sk, form in members
            if (cm / max(1.0, med) > 1.45) or (cm / max(1.0, med) < 0.68)
        ]
        if outliers:
            print(f"  - {fam_name} (共{len(members)}项, 中位数={med:g}cm):")
            for cm, sk, form, ratio in sorted(outliers, key=lambda x: -abs(x[3] - 1.0)):
                fam_hits += 1
                print(f"      ! {sk:<24} {cm:4.0f}cm ({ratio:.2f}x 中位数) | {form}")
    if fam_hits == 0:
        print("  [PASS] 未发现同类实物 real_cm 显著偏离")

    # 2. Global CHUBBY+ visual-mass inflation & 3. Cross-level w% drift
    chubby_rows = {}
    w_by_sprite = defaultdict(lambda: defaultdict(list))
    for lid, lv in sorted(levels.items()):
        if lid <= 2 or float(lv.get("worldWidthRatio", 1)) < 1.8:
            continue
        for it in lv.get("items", []):
            ik = it["img"]
            if it.get("hookX") is not None or it.get("edgeX") is not None or "_hung" in ik:
                continue
            w_val = round(float(it.get("w", 4.0)), 2)
            w_by_sprite[ik][w_val].append(lid)
            src_rel = assets_src.get(ik, "").split("?")[0]
            p = ROOT_DIR / src_rel if src_rel else None
            if not p or not p.exists():
                continue
            real_cm, _ = resolve_real_cm(ik, reg, assets_src)
            if real_cm is None or real_cm > float(meta["max_cm"]):
                continue
            met = measure_sprite_metrics(p, w_val, float(it.get("sy", 1.0)), float(meta["ref_bg_w"]))
            long_s = max(met["vis_w"], met["vis_h"])
            short_s = min(met["vis_w"], met["vis_h"])
            aspect = long_s / max(1.0, short_s)
            exp_d = expected_diag_px(real_cm, meta)
            exp_eq = exp_d * 0.64
            mass_ratio = met["eq_diam"] / max(1.0, exp_eq)
            if met["dens"] >= 0.72 and aspect <= 1.35 and mass_ratio > 1.20:
                prev = chubby_rows.get(ik)
                if not prev or mass_ratio > prev["mass_ratio"]:
                    rec_w, _, _, _, _, _, _, _ = recommend_w_pct(p, real_cm, float(it.get("sy", 1.0)), float(meta["ref_bg_w"]), meta)
                    chubby_rows[ik] = {
                        "img": ik,
                        "label": it.get("label", ik),
                        "cm": real_cm,
                        "w": w_val,
                        "rec_w": rec_w,
                        "eq": met["eq_diam"],
                        "exp_eq": exp_eq,
                        "dens": met["dens"],
                        "mass_ratio": mass_ratio,
                        "lid": lid,
                    }

    print(f"\n[2] 全局高实心块体量膨胀排行 (CHUBBY+: dens>=72%, aspect<=1.35, eq/期望eq > 1.20x, 共 {len(chubby_rows)} 种)")
    for r in sorted(chubby_rows.values(), key=lambda x: -x["mass_ratio"])[:top_n]:
        pct = (r["mass_ratio"] - 1.0) * 100.0
        print(
            f"  ! {r['img']:<22} {r['label']:<8} {r['cm']:3.0f}cm | w={r['w']:4.2f}% -> 建议{r['rec_w']:.1f}% | "
            f"eq={r['eq']:5.1f}/{r['exp_eq']:4.1f} ({pct:+5.1f}%) d={int(r['dens']*100)}% (例:L{r['lid']})"
        )

    drift_list = []
    for ik, w_map in w_by_sprite.items():
        if len(w_map) < 2:
            continue
        ws = sorted(w_map.keys())
        drift = (ws[-1] - ws[0]) / max(0.1, ws[0]) * 100.0
        if drift > 12.0:
            detail = ", ".join(f"{w:g}%(L{'/'.join(str(x) for x in sorted(set(ls))[:4])})" for w, ls in sorted(w_map.items()))
            rec_str = ""
            src_rel = assets_src.get(ik, "").split("?")[0]
            p_ik = ROOT_DIR / src_rel if src_rel else None
            rcm, _ = resolve_real_cm(ik, reg, assets_src)
            if p_ik and p_ik.exists() and rcm is not None:
                rw, _, _, _, _, _, _, _ = recommend_w_pct(p_ik, rcm, 1.0, float(meta["ref_bg_w"]), meta)
                rec_str = f" -> 推荐统一 {rw:.1f}%"
            drift_list.append((drift, ik, detail, rec_str))
    print(f"\n[3] 全局跨关 w% 漂移 (>12%, L3-L84 宽画布, 共 {len(drift_list)} 种)")
    for drift, ik, detail, rec_str in sorted(drift_list, key=lambda x: -x[0])[:top_n]:
        print(f"  ! {ik:<24} 漂移 {drift:5.1f}% | {detail}{rec_str}")
    print("=" * 84)
    return 0


def main():
    ap = argparse.ArgumentParser(description="《万物归位》物理比例计算器、排排站尺子图与巡检工具 (v2.1)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_calc = sub.add_parser("calc", help="根据 real_cm 和透明底 PNG 反算推荐 w%")
    p_calc.add_argument("--cm", type=float, required=True)
    p_calc.add_argument("--png", required=True)
    p_calc.add_argument("--sy", type=float, default=1.0)
    p_calc.add_argument("--strict", action="store_true")

    p_nb = sub.add_parser("neighbors", help="查询 ±tol cm 范围内的已登记实物近邻，防止 real_cm 填偏")
    p_nb.add_argument("--cm", type=float, default=None)
    p_nb.add_argument("--sprite", default=None)
    p_nb.add_argument("--tol", type=float, default=2.0)

    p_spec = sub.add_parser("calc-spec", help="批量计算主题 spec 中所有新精灵的推荐 w%")
    p_spec.add_argument("spec")

    p_aud = sub.add_parser("audit", help="校验关卡物理尺度曲线、零大小倒挂与视觉体量")
    p_aud.add_argument("--levels", nargs="+", type=int, default=[])
    p_aud.add_argument("--all-new", action="store_true")
    p_aud.add_argument("--all", action="store_true", help="全量巡检第 1-84 关（零豁免）")
    p_aud.add_argument("--gate-mode", action="store_true", help="按当前验收门禁口径运行（保留老关豁免）")

    p_lin = sub.add_parser("lineup", help="生成单行不折行 1:1 原比例排排站尺子图（含左置全局标尺）")
    p_lin.add_argument("--levels", nargs="+", type=int, required=True)
    p_lin.add_argument("--out", required=True)
    p_lin.add_argument("--sort", choices=["diag", "eq"], default="diag")

    p_ta = sub.add_parser("theme-audit", help="按主题执行全量五档锚点、常识不等式、实体体量与 1:1 排排站巡检")
    p_ta.add_argument("--theme", type=int, default=None, help="主题序号 (例如 14 表示 L79-L84)")
    p_ta.add_argument("--levels", nargs="+", type=int, default=[], help="自定义关卡列表")
    p_ta.add_argument("--out", default=None, help="输出全主题 1:1 排排站 PNG 目录")
    p_ta.add_argument("--per-level", action="store_true", help="同时为该主题每一关输出单行不折行 1:1 尺子图")

    p_ra = sub.add_parser("registry-audit", help="全库尺寸表自检：语义偏离、高实心块体量膨胀、跨关 w% 漂移")
    p_ra.add_argument("--top", type=int, default=20, help="每类最多展示条数")

    args = ap.parse_args()
    if args.cmd == "calc":
        return cmd_calc(args)
    if args.cmd == "neighbors":
        return cmd_neighbors(args)
    if args.cmd == "calc-spec":
        return cmd_calc_spec(args)
    if args.cmd == "audit":
        return cmd_audit(args)
    if args.cmd == "lineup":
        return cmd_lineup(args)
    if args.cmd == "theme-audit":
        return cmd_theme_audit(args)
    if args.cmd == "registry-audit":
        return cmd_registry_audit(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
