"""Default IEEE 33-bus study case and semantic input validation.

The feeder impedances and constant-power loads are the widely used Baran-Wu
IEEE 33-bus radial test feeder (12.66 kV, 100 MVA base).  The feeder does not
define time series, DER placement, prices, or thermal ratings; those fields are
explicitly labelled as study assumptions in the returned scenario.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import math
from typing import Any


BUS_LOADS_KW_KVAR = [
    (1, 0, 0),
    (2, 100, 60),
    (3, 90, 40),
    (4, 120, 80),
    (5, 60, 30),
    (6, 60, 20),
    (7, 200, 100),
    (8, 200, 100),
    (9, 60, 20),
    (10, 60, 20),
    (11, 45, 30),
    (12, 60, 35),
    (13, 60, 35),
    (14, 120, 80),
    (15, 60, 10),
    (16, 60, 20),
    (17, 60, 20),
    (18, 90, 40),
    (19, 90, 40),
    (20, 90, 40),
    (21, 90, 40),
    (22, 90, 40),
    (23, 90, 50),
    (24, 420, 200),
    (25, 420, 200),
    (26, 60, 25),
    (27, 60, 25),
    (28, 60, 20),
    (29, 120, 70),
    (30, 200, 600),
    (31, 150, 70),
    (32, 210, 100),
    (33, 60, 40),
]


# from, to, resistance (ohm), reactance (ohm), assumed thermal rating (MVA)
BRANCHES = [
    (1, 2, 0.0922, 0.0470, 8.0),
    (2, 3, 0.4930, 0.2511, 7.0),
    (3, 4, 0.3660, 0.1864, 6.0),
    (4, 5, 0.3811, 0.1941, 5.5),
    (5, 6, 0.8190, 0.7070, 5.0),
    (6, 7, 0.1872, 0.6188, 3.5),
    (7, 8, 1.7114, 1.2351, 3.5),
    (8, 9, 1.0300, 0.7400, 3.5),
    (9, 10, 1.0440, 0.7400, 3.5),
    (10, 11, 0.1966, 0.0650, 3.5),
    (11, 12, 0.3744, 0.1238, 3.5),
    (12, 13, 1.4680, 1.1550, 3.5),
    (13, 14, 0.5416, 0.7129, 3.5),
    (14, 15, 0.5910, 0.5260, 3.5),
    (15, 16, 0.7463, 0.5450, 3.5),
    (16, 17, 1.2890, 1.7210, 3.5),
    (17, 18, 0.7320, 0.5740, 3.5),
    (2, 19, 0.1640, 0.1565, 2.0),
    (19, 20, 1.5042, 1.3554, 2.0),
    (20, 21, 0.4095, 0.4784, 2.0),
    (21, 22, 0.7089, 0.9373, 2.0),
    (3, 23, 0.4512, 0.3083, 3.5),
    (23, 24, 0.8980, 0.7091, 3.5),
    (24, 25, 0.8960, 0.7011, 3.5),
    (6, 26, 0.2030, 0.1034, 4.0),
    (26, 27, 0.2842, 0.1447, 4.0),
    (27, 28, 1.0590, 0.9337, 4.0),
    (28, 29, 0.8042, 0.7006, 4.0),
    (29, 30, 0.5075, 0.2585, 4.0),
    (30, 31, 0.9744, 0.9630, 3.5),
    (31, 32, 0.3105, 0.3619, 3.5),
    (32, 33, 0.3410, 0.5302, 3.5),
]


LOAD_MULTIPLIER = [
    0.68, 0.64, 0.62, 0.61, 0.63, 0.70, 0.79, 0.88,
    0.93, 0.96, 0.98, 0.96, 0.92, 0.90, 0.91, 0.95,
    1.02, 1.08, 1.06, 1.01, 0.94, 0.86, 0.78, 0.72,
]

WIND_KW = [
    820, 780, 760, 720, 680, 650, 610, 590,
    620, 700, 760, 820, 900, 980, 1050, 1120,
    1180, 1240, 1200, 1130, 1040, 960, 900, 850,
]

PV_KW = [
    0, 0, 0, 0, 0, 20, 140, 420,
    800, 1200, 1500, 1720, 1800, 1750, 1500, 1120,
    700, 300, 60, 0, 0, 0, 0, 0,
]

BUY_PRICE = [
    0.38, 0.38, 0.38, 0.38, 0.38, 0.38,
    0.55, 0.55, 0.76, 0.76, 0.76, 0.62,
    0.62, 0.62, 0.62, 0.62, 1.05, 1.05,
    1.05, 1.05, 1.05, 0.72, 0.72, 0.48,
]

SELL_PRICE = [
    0.18, 0.18, 0.18, 0.18, 0.18, 0.18,
    0.20, 0.20, 0.25, 0.25, 0.25, 0.22,
    0.22, 0.22, 0.22, 0.22, 0.35, 0.35,
    0.35, 0.35, 0.35, 0.26, 0.26, 0.20,
]

STANDARD_RENEWABLE_SCALE = 1.30


HYDROGEN_DEMAND_KGPH = [
    8, 8, 8, 8, 8, 9, 10, 11,
    12, 13, 14, 14, 15, 15, 15, 16,
    16, 16, 15, 14, 13, 12, 10, 9,
]


def default_scenario() -> dict[str, Any]:
    """Return a fresh, JSON-serialisable 24-hour IEEE 33-bus case."""

    wind_profile = [value * STANDARD_RENEWABLE_SCALE for value in WIND_KW]
    pv_profile = [value * STANDARD_RENEWABLE_SCALE for value in PV_KW]

    def renewable_site(asset_id: str, kind: str, bus: int, share: float) -> dict[str, Any]:
        base_rating = 1400.0 if kind == "wind" else 1800.0
        profile = wind_profile if kind == "wind" else pv_profile
        return {
            "id": asset_id,
            "kind": kind,
            "bus": bus,
            "rated_kw": base_rating * STANDARD_RENEWABLE_SCALE * share,
            "available_kw": [value * share for value in profile],
            "om_yuan_per_kwh": 0.04 if kind == "wind" else 0.03,
        }

    def electrolyzer_train(
        asset_id: str,
        kind: str,
        bus: int,
        share: float,
        breakpoints: list[tuple[float, float]],
        *,
        ramp_kw_per_h: float,
        min_up: int,
        min_down: int,
        startup_cost: float,
        shutdown_cost: float,
        om_cost: float,
        ramp_cost: float,
    ) -> dict[str, Any]:
        rated_kw = breakpoints[-1][0] * share
        return {
            "id": asset_id,
            "kind": kind,
            "bus": bus,
            "breakpoints": [
                {"p_kw": power * share, "h2_kgph": hydrogen * share}
                for power, hydrogen in breakpoints
            ],
            "ramp_up_kw_per_h": ramp_kw_per_h * share,
            "ramp_down_kw_per_h": ramp_kw_per_h * share,
            "min_up_periods": min_up,
            "min_down_periods": min_down,
            "initial_on": 0,
            "initial_power_kw": 0.0,
            "initial_state_duration_periods": 24,
            "startup_ramp_limit_kw": rated_kw,
            "shutdown_ramp_limit_kw": rated_kw,
            "startup_cost_yuan": startup_cost * share,
            "shutdown_cost_yuan": shutdown_cost * share,
            "om_yuan_per_kwh": om_cost,
            "ramp_cost_yuan_per_kw": ramp_cost,
        }

    buses = [
        {
            "id": bus,
            "p_load_kw": p_kw,
            "q_load_kvar": q_kvar,
            "v_min_pu": 0.95,
            "v_max_pu": 1.05,
        }
        for bus, p_kw, q_kvar in BUS_LOADS_KW_KVAR
    ]
    branches = [
        {
            "id": f"L{idx:02d}",
            "from_bus": from_bus,
            "to_bus": to_bus,
            "r_ohm": resistance,
            "x_ohm": reactance,
            "s_max_mva": rating,
        }
        for idx, (from_bus, to_bus, resistance, reactance, rating)
        in enumerate(BRANCHES, start=1)
    ]

    case = {
        "schema_version": "1.0",
        "name": "IEEE 33-bus distributed wind-PV-ALK-PEM day-ahead case",
        "description": (
            "IEEE 33-bus feeder impedance/load data with a transparent high-renewable "
            "research calibration for wind/PV profiles, plus explicit assumptions "
            "for device placement, tariffs, hydrogen demand, and branch ratings."
        ),
        "provenance": {
            "network": "Baran-Wu IEEE 33-bus radial distribution test feeder",
            "standard_fields": ["topology", "r_ohm", "x_ohm", "base bus loads"],
            "study_assumptions": [
                "24-hour load multipliers",
                "wind/PV profiles and placement",
                "added IEEE 33-bus study sites WT-09/12/15 and PV-10/11/16 use the existing 546 kW wind and 585 kW PV reference configurations",
                (
                    "device-placement calibration: PEM-24 is connected at Bus 24 and the "
                    "aggregate hydrogen storage/compressor is connected at Bus 29; this "
                    "is an electrical study assumption, not a visual-only offset"
                ),
                "standard renewable calibration factor = 1.30 for absorption-pressure studies",
                "thermal ratings",
                "tariffs",
                "ALK/PEM and hydrogen storage parameters",
            ],
        },
        "base": {
            "s_base_mva": 100.0,
            "v_base_kv": 12.66,
            "slack_bus": 1,
        },
        "time": {
            "start": "2026-04-10T00:00:00+08:00",
            "step_hours": 1.0,
            "periods": 24,
            "labels": [f"{hour:02d}:00" for hour in range(24)],
        },
        "buses": buses,
        "branches": branches,
        "load_multiplier": list(LOAD_MULTIPLIER),
        "renewables": [
            renewable_site("WT-14", "wind", 14, 0.30),
            renewable_site("WT-18", "wind", 18, 0.40),
            renewable_site("WT-32", "wind", 32, 0.30),
            renewable_site("PV-06", "pv", 6, 0.25),
            renewable_site("PV-25", "pv", 25, 0.45),
            renewable_site("PV-31", "pv", 31, 0.30),
            renewable_site("WT-09", "wind", 9, 0.30),
            renewable_site("WT-12", "wind", 12, 0.30),
            renewable_site("WT-15", "wind", 15, 0.30),
            renewable_site("PV-10", "pv", 10, 0.25),
            renewable_site("PV-11", "pv", 11, 0.25),
            renewable_site("PV-16", "pv", 16, 0.25),
        ],
        "electrolyzers": [
            electrolyzer_train(
                "ALK-22", "ALK", 22, 0.45,
                [(180.0, 3.60), (300.0, 6.30), (450.0, 9.80), (650.0, 14.60), (900.0, 20.00)],
                ramp_kw_per_h=300.0, min_up=4, min_down=3,
                startup_cost=80.0, shutdown_cost=20.0, om_cost=0.020, ramp_cost=0.010,
            ),
            electrolyzer_train(
                "ALK-30", "ALK", 30, 0.55,
                [(180.0, 3.60), (300.0, 6.30), (450.0, 9.80), (650.0, 14.60), (900.0, 20.00)],
                ramp_kw_per_h=300.0, min_up=4, min_down=3,
                startup_cost=80.0, shutdown_cost=20.0, om_cost=0.020, ramp_cost=0.010,
            ),
            electrolyzer_train(
                "PEM-24", "PEM", 24, 0.40,
                [(60.0, 1.05), (120.0, 2.25), (240.0, 4.80), (400.0, 8.25), (600.0, 12.50)],
                ramp_kw_per_h=600.0, min_up=1, min_down=1,
                startup_cost=25.0, shutdown_cost=8.0, om_cost=0.025, ramp_cost=0.015,
            ),
            electrolyzer_train(
                "PEM-33", "PEM", 33, 0.60,
                [(60.0, 1.05), (120.0, 2.25), (240.0, 4.80), (400.0, 8.25), (600.0, 12.50)],
                ramp_kw_per_h=600.0, min_up=1, min_down=1,
                startup_cost=25.0, shutdown_cost=8.0, om_cost=0.025, ramp_cost=0.015,
            ),
        ],
        "hydrogen": {
            "storage_bus": 29,
            "storage_units": 3,
            "demand_kgph": list(HYDROGEN_DEMAND_KGPH),
            "storage_min_kg": 50.0,
            "storage_max_kg": 420.0,
            "storage_initial_kg": 180.0,
            "storage_terminal_min_kg": 180.0,
            "charge_max_kgph": 35.0,
            "discharge_max_kgph": 35.0,
            "charge_efficiency": 0.990,
            "discharge_efficiency": 0.995,
            "hourly_loss_fraction": 0.0001,
            "compressor_charge_kwh_per_kg": 2.20,
            "compressor_discharge_kwh_per_kg": 0.10,
            "shortage_penalty_yuan_per_kg": 120.0,
            "vent_penalty_yuan_per_kg": 25.0,
        },
        "grid": {
            "buy_price_yuan_per_kwh": list(BUY_PRICE),
            "sell_price_yuan_per_kwh": list(SELL_PRICE),
            "import_limit_kw": 8000.0,
            "export_limit_kw": 2000.0,
            "reactive_limit_kvar": 5000.0,
        },
        "objective": {
            "curtailment_penalty_yuan_per_kwh": 0.30,
            "voltage_deviation_penalty_yuan_per_pu2h": 35.0,
        },
        "model": {
            "slack_voltage_pu": 1.040,
            "planning_v_min_pu": 0.958,
            "planning_v_max_pu": 1.048,
            "validation_v_min_pu": 0.950,
            "validation_v_max_pu": 1.050,
            "thermal_polygon_sides": 16,
        },
    }
    return deepcopy(case)


def validate_scenario(case: Any) -> dict[str, list[dict[str, str]]]:
    """Perform strict semantic validation without silently repairing input."""

    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def error(code: str, path: str, message: str) -> None:
        errors.append({"code": code, "path": path, "message": message})

    def warning(code: str, path: str, message: str) -> None:
        warnings.append({"code": code, "path": path, "message": message})

    def is_number(value: Any) -> bool:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(float(value))
        except (OverflowError, TypeError, ValueError):
            return False

    def is_integer(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    def clock_minutes(value: Any) -> int | None:
        if (
            not isinstance(value, str)
            or len(value) != 5
            or value[2] != ":"
            or not value[:2].isdigit()
            or not value[3:].isdigit()
        ):
            return None
        hour = int(value[:2])
        minute = int(value[3:])
        if hour > 23 or minute > 59:
            return None
        return 60 * hour + minute

    if not isinstance(case, dict):
        error("E_CASE_TYPE", "$", "scenario must be a JSON object")
        return {"errors": errors, "warnings": warnings}

    if "provenance" in case and not isinstance(case["provenance"], dict):
        error("E_PROVENANCE_TYPE", "provenance", "provenance must be a JSON object")

    required = [
        "base", "time", "buses", "branches", "load_multiplier",
        "renewables", "electrolyzers", "hydrogen", "grid", "objective", "model",
    ]
    for key in required:
        if key not in case:
            error("E_REQUIRED", key, "required field is missing")
    if errors:
        return {"errors": errors, "warnings": warnings}

    object_fields = ("base", "time", "hydrogen", "grid", "objective", "model")
    array_fields = ("buses", "branches", "load_multiplier", "renewables", "electrolyzers")
    for key in object_fields:
        if not isinstance(case[key], dict):
            error("E_CONTAINER_TYPE", key, "field must be a JSON object")
    for key in array_fields:
        if not isinstance(case[key], list):
            error("E_CONTAINER_TYPE", key, "field must be a JSON array")
    if errors:
        return {"errors": errors, "warnings": warnings}

    for collection in ("buses", "branches", "renewables", "electrolyzers"):
        for idx, item in enumerate(case[collection]):
            if not isinstance(item, dict):
                error("E_ITEM_TYPE", f"{collection}[{idx}]", "array item must be a JSON object")
    if errors:
        return {"errors": errors, "warnings": warnings}

    for idx, electrolyzer in enumerate(case["electrolyzers"]):
        points = electrolyzer.get("breakpoints")
        if isinstance(points, list):
            for point_idx, point in enumerate(points):
                if not isinstance(point, dict):
                    error(
                        "E_ITEM_TYPE",
                        f"electrolyzers[{idx}].breakpoints[{point_idx}]",
                        "breakpoint must be a JSON object",
                    )
    if errors:
        return {"errors": errors, "warnings": warnings}

    raw_periods = case["time"].get("periods")
    if not is_integer(raw_periods):
        error("E_TIME", "time.periods", "periods must be a non-boolean integer")
        return {"errors": errors, "warnings": warnings}
    periods = raw_periods
    if periods <= 0 or periods > 672:
        error("E_PERIODS", "time.periods", "periods must be in 1..672")

    raw_step_hours = case["time"].get("step_hours")
    step_hours: float | None = None
    if not is_number(raw_step_hours):
        error(
            "E_STEP",
            "time.step_hours",
            "step_hours must be a finite, non-boolean number",
        )
    elif float(raw_step_hours) <= 0.0:
        error("E_STEP", "time.step_hours", "step_hours must be positive")
    else:
        step_hours = float(raw_step_hours)

    labels = case["time"].get("labels")
    parsed_label_minutes: list[int] = []
    labels_valid = periods > 0 and isinstance(labels, list) and len(labels) == periods
    if not labels_valid:
        error("E_LABELS", "time.labels", f"expected exactly {periods} HH:MM labels")
    else:
        for index, label in enumerate(labels):
            minutes = clock_minutes(label)
            if minutes is None:
                labels_valid = False
                error(
                    "E_TIME_LABEL",
                    f"time.labels[{index}]",
                    "time labels must use strict zero-padded HH:MM format",
                )
            else:
                parsed_label_minutes.append(minutes)
        if labels_valid and len(set(labels)) != len(labels):
            labels_valid = False
            error("E_TIME_LABEL_DUPLICATE", "time.labels", "time labels must be unique")

    start_minutes: int | None = None
    start = case["time"].get("start")
    if not isinstance(start, str):
        error("E_TIME_START", "time.start", "start must be an ISO-8601 string")
    else:
        try:
            parsed_start = datetime.fromisoformat(start)
        except ValueError:
            error("E_TIME_START", "time.start", "start must be a valid ISO-8601 datetime")
        else:
            if parsed_start.second != 0 or parsed_start.microsecond != 0:
                error(
                    "E_TIME_START",
                    "time.start",
                    "start must align to the minute-resolution label grid",
                )
            else:
                start_minutes = 60 * parsed_start.hour + parsed_start.minute

    if labels_valid and step_hours is not None:
        step_minutes_float = step_hours * 60.0
        if not math.isfinite(step_minutes_float) or not math.isclose(
            step_minutes_float,
            round(step_minutes_float) if math.isfinite(step_minutes_float) else 0,
            abs_tol=1e-9,
        ):
            error(
                "E_TIME_GRID",
                "time.step_hours",
                "step_hours must map exactly to whole minutes for HH:MM labels",
            )
        else:
            step_minutes = int(round(step_minutes_float))
            origin = start_minutes if start_minutes is not None else parsed_label_minutes[0]
            for index, actual in enumerate(parsed_label_minutes):
                expected = (origin + index * step_minutes) % 1440
                if actual != expected:
                    error(
                        "E_TIME_GRID",
                        f"time.labels[{index}]",
                        "time labels are inconsistent with time.start and time.step_hours",
                    )
                    break
    for field in ("s_base_mva", "v_base_kv"):
        value = case["base"].get(field)
        if not is_number(value) or value <= 0:
            error("E_BASE", f"base.{field}", "base value must be positive")

    def check_series(path: str, values: Any, nonnegative: bool = False) -> None:
        if not isinstance(values, list) or len(values) != periods:
            error("E_SERIES_LENGTH", path, f"expected exactly {periods} values")
            return
        for idx, value in enumerate(values):
            if not is_number(value):
                error("E_NUMBER", f"{path}[{idx}]", "value must be numeric")
            elif nonnegative and value < 0:
                error("E_NEGATIVE", f"{path}[{idx}]", "value must be nonnegative")

    check_series("load_multiplier", case["load_multiplier"], nonnegative=True)
    bus_ids: list[int] = []
    for index, bus in enumerate(case["buses"]):
        bus_id = bus.get("id")
        if not is_integer(bus_id):
            error(
                "E_BUS_ID",
                f"buses[{index}].id",
                "bus id must be a non-boolean integer",
            )
        else:
            bus_ids.append(bus_id)
    if len(bus_ids) != len(set(bus_ids)):
        error("E_BUS_DUPLICATE", "buses", "bus ids must be unique")
    bus_set = set(bus_ids)
    slack = case["base"].get("slack_bus")
    if not is_integer(slack):
        error("E_SLACK", "base.slack_bus", "slack bus must be a non-boolean integer")
        slack = None
    elif slack not in bus_set:
        error("E_SLACK", "base.slack_bus", "slack bus must exist")
    for idx, bus in enumerate(case["buses"]):
        for field in ("p_load_kw", "q_load_kvar"):
            value = bus.get(field)
            if not is_number(value) or value < 0:
                error("E_LOAD", f"buses[{idx}].{field}", "load must be nonnegative")
        v_min = bus.get("v_min_pu")
        v_max = bus.get("v_max_pu")
        if not is_number(v_min) or not is_number(v_max) or not (0 < v_min < v_max):
            error("E_VOLTAGE_BOUNDS", f"buses[{idx}]", "v_min_pu must be below v_max_pu")

    incoming: dict[int, int] = {bus: 0 for bus in bus_set}
    adjacency: dict[int, list[int]] = {bus: [] for bus in bus_set}
    branch_ids: set[str] = set()
    undirected_branch_endpoints: set[tuple[int, int]] = set()
    for idx, branch in enumerate(case["branches"]):
        path = f"branches[{idx}]"
        branch_id = branch.get("id")
        if not isinstance(branch_id, str) or not branch_id.strip():
            error("E_BRANCH_ID", f"{path}.id", "branch id must be a nonempty string")
        elif branch_id in branch_ids:
            error("E_BRANCH_ID", f"{path}.id", "branch id must be unique")
        else:
            branch_ids.add(branch_id)
        from_bus, to_bus = branch.get("from_bus"), branch.get("to_bus")
        if not is_integer(from_bus) or not is_integer(to_bus):
            error(
                "E_BRANCH_BUS_TYPE",
                path,
                "branch endpoints must be non-boolean integer bus ids",
            )
            continue
        if from_bus not in bus_set or to_bus not in bus_set:
            error("E_BRANCH_BUS", path, "branch endpoint does not exist")
            continue
        if from_bus == to_bus:
            error("E_BRANCH_SELF_LOOP", path, "a branch cannot connect a bus to itself")
            continue
        endpoint_key = tuple(sorted((from_bus, to_bus)))
        if endpoint_key in undirected_branch_endpoints:
            error(
                "E_BRANCH_DUPLICATE",
                path,
                "only one physical branch may connect the same pair of buses",
            )
        else:
            undirected_branch_endpoints.add(endpoint_key)
        incoming[to_bus] += 1
        adjacency[from_bus].append(to_bus)
        for field in ("r_ohm", "x_ohm", "s_max_mva"):
            value = branch.get(field)
            if not is_number(value) or value <= 0:
                error("E_BRANCH_VALUE", f"{path}.{field}", "value must be positive")
    if len(case["branches"]) != max(0, len(bus_ids) - 1):
        error("E_NOT_RADIAL", "branches", "a radial feeder requires |B|-1 branches")
    for bus in bus_ids:
        expected = 0 if bus == slack else 1
        if incoming.get(bus, 0) != expected:
            error("E_PARENT_COUNT", f"bus[{bus}]", f"expected {expected} incoming branches")

    if slack in adjacency:
        reached: set[int] = set()
        stack = [slack]
        while stack:
            node = stack.pop()
            if node in reached:
                continue
            reached.add(node)
            stack.extend(adjacency.get(node, []))
        if reached != bus_set:
            error("E_DISCONNECTED", "branches", "all buses must be reachable from the slack bus")

    # Text identifiers share one global namespace in API results and exports;
    # a device id must therefore not collide with either another device or a
    # branch id.
    asset_ids: set[str] = set(branch_ids)
    for idx, renewable in enumerate(case["renewables"]):
        path = f"renewables[{idx}]"
        asset_id = renewable.get("id")
        if not isinstance(asset_id, str) or not asset_id.strip():
            error("E_ASSET_ID", f"{path}.id", "asset id must be a nonempty string")
        elif asset_id in asset_ids:
            error("E_ASSET_ID", f"{path}.id", "asset id must be globally unique")
        else:
            asset_ids.add(asset_id)
        asset_bus = renewable.get("bus")
        if not is_integer(asset_bus):
            error(
                "E_ASSET_BUS",
                f"{path}.bus",
                "renewable bus must be a non-boolean integer",
            )
        elif asset_bus not in bus_set:
            error("E_ASSET_BUS", f"{path}.bus", "renewable bus does not exist")
        kind = renewable.get("kind")
        if not isinstance(kind, str) or kind not in {"wind", "pv"}:
            error("E_RENEWABLE_KIND", f"{path}.kind", "kind must be wind or pv")
        check_series(f"{path}.available_kw", renewable.get("available_kw"), nonnegative=True)
        rated = renewable.get("rated_kw", 0)
        if not is_number(rated) or rated <= 0:
            error("E_RATING", f"{path}.rated_kw", "rated power must be positive")
        elif isinstance(renewable.get("available_kw"), list):
            if any(value > rated + 1e-9 for value in renewable["available_kw"] if is_number(value)):
                error("E_AVAILABLE_OVER_RATED", f"{path}.available_kw", "available power exceeds rating")
        om_cost = renewable.get("om_yuan_per_kwh", 0.0)
        if not is_number(om_cost) or om_cost < 0:
            error("E_ASSET_COST", f"{path}.om_yuan_per_kwh", "O&M cost must be nonnegative")

    for idx, electrolyzer in enumerate(case["electrolyzers"]):
        path = f"electrolyzers[{idx}]"
        asset_id = electrolyzer.get("id")
        if not isinstance(asset_id, str) or not asset_id.strip():
            error("E_ASSET_ID", f"{path}.id", "asset id must be a nonempty string")
        elif asset_id in asset_ids:
            error("E_ASSET_ID", f"{path}.id", "asset id must be globally unique")
        else:
            asset_ids.add(asset_id)
        asset_bus = electrolyzer.get("bus")
        if not is_integer(asset_bus):
            error(
                "E_ASSET_BUS",
                f"{path}.bus",
                "electrolyzer bus must be a non-boolean integer",
            )
        elif asset_bus not in bus_set:
            error("E_ASSET_BUS", f"{path}.bus", "electrolyzer bus does not exist")
        kind = electrolyzer.get("kind")
        if not isinstance(kind, str) or kind not in {"ALK", "PEM"}:
            error("E_ELECTROLYZER_KIND", f"{path}.kind", "kind must be ALK or PEM")
        points = electrolyzer.get("breakpoints")
        if not isinstance(points, list) or len(points) < 2:
            error("E_CURVE", f"{path}.breakpoints", "at least two on-state breakpoints are required")
            continue
        p_values = [point.get("p_kw") for point in points]
        h_values = [point.get("h2_kgph") for point in points]
        if any(not is_number(value) for value in p_values + h_values):
            error("E_CURVE_NUMBER", f"{path}.breakpoints", "curve values must be numeric")
        elif any(value <= 0 for value in p_values) or any(value < 0 for value in h_values):
            error("E_CURVE_SIGN", f"{path}.breakpoints", "on-state power must be positive and hydrogen nonnegative")
        elif any(p_values[i] >= p_values[i + 1] for i in range(len(p_values) - 1)):
            error("E_CURVE_POWER", f"{path}.breakpoints", "power breakpoints must be strictly increasing")
        elif any(h_values[i] > h_values[i + 1] for i in range(len(h_values) - 1)):
            error("E_CURVE_H2", f"{path}.breakpoints", "hydrogen output must be nondecreasing")
        for field in ("min_up_periods", "min_down_periods"):
            value = electrolyzer.get(field)
            if not is_integer(value) or value < 1:
                error("E_MIN_TIME", f"{path}.{field}", "minimum time must be a positive integer")
        initial_on = electrolyzer.get("initial_on")
        initial_power = electrolyzer.get("initial_power_kw")
        initial_duration = electrolyzer.get("initial_state_duration_periods")
        if isinstance(initial_on, bool) or not isinstance(initial_on, int) or initial_on not in (0, 1):
            error("E_INITIAL_STATE", f"{path}.initial_on", "initial_on must be integer 0 or 1")
        if not isinstance(initial_duration, int) or isinstance(initial_duration, bool) or initial_duration < 0:
            error("E_INITIAL_DURATION", f"{path}.initial_state_duration_periods", "duration must be a nonnegative integer")
        if not is_number(initial_power) or initial_power < 0:
            error("E_INITIAL_POWER", f"{path}.initial_power_kw", "initial power must be nonnegative")
        elif p_values and all(is_number(value) for value in p_values):
            if initial_on == 0 and abs(float(initial_power)) > 1e-9:
                error("E_INITIAL_POWER", f"{path}.initial_power_kw", "an initially-off device must have zero power")
            if initial_on == 1 and not (p_values[0] <= initial_power <= p_values[-1]):
                error("E_INITIAL_POWER", f"{path}.initial_power_kw", "initially-on power must lie on the operating curve")
        numeric_positive = (
            "ramp_up_kw_per_h", "ramp_down_kw_per_h",
            "startup_ramp_limit_kw", "shutdown_ramp_limit_kw",
        )
        for field in numeric_positive:
            value = electrolyzer.get(field)
            if not is_number(value) or value < 0:
                error("E_DEVICE_LIMIT", f"{path}.{field}", "device limit must be nonnegative")
        if p_values and all(is_number(value) for value in p_values):
            for field in ("startup_ramp_limit_kw", "shutdown_ramp_limit_kw"):
                value = electrolyzer.get(field)
                if is_number(value) and value + 1e-9 < p_values[0]:
                    error("E_DEVICE_LIMIT", f"{path}.{field}", "event ramp limit must reach minimum stable power")
        for field in (
            "startup_cost_yuan", "shutdown_cost_yuan", "om_yuan_per_kwh", "ramp_cost_yuan_per_kw"
        ):
            value = electrolyzer.get(field, 0.0)
            if not is_number(value) or value < 0:
                error("E_ASSET_COST", f"{path}.{field}", "cost must be nonnegative")

    h2 = case["hydrogen"]
    storage_bus = h2.get("storage_bus")
    if not is_integer(storage_bus):
        error(
            "E_STORAGE_BUS",
            "hydrogen.storage_bus",
            "storage/compressor bus must be a non-boolean integer",
        )
    elif storage_bus not in bus_set:
        error("E_STORAGE_BUS", "hydrogen.storage_bus", "storage/compressor bus must exist")
    storage_units = h2.get("storage_units", 1)
    if (
        not is_integer(storage_units)
        or storage_units < 1
        or storage_units > 1000
    ):
        error(
            "E_STORAGE_UNITS",
            "hydrogen.storage_units",
            "storage_units must be an integer in 1..1000 when provided",
        )
    check_series("hydrogen.demand_kgph", h2.get("demand_kgph"), nonnegative=True)
    h_min = h2.get("storage_min_kg", 0)
    h_max = h2.get("storage_max_kg", 0)
    h_initial = h2.get("storage_initial_kg", -1)
    h_terminal = h2.get("storage_terminal_min_kg", -1)
    if not (is_number(h_min) and is_number(h_max) and h_min < h_max):
        error("E_STORAGE_BOUNDS", "hydrogen", "storage_min_kg must be below storage_max_kg")
    elif not is_number(h_initial) or not is_number(h_terminal):
        error("E_STORAGE_STATE", "hydrogen", "initial and terminal storage must be numeric")
    elif not (h_min <= h_initial <= h_max and h_min <= h_terminal <= h_max):
        error("E_STORAGE_STATE", "hydrogen", "initial and terminal storage must lie within bounds")
    for field in ("charge_efficiency", "discharge_efficiency"):
        value = h2.get(field)
        if not is_number(value) or not (0 < value <= 1):
            error("E_EFFICIENCY", f"hydrogen.{field}", "efficiency must be in (0, 1]")
    for field in ("charge_max_kgph", "discharge_max_kgph"):
        value = h2.get(field)
        if not is_number(value) or value < 0:
            error("E_STORAGE_RATE", f"hydrogen.{field}", "flow limit must be nonnegative")
    loss = h2.get("hourly_loss_fraction")
    if not is_number(loss) or not (0 <= loss < 1):
        error("E_STORAGE_LOSS", "hydrogen.hourly_loss_fraction", "hourly fractional loss must be in [0, 1)")
    for field in ("compressor_charge_kwh_per_kg", "compressor_discharge_kwh_per_kg"):
        value = h2.get(field)
        if not is_number(value) or value < 0:
            error("E_COMPRESSOR", f"hydrogen.{field}", "specific electricity must be nonnegative")
    for field in ("shortage_penalty_yuan_per_kg", "vent_penalty_yuan_per_kg"):
        value = h2.get(field)
        if not is_number(value) or value < 0:
            error("E_H2_COST", f"hydrogen.{field}", "penalty must be nonnegative")

    # A custom editor may legally colocate assets, because the scientific
    # model sums their electrical injections at the bus and keeps individual
    # unit-commitment states.  It can nevertheless make a direct-manipulation
    # topology ambiguous and is easy to do accidentally while dragging
    # devices. Keep imports backward compatible, but disclose the collision
    # and identify nearby electrically connected empty buses as authoring
    # options. Moving there is not electrically equivalent and always requires
    # a fresh solve. Hydrogen ``storage_units``
    # is deliberately represented as one aggregate inventory device here;
    # it must never create several independent tanks in the solver contract.
    occupancy: dict[int, list[tuple[str, str]]] = {bus: [] for bus in bus_set}
    for asset in case["renewables"]:
        bus = asset.get("bus")
        if is_integer(bus) and bus in bus_set:
            occupancy[bus].append((str(asset.get("id") or "?"), str(asset.get("kind") or "renewable")))
    for asset in case["electrolyzers"]:
        bus = asset.get("bus")
        if is_integer(bus) and bus in bus_set:
            occupancy[bus].append((str(asset.get("id") or "?"), str(asset.get("kind") or "electrolyzer")))
    if is_integer(storage_bus) and storage_bus in bus_set:
        occupancy[storage_bus].append(("H2-STORAGE", "storage"))

    undirected_adjacency: dict[int, list[int]] = {bus: [] for bus in bus_set}
    for branch in case["branches"]:
        left, right = branch.get("from_bus"), branch.get("to_bus")
        if (
            is_integer(left)
            and is_integer(right)
            and left in bus_set
            and right in bus_set
            and left != right
        ):
            undirected_adjacency[left].append(right)
            undirected_adjacency[right].append(left)
    empty_buses = {bus for bus, devices in occupancy.items() if not devices}

    def nearest_empty_buses(origin: int, maximum: int = 3) -> list[int]:
        queue: list[int] = [origin]
        distance = {origin: 0}
        candidates: list[tuple[int, int]] = []
        while queue:
            current = queue.pop(0)
            if current in empty_buses:
                candidates.append((distance[current], current))
            for neighbour in sorted(undirected_adjacency.get(current, [])):
                if neighbour not in distance:
                    distance[neighbour] = distance[current] + 1
                    queue.append(neighbour)
        return [bus for _, bus in sorted(candidates)[:maximum]]

    for bus, devices in sorted(occupancy.items()):
        if len(devices) <= 1:
            continue
        device_text = ", ".join(f"{asset_id} ({kind})" for asset_id, kind in devices)
        recommendations = nearest_empty_buses(bus)
        recommendation_text = (
            ", ".join(f"Bus {candidate}" for candidate in recommendations)
            if recommendations
            else "none"
        )
        warning(
            "W_DEVICE_COLOCATION",
            f"bus[{bus}].devices",
            (
                f"Bus {bus} hosts multiple primary devices: {device_text}. "
                "The solver sums electrical injections by bus; storage_units is one "
                "aggregate inventory. For an unambiguous one-symbol-per-bus editor, "
                f"nearby unoccupied connected buses are: {recommendation_text}. "
                "Moving a device changes feeder physics and requires a new optimization; "
                "these buses are not electrically equivalent recommendations."
            ),
        )

    grid = case["grid"]
    check_series("grid.buy_price_yuan_per_kwh", grid.get("buy_price_yuan_per_kwh"))
    check_series("grid.sell_price_yuan_per_kwh", grid.get("sell_price_yuan_per_kwh"))
    buy = grid.get("buy_price_yuan_per_kwh")
    sell = grid.get("sell_price_yuan_per_kwh")
    if (
        isinstance(buy, list)
        and isinstance(sell, list)
        and len(buy) == len(sell) == periods
        and all(is_number(value) for value in buy)
        and all(is_number(value) for value in sell)
    ):
        if any(sell[t] > buy[t] for t in range(periods)):
            warning("W_ARBITRAGE", "grid", "sell price exceeds buy price; import/export binary prevents simultaneous arbitrage")
    for field in ("import_limit_kw", "export_limit_kw"):
        value = grid.get(field)
        if not is_number(value) or value < 0:
            error("E_GRID_LIMIT", f"grid.{field}", "grid limit must be nonnegative")
    reactive_limit = grid.get("reactive_limit_kvar")
    if not is_number(reactive_limit) or reactive_limit < 0:
        error("E_GRID_LIMIT", "grid.reactive_limit_kvar", "reactive limit must be nonnegative")

    objective = case["objective"]
    for field in ("curtailment_penalty_yuan_per_kwh", "voltage_deviation_penalty_yuan_per_pu2h"):
        value = objective.get(field)
        if not is_number(value) or value < 0:
            error("E_OBJECTIVE", f"objective.{field}", "penalty must be nonnegative")

    model = case["model"]
    sides = model.get("thermal_polygon_sides")
    if not isinstance(sides, int) or isinstance(sides, bool) or sides < 4 or sides > 64 or sides % 2:
        error("E_POLYGON", "model.thermal_polygon_sides", "polygon sides must be an even integer in 4..64")
    planning_low = model.get("planning_v_min_pu")
    planning_high = model.get("planning_v_max_pu")
    validation_low = model.get("validation_v_min_pu")
    validation_high = model.get("validation_v_max_pu")
    voltage_values = (planning_low, planning_high, validation_low, validation_high)
    if any(not is_number(value) for value in voltage_values):
        error("E_MODEL_VOLTAGE", "model", "all planning and validation voltage bounds must be numeric")
    elif not (0 < planning_low < planning_high and 0 < validation_low < validation_high):
        error("E_MODEL_VOLTAGE", "model", "voltage lower bounds must be positive and below upper bounds")
    slack_voltage = model.get("slack_voltage_pu", 1.0)
    if not is_number(slack_voltage):
        error("E_SLACK_VOLTAGE", "model.slack_voltage_pu", "slack voltage must be numeric")
    elif all(is_number(value) for value in (planning_low, planning_high)) and not (planning_low <= slack_voltage <= planning_high):
        error("E_SLACK_VOLTAGE", "model.slack_voltage_pu", "slack voltage must lie inside planning bounds")
    if all(is_number(value) for value in voltage_values) and (
        planning_low < validation_low or planning_high > validation_high
    ):
        error(
            "E_MODEL_VOLTAGE_MARGIN",
            "model",
            "planning voltage interval must be a conservative subset of the validation interval",
        )
    if all(is_number(value) for value in voltage_values):
        for idx, bus in enumerate(case["buses"]):
            bus_low = bus.get("v_min_pu")
            bus_high = bus.get("v_max_pu")
            if is_number(bus_low) and is_number(bus_high):
                if max(planning_low, bus_low) >= min(planning_high, bus_high):
                    error(
                        "E_VOLTAGE_INTERSECTION",
                        f"buses[{idx}]",
                        "bus-specific and planning voltage intervals must overlap",
                    )
                if max(validation_low, bus_low) >= min(validation_high, bus_high):
                    error(
                        "E_VALIDATION_VOLTAGE_INTERSECTION",
                        f"buses[{idx}]",
                        "bus-specific and validation voltage intervals must overlap",
                    )
            if (
                is_number(bus_low)
                and is_number(bus_high)
                and (bus_low > validation_low or bus_high < validation_high)
            ):
                warning(
                    "W_BUS_VOLTAGE_TIGHTER",
                    f"buses[{idx}]",
                    "bus-specific voltage bounds are tighter than the global validation range and will be enforced",
                )
        slack_bus = next((bus for bus in case["buses"] if bus.get("id") == slack), None)
        if slack_bus is not None and all(
            is_number(value) for value in (slack_bus.get("v_min_pu"), slack_bus.get("v_max_pu"), slack_voltage)
        ):
            slack_low = max(planning_low, slack_bus["v_min_pu"])
            slack_high = min(planning_high, slack_bus["v_max_pu"])
            if not (slack_low <= slack_voltage <= slack_high):
                error(
                    "E_SLACK_BUS_VOLTAGE",
                    "model.slack_voltage_pu",
                    "slack voltage must lie inside the slack bus planning interval",
                )
            validation_slack_low = max(validation_low, slack_bus["v_min_pu"])
            validation_slack_high = min(validation_high, slack_bus["v_max_pu"])
            if not (validation_slack_low <= slack_voltage <= validation_slack_high):
                error(
                    "E_SLACK_BUS_VALIDATION_VOLTAGE",
                    "model.slack_voltage_pu",
                    "slack voltage must lie inside the slack bus validation interval",
                )

    p_loads = [bus.get("p_load_kw") for bus in case["buses"]]
    q_loads = [bus.get("q_load_kvar") for bus in case["buses"]]
    if (
        len(bus_ids) == 33
        and all(is_number(value) for value in p_loads + q_loads)
    ):
        total_p = math.fsum(float(value) for value in p_loads)
        total_q = math.fsum(float(value) for value in q_loads)
        if abs(total_p - 3715.0) > 1e-6 or abs(total_q - 2300.0) > 1e-6:
            warning(
                "W_IEEE33_TOTAL",
                "buses",
                "33-bus load total differs from the standard 3715 kW / 2300 kvar case",
            )

    return {"errors": errors, "warnings": warnings}
