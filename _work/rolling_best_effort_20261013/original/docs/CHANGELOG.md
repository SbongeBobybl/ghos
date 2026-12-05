# Changelog

## 工作区仪表层 — 2026-10-13

- 其余九个页面沿用首页日程表盘的语言：纸面底色、金色细线、宋体标题、细体数字、切角主按钮；首页文件未改动
- 每次进入页面播放一次入场，标签页金线滑动，时间滑杆带整点刻度；遵守动效开关与减少动态效果
- 移除重复文字（重复的路由标题、英文小标、复述标题的副标题与提示句）；数值、来源标记与精度说明保留
- 修复：深色主题下环形图中心数值不可见；手机宽度下滚动控制区把页面撑宽；设备状态行重复显示「暂无数据」
- 新增工作区标题字体补充子集及重建脚本
- 新增 8 张 Unsplash 照片（本地 WebP，约 0.8 MB，来源见 `static/assets/photo/PHOTO-SOURCES.md`）：首页舞台背景（浅色雾海风机 / 深色山岚）与各页面页头氛围图
- 修复：在首页切换深浅主题后风场背景停留在旧主题；首页页头下方的 1 px 亮线
- 说明与回滚见 [工作区仪表层](WORKSPACE_INSTRUMENT.md)

## 首页日程表盘 — 2026-10-13

- 首屏改为 24 h 调度表盘：负荷 / 可用风光、ALK / PEM 制氢功率、15 min 滚动刻度与 2 h 预测窗、非平衡节点电压带与 0.95 / 1.05 p.u. 限值，全部取自已通过独立 AC 校核的归档仿真或当前结果
- 滚动驱动四章叙事（预测 → 日前调度 → 日内滚动 → AC 校核），悬停或方向键逐时查看，附数据来源与逐时数据表
- 新增无依赖 WebGL 风场流线背景（装饰），遵守动效开关、减少动态效果与离屏暂停；无 WebGL 时回退为 CSS
- 默认浅色方案，深色主题下使用夜间版本；新增本地标题字体子集及 OFL 许可
- 说明与回滚见 [首页日程表盘](HOME_DAY_DIAL.md)

## 原生引擎 2.0.7 — 2026-10-09

- 修复滚动安全筛选拒绝后返回非法动作，以及日前参考直接作为不可达回退的问题
- 补充继承连续功率档位与最小开停时长成熟前的状态区分，执行轨迹增加独立爬坡和开停校验
- 联合动作候选接入线程池，当前滚动与整日回放增加真实后台进度与线程配置
- 整理滚动控制区两层布局，保留输入和展开状态，补充逐时执行核算数据
- 说明和边界见 [滚动控制](ROLLING_CONTROL.md)

## 原生引擎 2.0.6 — 2026-10-09

- 种子候选状态及 NSGA-II 个体评估接入持久计算线程池，默认自动最多8线程
- 添加单场景、单时段精确网络缓存及稳定同分来源顺序，保持逐时物理状态约束
- 日前接口支持线程参数及原生时间预算，新增真实候选状态进度，适配方案实验进度
- 同步 Windows/Linux 构建参数、版本自检及线程池、缓存、结果一致性回归
- 配置与本机对照记录见 [原生计算线程配置](NATIVE_PARALLEL.md)

## V25.6
- 新增 `backend/device_io.py`：本地 RS485 / Modbus RTU 采集、CRC 校验、寄存器解码和连续采集线程。
- Runtime 增加轻量 `pyserial`；普通平台启动仍不加载 PyTorch，也不重新编译 C++。
- 多时间尺度页面新增 RS485 设备调试区：COM口、波特率、地址、寄存器、倍率、单次读取、连续采集。
- 新增设备模拟器，可在硬件未到货时验证 Data Hub 与日内滚动链路；模拟数据明确标记为非实测。
- 15 min 实测构造改为“同一时段最高优先级样本平均”，支持 1–10 s 原始采样；真实设备优先于模拟和在线天气。
- 环境实测风速/辐照度可在构造日内 actual series 时直接换算风电/光伏功率。

## V25.5
- 新增 Data Hub：统一管理历史训练数据、在线气象与外接设备实测，并保存 source / quality 数据血缘。
- 日前 LSTM 训练窗可选 30 / 60 / 90 / 180 d，默认最近 60 d；导入更长历史时只取所选最近窗口。
- 新增在线历史同步：以场址经纬度获取历史风速、辐照度、温度并生成风/光训练序列；没有真实负荷历史时明确标为估算。
- 新增 `/api/data/ingest` 现场设备接口和 `datahub.sqlite3`。
- 日内滚动增加在线气象与设备实测两种实时数据源，以及“执行当前 15 min / 自动 15 min”。
- C++ MPC 增加 external actual series + rolling_steps，实时调用只消费当前时刻之前可见的数据。
- 在线 15 min 气象数据明确标注为天气模型数据；在非原生高分辨率地区可能由小时数据插值，不标记为现场实测。

## V25.4
- 首页四阶段流程条重做为浅色独立流程卡，不再使用超宽胶囊式容器。
- 首页全部改用本地图片资源，移除 Unsplash 外链，降低中国网络环境下的首屏等待。
- 普通启动不再自动安装 PyTorch 或编译 C++；重型准备只在 `FIRST_SETUP.bat` 执行。
- 端口检测与浏览器就绪检测改用轻量 Python 脚本，移除普通启动路径中的 PowerShell 端口扫描。
- 后端 Python 模块统一收纳到 `backend/`，历史验证脚本与安装工具归档到 `tools/`。
- 增加 Linux x86_64 原生 C++ 引擎预编译文件及云端部署脚本。
- 保留 V25.3 的真实 NSGA-II 参数传递与放大的日前预测侧栏字号。

## V25.7 Device Center
- Added a dedicated top-level `设备数据` workspace so field sensor ingress is no longer hidden inside the rolling-forecast page.
- Added COM-port discovery, Modbus RTU connection settings, configurable function code/register/data type/scale/offset for wind and solar-radiation sensors.
- Added one-shot read, continuous acquisition, refresh, simulated injection and recent Data Hub provenance log.
