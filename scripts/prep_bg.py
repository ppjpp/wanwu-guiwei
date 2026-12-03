#!/usr/bin/env python3
"""
One-shot background preparation CLI for Wanwu Guiwei (v5.6+):
  1. Crop & resize raw AI background cleanly to standard 1376x688 (AR = 2.00)
  2. Optional style preset:
       - none : keep original colors
       - l25  : airy pastel brightness + crisp espresso-brown linework (matches L25 water_wave_wide)
       - l37  : rich warm storybook honey-wood grading (matches L37 adv_ship_wide)
  3. Print quantified V / S / hi(>88%) / lo(<35%) QA stats
  4. Optional 0..100% coordinate grid overlay output for surface_grounding.py

Examples:
  python3 scripts/prep_bg.py raw_toyshop/bg_new.jpg assets/bg/new_wide.jpg --crop top --style l25 --grid-out /tmp/new_grid.jpg
  python3 scripts/prep_bg.py assets/bg/toyshop_arcade_wide.jpg assets/bg/toyshop_arcade_wide.jpg --style l25 --backup
"""
import argparse, os, shutil
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter


def calc_stats(im):
    px = list(im.convert('RGB').getdata())
    vs, ss = [], []
    for r, g, b in px[::4]:
        rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
        mx = max(rf, gf, bf)
        mn = min(rf, gf, bf)
        vs.append(mx)
        ss.append((mx - mn) / mx if mx > 0 else 0.0)
    vs.sort()
    n = len(vs)
    hi88 = sum(1 for v in vs if v > 0.88) / n * 100.0
    lo35 = sum(1 for v in vs if v < 0.35) / n * 100.0
    return {
        'v_avg': sum(vs) / n * 100.0,
        'p10': vs[n // 10] * 100.0,
        'p50': vs[n // 2] * 100.0,
        's_avg': sum(ss) / n * 100.0,
        'hi88': hi88,
        'lo35': lo35,
    }


def crop_to_2_to_1(im, mode='top', target_w=1376, target_h=688):
    w, h = im.size
    desired_h = int(round(w / 2.0))
    if h > desired_h:
        if mode == 'top':
            top = 0
        elif mode == 'bottom':
            top = h - desired_h
        else:
            top = (h - desired_h) // 2
        im = im.crop((0, top, w, top + desired_h))
    elif h < desired_h:
        desired_w = int(round(h * 2.0))
        left = max(0, (w - desired_w) // 2)
        im = im.crop((left, 0, left + desired_w, h))
    if im.size != (target_w, target_h):
        im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return im


def apply_style_l25(im):
    """Airy bright surfaces + crisp espresso-brown linework matching L25."""
    rgb = im.convert('RGB')
    blurred = rgb.filter(ImageFilter.BoxBlur(2))
    src_px = rgb.load()
    blr_px = blurred.load()
    w, h = rgb.size
    out = Image.new('RGB', (w, h))
    out_px = out.load()

    def curve(c):
        x_n = c / 255.0
        if x_n < 0.72:
            y_n = (x_n / 0.72) ** 1.38 * 0.68
        else:
            y_n = 0.68 + ((x_n - 0.72) / 0.28) ** 0.96 * 0.29
        return y_n * 255.0

    for y in range(h):
        for x in range(w):
            r, g, b = src_px[x, y]
            br, bg, bb = blr_px[x, y]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            blum = 0.299 * br + 0.587 * bg + 0.114 * bb
            diff = blum - lum
            nr, ng, nb = curve(r), curve(g), curve(b)
            if diff > 7.5:
                strength = min(1.0, (diff - 7.5) / 28.0)
                k = strength * 0.68
                nr = nr * (1.0 - k) + 60.0 * k
                ng = ng * (1.0 - k) + 35.0 * k
                nb = nb * (1.0 - k) + 21.0 * k
            out_px[x, y] = (
                max(0, min(255, int(round(nr)))),
                max(0, min(255, int(round(ng)))),
                max(0, min(255, int(round(nb)))),
            )
    return ImageEnhance.Color(out).enhance(0.92)


def apply_style_l37(im):
    """Rich warm storybook wood depth matching L37."""
    rgb = im.convert('RGB')
    r_ch, g_ch, b_ch = rgb.split()

    def make_lut(gamma, max_out):
        return [max(0, min(255, int(round(((i / 255.0) ** gamma) * max_out)))) for i in range(256)]

    out = Image.merge('RGB', (
        r_ch.point(make_lut(1.12, 224)),
        g_ch.point(make_lut(1.18, 208)),
        b_ch.point(make_lut(1.25, 186)),
    ))
    out = ImageEnhance.Color(out).enhance(1.08)
    out = ImageEnhance.Contrast(out).enhance(1.07)
    return out


def save_grid(im, grid_path):
    g = im.copy()
    draw = ImageDraw.Draw(g)
    w, h = g.size
    for pct in range(5, 100, 5):
        x = int(round(w * pct / 100.0))
        y = int(round(h * pct / 100.0))
        color = (0, 210, 255) if pct % 10 == 0 else (255, 220, 80)
        draw.line([(x, 0), (x, h)], fill=color, width=2 if pct % 10 == 0 else 1)
        draw.line([(0, y), (w, y)], fill=color, width=2 if pct % 10 == 0 else 1)
        if pct % 10 == 0:
            draw.rectangle([x + 2, 2, x + 24, 16], fill=(20, 20, 20))
            draw.text((x + 4, 3), str(pct), fill=(255, 255, 255))
            draw.rectangle([2, y + 2, 24, y + 16], fill=(20, 20, 20))
            draw.text((4, y + 3), str(pct), fill=(255, 255, 255))
    os.makedirs(os.path.dirname(os.path.abspath(grid_path)), exist_ok=True)
    g.save(grid_path, quality=88)


def main():
    ap = argparse.ArgumentParser(description='Prepare a 1376x688 Wanwu Guiwei background image.')
    ap.add_argument('src', help='Source image path')
    ap.add_argument('dst', help='Output JPG path (e.g., assets/bg/new_wide.jpg)')
    ap.add_argument('--crop', choices=['top', 'center', 'bottom'], default='top', help='Vertical crop anchor (default: top)')
    ap.add_argument('--style', choices=['none', 'l25', 'l37'], default='none', help='Color/linework preset (default: none)')
    ap.add_argument('--grid-out', default='', help='Optional path to also write a 0..100%% coordinate grid JPG')
    ap.add_argument('--backup', action='store_true', help='Backup destination file as .bak.jpg before overwriting')
    ap.add_argument('--quality', type=int, default=92, help='Output JPEG quality (default: 92)')
    args = ap.parse_args()

    if args.backup and os.path.exists(args.dst):
        bak = os.path.splitext(args.dst)[0] + '.bak.jpg'
        if not os.path.exists(bak):
            shutil.copy2(args.dst, bak)
            print(f'[BAK] Saved original backup -> {bak}')

    im = Image.open(args.src).convert('RGB')
    st_before = calc_stats(im)
    print(f"[IN ] {args.src} ({im.width}x{im.height}) | V={st_before['v_avg']:.1f}% S={st_before['s_avg']:.1f}% hi>88%={st_before['hi88']:.1f}% lo<35%={st_before['lo35']:.1f}%")

    im = crop_to_2_to_1(im, mode=args.crop)
    if args.style == 'l25':
        im = apply_style_l25(im)
    elif args.style == 'l37':
        im = apply_style_l37(im)

    os.makedirs(os.path.dirname(os.path.abspath(args.dst)), exist_ok=True)
    im.save(args.dst, quality=args.quality)
    st_after = calc_stats(im)
    print(f"[OUT] {args.dst} ({im.width}x{im.height}, style={args.style}) | V={st_after['v_avg']:.1f}% S={st_after['s_avg']:.1f}% hi>88%={st_after['hi88']:.1f}% lo<35%={st_after['lo35']:.1f}%")

    if args.grid_out:
        save_grid(im, args.grid_out)
        print(f"[GRID] Wrote coordinate grid -> {args.grid_out}")


if __name__ == '__main__':
    main()
