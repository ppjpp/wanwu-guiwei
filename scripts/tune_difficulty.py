#!/usr/bin/env python3
"""
《万物归位》无损难度精准校准脚本 (零动坐标 / 纯箱队列 + 120局独立盲测复核)

用法：
  python3 scripts/tune_difficulty.py --levels 7 15            # 只搜方案并盲测，不改文件
  python3 scripts/tune_difficulty.py --levels 7 15 --apply    # 写回 index.html 的 categories 队列
"""

import argparse
import math
import os
import random
import re
import sys
from collections import Counter
from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))
import validate_levels as vl

# 安全中心区间（远离 15% / 45% / 80% 边界，防止 40 局采样抖动跨线跳星）
TIER_BANDS = {
    "easy":   (84.0, 98.0, 90.0, 2, "🌿 轻松"),
    "normal": (55.0, 70.0, 62.0, 3, "⭐ 标准"),
    "hard":   (25.0, 38.0, 32.0, 4, "🔥 挑战"),
}

# L24+ 挑战关进阶标准：零解锁老手 80%<exp5<=95%，普通 18%–35%
L24_HARD_EXP5_BAND = (80.1, 95.0, 88.0)
L24_HARD_NORM5_BAND = (18.0, 35.0, 26.0, 4, "🔥 挑战")


def level_tier(lid):
    if lid == 1:
        return "easy"
    if lid == 2:
        return "normal"
    if lid == 3:
        return "hard"
    pos = (lid - 1) % 3
    return ("easy", "normal", "hard")[pos]


def level_band(lid):
    tier = level_tier(lid)
    if lid >= 24 and tier == "hard":
        lo, hi, mid, tgt_star, lbl = L24_HARD_NORM5_BAND
        return tier, lo, hi, mid, tgt_star, lbl, L24_HARD_EXP5_BAND
    lo, hi, mid, tgt_star, lbl = TIER_BANDS[tier]
    return tier, lo, hi, mid, tgt_star, lbl, None


def has_adj_dup(cats):
    return any(cats[i]["id"] == cats[i - 1]["id"] for i in range(1, len(cats)))


def repair_adj(cats, rng):
    cand = [dict(c) for c in cats]
    for i in range(1, len(cand)):
        if cand[i]["id"] == cand[i - 1]["id"]:
            idxs = [j for j in range(i + 1, len(cand)) if cand[j]["id"] != cand[i - 1]["id"]]
            if not idxs:
                return None
            j = rng.choice(idxs)
            cand[i], cand[j] = cand[j], cand[i]
    return None if has_adj_dup(cand) else cand


class FastLevelSim:
    """预计算 18×18 像素遮挡图，单次队列评估提速 ~100 倍，逻辑与 validate_levels.py 100% 一致。"""

    def __init__(self, lvl, bg_sz, assets_src, hang_anch, edge_anch, mask_cache):
        self.lvl = lvl
        self.sp_alpha, self.sp_dims, self.sp_pts, ensure_mask = mask_cache
        bg_w, bg_h = bg_sz
        self.dh = 1000.0
        self.dw = self.dh * (bg_w / max(1.0, float(bg_h)))
        raw_items = lvl["items"]
        self.n_items = len(raw_items)
        metrics = []
        for idx, it in enumerate(raw_items):
            ik = it["img"]
            ensure_mask(ik)
            sw, sh = self.sp_dims[ik]
            pw = (float(it["w"]) / 100.0) * self.dw
            ph = pw * (sh / max(1, sw))
            sy_eff = 1.0 if vl.SPHERICAL_SPRITE_RE.search(ik) else float(it.get("sy", 1.0))
            if it.get("hookX") is not None and it.get("hookY") is not None:
                hx, hy = hang_anch.get(ik, (0.5, 0.07))
                ax = (1.0 - hx) if it.get("flipX") else hx
                cx = (float(it["hookX"]) / 100.0) * self.dw + (0.5 - ax) * pw
                cy = (float(it["hookY"]) / 100.0) * self.dh + (0.5 - hy) * ph * sy_eff
            elif it.get("edgeX") is not None and it.get("edgeY") is not None:
                ex, ey, ndir = edge_anch.get(ik, (0.54, 0.37, "/"))
                eff_flip = (it.get("edgeDir") != ndir) if it.get("edgeDir") else bool(it.get("flipX"))
                ax = (1.0 - ex) if eff_flip else ex
                cx = (float(it["edgeX"]) / 100.0) * self.dw + (0.5 - ax) * pw
                cy = (float(it["edgeY"]) / 100.0) * self.dh + (0.5 - ey) * ph * sy_eff
            else:
                cx = (float(it["x"]) / 100.0) * self.dw
                cy = (float(it["y"]) / 100.0) * self.dh
            rad = math.radians(float(it.get("rot", 0.0)))
            metrics.append({
                "idx": idx, "cat": it["cat"], "img": ik,
                "cx": cx, "cy": cy, "w": pw, "h": ph, "size": max(pw, ph),
                "cos": math.cos(rad), "sin": math.sin(rad),
                "cos_n": math.cos(-rad), "sin_n": math.sin(-rad),
                "fx": -1.0 if it.get("flipX") else 1.0, "sy": sy_eff,
                "z": float(it.get("z", 1.0)),
            })
        self.metrics = metrics
        self.cats = [m["cat"] for m in metrics]
        self.point_coverers = [[] for _ in range(self.n_items)]
        self.any_blocker_mask = [0] * self.n_items
        self.solid_cnt = [0] * self.n_items
        self.touches_lower = [[] for _ in range(self.n_items)]

        for i, m in enumerate(metrics):
            ups = [
                j for j, om in enumerate(metrics)
                if j != i
                and (om["z"] > m["z"] or (om["z"] == m["z"] and j > i))
                and math.hypot(om["cx"] - m["cx"], om["cy"] - m["cy"]) < (m["size"] + om["size"]) * 0.80
            ]
            pts = self.sp_pts[m["img"]]
            self.solid_cnt[i] = len(pts)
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
                        wi_o, hi_o = self.sp_dims[om["img"]]
                        uo_px = int(((ux + om["w"] * 0.5) / om["w"]) * wi_o)
                        vo_px = int(((uy + om["h"] * 0.5) / om["h"]) * hi_o)
                        if 0 <= uo_px < wi_o and 0 <= vo_px < hi_o and self.sp_alpha[om["img"]][vo_px * wi_o + uo_px] > 25:
                            pm |= (1 << j)
                if pm:
                    p_cov.append(pm)
                    all_mask |= pm
            self.point_coverers[i] = p_cov
            self.any_blocker_mask[i] = all_mask
            tmp = all_mask
            while tmp:
                lsb = tmp & -tmp
                j = lsb.bit_length() - 1
                self.touches_lower[j].append(i)
                tmp ^= lsb
        self.full_mask = (1 << self.n_items) - 1

    def is_occluded(self, i, rem_mask):
        if not (self.any_blocker_mask[i] & rem_mask):
            return False
        ov = 0
        for pm in self.point_coverers[i]:
            if pm & rem_mask:
                ov += 1
                if ov >= 10:
                    return True
        return ov >= 4 and self.solid_cnt[i] > 0 and (ov / self.solid_cnt[i]) >= 0.045

    def run_once(self, categories, rng, num_boxes, persona):
        rem_mask = self.full_mask
        rem_set = set(range(self.n_items))
        queue = [dict(c) for c in categories]
        boxes = [None] * num_boxes
        view_w = (vl.VIEWPORT_W / vl.VIEWPORT_H) * self.dh
        half_view = view_w * 0.55
        cam_x = self.dw * 0.5
        miss_offscreen_p = 0.18 if persona == "normal" else (0.30 if persona == "novice" else 0.0)
        dig_noise_p = 0.25 if persona == "normal" else (0.45 if persona == "novice" else 0.0)
        metrics = self.metrics
        cats = self.cats
        touches_lower = self.touches_lower

        def in_view(i):
            if persona == "expert" or self.dw <= view_w * 1.05:
                return True
            return abs(metrics[i]["cx"] - cam_x) <= half_view

        def pop_next_cat(exclude_box_idx, avoid_cat=None):
            if not queue:
                return None
            active_ids = {bx["cat"] for bi, bx in enumerate(boxes) if bi != exclude_box_idx and bx is not None}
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
                                nxt = pop_next_cat(bi, b["cat"])
                                boxes[bi] = {"cat": nxt["id"], "need": nxt["total"]} if nxt else None
                                break

        while rem_set:
            occ_now = {i for i in rem_set if self.is_occluded(i, rem_mask)}
            avail = sorted(rem_set - occ_now)
            if not avail:
                return 99
            active_cats = {b["cat"] for b in boxes if b is not None}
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
                        pick_direct = min(direct_in, key=lambda i: abs(metrics[i]["cx"] - cam_x) * 0.001 + rng.random() * 1.5)
                    elif rng.random() >= miss_offscreen_p:
                        pick_direct = min(direct, key=lambda i: abs(metrics[i]["cx"] - cam_x) * 0.001 + rng.random() * 1.5)

            if pick_direct is not None:
                rem_set.remove(pick_direct)
                rem_mask ^= (1 << pick_direct)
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

            if persona == "expert":
                def score_slot_pick(i):
                    next_mask = rem_mask ^ (1 << i)
                    freed_active = 0
                    touches_active = 0
                    freed_any = 0
                    for low in touches_lower[i]:
                        if low in occ_now:
                            is_act = cats[low] in active_cats
                            if not self.is_occluded(low, next_mask):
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
            cam_x = metrics[pick]["cx"]
            slots.append(cats[pick])
            peak = max(peak, len(slots))
            drain_slots()
        return peak

    def eval_fast(self, categories):
        n2 = [self.run_once(categories, random.Random(3000 + r), 2, "normal") for r in range(12)]
        return sum(1 for p in n2 if p <= 4) / 12.0 * 100.0

    def eval_fast_pair(self, categories, n=12):
        n2 = [self.run_once(categories, random.Random(3000 + r), 2, "normal") for r in range(n)]
        e2 = [self.run_once(categories, random.Random(1000 + r), 2, "expert") for r in range(n)]
        return sum(1 for p in n2 if p <= 4) / n * 100.0, sum(1 for p in e2 if p <= 4) / n * 100.0

    def eval_official(self, categories):
        exp_2b = [self.run_once(categories, random.Random(1000 + r), 2, "expert") for r in range(40)]
        exp_3b = [self.run_once(categories, random.Random(2000 + r), 3, "expert") for r in range(15)]
        norm_2b = [self.run_once(categories, random.Random(3000 + r), 2, "normal") for r in range(40)]
        norm_3b = [self.run_once(categories, random.Random(4000 + r), 3, "normal") for r in range(25)]
        nov_3b = [self.run_once(categories, random.Random(5000 + r), 3, "novice") for r in range(25)]
        exp5 = sum(1 for p in exp_2b if p <= 4) / len(exp_2b) * 100.0
        exp7 = sum(1 for p in exp_3b if p <= 6) / len(exp_3b) * 100.0
        norm5 = sum(1 for p in norm_2b if p <= 4) / len(norm_2b) * 100.0
        norm7 = sum(1 for p in norm_3b if p <= 6) / len(norm_3b) * 100.0
        nov7 = sum(1 for p in nov_3b if p <= 6) / len(nov_3b) * 100.0
        stars = 5 if (exp7 < 95.0 or norm7 < 75.0) else (2 if norm5 >= 80.0 else (3 if norm5 >= 45.0 else (4 if (norm5 >= 15.0 or norm7 >= 85.0) else 5)))
        return {"exp5": exp5, "exp7": exp7, "norm5": norm5, "norm7": norm7, "nov7": nov7, "stars": stars}

    def eval_blind_120(self, categories):
        batches = []
        exp5s, exp7s, norm7s, nov7s = [], [], [], []
        for off in (10000, 20000, 30000):
            e2 = [self.run_once(categories, random.Random(off + 1000 + r), 2, "expert") for r in range(40)]
            n2 = [self.run_once(categories, random.Random(off + 3000 + r), 2, "normal") for r in range(40)]
            n3 = [self.run_once(categories, random.Random(off + 4000 + r), 3, "normal") for r in range(25)]
            e3 = [self.run_once(categories, random.Random(off + 2000 + r), 3, "expert") for r in range(15)]
            v3 = [self.run_once(categories, random.Random(off + 5000 + r), 3, "novice") for r in range(25)]
            batches.append(sum(1 for p in n2 if p <= 4) / 40.0 * 100.0)
            exp5s.append(sum(1 for p in e2 if p <= 4) / 40.0 * 100.0)
            norm7s.append(sum(1 for p in n3 if p <= 6) / 25.0 * 100.0)
            exp7s.append(sum(1 for p in e3 if p <= 6) / 15.0 * 100.0)
            nov7s.append(sum(1 for p in v3 if p <= 6) / 25.0 * 100.0)
        return {
            "norm5": sum(batches) / 3.0,
            "batches": [round(b) for b in batches],
            "exp5": sum(exp5s) / 3.0,
            "exp5_batches": [round(b) for b in exp5s],
            "norm7": sum(norm7s) / 3.0,
            "exp7": sum(exp7s) / 3.0,
            "nov7": sum(nov7s) / 3.0,
        }

    def exposure_by_cat(self):
        occ = {i for i in range(self.n_items) if self.is_occluded(i, self.full_mask)}
        exp_cnt = Counter()
        tot_cnt = Counter()
        for i in range(self.n_items):
            c = self.cats[i]
            tot_cnt[c] += 1
            if i not in occ:
                exp_cnt[c] += 1
        return {c: exp_cnt[c] / max(1, tot_cnt[c]) for c in tot_cnt}


def replace_level_categories(html_text, lid, new_cats):
    m_levels = re.search(r"const LEVELS\s*=\s*\{", html_text)
    if not m_levels:
        raise RuntimeError("找不到 const LEVELS = {")
    base = m_levels.start()
    m_lvl = re.search(rf"(?m)^([ \t]*){lid}:\s*\{{", html_text[base:])
    if not m_lvl:
        raise RuntimeError(f"找不到 LEVELS[{lid}] 块")
    lvl_pos = base + m_lvl.start()
    m_cat = re.search(r"(\n([ \t]*)categories:\s*\[)([\s\S]*?)(\n\2\],)", html_text[lvl_pos:])
    if not m_cat:
        raise RuntimeError(f"找不到 LEVELS[{lid}].categories 块")
    indent = m_cat.group(2) + "  "
    start = lvl_pos + m_cat.start(3)
    end = lvl_pos + m_cat.end(3)
    lines = [f"\n{indent}{{ id: '{c['id']}', name: '{c['name']}', icon: '{c['icon']}', total: {c['total']} }}," for c in new_cats]
    return html_text[:start] + "".join(lines) + html_text[end:]


def build_wave_queue(sim, base_cats, rng, jitter=0.15):
    """动态剥层队列：按每轮实时露出物品数 / 需求量比例逐箱挑选，避免深埋箱提前卡死。"""
    rem_boxes = [dict(c) for c in base_cats]
    rem_mask = sim.full_mask
    rem_set = set(range(sim.n_items))
    result = []
    while rem_boxes:
        occ = {i for i in rem_set if sim.is_occluded(i, rem_mask)}
        avail = rem_set - occ
        avail_cnt = Counter(sim.cats[i] for i in avail)
        last_id = result[-1]["id"] if result else None
        best_idx = None
        best_sc = -1e9
        for idx, b in enumerate(rem_boxes):
            cid = b["id"]
            if cid == last_id and any(x["id"] != last_id for x in rem_boxes):
                continue
            sc = (avail_cnt[cid] / max(1, b["total"])) + rng.uniform(-jitter, jitter)
            if sc > best_sc:
                best_sc = sc
                best_idx = idx
        chosen = rem_boxes.pop(best_idx)
        result.append(chosen)
        c_avail = [i for i in avail if sim.cats[i] == chosen["id"]]
        c_occ = [i for i in occ if sim.cats[i] == chosen["id"]]
        for i in (c_avail + c_occ)[:chosen["total"]]:
            rem_set.remove(i)
            rem_mask ^= (1 << i)
    return None if has_adj_dup(result) else result


def score_candidate(off, bld, lo, hi, mid, exp5_band):
    in_norm = (lo <= off["norm5"] <= hi) and (lo <= bld["norm5"] <= hi)
    spread = max(bld["batches"]) - min(bld["batches"])
    loss = abs(bld["norm5"] - mid) * 1.2 + abs(off["norm5"] - mid) * 0.8 + spread * 0.15 + (0.0 if in_norm else 25.0)
    if exp5_band is not None:
        elo, ehi, emid = exp5_band
        in_exp = (elo <= bld["exp5"] <= ehi)
        loss += abs(bld["exp5"] - emid) * 1.5 + (0.0 if in_exp else 40.0)
        if bld["norm7"] < 82.0:
            loss += (82.0 - bld["norm7"]) * 0.6
    return loss, in_norm and (exp5_band is None or (exp5_band[0] <= bld["exp5"] <= exp5_band[1]))


def hill_climb_queue(sim, start_cats, rng, lo, hi, mid, min_norm7, exp5_band=None, steps=120):
    """基于平滑平均槽峰的爬山精调，专门攻克高遮挡深堆关卡及 L24+ 老手5槽精准区间。"""
    def eval_smooth(q, n=14):
        n_peaks = [sim.run_once(q, random.Random(6000 + r), 2, "normal") for r in range(n)]
        win = sum(1 for p in n_peaks if p <= 4) / n * 100.0
        avg_p = sum(min(p, 12) for p in n_peaks) / n
        if exp5_band is None:
            return win, avg_p, 100.0, 0.0
        e_peaks = [sim.run_once(q, random.Random(7000 + r), 2, "expert") for r in range(n)]
        ewin = sum(1 for p in e_peaks if p <= 4) / n * 100.0
        eavg_p = sum(min(p, 12) for p in e_peaks) / n
        return win, avg_p, ewin, eavg_p

    def smooth_energy(w, p, ew, ep):
        e = 0.0
        if w < lo:
            e += (lo - w) * 1.4 + max(0.0, p - 4.0) * 6.0
        elif w > hi:
            e += (w - hi) * 1.4 + max(0.0, 4.5 - p) * 6.0
        else:
            e += abs(w - mid) * 0.6
        if exp5_band is not None:
            elo, ehi, emid = exp5_band
            if ew > ehi:
                e += (ew - ehi) * 2.5 + max(0.0, 3.8 - ep) * 10.0
            elif ew < elo:
                e += (elo - ew) * 2.5 + max(0.0, ep - 3.5) * 10.0
            else:
                e += abs(ew - emid) * 0.8
        return e

    cur = [dict(x) for x in start_cats]
    cur_w, cur_p, cur_ew, cur_ep = eval_smooth(cur)
    cur_en = smooth_energy(cur_w, cur_p, cur_ew, cur_ep)
    best_cand, best_meta, best_loss = None, None, 1e9
    pool = []

    for step in range(steps):
        cand = [dict(x) for x in cur]
        if rng.random() < 0.5:
            i, j = rng.sample(range(len(cand)), 2)
            cand[i], cand[j] = cand[j], cand[i]
        else:
            i, j = rng.sample(range(len(cand)), 2)
            item = cand.pop(i)
            cand.insert(j, item)
        if has_adj_dup(cand):
            continue
        w, p, ew, ep = eval_smooth(cand)
        en = smooth_energy(w, p, ew, ep)
        if en < cur_en - 0.05 or (en <= cur_en + 0.3 and rng.random() < 0.12):
            cur, cur_w, cur_p, cur_ew, cur_ep, cur_en = cand, w, p, ew, ep, en
            in_win_zone = (lo - 10.0 <= cur_w <= hi + 18.0)
            in_exp_zone = (exp5_band is None) or (exp5_band[0] - 15.0 <= cur_ew <= exp5_band[1] + 6.0)
            if in_win_zone and in_exp_zone:
                pool.append((cur_en, [dict(x) for x in cur]))

    # 仅对爬山收集到的最优 6 个候选做全量官测+120局盲测，提速 ~10 倍
    pool.sort(key=lambda x: x[0])
    seen = set()
    checked = 0
    for _, cand in pool:
        key = tuple(c["id"] for c in cand)
        if key in seen:
            continue
        seen.add(key)
        checked += 1
        if checked > 6:
            break
        off = sim.eval_official(cand)
        if off["exp7"] < 95.0 or off["norm7"] < min_norm7:
            continue
        if not (15.0 <= off["norm5"] <= hi + 10.0 if exp5_band else lo - 6.0 <= off["norm5"] <= hi + 6.0):
            continue
        bld = sim.eval_blind_120(cand)
        if bld["exp7"] < 95.0 or bld["norm7"] < min_norm7:
            continue
        loss, all_ok = score_candidate(off, bld, lo, hi, mid, exp5_band)
        if loss < best_loss:
            best_loss = loss
            best_cand = cand
            best_meta = (off, bld)
            if all_ok and abs(bld["norm5"] - mid) <= 5.5 and (exp5_band is None or abs(bld["exp5"] - exp5_band[2]) <= 5.0) and bld["exp7"] >= 99.0:
                break
    return best_cand, best_meta, best_loss


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--levels", nargs="+", type=int, required=True)
    parser.add_argument("--trials", type=int, default=160)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    jsc = vl.find_jsc()
    html = open(vl.INDEX_HTML, "r", encoding="utf-8").read()
    script_code = vl.extract_script_from_html(html)
    ok, data, err = vl.run_jsc_syntax_and_extract(jsc, script_code)
    assert ok, err

    levels = data["LEVELS"]
    assets_src = data["ASSETS_SRC"]
    asset_sizes = {k: vl.get_image_size(v) for k, v in assets_src.items()}
    hang_anch = {m.group(1): (float(m.group(2)), float(m.group(3)))
                 for m in re.finditer(r"(\w+):\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\]",
                 re.search(r"const HANG_ANCHORS\s*=\s*\{(.*?)\};", script_code, re.S).group(1))}
    edge_anch = {m.group(1): (float(m.group(2)), float(m.group(3)), m.group(4))
                 for m in re.finditer(r"(\w+):\s*\[\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*'([^']+)'\s*\]",
                 re.search(r"const EDGE_ANCHORS\s*=\s*\{(.*?)\};", script_code, re.S).group(1))}
    sp_alpha, sp_dims, sp_pts = {}, {}, {}

    def ensure_mask(ik):
        if ik in sp_alpha:
            return
        rel = assets_src.get(ik, "").split("?")[0]
        im = Image.open(os.path.join(ROOT_DIR, rel)).convert("RGBA")
        w, h = im.size
        sp_dims[ik] = (w, h)
        al = im.tobytes("raw", "A")
        sp_alpha[ik] = al
        pts = []
        for gx in range(18):
            uf = (gx + 0.5) / 18.0
            u = min(w - 1, int(uf * w))
            for gy in range(18):
                vf = (gy + 0.5) / 18.0
                v = min(h - 1, int(vf * h))
                if al[v * w + u] > 25:
                    pts.append((uf - 0.5, vf - 0.5))
        sp_pts[ik] = pts

    mask_cache = (sp_alpha, sp_dims, sp_pts, ensure_mask)
    updated_html = html
    applied = []

    for lid in args.levels:
        lv = levels[str(lid)]
        tier, lo, hi, mid, tgt_star, tier_lbl, exp5_band = level_band(lid)
        sim = FastLevelSim(lv, asset_sizes[lv["bg"]], assets_src, hang_anch, edge_anch, mask_cache)
        cur_off = sim.eval_official(lv["categories"])
        cur_bld = sim.eval_blind_120(lv["categories"])
        exp_hint = f", 老5槽 {exp5_band[0]:.0f}%–{exp5_band[1]:.0f}%" if exp5_band else ""
        print(f"\n=== L{lid} {lv['title']} | 目标: {tier_lbl} ({tgt_star}★, 普5槽 {lo:.0f}%–{hi:.0f}%{exp_hint}) ===", flush=True)
        print(f"  当前 · 官测(40): 普5={cur_off['norm5']:.0f}% 老5={cur_off['exp5']:.0f}% 普7={cur_off['norm7']:.0f}% 老7={cur_off['exp7']:.0f}% ({cur_off['stars']}★)", flush=True)
        print(f"  当前 · 盲测(120): 普5={cur_bld['norm5']:.1f}% 老5={cur_bld['exp5']:.1f}% 普7={cur_bld['norm7']:.1f}% 老7={cur_bld['exp7']:.1f}%", flush=True)

        min_norm7 = 75.0 if exp5_band else (85.0 if tier == "hard" else 90.0)
        _, cur_ok = score_candidate(cur_off, cur_bld, lo, hi, mid, exp5_band)
        if cur_ok and cur_off["exp7"] >= 95.0 and cur_off["norm7"] >= min_norm7 and cur_bld["exp7"] >= 95.0 and cur_bld["norm7"] >= min_norm7:
            print("  [PASS] 当前队列已稳落目标区间，无需改动", flush=True)
            continue

        exp_rate = sim.exposure_by_cat()
        rng = random.Random(2026 + lid)
        base_cats = [dict(c) for c in lv["categories"]]

        # 生成多样候选：① 局部交换 + ② 静态露出率重排 + ③ 动态剥层波次队列
        candidates = []
        n_c = len(base_cats)
        for i in range(n_c):
            for j in range(i + 1, min(n_c, i + 5)):
                c = [dict(x) for x in base_cats]
                c[i], c[j] = c[j], c[i]
                if not has_adj_dup(c):
                    candidates.append(c)
        for _ in range(40):
            c = [dict(x) for x in base_cats]
            for _ in range(rng.choice([2, 3])):
                i, j = rng.randrange(n_c), rng.randrange(n_c)
                c[i], c[j] = c[j], c[i]
            if not has_adj_dup(c):
                candidates.append(c)
        for alpha in (1.2, 0.7, 0.2, -0.3, -0.8):
            for _ in range(20):
                scored = sorted(base_cats, key=lambda c: alpha * exp_rate.get(c["id"], 0.5) + rng.uniform(-0.35, 0.35), reverse=True)
                fixed = repair_adj(scored, rng)
                if fixed:
                    candidates.append(fixed)
        wave_cands = []
        for jit in (0.0, 0.12, 0.3, 0.55):
            for _ in range(10):
                wq = build_wave_queue(sim, base_cats, rng, jitter=jit)
                if wq:
                    candidates.append(wq)
                    wave_cands.append(wq)

        # Stage 1: 10-run fast screen
        if exp5_band:
            def fast_key(c):
                nw, ew = sim.eval_fast_pair(c, 10)
                return abs(nw - mid) + abs(ew - exp5_band[2]) * 1.5
            screened = sorted(candidates, key=fast_key)[:14]
        else:
            screened = sorted(candidates, key=lambda c: abs(sim.eval_fast(c) - mid))[:12]

        best_cand = None
        best_meta = None
        best_loss = 1e9

        for cand in screened:
            off = sim.eval_official(cand)
            if off["exp7"] < 95.0 or off["norm7"] < min_norm7:
                continue
            w5 = off["norm5"]
            if not (15.0 <= w5 <= hi + 8.0 if exp5_band else lo - 6.0 <= w5 <= hi + 6.0):
                continue
            bld = sim.eval_blind_120(cand)
            if bld["exp7"] < 95.0 or bld["norm7"] < min_norm7:
                continue
            loss, all_ok = score_candidate(off, bld, lo, hi, mid, exp5_band)
            if loss < best_loss:
                best_loss = loss
                best_cand = cand
                best_meta = (off, bld)
                if all_ok and abs(bld["norm5"] - mid) <= 5.0 and (exp5_band is None or abs(bld["exp5"] - exp5_band[2]) <= 4.5) and bld["exp7"] >= 99.0:
                    break

        # Stage 2: 若初筛未全部落入目标安全区，启动平滑峰值爬山精调
        need_hc = (best_cand is None) or (best_loss >= 25.0)
        if need_hc:
            hc_starts = [screened[0]] if screened else [base_cats]
            if wave_cands:
                hc_starts.append(wave_cands[0])
            for st in hc_starts:
                hc_cand, hc_meta, hc_loss = hill_climb_queue(sim, st, rng, lo, hi, mid, min_norm7, exp5_band=exp5_band, steps=120)
                if hc_cand and hc_loss < best_loss:
                    best_loss = hc_loss
                    best_cand = hc_cand
                    best_meta = hc_meta
                    if best_loss < 14.0:
                        break

        if best_cand and best_meta:
            off, bld = best_meta
            if bld is None:
                bld = sim.eval_blind_120(best_cand)
            print(f"  优化 · 官测(40): 普5={off['norm5']:.0f}% 老5={off['exp5']:.0f}% 普7={off['norm7']:.0f}% 老7={off['exp7']:.0f}% ({off['stars']}★)", flush=True)
            print(f"  优化 · 盲测(120): 普5={bld['norm5']:.1f}% 老5={bld['exp5']:.1f}% 普7={bld['norm7']:.1f}% 老7={bld['exp7']:.1f}%", flush=True)
            if args.apply:
                updated_html = replace_level_categories(updated_html, lid, best_cand)
                applied.append(lid)
        else:
            print("  [WARN] 纯队列未能命中目标区间，需微调局部 z 层级", flush=True)

    if args.apply and applied:
        with open(vl.INDEX_HTML, "w", encoding="utf-8") as f:
            f.write(updated_html)
        print(f"\n已无损写回 index.html: L{applied}（零改动坐标/尺寸/挂放）")


if __name__ == "__main__":
    main()
