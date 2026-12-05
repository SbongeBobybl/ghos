"""Auditable day-ahead MILP solved by Pyomo + HiGHS."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import time
from collections import defaultdict
from decimal import Decimal
from typing import Any

import highspy
import pyomo.environ as pyo
from pyomo.opt import TerminationCondition

try:  # Support both ``py -m platform`` and direct imports in tests.
    from .ac_validation import validate_ac
    from .scenario import validate_scenario
except ImportError:  # pragma: no cover - direct script compatibility
    from ac_validation import validate_ac
    from scenario import validate_scenario


from .science_contract import (
    MODEL_VERSION,
    MULTIOBJECTIVE_VERSION,
    CASE_HASH_ALGORITHM,
    RESULT_DATA_CONTRACT_VERSION,
    canonical_sha256,
)


class OptimizationError(RuntimeError):
    """Raised for controlled model/solver failures."""


def _value(value: Any) -> float:
    return float(pyo.value(value))


def _case_hash(case: dict[str, Any]) -> str:
    return canonical_sha256(case)


def build_model(
    case: dict[str, Any],
    fixed_current_sq_pu: dict[str, list[float]] | None = None,
    objective_config: dict[str, Any] | None = None,
    fixed_electrolyzer_power_kw: dict[str, list[float]] | None = None,
) -> tuple[pyo.ConcreteModel, dict[str, Any]]:
    """Build the complete 24-hour MILP without solving it."""

    validation = validate_scenario(case)
    if validation["errors"]:
        raise OptimizationError(json.dumps(validation["errors"], ensure_ascii=False))

    periods = int(case["time"]["periods"])
    dt = float(case["time"]["step_hours"])
    s_base_kva = float(case["base"]["s_base_mva"]) * 1000.0
    z_base_ohm = float(case["base"]["v_base_kv"]) ** 2 / float(case["base"]["s_base_mva"])
    slack = int(case["base"]["slack_bus"])

    buses = [int(bus["id"]) for bus in case["buses"]]
    bus_data = {int(bus["id"]): bus for bus in case["buses"]}
    lines = [str(branch["id"]) for branch in case["branches"]]
    line_data = {str(branch["id"]): branch for branch in case["branches"]}
    if fixed_current_sq_pu is not None:
        if not isinstance(fixed_current_sq_pu, dict):
            raise OptimizationError("fixed_current_sq_pu must be a line-indexed mapping")
        for line in lines:
            values = fixed_current_sq_pu.get(line)
            if not isinstance(values, list) or len(values) != periods:
                raise OptimizationError(f"fixed current series for {line} must have {periods} values")
            if any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) < 0
                for value in values
            ):
                raise OptimizationError(f"fixed current series for {line} must be finite and nonnegative")
    renewables = [str(asset["id"]) for asset in case["renewables"]]
    renewable_data = {str(asset["id"]): asset for asset in case["renewables"]}
    electrolyzers = [str(asset["id"]) for asset in case["electrolyzers"]]
    electrolyzer_data = {str(asset["id"]): asset for asset in case["electrolyzers"]}

    incoming: dict[int, list[str]] = defaultdict(list)
    outgoing: dict[int, list[str]] = defaultdict(list)
    for line_id, branch in line_data.items():
        outgoing[int(branch["from_bus"])].append(line_id)
        incoming[int(branch["to_bus"])].append(line_id)
    renewables_at: dict[int, list[str]] = defaultdict(list)
    for asset_id, asset in renewable_data.items():
        renewables_at[int(asset["bus"])].append(asset_id)
    electrolyzers_at: dict[int, list[str]] = defaultdict(list)
    for asset_id, asset in electrolyzer_data.items():
        electrolyzers_at[int(asset["bus"])].append(asset_id)

    pwl_points = {
        asset_id: [(float(point["p_kw"]), float(point["h2_kgph"])) for point in asset["breakpoints"]]
        for asset_id, asset in electrolyzer_data.items()
    }
    if fixed_electrolyzer_power_kw is not None:
        if not isinstance(fixed_electrolyzer_power_kw, dict):
            raise OptimizationError("fixed_electrolyzer_power_kw must be an electrolyzer-indexed mapping")
        unknown_assets = sorted(set(fixed_electrolyzer_power_kw) - set(electrolyzers))
        if unknown_assets:
            raise OptimizationError(f"unknown electrolyzers in fixed schedule: {unknown_assets}")
        for asset_id, values in fixed_electrolyzer_power_kw.items():
            if not isinstance(values, list) or len(values) != periods:
                raise OptimizationError(f"fixed electrolyzer schedule for {asset_id} must have {periods} values")
            p_min = pwl_points[asset_id][0][0]
            p_max = pwl_points[asset_id][-1][0]
            for value in values:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    raise OptimizationError(f"fixed electrolyzer schedule for {asset_id} must contain finite numbers")
                numeric = float(value)
                if numeric < -1e-9 or numeric > p_max + 1e-7 or (numeric > 1e-7 and numeric < p_min - 1e-7):
                    raise OptimizationError(f"fixed electrolyzer power for {asset_id} must be zero or within [{p_min}, {p_max}] kW")
    ek = [(asset_id, k) for asset_id in electrolyzers for k in range(len(pwl_points[asset_id]))]
    es = [(asset_id, segment) for asset_id in electrolyzers for segment in range(len(pwl_points[asset_id]) - 1)]

    model = pyo.ConcreteModel(name=MODEL_VERSION)
    model.T = pyo.RangeSet(0, periods - 1)
    model.B = pyo.Set(initialize=buses, ordered=True)
    model.L = pyo.Set(initialize=lines, ordered=True)
    model.R = pyo.Set(initialize=renewables, ordered=True)
    model.E = pyo.Set(initialize=electrolyzers, ordered=True)
    model.EK = pyo.Set(dimen=2, initialize=ek, ordered=True)
    model.ES = pyo.Set(dimen=2, initialize=es, ordered=True)

    model.p_renewable_kw = pyo.Var(model.R, model.T, domain=pyo.NonNegativeReals)
    model.p_curtail_kw = pyo.Var(model.R, model.T, domain=pyo.NonNegativeReals)
    model.grid_buy_kw = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.grid_sell_kw = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.grid_importing = pyo.Var(model.T, domain=pyo.Binary)
    q_limit = float(case["grid"]["reactive_limit_kvar"])
    model.grid_q_kvar = pyo.Var(model.T, bounds=(-q_limit, q_limit))

    model.ely_on = pyo.Var(model.E, model.T, domain=pyo.Binary)
    model.ely_start = pyo.Var(model.E, model.T, domain=pyo.Binary)
    model.ely_stop = pyo.Var(model.E, model.T, domain=pyo.Binary)
    model.p_ely_kw = pyo.Var(model.E, model.T, domain=pyo.NonNegativeReals)
    model.h2_production_kgph = pyo.Var(model.E, model.T, domain=pyo.NonNegativeReals)
    model.ramp_abs_kw = pyo.Var(model.E, model.T, domain=pyo.NonNegativeReals)
    model.pwl_lambda = pyo.Var(model.EK, model.T, domain=pyo.NonNegativeReals)
    model.pwl_segment = pyo.Var(model.ES, model.T, domain=pyo.Binary)

    h2 = case["hydrogen"]
    model.h2_inventory_kg = pyo.Var(
        model.T,
        bounds=(float(h2["storage_min_kg"]), float(h2["storage_max_kg"])),
    )
    model.h2_direct_kgph = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.h2_charge_kgph = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.h2_discharge_kgph = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.h2_served_kgph = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.h2_shortage_kgph = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.h2_vent_kgph = pyo.Var(model.T, domain=pyo.NonNegativeReals)
    model.tank_charging = pyo.Var(model.T, domain=pyo.Binary)

    model.p_compressor_kw = pyo.Expression(
        model.T,
        rule=lambda m, t: (
            float(h2["compressor_charge_kwh_per_kg"]) * m.h2_charge_kgph[t]
            + float(h2["compressor_discharge_kwh_per_kg"]) * m.h2_discharge_kgph[t]
        ),
    )

    model.p_flow_pu = pyo.Var(model.L, model.T, domain=pyo.Reals)
    model.q_flow_pu = pyo.Var(model.L, model.T, domain=pyo.Reals)
    planning_v_min = float(case["model"]["planning_v_min_pu"])
    planning_v_max = float(case["model"]["planning_v_max_pu"])
    def voltage_bounds(_m: pyo.ConcreteModel, bus: int, _t: int) -> tuple[float, float]:
        lower = max(planning_v_min, float(bus_data[bus]["v_min_pu"]))
        upper = min(planning_v_max, float(bus_data[bus]["v_max_pu"]))
        return lower**2, upper**2

    model.v_sq_pu = pyo.Var(model.B, model.T, bounds=voltage_bounds)
    model.v_deviation_pu2 = pyo.Var(model.B, model.T, domain=pyo.NonNegativeReals)

    # Renewable availability is an equality, so every available kWh is either
    # used or explicitly counted as curtailed.
    model.renewable_balance = pyo.Constraint(
        model.R,
        model.T,
        rule=lambda m, r, t: m.p_renewable_kw[r, t] + m.p_curtail_kw[r, t]
        == float(renewable_data[r]["available_kw"][t]),
    )

    import_limit = float(case["grid"]["import_limit_kw"])
    export_limit = float(case["grid"]["export_limit_kw"])
    model.grid_buy_limit = pyo.Constraint(
        model.T, rule=lambda m, t: m.grid_buy_kw[t] <= import_limit * m.grid_importing[t]
    )
    model.grid_sell_limit = pyo.Constraint(
        model.T, rule=lambda m, t: m.grid_sell_kw[t] <= export_limit * (1 - m.grid_importing[t])
    )

    def lambda_sum_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        return sum(m.pwl_lambda[e, k, t] for k in range(len(pwl_points[e]))) == m.ely_on[e, t]

    def segment_sum_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        return sum(m.pwl_segment[e, s, t] for s in range(len(pwl_points[e]) - 1)) == m.ely_on[e, t]

    model.pwl_lambda_sum = pyo.Constraint(model.E, model.T, rule=lambda_sum_rule)
    model.pwl_segment_sum = pyo.Constraint(model.E, model.T, rule=segment_sum_rule)

    def adjacency_rule(m: pyo.ConcreteModel, e: str, k: int, t: int) -> pyo.Constraint:
        last = len(pwl_points[e]) - 1
        if k == 0:
            return m.pwl_lambda[e, k, t] <= m.pwl_segment[e, 0, t]
        if k == last:
            return m.pwl_lambda[e, k, t] <= m.pwl_segment[e, last - 1, t]
        return m.pwl_lambda[e, k, t] <= m.pwl_segment[e, k - 1, t] + m.pwl_segment[e, k, t]

    model.pwl_adjacency = pyo.Constraint(model.EK, model.T, rule=adjacency_rule)
    model.ely_power_curve = pyo.Constraint(
        model.E,
        model.T,
        rule=lambda m, e, t: m.p_ely_kw[e, t]
        == sum(pwl_points[e][k][0] * m.pwl_lambda[e, k, t] for k in range(len(pwl_points[e]))),
    )
    model.ely_hydrogen_curve = pyo.Constraint(
        model.E,
        model.T,
        rule=lambda m, e, t: m.h2_production_kgph[e, t]
        == sum(pwl_points[e][k][1] * m.pwl_lambda[e, k, t] for k in range(len(pwl_points[e]))),
    )
    model.fixed_electrolyzer_schedule = pyo.ConstraintList()
    if fixed_electrolyzer_power_kw is not None:
        for asset_id, values in fixed_electrolyzer_power_kw.items():
            for t, value in enumerate(values):
                model.fixed_electrolyzer_schedule.add(model.p_ely_kw[asset_id, t] == float(value))

    def state_transition_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        previous = int(electrolyzer_data[e]["initial_on"]) if t == 0 else m.ely_on[e, t - 1]
        return m.ely_on[e, t] - previous == m.ely_start[e, t] - m.ely_stop[e, t]

    model.ely_state_transition = pyo.Constraint(model.E, model.T, rule=state_transition_rule)
    model.ely_event_mutex = pyo.Constraint(
        model.E, model.T, rule=lambda m, e, t: m.ely_start[e, t] + m.ely_stop[e, t] <= 1
    )

    # Carry any unfinished minimum-up/down obligation from before the horizon.
    # ``initial_state_duration_periods`` is the number of consecutive periods
    # already spent in the declared initial state.
    model.ely_initial_obligation = pyo.ConstraintList()
    for asset_id in electrolyzers:
        asset = electrolyzer_data[asset_id]
        initial_on = int(asset["initial_on"])
        elapsed = int(asset["initial_state_duration_periods"])
        minimum = int(asset["min_up_periods"] if initial_on else asset["min_down_periods"])
        remaining = max(0, minimum - elapsed)
        for t in range(min(periods, remaining)):
            model.ely_initial_obligation.add(model.ely_on[asset_id, t] == initial_on)

    def min_up_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        minimum = int(electrolyzer_data[e]["min_up_periods"])
        return sum(m.ely_start[e, tau] for tau in range(max(0, t - minimum + 1), t + 1)) <= m.ely_on[e, t]

    def min_down_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        minimum = int(electrolyzer_data[e]["min_down_periods"])
        return sum(m.ely_stop[e, tau] for tau in range(max(0, t - minimum + 1), t + 1)) <= 1 - m.ely_on[e, t]

    model.ely_min_up = pyo.Constraint(model.E, model.T, rule=min_up_rule)
    model.ely_min_down = pyo.Constraint(model.E, model.T, rule=min_down_rule)

    def ramp_up_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        previous = float(electrolyzer_data[e]["initial_power_kw"]) if t == 0 else m.p_ely_kw[e, t - 1]
        previous_on = int(electrolyzer_data[e]["initial_on"]) if t == 0 else m.ely_on[e, t - 1]
        ramp = float(electrolyzer_data[e]["ramp_up_kw_per_h"]) * dt
        startup_limit = float(electrolyzer_data[e]["startup_ramp_limit_kw"])
        return m.p_ely_kw[e, t] - previous <= ramp * previous_on + startup_limit * m.ely_start[e, t]

    def ramp_down_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        previous = float(electrolyzer_data[e]["initial_power_kw"]) if t == 0 else m.p_ely_kw[e, t - 1]
        ramp = float(electrolyzer_data[e]["ramp_down_kw_per_h"]) * dt
        shutdown_limit = float(electrolyzer_data[e]["shutdown_ramp_limit_kw"])
        return previous - m.p_ely_kw[e, t] <= ramp * m.ely_on[e, t] + shutdown_limit * m.ely_stop[e, t]

    def ramp_abs_positive_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        previous = float(electrolyzer_data[e]["initial_power_kw"]) if t == 0 else m.p_ely_kw[e, t - 1]
        return m.ramp_abs_kw[e, t] >= m.p_ely_kw[e, t] - previous

    def ramp_abs_negative_rule(m: pyo.ConcreteModel, e: str, t: int) -> pyo.Constraint:
        previous = float(electrolyzer_data[e]["initial_power_kw"]) if t == 0 else m.p_ely_kw[e, t - 1]
        return m.ramp_abs_kw[e, t] >= previous - m.p_ely_kw[e, t]

    model.ely_ramp_up = pyo.Constraint(model.E, model.T, rule=ramp_up_rule)
    model.ely_ramp_down = pyo.Constraint(model.E, model.T, rule=ramp_down_rule)
    model.ely_ramp_abs_positive = pyo.Constraint(model.E, model.T, rule=ramp_abs_positive_rule)
    model.ely_ramp_abs_negative = pyo.Constraint(model.E, model.T, rule=ramp_abs_negative_rule)

    model.h2_production_split = pyo.Constraint(
        model.T,
        rule=lambda m, t: sum(m.h2_production_kgph[e, t] for e in m.E)
        == m.h2_direct_kgph[t] + m.h2_charge_kgph[t] + m.h2_vent_kgph[t],
    )
    model.h2_demand_supply = pyo.Constraint(
        model.T,
        rule=lambda m, t: m.h2_served_kgph[t] == m.h2_direct_kgph[t] + m.h2_discharge_kgph[t],
    )
    model.h2_demand_balance = pyo.Constraint(
        model.T,
        rule=lambda m, t: m.h2_served_kgph[t] + m.h2_shortage_kgph[t]
        == float(h2["demand_kgph"][t]),
    )
    charge_max = float(h2["charge_max_kgph"])
    discharge_max = float(h2["discharge_max_kgph"])
    model.h2_charge_limit = pyo.Constraint(
        model.T, rule=lambda m, t: m.h2_charge_kgph[t] <= charge_max * m.tank_charging[t]
    )
    model.h2_discharge_limit = pyo.Constraint(
        model.T, rule=lambda m, t: m.h2_discharge_kgph[t] <= discharge_max * (1 - m.tank_charging[t])
    )

    def inventory_rule(m: pyo.ConcreteModel, t: int) -> pyo.Constraint:
        previous = float(h2["storage_initial_kg"]) if t == 0 else m.h2_inventory_kg[t - 1]
        retained = (1.0 - float(h2["hourly_loss_fraction"])) ** dt
        return m.h2_inventory_kg[t] == (
            retained * previous
            + float(h2["charge_efficiency"]) * m.h2_charge_kgph[t] * dt
            - m.h2_discharge_kgph[t] * dt / float(h2["discharge_efficiency"])
        )

    model.h2_inventory_balance = pyo.Constraint(model.T, rule=inventory_rule)
    model.h2_terminal = pyo.Constraint(
        expr=model.h2_inventory_kg[periods - 1] >= float(h2["storage_terminal_min_kg"])
    )

    def fixed_l(line: str, t: int) -> float:
        if fixed_current_sq_pu is None:
            return 0.0
        return float(fixed_current_sq_pu[line][t])

    def p_balance_rule(m: pyo.ConcreteModel, bus: int, t: int) -> pyo.Constraint:
        incoming_power = sum(m.p_flow_pu[line, t] for line in incoming.get(bus, []))
        outgoing_power = sum(m.p_flow_pu[line, t] for line in outgoing.get(bus, []))
        grid_power = (m.grid_buy_kw[t] - m.grid_sell_kw[t]) / s_base_kva if bus == slack else 0.0
        renewable_power = sum(m.p_renewable_kw[r, t] / s_base_kva for r in renewables_at.get(bus, []))
        electrolyzer_power = sum(m.p_ely_kw[e, t] / s_base_kva for e in electrolyzers_at.get(bus, []))
        compressor_power = m.p_compressor_kw[t] / s_base_kva if bus == int(h2["storage_bus"]) else 0.0
        load_power = float(bus_data[bus]["p_load_kw"]) * float(case["load_multiplier"][t]) / s_base_kva
        incoming_loss = sum(
            (float(line_data[line]["r_ohm"]) / z_base_ohm) * fixed_l(line, t)
            for line in incoming.get(bus, [])
        )
        return (
            incoming_power - outgoing_power + grid_power + renewable_power
            - electrolyzer_power - compressor_power - load_power - incoming_loss == 0
        )

    def q_balance_rule(m: pyo.ConcreteModel, bus: int, t: int) -> pyo.Constraint:
        incoming_power = sum(m.q_flow_pu[line, t] for line in incoming.get(bus, []))
        outgoing_power = sum(m.q_flow_pu[line, t] for line in outgoing.get(bus, []))
        grid_power = m.grid_q_kvar[t] / s_base_kva if bus == slack else 0.0
        load_power = float(bus_data[bus]["q_load_kvar"]) * float(case["load_multiplier"][t]) / s_base_kva
        incoming_loss = sum(
            (float(line_data[line]["x_ohm"]) / z_base_ohm) * fixed_l(line, t)
            for line in incoming.get(bus, [])
        )
        return incoming_power - outgoing_power + grid_power - load_power - incoming_loss == 0

    model.active_power_balance = pyo.Constraint(model.B, model.T, rule=p_balance_rule)
    model.reactive_power_balance = pyo.Constraint(model.B, model.T, rule=q_balance_rule)

    slack_voltage = float(case["model"].get("slack_voltage_pu", 1.0))
    model.slack_voltage = pyo.Constraint(
        model.T, rule=lambda m, t: m.v_sq_pu[slack, t] == slack_voltage**2
    )

    def voltage_drop_rule(m: pyo.ConcreteModel, line: str, t: int) -> pyo.Constraint:
        branch = line_data[line]
        r_pu = float(branch["r_ohm"]) / z_base_ohm
        x_pu = float(branch["x_ohm"]) / z_base_ohm
        return m.v_sq_pu[int(branch["to_bus"]), t] == (
            m.v_sq_pu[int(branch["from_bus"]), t]
            - 2.0 * (r_pu * m.p_flow_pu[line, t] + x_pu * m.q_flow_pu[line, t])
            + (r_pu**2 + x_pu**2) * fixed_l(line, t)
        )

    model.voltage_drop = pyo.Constraint(model.L, model.T, rule=voltage_drop_rule)
    model.voltage_deviation_positive = pyo.Constraint(
        model.B, model.T, rule=lambda m, b, t: m.v_deviation_pu2[b, t] >= m.v_sq_pu[b, t] - 1.0
    )
    model.voltage_deviation_negative = pyo.Constraint(
        model.B, model.T, rule=lambda m, b, t: m.v_deviation_pu2[b, t] >= 1.0 - m.v_sq_pu[b, t]
    )

    polygon_sides = int(case["model"]["thermal_polygon_sides"])
    polygon_indices = list(range(polygon_sides))
    model.KPOLY = pyo.Set(initialize=polygon_indices, ordered=True)
    model.LINE_END = pyo.Set(initialize=("from", "to"), ordered=True)

    def thermal_polygon_rule(
        m: pyo.ConcreteModel,
        line: str,
        t: int,
        end: str,
        side: int,
    ) -> pyo.Constraint:
        # Intersection of these halfspaces is a regular polygon inscribed in
        # the true P^2+Q^2 <= S^2 circle: conservative by construction.  The
        # rating is enforced at both line ends because reverse flow can make
        # the receiving-end apparent power larger than the sending-end value.
        theta = 2.0 * math.pi * side / polygon_sides
        branch = line_data[line]
        r_pu = float(branch["r_ohm"]) / z_base_ohm
        x_pu = float(branch["x_ohm"]) / z_base_ohm
        p_end = m.p_flow_pu[line, t]
        q_end = m.q_flow_pu[line, t]
        if end == "to":
            p_end = p_end - r_pu * fixed_l(line, t)
            q_end = q_end - x_pu * fixed_l(line, t)
        rating_pu = float(line_data[line]["s_max_mva"]) / float(case["base"]["s_base_mva"])
        safe_radius = rating_pu * math.cos(math.pi / polygon_sides)
        return (
            math.cos(theta) * p_end
            + math.sin(theta) * q_end
            <= safe_radius
        )

    model.thermal_polygon = pyo.Constraint(
        model.L, model.T, model.LINE_END, model.KPOLY, rule=thermal_polygon_rule
    )

    buy_price = case["grid"]["buy_price_yuan_per_kwh"]
    sell_price = case["grid"]["sell_price_yuan_per_kwh"]
    objective_data = case["objective"]
    model.cost_grid = pyo.Expression(
        expr=sum((float(buy_price[t]) * model.grid_buy_kw[t] - float(sell_price[t]) * model.grid_sell_kw[t]) * dt for t in range(periods))
    )
    model.cost_renewable_om = pyo.Expression(
        expr=sum(
            float(renewable_data[r].get("om_yuan_per_kwh", 0.0)) * model.p_renewable_kw[r, t] * dt
            for r in renewables for t in range(periods)
        )
    )
    model.cost_electrolyzer = pyo.Expression(
        expr=sum(
            float(electrolyzer_data[e].get("om_yuan_per_kwh", 0.0)) * model.p_ely_kw[e, t] * dt
            + float(electrolyzer_data[e].get("startup_cost_yuan", 0.0)) * model.ely_start[e, t]
            + float(electrolyzer_data[e].get("shutdown_cost_yuan", 0.0)) * model.ely_stop[e, t]
            + float(electrolyzer_data[e].get("ramp_cost_yuan_per_kw", 0.0)) * model.ramp_abs_kw[e, t]
            for e in electrolyzers for t in range(periods)
        )
    )
    model.cost_curtailment = pyo.Expression(
        expr=float(objective_data["curtailment_penalty_yuan_per_kwh"])
        * sum(model.p_curtail_kw[r, t] * dt for r in renewables for t in range(periods))
    )
    model.cost_hydrogen = pyo.Expression(
        expr=sum(
            float(h2["shortage_penalty_yuan_per_kg"]) * model.h2_shortage_kgph[t] * dt
            + float(h2["vent_penalty_yuan_per_kg"]) * model.h2_vent_kgph[t] * dt
            for t in range(periods)
        )
    )
    model.cost_voltage = pyo.Expression(
        expr=float(objective_data["voltage_deviation_penalty_yuan_per_pu2h"])
        * sum(model.v_deviation_pu2[b, t] * dt for b in buses for t in range(periods))
    )

    # The application materials define three independent dispatch objectives:
    # F1 economic operating cost, F2 nodal-voltage deviation, and F3 wind/PV
    # curtailment.  Keep those raw physical objectives separate from the legacy
    # penalty-weighted scalar objective for legacy scalarized decoding without collapsing the raw diagnostics.
    model.mo_economic_yuan = pyo.Expression(
        expr=model.cost_grid
        + model.cost_renewable_om
        + model.cost_electrolyzer
        + model.cost_hydrogen
    )
    # Application-final objective: all directly monetised operating terms.
    # Voltage and line security remain hard constraints; they are not traded
    # away by an arbitrary small penalty weight.
    model.application_dispatch_cost_yuan = pyo.Expression(
        expr=model.cost_grid
        + model.cost_renewable_om
        + model.cost_electrolyzer
        + model.cost_curtailment
        + model.cost_hydrogen
    )
    model.mo_voltage_deviation_pu2h = pyo.Expression(
        expr=sum(model.v_deviation_pu2[b, t] * dt for b in buses for t in range(periods))
    )
    model.mo_curtailment_kwh = pyo.Expression(
        expr=sum(model.p_curtail_kw[r, t] * dt for r in renewables for t in range(periods))
    )

    normalized_objective_config = None
    if objective_config is not None:
        if not isinstance(objective_config, dict):
            raise OptimizationError("objective_config must be an object")
        raw_weights = objective_config.get("weights")
        ideal = objective_config.get("ideal")
        span = objective_config.get("span")
        if not (isinstance(raw_weights, (list, tuple)) and len(raw_weights) == 3):
            raise OptimizationError("objective_config.weights must contain three values")
        if not (isinstance(ideal, (list, tuple)) and len(ideal) == 3):
            raise OptimizationError("objective_config.ideal must contain three values")
        if not (isinstance(span, (list, tuple)) and len(span) == 3):
            raise OptimizationError("objective_config.span must contain three values")
        weights = [float(value) for value in raw_weights]
        ideals = [float(value) for value in ideal]
        spans = [float(value) for value in span]
        if any(not math.isfinite(value) or value < 0 for value in weights):
            raise OptimizationError("objective weights must be finite and nonnegative")
        weight_sum = math.fsum(weights)
        if weight_sum <= 0:
            raise OptimizationError("at least one objective weight must be positive")
        weights = [value / weight_sum for value in weights]
        if any(not math.isfinite(value) for value in ideals):
            raise OptimizationError("objective ideal values must be finite")
        if any(not math.isfinite(value) or value <= 0 for value in spans):
            raise OptimizationError("objective normalization spans must be finite and positive")
        raw_objectives = [
            model.mo_economic_yuan,
            model.mo_voltage_deviation_pu2h,
            model.mo_curtailment_kwh,
        ]
        model.total_cost = pyo.Objective(
            expr=sum(
                weights[index] * (raw_objectives[index] - ideals[index]) / spans[index]
                for index in range(3)
            ),
            sense=pyo.minimize,
        )
        normalized_objective_config = {
            "mode": "weighted_scalarized_decode",
            "weights": weights,
            "ideal": ideals,
            "span": spans,
            "names": ["economic_cost_yuan", "voltage_deviation_pu2h", "curtailment_kwh"],
        }
    else:
        model.total_cost = pyo.Objective(
            expr=model.cost_grid
            + model.cost_renewable_om
            + model.cost_electrolyzer
            + model.cost_curtailment
            + model.cost_hydrogen
            + model.cost_voltage,
            sense=pyo.minimize,
        )

    context = {
        "periods": periods,
        "dt": dt,
        "s_base_kva": s_base_kva,
        "buses": buses,
        "lines": lines,
        "renewables": renewables,
        "renewable_data": renewable_data,
        "electrolyzers": electrolyzers,
        "electrolyzer_data": electrolyzer_data,
        "pwl_points": pwl_points,
        "line_data": line_data,
        "fixed_current_sq_pu": fixed_current_sq_pu,
        "validation": validation,
        "objective_config": normalized_objective_config,
        "fixed_electrolyzer_power_kw": fixed_electrolyzer_power_kw,
    }
    return model, context


def _configure_application_objective(
    model: pyo.ConcreteModel,
    context: dict[str, Any],
    *,
    objective_mode: str = "legacy",
    epsilon_curtailment_kwh: float | None = None,
    epsilon_voltage_deviation_pu2h: float | None = None,
) -> None:
    """Configure the solved MILP objective and optional epsilon constraints.

    The final application materials use operating cost as the primary
    objective, with voltage/thermal security enforced as hard constraints.
    Pareto points are generated by repeatedly constraining renewable
    curtailment (and optionally voltage-deviation diagnostics) and re-solving
    the same MILP.
    """

    allowed = {"legacy", "application_cost", "curtailment"}
    if objective_mode not in allowed:
        raise OptimizationError(f"objective_mode must be one of {sorted(allowed)}")
    if objective_mode == "application_cost":
        model.total_cost.set_value(model.application_dispatch_cost_yuan)
    elif objective_mode == "curtailment":
        model.total_cost.set_value(model.mo_curtailment_kwh)

    if epsilon_curtailment_kwh is not None:
        epsilon = float(epsilon_curtailment_kwh)
        if not math.isfinite(epsilon) or epsilon < 0:
            raise OptimizationError("epsilon_curtailment_kwh must be finite and nonnegative")
        model.epsilon_curtailment = pyo.Constraint(expr=model.mo_curtailment_kwh <= epsilon + 1e-7)
    if epsilon_voltage_deviation_pu2h is not None:
        epsilon_v = float(epsilon_voltage_deviation_pu2h)
        if not math.isfinite(epsilon_v) or epsilon_v < 0:
            raise OptimizationError("epsilon_voltage_deviation_pu2h must be finite and nonnegative")
        model.epsilon_voltage_deviation = pyo.Constraint(expr=model.mo_voltage_deviation_pu2h <= epsilon_v + 1e-9)

    context["objective_mode"] = objective_mode
    context["epsilon_constraints"] = {
        "curtailment_kwh": epsilon_curtailment_kwh,
        "voltage_deviation_pu2h": epsilon_voltage_deviation_pu2h,
    }


def constraint_residuals(model: pyo.ConcreteModel) -> dict[str, float]:
    """Return maximum algebraic, bound, and integrality violations."""

    max_constraint = 0.0
    for constraint in model.component_data_objects(pyo.Constraint, active=True, descend_into=True):
        body = _value(constraint.body)
        if constraint.lower is not None:
            max_constraint = max(max_constraint, _value(constraint.lower) - body)
        if constraint.upper is not None:
            max_constraint = max(max_constraint, body - _value(constraint.upper))
    max_bound = 0.0
    max_integrality = 0.0
    for variable in model.component_data_objects(pyo.Var, active=True, descend_into=True):
        value = _value(variable)
        if variable.lb is not None:
            max_bound = max(max_bound, float(variable.lb) - value)
        if variable.ub is not None:
            max_bound = max(max_bound, value - float(variable.ub))
        if variable.is_binary() or variable.is_integer():
            max_integrality = max(max_integrality, abs(value - round(value)))
    return {
        "max_constraint_violation": max(0.0, max_constraint),
        "max_variable_bound_violation": max(0.0, max_bound),
        "max_integrality_violation": max_integrality,
    }


def _series_statistics(values: list[float], labels: list[str]) -> dict[str, Any]:
    """Population statistics with deterministic extrema locations."""

    count = len(values)
    if count == 0:
        return {
            "count": 0,
            "mean": 0.0,
            "population_std": 0.0,
            "min": 0.0,
            "max": 0.0,
            "min_period": None,
            "max_period": None,
            "min_label": None,
            "max_label": None,
        }
    mean = math.fsum(values) / count
    variance = math.fsum((value - mean) ** 2 for value in values) / count
    min_period = min(range(count), key=lambda t: values[t])
    max_period = max(range(count), key=lambda t: values[t])
    return {
        "count": count,
        "mean": mean,
        "population_std": math.sqrt(max(0.0, variance)),
        "min": values[min_period],
        "max": values[max_period],
        "min_period": min_period,
        "max_period": max_period,
        "min_label": labels[min_period],
        "max_label": labels[max_period],
    }


def _result_topology(case: dict[str, Any]) -> dict[str, Any]:
    """Return the actual scenario topology and device placement for rendering."""

    slack = int(case["base"]["slack_bus"])
    devices_by_bus: dict[int, list[dict[str, Any]]] = {
        int(bus["id"]): [] for bus in case["buses"]
    }
    devices: list[dict[str, Any]] = []
    for asset in case["renewables"]:
        device = {
            "id": str(asset["id"]),
            "category": "renewable",
            "kind": str(asset["kind"]),
            "bus": int(asset["bus"]),
            "rated_kw": float(asset["rated_kw"]),
        }
        devices.append(device)
        devices_by_bus[device["bus"]].append(device)
    for asset in case["electrolyzers"]:
        device = {
            "id": str(asset["id"]),
            "category": "electrolyzer",
            "kind": str(asset["kind"]),
            "bus": int(asset["bus"]),
            "rated_kw": float(asset["breakpoints"][-1]["p_kw"]),
        }
        devices.append(device)
        devices_by_bus[device["bus"]].append(device)
    storage_device = {
        "id": "hydrogen-storage",
        "category": "hydrogen_storage",
        "kind": "pressurized_storage",
        "bus": int(case["hydrogen"]["storage_bus"]),
        "capacity_kg": float(case["hydrogen"]["storage_max_kg"])
        - float(case["hydrogen"]["storage_min_kg"]),
    }
    devices.append(storage_device)
    devices_by_bus[storage_device["bus"]].append(storage_device)

    children: dict[int, list[int]] = defaultdict(list)
    parent_count: dict[int, int] = defaultdict(int)
    for branch in case["branches"]:
        parent = int(branch["from_bus"])
        child = int(branch["to_bus"])
        children[parent].append(child)
        parent_count[child] += 1
    reached = {slack}
    frontier = [slack]
    while frontier:
        parent = frontier.pop()
        for child in children.get(parent, []):
            if child not in reached:
                reached.add(child)
                frontier.append(child)
    bus_ids = [int(bus["id"]) for bus in case["buses"]]
    radial = (
        len(case["branches"]) == len(bus_ids) - 1
        and len(reached) == len(bus_ids)
        and all(parent_count[bus] == 1 for bus in bus_ids if bus != slack)
    )
    return {
        "case_name": str(case.get("name", "")),
        "network_provenance": str(case.get("provenance", {}).get("network", "")),
        "bus_count": len(case["buses"]),
        "branch_count": len(case["branches"]),
        "radial": radial,
        "slack_bus": slack,
        "base": {
            "s_base_mva": float(case["base"]["s_base_mva"]),
            "v_base_kv": float(case["base"]["v_base_kv"]),
        },
        "buses": [
            {
                "id": int(bus["id"]),
                "is_slack": int(bus["id"]) == slack,
                "base_load_kw": float(bus["p_load_kw"]),
                "base_load_kvar": float(bus["q_load_kvar"]),
                "voltage_limits_pu": [float(bus["v_min_pu"]), float(bus["v_max_pu"])],
                "devices": devices_by_bus[int(bus["id"])],
            }
            for bus in case["buses"]
        ],
        "branches": [
            {
                "id": str(branch["id"]),
                "from_bus": int(branch["from_bus"]),
                "to_bus": int(branch["to_bus"]),
                "r_ohm": float(branch["r_ohm"]),
                "x_ohm": float(branch["x_ohm"]),
                "rating_mva": float(branch["s_max_mva"]),
            }
            for branch in case["branches"]
        ],
        "devices": devices,
    }


def _extract_solution(
    model: pyo.ConcreteModel,
    context: dict[str, Any],
    case: dict[str, Any],
) -> dict[str, Any]:
    periods = context["periods"]
    dt = context["dt"]
    labels = list(case["time"].get("labels", [str(t) for t in range(periods)]))
    renewables = context["renewables"]
    electrolyzers = context["electrolyzers"]
    buses = context["buses"]
    lines = context["lines"]

    renewable_by_asset: dict[str, dict[str, Any]] = {}
    for asset in renewables:
        asset_data = context["renewable_data"][asset]
        available_values = [float(asset_data["available_kw"][t]) for t in range(periods)]
        used_values = [_value(model.p_renewable_kw[asset, t]) for t in range(periods)]
        curtailed_values = [_value(model.p_curtail_kw[asset, t]) for t in range(periods)]
        total_available = math.fsum(available_values) * dt
        total_used = math.fsum(used_values) * dt
        total_curtailed = math.fsum(curtailed_values) * dt
        renewable_by_asset[asset] = {
            "kind": str(asset_data["kind"]),
            "bus": int(asset_data["bus"]),
            "rated_kw": float(asset_data["rated_kw"]),
            "available_kw": available_values,
            "used_kw": used_values,
            "curtailed_kw": curtailed_values,
            "period_utilization_pct": [
                100.0 * used / available if available > 0.0 else None
                for available, used in zip(available_values, used_values)
            ],
            "analysis": {
                "available": _series_statistics(available_values, labels),
                "used": _series_statistics(used_values, labels),
                "curtailed": _series_statistics(curtailed_values, labels),
                "available_energy_kwh": total_available,
                "used_energy_kwh": total_used,
                "curtailed_energy_kwh": total_curtailed,
                "utilization_pct": (
                    100.0 * total_used / total_available if total_available > 0.0 else None
                ),
            },
        }

    electrolyzer_by_asset: dict[str, dict[str, list[Any]]] = {}
    max_nonadjacent_weight = 0.0
    for asset in electrolyzers:
        points = context["pwl_points"][asset]
        pwl_lambda_values = [
            [_value(model.pwl_lambda[asset, k, t]) for k in range(len(points))]
            for t in range(periods)
        ]
        pwl_segment_binary = [
            [
                int(round(_value(model.pwl_segment[asset, segment, t])))
                for segment in range(len(points) - 1)
            ]
            for t in range(periods)
        ]
        segment_values: list[int | None] = []
        for t in range(periods):
            if _value(model.ely_on[asset, t]) < 0.5:
                segment_values.append(None)
                continue
            selected = max(
                range(len(points) - 1),
                key=lambda segment: _value(model.pwl_segment[asset, segment, t]),
            )
            segment_values.append(selected)
            for k in range(len(points)):
                if k not in (selected, selected + 1):
                    max_nonadjacent_weight = max(max_nonadjacent_weight, _value(model.pwl_lambda[asset, k, t]))
        active_segment_detail = [
            (
                None
                if segment is None
                else {
                    "index": segment,
                    "left_power_kw": points[segment][0],
                    "right_power_kw": points[segment + 1][0],
                    "left_h2_kgph": points[segment][1],
                    "right_h2_kgph": points[segment + 1][1],
                }
            )
            for segment in segment_values
        ]
        on_values = [int(round(_value(model.ely_on[asset, t]))) for t in range(periods)]
        start_values = [int(round(_value(model.ely_start[asset, t]))) for t in range(periods)]
        stop_values = [int(round(_value(model.ely_stop[asset, t]))) for t in range(periods)]
        power_values = [_value(model.p_ely_kw[asset, t]) for t in range(periods)]
        h2_values = [_value(model.h2_production_kgph[asset, t]) for t in range(periods)]
        initial_power_kw = float(context["electrolyzer_data"][asset]["initial_power_kw"])
        ramp_delta_kw = [
            power_values[t] - (initial_power_kw if t == 0 else power_values[t - 1])
            for t in range(periods)
        ]
        ramp_event_epsilon_kw = 1e-6
        ramp_events = [
            {
                "period": t,
                "label": labels[t],
                "delta_kw": delta,
                "direction": "up" if delta > 0.0 else "down",
                "start": start_values[t],
                "stop": stop_values[t],
            }
            for t, delta in enumerate(ramp_delta_kw)
            if abs(delta) > ramp_event_epsilon_kw
        ]
        remaining_up = 0
        remaining_down = 0
        terminal_on = on_values[-1]
        initial_on = int(context["electrolyzer_data"][asset]["initial_on"])
        initial_duration = int(context["electrolyzer_data"][asset]["initial_state_duration_periods"])
        if terminal_on:
            consecutive = 0
            for value in reversed(on_values):
                if value != 1:
                    break
                consecutive += 1
            if consecutive == periods and initial_on == 1:
                consecutive += initial_duration
            remaining_up = max(0, int(context["electrolyzer_data"][asset]["min_up_periods"]) - consecutive)
        else:
            consecutive = 0
            for value in reversed(on_values):
                if value != 0:
                    break
                consecutive += 1
            if consecutive == periods and initial_on == 0:
                consecutive += initial_duration
            remaining_down = max(0, int(context["electrolyzer_data"][asset]["min_down_periods"]) - consecutive)
        rated_power_kw = points[-1][0]
        active_periods = sum(on_values)
        electrolyzer_by_asset[asset] = {
            "kind": str(context["electrolyzer_data"][asset]["kind"]),
            "bus": int(context["electrolyzer_data"][asset]["bus"]),
            "rated_power_kw": rated_power_kw,
            "pwl_breakpoints": [
                {"p_kw": power, "h2_kgph": hydrogen} for power, hydrogen in points
            ],
            "power_kw": power_values,
            "h2_kgph": h2_values,
            "on": on_values,
            "start": start_values,
            "stop": stop_values,
            "active_segment": segment_values,
            "active_segment_detail": active_segment_detail,
            "pwl_lambda": pwl_lambda_values,
            "pwl_segment_binary": pwl_segment_binary,
            "ramp_delta_kw": ramp_delta_kw,
            "analysis": {
                "power": _series_statistics(power_values, labels),
                "hydrogen_production": _series_statistics(h2_values, labels),
                "active_periods": active_periods,
                "starts": sum(start_values),
                "stops": sum(stop_values),
                "ramp_event_definition": "absolute consecutive power change > 1e-6 kW, including t=0 versus initial power",
                "ramp_event_epsilon_kw": ramp_event_epsilon_kw,
                "ramp_event_count": len(ramp_events),
                "ramp_events": ramp_events,
                "load_factor_pct": (
                    100.0 * math.fsum(power_values) / (rated_power_kw * periods)
                    if rated_power_kw > 0.0 and periods > 0
                    else None
                ),
                "operating_load_factor_pct": (
                    100.0
                    * math.fsum(power_values[t] for t in range(periods) if on_values[t])
                    / (rated_power_kw * active_periods)
                    if rated_power_kw > 0.0 and active_periods > 0
                    else None
                ),
                "equivalent_full_load_hours": (
                    math.fsum(power_values) * dt / rated_power_kw
                    if rated_power_kw > 0.0
                    else None
                ),
            },
            "terminal_state": {
                "on": terminal_on,
                "power_kw": _value(model.p_ely_kw[asset, periods - 1]),
                "consecutive_state_periods": consecutive,
                "remaining_min_up_periods": remaining_up,
                "remaining_min_down_periods": remaining_down,
            },
        }

    load_total = [
        sum(float(bus["p_load_kw"]) for bus in case["buses"]) * float(case["load_multiplier"][t])
        for t in range(periods)
    ]
    renewable_available = [sum(renewable_by_asset[r]["available_kw"][t] for r in renewables) for t in range(periods)]
    renewable_used = [sum(renewable_by_asset[r]["used_kw"][t] for r in renewables) for t in range(periods)]
    renewable_curtailed = [sum(renewable_by_asset[r]["curtailed_kw"][t] for r in renewables) for t in range(periods)]
    electrolyzer_power = [sum(electrolyzer_by_asset[e]["power_kw"][t] for e in electrolyzers) for t in range(periods)]
    h2_production = [sum(electrolyzer_by_asset[e]["h2_kgph"][t] for e in electrolyzers) for t in range(periods)]
    compressor_power = [_value(model.p_compressor_kw[t]) for t in range(periods)]

    predicted_voltage_by_bus = {
        str(bus): [math.sqrt(max(0.0, _value(model.v_sq_pu[bus, t]))) for t in range(periods)]
        for bus in buses
    }
    predicted_voltage_min = [min(predicted_voltage_by_bus[str(bus)][t] for bus in buses) for t in range(periods)]
    predicted_voltage_max = [max(predicted_voltage_by_bus[str(bus)][t] for bus in buses) for t in range(periods)]
    predicted_line_loading: dict[str, list[float]] = {}
    for line in lines:
        rating_pu = float(context["line_data"][line]["s_max_mva"]) / float(case["base"]["s_base_mva"])
        predicted_line_loading[line] = [
            math.hypot(_value(model.p_flow_pu[line, t]), _value(model.q_flow_pu[line, t])) / rating_pu
            for t in range(periods)
        ]

    h2_data = {
        "production_kgph": h2_production,
        "demand_kgph": [float(value) for value in case["hydrogen"]["demand_kgph"]],
        "served_kgph": [_value(model.h2_served_kgph[t]) for t in range(periods)],
        "shortage_kgph": [_value(model.h2_shortage_kgph[t]) for t in range(periods)],
        "direct_kgph": [_value(model.h2_direct_kgph[t]) for t in range(periods)],
        "charge_kgph": [_value(model.h2_charge_kgph[t]) for t in range(periods)],
        "discharge_kgph": [_value(model.h2_discharge_kgph[t]) for t in range(periods)],
        "vent_kgph": [_value(model.h2_vent_kgph[t]) for t in range(periods)],
        "inventory_kg": [_value(model.h2_inventory_kg[t]) for t in range(periods)],
        "compressor_power_kw": compressor_power,
        "storage_limits_kg": {
            "minimum": float(case["hydrogen"]["storage_min_kg"]),
            "maximum": float(case["hydrogen"]["storage_max_kg"]),
            "initial": float(case["hydrogen"]["storage_initial_kg"]),
            "terminal_minimum": float(case["hydrogen"]["storage_terminal_min_kg"]),
        },
    }
    h2_data["inventory_boundary_labels"] = ["initial"] + labels
    h2_data["inventory_boundary_kg"] = [
        float(case["hydrogen"]["storage_initial_kg"])
    ] + h2_data["inventory_kg"]

    inventory_residual = 0.0
    retained = (1.0 - float(case["hydrogen"]["hourly_loss_fraction"])) ** dt
    for t in range(periods):
        previous = float(case["hydrogen"]["storage_initial_kg"]) if t == 0 else h2_data["inventory_kg"][t - 1]
        expected = (
            retained * previous
            + float(case["hydrogen"]["charge_efficiency"]) * h2_data["charge_kgph"][t] * dt
            - h2_data["discharge_kgph"][t] * dt / float(case["hydrogen"]["discharge_efficiency"])
        )
        inventory_residual = max(inventory_residual, abs(h2_data["inventory_kg"][t] - expected))

    h2_data["analysis"] = {
        "production": _series_statistics(h2_data["production_kgph"], labels),
        "demand": _series_statistics(h2_data["demand_kgph"], labels),
        "inventory_end_of_period": _series_statistics(h2_data["inventory_kg"], labels),
        "totals_kg": {
            "production": math.fsum(h2_data["production_kgph"]) * dt,
            "direct_supply": math.fsum(h2_data["direct_kgph"]) * dt,
            "charged": math.fsum(h2_data["charge_kgph"]) * dt,
            "discharged": math.fsum(h2_data["discharge_kgph"]) * dt,
            "demand": math.fsum(h2_data["demand_kgph"]) * dt,
            "served": math.fsum(h2_data["served_kgph"]) * dt,
            "shortage": math.fsum(h2_data["shortage_kgph"]) * dt,
            "vented": math.fsum(h2_data["vent_kgph"]) * dt,
        },
        "inventory_balance_max_abs_residual_kg": inventory_residual,
        "boundary_definition": (
            "inventory_boundary_kg[0] is the initial state; each following value is the solved end-of-period inventory"
        ),
    }

    renewable_used_by_asset = {asset: data["used_kw"] for asset, data in renewable_by_asset.items()}
    electrolyzer_power_by_asset = {asset: data["power_kw"] for asset, data in electrolyzer_by_asset.items()}
    ac = validate_ac(
        case,
        renewable_used_by_asset,
        electrolyzer_power_by_asset,
        additional_load_by_bus_kw={int(case["hydrogen"]["storage_bus"]): compressor_power},
    )

    max_voltage_model_ac_error = max(
        abs(predicted_voltage_by_bus[str(bus)][t] - ac["voltage_by_bus_pu"][str(bus)][t])
        for bus in buses for t in range(periods)
    )

    total_available_kwh = sum(renewable_available) * dt
    total_used_kwh = sum(renewable_used) * dt
    total_load_kwh = sum(load_total) * dt
    total_ely_kwh = sum(electrolyzer_power) * dt
    total_h2_kg = sum(h2_production) * dt
    served_h2_kg = sum(h2_data["served_kgph"]) * dt
    planned_grid_net_kw = [
        _value(model.grid_buy_kw[t]) - _value(model.grid_sell_kw[t]) for t in range(periods)
    ]
    ac_grid_net_kw = [float(period["slack_p_kw"]) for period in ac["periods"]]
    grid_power_mismatch_kw = [
        ac_grid_net_kw[t] - planned_grid_net_kw[t] for t in range(periods)
    ]
    planned_grid_q_kvar = [_value(model.grid_q_kvar[t]) for t in range(periods)]
    ac_grid_q_kvar = [float(period["slack_q_kvar"]) for period in ac["periods"]]
    grid_reactive_mismatch_kvar = [
        ac_grid_q_kvar[t] - planned_grid_q_kvar[t] for t in range(periods)
    ]

    cost_breakdown = {
        "grid_yuan": _value(model.cost_grid),
        "renewable_om_yuan": _value(model.cost_renewable_om),
        "electrolyzer_yuan": _value(model.cost_electrolyzer),
        "curtailment_yuan": _value(model.cost_curtailment),
        "hydrogen_penalty_yuan": _value(model.cost_hydrogen),
        "voltage_yuan": _value(model.cost_voltage),
    }
    raw_multiobjective = {
        "economic_cost_yuan": _value(model.mo_economic_yuan),
        "voltage_deviation_pu2h": _value(model.mo_voltage_deviation_pu2h),
        "curtailment_kwh": _value(model.mo_curtailment_kwh),
    }
    scalarized_value = _value(model.total_cost)
    multiobjective_mode = context.get("objective_config") is not None
    application_dispatch_cost = _value(model.application_dispatch_cost_yuan)
    objective_mode = context.get("objective_mode") or ("weighted_scalarized_decode" if multiobjective_mode else "legacy")
    metrics = {
        # Preserve objective_yuan for the legacy single-objective API.  In the
        # In the legacy scalarized path it denotes the raw economic objective;
        # the dimensionless decoder score is reported separately.
        "objective_yuan": application_dispatch_cost if objective_mode == "application_cost" else (raw_multiobjective["economic_cost_yuan"] if multiobjective_mode else scalarized_value),
        "dispatch_cost_yuan": application_dispatch_cost,
        "optimization_score": scalarized_value,
        "multiobjective": {**raw_multiobjective, "dispatch_cost_yuan": application_dispatch_cost},
        "total_load_kwh": total_load_kwh,
        "renewable_available_kwh": total_available_kwh,
        "renewable_used_kwh": total_used_kwh,
        "renewable_utilization_pct": 100.0 * total_used_kwh / total_available_kwh if total_available_kwh else None,
        "renewable_local_absorption_kwh": max(0.0, total_used_kwh - sum(_value(model.grid_sell_kw[t]) for t in range(periods)) * dt),
        "renewable_local_absorption_pct": (100.0 * max(0.0, total_used_kwh - sum(_value(model.grid_sell_kw[t]) for t in range(periods)) * dt) / total_available_kwh if total_available_kwh else None),
        "renewable_to_native_load_ratio_pct": 100.0 * total_available_kwh / total_load_kwh if total_load_kwh else None,
        "native_renewable_surplus_hours": sum(1 for t in range(periods) if renewable_available[t] > load_total[t] + 1e-7),
        "curtailment_kwh": sum(renewable_curtailed) * dt,
        "grid_import_kwh": sum(_value(model.grid_buy_kw[t]) for t in range(periods)) * dt,
        "grid_export_kwh": sum(_value(model.grid_sell_kw[t]) for t in range(periods)) * dt,
        "electrolyzer_energy_kwh": total_ely_kwh,
        "compressor_energy_kwh": sum(compressor_power) * dt,
        "hydrogen_production_kg": total_h2_kg,
        "hydrogen_served_kg": served_h2_kg,
        "electrolyzer_specific_energy_kwh_per_kg": total_ely_kwh / total_h2_kg if total_h2_kg else None,
        "system_specific_energy_kwh_per_kg_produced": (
            (total_ely_kwh + sum(compressor_power) * dt) / total_h2_kg if total_h2_kg else None
        ),
        "system_specific_energy_kwh_per_kg_served": (
            (total_ely_kwh + sum(compressor_power) * dt) / served_h2_kg if served_h2_kg else None
        ),
        "specific_energy_kwh_per_kg": total_ely_kwh / total_h2_kg if total_h2_kg else None,
        "hydrogen_shortage_kg": sum(h2_data["shortage_kgph"]) * dt,
        "hydrogen_vented_kg": sum(h2_data["vent_kgph"]) * dt,
        "terminal_inventory_kg": h2_data["inventory_kg"][-1],
        "ac_voltage_min_pu": ac["min_voltage_pu"],
        "ac_voltage_max_pu": ac["max_voltage_pu"],
        "ac_voltage_min_non_slack_pu": ac.get("min_non_slack_voltage_pu"),
        "ac_voltage_max_non_slack_pu": ac.get("max_non_slack_voltage_pu"),
        "ac_voltage_qualification_pct": ac["voltage_qualification_pct"],
        "ac_max_line_loading_pct": 100.0 * ac["max_line_loading_ratio"],
        "ac_total_loss_kwh": sum(period["loss_kw"] for period in ac["periods"]) * dt,
        "ac_grid_import_net_kwh": sum(ac_grid_net_kw) * dt,
        "grid_plan_ac_energy_mismatch_kwh": sum(grid_power_mismatch_kw) * dt,
        "max_grid_plan_ac_power_mismatch_kw": max(abs(value) for value in grid_power_mismatch_kw),
        "max_grid_plan_ac_reactive_mismatch_kvar": max(
            abs(value) for value in grid_reactive_mismatch_kvar
        ),
        "max_lindistflow_ac_voltage_error_pu": max_voltage_model_ac_error,
        "alk_starts": sum(electrolyzer_by_asset[e]["start"][t] for e in electrolyzers if context["electrolyzer_data"][e]["kind"] == "ALK" for t in range(periods)),
        "pem_starts": sum(electrolyzer_by_asset[e]["start"][t] for e in electrolyzers if context["electrolyzer_data"][e]["kind"] == "PEM" for t in range(periods)),
    }

    renewable_analysis_by_kind: dict[str, dict[str, Any]] = {}
    for kind in sorted({str(data["kind"]) for data in renewable_by_asset.values()}):
        asset_ids = [asset for asset, data in renewable_by_asset.items() if data["kind"] == kind]
        available = [
            math.fsum(renewable_by_asset[asset]["available_kw"][t] for asset in asset_ids)
            for t in range(periods)
        ]
        used = [
            math.fsum(renewable_by_asset[asset]["used_kw"][t] for asset in asset_ids)
            for t in range(periods)
        ]
        curtailed = [
            math.fsum(renewable_by_asset[asset]["curtailed_kw"][t] for asset in asset_ids)
            for t in range(periods)
        ]
        available_kwh = math.fsum(available) * dt
        used_kwh = math.fsum(used) * dt
        renewable_analysis_by_kind[kind] = {
            "assets": asset_ids,
            "available_kw": available,
            "used_kw": used,
            "curtailed_kw": curtailed,
            "available_energy_kwh": available_kwh,
            "used_energy_kwh": used_kwh,
            "curtailed_energy_kwh": math.fsum(curtailed) * dt,
            "utilization_pct": (
                100.0 * used_kwh / available_kwh if available_kwh > 0.0 else None
            ),
        }

    electrolyzer_analysis_by_kind: dict[str, dict[str, Any]] = {}
    for kind in sorted({str(data["kind"]) for data in electrolyzer_by_asset.values()}):
        asset_ids = [asset for asset, data in electrolyzer_by_asset.items() if data["kind"] == kind]
        power = [
            math.fsum(electrolyzer_by_asset[asset]["power_kw"][t] for asset in asset_ids)
            for t in range(periods)
        ]
        hydrogen = [
            math.fsum(electrolyzer_by_asset[asset]["h2_kgph"][t] for asset in asset_ids)
            for t in range(periods)
        ]
        rated_power_kw = math.fsum(
            float(electrolyzer_by_asset[asset]["rated_power_kw"]) for asset in asset_ids
        )
        electrolyzer_analysis_by_kind[kind] = {
            "assets": asset_ids,
            "power_kw": power,
            "h2_kgph": hydrogen,
            "power": _series_statistics(power, labels),
            "hydrogen_production": _series_statistics(hydrogen, labels),
            "load_factor_pct": (
                100.0 * math.fsum(power) / (rated_power_kw * periods)
                if rated_power_kw > 0.0 and periods > 0
                else None
            ),
            "starts": sum(
                sum(electrolyzer_by_asset[asset]["start"]) for asset in asset_ids
            ),
            "stops": sum(
                sum(electrolyzer_by_asset[asset]["stop"]) for asset in asset_ids
            ),
        }

    analysis = {
        "definitions": {
            "population_std": "sqrt(sum((x-mean)^2)/N) over the reported horizon",
            "electrolyzer_load_factor": "mean power divided by the maximum PWL breakpoint power",
            "operating_load_factor": "mean power over on-periods divided by the maximum PWL breakpoint power",
            "line_load_factor": "mean AC loading ratio divided by maximum AC loading ratio",
            "voltage_risk_top5": "five buses with the smallest signed margin to their applicable AC voltage limit",
            "line_loading_risk_top5": "five branches with the largest two-end AC loading ratio",
        },
        "system_series_statistics": {
            "load_kw": _series_statistics(load_total, labels),
            "renewable_available_kw": _series_statistics(renewable_available, labels),
            "renewable_used_kw": _series_statistics(renewable_used, labels),
            "renewable_curtailed_kw": _series_statistics(renewable_curtailed, labels),
            "electrolyzer_power_kw": _series_statistics(electrolyzer_power, labels),
            "compressor_power_kw": _series_statistics(compressor_power, labels),
            "ac_grid_net_kw": _series_statistics(ac_grid_net_kw, labels),
        },
        "renewables_by_asset": {
            asset: data["analysis"] for asset, data in renewable_by_asset.items()
        },
        "renewables_by_kind": renewable_analysis_by_kind,
        "electrolyzers_by_asset": {
            asset: data["analysis"] for asset, data in electrolyzer_by_asset.items()
        },
        "electrolyzers_by_kind": electrolyzer_analysis_by_kind,
        "hydrogen": h2_data["analysis"],
        "network": ac["analytics"],
    }

    return {
        "result_data_contract_version": RESULT_DATA_CONTRACT_VERSION,
        "labels": labels,
        "series": {
            "load_kw": load_total,
            "renewable_available_kw": renewable_available,
            "renewable_used_kw": renewable_used,
            "renewable_curtailed_kw": renewable_curtailed,
            "grid_import_kw": [_value(model.grid_buy_kw[t]) for t in range(periods)],
            "grid_export_kw": [_value(model.grid_sell_kw[t]) for t in range(periods)],
            "ac_grid_net_kw": ac_grid_net_kw,
            "grid_plan_ac_mismatch_kw": grid_power_mismatch_kw,
            "grid_reactive_kvar": planned_grid_q_kvar,
            "ac_grid_reactive_kvar": ac_grid_q_kvar,
            "grid_plan_ac_reactive_mismatch_kvar": grid_reactive_mismatch_kvar,
            "electrolyzer_power_kw": electrolyzer_power,
            "compressor_power_kw": compressor_power,
            "predicted_voltage_min_pu": predicted_voltage_min,
            "predicted_voltage_max_pu": predicted_voltage_max,
            "ac_voltage_min_pu": [period["min_voltage_pu"] for period in ac["periods"]],
            "ac_voltage_max_pu": [period["max_voltage_pu"] for period in ac["periods"]],
            "ac_voltage_min_non_slack_pu": [
                period.get("min_non_slack_voltage_pu") for period in ac["periods"]
            ],
            "ac_voltage_max_non_slack_pu": [
                period.get("max_non_slack_voltage_pu") for period in ac["periods"]
            ],
            "ac_voltage_min_bus": [period.get("min_voltage_bus") for period in ac["periods"]],
            "ac_voltage_max_bus": [period.get("max_voltage_bus") for period in ac["periods"]],
            "ac_voltage_min_non_slack_bus": [
                period.get("min_non_slack_voltage_bus") for period in ac["periods"]
            ],
            "ac_voltage_max_non_slack_bus": [
                period.get("max_non_slack_voltage_bus") for period in ac["periods"]
            ],
        },
        "renewables": renewable_by_asset,
        "electrolyzers": electrolyzer_by_asset,
        "hydrogen": h2_data,
        "network": {
            "topology": _result_topology(case),
            "predicted_voltage_by_bus_pu": predicted_voltage_by_bus,
            "predicted_line_loading_ratio": predicted_line_loading,
            "ac_voltage_by_bus_pu": ac["voltage_by_bus_pu"],
            "ac_voltage_angle_by_bus_deg": ac["voltage_angle_by_bus_deg"],
            "ac_local_net_injection_by_bus_kw": ac["local_net_injection_by_bus_kw"],
            "ac_local_net_injection_by_bus_kvar": ac["local_net_injection_by_bus_kvar"],
            "ac_net_injection_by_bus_kw": ac["net_injection_by_bus_kw"],
            "ac_net_injection_by_bus_kvar": ac["net_injection_by_bus_kvar"],
            "ac_bus_state_by_bus": ac["bus_state_by_bus"],
            "ac_line_loading_by_line_ratio": ac["line_loading_by_line_ratio"],
            "ac_current_sq_by_line_pu": ac["current_sq_by_line_pu"],
            "ac_line_state_by_line": ac["line_state_by_line"],
            "analytics": ac["analytics"],
            "sign_convention": ac["sign_convention"],
        },
        "cost_breakdown": cost_breakdown,
        "optimization": {
            "mode": objective_mode,
            "scalarized_value": scalarized_value,
            "dispatch_cost_yuan": application_dispatch_cost,
            "raw_objectives": {**raw_multiobjective, "dispatch_cost_yuan": application_dispatch_cost},
            "objective_config": context.get("objective_config"),
            "epsilon_constraints": context.get("epsilon_constraints"),
        },
        "metrics": metrics,
        "analysis": analysis,
        "ac_validation": ac,
        "special_residuals": {
            "hydrogen_inventory_balance_kg": inventory_residual,
            "pwl_nonadjacent_lambda_weight": max_nonadjacent_weight,
        },
    }


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _model_statistics(model: pyo.ConcreteModel) -> dict[str, int]:
    variables = list(model.component_data_objects(pyo.Var, active=True, descend_into=True))
    constraints = list(model.component_data_objects(pyo.Constraint, active=True, descend_into=True))
    binary = sum(1 for variable in variables if variable.is_binary())
    integer = sum(1 for variable in variables if variable.is_integer())
    return {
        "variables": len(variables),
        "constraints": len(constraints),
        "fixed_variables": sum(1 for variable in variables if variable.fixed),
        "binary_variables": binary,
        "general_integer_variables": integer - binary,
        "continuous_variables": len(variables) - integer,
    }


_BINARY_COMPONENTS = (
    "grid_importing",
    "ely_on",
    "ely_start",
    "ely_stop",
    "pwl_segment",
    "tank_charging",
)


def _capture_binary_schedule(model: pyo.ConcreteModel) -> dict[str, dict[Any, int]]:
    schedule: dict[str, dict[Any, int]] = {}
    for name in _BINARY_COMPONENTS:
        component = getattr(model, name)
        schedule[name] = {
            index: int(round(_value(component[index]))) for index in component
        }
    return schedule


def _binary_signature(schedule: dict[str, dict[Any, int]]) -> tuple[tuple[str, str, int], ...]:
    return tuple(
        sorted(
            (name, repr(index), value)
            for name, values in schedule.items()
            for index, value in values.items()
        )
    )


def _fix_binary_schedule(
    model: pyo.ConcreteModel,
    schedule: dict[str, dict[Any, int]],
) -> None:
    for name, values in schedule.items():
        component = getattr(model, name)
        for index, value in values.items():
            component[index].fix(value)


def _native_highs_info(solver: Any) -> dict[str, Any]:
    """Read HiGHS' certificate fields, with a safe fallback for API changes."""

    try:
        info = solver._solver_model.getInfo()
    except (AttributeError, RuntimeError):
        return {}
    output: dict[str, Any] = {}
    float_fields = (
        "objective_function_value",
        "mip_dual_bound",
        "mip_gap",
        "max_primal_infeasibility",
        "max_dual_infeasibility",
        "max_integrality_violation",
    )
    int_fields = ("mip_node_count", "simplex_iteration_count", "ipm_iteration_count")
    for field in float_fields:
        value = _finite_float(getattr(info, field, None))
        if value is not None:
            output[field] = value
    for field in int_fields:
        value = getattr(info, field, None)
        if value is not None:
            try:
                output[field] = int(value)
            except (TypeError, ValueError):
                pass
    return output



def _independent_milp_verification(
    case: dict[str, Any],
    fixed_current_sq_pu: dict[str, list[float]] | None,
    candidate_objective: float,
    *,
    time_limit_s: float,
    mip_gap: float,
    binary_schedule: dict[str, dict[Any, int]] | None = None,
    tee: bool = False,
    objective_config: dict[str, Any] | None = None,
    fixed_electrolyzer_power_kw: dict[str, list[float]] | None = None,
    objective_mode: str = "legacy",
    epsilon_curtailment_kwh: float | None = None,
    epsilon_voltage_deviation_pu2h: float | None = None,
) -> dict[str, Any]:
    """Rebuild and re-solve the selected fixed-loss MILP with a fresh HiGHS instance.

    This is intentionally separate from AC validation.  It checks that the
    returned dispatch is consistent with an independently rebuilt mathematical
    program.  If the loss-closure certificate is conditional on a frozen
    discrete schedule, that schedule is replayed; otherwise the verifier
    re-solves the full fixed-loss MILP.
    """

    started = time.perf_counter()
    build_started = time.perf_counter()
    model, _context = build_model(
        case,
        fixed_current_sq_pu=fixed_current_sq_pu,
        objective_config=objective_config,
        fixed_electrolyzer_power_kw=fixed_electrolyzer_power_kw,
    )
    _configure_application_objective(
        model, _context, objective_mode=objective_mode,
        epsilon_curtailment_kwh=epsilon_curtailment_kwh,
        epsilon_voltage_deviation_pu2h=epsilon_voltage_deviation_pu2h,
    )
    if binary_schedule is not None:
        # The loss-closure algorithm may intentionally freeze a stable discrete
        # commitment after a full-MILP selection iteration.  In that case the
        # returned certificate is conditional on that schedule, so an
        # independent verifier must replay the same mathematical scope instead
        # of falsely comparing it with a different unrestricted commitment.
        _fix_binary_schedule(model, binary_schedule)
    build_seconds = time.perf_counter() - build_started
    model_size = _model_statistics(model)

    solver = pyo.SolverFactory("highs")
    if not solver.available(exception_flag=False):
        return {
            "required": True,
            "passed": False,
            "status": "SOLVER_UNAVAILABLE",
            "error": "fresh HiGHS instance is unavailable for independent MILP verification",
            "build_seconds": build_seconds,
            "total_seconds": time.perf_counter() - started,
            "model_size": model_size,
        }
    verify_gap = min(float(mip_gap), 1e-6)
    solver.options["mip_rel_gap"] = verify_gap
    solver.options["time_limit"] = max(1.0, float(time_limit_s))
    solver.options["threads"] = 1
    solver.options["random_seed"] = 17
    solver.options["log_to_console"] = bool(tee)

    solve_started = time.perf_counter()
    try:
        results = solver.solve(model, tee=tee, load_solutions=False)
    except Exception as exc:
        return {
            "required": True,
            "passed": False,
            "status": "SOLVER_ERROR",
            "error": f"{type(exc).__name__}: {exc}",
            "build_seconds": build_seconds,
            "solve_seconds": time.perf_counter() - solve_started,
            "total_seconds": time.perf_counter() - started,
            "model_size": model_size,
        }
    solve_seconds = time.perf_counter() - solve_started
    termination = results.solver.termination_condition
    native = _native_highs_info(solver)
    if len(results.solution) == 0:
        return {
            "required": True,
            "passed": False,
            "status": "NO_INCUMBENT",
            "termination_condition": str(termination),
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
            "total_seconds": time.perf_counter() - started,
            "model_size": model_size,
            "best_bound": native.get("mip_dual_bound"),
            "mip_gap": native.get("mip_gap"),
        }
    try:
        model.solutions.load_from(results)
    except Exception as exc:
        return {
            "required": True,
            "passed": False,
            "status": "LOAD_FAILED",
            "error": f"{type(exc).__name__}: {exc}",
            "termination_condition": str(termination),
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
            "total_seconds": time.perf_counter() - started,
            "model_size": model_size,
        }

    verified_objective = _value(model.total_cost)
    residuals = constraint_residuals(model)
    delta = float(candidate_objective) - verified_objective
    relative_delta = abs(delta) / max(1.0, abs(verified_objective))
    # The primary solve is allowed to stop at the user-requested MIP gap.  A
    # tighter verification solve may therefore legitimately improve the
    # objective by roughly that amount.  Do not misclassify that expected
    # improvement as a reproducibility failure.
    allowed_relative_delta = max(5e-6, float(mip_gap) * 1.25 + verify_gap * 2.0 + 1e-9)
    numerical_ok = (
        residuals["max_constraint_violation"] <= 1e-6
        and residuals["max_variable_bound_violation"] <= 1e-6
        and residuals["max_integrality_violation"] <= 1e-6
    )
    termination_ok = termination in (
        TerminationCondition.optimal,
        TerminationCondition.maxTimeLimit,
        TerminationCondition.feasible,
    )
    objective_ok = relative_delta <= allowed_relative_delta
    return {
        "required": True,
        "passed": bool(termination_ok and numerical_ok and objective_ok),
        "status": "PASSED" if termination_ok and numerical_ok and objective_ok else "FAILED",
        "scope": (
            "independent rebuild and conditional MILP replay at the selected fixed-loss vector with returned discrete schedule fixed"
            if binary_schedule is not None
            else "independent rebuild and full MILP re-solve at the selected fixed-loss vector"
        ),
        "discrete_schedule_replayed": binary_schedule is not None,
        "solver": "HiGHS",
        "solver_version": highspy.Highs().version(),
        "termination_condition": str(termination),
        "requested_mip_gap": verify_gap,
        "candidate_objective_value": float(candidate_objective),
        "verified_objective_value": verified_objective,
        "objective_delta": delta,
        "candidate_objective_yuan": float(candidate_objective) if objective_config is None else None,
        "verified_objective_yuan": verified_objective if objective_config is None else None,
        "objective_delta_yuan": delta if objective_config is None else None,
        "relative_objective_delta": relative_delta,
        "allowed_relative_delta": allowed_relative_delta,
        "best_bound": native.get("mip_dual_bound"),
        "mip_gap": native.get("mip_gap"),
        "mip_node_count": native.get("mip_node_count"),
        "residuals": residuals,
        "model_size": model_size,
        "build_seconds": build_seconds,
        "solve_seconds": solve_seconds,
        "total_seconds": time.perf_counter() - started,
    }


def optimize(
    case: dict[str, Any],
    *,
    time_limit_s: float = 120.0,
    mip_gap: float = 1e-4,
    tee: bool = False,
    max_loss_iterations: int = 5,
    current_sq_tolerance_pu: float = 1e-5,
    grid_power_tolerance_kw: float = 1.0,
    loss_update_damping: float = 0.5,
    verification_level: str = "standard",
    computation_mode: str = "complete",
    require_loss_closure: bool = True,
    objective_config: dict[str, Any] | None = None,
    fixed_electrolyzer_power_kw: dict[str, list[float]] | None = None,
    objective_mode: str = "legacy",
    epsilon_curtailment_kwh: float | None = None,
    epsilon_voltage_deviation_pu2h: float | None = None,
) -> dict[str, Any]:
    """Solve the MILP and close its fixed losses against independent AC power flow.

    The first solve is lossless.  Each correction fixes branch-current squares
    to the values independently recomputed by AC BFS and rebuilds the MILP.
    A result is executable only when AC limits, numerical residuals, current
    squares, and planned-versus-AC slack exchange all pass their tolerances.
    """

    started = time.perf_counter()
    if verification_level not in {"standard", "full"}:
        raise OptimizationError("verification_level must be standard or full")
    if computation_mode not in {"quick", "complete"}:
        raise OptimizationError("computation_mode must be quick or complete")
    case_hash = _case_hash(case)
    validation = validate_scenario(case)
    if validation["errors"]:
        return {
            "status": "INPUT_INVALID",
            "model_version": MODEL_VERSION,
            "case_sha256": case_hash,
            "case_hash_algorithm": CASE_HASH_ALGORITHM,
            "input_validation": validation,
            "error": "scenario validation failed",
        }
    if isinstance(max_loss_iterations, bool) or not isinstance(max_loss_iterations, int) or not 0 <= max_loss_iterations <= 10:
        raise OptimizationError("max_loss_iterations must be an integer in 0..10")
    if current_sq_tolerance_pu <= 0 or grid_power_tolerance_kw <= 0:
        raise OptimizationError("loss-closure tolerances must be positive")
    if not 0 < loss_update_damping <= 1:
        raise OptimizationError("loss_update_damping must be in (0, 1]")

    solver = pyo.SolverFactory("highs")
    if not solver.available(exception_flag=False):
        return {
            "status": "SOLVER_UNAVAILABLE",
            "model_version": MODEL_VERSION,
            "case_sha256": case_hash,
            "case_hash_algorithm": CASE_HASH_ALGORITHM,
            "error": "Pyomo cannot access the HiGHS solver",
        }
    solver.options["mip_rel_gap"] = float(mip_gap)
    solver.options["threads"] = 1
    solver.options["random_seed"] = 0
    solver.options["log_to_console"] = bool(tee)

    periods = int(case["time"]["periods"])
    lines = [str(branch["id"]) for branch in case["branches"]]
    fixed_current_sq: dict[str, list[float]] | None = None
    loss_trace: list[dict[str, Any]] = []
    total_build_seconds = 0.0
    total_solve_seconds = 0.0
    total_extraction_seconds = 0.0
    best_candidate: dict[str, Any] | None = None
    best_score = float("inf")
    last_failure: dict[str, Any] | None = None
    previous_binary_signature: tuple[tuple[str, str, int], ...] | None = None
    frozen_binary_schedule: dict[str, dict[Any, int]] | None = None
    frozen_from_iteration: int | None = None
    selection_certificate: dict[str, Any] | None = None

    for iteration in range(max_loss_iterations + 1):
        remaining_time = float(time_limit_s) - (time.perf_counter() - started)
        if remaining_time < 1.0:
            last_failure = {
                "status": "LOSS_VALIDATION_FAILED",
                "error": "total time limit expired before AC-loss closure",
            }
            break

        build_started = time.perf_counter()
        model, context = build_model(
            case,
            fixed_current_sq_pu=fixed_current_sq,
            objective_config=objective_config,
            fixed_electrolyzer_power_kw=fixed_electrolyzer_power_kw,
        )
        _configure_application_objective(
            model, context, objective_mode=objective_mode,
            epsilon_curtailment_kwh=epsilon_curtailment_kwh,
            epsilon_voltage_deviation_pu2h=epsilon_voltage_deviation_pu2h,
        )
        if frozen_binary_schedule is not None:
            _fix_binary_schedule(model, frozen_binary_schedule)
        build_seconds = time.perf_counter() - build_started
        total_build_seconds += build_seconds
        model_size = _model_statistics(model)
        solver.options["time_limit"] = max(1.0, remaining_time)

        solve_started = time.perf_counter()
        try:
            results = solver.solve(model, tee=tee, load_solutions=False)
        except Exception as exc:
            return {
                "status": "SOLVER_ERROR",
                "model_version": MODEL_VERSION,
                "case_sha256": case_hash,
                "case_hash_algorithm": CASE_HASH_ALGORITHM,
                "solver": {"name": "HiGHS", "version": highspy.Highs().version()},
                "loss_iteration_trace": loss_trace,
                "error": f"{type(exc).__name__}: {exc}",
            }
        solve_seconds = time.perf_counter() - solve_started
        total_solve_seconds += solve_seconds
        termination = results.solver.termination_condition
        termination_text = str(termination)
        native = _native_highs_info(solver)
        incumbent = native.get("objective_function_value")
        best_bound = native.get("mip_dual_bound")
        relative_gap = native.get("mip_gap")
        if incumbent is None:
            incumbent = _finite_float(getattr(results.problem, "upper_bound", None))
        if best_bound is None:
            best_bound = _finite_float(getattr(results.problem, "lower_bound", None))
        if relative_gap is None and incumbent is not None and best_bound is not None:
            relative_gap = abs(incumbent - best_bound) / max(1.0, abs(incumbent))

        solver_record = {
            "name": "HiGHS",
            "version": highspy.Highs().version(),
            "termination_condition": termination_text,
            "requested_mip_gap": float(mip_gap),
            "time_limit_s": float(time_limit_s),
            "best_bound": best_bound,
            "incumbent_objective": incumbent,
            "mip_gap": relative_gap,
            "mip_node_count": native.get("mip_node_count"),
            "simplex_iteration_count": native.get("simplex_iteration_count"),
            "native_max_primal_infeasibility": native.get("max_primal_infeasibility"),
            "native_max_integrality_violation": native.get("max_integrality_violation"),
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
            "model_size": model_size,
            "discrete_schedule_frozen": frozen_binary_schedule is not None,
        }

        if termination in (TerminationCondition.infeasible, TerminationCondition.infeasibleOrUnbounded):
            failure = {
                "status": "INFEASIBLE",
                "model_version": MODEL_VERSION,
                "case_sha256": case_hash,
                "case_hash_algorithm": CASE_HASH_ALGORITHM,
                "input_validation": validation,
                "solver": solver_record,
                "loss_iteration_trace": loss_trace,
            }
            if iteration == 0:
                return failure
            last_failure = {
                "status": "LOSS_VALIDATION_FAILED",
                "error": "the loss-corrected MILP became infeasible",
                "solver": solver_record,
            }
            break
        if termination == TerminationCondition.unbounded:
            return {
                "status": "UNBOUNDED",
                "model_version": MODEL_VERSION,
                "case_sha256": case_hash,
                "case_hash_algorithm": CASE_HASH_ALGORITHM,
                "input_validation": validation,
                "solver": solver_record,
                "loss_iteration_trace": loss_trace,
            }

        solution_count = len(results.solution)
        if solution_count == 0:
            failure_status = "SOLVER_LIMIT_NO_INCUMBENT"
            if iteration == 0:
                return {
                    "status": failure_status,
                    "model_version": MODEL_VERSION,
                    "case_sha256": case_hash,
                    "case_hash_algorithm": CASE_HASH_ALGORITHM,
                    "input_validation": validation,
                    "solver": solver_record,
                    "loss_iteration_trace": loss_trace,
                    "error": "solver terminated without a loadable incumbent",
                }
            last_failure = {
                "status": "LOSS_VALIDATION_FAILED",
                "error": "a loss-correction iteration ended without an incumbent",
                "solver": solver_record,
            }
            break
        try:
            model.solutions.load_from(results)
        except Exception as exc:
            return {
                "status": "SOLVER_ERROR",
                "model_version": MODEL_VERSION,
                "case_sha256": case_hash,
                "case_hash_algorithm": CASE_HASH_ALGORITHM,
                "solver": solver_record,
                "loss_iteration_trace": loss_trace,
                "error": f"failed to load incumbent: {type(exc).__name__}: {exc}",
            }
        if model.grid_buy_kw[0].value is None:
            return {
                "status": "SOLVER_LIMIT_NO_INCUMBENT",
                "model_version": MODEL_VERSION,
                "case_sha256": case_hash,
                "case_hash_algorithm": CASE_HASH_ALGORITHM,
                "solver": solver_record,
                "loss_iteration_trace": loss_trace,
                "error": "solver reported a solution but no variable values were loaded",
            }

        binary_schedule = _capture_binary_schedule(model)
        binary_signature = _binary_signature(binary_schedule)
        if (
            iteration >= 1
            and frozen_binary_schedule is None
            and previous_binary_signature is not None
            and binary_signature != previous_binary_signature
        ):
            frozen_binary_schedule = binary_schedule
            frozen_from_iteration = iteration
            selection_certificate = {
                "iteration": iteration,
                "termination_condition": termination_text,
                "incumbent_objective": incumbent,
                "best_bound": best_bound,
                "mip_gap": relative_gap,
                "scope": "full MILP at the iteration's fixed-loss vector",
            }
        previous_binary_signature = binary_signature

        extraction_started = time.perf_counter()
        solution = _extract_solution(model, context, case)
        residuals = constraint_residuals(model)
        extraction_seconds = time.perf_counter() - extraction_started
        total_extraction_seconds += extraction_seconds
        solver_record["extraction_and_validation_seconds"] = extraction_seconds

        used_current_sq = fixed_current_sq or {line: [0.0] * periods for line in lines}
        ac_current_sq = solution["ac_validation"]["current_sq_by_line_pu"]
        current_residual = max(
            abs(float(ac_current_sq[line][t]) - float(used_current_sq[line][t]))
            for line in lines for t in range(periods)
        )
        active_grid_residual = float(solution["metrics"]["max_grid_plan_ac_power_mismatch_kw"])
        reactive_grid_residual = float(solution["metrics"]["max_grid_plan_ac_reactive_mismatch_kvar"])
        numerical_ok = (
            residuals["max_constraint_violation"] <= 1e-6
            and residuals["max_variable_bound_violation"] <= 1e-6
            and residuals["max_integrality_violation"] <= 1e-6
        )
        loss_closed = (
            current_residual <= current_sq_tolerance_pu
            and active_grid_residual <= grid_power_tolerance_kw
            and reactive_grid_residual <= grid_power_tolerance_kw
        )
        ac_passed = bool(solution["ac_validation"]["passed"])
        if termination == TerminationCondition.optimal:
            solver_status = (
                "OPTIMAL" if relative_gap is not None and relative_gap <= 1e-9
                else "OPTIMAL_WITHIN_GAP"
            )
        else:
            solver_status = "FEASIBLE_WITH_GAP"

        trace_record = {
            "iteration": iteration,
            "fixed_losses_applied": fixed_current_sq is not None,
            "discrete_schedule_frozen": solver_record["discrete_schedule_frozen"],
            "solver_status": solver_status,
            "termination_condition": termination_text,
            "objective_value": solution.get("optimization", {}).get("scalarized_value", solution["metrics"]["objective_yuan"]),
            "economic_cost_yuan": solution["metrics"]["multiobjective"]["economic_cost_yuan"],
            "voltage_deviation_pu2h": solution["metrics"]["multiobjective"]["voltage_deviation_pu2h"],
            "curtailment_kwh": solution["metrics"]["multiobjective"]["curtailment_kwh"],
            "best_bound": best_bound,
            "mip_gap": relative_gap,
            "ac_passed": ac_passed,
            "current_sq_residual_pu": current_residual,
            "active_grid_mismatch_kw": active_grid_residual,
            "reactive_grid_mismatch_kvar": reactive_grid_residual,
            "numerical_residual": residuals["max_constraint_violation"],
            "solve_seconds": solve_seconds,
        }
        loss_trace.append(trace_record)

        candidate = {
            "status": solver_status,
            "model_version": MODEL_VERSION,
            "case_sha256": case_hash,
            "case_hash_algorithm": CASE_HASH_ALGORITHM,
            "input_validation": context["validation"],
            "solver": solver_record,
            "residuals": residuals,
            **solution,
            "_loss_trace_index": len(loss_trace) - 1,
            "_fixed_current_sq_for_verification": {line: list(values) for line, values in used_current_sq.items()},
            "_binary_schedule_for_verification": binary_schedule if solver_record["discrete_schedule_frozen"] else None,
        }
        score = (
            current_residual / current_sq_tolerance_pu
            + active_grid_residual / grid_power_tolerance_kw
            + reactive_grid_residual / grid_power_tolerance_kw
            + (0.0 if ac_passed else 1e9)
            + (0.0 if numerical_ok else 1e9)
        )
        if score < best_score:
            best_score = score
            best_candidate = candidate

        if not numerical_ok:
            candidate["status"] = "NUMERICAL_VALIDATION_FAILED"
            candidate["error"] = "MILP incumbent violates numerical acceptance tolerances"
            best_candidate = candidate
            break
        if ac_passed and loss_closed:
            best_candidate = candidate
            break

        update_weight = (
            1.0
            if iteration == 0 or frozen_binary_schedule is not None
            else float(loss_update_damping)
        )
        fixed_current_sq = {
            line: [
                (1.0 - update_weight) * float(used_current_sq[line][t])
                + update_weight * float(ac_current_sq[line][t])
                for t in range(periods)
            ]
            for line in lines
        }
        last_failure = {
            "status": "VALIDATION_FAILED" if not ac_passed else "LOSS_VALIDATION_FAILED",
            "error": (
                "independent AC limits failed"
                if not ac_passed
                else "planned exchange and AC losses did not converge within the iteration limit"
            ),
        }

    if best_candidate is None:
        return {
            "status": (last_failure or {}).get("status", "LOSS_VALIDATION_FAILED"),
            "model_version": MODEL_VERSION,
            "case_sha256": case_hash,
            "case_hash_algorithm": CASE_HASH_ALGORITHM,
            "input_validation": validation,
            "loss_iteration_trace": loss_trace,
            "error": (last_failure or {}).get("error", "no validated incumbent was produced"),
        }

    selected_trace_index = int(best_candidate.pop("_loss_trace_index", len(loss_trace) - 1))
    selected_fixed_current_sq = best_candidate.pop("_fixed_current_sq_for_verification", None)
    selected_binary_schedule = best_candidate.pop("_binary_schedule_for_verification", None)
    final_trace = loss_trace[selected_trace_index] if loss_trace else {}
    numerical_final_ok = bool(
        best_candidate["residuals"]["max_constraint_violation"] <= 1e-6
        and best_candidate["residuals"]["max_variable_bound_violation"] <= 1e-6
        and best_candidate["residuals"]["max_integrality_violation"] <= 1e-6
    )
    loss_match_ok = bool(
        final_trace.get("current_sq_residual_pu", float("inf")) <= current_sq_tolerance_pu
        and final_trace.get("active_grid_mismatch_kw", float("inf")) <= grid_power_tolerance_kw
        and final_trace.get("reactive_grid_mismatch_kvar", float("inf")) <= grid_power_tolerance_kw
    )
    converged = bool(
        best_candidate["ac_validation"]["passed"]
        and numerical_final_ok
        and (loss_match_ok if require_loss_closure else True)
    )
    if not converged and best_candidate["status"] not in ("NUMERICAL_VALIDATION_FAILED",):
        best_candidate["status"] = (last_failure or {}).get(
            "status",
            "VALIDATION_FAILED" if not best_candidate["ac_validation"]["passed"] else "LOSS_VALIDATION_FAILED",
        )
        best_candidate["error"] = (last_failure or {}).get(
            "error", "AC-loss closure was not achieved"
        )
    elif converged and best_candidate["solver"].get("discrete_schedule_frozen"):
        best_candidate["status"] = "AC_FEASIBLE_FIXED_COMMITMENT"
    if computation_mode == "quick" and converged:
        best_candidate["status"] = "PRELIMINARY_AC_FEASIBLE"

    best_candidate["loss_closure"] = {
        "converged": converged,
        "method": "MILP -> independent AC BFS -> fixed |I|^2 loss feedback",
        "total_solves": len(loss_trace),
        "correction_iterations": max(0, len(loss_trace) - 1),
        "max_corrections": max_loss_iterations,
        "current_sq_tolerance_pu": float(current_sq_tolerance_pu),
        "grid_power_tolerance_kw_or_kvar": float(grid_power_tolerance_kw),
        "loss_update_damping": float(loss_update_damping),
        "selected_iteration": selected_trace_index,
        "final_current_sq_residual_pu": final_trace.get("current_sq_residual_pu"),
        "final_active_grid_mismatch_kw": final_trace.get("active_grid_mismatch_kw"),
        "final_reactive_grid_mismatch_kvar": final_trace.get("reactive_grid_mismatch_kvar"),
        "certificate_scope": (
            "the final LP is globally optimal conditional on the frozen discrete schedule; the selection MILP certificate is reported separately"
            if best_candidate["solver"].get("discrete_schedule_frozen")
            else "epsilon-global optimality applies only to the final fixed-loss MILP"
        )
        + "; AC BFS is a feasibility check, not an AC-OPF global certificate",
    }
    best_candidate["loss_iteration_trace"] = loss_trace
    best_candidate["commitment_stabilization"] = {
        "applied": frozen_from_iteration is not None,
        "frozen_from_iteration": frozen_from_iteration,
        "selection_certificate": selection_certificate,
        "final_certificate_scope": (
            "global LP optimum conditional on the frozen discrete schedule"
            if best_candidate["solver"].get("discrete_schedule_frozen")
            else "full fixed-loss MILP"
        ),
    }
    milp_verification: dict[str, Any] = {
        "required": verification_level == "full",
        "passed": None if verification_level != "full" else False,
        "status": "NOT_REQUESTED" if verification_level != "full" else "PENDING",
    }
    if verification_level == "full" and converged:
        milp_verification = _independent_milp_verification(
            case,
            selected_fixed_current_sq,
            float(best_candidate.get("optimization", {}).get("scalarized_value", best_candidate["metrics"]["objective_yuan"])),
            time_limit_s=min(max(15.0, float(time_limit_s) * 0.5), 120.0),
            mip_gap=float(mip_gap),
            binary_schedule=selected_binary_schedule,
            tee=tee,
            objective_config=objective_config,
            fixed_electrolyzer_power_kw=fixed_electrolyzer_power_kw,
            objective_mode=objective_mode,
            epsilon_curtailment_kwh=epsilon_curtailment_kwh,
            epsilon_voltage_deviation_pu2h=epsilon_voltage_deviation_pu2h,
        )
        if not milp_verification.get("passed"):
            best_candidate["status"] = "MILP_VERIFICATION_FAILED"
            best_candidate["error"] = "independent MILP rebuild/replay did not reproduce the selected fixed-loss certificate within tolerance"
    elif verification_level == "full":
        milp_verification = {
            "required": True,
            "passed": False,
            "status": "SKIPPED_PRIMARY_VALIDATION_FAILED",
            "error": "independent MILP verification was skipped because the primary plan did not pass AC/numerical acceptance",
        }
    best_candidate["milp_verification"] = milp_verification
    best_candidate["computation_audit"] = {
        "mode": computation_mode,
        "primary_milp_solves": len(loss_trace),
        "loss_closure_required": bool(require_loss_closure),
        "loss_closure_passed": bool(converged and (loss_match_ok or not require_loss_closure)),
        "independent_milp_verification_required": verification_level == "full",
        "independent_milp_verification_passed": milp_verification.get("passed"),
        "model_version": MODEL_VERSION,
        "case_sha256": case_hash,
        "objective_mode": objective_mode,
        "epsilon_curtailment_kwh": epsilon_curtailment_kwh,
        "epsilon_voltage_deviation_pu2h": epsilon_voltage_deviation_pu2h,
        "electrolyzer_schedule_fixed": fixed_electrolyzer_power_kw is not None,
    }

    best_candidate["solver"]["total_build_seconds"] = total_build_seconds
    best_candidate["solver"]["total_solve_seconds"] = total_solve_seconds
    best_candidate["solver"]["total_extraction_and_validation_seconds"] = total_extraction_seconds
    best_candidate["solver"]["total_seconds"] = time.perf_counter() - started
    return best_candidate


def solver_self_test() -> dict[str, Any]:
    """Solve a known two-variable MILP; module presence alone is insufficient."""

    model = pyo.ConcreteModel()
    model.x = pyo.Var(domain=pyo.Binary)
    model.y = pyo.Var(domain=pyo.NonNegativeReals)
    model.constraint = pyo.Constraint(expr=2 * model.x + model.y >= 3)
    model.objective = pyo.Objective(expr=model.x + 2 * model.y)
    solver = pyo.SolverFactory("highs")
    if not solver.available(exception_flag=False):
        return {"ok": False, "error": "HiGHS is unavailable"}
    # HiGHS uses a process-global scheduler.  Every solve in this service uses
    # one thread so health checks and production runs cannot initialise it with
    # conflicting thread counts.
    solver.options["threads"] = 1
    solver.options["random_seed"] = 0
    results = solver.solve(model)
    objective = _value(model.objective)
    ok = results.solver.termination_condition == TerminationCondition.optimal and abs(objective - 3.0) <= 1e-8
    return {
        "ok": ok,
        "solver": "HiGHS",
        "solver_version": highspy.Highs().version(),
        "pyomo_version": importlib.metadata.version("pyomo"),
        "termination_condition": str(results.solver.termination_condition),
        "known_objective": 3.0,
        "computed_objective": objective,
    }
