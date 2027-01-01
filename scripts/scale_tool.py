#!/usr/bin/env python3
"""
《万物归位》物理比例（real_cm -> w%）唯一计算器、1:1 排排站尺子图与巡检工具。

用法：
  python3 scripts/scale_tool.py calc --cm 22 --png assets/sprites/ws_dough.png [--sy 1.0]
  python3 scripts/scale_tool.py calc-spec scripts/theme14_spec.json
  python3 scripts/scale_tool.py audit --levels 67 68 ...   # 或 --all-new (L67+)
  python3 scripts/scale_tool.py lineup --levels 75 78 --out /tmp/scale_lineups
"""

import argparse
import json
import math
import os
import sys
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
    m = meta or DEFAULT_META
    return float(m["a"]) * (float(real_cm) ** float(m["gamma"]))


def _opaque_bbox(im):
    """Compute tight visible bbox with alpha > 16."""
    rgba = im.convert("RGBA")
    a = rgba.split()[3]
    mask = a.point(lambda v: 255 if v > 16 else 0)
    return mask.getbbox() or (0, 0, rgba.width, rgba.height)


def measure_sprite_vis_box(png_path, w_pct, sy=1.0, bg_w=1376.0):
    with Image.open(png_path) as im:
        iw, ih = im.size
        bb = _opaque_bbox(im)
    fill_w = (bb[2] - bb[0]) / max(1.0, float(iw))
    fill_h = (bb[3] - bb[1]) / max(1.0, float(ih))
    pw = (float(w_pct) / 100.0) * float(bg_w)
    ph = pw * (ih / max(1.0, float(iw))) * float(sy)
    vis_w = pw * fill_w
    vis_h = ph * fill_h
    vis_diag = math.hypot(vis_w, vis_h)
    return vis_w, vis_h, vis_diag, fill_w, fill_h


def recommend_w_pct(png_path, real_cm, sy=1.0, bg_w=1376.0, meta=None):
    """Compute exact w% so rendered visible diagonal hits expected_diag_px(real_cm)."""
    m = meta or DEFAULT_META
    target_diag = expected_diag_px(real_cm, m)
    with Image.open(png_path) as im:
        iw, ih = im.size
        bb = _opaque_bbox(im)
    fill_w = (bb[2] - bb[0]) / max(1.0, float(iw))
    fill_h = (bb[3] - bb[1]) / max(1.0, float(ih))
    unit_w = float(bg_w) / 100.0
    unit_h = unit_w * (ih / max(1.0, float(iw))) * float(sy)
    diag_per_w = math.hypot(unit_w * fill_w, unit_h * fill_h)
    raw_w = target_diag / max(1e-6, diag_per_w)
    # Slender-item guard: prevent tall/wide items (aspect > 1.65) from overshooting compact peers in max visual side
    long_per_w = max(unit_w * fill_w, unit_h * fill_h)
    short_per_w = min(unit_w * fill_w, unit_h * fill_h)
    aspect = long_per_w / max(1e-6, short_per_w)
    if aspect > 1.65:
        cap_w = (target_diag * 0.80) / max(1e-6, long_per_w)
        min_click_w = float(m["min_short_side_px"]) / max(1e-6, short_per_w)
        raw_w = min(raw_w, max(cap_w, min_click_w))
    clamped_w = round(max(2.6, min(8.8, raw_w)), 1)
    vis_w = clamped_w * unit_w * fill_w
    vis_h = clamped_w * unit_h * fill_h
    vis_diag = math.hypot(vis_w, vis_h)

    warns = []
    if float(real_cm) < float(m["min_cm"]):
        warns.append(f"real_cm={real_cm} < {m['min_cm']:.0f}cm (过小，建议改画成碟/成盒/成板成组造型 >=10cm)")
    if float(real_cm) > float(m["max_cm"]):
        warns.append(f"real_cm={real_cm} > {m['max_cm']:.0f}cm (过大，建议改为桌面迷你/折叠款 <=42cm 或画进底图地标)")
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


def analyze_level_scale(lv, assets_src, registry):
    """Return (rows, missing, inversions, curve_errors) for a single level."""
    meta = registry["_meta"]
    lid = int(lv["id"])
    tol = float(meta["curve_tol_new"] if lid >= 79 else meta["curve_tol_legacy_t12_t13"])
    inv_ratio = float(meta["inversion_cm_ratio"])
    ref_w = float(meta["ref_bg_w"])

    seen = {}
    for it in lv["items"]:
        ik = it["img"]
        if it.get("hookX") is not None or it.get("edgeX") is not None or ik.startswith("draped_edge_") or "_hung" in ik:
            continue
        if ik in seen:
            continue
        src_rel = assets_src.get(ik, "").split("?")[0]
        p = ROOT_DIR / src_rel
        if not p.exists():
            continue
        sy = float(it.get("sy", 1.0))
        vis_w, vis_h, vis_diag, fill_w, fill_h = measure_sprite_vis_box(p, it["w"], sy, ref_w)
        real_cm, base_k = resolve_real_cm(ik, registry, assets_src)
        exp_d = expected_diag_px(real_cm, meta) if real_cm is not None else None
        diff_pct = ((vis_diag - exp_d) / exp_d * 100.0) if exp_d else None
        seen[ik] = {
            "img": ik,
            "base": base_k,
            "label": it.get("label", ik),
            "w": float(it["w"]),
            "sy": sy,
            "png": p,
            "vis_w": vis_w,
            "vis_h": vis_h,
            "vis_diag": vis_diag,
            "fill_w": fill_w,
            "fill_h": fill_h,
            "real_cm": real_cm,
            "exp_diag": exp_d,
            "diff_pct": diff_pct,
            "flag": None,
        }

    rows = sorted(seen.values(), key=lambda r: -r["vis_diag"])
    missing = [r["img"] for r in rows if r["real_cm"] is None]

    # Curve check (plus slender-item max-side guard for L79+)
    curve_errors = []
    for r in rows:
        if r["diff_pct"] is not None and abs(r["diff_pct"]) > tol * 100.0:
            r["flag"] = f"CURVE {r['diff_pct']:+.0f}%"
            curve_errors.append(
                f"L{lid}:{r['img']}({r['label']},{r['real_cm']:.0f}cm,实测{r['vis_diag']:.0f}px vs 曲线{r['exp_diag']:.0f}px,{r['diff_pct']:+.1f}%)"
            )
        elif lid >= 67 and r["exp_diag"] is not None:
            _long = max(r["vis_w"], r["vis_h"])
            _short = min(r["vis_w"], r["vis_h"])
            _is_tall_slender = (r["vis_h"] / max(1.0, r["vis_w"])) > 1.65
            _is_extreme_slender = (_long / max(1.0, _short)) > 2.15
            if _short > 28.0 and (_is_tall_slender or _is_extreme_slender) and _long > r["exp_diag"] * 0.90:
                r["flag"] = "SLENDER+"
                curve_errors.append(
                    f"L{lid}:{r['img']}({r['label']},{r['real_cm']:.0f}cm,细长件长边{_long:.0f}px > 曲线上限{r['exp_diag']*0.90:.0f}px)"
                )

    # Inversion check: if real_cm(A) >= 1.35 * real_cm(B), require vis_diag(A) > vis_diag(B)
    inversions = []
    with_cm = [r for r in rows if r["real_cm"] is not None]
    for i in range(len(with_cm)):
        for j in range(len(with_cm)):
            if i == j:
                continue
            a, b = with_cm[i], with_cm[j]
            if a["real_cm"] >= inv_ratio * b["real_cm"] and a["vis_diag"] <= b["vis_diag"]:
                a["flag"] = a["flag"] or "INVERT!"
                b["flag"] = b["flag"] or "INVERT!"
                inversions.append(
                    f"L{lid}:{a['label']}({a['img']},{a['real_cm']:.0f}cm,{a['vis_diag']:.0f}px)<={b['label']}({b['img']},{b['real_cm']:.0f}cm,{b['vis_diag']:.0f}px)"
                )

    return rows, missing, inversions, curve_errors


def cmd_calc(args):
    reg = load_scale_registry()
    png = Path(args.png)
    if not png.is_absolute():
        png = ROOT_DIR / png
    if not png.exists():
        print(f"[ERR] PNG not found: {png}", file=sys.stderr)
        return 1
    w, vw, vh, vd, td, fw, fh, warns = recommend_w_pct(png, args.cm, args.sy, reg["_meta"]["ref_bg_w"], reg["_meta"])
    print(f"PNG: {png.name} | real_cm={args.cm:g}cm | sy={args.sy:g} | opaque_fill={fw:.2f}x{fh:.2f}")
    print(f"  => Recommended w% = {w:.1f}% (1376px 实测: {vw:.1f}×{vh:.1f}px, diag={vd:.1f}px, 曲线目标={td:.1f}px)")
    for wn in warns:
        print(f"  [WARN] {wn}")
    return 1 if any(args.strict and ("<" in wn or ">" in wn) for wn in warns) else 0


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
        rows.append((cm, sk, w, vw, vh, vd, td, warns))

    print(f"=== Physical Size Ladder for {sp_path.name} (1376px canvas) ===")
    for cm, sk, w, vw, vh, vd, td, warns in sorted(rows, key=lambda x: -x[0]):
        flag = "  [WARN: " + "; ".join(warns) + "]" if warns else ""
        print(f"  {sk:24s} | {cm:4.0f}cm | w={w:4.1f}% | {vw:5.1f}×{vh:5.1f}px (diag={vd:5.1f}px, target={td:5.1f}px){flag}")
    return 0


def cmd_audit(args):
    reg = load_scale_registry()
    data = _load_game_data()
    levels = {int(k): v for k, v in data["LEVELS"].items()}
    if args.all_new:
        lids = sorted(lid for lid in levels if lid >= 67)
    else:
        lids = args.levels

    tot_miss, tot_inv, tot_curve = 0, 0, 0
    for lid in lids:
        if lid not in levels:
            print(f"[SKIP] L{lid} not found")
            continue
        rows, miss, inv, curve = analyze_level_scale(levels[lid], data["ASSETS_SRC"], reg)
        tot_miss += len(miss)
        tot_inv += len(inv)
        tot_curve += len(curve)
        status = "PASS" if not (inv or curve or (lid >= 79 and miss)) else "FAIL"
        print(f"[{status}] L{lid} {levels[lid]['title']}: {len(rows)} sprites | miss={len(miss)} inv={len(inv)} curve={len(curve)}")
        if miss:
            print(f"    missing real_cm: {', '.join(miss)}")
        for x in inv:
            print(f"    INVERSION: {x}")
        for x in curve:
            print(f"    CURVE: {x}")
    return 1 if (tot_inv or tot_curve) else 0


def cmd_lineup(args):
    reg = load_scale_registry()
    data = _load_game_data()
    levels = {int(k): v for k, v in data["LEVELS"].items()}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    f_title = _load_font(20)
    f_lbl = _load_font(12)
    f_sm = _load_font(10)

    for lid in args.levels:
        lv = levels[lid]
        rows, miss, inv, curve = analyze_level_scale(lv, data["ASSETS_SRC"], reg)
        # Render unique base sprites (keep distinct color variants? keep 1 per base if >22 sprites so image stays readable!)
        display_rows = []
        seen_base = set()
        for r in rows:
            bk = r["base"] or r["img"]
            if len(rows) > 22 and bk in seen_base and not r["flag"]:
                continue
            seen_base.add(bk)
            display_rows.append(r)

        # Layout metrics: exact 1:1 rendered pixel scale at 1376px wide
        gap = 18
        pad_x = 46
        baseline_y = 212
        top_pad = 58
        total_w = max(920, pad_x * 2 + sum(max(102, int(round(r["vis_w"])) + gap) for r in display_rows))
        total_h = baseline_y + 92

        canvas = Image.new("RGB", (total_w, total_h), (0xF6, 0xF1, 0xE8))
        draw = ImageDraw.Draw(canvas)

        # Header
        status_txt = f"PASS · 0 倒挂 / 0 超差" if not (inv or curve) else f"WARN · 倒挂={len(inv)} 超差={len(curve)}"
        draw.text((20, 14), f"L{lid} 《{lv['title']}》 1:1 真实物理尺寸排排站尺子图（1376px 画幅原比例） · {status_txt}", fill=(0x2D, 0x1D, 0x16), font=f_title)
        draw.text((20, 40), "虚线高度标尺：25px (最小可点红线) / 50px / 100px / 130px（XL大件参考） · 从大到小排列", fill=(0x7A, 0x5A, 0x3A), font=f_sm)

        # Height ruler lines
        for px_h, col in [(25, (0xDC, 0x26, 0x26)), (50, (0xB4, 0x9C, 0x7A)), (100, (0x7E, 0x62, 0x42)), (130, (0x25, 0x63, 0xEB))]:
            ry = baseline_y - px_h
            for xx in range(pad_x - 8, total_w - 16, 12):
                draw.line([(xx, ry), (min(total_w - 16, xx + 6), ry)], fill=col, width=1)
            draw.text((8, ry - 7), f"{px_h}", fill=col, font=f_sm)

        # Solid floor baseline
        draw.line([(pad_x - 12, baseline_y), (total_w - 16, baseline_y)], fill=(0x4A, 0x35, 0x25), width=2)

        cur_x = pad_x
        for r in display_rows:
            cell_w = max(102, int(round(r["vis_w"])) + gap)
            with Image.open(r["png"]).convert("RGBA") as im:
                bb = _opaque_bbox(im)
                crop = im.crop(bb)
                tw = max(1, int(round(r["vis_w"])))
                th = max(1, int(round(r["vis_h"])))
                sp = crop.resize((tw, th), Image.Resampling.LANCZOS)
            px_x = cur_x + (cell_w - tw) // 2
            px_y = baseline_y - th
            canvas.paste(sp, (px_x, px_y), sp)

            cx = cur_x + cell_w // 2
            if r["flag"]:
                draw.rectangle([cur_x + 4, baseline_y + 4, cur_x + cell_w - 4, total_h - 10], outline=(0xDC, 0x26, 0x26), width=2)
                draw.text((cx - 24, px_y - 16), r["flag"], fill=(0xDC, 0x26, 0x26), font=f_sm)

            lbl = r["label"][:6]
            draw.text((cur_x + 6, baseline_y + 10), lbl, fill=(0x2D, 0x1D, 0x16), font=f_lbl)
            cm_str = f"{r['real_cm']:.0f}cm" if r["real_cm"] is not None else "?cm"
            draw.text((cur_x + 6, baseline_y + 28), f"{cm_str} · w={r['w']:g}%", fill=(0x5C, 0x43, 0x2C), font=f_sm)
            draw.text((cur_x + 6, baseline_y + 44), f"{r['vis_w']:.0f}×{r['vis_h']:.0f}px", fill=(0x7A, 0x5A, 0x3A), font=f_sm)
            diff_str = f"diag {r['vis_diag']:.0f} ({r['diff_pct']:+.0f}%)" if r["diff_pct"] is not None else f"diag {r['vis_diag']:.0f}"
            dcol = (0x04, 0x78, 0x57) if (r["diff_pct"] is not None and abs(r["diff_pct"]) <= 22) else (0xB4, 0x53, 0x09)
            draw.text((cur_x + 6, baseline_y + 59), diff_str, fill=dcol, font=f_sm)
            cur_x += cell_w

        out_path = out_dir / f"lineup_l{lid}.png"
        canvas.save(out_path, format="PNG")
        print(f"[OK] Saved 1:1 lineup -> {out_path} ({len(display_rows)} sprites, {total_w}×{total_h})")
    return 0


def main():
    ap = argparse.ArgumentParser(description="《万物归位》物理比例计算器、排排站尺子图与巡检工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_calc = sub.add_parser("calc", help="根据 real_cm 和透明底 PNG 反算推荐 w%")
    p_calc.add_argument("--cm", type=float, required=True)
    p_calc.add_argument("--png", required=True)
    p_calc.add_argument("--sy", type=float, default=1.0)
    p_calc.add_argument("--strict", action="store_true")

    p_spec = sub.add_parser("calc-spec", help="批量计算主题 spec 中所有新精灵的推荐 w%")
    p_spec.add_argument("spec")

    p_aud = sub.add_parser("audit", help="校验关卡物理尺度曲线与零大小倒挂")
    p_aud.add_argument("--levels", nargs="+", type=int, default=[])
    p_aud.add_argument("--all-new", action="store_true")

    p_lin = sub.add_parser("lineup", help="生成 1:1 原比例排排站尺子图")
    p_lin.add_argument("--levels", nargs="+", type=int, required=True)
    p_lin.add_argument("--out", required=True)

    args = ap.parse_args()
    if args.cmd == "calc":
        return cmd_calc(args)
    if args.cmd == "calc-spec":
        return cmd_calc_spec(args)
    if args.cmd == "audit":
        return cmd_audit(args)
    if args.cmd == "lineup":
        return cmd_lineup(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
