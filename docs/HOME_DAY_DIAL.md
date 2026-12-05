# 首页「日程表盘」升级（2026-10-13）

首页首屏改为一块 24 h 调度表盘：表盘中的每一个刻度和色块都来自平台一次已通过独立 AC 校核的归档仿真（`static/data/home-evidence.json`），若当前会话已有完整且通过 AC 校核的计算结果则改用当前结果。滚动时指针走完一天，左侧依次讲解日前预测 → 日前调度 → 日内滚动 → 独立 AC 校核。背景的风场流线只是装饰，不读取任何数据。

## 改动范围

| 文件 | 作用 |
|---|---|
| `static/js/home-orbit.js`（新增） | 表盘 SVG、滚动章节、悬停 / 键盘逐时查看、入场动画、数据来源与逐时数据表 |
| `static/js/wind-field.js`（新增） | WebGL1 风场流线（无依赖）；浅色为纸面墨线，深色主题为夜空亮线；无 WebGL 时自动回退为 CSS 背景 |
| `static/css/home-orbit.css`（新增） | 首页舞台、表盘、页眉与原有区块的首页样式；默认浅色，`data-theme="dark"` 时切换为夜间版本 |
| `static/js/overview.js` | 首屏由照片 hero 换成表盘舞台；页脚换成氢巴尔末吸收线色带；画廊、「从预测到调度」、运行概览原样保留 |
| `static/js/router.js` | 离开首页时调用 `disposeHomeOrbit`，释放 WebGL、监听器和定时器 |
| `static/index.html` | 引入 `home-orbit.css`（仍在 `header-navigation.css` 之前），预载表盘数据和标题字体 |
| `static/fonts/*` | 新增 Hydrogen Display SC（思源宋体 / Noto Serif CJK 子集，标题用）与 Hydrogen UI SC Plus（补齐原子集缺的 63 个字），附 OFL 许可 |
| `tests/home_orbit.test.mjs`（新增）及 3 个测试的契约更新 | 见下文 |
| `tools/fonts/build_home_fonts.py`（新增） | 修改首页文案后重新生成字体子集 |

## 保持不变的约定

- 「界面动效」开关、系统「减少动态效果」、页面隐藏或离屏时，风场暂停或冻结为一帧静态图，入场动画直接落在最终状态。
- 表盘仅显示时间刻度直到数据载入；数据不完整或未通过 AC 校核时不画任何数据环，不补值。
- 滚动执行一章不声称 AC 认证（滚动中的网络检查是线性模型），只有第 4 章写独立 AC 校核。
- 不使用 CDN、外链图片或第三方库；所有字体本地自托管。
- 平台默认浅色；切到深色主题时首页使用夜间版本。

## 验证

```text
node --test tests/*.test.mjs      # 130 项通过（含新增 14 项）
```

本地以模拟 API 在 Chromium 中检查过：1440×900 与 390×844、浅色 / 深色主题、动效关闭、无 WebGL 回退、悬停与方向键逐时查看、章节跳转、离开再返回首页（无报错、只保留一个 WebGL 画布）。尚未在你的 Windows 机器、真实 Flask 后端和 GHOS.exe 独立版中实测；请启动平台后打开首页确认。

## 回滚

替换前的 `index.html`、`overview.js`、`router.js`、`FONT-PROVENANCE.md`、`CHANGELOG.md` 和 3 个测试文件保存在 `_work/home_day_dial_20261013/original/`（与仓库相同的相对路径）。把它们拷回原位并删除上表中的新增文件即可恢复；若这些文件此前已提交，也可直接用 `git checkout -- <文件>`。确认无误后可删除 `_work/home_day_dial_20261013/`。

## 设计参考

借鉴方式（只借机制与气质，不复制素材）：Oryzo / Lusion 的虚线轨道与刻度、Cartier Watches & Wonders 的表盘精度与金色细线、Ivress 的明朝体叙事、Active Theory 的流动光场、Hubtown 的切角按钮、Apple 的固定舞台滚动叙事、NASA 用实测数据说话的方式。参考站均为 three.js r178–r183（Bruno Simon 为 WebGPU）；本实现未引入 three.js，以原生 WebGL1 + SVG 完成。
