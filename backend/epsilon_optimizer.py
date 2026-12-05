"""Deterministic epsilon-constraint Pareto optimizer aligned with the final application.

The final project materials specify repeated auditable MILP solves for the
multi-objective front.  The primary objective is operating cost; renewable
curtailment is bounded by epsilon and swept across its feasible range.  Every
returned point carries a HiGHS MIP certificate and an independent AC snapshot.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

import highspy
import pyomo.environ as pyo
from pyomo.opt import TerminationCondition

from .optimizer import (
    MODEL_VERSION,
    MULTIOBJECTIVE_VERSION,
    OptimizationError,
    _configure_application_objective,
    _extract_solution,
    _model_statistics,
    _native_highs_info,
    _value,
    build_model,
    constraint_residuals,
)


def _termination_acceptable(value: Any) -> bool:
    return value in (
        TerminationCondition.optimal,
        TerminationCondition.maxTimeLimit,
        TerminationCondition.feasible,
    )


def _solve_point(
    case: dict[str, Any],
    *,
    objective_mode: str,
    epsilon_curtailment_kwh: float | None,
    time_limit_s: float,
    mip_gap: float,
    seed: int,
) -> dict[str, Any]:
    started = time.perf_counter()
    build_started = time.perf_counter()
    model, context = build_model(case)
    _configure_application_objective(
        model,
        context,
        objective_mode=objective_mode,
        epsilon_curtailment_kwh=epsilon_curtailment_kwh,
    )
    build_seconds = time.perf_counter() - build_started

    solver = pyo.SolverFactory("highs")
    if not solver.available(exception_flag=False):
        raise OptimizationError("HiGHS unavailable for epsilon-constraint Pareto optimization")
    solver.options["mip_rel_gap"] = float(mip_gap)
    solver.options["time_limit"] = max(1.0, float(time_limit_s))
    solver.options["threads"] = 1
    solver.options["random_seed"] = int(seed)
    solver.options["log_to_console"] = False

    solve_started = time.perf_counter()
    try:
        results = solver.solve(model, tee=False, load_solutions=False)
    except Exception as exc:  # pragma: no cover - solver boundary
        return {
            "feasible": False,
            "error": f"{type(exc).__name__}: {exc}",
            "build_seconds": build_seconds,
            "solve_seconds": time.perf_counter() - solve_started,
        }
    solve_seconds = time.perf_counter() - solve_started
    native = _native_highs_info(solver)
    termination = results.solver.termination_condition
    if len(results.solution) == 0 or not _termination_acceptable(termination):
        return {
            "feasible": False,
            "termination_condition": str(termination),
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
            "best_bound": native.get("mip_dual_bound"),
            "mip_gap": native.get("mip_gap"),
        }
    try:
        model.solutions.load_from(results)
    except Exception as exc:
        return {
            "feasible": False,
            "error": f"load failed: {exc}",
            "termination_condition": str(termination),
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
        }

    residuals = constraint_residuals(model)
    numerical_ok = (
        residuals["max_constraint_violation"] <= 1e-6
        and residuals["max_variable_bound_violation"] <= 1e-6
        and residuals["max_integrality_violation"] <= 1e-6
    )
    if not numerical_ok:
        return {
            "feasible": False,
            "error": "MILP incumbent failed numerical acceptance",
            "termination_condition": str(termination),
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
            "residuals": residuals,
        }

    extracted = _extract_solution(model, context, case)
    metrics = extracted.get("metrics") or {}
    multi = metrics.get("multiobjective") or {}
    electrolyzer_schedule = {
        asset_id: list(data.get("power_kw") or [])
        for asset_id, data in (extracted.get("electrolyzers") or {}).items()
    }
    renewable_schedule = {
        asset_id: list(data.get("used_kw") or [])
        for asset_id, data in (extracted.get("renewables") or {}).items()
    }
    return {
        "feasible": True,
        "objective_mode": objective_mode,
        "epsilon_curtailment_kwh": epsilon_curtailment_kwh,
        "objectives": {
            "dispatch_cost_yuan": float(metrics.get("dispatch_cost_yuan", _value(model.application_dispatch_cost_yuan))),
            "curtailment_kwh": float(multi.get("curtailment_kwh", _value(model.mo_curtailment_kwh))),
            "voltage_deviation_pu2h": float(multi.get("voltage_deviation_pu2h", _value(model.mo_voltage_deviation_pu2h))),
        },
        "electrolyzer_schedule_kw": electrolyzer_schedule,
        "renewable_used_kw": renewable_schedule,
        "ac_snapshot": {
            "passed": bool((extracted.get("ac_validation") or {}).get("passed")),
            "min_voltage_pu": metrics.get("ac_voltage_min_pu"),
            "max_voltage_pu": metrics.get("ac_voltage_max_pu"),
            "max_line_loading_pct": metrics.get("ac_max_line_loading_pct"),
            "loss_kwh": metrics.get("ac_total_loss_kwh"),
        },
        "certificate": {
            "solver": "HiGHS",
            "solver_version": highspy.Highs().version(),
            "termination_condition": str(termination),
            "objective_value": _value(model.total_cost),
            "best_bound": native.get("mip_dual_bound"),
            "mip_gap": native.get("mip_gap"),
            "mip_node_count": native.get("mip_node_count"),
            "model_size": _model_statistics(model),
            "residuals": residuals,
            "build_seconds": build_seconds,
            "solve_seconds": solve_seconds,
            "total_seconds": time.perf_counter() - started,
        },
    }


def _dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ao, bo = a["objectives"], b["objectives"]
    av = (float(ao["dispatch_cost_yuan"]), float(ao["curtailment_kwh"]))
    bv = (float(bo["dispatch_cost_yuan"]), float(bo["curtailment_kwh"]))
    return all(x <= y + 1e-8 for x, y in zip(av, bv)) and any(x < y - 1e-8 for x, y in zip(av, bv))


def _pareto_filter(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[float, float], dict[str, Any]] = {}
    for point in points:
        if not point.get("feasible"):
            continue
        o = point["objectives"]
        key = (round(float(o["dispatch_cost_yuan"]), 6), round(float(o["curtailment_kwh"]), 6))
        current = unique.get(key)
        if current is None or bool(point.get("ac_snapshot", {}).get("passed")):
            unique[key] = point
    candidates = list(unique.values())
    kept = [point for point in candidates if not any(other is not point and _dominates(other, point) for other in candidates)]
    kept.sort(key=lambda p: (float(p["objectives"]["curtailment_kwh"]), float(p["objectives"]["dispatch_cost_yuan"])))
    return kept


def _select_balanced(points: list[dict[str, Any]]) -> int:
    pool = [idx for idx, point in enumerate(points) if point.get("ac_snapshot", {}).get("passed")]
    if not pool:
        pool = list(range(len(points)))
    costs = [float(points[idx]["objectives"]["dispatch_cost_yuan"]) for idx in pool]
    curts = [float(points[idx]["objectives"]["curtailment_kwh"]) for idx in pool]
    cmin, cmax = min(costs), max(costs)
    rmin, rmax = min(curts), max(curts)
    cspan = max(1e-9, cmax - cmin)
    rspan = max(1e-9, rmax - rmin)
    return min(
        pool,
        key=lambda idx: math.hypot(
            (float(points[idx]["objectives"]["dispatch_cost_yuan"]) - cmin) / cspan,
            (float(points[idx]["objectives"]["curtailment_kwh"]) - rmin) / rspan,
        ),
    )


def run_epsilon_pareto(
    case: dict[str, Any],
    *,
    pareto_points: int = 7,
    total_time_limit_s: float = 180.0,
    mip_gap: float = 0.002,
    seed: int = 20260411,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Generate a cost-curtailment Pareto front with repeated certified MILPs."""

    if isinstance(pareto_points, bool) or not 4 <= int(pareto_points) <= 12:
        raise OptimizationError("pareto_points must be an integer in [4, 12]")
    if not math.isfinite(float(total_time_limit_s)) or float(total_time_limit_s) < 20:
        raise OptimizationError("epsilon Pareto time budget must be at least 20 seconds")
    if not math.isfinite(float(mip_gap)) or not 0 <= float(mip_gap) <= 0.2:
        raise OptimizationError("epsilon Pareto mip_gap must be in [0, 0.2]")

    started = time.perf_counter()
    deadline = started + float(total_time_limit_s)
    requested_solves = int(pareto_points) + 2
    # Anchors define the feasible epsilon interval and therefore receive a
    # larger protected budget.  Sweep points may finish at a looser actual
    # MIP gap when the global wall-clock budget is exhausted, but no point is
    # synthesised or interpolated.
    anchor_limit = max(12.0, min(40.0, float(total_time_limit_s) * 0.24))
    nominal_limit = max(7.0, min(32.0, float(total_time_limit_s) / max(requested_solves, 1) * 1.30))
    attempts: list[dict[str, Any]] = []

    def solve(label: str, mode: str, epsilon: float | None, index: int, *, protected: bool = False) -> dict[str, Any]:
        remaining = deadline - time.perf_counter()
        if remaining < 2.0:
            return {"feasible": False, "error": "Pareto time budget exhausted", "label": label}
        requested_limit = anchor_limit if protected else nominal_limit
        point = _solve_point(
            case,
            objective_mode=mode,
            epsilon_curtailment_kwh=epsilon,
            time_limit_s=min(requested_limit, max(2.0, remaining - 0.5)),
            mip_gap=mip_gap,
            seed=seed + index,
        )
        point["label"] = label
        attempts.append(point)
        if progress:
            progress({
                "stage": label,
                "solve_index": len(attempts),
                "requested_solves": requested_solves,
                "feasible": bool(point.get("feasible")),
                "elapsed_seconds": time.perf_counter() - started,
            })
        return point

    cost_anchor = solve("最小运行成本锚点", "application_cost", None, 1, protected=True)
    if not cost_anchor.get("feasible"):
        raise OptimizationError(f"epsilon-constraint cost anchor failed: {cost_anchor.get('termination_condition') or cost_anchor.get('error') or 'no MILP incumbent'}")
    curtail_anchor = solve("最小弃风弃光锚点", "curtailment", None, 2, protected=True)
    if not curtail_anchor.get("feasible"):
        raise OptimizationError(f"epsilon-constraint curtailment anchor failed: {curtail_anchor.get('termination_condition') or curtail_anchor.get('error') or 'no MILP incumbent'}")

    e_cost = float(cost_anchor["objectives"]["curtailment_kwh"])
    e_min = float(curtail_anchor["objectives"]["curtailment_kwh"])
    if e_cost < e_min:
        e_min, e_cost = e_cost, e_min
    tolerance = max(1e-5, abs(e_min) * 1e-7)
    if e_cost - e_min <= tolerance:
        epsilon_levels = [e_cost]
    else:
        epsilon_levels = [e_min + (e_cost - e_min) * idx / (pareto_points - 1) for idx in range(pareto_points)]

    sweep: list[dict[str, Any]] = []
    for idx, epsilon in enumerate(epsilon_levels):
        if deadline - time.perf_counter() < 2.0:
            break
        # A tiny outward tolerance avoids declaring the curtailment anchor
        # infeasible because of solver feasibility tolerances.
        safe_epsilon = float(epsilon + max(1e-5, abs(epsilon) * 2e-7))
        point = solve(f"ε 约束 {idx + 1}/{len(epsilon_levels)}", "application_cost", safe_epsilon, 100 + idx)
        if point.get("feasible"):
            sweep.append(point)

    pareto = _pareto_filter(sweep + [cost_anchor, curtail_anchor])
    if not pareto:
        raise OptimizationError("epsilon-constraint sweep produced no feasible Pareto point")
    selected_index = _select_balanced(pareto)

    summaries: list[dict[str, Any]] = []
    for index, point in enumerate(pareto):
        summaries.append({
            "id": f"P{index + 1:02d}",
            # Anchor solves have no explicit epsilon.  Store their achieved
            # curtailment as a replayable budget so every UI point can be
            # independently re-solved by the backend.
            "epsilon_curtailment_kwh": (
                point.get("epsilon_curtailment_kwh")
                if point.get("epsilon_curtailment_kwh") is not None
                else float(point["objectives"]["curtailment_kwh"]) + max(1e-5, abs(float(point["objectives"]["curtailment_kwh"])) * 2e-7)
            ),
            "objectives": point["objectives"],
            "ac_snapshot": point.get("ac_snapshot"),
            "certificate": point.get("certificate"),
            "electrolyzer_schedule_kw": point.get("electrolyzer_schedule_kw"),
            "renewable_used_kw": point.get("renewable_used_kw"),
        })
    selected = dict(summaries[selected_index])
    selected["selection"] = "balanced_normalized_cost_curtailment"

    return {
        "algorithm": {
            "name": "ε-constraint MILP Pareto",
            "version": MULTIOBJECTIVE_VERSION,
            "primary_objective": "dispatch_cost_yuan",
            "epsilon_objective": "curtailment_kwh",
            "network_security": "hard voltage and apparent-power constraints",
            "solver": "HiGHS",
            "requested_points": int(pareto_points),
            "returned_points": len(summaries),
        },
        "anchors": {
            "minimum_cost": {
                "objectives": cost_anchor["objectives"],
                "certificate": cost_anchor.get("certificate"),
            },
            "minimum_curtailment": {
                "objectives": curtail_anchor["objectives"],
                "certificate": curtail_anchor.get("certificate"),
            },
        },
        "pareto": summaries,
        "selected": selected,
        "search_audit": {
            "model_version": MODEL_VERSION,
            "real_milp_solves": len(attempts),
            "feasible_milp_solves": sum(1 for point in attempts if point.get("feasible")),
            "requested_sweep_points": int(pareto_points),
            "completed_sweep_points": len(sweep),
            "total_seconds": time.perf_counter() - started,
            "time_budget_s": float(total_time_limit_s),
            "mip_gap_target": float(mip_gap),
            "synthetic_pareto_points": 0,
        },
    }
