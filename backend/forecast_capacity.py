"""Capacity provenance for absolute-power histories and aggregate forecasts.

Only explicitly simulated unit-capacity profiles or recorded weather conversion
models can be remapped to different installed capacities. Imported/measured kW
histories are never scaled implicitly. Bus placement is deliberately excluded:
it affects the network solve, not the same site's aggregate resource forecast.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any

CAPACITY_CONTRACT_VERSION = "renewable-capacity-v1"
CONVERSION_FIELDS = (
    "wind_cut_in_ms", "wind_rated_ms", "wind_cut_out_ms",
    "pv_temp_coeff_per_c", "wind_speed_height_m",
)


class ForecastCapacityError(ValueError):
    pass


def _number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ForecastCapacityError(f"{path} must be a finite nonnegative number in kW")
    value = float(value)
    if not math.isfinite(value) or not 0 <= value <= 1e9:
        raise ForecastCapacityError(f"{path} must be a finite nonnegative number in kW")
    return value


def renewable_capacities(scenario: dict[str, Any]) -> dict[str, float]:
    capacities = {"wind_kw": 0.0, "pv_kw": 0.0}
    for asset in scenario.get("renewables") or []:
        kind = str(asset.get("kind") or "").lower()
        if kind in {"wind", "pv"}:
            capacities[kind + "_kw"] += _number(asset.get("rated_kw"), "rated_kw")
    for key, value in capacities.items():
        _number(value, key)
    return capacities


def capacity_basis(scenario: dict[str, Any], mode: str = "absolute_power") -> dict[str, Any]:
    return {"version": CAPACITY_CONTRACT_VERSION, "mode": mode, **renewable_capacities(scenario)}


def _read_basis(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("version") != CAPACITY_CONTRACT_VERSION:
        raise ForecastCapacityError(
            "历史数据缺少装机容量基准 请重新获取在线历史或导入带容量基准的数据 "
            "仿真样例请重新载入"
        )
    mode = value.get("mode")
    if mode not in {"absolute_power", "weather_derived", "simulation_capacity_factor"}:
        raise ForecastCapacityError("unsupported history capacity mapping mode")
    return {"version": CAPACITY_CONTRACT_VERSION, "mode": mode,
            **{key: _number(value.get(key), key) for key in ("wind_kw", "pv_kw")}}


def capacities_match(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return all(math.isclose(first[key], second[key], rel_tol=1e-10, abs_tol=1e-7)
               for key in ("wind_kw", "pv_kw"))


def load_profile_signature(scenario: dict[str, Any]) -> str:
    # Same allocation/profile model as the weather history's estimated load.
    total = math.fsum(float(bus.get("p_load_kw", 0)) for bus in scenario.get("buses") or [])
    payload = {"base_load_kw": total, "load_multiplier": scenario.get("load_multiplier")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def power_history_sha256(history: dict[str, Any]) -> str:
    payload = {key: history[key] for key in ("wind_kw", "pv_kw", "load_kw")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def _weather_matrix(weather: dict[str, Any], key: str, days: int,
                    minimum: float, maximum: float) -> list[list[float]]:
    rows = weather.get(key)
    if not isinstance(rows, list) or len(rows) != days:
        raise ForecastCapacityError(f"weather.{key} is missing or misaligned; fetch history again")
    output = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 24:
            raise ForecastCapacityError(f"weather.{key} requires 24 hourly values per day")
        if any(isinstance(v, bool) or not isinstance(v, (float, int))
               or not math.isfinite(v) or not minimum <= v <= maximum for v in row):
            raise ForecastCapacityError(f"weather.{key} contains invalid physical values")
        output.append([float(v) for v in row])
    return output


def prepare_power_history(scenario: dict[str, Any], history: dict[str, Any]) -> dict[str, Any]:
    """Return a separate, auditable history on the current nameplate basis."""
    output = deepcopy(history)
    meta = output.setdefault("_meta", {})
    if not isinstance(meta, dict):
        raise ForecastCapacityError("history._meta must be an object")
    source = _read_basis(meta.get("renewable_capacity_basis"))
    target = capacity_basis(scenario, source["mode"])
    for kind in ("wind", "pv"):
        key = kind + "_kw"
        rows = output.get(key)
        if not isinstance(rows, list) or not rows:
            raise ForecastCapacityError(f"history missing {key}")
        for row in rows:
            if not isinstance(row, list) or len(row) != 24:
                raise ForecastCapacityError(f"{key} requires 24 hourly values per day")
            for raw in row:
                value = _number(raw, key)
                if value > source[key] + max(1e-6, source[key] * 1e-9):
                    raise ForecastCapacityError(f"{key} exceeds its declared history nameplate capacity")
    changed = not capacities_match(source, target)
    method = "unchanged_absolute_power"
    if source["mode"] == "absolute_power" and changed:
        raise ForecastCapacityError(
            "历史功率对应的装机容量与当前场景不一致 请更新历史数据及容量基准后重新预测"
        )
    if source["mode"] == "simulation_capacity_factor":
        if meta.get("source_type") != "simulation":
            raise ForecastCapacityError("capacity-factor scaling requires explicitly simulated history")
        if changed:
            for key in ("wind_kw", "pv_kw"):
                if source[key] == 0 and target[key] > 0:
                    raise ForecastCapacityError(f"{key} has no nonzero simulated capacity basis")
                factor = target[key] / source[key] if source[key] else 0.0
                output[key] = [[value * factor for value in row] for row in output[key]]
            method = "simulated_per_kind_capacity_factor_mapping"
    if source["mode"] == "weather_derived":
        if not str(meta.get("source", "")).startswith("open_meteo_") or meta.get("wind_pv_quality") != "weather_model_derived":
            raise ForecastCapacityError("weather remapping requires weather-derived history provenance")
        if meta.get("load_quality") == "estimated_not_measured" and meta.get("load_profile_sha256") != load_profile_signature(scenario):
            raise ForecastCapacityError("负荷模型已变化 请重新获取在线历史后预测")
        if changed:
            from .data_hub import pv_power_from_weather, wind_power_from_speed, wind_resource_diagnostics
            cfg = meta.get("power_conversion")
            if not isinstance(cfg, dict) or any(key not in cfg for key in CONVERSION_FIELDS):
                raise ForecastCapacityError("weather conversion parameters are missing; fetch history again")
            if any(isinstance(cfg[k], bool) or not isinstance(cfg[k], (int, float))
                   or not math.isfinite(cfg[k]) for k in CONVERSION_FIELDS):
                raise ForecastCapacityError("weather conversion parameters must be finite numbers")
            if not 0 <= cfg["wind_cut_in_ms"] < cfg["wind_rated_ms"] < cfg["wind_cut_out_ms"] <= 150:
                raise ForecastCapacityError("invalid recorded wind turbine thresholds")
            if cfg["wind_speed_height_m"] not in (10, 100) or not -0.02 <= cfg["pv_temp_coeff_per_c"] <= 0:
                raise ForecastCapacityError("invalid recorded weather conversion parameters")
            weather = output.get("weather") or {}
            days = len(output["wind_kw"])
            speeds = _weather_matrix(weather, "wind_speed_ms", days, 0, 150)
            radiation = _weather_matrix(weather, "irradiance_wm2", days, 0, 2000)
            temperature = _weather_matrix(weather, "temperature_c", days, -100, 100)
            output["wind_kw"] = [[wind_power_from_speed(v, target["wind_kw"], cfg) for v in row] for row in speeds]
            output["pv_kw"] = [[min(target["pv_kw"], pv_power_from_weather(g, t, target["pv_kw"], cfg))
                               for g, t in zip(gs, ts)] for gs, ts in zip(radiation, temperature)]
            meta["wind_resource"] = wind_resource_diagnostics(
                [v for row in speeds for v in row], [v for row in output["wind_kw"] for v in row],
                target["wind_kw"], cfg, int(cfg["wind_speed_height_m"]))
            method = "recorded_weather_conversion_at_current_capacity"
    if changed or "capacity_transform" not in meta:
        meta["capacity_transform"] = {"method": method, "source_basis": source, "target_basis": target,
                                      "original_power_sha256": power_history_sha256(history)}
    meta["renewable_capacity_basis"] = target
    meta["prepared_power_sha256"] = power_history_sha256(output)
    return output


def forecast_capacity_error(forecast: dict[str, Any], scenario: dict[str, Any]) -> str | None:
    try:
        basis = _read_basis(forecast.get("renewable_capacity_contract"))
        if not capacities_match(basis, renewable_capacities(scenario)):
            return "预测对应的装机容量与当前场景不一致 请重新生成日前预测"
    except ForecastCapacityError:
        return "预测缺少有效的装机容量标记 请重新生成日前预测"
    return None
