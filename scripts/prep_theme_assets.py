#!/usr/bin/env python3
"""
《万物归位》通用新主题资产盘点、Spec 预检与批量预处理工具 (v5.8)

三大核心模式：
  1. 复用盘点（查现有 470+ 精灵、COLOR_VARIANTS 规范分类与宽幅关标准 w%，附带 ZIP 余量）：
       python3 scripts/prep_theme_assets.py --catalog --query 玩偶 碗 围裙 零食
       python3 scripts/prep_theme_assets.py --catalog --cat plush --limit 50

  2. Spec 预检（开工前零代码校验 Gate 2B/2C/2D、w% 漂移、Gate 5 纯美式词条与 10 MiB 预算）：
       python3 scripts/prep_theme_assets.py --verify-spec scripts/theme9_market_spec.json

  3. 批量资产预处理（裁切/调色 1376x688 底图、切分 4x3/4x4 纯白拼版、内孔去白、去碎点与网格/拼版预览）：
       python3 scripts/prep_theme_assets.py --spec scripts/theme9_market_spec.json \
           --raw-dir raw_theme9 --style l25 --grid-dir /tmp/sg --contact-sheet /tmp/sg/theme_sheet.jpg
"""

import argparse
import colorsys
import hashlib
import json
import os
import re
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict, deque
from PIL import Image, ImageDraw

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
INDEX_HTML = os.path.join(ROOT_DIR, "index.html")
ZIP_PATH = os.path.join(ROOT_DIR, "wanwu-guiwei-minitool.zip")

sys.path.insert(0, SCRIPT_DIR)
import prep_bg
import validate_levels as vl


LEGACY_ALLOWLIST = {
    "cloth_1": {"cloth", "top"},
    "cloth_2": {"cloth", "top"},
    "cloth_3": {"cloth", "top"},
    "top_mint": {"cloth", "top"},
    "top_orange": {"cloth", "top"},
    "shorts": {"cloth", "shorts"},
    "book_open": {"book", "pic_book"},
    "camping_mug": {"cups", "mug"},
    "l6_rack_mug": {"cups", "mug"},
    "kg_pinwheel": {"park_toy", "sandbox"},
    "kg_sandwich": {"breakfast", "dining"},
}

CONFLICTING_CAT_PAIRS = [
    ("plush", "toy_dino", "毛绒玩偶×恐龙玩偶"),
    ("blocks", "toy_brick_kit", "积木玩具×积木模型"),
    ("can", "tropical_drink", "饮料×热带特饮"),
    ("ice_treat", "sweet", "冰棒冷饮×甜点糖果"),
    ("auto_part", "mech_part", "汽车部件×机械零件"),
    ("snack", "park_snack", "零食×游园小食"),
    ("cups", "mug", "水杯×露营杯"),
    ("book", "pic_book", "书籍×绘本图书"),
]
IMPLICIT_COMPOUND_CATS = {"toy_doll", "toy_spin", "toy_wood"}


def load_game_data():
    html_text = open(INDEX_HTML, encoding="utf-8").read()
    jsc_path = vl.find_jsc()
    if not jsc_path:
        raise RuntimeError("未找到 macOS 内置 jsc 引擎")
    ok, data, err = vl.run_jsc_syntax_and_extract(jsc_path, vl.extract_script_from_html(html_text))
    if not ok:
        raise RuntimeError(err)
    return data


def build_sprite_catalog(data, exclude_levels=None):
    assets_src = data["ASSETS_SRC"]
    color_variants = data.get("COLOR_VARIANTS") or {}
    levels = data["LEVELS"]
    item_en = data["ITEM_EN_MAP"]
    excl = {int(x) for x in (exclude_levels or ())}

    cat_counts = defaultdict(Counter)
    cat_zh_map = {}
    wide_ws = defaultdict(list)
    all_ws = defaultdict(list)
    labels = defaultdict(Counter)
    total_uses = Counter()

    for lid_str, lvl in levels.items():
        lid = int(lid_str)
        if lid in excl:
            continue
        for c in lvl.get("categories", []):
            if c.get("id") and c.get("name"):
                cat_zh_map[c["id"]] = c["name"]
        for it in lvl["items"]:
            ik = it["img"]
            cat_counts[ik][it["cat"]] += 1
            w_val = float(it.get("w", 4.0))
            all_ws[ik].append(w_val)
            if lid >= 3:
                wide_ws[ik].append(w_val)
            if it.get("label"):
                labels[ik][it["label"]] += 1
            total_uses[ik] += 1

    # Gather all sprite keys from ASSETS_SRC (non-BG) and COLOR_VARIANTS
    all_keys = set()
    for k, rel in assets_src.items():
        if not rel.split("?", 1)[0].startswith("assets/bg/"):
            all_keys.add(k)
    for k in color_variants.keys():
        all_keys.add(k)

    catalog = {}
    for k in sorted(all_keys):
        cv = color_variants.get(k)
        base_k = cv.get("base") if isinstance(cv, dict) else None
        cc = cat_counts.get(k) or (cat_counts.get(base_k) if base_k else Counter())
        canonical_cat = cc.most_common(1)[0][0] if cc else "-"
        ws = wide_ws.get(k) or all_ws.get(k) or (wide_ws.get(base_k) if base_k else []) or []
        std_w = round(statistics.median(ws), 2) if ws else None
        lb = labels.get(k) or (labels.get(base_k) if base_k else Counter())
        zh = lb.most_common(1)[0][0] if lb else ""
        en = item_en.get(zh, "") if zh else ""
        catalog[k] = {
            "img": k,
            "cat": canonical_cat,
            "cat_zh": cat_zh_map.get(canonical_cat, ""),
            "all_cats": set(cc.keys()) if cc else set(),
            "std_w": std_w,
            "zh": zh,
            "en": en,
            "uses": total_uses.get(k, 0),
            "base": base_k,
        }
    return catalog


def zip_budget_info():
    if not os.path.exists(ZIP_PATH):
        return None
    size_bytes = os.path.getsize(ZIP_PATH)
    size_mib = size_bytes / (1024.0 * 1024.0)
    remain_mib = 10.0 - size_mib
    return size_mib, remain_mib


def cmd_catalog(args):
    data = load_game_data()
    catalog = build_sprite_catalog(data)
    queries = [q.lower() for q in (args.query or [])]
    cat_filter = args.cat.lower() if args.cat else None

    matches = []
    for k, row in catalog.items():
        if cat_filter and row["cat"].lower() != cat_filter:
            continue
        if queries:
            hay = f"{row['img']} {row['cat']} {row['cat_zh']} {row['zh']} {row['en']}".lower()
            if not any(q in hay for q in queries):
                continue
        matches.append(row)

    matches.sort(key=lambda r: (r["cat"], -r["uses"], r["img"]))
    shown = matches[: args.limit]
    import scale_tool as st
    scale_reg = st.load_scale_registry()
    print(f"=== 《万物归位》精灵复用目录 (命中 {len(matches)} / 共 {len(catalog)} 个精灵与变色件) ===")
    print(f"{'精灵 Key':26} {'规范类':16} {'标准w%':>7} {'次数':>4} {'中文名':12} {'美式英文'}")
    print("-" * 88)
    for r in shown:
        w_str = f"{r['std_w']:.2f}%" if r["std_w"] is not None else "  --  "
        tag = f" [CV->{r['base']}]" if r["base"] else ""
        sm = st.resolve_sprite_meta(r["img"], scale_reg)
        if sm["retire_for_new_themes"]:
            tag += f" [新主题禁用: {sm['retire_reason']}]"
        else:
            if sm["real_cm"] is not None:
                if sm["real_cm"] > float(scale_reg["_meta"]["max_cm"]):
                    tag += f" [XL+封顶·{sm['real_cm']:.0f}cm]"
                else:
                    tag += f" [{sm['real_cm']:.0f}cm]"
            if sm["recalibrated"]:
                tag += " [已校正]"
        print(f"{r['img']:26} {r['cat']:16} {w_str:>7} {r['uses']:4d} {r['zh']:12} {r['en']}{tag}")
    if len(matches) > len(shown):
        print(f"... 另有 {len(matches) - len(shown)} 条，可用 --limit {len(matches)} 或缩小 --query 查看")

    zb = zip_budget_info()
    if zb:
        cur_mib, rem_mib = zb
        print(f"\n[预算] 当前 wanwu-guiwei-minitool.zip = {cur_mib:.2f} MiB / 10.00 MiB（剩余可用约 {rem_mib:.2f} MiB）")


def check_youdao_tts(word):
    url = f"https://dict.youdao.com/dictvoice?audio={urllib.parse.quote(word.strip().lower())}&type=2"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read()
            return ("ok", len(body))
    except urllib.error.HTTPError as e:
        return ("http_err", e.code)
    except Exception as e:
        return ("net_err", str(e))


def cmd_verify_spec(args):
    spec = json.load(open(args.verify_spec, encoding="utf-8"))
    data = load_game_data()
    theme = spec.get("theme", {})
    levels_spec = spec.get("levels", [])
    spec_lids = set(theme.get("levels", [])) | {lv.get("id") for lv in levels_spec if lv.get("id") is not None}
    catalog = build_sprite_catalog(data, exclude_levels=spec_lids)
    assets_src = data["ASSETS_SRC"]

    errors = []
    warnings = []

    t_name = theme.get("name", spec.get("name", "未命名主题"))
    new_bgs = spec.get("new_bgs", {})
    new_sprites = spec.get("new_sprites", {})
    color_variants = spec.get("color_variants", {})
    prebaked_variants = spec.get("prebaked_variants", {})
    new_vocab = spec.get("new_vocab", [])
    new_cats = spec.get("new_categories", {})

    pb_map = {}
    if isinstance(prebaked_variants, dict):
        pb_map = dict(prebaked_variants)
    elif isinstance(prebaked_variants, list):
        for pv in prebaked_variants:
            if isinstance(pv, dict) and pv.get("key"):
                pb_map[pv["key"]] = pv

    # Determine sprites produced by spec (sheets + standalone)
    sheet_sprites = set()
    sheets = []
    if spec.get("sprite_sheet"):
        sheets.append(spec["sprite_sheet"])
    if spec.get("sprite_sheets"):
        sheets.extend(spec["sprite_sheets"])
    for sh in sheets:
        sheet_sprites.update(sh.get("order", []))

    cv_keys = set(color_variants.keys()) if isinstance(color_variants, dict) else set(color_variants)
    if cv_keys:
        errors.append(f"Gate 1B 违规: Spec 严禁使用 {len(cv_keys)} 个运行时 color_variants，请改为 prebaked_variants 离线预烘焙 PNG（保持 COLOR_VARIANTS = {{}}）")

    # Collect existing vocab & box icons outside spec_lids to catch collisions upfront
    levels_all = data["LEVELS"]
    item_en_map = data["ITEM_EN_MAP"]
    existing_labels = {
        it["label"]
        for lid_s, lv_d in levels_all.items()
        if int(lid_s) not in spec_lids
        for it in lv_d["items"]
    }
    existing_en_by_lower = {}
    for lbl in existing_labels:
        en_existing = item_en_map.get(lbl)
        if en_existing:
            existing_en_by_lower.setdefault(en_existing.strip().lower(), lbl)
    existing_cat_icons = {
        c["icon"]: c["id"]
        for lid_s, lv_d in levels_all.items()
        if int(lid_s) not in spec_lids
        for c in lv_d["categories"]
    }
    cat_to_icon = {}
    for lv_d in levels_all.values():
        for c in lv_d.get("categories", []):
            if c.get("id") and c.get("icon"):
                cat_to_icon[c["id"]] = c["icon"]
    for cid, cinfo in (new_cats.items() if isinstance(new_cats, dict) else ()):
        if isinstance(cinfo, dict) and cinfo.get("icon"):
            cat_to_icon[cid] = cinfo["icon"]
    pb_base_map = {
        vk: vcfg.get("base")
        for vk, vcfg in pb_map.items()
        if isinstance(vcfg, dict) and vcfg.get("base")
    }

    for vk, vcfg in pb_map.items():
        base_k = vcfg.get("base") if isinstance(vcfg, dict) else None
        if not base_k or (base_k not in new_sprites and base_k not in catalog and base_k not in assets_src):
            errors.append(f"prebaked_variants '{vk}' 声明的基础图 base='{base_k}' 不存在")

    TITLE_MINOR_WORDS = {"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with"}
    vocab_by_sp = {}
    for v in new_vocab:
        req = ("sprite", "cat", "w", "zh", "en", "ipa", "phrase_en", "phrase_zh")
        miss = [f for f in req if not v.get(f)]
        if miss:
            errors.append(f"词条 {v.get('sprite', '?')} 缺失字段: {', '.join(miss)}")
        en_val = (v.get("en") or "").strip()
        if en_val:
            words = [w for w in re.split(r"\s+", en_val) if w]
            bad_tc = False
            for wi, wd in enumerate(words):
                clean_w = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", wd)
                if not clean_w:
                    continue
                if wi == 0:
                    if clean_w[0].islower():
                        bad_tc = True
                elif clean_w.lower() not in TITLE_MINOR_WORDS and clean_w[0].islower():
                    bad_tc = True
            if bad_tc:
                errors.append(f"Gate 5B Title Case 违规: {v.get('sprite')} en='{en_val}'（实词须首字母大写）")
            if len(words) > 2:
                warnings.append(f"英文词建议 ≤ 2 词以方便记忆与有道发音: {v.get('sprite')} en='{en_val}'")
            en_l = en_val.lower()
            if en_l in existing_en_by_lower and v.get("sprite") not in catalog and v.get("zh") != existing_en_by_lower[en_l]:
                warnings.append(f"英文重名提醒: {v.get('sprite')} en='{en_val}' 已被现有词条 '{existing_en_by_lower[en_l]}' 占用，建议换更具体词避免混淆")
        en_text = f"{en_val} {v.get('phrase_en', '')}"
        for pat in vl.BRITISH_VOCAB_BLACKLIST:
            if re.search(pat, en_text, re.I):
                errors.append(f"Gate 5 英式用词红线: {v.get('sprite')} -> '{en_text}' 命中 {pat}")
        ipa_str = v.get("ipa", "")
        for rp in vl.RP_IPA_PATTERNS:
            if rp in ipa_str:
                errors.append(f"Gate 5 英式音标 RP 红线: {v.get('sprite')} -> {ipa_str} 含 {rp}")
        if "youdao_http" in v and v["youdao_http"] != 200:
            warnings.append(f"词条 {v.get('sprite')}({en_val}) youdao_http={v['youdao_http']} != 200，建议替换为有道高频可发音词")
        if v.get("sprite"):
            vocab_by_sp[v["sprite"]] = v

    for sp_k in new_sprites:
        if sp_k not in vocab_by_sp and sp_k not in catalog:
            errors.append(f"new_sprites '{sp_k}' 缺少对应 new_vocab 词条定义")

    # Gate 2E box-icon uniqueness & anti-draped check for new_categories
    for cid, cinfo in (new_cats.items() if isinstance(new_cats, dict) else ()):
        if not isinstance(cinfo, dict):
            continue
        icon_k = cinfo.get("icon", "")
        if icon_k.startswith(("draped_", "l6_chair_", "l6_rack_")) or "_hung" in icon_k:
            errors.append(f"Gate 2E 禁止用挂放/搭边变形图作盒子图标: {cid} -> icon='{icon_k}'")
        elif icon_k and icon_k in existing_cat_icons and existing_cat_icons[icon_k] != cid:
            errors.append(f"Gate 2E 盒子图标冲突: '{cid}' 拟用 '{icon_k}' 已被分类 '{existing_cat_icons[icon_k]}' 占用")

    # Live Youdao type=2 TTS pronunciation audit
    if not getattr(args, "skip_tts", False):
        tts_words = []
        seen_tts = set()
        for v in new_vocab:
            ew = (v.get("en") or "").strip()
            if ew and ew.lower() not in seen_tts:
                seen_tts.add(ew.lower())
                tts_words.append(ew)
        for ew in tts_words:
            st, info = check_youdao_tts(ew)
            if st == "http_err" or (st == "ok" and info < 500):
                errors.append(f"Gate 5 有道发音不可用: '{ew}' 无法清晰播报 ({st}={info})，请替换为有道可清晰发音的词")
            elif st == "net_err":
                warnings.append(f"跳过有道在线发音检查（当前网络不可用: {info}，离线调试可传 --skip-tts）")
                break

    # Validate each level definition in spec
    import scale_tool as _st_ver
    _scale_reg_ver = _st_ver.load_scale_registry()
    ladder = ["2★", "3★", "4★"]
    cat_floor_by_star = {"2★": 9, "3★": 10, "4★": 11}
    for idx, lv in enumerate(levels_spec):
        lid = lv.get("id", f"#{idx + 1}")
        bg_k = lv.get("bg")
        if bg_k and bg_k not in new_bgs and bg_k not in assets_src:
            errors.append(f"L{lid} 底图 '{bg_k}' 未在 new_bgs 或现有 ASSETS_SRC 中声明")

        expected_star = ladder[idx % 3]
        t_stars = lv.get("target_stars")
        if t_stars and t_stars != expected_star:
            warnings.append(f"L{lid} 声明星级 {t_stars} 与常规 3 关阶梯 {expected_star} 不同")

        cats_in_lv = set()
        for sp in lv.get("hero_sprites", []) + lv.get("reuse_sprites", []):
            ik = sp["img"]
            ck = sp["cat"]
            cats_in_lv.add(ck)
            if ck in IMPLICIT_COMPOUND_CATS:
                errors.append(f"L{lid} 分类 '{ck}' 属于 Gate 2D 隐形复合/材质禁用类")
            if ik in catalog and catalog[ik]["all_cats"]:
                allowed = set(catalog[ik]["all_cats"]) | LEGACY_ALLOWLIST.get(ik, set())
                if ck not in allowed:
                    errors.append(f"L{lid} Gate 2B 串类冲突: '{ik}' 现有规范类为 {sorted(allowed)}，spec 写成 '{ck}'")
                std_w = catalog[ik]["std_w"]
                sm_reuse = _st_ver.resolve_sprite_meta(ik, _scale_reg_ver)
                is_new_era = isinstance(lid, int) and lid >= 79
                if is_new_era:
                    if sm_reuse["retire_for_new_themes"]:
                        errors.append(f"L{lid} Gate 8C-Phys(预检) · 老图 '{ik}' 已标记新主题禁用: {sm_reuse['retire_reason']}")
                    elif sm_reuse["real_cm"] is None:
                        errors.append(f"L{lid} Gate 8C-Phys(预检) · 复用老图 '{ik}' 尚未登记 real_cm，请先评估并登记（直接复用 / 标 recalibrated / 标 retire_for_new_themes）")
                if std_w is not None and sp.get("w") is not None and not (is_new_era and sm_reuse["recalibrated"]):
                    diff_w = abs(float(sp["w"]) - std_w)
                    rel_diff = diff_w / max(0.1, std_w)
                    if rel_diff > 0.08:
                        msg_w = f"L{lid} Gate 8C 跨关基准宽漂移 >8%: '{ik}' 写成 {sp['w']}% (库中标准 {std_w:.2f}%, 偏离 {rel_diff*100:.1f}%)"
                        if isinstance(lid, int) and lid >= 61:
                            errors.append(msg_w)
                        else:
                            warnings.append(msg_w)
                    elif diff_w > 0.30:
                        warnings.append(f"L{lid} Gate 8C w% 偏离: '{ik}' 写成 {sp['w']}% (库中标准 {std_w:.2f}%, 差 {diff_w:.2f}%)")
            elif ik not in new_sprites and ik not in pb_map and ik not in cv_keys and ik not in vocab_by_sp:
                errors.append(f"L{lid} 精灵 '{ik}' 既不在现有资源库中，也不在 new_sprites / prebaked_variants 中")

        all_sp = lv.get("hero_sprites", []) + lv.get("reuse_sprites", [])
        xl_cnt = 0
        l_xl_cats = set()
        for sp in all_sp:
            ik = sp.get("img", "")
            w_eff = sp.get("w")
            if w_eff is None:
                w_eff = vocab_by_sp.get(ik, {}).get("w") or (catalog[ik]["std_w"] if ik in catalog else None)
            if w_eff is not None:
                wv = float(w_eff)
                if wv >= 6.8:
                    xl_cnt += 1
                if wv >= 5.2 and sp.get("cat"):
                    l_xl_cats.add(sp["cat"])
        if xl_cnt < 1 or len(l_xl_cats) < 3:
            msg_xl = f"L{lid} Gate 8C-XL 原生大件不足 (XL={xl_cnt}种<1 或 L+XL={len(l_xl_cats)}类<3)"
            if isinstance(lid, int) and lid >= 61:
                errors.append(msg_xl)
            else:
                warnings.append(msg_xl)

        # Gate 2F: Single/dual-item category must include its box icon sprite (or same-item recolor)
        sp_by_cat = defaultdict(list)
        for sp in all_sp:
            if sp.get("cat") and sp.get("img"):
                sp_by_cat[sp["cat"]].append(sp["img"])
        for cid, sp_imgs in sorted(sp_by_cat.items()):
            if cid in vl.GATE2F_GENERIC_ICON_CATS:
                continue
            ic = cat_to_icon.get(cid)
            if not ic:
                continue
            imgs_set = set(sp_imgs)
            icon_stem = vl.sprite_color_stem(ic, pb_base_map)
            stems_set = {vl.sprite_color_stem(ik, pb_base_map) for ik in imgs_set}
            distinct_types = {
                (vocab_by_sp.get(ik, {}).get("zh") or (catalog[ik]["zh"] if ik in catalog else "") or vl.sprite_color_stem(ik, pb_base_map))
                for ik in imgs_set
            }
            if len(distinct_types) <= 2 and ic not in imgs_set and icon_stem not in stems_set:
                msg_2f = f"L{lid} Gate 2F 单/双物品分类 '{cid}' 缺少盒子图标实物 '{ic}' (仅含: {'+'.join(sorted(distinct_types))})"
                if isinstance(lid, int) and lid >= 67:
                    errors.append(msg_2f)
                else:
                    warnings.append(msg_2f)

        for a, b, label in CONFLICTING_CAT_PAIRS:
            if a in cats_in_lv and b in cats_in_lv:
                errors.append(f"L{lid} Gate 2C 近亲分类同关冲突: {label} ({a} vs {b})")
        if len(cats_in_lv) > 15:
            errors.append(f"L{lid} Gate 2D 独立品类数 {len(cats_in_lv)} > 15 上限")
        eff_star = t_stars or expected_star
        min_cats = cat_floor_by_star.get(eff_star, 9)
        if len(cats_in_lv) < min_cats:
            msg_floor = f"L{lid} Gate 2D {eff_star}档独立品类数 {len(cats_in_lv)} < {min_cats} 下限"
            if isinstance(lid, int) and lid <= 54:
                warnings.append(msg_floor + " (历史草案待补)")
            else:
                errors.append(msg_floor)

    # Pre-draw physical scale check (10-42cm real-world handheld/tabletop rule + span <= 4.2x)
    import scale_tool as st
    scale_reg = st.load_scale_registry()
    s_meta = scale_reg["_meta"]
    sprite_scales = spec.get("sprite_scales", {})
    max_spec_lid = max((int(lv.get("id", 0)) for lv in levels_spec if str(lv.get("id", "")).isdigit()), default=0)

    def _declared_cm(sp_key):
        if sp_key in sprite_scales:
            sv = sprite_scales[sp_key]
            return float(sv["real_cm"] if isinstance(sv, dict) else sv)
        ve = vocab_by_sp.get(sp_key, {})
        if isinstance(ve, dict) and ve.get("real_cm") is not None:
            return float(ve["real_cm"])
        cm_val, _ = st.resolve_real_cm(sp_key, scale_reg)
        return cm_val

    for sp_k in new_sprites:
        cm_val = _declared_cm(sp_k)
        if cm_val is None:
            if max_spec_lid >= 79 or sprite_scales:
                errors.append(f"Gate 8C-Phys(预检) · 新精灵 '{sp_k}' 缺少 real_cm 物理尺寸声明（须写入 sprite_scales 或 new_vocab.real_cm）")
        elif cm_val < float(s_meta["min_cm"]):
            errors.append(f"Gate 8C-Phys(预检) · '{sp_k}' real_cm={cm_val:g}cm < {s_meta['min_cm']:.0f}cm，禁止单颗绘制小零食/小零件，请改画一碟/一盒/一板/一叠成组造型 ≥10cm")
        elif cm_val > float(s_meta["max_cm"]):
            warnings.append(f"Gate 8C-Phys(预检) · '{sp_k}' real_cm={cm_val:g}cm > {s_meta['max_cm']:.0f}cm，归入 XL+ 大件封顶档（按游戏最大档位排版，不强求线性厘米比例）")
    for lv in levels_spec:
        lid = lv.get("id")
        cms_in_lv = []
        for sp in lv.get("sprites", []):
            ik = sp.get("img")
            if not ik:
                continue
            cm_val = _declared_cm(ik)
            if cm_val is not None:
                cms_in_lv.append(min(cm_val, float(s_meta["max_cm"])))
        if len(cms_in_lv) >= 2 and min(cms_in_lv) > 0:
            cm_span = max(cms_in_lv) / min(cms_in_lv)
            if cm_span > 4.2:
                warnings.append(f"L{lid} Gate 8C-Phys(预检) · 同关真实物理尺度跨度 {cm_span:.2f}x > 4.2x（建议控制在 3×–4× 内）")

    # Estimate ZIP size impact
    zb = zip_budget_info()
    total_new_pngs = len(new_sprites) + len(pb_map)
    est_add_mib = (len(new_bgs) * 78.3 + total_new_pngs * 6.8 + 30.0) / 1024.0
    print(f"=== Spec 预检: {t_name} ({len(levels_spec)} 关 / 新增 {len(new_bgs)} 底图 + {len(new_sprites)} 新精灵 + {len(pb_map)} 预烘焙变体 + {len(new_cats)} 新分类) ===")
    if sheet_sprites:
        uncovered = sorted(set(new_sprites.keys()) - sheet_sprites)
        if uncovered:
            warnings.append(f"new_sprites 中有 {len(uncovered)} 个未包含在 sprite_sheet(s) 中（需提供散图）: {', '.join(uncovered)}")
    if zb:
        cur_mib, rem_mib = zb
        proj_mib = cur_mib + est_add_mib
        msg = f"[预算] 当前包 {cur_mib:.2f} MiB + 本主题预估增量 ~{est_add_mib:.2f} MiB = ~{proj_mib:.2f} MiB / 10.00 MiB"
        if proj_mib > 9.90:
            errors.append(msg + " -> 超出小红书 10 MiB 硬红线！")
        elif proj_mib > 9.30:
            warnings.append(msg + " -> 接近 10 MiB 红线，建议精简新增图量（原创 ≤ 16 + 离线换色 ≤ 8，总新增 PNG ≤ 24）并优先复用老图")
        else:
            print(msg + " (安全充裕)")

    for w in warnings:
        print(f"[WARN] {w}")
    for e in errors:
        print(f"[FAIL] {e}")

    if errors:
        print(f"\n[FAIL] Spec 预检未通过：{len(errors)} 处错误, {len(warnings)} 条提醒")
        sys.exit(1)
    print(f"\n[PASS] Spec 预检通过！0 错误, {len(warnings)} 条提醒")


def is_white_bg(r, g, b):
    return r >= 238 and g >= 238 and b >= 238 and (max(r, g, b) - min(r, g, b)) <= 16


def clean_sprite_image(im, dst_path, hollow_holes=False, size=256):
    im = im.convert("RGBA")
    w, h = im.size
    px = im.load()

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
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    canvas.save(dst_path, "PNG", optimize=True)
    return canvas


def resolve_raw_file(raw_rel, raw_dir):
    if raw_dir:
        cand = os.path.join(raw_dir, os.path.basename(raw_rel))
        if os.path.exists(cand):
            return cand
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            stem_cand = os.path.join(raw_dir, os.path.splitext(os.path.basename(raw_rel))[0] + ext)
            if os.path.exists(stem_cand):
                return stem_cand
    direct = os.path.join(ROOT_DIR, raw_rel)
    if os.path.exists(direct):
        return direct
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        stem = os.path.join(ROOT_DIR, os.path.splitext(raw_rel)[0] + ext)
        if os.path.exists(stem):
            return stem
    return None


def make_contact_sheet(rendered_sprites, out_path):
    if not rendered_sprites:
        return
    cols = min(4, len(rendered_sprites))
    rows = (len(rendered_sprites) + cols - 1) // cols
    cell = 200
    sheet = Image.new("RGB", (cols * cell, rows * cell), (235, 235, 235))
    draw = ImageDraw.Draw(sheet)
    # Checkerboard backdrop for clear alpha/white-halo inspection
    tile = 20
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * cell, r * cell
            for ty in range(0, cell, tile):
                for tx in range(0, cell, tile):
                    if ((tx // tile) + (ty // tile)) % 2 == 1:
                        draw.rectangle([x0 + tx, y0 + ty, x0 + tx + tile - 1, y0 + ty + tile - 1], fill=(212, 212, 212))
    for idx, (sp_key, im) in enumerate(rendered_sprites):
        r, c = divmod(idx, cols)
        x0, y0 = c * cell, r * cell
        thumb = im.resize((cell - 24, cell - 24), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x0 + 12, y0 + 4), thumb)
        draw.rectangle([x0, y0 + cell - 22, x0 + cell - 1, y0 + cell - 1], fill=(35, 26, 20))
        draw.text((x0 + 6, y0 + cell - 18), sp_key, fill=(255, 248, 225))
        draw.rectangle([x0, y0, x0 + cell - 1, y0 + cell - 1], outline=(160, 145, 130))
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path, "JPEG", quality=90)
    print(f"[SHEET] Saved sprite contact sheet ({len(rendered_sprites)} sprites) -> {out_path}")


def bake_hue_variant(src_im, dst_path, hue_deg=0.0, sat_scale=1.0, val_scale=1.0):
    """Offline HSV shift preserving transparent pixels and dark #321c11 ink outlines."""
    im = src_im.convert("RGBA")
    px = im.load()
    w, h = im.size
    hue_shift = (float(hue_deg) % 360.0) / 360.0
    s_mul = float(sat_scale)
    v_mul = float(val_scale)
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a < 20:
                continue
            hh, ss, vv = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            # Keep dark espresso/black outline ink crisp
            if vv < 0.28 and ss < 0.65:
                continue
            if ss < 0.08 and hue_shift != 0.0:
                # Subtle tint only if noticeably shifting saturation/value
                nh = hh
            else:
                nh = (hh + hue_shift) % 1.0
            ns = max(0.0, min(1.0, ss * s_mul))
            nv = max(0.0, min(1.0, vv * v_mul))
            nr, ng, nb = colorsys.hsv_to_rgb(nh, ns, nv)
            px[x, y] = (int(round(nr * 255)), int(round(ng * 255)), int(round(nb * 255)), a)
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    im.save(dst_path, "PNG", optimize=True)
    return im


def cmd_process_spec(args):
    spec = json.load(open(args.spec, encoding="utf-8"))
    new_bgs = spec.get("new_bgs", {})
    bg_options = spec.get("bg_options", {})
    new_sprites = spec.get("new_sprites", {})
    prebaked_raw = spec.get("prebaked_variants", {})
    hollow_set = set(spec.get("hollow_hole_items", []))
    raw_dir = args.raw_dir

    # 1. Process BGs -> 1376x688 JPG + optional style + optional grid
    bg_ok = 0
    for bg_key, dst_rel in new_bgs.items():
        opts = bg_options.get(bg_key, {})
        raw_hint = opts.get("raw_file", bg_key + ".jpg")
        src_p = resolve_raw_file(raw_hint, raw_dir)
        if not src_p:
            print(f"[SKIP BG] {bg_key}: raw source not found ({raw_hint})")
            continue
        im = Image.open(src_p).convert("RGB")
        inset = float(opts.get("inset", 0.0))
        if inset > 0:
            dx, dy = int(im.width * inset), int(im.height * inset)
            im = im.crop((dx, dy, im.width - dx, im.height - dy))
        im = prep_bg.crop_to_2_to_1(im, mode=opts.get("crop", "top"), target_w=1376, target_h=688)
        st_name = opts.get("style", args.style)
        if st_name == "l25":
            im = prep_bg.apply_style_l25(im)
        elif st_name == "l37":
            im = prep_bg.apply_style_l37(im)
        dst_path = os.path.join(ROOT_DIR, dst_rel)
        os.makedirs(os.path.dirname(dst_path), exist_ok=True)
        im.save(dst_path, "JPEG", quality=90, optimize=True)
        st = prep_bg.calc_stats(im)
        print(f"[BG] {bg_key} -> {dst_rel} (style={st_name}, {os.path.getsize(dst_path)//1024} KB | V={st['v_avg']:.1f}% S={st['s_avg']:.1f}%)")
        if args.grid_dir:
            gpath = os.path.join(args.grid_dir, f"{bg_key}_grid.jpg")
            prep_bg.save_grid(im, gpath)
        bg_ok += 1

    # 2. Process Sprite Sheets (single sprite_sheet or sprite_sheets array) + standalone fallback + MD5 dedup
    sheets = []
    if spec.get("sprite_sheet"):
        sheets.append(spec["sprite_sheet"])
    if spec.get("sprite_sheets"):
        sheets.extend(spec["sprite_sheets"])

    exported = {}
    seen_md5 = {}

    def record_exported(k, img_obj, out_rel):
        h = hashlib.md5(img_obj.tobytes()).hexdigest()
        if h in seen_md5:
            print(f"[WARN] 切片 MD5 重复: '{k}' 与 '{seen_md5[h]}' 像素完全一致，请核查是否重复生图！")
        else:
            seen_md5[h] = k
        exported[k] = img_obj
        dst_p = os.path.join(ROOT_DIR, out_rel)
        print(f"[SP] {k} -> {out_rel} ({os.path.getsize(dst_p)//1024} KB)")

    for sh in sheets:
        sh_path = resolve_raw_file(sh["raw_file"], raw_dir)
        if not sh_path:
            print(f"[SKIP SHEET] not found: {sh['raw_file']}")
            continue
        sheet_im = Image.open(sh_path).convert("RGBA")
        cols = int(sh["cols"])
        rows = int(sh["rows"])
        cw, ch = sheet_im.width / float(cols), sheet_im.height / float(rows)
        for idx, sp_key in enumerate(sh["order"]):
            if not sp_key or sp_key not in new_sprites:
                continue
            r, c = divmod(idx, cols)
            cell = sheet_im.crop((int(c * cw), int(r * ch), int((c + 1) * cw), int((r + 1) * ch)))
            dst_path = os.path.join(ROOT_DIR, new_sprites[sp_key])
            out_im = clean_sprite_image(cell, dst_path, hollow_holes=(sp_key in hollow_set))
            record_exported(sp_key, out_im, new_sprites[sp_key])

    for sp_key, dst_rel in new_sprites.items():
        if sp_key in exported:
            continue
        src_p = resolve_raw_file(sp_key + ".png", raw_dir)
        if not src_p:
            continue
        dst_path = os.path.join(ROOT_DIR, dst_rel)
        out_im = clean_sprite_image(Image.open(src_p), dst_path, hollow_holes=(sp_key in hollow_set))
        record_exported(sp_key, out_im, dst_rel)

    # 3. Bake offline PNG color variants declared in prebaked_variants
    pb_entries = []
    if isinstance(prebaked_raw, dict):
        pb_entries = [(k, v) for k, v in prebaked_raw.items() if isinstance(v, dict)]
    elif isinstance(prebaked_raw, list):
        pb_entries = [(v["key"], v) for v in prebaked_raw if isinstance(v, dict) and v.get("key")]

    pb_ok = 0
    pb_ordered = []
    for vk, vcfg in pb_entries:
        base_k = vcfg.get("base", "")
        base_im = exported.get(base_k)
        if base_im is None:
            cand_rel = new_sprites.get(base_k) or f"assets/sprites/{base_k}.png"
            cand_abs = os.path.join(ROOT_DIR, cand_rel)
            if os.path.exists(cand_abs):
                base_im = Image.open(cand_abs).convert("RGBA")
        if base_im is None:
            print(f"[SKIP VARIANT] {vk}: base '{base_k}' image not found")
            continue
        dst_rel = vcfg.get("dst") or f"assets/sprites/{vk}.png"
        dst_path = os.path.join(ROOT_DIR, dst_rel)
        var_im = bake_hue_variant(
            base_im,
            dst_path,
            hue_deg=vcfg.get("hue_deg", 0.0),
            sat_scale=vcfg.get("sat_scale", 1.0),
            val_scale=vcfg.get("val_scale", 1.0),
        )
        exported[vk] = var_im
        pb_ordered.append(vk)
        pb_ok += 1
        print(f"[VAR] {vk} (base={base_k}, hue={vcfg.get('hue_deg', 0)}°) -> {dst_rel} ({os.path.getsize(dst_path)//1024} KB)")

    if args.contact_sheet and exported:
        ordered = [(k, exported[k]) for k in list(new_sprites.keys()) + pb_ordered if k in exported]
        make_contact_sheet(ordered, args.contact_sheet)

    print(f"\nDone: {bg_ok}/{len(new_bgs)} BGs, {len(exported) - pb_ok}/{len(new_sprites)} sprites, {pb_ok}/{len(pb_entries)} prebaked variants processed.")


def _estimate_top_hook(im):
    """Estimate top hook anchor [hx, hy] (normalized 0..1) from top opaque band."""
    rgba = im.convert("RGBA")
    w, h = rgba.size
    px = rgba.load()
    min_y, max_y = h, -1
    for y in range(h):
        for x in range(w):
            if px[x, y][3] > 25:
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y
    if max_y < min_y:
        return (0.50, 0.08)
    vis_h = max(1, max_y - min_y + 1)
    band_bot = min(max_y, min_y + max(3, int(vis_h * 0.06)))
    xs = [x for y in range(min_y, band_bot + 1) for x in range(w) if px[x, y][3] > 25]
    hx = (sum(xs) / len(xs)) / float(w) if xs else 0.50
    hy = (min_y + max(1.0, vis_h * 0.025)) / float(h)
    return (round(hx, 3), round(hy, 3))


def cmd_ingest(args):
    """Single-sprite closed-loop ingest: clean PNG -> scale_tool w% + real_cm -> optional hook -> sync masks."""
    import subprocess
    import scale_tool as st

    raw_path = os.path.abspath(args.ingest)
    if not os.path.exists(raw_path):
        print(f"[FAIL] 找不到原图: {raw_path}", file=sys.stderr)
        sys.exit(1)
    key = (args.key or "").strip()
    if not key:
        key = os.path.splitext(os.path.basename(raw_path))[0]
    dst_rel = f"assets/sprites/{key}.png"
    dst_path = os.path.join(ROOT_DIR, dst_rel)

    out_im = clean_sprite_image(Image.open(raw_path), dst_path, hollow_holes=bool(args.hollow), size=256)
    kb = os.path.getsize(dst_path) / 1024.0
    print(f"[INGEST] {key} -> {dst_rel} ({kb:.1f} KB, 256×256, hollow={bool(args.hollow)})")

    rec_w = None
    if args.cm is not None:
        reg = st.load_scale_registry()
        rec_w, vw, vh, vd, td, fw, fh, warns = st.recommend_w_pct(
            dst_path, args.cm, 1.0, reg["_meta"]["ref_bg_w"], reg["_meta"]
        )
        print(f"[SCALE] real_cm={args.cm:g}cm -> 推荐 w={rec_w:.1f}% (1376px 实测 {vw:.1f}×{vh:.1f}px, diag={vd:.1f}px vs 目标 {td:.1f}px)")
        for wn in warns:
            print(f"  [WARN] {wn}")
        if not args.no_register_cm:
            cur = reg["sprites"].get(key)
            if isinstance(cur, dict):
                cur["real_cm"] = float(args.cm)
            else:
                reg["sprites"][key] = int(args.cm) if float(args.cm).is_integer() else float(args.cm)
            with open(st.REGISTRY_PATH, "w", encoding="utf-8") as rf:
                json.dump(reg, rf, ensure_ascii=False, indent=2)
                rf.write("\n")
            print(f"[REGISTRY] 已登记 {key}: {args.cm:g}cm -> scripts/sprite_scale_registry.json")
    else:
        print("[INFO] 未传 --cm；如用于 L79+ 新主题，请补充 --cm <真实厘米> 登记物理尺寸并反算推荐 w%。")

    hook_est = None
    if args.anchor == "hang":
        hook_est = _estimate_top_hook(out_im)
        print(f"[ANCHOR] top_hook 建议初值: {key}: [{hook_est[0]}, {hook_est[1]}]  (请在落位后用 --roi 局部图目检微调)")

    data = load_game_data()
    if key in data["ASSETS_SRC"]:
        print(f"[MASK] '{key}' 已在 index.html ASSETS_SRC 中注册，自动同步 assets/sprite_masks.js ...")
        subprocess.run([sys.executable, os.path.join(SCRIPT_DIR, "gen_sprite_masks.py")], check=True)
    else:
        print("\n[NEXT] 以下片段请确认后手动粘贴到 index.html（本工具不自动改写 index.html）：")
        print(f"  ASSETS_SRC:   {key}: '{dst_rel}',")
        if hook_est:
            print(f"  HANG_ANCHORS: {key}: [{hook_est[0]}, {hook_est[1]}],")
        if rec_w is not None:
            print(f"  推荐宽度:      w: {rec_w:.1f}")
        print("  粘贴后请运行:  python3 scripts/gen_sprite_masks.py")


def main():
    ap = argparse.ArgumentParser(description="《万物归位》新主题复用盘点、Spec 预检与批量资产预处理工具")
    ap.add_argument("--catalog", action="store_true", help="查询已有精灵库/COLOR_VARIANTS 规范分类与标准宽度")
    ap.add_argument("--query", nargs="*", help="按关键词筛选（中文名/英文/img/分类）")
    ap.add_argument("--cat", default="", help="按规范分类 ID 精确筛选")
    ap.add_argument("--limit", type=int, default=40, help="catalog 最大输出行数（默认 40）")
    ap.add_argument("--verify-spec", default="", help="预检主题 spec JSON（校验 Gate 1B/2B/2C/2D/2E/8C/Gate 5 含实测有道发音与 10 MiB 预算）")
    ap.add_argument("--skip-tts", action="store_true", help="跳过有道在线发音实测（仅离线环境使用）")
    ap.add_argument("--spec", default="", help="按 spec JSON 批量裁切/调色底图并切分去底新精灵")
    ap.add_argument("--raw-dir", default="", help="生图原图目录（可选，覆盖 spec 内相对路径目录）")
    ap.add_argument("--style", choices=["none", "l25", "l37"], default="none", help="默认底图调色预设")
    ap.add_argument("--grid-dir", default="", help="同步生成带 5%% 网格底图到指定目录")
    ap.add_argument("--contact-sheet", default="", help="生成透明棋盘格新精灵合辑拼版图用于质检")
    ap.add_argument("--ingest", default="", help="单图闭环入库：去白抠图 + 登记 real_cm/反算 w%% + 可选挂钩初值 + 同步掩码（不改 index.html）")
    ap.add_argument("--key", default="", help="配合 --ingest 使用的精灵 key（默认取原图文件名）")
    ap.add_argument("--cm", type=float, default=None, help="配合 --ingest 使用的真实物理尺寸 (cm)")
    ap.add_argument("--hollow", action="store_true", help="配合 --ingest 启用内孔去白 (如衣架洞/提手/眼镜框)")
    ap.add_argument("--anchor", choices=["none", "hang"], default="none", help="配合 --ingest 计算挂钩 top_hook 建议初值 (EDGE_ANCHORS 请走 audit_anchors.py 目检)")
    ap.add_argument("--no-register-cm", action="store_true", help="配合 --ingest 仅反算推荐 w%%，不写入 sprite_scale_registry.json")
    args = ap.parse_args()

    if args.catalog:
        cmd_catalog(args)
    elif args.verify_spec:
        cmd_verify_spec(args)
    elif args.spec:
        cmd_process_spec(args)
    elif args.ingest:
        cmd_ingest(args)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
