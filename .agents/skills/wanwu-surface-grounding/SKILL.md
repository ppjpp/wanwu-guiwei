---
name: wanwu-surface-grounding
description: >-
  Workflow for configuring and auditing 2.5D support surfaces, cabinet dividers/sidewalls,
  item scale & dual-pose parity, and visual overlay verification in 《万物归位》. Use when
  adjusting level item sizes, fixing floating/clipping props on furniture shelves or tilted
  tables, updating scripts/level_surfaces.json, or debugging Gate 8C / Gate 9 checks.
---

# 《万物归位》2.5D 落位与尺寸调优手册

## 1. 柜体 / 复杂家具 1% 精密测绘流程
1. **动台面/窄沿/挂件前先出 `1%` 网格图**：不要仅靠 5% 全图网格盲猜边界；遇到多格柜体、货架、壁炉窄台面、护栏沿、凸起木台侧面或挂钩/桌沿，先用 `--roi` 生成局部 `3×` 带数字标尺的 `1%` 网格图实测像素边界后再落位：
   `python3 scripts/surface_grounding.py grid --levels <id> --roi x0,y0,x1,y1 --out <scratch_dir>`
   - **后沿（背板内折线）**：取木板与背板交界的深色折线；
   - **前沿与护栏避让**：柜体收在玻璃侧板与前立柱内侧；木栈道/地板多边形严格退在矮护栏内沿地板，严禁把护栏顶梁画进 `floor`；
   - **真实净空 `max_h_pct`**：直接从标尺读出 `隔板面 y − 上层底板/柜顶底沿 y`，宁小勿大。
2. 在 `scripts/level_surfaces.json` 配置结构化防穿模约束：
   - 柜内分仓：`cabinet_mid_L/_R` 等，配置 `"strict_base_contain": true`、`"parent_silhouette"`、`"max_h_pct"`；
   - 四周立面围合：在 `wall_barriers` 添加 `"applies_to": "elevated"` 的顶板、中立板、左侧板、右侧板多边形；
   - 独立台座/火坑/躺椅/凸起侧面：画全 `floor_exclusions` 并给高大件上半身留足外扩余量；斜向开放桌面配置 `"inset_check": true` 与 `"contain_top": true`。

## 2. 尺寸梳理与跨姿态对齐流程
1. 按 `400×540` 视口标准宽（1376×688 背景下 `worldW = 1080px`，`1% w = 10.8px`）统一核对同章精灵渲染盒尺寸与可见像素大小，保留原库 `XL (7.0%–8.8%)`、`L`、`M`、`S` 阶梯。
2. 同步比对跨章复用件（如 `camp_backpack*`、`kg_blanket*`、`park_camera*`、`adv_magnifying_glass*`）避免破坏跨关对齐表；对 `*_stand` / `*_lying` 双姿态变体按体长对角线对齐（`≤ 1.35x`）。

## 3. 修复、叠层验收与全门禁校验
1. 自动落位与星级重平衡：
   `python3 scripts/surface_grounding.py fix --levels <ids...> --rebalance-z`
2. 清理 `0.5%–9.0%` 临界微遮挡灰区（保留原星级）：
   `python3 scripts/fix_overlaps.py --levels <ids...>`
3. 开启 `-v` 检查长条未分仓货架与叠层 `max_h_pct` 越界告警：
   `python3 scripts/surface_grounding.py audit --levels <ids...> -v`
4. 双视图与 `4×` 锚点目检（交付前自查：用 `--roi` 对照黑线/绿脚印/橙顶边线/粉禁区，逐张排查穿模、叠罗汉、机械等距排排站与构图冷热失衡；凡改过挂件或 `draped_edge_*` 90° 搭挂件必跑 `python3 scripts/audit_anchors.py`）：
   `python3 scripts/surface_grounding.py render --levels <id> --overlay --roi x0,y0,x1,y1 --out <scratch_dir>`
5. 最终一键全量只读门禁确认（含 Gate 8D / 7D / 8C / 9B / 9C）：
   `python3 scripts/release_prep.py --verify-only`

## 4. 货架丰满度、挂钩真挂环与底图防撞车硬规范
1. **宽桌与窄货架分治**：开放宽桌面启用 `strict_base_contain: true`；多层斜向窄货架（均纵深 `≤ 2.60%`）严禁开启 `strict_base_contain` 或盲目 `0.88` 缩边，改按每格隔板中轴线精排 `2–3` 件（大件置顶层、中小件排中下层）。
2. **防洗空自检**：运行 `surface_grounding.py fix` 后核对 `ejected_to_floor` 数量（单次 `≥ 8` 件触发 `[ANTI-WASHOUT]` 告警时立即停手排查配置）；目检整关渲染图确认多格货架饱满、地面过道无堆山（Gate 9C 自动拦 `>40%` 空格）。
3. **挂钩区真挂环对齐**：墙面挂杆/S 钩区（非洞洞板）仅放带挂环的挂式精灵，必配 `hookX`/`hookY` + `HANG_ANCHORS` + 同步渲染中心 `x`/`y` + `z=5`（Gate 7D 自动拦无锚点静物），并出 `--roi` 放大图目检挂环贴紧钩底；挂钩正下方有搁板时留空防穿板。
4. **底图已绘家具防撞车**：新关/改关前先对照裸底图清单，凡底图已画出的家具/地标（如木凳、桌椅、大型机械臂）严禁设为同类可拾取物品。
5. **独立大桌防爬墙与禁假底层隔板**：独立中心大桌桌面必配 `contain_top: true` + `inset_check: true`，**必须同时配整块桌体的 `wall_barriers`（`applies_to: "floor"`）** 防止地面件上半身爬上桌腿/侧板，且严禁在厚桌板下方窄缝硬配 `max_h_pct ≥ 8%` 的假底层搁板（Gate 9C 自动阻断）。
6. **坐具统一压最底层防漂浮**：木凳等可拾取坐具（`ws_stool`）须按纵深排序压在地面最底层 `z=10–15`（高于墙钩 `z=5`、严格低于普通道具 `z≥25`，Gate 7D 自动校验），严禁高 `z` 悬压在杂物上。
