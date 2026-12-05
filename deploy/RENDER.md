# Render 部署设置 — 2026-10-08

本项目是原生 HTML/ES modules/CSS + Flask + C++20 + CPU PyTorch，不是 Node 静态站点。选择 **Web Service / Docker**。已经准备 Dockerfile、Gunicorn 配置和 Blueprint 示例；本机没有 Docker/可用 WSL，本轮没有完成容器构建或云端部署，不应把以下配置视为已上线证明。

## 1. 准备仓库

当前 Electrolytic-Hydrogen-Optimal-Scheduling-Platform 仓库根目录直接包含平台源码，只提交源码、当前静态素材、依赖和部署说明。不要上传外层研究文件夹、论文、压缩包、现场记录、`var/`、虚拟环境、Windows exe 或密码。外层 `agent.md` 不属于这个 Git 仓库。`.gitignore` 和 `.dockerignore` 排除本地数据库、缓存和环境，推送前仍需检查实际待提交列表。

本指南的默认仓库结构：

```text
repository/
  Dockerfile
  render.yaml
  app.py
  backend/
  cpp_engine/src/
  cpp_engine/third_party/
  static/
  requirements/
  deploy/
```

本仓库 Root Directory 留空，render.yaml 已移除 rootDir 覆盖。只有以后另建一个外层包含 platform 子目录的仓库，才设置 rootDir: platform；不要混用两种布局。

## 2. Render 创建 Web Service 的每个参数

在 Render 点击 New → Web Service → 连接你的 GitHub 仓库。不要选择 Static Site。

| 参数 | 填写值 / 操作 |
|---|---|
| Name | `hydrogen-workbench`，若名字被占用加自己的后缀 |
| Region | `Singapore`，建议值，适合中国使用者；实际网络延迟仍需测量 |
| Branch | 选择实际包含最新代码的分支，例如存在的 `main`；不要凭空创建名字 |
| Root Directory | 留空（当前仓库根目录已有 app.py 和 Dockerfile） |
| Language / Runtime | `Docker` |
| Dockerfile Path | `./Dockerfile`（相对 Root Directory） |
| Docker Build Context | `.`（相对 Root Directory） |
| Build Command | 不填；Dockerfile 自带编译和依赖安装 |
| Start Command / Docker Command | 留空，执行 Dockerfile 的 CMD |
| Pre-deploy Command | 留空；持久盘在 build / pre-deploy 阶段不可访问 |
| Compute Plan | 推荐先 `2c-4g`（2 CPU / 4 GB，旧名 Pro）；频繁训练或重算用 `4c-8g`（旧名 Pro Plus） |
| Number of Instances | `1`，当前 SQLite 与进度状态不支持横向多实例 |
| Health Check Path | `/api/runtime/health`；不要用等待原生锁的 `/api/health` |
| Auto Deploy | 初次推荐关闭，完成验证后手动部署；避免计算中途被重启 |
| Persistent Disk Name | `hydrogen-data` |
| Disk Mount Path | **`/app/var`** |
| Disk Size | 先 `5 GB`，用量增加后再扩容 |

免费计划不适合本平台的完整计算：算力/内存有限、空闲会休眠，且不能挂持久盘。`2c-4g` 是起始配置建议，不是全部复杂工况的性能保证。资费请在创建时核对 Render 当前价格，本文未订购任何付费服务。

## 3. Environment Variables

| Key | Value |
|---|---|
| `PORT` | `10000`（Render 自带此默认值，保持即可） |
| `HGP_REQUIRE_AUTH` | `1` |
| `HGP_WEB_USER` | 自己指定用户名，例如 `researcher` |
| `HGP_WEB_PASSWORD` | 自己生成至少 16 字符的强随机密码；作为 Render secret 填入，不放 Git / 文档 |
| `HYDROGEN_GRID_CPP_ENGINE` | `/app/cpp_engine/bin/hydrogen_grid_engine` |
| `HGP_LSTM_CACHE` | `/app/var/cache/lstm` |
| `OMP_NUM_THREADS` | `1` |
| `MKL_NUM_THREADS` | `1` |

Python 版本由 Docker 基础镜像固定为 3.12，不需要另填 `PYTHON_VERSION`。不需要 `NODE_VERSION`、`DATABASE_URL`、`npm install`、`npm run build`。Docker 镜像安装现有 requirements 中的 CPU Torch 与 Pyomo/HiGHS，可运行预测、原生求解及可选 MILP 复核；不会打包本地已训练缓存。

运行命令由 CMD 自动执行：

```text
gunicorn --config deploy/gunicorn.conf.py deploy.render_wsgi:application
```

该配置监听 `0.0.0.0:$PORT`，采用 1 worker / 4 threads。不能直接沿用 `deploy/start_server.sh`：那是 Ubuntu + Nginx 的方案，监听 `127.0.0.1`，用于 Render 会导致端口不可达。不能增加 worker 来“提速”：当前原生引擎锁与进度注册表是进程内状态。

## 4. 访问保护与共享状态

Render 专用 WSGI 入口增加 HTTP Basic 密码保护；浏览器第一次访问会要求用户名与密码。Render 的 HTTPS 终止层保护凭证传输，不能把同样方案用于裸 HTTP 公网。未配置密码或密码不足 16 字符时，入口拒绝启动，不会裸露平台。唯一免登录端点是轻量 GET/HEAD 健康检查。

这是**单个研究团队共享实例**，不是多用户隔离系统；授权团队成员仍共享场景、运行档案和设备配置。此保护不改变本地 `python app.py` 的使用方式。公开多用户服务还需要账户/角色、每用户数据隔离、限流、作业队列与配额，不能仅关闭 `HGP_REQUIRE_AUTH` 就称为生产平台。

## 5. 持久数据、首次启动与备份

`/app/var` 挂载保存 runs.sqlite3、datahub.sqlite3、设备配置和预测缓存。原生二进制放在 `/app/cpp_engine/bin`，在构建阶段生成，不放持久盘。没有持久盘，重启/部署就会丢失数据库与缓存。

首次云端启动会创建新的默认场景库，不会自动带上本地历史档案。不要在运行中的本地 SQLite 上直接复制主文件；如需迁移，在停止写入后或用 SQLite backup API 制作一致备份，确认敏感数据可上传，再通过 Render 受控 Shell/SSH 导入挂载目录。先备份云端已有数据，禁止直接覆盖正在使用的数据库。

持久盘导致部署会有短暂中断，也不能扩为多实例；不要在实验未完成时 redeploy。日常用 SQLite backup API 做数据库级备份，不只依赖磁盘快照。

## 6. 首次部署验收

1. 构建日志中确认 C++ `--self-test` 成功、CPU Torch / Flask / Pyomo / HiGHS 安装检查成功。如果失败，保留具体失败日志，不能以删掉 Torch 或放宽设备约束代替修复。
2. Render 服务显示 Live 后，访问 `https://你的服务.onrender.com/api/runtime/health`，检查 `ok:true`、`native_engine.available:true`、`lstm.installed:true`。
3. 正常浏览首页、登录后查看 `/api/native/health`；记录实际引擎版本。首页图与按钮可用不等于计算链路已验证。
4. 导入至少 30 个完整历史日（建议 60 日），执行预测、日前调度、同一边界的滚动优化、等成本实验，确认进度、约束与最终状态。现有耗时任务仍是同步 HTTP，请勿把 Gunicorn timeout 当成业务截止时间；未验证 Render 链路能稳定承载最长冷算时长。
5. 重启服务后检查历史档案仍在，才算持久盘验收通过。确认没有运行任务后再测试重启。
6. 云主机不能直接读取电脑的 Windows COM / RS485；现场设备需本地网关通过 HTTPS/MQTT 上报。云端模拟数据不能标为现场实测。

2026-10-08 更新：2.0.4 修复双层控制重复使用爬坡裕量、实际网络/库存联合动作检查，以及期末可达库存保护。当前原生源和正式 Windows 引擎为 2.0.5，补充多设备弃电修正预算与并列电压节点的选择修复，物理限值没有放宽。历史数据和预测已绑定装机容量，旧预测需重新生成。Windows 默认仿真 96 步滚动及 11 台新能源设备的实际日前计算通过，后者也经独立 Python AC 复核。Linux 镜像会从当前源码编译，仍须在 Render 实机复验。等成本实验完整冷/暖验收仍待完成，不能将本机回归当成所有云端计算已通过。

## 7. Blueprint 可选方式

选择 New → Blueprint，当前仓库的配置文件路径选 `render.yaml`，不设置 rootDir。先阅读将创建的付费计算与磁盘配置，再由你确认创建。密码为 `sync:false`，需要手动填入。Blueprint 不会自动上传本地数据库。

## 官方依据

- [Docker on Render](https://render.com/docs/docker)：Dockerfile / Docker command 与构建设置。
- [Web Services](https://render.com/docs/web-services)：`0.0.0.0`、`PORT`、Web Service 类型。
- [Compute Plans](https://render.com/docs/compute-plans)：当前 plan ID 与 CPU/RAM。
- [Persistent Disks](https://render.com/docs/disks)：付费服务、挂载、重启持久性、部署中断与单实例限制。
- [Blueprint YAML Reference](https://render.com/docs/blueprint-spec)：路径、配置字段与 secrets。
- [Monorepo Support](https://render.com/docs/monorepo-support)：设 rootDir 后 Dockerfile 与 context 相对该目录。
- [Regions](https://render.com/docs/regions)：Singapore 选项。
- [CPU PyTorch wheels](https://download.pytorch.org/whl/cpu/torch/)：现有 Torch 版本的 Linux Python 3.12 wheel。

以上链接查阅日期为 2026-10-08，费用及控制台名称以后可能变化。
