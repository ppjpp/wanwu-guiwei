#!/usr/bin/env python3
"""
Generate offline 32x32 alpha hit/occlusion bitmasks (assets/sprite_masks.js)
for all non-background sprites registered in index.html (ASSETS_SRC).

Bit packing matches index.html runtime decoder:
  - 32x32 = 1024 pixels, row-major (y * 32 + x)
  - LSB-first within each byte: bit = (byte[i >> 3] >> (i & 7)) & 1
  - Alpha threshold > 20 -> opaque (1), else transparent (0)
  - 128 raw bytes -> standard Base64 string

Usage:
  python3 scripts/gen_sprite_masks.py           # Regenerate assets/sprite_masks.js
  python3 scripts/gen_sprite_masks.py --check   # Verify 1:1 coverage without writing
"""
import argparse
import base64
import json
import os
import re
import sys
from PIL import Image

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
INDEX_HTML = os.path.join(ROOT_DIR, "index.html")
OUT_JS = os.path.join(ROOT_DIR, "assets", "sprite_masks.js")
MASK_SIZE = 32
ALPHA_THRESHOLD = 20


def parse_sprite_assets(html_text):
    m_assets = re.search(r"const ASSETS_SRC\s*=\s*\{(.*?)\};", html_text, re.S)
    if not m_assets:
        raise RuntimeError("ASSETS_SRC not found in index.html")
    sprites = {}
    for m in re.finditer(r"(\w+):\s*'([^']+)'", m_assets.group(1)):
        key = m.group(1)
        rel = m.group(2).split("?")[0]
        if rel.startswith("assets/bg/"):
            continue
        sprites[key] = os.path.join(ROOT_DIR, rel)
    return sprites


def encode_sprite_mask(img_path, size=MASK_SIZE, threshold=ALPHA_THRESHOLD):
    with Image.open(img_path) as im:
        im = im.convert("RGBA").resize((size, size), Image.Resampling.BILINEAR)
        alpha = im.getchannel("A").tobytes()
    buf = bytearray((size * size + 7) // 8)
    for i, a in enumerate(alpha):
        if a > threshold:
            buf[i >> 3] |= (1 << (i & 7))
    return base64.b64encode(bytes(buf)).decode("ascii")


def parse_existing_masks(js_path):
    if not os.path.exists(js_path):
        return {}
    txt = open(js_path, encoding="utf-8").read()
    m = re.search(r"window\.SPRITE_MASKS\s*=\s*(\{.*\})\s*;", txt, re.S)
    if not m:
        return {}
    return json.loads(m.group(1))


def main():
    ap = argparse.ArgumentParser(description="Generate or verify assets/sprite_masks.js")
    ap.add_argument("--check", action="store_true", help="Verify 1:1 sprite<->mask coverage without writing")
    args = ap.parse_args()

    html = open(INDEX_HTML, encoding="utf-8").read()
    sprites = parse_sprite_assets(html)

    if args.check:
        existing = parse_existing_masks(OUT_JS)
        missing = sorted(set(sprites.keys()) - set(existing.keys()))
        orphans = sorted(set(existing.keys()) - set(sprites.keys()))
        if missing or orphans:
            if missing:
                print(f"[FAIL] Missing {len(missing)} sprite masks: {', '.join(missing[:10])}")
            if orphans:
                print(f"[FAIL] Found {len(orphans)} orphan masks not in ASSETS_SRC: {', '.join(orphans[:10])}")
            sys.exit(1)
        print(f"[PASS] sprite_masks.js 1:1 coverage verified ({len(sprites)} sprites)")
        return

    masks = {}
    for key in sorted(sprites.keys()):
        path = sprites[key]
        if not os.path.exists(path):
            raise FileNotFoundError(f"Missing sprite file for {key}: {path}")
        masks[key] = encode_sprite_mask(path)

    lines = [
        "// Auto-generated 32x32 alpha hit/occlusion bitmasks for 100% file:// & HTTPS parity",
        f"window.SPRITE_MASK_SIZE = {MASK_SIZE};",
        "window.SPRITE_MASKS = {",
    ]
    keys = list(masks.keys())
    for idx, k in enumerate(keys):
        comma = "," if idx < len(keys) - 1 else ""
        lines.append(f'  "{k}": "{masks[k]}"{comma}')
    lines.append("};")
    out_text = "\n".join(lines) + "\n"

    with open(OUT_JS, "w", encoding="utf-8") as f:
        f.write(out_text)
    print(f"[OK] Generated {OUT_JS}: {len(masks)} sprite masks ({len(out_text):,} bytes)")


if __name__ == "__main__":
    main()
