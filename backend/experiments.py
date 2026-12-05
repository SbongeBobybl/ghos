"""Real experiment transformations and compact comparison summaries.

This module never fabricates dispatch data. It only creates explicit scenario
variants that are subsequently passed to the same optimizer used by /api/optimize.
"""
from __future__ import annotations

from copy import deepcopy
import math
from typing import Any

from .science_contract import CASE_HASH_ALGORITHM, MODEL_VERSION, canonical_sha256
from .scenario import validate_scenario


BATTERY_BENCHMARK_ROUNDTRIP_EFFICIENCY = 0.85
EXPERIMENT_COMPARISON_MODEL_VERSION = "native-scheme-comparison-v2.1"
EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION = "experiment-variant-cache-v2"


def experiment_variant_cache_contract(
    scenario: dict[str, Any],
    variant: str,
    request_options: dict[str, Any],
    *,
    operation: str,
    engine_parameters: dict[str, Any],
) -> dict[str, Any]:
    """Build the complete scientific identity of one reusable solve.

    Transient experiment/run identifiers are intentionally absent.  A result is
    reusable only when the transformed scenario, normalized request options,
    actual native-engine parameters and every relevant model contract match.
    """

    if not isinstance(scenario, dict):
        raise TypeError("scenario must be an object")
    if not isinstance(request_options, dict) or not isinstance(engine_parameters, dict):
        raise TypeError("experiment cache parameters must be objects")
    normalized_variant = str(variant).strip().upper()
    normalized_operation = str(operation).strip().lower()
    if not normalized_variant or not normalized_operation:
        raise ValueError("variant and operation are required for experiment caching")
    return {
        "cache_schema_version": EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
        "comparison_model_version": EXPERIMENT_COMPARISON_MODEL_VERSION,
        "dispatch_model_version": MODEL_VERSION,
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "scenario_sha256": canonical_sha256(scenario),
        "variant": normalized_variant,
        "operation": normalized_operation,
        "engine": "native_cpp",
        "request_options": request_options,
        "engine_parameters": engine_parameters,
    }


def experiment_variant_cache_key(contract: dict[str, Any]) -> str:
    """Return a deterministic, typed cache key for a complete contract."""

    if not isinstance(contract, dict):
        raise TypeError("experiment cache contract must be an object")
    return canonical_sha256(contract)


SCHEMES: dict[str, dict[str, str]] = {
    "HYBRID": {"name": "ALK + PEM 协同", "description": "保留当前场景中的 ALK 与 PEM 异构协同结构。"},
    "ALK_ONLY": {"name": "仅 ALK（等容量）", "description": "仅保留 ALK，并按原系统总电解功率等容量折算，避免因装机容量不同造成不可比或不可行。"},
    "PEM_ONLY": {"name": "仅 PEM（等容量）", "description": "仅保留 PEM，并按原系统总电解功率等容量折算，保持与协同方案相同的总额定功率。"},
    "NO_ELECTROLYZER": {"name": "无电解槽基准", "description": "移除电解槽并关闭氢侧服务，用作纯配电网新能源消纳基准。"},
    "BATTERY_STORAGE": {"name": "锂电池储能对照", "description": "移除电解槽并关闭氢侧服务，接入 4 h 锂电池作为电化学储能对照。"},
}

STRESS_TYPES: dict[str, dict[str, str]] = {
    "RENEWABLE_DROP": {"name": "新能源骤降", "description": "在指定时间窗同时缩放风电和光伏可用功率。"},
    "RENEWABLE_SURGE": {"name": "新能源激增", "description": "在指定时间窗同时提高风电和光伏可用功率，并同步提高额定容量以保持输入合法。"},
    "LOAD_SURGE": {"name": "负荷跃升", "description": "在指定时间窗提高负荷倍率。"},
    "STORAGE_LOW": {"name": "储氢低库存", "description": "将初始库存设置到储氢容量下部的指定比例。"},
    "STORAGE_HIGH": {"name": "储氢高库存", "description": "将初始库存设置到储氢容量上部的指定比例。"},
}


class ExperimentError(ValueError):
    def __init__(self, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _assert_valid(scenario: dict[str, Any]) -> None:
    report = validate_scenario(scenario)
    if report["errors"]:
        raise ExperimentError("E_EXPERIMENT_SCENARIO", "experiment scenario validation failed", report)


def _rated_ely_power(asset: dict[str, Any]) -> float:
    points = asset.get("breakpoints") or []
    return float(points[-1].get("p_kw", 0.0)) if points else 0.0

def _scale_electrolyzer(asset: dict[str, Any], factor: float) -> dict[str, Any]:
    out = deepcopy(asset)
    for point in out.get("breakpoints") or []:
        point["p_kw"] = float(point.get("p_kw", 0.0)) * factor
        point["h2_kgph"] = float(point.get("h2_kgph", 0.0)) * factor
    for key in ("ramp_up_kw_per_h", "ramp_down_kw_per_h", "startup_ramp_limit_kw", "shutdown_ramp_limit_kw", "initial_power_kw"):
        if isinstance(out.get(key), (int, float)) and not isinstance(out.get(key), bool):
            out[key] = float(out[key]) * factor
    return out

def _disable_hydrogen_service(scenario: dict[str, Any]) -> None:
    h2 = scenario["hydrogen"]
    h2["demand_kgph"] = [0.0 for _ in h2.get("demand_kgph", [])]
    h2["hourly_loss_fraction"] = 0.0
    lower = float(h2.get("storage_min_kg", 0.0))
    h2["storage_initial_kg"] = lower
    h2["storage_terminal_min_kg"] = lower

def scheme_scenario(base: dict[str, Any], scheme: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if scheme not in SCHEMES:
        raise ExperimentError("E_SCHEME", "unsupported comparison scheme", {"allowed": sorted(SCHEMES)})
    scenario = deepcopy(base)
    source_elys = list(scenario.get("electrolyzers") or [])
    total_capacity = sum(_rated_ely_power(asset) for asset in source_elys)
    capacity_factor = 1.0
    if scheme in {"ALK_ONLY", "PEM_ONLY"}:
        kind = "ALK" if scheme == "ALK_ONLY" else "PEM"
        kept = [asset for asset in source_elys if str(asset.get("kind", "")).upper() == kind]
        kept_capacity = sum(_rated_ely_power(asset) for asset in kept)
        if not kept or kept_capacity <= 0:
            raise ExperimentError("E_SCHEME_CAPACITY", f"当前场景没有可用于 {kind} 等容量对照的设备")
        capacity_factor = total_capacity / kept_capacity if total_capacity > 0 else 1.0
        scenario["electrolyzers"] = [_scale_electrolyzer(asset, capacity_factor) for asset in kept]
        # Single-technology comparison reports whether that technology can meet the day's hydrogen service by itself.
        # The extra terminal reserve target is relaxed to the physical storage minimum so the case remains solvable;
        # any inability to serve demand is returned explicitly as hydrogen_shortage_kg rather than hidden as INFEASIBLE.
        scenario["hydrogen"]["storage_terminal_min_kg"] = float(scenario["hydrogen"]["storage_min_kg"])
    elif scheme in {"NO_ELECTROLYZER", "BATTERY_STORAGE"}:
        scenario["electrolyzers"] = []
        _disable_hydrogen_service(scenario)
    provenance = scenario.setdefault("provenance", {})
    transform = {"type": "scheme", "scheme": scheme, "capacity_normalization_factor": capacity_factor}
    if scheme == "BATTERY_STORAGE":
        transform["battery"] = {
            "power_kw": total_capacity * 0.60,
            "energy_kwh": total_capacity * 0.60 * 4.0,
            "roundtrip_efficiency": BATTERY_BENCHMARK_ROUNDTRIP_EFFICIENCY,
            "duration_hours": 4.0,
            "technology_basis": "NREL ATB 2024 utility-scale battery reference",
            "scope": "aggregated battery benchmark; not hydrogen-vessel sizing",
        }
    provenance.setdefault("experiment_transforms", []).append(transform)
    scenario["name"] = f'{base.get("name", "scenario")} · {SCHEMES[scheme]["name"]}'
    _assert_valid(scenario)
    return scenario, {
        "scheme": scheme,
        **SCHEMES[scheme],
        "capacity_normalization_factor": capacity_factor,
        "reference_total_power_kw": total_capacity,
        "battery": transform.get("battery"),
        "hydrogen_boundary": {
            "service_enabled": scheme not in {"NO_ELECTROLYZER", "BATTERY_STORAGE"},
            "initial_inventory_kg": scenario["hydrogen"]["storage_initial_kg"] if scheme not in {"NO_ELECTROLYZER", "BATTERY_STORAGE"} else None,
            "storage_min_kg": scenario["hydrogen"]["storage_min_kg"] if scheme not in {"NO_ELECTROLYZER", "BATTERY_STORAGE"} else None,
            "terminal_min_kg": scenario["hydrogen"]["storage_terminal_min_kg"] if scheme not in {"NO_ELECTROLYZER", "BATTERY_STORAGE"} else None,
            "terminal_reserve_relaxed": (
                scheme in {"ALK_ONLY", "PEM_ONLY"}
                and float(scenario["hydrogen"]["storage_terminal_min_kg"])
                < float(base["hydrogen"]["storage_terminal_min_kg"])
            ),
        },
        "scenario_sha256": canonical_sha256(scenario),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
    }


def _window(definition: dict[str, Any], periods: int) -> tuple[int, int]:
    start = definition.get("start_hour", 0)
    duration = definition.get("duration_hours", periods)
    if isinstance(start, bool) or not isinstance(start, int) or not 0 <= start < periods:
        raise ExperimentError("E_STRESS_WINDOW", f"start_hour must be an integer in [0, {periods - 1}]")
    if isinstance(duration, bool) or not isinstance(duration, int) or duration < 1:
        raise ExperimentError("E_STRESS_WINDOW", "duration_hours must be a positive integer")
    return start, min(periods, start + duration)


def _positive_factor(value: Any, field: str, *, lower: float = 0.01, upper: float = 5.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExperimentError("E_STRESS_FACTOR", f"{field} must be numeric")
    value = float(value)
    if not math.isfinite(value) or not lower <= value <= upper:
        raise ExperimentError("E_STRESS_FACTOR", f"{field} must be in [{lower}, {upper}]")
    return value


def stress_scenario(base: dict[str, Any], definition: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(definition, dict):
        raise ExperimentError("E_STRESS", "stress definition must be a JSON object")
    stress_type = str(definition.get("type", "")).upper()
    if stress_type not in STRESS_TYPES:
        raise ExperimentError("E_STRESS_TYPE", "unsupported stress type", {"allowed": sorted(STRESS_TYPES)})
    scenario = deepcopy(base)
    periods = int(scenario["time"]["periods"])
    start, end = _window(definition, periods)
    normalized: dict[str, Any] = {"type": stress_type, "start_hour": start, "duration_hours": end - start}

    if stress_type in {"RENEWABLE_DROP", "RENEWABLE_SURGE"}:
        default = 0.35 if stress_type == "RENEWABLE_DROP" else 1.25
        wind_factor = _positive_factor(definition.get("wind_factor", default), "wind_factor")
        pv_factor = _positive_factor(definition.get("pv_factor", default), "pv_factor")
        normalized.update({"wind_factor": wind_factor, "pv_factor": pv_factor})
        for asset in scenario["renewables"]:
            factor = wind_factor if asset.get("kind") == "wind" else pv_factor if asset.get("kind") == "pv" else 1.0
            values = list(asset["available_kw"])
            for t in range(start, end):
                values[t] *= factor
            asset["available_kw"] = values
            # A surge is explicitly a study stress test; grow the study rating only
            # when required so available_kw never violates the scenario contract.
            peak = max(values, default=0.0)
            if peak > float(asset["rated_kw"]):
                asset["rated_kw"] = peak
    elif stress_type == "LOAD_SURGE":
        factor = _positive_factor(definition.get("load_factor", 1.15), "load_factor", lower=0.1, upper=5.0)
        normalized["load_factor"] = factor
        values = list(scenario["load_multiplier"])
        for t in range(start, end):
            values[t] *= factor
        scenario["load_multiplier"] = values
    else:
        h2 = scenario["hydrogen"]
        lower = float(h2["storage_min_kg"])
        upper = float(h2["storage_max_kg"])
        default_ratio = 0.08 if stress_type == "STORAGE_LOW" else 0.92
        ratio = _positive_factor(definition.get("inventory_ratio", default_ratio), "inventory_ratio", lower=0.0, upper=1.0)
        initial = lower + ratio * (upper - lower)
        h2["storage_initial_kg"] = initial
        # Preserve a feasible cyclic-ish terminal requirement when the original
        # terminal minimum exceeds the newly selected initial state.
        h2["storage_terminal_min_kg"] = min(float(h2["storage_terminal_min_kg"]), initial)
        normalized.update({"inventory_ratio": ratio, "storage_initial_kg": initial})

    scenario.setdefault("provenance", {}).setdefault("experiment_transforms", []).append(normalized)
    scenario["name"] = f'{base.get("name", "scenario")} · {STRESS_TYPES[stress_type]["name"]}'
    _assert_valid(scenario)
    return scenario, {
        **STRESS_TYPES[stress_type],
        "definition": normalized,
        "scenario_sha256": canonical_sha256(scenario),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
    }


def compact_result(result: dict[str, Any]) -> dict[str, Any]:
    metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    solver = result.get("solver") if isinstance(result.get("solver"), dict) else {}
    ac = result.get("ac_validation") if isinstance(result.get("ac_validation"), dict) else {}
    return {
        "run_id": result.get("run_id"),
        "status": result.get("status"),
        "case_sha256": result.get("case_sha256"),
        "objective_yuan": metrics.get("objective_yuan"),
        "renewable_utilization_pct": metrics.get("renewable_utilization_pct"),
        "renewable_local_absorption_pct": metrics.get("renewable_local_absorption_pct"),
        "renewable_available_kwh": metrics.get("renewable_available_kwh"),
        "renewable_used_kwh": metrics.get("renewable_used_kwh"),
        "renewable_to_native_load_ratio_pct": metrics.get("renewable_to_native_load_ratio_pct"),
        "native_renewable_surplus_hours": metrics.get("native_renewable_surplus_hours"),
        "curtailment_kwh": metrics.get("curtailment_kwh"),
        "grid_import_kwh": metrics.get("grid_import_kwh"),
        "grid_export_kwh": metrics.get("grid_export_kwh"),
        "hydrogen_production_kg": metrics.get("hydrogen_production_kg"),
        "hydrogen_served_kg": metrics.get("hydrogen_served_kg"),
        "hydrogen_shortage_kg": metrics.get("hydrogen_shortage_kg"),
        "system_specific_energy_kwh_per_kg_produced": metrics.get("system_specific_energy_kwh_per_kg_produced"),
        "ac_voltage_min_pu": metrics.get("ac_voltage_min_pu"),
        "ac_voltage_qualification_pct": metrics.get("ac_voltage_qualification_pct"),
        "ac_max_line_loading_pct": metrics.get("ac_max_line_loading_pct"),
        "ac_total_loss_kwh": metrics.get("ac_total_loss_kwh"),
        "alk_starts": metrics.get("alk_starts"),
        "pem_starts": metrics.get("pem_starts"),
        "mip_gap": solver.get("mip_gap"),
        "solve_seconds": solver.get("total_seconds", solver.get("solve_seconds")),
        "ac_passed": ac.get("passed"),
    }


def delta_summary(reference: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "objective_yuan", "renewable_utilization_pct", "curtailment_kwh", "grid_import_kwh",
        "hydrogen_production_kg", "hydrogen_shortage_kg", "ac_voltage_min_pu", "ac_total_loss_kwh",
    )
    out: dict[str, Any] = {}
    for key in keys:
        a, b = reference.get(key), candidate.get(key)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            out[key] = b - a
    return out


def visual_result(result: dict[str, Any]) -> dict[str, Any]:
    """Return a compact, user-facing time-series payload for experiment comparison.

    The values are copied from the actual optimizer/AC result.  No interpolation
    or synthetic chart series are created here.
    """
    labels = list(result.get("labels") or [])
    series = result.get("series") if isinstance(result.get("series"), dict) else {}
    hydrogen = result.get("hydrogen") if isinstance(result.get("hydrogen"), dict) else {}
    analysis = result.get("analysis") if isinstance(result.get("analysis"), dict) else {}
    electrolyzers_by_kind = analysis.get("electrolyzers_by_kind") if isinstance(analysis.get("electrolyzers_by_kind"), dict) else {}
    network = result.get("network") if isinstance(result.get("network"), dict) else {}
    line_loading = network.get("ac_line_loading_by_line_ratio") if isinstance(network.get("ac_line_loading_by_line_ratio"), dict) else {}
    voltage_by_bus = network.get("ac_voltage_by_bus_pu") if isinstance(network.get("ac_voltage_by_bus_pu"), dict) else {}

    def _series(name: str) -> list[Any]:
        values = series.get(name)
        return list(values) if isinstance(values, list) else []

    return {
        "labels": labels,
        "series": {
            "load_kw": _series("load_kw"),
            "renewable_available_kw": _series("renewable_available_kw"),
            "renewable_used_kw": _series("renewable_used_kw"),
            "renewable_curtailed_kw": _series("renewable_curtailed_kw"),
            "grid_import_kw": _series("grid_import_kw"),
            "grid_export_kw": _series("grid_export_kw"),
            "electrolyzer_power_kw": _series("electrolyzer_power_kw"),
            "ac_voltage_min_pu": _series("ac_voltage_min_pu"),
            "ac_voltage_max_pu": _series("ac_voltage_max_pu"),
        },
        "electrolyzers_by_kind": {
            str(kind): {
                "power_kw": list(data.get("power_kw") or []),
                "h2_kgph": list(data.get("h2_kgph") or []),
            }
            for kind, data in electrolyzers_by_kind.items()
            if isinstance(data, dict)
        },
        "hydrogen": {
            "production_kgph": list(hydrogen.get("production_kgph") or []),
            "demand_kgph": list(hydrogen.get("demand_kgph") or []),
            "served_kgph": list(hydrogen.get("served_kgph") or []),
            "shortage_kgph": list(hydrogen.get("shortage_kgph") or []),
            "inventory_kg": list(hydrogen.get("inventory_kg") or []),
        },
        "line_loading_ratio": {
            str(line): list(values)
            for line, values in line_loading.items()
            if isinstance(values, list)
        },
        "voltage_by_bus_pu": {
            str(bus): list(values)
            for bus, values in voltage_by_bus.items()
            if isinstance(values, list)
        },
        "cost_breakdown": dict(result.get("cost_breakdown") or {}),
    }


def experiment_result(result: dict[str, Any]) -> dict[str, Any]:
    """Compact scalar metrics plus the real time-series needed by the UI."""
    return {
        "summary": compact_result(result),
        "visual": visual_result(result),
        "optimization": dict(result.get("optimization") or {}),
        "solver": {
            key: (result.get("solver") or {}).get(key)
            for key in ("termination_condition", "mip_gap", "best_bound", "incumbent_objective", "total_seconds")
        },
        "audit": {
            key: (result.get("computation_audit") or {}).get(key)
            for key in (
                "experiment_objective",
                "experiment_epsilon_curtailment_kwh",
                "experiment_schedule_replayed",
            )
        },
    }


def electrolyzer_schedule_from_result(result: dict[str, Any]) -> dict[str, list[float]]:
    """Extract the actual solved electrolyzer powers for replay experiments."""
    payload: dict[str, list[float]] = {}
    for asset_id, data in (result.get("electrolyzers") or {}).items():
        if not isinstance(data, dict):
            continue
        values = data.get("power_kw")
        if isinstance(values, list):
            payload[str(asset_id)] = [float(value) for value in values]
    return payload


def flexibility_challenge_scenario(base: dict[str, Any], scheme: str, renewable_scale: float = 1.8) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create a transparent high-renewable benchmark for equal-budget flexibility comparison.

    The working scenario is never mutated.  All wind/PV available power and study ratings
    are scaled by the same factor so the benchmark stresses absorption capability without
    violating the scenario contract that available_kw <= rated_kw.
    """
    if not isinstance(renewable_scale, (int, float)) or isinstance(renewable_scale, bool):
        raise ExperimentError("E_FLEX_SCALE", "renewable_scale must be numeric")
    renewable_scale = float(renewable_scale)
    if not math.isfinite(renewable_scale) or not 1.0 <= renewable_scale <= 3.0:
        raise ExperimentError("E_FLEX_SCALE", "renewable_scale must be in [1.0, 3.0]")
    scenario, meta = scheme_scenario(base, scheme)
    for asset in scenario.get("renewables") or []:
        if str(asset.get("kind", "")).lower() not in {"wind", "pv"}:
            continue
        asset["rated_kw"] = float(asset.get("rated_kw", 0.0)) * renewable_scale
        asset["available_kw"] = [float(value) * renewable_scale for value in asset.get("available_kw") or []]
    transform = {"type": "flexibility_benchmark", "renewable_scale": renewable_scale, "cost_rule": "common_budget_ceiling"}
    scenario.setdefault("provenance", {}).setdefault("experiment_transforms", []).append(transform)
    scenario["name"] = f'{scenario.get("name", "scenario")} · 等成本柔性基准'
    _assert_valid(scenario)
    return scenario, {**meta, "renewable_scale": renewable_scale, "benchmark": transform, "scenario_sha256": canonical_sha256(scenario)}
