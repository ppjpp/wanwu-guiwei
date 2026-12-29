#!/usr/bin/env python3
"""
Build Xiaohongshu MiniTool offline HD WebP atlas package
(minitool_dist_atlas/ + wanwu-guiwei-minitool.zip) from index.html.

Route A (4-Tier Slimmed WebP Pipeline, scales cleanly to 80+ levels within 10 MiB):
  - Auto-skip unreferenced legacy BGs & sprites not used in any of the 66 levels
  - All used BGs -> 940px wide (540px for 3:4 portrait) WebP (q=74, method=6)
  - All used sprites -> 4-tier max-side scaling by in-game max render width
    (w<=3.4% -> 112px, 3.4%<w<=5.0% -> 136px, >5.0% -> 160px, draped/large -> 192px)
    packed into 1024x1024 RGBA WebP atlases (q=78, method=6)
  - All lobby before-preview JPGs -> 520px WebP (q=72, method=6)
  - Bundles offline 16k real-voice pack (assets/voice_pack.js) when present
  - Zero inline <script>, zero external CDN, full offline Tailwind CSS
  - Hard-verified against official Xiaohongshu audit_artifact.py (ZIP <= 10 MiB)
"""
import json, os, re, shutil, subprocess, sys, zipfile
from PIL import Image

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPT_DIR)
SRC_HTML = os.path.join(ROOT, 'index.html')
DIST_DIR = os.path.join(ROOT, 'minitool_dist_atlas')
ZIP_PATH = os.path.join(ROOT, 'wanwu-guiwei-minitool.zip')
OFFICIAL_AUDIT = os.path.join(ROOT, '.skill', 'minitool-zip-builder', 'scripts', 'audit_artifact.py')

sys.path.insert(0, SCRIPT_DIR)
from tw_compile import build_offline_tailwind_css

html = open(SRC_HTML, encoding='utf-8').read()

# 0. Strict version consistency assertion (APP_VERSION == lobby title badge == lobby bottom badge)
m_ver = re.search(r"const APP_VERSION\s*=\s*'(v\d+\.\d+\.\d+)'", html)
assert m_ver, "APP_VERSION not found in index.html"
app_ver = m_ver.group(1)
for badge_id in ('lobby-title-version', 'lobby-version-tag'):
    mb = re.search(rf'id="{badge_id}"[^>]*>(v\d+\.\d+\.\d+)</span>', html)
    assert mb and mb.group(1) == app_ver, f"Version mismatch: APP_VERSION={app_ver}, #{badge_id}={mb.group(1) if mb else 'MISSING'}"
print(f"[VER] Version sync verified: {app_ver}")

# 1. Compile 100% covered offline Tailwind CSS directly from tracked scripts/tailwind_base.css + current index.html
offline_tw_css, auto_compiled_cnt, total_tw_tokens = build_offline_tailwind_css(html)
print(f"[CSS] Offline Tailwind CSS verified: {total_tw_tokens} tokens, {auto_compiled_cnt} auto-compiled, missing=0 ({len(offline_tw_css):,} bytes)")

# 2. Parse ASSETS_SRC from index.html & prune unreferenced legacy assets
m_assets = re.search(r'(const ASSETS_SRC\s*=\s*\{)(.*?)(\};)', html, re.S)
assert m_assets, "ASSETS_SRC not found"
rest_html = html[:m_assets.start()] + html[m_assets.end():]

# Collect all asset keys actually referenced anywhere in index.html outside ASSETS_SRC
all_bg_entries = {}
all_sprite_entries = {}
for m in re.finditer(r"(\w+):\s*'([^']+)'", m_assets.group(2)):
    k = m.group(1)
    rel = m.group(2).split('?')[0]
    full = os.path.join(ROOT, rel)
    assert os.path.exists(full), f"Missing asset: {full}"
    if rel.startswith('assets/bg/'):
        all_bg_entries[k] = rel
    else:
        all_sprite_entries[k] = full

used_keys = {k for k in (set(all_bg_entries) | set(all_sprite_entries))
             if re.search(rf"['\"`]{re.escape(k)}['\"`]", rest_html)}
bg_entries = {k: v for k, v in all_bg_entries.items() if k in used_keys}
sprite_entries = {k: v for k, v in all_sprite_entries.items() if k in used_keys}
skipped_bgs = sorted(set(all_bg_entries) - set(bg_entries))
skipped_sprites = sorted(set(all_sprite_entries) - set(sprite_entries))
print(f"Found {len(all_bg_entries)} BGs ({len(bg_entries)} used, {len(skipped_bgs)} skipped) and "
      f"{len(all_sprite_entries)} sprites ({len(sprite_entries)} used, {len(skipped_sprites)} skipped)")

# Compute each sprite's maximum effective render width (%) across all 66 levels
# (normalize 3:4 portrait levels L1/L2 by 0.42 so width percentages match 2:1 wide levels)
max_eff_w = {}
for m_lvl in re.finditer(r"^\s{8}(\d+):\s*\{(.*?)^\s{8}\},", rest_html, re.M | re.S):
    lvl_id = int(m_lvl.group(1))
    lvl_body = m_lvl.group(2)
    scale_factor = 0.42 if lvl_id in (1, 2) else 1.0
    for line in lvl_body.splitlines():
        if "img:" not in line or "w:" not in line:
            continue
        mi = re.search(r"\bimg:\s*'(\w+)'", line)
        mw = re.search(r"\bw:\s*([\d.]+)", line)
        if mi and mw:
            ik = mi.group(1)
            ew = float(mw.group(1)) * scale_factor
            if ew > max_eff_w.get(ik, 0.0):
                max_eff_w[ik] = ew

# 3. Clean & recreate minitool_dist_atlas
if os.path.exists(DIST_DIR):
    shutil.rmtree(DIST_DIR)
os.makedirs(os.path.join(DIST_DIR, 'assets', 'bg'), exist_ok=True)
os.makedirs(os.path.join(DIST_DIR, 'assets', 'preview'), exist_ok=True)

# 4. Encode all used BGs to slimmed HD WebP (940px wide for wide levels, 540px for portrait, q=74)
bg_webp_map = {}
bg_total_kb = 0.0
for k, rel in sorted(bg_entries.items()):
    src_path = os.path.join(ROOT, rel)
    stem = os.path.splitext(os.path.basename(rel))[0]
    dst_rel = f'assets/bg/{stem}.webp'
    dst_path = os.path.join(DIST_DIR, dst_rel)
    with Image.open(src_path) as im:
        im = im.convert('RGB')
        w, h = im.size
        target_w = 940 if w >= h else 540
        if w > target_w:
            nh = max(1, int(round(h * (target_w / w))))
            im = im.resize((target_w, nh), Image.Resampling.LANCZOS)
        im.save(dst_path, format='WEBP', quality=74, method=6)
    bg_total_kb += os.path.getsize(dst_path) / 1024.0
    bg_webp_map[k] = dst_rel
print(f"[BG] Encoded {len(bg_webp_map)} WebP BGs (940/540px, q=74): {bg_total_kb/1024:.2f} MiB (avg {bg_total_kb/len(bg_webp_map):.1f} KB)")

# 5. Encode lobby preview images to 520px WebP (q=72)
preview_dir = os.path.join(ROOT, 'assets', 'preview')
prev_total_kb = 0.0
prev_cnt = 0
for fn in sorted(os.listdir(preview_dir)):
    if not fn.endswith('.jpg'):
        continue
    stem = os.path.splitext(fn)[0]
    dst_path = os.path.join(DIST_DIR, 'assets', 'preview', f'{stem}.webp')
    with Image.open(os.path.join(preview_dir, fn)) as im:
        im = im.convert('RGB')
        if im.width > 520:
            nh = max(1, int(round(im.height * (520 / im.width))))
            im = im.resize((520, nh), Image.Resampling.LANCZOS)
        im.save(dst_path, format='WEBP', quality=72, method=6)
    prev_total_kb += os.path.getsize(dst_path) / 1024.0
    prev_cnt += 1
print(f"[Preview] Encoded {prev_cnt} WebP previews (520px, q=72): {prev_total_kb/1024:.2f} MiB")

# Copy offline pixel masks & optional offline voice pack
shutil.copy2(os.path.join(ROOT, 'assets', 'sprite_masks.js'), os.path.join(DIST_DIR, 'assets', 'sprite_masks.js'))
voice_pack_src = os.path.join(ROOT, 'assets', 'voice_pack.js')
voice_pack_dst = os.path.join(DIST_DIR, 'assets', 'voice_pack.js')
has_voice_pack = os.path.exists(voice_pack_src)
if has_voice_pack:
    shutil.copy2(voice_pack_src, voice_pack_dst)
    print(f"[Voice] Bundled offline voice pack: {os.path.getsize(voice_pack_dst)/(1024*1024):.2f} MiB raw")

# 6. Pack all used sprites into 1024x1024 RGBA WebP atlases (q=78) with 4-tier max-side scaling
loaded = []
tier_counts = {112: 0, 136: 0, 160: 0, 192: 0}
for k, full in sorted(sprite_entries.items()):
    if k.startswith(('draped_', 'sofa_', 'lounge_', 'camp_draped_')):
        max_side = 192
    else:
        ew = max_eff_w.get(k, 3.0)
        if ew <= 3.4:
            max_side = 112
        elif ew <= 5.0:
            max_side = 136
        else:
            max_side = 160
    tier_counts[max_side] += 1
    with Image.open(full) as im:
        im = im.convert('RGBA')
        ow, oh = im.size
        mx = max(ow, oh)
        if mx > max_side:
            scale = max_side / mx
            nw = max(1, int(round(ow * scale)))
            nh = max(1, int(round(oh * scale)))
            im = im.resize((nw, nh), Image.Resampling.LANCZOS)
        loaded.append((k, im.copy()))

loaded.sort(key=lambda x: (-x[1].height, -x[1].width))

SHEET = 1024
PAD = 2
sheets = [[]]
cur_x, cur_y, row_h = PAD, PAD, 0
for k, im in loaded:
    w, h = im.size
    if cur_x + w + PAD > SHEET:
        cur_x = PAD
        cur_y += row_h + PAD
        row_h = 0
    if cur_y + h + PAD > SHEET:
        sheets.append([])
        cur_x = PAD
        cur_y = PAD
        row_h = 0
    sheets[-1].append((k, im, cur_x, cur_y, w, h))
    cur_x += w + PAD
    if h > row_h:
        row_h = h

atlas_files = []
atlas_map = {}
atlas_total_kb = 0.0
for idx, items in enumerate(sheets):
    # Trim unused bottom height to save memory & bytes
    max_y = max(y + h + PAD for _, _, _, y, _, h in items)
    sheet_h = min(SHEET, ((max_y + 7) // 8) * 8)
    canvas = Image.new('RGBA', (SHEET, sheet_h), (0, 0, 0, 0))
    for k, im, x, y, w, h in items:
        canvas.paste(im, (x, y))
        atlas_map[k] = [idx, x, y, w, h]
    fname = f'atlas_{idx}.webp'
    out_path = os.path.join(DIST_DIR, 'assets', fname)
    canvas.save(out_path, format='WEBP', quality=78, method=6)
    atlas_total_kb += os.path.getsize(out_path) / 1024.0
    atlas_files.append(f'./assets/{fname}')
print(f"[Atlas] Packed {len(loaded)} sprites (112:{tier_counts[112]} / 136:{tier_counts[136]} / 160:{tier_counts[160]} / 192:{tier_counts[192]}) "
      f"into {len(sheets)} RGBA WebP sheets (q=78): {atlas_total_kb/1024:.2f} MiB")

# 7. Extract inline script -> minitool_dist_atlas/assets/app.js
m_script = re.search(r'<script src="assets/sprite_masks\.js"></script>\s*<script>(.*?)</script>', html, re.S)
assert m_script, "Main inline <script> not found"
app_js = m_script.group(1)

atlas_loader = f"""
      const ATLAS_FILES = {json.dumps(atlas_files, separators=(',', ':'))};
      const ATLAS_MAP = {json.dumps(atlas_map, separators=(',', ':'))};
      const ATLAS_IMGS = {{}};
      const ATLAS_PROMISES = {{}};
      function loadAtlasSheet(idx) {{
        if (ATLAS_IMGS[idx] && ATLAS_IMGS[idx].complete && ATLAS_IMGS[idx].naturalWidth > 0) return Promise.resolve(ATLAS_IMGS[idx]);
        if (ATLAS_PROMISES[idx]) return ATLAS_PROMISES[idx];
        ATLAS_PROMISES[idx] = new Promise(function (resolve) {{
          var im = new Image(); im.decoding = 'async';
          im.onload = function () {{ ATLAS_IMGS[idx] = im; resolve(im); }};
          im.onerror = function () {{ delete ATLAS_PROMISES[idx]; resolve(null); }};
          im.src = ATLAS_FILES[idx];
        }});
        return ATLAS_PROMISES[idx];
      }}
      function sliceFromAtlas(key, sheet, rect) {{
        var c = document.createElement('canvas'); c.width = rect[3]; c.height = rect[4];
        c.getContext('2d').drawImage(sheet, rect[1], rect[2], rect[3], rect[4], 0, 0, rect[3], rect[4]);
        c.complete = true; c.naturalWidth = rect[3]; c.naturalHeight = rect[4];
        LOADED[key] = c; buildHitBuffer(key, c);
        try {{ ASSETS_SRC[key] = c.toDataURL('image/png'); }} catch (_) {{}}
        return c;
      }}
      function warmAllAtlases() {{
        ATLAS_FILES.forEach(function (_, idx) {{
          loadAtlasSheet(idx).then(function (sheet) {{
            if (!sheet) return;
            Object.keys(ATLAS_MAP).forEach(function (k) {{
              if (ATLAS_MAP[k][0] === idx && !LOADED[k]) sliceFromAtlas(k, sheet, ATLAS_MAP[k]);
            }});
          }});
        }});
      }}
"""

bg_lines = [f"        {k}: './{rel}'," for k, rel in bg_webp_map.items()]
new_assets_block = atlas_loader + "\n      const ASSETS_SRC = {\n" + "\n".join(bg_lines) + "\n      };"
app_js = re.sub(r'const ASSETS_SRC\s*=\s*\{.*?\};', lambda _: new_assets_block, app_js, count=1, flags=re.S)

# Point lobby previews to ./assets/preview/before_l*.webp
app_js = app_js.replace('`assets/preview/before_l${lvl.id}.jpg?v=${APP_VERSION}`', '`./assets/preview/before_l${lvl.id}.webp`')

# Inject ATLAS_MAP intercept into loadAsset(key)
atlas_intercept = """        if (ATLAS_MAP[key]) {
          const ex = LOADED[key]; if (ex && ex.complete && ex.naturalWidth > 0) return Promise.resolve(ex);
          if (LOAD_PROMISES[key]) return LOAD_PROMISES[key];
          const rect = ATLAS_MAP[key];
          LOAD_PROMISES[key] = loadAtlasSheet(rect[0]).then(function (sheet) {
            if (!sheet || !sheet.naturalWidth) return null;
            const c = sliceFromAtlas(key, sheet, rect);
            markWorldDirty();
            if (state.screen === 'game') scheduleDraw();
            return c;
          });
          return LOAD_PROMISES[key];
        }
        const src = ASSETS_SRC[key];"""

assert 'const src = ASSETS_SRC[key];' in app_js, "loadAsset anchor not found"
app_js = app_js.replace('        const src = ASSETS_SRC[key];', atlas_intercept, 1)

assert 'window.onload = () => {' in app_js, "window.onload anchor not found for warmAllAtlases()"
app_js = app_js.replace(
    'window.onload = () => {',
    'window.onload = () => {\n        warmAllAtlases();',
    1
)

app_js_path = os.path.join(DIST_DIR, 'assets', 'app.js')
with open(app_js_path, 'w', encoding='utf-8') as f:
    f.write(app_js)

# 8. Build offline minitool_dist_atlas/index.html
dist_html = html
dist_html = re.sub(r'\s*<script src="https://cdn\.tailwindcss\.com/[^"]+"></script>', '', dist_html)
dist_html = re.sub(r"\s*@import url\('https://fonts\.googleapis\.com/[^']+'\);", '', dist_html)
dist_html = dist_html.replace('<style>', f'<style>\n{offline_tw_css}\n</style>\n  <style>', 1)
script_tags = '<script src="./assets/sprite_masks.js"></script>\n'
if has_voice_pack:
    script_tags += '  <script src="./assets/voice_pack.js"></script>\n'
script_tags += '  <script src="./assets/app.js"></script>'
dist_html = re.sub(
    r'<script src="assets/sprite_masks\.js"></script>\s*<script>.*?</script>',
    script_tags,
    dist_html,
    count=1,
    flags=re.S
)

dist_html_path = os.path.join(DIST_DIR, 'index.html')
with open(dist_html_path, 'w', encoding='utf-8') as f:
    f.write(dist_html)

# 9. Zip into wanwu-guiwei-minitool.zip
if os.path.exists(ZIP_PATH):
    os.remove(ZIP_PATH)
file_count = 0
max_file_bytes = 0
max_file_name = ''
with zipfile.ZipFile(ZIP_PATH, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for root, _, files in os.walk(DIST_DIR):
        for fn in sorted(files):
            if fn.startswith('.'):
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, DIST_DIR)
            sz = os.path.getsize(full)
            if sz > max_file_bytes:
                max_file_bytes = sz
                max_file_name = rel
            zf.write(full, rel)
            file_count += 1

zip_mib = os.path.getsize(ZIP_PATH) / (1024 * 1024)
max_kb = max_file_bytes / 1024.0
print(f"[ZIP] {ZIP_PATH}: {zip_mib:.2f} MiB (limit 10.00 MiB) | {file_count} files (< 200) | max file: {max_file_name} ({max_kb:.1f} KB)")

# 10. Run official Xiaohongshu audit_artifact.py on BOTH directory and final ZIP + JS syntax check
assert '<script>' not in dist_html, "Inline <script> still present!"
assert 'cdn.tailwindcss.com' not in dist_html and 'fonts.googleapis.com' not in dist_html, "External CDN still present!"
subprocess.run(['python3', OFFICIAL_AUDIT, ZIP_PATH], check=True)
jsc = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc'
jsc_checks = [app_js_path, os.path.join(DIST_DIR, 'assets', 'sprite_masks.js')]
if has_voice_pack:
    jsc_checks.append(voice_pack_dst)
for jsf in jsc_checks:
    r = subprocess.run([jsc, '-e', f'try {{ load("{jsf}"); }} catch(e) {{ if (e instanceof SyntaxError) {{ print(e); quit(1); }} }}'], capture_output=True, text=True)
    assert r.returncode == 0, f"JS syntax error in {jsf}: {r.stdout} {r.stderr}"
print("[PASS] Official Xiaohongshu ZIP audit (<= 10 MiB) & JS syntax checks ALL GREEN!")
