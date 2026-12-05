"""Validate native per-asset replay traces without inventing device allocations."""
from __future__ import annotations

import math
from typing import Any


def intraday_failure_message(result: dict[str, Any]) -> str:
    """Translate a scientific infeasibility diagnostic, not a transport failure."""
    status = str(result.get("status") or "UNKNOWN")
    stage = "已确认日前计划" if status == "INFEASIBLE_DAY_AHEAD_SCHEDULE" else "日内实际执行"
    details = result.get("replay_constraints")
    details = details if isinstance(details, dict) else {}
    if details.get("candidate_not_executed") is True:
        stage = "日内候选校验"
    if details.get("constraint") == "electrolyzer_minimum_stable_power":
        return f"{stage}中设备 {details.get('device', '未提供')} 在 {details.get('label', '当前时段')} 的功率为 {_diagnostic_quantity(details.get('power_kw'))} kW，低于开机最小稳定功率 {_diagnostic_quantity(details.get('minimum_stable_power_kw'))} kW（停机功率为 0）；本次滚动已中止，请重新优化日前计划。"
    if details.get("constraint") == "electrolyzer_transition":
        return f"{stage}中设备 {details.get('device', '未提供')} 在 {details.get('label', '当前时段')} 从 {_diagnostic_quantity(details.get('previous_power_kw'))} 调至 {_diagnostic_quantity(details.get('power_kw'))} kW，违反配置的爬坡或最小开停、启停限值；本次滚动已中止，请重新优化日前计划。"
    if details.get("constraint") == "joint_interval_feasibility":
        return f"{stage}在 {details.get('label', '当前时段')} 未找到同时满足设备 储氢及实际网络边界的可执行指令 候选未执行 本次滚动已停止"
    if details.get("constraint") == "linear_network":
        if "actual_load_distribution_undefined" in (details.get("violations") or []):
            return f"{stage}在 {details.get('label', '当前时段')} 的实际总负荷为 {_diagnostic_quantity(details.get('actual_load_kw'))} kW，但当前拓扑的基础节点负荷全为 0，无法按现有负荷比例模型分配；本次滚动已中止，请配置节点负荷后重新计算。"
        names = {"grid_import_limit": "购电上限", "grid_export_limit": "外送上限",
                 "voltage_lower_limit": "节点电压下限", "voltage_upper_limit": "节点电压上限",
                 "line_loading_limit": "线路负载上限"}
        violations = details.get("violations")
        limits = "、".join(names.get(str(item), "网络配置限值") for item in violations) if isinstance(violations, list) else "网络配置限值"
        evidence = []
        if "voltage_lower_limit" in (violations or []):
            evidence.append(f"最低节点电压 {_diagnostic_quantity(details.get('minimum_voltage_pu'))} p.u.，下限 {_diagnostic_quantity(details.get('planning_v_min_pu'))} p.u.")
        if "voltage_upper_limit" in (violations or []):
            evidence.append(f"最高节点电压 {_diagnostic_quantity(details.get('maximum_voltage_pu'))} p.u.，上限 {_diagnostic_quantity(details.get('planning_v_max_pu'))} p.u.")
        if "line_loading_limit" in (violations or []):
            evidence.append(f"最大线路负载比 {_diagnostic_quantity(details.get('maximum_line_loading_ratio'))}，上限 1")
        evidence.append(f"净购电 {_diagnostic_quantity(details.get('grid_net_kw'))} kW，允许范围 [-{_diagnostic_quantity(details.get('grid_export_limit_kw'))}, {_diagnostic_quantity(details.get('grid_import_limit_kw'))}] kW")
        return f"{stage}在 {details.get('label', '当前时段')} 违反{limits or '网络配置限值'}（线性网络模型复核，非独立 AC 认证）；{'；'.join(evidence)}。本次滚动已中止，请检查实际输入与调节裕量后重新优化。"
    inventory = details.get("inventory_kg")
    if isinstance(inventory, (int, float)) and not isinstance(inventory, bool) and math.isfinite(inventory):
        period = details.get("first_invalid_period")
        label = str(details.get("label") or (f"第 {period + 1} 个时段" if isinstance(period, int) else "当前时段"))
        lower, upper = details.get("storage_min_kg"), details.get("storage_max_kg")
        return f"{stage}在 {label} 的储氢库存为 {inventory:.6g} kg，超出允许范围 [{_diagnostic_quantity(lower)}, {_diagnostic_quantity(upper)}] kg（已计入库存损失）；本次滚动已中止，请检查库存与调节边界后重新优化。"
    terminal = details.get("terminal_inventory_kg")
    if isinstance(terminal, (int, float)) and not isinstance(terminal, bool) and math.isfinite(terminal):
        return f"{stage}的期末储氢量为 {terminal:.6g} kg，低于要求 {_diagnostic_quantity(details.get('storage_terminal_min_kg'))} kg；本次滚动已中止，请重新优化日前计划。"
    return f"{stage}未通过可行性复核（{status}），本次滚动已中止；请检查日前计划和当前设备、库存约束。"


def _diagnostic_quantity(value: Any) -> str:
    return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else "未提供"


def validate_multiscale_actuator_trace(result: dict[str, Any], scenario: dict[str, Any]) -> None:
    labels = result.get("labels")
    schedules = result.get("schedules")
    if not isinstance(labels, list) or not labels or not isinstance(schedules, dict):
        raise ValueError("multiscale result is missing its execution time grid")
    traces = schedules.get("intraday_electrolyzer_power_kw")
    if not isinstance(traces, dict):
        raise ValueError("native engine does not expose per-asset intraday states; rebuild the native engine, then rerun intraday rolling")
    assets = {str(asset["id"]): asset for asset in scenario.get("electrolyzers") or []}
    if set(traces) != set(assets):
        raise ValueError("intraday actuator ids do not match the scenario snapshot")
    totals = {"ALK": [0.0] * len(labels), "PEM": [0.0] * len(labels)}
    step = 0.25
    source_step = float(scenario.get("time", {}).get("step_hours", 1.0))
    for asset_id, asset in assets.items():
        values = traces[asset_id]
        if not isinstance(values, list) or len(values) != len(labels):
            raise ValueError(f"intraday actuator trace has wrong length for {asset_id}")
        maximum = max(float(point["p_kw"]) for point in asset["breakpoints"])
        minimum = min(float(point["p_kw"]) for point in asset["breakpoints"])
        kind = "PEM" if str(asset.get("kind")).upper() == "PEM" else "ALK"
        previous = float(asset.get("initial_power_kw", 0.0))
        initial_on = bool(asset.get("initial_on", previous > 1e-9))
        age = max(1, math.ceil(float(asset.get("initial_state_duration_periods", 1)) * source_step / step))
        age = age if initial_on else -age
        min_up = max(1, math.ceil(float(asset.get("min_up_periods", 1)) * source_step / step))
        min_down = max(1, math.ceil(float(asset.get("min_down_periods", 1)) * source_step / step))
        for index, value in enumerate(values):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"intraday actuator trace is not finite for {asset_id}[{index}]")
            if not 0.0 <= value <= maximum + 1e-6:
                raise ValueError(f"intraday actuator power exceeds its device bounds for {asset_id}[{index}]")
            if 1e-9 < value < minimum - 1e-6:
                raise ValueError(f"intraday actuator power is below its stable minimum for {asset_id}[{index}]")
            was_on, now_on = previous > 1e-9, value > 1e-9
            if was_on and now_on:
                if value - previous > float(asset["ramp_up_kw_per_h"]) * step + 1e-6 or previous - value > float(asset["ramp_down_kw_per_h"]) * step + 1e-6:
                    raise ValueError(f"intraday actuator transition exceeds inherited ramp limits for {asset_id}[{index}]: {previous} -> {value} kW")
            elif not was_on and now_on:
                if -age < min_down or value > float(asset["startup_ramp_limit_kw"]) + 1e-6:
                    raise ValueError(f"intraday actuator startup violates inherited commitment for {asset_id}[{index}]")
            elif was_on and not now_on:
                if age < min_up or previous > float(asset["shutdown_ramp_limit_kw"]) + 1e-6:
                    raise ValueError(f"intraday actuator shutdown violates inherited commitment for {asset_id}[{index}]")
            age = (age + 1 if was_on else 1) if now_on else (age - 1 if not was_on else -1)
            previous = float(value)
            totals[kind][index] += value
    for kind, expected in totals.items():
        aggregate = schedules.get(f"intraday_{kind.lower()}_kw")
        if not isinstance(aggregate, list) or len(aggregate) != len(labels):
            raise ValueError(f"intraday {kind} aggregate has wrong length")
        for index, value in enumerate(aggregate):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value - expected[index]) > 1e-5:
                raise ValueError(f"intraday {kind} aggregate disagrees with device execution at {index}")
