"""Atomic topology edits and auditable AC visualization snapshots.

The browser is never allowed to invent electrical state.  Topology mutations
are applied to a copy and accepted only when the complete scenario remains a
valid connected radial feeder.  Visualization snapshots are built from stored
AC state or from a disclosed independent AC replay of the archived dispatch.
"""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from datetime import datetime, timezone
import math
from typing import Any

from .ac_validation import ACValidationError, validate_ac
from .science_contract import CASE_HASH_ALGORITHM, canonical_sha256
from .scenario import validate_scenario


TOPOLOGY_EDIT_CONTRACT_VERSION = "topology-edit-v1"
TOPOLOGY_RESULT_CONTRACT_VERSION = "topology-ac-snapshot-v1"


class TopologyContractError(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 422,
        *,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def _finite_number(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TopologyContractError("E_TOPOLOGY_NUMBER", f"{path} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise TopologyContractError("E_TOPOLOGY_NUMBER", f"{path} must be a finite number")
    return number


def _integer(value: Any, path: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TopologyContractError("E_TOPOLOGY_INTEGER", f"{path} must be an integer")
    return value


def _identifier(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 64:
        raise TopologyContractError(
            "E_TOPOLOGY_ID", f"{path} must be a nonempty identifier of at most 64 characters"
        )
    return value.strip()


def _operation_fields(operation: dict[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(operation) - allowed)
    if unknown:
        raise TopologyContractError(
            "E_TOPOLOGY_OPERATION_FIELD",
            f"{path} contains unsupported fields",
            details={"unsupported": unknown, "allowed": sorted(allowed)},
        )


def _find_by_id(items: list[dict[str, Any]], item_id: Any, collection: str) -> dict[str, Any]:
    matches = [item for item in items if str(item.get("id")) == str(item_id)]
    if len(matches) != 1:
        raise TopologyContractError(
            "E_TOPOLOGY_NOT_FOUND",
            f"{collection} id does not exist",
            404,
            details={"collection": collection, "id": item_id},
        )
    return matches[0]


def _device_location(
    scenario: dict[str, Any], device_id: str
) -> tuple[str, dict[str, Any]]:
    found: list[tuple[str, dict[str, Any]]] = []
    for collection in ("renewables", "electrolyzers"):
        found.extend(
            (collection, item)
            for item in scenario.get(collection, [])
            if str(item.get("id")) == device_id
        )
    if device_id == "H2-STORAGE":
        found.append(("hydrogen", scenario["hydrogen"]))
    if len(found) != 1:
        raise TopologyContractError(
            "E_DEVICE_NOT_FOUND" if not found else "E_DEVICE_ID_AMBIGUOUS",
            "device id must identify exactly one scenario device",
            404 if not found else 422,
            details={"device_id": device_id},
        )
    return found[0]


def apply_topology_operations(
    scenario: Any, operations: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a strict operation list atomically and validate the final feeder."""

    if not isinstance(scenario, dict):
        raise TopologyContractError("E_TOPOLOGY_SCENARIO", "scenario must be a JSON object")
    initial_report = validate_scenario(scenario)
    if initial_report["errors"]:
        raise TopologyContractError(
            "E_SCENARIO_INVALID",
            "source scenario is invalid",
            details=initial_report,
        )
    if not isinstance(operations, list) or not operations:
        raise TopologyContractError(
            "E_TOPOLOGY_OPERATIONS", "operations must be a nonempty JSON array"
        )
    if len(operations) > 256:
        raise TopologyContractError(
            "E_TOPOLOGY_OPERATIONS", "at most 256 topology operations are allowed"
        )

    candidate = deepcopy(scenario)
    applied: list[dict[str, Any]] = []
    for index, raw in enumerate(operations):
        path = f"operations[{index}]"
        if not isinstance(raw, dict):
            raise TopologyContractError(
                "E_TOPOLOGY_OPERATION", f"{path} must be a JSON object"
            )
        operation = raw.get("op")
        if not isinstance(operation, str):
            raise TopologyContractError("E_TOPOLOGY_OPERATION", f"{path}.op is required")

        if operation == "add_bus":
            _operation_fields(raw, {"op", "bus"}, path)
            bus = raw.get("bus")
            if not isinstance(bus, dict):
                raise TopologyContractError("E_TOPOLOGY_BUS", f"{path}.bus must be an object")
            candidate["buses"].append(deepcopy(bus))
            applied.append({"op": operation, "bus_id": bus.get("id")})
        elif operation == "update_bus":
            _operation_fields(raw, {"op", "bus_id", "changes"}, path)
            bus_id = _integer(raw.get("bus_id"), f"{path}.bus_id")
            changes = raw.get("changes")
            if not isinstance(changes, dict) or not changes:
                raise TopologyContractError("E_TOPOLOGY_CHANGES", f"{path}.changes must be an object")
            allowed = {"p_load_kw", "q_load_kvar", "v_min_pu", "v_max_pu"}
            unknown = sorted(set(changes) - allowed)
            if unknown:
                raise TopologyContractError(
                    "E_TOPOLOGY_CHANGE_FIELD",
                    "bus id is immutable; only engineering attributes may be updated",
                    details={"unsupported": unknown, "allowed": sorted(allowed)},
                )
            bus = _find_by_id(candidate["buses"], bus_id, "bus")
            bus.update(deepcopy(changes))
            applied.append({"op": operation, "bus_id": bus_id})
        elif operation == "delete_bus":
            _operation_fields(raw, {"op", "bus_id"}, path)
            bus_id = _integer(raw.get("bus_id"), f"{path}.bus_id")
            _find_by_id(candidate["buses"], bus_id, "bus")
            candidate["buses"] = [item for item in candidate["buses"] if item.get("id") != bus_id]
            applied.append({"op": operation, "bus_id": bus_id})
        elif operation == "add_branch":
            _operation_fields(raw, {"op", "branch"}, path)
            branch = raw.get("branch")
            if not isinstance(branch, dict):
                raise TopologyContractError("E_TOPOLOGY_BRANCH", f"{path}.branch must be an object")
            candidate["branches"].append(deepcopy(branch))
            applied.append({"op": operation, "branch_id": branch.get("id")})
        elif operation == "update_branch":
            _operation_fields(raw, {"op", "branch_id", "changes"}, path)
            branch_id = _identifier(raw.get("branch_id"), f"{path}.branch_id")
            changes = raw.get("changes")
            if not isinstance(changes, dict) or not changes:
                raise TopologyContractError("E_TOPOLOGY_CHANGES", f"{path}.changes must be an object")
            allowed = {"from_bus", "to_bus", "r_ohm", "x_ohm", "s_max_mva"}
            unknown = sorted(set(changes) - allowed)
            if unknown:
                raise TopologyContractError(
                    "E_TOPOLOGY_CHANGE_FIELD",
                    "branch id is immutable; only endpoints and engineering attributes may be updated",
                    details={"unsupported": unknown, "allowed": sorted(allowed)},
                )
            branch = _find_by_id(candidate["branches"], branch_id, "branch")
            branch.update(deepcopy(changes))
            applied.append({"op": operation, "branch_id": branch_id})
        elif operation == "delete_branch":
            _operation_fields(raw, {"op", "branch_id"}, path)
            branch_id = _identifier(raw.get("branch_id"), f"{path}.branch_id")
            _find_by_id(candidate["branches"], branch_id, "branch")
            candidate["branches"] = [
                item for item in candidate["branches"] if str(item.get("id")) != branch_id
            ]
            applied.append({"op": operation, "branch_id": branch_id})
        elif operation == "set_slack":
            _operation_fields(raw, {"op", "bus_id"}, path)
            bus_id = _integer(raw.get("bus_id"), f"{path}.bus_id")
            _find_by_id(candidate["buses"], bus_id, "bus")
            candidate["base"]["slack_bus"] = bus_id
            applied.append({"op": operation, "bus_id": bus_id})
        elif operation == "add_device":
            _operation_fields(raw, {"op", "collection", "device"}, path)
            collection = raw.get("collection")
            if collection not in {"renewables", "electrolyzers"}:
                raise TopologyContractError(
                    "E_DEVICE_COLLECTION",
                    "collection must be renewables or electrolyzers; hydrogen storage is a singleton",
                )
            device = raw.get("device")
            if not isinstance(device, dict):
                raise TopologyContractError("E_DEVICE", f"{path}.device must be an object")
            candidate[collection].append(deepcopy(device))
            applied.append({"op": operation, "device_id": device.get("id")})
        elif operation == "move_device":
            _operation_fields(raw, {"op", "device_id", "bus_id"}, path)
            device_id = _identifier(raw.get("device_id"), f"{path}.device_id")
            bus_id = _integer(raw.get("bus_id"), f"{path}.bus_id")
            _find_by_id(candidate["buses"], bus_id, "bus")
            collection, device = _device_location(candidate, device_id)
            device["storage_bus" if collection == "hydrogen" else "bus"] = bus_id
            applied.append({"op": operation, "device_id": device_id, "bus_id": bus_id})
        elif operation == "update_device":
            _operation_fields(raw, {"op", "device_id", "changes"}, path)
            device_id = _identifier(raw.get("device_id"), f"{path}.device_id")
            collection, device = _device_location(candidate, device_id)
            changes = raw.get("changes")
            if not isinstance(changes, dict) or not changes:
                raise TopologyContractError("E_TOPOLOGY_CHANGES", f"{path}.changes must be an object")
            if "id" in changes or (collection == "hydrogen" and "storage_bus" in changes) or (
                collection != "hydrogen" and "bus" in changes
            ):
                raise TopologyContractError(
                    "E_DEVICE_CHANGE_FIELD",
                    "device ids are immutable and bus changes must use move_device",
                )
            device.update(deepcopy(changes))
            applied.append({"op": operation, "device_id": device_id})
        elif operation == "delete_device":
            _operation_fields(raw, {"op", "device_id"}, path)
            device_id = _identifier(raw.get("device_id"), f"{path}.device_id")
            collection, _ = _device_location(candidate, device_id)
            if collection == "hydrogen":
                raise TopologyContractError(
                    "E_STORAGE_REQUIRED",
                    "the current dispatch schema requires one aggregate hydrogen inventory; it may be moved but not deleted",
                    409,
                )
            candidate[collection] = [
                item for item in candidate[collection] if str(item.get("id")) != device_id
            ]
            applied.append({"op": operation, "device_id": device_id})
        else:
            raise TopologyContractError(
                "E_TOPOLOGY_OPERATION",
                f"unsupported topology operation: {operation}",
                details={
                    "supported": [
                        "add_bus", "update_bus", "delete_bus", "add_branch",
                        "update_branch", "delete_branch", "set_slack", "add_device",
                        "move_device", "update_device", "delete_device",
                    ]
                },
            )

    report = validate_scenario(candidate)
    if report["errors"]:
        raise TopologyContractError(
            "E_TOPOLOGY_INVALID",
            "topology transaction was rejected; no changes were applied",
            details=report,
        )
    metadata = {
        "contract_version": TOPOLOGY_EDIT_CONTRACT_VERSION,
        "atomic": True,
        "applied": applied,
        "operation_count": len(applied),
        "source_scenario_sha256": canonical_sha256(scenario),
        "scenario_sha256": canonical_sha256(candidate),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "validation": report,
        "rules": {
            "network": "connected directed radial feeder rooted at exactly one existing slack bus",
            "branches": "no self-loop, duplicate id, duplicate endpoint pair, or missing endpoint",
            "devices": "device bus must exist; global ids are unique",
            "placement": "colocation is accepted with W_DEVICE_COLOCATION for import compatibility",
            "same_kind": "electrical injections aggregate by bus; operational units retain separate ids",
            "hydrogen_storage": "one aggregate inventory regardless of storage_units display metadata",
        },
    }
    return candidate, metadata


def topology_inventory(scenario: dict[str, Any]) -> dict[str, Any]:
    """Return display-safe device placement and engineering editing rules."""

    report = validate_scenario(scenario)
    if report["errors"]:
        raise TopologyContractError(
            "E_SCENARIO_INVALID", "scenario validation failed", details=report
        )
    buses = sorted(int(item["id"]) for item in scenario.get("buses", []) if isinstance(item, dict))
    devices: list[dict[str, Any]] = []
    for item in scenario.get("renewables", []):
        devices.append(
            {
                "id": str(item["id"]),
                "kind": str(item["kind"]),
                "bus_id": int(item["bus"]),
                "collection": "renewables",
                "rated_kw": float(item["rated_kw"]),
            }
        )
    for item in scenario.get("electrolyzers", []):
        rating = max(float(point["p_kw"]) for point in item.get("breakpoints", []))
        devices.append(
            {
                "id": str(item["id"]),
                "kind": str(item["kind"]),
                "bus_id": int(item["bus"]),
                "collection": "electrolyzers",
                "rated_kw": rating,
            }
        )
    hydrogen = scenario.get("hydrogen", {})
    if isinstance(hydrogen.get("storage_bus"), int):
        devices.append(
            {
                "id": "H2-STORAGE",
                "kind": "storage",
                "bus_id": int(hydrogen["storage_bus"]),
                "collection": "hydrogen",
                "storage_units": int(hydrogen.get("storage_units", 1)),
                "aggregation": "one modeled inventory; storage_units is vessel-count display metadata",
                "capacity_kg": float(hydrogen.get("storage_max_kg", 0.0)),
            }
        )
    by_bus: dict[str, list[str]] = {str(bus): [] for bus in buses}
    for device in devices:
        by_bus.setdefault(str(device["bus_id"]), []).append(device["id"])
    return {
        "contract_version": TOPOLOGY_EDIT_CONTRACT_VERSION,
        "scenario_sha256": canonical_sha256(scenario),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "valid": not report["errors"],
        "validation": report,
        "buses": buses,
        "devices": devices,
        "device_ids_by_bus": by_bus,
        "unoccupied_bus_ids": [bus for bus in buses if not by_bus.get(str(bus))],
        "rules": {
            "preferred_visual_placement": "one primary device symbol per bus",
            "colocation_model_semantics": "all electrical injections/withdrawals are summed at their bus",
            "same_kind_aggregation": "capacity may be aggregated visually; distinct ids remain distinct dispatch units",
            "storage_aggregation": "all storage_units share one modeled inventory and one compressor bus",
            "move_semantics": "moving a device changes feeder physics, case hash, and required solve results",
        },
    }


def _series(value: Any, length: int) -> list[float] | None:
    if not isinstance(value, list) or len(value) != length:
        return None
    clean: list[float] = []
    for raw in value:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
            return None
        clean.append(float(raw))
    return clean


def _replay_ac_state(
    scenario: dict[str, Any], result: dict[str, Any]
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    periods = int(scenario["time"]["periods"])
    network = result.get("network") if isinstance(result.get("network"), dict) else {}
    ac = result.get("ac_validation") if isinstance(result.get("ac_validation"), dict) else {}
    bus_states = network.get("ac_bus_state_by_bus") or ac.get("bus_state_by_bus")
    line_states = network.get("ac_line_state_by_line") or ac.get("line_state_by_line")
    if isinstance(bus_states, dict) and isinstance(line_states, dict) and bus_states and line_states:
        return {
            **ac,
            "bus_state_by_bus": bus_states,
            "line_state_by_line": line_states,
            "voltage_by_bus_pu": network.get("ac_voltage_by_bus_pu") or ac.get("voltage_by_bus_pu"),
            "line_loading_by_line_ratio": network.get("ac_line_loading_by_line_ratio") or ac.get("line_loading_by_line_ratio"),
        }, "stored_detailed_ac_state", scenario

    renewable_result = result.get("renewables")
    electrolyzer_result = result.get("electrolyzers")
    if not isinstance(renewable_result, dict) or not isinstance(electrolyzer_result, dict):
        raise TopologyContractError(
            "E_TOPOLOGY_RESULT_INCOMPLETE",
            "archived result lacks dispatch schedules required for an exact AC topology snapshot",
            409,
        )
    # Forecast-driven C++ runs archive the study scenario and forecast
    # separately, while result.renewables/result.series contain the effective
    # power profiles actually dispatched. Reconstruct only those disclosed
    # effective profiles before AC replay; retaining the original profile here
    # would incorrectly reject a valid forecast-driven run or replay the wrong
    # loading condition.
    replay_scenario = deepcopy(scenario)
    replay_assets = {
        str(asset["id"]): asset for asset in replay_scenario["renewables"]
    }
    renewable_used: dict[str, list[float]] = {}
    for asset in scenario["renewables"]:
        asset_id = str(asset["id"])
        result_asset = renewable_result.get(asset_id) or {}
        values = _series(result_asset.get("used_kw"), periods)
        if values is None:
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE",
                f"result is missing renewable schedule for {asset['id']}",
                409,
            )
        effective_available = _series(result_asset.get("available_kw"), periods)
        if effective_available is not None:
            replay_assets[asset_id]["available_kw"] = effective_available
            maximum_available = max(effective_available, default=0.0)
            if maximum_available > float(replay_assets[asset_id]["rated_kw"]):
                raise TopologyContractError(
                    "E_TOPOLOGY_RESULT_INCONSISTENT",
                    f"effective available power exceeds the archived rating for {asset_id}",
                    409,
                )
        renewable_used[asset_id] = values
    result_series = result.get("series") if isinstance(result.get("series"), dict) else {}
    effective_load = _series(result_series.get("load_kw"), periods)
    if effective_load is not None:
        base_load = math.fsum(float(bus["p_load_kw"]) for bus in replay_scenario["buses"])
        if base_load <= 0.0:
            if any(abs(value) > 1e-9 for value in effective_load):
                raise TopologyContractError(
                    "E_TOPOLOGY_RESULT_INCONSISTENT",
                    "effective load cannot be allocated because archived base load is zero",
                    409,
                )
        else:
            replay_scenario["load_multiplier"] = [value / base_load for value in effective_load]
    electrolyzer_power: dict[str, list[float]] = {}
    for asset in scenario["electrolyzers"]:
        values = _series((electrolyzer_result.get(str(asset["id"])) or {}).get("power_kw"), periods)
        if values is None:
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE",
                f"result is missing electrolyzer schedule for {asset['id']}",
                409,
            )
        electrolyzer_power[str(asset["id"])] = values
    hydrogen_result = result.get("hydrogen") if isinstance(result.get("hydrogen"), dict) else {}
    compressor = _series(hydrogen_result.get("compressor_power_kw"), periods)
    if compressor is None:
        charge = _series(hydrogen_result.get("charge_kgph"), periods)
        discharge = _series(hydrogen_result.get("discharge_kgph"), periods)
        if charge is None or discharge is None:
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE",
                "result is missing compressor power and hydrogen charge/discharge schedules",
                409,
            )
        dt = float(scenario["time"]["step_hours"])
        if dt <= 0.0:
            raise TopologyContractError("E_TOPOLOGY_RESULT_INCOMPLETE", "invalid scenario time step", 409)
        compressor = [
            charge[t] * float(scenario["hydrogen"]["compressor_charge_kwh_per_kg"])
            + discharge[t] * float(scenario["hydrogen"]["compressor_discharge_kwh_per_kg"])
            for t in range(periods)
        ]
    try:
        replay = validate_ac(
            replay_scenario,
            renewable_used,
            electrolyzer_power,
            additional_load_by_bus_kw={
                int(replay_scenario["hydrogen"]["storage_bus"]): compressor
            },
        )
    except ACValidationError as exc:
        raise TopologyContractError(
            "E_TOPOLOGY_AC_REPLAY",
            "independent AC replay failed",
            409,
            details={"message": str(exc)},
        ) from exc
    return (
        replay,
        "independent_ac_replay_from_archived_dispatch_and_effective_profiles",
        replay_scenario,
    )


def _renewable_accounting(scenario: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    series = result.get("series") if isinstance(result.get("series"), dict) else {}
    periods = int(scenario["time"]["periods"])
    dt = float(scenario["time"]["step_hours"])
    available_series = _series(series.get("renewable_available_kw"), periods)
    used_series = _series(series.get("renewable_used_kw"), periods)
    curtailed_series = _series(series.get("renewable_curtailed_kw"), periods)
    source = "result.series"
    if available_series is not None and used_series is not None:
        available = math.fsum(available_series) * dt
        used = math.fsum(used_series) * dt
        curtailed = (
            math.fsum(curtailed_series) * dt
            if curtailed_series is not None
            else available - used
        )
    else:
        source = "result.metrics"
        required = (
            metrics.get("renewable_available_kwh"),
            metrics.get("renewable_used_kwh"),
            metrics.get("curtailment_kwh"),
        )
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in required):
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE",
                "result lacks renewable energy accounting fields",
                409,
            )
        available, used, curtailed = map(float, required)
    availability_epsilon_kwh = 1e-8
    has_available_energy = available > availability_epsilon_kwh
    computed_utilization = 100.0 * used / available if has_available_energy else None
    reported = metrics.get("renewable_utilization_pct")
    reported_value = (
        float(reported)
        if isinstance(reported, (int, float))
        and not isinstance(reported, bool)
        and math.isfinite(float(reported))
        else None
    )
    local_energy_raw = metrics.get("renewable_local_absorption_kwh")
    if (
        isinstance(local_energy_raw, (int, float))
        and not isinstance(local_energy_raw, bool)
        and math.isfinite(float(local_energy_raw))
    ):
        local_absorption = float(local_energy_raw)
        local_absorption_source = "result.metrics.renewable_local_absorption_kwh"
    else:
        exported_raw = metrics.get("grid_export_kwh")
        if (
            isinstance(exported_raw, (int, float))
            and not isinstance(exported_raw, bool)
            and math.isfinite(float(exported_raw))
        ):
            local_absorption = max(0.0, used - float(exported_raw))
            local_absorption_source = "derived: renewable_used_kwh - grid_export_kwh"
        elif not has_available_energy and abs(used) <= availability_epsilon_kwh:
            # Legacy/partial zero-resource archives may omit this absolute metric.
            local_absorption = 0.0
            local_absorption_source = "derived: zero renewable used"
        else:
            local_absorption = None
            local_absorption_source = "unavailable"

    computed_local_absorption_pct = (
        100.0 * local_absorption / available
        if has_available_energy and local_absorption is not None
        else None
    )
    reported_local_raw = metrics.get("renewable_local_absorption_pct")
    reported_local_value = (
        float(reported_local_raw)
        if isinstance(reported_local_raw, (int, float))
        and not isinstance(reported_local_raw, bool)
        and math.isfinite(float(reported_local_raw))
        else None
    )

    balance_residual = available - used - curtailed
    balance_consistent = abs(balance_residual) <= max(1e-6, abs(available) * 1e-8)
    utilization_reported_consistent = (
        reported_value is None
        if computed_utilization is None
        else reported_value is not None
        and math.isclose(computed_utilization, reported_value, rel_tol=1e-8, abs_tol=1e-7)
    )
    local_absorption_reported_consistent = (
        reported_local_value is None
        if computed_local_absorption_pct is None
        else reported_local_value is not None
        and math.isclose(
            computed_local_absorption_pct,
            reported_local_value,
            rel_tol=1e-8,
            abs_tol=1e-7,
        )
    )
    consistent = (
        balance_consistent
        and utilization_reported_consistent
        and local_absorption_reported_consistent
    )
    return {
        "source": source,
        "available_kwh": available,
        "used_kwh": used,
        "curtailed_kwh": curtailed,
        "balance_residual_kwh": balance_residual,
        "utilization_pct": computed_utilization,
        "reported_utilization_pct": reported_value,
        "reported_consistent": consistent,
        "utilization_reported_consistent": utilization_reported_consistent,
        "formula": "100 * renewable_used_kwh / renewable_available_kwh",
        "scope": "renewable utilization includes local use and grid export",
        "zero_available_rule": "N/A (null), never 100%",
        "is_exactly_full_utilization_within_tolerance": (
            computed_utilization is not None
            and abs(computed_utilization - 100.0) <= 1e-7
            and abs(curtailed) <= max(1e-6, abs(available) * 1e-8)
        ),
        "local_absorption_kwh": local_absorption,
        "local_absorption_kwh_source": local_absorption_source,
        "local_absorption_pct": computed_local_absorption_pct,
        "reported_local_absorption_pct": reported_local_value,
        "local_absorption_reported_consistent": local_absorption_reported_consistent,
        "local_absorption_formula": (
            "100 * renewable_local_absorption_kwh / renewable_available_kwh"
        ),
        "availability_epsilon_kwh": availability_epsilon_kwh,
    }


def topology_result_snapshot(
    scenario: Any,
    result: Any,
    *,
    period: int,
    run_id: str,
    source_timestamp: str | None,
    archive_status: str | None,
) -> dict[str, Any]:
    """Create one truthful node/branch snapshot for an archived run."""

    if not isinstance(scenario, dict) or not isinstance(result, dict):
        raise TopologyContractError(
            "E_TOPOLOGY_RESULT_INCOMPLETE", "archived run lacks scenario or result", 409
        )
    report = validate_scenario(scenario)
    if report["errors"]:
        raise TopologyContractError(
            "E_TOPOLOGY_RESULT_SCENARIO", "archived scenario is invalid", 409, details=report
        )
    periods = int(scenario["time"]["periods"])
    if isinstance(period, bool) or not isinstance(period, int) or not 0 <= period < periods:
        raise TopologyContractError(
            "E_TOPOLOGY_PERIOD",
            f"period must be an integer in 0..{periods - 1}",
        )
    ac, value_source, effective_scenario = _replay_ac_state(scenario, result)
    bus_state_by_bus = ac["bus_state_by_bus"]
    line_state_by_line = ac["line_state_by_line"]
    voltage_map = ac.get("voltage_by_bus_pu") or {}
    loading_map = ac.get("line_loading_by_line_ratio") or {}
    labels = scenario["time"].get("labels") or list(result.get("labels") or [])
    slack_bus = int(scenario["base"]["slack_bus"])
    slack_setpoint = float(scenario["model"].get("slack_voltage_pu", 1.0))

    nodes: list[dict[str, Any]] = []
    for bus in sorted(scenario["buses"], key=lambda item: int(item["id"])):
        bus_id = int(bus["id"])
        values = _series(voltage_map.get(str(bus_id)), periods)
        states = bus_state_by_bus.get(str(bus_id))
        if values is None or not isinstance(states, list) or len(states) != periods:
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE",
                f"AC result lacks complete bus state for Bus {bus_id}",
                409,
            )
        state = states[period]
        if not isinstance(state, dict):
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE", f"invalid AC bus state for Bus {bus_id}", 409
            )
        nodes.append(
            {
                "bus_id": bus_id,
                "is_slack": bus_id == slack_bus,
                "voltage_pu": float(values[period]),
                "voltage_min_pu": min(values),
                "voltage_max_pu": max(values),
                "voltage_angle_deg": state.get("voltage_angle_deg"),
                "within_limits": state.get("voltage_within_limits"),
                "voltage_limits_pu": state.get("voltage_limits_pu"),
                "load_kw": state.get("load_kw"),
                "load_kvar": state.get("load_kvar"),
                "renewable_generation_kw": state.get("renewable_generation_kw"),
                "electrolyzer_load_kw": state.get("electrolyzer_load_kw"),
                "additional_load_kw": state.get("additional_load_kw"),
                "net_injection_kw": state.get("net_injection_kw"),
                "net_injection_kvar": state.get("net_injection_kvar"),
                "value_source": value_source,
            }
        )

    branches: list[dict[str, Any]] = []
    for branch in scenario["branches"]:
        branch_id = str(branch["id"])
        states = line_state_by_line.get(branch_id)
        values = _series(loading_map.get(branch_id), periods)
        if values is None or not isinstance(states, list) or len(states) != periods:
            raise TopologyContractError(
                "E_TOPOLOGY_RESULT_INCOMPLETE",
                f"AC result lacks complete branch state for {branch_id}",
                409,
            )
        state = states[period]
        signed_p = _finite_number(state.get("from_p_kw"), f"line_state[{branch_id}].from_p_kw")
        direction = "from_to" if signed_p > 1e-9 else "to_from" if signed_p < -1e-9 else "zero"
        branches.append(
            {
                "branch_id": branch_id,
                "from_bus": int(branch["from_bus"]),
                "to_bus": int(branch["to_bus"]),
                "loading_pct": float(values[period]) * 100.0,
                "loading_max_pct": max(values) * 100.0,
                "p_kw": signed_p,
                "q_kvar": _finite_number(
                    state.get("from_q_kvar"), f"line_state[{branch_id}].from_q_kvar"
                ),
                "direction": direction,
                "from_p_kw": state.get("from_p_kw"),
                "from_q_kvar": state.get("from_q_kvar"),
                "to_p_kw": state.get("to_p_kw"),
                "to_q_kvar": state.get("to_q_kvar"),
                "active_loss_kw": state.get("active_loss_kw"),
                "reactive_loss_kvar": state.get("reactive_loss_kvar"),
                "within_rating": state.get("within_rating"),
                "rating_mva": state.get("rating_mva", branch.get("s_max_mva")),
                "value_source": value_source,
            }
        )

    period_min_node = min(nodes, key=lambda item: (item["voltage_pu"], item["bus_id"]))
    period_max_node = max(nodes, key=lambda item: (item["voltage_pu"], -item["bus_id"]))
    non_slack_nodes = [item for item in nodes if not item["is_slack"]]
    period_non_slack_min = (
        min(non_slack_nodes, key=lambda item: (item["voltage_pu"], item["bus_id"]))
        if non_slack_nodes
        else None
    )
    period_non_slack_max = (
        max(non_slack_nodes, key=lambda item: (item["voltage_pu"], -item["bus_id"]))
        if non_slack_nodes
        else None
    )
    all_slack_values = _series(voltage_map.get(str(slack_bus)), periods) or []
    slack_is_fixed = bool(
        len(all_slack_values) == periods
        and all(abs(value - slack_setpoint) <= 1e-10 for value in all_slack_values)
    )
    max_is_slack_all_periods = bool(
        slack_is_fixed
        and all(
            all_slack_values[t]
            >= max(float(voltage_map[str(bus_id)][t]) for bus_id in map(int, voltage_map)) - 1e-10
            for t in range(periods)
        )
    )
    return {
        "contract_version": TOPOLOGY_RESULT_CONTRACT_VERSION,
        "run_id": run_id,
        "source": "archived_run_result",
        "source_timestamp": source_timestamp,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": result.get("status") or archive_status,
        "archive_status": archive_status,
        "scenario_sha256": canonical_sha256(scenario),
        "effective_ac_input_sha256": canonical_sha256(effective_scenario),
        "effective_ac_input_scope": (
            "archived scenario topology/device parameters plus effective load and renewable "
            "profiles disclosed by the archived dispatch result"
        ),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "period": {
            "index": period,
            "label": labels[period] if period < len(labels) else str(period),
            "step_hours": float(scenario["time"]["step_hours"]),
        },
        "ac": {
            "value_source": value_source,
            "method": ac.get("method") or "archived native AC backward-forward sweep",
            "passed": ac.get("passed"),
            "status": ac.get("status") or ("PASSED" if ac.get("passed") is True else "FAILED"),
            "slack": {
                "bus_id": slack_bus,
                "setpoint_voltage_pu": slack_setpoint,
                "is_fixed_reference": slack_is_fixed,
                "dominates_maximum_all_periods": max_is_slack_all_periods,
                "disclosure": (
                    "The slack voltage is a fixed model boundary. A constant all-network maximum "
                    "is expected when every non-slack voltage remains below this setpoint."
                ),
            },
            "period_extrema": {
                "minimum": {
                    "bus_id": period_min_node["bus_id"],
                    "voltage_pu": period_min_node["voltage_pu"],
                },
                "maximum_including_slack": {
                    "bus_id": period_max_node["bus_id"],
                    "voltage_pu": period_max_node["voltage_pu"],
                },
                "minimum_non_slack": (
                    {
                        "bus_id": period_non_slack_min["bus_id"],
                        "voltage_pu": period_non_slack_min["voltage_pu"],
                    }
                    if period_non_slack_min is not None
                    else None
                ),
                "maximum_non_slack": (
                    {
                        "bus_id": period_non_slack_max["bus_id"],
                        "voltage_pu": period_non_slack_max["voltage_pu"],
                    }
                    if period_non_slack_max is not None
                    else None
                ),
            },
            "power_sign_convention": (
                "branch p_kw/q_kvar are signed at the configured from_bus end; positive p_kw is from_to"
            ),
        },
        "renewable_accounting": _renewable_accounting(scenario, result),
        "nodes": nodes,
        "branches": branches,
        "devices": topology_inventory(scenario)["devices"],
    }
