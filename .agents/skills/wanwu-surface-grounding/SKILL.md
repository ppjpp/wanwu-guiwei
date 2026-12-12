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
1. 不要仅靠 5% 全图网格盲猜隔板坐标；遇到多格柜体/货架，先用工具内置 `--roi` 生成局部分区 `3×` 带数字标尺的 `1%` 网格图精确定位：
   `python3 scripts/surface_grounding.py grid --levels <id> --roi x0,y0,x1,y1 --out <scratch_dir>`
   - **后沿（背板内折线）**：取木板与背板交界的深色折线；
   - **前沿（前玻璃立柱内侧）**：左右两侧严格收在玻璃侧板与前立柱内侧；
   - **真实净空 `max_h_pct`**：直接从标尺读出 `隔板面 y − 上层底板/柜顶底沿 y`，宁小勿大。
2. 在 `scripts/level_surfaces.json` 配置结构化防穿模约束：
   - 柜内分仓：`cabinet_mid_L/_R` 等，配置 `"strict_base_contain": true`、`"parent_silhouette"`、`"max_h_pct"`；
   - 四周立面围合：在 `wall_barriers` 添加 `"applies_to": "elevated"` 的顶板、中立板、左侧板、右侧板多边形；
   - 斜向开放桌面：配置 `"inset_check": true` 与 `"contain_top": true`。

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
4. 双视图出图验收（务必用 `--roi` 对比黑线、绿脚印、橙顶边线、粉禁区与真实画面遮挡/错层）：
   `python3 scripts/surface_grounding.py render --levels <id> --overlay --roi x0,y0,x1,y1 --out <scratch_dir>`
   `python3 scripts/surface_grounding.py render --levels <id> --roi x0,y0,x1,y1 --out <scratch_dir>`
5. 最终一键全量只读门禁确认（含 Gate 8D）：
   `python3 scripts/release_prep.py --verify-only`
