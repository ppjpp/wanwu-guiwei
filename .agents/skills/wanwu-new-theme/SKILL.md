---
name: wanwu-new-theme
description: >-
  End-to-end 6-stage SOP for adding a new 6-level chapter/theme in 《万物归位》:
  sprite reuse discovery, GDD-aligned spec validation, 1376x688 BG/sheet preprocessing
  with offline pre-baked variants, 2.5D surface calibration, anti-micro-overlap fixing (Gate 8D),
  and final verification.
---

# 《万物归位》新主题开发标准流 (v5.8+ · GDD 对齐版)

每次新增一个 6 关主题（`2★ / 3★ / 4★` × 2 组），严格按以下 6 个阶段推进，并确保与《完整游戏策划案与工程规范》第三/四/五/六章 100% 一致：

---

## 阶段一：方案自查、复用盘点与 Spec 预审（写代码前先对齐红线）
0. **发文字方案前必过 4 步自查（不先纸上谈兵）**：
   - ① **复用先查真名**：严禁凭记忆猜旧图键名，先用 `--catalog` 确认现存贴图名、标准分类与 `std_w`；
   - ② **新词先测读音与重名**：美式词优先 1–2 词、不与现有词库重名，且必须实测有道 `type=2` 可清晰出声；
   - ③ **底图先避 3 雷区**：严禁汉字/招牌文字；夜景深色仅放顶角 `≤ 25%`，下方 `≥ 72%` 承载面保持亮色（`72%–79%`）；禁用密格多宝阁与多级窄台阶；
   - ④ **比例与食物先定妥（`10–42cm` 硬门禁）**：每件新精灵必须在 Spec 中声明真实物理长度 **`real_cm`（严格限定 `10–42cm`，由 `prep_theme_assets.py --verify-spec` 自动阻断）**——`<10cm` 小食物/小零件严禁单颗绘制（改为一碟/一盒/一板/一叠成组造型抬至 `≥10cm`），`>42cm` 巨型物体改为桌面迷你/折叠款（`≤42cm`）或画进底图地标；同关物理跨度控在 **`3×–4×`** 内；每关配足原生 `XL (6.8%–8.8%)`；敞口热食只上桌（按桌台面积合理配比防叠杯）、带盖封闭容器可落地；剩余 ZIP 预算 `< 1.5 MiB` 时总新增 PNG 控在 `≤ 24` 张。
1. **盘点可复用精灵与当前包体预算**：
   ```bash
   python3 scripts/prep_theme_assets.py --catalog --query <关键词...>
   ```
   - 优先复用现有 470+ 精灵（必须沿用原规范分类与宽幅关基准 `w%`）；控制每章全新手绘原图 **≤ 20 张**，`wanwu-guiwei-minitool.zip` 必须 `≤ 10.00 MiB`。
   - **老图比例分流（`L79+` 按需准入，不动老关）**：① `--catalog` 标 `[新主题禁用]`（`retire_for_new_themes: true`）的失调老图禁用于新主题；② 画风可用但老关 `w%` 偏歪的老图，在 `sprite_scale_registry.json` 标 `recalibrated: true` 后改按 `scale_tool.py` 新算 `w%`（豁免 `L3–L54` 旧基准、只锁 `L79+` 统一）；③ 复用未登记 `real_cm` 的老图会被 `--verify-spec` 拦下，用一批清一批。
   - **变体预烘焙铁律（严禁使用 `COLOR_VARIANTS` 运行时变色）**：保持 `const COLOR_VARIANTS = {};`，同款换色变体必须在 Spec 的 `prebaked_variants` 中声明，构建前由工具**离线预烘焙为独立透明 PNG**（每张在 160px 图集中仅约 `6.5 KB`）。
2. **编写 `scripts/themeN_<key>_spec.json`**（格式参考 `scripts/theme9_market_spec.json`）：
   - 支持 `sprite_sheet` / `sprite_sheets`、`bg_options`、`hollow_hole_items`、`prebaked_variants`、`new_vocab`、`levels`。
   - **品类与词库红线（Gate 2C/2D + Gate 5）**：
     - 独立品类数：**`2★ ≥ 9`、`3★ ≥ 10`、`4★ ≥ 11`**，硬上限 **`≤ 15` 类**；
     - 禁止复合类（`A 与 B`）、抽象兜底类（`大件摆件 / 时尚配饰 / 复古玩具 / 小物件`）与同关近亲冲突（`plush×toy_dino`、`can×tropical_drink`、`snack×park_snack`、`cups×mug`、`book×pic_book` 等）；辨识度高的单品（如香水/皮带/猫爬架等）直接**单品直呼其名**，不引入冷僻词；
     - **盒子图标实物可见（Gate 2E / 2F）**：全游戏保持一类一图，且宽幅关中若某分类仅含 1–2 种物品，必须投放该分类盒子图标对应的实物（或混排 ≥ 2 件），严禁“盒子画 A、关里全是 B”造成图文脱节；
     - 每词条必须为**纯美式英语首字母大写（Title Case）+ General American IPA**（零英式拼写/RP 音标）并确保 **100% 有道 `type=2` 发音覆盖**。
3. **跑零代码 Spec 预检（自动联网实测有道发音）**：
   ```bash
   python3 scripts/prep_theme_assets.py --verify-spec scripts/themeN_<key>_spec.json
   ```
   - 自动阻断 `COLOR_VARIANTS`（Gate 1B）、Gate 2B 串类、Gate 2C 近亲冲突、Gate 2D 品类下限/上限、Gate 2E/2F 盒子图标冲突/变形图/单双品图文脱节、Gate 8C 基准宽漂移 `>8%` 与缺少原生 XL、Gate 5 英式用词/RP 音标/Title Case 异常、**有道美音不可用词**及 10 MiB 体积超标，并提醒重名与 `>2` 词偏长词条（仅无网环境传 `--skip-tts`）。

---

## 阶段二：GDD 防穿模友好生图与拼版规范
1. **底图（6 张 `1376×688` / AR 2.00）硬红线**：
   - **满屏无白边 + 强制风格锚定（严禁漂浮剖面盒）**：提示词严禁出现 `cut-away`、`diorama`、`cross-section`、`floating room`、`white margin`；必须显式要求 `full-bleed edge-to-edge interior filling 100% of the canvas with zero borders or margins`，且生图前**必须挂载项目 `assets/bg/` 中 1–2 张既有精品满屏底图**（如 `mkt_bakery_wide.jpg`、`fac_rd_wide.jpg`）作为 `image_references` 锁定手绘厚涂质感与 2:1 宽幅满铺比例。
   - **先自检再展示（不合格当场后台重画）**：每批底图生成后，必须先按“① 四角零白边满铺、② 左中右三区家具饱满不空旷、③ 画风与既有精品关一致、④ 台面/货架 100% 清空无杂物/无文字”逐张自检；**凡不达标当场重画，严禁把半成品端给用户验收**。
   - **严格 38°–45° 高俯角平行斜轴等轴测**：严禁正面一点透视、左右对称门柱或 `0°` 水平横摆柜台；顶部天空/后墙死区 **`≤ 25%`**，确保 **`≥ 72%–78%`** 为平整宽敞承载面且全画幅满铺零白边。
   - **材质随场景差异化**：严禁千篇一律全用木架（按地貌选用瓷砖、不锈钢、石阶、藤编、彩绘货架等）。
   - **单关 Hero Anchor（1–2 处固定地标锚点）**：每张底图内置 1–2 个强辨识度大型固定地标区分关卡；空场景严禁出现人物、文字、LOGO 或可拾取小杂物，采用柔和明快、饱和度适中的手绘平涂/厚涂退后（目标亮度 **`72%–79%`**、饱和度 **`30%–42%`**）。
   - **隔板与容器尺寸**：每屏 2–3 件主家具，承重隔板**单格净高 ≥ 画高 18%** 且进深完整承托 `w=3.6%–4.8%` 物品；优先开放 2–3 层大间距架台与干净地板，少用密格玻璃立板柜。
2. **新精灵拼版（纯白底 `4×3` / `4×4` 网格）**：
   - 使用暖墨棕 `#321c11` 粗墨线与统一白底构图；带封闭内孔（杯耳、绳圈、空心项圈扣）的条目写入 `hollow_hole_items`。

---

## 阶段三：一键批量预处理与双检查出图
```bash
python3 scripts/prep_theme_assets.py --spec scripts/themeN_<key>_spec.json \
  --raw-dir raw_themeN --style l25 --grid-dir /tmp/sg --contact-sheet /tmp/sg/themeN_sheet.jpg
```
- 自动完成 `1376×688` 裁切调色与亮度/饱和度统计、5% 坐标网格出图、纯白泛洪去底 + 内孔去白 + 连通域碎点清理（Gate 7）、**切片 MD5 重复图检测**、`prebaked_variants` 离线预烘焙独立 PNG 变体生成，以及透明棋盘格拼版预览。
- 查看 `/tmp/sg/themeN_sheet.jpg` 确认零白洞、零白边、无重复切片、无断臂碎点。
- **自动反算推荐 `w%`（严禁凭手感估尺寸）**：把新精灵基键与 `real_cm` 写入 `scripts/sprite_scale_registry.json`，随后运行：
  ```bash
  python3 scripts/scale_tool.py calc-spec scripts/themeN_<key>_spec.json
  ```
  工具按统一物理曲线（`10 × cm^0.70`）自动扣除 `256×256` 透明留白并给出精确 `w%`，阶段四直接照填。

---

## 阶段四：写入 `index.html` 与 2.5D 承重面校准
1. 在 `index.html` 注册 `ASSETS_SRC`（带当前版本 `?v=X.Y.Z`，保持 `COLOR_VARIANTS = {}`）、`ITEM_EN_MAP / ITEM_IPA_MAP / ITEM_PHRASE_MAP`、`CAT_EN_MAP`、`LEVEL_LIST_META` 与 6 关 `LEVELS` 数据：
   - **宽幅关必配开关**：显式写 `allowPan: true, allowPinchZoom: true, worldWidthRatio: 1.9`；
   - **尺寸与混排（Gate 8C）**：保留每关 2–3 类 `XL/L` 底层大件（`5.2%–8.8%`、8–14 件），**XL（`w ≥ 6.8%`，优选 `7.0%–8.8%`）必须压底层低 `z`（`12–24`，位于墙面挂件/坐具之上、常规小物之下，露头 `≥ 45%`）**，缺 `XL` 时必须选用贴合场景的原生 `XL` 品类，**严禁强拉老素材 `w%`（漂移 >8% 直接阻断）**；**新增 `256×256` 精灵严禁只看纸面 `w%`，必须按扣掉透明留白后的真实可见像素（`1376px` 基准宽）定尺寸**，确保 `min(vis_w, vis_h) ≥ 25px` 且符合生活常识顺序（容器 > 食物、器具 > 零食）；细长竖图 `w ≤ 3.2%`，站姿 `_stand` 与躺姿 `_lying` 按 400×540 对角线体长比 `≤ 1.35x` 对齐；同一精灵有兄弟/双态变体且单关 `≥ 4` 件时 **50/50 混排**（Gate 2G 硬校验；新主题单关 `≥ 8` 件高频新品须增配离线换色变体）；
   - **摆放常识与 4 层景深（Gate 9B / 7D）**：无包装/裸露食物与敞口饮品**严禁落地**（仅限 `elevated_zones`），台面拥挤时调整食物品类占比与交错排布、禁止挪到地面；直立件角度 `±5°` 内，扁平/手持件 **`±15°–55°` 宽角度散落 + 50% `flipX` 镜像**，严守 `墙面/挂架挂件 (z≤8) < 90°搭挂 (z=16-18) < 重叠桌面静物 (z>18, 常规20-24) < 前景地面`。
2. 参考 `wanwu-surface-grounding` 技能配置 `scripts/level_surfaces.json`，运行：
   ```bash
   python3 scripts/surface_grounding.py fix --levels <id1 id2 ...> --rebalance-z
   ```

---

## 阶段五：微遮挡清理 + 离线掩码 + 双视图视觉验收
1. **自动消除 `0.5%–9.0%` 临界微遮挡（保原星级）**：
   ```bash
   python3 scripts/fix_overlaps.py --levels <id1 id2 ...>
   ```
2. **刷新 32×32 离线像素掩码**：
   ```bash
   python3 scripts/gen_sprite_masks.py
   ```
3. **交付前自审三件套（双视图 + 4× 锚点 + GDD 目检，全部过关再交差）**：
   ```bash
   python3 scripts/surface_grounding.py render --levels <id1 id2 ...> --overlay --out /tmp/sg
   ```
   - 凡动过挂件或 `draped_edge_*` 90° 边缘搭挂件，必须加跑 `python3 scripts/audit_anchors.py` 并目视检查 `/tmp/audit_edges_empty_4x.jpg` 红十字折痕锚点；
   - 必须运行 `python3 scripts/validate_levels.py --levels <id1 id2 ...>` 确认 **`Gate 8C-Phys`**（物理曲线贴合与零大小倒挂）全绿；
   - 必须生成并目检 **1:1 排排站尺子图**：
     ```bash
     python3 scripts/scale_tool.py lineup --levels <id1 id2 ...> --out /tmp/scale_lineups
     ```
     在一条基准线上 3 秒扫视所有道具真实高低胖瘦，确认无比例倒挂与明显违和后再进下一阶段；
   - 必须**逐张人工目检每关渲染图**，自查并消除：高大件上半身戳进桌底/火坑/柱子、`floor` 吞进护栏或木台侧面、同品竖直“叠罗汉”或机械等距直排、左右/前后冷热极度不均。

---

## 阶段六：一键全量验收与按需发包
1. 运行只读全检流水线（必须全绿 0 失败）：
   ```bash
   python3 scripts/release_prep.py --verify-only
   ```
   依次校对：`sprite_masks` 1:1 覆盖、54+ 全关承重面 0 失败、`fix_overlaps --all --dry-run` 0 灰区、离线 Tailwind `missing=0`、以及 `validate_levels.py` 全量 Gate 1–9 + Gate 8D。
2. 仅在用户明确要求发版/同步时执行：
   - 更新 `LOBBY_SHOWCASE_PRESETS` 后运行 `python3 scripts/gen_lobby_previews.py --levels <showcase_id>`；
   - 运行 `python3 scripts/release_prep.py --bump minor`（**新增 6 关主题必升 `MINOR`，同时确保新图/改图 `ASSETS_SRC` 的 `?v=X.Y.Z` 同步新版本**）并按需 `git push`。
