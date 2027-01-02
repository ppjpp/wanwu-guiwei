#!/usr/bin/env python3
"""
《万物归位》关卡与工程规范自动门禁脚本 (v1.0)
覆盖《策划案与工程规范》第十章（v4.2）全部 6 项硬红线：
  1. JS 语法校验 (macOS jsc) + 贴图/背景资源存在性
  2. 箱物账目严格核平 + 分类纯度与跨关命名一致性
  3. 四档物理尺寸红线 (2.4%–8.8%, max/min <= 4.5x) + 400×540 跨关像素宽度对齐
  4. 遮挡关系与三类真人画像过关率模拟 (老手7槽 >= 95%, 普通7槽 >= 75%, 难度 <= 4★)
  5. 纯美式英语、General American IPA 与短语 100% 覆盖（零英式用词/RP 音标）
  6. 关键 UI/弹窗层级红线 (#quiz-modal z-[70], #word-dock)

用法：
  python3 scripts/validate_levels.py              # 校验全部关卡
  python3 scripts/validate_levels.py --levels 8 9 10  # 仅重点报告指定关卡（仍校验全局词库）
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import selectors
import struct
import subprocess
import sys
import tempfile
import traceback
from collections import Counter, defaultdict

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_HTML = os.path.join(ROOT_DIR, "index.html")
JSC_CANDIDATES = [
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc",
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Resources/jsc",
    "/System/Library/Frameworks/JavaScriptCore.framework/Helpers/jsc",
]

VIEWPORT_W = 400.0
VIEWPORT_H = 540.0

BANNED_CAT_NAMES = {"小衣服", "随身物品", "杂物", "玩偶服饰", "其他", "小物件", "日用品", "嘉年华奖品"}
RP_IPA_PATTERNS = ["ɒ", "əʊ", "ɪə", "eə"]
BRITISH_VOCAB_BLACKLIST = [
    r"\bcrisps\b", r"\bbiscuits?\b", r"\bjumper\b(?!\s+cables?\b)", r"\btrainers\b",
    r"\bskipping rope\b", r"\btorch\b", r"\brubbish\b", r"\btrousers\b",
    r"\bsweets\b", r"\bcolour\b", r"\bflavour\b", r"\bplimsolls\b",
]
DRAPED_PREFIXES = (
    "draped_", "sofa_", "chair_", "lounge_", "camp_draped_", "camp_hung_", "l6_"
)
CROSS_LEVEL_BENCHMARKS = [
    ("cloth_1", "黄毛衣"),
    ("cloth_3", "蓝卫衣"),
    ("book_open", "精装书"),
    ("basketball", "篮球"),
    ("sport_rope", "跳绳"),
    ("plush_bear", "泰迪熊"),
    ("snack_cookie", "曲奇饼干"),
]
GATE2F_GENERIC_ICON_CATS = {"cloth"}
COLOR_SUFFIX_RE = re.compile(
    r"_(?:red|blue|green|pink|yellow|orange|purple|violet|mint|coral|sage|navy|"
    r"teal|gold|silver|white|black|brown|gray|grey|beige|cream|ivory|cyan|lime|"
    r"peach|rose|amber|indigo|maroon|olive|tan|khaki|lavender|mustard|crimson|"
    r"emerald|turquoise|plum|berry|sky|warm|cool|dark|light|pastel|vivid|bright|deep)$",
    re.I,
)


def sprite_color_stem(img_key, base_map=None):
    """Strip trailing color-variant suffixes (or resolve explicit base) so recolors
    of the same physical item map to one canonical item stem."""
    if base_map and img_key in base_map and base_map[img_key]:
        img_key = base_map[img_key]
    stem = img_key
    while True:
        nxt = COLOR_SUFFIX_RE.sub("", stem)
        if nxt == stem or not nxt:
            break
        stem = nxt
    return stem


def find_jsc():
    for p in JSC_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def extract_script_from_html(html_text):
    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html_text, flags=re.S)
    # Pick the largest inline script block (the game code)
    inline_scripts = [s for s in scripts if s.strip()]
    if not inline_scripts:
        raise RuntimeError("index.html 中未找到内联 <script> 代码块")
    return max(inline_scripts, key=len)


def run_jsc_syntax_and_extract(jsc_path, script_code):
    # 1. Syntax check full script via JavaScriptCore (new Function parses without executing)
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
        tf.write(script_code)
        tmp_js = tf.name
    try:
        res = subprocess.run(
            [jsc_path, "-e", f"new Function(read({json.dumps(tmp_js)}));"],
            capture_output=True, text=True
        )
        if res.returncode != 0:
            return False, None, f"JS 语法错误:\n{res.stderr.strip() or res.stdout.strip()}"
    finally:
        os.unlink(tmp_js)

    # 2. Extract data constants cleanly by slicing up to VoiceEngine / state
    # Find the end of CAT_EN_MAP block
    m_start = re.search(r"const ASSETS_SRC\s*=", script_code)
    m_end = re.search(r"class VoiceEngine\s*\{", script_code)
    if not m_start or not m_end:
        return False, None, "无法在 index.html 中定位 ASSETS_SRC 或 class VoiceEngine 边界"

    # Also remove AudioEngine / DOM references if any appear in that slice
    data_slice = script_code[m_start.start():m_end.start()]
    # Preserve COLOR_VARIANTS while removing AudioEngine/DOM code for headless jsc
    m_cv = re.search(r"const COLOR_VARIANTS\s*=\s*\{[\s\S]*?\};", data_slice)
    cv_decl = m_cv.group(0) if m_cv else "const COLOR_VARIANTS = {};"
    data_slice = re.sub(r"const LOADED\s*=[\s\S]*?const sfx\s*=\s*new AudioEngine\(\);", cv_decl, data_slice)

    extractor_js = f"""
{data_slice}
print(JSON.stringify({{
  ASSETS_SRC,
  COLOR_VARIANTS,
  LEVELS,
  LEVEL_LIST_META,
  ITEM_EN_MAP,
  ITEM_IPA_MAP,
  ITEM_PHRASE_MAP,
  CAT_EN_MAP
}}));
"""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
        tf.write(extractor_js)
        tmp_ext = tf.name
    try:
        res = subprocess.run([jsc_path, tmp_ext], capture_output=True, text=True)
        if res.returncode != 0:
            return False, None, f"数据提取执行失败:\n{res.stderr.strip() or res.stdout.strip()}"
        data = json.loads(res.stdout)
        return True, data, None
    finally:
        os.unlink(tmp_ext)


def get_image_size(rel_path):
    clean_path = rel_path.split("?")[0]
    abs_path = os.path.join(ROOT_DIR, clean_path)
    if not os.path.exists(abs_path):
        return None
    ext = os.path.splitext(abs_path)[1].lower()
    if ext == ".png":
        try:
            with open(abs_path, "rb") as f:
                head = f.read(24)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                w, h = struct.unpack(">II", head[16:24])
                return (w, h)
        except Exception:
            pass
    # Fast lazy header read via PIL (zero pixel decode, replaces slow sips subprocess)
    try:
        from PIL import Image as _PilImgSz
        with _PilImgSz.open(abs_path) as _im:
            return _im.size
    except Exception:
        pass
    # Ultimate fallback to macOS built-in sips
    res = subprocess.run(
        ["sips", "-g", "pixelWidth", "-g", "pixelHeight", abs_path],
        capture_output=True, text=True
    )
    if res.returncode == 0:
        mw = re.search(r"pixelWidth:\s*(\d+)", res.stdout)
        mh = re.search(r"pixelHeight:\s*(\d+)", res.stdout)
        if mw and mh:
            return (int(mw.group(1)), int(mh.group(1)))
    return None


def is_draped_sprite(img_key):
    return img_key.startswith(DRAPED_PREFIXES) or img_key.endswith("_v2") or img_key.endswith("_hung")


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import item_geometry as ig

SPHERICAL_SPRITE_RE = ig.SPHERICAL_SPRITE_RE


def simulate_level_difficulty(
    lvl,
    bg_size,
    sprite_sizes,
    sp_mask_cache=None,
    hang_anchors=None,
    edge_anchors=None,
    runs_2b=25,
    runs_3b=15,
):
    """
    与 index.html 100% 对齐的 18×18 真实像素掩码遮挡 + 真人视角策略模拟
    - 严格复现 computeItemOccluded：alpha>25 采样、18×18 网格、半径 0.80、多上层联合遮挡
      (overlapPoints >= 10 或 >= 4 且占比 >= 4.5%)、正逆变换 translate->rotate->scale(flipX, sy)
    - 严格复现 findNextDistinctCatIdx 运行时补箱防连刷机制
    - 去除上帝视角未来箱子剧透 (无 next_cats 偷看)，同时输出 2箱5槽 与 3箱7槽 真人胜率
    返回: (avg_peak_2b, max_peak_2b, win_rate_5, avg_peak_3b, win_rate_7, init_occ_cnt, stars)
    """
    hang_anchors = hang_anchors or {}
    edge_anchors = edge_anchors or {}
    sp_alpha, sp_dims, sp_pts, ensure_mask = sp_mask_cache

    bg_w, bg_h = bg_size
    dh = 1000.0
    dw = dh * (bg_w / max(1.0, float(bg_h)))

    raw_items = lvl["items"]
    n_items = len(raw_items)
    metrics = []
    for idx, it in enumerate(raw_items):
        ik = it["img"]
        ensure_mask(ik)
        sw, sh = sp_dims[ik]
        tr = ig.resolve_item_1000(
            it, sw, sh, dw, dh,
            hang_anchors=hang_anchors, edge_anchors=edge_anchors,
        )
        rad = math.radians(tr["rot"])
        metrics.append({
            "idx": idx,
            "id": it["id"],
            "cat": it["cat"],
            "img": ik,
            "cx": tr["cx"],
            "cy": tr["cy"],
            "w": tr["w"],
            "h": tr["h"],
            "size": max(tr["w"], tr["h"]),
            "cos": math.cos(rad),
            "sin": math.sin(rad),
            "cos_n": math.cos(-rad),
            "sin_n": math.sin(-rad),
            "fx": tr["fx"],
            "sy": tr["sy"],
            "z": tr["z"],
        })

    # Precompute exact per-point upper-item bitmasks for O(1)-fast dynamic multi-upper occlusion
    point_coverers = [[] for _ in range(n_items)]
    any_blocker_mask = [0] * n_items
    solid_cnt = [0] * n_items
    # reverse map: item j -> list of lower item indices that j touches at least 1 solid point of
    touches_lower = [[] for _ in range(n_items)]
    cats = [m["cat"] for m in metrics]

    for i, m in enumerate(metrics):
        ups = [
            j for j, om in enumerate(metrics)
            if j != i
            and (om["z"] > m["z"] or (om["z"] == m["z"] and j > i))
            and math.hypot(om["cx"] - m["cx"], om["cy"] - m["cy"]) < (m["size"] + om["size"]) * 0.80
        ]
        pts = sp_pts[m["img"]]
        solid_cnt[i] = len(pts)
        if not ups or not pts:
            continue
        p_cov = []
        all_mask = 0
        for uo, vo in pts:
            lx0 = uo * m["w"] * m["fx"]
            ly0 = vo * m["h"] * m["sy"]
            sx = m["cx"] + lx0 * m["cos"] - ly0 * m["sin"]
            sy_p = m["cy"] + lx0 * m["sin"] + ly0 * m["cos"]
            pm = 0
            for j in ups:
                om = metrics[j]
                dx_p = sx - om["cx"]
                dy_p = sy_p - om["cy"]
                ux = (dx_p * om["cos_n"] - dy_p * om["sin_n"]) * om["fx"]
                uy = (dx_p * om["sin_n"] + dy_p * om["cos_n"]) / om["sy"]
                if abs(ux) <= om["w"] * 0.5 and abs(uy) <= om["h"] * 0.5:
                    wi_o, hi_o = sp_dims[om["img"]]
                    uo_px = int(((ux + om["w"] * 0.5) / om["w"]) * wi_o)
                    vo_px = int(((uy + om["h"] * 0.5) / om["h"]) * hi_o)
                    if 0 <= uo_px < wi_o and 0 <= vo_px < hi_o and sp_alpha[om["img"]][vo_px * wi_o + uo_px] > 25:
                        pm |= (1 << j)
            if pm:
                p_cov.append(pm)
                all_mask |= pm
        point_coverers[i] = p_cov
        any_blocker_mask[i] = all_mask
        tmp = all_mask
        while tmp:
            lsb = tmp & -tmp
            j = lsb.bit_length() - 1
            touches_lower[j].append(i)
            tmp ^= lsb

    def is_occluded(i, rem_mask):
        if not (any_blocker_mask[i] & rem_mask):
            return False
        ov = 0
        for pm in point_coverers[i]:
            if pm & rem_mask:
                ov += 1
                if ov >= 10:
                    return True
        return ov >= 4 and solid_cnt[i] > 0 and (ov / solid_cnt[i]) >= 0.045

    full_mask = (1 << n_items) - 1
    init_occ_set = frozenset(i for i in range(n_items) if is_occluded(i, full_mask))
    init_occ_cnt = len(init_occ_set)

    def run_once(rng, num_boxes, persona="expert"):
        """
        persona:
          - 'expert': 全图视野 + 精准拆压 (无未来箱剧透)，验证理论可解性
          - 'normal': 半屏视野 (400×540) + 18% 跨屏漏看 + 25% 模糊拆压点偏，核心普通真人档
          - 'novice': 半屏视野 + 30% 跨屏漏看 + 45% 模糊拆压点偏，验证全解锁抗卡死底线
        """
        rem_mask = full_mask
        rem_set = set(range(n_items))
        occ_now = set(init_occ_set)
        queue = [dict(c) for c in lvl["categories"]]
        boxes = [None] * num_boxes

        view_w = (VIEWPORT_W / VIEWPORT_H) * dh  # ~740.7 in dh=1000 space
        half_view = view_w * 0.55
        cam_x = dw * 0.5

        if persona == "normal":
            miss_offscreen_p = 0.18
            dig_noise_p = 0.25
        elif persona == "novice":
            miss_offscreen_p = 0.30
            dig_noise_p = 0.45
        else:
            miss_offscreen_p = 0.0
            dig_noise_p = 0.0

        def in_view(i):
            if persona == "expert" or dw <= view_w * 1.05:
                return True
            return abs(metrics[i]["cx"] - cam_x) <= half_view

        def pop_next_cat(exclude_box_idx, avoid_cat=None):
            if not queue:
                return None
            active_ids = {
                bx["cat"] for bi, bx in enumerate(boxes)
                if bi != exclude_box_idx and bx is not None
            }
            if avoid_cat:
                for qi, c in enumerate(queue):
                    if c["id"] not in active_ids and c["id"] != avoid_cat:
                        return queue.pop(qi)
            for qi, c in enumerate(queue):
                if c["id"] not in active_ids:
                    return queue.pop(qi)
            return queue.pop(0)

        for bi in range(num_boxes):
            nxt = pop_next_cat(bi, None)
            if nxt:
                boxes[bi] = {"cat": nxt["id"], "need": nxt["total"]}

        slots = []
        peak = 0

        def drain_slots():
            changed = True
            while changed:
                changed = False
                for bi in range(num_boxes):
                    b = boxes[bi]
                    if b is None:
                        continue
                    for si in range(len(slots) - 1, -1, -1):
                        if slots[si] == b["cat"] and b["need"] > 0:
                            slots.pop(si)
                            b["need"] -= 1
                            changed = True
                            if b["need"] == 0:
                                finished_cat = b["cat"]
                                nxt = pop_next_cat(bi, finished_cat)
                                boxes[bi] = {"cat": nxt["id"], "need": nxt["total"]} if nxt else None
                                break

        while rem_set:
            avail = sorted(rem_set - occ_now)
            if not avail:
                return 99  # deadlock
            active_cats = {b["cat"] for b in boxes if b is not None}

            # 1. Direct hit to an active box
            direct = [i for i in avail if cats[i] in active_cats]
            pick_direct = None
            if direct:
                if persona == "expert":
                    def score_direct(i):
                        u_act = 0
                        u_any = 0
                        for low in touches_lower[i]:
                            if low in occ_now:
                                u_any += 1
                                if cats[low] in active_cats:
                                    u_act += 1
                        return (u_act, u_any, rng.random())
                    pick_direct = max(direct, key=score_direct)
                else:
                    direct_in = [i for i in direct if in_view(i)]
                    if direct_in:
                        pick_direct = min(
                            direct_in,
                            key=lambda i: abs(metrics[i]["cx"] - cam_x) * 0.001 + rng.random() * 1.5,
                        )
                    elif rng.random() >= miss_offscreen_p:
                        pick_direct = min(
                            direct,
                            key=lambda i: abs(metrics[i]["cx"] - cam_x) * 0.001 + rng.random() * 1.5,
                        )

            if pick_direct is not None:
                rem_set.remove(pick_direct)
                rem_mask ^= (1 << pick_direct)
                for _low in touches_lower[pick_direct]:
                    if _low in occ_now and not is_occluded(_low, rem_mask):
                        occ_now.remove(_low)
                cam_x = metrics[pick_direct]["cx"]
                cat = cats[pick_direct]
                for bi, b in enumerate(boxes):
                    if b and b["cat"] == cat and b["need"] > 0:
                        b["need"] -= 1
                        if b["need"] == 0:
                            nxt = pop_next_cat(bi, cat)
                            boxes[bi] = {"cat": nxt["id"], "need": nxt["total"]} if nxt else None
                        break
                drain_slots()
                continue

            # 2. Move an exposed item to a temp slot (NO future queue lookahead)
            if persona == "expert":
                def score_slot_pick(i):
                    next_mask = rem_mask ^ (1 << i)
                    freed_active = 0
                    touches_active = 0
                    freed_any = 0
                    for low in touches_lower[i]:
                        if low in occ_now:
                            is_act = cats[low] in active_cats
                            if not is_occluded(low, next_mask):
                                freed_any += 1
                                if is_act:
                                    freed_active += 1
                            elif is_act:
                                touches_active += 1
                    same_in_slot = 1 if cats[i] in slots else 0
                    return (freed_active * 10 + touches_active * 3 + freed_any * 1.2 + same_in_slot * 0.4, rng.random())
                pick = max(avail, key=score_slot_pick)
            else:
                touch_act = []
                touch_any = []
                for i in avail:
                    t_act = False
                    t_any = False
                    for low in touches_lower[i]:
                        if low in occ_now:
                            t_any = True
                            if cats[low] in active_cats:
                                t_act = True
                                break
                    if t_act:
                        touch_act.append(i)
                    if t_any:
                        touch_any.append(i)

                use_noise = rng.random() < dig_noise_p
                if touch_act and not use_noise:
                    cand_in = [i for i in touch_act if in_view(i)]
                    pool = cand_in if (cand_in and rng.random() < 0.75) else touch_act
                    pick = rng.choice(pool)
                elif touch_any:
                    cand_in = [i for i in touch_any if in_view(i)]
                    pool = cand_in if (cand_in and rng.random() < 0.75) else touch_any
                    pick = max(pool, key=lambda i: (0.3 if cats[i] in slots else 0.0) + rng.random())
                else:
                    cand_in = [i for i in avail if in_view(i)]
                    pool = cand_in if cand_in else avail
                    pick = rng.choice(pool)

            rem_set.remove(pick)
            rem_mask ^= (1 << pick)
            for _low in touches_lower[pick]:
                if _low in occ_now and not is_occluded(_low, rem_mask):
                    occ_now.remove(_low)
            cam_x = metrics[pick]["cx"]
            slots.append(cats[pick])
            peak = max(peak, len(slots))
            drain_slots()

        return peak

    exp_2b = [run_once(random.Random(1000 + r), 2, "expert") for r in range(runs_2b)]
    exp_3b = [run_once(random.Random(2000 + r), 3, "expert") for r in range(runs_3b)]
    exp_avg_pk = sum(exp_2b) / len(exp_2b)
    exp_win5 = sum(1 for p in exp_2b if p <= 4) / len(exp_2b) * 100.0
    exp_win7 = sum(1 for p in exp_3b if p <= 6) / len(exp_3b) * 100.0

    norm_2b = [run_once(random.Random(3000 + r), 2, "normal") for r in range(40)]
    norm_3b = [run_once(random.Random(4000 + r), 3, "normal") for r in range(25)]
    norm_avg_pk = sum(norm_2b) / len(norm_2b)
    norm_win5 = sum(1 for p in norm_2b if p <= 4) / len(norm_2b) * 100.0
    norm_win7 = sum(1 for p in norm_3b if p <= 6) / len(norm_3b) * 100.0

    nov_3b = [run_once(random.Random(5000 + r), 3, "novice") for r in range(25)]
    nov_win7 = sum(1 for p in nov_3b if p <= 6) / len(nov_3b) * 100.0

    # Star rating anchored to Normal Human 5-slot win rate & 7-slot survival
    if exp_win7 < 95.0 or norm_win7 < 75.0:
        stars = 5
    elif norm_win5 >= 80.0:
        stars = 2
    elif norm_win5 >= 45.0:
        stars = 3
    elif norm_win5 >= 15.0 or norm_win7 >= 85.0:
        stars = 4
    else:
        stars = 5

    return {
        "exp_avg_pk": exp_avg_pk,
        "exp_win5": exp_win5,
        "exp_win7": exp_win7,
        "norm_avg_pk": norm_avg_pk,
        "norm_win5": norm_win5,
        "norm_win7": norm_win7,
        "nov_win7": nov_win7,
        "init_occ": init_occ_cnt,
        "stars": stars,
    }


def _fork_parallel_sim(check_ids, levels, asset_sizes, sp_mask_cache, hang_anch, edge_anch, n_workers):
    """Zero-semaphore fork+pipe worker pool (works in macOS sandbox where SemLock is blocked)."""
    import pickle
    chunks = [check_ids[i::n_workers] for i in range(n_workers)]
    chunks = [c for c in chunks if c]
    procs = []
    for chunk in chunks:
        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r_fd)
            for _, _pr in procs:
                try:
                    os.close(_pr)
                except OSError:
                    pass
            try:
                out = {}
                for lid in chunk:
                    lvl = levels[str(lid)]
                    bg_sz = asset_sizes.get(lvl["bg"], (1376, 768))
                    out[lid] = simulate_level_difficulty(
                        lvl, bg_sz, asset_sizes, sp_mask_cache, hang_anch, edge_anch
                    )
                payload = pickle.dumps(out, protocol=pickle.HIGHEST_PROTOCOL)
                with os.fdopen(w_fd, "wb") as wf:
                    wf.write(payload)
                os._exit(0)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                sys.stderr.flush()
                os._exit(1)
        else:
            os.close(w_fd)
            procs.append((pid, r_fd))

    # Concurrently drain all worker pipes via selectors to prevent >64KB pipe buffer deadlocks
    sel = selectors.DefaultSelector()
    bufs = {}
    for pid, r_fd in procs:
        os.set_blocking(r_fd, False)
        bufs[r_fd] = bytearray()
        sel.register(r_fd, selectors.EVENT_READ, pid)
    try:
        while sel.get_map():
            for key, _ in sel.select():
                fd = key.fd
                try:
                    chunk_b = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if chunk_b:
                    bufs[fd].extend(chunk_b)
                else:
                    sel.unregister(fd)
                    os.close(fd)
    finally:
        sel.close()

    results = {}
    for pid, r_fd in procs:
        _, status = os.waitpid(pid, 0)
        data_bytes = bytes(bufs[r_fd])
        if status != 0:
            print(f"[WARN] _fork_parallel_sim worker pid={pid} 异常退出 (status={status})，受影响关卡将回退串行校验", file=sys.stderr)
        elif data_bytes:
            results.update(pickle.loads(data_bytes))
    return results


def main():
    parser = argparse.ArgumentParser(description="《万物归位》关卡与工程规范自动门禁脚本")
    parser.add_argument("--levels", nargs="*", type=int, help="仅输出指定关卡详情（默认全部）")
    parser.add_argument("--diagnose", action="store_true", help="输出 Gate 8D 遮挡源与 Gate 9 越界明细（传 --levels 时自动开启）")
    parser.add_argument("--no-cache", action="store_true", help="忽略且不改写本地图片特征缓存，强制全量冷扫描")
    args = parser.parse_args()
    diagnose_mode = bool(args.diagnose or args.levels)

    errors = []
    warnings = []

    print("=" * 68)
    print("  《万物归位》工程规范自动门禁校验 (v5.0)")
    print("=" * 68)

    # Read index.html
    if not os.path.exists(INDEX_HTML):
        print(f"[FAIL] 找不到 {INDEX_HTML}")
        sys.exit(1)
    with open(INDEX_HTML, "r", encoding="utf-8") as f:
        html_text = f.read()

    # Gate 1: JS syntax & data extraction
    jsc_path = find_jsc()
    if not jsc_path:
        print("[FAIL] 未找到 macOS 内置 jsc 引擎")
        sys.exit(1)

    script_code = extract_script_from_html(html_text)
    ok, data, err_msg = run_jsc_syntax_and_extract(jsc_path, script_code)
    if not ok:
        print(f"[FAIL] Gate 1 失败: {err_msg}")
        sys.exit(1)
    print("[PASS] Gate 1 · JS 语法校验通过 (jsc -c RC=0)")

    assets_src = data["ASSETS_SRC"]
    for _vk, _vcfg in (data.get("COLOR_VARIANTS") or {}).items():
        _bk = _vcfg.get("base") if isinstance(_vcfg, dict) else None
        if _bk and _bk in assets_src and _vk not in assets_src:
            assets_src[_vk] = assets_src[_bk]
    levels = data["LEVELS"]
    meta_list = data["LEVEL_LIST_META"]
    item_en = data["ITEM_EN_MAP"]
    item_ipa = data["ITEM_IPA_MAP"]
    item_phrase = data["ITEM_PHRASE_MAP"]
    cat_en = data["CAT_EN_MAP"]

    target_ids = sorted(int(k) for k in levels.keys())
    if args.levels:
        check_ids = [i for i in target_ids if i in args.levels]
    else:
        check_ids = target_ids

    # Check LEVEL_LIST_META sync
    unlocked_meta = {m["id"] for m in meta_list if m.get("unlocked")}
    if unlocked_meta != set(target_ids):
        warnings.append(f"LEVEL_LIST_META 已解锁集合 {sorted(unlocked_meta)} 与 LEVELS 键 {target_ids} 不完全一致")

    # Asset existence & image dimensions cache
    asset_sizes = {}
    missing_assets = []
    for k, rel in assets_src.items():
        sz = get_image_size(rel)
        if sz is None:
            missing_assets.append(f"{k} -> {rel}")
        else:
            asset_sizes[k] = sz
    if missing_assets:
        errors.append(f"Gate 1 · 缺失资源文件 ({len(missing_assets)}): {', '.join(missing_assets[:8])}")
    else:
        print(f"[PASS] Gate 1 · 全部 {len(assets_src)} 个注册资源文件均存在于磁盘")

    # Gate 1B: Lock COLOR_VARIANTS = {} (all color variants must be offline pre-baked PNGs)
    m_cv = re.search(r"const COLOR_VARIANTS\s*=\s*\{(.*?)\};", script_code, re.S)
    cv_raw = re.sub(r"//[^\n]*|/\*.*?\*/", "", m_cv.group(1) if m_cv else "", flags=re.S).strip()
    if not m_cv or cv_raw:
        errors.append("Gate 1 · 严禁使用运行时 COLOR_VARIANTS 变色（须改为离线预烘焙 PNG）")
    else:
        print("[PASS] Gate 1 · 离线预烘焙变体锁死校验通过 (COLOR_VARIANTS = {})")

    # Gate 2: Box-to-item accounting + category purity + cross-level naming consistency
    cat_name_history = defaultdict(set)
    for lid in target_ids:
        lvl = levels[str(lid)]
        for c in lvl["categories"]:
            cat_name_history[c["id"]].add((c["name"], lid))

    for lid in check_ids:
        lvl = levels[str(lid)]
        title = lvl["title"]
        items = lvl["items"]
        cats = lvl["categories"]

        # Duplicate item IDs
        id_counts = Counter(it["id"] for it in items)
        dups = [k for k, v in id_counts.items() if v > 1]
        if dups:
            errors.append(f"L{lid}({title}) 存在重复物品 ID: {dups[:5]}")

        # Missing asset keys referenced by level
        if lvl["bg"] not in assets_src:
            errors.append(f"L{lid} 背景 '{lvl['bg']}' 未在 ASSETS_SRC 注册")
        for c in cats:
            if c["icon"] not in assets_src:
                errors.append(f"L{lid} 分类 '{c['name']}' 图标 '{c['icon']}' 未在 ASSETS_SRC 注册")
            if c["name"] in BANNED_CAT_NAMES:
                errors.append(f"L{lid} 分类名 '{c['name']}' 触碰禁用模糊/别称红线")
        for it in items:
            if it["img"] not in assets_src:
                errors.append(f"L{lid} 物品 '{it['id']}' 贴图 '{it['img']}' 未在 ASSETS_SRC 注册")

        # Count matching
        box_totals = Counter()
        for c in cats:
            box_totals[c["id"]] += c["total"]
        item_totals = Counter(it["cat"] for it in items)
        if sum(box_totals.values()) != len(items):
            errors.append(f"L{lid}({title}) 箱子总容量 {sum(box_totals.values())} != 物品总数 {len(items)}")
        all_cats = set(box_totals.keys()) | set(item_totals.keys())
        for cid in sorted(all_cats):
            if box_totals[cid] != item_totals[cid]:
                errors.append(f"L{lid}({title}) 分类 '{cid}' 箱子容量 {box_totals[cid]} != 物品数 {item_totals[cid]}")

    # Cross-level category Chinese name consistency check (blocking)
    name_inconsistent = []
    for cid, pairs in cat_name_history.items():
        names = {n for n, _ in pairs}
        if len(names) > 1:
            detail = ", ".join(f"L{l}:{n}" for n, l in sorted(pairs, key=lambda x: x[1]))
            name_inconsistent.append(f"{cid}({detail})")
            errors.append(f"Gate 2 · 分类 ID '{cid}' 跨关中文名不统一: {detail}")

    # Gate 2E: Global 1-category-1-icon binding & zero draped/furniture-hung box icons
    cat_icon_history = defaultdict(set)
    icon_to_cat_ids = defaultdict(set)
    draped_box_icons = []
    DRAPED_ICON_RE = re.compile(r"(?:^|_)(?:draped|chair|rack|hook|sofa)(?:_|$)")
    for lid in target_ids:
        for c in levels[str(lid)]["categories"]:
            cid, ic = c["id"], c["icon"]
            cat_icon_history[cid].add(ic)
            icon_to_cat_ids[ic].add(cid)
            if DRAPED_ICON_RE.search(ic) or ic.endswith("_hung"):
                draped_box_icons.append(f"L{lid}:{cid}({ic})")
    multi_icon_cats = [f"{cid}:{sorted(ics)}" for cid, ics in sorted(cat_icon_history.items()) if len(ics) > 1]
    shared_cat_icons = [f"{ic}:{sorted(cids)}" for ic, cids in sorted(icon_to_cat_ids.items()) if len(cids) > 1]
    if multi_icon_cats:
        errors.append(f"Gate 2E · 存在跨关多图标分类 ({len(multi_icon_cats)}个): {', '.join(multi_icon_cats[:6])}")
    if shared_cat_icons:
        errors.append(f"Gate 2E · 存在跨分类共用同一盒子图标 ({len(shared_cat_icons)}个): {', '.join(shared_cat_icons[:6])}")
    if draped_box_icons:
        errors.append(f"Gate 2E · 禁止使用挂放/搭边变形图作盒子图标 ({len(draped_box_icons)}处): {', '.join(draped_box_icons[:6])}")
    if not name_inconsistent and not multi_icon_cats and not shared_cat_icons and not draped_box_icons:
        print(f"[PASS] Gate 2E · 全关命名与盒子图标「一类一图」校验通过（{len(cat_icon_history)} 分类 = {len(icon_to_cat_ids)} 唯一图标）")

    # Gate 2F: Flag wide-level categories whose box icon sprite (including same-item recolors)
    # has 0 items when <=2 distinct labels exist. Blocking for L67+, advisory WARN for L4-L66.
    missing_icon_warn = []
    missing_icon_blocking = []
    for lid in check_ids:
        if lid <= 3:
            continue
        lvl_obj = levels[str(lid)]
        seen_cids = set()
        for c in lvl_obj["categories"]:
            cid, ic = c["id"], c["icon"]
            if cid in seen_cids or cid in GATE2F_GENERIC_ICON_CATS:
                continue
            seen_cids.add(cid)
            c_items = [it for it in lvl_obj["items"] if it["cat"] == cid]
            imgs_here = {it["img"] for it in c_items}
            labels_here = {it["label"] for it in c_items}
            icon_stem = sprite_color_stem(ic)
            stems_here = {sprite_color_stem(img) for img in imgs_here}
            if len(labels_here) <= 2 and ic not in imgs_here and icon_stem not in stems_here:
                entry = f"L{lid}:{cid}(icon={ic}, only={'+'.join(sorted(labels_here))})"
                if lid >= 67:
                    missing_icon_blocking.append(entry)
                else:
                    missing_icon_warn.append(entry)
    if missing_icon_blocking:
        errors.append(f"Gate 2F · 新主题单/双物品分类缺少盒子图标实物 ({len(missing_icon_blocking)}处): {', '.join(missing_icon_blocking[:12])}")
    if missing_icon_warn:
        warnings.append(f"Gate 2F · 宽幅关单/双物品分类缺少盒子图标实物 ({len(missing_icon_warn)}处): {', '.join(missing_icon_warn[:20])}")
    if not missing_icon_blocking and not missing_icon_warn:
        print("[PASS] Gate 2F · 宽幅关单/双物品分类盒子图标实物可见性校验通过")

    # Gate 2G: Multi-variant 50/50 mixing check (existing sibling variants L67+, high-frequency mono sprites L79+)
    _g2g_color_suffixes = {
        "red", "blue", "green", "yellow", "orange", "teal", "pink", "purple", "amber", "berry",
        "copper", "walnut", "gold", "warm", "brown", "navy", "olive", "tan", "white", "black",
        "sage", "silver", "cream", "mint", "coral", "grey", "gray", "cyan", "rose", "indigo"
    }
    _g2g_mono_allow = {
        "paper_bag", "win_firewood", "mkt_honey", "win_gingerbread", "ws_flour_bag", "ws_wood_board", "ws_light_bulb"
    }
    _g2g_groups = defaultdict(set)
    for _sk in assets_src:
        if assets_src[_sk].split("?")[0].startswith("assets/bg/") or _sk.startswith("draped_edge_") or "_hung" in _sk:
            continue
        _base = _sk
        _parts = _sk.split("_")
        if len(_parts) >= 2 and _parts[-1] in _g2g_color_suffixes:
            _cand = "_".join(_parts[:-1])
            if _cand in assets_src:
                _base = _cand
        _g2g_groups[_base].add(_sk)
    _g2g_unmixed = []
    _g2g_mono_err = []
    for lid in check_ids:
        if lid < 67:
            continue
        lv = levels[str(lid)]
        by_cat = defaultdict(Counter)
        for it in lv["items"]:
            if it.get("hookX") is not None or it.get("edgeX") is not None or it["img"].startswith("draped_edge_"):
                continue
            by_cat[it["cat"]][it["img"]] += 1
        for cid, cnts in sorted(by_cat.items()):
            tot = sum(cnts.values())
            if len(cnts) == 1:
                only_img = next(iter(cnts))
                # Check if sibling color variant exists in assets_src
                sib_grp = None
                for _b, _gs in _g2g_groups.items():
                    if only_img in _gs and len(_gs) >= 2:
                        sib_grp = _gs
                        break
                if sib_grp and tot >= 4:
                    _g2g_unmixed.append(f"L{lid}:{cid}({only_img}×{tot}, 库中有{sorted(sib_grp - {only_img})})")
                elif lid >= 79 and tot >= 8 and only_img not in _g2g_mono_allow:
                    _g2g_mono_err.append(f"L{lid}:{cid}({only_img}×{tot})")
    if _g2g_unmixed:
        errors.append(f"Gate 2G · 库中已有同款换色变体却未在单关内 50/50 混排 ({len(_g2g_unmixed)}处): {', '.join(_g2g_unmixed[:8])}")
    if _g2g_mono_err:
        errors.append(f"Gate 2G · 新主题单关高频分类 (≥8件) 仅用单张贴图，须增配离线换色变体 50/50 混排 ({len(_g2g_mono_err)}处): {', '.join(_g2g_mono_err[:8])}")
    if not _g2g_unmixed and not _g2g_mono_err:
        print("[PASS] Gate 2G · 高频单品多色变体混排校验通过")

    # Gate 2B: Reverse uniqueness check (1 sprite img = 1 canonical category across all levels)
    LEGACY_ITEM_CAT_ALLOWLIST = {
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
    img_to_cats = defaultdict(lambda: defaultdict(list))
    for _lid in sorted(levels.keys(), key=int):
        for _it in levels[_lid]["items"]:
            img_to_cats[_it["img"]][_it["cat"]].append(f"L{_lid}")
    for _img, _cmap in sorted(img_to_cats.items()):
        if len(_cmap) > 1:
            allowed = LEGACY_ITEM_CAT_ALLOWLIST.get(_img, set())
            if not set(_cmap.keys()).issubset(allowed):
                detail = ", ".join(f"{c}({','.join(sorted(set(ls))[:3])})" for c, ls in sorted(_cmap.items()))
                errors.append(f"Gate 2 · 单品跨关串类违规: 贴图 '{_img}' 出现在多个分类 [{detail}]")

    # Gate 2C & 2D: Same-level near-duplicate category conflict & wide-level category count cap (<= 15)
    CONFLICTING_CAT_PAIRS = [
        ("plush", "toy_dino", "毛绒玩偶×恐龙玩偶"),
        ("blocks", "toy_brick_kit", "积木玩具×积木模型"),
        ("can", "tropical_drink", "饮料×热带特饮"),
        ("ice_treat", "sweet", "冰棒冷饮×甜点糖果"),
        ("auto_part", "mech_part", "汽车部件×机械零件"),
        ("towel", "blanket", "浴巾浴袍×毛毯"),
        ("snack", "park_snack", "零食×游园小食"),
        ("cups", "mug", "水杯×马克杯"),
        ("book", "pic_book", "书籍×绘本图书"),
        ("bakery", "breakfast", "烘焙点心×早餐"),
        ("hat", "safety_gear", "帽子×安全防护"),
        # 父子同台互斥红线 (v5.13.5)：禁止宽泛上位大类与同领域细分品类同关混排
        ("art", "ws_paint_tube", "美工用品×颜料管"),
        ("art", "ws_palette", "美工用品×调色盘"),
        ("art", "ws_paint_can", "美工用品×颜料罐"),
        ("art", "ws_canvas", "美工用品×油画布"),
        ("art", "ws_easel", "美工用品×画架"),
        ("bakery", "ws_toast", "烘焙点心×吐司"),
        ("bakery", "ws_donut", "烘焙点心×甜甜圈"),
        ("bakery", "gingerbread", "烘焙点心×姜饼人"),
        ("kitchenware", "ws_baking_tray", "厨具×烤盘"),
        ("kitchenware", "ws_kitchen_scale", "厨具×厨房秤"),
        ("kitchenware", "ws_oven", "厨具×迷你烤箱"),
        ("sweet", "ws_candy_jar", "甜点糖果×糖果罐"),
        ("sweet", "gingerbread", "甜点糖果×姜饼人"),
    ]
    IMPLICIT_COMPOUND_OR_MATERIAL_CATS = {"toy_doll", "toy_spin", "toy_wood"}
    g2c_hits = []
    g2d_over = []
    g2d_compound = []
    g2d_share = []
    g2d_adj = []
    g2d_box_over = []
    for lid in check_ids:
        lvl = levels[str(lid)]
        cats_seq = [c["id"] for c in lvl["categories"]]
        for c in lvl["categories"]:
            if int(c.get("total", 0)) > 6:
                g2d_box_over.append(f"L{lid}:{c['id']}({c['total']}>6)")
        ucats = set(cats_seq)
        for a, b, label in CONFLICTING_CAT_PAIRS:
            if a in ucats and b in ucats:
                g2c_hits.append(f"L{lid}({label})")
        if lvl.get("allowPan") and len(ucats) > 15:
            g2d_over.append(f"L{lid}({len(ucats)}类>15)")
        for c_id in sorted(ucats & IMPLICIT_COMPOUND_OR_MATERIAL_CATS):
            g2d_compound.append(f"L{lid}:{c_id}")
        if lvl.get("allowPan") and cats_seq:
            top_cid, top_cnt = Counter(cats_seq).most_common(1)[0]
            if top_cnt / len(cats_seq) > 0.30:
                g2d_share.append(f"L{lid}:{top_cid}({top_cnt}/{len(cats_seq)})")
            adj_cnt = sum(1 for i in range(1, len(cats_seq)) if cats_seq[i] == cats_seq[i - 1])
            if adj_cnt > 0:
                g2d_adj.append(f"L{lid}({adj_cnt}处)")
    if g2c_hits:
        errors.append(f"Gate 2C · 同关近亲分类冲突 ({len(g2c_hits)}处): {', '.join(g2c_hits[:12])}" + ("..." if len(g2c_hits) > 12 else ""))
    else:
        print("[PASS] Gate 2C · 同关近亲分类零冲突校验通过")
    if g2d_over:
        errors.append(f"Gate 2D · 宽幅关品类数超 15 类上限 ({len(g2d_over)}关): {', '.join(g2d_over)}")
    else:
        print("[PASS] Gate 2D · 全部宽幅关独立品类数 <= 15 校验通过")
    if g2d_compound:
        errors.append(f"Gate 2D · 隐形复合/按材质分类违规 ({len(g2d_compound)}处): {', '.join(g2d_compound[:10])}" + ("..." if len(g2d_compound) > 10 else ""))
    if g2d_share:
        errors.append(f"Gate 2D · 单品类箱数占比 > 30% ({len(g2d_share)}关): {', '.join(g2d_share)}")
    else:
        print("[PASS] Gate 2D · 全部宽幅关单品类箱数占比 <= 30% 校验通过")
    if g2d_adj:
        errors.append(f"Gate 2D · 箱队列存在静态相邻同品类 ({len(g2d_adj)}关): {', '.join(g2d_adj)}")
    else:
        print("[PASS] Gate 2D · 全部宽幅关箱队列零静态相邻同品类校验通过")
    if g2d_box_over:
        errors.append(f"Gate 2D · 单箱件数超 6 件上限 ({len(g2d_box_over)}处): {', '.join(g2d_box_over[:8])}")
    else:
        print("[PASS] Gate 2D · 全关单箱上限 <= 6 校验通过")

    # Shared 18×18 pixel mask cache + anchor tables (used by both Gate 4 and Gate 8D)
    from PIL import Image as _PilImage
    _hang_anch = ig.load_hang_anchors(script_code)
    _edge_anch = ig.load_edge_anchors(script_code)
    _sp_alpha, _sp_dims, _sp_pts = {}, {}, {}

    def _ensure_sp_mask(ik):
        if ik in _sp_alpha:
            return
        _rel = assets_src.get(ik, "").split("?")[0]
        _im = _PilImage.open(os.path.join(ROOT_DIR, _rel)).convert("RGBA")
        _w, _h = _im.size
        _sp_dims[ik] = (_w, _h)
        _al = _im.tobytes("raw", "A")
        _sp_alpha[ik] = _al
        _pts = []
        for _gx in range(18):
            _uf = (_gx + 0.5) / 18.0
            _u = min(_w - 1, int(_uf * _w))
            for _gy in range(18):
                _vf = (_gy + 0.5) / 18.0
                _v = min(_h - 1, int(_vf * _h))
                if _al[_v * _w + _u] > 25:
                    _pts.append((_uf - 0.5, _vf - 0.5))
        _sp_pts[ik] = _pts

    _sp_mask_cache = (_sp_alpha, _sp_dims, _sp_pts, _ensure_sp_mask)

    # Gate 3 & 4: 4-tier physical scale + 400x540 rendered px width + 3-persona real pixel-mask difficulty
    print("\n--- 关卡尺寸、像素宽度与三类真人画像难度总表 (18×18 真实像素遮挡) ---")
    print(f"{'关卡':<13} {'件数':>4} {'均宽px':>6} {'初遮挡':>6} {'老手5槽':>7} {'老手7槽':>7} {'普通5槽':>7} {'普通7槽':>7} {'新手7槽':>7} {'体感':>4}")
    print("-" * 88)

    wide_benchmark_px = defaultdict(dict)  # sprite_key -> {lid: avg_px}
    wide_pan_errors = []

    # Pre-warm 18x18 sprite masks once, then run Gate 4 simulations in parallel across levels (bit-for-bit identical)
    for _lid in check_ids:
        for _it in levels[str(_lid)]["items"]:
            _ensure_sp_mask(_it["img"])
    _sim_by_lid = {}
    if len(check_ids) >= 4 and hasattr(os, "fork"):
        try:
            _n_workers = min(os.cpu_count() or 4, len(check_ids), 8)
            _sim_by_lid = _fork_parallel_sim(
                check_ids, levels, asset_sizes, _sp_mask_cache, _hang_anch, _edge_anch, _n_workers
            )
        except OSError:
            _sim_by_lid = {}

    for lid in check_ids:
        lvl = levels[str(lid)]
        title = lvl["title"]
        items = lvl["items"]
        is_wide = bool(lvl.get("allowPan"))
        bg_sz = asset_sizes.get(lvl["bg"], (1376, 768))
        bg_w, bg_h = bg_sz
        aspect = bg_w / bg_h
        if aspect >= 1.75:
            if not lvl.get("allowPan"):
                wide_pan_errors.append(f"L{lid}(缺allowPan)")
            if lid >= 49 and (not lvl.get("allowPinchZoom") or float(lvl.get("worldWidthRatio", 1.0)) < 1.8):
                wide_pan_errors.append(f"L{lid}(AR={aspect:.2f}缺allowPinchZoom或worldWidthRatio<1.8)")
        dw = VIEWPORT_H * aspect if (VIEWPORT_W / VIEWPORT_H) <= aspect else VIEWPORT_W

        non_draped_w = [it["w"] for it in items if not is_draped_sprite(it["img"])]
        min_w = min(non_draped_w) if non_draped_w else 0
        max_w = max(non_draped_w) if non_draped_w else 0
        ratio = (max_w / min_w) if min_w > 0 else 0

        px_widths = [(it["w"] / 100.0) * dw if it.get("bgAligned") else (it["w"] / 100.0) * VIEWPORT_W for it in items]
        avg_px = sum(px_widths) / len(px_widths) if px_widths else 0

        if is_wide:
            # 4-tier scale redline for wide levels
            if min_w < 2.4 or max_w > 8.8:
                errors.append(f"L{lid}({title}) 非垂挂物品 w 超出宽屏红线 [2.4%, 8.8%]: 实际 [{min_w:.2f}%, {max_w:.2f}%]")
            if ratio > 4.5:
                errors.append(f"L{lid}({title}) 宽屏 max/min 尺寸比 {ratio:.2f}x > 4.5x")
            if avg_px < 42.0:
                errors.append(f"L{lid}({title}) 400×540 视口物品均宽 {avg_px:.1f}px < 42.0px（整体偏小，建议垂直裁切去留白）")
            if lid >= 7 and aspect < 1.85:
                warnings.append(f"L{lid}({title}) 底图宽高比 {aspect:.2f} < 1.85，建议紧凑裁切至 2.0–2.1")

            # Collect cross-level reused item pixel widths
            for sp_key, _ in CROSS_LEVEL_BENCHMARKS:
                matched = [(it["w"] / 100.0) * dw for it in items if it["img"] == sp_key]
                if matched:
                    wide_benchmark_px[sp_key][lid] = sum(matched) / len(matched)

        # 3-persona real pixel-mask difficulty simulation
        sim = _sim_by_lid.get(lid) or simulate_level_difficulty(
            lvl, bg_sz, asset_sizes, _sp_mask_cache, _hang_anch, _edge_anch
        )
        stars = sim["stars"]
        if is_wide and lid >= 3:
            if sim["exp_win7"] < 95.0:
                errors.append(f"Gate 4 · L{lid}({title}) 老手 3箱7槽 胜率仅 {sim['exp_win7']:.0f}% < 95%（全解锁仍有卡死风险）")
            elif sim["norm_win7"] < 75.0:
                errors.append(f"Gate 4 · L{lid}({title}) 普通玩家全解锁 3箱7槽 胜率仅 {sim['norm_win7']:.0f}% < 75%（存在卡死风险）")
            elif lid >= 4 and stars > 4:
                errors.append(f"Gate 4 · L{lid}({title}) 真人模拟综合难度 {stars}★ > 4★ 红线（普通5槽 {sim['norm_win5']:.0f}% / 7槽 {sim['norm_win7']:.0f}%）")
        if is_wide:
            eff_tier = max(stars, 4 if len(items) >= 120 else (3 if len(items) >= 110 else 2))
            min_cats = 11 if eff_tier >= 4 else (10 if eff_tier == 3 else 9)
            ucats_cnt = len({c["id"] for c in lvl["categories"]})
            if ucats_cnt < min_cats:
                msg = f"L{lid}({title}) {eff_tier}★档品类数 {ucats_cnt} < {min_cats} 下限"
                if lid >= 49:
                    errors.append(f"Gate 2D · {msg}")
                else:
                    warnings.append(f"Gate 2D · 历史存量{msg}")

        label = f"L{lid} {title[:5]}"
        occ_str = f"{sim['init_occ']}/{len(items)}"
        print(
            f"{label:<13} {len(items):>4} {avg_px:>5.1f}p {occ_str:>6} "
            f"{sim['exp_win5']:>6.0f}% {sim['exp_win7']:>6.0f}% {sim['norm_win5']:>6.0f}% "
            f"{sim['norm_win7']:>6.0f}% {sim['nov_win7']:>6.0f}% {stars:>3}★"
        )

    if wide_pan_errors:
        errors.append(f"Gate 3 · 宽幅底图(AR>=1.75)漏配横移/缩放开关 ({len(wide_pan_errors)}处): {', '.join(wide_pan_errors[:8])}")
    else:
        print("[PASS] Gate 3 · 宽幅底图横移/缩放开关配置校验通过")

    # Print cross-level reused item pixel width comparison
    wide_ids = [lid for lid in check_ids if levels[str(lid)].get("allowPan")]
    if len(wide_ids) >= 2:
        print("\n--- 跨宽幅关复用物品渲染宽度对照 (400×540 视口, px) ---")
        header = f"{'物品':<12}" + "".join(f"{'L'+str(l):>8}" for l in wide_ids)
        print(header)
        print("-" * len(header))
        for sp_key, zh in CROSS_LEVEL_BENCHMARKS:
            row_vals = wide_benchmark_px.get(sp_key, {})
            if not row_vals:
                continue
            cells = "".join(f"{row_vals[l]:>7.1f}p" if l in row_vals else f"{'--':>8}" for l in wide_ids)
            print(f"{zh:<12}{cells}")

    # Gate 5: Strict American English, General American IPA, and Phrase 100% coverage
    missing_en = set()
    missing_ipa = set()
    missing_phrase = set()
    missing_cat_en = set()

    for lid in target_ids:
        lvl = levels[str(lid)]
        for it in lvl["items"]:
            lbl = it["label"]
            en = item_en.get(lbl)
            if not en:
                missing_en.add((lid, lbl))
            else:
                if not item_ipa.get(en):
                    missing_ipa.add(en)
                ph = item_phrase.get(en)
                if not ph or not ph.get("en") or not ph.get("zh"):
                    missing_phrase.add(en)
        for c in lvl["categories"]:
            cm = cat_en.get(c["id"])
            if not cm or not cm.get("label") or not cm.get("ipa") or not cm.get("audio"):
                missing_cat_en.add((lid, c["id"], c["name"]))

    if missing_en:
        errors.append(f"Gate 5 · 缺少 ITEM_EN_MAP 英文映射: {sorted(missing_en)[:8]}")
    if missing_ipa:
        errors.append(f"Gate 5 · 缺少 ITEM_IPA_MAP 美式音标: {sorted(missing_ipa)[:8]}")
    if missing_phrase:
        errors.append(f"Gate 5 · 缺少 ITEM_PHRASE_MAP 日常短语: {sorted(missing_phrase)[:8]}")
    if missing_cat_en:
        errors.append(f"Gate 5 · 缺少 CAT_EN_MAP 分类英文/音标: {sorted(missing_cat_en)[:8]}")

    # Check RP IPA symbols & British vocabulary
    rp_hits = []
    for word, ipa in item_ipa.items():
        for sym in RP_IPA_PATTERNS:
            if sym in ipa:
                rp_hits.append(f"{word}:{ipa}")
    for cid, meta in cat_en.items():
        ipa = meta.get("ipa", "")
        for sym in RP_IPA_PATTERNS:
            if sym in ipa:
                rp_hits.append(f"cat:{cid}:{ipa}")
    if rp_hits:
        errors.append(f"Gate 5 · 检测到英式 RP 音标符号: {rp_hits[:6]}")

    uk_hits = []
    all_en_texts = (
        [(f"word:{w}", w) for w in item_en.values()]
        + [(f"phrase:{k}", v.get("en", "")) for k, v in item_phrase.items()]
        + [(f"cat:{k}", v.get("label", "")) for k, v in cat_en.items()]
    )
    for tag, txt in all_en_texts:
        for pat in BRITISH_VOCAB_BLACKLIST:
            if re.search(pat, txt, flags=re.I):
                uk_hits.append(f"{tag}='{txt}'")
    if uk_hits:
        errors.append(f"Gate 5 · 检测到英式词汇/拼写: {uk_hits[:6]}")

    # Gate 5B: Dead ITEM_EN_MAP keys + Title Case consistency + conflicting sprite-label check
    live_labels = {it["label"] for lid in target_ids for it in levels[str(lid)]["items"]}
    dead_en_keys = sorted(set(item_en.keys()) - live_labels)
    if dead_en_keys:
        errors.append(f"Gate 5 · ITEM_EN_MAP 存在未被引用的死条目 ({len(dead_en_keys)}): {dead_en_keys[:8]}")
    non_title_ens = sorted({en for en in item_en.values() if en and en[0].islower()})
    if non_title_ens:
        errors.append(f"Gate 5 · ITEM_EN_MAP 存在未按首字母大写(Title Case)规范的词条 ({len(non_title_ens)}): {non_title_ens[:8]}")
    else:
        print(f"[PASS] Gate 5 · 词表纯净度校验通过（0 死条目、{len(set(item_en.values()))} 条纯美式 Title Case 全覆盖）")

    # Guard against color/shape-mismatched sprite labels (e.g., coral sunglasses labeled black, plain pink bag labeled dino)
    STRICT_UNIQUE_LABEL_SPRITES = {"beach_sunglasses_coral", "kg_bag_hung"}
    sprite_labels = defaultdict(set)
    for lid in target_ids:
        for it in levels[str(lid)]["items"]:
            sprite_labels[it["img"]].add(it["label"])
    bad_sp_lbl = [f"{k}:{sorted(sprite_labels[k])}" for k in sorted(STRICT_UNIQUE_LABEL_SPRITES) if len(sprite_labels[k]) > 1]
    if bad_sp_lbl:
        errors.append(f"Gate 5 · 贴图与中文标签冲突: {', '.join(bad_sp_lbl)}")

    # Gate 6: Critical UI / Modal z-index checks
    if 'id="quiz-modal"' not in html_text or "z-[70]" not in html_text:
        errors.append("Gate 6 · #quiz-modal 缺失或未设置 z-[70] 层级（可能被结算弹窗遮挡）")
    if 'id="word-dock"' not in html_text:
        errors.append("Gate 6 · 缺失 #word-dock 双行常驻词条栏")
    if 'id="victory-ceremony-layer"' not in html_text or 'z-index: 45' not in html_text:
        errors.append("Gate 6 · #victory-ceremony-layer 缺失内联 z-index: 45 兜底")
    if 'id="btn-back-to-result"' not in html_text or 'z-index: 46' not in html_text:
        errors.append("Gate 6 · #btn-back-to-result 缺失内联 z-index: 46 兜底")

    # Gate 7: Sprite Hygiene (pure connected-component area cache + live threshold evaluation in Python)
    swift_gate7_areas = r'''
import Foundation
import CoreGraphics
import ImageIO

let inPath = CommandLine.arguments[1]
let outPath = CommandLine.arguments[2]
guard let data = try? Data(contentsOf: URL(fileURLWithPath: inPath)),
      let pairs = try? JSONSerialization.jsonObject(with: data) as? [[String]] else { exit(1) }
var result: [String: [Int]] = [:]
let cs = CGColorSpaceCreateDeviceRGB()
for pair in pairs {
    let f = pair[0], path = pair[1]
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
          let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else { result[f] = [-1]; continue }
    let w = cg.width, h = cg.height
    var buf = [UInt8](repeating: 0, count: w * h * 4)
    guard let ctx = CGContext(data: &buf, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: cs, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { result[f] = [-1]; continue }
    ctx.draw(cg, in: CGRect(x: 0, y: 0, width: w, height: h))
    var mask = [Bool](repeating: false, count: w * h)
    for i in 0..<(w * h) { if buf[i * 4 + 3] > 20 { mask[i] = true } }
    var visited = [Bool](repeating: false, count: w * h)
    var areas: [Int] = []
    var stack = [Int]()
    stack.reserveCapacity(4096)
    for i in 0..<(w * h) {
        if !mask[i] || visited[i] { continue }
        visited[i] = true
        stack.removeAll(keepingCapacity: true)
        stack.append(i)
        var area = 0
        while let cur = stack.popLast() {
            area += 1
            let cx = cur % w, cy = cur / w
            for dy in -1...1 {
                let ny = cy + dy
                if ny < 0 || ny >= h { continue }
                for dx in -1...1 {
                    if dx == 0 && dy == 0 { continue }
                    let nx = cx + dx
                    if nx < 0 || nx >= w { continue }
                    let nidx = ny * w + nx
                    if mask[nidx] && !visited[nidx] { visited[nidx] = true; stack.append(nidx) }
                }
            }
        }
        areas.append(area)
    }
    areas.sort(by: >)
    result[f] = areas
}
let outData = try JSONSerialization.data(withJSONObject: result)
try outData.write(to: URL(fileURLWithPath: outPath))
'''
    G7_EXTRACTOR_VER = f"g7_cg_{hashlib.sha256(swift_gate7_areas.encode('utf-8')).hexdigest()[:10]}"
    _g7_cache_dir = os.path.join(ROOT_DIR, "scripts", ".cache")
    os.makedirs(_g7_cache_dir, exist_ok=True)
    _g7_cache_path = os.path.join(_g7_cache_dir, "gate7_metrics_v1.json")
    _g7_bin_path = os.path.join(_g7_cache_dir, f"gate7_speckle_{G7_EXTRACTOR_VER}")
    _g7_sprites_dir = os.path.join(ROOT_DIR, "assets", "sprites")
    _g7_pngs = sorted(f for f in os.listdir(_g7_sprites_dir) if f.endswith(".png")) if os.path.isdir(_g7_sprites_dir) else []

    _g7_cache_files = {}
    if not args.no_cache and os.path.exists(_g7_cache_path):
        try:
            _raw_c = json.load(open(_g7_cache_path, "r", encoding="utf-8"))
            if _raw_c.get("extractor_ver") == G7_EXTRACTOR_VER:
                _g7_cache_files = _raw_c.get("files", {})
        except Exception:
            _g7_cache_files = {}

    _g7_stats = {}
    _g7_dirty = []
    for _fn in _g7_pngs:
        _fp = os.path.join(_g7_sprites_dir, _fn)
        _st_info = os.stat(_fp)
        _g7_stats[_fn] = (_st_info.st_mtime_ns, _st_info.st_size)
        _ce = _g7_cache_files.get(_fn)
        if args.no_cache or not _ce or _ce.get("mtime_ns") != _st_info.st_mtime_ns or _ce.get("size") != _st_info.st_size:
            _g7_dirty.append([_fn, _fp])

    # Evict dirty entries before scanning so stale cached metrics can never survive a decode error
    for _fn, _ in _g7_dirty:
        _g7_cache_files.pop(_fn, None)

    _g7_scan_ok = True
    _g7_scan_err = ""
    _g7_corrupt = []
    if _g7_dirty:
        with tempfile.TemporaryDirectory() as _td:
            _in_json = os.path.join(_td, "in.json")
            _out_json = os.path.join(_td, "out.json")
            with open(_in_json, "w", encoding="utf-8") as _f:
                json.dump(_g7_dirty, _f)
            # Compile optimized native binary atomically; fall back to swift interpreter if swiftc fails
            if not os.path.exists(_g7_bin_path):
                _sw_src = os.path.join(_td, "g7.swift")
                with open(_sw_src, "w", encoding="utf-8") as _sf:
                    _sf.write(swift_gate7_areas)
                _tmp_bin = f"{_g7_bin_path}.tmp.{os.getpid()}"
                _cmp = subprocess.run(["swiftc", "-O", _sw_src, "-o", _tmp_bin], capture_output=True, text=True)
                if _cmp.returncode == 0 and os.path.exists(_tmp_bin):
                    os.replace(_tmp_bin, _g7_bin_path)
                elif os.path.exists(_tmp_bin):
                    try:
                        os.unlink(_tmp_bin)
                    except OSError:
                        pass
            if os.path.exists(_g7_bin_path):
                _g7_res = subprocess.run([_g7_bin_path, _in_json, _out_json], capture_output=True, text=True)
            else:
                _sw_src = os.path.join(_td, "g7.swift")
                with open(_sw_src, "w", encoding="utf-8") as _sf:
                    _sf.write(swift_gate7_areas)
                _g7_res = subprocess.run(["swift", _sw_src, _in_json, _out_json], capture_output=True, text=True)
            if _g7_res.returncode == 0 and os.path.exists(_out_json):
                _scanned = json.load(open(_out_json, "r", encoding="utf-8"))
                for _fn, _ in _g7_dirty:
                    _areas = _scanned.get(_fn)
                    if _areas is None or _areas == [-1]:
                        _g7_corrupt.append(_fn)
                    else:
                        _mt, _sz = _g7_stats[_fn]
                        _g7_cache_files[_fn] = {"mtime_ns": _mt, "size": _sz, "areas": _areas}
            else:
                _g7_scan_ok = False
                _g7_scan_err = (_g7_res.stderr or _g7_res.stdout or "").strip()[:160]

    if _g7_scan_ok:
        _live_set = set(_g7_pngs)
        _had_stale = any(k not in _live_set for k in _g7_cache_files)
        if not args.no_cache and (_g7_dirty or _had_stale):
            _g7_cache_files = {k: v for k, v in _g7_cache_files.items() if k in _live_set}
            _tmp_cache = f"{_g7_cache_path}.tmp.{os.getpid()}"
            try:
                with open(_tmp_cache, "w", encoding="utf-8") as _cf:
                    json.dump({"extractor_ver": G7_EXTRACTOR_VER, "files": _g7_cache_files}, _cf)
                os.replace(_tmp_cache, _g7_cache_path)
            except Exception:
                if os.path.exists(_tmp_cache):
                    try:
                        os.unlink(_tmp_cache)
                    except OSError:
                        pass
        _g7_issues = []
        _corrupt_set = set(_g7_corrupt)
        for _fn in _g7_pngs:
            if _fn in _corrupt_set:
                continue
            _entry = _g7_cache_files.get(_fn)
            if _entry is None:
                _g7_corrupt.append(_fn)
                continue
            _areas = _entry.get("areas", [])
            _main_area = _areas[0] if _areas else 0
            _thresh = max(1, int(float(_main_area) * 0.015))
            _debris = [a for a in _areas[1:] if a < _thresh]
            if _debris:
                _g7_issues.append(f"{_fn}:{len(_debris)}speckles({sum(_debris)}px)")
        if _g7_corrupt:
            errors.append(f"Gate 7 · 贴图损坏或无法解码 ({len(_g7_corrupt)}张): {', '.join(sorted(_g7_corrupt)[:8])}")
        if _g7_issues:
            errors.append(f"Gate 7 · 贴图存在游离碎点/孤岛像素: {', '.join(_g7_issues)}")
        if not _g7_corrupt and not _g7_issues:
            print("[PASS] Gate 7 · 全部精灵贴图连通域洁净度校验通过（零游离碎点）")
    else:
        errors.append(f"Gate 7 · 精灵碎点扫描执行失败（swift/二进制异常）{(': ' + _g7_scan_err) if _g7_scan_err else ''}")

    # Check hookX/hookY items have HANG_ANCHORS registered & enforce Gate 7D hook z-layer (1-8) for L55+
    hang_keys = set(re.findall(r"([a-zA-Z0-9_]+)\s*:\s*\[\s*[\d.]+\s*,\s*[\d.]+\s*\]", script_code))
    missing_hang = []
    hook_z_errors = []
    for lid in target_ids:
        for it in levels[str(lid)]["items"]:
            if it.get("hookX") is not None:
                if it["img"] not in hang_keys:
                    missing_hang.append(f"L{lid}:{it['id']}({it['img']})")
                if lid >= 55 and lid in check_ids:
                    z_val = float(it.get("z", 0))
                    if not (1 <= z_val <= 8):
                        hook_z_errors.append(f"L{lid}:{it['id']}({it['img']},z={int(z_val)})")
    if missing_hang:
        errors.append(f"Gate 7 · 使用 hookX/hookY 的挂件未在 HANG_ANCHORS 注册: {missing_hang[:6]}")
    if hook_z_errors:
        errors.append(f"Gate 7D · 后墙/挂架挂件 z 层级违规 (L55+ 要求 1<=z<=8): {hook_z_errors[:6]}")

    # Check all draped_edge_* items declare edgeX/edgeY/edgeDir, register in EDGE_ANCHORS, and match flipX
    edge_map = {}
    for m_e in re.finditer(r"([a-zA-Z0-9_]+)\s*:\s*\[\s*[\d.]+\s*,\s*[\d.]+\s*,\s*'([^']+)'\s*\]", script_code):
        edge_map[m_e.group(1)] = m_e.group(2).replace("\\\\", "\\")
    edge_errors = []
    for lid in target_ids:
        for it in levels[str(lid)]["items"]:
            img_k = it["img"]
            if img_k.startswith("draped_edge_"):
                if img_k not in edge_map:
                    edge_errors.append(f"L{lid}:{it['id']}({img_k}未在EDGE_ANCHORS注册)")
                elif it.get("edgeX") is None or it.get("edgeY") is None or it.get("edgeDir") not in ("/", "\\"):
                    edge_errors.append(f"L{lid}:{it['id']}(缺少edgeX/edgeY/edgeDir)")
                else:
                    expected_flip = (it["edgeDir"] != edge_map[img_k])
                    if bool(it.get("flipX", False)) != expected_flip:
                        edge_errors.append(f"L{lid}:{it['id']}(edgeDir={it['edgeDir']}要求flipX={expected_flip})")
                if lid >= 55:
                    z_val = float(it.get("z", 0))
                    if not (16 <= z_val <= 18):
                        edge_errors.append(f"L{lid}:{it['id']}(90°搭挂件z={int(z_val)}违反4层景深z=16-18)")
    if edge_errors:
        errors.append(f"Gate 7 · 90°边缘搭放件锚点/朝向/景深违规: {edge_errors[:6]}")
    else:
        print("[PASS] Gate 7 · 全部 90° 边缘搭放件折痕锚点、flipX 朝向与 4 层景深校验通过")

    # Gate 7C: Offline sprite_masks.js 1:1 coverage check
    masks_js_path = os.path.join(ROOT_DIR, "assets", "sprite_masks.js")
    if not os.path.exists(masks_js_path):
        errors.append("Gate 7 · 缺失离线像素掩码文件 assets/sprite_masks.js")
    else:
        m_masks = re.search(r"window\.SPRITE_MASKS\s*=\s*(\{.*\})\s*;", open(masks_js_path, encoding="utf-8").read(), re.S)
        if not m_masks:
            errors.append("Gate 7 · assets/sprite_masks.js 格式异常，无法解析 SPRITE_MASKS")
        else:
            mask_keys = set(json.loads(m_masks.group(1)).keys())
            sprite_keys = {k for k, rel in assets_src.items() if not rel.split("?")[0].startswith("assets/bg/")}
            missing_masks = sorted(sprite_keys - mask_keys)
            orphan_masks = sorted(mask_keys - sprite_keys)
            if missing_masks or orphan_masks:
                errors.append(f"Gate 7 · sprite_masks.js 未与 ASSETS_SRC 一一对应 (缺 {len(missing_masks)}: {missing_masks[:5]}, 冗余 {len(orphan_masks)}: {orphan_masks[:5]})")
            else:
                print(f"[PASS] Gate 7 · 离线像素掩码 1:1 全覆盖校验通过 ({len(sprite_keys)} 精灵)")


    # Gate 8: Frame Bounding-Box Safety + Tall-Sprite Proportion Guard + Compound Category Check
    SMALL_TALL_PREFIXES = ("soda_", "drink_", "park_soda_cup", "park_ice_cream")
    bound_errors = []
    tall_errors = []
    compound_cat_warns = []
    img_dim_cache = {}
    def get_img_dims(rel_path):
        if rel_path in img_dim_cache:
            return img_dim_cache[rel_path]
        full = os.path.join(ROOT_DIR, rel_path.split("?")[0])
        if not os.path.exists(full):
            return None
        try:
            with open(full, "rb") as fh:
                hdr = fh.read(24)
                if hdr[:8] == b"\x89PNG\r\n\x1a\n":
                    w, h = struct.unpack(">II", hdr[16:24])
                    img_dim_cache[rel_path] = (w, h)
                    return (w, h)
        except Exception:
            pass
        return None

    for lid in check_ids:
        lv = levels[str(lid)]
        is_wide = lv.get("worldWidthRatio", 1.0) > 1.2
        _bg_sz = asset_sizes.get(lv["bg"], (1376, 688))
        bw, bh = float(_bg_sz[0]), float(_bg_sz[1])
        for cat in lv["categories"]:
            if "与" in cat["name"] or "和" in cat["name"]:
                compound_cat_warns.append(f"L{lid}:{cat['name']}")
        for it in lv["items"]:
            img_k = it["img"]
            w_pct = float(it.get("w", 4.0))
            sy = float(it.get("sy", 1.0))
            # 8B: Small tall drinks/cones must never exceed 3.2% width on wide levels
            if is_wide and any(img_k.startswith(p) for p in SMALL_TALL_PREFIXES) and w_pct > 3.2:
                tall_errors.append(f"L{lid}:{it['id']}({img_k} w={w_pct}%>3.2%)")
            # 8A: Bounding-box frame overflow check (including 90° draped_edge_* items via EDGE_ANCHORS)
            if is_wide and it.get("hookX") is None and it.get("edgeX") is None:
                rel = assets_src.get(img_k, "")
                dims = get_img_dims(rel)
                if dims:
                    pw, ph = dims
                    half_w = w_pct / 2.0
                    half_h = (w_pct * (ph / max(1, pw)) * sy * (bw / max(1.0, bh))) / 2.0
                    x = float(it["x"]); y = float(it["y"])
                    if x - half_w < -0.5 or x + half_w > 100.5 or y - half_h < -0.5 or y + half_h > 100.5:
                        bound_errors.append(f"L{lid}:{it['id']}({img_k} @ {x},{y})")
            elif is_wide and it.get("edgeX") is not None and it.get("edgeY") is not None:
                rel = assets_src.get(img_k, "")
                dims = get_img_dims(rel)
                if dims:
                    pw, ph = dims
                    tr_e = ig.resolve_item_transform(it, pw, ph, bw, bh, hang_anchors=_hang_anch, edge_anchors=_edge_anch)
                    _im_e = _PilImage.open(os.path.join(ROOT_DIR, rel.split("?")[0])).convert("RGBA")
                    _bb_e = _im_e.getbbox() or (0, 0, pw, ph)
                    lf_e, rf_e = _bb_e[0] / float(pw), _bb_e[2] / float(pw)
                    tf_e, bf_e = _bb_e[1] / float(ph), _bb_e[3] / float(ph)
                    if tr_e["eff_flip"]:
                        lf_e, rf_e = 1.0 - rf_e, 1.0 - lf_e
                    ew_p = tr_e["w_pct"]
                    eh_p = tr_e["h_pct"] * tr_e["sy"]
                    elx = tr_e["cx_pct"] + ew_p * (lf_e - 0.5)
                    erx = tr_e["cx_pct"] + ew_p * (rf_e - 0.5)
                    ety = tr_e["cy_pct"] + eh_p * (tf_e - 0.5)
                    eby = tr_e["cy_pct"] + eh_p * (bf_e - 0.5)
                    if elx < 0.0 or erx > 100.0 or ety < 0.0 or eby > 100.0:
                        bound_errors.append(f"L{lid}:{it['id']}({img_k} edge={it['edgeX']},{it['edgeY']} bot={eby:.1f})")

    if bound_errors:
        errors.append(f"Gate 8 · 物品外接框超出底图边界: {bound_errors[:8]}")
    else:
        print("[PASS] Gate 8 · 全部物品四边外接框零出框校验通过")
    if tall_errors:
        errors.append(f"Gate 8 · 细长竖图小件（易拉罐/水瓶/甜筒）宽度超标 (>3.2%): {tall_errors[:8]}")
    else:
        print("[PASS] Gate 8 · 细长竖图小件物理比例红线校验通过")
    if compound_cat_warns:
        warnings.append(f"Gate 8 · 发现复合分类名（建议拆分纯类）: {sorted(set(compound_cat_warns))}")

    # 8C: Same-sprite width consistency & stand/lying visual volume parity check
    pose_warns = []
    mixed_w_warns = []
    for lid in check_ids:
        lv = levels[str(lid)]
        is_wide = float(lv.get("worldWidthRatio", 1)) >= 1.8
        if not is_wide:
            continue
        bw, bh = asset_sizes.get(lv["bg"], (1376, 688))
        scale = 540.0 / max(1.0, float(bh))
        world_w = float(bw) * scale
        by_img_ws = defaultdict(set)
        sprite_diag = {}
        for it in lv["items"]:
            if it.get("hookX") is not None or it.get("edgeX") is not None:
                continue
            ik = it["img"]
            w_pct = float(it.get("w", 4.0))
            by_img_ws[ik].add(round(w_pct, 2))
            dims = get_img_dims(assets_src.get(ik, ""))
            if dims:
                rw = (w_pct / 100.0) * world_w
                rh = rw * (dims[1] / max(1, dims[0])) * float(it.get("sy", 1.0))
                sprite_diag[ik] = (rw**2 + rh**2) ** 0.5
        for ik, ws in sorted(by_img_ws.items()):
            if len(ws) > 1:
                mixed_w_warns.append(f"L{lid}:{ik}{sorted(ws)}")
        for ik, diag_s in sorted(sprite_diag.items()):
            if "_stand" in ik:
                lying_k = ik.replace("_stand", "_lying")
                if lying_k in sprite_diag:
                    ratio_d = max(diag_s, sprite_diag[lying_k]) / max(1.0, min(diag_s, sprite_diag[lying_k]))
                    if ratio_d > 1.35:
                        pose_warns.append(f"L{lid}:{ik}({diag_s:.0f}px)vs{lying_k}({sprite_diag[lying_k]:.0f}px,{ratio_d:.2f}x)")
    if mixed_w_warns:
        warnings.append(f"Gate 8C · 同关同图存在多档 w% 混用 ({len(mixed_w_warns)}处): {', '.join(mixed_w_warns[:8])}")
    if pose_warns:
        warnings.append(f"Gate 8C · 同角色站/躺双姿态体长对角线失衡 (>1.35x): {', '.join(pose_warns[:8])}")

    # 8C-Cross: Cross-level real visual size (w * bg_ar * sy) & sy inheritance lock (blocking for L55+ new themes)
    legacy_spec_counts = defaultdict(Counter)
    for lid in target_ids:
        if not (3 <= lid <= 54):
            continue
        lv = levels[str(lid)]
        if float(lv.get("worldWidthRatio", 1)) < 1.8:
            continue
        lbw, lbh = asset_sizes.get(lv["bg"], (1376, 688))
        lar = round(lbw / max(1.0, float(lbh)), 2)
        for it in lv["items"]:
            if it.get("hookX") is not None or it.get("edgeX") is not None or is_draped_sprite(it["img"]):
                continue
            ik = it["img"]
            w_r = round(float(it.get("w", 4.0)), 2)
            sy_r = 1.0 if SPHERICAL_SPRITE_RE.search(ik) else round(float(it.get("sy", 1.0)), 2)
            legacy_spec_counts[ik][(w_r, sy_r, lar)] += 1
    import scale_tool as _st_cross
    _scale_reg_cross = _st_cross.load_scale_registry()
    baseline_spec_map = {ik: cnts.most_common(1)[0][0] for ik, cnts in legacy_spec_counts.items()}
    new_theme_spec_first = {}
    cross_size_errors = []
    cross_sy_errors = []
    seen_cross_err = set()
    for lid in check_ids:
        if lid < 55:
            continue
        lv = levels[str(lid)]
        if float(lv.get("worldWidthRatio", 1)) < 1.8:
            continue
        cbw, cbh = asset_sizes.get(lv["bg"], (1376, 688))
        car = round(cbw / max(1.0, float(cbh)), 2)
        for it in lv["items"]:
            if it.get("hookX") is not None or it.get("edgeX") is not None or is_draped_sprite(it["img"]):
                continue
            ik = it["img"]
            w_val = round(float(it.get("w", 4.0)), 2)
            sy_val = 1.0 if SPHERICAL_SPRITE_RE.search(ik) else round(float(it.get("sy", 1.0)), 2)
            is_recal = (lid >= 79) and _st_cross.resolve_sprite_meta(ik, _scale_reg_cross)["recalibrated"]
            ref = new_theme_spec_first.get(ik) if is_recal else baseline_spec_map.get(ik, new_theme_spec_first.get(ik))
            if ref is None:
                new_theme_spec_first[ik] = (w_val, sy_val, car)
                continue
            ref_w, ref_sy, ref_ar = ref
            # 1. sy inheritance lock for reused sprites that carry vertical foreshortening
            if ref_sy <= 0.97 and abs(sy_val - ref_sy) > 0.04:
                msg_sy = f"L{lid}:{ik}(sy={sy_val} vs 基准{ref_sy})"
                if msg_sy not in seen_cross_err:
                    seen_cross_err.add(msg_sy)
                    cross_sy_errors.append(msg_sy)
            # 2. Real visual width & height normalized by background aspect ratio (<= 12%)
            ref_vw = ref_w * ref_ar
            cur_vw = w_val * car
            ref_vh = ref_vw * ref_sy
            cur_vh = cur_vw * sy_val
            dw_pct = abs(cur_vw - ref_vw) / max(0.1, ref_vw)
            dh_pct = abs(cur_vh - ref_vh) / max(0.1, ref_vh)
            if dw_pct > 0.12 or dh_pct > 0.12:
                msg_sz = f"L{lid}:{ik}(实测高{(cur_vh/ref_vh - 1)*100:+.1f}%, w={w_val}%/sy={sy_val} vs 基准w={ref_w}%/sy={ref_sy}/AR{ref_ar})"
                if msg_sz not in seen_cross_err:
                    seen_cross_err.add(msg_sz)
                    cross_size_errors.append(msg_sz)
    if cross_sy_errors:
        errors.append(f"Gate 8C · 跨关复用漏写或偏离老关 sy 缩放 ({len(cross_sy_errors)}处): {', '.join(cross_sy_errors[:8])}")
    if cross_size_errors:
        errors.append(f"Gate 8C · 跨关真实视觉尺寸漂移违规 (>12%, {len(cross_size_errors)}处): {', '.join(cross_size_errors[:8])}")
    if not cross_sy_errors and not cross_size_errors:
        print("[PASS] Gate 8C · 新主题跨关真实视觉尺寸与 sy 继承锁死校验通过")

    # 8C-XL: Native L/XL anchor proportion guard for L55+ new themes
    xl_errors = []
    for lid in check_ids:
        if lid < 55:
            continue
        lv = levels[str(lid)]
        if float(lv.get("worldWidthRatio", 1)) < 1.8:
            continue
        non_draped_items = [
            it for it in lv["items"]
            if it.get("hookX") is None and it.get("edgeX") is None and not is_draped_sprite(it["img"])
        ]
        xl_cnt = sum(1 for it in non_draped_items if float(it.get("w", 0)) >= 6.8)
        l_xl_cats = {it["cat"] for it in non_draped_items if float(it.get("w", 0)) >= 5.2}
        if xl_cnt < 6 or xl_cnt > 33 or len(l_xl_cats) < 3:
            xl_errors.append(f"L{lid}(XL={xl_cnt}件, L+XL={len(l_xl_cats)}类)")
    if xl_errors:
        errors.append(f"Gate 8C · 新主题每关原生 L/XL 大件配比违规 (要求 XL 6–33件且 L+XL≥3类): {', '.join(xl_errors)}")
    else:
        print("[PASS] Gate 8C · 新主题每关原生 L/XL 大件配比校验通过 (XL 6–33件, L+XL≥3类)")

    # 8C-Vis: Real alpha-bbox visual dimensions (1376px ref) guard for L73+ & size ladder printout on targeted runs
    _sp_alpha_fill = {}
    def _get_alpha_fill(ik):
        if ik in _sp_alpha_fill:
            return _sp_alpha_fill[ik]
        _rel = assets_src.get(ik, "").split("?")[0]
        _fp = os.path.join(ROOT_DIR, _rel) if _rel else ""
        if _fp and os.path.exists(_fp):
            try:
                with _PilImage.open(_fp) as _im:
                    _rgba = _im.convert("RGBA")
                    _tw, _th = _rgba.size
                    _bb = _rgba.getbbox()
                    if _bb and _tw > 0 and _th > 0:
                        _res = ((_bb[2] - _bb[0]) / float(_tw), (_bb[3] - _bb[1]) / float(_th), _tw, _th)
                    else:
                        _res = (1.0, 1.0, max(1, _tw), max(1, _th))
            except Exception:
                _res = (1.0, 1.0, 256, 256)
        else:
            _res = (1.0, 1.0, 256, 256)
        _sp_alpha_fill[ik] = _res
        return _res

    vis_small_errors = []
    vis_span_errors = []
    for lid in check_ids:
        lv = levels[str(lid)]
        if float(lv.get("worldWidthRatio", 1)) < 1.8:
            continue
        by_sp = {}
        for it in lv["items"]:
            if it.get("hookX") is not None or it.get("edgeX") is not None or is_draped_sprite(it["img"]):
                continue
            ik = it["img"]
            w_val = float(it.get("w", 0))
            sy_val = float(it.get("sy", 1.0))
            fw, fh, sw, sh = _get_alpha_fill(ik)
            vis_w = (w_val / 100.0) * 1376.0 * fw
            vis_h = (w_val / 100.0) * 1376.0 * (sh / max(1.0, float(sw))) * sy_val * fh
            vis_diag = (vis_w * vis_w + vis_h * vis_h) ** 0.5
            cur = by_sp.get(ik)
            if cur is None or vis_diag < cur[0]:
                by_sp[ik] = (vis_diag, vis_w, vis_h, w_val, fw, fh, it.get("label", ik))
            if lid >= 67 and min(vis_w, vis_h) < 25.0:
                vis_small_errors.append(f"L{lid}:{it.get('label', ik)}({ik}, {vis_w:.1f}×{vis_h:.1f}px, w={w_val}%)")
        if lid >= 67 and by_sp:
            _diags = [v[0] for v in by_sp.values()]
            _span = max(_diags) / max(1.0, min(_diags))
            if _span > 4.5:
                vis_span_errors.append(f"L{lid}({_span:.2f}x > 4.5x)")
        if len(check_ids) <= 12 and by_sp:
            ladder = sorted(by_sp.items(), key=lambda kv: -kv[1][0])
            print(f"\n  [尺寸天梯] L{lid} {lv.get('name', '')} (1376px 扣透明留白真实尺寸, 从大到小):")
            for _ik, (_d, _vw, _vh, _wv, _fw, _fh, _lbl) in ladder:
                print(f"    {_lbl:<10} {_ik:<22} w={_wv:4.2f}% fill={_fw:.2f}x{_fh:.2f} -> {_vw:4.1f}×{_vh:4.1f}px (diag={_d:5.1f}px)")
    if vis_small_errors:
        _dedup = list(dict.fromkeys(vis_small_errors))
        errors.append(f"Gate 8C · 新主题存在真实视觉过细/过小物品 (短边 < 25px, 须按 256² 留白补偿 w%): {', '.join(_dedup[:10])}")
    else:
        print("[PASS] Gate 8C · 新主题真实视觉最小可点击尺寸校验通过 (短边 >= 25px)")
    if vis_span_errors:
        errors.append(f"Gate 8C · 新主题单关真实视觉跨度超标 (>4.5x): {', '.join(vis_span_errors[:8])}")
    else:
        print("[PASS] Gate 8C · 新主题单关真实视觉跨度校验通过 (<= 4.5x)")

    # 8C-Phys: Real-world physical size (real_cm) curve adherence & zero size inversions (L67+)
    import scale_tool as _st
    _scale_reg = _st.load_scale_registry()
    _phys_miss_err, _phys_miss_warn, _phys_inv_err, _phys_curve_err, _phys_retire_err = [], [], [], [], []
    for lid in check_ids:
        if lid < 67:
            continue
        _rows, _miss, _inv, _curve = _st.analyze_level_scale(levels[str(lid)], assets_src, _scale_reg)
        if _miss:
            if lid >= 79:
                _phys_miss_err.append(f"L{lid}:{','.join(_miss[:6])}")
            else:
                _phys_miss_warn.append(f"L{lid}:{','.join(_miss[:6])}")
        if lid >= 79:
            _phys_retire_err.extend(_st.check_retired_in_level(levels[str(lid)], _scale_reg))
        _phys_inv_err.extend(_inv)
        _phys_curve_err.extend(_curve)
    if _phys_miss_warn:
        warnings.append(f"Gate 8C-Phys · 存量关缺少 real_cm 登记 ({len(_phys_miss_warn)}关): {', '.join(_phys_miss_warn[:4])}")
    if _phys_miss_err:
        errors.append(f"Gate 8C-Phys · 新主题精灵缺少 sprite_scale_registry.json 物理尺寸登记: {', '.join(_phys_miss_err[:8])}")
    if _phys_retire_err:
        errors.append(f"Gate 8C-Phys · 新主题违规复用已淘汰比例失调老图 ({len(_phys_retire_err)}处): {', '.join(_phys_retire_err[:8])}")
    if _phys_inv_err:
        errors.append(f"Gate 8C-Phys · 同关存在真实物理大小倒挂或常识层级违规 (A>=1.35x B 倒挂 / commonsense_pairs 违例, {len(_phys_inv_err)}处): {', '.join(_phys_inv_err[:8])}")
    if _phys_curve_err:
        errors.append(f"Gate 8C-Phys · 渲染尺寸偏离物理曲线 (10*cm^0.70, {len(_phys_curve_err)}处): {', '.join(_phys_curve_err[:8])}")
    if not (_phys_miss_err or _phys_retire_err or _phys_inv_err or _phys_curve_err):
        if any(lid >= 67 for lid in check_ids):
            print("[PASS] Gate 8C-Phys · 真实物理尺度(cm)曲线贴合、常识大小不等式与零大小倒挂校验通过")

    # 8D: Anti-Micro-Overlap Guard (reuses shared 18×18 pixel mask cache from Gate 4)
    micro_ov_errors = []
    micro_ov_diag = []
    for lid in check_ids:
        lv = levels[str(lid)]
        bw, bh = asset_sizes.get(lv["bg"], (1376, 688))
        dh = 1000.0
        dw = dh * (bw / max(1.0, float(bh)))
        l_items = lv["items"]
        l_met = []
        for it in l_items:
            ik = it["img"]
            _ensure_sp_mask(ik)
            wi, hi = _sp_dims[ik]
            tr = ig.resolve_item_1000(
                it, wi, hi, dw, dh,
                hang_anchors=_hang_anch, edge_anchors=_edge_anch,
            )
            rad = math.radians(tr["rot"])
            l_met.append({
                "cx": tr["cx"], "cy": tr["cy"], "w": tr["w"], "h": tr["h"],
                "size": max(tr["w"], tr["h"]),
                "cos": math.cos(rad), "sin": math.sin(rad),
                "cos_n": math.cos(-rad), "sin_n": math.sin(-rad),
                "fx": tr["fx"], "sy": tr["sy"],
                "z": tr["z"], "anch": tr["anch"], "img": ik, "id": it["id"],
            })

        for idx, it in enumerate(l_items):
            m = l_met[idx]
            ups = [
                oi for oi, om in enumerate(l_met)
                if oi != idx and (om["z"] > m["z"] or (om["z"] == m["z"] and oi > idx))
                and math.hypot(om["cx"] - m["cx"], om["cy"] - m["cy"]) < (m["size"] + om["size"]) * 0.80
            ]
            if not ups:
                continue
            pts = _sp_pts[m["img"]]
            if not pts:
                continue
            ov = 0
            touch_anch = True
            blocker_hits = Counter() if diagnose_mode else None
            for uo, vo in pts:
                lx0 = uo * m["w"] * m["fx"]
                ly0 = vo * m["h"] * m["sy"]
                sx = m["cx"] + lx0 * m["cos"] - ly0 * m["sin"]
                sy = m["cy"] + lx0 * m["sin"] + ly0 * m["cos"]
                for oi in ups:
                    om = l_met[oi]
                    dx = sx - om["cx"]
                    dy = sy - om["cy"]
                    ux = (dx * om["cos_n"] - dy * om["sin_n"]) * om["fx"]
                    uy = (dx * om["sin_n"] + dy * om["cos_n"]) / om["sy"]
                    if abs(ux) <= om["w"] * 0.5 and abs(uy) <= om["h"] * 0.5:
                        wi_o, hi_o = _sp_dims[om["img"]]
                        uo_px = int(((ux + om["w"] * 0.5) / om["w"]) * wi_o)
                        vo_px = int(((uy + om["h"] * 0.5) / om["h"]) * hi_o)
                        if 0 <= uo_px < wi_o and 0 <= vo_px < hi_o and _sp_alpha[om["img"]][vo_px * wi_o + uo_px] > 25:
                            ov += 1
                            if blocker_hits is not None:
                                blocker_hits[oi] += 1
                            if not om["anch"]:
                                touch_anch = False
                            break
            ratio = ov / len(pts)
            if 0.005 < ratio < 0.090 and not (m["anch"] and touch_anch):
                micro_ov_errors.append(f"L{lid}:{it['id']}({ratio*100:.1f}%)")
                if blocker_hits:
                    top_oi, _ = blocker_hits.most_common(1)[0]
                    bm = l_met[top_oi]
                    h_dir = "右" if m["cx"] >= bm["cx"] else "左"
                    v_dir = "下" if m["cy"] >= bm["cy"] else "上"
                    micro_ov_diag.append(
                        f"L{lid}:{it['id']}({it['img']}, z={int(m['z'])}, {ratio*100:.1f}%) "
                        f"<- 被 {bm['id']}({bm['img']}, z={int(bm['z'])}) 压住，建议往{h_dir}{v_dir}微移或调 z"
                    )

    if micro_ov_errors:
        errors.append(f"Gate 8D · 存在临界微遮挡灰区物品 (0.5%-9.0%, {len(micro_ov_errors)}处): {', '.join(micro_ov_errors[:10])}")
        if micro_ov_diag:
            print("  [Gate 8D 诊断明细]")
            for _dl in micro_ov_diag[:15]:
                print(f"    - {_dl}")
    else:
        print(f"[PASS] Gate 8D · 全量临界微遮挡灰区 (0.5%-9.0%) 零残余校验通过")

    # Gate 9: 2.5D Surface Grounding Audit (blocking for configured levels, warn for unconfigured)
    surfaces_path = os.path.join(ROOT_DIR, "scripts", "level_surfaces.json")
    if os.path.exists(surfaces_path):
        import surface_grounding as sg
        surfaces = sg.load_surfaces()
        configured_in_scope = [lid for lid in check_ids if str(lid) in surfaces]
        unconfigured_in_scope = [lid for lid in check_ids if str(lid) not in surfaces]
        if configured_in_scope:
            needed_sp = {it["img"] for lid in configured_in_scope for it in levels[str(lid)]["items"]}
            fp_map = sg.ensure_footprints(assets_src, needed_sp)
            UNWRAPPED_FOOD_SPRITES = {
                "win_hot_cocoa", "win_gingerbread", "mkt_cake", "mkt_bread",
                "mkt_croissant", "mkt_cupcake", "mkt_coffee", "kit_toast",
                "park_corndog", "park_pretzel", "park_ice_cream", "park_cotton_candy",
                "park_popcorn", "park_lollipop", "kg_sandwich", "water_coconut",
                "wp_popsicle", "wp_shaved_ice", "sf_macarons", "sf_macarons_mint",
            }
            SEALED_FOOD_EXEMPT_RE = re.compile(r"^(snack_|drink_|soda_|thermos|kg_milk_box)")
            UNWRAPPED_FOOD_CATS = {
                "hot_cocoa", "gingerbread", "bakery", "coffee", "ice_treat",
                "park_snack", "sweet", "dessert", "pastry", "cake", "bread",
                "ice_cream", "boba", "breakfast", "dumpling", "noodles",
                "hot_pot", "tanghulu", "rice_cake", "sf_macarons",
            }
            UNWRAPPED_FOOD_NAME_RE = re.compile(
                r"(hot_cocoa|gingerbread|cake|bread|croissant|cupcake|toast|sandwich|"
                r"corndog|hotdog|pretzel|popcorn|ice_cream|popsicle|shaved_ice|"
                r"cotton_candy|lollipop|coffee|latte|boba|donut|pastry|waffle|"
                r"pancake|muffin|ramen|sushi|pizza|burger|dumpling|noodle|hot_pot|"
                r"tanghulu|candy_stick|macaron)"
            )

            def _item_bbox_1000(it_obj, dw_val, dh_val=1000.0):
                ik_obj = it_obj["img"]
                _ensure_sp_mask(ik_obj)
                wi_o, hi_o = _sp_dims[ik_obj]
                tr_o = ig.resolve_item_1000(
                    it_obj, wi_o, hi_o, dw_val, dh_val,
                    hang_anchors=_hang_anch, edge_anchors=_edge_anch,
                )
                return (
                    tr_o["cx"] - tr_o["w"] * 0.5,
                    tr_o["cy"] - tr_o["h"] * 0.5 * tr_o["sy"],
                    tr_o["cx"] + tr_o["w"] * 0.5,
                    tr_o["cy"] + tr_o["h"] * 0.5 * tr_o["sy"],
                )

            def _poly_mean_y_depth(shape):
                if shape.get("type") != "poly" or not shape.get("pts") or len(shape["pts"]) < 3:
                    return 99.0
                pts = shape["pts"]
                area = 0.5 * abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts))))
                span_x = max(p[0] for p in pts) - min(p[0] for p in pts)
                return (area / span_x) if span_x > 0 else 99.0

            g9_fails = []
            g9_diag_details = []
            g9_food_floor = []
            g9c_narrow_strict = []
            g9c_empty_shelf = []
            g9c_fake_low = []
            g9c_table_guard = []
            g7d_table_errors = []
            g7d_unhooked_rail = []
            g7d_stool_z = []
            for lid in configured_in_scope:
                lvl = levels[str(lid)]
                bw, bh = asset_sizes.get(lvl["bg"], (1376, 688))
                dw_lv = 1000.0 * (bw / max(1.0, float(bh)))
                cfg = surfaces[str(lid)]
                floor_names = {s["name"] for s in cfg.get("floor", [])}
                elev_names = {s["name"] for s in cfg.get("elevated", [])}
                if lid >= 55:
                    floor_wbs = [wb for wb in cfg.get("wall_barriers", []) if wb.get("applies_to", "floor") == "floor"]
                    for es in cfg.get("elevated", []):
                        es_name = es.get("name", "")
                        if es.get("type") == "poly" and es.get("strict_base_contain"):
                            my_d = _poly_mean_y_depth(es)
                            if my_d <= 2.60:
                                g9c_narrow_strict.append(f"L{lid}:{es_name}(纵深{my_d:.2f}%)")
                        if lid >= 67 and "center" in es_name and "low" in es_name and float(es.get("max_h_pct", 99)) >= 8.0:
                            g9c_fake_low.append(f"L{lid}:{es_name}(max_h={es.get('max_h_pct')})")
                        if lid >= 73 and "center" in es_name and "top" in es_name:
                            if not es.get("contain_top") or not floor_wbs:
                                g9c_table_guard.append(f"L{lid}:{es_name}")
                    for sit in lvl["items"]:
                        sik = sit["img"]
                        if sik == "ws_stool" or sik.endswith("_stool"):
                            sz_v = float(sit.get("z", 0))
                            if not (10 <= sz_v <= 18):
                                g7d_stool_z.append(f"L{lid}:{sit['id']}({sik},z={int(sz_v)})")
                    for hz in cfg.get("hang_zones", []):
                        if hz.get("allow_unhooked") or "pegboard" in hz.get("name", "").lower():
                            continue
                        for hit in lvl["items"]:
                            if hit.get("hookX") is not None:
                                continue
                            hx_p, hy_p = float(hit.get("x", -1)), float(hit.get("y", -1))
                            if hz["x_min"] <= hx_p <= hz["x_max"] and hz["y_min"] <= hy_p <= hz["y_max"]:
                                g7d_unhooked_rail.append(f"L{lid}:{hit['id']}({hit['img']}@{hz['name']})")
                edge_boxes = []
                if lid >= 55:
                    for eit in lvl["items"]:
                        if eit.get("edgeX") is not None and eit["img"].startswith("draped_edge_"):
                            edge_boxes.append((eit["id"], float(eit.get("z", 0)), _item_bbox_1000(eit, dw_lv)))
                bad_cnt = 0
                c_counts = Counter()
                for it in lvl["items"]:
                    ok_pos, reason, _ = sg.check_item_pos(it, cfg, fp_map, bw, bh, container_counts=c_counts, hang_anchors=_hang_anch, edge_anchors=_edge_anch)
                    if ok_pos:
                        c_counts[reason] += 1
                        ik_cur = it["img"]
                        if lid >= 55 and reason in floor_names and not SEALED_FOOD_EXEMPT_RE.search(ik_cur):
                            is_unwrapped = (
                                ik_cur in UNWRAPPED_FOOD_SPRITES
                                or it.get("cat") in UNWRAPPED_FOOD_CATS
                                or bool(UNWRAPPED_FOOD_NAME_RE.search(ik_cur))
                            )
                            if is_unwrapped:
                                g9_food_floor.append(f"L{lid}:{it['id']}({ik_cur})")
                        if lid >= 55 and edge_boxes and reason in elev_names and it.get("hookX") is None and it.get("edgeX") is None:
                            ib = _item_bbox_1000(it, dw_lv)
                            iz = float(it.get("z", 0))
                            for e_id, e_z, eb in edge_boxes:
                                if iz <= e_z:
                                    ix = min(ib[2], eb[2]) - max(ib[0], eb[0])
                                    iy = min(ib[3], eb[3]) - max(ib[1], eb[1])
                                    if ix > 0 and iy > 0:
                                        g7d_table_errors.append(f"L{lid}:{it['id']}({ik_cur},z={int(iz)})<=搭挂{e_id}(z={int(e_z)})")
                                        break
                    else:
                        bad_cnt += 1
                        if diagnose_mode:
                            g9_diag_details.append(f"L{lid}:{it['id']}({it['img']} xy={it['x']},{it['y']}) -> {reason}")
                if bad_cnt > 0:
                    g9_fails.append(f"L{lid}({bad_cnt}件)")
                if lid >= 55:
                    non_allow_empty = [s["name"] for s in cfg.get("elevated", []) if not s.get("allow_empty", False)]
                    if len(non_allow_empty) >= 4:
                        empty_shelves = [n for n in non_allow_empty if c_counts.get(n, 0) == 0]
                        if len(empty_shelves) / len(non_allow_empty) > 0.40:
                            g9c_empty_shelf.append(f"L{lid}({len(empty_shelves)}/{len(non_allow_empty)}格空置)")
            if g9_fails:
                errors.append(f"Gate 9 · 承重面精准落位违规 ({len(g9_fails)}关): {', '.join(g9_fails)}")
                if g9_diag_details:
                    print("  [Gate 9 诊断明细]")
                    for _dl in g9_diag_details[:20]:
                        print(f"    - {_dl}")
            else:
                print(f"[PASS] Gate 9 · 已配置 {len(configured_in_scope)} 关承重面精准落位零违规")
            if g9_food_floor:
                errors.append(f"Gate 9B · 无包装/裸露食物违规落地 ({len(g9_food_floor)}处): {', '.join(g9_food_floor[:10])}")
            else:
                print("[PASS] Gate 9B · 无包装/裸露食物严禁落地校验通过")
            if g9c_narrow_strict:
                errors.append(f"Gate 9C · 斜向窄货架误开 strict_base_contain 易导致物品被批量踢空 ({len(g9c_narrow_strict)}处): {', '.join(g9c_narrow_strict[:8])}")
            if g9c_empty_shelf:
                errors.append(f"Gate 9C · 多格货架/台面大面积空置 (>40%空置，防洗空护栏): {', '.join(g9c_empty_shelf[:8])}")
            if g9c_fake_low:
                errors.append(f"Gate 9C · 中心大桌厚桌板下误配高限高假底层搁板 (max_h>=8%, {len(g9c_fake_low)}处): {', '.join(g9c_fake_low[:8])}")
            if g9c_table_guard:
                errors.append(f"Gate 9C · 独立中心大桌缺少 contain_top 或整桌 floor wall_barriers ({len(g9c_table_guard)}处): {', '.join(g9c_table_guard[:8])}")
            if any(lid >= 55 for lid in configured_in_scope) and not g9c_narrow_strict and not g9c_empty_shelf and not g9c_fake_low and not g9c_table_guard:
                print("[PASS] Gate 9C · 新主题多格货架丰满度、窄层板与独立大桌防爬墙校验通过")
            if g7d_unhooked_rail:
                errors.append(f"Gate 7D · 挂钩/挂杆区物品未绑定 hookX/hookY 挂钩锚点 ({len(g7d_unhooked_rail)}处): {', '.join(g7d_unhooked_rail[:8])}")
            if g7d_stool_z:
                errors.append(f"Gate 7D · 木凳/坐具须压地面最底层防漂浮错觉 (要求 10<=z<=18, {len(g7d_stool_z)}处): {', '.join(g7d_stool_z[:8])}")
            if g7d_table_errors:
                errors.append(f"Gate 7D · 桌面/高台静物被同家具 90°搭挂件反遮挡 (要求 z > 搭挂件z, {len(g7d_table_errors)}处): {', '.join(g7d_table_errors[:8])}")
            elif any(lid >= 55 for lid in configured_in_scope) and not hook_z_errors and not edge_errors and not g7d_unhooked_rail and not g7d_stool_z:
                print("[PASS] Gate 7D · 新主题 4 层景深、挂钩真挂环与坐具底层校验通过")
        if unconfigured_in_scope:
            warnings.append(f"Gate 9 · 尚有 {len(unconfigured_in_scope)}/{len(check_ids)} 关未配置承重面多边形 (待后续分批补齐)")

    # Gate 1C-BG: Full-bleed zero white-margin & playable-area brightness floor (L67+)
    g1c_bg_err = []
    for lid in check_ids:
        if lid < 67:
            continue
        lv = levels[str(lid)]
        bg_rel = assets_src.get(lv["bg"], "").split("?")[0]
        bg_fp = os.path.join(ROOT_DIR, bg_rel) if bg_rel else ""
        if not (bg_fp and os.path.exists(bg_fp)):
            continue
        with _PilImage.open(bg_fp) as _bim:
            _rgb = _bim.convert("RGB")
            _bw, _bh = _rgb.size
            _epx = []
            for _x in range(0, _bw, 8):
                _epx.append(_rgb.getpixel((_x, 2)))
                _epx.append(_rgb.getpixel((_x, _bh - 3)))
            for _y in range(0, _bh, 8):
                _epx.append(_rgb.getpixel((2, _y)))
                _epx.append(_rgb.getpixel((_bw - 3, _y)))
            _w_pct = sum(1 for _r, _g, _b in _epx if _r > 246 and _g > 246 and _b > 246) / max(1, len(_epx)) * 100.0
            _crop = _rgb.crop((0, int(_bh * 0.25), _bw, _bh)).resize((120, 60))
            _luma = sum((0.299 * _r + 0.587 * _g + 0.114 * _b) / 255.0 * 100.0 for _r, _g, _b in _crop.getdata()) / (120 * 60)
            if _w_pct > 8.0:
                g1c_bg_err.append(f"L{lid}({lv['bg']} 白边{_w_pct:.1f}%>8%)")
            if _luma < 40.0:
                g1c_bg_err.append(f"L{lid}({lv['bg']} 亮度{_luma:.1f}%<40%)")
    if g1c_bg_err:
        errors.append(f"Gate 1C · 新主题满铺底图白边/过暗违规: {', '.join(g1c_bg_err[:8])}")
    else:
        print("[PASS] Gate 1C · 新主题满铺底图零白边与亮度校验通过")

    # Gate 7D-XL: General XL bottom-layer z ratio (L67+ excl. L71 multi-tier racks)
    g7d_xl_err = []
    for lid in check_ids:
        if lid < 67 or lid == 71:
            continue
        lv = levels[str(lid)]
        xl_its = [
            it for it in lv["items"]
            if float(it.get("w", 0)) >= 6.8 and it.get("hookX") is None and it.get("edgeX") is None and not is_draped_sprite(it["img"])
        ]
        if not xl_its:
            continue
        low_cnt = sum(1 for it in xl_its if int(it.get("z", 0)) <= 28)
        ratio = low_cnt / len(xl_its)
        req = 0.60 if lid >= 79 else 0.45
        if ratio < req:
            g7d_xl_err.append(f"L{lid}({low_cnt}/{len(xl_its)}={ratio*100:.0f}%<{req*100:.0f}%)")
    if g7d_xl_err:
        errors.append(f"Gate 7D · 新主题 XL 大件压底层比例不足 (z<=28): {', '.join(g7d_xl_err[:8])}")
    else:
        print("[PASS] Gate 7D · 新主题 XL 大件压底层校验通过")

    # Gate 7E-Scatter: flipX mirror & natural rotation diversity (L67+)
    g7e_err = []
    for lid in check_ids:
        if lid < 67:
            continue
        lv = levels[str(lid)]
        nd = [
            it for it in lv["items"]
            if it.get("hookX") is None and it.get("edgeX") is None and not is_draped_sprite(it["img"])
        ]
        if not nd:
            continue
        flip_r = sum(1 for it in nd if it.get("flipX")) / len(nd)
        rot_r = sum(1 for it in nd if abs(float(it.get("rot", 0))) >= 10.0) / len(nd)
        req_rot = 0.15 if lid >= 79 else 0.05
        if flip_r < 0.25:
            g7e_err.append(f"L{lid}(flipX={flip_r*100:.0f}%<25%)")
        if rot_r < req_rot:
            g7e_err.append(f"L{lid}(|rot|>=10°={rot_r*100:.0f}%<{req_rot*100:.0f}%)")
    if g7e_err:
        errors.append(f"Gate 7E · 新主题自然散落角度或镜像多样性不足: {', '.join(g7e_err[:8])}")
    else:
        print("[PASS] Gate 7E · 新主题自然散落角度与镜像多样性校验通过")

    # Gate 7F: Readable-text sprites must never use flipX: true (prevents backwards text like "enizagaM")
    NO_FLIP_TEXT_SPRITES = {"mag_1", "mag_2", "mag_3", "mag_4"}
    g7f_err = []
    for lid in check_ids:
        lv = levels[str(lid)]
        for it in lv["items"]:
            if it.get("flipX") and it["img"] in NO_FLIP_TEXT_SPRITES:
                g7f_err.append(f"L{lid}:{it['id']}({it['img']})")
    if g7f_err:
        errors.append(f"Gate 7F · 含可读文字贴图禁用 flipX 镜像防文字反写 ({len(g7f_err)}处): {', '.join(g7f_err[:12])}")
    else:
        print("[PASS] Gate 7F · 含可读文字贴图零 flipX 镜像倒字校验通过")

    # Summary
    print("\n" + "=" * 68)
    if warnings:
        print(f"[WARN] 共 {len(warnings)} 条提醒：")
        for w in warnings:
            print(f"  - {w}")
    if errors:
        print(f"[FAIL] 门禁未通过！共发现 {len(errors)} 项红线违规：")
        for e in errors:
            print(f"  ✗ {e}")
        print("=" * 68)
        sys.exit(1)
    else:
        print(f"[PASS] 全部 9 项工程门禁全绿通过！（共校验 {len(check_ids)} 关，{len(set(item_en.values()))} 个美式词条）")
        print("=" * 68)
        sys.exit(0)


if __name__ == "__main__":
    main()
