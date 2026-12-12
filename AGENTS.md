# 《万物归位》工程行为规范

## 核心文件与门禁铁律
- 关卡与资源唯一真相源为 `index.html`，承重面配置为 `scripts/level_surfaces.json`。
- 任何关卡、尺寸、位置、层高或承重面修改后，必须全量通过以下校验（或一键运行 `python3 scripts/release_prep.py --verify-only`）：
  1. `python3 scripts/surface_grounding.py audit --all-configured`（0 失败）
  2. `python3 scripts/fix_overlaps.py --all --dry-run`（除双挂钉互挂外，0 处 `0.5%–9.0%` 临界微遮挡灰区）
  3. `python3 scripts/validate_levels.py`（Gate 1–9 + Gate 8D 全绿，且保持每 3 关组内 `2★ / 3★ / 4★` 难度阶梯）
- 新主题开发按 `.agents/skills/wanwu-new-theme/SKILL.md` 流程先用 `python3 scripts/prep_theme_assets.py --catalog / --verify-spec` 盘点复用与预算，再用 `--spec` 批量出图与预检；新增或改动微遮挡后用 `python3 scripts/fix_overlaps.py --levels <ids>` 自动清理。
- 未经用户明确要求，禁止推送 Git、重建 `scripts/build_minitool.py` 打包产物或覆盖 `assets/preview/before_l*.jpg`（若改了大厅展示关视觉内容，完成后提醒用户是否运行 `scripts/gen_lobby_previews.py --levels <id>` 同步刷新首页预览图）。

## 2.5D 承重面与防穿模规范
- 多格柜体禁止跨立板画成整条长带：必须按竖向立板拆仓（如 `_L` / `_R`），并在 `wall_barriers` 中配置 `applies_to: "elevated"` 覆盖顶板、中立板及左右玻璃侧板。
- 柜内隔板必须依据 `1%` 网格放大图贴合真实木板满纵深（不得腰斩后半木板），并启用 `strict_base_contain: true`、`parent_silhouette` 与真实实测的 `max_h_pct`（禁止凭感觉猜高）。
- 有壁面隔板启用 `strict_base_contain: true`（同时约束 `*_lying` 平躺件头部不穿入背板）；斜向开放大桌面启用 `inset_check: true` + `contain_top: true`。
- 摆放高大物品（站姿玩偶、XL 箱）前后方地面时，避免把高 `z` 地面物品塞在桌后死角导致 `z` 错层穿插。

## 物品尺寸与变体规范
- 同关、同章内同一精灵 `img` 保持统一 `w%`（对照 `validate_levels.py` Gate 8C）；每个主题须保留适量 XL 底层大件（`7.0%–8.8%`、`z` 置底）。
- 站姿（竖图）与躺姿（横图）等跨形态变体禁止直接套用相同 `w%`，必须按 `400×540` 视口渲染对角线体长（`diag_px`）与主体尺寸对齐（Gate 8C `≤ 1.35x`）。
- 视觉复核优先渲染 `--overlay` 与局部裁切，避免无目的反复读取过多大图消耗上下文。

## 分类图标与无损难度校准规范
- **分类命名与盒子图标「一类一图」（Gate 2E）**：全 54 关同一分类 ID 保持唯一中英文名与唯一盒子图标（115 分类 = 115 唯一图标），严禁跨类重图、严禁使用挂放/搭边变形图作盒子图标，分类名遵循精准上位词原则。
- **统一过关率难度标准与无损调优（`scripts/tune_difficulty.py`）**：已淘汰旧槽位峰值指标，统一以「全解锁 3箱7槽 老手 ≥ 95%、普通 ≥ 75%」为硬底线，并以普通 2箱5槽 过关率锚定三档安全中心区（🌿 轻松 2★ `84%–98%` / ⭐ 标准 3★ `55%–70%` / 🔥 挑战 4★ `25%–38%`）；存量关调难度优先运行 `python3 scripts/tune_difficulty.py --levels <ids> --apply` 纯调 `categories` 出箱队列（零动坐标/尺寸/挂放），并以 120 局独立盲测复核防边界抖动。
