#!/usr/bin/env python3
"""
Process raw Theme #9 (market / L49-L54) assets from raw_theme9/:
  - 6 wide BGs -> assets/bg/mkt_*_wide.jpg (1376x688)
  - 1 single 4x3 pure-white sprite sheet (raw_theme9/mkt_sprites_sheet.jpg/.png)
    -> sliced into 12 clean 256x256 RGBA PNGs in assets/sprites/mkt_*.png
    (also supports individual files if present), with interior hollow-hole white removal
    for ring/handle items and Gate 7 connected-component debris cleanup.
"""
import os
from collections import deque
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW_DIR = os.path.join(ROOT, "raw_theme9")
BG_DIR = os.path.join(ROOT, "assets", "bg")
SP_DIR = os.path.join(ROOT, "assets", "sprites")

BG_NAMES = [
    "mkt_bakery_wide", "mkt_flower_wide", "mkt_vinyl_wide",
    "mkt_boutique_wide", "mkt_farmers_wide", "mkt_post_wide",
]
SP_ORDER = [
    "mkt_cake", "mkt_coffee", "mkt_flower", "mkt_plant",
    "mkt_record", "mkt_lamp", "mkt_perfume", "mkt_belt",
    "mkt_bread", "mkt_honey", "mkt_letter", "mkt_package",
]
# Items with closed hollow interior holes (e.g., cup handle, belt buckle)
HOLLOW_HOLE_ITEMS = {"mkt_coffee", "mkt_belt"}


def find_raw(name):
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        p = os.path.join(RAW_DIR, name + ext)
        if os.path.exists(p):
            return p
    return None


def prep_bg(src_path, dst_path, tw=1376, th=688, inset=0.0):
    im = Image.open(src_path).convert("RGB")
    w, h = im.size
    if inset > 0:
        dx, dy = int(w * inset), int(h * inset)
        im = im.crop((dx, dy, w - dx, h - dy))
        w, h = im.size
    target_ar = tw / th
    cur_ar = w / h
    if cur_ar > target_ar:
        nw = int(h * target_ar)
        x0 = (w - nw) // 2
        im = im.crop((x0, 0, x0 + nw, h))
    else:
        nh = int(w / target_ar)
        y0 = (h - nh) // 2
        im = im.crop((0, y0, w, y0 + nh))
    im = im.resize((tw, th), Image.Resampling.LANCZOS)
    im.save(dst_path, "JPEG", quality=90, optimize=True)
    print(f"[BG] {os.path.basename(dst_path)} ({tw}x{th}, {os.path.getsize(dst_path)//1024} KB)")


def is_white_bg(r, g, b):
    return r >= 238 and g >= 238 and b >= 238 and (max(r, g, b) - min(r, g, b)) <= 16


def clean_sprite_image(im, dst_path, hollow_holes=False, size=256):
    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()

    # 1. Flood-fill pure white from all 4 borders
    visited = bytearray(w * h)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            r, g, b, a = px[x, y]
            if a < 10 or is_white_bg(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            r, g, b, a = px[x, y]
            if a < 10 or is_white_bg(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))
    while q:
        x, y = q.popleft()
        px[x, y] = (0, 0, 0, 0)
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not visited[idx]:
                    r, g, b, a = px[nx, ny]
                    if a < 10 or is_white_bg(r, g, b):
                        visited[idx] = 1
                        q.append((nx, ny))

    # 2. Optional closed pure-white interior hole removal (cup handle, belt buckle)
    if hollow_holes:
        hvis = bytearray(w * h)
        for y in range(h):
            for x in range(w):
                idx = y * w + x
                if hvis[idx] or px[x, y][3] < 20:
                    continue
                r, g, b, _ = px[x, y]
                if r >= 246 and g >= 246 and b >= 246 and (max(r, g, b) - min(r, g, b)) <= 8:
                    cells = []
                    dq = deque([(x, y)])
                    hvis[idx] = 1
                    while dq:
                        cx, cy = dq.popleft()
                        cells.append((cx, cy))
                        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                            if 0 <= nx < w and 0 <= ny < h:
                                nidx = ny * w + nx
                                if not hvis[nidx] and px[nx, ny][3] >= 20:
                                    nr, ng, nb, _ = px[nx, ny]
                                    if nr >= 244 and ng >= 244 and nb >= 244 and (max(nr, ng, nb) - min(nr, ng, nb)) <= 10:
                                        hvis[nidx] = 1
                                        dq.append((nx, ny))
                    if len(cells) >= 25:
                        for cx, cy in cells:
                            px[cx, cy] = (0, 0, 0, 0)

    # 3. Remove tiny stray alpha islands (Gate 7 zero floating debris)
    comp_id = [-1] * (w * h)
    comps = []
    for y in range(h):
        for x in range(w):
            idx = y * w + x
            if comp_id[idx] != -1 or px[x, y][3] < 20:
                continue
            cid = len(comps)
            cells = []
            dq = deque([(x, y)])
            comp_id[idx] = cid
            while dq:
                cx, cy = dq.popleft()
                cells.append((cx, cy))
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < w and 0 <= ny < h:
                        nidx = ny * w + nx
                        if comp_id[nidx] == -1 and px[nx, ny][3] >= 20:
                            comp_id[nidx] = cid
                            dq.append((nx, ny))
            comps.append(cells)
    if comps:
        max_sz = max(len(c) for c in comps)
        min_keep = max(40, int(max_sz * 0.005))
        for cells in comps:
            if len(cells) < min_keep:
                for cx, cy in cells:
                    px[cx, cy] = (0, 0, 0, 0)

    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)
    bw, bh = im.size
    pad = int(size * 0.06)
    avail = size - pad * 2
    scale = min(avail / max(1, bw), avail / max(1, bh))
    nw, nh = max(1, int(round(bw * scale))), max(1, int(round(bh * scale)))
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.paste(im, ((size - nw) // 2, (size - nh) // 2), im)
    canvas.save(dst_path, "PNG", optimize=True)
    print(f"[SP] {os.path.basename(dst_path)} ({size}x{size}, {os.path.getsize(dst_path)//1024} KB)")


def main():
    os.makedirs(RAW_DIR, exist_ok=True)
    os.makedirs(BG_DIR, exist_ok=True)
    os.makedirs(SP_DIR, exist_ok=True)

    bg_ok = sp_ok = 0
    for name in BG_NAMES:
        p = find_raw(name)
        if p:
            inset = 0.03 if name == "mkt_post_wide" else 0.0
            prep_bg(p, os.path.join(BG_DIR, name + ".jpg"), inset=inset)
            bg_ok += 1

    sheet_path = find_raw("mkt_sprites_sheet")
    if sheet_path:
        sheet = Image.open(sheet_path).convert("RGBA")
        sw, sh = sheet.size
        cw, ch = sw / 4.0, sh / 3.0
        for idx, name in enumerate(SP_ORDER):
            r, c = divmod(idx, 4)
            cell = sheet.crop((int(c * cw), int(r * ch), int((c + 1) * cw), int((r + 1) * ch)))
            clean_sprite_image(cell, os.path.join(SP_DIR, name + ".png"), hollow_holes=(name in HOLLOW_HOLE_ITEMS))
            sp_ok += 1
    else:
        for name in SP_NAMES if False else SP_ORDER:
            p = find_raw(name)
            if p:
                clean_sprite_image(Image.open(p), os.path.join(SP_DIR, name + ".png"), hollow_holes=(name in HOLLOW_HOLE_ITEMS))
                sp_ok += 1

    print(f"Done: {bg_ok}/6 BGs, {sp_ok}/12 sprites processed.")


if __name__ == "__main__":
    main()
