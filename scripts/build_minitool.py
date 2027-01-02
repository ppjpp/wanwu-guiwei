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
import base64, json, os, re, shutil, subprocess, sys, zipfile
from PIL import Image

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPT_DIR)
SRC_HTML = os.path.join(ROOT, 'index.html')
DIST_DIR = os.path.join(ROOT, 'minitool_dist_atlas')
ZIP_PATH = os.path.join(ROOT, 'wanwu-guiwei-minitool.zip')
OFFICIAL_AUDIT = os.path.join(ROOT, '.skill', 'minitool-zip-builder', 'scripts', 'audit_artifact.py')
if not os.path.exists(OFFICIAL_AUDIT):
    OFFICIAL_AUDIT = os.path.join(os.path.dirname(ROOT), '.skill', 'minitool-zip-builder', 'scripts', 'audit_artifact.py')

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

# 5. Encode only active lobby preview images referenced by LOBBY_SHOWCASE_PRESETS to 520px WebP (q=72)
m_presets = re.search(r'const LOBBY_SHOWCASE_PRESETS\s*=\s*\[(.*?)\]', rest_html, re.S)
active_preview_stems = {f'before_l{m}' for m in re.findall(r'\bid:\s*(\d+)', m_presets.group(1))} if m_presets else None
preview_dir = os.path.join(ROOT, 'assets', 'preview')
prev_total_kb = 0.0
prev_cnt = 0
prev_skipped = 0
for fn in sorted(os.listdir(preview_dir)):
    if not fn.endswith('.jpg'):
        continue
    stem = os.path.splitext(fn)[0]
    if active_preview_stems is not None and stem not in active_preview_stems:
        prev_skipped += 1
        continue
    dst_path = os.path.join(DIST_DIR, 'assets', 'preview', f'{stem}.webp')
    with Image.open(os.path.join(preview_dir, fn)) as im:
        im = im.convert('RGB')
        if im.width > 520:
            nh = max(1, int(round(im.height * (520 / im.width))))
            im = im.resize((520, nh), Image.Resampling.LANCZOS)
        im.save(dst_path, format='WEBP', quality=72, method=6)
    prev_total_kb += os.path.getsize(dst_path) / 1024.0
    prev_cnt += 1
print(f"[Preview] Encoded {prev_cnt} WebP previews (520px, q=72, skipped {prev_skipped}): {prev_total_kb/1024:.2f} MiB")

# Prune offline pixel masks to only the active packed sprites (1:1 aligned with atlases)
src_masks_path = os.path.join(ROOT, 'assets', 'sprite_masks.js')
dst_masks_path = os.path.join(DIST_DIR, 'assets', 'sprite_masks.js')
masks_raw = open(src_masks_path, encoding='utf-8').read()
m_masks = re.match(r'^(.*?window\.SPRITE_MASKS\s*=\s*)(\{.*\})(;?\s*)$', masks_raw, re.S)
assert m_masks, "window.SPRITE_MASKS block not found in assets/sprite_masks.js"
masks_obj = json.loads(m_masks.group(2))
pruned_masks = {k: v for k, v in masks_obj.items() if k in sprite_entries}
pruned_js = f"{m_masks.group(1)}{json.dumps(pruned_masks, ensure_ascii=False, separators=(',', ':'))};\n"
with open(dst_masks_path, 'w', encoding='utf-8') as mf:
    mf.write(pruned_js)
print(f"[Masks] Pruned sprite_masks.js: {len(masks_obj)} -> {len(pruned_masks)} active masks ({len(pruned_js)/1024:.1f} KB)")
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
        var ctx2d = c.getContext('2d', {{ willReadFrequently: true }}) || c.getContext('2d');
        ctx2d.drawImage(sheet, rect[1], rect[2], rect[3], rect[4], 0, 0, rect[3], rect[4]);
        c.complete = true; c.naturalWidth = rect[3]; c.naturalHeight = rect[4];
        LOADED[key] = c; buildHitBuffer(key, c);
        return c;
      }}
      const _TRANSPARENT_PX = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
      function _iconDataUrlFromSheet(key, sheet, rect) {{
        if (ASSETS_SRC[key]) return ASSETS_SRC[key];
        var c = document.createElement('canvas'); c.width = rect[3]; c.height = rect[4];
        c.getContext('2d').drawImage(sheet, rect[1], rect[2], rect[3], rect[4], 0, 0, rect[3], rect[4]);
        try {{ ASSETS_SRC[key] = c.toDataURL('image/png'); }} catch (_) {{}}
        return ASSETS_SRC[key] || _TRANSPARENT_PX;
      }}
"""

bg_lines = [f"        {k}: './{rel}'," for k, rel in bg_webp_map.items()]
new_assets_block = atlas_loader + "\n      const ASSETS_SRC = {\n" + "\n".join(bg_lines) + "\n      };"
app_js = re.sub(r'const ASSETS_SRC\s*=\s*\{.*?\};', lambda _: new_assets_block, app_js, count=1, flags=re.S)

# Override lazy asset icon helpers for Atlas mode (eliminates 610-sprite eager PNG encoding & warmAllAtlases freeze)
lazy_icon_helpers = """      function hasAssetKey(key) {
        return !!(key && (ASSETS_SRC[key] || ATLAS_MAP[key]));
      }
      function getAssetImgSrc(key) {
        if (!key) return '';
        if (ASSETS_SRC[key]) return ASSETS_SRC[key];
        if (LOADED[key] && typeof LOADED[key].toDataURL === 'function') {
          try { ASSETS_SRC[key] = LOADED[key].toDataURL('image/png'); } catch (_) {}
          if (ASSETS_SRC[key]) return ASSETS_SRC[key];
        }
        var rect = ATLAS_MAP[key];
        if (rect) {
          var sheet = ATLAS_IMGS[rect[0]];
          if (sheet && sheet.complete && sheet.naturalWidth > 0) {
            return _iconDataUrlFromSheet(key, sheet, rect);
          }
          return _TRANSPARENT_PX;
        }
        return '';
      }
      function hydrateLazyAssetImgs(rootEl) {
        if (!rootEl || typeof rootEl.querySelectorAll !== 'function') return;
        var imgs = rootEl.querySelectorAll('img[data-asset-key]');
        if (!imgs.length) return;
        var bySheet = {};
        for (var i = 0; i < imgs.length; i++) {
          var el = imgs[i];
          var k = el.getAttribute('data-asset-key');
          if (!k || ASSETS_SRC[k]) {
            if (k && ASSETS_SRC[k] && el.src !== ASSETS_SRC[k]) el.src = ASSETS_SRC[k];
            continue;
          }
          var rect = ATLAS_MAP[k];
          if (!rect) continue;
          var sIdx = rect[0];
          if (ATLAS_IMGS[sIdx] && ATLAS_IMGS[sIdx].complete && ATLAS_IMGS[sIdx].naturalWidth > 0) {
            el.src = _iconDataUrlFromSheet(k, ATLAS_IMGS[sIdx], rect);
          } else {
            if (!bySheet[sIdx]) bySheet[sIdx] = [];
            bySheet[sIdx].push({ el: el, key: k, rect: rect });
          }
        }
        Object.keys(bySheet).forEach(function (sIdxStr) {
          var sIdx = Number(sIdxStr);
          var list = bySheet[sIdxStr];
          loadAtlasSheet(sIdx).then(function (sheet) {
            if (!sheet || !sheet.naturalWidth) return;
            for (var j = 0; j < list.length; j++) {
              var entry = list[j];
              if (entry.el && entry.el.getAttribute('data-asset-key') === entry.key) {
                entry.el.src = _iconDataUrlFromSheet(entry.key, sheet, entry.rect);
              }
            }
          });
        });
      }"""

stub_helpers_pat = (
    r"      function hasAssetKey\(key\) \{\s*return !!\(key && ASSETS_SRC\[key\]\);\s*\}\s*"
    r"function getAssetImgSrc\(key\) \{\s*return \(key && ASSETS_SRC\[key\]\) \|\| '';\s*\}\s*"
    r"function hydrateLazyAssetImgs\(rootEl\) \{\}"
)
app_js, n_helpers = re.subn(stub_helpers_pat, lambda _: lazy_icon_helpers, app_js, count=1, flags=re.S)
assert n_helpers == 1, f"Expected 1 lazy icon helper stub block in app_js, replaced {n_helpers}"

# Lossless LEVELS structural compaction (string intern table + positional arrays -> cuts ~1.4 MiB LEVELS in half)
m_levels = re.search(r'const LEVELS\s*=\s*(\{.*?\n      \});', app_js, re.S)
assert m_levels, "const LEVELS = { ... }; block not found in app_js"
jsc_bin = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc'
orig_levels_js = m_levels.group(1)
tmp_eval_in = os.path.join(DIST_DIR, '_tmp_levels_eval.js')
with open(tmp_eval_in, 'w', encoding='utf-8') as tf:
    tf.write('var _L = ' + orig_levels_js + ';\nprint(JSON.stringify(_L));\n')
r_lvls = subprocess.run([jsc_bin, tmp_eval_in], capture_output=True, text=True, check=True)
levels_obj = json.loads(r_lvls.stdout)

str_pool = []
str_idx = {}
def _intern(s):
    if s not in str_idx:
        str_idx[s] = len(str_pool)
        str_pool.append(s)
    return str_idx[s]

BASE_CAT_KEYS = ('id', 'name', 'icon', 'total')
BASE_ITEM_KEYS = ('id', 'img', 'cat', 'label', 'x', 'y', 'w', 'rot', 'z')
packed_levels = {}
for lvl_k, lvl_v in levels_obj.items():
    meta = {}
    for mk, mv in lvl_v.items():
        if mk in ('categories', 'items'):
            continue
        meta[mk] = mv
    p_cats = []
    for c in lvl_v.get('categories', []):
        row = [_intern(c['id']), _intern(c['name']), _intern(c['icon']), c['total']]
        extras = {ek: ev for ek, ev in c.items() if ek not in BASE_CAT_KEYS}
        if extras:
            row.append(extras)
        p_cats.append(row)
    p_items = []
    for it in lvl_v.get('items', []):
        row = [
            it.get('id'), _intern(it['img']) if 'img' in it else None,
            _intern(it['cat']) if 'cat' in it else None,
            _intern(it['label']) if 'label' in it else None,
            it.get('x'), it.get('y'), it.get('w'), it.get('rot'), it.get('z')
        ]
        extras = {ek: ev for ek, ev in it.items() if ek not in BASE_ITEM_KEYS}
        if extras:
            row.append(extras)
        p_items.append(row)
    packed_levels[lvl_k] = [meta, p_cats, p_items]

inflate_js = (
    "const _LVL_S=" + json.dumps(str_pool, ensure_ascii=False, separators=(',', ':')) + ";\n"
    "const _LVL_P=" + json.dumps(packed_levels, ensure_ascii=False, separators=(',', ':')) + ";\n"
    "const LEVELS=(function(S,P){\n"
    "var out={};\n"
    "Object.keys(P).forEach(function(k){\n"
    "var e=P[k],m=e[0],cs=e[1],its=e[2],lv=Object.assign({},m);\n"
    "lv.categories=cs.map(function(c){\n"
    "var o={id:S[c[0]],name:S[c[1]],icon:S[c[2]],total:c[3]};\n"
    "if(c[4])Object.assign(o,c[4]);\n"
    "return o;\n"
    "});\n"
    "lv.items=its.map(function(it){\n"
    "var o={};\n"
    "if(it[0]!==null)o.id=it[0];if(it[1]!==null)o.img=S[it[1]];if(it[2]!==null)o.cat=S[it[2]];if(it[3]!==null)o.label=S[it[3]];\n"
    "if(it[4]!==null)o.x=it[4];if(it[5]!==null)o.y=it[5];if(it[6]!==null)o.w=it[6];if(it[7]!==null)o.rot=it[7];if(it[8]!==null)o.z=it[8];\n"
    "if(it[9])Object.assign(o,it[9]);\n"
    "return o;\n"
    "});\n"
    "out[k]=lv;\n"
    "});\n"
    "return out;\n"
    "})(_LVL_S,_LVL_P);"
)

# Hard 100% lossless round-trip verification via jsc before accepting compacted LEVELS
with open(tmp_eval_in, 'w', encoding='utf-8') as tf:
    tf.write(inflate_js + '\nprint(JSON.stringify(LEVELS));\n')
r_chk = subprocess.run([jsc_bin, tmp_eval_in], capture_output=True, text=True, check=True)
os.remove(tmp_eval_in)
inflated_obj = json.loads(r_chk.stdout)
assert inflated_obj == levels_obj, "LEVELS compaction round-trip mismatch!"
print(f"[LEVELS] Lossless structural compaction verified (100% deep-equal across {len(levels_obj)} levels): "
      f"{len(orig_levels_js)/1024:.1f} KB -> {len(inflate_js)/1024:.1f} KB")
app_js = app_js[:m_levels.start()] + inflate_js + app_js[m_levels.end():]

# Point all lobby preview templates to ./assets/preview/before_l*.webp
app_js, n_prev_tpl = re.subn(
    r'`assets/preview/before_l\$\{([^}]+)\}\.jpg\?v=\$\{APP_VERSION\}`',
    r'`./assets/preview/before_l${\1}.webp`',
    app_js
)
assert n_prev_tpl >= 1, "Lobby preview template string not found in app_js"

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

# 7B. Compliance fixes for Xiaohongshu MiniTool container (offline CSP, device-capabilities, ES2017/Chrome 61)
# (1) Strip external Youdao TTS audio request inside VoiceEngine (offline voice_pack.js + speechSynthesis fallback only)
youdao_pattern = r"          if \(!this\._youdaoFailedAt\) this\._youdaoFailedAt = new Map\(\);.*?          \} catch \(_\) \{\s*triggerFallback\(\);\s*\}"
app_js, n_youdao = re.subn(youdao_pattern, "          this._speakLocal(word, seq);", app_js, count=1, flags=re.S)
assert n_youdao == 1, f"Expected 1 Youdao TTS block in VoiceEngine, replaced {n_youdao}"

# (2) Remove forbidden clipboard APIs (navigator.clipboard / document.execCommand('copy'))
copy_author_pattern = r"function copyAuthorXhsId\(\) \{.*?\n      \}"
app_js, n_copy1 = re.subn(
    copy_author_pattern,
    "function copyAuthorXhsId() {\n        showToast('当前环境不支持自动复制，请长按上方数字手动选中复制');\n      }",
    app_js,
    count=1,
    flags=re.S,
)
assert n_copy1 == 1, f"Expected 1 copyAuthorXhsId(), replaced {n_copy1}"

copy_text_pattern = r"function copyTextWithFallback\(text, okMsg, failMsg\) \{.*?\n      \}"
app_js, n_copy2 = re.subn(
    copy_text_pattern,
    "function copyTextWithFallback(text, okMsg, failMsg) {\n        showToast(failMsg || '当前环境不支持自动复制，请手动复制');\n      }",
    app_js,
    count=1,
    flags=re.S,
)
assert n_copy2 == 1, f"Expected 1 copyTextWithFallback(), replaced {n_copy2}"

# (3) Transpile ES2018 object spread literals to ES2017 Object.assign for Chrome 61 baseline
spread_replacements = [
    ("{ ...item, pending: true }", "Object.assign({}, item, { pending: true })"),
    ("({ ...x })", "(Object.assign({}, x))"),
    ("({ ...c })", "(Object.assign({}, c))"),
    ("{ ...b }", "Object.assign({}, b)"),
    ("{ ...orig }", "Object.assign({}, orig)"),
    ("{ ...defaults, ...parsed }", "Object.assign({}, defaults, parsed)"),
]
spread_total = 0
for old_s, new_s in spread_replacements:
    cnt = app_js.count(old_s)
    assert cnt >= 1, f"Expected ES2018 spread snippet not found: {old_s}"
    app_js = app_js.replace(old_s, new_s)
    spread_total += cnt
assert not re.search(r'\{\s*\.\.\.', app_js), "ES2018 object spread still remains in app_js!"
print(f"[Compliance] Stripped Youdao TTS (1), replaced clipboard helpers (2), transpiled ES2018 object spread ({spread_total})")

# Strip leading indentation & blank lines to keep app.js cleanly below the 2.00 MiB text-file warning threshold
raw_before_kb = len(app_js.encode('utf-8')) / 1024.0
app_js = '\n'.join(line.lstrip() for line in app_js.splitlines() if line.strip()) + '\n'
raw_after_kb = len(app_js.encode('utf-8')) / 1024.0
print(f"[JS] Compacted app.js whitespace: {raw_before_kb:.1f} KB -> {raw_after_kb:.1f} KB ({raw_after_kb/1024:.2f} MiB)")

app_js_path = os.path.join(DIST_DIR, 'assets', 'app.js')
with open(app_js_path, 'w', encoding='utf-8') as f:
    f.write(app_js)

# 8. Build offline minitool_dist_atlas/index.html
dist_html = html
dist_html = re.sub(r'\s*<link rel="dns-prefetch" href="https://dict\.youdao\.com"[^>]*/?>', '', dist_html)
dist_html = re.sub(r'\s*<link rel="preconnect" href="https://dict\.youdao\.com"[^>]*/?>', '', dist_html)
dist_html = re.sub(r'\s*<script src="https://cdn\.tailwindcss\.com/[^"]+"></script>', '', dist_html)
dist_html = re.sub(r"\s*@import url\('https://fonts\.googleapis\.com/[^']+'\);", '', dist_html)
dist_html = dist_html.replace('<style>', f'<style>\n{offline_tw_css}\n</style>\n  <style>', 1)

# 8B. Inline the first lobby preview's Before & After WebP images as data URIs for instant 0ms first paint
#     on cold Xiaohongshu MiniTool startup (zero network/JS/virtual-FS wait).
def _inline_webp_data_uri(rel_webp):
    full_p = os.path.join(DIST_DIR, rel_webp)
    with open(full_p, 'rb') as wf:
        return 'data:image/webp;base64,' + base64.b64encode(wf.read()).decode('ascii')

m_bg_img = re.search(r'(<img id="lobby-preview-bg"[^>]*\bsrc=")assets/bg/([^"?]+?)\.jpg(?:\?[^"]*)?(")', dist_html)
assert m_bg_img, "Static lobby-preview-bg src not found in index.html"
first_bg_uri = _inline_webp_data_uri(f'assets/bg/{m_bg_img.group(2)}.webp')
dist_html = dist_html[:m_bg_img.start()] + m_bg_img.group(1) + first_bg_uri + m_bg_img.group(3) + dist_html[m_bg_img.end():]

m_bef_img = re.search(r'(<img id="lobby-preview-before-img"[^>]*\bsrc=")assets/preview/([^"?]+?)\.jpg(?:\?[^"]*)?(")', dist_html)
assert m_bef_img, "Static lobby-preview-before-img src not found in index.html"
first_bef_uri = _inline_webp_data_uri(f'assets/preview/{m_bef_img.group(2)}.webp')
dist_html = dist_html[:m_bef_img.start()] + m_bef_img.group(1) + first_bef_uri + m_bef_img.group(3) + dist_html[m_bef_img.end():]
print(f"[FirstPaint] Inlined first lobby preview WebPs into index.html ({(len(first_bg_uri)+len(first_bef_uri))/1024:.1f} KB base64)")

script_tags = '<script src="./assets/sprite_masks.js"></script>\n'
script_tags += '  <script src="./assets/app.js"></script>'
if has_voice_pack:
    script_tags += '\n  <script async src="./assets/voice_pack.js"></script>'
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

# 10. Run strict static compliance assertions + official Xiaohongshu audit_artifact.py on BOTH directory and final ZIP + JS syntax check
assert '<script>' not in dist_html, "Inline <script> still present!"
assert 'cdn.tailwindcss.com' not in dist_html and 'fonts.googleapis.com' not in dist_html, "External CDN still present!"
forbidden_patterns = [
    (r'https?://', 'external URL'),
    (r'\bfetch\s*\(', 'fetch()'),
    (r'\bXMLHttpRequest\b', 'XMLHttpRequest'),
    (r'navigator\.clipboard', 'navigator.clipboard'),
    (r"execCommand\s*\(\s*['\"]copy['\"]", "execCommand('copy')"),
    (r'type=["\']module["\']', 'type="module"'),
    (r'\beval\s*\(', 'eval()'),
    (r'\bnew\s+Function\s*\(', 'new Function()'),
    (r'<iframe\b', '<iframe>'),
    (r'<object\b', '<object>'),
    (r'\{\s*\.\.\.', 'ES2018 object spread'),
]
for label, content in (('dist_html', dist_html), ('app_js', app_js)):
    for pat, desc in forbidden_patterns:
        if label == 'dist_html' and desc == 'ES2018 object spread':
            continue
        m_bad = re.search(pat, content)
        assert not m_bad, f"Compliance violation in {label}: {desc} near {m_bad.group(0)!r}"
print("[Compliance] Static blacklist scan (URL/fetch/XHR/clipboard/module/eval/iframe/object/ES2018 spread): 0 hits!")
subprocess.run(['python3', OFFICIAL_AUDIT, DIST_DIR], check=True)
subprocess.run(['python3', OFFICIAL_AUDIT, ZIP_PATH], check=True)
jsc = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc'
jsc_checks = [app_js_path, os.path.join(DIST_DIR, 'assets', 'sprite_masks.js')]
if has_voice_pack:
    jsc_checks.append(voice_pack_dst)
for jsf in jsc_checks:
    r = subprocess.run([jsc, '-e', f'try {{ load("{jsf}"); }} catch(e) {{ if (e instanceof SyntaxError) {{ print(e); quit(1); }} }}'], capture_output=True, text=True)
    assert r.returncode == 0, f"JS syntax error in {jsf}: {r.stdout} {r.stderr}"
print("[PASS] Official Xiaohongshu ZIP audit (<= 10 MiB) & JS syntax checks ALL GREEN!")
