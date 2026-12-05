"""Independent nonlinear radial AC power-flow verification.

This module deliberately does not reuse the optimization network equations.
It performs a backward/forward sweep in complex arithmetic for each period and
therefore catches voltage and thermal violations hidden by lossless
LinDistFlow.
"""

from __future__ import annotations

from collections import defaultdict, deque
import math
from numbers import Real
from typing import Any

import numpy as np

try:
    from .scenario import validate_scenario
except ImportError:  # pragma: no cover - direct script execution
    from scenario import validate_scenario


class ACValidationError(ValueError):
    """Raised when an AC replay input cannot represent a finite physical state."""


def _schedule_series(
    mapping: Any,
    *,
    known_ids: set[Any],
    periods: int,
    name: str,
) -> dict[Any, list[float]]:
    if not isinstance(mapping, dict):
        raise ACValidationError(f"{name} must be an object keyed by asset or bus id")
    unknown = sorted((key for key in mapping if key not in known_ids), key=str)
    if unknown:
        raise ACValidationError(f"{name} contains unknown ids: {', '.join(map(str, unknown))}")
    clean: dict[Any, list[float]] = {}
    for key, raw_values in mapping.items():
        if not isinstance(raw_values, list) or len(raw_values) != periods:
            raise ACValidationError(f"{name}[{key}] must contain exactly {periods} values")
        values: list[float] = []
        for index, raw in enumerate(raw_values):
            if isinstance(raw, bool) or not isinstance(raw, Real):
                raise ACValidationError(f"{name}[{key}][{index}] must be a finite number")
            try:
                value = float(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ACValidationError(
                    f"{name}[{key}][{index}] must be a finite number"
                ) from exc
            if not math.isfinite(value) or value < 0.0:
                raise ACValidationError(f"{name}[{key}][{index}] must be finite and nonnegative")
            values.append(value)
        clean[key] = values
    return clean


def _population_summary(values: list[float]) -> dict[str, float | int]:
    """Return deterministic population statistics for a finite AC series."""

    count = len(values)
    if count == 0:
        return {"count": 0, "mean": 0.0, "population_std": 0.0, "min": 0.0, "max": 0.0}
    mean = math.fsum(values) / count
    variance = math.fsum((value - mean) ** 2 for value in values) / count
    return {
        "count": count,
        "mean": mean,
        "population_std": math.sqrt(max(0.0, variance)),
        "min": min(values),
        "max": max(values),
    }


def _topology(case: dict[str, Any]) -> tuple[list[int], dict[int, list[int]], dict[int, dict[str, Any]]]:
    slack = int(case["base"]["slack_bus"])
    children: dict[int, list[int]] = defaultdict(list)
    parent_branch: dict[int, dict[str, Any]] = {}
    for branch in case["branches"]:
        parent = int(branch["from_bus"])
        child = int(branch["to_bus"])
        children[parent].append(child)
        parent_branch[child] = branch
    order: list[int] = []
    queue: deque[int] = deque([slack])
    while queue:
        bus = queue.popleft()
        order.append(bus)
        queue.extend(children.get(bus, []))
    return order, children, parent_branch


def validate_ac(
    case: dict[str, Any],
    renewable_used_by_asset: dict[str, list[float]],
    electrolyzer_power_by_asset: dict[str, list[float]],
    additional_load_by_bus_kw: dict[int, list[float]] | None = None,
    *,
    tolerance: float = 1e-9,
    max_iterations: int = 200,
) -> dict[str, Any]:
    """Run an independent constant-PQ backward/forward sweep.

    Internal ``p_kw``/``q_kvar`` arrays are withdrawal-positive: loads are
    positive and renewable generation is negative.  Returned ``net_injection``
    fields use the opposite, injection-positive convention stated in the
    result metadata.  All converters are modelled at unity power factor,
    matching the MILP.
    """

    report = validate_scenario(case)
    if report["errors"]:
        first = report["errors"][0]
        raise ACValidationError(
            f"invalid scenario for AC validation at {first['path']}: {first['message']}"
        )
    if isinstance(tolerance, bool):
        raise ACValidationError("tolerance must be a positive finite number")
    try:
        tolerance = float(tolerance)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ACValidationError("tolerance must be a positive finite number") from exc
    if not math.isfinite(tolerance) or tolerance <= 0.0:
        raise ACValidationError("tolerance must be a positive finite number")
    if isinstance(max_iterations, bool) or not isinstance(max_iterations, int) or max_iterations < 1:
        raise ACValidationError("max_iterations must be a positive integer")

    periods = int(case["time"]["periods"])
    s_base_kva = float(case["base"]["s_base_mva"]) * 1000.0
    z_base_ohm = float(case["base"]["v_base_kv"]) ** 2 / float(case["base"]["s_base_mva"])
    slack = int(case["base"]["slack_bus"])
    slack_voltage = float(case["model"].get("slack_voltage_pu", 1.0))
    buses = [int(bus["id"]) for bus in case["buses"]]
    bus_data = {int(bus["id"]): bus for bus in case["buses"]}
    order, children, parent_branch = _topology(case)

    renewable_bus = {asset["id"]: int(asset["bus"]) for asset in case["renewables"]}
    electrolyzer_bus = {asset["id"]: int(asset["bus"]) for asset in case["electrolyzers"]}

    renewable_used_by_asset = _schedule_series(
        renewable_used_by_asset,
        known_ids=set(renewable_bus),
        periods=periods,
        name="renewable_used_by_asset",
    )
    electrolyzer_power_by_asset = _schedule_series(
        electrolyzer_power_by_asset,
        known_ids=set(electrolyzer_bus),
        periods=periods,
        name="electrolyzer_power_by_asset",
    )
    additional_load_by_bus_kw = _schedule_series(
        additional_load_by_bus_kw or {},
        known_ids=set(buses),
        periods=periods,
        name="additional_load_by_bus_kw",
    )

    renewable_limits = {
        asset["id"]: [float(value) for value in asset["available_kw"]]
        for asset in case["renewables"]
    }
    electrolyzer_limits = {
        asset["id"]: max(float(point["p_kw"]) for point in asset["breakpoints"])
        for asset in case["electrolyzers"]
    }
    for asset_id, values in renewable_used_by_asset.items():
        for index, value in enumerate(values):
            if value > renewable_limits[asset_id][index] + 1e-6:
                raise ACValidationError(
                    f"renewable_used_by_asset[{asset_id}][{index}] exceeds available power"
                )
    for asset_id, values in electrolyzer_power_by_asset.items():
        if any(value > electrolyzer_limits[asset_id] + 1e-6 for value in values):
            raise ACValidationError(
                f"electrolyzer_power_by_asset[{asset_id}] exceeds rated breakpoint power"
            )

    v_min_limit = float(case["model"]["validation_v_min_pu"])
    v_max_limit = float(case["model"]["validation_v_max_pu"])

    period_results: list[dict[str, Any]] = []
    voltage_by_bus = {str(bus): [] for bus in buses}
    voltage_angle_by_bus = {str(bus): [] for bus in buses}
    local_net_injection_by_bus_kw = {str(bus): [] for bus in buses}
    local_net_injection_by_bus_kvar = {str(bus): [] for bus in buses}
    net_injection_by_bus_kw = {str(bus): [] for bus in buses}
    net_injection_by_bus_kvar = {str(bus): [] for bus in buses}
    bus_state_by_bus: dict[str, list[dict[str, Any]]] = {str(bus): [] for bus in buses}
    line_loading_by_line = {str(branch["id"]): [] for branch in case["branches"]}
    current_sq_by_line = {str(branch["id"]): [] for branch in case["branches"]}
    line_state_by_line: dict[str, list[dict[str, Any]]] = {
        str(branch["id"]): [] for branch in case["branches"]
    }
    all_converged = True
    min_voltage = float("inf")
    max_voltage = 0.0
    min_non_slack_voltage = float("inf")
    max_non_slack_voltage = 0.0
    max_loading = 0.0
    max_fixed_point_residual = 0.0
    all_bus_voltages_ok = True
    all_grid_exchange_ok = True
    qualified_voltage_samples = 0
    total_voltage_samples = 0
    violations: list[dict[str, Any]] = []

    for t in range(periods):
        scale = float(case["load_multiplier"][t])
        load_kw = {bus: float(bus_data[bus]["p_load_kw"]) * scale for bus in buses}
        load_kvar = {bus: float(bus_data[bus]["q_load_kvar"]) * scale for bus in buses}
        renewable_generation_kw = {bus: 0.0 for bus in buses}
        electrolyzer_load_kw = {bus: 0.0 for bus in buses}
        additional_load_kw = {bus: 0.0 for bus in buses}
        for asset_id, values in renewable_used_by_asset.items():
            renewable_generation_kw[renewable_bus[asset_id]] += float(values[t])
        for asset_id, values in electrolyzer_power_by_asset.items():
            electrolyzer_load_kw[electrolyzer_bus[asset_id]] += float(values[t])
        for bus, values in additional_load_by_bus_kw.items():
            additional_load_kw[int(bus)] += float(values[t])

        # Positive ``p_kw``/``q_kvar`` is local withdrawal.  The richer result
        # contract below publishes the opposite (injection-positive) sign and
        # explicitly separates the external slack-grid contribution.
        p_kw = {
            bus: load_kw[bus]
            + electrolyzer_load_kw[bus]
            + additional_load_kw[bus]
            - renewable_generation_kw[bus]
            for bus in buses
        }
        q_kvar = dict(load_kvar)

        if any(
            not math.isfinite(value)
            for bus in buses
            for value in (p_kw[bus], q_kvar[bus])
        ):
            raise ACValidationError(f"period {t} produces a non-finite local power balance")

        power_pu = {
            bus: complex(p_kw[bus] / s_base_kva, q_kvar[bus] / s_base_kva)
            for bus in buses
        }
        voltage = {bus: complex(slack_voltage, 0.0) for bus in buses}
        branch_current: dict[str, complex] = {}
        converged = False
        residual = float("inf")

        for iteration in range(1, max_iterations + 1):
            subtree_current: dict[int, complex] = {}
            for bus in buses:
                if bus == slack:
                    subtree_current[bus] = 0.0 + 0.0j
                else:
                    safe_voltage = voltage[bus] if abs(voltage[bus]) > 1e-8 else 1.0 + 0.0j
                    subtree_current[bus] = np.conj(power_pu[bus] / safe_voltage)

            next_branch_current: dict[str, complex] = {}
            for bus in reversed(order[1:]):
                branch = parent_branch[bus]
                current = subtree_current[bus]
                next_branch_current[branch["id"]] = current
                subtree_current[int(branch["from_bus"])] += current

            next_voltage = {slack: complex(slack_voltage, 0.0)}
            for bus in order[1:]:
                branch = parent_branch[bus]
                parent = int(branch["from_bus"])
                impedance = complex(
                    float(branch["r_ohm"]) / z_base_ohm,
                    float(branch["x_ohm"]) / z_base_ohm,
                )
                next_voltage[bus] = next_voltage[parent] - impedance * next_branch_current[branch["id"]]

            finite_state = all(
                math.isfinite(value.real) and math.isfinite(value.imag)
                for value in (*next_voltage.values(), *next_branch_current.values())
            )
            if not finite_state:
                raise ACValidationError(
                    f"period {t} iteration {iteration} produced a non-finite AC state"
                )

            residual = max(abs(next_voltage[bus] - voltage[bus]) for bus in buses)
            if not math.isfinite(residual):
                raise ACValidationError(
                    f"period {t} iteration {iteration} produced a non-finite residual"
                )
            voltage = next_voltage
            branch_current = next_branch_current
            if residual <= tolerance:
                converged = True
                break

        all_converged = all_converged and converged
        if not converged:
            violations.append(
                {
                    "type": "CONVERGENCE",
                    "period": t,
                    "iterations": max_iterations,
                    "fixed_point_residual": float(residual),
                }
            )
        magnitudes = {bus: float(abs(voltage[bus])) for bus in buses}
        angles_deg = {bus: float(math.degrees(np.angle(voltage[bus]))) for bus in buses}
        for bus, value in magnitudes.items():
            voltage_by_bus[str(bus)].append(value)
            voltage_angle_by_bus[str(bus)].append(angles_deg[bus])
            bus_low = max(v_min_limit, float(bus_data[bus]["v_min_pu"]))
            bus_high = min(v_max_limit, float(bus_data[bus]["v_max_pu"]))
            total_voltage_samples += 1
            if bus_low - 1e-7 <= value <= bus_high + 1e-7:
                qualified_voltage_samples += 1
            else:
                all_bus_voltages_ok = False
                violations.append(
                    {
                        "type": "VOLTAGE",
                        "period": t,
                        "bus": bus,
                        "value_pu": value,
                        "limits_pu": [bus_low, bus_high],
                    }
                )
        period_min = min(magnitudes.values())
        period_max = max(magnitudes.values())
        period_min_bus = min(magnitudes, key=lambda bus: (magnitudes[bus], bus))
        period_max_bus = max(magnitudes, key=lambda bus: (magnitudes[bus], -bus))
        non_slack_magnitudes = {
            bus: value for bus, value in magnitudes.items() if bus != slack
        }
        if non_slack_magnitudes:
            period_min_non_slack_bus = min(
                non_slack_magnitudes,
                key=lambda bus: (non_slack_magnitudes[bus], bus),
            )
            period_max_non_slack_bus = max(
                non_slack_magnitudes,
                key=lambda bus: (non_slack_magnitudes[bus], -bus),
            )
            period_min_non_slack = non_slack_magnitudes[period_min_non_slack_bus]
            period_max_non_slack = non_slack_magnitudes[period_max_non_slack_bus]
            min_non_slack_voltage = min(min_non_slack_voltage, period_min_non_slack)
            max_non_slack_voltage = max(max_non_slack_voltage, period_max_non_slack)
        else:
            period_min_non_slack_bus = None
            period_max_non_slack_bus = None
            period_min_non_slack = None
            period_max_non_slack = None
        min_voltage = min(min_voltage, period_min)
        max_voltage = max(max_voltage, period_max)
        max_fixed_point_residual = max(max_fixed_point_residual, float(residual))

        line_loading: dict[str, float] = {}
        line_end_apparent_power: dict[str, dict[str, Any]] = {}
        line_states: dict[str, dict[str, Any]] = {}
        loss_kw = 0.0
        reactive_loss_kvar = 0.0
        # Include any load/generation physically located at the slack bus.
        root_power_pu = power_pu[slack]
        for branch in case["branches"]:
            branch_id = branch["id"]
            current = branch_current[branch_id]
            parent = int(branch["from_bus"])
            child = int(branch["to_bus"])
            from_power_pu = voltage[parent] * np.conj(current)
            to_power_pu = voltage[child] * np.conj(current)
            from_p_kw = float(from_power_pu.real * s_base_kva)
            from_q_kvar = float(from_power_pu.imag * s_base_kva)
            to_p_kw = float(to_power_pu.real * s_base_kva)
            to_q_kvar = float(to_power_pu.imag * s_base_kva)
            from_mva = abs(from_power_pu) * float(case["base"]["s_base_mva"])
            to_mva = abs(to_power_pu) * float(case["base"]["s_base_mva"])
            limiting_end = "from" if from_mva >= to_mva else "to"
            apparent_mva = max(from_mva, to_mva)
            rating_mva = float(branch["s_max_mva"])
            from_loading_ratio = from_mva / rating_mva
            to_loading_ratio = to_mva / rating_mva
            ratio = apparent_mva / rating_mva
            line_loading[branch_id] = float(ratio)
            line_end_apparent_power[branch_id] = {
                "from_mva": float(from_mva),
                "to_mva": float(to_mva),
                "from_p_kw": from_p_kw,
                "from_q_kvar": from_q_kvar,
                "to_p_kw": to_p_kw,
                "to_q_kvar": to_q_kvar,
                "from_loading_ratio": float(from_loading_ratio),
                "to_loading_ratio": float(to_loading_ratio),
                "limiting_end": limiting_end,
                "rating_mva": rating_mva,
            }
            line_state = {
                "line_id": str(branch_id),
                "from_bus": parent,
                "to_bus": child,
                "from_p_kw": from_p_kw,
                "from_q_kvar": from_q_kvar,
                "from_mva": float(from_mva),
                "from_loading_ratio": float(from_loading_ratio),
                "p_kw": from_p_kw,
                "q_kvar": from_q_kvar,
                "direction": (
                    "from_to"
                    if from_p_kw > 1e-9
                    else "to_from"
                    if from_p_kw < -1e-9
                    else "zero"
                ),
                "to_p_kw": to_p_kw,
                "to_q_kvar": to_q_kvar,
                "to_mva": float(to_mva),
                "to_loading_ratio": float(to_loading_ratio),
                "loading_ratio": float(ratio),
                "limiting_end": limiting_end,
                "rating_mva": rating_mva,
                "active_loss_kw": from_p_kw - to_p_kw,
                "reactive_loss_kvar": from_q_kvar - to_q_kvar,
                "within_rating": bool(ratio <= 1.0 + 1e-7),
            }
            line_states[str(branch_id)] = line_state
            line_state_by_line[str(branch_id)].append(line_state)
            line_loading_by_line[str(branch_id)].append(float(ratio))
            current_sq_by_line[str(branch_id)].append(float(abs(current) ** 2))
            max_loading = max(max_loading, float(ratio))
            r_pu = float(branch["r_ohm"]) / z_base_ohm
            x_pu = float(branch["x_ohm"]) / z_base_ohm
            branch_loss_kw = float(abs(current) ** 2 * r_pu * s_base_kva)
            branch_reactive_loss_kvar = float(abs(current) ** 2 * x_pu * s_base_kva)
            loss_kw += branch_loss_kw
            reactive_loss_kvar += branch_reactive_loss_kvar
            if parent == slack:
                root_power_pu += from_power_pu

        slack_p_kw = float(root_power_pu.real * s_base_kva)
        slack_q_kvar = float(root_power_pu.imag * s_base_kva)
        if not all(
            math.isfinite(value)
            for value in (
                slack_p_kw,
                slack_q_kvar,
                loss_kw,
                reactive_loss_kvar,
                *magnitudes.values(),
                *line_loading.values(),
            )
        ):
            raise ACValidationError(f"period {t} produced a non-finite AC validation result")

        bus_states: dict[str, dict[str, Any]] = {}
        for bus in buses:
            local_p_injection = -float(p_kw[bus])
            local_q_injection = -float(q_kvar[bus])
            grid_p_injection = slack_p_kw if bus == slack else 0.0
            grid_q_injection = slack_q_kvar if bus == slack else 0.0
            total_p_injection = local_p_injection + grid_p_injection
            total_q_injection = local_q_injection + grid_q_injection
            bus_low = max(v_min_limit, float(bus_data[bus]["v_min_pu"]))
            bus_high = min(v_max_limit, float(bus_data[bus]["v_max_pu"]))
            state = {
                "bus": bus,
                "voltage_pu": magnitudes[bus],
                "voltage_angle_deg": angles_deg[bus],
                "voltage_limits_pu": [bus_low, bus_high],
                "voltage_margin_to_limit_pu": min(
                    magnitudes[bus] - bus_low,
                    bus_high - magnitudes[bus],
                ),
                "voltage_within_limits": bus_low - 1e-7 <= magnitudes[bus] <= bus_high + 1e-7,
                "load_kw": float(load_kw[bus]),
                "load_kvar": float(load_kvar[bus]),
                "renewable_generation_kw": float(renewable_generation_kw[bus]),
                "electrolyzer_load_kw": float(electrolyzer_load_kw[bus]),
                "additional_load_kw": float(additional_load_kw[bus]),
                "local_net_injection_kw": local_p_injection,
                "local_net_injection_kvar": local_q_injection,
                "grid_injection_kw": grid_p_injection,
                "grid_injection_kvar": grid_q_injection,
                "net_injection_kw": total_p_injection,
                "net_injection_kvar": total_q_injection,
            }
            key = str(bus)
            bus_states[key] = state
            bus_state_by_bus[key].append(state)
            local_net_injection_by_bus_kw[key].append(local_p_injection)
            local_net_injection_by_bus_kvar[key].append(local_q_injection)
            net_injection_by_bus_kw[key].append(total_p_injection)
            net_injection_by_bus_kvar[key].append(total_q_injection)
        grid_ok = (
            slack_p_kw <= float(case["grid"]["import_limit_kw"]) + 1e-7
            and slack_p_kw >= -float(case["grid"]["export_limit_kw"]) - 1e-7
            and abs(slack_q_kvar) <= float(case["grid"]["reactive_limit_kvar"]) + 1e-7
        )
        all_grid_exchange_ok = all_grid_exchange_ok and grid_ok
        if not grid_ok:
            violations.append(
                {
                    "type": "GRID_EXCHANGE",
                    "period": t,
                    "p_kw": slack_p_kw,
                    "q_kvar": slack_q_kvar,
                    "import_limit_kw": float(case["grid"]["import_limit_kw"]),
                    "export_limit_kw": float(case["grid"]["export_limit_kw"]),
                    "reactive_limit_kvar": float(case["grid"]["reactive_limit_kvar"]),
                }
            )
        for branch_id, ratio in line_loading.items():
            if ratio > 1.0 + 1e-7:
                violations.append(
                    {
                        "type": "THERMAL",
                        "period": t,
                        "line": branch_id,
                        "loading_ratio": ratio,
                        **line_end_apparent_power[branch_id],
                    }
                )

        period_results.append(
            {
                "period": t,
                "converged": converged,
                "iterations": iteration,
                "fixed_point_residual": float(residual),
                "min_voltage_pu": period_min,
                "max_voltage_pu": period_max,
                "min_voltage_bus": period_min_bus,
                "max_voltage_bus": period_max_bus,
                "min_non_slack_voltage_pu": period_min_non_slack,
                "max_non_slack_voltage_pu": period_max_non_slack,
                "min_non_slack_voltage_bus": period_min_non_slack_bus,
                "max_non_slack_voltage_bus": period_max_non_slack_bus,
                "max_line_loading_ratio": max(line_loading.values(), default=0.0),
                "loss_kw": loss_kw,
                "reactive_loss_kvar": reactive_loss_kvar,
                "slack_p_kw": slack_p_kw,
                "slack_q_kvar": slack_q_kvar,
                "grid_exchange_ok": grid_ok,
                "bus_state_by_bus": bus_states,
                "line_loading_by_line_ratio": line_loading,
                "line_end_apparent_power_mva": line_end_apparent_power,
                "line_state_by_line": line_states,
            }
        )

    labels = list(case["time"].get("labels", [str(t) for t in range(periods)]))
    voltage_statistics_by_bus: dict[str, dict[str, Any]] = {}
    voltage_risks: list[dict[str, Any]] = []
    for bus in buses:
        key = str(bus)
        values = voltage_by_bus[key]
        summary = _population_summary(values)
        min_index = min(range(periods), key=lambda t: values[t])
        max_index = max(range(periods), key=lambda t: values[t])
        closest_index = min(
            range(periods),
            key=lambda t: bus_state_by_bus[key][t]["voltage_margin_to_limit_pu"],
        )
        closest_state = bus_state_by_bus[key][closest_index]
        voltage_statistics_by_bus[key] = {
            **summary,
            "min_period": min_index,
            "min_label": labels[min_index],
            "max_period": max_index,
            "max_label": labels[max_index],
            "minimum_margin_to_limit_pu": closest_state["voltage_margin_to_limit_pu"],
            "closest_limit_period": closest_index,
            "closest_limit_label": labels[closest_index],
        }
        voltage_risks.append(
            {
                "bus": bus,
                "period": closest_index,
                "label": labels[closest_index],
                "voltage_pu": closest_state["voltage_pu"],
                "voltage_limits_pu": closest_state["voltage_limits_pu"],
                "margin_to_limit_pu": closest_state["voltage_margin_to_limit_pu"],
                "within_limits": closest_state["voltage_within_limits"],
            }
        )
    voltage_risk_top5 = sorted(
        voltage_risks,
        key=lambda item: (item["margin_to_limit_pu"], item["bus"]),
    )[:5]
    for rank, item in enumerate(voltage_risk_top5, start=1):
        item["rank"] = rank

    branch_lookup = {str(branch["id"]): branch for branch in case["branches"]}
    line_loading_statistics_by_line: dict[str, dict[str, Any]] = {}
    line_risks: list[dict[str, Any]] = []
    for line, values in line_loading_by_line.items():
        summary = _population_summary(values)
        max_index = max(range(periods), key=lambda t: values[t])
        max_state = line_state_by_line[line][max_index]
        line_max_loading = float(summary["max"])
        line_loading_statistics_by_line[line] = {
            **summary,
            "load_factor_pct": (
                100.0 * float(summary["mean"]) / line_max_loading
                if line_max_loading > 0.0
                else None
            ),
            "max_period": max_index,
            "max_label": labels[max_index],
            "limiting_end_at_max": max_state["limiting_end"],
        }
        line_risks.append(
            {
                "line_id": line,
                "from_bus": int(branch_lookup[line]["from_bus"]),
                "to_bus": int(branch_lookup[line]["to_bus"]),
                "period": max_index,
                "label": labels[max_index],
                "loading_ratio": max_state["loading_ratio"],
                "limiting_end": max_state["limiting_end"],
                "limiting_mva": (
                    max_state["from_mva"]
                    if max_state["limiting_end"] == "from"
                    else max_state["to_mva"]
                ),
                "rating_mva": max_state["rating_mva"],
                "within_rating": max_state["within_rating"],
            }
        )
    line_loading_risk_top5 = sorted(
        line_risks,
        key=lambda item: (-item["loading_ratio"], item["line_id"]),
    )[:5]
    for rank, item in enumerate(line_loading_risk_top5, start=1):
        item["rank"] = rank

    voltage_ok = all_bus_voltages_ok
    thermal_ok = max_loading <= 1.0 + 1e-7
    passed = all_converged and voltage_ok and thermal_ok and all_grid_exchange_ok
    return {
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "method": "nonlinear radial backward-forward sweep (constant-PQ)",
        "tolerance": tolerance,
        "all_periods_converged": all_converged,
        "min_voltage_pu": min_voltage,
        "max_voltage_pu": max_voltage,
        "min_non_slack_voltage_pu": (
            min_non_slack_voltage if min_non_slack_voltage < float("inf") else None
        ),
        "max_non_slack_voltage_pu": (
            max_non_slack_voltage if max_non_slack_voltage > 0.0 else None
        ),
        "slack_bus": slack,
        "slack_voltage_pu": slack_voltage,
        "slack_voltage_is_fixed_reference": True,
        "max_voltage_includes_fixed_slack": True,
        "voltage_limits_pu": [v_min_limit, v_max_limit],
        "qualified_voltage_samples": qualified_voltage_samples,
        "total_voltage_samples": total_voltage_samples,
        "voltage_qualification_pct": (
            100.0 * qualified_voltage_samples / total_voltage_samples if total_voltage_samples else 100.0
        ),
        "max_line_loading_ratio": max_loading,
        "grid_exchange_ok": all_grid_exchange_ok,
        "max_fixed_point_residual": max_fixed_point_residual,
        "periods": period_results,
        "voltage_by_bus_pu": voltage_by_bus,
        "voltage_angle_by_bus_deg": voltage_angle_by_bus,
        "local_net_injection_by_bus_kw": local_net_injection_by_bus_kw,
        "local_net_injection_by_bus_kvar": local_net_injection_by_bus_kvar,
        "net_injection_by_bus_kw": net_injection_by_bus_kw,
        "net_injection_by_bus_kvar": net_injection_by_bus_kvar,
        "bus_state_by_bus": bus_state_by_bus,
        "line_loading_by_line_ratio": line_loading_by_line,
        "current_sq_by_line_pu": current_sq_by_line,
        "line_state_by_line": line_state_by_line,
        "analytics": {
            "voltage_statistics_by_bus": voltage_statistics_by_bus,
            "line_loading_statistics_by_line": line_loading_statistics_by_line,
            "voltage_risk_top5": voltage_risk_top5,
            "line_loading_risk_top5": line_loading_risk_top5,
        },
        "sign_convention": {
            "bus_net_injection": (
                "positive injects into the feeder; slack includes external grid injection; "
                "local_net_injection excludes the external grid"
            ),
            "line_power": (
                "from/to P and Q use the branch from_bus-to_bus current orientation; "
                "from minus to equals branch loss"
            ),
        },
        "violations": violations,
    }
