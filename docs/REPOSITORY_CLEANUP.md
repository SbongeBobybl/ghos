# 仓库清理记录 — 2026-10-08

范围仅为 Electrolytic-Hydrogen-Optimal-Scheduling-Platform 仓库，不包括外层研究资料、论文、归档或交接记录。

## 删除内容

| 内容 | 数量 | 原因 |
|---|---:|---|
| `static/assets/hydrogen-v3/02_SVG_SOURCE/` 原始 SVG | 72 | 运行图标已内联在 asset-visuals.js 或由 engineering-symbols.js 绘制，不读取这些独立文件 |
| `static/assets/hydrogen-v3/04_BANNERS/` 横幅变体 | 20 | 当前页面、样式、模块和测试均没有引用 |
| `web_wind_farm_01.png` 备用照片 | 1 | 当前能量区使用 web_wind_solar_01.png，备用照片未引用 |
| `static/app.js` 历史空入口 | 1 | 当前入口是 static/js/router.js；旧文件已不包含业务逻辑 |

94 个跟踪文件共 1,004,602 bytes。精确路径见 [删除清单](cleanup/2026-10-08-removed-files.txt)。清理前跟踪文件646个、合计8,215,709bytes；新文档和源树检查会占用少量空间。

本地还删除可重建的backend Python字节码缓存504,462bytes和2026-08-24遗留的hydrogen_grid_engine.staged.exe 2,449,920bytes。它们原本就不受Git跟踪，不会出现在远程删除列表。本轮合计删除3,958,984bytes；未动本地运行环境和正式数据。

## 保留内容

- 当前页面直接或动态使用的照片、字体、样例、内联图标和来源/许可说明
- 源码、回归测试、安装/启动脚本、Docker/Render及服务器配置
- Boost头文件（包含间接依赖及Windows/Linux条件编译分支）
- 本地虚拟环境、正式Windows/Linux引擎、var数据库和预测缓存
- 全部Git历史；不使用force push，不重写历史来压缩旧提交

数据库、虚拟环境与已编译引擎保留本地，但不会提交到GitHub。仓库根目录直接含app.py和Dockerfile，因此Render根目录留空；render.yaml已移除不适用的rootDir: platform。

## 恢复

删除的跟踪文件可从原提交6657ddb逐个恢复。例如：

```text
git restore --source=6657ddb -- static/assets/hydrogen-v3/01_WEB_PHOTOS/web_wind_farm_01.png
```

完整用户素材包在外层研究目录的hydrogen_assets_v3.zip，未删除。Python字节码会按需重建，新的staged引擎由构建脚本生成。不要恢复整个旧平台覆盖当前代码。

## 验证方式

全部前端回归78/78通过，test_repository_hygiene.py和test_render_deploy.py合计13/13通过。源树检查验证Root Directory、忽略规则、静态路径可达和删除清单。验证不改变求解模型、物理约束或正式数据库。文本统一LF，Windows批处理保留CRLF，避免云端脚本换行问题。
