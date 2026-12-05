# Electrolytic-Hydrogen-Optimal-Scheduling-Platform

面向配电网新能源消纳的源网氢协同优化调度研究平台

以风光荷预测为输入，结合配电网约束、ALK / PEM 电解槽和储氢边界，连接日前调度、日内滚动执行、方案对比与结果分析。前端为原生 ES modules，后端为 Flask、C++20 和 CPU PyTorch。

## 主要功能

- 历史数据导入、气象模式数据与 RS485 / Modbus RTU 现场接入，保留时间、单位和来源标记
- PyTorch LSTM 风光荷日前预测，默认使用最近 60 个完整历史日，并提供回测误差
- NSGA-II 日前调度、15 分钟滚动 MPC 和有设备、库存及网络边界的实时调节
- 日前独立 AC 校核、运行曲线、氢量与电量核算、候选方案和五方案对比
- 本地运行和 Render Docker 部署

气象模式和仿真样例不等同于现场实测。滚动执行中的网络检查采用线性模型，不应当作独立 AC 认证。实际输入下没有合法动作能满足网络边界时，执行越限最小的合法动作并逐时段列出越限；找不到合法的设备指令时仍会停止并报告原因。

## 本地运行

Windows 源码版首次使用运行 `FIRST_SETUP.bat`，安装完成后用 `START_PLATFORM.bat` 启动。服务就绪且处于普通权限时，通过 GHOS 专用 Edge / Chrome 配置请求开页；受限权限不启动浏览器，可点击复制地址在现有浏览器访问。启动控制窗口提供打开平台、复制地址、退出和关于入口，不重启已有浏览器。普通启动不会自动重复安装 PyTorch 或重编译 C++。

发送给他人展示可使用完整独立版 `GHOS.exe`，无需对方安装 Python 或 PyTorch。首次运行在 EXE 旁的 `GHOS-data` 准备内置环境并保存接收者自己的运行记录，目录不可写时提供文件夹选择入口。发送包不携带开发者的历史数据库或现场配置，也不要把自己运行后生成的 `GHOS-data` 一起发送。系统要求、使用步骤与构建方法见 [Windows 独立版说明](docs/WINDOWS_EXE.md)。

| 用途 | 入口 |
|---|---|
| 首次安装 | `FIRST_SETUP.bat` |
| 启动平台 | `START_PLATFORM.bat` |
| 启动诊断 | `tools/setup/START_DIAGNOSTIC.bat` |
| 修复预测环境 | `tools/setup/REPAIR_LSTM.bat` |
| 可选 MILP 审计环境 | `tools/setup/install_audit.bat` |

建议先验证仿真数据链路，再连接物理设备。RS485 设备需要在设备页配置真实 COM 口、地址和寄存器映射；云端无法直接读取本机 COM 口。

## 仓库结构

```text
.
├── app.py                   # Flask API
├── backend/                 # 数据、预测、模型与设备接入
├── cpp_engine/
│   ├── src/                 # C++20 求解与执行检查
│   └── third_party/         # 编译需要的 Boost 头文件
├── static/                  # 页面、样式、模块及运行素材
├── requirements/            # 分离的运行、预测和服务依赖
├── scripts/                 # 环境安装与 Windows 启动
├── tools/                   # 诊断和验证入口
├── tests/                   # 回归测试
├── deploy/                  # Docker、Render 和服务器配置
├── packaging/               # Windows 独立版构建与第三方许可
├── docs/                    # 数据链路、硬件与清理记录
├── Dockerfile
└── render.yaml
```

本地 `var/`、虚拟环境、编译器缓存和已编译引擎不提交到 Git。保留这些本地文件不代表它们是仓库冗余：数据库承载运行历史，环境和引擎用于本机启动。

## Render 部署

当前 GitHub 仓库根目录直接包含 `app.py` 和 `Dockerfile`，**Root Directory 留空**。选择 Docker Web Service，Dockerfile 使用 `./Dockerfile`，Build Context 使用 `.`，不要填一个不存在的 `platform` 子目录。

配置单实例、`/api/runtime/health` 健康检查和挂载到 `/app/var` 的持久盘。用户名、密码通过 Render 环境变量设置，不写进 Git。详细参数、认证、备份和上线检查见 [Render 部署说明](deploy/RENDER.md)。Linux / Render 实际部署仍需单独验收，本机回归不等于云端验收。

## 验证

```text
node --test tests/*.test.mjs
python -m unittest discover -s tests -p test_repository_hygiene.py
python -m unittest discover -s tests -p test_render_deploy.py
```

Node 用于前端回归，不是平台运行依赖。运行 Python 检查前需安装对应依赖；涉及 API 或原生求解的测试使用隔离数据目录，不要在正式运行库上做测试写入。

## 文档与素材

- [数据闭环说明](docs/DATA_CLOSED_LOOP.md)
- [硬件测试说明](docs/HARDWARE_TESTING.md)
- [变更记录](docs/CHANGELOG.md)
- [工作区仪表层与文字精简](docs/WORKSPACE_INSTRUMENT.md)
- [原生计算线程配置](docs/NATIVE_PARALLEL.md)
- [滚动控制与执行边界](docs/ROLLING_CONTROL.md)
- [Windows 独立版说明](docs/WINDOWS_EXE.md)
- [仓库清理与恢复](docs/REPOSITORY_CLEANUP.md)
- [保留素材来源](static/assets/hydrogen-v3/USAGE.md)

当前页面使用的照片、内联图标、字体及许可说明均保留。原始素材完整归档位于本地研究目录，不随源码重复上传。
