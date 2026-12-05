# V25.6 数据闭环说明

## 1. 总体逻辑

平台将数据链路明确分成三个时间尺度：

1. **日前预测（1 h）**：默认取最近 60 个完整历史日作为滑动训练窗；可选 30 / 60 / 90 / 180 d。PyTorch LSTM 以 48 h 回看窗口训练并输出目标日 24 h 风电、光伏、负荷预测。
2. **日内滚动（15 min）**：每个 15 min 周期接收在线气象或外接设备数据，用最近已观测偏差修正未来 2 h（默认 8 个 15 min 时段）预测，再调用 C++ NSGA-II MPC。控制器只执行当前时段的控制量。
3. **实时修正（秒～分钟）**：在当前日内执行点上进行 PEM 优先的快速功率偏差分配，ALK 保留爬坡约束。

## 2. 数据来源与可信度

平台不把不同来源混为“实测”。每个数据点都保存 `source` 与 `quality`：

- `field_device` / `device_*`：外接设备或网关上报，`quality=measured` 时可视为现场实测。
- `open_meteo_live_15min`：在线数值天气数据。风速、辐照度属于天气模型数据；由此换算的风电/光伏功率属于估计值。
- `open_meteo_archive`：用于回填历史天气。风电/光伏由天气变量换算；负荷若没有用户历史/设备数据，只能使用场景负荷曲线估算，并明确标为 `estimated_not_measured`。
- `simulation_sample_not_measured`：内置仿真样例，仅用于演示和功能验证。

Open-Meteo 的 15 min 数据在部分高分辨率模型覆盖区是原生时间分辨率，其他区域可能由小时数据插值得到。因此平台界面和数据库均不将其标记为“现场实测”。

## 3. 外接设备接口

设备/网关向平台发送：

`POST /api/data/ingest`

请求示例：

```json
{
  "timestamp": "2026-08-20T15:30:00+08:00",
  "wind_speed_ms": 5.8,
  "irradiance_wm2": 618,
  "wind_kw": 1320,
  "pv_kw": 1065,
  "load_kw": 2470,
  "battery_soc": 0.62,
  "electrolyzer_power_kw": 840,
  "hydrogen_storage_kg": 418,
  "source": "field_device",
  "quality": "measured"
}
```

并非所有字段都必须同时存在。推荐至少上报：

- `load_kw`
- `wind_kw` / `pv_kw`，或 `wind_speed_ms` / `irradiance_wm2`
- 若接入储能与制氢设备，再增加 `battery_soc`、`electrolyzer_power_kw`、`hydrogen_storage_kg`

若设备只上报风速和辐照度，平台会依据当前场景中风机/光伏额定容量换算可用功率，并将该功率标为“由实测环境量推算”，而非直接电功率实测。

## 4. 日前 60 d 滑动训练窗

默认：

- 历史窗：60 d
- 时间分辨率：1 h
- 样本点：60 × 24 = 1440
- LSTM 回看：48 h
- 预测范围：未来 24 h

若导入 180 d 数据但选择 60 d，LSTM 只使用最近 60 d。训练窗不是写死的固定日期，而是随目标日向前滚动。

## 5. 在线历史同步

在“预测与滚动调度 → 数据闭环”中填写纬度、经度，选择 30 / 60 / 90 / 180 d 后点击“同步最近历史”。

历史天气变量：

- 10/100 m 风速
- GHI 短波辐照度
- 2 m 温度

风电采用简化分段功率曲线：切入风速以下为 0，切入至额定风速区间按立方关系变化，额定至切出区间取额定功率。

光伏采用辐照度比例并考虑温度降额。该模型用于数据工程和平台演示，不代替风机厂商功率曲线或光伏组件/逆变器详细模型。

## 6. 15 min 在线滚动

“执行当前 15 min”流程：

1. 获取当前在线 15 min 气象点，或读取 30 min 内最新设备数据；
2. 写入 `var/datahub.sqlite3`；
3. 以日前 24 h 预测扩展为 96 个 15 min 基线；
4. 用当天已经到达的实测/在线数据覆盖相应时段；缺失时段保持日前预测基线；
5. C++ 控制器从当天起点重放到当前时段，并通过 `rolling_steps` 截止，未来测量数据不会进入当前求解；
6. 最近观测残差用于修正未来 MPC 预测域；
7. C++ NSGA-II MPC 计算当前控制量；
8. 当前测量到达后再进行快速局部功率平衡修正。

“自动 15 min”在浏览器页面保持打开时，按下一个 15 min 边界自动执行。正式服务器部署后如需后台无人值守，建议把采集触发迁移到系统定时服务/消息队列，而不是依赖浏览器定时器。

## 7. 数据库

`var/datahub.sqlite3` 中 `measurements` 表保存：

- timestamp
- wind_speed_ms
- irradiance_wm2
- temperature_c
- wind_kw
- pv_kw
- load_kw
- battery_soc
- electrolyzer_power_kw
- hydrogen_storage_kg
- source
- quality
- meta_json

`runs.sqlite3` 继续保存优化运行归档；两者职责分离。

## 8. 下一步接真实硬件

当前 HTTP JSON 接口已能直接由工业网关调用。若后续现场使用 Modbus TCP/RTU 或 MQTT，建议增加独立网关进程：

`PLC / 电表 / BMS / 传感器 → Modbus/MQTT 网关 → POST /api/data/ingest → datahub.sqlite3 → MPC`

这样主调度平台不需要直接绑定某一种现场协议，便于比赛演示和后续工程化迁移。


## RS485 现场采集

V25.6 已内置本地 RS485 / Modbus RTU 采集和硬件前置模拟器，具体配置、接线后的调试顺序见 `HARDWARE_TESTING.md`。
