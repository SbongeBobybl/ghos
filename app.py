"""Flask API and SQLite audit trail for the dispatch platform."""

from __future__ import annotations

import csv
from contextlib import contextmanager
import hashlib
import io
import json
import math
import os
import importlib.util
import sqlite3
import subprocess
import sys
import time
import threading
import uuid
import weakref
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from flask import Flask, Response, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException
from backend.attribution import project_attribution
from backend.runtime_paths import runtime_data_dir

from backend.science_contract import CASE_HASH_ALGORITHM, MODEL_VERSION, MULTIOBJECTIVE_VERSION, canonical_sha256
from backend.audit_runtime import AuditEnvironmentMissing, CertifiedAuditError, audit_status, optimize_certified, run_pareto_certified
from backend.native_engine import NativeEngineError, native_engine
from backend.realtime_state import intraday_failure_message
from backend.progress import (
    ProgressConflictError,
    ProgressIdError,
    ProgressRegistry,
    validate_progress_id,
)
from backend.data_hub import (
    CONVERSION_FIELDS,
    DEFAULT_DB as DEFAULT_DATA_DATABASE,
    DataHubError,
    MEASUREMENT_FIELDS,
    actual_series_for_day,
    build_online_history,
    data_status,
    fetch_online_current,
    fetch_online_day_ahead_weather,
    fetch_online_intraday_weather,
    get_config as get_data_config,
    ingest_gateway_measurement,
    ingest_http_measurement,
    ingest_measurement,
    init_data_hub,
    intraday_forecast_issues,
    latest_device_measurement,
    latest_measurement,
    live_dispatch_snapshot,
    quarter_hour_baseline,
    save_intraday_forecast_issue,
    save_live_dispatch_snapshot,
    update_config as update_data_config,
    resolve_timezone,
)
from backend.intraday_forecast import FORECAST_STEPS, ISSUE_STEPS, MPC_STEPS, build_intraday_issue, replay_intraday_issues
from backend.device_io import (
    DEFAULT_CONFIG_PATH as DEFAULT_DEVICE_CONFIG,
    DeviceIOError,
    acquisition_manager,
    device_status,
    load_device_config,
    mqtt_ingestion_manager,
    save_device_config,
    simulate_measurement,
)
from backend.scenario import default_scenario, validate_scenario
from backend.technology_comparison import build_storage_role_comparison
from backend.experiments import (
    EXPERIMENT_COMPARISON_MODEL_VERSION,
    EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
    ExperimentError,
    SCHEMES,
    STRESS_TYPES,
    compact_result,
    delta_summary,
    experiment_result,
    experiment_variant_cache_contract,
    experiment_variant_cache_key,
    electrolyzer_schedule_from_result,
    flexibility_challenge_scenario,
    scheme_scenario,
    stress_scenario,
    visual_result,
)
from backend.scenario_library import (
    ScenarioLibraryError,
    apply_transform,
    create_scenario,
    decode_json_strict,
    delete_scenario,
    get_scenario as get_library_scenario,
    import_csv_scenario,
    import_json_scenario,
    list_scenarios as list_library_scenarios,
    migrate_scenario_library,
    update_scenario,
    validate_units,
)
from backend.topology_contract import (
    TopologyContractError,
    apply_topology_operations,
    topology_inventory,
    topology_result_snapshot,
)


ROOT = Path(__file__).resolve().parent
DEFAULT_DATABASE = runtime_data_dir() / "runs.sqlite3"

from backend.forecast_capacity import forecast_capacity_error
LEGACY_CASE_HASH_ALGORITHM = "json-sortkeys-sha256-v0"
DAY_AHEAD_CACHE_SCHEMA_VERSION = "day-ahead-result-cache-v1"


def _isolated_forecast_python() -> Path | None:
    """Return the dedicated short-path PyTorch interpreter when installed.

    The forecast environment intentionally lives outside the project directory on
    Windows. PyTorch wheels contain deeply nested files; keeping the environment
    under LocalAppData avoids WinError 206 when the project itself is stored in a
    long competition-directory path.
    """
    if getattr(sys, "frozen", False):
        return None  # Standalone builds carry their own CPU PyTorch.
    pointer = runtime_data_dir() / "forecast_python.txt"
    candidates: list[Path] = []
    if pointer.is_file():
        try:
            raw = pointer.read_text(encoding="ascii", errors="ignore").strip()
            if raw:
                candidates.append(Path(raw))
        except OSError:
            pass
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or os.environ.get("USERPROFILE")
        if local:
            candidates.append(Path(local) / "HGP" / "F" / "Scripts" / "python.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _run_lstm_forecast(scenario: dict[str, Any], history: dict[str, Any]) -> dict[str, Any]:
    """Run LSTM without making PyTorch a Flask-startup dependency."""
    # If this Flask interpreter already has torch, use it directly.
    if importlib.util.find_spec("torch") is not None:
        from backend.lstm_forecast import forecast_day_ahead
        return forecast_day_ahead(scenario, history)

    forecast_python = _isolated_forecast_python()
    if forecast_python is None:
        from backend.lstm_forecast import ForecastEnvironmentMissing
        raise ForecastEnvironmentMissing(
            "PyTorch LSTM 环境尚未安装。请运行 tools/setup/REPAIR_LSTM.bat；预测环境会安装到短路径 LocalAppData\\HGP\\F，避免 Windows 路径过长。"
        )

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    completed = subprocess.run(
        [str(forecast_python), "-m", "backend.forecast_worker"],
        input=json.dumps({"scenario": scenario, "history": history}, ensure_ascii=False, allow_nan=False),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        timeout=900,
        creationflags=flags,
    )
    try:
        payload = json.loads(completed.stdout.strip() or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"LSTM worker returned invalid output (exit={completed.returncode}): {completed.stderr[-1200:]}"
        ) from exc
    if not payload.get("ok"):
        message = str(payload.get("error") or completed.stderr or "LSTM worker failed")
        kind = payload.get("kind")
        if kind == "data":
            from backend.lstm_forecast import ForecastDataError
            raise ForecastDataError(message)
        if kind == "environment":
            from backend.lstm_forecast import ForecastEnvironmentMissing
            raise ForecastEnvironmentMissing(message)
        raise RuntimeError(message)
    return payload["result"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _finite_series_error(
    values: Any,
    periods: int,
    path: str,
    *,
    maximum_kw: float | None = None,
) -> str | None:
    """Validate a power series without coercing strings, booleans or missing data."""

    if not isinstance(values, list) or len(values) != periods:
        return f"{path} must contain exactly {periods} values"
    for index, raw in enumerate(values):
        if not isinstance(raw, (int, float)) or isinstance(raw, bool):
            return f"{path}[{index}] must be a finite numeric kW value"
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return f"{path}[{index}] must be a finite numeric kW value"
        if not math.isfinite(value) or value < 0.0:
            return f"{path}[{index}] must be finite and nonnegative"
        if maximum_kw is not None and value > maximum_kw + 1e-6:
            return f"{path}[{index}] exceeds installed capacity ({maximum_kw:g} kW)"
    return None


def _forecast_contract_error(forecast: Any, scenario: dict[str, Any]) -> str | None:
    if not isinstance(forecast, dict):
        return "forecast must be an object"
    periods = int(scenario["time"]["periods"])
    capacities = {"wind": 0.0, "pv": 0.0}
    for asset in scenario.get("renewables") or []:
        kind = str(asset.get("kind") or "").lower()
        if kind in capacities:
            capacities[kind] += float(asset["rated_kw"])
    if any(not math.isfinite(value) for value in capacities.values()):
        return "aggregate renewable capacity must be finite"
    for name in ("wind", "pv", "load"):
        item = forecast.get(name)
        if not isinstance(item, dict):
            return f"forecast.{name} must be an object"
        error = _finite_series_error(
            item.get("forecast"),
            periods,
            f"forecast.{name}.forecast",
            maximum_kw=capacities.get(name),
        )
        if error:
            return error
    return forecast_capacity_error(forecast, scenario)


def _fixed_intraday_grid_error(scenario: dict[str, Any]) -> str | None:
    """The native rolling controller is specifically 24 hourly points -> 96 quarters."""

    time_spec = scenario["time"]
    if int(time_spec["periods"]) != 24 or not math.isclose(
        float(time_spec["step_hours"]), 1.0, rel_tol=0.0, abs_tol=1e-12
    ):
        return "fixed 15-minute MPC requires a 24 x 1-hour day-ahead scenario grid"
    return None


def _electrolyzer_schedule_error(
    schedule: Any,
    scenario: dict[str, Any],
    *,
    nested_records: bool,
) -> str | None:
    if not isinstance(schedule, dict):
        return "electrolyzer schedule must be an object"
    periods = int(scenario["time"]["periods"])
    expected_ids = {str(asset["id"]) for asset in scenario.get("electrolyzers") or []}
    unknown = sorted(set(schedule) - expected_ids)
    if unknown:
        return f"electrolyzer schedule contains unknown ids: {', '.join(unknown)}"
    for asset in scenario.get("electrolyzers") or []:
        asset_id = str(asset["id"])
        record = schedule.get(asset_id)
        values = record.get("power_kw") if nested_records and isinstance(record, dict) else record
        maximum = max(float(point["p_kw"]) for point in asset["breakpoints"])
        error = _finite_series_error(
            values,
            periods,
            f"electrolyzer_schedule.{asset_id}",
            maximum_kw=maximum,
        )
        if error:
            return error
    return None


def _finite_option(value: Any, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _bounded_int_option(value: Any, name: str, lower: int, upper: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not lower <= value <= upper:
        raise ValueError(f"{name} must be an integer in [{lower}, {upper}]")
    return value


@contextmanager
def _connect(database: str | Path):
    connection = sqlite3.connect(str(database), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_database(database: str | Path) -> None:
    path = Path(database)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _connect(path) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                case_sha256 TEXT,
                model_version TEXT NOT NULL,
                request_json TEXT NOT NULL,
                result_json TEXT,
                error_text TEXT
            )
            """
        )
        migrate_scenario_library(connection)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS experiments (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                experiment_type TEXT NOT NULL,
                name TEXT NOT NULL,
                base_case_sha256 TEXT NOT NULL,
                definition_json TEXT NOT NULL,
                result_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS experiment_variant_cache (
                cache_key TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                last_accessed_at TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0,
                scenario_sha256 TEXT NOT NULL,
                variant TEXT NOT NULL,
                operation TEXT NOT NULL,
                dispatch_model_version TEXT NOT NULL,
                comparison_model_version TEXT NOT NULL,
                contract_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                result_sha256 TEXT NOT NULL,
                source_run_id TEXT,
                source_experiment_id TEXT
            )
            """
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS idx_experiment_variant_cache_case
               ON experiment_variant_cache(scenario_sha256, variant)"""
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS day_ahead_result_cache (
                cache_key TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                last_accessed_at TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0,
                contract_json TEXT NOT NULL,
                result_json TEXT NOT NULL,
                result_sha256 TEXT NOT NULL,
                source_run_id TEXT NOT NULL
            )
            """
        )


def _record_started(database: str | Path, run_id: str, payload: dict[str, Any]) -> None:
    with _connect(database) as connection:
        connection.execute(
            """INSERT INTO runs
               (id, created_at, status, model_version, request_json)
               VALUES (?, ?, ?, ?, ?)""",
            (run_id, _now(), "RUNNING", MODEL_VERSION, json.dumps(payload, ensure_ascii=False)),
        )


def _record_finished(database: str | Path, run_id: str, result: dict[str, Any]) -> None:
    error_value = result.get("error")
    if error_value is not None and not isinstance(error_value, str):
        error_value = json.dumps(error_value, ensure_ascii=False)
    with _connect(database) as connection:
        cursor = connection.execute(
            """UPDATE runs
               SET finished_at=?, status=?, case_sha256=?, result_json=?, error_text=?
               WHERE id=?""",
            (
                _now(),
                result.get("status", "INTERNAL_ERROR"),
                result.get("case_sha256"),
                json.dumps(result, ensure_ascii=False),
                error_value,
                run_id,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError(f"run archive row does not exist: {run_id}")


def _error(code: str, message: str, status_code: int, *, details: Any = None):
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        payload["error"]["details"] = details
    return jsonify(payload), status_code


def _canonical_sha256(value: Any) -> str:
    return canonical_sha256(value)


def _legacy_json_sha256(value: Any) -> str:
    """Recompute the pre-v1.2 archive fingerprint for provenance detection."""

    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _case_hash_audit(run: dict[str, Any]) -> dict[str, Any]:
    """Identify and verify the algorithm used by an archived case hash."""

    result = run.get("result") if isinstance(run.get("result"), dict) else {}
    request_value = run.get("request") if isinstance(run.get("request"), dict) else {}
    scenario = request_value.get("scenario")
    archived_hash = run.get("case_sha256")
    declared = result.get("case_hash_algorithm")
    if not isinstance(archived_hash, str) or scenario is None:
        return {"algorithm": declared or "unknown", "verified_against_scenario": None}

    if declared == CASE_HASH_ALGORITHM:
        verified = archived_hash == canonical_sha256(scenario)
        return {"algorithm": declared, "verified_against_scenario": verified}
    if declared == LEGACY_CASE_HASH_ALGORITHM:
        verified = archived_hash == _legacy_json_sha256(scenario)
        return {"algorithm": declared, "verified_against_scenario": verified}
    if isinstance(declared, str) and declared:
        return {"algorithm": declared, "verified_against_scenario": None}

    if archived_hash == canonical_sha256(scenario):
        return {"algorithm": CASE_HASH_ALGORITHM, "verified_against_scenario": True}
    if archived_hash == _legacy_json_sha256(scenario):
        return {"algorithm": LEGACY_CASE_HASH_ALGORITHM, "verified_against_scenario": True}
    return {"algorithm": "unknown", "verified_against_scenario": False}


def _internal_error(
    app: Flask,
    exc: BaseException,
    *,
    context: str,
    run_id: str | None = None,
    diagnostic_result: dict[str, Any] | None = None,
):
    """Log an internal failure under an opaque id without exposing internals."""

    error_id = str(uuid.uuid4())
    app.logger.error(
        "%s; error_id=%s; run_id=%s",
        context,
        error_id,
        run_id or "-",
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    body: dict[str, Any] = {
        "error": {
            "code": "E_INTERNAL",
            "message": "internal server error; contact the operator with error_id",
            "error_id": error_id,
        }
    }
    if run_id is not None:
        body["run_id"] = run_id
    if diagnostic_result is not None:
        body["diagnostic_result"] = diagnostic_result
    return jsonify(body), 500


def _parse_run_record(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    request_text = record.pop("request_json", None)
    result_text = record.pop("result_json", None)
    record["request"] = json.loads(request_text) if request_text else None
    record["result"] = json.loads(result_text) if result_text else None
    return record


def _csv_export(run: dict[str, Any]) -> str:
    """Create one deterministic row per dispatch period for the major series."""

    result = run.get("result") or {}
    hash_audit = _case_hash_audit(run)
    labels = result.get("labels") if isinstance(result.get("labels"), list) else []
    columns: list[tuple[str, list[Any]]] = []

    def add_mapping(prefix: str, mapping: Any) -> None:
        if not isinstance(mapping, dict):
            return
        for key in sorted(mapping, key=str):
            values = mapping[key]
            if isinstance(values, list):
                name = f"{prefix}{key}".replace("\r", " ").replace("\n", " ")
                if name.startswith(("=", "+", "-", "@")):
                    name = "'" + name
                columns.append((name, values))

    add_mapping("", result.get("series"))
    add_mapping("h2.", result.get("hydrogen"))
    renewables = result.get("renewables")
    if isinstance(renewables, dict):
        for asset_id in sorted(renewables, key=str):
            add_mapping(f"renewable.{asset_id}.", renewables[asset_id])
    electrolyzers = result.get("electrolyzers")
    if isinstance(electrolyzers, dict):
        for asset_id in sorted(electrolyzers, key=str):
            add_mapping(f"electrolyzer.{asset_id}.", electrolyzers[asset_id])

    periods = max([len(labels), *(len(values) for _, values in columns)], default=0)
    fieldnames = [
        "run_id",
        "status",
        "model_version",
        "case_sha256",
        "case_hash_algorithm",
        "case_hash_verified_against_scenario",
        "period_index",
        "label",
        *(name for name, _ in columns),
    ]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for period in range(periods):
        label: Any = labels[period] if period < len(labels) else str(period)
        if isinstance(label, str) and label.startswith(("=", "+", "-", "@")):
            label = "'" + label
        row: dict[str, Any] = {
            "run_id": run.get("id"),
            "status": run.get("status"),
            "model_version": run.get("model_version"),
            "case_sha256": run.get("case_sha256"),
            "case_hash_algorithm": hash_audit["algorithm"],
            "case_hash_verified_against_scenario": hash_audit["verified_against_scenario"],
            "period_index": period,
            "label": label,
        }
        for name, values in columns:
            row[name] = values[period] if period < len(values) else None
        writer.writerow(row)
    return output.getvalue()


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__, static_folder=str(ROOT / "static"), static_url_path="/static")
    app.config.update(
        DATABASE=str(DEFAULT_DATABASE),
        DATA_DATABASE=str(DEFAULT_DATA_DATABASE),
        DEVICE_CONFIG=str(DEFAULT_DEVICE_CONFIG),
        JSON_AS_ASCII=False,
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
        PROGRESS_MAX_ENTRIES=512,
        PROGRESS_TTL_SECONDS=900.0,
    )
    if test_config:
        app.config.update(test_config)
    init_database(app.config["DATABASE"])
    init_data_hub(app.config["DATA_DATABASE"])
    experiment_cache_locks_guard = threading.Lock()
    live_dispatch_locks_guard = threading.Lock()
    live_dispatch_locks: weakref.WeakValueDictionary[str, threading.Lock] = weakref.WeakValueDictionary()
    experiment_cache_locks: weakref.WeakValueDictionary[str, threading.Lock] = (
        weakref.WeakValueDictionary()
    )
    progress_registry = ProgressRegistry(
        max_entries=int(app.config["PROGRESS_MAX_ENTRIES"]),
        ttl_seconds=float(app.config["PROGRESS_TTL_SECONDS"]),
    )
    app.extensions["compute_progress_registry"] = progress_registry

    def begin_progress(payload: dict[str, Any], operation: str, *, total_units: int = 1):
        try:
            progress_id = validate_progress_id(payload.get("progress_id"))
        except ProgressIdError as exc:
            return None, _error("E_PROGRESS_ID", str(exc), 422)
        if progress_id is None:
            return None, None
        try:
            progress_registry.start(progress_id, operation, total_units=total_units)
        except ProgressConflictError as exc:
            return None, _error("E_PROGRESS_CONFLICT", str(exc), 409)
        g.compute_progress_id = progress_id
        return progress_id, None

    def update_progress(progress_id: str | None, **fields: Any) -> None:
        if progress_id is not None:
            progress_registry.update(progress_id, **fields)

    def complete_progress(progress_id: str | None, **fields: Any) -> None:
        if progress_id is not None:
            progress_registry.complete(progress_id, **fields)

    def fail_progress(progress_id: str | None, error: dict[str, Any] | str, **fields: Any) -> None:
        if progress_id is not None:
            progress_registry.fail(progress_id, error, **fields)

    def rolling_progress_callback(progress_id):
        def callback(event):
            if "rolling_index" not in event:
                update_progress(progress_id, percent=3.0, stage="queued_native_engine",
                                stage_label="等待原生计算线程")
                return
            index = max(0, int(event.get("rolling_index") or 0))
            windows = max(1, int(event.get("rolling_total") or 96))
            stage = str(event.get("stage") or "native")
            done = max(0, int(event.get("completed_units") or 0))
            total = max(1, int(event.get("total_units") or 1))
            fraction = min(1.0, done / total)
            if stage == "native_seed_expand":
                periods = max(1, int(event.get("periods") or 1))
                local = 0.45 * min(1.0, (int(event.get("period_index") or 0) + fraction) / periods)
            elif stage == "native_seed":
                local = 0.45 * fraction
            elif stage == "native_nsga_generation":
                local = 0.45 + 0.40 * fraction
            elif stage == "native_rolling_safety":
                local = 0.85 + 0.10 * fraction
            elif stage == "native_rolling_window":
                local = 1.0
            else:
                local = 0.0
            update_progress(progress_id, percent=5.0 + 90.0 * (index + local) / windows,
                stage=stage, stage_label=f"窗口 {index + 1}/{windows}  {event.get('stage_label') or '等待原生引擎'}",
                completed_units=min(windows, index + (1 if local == 1.0 else 0)), total_units=windows,
                stage_completed_units=done, stage_total_units=total, active_variant="15 min MPC")
        return callback

    def day_ahead_cache_contract(
        scenario: dict[str, Any],
        forecast: dict[str, Any],
        normalized_options: dict[str, Any],
        engine_identity: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "cache_schema_version": DAY_AHEAD_CACHE_SCHEMA_VERSION,
            "operation": "day_ahead_optimize",
            "case_hash_algorithm": CASE_HASH_ALGORITHM,
            "scenario_sha256": canonical_sha256(scenario),
            "forecast_sha256": canonical_sha256(forecast),
            "normalized_options": normalized_options,
            "dispatch_model_version": MODEL_VERSION,
            "engine_identity": engine_identity,
        }

    def load_day_ahead_cache(
        cache_key: str, contract: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        with _connect(app.config["DATABASE"]) as connection:
            row = connection.execute(
                "SELECT * FROM day_ahead_result_cache WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            record = dict(row)
            try:
                stored_contract = json.loads(record["contract_json"])
                stored_result = json.loads(record["result_json"])
                source = connection.execute(
                    "SELECT finished_at, status, result_json FROM runs WHERE id=?",
                    (record["source_run_id"],),
                ).fetchone()
                source_result = (
                    json.loads(source["result_json"])
                    if source is not None and source["result_json"]
                    else None
                )
                identity = contract.get("engine_identity") or {}
                valid = (
                    canonical_sha256(stored_contract) == cache_key
                    and canonical_sha256(contract) == cache_key
                    and canonical_sha256(stored_result) == record["result_sha256"]
                    and isinstance(source_result, dict)
                    and canonical_sha256(source_result) == record["result_sha256"]
                    and source is not None
                    and bool(source["finished_at"])
                    and source["status"] == stored_result.get("status")
                    and experiment_result_is_cacheable(stored_result)
                    and stored_result.get("model_version")
                    == identity.get("reported_engine_version")
                    and stored_result.get("case_sha256")
                    == contract.get("scenario_sha256")
                    and stored_result.get("forecast_sha256")
                    == contract.get("forecast_sha256")
                    and stored_result.get("run_id") == record["source_run_id"]
                )
            except (TypeError, ValueError, KeyError, json.JSONDecodeError):
                valid = False
                stored_result = None
            if not valid or not isinstance(stored_result, dict):
                return None
            accessed_at = _now()
            hit_count = int(record["hit_count"]) + 1
            connection.execute(
                "UPDATE day_ahead_result_cache SET last_accessed_at=?, hit_count=? WHERE cache_key=?",
                (accessed_at, hit_count, cache_key),
            )
        return stored_result, {
            "status": "hit",
            "hit": True,
            "cache_key": cache_key,
            "cache_schema_version": DAY_AHEAD_CACHE_SCHEMA_VERSION,
            "source_run_id": record["source_run_id"],
            "created_at": record["created_at"],
            "last_accessed_at": accessed_at,
            "hit_count": hit_count,
        }

    def store_day_ahead_cache(
        cache_key: str,
        contract: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        if not experiment_result_is_cacheable(result):
            return None
        payload = json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))
        payload.pop("cache", None)
        result_sha256 = canonical_sha256(payload)
        now = _now()
        with _connect(app.config["DATABASE"]) as connection:
            connection.execute(
                """INSERT INTO day_ahead_result_cache
                   (cache_key, created_at, last_accessed_at, hit_count,
                    contract_json, result_json, result_sha256, source_run_id)
                   VALUES (?, ?, ?, 0, ?, ?, ?, ?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                     created_at=excluded.created_at,
                     last_accessed_at=excluded.last_accessed_at,
                     hit_count=0,
                     contract_json=excluded.contract_json,
                     result_json=excluded.result_json,
                     result_sha256=excluded.result_sha256,
                     source_run_id=excluded.source_run_id""",
                (
                    cache_key,
                    now,
                    now,
                    json.dumps(contract, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                    json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                    result_sha256,
                    payload["run_id"],
                ),
            )
        return {
            "status": "miss_computed_cached",
            "hit": False,
            "cache_key": cache_key,
            "cache_schema_version": DAY_AHEAD_CACHE_SCHEMA_VERSION,
            "source_run_id": payload["run_id"],
            "created_at": now,
            "last_accessed_at": now,
            "hit_count": 0,
        }

    @app.after_request
    def finalize_orphaned_progress(response: Response):
        """Never leave a registered synchronous request permanently running."""

        if request.path.startswith("/api/progress/"):
            response.headers["Cache-Control"] = "no-store"

        progress_id = getattr(g, "compute_progress_id", None)
        if progress_id:
            snapshot = progress_registry.get(progress_id)
            if snapshot is not None and snapshot.get("state") not in {"completed", "failed"}:
                payload = response.get_json(silent=True) if response.is_json else None
                response_error = payload.get("error") if isinstance(payload, dict) else None
                progress_registry.fail(
                    progress_id,
                    response_error
                    or {
                        "code": "E_PROGRESS_TERMINAL_MISSING",
                        "message": "synchronous request ended without a terminal compute event",
                        "http_status": response.status_code,
                    },
                    stage="failed",
                    stage_label="请求已结束，但计算流程未正常收口",
                )
        cache_lock = getattr(g, "day_ahead_cache_lock", None)
        if cache_lock is not None and cache_lock.locked():
            cache_lock.release()
        return response

    def scenario_report(candidate: Any):
        """Keep every scenario-validation failure on the JSON client boundary."""

        try:
            return validate_scenario(candidate), None
        except Exception as exc:  # Validation must never become an HTML/traceback response.
            error_id = str(uuid.uuid4())
            app.logger.error(
                "scenario validator raised; error_id=%s",
                error_id,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            return None, _error(
                "E_SCENARIO_VALIDATION",
                "scenario could not be validated",
                422,
                details={"error_id": error_id},
            )

    def load_run(run_id: str):
        with _connect(app.config["DATABASE"]) as connection:
            row = connection.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return None if row is None else _parse_run_record(row)

    def strict_json_body() -> Any:
        """Parse new V2 endpoints without accepting NaN or duplicate keys."""

        if not request.is_json:
            raise ScenarioLibraryError(
                "E_CONTENT_TYPE",
                "Content-Type must be application/json",
                415,
            )
        return decode_json_strict(request.get_data(cache=True))

    def experiment_options(raw: Any) -> dict[str, Any]:
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise ScenarioLibraryError("E_OPTIONS_TYPE", "options must be a JSON object")
        allowed = {"time_limit_s", "mip_gap", "max_loss_iterations", "pareto_points"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise ScenarioLibraryError("E_SOLVER_OPTION", "unsupported solver option", details={"unsupported": unknown})
        try:
            if isinstance(raw.get("time_limit_s", 120.0), bool) or isinstance(raw.get("mip_gap", 1e-4), bool):
                raise TypeError
            time_limit_s = float(raw.get("time_limit_s", 120.0))
            mip_gap = float(raw.get("mip_gap", 1e-4))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ScenarioLibraryError("E_SOLVER_OPTION", "solver options must be numeric") from exc
        max_loss_iterations = raw.get("max_loss_iterations", 5)
        if not math.isfinite(time_limit_s) or not 1.0 <= time_limit_s <= 3600.0:
            raise ScenarioLibraryError("E_TIME_LIMIT", "time_limit_s must be in [1, 3600]")
        if not math.isfinite(mip_gap) or not 0.0 <= mip_gap <= 0.2:
            raise ScenarioLibraryError("E_MIP_GAP", "mip_gap must be in [0, 0.2]")
        if isinstance(max_loss_iterations, bool) or not isinstance(max_loss_iterations, int) or not 0 <= max_loss_iterations <= 5:
            raise ScenarioLibraryError("E_LOSS_ITERATIONS", "max_loss_iterations must be an integer in [0, 5]")
        pareto_points = raw.get("pareto_points", 5)
        if isinstance(pareto_points, bool) or not isinstance(pareto_points, int) or not 4 <= pareto_points <= 10:
            raise ScenarioLibraryError("E_PARETO_POINTS", "experiment pareto_points must be an integer in [4, 10]")
        return {"time_limit_s": time_limit_s, "mip_gap": mip_gap, "max_loss_iterations": max_loss_iterations, "pareto_points": pareto_points}

    def experiment_cache_lock(cache_key: str) -> threading.Lock:
        """Return the process-local single-flight lock for one exact solve."""

        with experiment_cache_locks_guard:
            lock = experiment_cache_locks.get(cache_key)
            if lock is None:
                lock = threading.Lock()
                experiment_cache_locks[cache_key] = lock
            return lock

    def experiment_result_is_cacheable(result: Any) -> bool:
        """Cache deterministic scientific results, never transport/runtime failures."""

        if not isinstance(result, dict) or result.get("error") is not None:
            return False
        status = str(result.get("status") or "").strip().upper()
        successful_statuses = {
            "AC_FEASIBLE_NATIVE",
            "AC_FEASIBLE_FIXED_COMMITMENT",
            "OPTIMAL",
            "OPTIMAL_WITHIN_GAP",
            "FEASIBLE_WITH_GAP",
        }
        if status not in successful_statuses:
            return False
        if not isinstance(result.get("metrics"), dict) or not isinstance(
            result.get("labels"), list
        ):
            return False
        ac_validation = result.get("ac_validation")
        if not isinstance(ac_validation, dict) or ac_validation.get("passed") is not True:
            return False
        try:
            json.dumps(result, ensure_ascii=False, allow_nan=False)
            canonical_sha256(result)
        except (TypeError, ValueError, OverflowError):
            return False
        return True

    def experiment_result_matches_engine_contract(
        result: dict[str, Any], contract: dict[str, Any]
    ) -> bool:
        parameters = contract.get("engine_parameters")
        identity = (
            parameters.get("native_engine_identity")
            if isinstance(parameters, dict)
            else None
        )
        if not isinstance(identity, dict):
            return False
        reported = identity.get("reported_engine_version")
        binary_sha256 = identity.get("binary_sha256")
        if not isinstance(reported, str) or not reported:
            return False
        if (
            not isinstance(binary_sha256, str)
            or len(binary_sha256) != 64
            or any(character not in "0123456789abcdef" for character in binary_sha256.lower())
        ):
            return False
        actual = result.get("model_version") or result.get("engine")
        if actual != reported:
            return False
        if result.get("case_sha256") != contract.get("scenario_sha256"):
            return False
        if result.get("case_hash_algorithm") != CASE_HASH_ALGORITHM:
            return False
        common_objects = ("series", "hydrogen", "network", "solver")
        if any(not isinstance(result.get(field), dict) for field in common_objects):
            return False
        operation = contract.get("operation")
        if operation == "optimize":
            return isinstance(result.get("renewables"), dict) and isinstance(
                result.get("electrolyzers"), dict
            )
        if operation == "battery_benchmark":
            return isinstance(result.get("battery"), dict)
        return False

    def load_experiment_variant_cache(
        cache_key: str, contract: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Load and cryptographically verify one persistent variant result."""

        started = time.perf_counter()
        with _connect(app.config["DATABASE"]) as connection:
            row = connection.execute(
                "SELECT * FROM experiment_variant_cache WHERE cache_key=?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            record = dict(row)
            try:
                stored_contract = json.loads(record["contract_json"])
                stored_result = json.loads(record["result_json"])
                contract_matches = (
                    canonical_sha256(stored_contract) == cache_key
                    and canonical_sha256(contract) == cache_key
                    and record["scenario_sha256"] == contract["scenario_sha256"]
                    and record["variant"] == contract["variant"]
                    and record["operation"] == contract["operation"]
                    and record["dispatch_model_version"] == contract["dispatch_model_version"]
                    and record["comparison_model_version"] == contract["comparison_model_version"]
                )
                result_matches = (
                    isinstance(stored_result, dict)
                    and canonical_sha256(stored_result) == record["result_sha256"]
                    and experiment_result_is_cacheable(stored_result)
                    and experiment_result_matches_engine_contract(stored_result, contract)
                )
            except (TypeError, ValueError, json.JSONDecodeError, KeyError):
                contract_matches = False
                result_matches = False
                stored_result = None
            if not contract_matches or not result_matches or not isinstance(stored_result, dict):
                return None
            accessed_at = _now()
            hit_count = int(record["hit_count"]) + 1
            connection.execute(
                """UPDATE experiment_variant_cache
                   SET last_accessed_at=?, hit_count=? WHERE cache_key=?""",
                (accessed_at, hit_count, cache_key),
            )
        metadata = {
            "status": "hit",
            "hit": True,
            "cache_key": cache_key,
            "cache_schema_version": EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
            "scenario_sha256": contract["scenario_sha256"],
            "comparison_model_version": contract["comparison_model_version"],
            "dispatch_model_version": contract["dispatch_model_version"],
            "source_run_id": record.get("source_run_id"),
            "source_experiment_id": record.get("source_experiment_id"),
            "cached_payload_sha256": record["result_sha256"],
            "created_at": record["created_at"],
            "last_accessed_at": accessed_at,
            "hit_count": hit_count,
            "lookup_elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
            "contract": contract,
        }
        return stored_result, metadata

    def store_experiment_variant_cache(
        cache_key: str,
        contract: dict[str, Any],
        result: dict[str, Any],
        *,
        source_experiment_id: str,
    ) -> dict[str, Any]:
        """Persist the reusable payload without transient experiment identifiers."""

        cache_payload = dict(result)
        cache_payload.pop("experiment_id", None)
        cache_payload.pop("experiment_variant", None)
        cache_payload.pop("_experiment_cache", None)
        result_sha256 = canonical_sha256(cache_payload)
        created_at = _now()
        with _connect(app.config["DATABASE"]) as connection:
            connection.execute(
                """INSERT INTO experiment_variant_cache
                   (cache_key, created_at, last_accessed_at, hit_count,
                    scenario_sha256, variant, operation, dispatch_model_version,
                    comparison_model_version, contract_json, result_json,
                    result_sha256, source_run_id, source_experiment_id)
                   VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                     created_at=excluded.created_at,
                     last_accessed_at=excluded.last_accessed_at,
                     hit_count=0,
                     scenario_sha256=excluded.scenario_sha256,
                     variant=excluded.variant,
                     operation=excluded.operation,
                     dispatch_model_version=excluded.dispatch_model_version,
                     comparison_model_version=excluded.comparison_model_version,
                     contract_json=excluded.contract_json,
                     result_json=excluded.result_json,
                     result_sha256=excluded.result_sha256,
                     source_run_id=excluded.source_run_id,
                     source_experiment_id=excluded.source_experiment_id""",
                (
                    cache_key,
                    created_at,
                    created_at,
                    contract["scenario_sha256"],
                    contract["variant"],
                    contract["operation"],
                    contract["dispatch_model_version"],
                    contract["comparison_model_version"],
                    json.dumps(contract, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                    json.dumps(cache_payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                    result_sha256,
                    cache_payload.get("run_id"),
                    source_experiment_id,
                ),
            )
        return {
            "status": "miss_computed_cached",
            "hit": False,
            "cache_key": cache_key,
            "cache_schema_version": EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
            "scenario_sha256": contract["scenario_sha256"],
            "comparison_model_version": contract["comparison_model_version"],
            "dispatch_model_version": contract["dispatch_model_version"],
            "source_run_id": cache_payload.get("run_id"),
            "source_experiment_id": source_experiment_id,
            "cached_payload_sha256": result_sha256,
            "created_at": created_at,
            "last_accessed_at": created_at,
            "hit_count": 0,
            "contract": contract,
        }

    def archived_result_matches_engine_parameters(
        result: dict[str, Any], contract: dict[str, Any]
    ) -> bool:
        """Verify actual solver/audit fields before promoting a legacy archive."""

        parameters = contract.get("engine_parameters")
        if not isinstance(parameters, dict):
            return False
        operation = contract.get("operation")
        if operation == "battery_benchmark":
            battery = result.get("battery")
            if not isinstance(battery, dict):
                return False
            expected = {
                "power_rating_kw": parameters.get("battery_power_kw"),
                "energy_rating_kwh": parameters.get("battery_energy_kwh"),
                "roundtrip_efficiency": parameters.get("roundtrip_efficiency"),
            }
            if any(
                not isinstance(value, (int, float)) or isinstance(value, bool)
                for value in expected.values()
            ):
                return False
            return all(
                isinstance(battery.get(field), (int, float))
                and not isinstance(battery.get(field), bool)
                and math.isclose(
                    float(battery[field]), float(value), rel_tol=0.0, abs_tol=1e-9
                )
                for field, value in expected.items()
            )
        if operation != "optimize":
            return False
        solver = result.get("solver")
        audit = result.get("computation_audit")
        model_size = solver.get("model_size") if isinstance(solver, dict) else None
        if not isinstance(model_size, dict) or not isinstance(audit, dict):
            return False
        if solver.get("name") != "Native C++ NSGA-II Fast":
            return False
        if audit.get("operational_optimizer") != "NSGA-II fast multi-objective genetic algorithm":
            return False
        exact_integer_fields = {
            "population_size": "nsga2_population_size",
            "generations": "nsga2_generations",
        }
        for parameter, audit_field in exact_integer_fields.items():
            expected = parameters.get(parameter)
            if model_size.get(parameter) != expected or audit.get(audit_field) != expected:
                return False
        exact_float_fields = {
            "crossover_rate": "nsga2_crossover_rate",
            "mutation_rate": "nsga2_mutation_rate",
        }
        for parameter, audit_field in exact_float_fields.items():
            expected = parameters.get(parameter)
            observed = audit.get(audit_field)
            if not isinstance(expected, (int, float)) or not isinstance(
                observed, (int, float)
            ):
                return False
            if not math.isclose(
                float(expected), float(observed), rel_tol=0.0, abs_tol=1e-12
            ):
                return False
        expected_requested_beam = parameters.get("requested_beam_width")
        expected_seed_beam = parameters.get("seed_beam_width")
        expected_consumed = parameters.get(
            "requested_beam_width_consumed_by_quick_nsga"
        )
        identity = parameters.get("native_engine_identity")
        reported = identity.get("reported_engine_version") if isinstance(identity, dict) else None
        documented_contract = (
            parameters.get("mode") == "quick"
            and expected_requested_beam == 300
            and expected_seed_beam == 120
            and expected_consumed is False
            and parameters.get("random_seed") == 20260818
        )
        if not documented_contract:
            return False
        if reported in {"cpp-native-nsga2-2.0.2", "cpp-native-nsga2-2.0.3"}:
            return (
                model_size.get("requested_beam_width") == expected_requested_beam
                and model_size.get("seed_beam_width") == expected_seed_beam
                and model_size.get("requested_beam_width_consumed_by_quick_nsga") is False
                and audit.get("requested_beam_width") == expected_requested_beam
                and audit.get("nsga2_seed_beam_width") == expected_seed_beam
                and audit.get("requested_beam_width_consumed_by_quick_nsga") is False
                and audit.get("nsga2_random_seed") == parameters.get("random_seed")
            )
        # 2.0.0/2.0.1 used this same documented fixed quick-path contract but
        # did not echo seed-search fields.  Their executable SHA still isolates
        # the cache and prevents cross-build reuse.
        return reported in {"cpp-native-nsga2-2.0.0", "cpp-native-nsga2-2.0.1"}

    def promote_archived_experiment_variant(
        cache_key: str,
        contract: dict[str, Any],
        *,
        base_case_sha256: str,
        requested_schemes: list[str],
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Promote a fully verified completed comparison into the strict cache.

        Compact experiment summaries are used only to locate their archived run.
        The reusable payload always comes from the complete ``runs.result_json``
        and is checked against its transformed request scenario and solver audit.
        """

        with _connect(app.config["DATABASE"]) as connection:
            candidates = connection.execute(
                """SELECT id, created_at, definition_json, result_json
                   FROM experiments
                   WHERE experiment_type='SCHEME_COMPARISON'
                     AND base_case_sha256=?
                   ORDER BY created_at DESC LIMIT 20""",
                (base_case_sha256,),
            ).fetchall()
            for candidate_row in candidates:
                candidate = dict(candidate_row)
                try:
                    definition = json.loads(candidate["definition_json"])
                    aggregate = json.loads(candidate["result_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(definition, dict) or not isinstance(aggregate, dict):
                    continue
                if definition.get("schemes") != requested_schemes:
                    continue
                if definition.get("execution_mode", "dispatch_and_engineering") != "dispatch_and_engineering":
                    continue
                candidate_options = definition.get("options")
                try:
                    if canonical_sha256(candidate_options) != canonical_sha256(
                        contract["request_options"]
                    ):
                        continue
                except (TypeError, ValueError):
                    continue
                rows = aggregate.get("schemes")
                if not isinstance(rows, list):
                    continue
                aggregate_entry = next(
                    (
                        item
                        for item in rows
                        if isinstance(item, dict)
                        and item.get("scheme") == contract["variant"]
                    ),
                    None,
                )
                summary = (
                    aggregate_entry.get("summary")
                    if isinstance(aggregate_entry, dict)
                    else None
                )
                run_id = summary.get("run_id") if isinstance(summary, dict) else None
                if not isinstance(run_id, str) or not run_id:
                    continue
                run_row = connection.execute(
                    "SELECT * FROM runs WHERE id=?", (run_id,)
                ).fetchone()
                if run_row is None:
                    continue
                run = dict(run_row)
                if (
                    run.get("status") != "AC_FEASIBLE_NATIVE"
                    or run.get("model_version") != MODEL_VERSION
                    or not run.get("finished_at")
                ):
                    continue
                try:
                    run_request = json.loads(run["request_json"])
                    archived_result = json.loads(run["result_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(run_request, dict) or not isinstance(
                    archived_result, dict
                ):
                    continue
                archived_scenario = run_request.get("scenario")
                archived_experiment = run_request.get("experiment")
                if not isinstance(archived_scenario, dict) or not isinstance(
                    archived_experiment, dict
                ):
                    continue
                try:
                    if canonical_sha256(archived_scenario) != contract["scenario_sha256"]:
                        continue
                except (TypeError, ValueError, OverflowError):
                    continue
                if (
                    archived_experiment.get("id") != candidate["id"]
                    or str(archived_experiment.get("variant", "")).upper()
                    != contract["variant"]
                    or archived_result.get("run_id") != run_id
                    or archived_result.get("experiment_id") != candidate["id"]
                    or str(archived_result.get("experiment_variant", "")).upper()
                    != contract["variant"]
                ):
                    continue
                identity = contract["engine_parameters"].get("native_engine_identity")
                binary_mtime_ns = (
                    identity.get("binary_mtime_ns") if isinstance(identity, dict) else None
                )
                try:
                    finished_at = datetime.fromisoformat(str(run["finished_at"]))
                    if finished_at.tzinfo is None:
                        continue
                    binary_time = datetime.fromtimestamp(
                        int(binary_mtime_ns) / 1_000_000_000, timezone.utc
                    )
                except (TypeError, ValueError, OverflowError, OSError):
                    continue
                try:
                    binary_is_newer = binary_time > finished_at
                except TypeError:
                    continue
                if binary_is_newer:
                    # The current binary is newer than this run, so equal version
                    # text alone is insufficient provenance for promotion.
                    continue
                promoted = dict(archived_result)
                promoted["case_sha256"] = contract["scenario_sha256"]
                promoted["case_hash_algorithm"] = CASE_HASH_ALGORITHM
                if not experiment_result_is_cacheable(promoted):
                    continue
                if not experiment_result_matches_engine_contract(promoted, contract):
                    continue
                if not archived_result_matches_engine_parameters(promoted, contract):
                    continue
                metadata = store_experiment_variant_cache(
                    cache_key,
                    contract,
                    promoted,
                    source_experiment_id=candidate["id"],
                )
                metadata.update({
                    "status": "promoted_verified_archive",
                    "hit": True,
                    "promotion_source": "runs.result_json",
                    "promotion_verified_at": _now(),
                })
                return promoted, metadata
        return None

    def resolve_experiment_variant(
        scenario: dict[str, Any],
        options: dict[str, Any],
        *,
        experiment_id: str,
        variant: str,
        operation: str,
        engine_parameters: dict[str, Any],
        base_case_sha256: str,
        requested_schemes: list[str],
        compute: Callable[[], dict[str, Any]],
        on_cache_wait: Callable[[], None] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Reuse an exact completed solve or compute it once under single-flight."""

        contract = experiment_variant_cache_contract(
            scenario,
            variant,
            options,
            operation=operation,
            engine_parameters=engine_parameters,
        )
        cache_key = experiment_variant_cache_key(contract)
        started = time.perf_counter()
        cache_lock = experiment_cache_lock(cache_key)
        if not cache_lock.acquire(blocking=False):
            if on_cache_wait is not None:
                on_cache_wait()
            cache_lock.acquire()
        try:
            cached = load_experiment_variant_cache(cache_key, contract)
            if cached is not None:
                solved, cache_metadata = cached
            else:
                promoted = promote_archived_experiment_variant(
                    cache_key,
                    contract,
                    base_case_sha256=base_case_sha256,
                    requested_schemes=requested_schemes,
                )
                if promoted is not None:
                    solved, cache_metadata = promoted
                else:
                    solved = compute()
                    if experiment_result_is_cacheable(
                        solved
                    ) and experiment_result_matches_engine_contract(solved, contract):
                        cache_metadata = store_experiment_variant_cache(
                            cache_key,
                            contract,
                            solved,
                            source_experiment_id=experiment_id,
                        )
                    else:
                        cache_metadata = {
                            "status": "miss_failure_not_cached",
                            "hit": False,
                            "cache_key": cache_key,
                            "cache_schema_version": EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
                            "scenario_sha256": contract["scenario_sha256"],
                            "comparison_model_version": contract["comparison_model_version"],
                            "dispatch_model_version": contract["dispatch_model_version"],
                            "source_run_id": solved.get("run_id"),
                            "source_experiment_id": experiment_id,
                            "cached_payload_sha256": None,
                            "contract": contract,
                        }
        finally:
            cache_lock.release()
        solved["experiment_id"] = experiment_id
        solved["experiment_variant"] = variant
        cache_metadata["variant_elapsed_ms"] = round(
            (time.perf_counter() - started) * 1000.0, 3
        )
        return solved, cache_metadata

    def solve_experiment_variant(
        scenario: dict[str, Any], options: dict[str, Any], *, experiment_id: str, variant: str,
        objective_mode: str = "application_cost",
        epsilon_curtailment_kwh: float | None = None,
        fixed_electrolyzer_power_kw: dict[str, list[float]] | None = None,
        verification_level: str = "standard",
        progress_id: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Run experiment variants on the native C++ operational engine.

        The only exception is an explicit offline audit requested through /api/audit/milp.
        Experiments and stress tests must stay responsive, so they never rebuild Pyomo
        models inside the interactive loop.
        """
        run_id = str(uuid.uuid4())
        experiment_options = {
            **options,
            "engine": "native_cpp",
            "objective_mode": objective_mode,
            "epsilon_curtailment_kwh": epsilon_curtailment_kwh,
            "fixed_electrolyzer_schedule": fixed_electrolyzer_power_kw is not None,
            "verification_level": verification_level,
        }
        stored_request = {
            "scenario": scenario,
            "options": experiment_options,
            "experiment": {"id": experiment_id, "variant": variant},
        }
        archived = True
        try:
            _record_started(app.config["DATABASE"], run_id, stored_request)
        except Exception:
            archived = False
            app.logger.warning("experiment run archive unavailable; continuing computation", exc_info=True)
        try:
            if fixed_electrolyzer_power_kw is not None:
                result = native_engine.evaluate_fixed(scenario, fixed_electrolyzer_power_kw)
            else:
                native_options = {
                    "mode": "quick",
                    "beam_width": int(options.get("beam_width") or 300),
                    "population_size": 36,
                    "generations": 22,
                    "random_seed": 20260818,
                    "crossover_rate": 0.88,
                    "mutation_rate": 0.055,
                }
                if epsilon_curtailment_kwh is not None:
                    native_options["epsilon_curtailment_kwh"] = float(epsilon_curtailment_kwh)
                if progress_id is None:
                    result = native_engine.optimize(scenario, native_options)
                else:
                    result = native_engine.optimize(
                        scenario,
                        native_options,
                        progress_id=progress_id,
                        progress_callback=progress_callback,
                    )
            result.setdefault("computation_audit", {})
            result["computation_audit"].update({
                "experiment_objective": objective_mode,
                "experiment_epsilon_curtailment_kwh": epsilon_curtailment_kwh,
                "experiment_schedule_replayed": fixed_electrolyzer_power_kw is not None,
                "backend_language": "C++20",
                "mathematical_milp_certificate": False,
            })
        except Exception as exc:
            error_id = str(uuid.uuid4())
            app.logger.error(
                "native experiment optimization raised; error_id=%s; run_id=%s; experiment_id=%s",
                error_id, run_id, experiment_id,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            result = {
                "status": "NATIVE_ENGINE_FAILED",
                "model_version": MODEL_VERSION,
                "error": {"code": "E_NATIVE_CPP", "error_id": error_id, "message": str(exc)},
            }
        result["case_sha256"] = canonical_sha256(scenario)
        result["case_hash_algorithm"] = CASE_HASH_ALGORITHM
        result["run_id"] = run_id
        result["experiment_id"] = experiment_id
        result["experiment_variant"] = variant
        if archived:
            try:
                _record_finished(app.config["DATABASE"], run_id, result)
            except Exception:
                result.setdefault("archive_warning", "run result could not be written to SQLite")
                app.logger.warning("experiment result archive failed", exc_info=True)
        return result

    def save_experiment(experiment_id: str, experiment_type: str, name: str, base: dict[str, Any], definition: Any, result: Any) -> None:
        with _connect(app.config["DATABASE"]) as connection:
            connection.execute(
                """INSERT INTO experiments
                   (id, created_at, experiment_type, name, base_case_sha256, definition_json, result_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    experiment_id, _now(), experiment_type, name, canonical_sha256(base),
                    json.dumps(definition, ensure_ascii=False, allow_nan=False),
                    json.dumps(result, ensure_ascii=False, allow_nan=False),
                ),
            )

    @app.get("/")
    def index():
        return send_from_directory(app.static_folder, "index.html")

    @app.get("/api/health")
    def health():
        native = native_engine.health()
        try:
            with _connect(app.config["DATABASE"]) as connection:
                connection.execute("SELECT 1").fetchone()
            database_ok = True
        except sqlite3.Error:
            database_ok = False
        # The operational service is considered ready when the C++ engine and
        # archive are available. Exact Pyomo/HiGHS certification is an offline
        # audit path and does not block rolling control readiness.
        ok = bool(native.get("ok")) and database_ok
        return jsonify(
            {
                "ok": ok,
                "service": "wind-pv-hydrogen-dispatch",
                "model_version": MODEL_VERSION,
                "multiobjective_version": MULTIOBJECTIVE_VERSION,
                "optimization_engine": "native C++ operational engine + optional certified Pyomo/HiGHS audit",
                "python_version": sys.version.split()[0],
                "database_ok": database_ok,
                "native_engine": native,
                "solver_self_test": {
                    "ok": bool(native.get("ok")),
                    "solver": "C++ native",
                    "solver_version": native.get("engine", "not built"),
                },
                "certified_audit_environment": audit_status(),
                "architecture": {
                    "data_ingress": "rolling historical window + 15 min online weather / field device measurements",
                    "day_ahead": "24 h × 1 h; PyTorch LSTM; default latest 60 d training window",
                    "intraday": "fixed 15 min rolling / 2 h horizon; external actual series supported",
                    "event_trigger": "forecast or voltage deviation > 3%",
                    "realtime": "PEM-priority local response",
                    "certified_audit": "Pyomo + HiGHS MILP + independent AC BFS on demand",
                },
            }
        ), 200 if ok else 503

    @app.get("/api/runtime/about")
    def runtime_about():
        return jsonify(project_attribution())

    @app.get("/api/runtime/health")
    def runtime_health():
        """Lightweight startup health endpoint that never imports PyTorch or waits for C++."""
        engine_available = native_engine.available()
        return jsonify({
            "ok": True,
            "service": "hydrogen-grid-platform",
            "launch_instance": app.config.get("LAUNCH_INSTANCE_ID"),
            "version": "V25.6-hardware-test-ready",
            "native_engine": {
                "available": engine_available,
                "ok": engine_available,
                "engine": None,
                "error": None if engine_available else "engine preparation is still pending",
            },
            "lstm": {
                "installed": importlib.util.find_spec("torch") is not None or (_isolated_forecast_python() is not None and (ROOT / "var" / "forecast_ready.flag").is_file()),
                "isolated_environment": _isolated_forecast_python() is not None and (ROOT / "var" / "forecast_ready.flag").is_file(),
                "installer": "tools/setup/install_forecast.bat",
            },
        })

    @app.get("/api/native/health")
    def native_health():
        payload = native_engine.health()
        return jsonify(payload), 200 if payload.get("ok") else 503

    @app.get("/api/scenario/default")
    def get_default_scenario():
        scenario = default_scenario()
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        return jsonify({"scenario": scenario, "validation": report})

    @app.get("/api/scenarios")
    def get_scenarios():
        with _connect(app.config["DATABASE"]) as connection:
            records = list_library_scenarios(connection)
        return jsonify({"scenarios": records})

    @app.post("/api/scenarios")
    def post_scenario():
        payload = strict_json_body()
        with _connect(app.config["DATABASE"]) as connection:
            record = create_scenario(connection, payload)
        return jsonify({"scenario": record}), 201

    @app.get("/api/scenarios/<scenario_id>")
    def get_scenario_record(scenario_id: str):
        with _connect(app.config["DATABASE"]) as connection:
            record = get_library_scenario(connection, scenario_id)
        return jsonify({"scenario": record})

    @app.put("/api/scenarios/<scenario_id>")
    def put_scenario(scenario_id: str):
        payload = strict_json_body()
        with _connect(app.config["DATABASE"]) as connection:
            record = update_scenario(connection, scenario_id, payload)
        return jsonify({"scenario": record})

    @app.delete("/api/scenarios/<scenario_id>")
    def remove_scenario(scenario_id: str):
        with _connect(app.config["DATABASE"]) as connection:
            delete_scenario(connection, scenario_id)
        return jsonify({"deleted": True, "id": scenario_id})

    @app.post("/api/scenarios/transform")
    def transform_scenario():
        payload = strict_json_body()
        if not isinstance(payload, dict):
            raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
        allowed = {"scenario", "scenario_id", "transform"}
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise ScenarioLibraryError(
                "E_TRANSFORM_FIELD",
                "request contains unsupported fields",
                details={"unsupported": unknown, "allowed": sorted(allowed)},
            )
        has_scenario = "scenario" in payload
        has_id = "scenario_id" in payload
        if has_scenario == has_id:
            raise ScenarioLibraryError(
                "E_TRANSFORM_SOURCE",
                "provide exactly one of scenario or scenario_id",
            )
        if "transform" not in payload:
            raise ScenarioLibraryError("E_TRANSFORM_REQUIRED", "transform is required")
        base_id = None
        if has_id:
            base_id = payload["scenario_id"]
            if not isinstance(base_id, str):
                raise ScenarioLibraryError("E_SCENARIO_ID", "scenario_id must be a string")
            with _connect(app.config["DATABASE"]) as connection:
                base_record = get_library_scenario(connection, base_id)
            base_scenario = base_record["scenario"]
        else:
            base_scenario = payload["scenario"]
        transformed, metadata = apply_transform(base_scenario, payload["transform"])
        return jsonify(
            {
                "scenario": transformed,
                "validation": metadata["validation"],
                "transform": metadata["transform"],
                "base_scenario_id": base_id,
                "base_scenario_sha256": metadata["base_scenario_sha256"],
                "scenario_sha256": metadata["scenario_sha256"],
                "case_hash_algorithm": metadata["case_hash_algorithm"],
                "semantics": metadata["semantics"],
                "saved": False,
            }
        )

    @app.post("/api/topology/inspect")
    def inspect_topology():
        """Return placement semantics without changing or repairing a scenario."""

        payload = strict_json_body()
        scenario = payload.get("scenario") if isinstance(payload, dict) else None
        if scenario is None:
            raise TopologyContractError(
                "E_TOPOLOGY_SCENARIO", "request must contain scenario"
            )
        unknown = sorted(set(payload) - {"scenario"})
        if unknown:
            raise TopologyContractError(
                "E_TOPOLOGY_FIELD",
                "request contains unsupported fields",
                details={"unsupported": unknown},
            )
        return jsonify(topology_inventory(scenario))

    @app.post("/api/topology/apply")
    def apply_topology_transaction():
        """Atomically validate topology/device edits and optionally persist them."""

        payload = strict_json_body()
        if not isinstance(payload, dict):
            raise TopologyContractError("E_BODY", "request body must be a JSON object")
        allowed = {"scenario", "scenario_id", "operations", "persist"}
        unknown = sorted(set(payload) - allowed)
        if unknown:
            raise TopologyContractError(
                "E_TOPOLOGY_FIELD",
                "request contains unsupported fields",
                details={"unsupported": unknown, "allowed": sorted(allowed)},
            )
        has_inline = "scenario" in payload
        has_id = "scenario_id" in payload
        if has_inline == has_id:
            raise TopologyContractError(
                "E_TOPOLOGY_SOURCE", "provide exactly one of scenario or scenario_id"
            )
        persist = payload.get("persist", False)
        if not isinstance(persist, bool):
            raise TopologyContractError("E_TOPOLOGY_PERSIST", "persist must be boolean")
        if persist and not has_id:
            raise TopologyContractError(
                "E_TOPOLOGY_PERSIST",
                "inline preview cannot be persisted without scenario metadata; save it through /api/scenarios",
            )
        scenario_id = None
        if has_id:
            scenario_id = payload["scenario_id"]
            if not isinstance(scenario_id, str) or not scenario_id:
                raise TopologyContractError("E_SCENARIO_ID", "scenario_id must be a string")
            with _connect(app.config["DATABASE"]) as connection:
                record = get_library_scenario(connection, scenario_id)
            source_scenario = record["scenario"]
        else:
            source_scenario = payload["scenario"]
        candidate, transaction = apply_topology_operations(
            source_scenario, payload.get("operations")
        )
        persisted_record = None
        if persist and scenario_id is not None:
            with _connect(app.config["DATABASE"]) as connection:
                persisted_record = update_scenario(
                    connection, scenario_id, {"scenario": candidate}
                )
        return jsonify(
            {
                "scenario": candidate,
                "validation": transaction["validation"],
                "topology": topology_inventory(candidate),
                "transaction": transaction,
                "persisted": persisted_record is not None,
                "record": persisted_record,
            }
        )

    @app.post("/api/scenarios/import")
    def import_scenario():
        units = None
        if request.files:
            if set(request.files) != {"file"}:
                raise ScenarioLibraryError(
                    "E_IMPORT_FILE", "multipart import requires exactly one file field named file"
                )
            uploaded = request.files["file"]
            filename = (uploaded.filename or "").lower()
            raw = uploaded.read()
            if "units" in request.form:
                units = decode_json_strict(request.form["units"])
                validate_units(units)
            unexpected_form = sorted(set(request.form) - {"units"})
            if unexpected_form:
                raise ScenarioLibraryError(
                    "E_IMPORT_FIELD", "multipart form contains unsupported fields",
                    details={"unsupported": unexpected_form},
                )
            if filename.endswith(".csv"):
                result = import_csv_scenario(raw, units=units)
            elif filename.endswith(".json"):
                result = import_json_scenario(decode_json_strict(raw), units=units)
            else:
                raise ScenarioLibraryError(
                    "E_IMPORT_FORMAT", "uploaded file must have a .json or .csv extension"
                )
            return jsonify(result)

        mimetype = (request.mimetype or "").lower()
        if mimetype in {"text/csv", "application/csv"}:
            return jsonify(import_csv_scenario(request.get_data(cache=True)))
        if not request.is_json:
            raise ScenarioLibraryError(
                "E_CONTENT_TYPE",
                "import accepts application/json, text/csv, or multipart form data",
                415,
            )
        document = decode_json_strict(request.get_data(cache=True))
        if isinstance(document, dict) and document.get("format") == "csv":
            allowed = {"format", "content", "units"}
            unknown = sorted(set(document) - allowed)
            if unknown:
                raise ScenarioLibraryError(
                    "E_IMPORT_FIELD", "CSV import wrapper contains unsupported fields",
                    details={"unsupported": unknown},
                )
            if not isinstance(document.get("content"), str):
                raise ScenarioLibraryError("E_CSV", "CSV content must be a string")
            return jsonify(
                import_csv_scenario(document["content"], units=document.get("units"))
            )
        return jsonify(import_json_scenario(document))

    @app.post("/api/validate")
    def validate():
        payload = request.get_json(silent=True)
        if payload is None:
            return _error("E_JSON", "request body must be valid JSON", 400)
        scenario = payload["scenario"] if isinstance(payload, dict) and "scenario" in payload else payload
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        return jsonify({"valid": not report["errors"], **report}), 200 if not report["errors"] else 422

    @app.get("/api/data/status")
    def get_data_status():
        try:
            return jsonify(data_status(app.config["DATA_DATABASE"]))
        except DataHubError as exc:
            return _error("E_DATA_HUB", str(exc), 422)

    @app.get("/api/data/config")
    def get_data_hub_config():
        return jsonify({"config": get_data_config(app.config["DATA_DATABASE"])})

    @app.post("/api/data/config")
    def set_data_hub_config():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        patch = payload.get("config", payload)
        try:
            return jsonify({"config": update_data_config(patch, app.config["DATA_DATABASE"])})
        except (DataHubError, TypeError, ValueError) as exc:
            return _error("E_DATA_CONFIG", str(exc), 422)

    @app.post("/api/data/ingest")
    def ingest_field_data():
        """Field-device ingress endpoint.

        Devices/gateways may POST wind/PV/load power directly, or environmental
        variables such as wind speed and irradiance. Provenance remains attached
        to the stored row and is later shown by the rolling controller.
        """
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        try:
            stored = ingest_http_measurement(payload, app.config["DATA_DATABASE"])
            return jsonify({
                "ok": True,
                "status": "accepted",
                "measurement": stored,
                "contract": {
                    "timestamp": "ISO-8601 with UTC offset (omitted means server receive time)",
                    "server_source": stored["source"],
                    "quality": "server-assessed; client quality claims are audit metadata only",
                },
            }), 201
        except (DataHubError, TypeError, ValueError) as exc:
            return _error("E_MEASUREMENT", str(exc), 422)

    @app.post("/api/data/ingest/batch")
    def ingest_field_data_batch():
        payload = request.get_json(silent=True)
        records = payload.get("records") if isinstance(payload, dict) else None
        if not isinstance(records, list) or not 1 <= len(records) <= 1000:
            return _error("E_MEASUREMENT_BATCH", "records must be an array containing 1 to 1000 objects", 422)
        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for index, record in enumerate(records):
            try:
                if not isinstance(record, dict):
                    raise DataHubError("measurement must be an object")
                accepted.append(ingest_gateway_measurement(
                    record,
                    app.config["DATA_DATABASE"],
                    transport="http_json_batch",
                    source_prefix="field_http",
                ))
            except (DataHubError, TypeError, ValueError) as exc:
                rejected.append({"index": index, "error": str(exc)})
        body = {
            "ok": not rejected,
            "status": "accepted" if not rejected else "partially_accepted" if accepted else "rejected",
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
            "measurements": accepted,
            "errors": rejected,
            "atomic": False,
        }
        return jsonify(body), 201 if not rejected else 207 if accepted else 422

    @app.post("/api/data/ingest/csv")
    def ingest_field_data_csv():
        if request.files:
            upload = request.files.get("file")
            if upload is None:
                return _error("E_MEASUREMENT_CSV", "multipart upload must contain a file field", 400)
            try:
                content = upload.read().decode("utf-8-sig", errors="strict")
            except UnicodeDecodeError as exc:
                return _error("E_MEASUREMENT_CSV", f"CSV must be UTF-8: {exc}", 422)
        elif request.mimetype == "text/csv":
            try:
                content = request.get_data(cache=False).decode("utf-8-sig", errors="strict")
            except UnicodeDecodeError as exc:
                return _error("E_MEASUREMENT_CSV", f"CSV must be UTF-8: {exc}", 422)
        else:
            payload = request.get_json(silent=True)
            content = payload.get("csv") if isinstance(payload, dict) else None
            if not isinstance(content, str):
                return _error("E_MEASUREMENT_CSV", "send text/csv, multipart file, or JSON with a csv string", 400)
        try:
            reader = csv.DictReader(io.StringIO(content, newline=""))
            if not reader.fieldnames:
                raise DataHubError("CSV header is missing")
            fieldnames = [str(name or "").strip() for name in reader.fieldnames]
            if len(set(fieldnames)) != len(fieldnames):
                raise DataHubError("CSV header contains duplicate columns")
            allowed = set(MEASUREMENT_FIELDS) | {
                "timestamp", "device_id", "source", "quality", "wind_height_m", "radiation_interval"
            }
            unsupported = sorted(set(fieldnames) - allowed)
            if unsupported:
                raise DataHubError(f"unsupported CSV columns: {', '.join(unsupported)}")
            rows = list(reader)
            if not 1 <= len(rows) <= 10000:
                raise DataHubError("CSV must contain 1 to 10000 data rows")
        except (UnicodeDecodeError, csv.Error, DataHubError) as exc:
            return _error("E_MEASUREMENT_CSV", str(exc), 422)
        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for row_number, row in enumerate(rows, start=2):
            if None in row:
                rejected.append({"row": row_number, "error": "row contains more values than the CSV header"})
                continue
            record = {
                str(key).strip(): value.strip() if isinstance(value, str) else value
                for key, value in row.items()
                if key is not None and value not in (None, "")
            }
            try:
                accepted.append(ingest_gateway_measurement(
                    record,
                    app.config["DATA_DATABASE"],
                    transport="http_csv",
                    source_prefix="field_http",
                ))
            except (DataHubError, TypeError, ValueError) as exc:
                rejected.append({"row": row_number, "error": str(exc)})
        body = {
            "ok": not rejected,
            "status": "accepted" if not rejected else "partially_accepted" if accepted else "rejected",
            "accepted_count": len(accepted),
            "rejected_count": len(rejected),
            "measurements": accepted,
            "errors": rejected,
            "atomic": False,
        }
        return jsonify(body), 201 if not rejected else 207 if accepted else 422

    @app.get("/api/devices/status")
    def get_device_status():
        return jsonify(device_status(app.config["DEVICE_CONFIG"]))

    @app.post("/api/devices/config")
    def set_device_config():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        try:
            cfg = save_device_config(payload.get("config", payload), app.config["DEVICE_CONFIG"])
            return jsonify({"ok": True, "config": cfg, "status": device_status(app.config["DEVICE_CONFIG"])})
        except (DeviceIOError, TypeError, ValueError) as exc:
            return _error("E_DEVICE_CONFIG", str(exc), 422)

    @app.post("/api/devices/read-once")
    def read_device_once():
        try:
            result = acquisition_manager.read_and_store(app.config["DEVICE_CONFIG"], app.config["DATA_DATABASE"])
            return jsonify({
                "ok": True, "result": result,
                "device_status": device_status(app.config["DEVICE_CONFIG"]),
                "data_status": data_status(app.config["DATA_DATABASE"]),
            })
        except DeviceIOError as exc:
            return _error("E_DEVICE_READ", str(exc), 422)

    @app.post("/api/devices/acquisition/start")
    def start_device_acquisition():
        try:
            status = acquisition_manager.start(app.config["DEVICE_CONFIG"], app.config["DATA_DATABASE"])
            return jsonify({"ok": True, "acquisition": status})
        except DeviceIOError as exc:
            return _error("E_DEVICE_START", str(exc), 422)

    @app.post("/api/devices/acquisition/stop")
    def stop_device_acquisition():
        return jsonify({"ok": True, "acquisition": acquisition_manager.stop()})

    @app.post("/api/devices/mqtt/start")
    def start_mqtt_ingestion():
        try:
            status = mqtt_ingestion_manager.start(
                app.config["DEVICE_CONFIG"], app.config["DATA_DATABASE"]
            )
            return jsonify({"ok": True, "mqtt": status})
        except (DeviceIOError, OSError, ValueError) as exc:
            return _error("E_MQTT_START", str(exc), 422)

    @app.post("/api/devices/mqtt/stop")
    def stop_mqtt_ingestion():
        return jsonify({"ok": True, "mqtt": mqtt_ingestion_manager.stop()})

    @app.post("/api/devices/simulate")
    def simulate_device_data():
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        try:
            measurement = simulate_measurement(payload, app.config["DATA_DATABASE"])
            return jsonify({
                "ok": True, "measurement": measurement,
                "data_status": data_status(app.config["DATA_DATABASE"]),
                "note": "模拟值只用于验证设备数据链路，不会标记为现场实测。",
            }), 201
        except (DeviceIOError, DataHubError, TypeError, ValueError) as exc:
            return _error("E_DEVICE_SIM", str(exc), 422)

    @app.post("/api/data/live/fetch")
    def fetch_live_weather():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        cfg = get_data_config(app.config["DATA_DATABASE"])
        try:
            lat = float(payload.get("latitude", cfg.get("latitude")))
            lon = float(payload.get("longitude", cfg.get("longitude")))
        except (TypeError, ValueError):
            return _error("E_LOCATION", "请先设置有效的纬度和经度", 422)
        try:
            cfg = update_data_config({
                "latitude": lat,
                "longitude": lon,
                **({"timezone": payload["timezone"]} if payload.get("timezone") else {}),
            }, app.config["DATA_DATABASE"])
        except DataHubError as exc:
            return _error("E_LOCATION", str(exc), 422, details=exc.api_details())
        try:
            measurement = fetch_online_current(
                scenario, latitude=lat, longitude=lon, cfg=cfg,
                path=app.config["DATA_DATABASE"],
            )
            return jsonify({
                "ok": True,
                "measurement": measurement,
                "provenance": measurement.get("meta", {}),
                "status": data_status(app.config["DATA_DATABASE"]),
                "note": "风速/辐照度来自在线气象；换算得到的风电/光伏功率属于估计值，不是现场实测。",
            })
        except DataHubError as exc:
            return _error("E_ONLINE_WEATHER", str(exc), 502, details=exc.api_details())

    @app.post("/api/data/history/sync")
    def sync_online_history():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        force_refresh = payload.get("force_refresh", False)
        if not isinstance(force_refresh, bool):
            return _error("E_HISTORY_SYNC", "force_refresh must be a boolean", 422)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        cfg = get_data_config(app.config["DATA_DATABASE"])
        try:
            lat = float(payload.get("latitude", cfg.get("latitude")))
            lon = float(payload.get("longitude", cfg.get("longitude")))
            days = int(payload.get("days", cfg.get("history_window_days", 60)))
        except (TypeError, ValueError):
            return _error("E_HISTORY_SYNC", "训练窗口、纬度或经度无效", 422)
        try:
            cfg = update_data_config({
                "latitude": lat, "longitude": lon, "history_window_days": days,
                **({"timezone": payload["timezone"]} if payload.get("timezone") else {}),
            }, app.config["DATA_DATABASE"])
        except DataHubError as exc:
            return _error("E_HISTORY_SYNC", str(exc), 422, details=exc.api_details())
        try:
            existing_history = payload.get("existing_history") if isinstance(payload.get("existing_history"), dict) else {}
            existing_meta = existing_history.get("_meta") if isinstance(existing_history.get("_meta"), dict) else {}
            reusable_load = None if existing_meta.get("load_quality") == "estimated_not_measured" else existing_history.get("load_kw")
            history = build_online_history(
                scenario,
                latitude=lat,
                longitude=lon,
                days=days,
                load_history=reusable_load,
                cfg=cfg,
                path=app.config["DATA_DATABASE"],
                force_refresh=force_refresh,
            )
            return jsonify({
                "ok": True,
                "status": history.get("_meta", {}).get("status"),
                "history": history,
                "provenance": history.get("_meta", {}),
                "config": cfg,
            })
        except DataHubError as exc:
            return _error("E_HISTORY_SYNC", str(exc), 502, details=exc.api_details())

    @app.get("/api/data/latest")
    def get_latest_data_point():
        return jsonify({
            "latest": latest_measurement(app.config["DATA_DATABASE"]),
            "status": data_status(app.config["DATA_DATABASE"]),
        })

    @app.post("/api/multiscale/live-step")
    def run_multiscale_live_step():
        """Execute the rolling controller through the current 15-minute slot.

        The controller replays from midnight using only measurements available up
        to each rolling instant. Missing measurement slots remain forecast
        baselines and are explicitly labelled as such. This makes the live path
        usable before field hardware is connected, without mislabelling modeled
        values as measurements.
        """
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        grid_error = _fixed_intraday_grid_error(scenario)
        if grid_error:
            return _error("E_MPC_GRID", grid_error, 422)
        forecast = payload.get("forecast") or {}
        forecast_error = _forecast_contract_error(forecast, scenario)
        if forecast_error:
            return _error("E_FORECAST_REQUIRED", forecast_error, 422)
        periods = int(scenario.get("time", {}).get("periods", 24))
        def _series(name):
            item = forecast.get(name) or {}
            return item.get("forecast") if isinstance(item, dict) else None
        if not all(isinstance(_series(name), list) and len(_series(name)) == periods for name in ("wind", "pv", "load")):
            return _error("E_FORECAST_REQUIRED", "必须先完成日前风光荷预测", 422)

        day_ahead_run_id = payload.get("day_ahead_run_id")
        if not isinstance(day_ahead_run_id, str) or not day_ahead_run_id.strip():
            return _error("E_DAY_AHEAD_REQUIRED", "必须先完成日前优化调度", 422)
        day_ahead_record = load_run(day_ahead_run_id.strip())
        if day_ahead_record is None:
            return _error("E_DAY_AHEAD_RUN_NOT_FOUND", "日前调度运行记录不存在", 404)
        day_ahead_result = day_ahead_record.get("result") if isinstance(day_ahead_record.get("result"), dict) else {}
        if day_ahead_result.get("status") not in {"AC_FEASIBLE_NATIVE", "PRELIMINARY_AC_FEASIBLE", "OPTIMAL", "OPTIMAL_WITHIN_GAP", "FEASIBLE_WITH_GAP"}:
            return _error("E_DAY_AHEAD_NOT_EXECUTABLE", "日前调度结果不可执行", 422)
        if day_ahead_record.get("case_sha256") != canonical_sha256(scenario):
            return _error("E_DAY_AHEAD_CASE_MISMATCH", "日前计划与当前场景不一致，请重新执行日前调度", 422)
        forecast_hash = canonical_sha256(forecast)
        archived_request = day_ahead_record.get("request") if isinstance(day_ahead_record.get("request"), dict) else {}
        archived_forecast_hash = archived_request.get("forecast_sha256") or day_ahead_result.get("forecast_sha256")
        if archived_forecast_hash != forecast_hash:
            return _error("E_DAY_AHEAD_FORECAST_MISMATCH", "日前计划不是由当前日前预测生成，请重新执行日前调度", 422)

        cfg = get_data_config(app.config["DATA_DATABASE"])
        source = str(payload.get("source") or "online").lower()
        progress_id, progress_failure = begin_progress(payload, "multiscale_live", total_units=1)
        if progress_failure is not None:
            return progress_failure

        def reject_live(code: str, message: str, status: int, details=None):
            fail_progress(progress_id, {"code": code, "message": message}, stage="failed")
            return _error(code, message, status, details=details)

        update_progress(progress_id, percent=1.0, stage="collecting_actual", stage_label="读取当前数据并构建滚动边界")
        current_weather_error = None
        try:
            tz = resolve_timezone(cfg["timezone"])
            target = forecast.get("target_weather") or {}
            if not isinstance(target, dict):
                return reject_live("E_FORECAST_DATE", "日前气象来源无效，请重新生成日前计划。", 422)
            if target.get("target_date") and (target.get("timezone") != cfg["timezone"]
                                              or target["target_date"] != datetime.now(tz).date().isoformat()):
                return reject_live("E_FORECAST_DATE", "当前日前计划的日期或时区与实时数据不一致，请同步历史并刷新日前计划。", 422)
            if source == "online":
                lat = _finite_option(payload.get("latitude", cfg.get("latitude")), "latitude")
                lon = _finite_option(payload.get("longitude", cfg.get("longitude")), "longitude")
                if target.get("status") == "ok" and (lat != target.get("latitude") or lon != target.get("longitude")):
                    return reject_live("E_FORECAST_SITE", "气象位置与日前预测不同，请按当前位置重新生成日前计划。", 422)
                cfg = update_data_config({"latitude": lat, "longitude": lon}, app.config["DATA_DATABASE"])
                try:
                    fetch_online_current(scenario, latitude=lat, longitude=lon, cfg=cfg, path=app.config["DATA_DATABASE"])
                except DataHubError as exc:
                    current_weather_error = str(exc)
            elif source == "device":
                device = latest_device_measurement(app.config["DATA_DATABASE"])
                if not device:
                    return reject_live("E_DEVICE_DATA", "尚未收到设备数据，请先向 /api/data/ingest 上报数据。", 422)
                if device.get("freshness", {}).get("status") != "fresh":
                    return reject_live("E_DEVICE_STALE", "设备数据已过期，请等待新样本。", 422, device.get("freshness"))
            else:
                return reject_live("E_LIVE_SOURCE", "请选择在线气象或设备实测作为滚动数据源。", 422)

            now_local = datetime.now(tz)
            quarter_index = now_local.hour * 4 + now_local.minute // 15
            actual, provenance = actual_series_for_day(
                forecast, local_day=now_local.date(), scenario=scenario,
                cfg=cfg, path=app.config["DATA_DATABASE"], source_mode=source, latest_slot=quarter_index,
            )
        except DataHubError as exc:
            return reject_live("E_LIVE_DATA", str(exc), 502, exc.api_details())
        except (TypeError, ValueError) as exc:
            return reject_live("E_LOCATION", str(exc), 422)

        observed = provenance.get("slot_observed")
        if source == "device" and observed is not None and not any(
            any(mask[max(0, quarter_index - ISSUE_STEPS):quarter_index + 1]) for mask in observed.values()
        ):
            return reject_live("E_LIVE_SLOT_MISSING", "近期没有可用于风光荷调度的设备测量。", 422)

        day_ahead_schedule = {}
        electrolyzer_results = day_ahead_result.get("electrolyzers") if isinstance(day_ahead_result.get("electrolyzers"), dict) else {}
        schedule_error = _electrolyzer_schedule_error(
            electrolyzer_results, scenario, nested_records=True
        )
        if schedule_error:
            return reject_live("E_DAY_AHEAD_SCHEDULE", schedule_error, 422)
        for asset in scenario.get("electrolyzers", []):
            asset_id = str(asset.get("id"))
            record = electrolyzer_results.get(asset_id) if isinstance(electrolyzer_results.get(asset_id), dict) else {}
            values = record.get("power_kw")
            if not isinstance(values, list) or len(values) != periods:
                return reject_live("E_DAY_AHEAD_SCHEDULE", f"日前计划缺少 {asset_id} 的完整功率序列", 422)
            day_ahead_schedule[asset_id] = values

        options = payload.get("options") or {}
        if not isinstance(options, dict):
            return reject_live("E_OPTIONS_TYPE", "options must be a JSON object", 422)
        try:
            trigger_pct = _finite_option(options.get("trigger_pct", 3.0), "trigger_pct")
            horizon_hours = _finite_option(options.get("horizon_hours", 2.0), "horizon_hours")
            mpc_population_size = _bounded_int_option(
                options.get("mpc_population_size", 28), "mpc_population_size", 24, 240
            )
            mpc_generations = _bounded_int_option(
                options.get("mpc_generations", 12), "mpc_generations", 10, 400
            )
            parallel_threads = _bounded_int_option(options.get("parallel_threads", 0), "parallel_threads", 0, 32)
            realtime_response_seconds = _finite_option(
                options.get("realtime_response_seconds", 60.0), "realtime_response_seconds"
            )
            solver_info = day_ahead_result.get("solver") if isinstance(day_ahead_result.get("solver"), dict) else {}
            day_ahead_seconds = _finite_option(
                solver_info.get("total_seconds", 0.0) or 0.0, "day-ahead solver total_seconds"
            )
            if not 0.1 <= trigger_pct <= 30.0:
                raise ValueError("trigger_pct must be in [0.1, 30]")
            if not 1.0 <= horizon_hours <= 4.0:
                raise ValueError("horizon_hours must be in [1, 4]")
            if not 0.1 <= realtime_response_seconds <= 3600.0:
                raise ValueError("realtime_response_seconds must be in [0.1, 3600]")
            if day_ahead_seconds < 0.0:
                raise ValueError("day-ahead solver total_seconds must be nonnegative")
        except ValueError as exc:
            return reject_live("E_MPC_OPTION", str(exc), 422)
        native_options = {
            "trigger_pct": trigger_pct,
            "mpc_horizon_steps": MPC_STEPS,
            "rolling_steps": quarter_index + 1,
            "parallel_threads": parallel_threads,
            "mpc_population_size": mpc_population_size,
            "mpc_generations": mpc_generations,
            "realtime_response_seconds": realtime_response_seconds,
            "dayahead_ms": day_ahead_seconds * 1000.0,
        }
        cycle_lock = None
        try:
            data_database = app.config["DATA_DATABASE"]
            scope = canonical_sha256({
                "forecast_steps": FORECAST_STEPS,
                "date": now_local.date().isoformat(),
                "run": day_ahead_run_id.strip(), "source": source, "forecast": forecast_hash,
                "timezone": cfg["timezone"], "latitude": cfg.get("latitude"), "longitude": cfg.get("longitude"),
                "conversion": {key: cfg[key] for key in CONVERSION_FIELDS},
            })
            with live_dispatch_locks_guard:
                candidate_lock = live_dispatch_locks.get(scope)
                if candidate_lock is None:
                    candidate_lock = threading.Lock()
                    live_dispatch_locks[scope] = candidate_lock
            if not candidate_lock.acquire(blocking=False):
                return reject_live("E_LIVE_BUSY", "本场景正在执行滚动计算。", 409)
            cycle_lock = candidate_lock
            previous = live_dispatch_snapshot(data_database, scope)
            sample_times = provenance.get("last_sample_at")
            sample_key = [
                sample_times[quarter_index] if sample_times else None,
                {key: actual[key][quarter_index] for key, mask in (observed or {}).items() if mask[quarter_index]},
            ]
            cached_controls = []
            if previous:
                last_index = previous["quarter_index"]
                if last_index > quarter_index:
                    return reject_live("E_LIVE_ORDER", "当前时钟早于最近已执行的时段。", 409)
                stored_result = previous["result"]
                if last_index == quarter_index and previous["sample_key"] == sample_key:
                    stored_result["live"]["update_kind"] = "unchanged"
                    stored_result["performance"]["mpc_solves_this_request"] = 0
                    complete_progress(progress_id, stage="completed", stage_label="沿用本时段已计算的控制量",
                                      completed_units=quarter_index + 1, total_units=quarter_index + 1)
                    return jsonify(stored_result)
                cached_controls = stored_result["execution"]["live_control_steps"]
                committed = min(quarter_index, last_index + 1)
                old_source = stored_result["live"]["provenance"]
                for key, values in actual.items():
                    values[:committed] = stored_result["actual"][key][:committed]
                    if observed is not None:
                        observed[key][:committed] = old_source["slot_observed"][key][:committed]
                if observed is not None:
                    provenance["measurement_slots"] = sum(any(values) for values in zip(*observed.values()))
                for field in ("samples_per_slot", "slot_quality", "slot_source", "last_sample_at"):
                    if field in provenance and field in old_source:
                        provenance[field][:committed] = old_source[field][:committed]
                if last_index == quarter_index:
                    elapsed = (now_local - datetime.fromisoformat(previous["updated_at"])).total_seconds()
                    if elapsed <= 0:
                        stored_result["live"]["update_kind"] = "unchanged"
                        stored_result["performance"]["mpc_solves_this_request"] = 0
                        complete_progress(progress_id, stage="completed", stage_label="沿用本时段已计算的控制量",
                                          completed_units=quarter_index + 1, total_units=quarter_index + 1)
                        return jsonify(stored_result)
                    native_options["realtime_response_seconds"] = min(realtime_response_seconds, elapsed)
            block = quarter_index // ISSUE_STEPS
            issues = intraday_forecast_issues(data_database, scope, block)
            if not issues or issues[-1]["block_index"] != block:
                update_progress(progress_id, percent=2.0, stage="intraday_forecast",
                                stage_label="发布未来 4 h 的日内风光荷预测")
                weather = weather_metadata = None
                if cfg.get("latitude") is not None and cfg.get("longitude") is not None:
                    start = now_local.replace(minute=now_local.minute // 15 * 15, second=0, microsecond=0)
                    try:
                        weather, weather_metadata = fetch_online_intraday_weather(
                            scenario, cfg=cfg, start=start, count=FORECAST_STEPS,
                        )
                    except DataHubError as exc:
                        weather_metadata = {"status": "unavailable", "message": str(exc)}
                issue = build_intraday_issue(
                    scenario, quarter_hour_baseline(forecast), actual, observed or {}, quarter_index,
                    weather=weather, weather_metadata=weather_metadata, issued_at=datetime.now(tz),
                )
                if source == "online" and weather_metadata and weather_metadata.get("status") == "unavailable" and all(
                    value == "day_ahead_fallback" for value in issue["channel_sources"].values()
                ):
                    return reject_live("E_INTRADAY_FORECAST", "暂无可用于日内重预测的数据。 " + weather_metadata["message"], 502)
                save_intraday_forecast_issue(data_database, scope, block, issue)
                issues = intraday_forecast_issues(data_database, scope, block)
            update_progress(progress_id, total_units=quarter_index + 1, percent=3.0,
                            stage="queued_native_engine", stage_label="实测边界已准备 等待原生计算线程")
            result = native_engine.multiscale(
                scenario, native_options, payload.get("history") or {}, forecast,
                day_ahead_schedule, actual=actual,
                actual_source={"mode": source, **provenance},
                intraday_forecast_issues=issues,
                prior_live_controls=cached_controls,
                progress_id=progress_id, progress_callback=rolling_progress_callback(progress_id),
            )
            if result.get("status") != "OK":
                fail_progress(progress_id, {"code": "E_INTRADAY_INFEASIBLE", "message": intraday_failure_message(result)},
                              stage="execution_rejected", stage_label="当前区间没有可执行指令")
                return _error("E_INTRADAY_INFEASIBLE", intraday_failure_message(result), 422, details=result)
            result["live"] = {
                "source": source,
                "update_kind": "feedback" if len(cached_controls) > quarter_index else "mpc",
                "local_time": now_local.isoformat(),
                "quarter_index": quarter_index,
                "measurement_slots": provenance.get("measurement_slots", 0),
                "current_observation_available": any(mask[quarter_index] for mask in observed.values()) if observed else None,
                "current_weather_error": current_weather_error,
                "next_roll_at": ((now_local.replace(second=0, microsecond=0) + timedelta(minutes=(15 - now_local.minute % 15) % 15 or 15))).isoformat(),
                "next_forecast_at": (now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                                     + timedelta(minutes=15 * (block + 1) * ISSUE_STEPS)).isoformat(),
                "provenance": provenance,
            }
            if result.get("execution", {}).get("live_control_steps"):
                save_live_dispatch_snapshot(data_database, scope, {
                    "quarter_index": quarter_index, "sample_key": sample_key,
                    "updated_at": now_local.isoformat(), "result": result,
                })
            complete_progress(progress_id, stage="completed", stage_label="当前滚动窗口计算和校验完成",
                              completed_units=quarter_index + 1, total_units=quarter_index + 1)
            return jsonify(result)
        except NativeEngineError as exc:
            fail_progress(progress_id, {"code": "E_NATIVE_CPP", "message": str(exc)}, stage="failed")
            return _error("E_NATIVE_CPP", str(exc), 503)
        finally:
            if cycle_lock is not None:
                cycle_lock.release()

    @app.post("/api/forecast/run")
    def run_forecast():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        grid_error = _fixed_intraday_grid_error(scenario)
        if grid_error:
            return _error("E_FORECAST_GRID", grid_error, 422)
        history = payload.get("history") or {}
        if not isinstance(history, dict):
            return _error("E_HISTORY", "history must be an object", 422)
        required = ("wind_kw", "pv_kw", "load_kw")
        min_history_days = 60
        bad = [key for key in required if not isinstance(history.get(key), list) or len(history.get(key) or []) < min_history_days]
        if bad:
            return _error("E_HISTORY_REQUIRED", f"LSTM 日前预测至少需要 {min_history_days} 个完整历史日的风电 光伏和负荷数据", 422, details={"missing_or_short": bad, "minimum_history_days": min_history_days})
        try:
            from backend.lstm_forecast import ForecastDataError, ForecastEnvironmentMissing
            forecast = _run_lstm_forecast(scenario, history)
            meta = history.get("_meta") if isinstance(history.get("_meta"), dict) else {}
            if str(forecast.get("history_source", "")).startswith("open_meteo_"):
                target_day = None
                try:
                    target_day = date.fromisoformat(str(meta.get("end_date", ""))) + timedelta(days=1)
                    cfg = {**get_data_config(app.config["DATA_DATABASE"]), **(meta.get("power_conversion") or {}),
                           "timezone": meta.get("timezone")}
                    if not cfg["timezone"]:
                        raise ValueError("missing history timezone")
                    latitude = _finite_option(meta.get("latitude"), "latitude")
                    longitude = _finite_option(meta.get("longitude"), "longitude")
                    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                        raise ValueError("invalid history coordinates")
                    power, provenance = fetch_online_day_ahead_weather(
                        scenario, latitude=latitude, longitude=longitude, day=target_day, cfg=cfg,
                    )
                except (DataHubError, TypeError, ValueError) as exc:
                    forecast["target_weather"] = {
                        "status": "unavailable", "target_date": target_day.isoformat() if target_day else None,
                        "timezone": meta.get("timezone"), "message": str(exc),
                    }
                else:
                    for channel, values in power.items():
                        channel_forecast = forecast[channel]
                        channel_forecast["forecast"] = values
                        for interval_field in ("lower95", "upper95", "interval"):
                            channel_forecast.pop(interval_field, None)
                    forecast["target_weather"] = provenance
                    forecast["method_short"] = "Open-Meteo 风光 / LSTM 负荷"
                    forecast["target_semantics"] = "target-day Open-Meteo model wind/PV power and LSTM load forecast"
            return jsonify(forecast)
        except ForecastEnvironmentMissing as exc:
            return _error("E_LSTM_ENV", str(exc), 503, details={"installer": "tools/setup/install_forecast.bat"})
        except ForecastDataError as exc:
            return _error("E_LSTM_DATA", str(exc), 422)
        except subprocess.TimeoutExpired:
            return _error("E_LSTM_TIMEOUT", "LSTM training exceeded the 15 minute safety timeout", 504)
        except Exception as exc:
            app.logger.exception("LSTM forecast failed")
            return _error("E_LSTM_FORECAST", str(exc), 500)

    @app.post("/api/multiscale/run")
    def run_multiscale():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        grid_error = _fixed_intraday_grid_error(scenario)
        if grid_error:
            return _error("E_MPC_GRID", grid_error, 422)
        options = payload.get("options") or {}
        if not isinstance(options, dict):
            return _error("E_OPTIONS_TYPE", "options must be a JSON object", 422)
        try:
            trigger_pct = _finite_option(options.get("trigger_pct", 3.0), "trigger_pct")
            horizon_hours = _finite_option(options.get("horizon_hours", 2.0), "horizon_hours")
            mpc_population_size = _bounded_int_option(
                options.get("mpc_population_size", 28), "mpc_population_size", 24, 240
            )
            mpc_generations = _bounded_int_option(
                options.get("mpc_generations", 12), "mpc_generations", 10, 400
            )
            parallel_threads = _bounded_int_option(options.get("parallel_threads", 0), "parallel_threads", 0, 32)
            realtime_response_seconds = _finite_option(
                options.get("realtime_response_seconds", 60.0), "realtime_response_seconds"
            )
        except ValueError as exc:
            return _error("E_MPC_OPTION", str(exc), 422)
        if not 0.1 <= trigger_pct <= 30:
            return _error("E_MPC_TRIGGER", "trigger_pct must be in [0.1, 30]", 422)
        if not 1.0 <= horizon_hours <= 4.0:
            return _error("E_MPC_HORIZON", "horizon_hours must be in [1, 4]", 422)
        if not 0.1 <= realtime_response_seconds <= 3600.0:
            return _error(
                "E_MPC_RESPONSE_INTERVAL",
                "realtime_response_seconds must be in [0.1, 3600]",
                422,
            )
        history = payload.get("history") or {}
        if not isinstance(history, dict):
            return _error("E_HISTORY", "history must be an object", 422)
        forecast = payload.get("forecast") or {}
        forecast_error = _forecast_contract_error(forecast, scenario)
        if forecast_error:
            return _error("E_FORECAST_REQUIRED", forecast_error, 422)
        def _forecast_series(name):
            item = forecast.get(name) or {}
            return item.get("forecast") if isinstance(item, dict) else None
        if not all(isinstance(_forecast_series(name), list) and len(_forecast_series(name)) == int(scenario.get("time", {}).get("periods", 24)) for name in ("wind", "pv", "load")):
            return _error("E_FORECAST_REQUIRED", "必须先完成日前风光荷预测 再启动日内滚动优化", 422)
        day_ahead_run_id = payload.get("day_ahead_run_id")
        if not isinstance(day_ahead_run_id, str) or not day_ahead_run_id.strip():
            return _error("E_DAY_AHEAD_REQUIRED", "必须先完成日前优化调度，再启动日内滚动", 422)
        day_ahead_record = load_run(day_ahead_run_id.strip())
        if day_ahead_record is None:
            return _error("E_DAY_AHEAD_RUN_NOT_FOUND", "日前调度运行记录不存在", 404)
        day_ahead_result = day_ahead_record.get("result") if isinstance(day_ahead_record.get("result"), dict) else {}
        if day_ahead_result.get("status") not in {"AC_FEASIBLE_NATIVE", "PRELIMINARY_AC_FEASIBLE", "OPTIMAL", "OPTIMAL_WITHIN_GAP", "FEASIBLE_WITH_GAP"}:
            return _error("E_DAY_AHEAD_NOT_EXECUTABLE", "日前调度结果不可执行，不能进入日内滚动", 422)
        current_case_hash = canonical_sha256(scenario)
        if day_ahead_record.get("case_sha256") != current_case_hash:
            return _error("E_DAY_AHEAD_CASE_MISMATCH", "日前计划与当前场景不一致，请重新执行日前调度", 422)
        forecast_hash = canonical_sha256(forecast)
        archived_request = day_ahead_record.get("request") if isinstance(day_ahead_record.get("request"), dict) else {}
        archived_forecast_hash = archived_request.get("forecast_sha256") or day_ahead_result.get("forecast_sha256")
        if archived_forecast_hash != forecast_hash:
            return _error("E_DAY_AHEAD_FORECAST_MISMATCH", "日前计划不是由当前日前预测生成，请重新执行日前调度", 422)
        day_ahead_schedule = {}
        electrolyzer_results = day_ahead_result.get("electrolyzers") if isinstance(day_ahead_result.get("electrolyzers"), dict) else {}
        schedule_error = _electrolyzer_schedule_error(
            electrolyzer_results, scenario, nested_records=True
        )
        if schedule_error:
            return _error("E_DAY_AHEAD_SCHEDULE", schedule_error, 422)
        periods = int(scenario.get("time", {}).get("periods", 24))
        for asset in scenario.get("electrolyzers", []):
            asset_id = str(asset.get("id"))
            record = electrolyzer_results.get(asset_id) if isinstance(electrolyzer_results.get(asset_id), dict) else {}
            values = record.get("power_kw")
            if not isinstance(values, list) or len(values) != periods:
                return _error("E_DAY_AHEAD_SCHEDULE", f"日前计划缺少 {asset_id} 的完整功率序列", 422)
            day_ahead_schedule[asset_id] = values
        day_ahead_ms = 0.0
        solver_info = day_ahead_result.get("solver") if isinstance(day_ahead_result.get("solver"), dict) else {}
        raw_day_ahead_seconds = solver_info.get("total_seconds", 0.0) or 0.0
        try:
            day_ahead_seconds = _finite_option(
                raw_day_ahead_seconds, "day-ahead solver total_seconds"
            )
        except ValueError as exc:
            return _error("E_DAY_AHEAD_SOLVER", str(exc), 422)
        if day_ahead_seconds < 0.0:
            return _error(
                "E_DAY_AHEAD_SOLVER",
                "day-ahead solver total_seconds must be nonnegative",
                422,
            )
        day_ahead_ms = day_ahead_seconds * 1000.0
        native_options = {
            "trigger_pct": trigger_pct,
            "mpc_horizon_steps": MPC_STEPS,
            "mpc_population_size": mpc_population_size,
            "mpc_generations": mpc_generations,
            "realtime_response_seconds": realtime_response_seconds,
            "dayahead_ms": day_ahead_ms,
            "parallel_threads": parallel_threads,
        }
        progress_id, progress_failure = begin_progress(payload, "multiscale_replay", total_units=96)
        if progress_failure is not None:
            return progress_failure
        update_progress(progress_id, percent=3.0, stage="validated", stage_label="日前计划和滚动输入校验完成")
        run_id = str(uuid.uuid4())
        stored_request = {"scenario": scenario, "options": native_options, "workflow": "forecast_day_ahead_intraday_realtime_cpp", "forecast_method": forecast.get("method_short") or forecast.get("method"), "forecast_sha256": forecast_hash, "day_ahead_run_id": day_ahead_run_id}
        try:
            _record_started(app.config["DATABASE"], run_id, stored_request)
            result = native_engine.multiscale(scenario, native_options, history, forecast, day_ahead_schedule,
                intraday_forecast_issues=replay_intraday_issues(scenario, forecast),
                progress_id=progress_id, progress_callback=rolling_progress_callback(progress_id))
            result["day_ahead_run_id"] = day_ahead_run_id
            result["day_ahead_reused"] = True
            result["forecast_sha256"] = forecast_hash
            result["run_id"] = run_id
            result["case_sha256"] = canonical_sha256(scenario)
            result["case_hash_algorithm"] = CASE_HASH_ALGORITHM
            result["workflow"] = "day_ahead_intraday_realtime"
            if result.get("status") != "OK":
                result["error"] = {"code": "E_INTRADAY_INFEASIBLE", "message": intraday_failure_message(result)}
                _record_finished(app.config["DATABASE"], run_id, result)
                fail_progress(progress_id, result["error"], stage="execution_rejected", stage_label="当前区间没有可执行指令")
                return _error("E_INTRADAY_INFEASIBLE", result["error"]["message"], 422, details=result)
            _record_finished(app.config["DATABASE"], run_id, result)
            complete_progress(progress_id, stage="completed", stage_label="整日滚动计算和校验完成",
                              completed_units=96, total_units=96, run_id=run_id)
            return jsonify(result)
        except NativeEngineError as exc:
            fail_progress(progress_id, {"code": "E_NATIVE_CPP", "message": str(exc)}, stage="failed")
            diagnostic = {"status": "NATIVE_ENGINE_FAILED", "run_id": run_id, "error": {"code": "E_NATIVE_CPP", "message": str(exc)}}
            try:
                _record_finished(app.config["DATABASE"], run_id, diagnostic)
            except Exception:
                pass
            return jsonify({"error": diagnostic["error"], "run_id": run_id}), 503

    @app.post("/api/realtime/respond")
    def run_realtime_response():
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        state = payload.get("state") or {}
        if not isinstance(state, dict):
            return _error("E_REALTIME_STATE", "state must be an object", 422)
        power_state = state.get("electrolyzer_power_kw", {})
        if not isinstance(power_state, dict):
            return _error(
                "E_REALTIME_STATE", "state.electrolyzer_power_kw must be an object", 422
            )
        asset_by_id = {
            str(asset["id"]): asset for asset in scenario.get("electrolyzers") or []
        }
        unknown = sorted(set(power_state) - set(asset_by_id))
        if unknown:
            return _error(
                "E_REALTIME_STATE",
                f"state.electrolyzer_power_kw contains unknown ids: {', '.join(unknown)}",
                422,
            )
        source_hash = state.get("source_case_sha256")
        if source_hash is not None and source_hash != canonical_sha256(scenario):
            return _error(
                "E_REALTIME_CASE_MISMATCH",
                "实时基准状态与当前场景快照不一致，请重新运行日内滚动",
                422,
            )
        if state.get("source") == "intraday_asset_execution" and set(power_state) != set(asset_by_id):
            return _error(
                "E_REALTIME_STATE",
                "日内实时基准必须包含每台电解槽的实际执行功率，不能使用技术总功率代替",
                422,
            )
        for asset_id, raw in power_state.items():
            try:
                value = _finite_option(raw, f"state.electrolyzer_power_kw.{asset_id}")
            except ValueError as exc:
                return _error("E_REALTIME_STATE", str(exc), 422)
            maximum = max(
                float(point["p_kw"]) for point in asset_by_id[asset_id]["breakpoints"]
            )
            if not 0.0 <= value <= maximum + 1e-6:
                return _error(
                    "E_REALTIME_STATE",
                    f"state.electrolyzer_power_kw.{asset_id} must be in [0, {maximum:g}] kW",
                    422,
                )
            minimum = min(float(point["p_kw"]) for point in asset_by_id[asset_id]["breakpoints"])
            if 1e-9 < value < minimum - 1e-6:
                return _error(
                    "E_REALTIME_STATE",
                    f"设备 {asset_id} 的实际功率 {value:g} kW 低于开机最小稳定功率 {minimum:g} kW（停机功率为 0）；不能截断或修造输入状态。",
                    422,
                )
        try:
            disturbance_kw = _finite_option(payload.get("disturbance_kw", 0.0), "disturbance_kw")
            interval = _finite_option(
                payload.get("response_interval_seconds", 1.0), "response_interval_seconds"
            )
        except ValueError as exc:
            return _error("E_REALTIME_INPUT", str(exc), 422)
        if not 0.001 <= interval <= 3600.0:
            return _error(
                "E_REALTIME_INPUT", "response_interval_seconds must be in [0.001, 3600]", 422
            )
        try:
            result = native_engine.realtime(scenario, state, disturbance_kw, interval)
            if result.get("status") != "OK":
                return _error("E_REALTIME_INFEASIBLE", "实时分配未通过设备状态检查；请检查逐台实际功率与运行约束。", 422, details=result)
            return jsonify(result)
        except NativeEngineError as exc:
            return _error("E_NATIVE_CPP", str(exc), 503)

    @app.post("/api/audit/milp")
    def run_certified_milp_audit():
        """Slow exact MILP/HiGHS path for mathematical certification, not rolling control."""
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        options = payload.get("options") or {}
        if not isinstance(options, dict):
            return _error("E_OPTIONS_TYPE", "options must be a JSON object", 422)
        try:
            audit_time_limit = _finite_option(options.get("time_limit_s", 180.0), "time_limit_s")
            audit_mip_gap = _finite_option(options.get("mip_gap", 1e-4), "mip_gap")
            audit_loss_iterations = _bounded_int_option(
                options.get("max_loss_iterations", 5), "max_loss_iterations", 0, 5
            )
        except ValueError as exc:
            return _error("E_AUDIT_OPTION", str(exc), 422)
        if not 1.0 <= audit_time_limit <= 3600.0:
            return _error("E_TIME_LIMIT", "time_limit_s must be in [1, 3600]", 422)
        if not 0.0 <= audit_mip_gap <= 0.2:
            return _error("E_MIP_GAP", "mip_gap must be in [0, 0.2]", 422)
        try:
            result = optimize_certified(
                scenario,
                time_limit_s=audit_time_limit,
                mip_gap=audit_mip_gap,
                tee=False,
                max_loss_iterations=audit_loss_iterations,
                verification_level="full",
                computation_mode="complete",
                require_loss_closure=True,
                objective_mode="application_cost",
            )
            result.setdefault("computation_audit", {})["audit_role"] = "offline_mathematical_certificate"
            return jsonify(result)
        except AuditEnvironmentMissing as exc:
            return _error("E_AUDIT_ENV", str(exc), 503, details=audit_status())
        except CertifiedAuditError as exc:
            return _error("E_CERTIFIED_AUDIT", str(exc), 422)

    @app.get("/api/progress/<progress_id>")
    def get_compute_progress(progress_id: str):
        try:
            normalized = validate_progress_id(progress_id)
        except ProgressIdError as exc:
            return _error("E_PROGRESS_ID", str(exc), 422)
        snapshot = progress_registry.get(normalized or "")
        if snapshot is None:
            return _error("E_PROGRESS_NOT_FOUND", "progress id does not exist or has expired", 404)
        response = jsonify(snapshot)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/optimize")
    def run_optimization():
        payload = request.get_json(silent=True)
        if payload is None:
            return _error("E_JSON", "request body must be valid JSON", 400)
        if not isinstance(payload, dict):
            return _error("E_BODY", "request body must be a JSON object", 422)
        scenario = payload["scenario"] if "scenario" in payload else default_scenario()
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        options = payload["options"] if "options" in payload else {}
        if not isinstance(options, dict):
            return _error("E_OPTIONS_TYPE", "options must be a JSON object", 422)
        forecast = payload.get("forecast") or {}
        if forecast and not isinstance(forecast, dict):
            return _error("E_FORECAST", "forecast must be an object", 422)
        periods = int(scenario.get("time", {}).get("periods", 24))
        def _day_ahead_forecast_ok(pack):
            if not isinstance(pack, dict):
                return False
            for name in ("wind", "pv", "load"):
                item = pack.get(name)
                if not isinstance(item, dict) or not isinstance(item.get("forecast"), list) or len(item["forecast"]) != periods:
                    return False
            return True
        if not _day_ahead_forecast_ok(forecast):
            return _error("E_FORECAST_REQUIRED", "日前优化必须先完成目标日风电 光伏 负荷预测", 422)
        forecast_error = _forecast_contract_error(forecast, scenario)
        if forecast_error:
            return _error("E_FORECAST_VALUES", forecast_error, 422)
        try:
            raw_time_limit = options.get("time_limit_s", 120.0)
            raw_mip_gap = options.get("mip_gap", 1e-4)
            if isinstance(raw_time_limit, bool) or isinstance(raw_mip_gap, bool):
                raise TypeError("boolean is not a numeric solver option")
            time_limit_s = float(raw_time_limit)
            mip_gap = float(raw_mip_gap)
        except (TypeError, ValueError, OverflowError):
            return _error("E_SOLVER_OPTION", "solver options must be numeric", 422)
        if not math.isfinite(time_limit_s) or not (1.0 <= time_limit_s <= 3600.0):
            return _error("E_TIME_LIMIT", "time_limit_s must be in [1, 3600]", 422)
        if not math.isfinite(mip_gap) or not (0.0 <= mip_gap <= 0.2):
            return _error("E_MIP_GAP", "mip_gap must be in [0, 0.2]", 422)
        mode = str(options.get("mode", "complete")).strip().lower()
        if mode not in {"quick", "complete"}:
            return _error("E_COMPUTE_MODE", "mode must be quick or complete", 422)
        engine_mode = str(options.get("engine", "native_cpp")).strip().lower()
        if engine_mode not in {"native_cpp", "python_certified"}:
            return _error("E_ENGINE", "engine must be native_cpp or python_certified", 422)
        if engine_mode == "python_certified" and mode == "complete" and time_limit_s < 90.0:
            return _error("E_COMPLETE_BUDGET", "certified complete mode requires at least 90 seconds of total time budget", 422)
        max_loss_iterations = options.get("max_loss_iterations", 5)
        if (
            isinstance(max_loss_iterations, bool)
            or not isinstance(max_loss_iterations, int)
            or not 0 <= max_loss_iterations <= 5
        ):
            return _error(
                "E_LOSS_ITERATIONS",
                "max_loss_iterations must be an integer in [0, 5]",
                422,
            )
        default_pareto_points = 5 if mode == "complete" else 4
        pareto_points = options.get("pareto_points", default_pareto_points)
        if isinstance(pareto_points, bool) or not isinstance(pareto_points, int) or not 4 <= pareto_points <= 12:
            return _error("E_PARETO_POINTS", "pareto_points must be an integer in [4, 12]", 422)

        # V25.3: the visible NSGA-II controls are validated server-side and are
        # passed verbatim to the native C++ engine. This prevents decorative or
        # silently ignored parameter controls.
        try:
            population_size = _bounded_int_option(
                options.get("population_size", 84 if mode == "complete" else 36),
                "population_size", 24, 240,
            )
            generations = _bounded_int_option(
                options.get("generations", 72 if mode == "complete" else 22),
                "generations", 10, 400,
            )
            mutation_rate = _finite_option(
                options.get("mutation_rate", 0.045 if mode == "complete" else 0.055),
                "mutation_rate",
            )
            crossover_rate = _finite_option(
                options.get("crossover_rate", 0.90 if mode == "complete" else 0.88),
                "crossover_rate",
            )
            random_seed = _bounded_int_option(
                options.get("random_seed", 20260818), "random_seed", 1, 2_147_483_647
            )
            beam_width = _bounded_int_option(
                options.get("beam_width", 300), "beam_width", 24, 10_000
            )
            parallel_threads = _bounded_int_option(
                options.get("parallel_threads", 0), "parallel_threads", 0, 32
            )
        except ValueError as exc:
            return _error("E_NSGA2_OPTION", str(exc), 422)
        if not math.isfinite(mutation_rate) or not 0.001 <= mutation_rate <= 0.5:
            return _error("E_MUTATION_RATE", "mutation_rate must be in [0.001, 0.5]", 422)
        if not 0.0 <= crossover_rate <= 1.0:
            return _error("E_CROSSOVER_RATE", "crossover_rate must be in [0, 1]", 422)

        progress_id, progress_failure = begin_progress(
            payload, "optimize", total_units=periods + generations + periods
        )
        if progress_failure is not None:
            return progress_failure
        update_progress(
            progress_id,
            percent=5.0,
            stage="validated",
            stage_label="输入、预测与求解参数校验完成",
        )

        run_id = str(uuid.uuid4())
        stored_request = {
            "scenario": scenario,
            "options": {
                "time_limit_s": time_limit_s,
                "mip_gap": mip_gap,
                "max_loss_iterations": max_loss_iterations,
                "mode": mode,
                "pareto_points": pareto_points,
                "engine": engine_mode,
                "beam_width": beam_width,
                "population_size": population_size,
                "generations": generations,
                "crossover_rate": crossover_rate,
                "mutation_rate": mutation_rate,
                "random_seed": random_seed,
                "parallel_threads": parallel_threads,
            },
            "forecast_method": forecast.get("method_short") or forecast.get("method") if isinstance(forecast, dict) else None,
            "forecast_sha256": canonical_sha256(forecast),
            "workflow_stage": "day_ahead",
            "forecast": forecast,
        }
        day_ahead_cache_key: str | None = None
        day_ahead_contract: dict[str, Any] | None = None
        if engine_mode == "native_cpp":
            native_options = {
                "mode": mode,
                "time_limit_s": time_limit_s,
                "parallel_threads": parallel_threads,
                "pareto_points": pareto_points,
                "beam_width": beam_width,
                "population_size": population_size,
                "generations": generations,
                "crossover_rate": crossover_rate,
                "mutation_rate": mutation_rate,
                "random_seed": random_seed,
            }
            update_progress(
                progress_id,
                percent=6.0,
                stage="cache_identity",
                stage_label="正在核验原生引擎身份与严格结果缓存",
            )
            engine_identity = native_engine.cache_identity()
            cache_solver_contract = {
                **native_options,
                "requested_beam_width": beam_width,
                "seed_beam_width": max(120, population_size * 2),
                "requested_beam_width_consumed_by_nsga": False,
            }
            day_ahead_contract = day_ahead_cache_contract(
                scenario, forecast, cache_solver_contract, engine_identity
            )
            day_ahead_cache_key = canonical_sha256(day_ahead_contract)
            cache_lock = experiment_cache_lock(f"day-ahead:{day_ahead_cache_key}")
            update_progress(
                progress_id,
                percent=6.5,
                stage="waiting_exact_result",
                stage_label="正在核验缓存；若同一算例已在计算则等待其完成",
            )
            cache_lock.acquire()
            g.day_ahead_cache_lock = cache_lock
            cached = load_day_ahead_cache(day_ahead_cache_key, day_ahead_contract)
            if cached is not None:
                cached_result, cache_metadata = cached
                response_result = json.loads(
                    json.dumps(cached_result, ensure_ascii=False, allow_nan=False)
                )
                response_result["cache"] = cache_metadata
                response_result.setdefault("computation_audit", {}).update({
                    "day_ahead_cache_hit": True,
                    "native_solver_invoked_for_request": False,
                    "cache_source_run_id": cache_metadata["source_run_id"],
                })
                cache_lock.release()
                g.day_ahead_cache_lock = None
                complete_progress(
                    progress_id,
                    stage="completed",
                    stage_label="相同输入的完整 AC 通过结果已从严格缓存复用",
                    completed_units=periods + generations + periods,
                    total_units=periods + generations + periods,
                    run_id=cache_metadata["source_run_id"],
                    cache={
                        "hit": True,
                        "hit_count": 1,
                        "miss_count": 0,
                        "source_run_id": cache_metadata["source_run_id"],
                    },
                )
                return jsonify(response_result)
            update_progress(
                progress_id,
                percent=7.0,
                stage="cache_miss",
                stage_label="严格缓存未命中，准备执行原生计算",
                cache={"hit": False, "hit_count": 0, "miss_count": 1},
            )
        try:
            _record_started(app.config["DATABASE"], run_id, stored_request)
        except Exception as exc:
            fail_progress(
                progress_id,
                {"code": "E_ARCHIVE_START", "message": "failed to create run archive row"},
                stage="failed",
                stage_label="运行档案初始化失败",
            )
            return _internal_error(
                app,
                exc,
                context="failed to create run archive row",
                run_id=run_id,
            )
        if engine_mode == "native_cpp":
            try:
                def native_progress(event: dict[str, Any]) -> None:
                    stage = str(event.get("stage") or "native")
                    completed = int(event.get("completed_units") or 0)
                    total = max(1, int(event.get("total_units") or 1))
                    fraction = max(0.0, min(1.0, completed / total))
                    overall_units = periods + generations + periods
                    if stage == "native_seed_expand":
                        period_index = int(event.get("period_index") or 0)
                        seed_fraction = max(0.0, min(1.0, (period_index + fraction) / periods))
                        percent = 8.0 + 37.0 * seed_fraction
                        global_completed = round(periods * seed_fraction)
                    elif stage == "native_seed":
                        percent = 8.0 + 37.0 * fraction
                        global_completed = round(periods * fraction)
                    elif stage == "native_nsga_generation":
                        percent = 45.0 + 43.0 * fraction
                        global_completed = periods + round(generations * fraction)
                    elif stage == "native_ac_validation":
                        percent = 94.0
                        global_completed = overall_units
                    else:
                        percent = 8.0 + 80.0 * fraction
                        global_completed = 0
                    update_progress(
                        progress_id,
                        percent=percent,
                        stage=stage,
                        stage_label=str(event.get("stage_label") or "原生求解器计算中"),
                        completed_units=global_completed,
                        total_units=overall_units,
                        stage_completed_units=completed,
                        stage_total_units=total,
                    )

                update_progress(
                    progress_id,
                    percent=6.0,
                    stage="queued_native_engine",
                    stage_label="等待原生求解器空闲",
                )
                if progress_id is None:
                    result = native_engine.optimize(scenario, native_options, forecast)
                else:
                    result = native_engine.optimize(
                        scenario,
                        native_options,
                        forecast,
                        progress_id=progress_id,
                        progress_callback=native_progress,
                    )
                result["run_id"] = run_id
                if result.get("status") == "TIME_LIMIT_NO_COMPLETED_PLAN":
                    _record_finished(app.config["DATABASE"], run_id, result)
                    fail_progress(progress_id, {
                        "code": "E_NATIVE_TIME_LIMIT",
                        "message": "达到计算时间上限 尚未完成完整计划 可增加时间预算后重试",
                    }, stage="time_limit", stage_label="达到计算时间上限")
                    return jsonify(result), 422
                result["case_sha256"] = canonical_sha256(scenario)
                result["case_hash_algorithm"] = CASE_HASH_ALGORITHM
                result["forecast_sha256"] = canonical_sha256(forecast)
                result["workflow_stage"] = "day_ahead"
                result["multiobjective_version"] = "native-cpp-nsga2-operational-v2"
                result.setdefault("computation_audit", {})
                result["computation_audit"].update({
                    "backend_language": "C++20",
                    "operational_path": True,
                    "mathematical_milp_certificate": False,
                    "certified_audit_endpoint": "/api/audit/milp",
                    "day_ahead_cache_hit": False,
                    "native_solver_invoked_for_request": True,
                })
                update_progress(
                    progress_id,
                    percent=97.0,
                    stage="archive",
                    stage_label="计算完成，正在写入可复核档案",
                )
                _record_finished(app.config["DATABASE"], run_id, result)
                cache_metadata: dict[str, Any] = {
                    "status": "miss_not_cacheable",
                    "hit": False,
                    "cache_schema_version": DAY_AHEAD_CACHE_SCHEMA_VERSION,
                    "source_run_id": run_id,
                }
                try:
                    if day_ahead_cache_key and day_ahead_contract:
                        stored_cache = store_day_ahead_cache(
                            day_ahead_cache_key, day_ahead_contract, result
                        )
                        if stored_cache is not None:
                            cache_metadata = stored_cache
                except Exception:
                    cache_metadata = {
                        "status": "cache_write_failed",
                        "hit": False,
                        "cache_schema_version": DAY_AHEAD_CACHE_SCHEMA_VERSION,
                        "source_run_id": run_id,
                    }
                    app.logger.warning("day-ahead cache write failed", exc_info=True)
                finally:
                    cache_lock = getattr(g, "day_ahead_cache_lock", None)
                    if cache_lock is not None and cache_lock.locked():
                        cache_lock.release()
                    g.day_ahead_cache_lock = None
                result["cache"] = cache_metadata
                if result.get("status") in {"INFEASIBLE", "VALIDATION_FAILED"}:
                    fail_progress(progress_id, {
                        "code": result["status"],
                        "message": "本次搜索未找到可行调度" if result["status"] == "INFEASIBLE" else "候选调度未通过 AC 校核",
                    }, stage="failed")
                    return jsonify(result)
                complete_progress(
                    progress_id,
                    stage="completed",
                    stage_label="日前优化与工程复核完成",
                    completed_units=periods + generations + periods,
                    total_units=periods + generations + periods,
                    run_id=run_id,
                    cache={
                        "hit": False,
                        "hit_count": 0,
                        "miss_count": 1,
                        "source_run_id": run_id,
                    },
                )
                return jsonify(result)
            except (NativeEngineError, ValueError, TypeError) as exc:
                diagnostic = {
                    "status": "NATIVE_ENGINE_FAILED", "run_id": run_id,
                    "model_version": MODEL_VERSION,
                    "error": {"code": "E_NATIVE_CPP", "message": str(exc)},
                }
                try:
                    _record_finished(app.config["DATABASE"], run_id, diagnostic)
                except Exception:
                    app.logger.error("failed to archive native diagnostic", exc_info=True)
                fail_progress(
                    progress_id,
                    diagnostic["error"],
                    stage="failed",
                    stage_label="原生求解失败",
                    run_id=run_id,
                )
                return jsonify({"error": diagnostic["error"], "run_id": run_id}), 422

        try:
            # Certified offline path. It remains available for mathematical
            # MILP certificates, but is deliberately not used inside 15-min MPC.
            # Final-application-aligned pipeline.  Quick mode solves one
            # auditable operating-cost MILP.  Complete mode first builds a
            # certified cost-curtailment Pareto front with repeated
            # epsilon-constraint MILPs, then replays the balanced point
            # through AC/loss closure and an independent MILP rebuild.
            if mode == "quick":
                update_progress(
                    progress_id,
                    percent=15.0,
                    stage="certified_milp",
                    stage_label="正在求解认证 MILP",
                )
                result = optimize_certified(
                    scenario,
                    time_limit_s=time_limit_s,
                    mip_gap=mip_gap,
                    tee=False,
                    max_loss_iterations=0,
                    verification_level="standard",
                    computation_mode="quick",
                    require_loss_closure=False,
                    objective_mode="application_cost",
                )
                result["pareto"] = {
                    "algorithm": {"name": "single application-cost MILP", "version": MULTIOBJECTIVE_VERSION},
                    "pareto": [],
                    "selected": None,
                    "search_audit": {"real_milp_solves": 1, "synthetic_pareto_points": 0},
                }
            else:
                update_progress(
                    progress_id,
                    percent=15.0,
                    stage="pareto_search",
                    stage_label="正在构建认证 Pareto 前沿",
                )
                pareto_budget = max(60.0, min(time_limit_s * 0.68, time_limit_s - 45.0))
                pareto_result = run_pareto_certified(
                    scenario,
                    pareto_points=pareto_points,
                    total_time_limit_s=pareto_budget,
                    mip_gap=mip_gap,
                    seed=20260411,
                )
                selected_epsilon = pareto_result["selected"].get("epsilon_curtailment_kwh")
                update_progress(
                    progress_id,
                    percent=68.0,
                    stage="ac_loss_closure",
                    stage_label="Pareto 搜索完成，正在执行 AC 损耗闭合复核",
                )
                validation_budget = max(45.0, time_limit_s - min(pareto_budget, pareto_result["search_audit"]["total_seconds"]))
                result = optimize_certified(
                    scenario,
                    time_limit_s=validation_budget,
                    mip_gap=mip_gap,
                    tee=False,
                    max_loss_iterations=max_loss_iterations,
                    verification_level="full",
                    computation_mode="complete",
                    require_loss_closure=True,
                    objective_mode="application_cost",
                    epsilon_curtailment_kwh=selected_epsilon,
                )
                validated = (result.get("metrics") or {}).get("multiobjective") or {}
                pareto_result["selected"]["validated_after_ac_loss_closure"] = {
                    "dispatch_cost_yuan": (result.get("metrics") or {}).get("dispatch_cost_yuan"),
                    "curtailment_kwh": validated.get("curtailment_kwh"),
                    "voltage_deviation_pu2h": validated.get("voltage_deviation_pu2h"),
                }
                result["pareto"] = pareto_result
                result.setdefault("computation_audit", {})
                result["computation_audit"]["epsilon_pareto_real_milp_solves"] = pareto_result["search_audit"]["real_milp_solves"]
                result["computation_audit"]["epsilon_pareto_points"] = len(pareto_result["pareto"])
                result["computation_audit"]["epsilon_pareto_seconds"] = pareto_result["search_audit"]["total_seconds"]
            result["multiobjective_version"] = MULTIOBJECTIVE_VERSION
        except AuditEnvironmentMissing as exc:
            fail_progress(progress_id, {"code": "E_AUDIT_ENV", "message": str(exc)}, stage="failed", stage_label="认证求解环境不可用")
            return _error("E_AUDIT_ENV", str(exc), 503, details=audit_status())
        except CertifiedAuditError as exc:
            diagnostic = {
                "status": "OPTIMIZATION_FAILED",
                "model_version": MODEL_VERSION,
                "multiobjective_version": MULTIOBJECTIVE_VERSION,
                "run_id": run_id,
                "error": {"code": "E_PARETO_OPTIMIZATION" if mode == "complete" else "E_OPTIMIZATION", "message": str(exc)},
            }
            try:
                _record_finished(app.config["DATABASE"], run_id, diagnostic)
            except Exception:
                app.logger.error("failed to archive optimization diagnostic; run_id=%s", run_id, exc_info=True)
            fail_progress(progress_id, diagnostic["error"], stage="failed", stage_label="认证求解失败", run_id=run_id)
            return jsonify({"error": diagnostic["error"], "run_id": run_id}), 422
        except Exception as exc:  # Defensive API boundary; never expose internals.
            error_id = str(uuid.uuid4())
            app.logger.error(
                "optimization raised; error_id=%s; run_id=%s",
                error_id,
                run_id,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            archived_error = {
                "status": "INTERNAL_ERROR",
                "model_version": MODEL_VERSION,
                "run_id": run_id,
                "error": {"code": "E_INTERNAL", "error_id": error_id},
            }
            try:
                _record_finished(app.config["DATABASE"], run_id, archived_error)
            except Exception as archive_exc:
                app.logger.error(
                    "failed to archive optimization error; error_id=%s; run_id=%s",
                    error_id,
                    run_id,
                    exc_info=(type(archive_exc), archive_exc, archive_exc.__traceback__),
                )
            fail_progress(progress_id, archived_error["error"], stage="failed", stage_label="计算发生内部错误", run_id=run_id)
            return jsonify(
                {
                    "error": {
                        "code": "E_INTERNAL",
                        "message": "internal server error; contact the operator with error_id",
                        "error_id": error_id,
                    },
                    "run_id": run_id,
                }
            ), 500
        result["run_id"] = run_id
        update_progress(progress_id, percent=97.0, stage="archive", stage_label="计算完成，正在写入可复核档案")
        try:
            _record_finished(app.config["DATABASE"], run_id, result)
        except Exception as exc:
            fail_progress(progress_id, {"code": "E_ARCHIVE_FINISH", "message": "failed to finalize run archive row"}, stage="failed", stage_label="结果归档失败", run_id=run_id)
            return _internal_error(
                app,
                exc,
                context="failed to finalize run archive row",
                run_id=run_id,
                diagnostic_result=result,
            )
        # Model/validation failures are domain diagnostics, not API failures.
        complete_progress(progress_id, stage="completed", stage_label="日前优化与工程复核完成", run_id=run_id)
        return jsonify(result)

    @app.post("/api/optimize/pareto-select")
    def validate_selected_pareto():
        """Physically replay a user-selected Pareto solution.

        Native NSGA-II points carry the actual electrolyzer schedule produced by the
        genetic search. The replay therefore fixes that schedule and independently
        re-evaluates hydrogen/network/AC physics instead of silently solving another
        optimization problem. The optional certified MILP path keeps epsilon replay
        only for legacy/certification use.
        """
        payload = request.get_json(silent=True)
        if payload is None or not isinstance(payload, dict):
            return _error("E_JSON", "request body must be a JSON object", 400)
        scenario = payload.get("scenario", default_scenario())
        report, failure = scenario_report(scenario)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        point = payload.get("pareto_point")
        if not isinstance(point, dict):
            return _error("E_PARETO_POINT", "pareto_point must be an object", 422)
        options = payload.get("options") or {}
        if not isinstance(options, dict):
            return _error("E_OPTIONS_TYPE", "options must be a JSON object", 422)
        forecast = payload.get("forecast") or {}
        if not isinstance(forecast, dict):
            return _error("E_FORECAST", "forecast must be an object", 422)
        periods = int(scenario.get("time", {}).get("periods", 24))
        if not all(isinstance(forecast.get(name), dict) and isinstance(forecast[name].get("forecast"), list) and len(forecast[name]["forecast"]) == periods for name in ("wind", "pv", "load")):
            return _error("E_FORECAST_REQUIRED", "Pareto 方案重算必须使用与日前优化一致的风光荷预测边界", 422)
        forecast_error = _forecast_contract_error(forecast, scenario)
        if forecast_error:
            return _error("E_FORECAST_VALUES", forecast_error, 422)
        engine_mode = str(options.get("engine", "native_cpp")).strip().lower()
        if engine_mode not in {"native_cpp", "python_certified"}:
            return _error("E_ENGINE", "engine must be native_cpp or python_certified", 422)
        run_id = str(uuid.uuid4())
        if engine_mode == "native_cpp":
            schedule = point.get("schedule_kw")
            if not isinstance(schedule, dict):
                return _error("E_NSGA_SCHEDULE", "NSGA-II Pareto point does not contain its fixed electrolyzer schedule", 422)
            expected_ids = [str(item.get("id")) for item in scenario.get("electrolyzers") or []]
            for device_id in expected_ids:
                values = schedule.get(device_id)
                if not isinstance(values, list) or len(values) != periods:
                    return _error("E_NSGA_SCHEDULE", f"fixed schedule missing or invalid for {device_id}", 422)
            schedule_error = _electrolyzer_schedule_error(
                schedule, scenario, nested_records=False
            )
            if schedule_error:
                return _error("E_NSGA_SCHEDULE", schedule_error, 422)
            stored_request = {
                "scenario": scenario,
                "pareto_selection": {"id": str(point.get("id") or "USER_SELECTED"), "algorithm": "NSGA-II"},
                "options": {"mode": "complete", "engine": engine_mode},
                "forecast_sha256": canonical_sha256(forecast),
            }
            try:
                _record_started(app.config["DATABASE"], run_id, stored_request)
                result = native_engine.evaluate_fixed(scenario, schedule, forecast)
                result["run_id"] = run_id
                result["forecast_sha256"] = canonical_sha256(forecast)
                result["workflow_stage"] = "day_ahead"
                result["case_sha256"] = canonical_sha256(scenario)
                result["case_hash_algorithm"] = CASE_HASH_ALGORITHM
                result["multiobjective_version"] = "native-cpp-nsga2-operational-v2"
                result["pareto_selection"] = {
                    "id": str(point.get("id") or "USER_SELECTED"),
                    "selection": "user_selected_nsga2_pareto_schedule",
                    "algorithm": "NSGA-II",
                    "objectives_from_search": point.get("objectives") if isinstance(point.get("objectives"), dict) else {},
                    "validated_after_fixed_schedule_replay": {
                        "dispatch_cost_yuan": (result.get("metrics") or {}).get("dispatch_cost_yuan"),
                        "curtailment_kwh": (result.get("metrics") or {}).get("curtailment_kwh"),
                        "voltage_deviation_pu2h": ((result.get("metrics") or {}).get("multiobjective") or {}).get("voltage_deviation_pu2h"),
                    },
                }
                result.setdefault("computation_audit", {}).update({
                    "pareto_point_selected_by_user": True,
                    "pareto_replay_method": "fixed NSGA-II chromosome schedule",
                    "backend_language": "C++20",
                    "online_optimization_performed": False,
                    "ac_validation_independent": True,
                })
                _record_finished(app.config["DATABASE"], run_id, result)
                return jsonify(result)
            except NativeEngineError as exc:
                return _error("E_NATIVE_CPP", str(exc), 503)

        raw_epsilon = point.get("epsilon_curtailment_kwh")
        try:
            epsilon = float(raw_epsilon)
        except (TypeError, ValueError, OverflowError):
            return _error("E_CERTIFIED_EPSILON", "certified MILP replay requires epsilon_curtailment_kwh", 422)
        if not math.isfinite(epsilon) or epsilon < 0.0:
            return _error(
                "E_CERTIFIED_EPSILON",
                "epsilon_curtailment_kwh must be finite and nonnegative",
                422,
            )
        try:
            time_limit_s = _finite_option(options.get("time_limit_s", 180.0), "time_limit_s")
            mip_gap = _finite_option(options.get("mip_gap", 1e-4), "mip_gap")
            max_loss_iterations = _bounded_int_option(
                options.get("max_loss_iterations", 5), "max_loss_iterations", 0, 5
            )
            if not 1.0 <= time_limit_s <= 3600.0:
                raise ValueError("time_limit_s must be in [1, 3600]")
            if not 0.0 <= mip_gap <= 0.2:
                raise ValueError("mip_gap must be in [0, 0.2]")
        except ValueError as exc:
            return _error("E_CERTIFIED_OPTION", str(exc), 422)
        try:
            result = optimize_certified(
                scenario, time_limit_s=time_limit_s, mip_gap=mip_gap, tee=False,
                max_loss_iterations=max_loss_iterations, verification_level="full",
                computation_mode="complete", require_loss_closure=True,
                objective_mode="application_cost", epsilon_curtailment_kwh=epsilon,
            )
            result["run_id"] = run_id
            result["pareto_selection"] = {"id": str(point.get("id") or "USER_SELECTED"), "selection": "certified_epsilon_replay", "epsilon_curtailment_kwh": epsilon}
            return jsonify(result)
        except AuditEnvironmentMissing as exc:
            return _error("E_AUDIT_ENV", str(exc), 503, details=audit_status())
        except CertifiedAuditError as exc:
            return _error("E_PARETO_REPLAY", str(exc), 422)

    @app.post("/api/experiments/compare")
    def compare_experiment():
        request_started = time.perf_counter()
        payload = strict_json_body()
        if not isinstance(payload, dict):
            raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
        base = payload.get("scenario", default_scenario())
        report, failure = scenario_report(base)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        schemes = payload.get("schemes", ["HYBRID", "ALK_ONLY", "PEM_ONLY", "NO_ELECTROLYZER"])
        if not isinstance(schemes, list) or not schemes or len(schemes) > 5 or any(not isinstance(item, str) for item in schemes):
            raise ScenarioLibraryError("E_SCHEME", "schemes must be a nonempty list of at most five scheme ids")
        schemes = [item.upper() for item in schemes]
        if len(set(schemes)) != len(schemes):
            raise ScenarioLibraryError("E_SCHEME", "schemes must not contain duplicates")
        unknown = [item for item in schemes if item not in SCHEMES]
        if unknown:
            raise ScenarioLibraryError("E_SCHEME", "unsupported comparison scheme", details={"unsupported": unknown, "allowed": sorted(SCHEMES)})
        options = experiment_options(payload.get("options"))
        execution_mode = str(
            payload.get("execution_mode", "dispatch_and_engineering")
        ).strip().lower()
        if execution_mode not in {"dispatch_and_engineering", "engineering_only"}:
            raise ScenarioLibraryError(
                "E_EXPERIMENT_EXECUTION_MODE",
                "execution_mode must be dispatch_and_engineering or engineering_only",
            )
        progress_id, progress_failure = begin_progress(
            payload, "experiments_compare", total_units=len(schemes)
        )
        if progress_failure is not None:
            return progress_failure
        update_progress(
            progress_id,
            percent=3.0,
            stage="validated",
            stage_label="对比场景与方案集合校验完成",
        )
        experiment_id = str(uuid.uuid4())
        base_case_sha256 = canonical_sha256(base)
        engineering_comparison = build_storage_role_comparison(base)
        update_progress(
            progress_id,
            percent=5.0,
            stage="engine_identity",
            stage_label="工程边界核算完成，正在核验原生求解器身份",
        )
        native_identity = (
            native_engine.cache_identity()
            if execution_mode == "dispatch_and_engineering"
            else None
        )
        entries: list[dict[str, Any]] = []
        variant_cache: list[dict[str, Any]] = []
        progress_failures: list[dict[str, Any]] = []
        scheme_span = 88.0 / len(schemes)
        for scheme_index, scheme in enumerate(schemes):
            scheme_floor = 5.0 + scheme_span * scheme_index
            update_progress(
                progress_id,
                percent=scheme_floor,
                stage="transform_variant",
                stage_label=f"正在构建方案 {scheme}",
                active_variant=scheme,
                completed_units=scheme_index,
                total_units=len(schemes),
            )
            try:
                scenario, meta = scheme_scenario(base, scheme)
            except ExperimentError as exc:
                fail_progress(
                    progress_id,
                    {"code": exc.code, "message": exc.message},
                    stage="failed",
                    stage_label=f"方案 {scheme} 构建失败",
                    active_variant=scheme,
                )
                raise ScenarioLibraryError(exc.code, exc.message, details=exc.details) from exc
            if execution_mode == "engineering_only":
                entries.append({
                    "scheme": scheme,
                    "meta": meta,
                    "solve_status": "NOT_REQUESTED_ENGINEERING_ONLY",
                    "summary": None,
                    "visual": None,
                    "battery": meta.get("battery"),
                    "delta_vs_reference": None,
                })
                update_progress(
                    progress_id,
                    percent=scheme_floor + scheme_span,
                    stage="variant_complete",
                    stage_label=f"方案 {scheme} 工程边界核算完成",
                    completed_units=scheme_index + 1,
                    total_units=len(schemes),
                )
                continue

            def comparison_native_progress(
                event: dict[str, Any],
                *,
                variant: str = scheme,
                floor: float = scheme_floor,
                span: float = scheme_span,
            ) -> None:
                stage = str(event.get("stage") or "native")
                completed = int(event.get("completed_units") or 0)
                total = max(1, int(event.get("total_units") or 1))
                fraction = max(0.0, min(1.0, completed / total))
                if stage == "native_seed_expand":
                    seed_periods = max(1, int(event.get("periods") or 1))
                    seed_fraction = max(0.0, min(1.0, (int(event.get("period_index") or 0) + fraction) / seed_periods))
                    local = 0.05 + 0.50 * seed_fraction
                elif stage == "native_seed":
                    local = 0.05 + 0.50 * fraction
                elif stage == "native_nsga_generation":
                    local = 0.55 + 0.38 * fraction
                elif stage == "native_ac_validation":
                    local = 0.97
                else:
                    local = 0.05 + 0.88 * fraction
                update_progress(
                    progress_id,
                    percent=floor + span * local,
                    stage=stage,
                    stage_label=f"{variant} · {event.get('stage_label') or '原生求解中'}",
                    active_variant=variant,
                )

            update_progress(
                progress_id,
                percent=scheme_floor + scheme_span * 0.02,
                stage="cache_lookup",
                stage_label=f"正在核验方案 {scheme} 的严格数值缓存",
                active_variant=scheme,
            )
            if scheme == "BATTERY_STORAGE":
                battery = meta.get("battery") or {}
                battery_parameters = {
                    "battery_power_kw": float(
                        battery.get("power_kw")
                        or meta.get("reference_total_power_kw")
                        or 1000.0
                    ),
                    "battery_energy_kwh": float(
                        battery.get("energy_kwh")
                        or (meta.get("reference_total_power_kw") or 1000.0) * 4.0
                    ),
                    "roundtrip_efficiency": float(
                        battery.get("roundtrip_efficiency") or 0.85
                    ),
                }

                def compute_battery() -> dict[str, Any]:
                    run_id = str(uuid.uuid4())
                    stored_request = {
                        "scenario": scenario,
                        "options": {
                            **options,
                            "engine": "native_cpp",
                            "benchmark": "battery_storage",
                            **battery_parameters,
                        },
                        "experiment": {"id": experiment_id, "variant": scheme},
                    }
                    battery_archived = True
                    try:
                        _record_started(app.config["DATABASE"], run_id, stored_request)
                    except Exception:
                        battery_archived = False
                        app.logger.warning(
                            "battery benchmark archive unavailable; continuing computation",
                            exc_info=True,
                        )
                    try:
                        battery_result = native_engine.battery_benchmark(
                            scenario, battery_parameters
                        )
                    except Exception as exc:
                        battery_result = {
                            "status": "NATIVE_ENGINE_FAILED",
                            "error": {"code": "E_BATTERY_NATIVE", "message": str(exc)},
                        }
                    battery_result["run_id"] = run_id
                    battery_result["case_sha256"] = canonical_sha256(scenario)
                    battery_result["case_hash_algorithm"] = CASE_HASH_ALGORITHM
                    if battery_archived:
                        try:
                            _record_finished(
                                app.config["DATABASE"], run_id, battery_result
                            )
                        except Exception:
                            battery_result.setdefault(
                                "archive_warning",
                                "run result could not be written to SQLite",
                            )
                            app.logger.warning(
                                "battery benchmark archive failed", exc_info=True
                            )
                    return battery_result

                solved, cache_metadata = resolve_experiment_variant(
                    scenario,
                    options,
                    experiment_id=experiment_id,
                    variant=scheme,
                    operation="battery_benchmark",
                    engine_parameters={
                        **battery_parameters,
                        "native_engine_identity": native_identity,
                    },
                    base_case_sha256=base_case_sha256,
                    requested_schemes=schemes,
                    compute=compute_battery,
                )
            else:
                # The quick NSGA path accepts beam_width for API compatibility,
                # but its deterministic seed search has always used
                # max(120, population*2)=120.  Record both values explicitly.
                engine_parameters = {
                    "mode": "quick",
                    "requested_beam_width": 300,
                    "seed_beam_width": 120,
                    "requested_beam_width_consumed_by_quick_nsga": False,
                    "population_size": 36,
                    "generations": 22,
                    "random_seed": 20260818,
                    "crossover_rate": 0.88,
                    "mutation_rate": 0.055,
                    "algorithm": "NSGA-II fast multi-objective genetic algorithm",
                    "native_engine_identity": native_identity,
                }
                solved, cache_metadata = resolve_experiment_variant(
                    scenario,
                    options,
                    experiment_id=experiment_id,
                    variant=scheme,
                    operation="optimize",
                    engine_parameters=engine_parameters,
                    base_case_sha256=base_case_sha256,
                    requested_schemes=schemes,
                    compute=lambda scenario=scenario, scheme=scheme: solve_experiment_variant(
                        scenario,
                        options,
                        experiment_id=experiment_id,
                        variant=scheme,
                        progress_id=progress_id,
                        progress_callback=(
                            comparison_native_progress if progress_id else None
                        ),
                    ),
                )
            solved_status = (
                str(solved.get("status") or "").upper()
                if isinstance(solved, dict)
                else "INVALID_RESULT"
            )
            if (
                not isinstance(solved, dict)
                or solved.get("error") is not None
                or solved_status in {"NATIVE_ENGINE_FAILED", "INTERNAL_ERROR", "ERROR"}
            ):
                progress_failures.append({
                    "scheme": scheme,
                    "status": solved_status,
                    "error": solved.get("error") if isinstance(solved, dict) else "invalid result",
                })
            variant_cache.append(cache_metadata)
            current_hit_count = sum(
                1 for item in variant_cache if item.get("hit") is True
            )
            current_miss_count = len(variant_cache) - current_hit_count
            update_progress(
                progress_id,
                percent=scheme_floor + scheme_span,
                stage="variant_complete",
                stage_label=(
                    f"方案 {scheme} 已从严格缓存复用"
                    if cache_metadata.get("hit") is True
                    else f"方案 {scheme} 原生计算完成"
                ),
                active_variant=scheme,
                completed_units=scheme_index + 1,
                total_units=len(schemes),
                cache={
                    "hit_count": current_hit_count,
                    "miss_count": current_miss_count,
                },
            )
            entries.append({
                "scheme": scheme,
                "meta": meta,
                "summary": compact_result(solved),
                "visual": visual_result(solved),
                "battery": solved.get("battery") if isinstance(solved, dict) else None,
                "cache": cache_metadata,
            })
        reference_scheme = next(
            (entry["scheme"] for entry in entries if entry["scheme"] == "HYBRID"),
            entries[0]["scheme"],
        )
        if execution_mode == "dispatch_and_engineering":
            reference = next(
                entry["summary"]
                for entry in entries
                if entry["scheme"] == reference_scheme
            )
            for entry in entries:
                entry["delta_vs_reference"] = delta_summary(
                    reference, entry["summary"]
                )
        hit_count = sum(1 for item in variant_cache if item.get("hit") is True)
        miss_count = len(variant_cache) - hit_count
        all_variants_hit = bool(variant_cache) and hit_count == len(variant_cache)
        if execution_mode == "engineering_only":
            cache_status = "not_applicable_engineering_only"
        elif all_variants_hit:
            cache_status = "hit_all"
        elif hit_count:
            cache_status = "partial_hit"
        else:
            cache_status = "miss_all"
        diagnostic_schemes = [
            entry.get("scheme")
            for entry in entries
            if isinstance(entry.get("summary"), dict)
            and str(entry["summary"].get("status") or "").upper()
            in {"INFEASIBLE", "VALIDATION_FAILED"}
        ]
        result = {
            "request_id": experiment_id,
            "experiment_id": experiment_id,
            "type": "SCHEME_COMPARISON",
            "execution_mode": execution_mode,
            "overall_status": (
                "PARTIAL_COMPUTE_FAILURE"
                if progress_failures
                else "COMPLETED_WITH_DIAGNOSTICS"
                if diagnostic_schemes
                else "COMPLETED"
            ),
            "diagnostic_schemes": diagnostic_schemes,
            "reference_scheme": reference_scheme,
            "options": options,
            "schemes": entries,
            # Role-boundary planning evidence is separate from the native CNY
            # dispatch objective. It prevents unlike services (fast electric
            # return versus long-duration hydrogen product) being collapsed into
            # a scientifically invalid single overall winner.
            "engineering_comparison": engineering_comparison,
            "dispatch_contract": {
                "methods_by_scheme": {
                    scheme: (
                        "Native C++ battery SOC dynamic program"
                        if scheme == "BATTERY_STORAGE"
                        else "NSGA-II fast multi-objective genetic algorithm"
                    )
                    for scheme in schemes
                },
                "nsga_applies_to": [
                    scheme for scheme in schemes if scheme != "BATTERY_STORAGE"
                ],
                "battery_soc_dp_applies_to": [
                    scheme for scheme in schemes if scheme == "BATTERY_STORAGE"
                ],
                "native_engine_identity": native_identity,
                "parameters": {
                    "mode": "quick",
                    "requested_beam_width": 300,
                    "seed_beam_width": 120,
                    "requested_beam_width_consumed_by_quick_nsga": False,
                    "population_size": 36,
                    "generations": 22,
                    "random_seed": 20260818,
                    "crossover_rate": 0.88,
                    "mutation_rate": 0.055,
                },
                "note": (
                    "quick NSGA-II keeps its established deterministic seed width "
                    "of 120; requested beam_width=300 is not consumed by this path"
                ),
            },
            "cache": {
                "status": cache_status,
                "cache_schema_version": EXPERIMENT_VARIANT_CACHE_SCHEMA_VERSION,
                "comparison_model_version": EXPERIMENT_COMPARISON_MODEL_VERSION,
                "requested_variants": len(schemes),
                "hit_count": hit_count,
                "miss_count": miss_count,
                "native_solve_count": miss_count,
                "all_variants_hit": all_variants_hit,
                "variant_keys": [item.get("cache_key") for item in variant_cache],
                "elapsed_ms": round(
                    (time.perf_counter() - request_started) * 1000.0, 3
                ),
            },
        }
        update_progress(
            progress_id,
            percent=95.0,
            stage="comparison_summary",
            stage_label="所有方案完成，正在生成同口径对比与档案",
            active_variant=None,
            cache={"hit_count": hit_count, "miss_count": miss_count},
        )
        if execution_mode == "engineering_only":
            result["experiment_id"] = None
            result["archive"] = {"status": "not_written_engineering_only"}
            result["cache"]["elapsed_ms"] = round(
                (time.perf_counter() - request_started) * 1000.0, 3
            )
            complete_progress(
                progress_id,
                stage="completed",
                stage_label="工程边界对比完成",
                completed_units=len(schemes),
                total_units=len(schemes),
                cache={"hit_count": 0, "miss_count": 0},
            )
            return jsonify(result)
        if all_variants_hit:
            source_experiment_ids = sorted({
                str(item["source_experiment_id"])
                for item in variant_cache
                if item.get("source_experiment_id")
            })
            result["experiment_id"] = (
                source_experiment_ids[0] if len(source_experiment_ids) == 1 else None
            )
            result["archive"] = {
                "status": "not_written_cache_hit",
                "source_experiment_ids": source_experiment_ids,
                "source_run_ids": sorted({
                    str(item["source_run_id"])
                    for item in variant_cache
                    if item.get("source_run_id")
                }),
            }
            result["cache"]["elapsed_ms"] = round(
                (time.perf_counter() - request_started) * 1000.0, 3
            )
            if progress_failures:
                fail_progress(
                    progress_id,
                    {"code": "E_SCHEME_COMPUTE", "details": progress_failures},
                    stage="failed",
                    stage_label="一个或多个方案计算失败",
                )
            else:
                complete_progress(
                    progress_id,
                    stage="completed",
                    stage_label="方案对比完成（严格缓存复用）",
                    completed_units=len(schemes),
                    total_units=len(schemes),
                    cache={"hit_count": hit_count, "miss_count": miss_count},
                    experiment_id=result.get("experiment_id"),
                )
            return jsonify(result)
        # The archived JSON must describe the successful write it is about to
        # become; on an exception only the live response is changed to failed.
        result["archive"] = {"status": "written"}
        try:
            save_experiment(
                experiment_id,
                "SCHEME_COMPARISON",
                "电解制氢方案对比",
                base,
                {
                    "schemes": schemes,
                    "options": options,
                    "execution_mode": execution_mode,
                },
                result,
            )
        except Exception:
            result["archive_warning"] = "实验结果已计算，但 SQLite 实验归档失败"
            app.logger.warning("scheme comparison archive failed", exc_info=True)
        result["archive"] = {
            "status": "write_failed" if "archive_warning" in result else "written"
        }
        if progress_failures:
            fail_progress(
                progress_id,
                {"code": "E_SCHEME_COMPUTE", "details": progress_failures},
                stage="failed",
                stage_label="一个或多个方案计算失败",
                experiment_id=experiment_id,
            )
        else:
            complete_progress(
                progress_id,
                stage="completed",
                stage_label=(
                    "方案对比完成，档案写入失败"
                    if "archive_warning" in result
                    else "方案对比与档案写入完成"
                ),
                completed_units=len(schemes),
                total_units=len(schemes),
                cache={"hit_count": hit_count, "miss_count": miss_count},
                experiment_id=experiment_id,
            )
        return jsonify(result)

    @app.post("/api/experiments/flexibility")
    def flexibility_experiment():
        """Equal-budget study with observed progress and exact per-solve reuse.

        The established search, scenario transformations and cost ceiling are
        unchanged. Native quick NSGA-II baselines are feasible reference schedules,
        not certified minimum operating costs. Progress counts nine real calls
        (six dispatch solves and three response-reference evaluations), not seconds.
        """
        request_started = time.perf_counter()
        payload = strict_json_body()
        if not isinstance(payload, dict):
            raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
        base = payload.get("scenario", default_scenario())
        report, failure = scenario_report(base)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        scale = payload.get("renewable_scale", 1.35)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)):
            raise ScenarioLibraryError("E_FLEX_SCALE", "renewable_scale must be numeric")
        scale = float(scale)
        if not math.isfinite(scale) or not 1.0 <= scale <= 3.0:
            raise ScenarioLibraryError("E_FLEX_SCALE", "renewable_scale must be in [1.0, 3.0]")
        options = experiment_options(payload.get("options"))
        schemes = ["HYBRID", "ALK_ONLY", "PEM_ONLY"]
        progress_id, progress_failure = begin_progress(
            payload, "experiments_flexibility", total_units=9
        )
        if progress_failure is not None:
            return progress_failure
        update_progress(
            progress_id, percent=0.0, stage="engine_identity",
            stage_label="场景已校验，正在核对原生引擎；若其他计算占用引擎则等待执行权",
        )
        experiment_id = str(uuid.uuid4())
        base_case_sha256 = canonical_sha256(base)
        native_identity = native_engine.cache_identity()
        variants: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        baselines: dict[str, dict[str, Any]] = {}
        cache_records: list[dict[str, Any]] = []
        completed_units = 0

        def advance(stage: str, label: str, scheme: str) -> None:
            hits = sum(item.get("hit") is True for item in cache_records)
            update_progress(
                progress_id, percent=100.0 * completed_units / 9.0,
                stage=stage, stage_label=label, active_variant=scheme,
                completed_units=completed_units, total_units=9,
                cache={"hit_count": hits, "miss_count": len(cache_records) - hits},
            )

        def dispatch_reference(
            scenario: dict[str, Any], scheme: str, phase: str,
            native_options: dict[str, Any],
        ) -> tuple[dict[str, Any], dict[str, Any]]:
            # Distinct variant identities prevent baseline / cost-constrained
            # solves from aliasing five-scheme comparison entries. The exact
            # common budget and executable hash are part of the cache contract.
            variant = f"FLEX_{phase}_{scheme}"
            phase_label = "运行基准" if phase == "BASELINE" else "统一预算下的弃电最小化"
            advance("cache_lookup", f"{scheme} · 核对{phase_label}的严格缓存", scheme)

            def native_progress(event: dict[str, Any]) -> None:
                stage = str(event.get("stage") or "native")
                count = max(0, int(event.get("completed_units") or 0))
                total = max(1, int(event.get("total_units") or 1))
                fraction = min(1.0, count / total)
                # Fractions are observed period/generation milestones, never
                # elapsed-time guesses. AC and cache/archive work still remain.
                if stage == "native_seed_expand":
                    seed_periods = max(1, int(event.get("periods") or 1))
                    seed_fraction = max(0.0, min(1.0, (int(event.get("period_index") or 0) + fraction) / seed_periods))
                    local = (0.90 if phase == "BUDGET" else 0.50) * seed_fraction
                elif stage == "native_seed":
                    local = 0.50 * fraction
                elif stage == "native_nsga_generation":
                    local = 0.50 + 0.40 * fraction
                elif stage == "native_budget_dispatch":
                    local = 0.90 * fraction
                elif stage == "native_ac_validation":
                    local = 0.95
                else:
                    local = 0.0
                update_progress(
                    progress_id,
                    percent=100.0 * (completed_units + local) / 9.0,
                    stage=stage,
                    stage_label=f"{scheme} · {phase_label} · {event.get('stage_label') or '原生计算'}",
                    active_variant=scheme,
                )

            def compute() -> dict[str, Any]:
                advance(
                    "queued_native_engine",
                    f"{scheme} · {phase_label}待原生引擎执行；冷计算可能较久",
                    scheme,
                )
                run_id = str(uuid.uuid4())
                archived = True
                try:
                    _record_started(app.config["DATABASE"], run_id, {
                        "scenario": scenario,
                        "options": {"engine": "native_cpp", **native_options},
                        "experiment": {"id": experiment_id, "variant": variant},
                    })
                except Exception:
                    archived = False
                    app.logger.warning("flexibility run archive unavailable", exc_info=True)
                try:
                    solved = native_engine.optimize(
                        scenario, native_options, progress_id=progress_id,
                        progress_callback=native_progress if progress_id else None,
                    )
                except Exception as exc:
                    solved = {
                        "status": "NATIVE_ENGINE_FAILED", "model_version": MODEL_VERSION,
                        "error": {"code": "E_NATIVE_CPP", "message": str(exc)},
                    }
                solved.update({
                    "case_sha256": canonical_sha256(scenario),
                    "case_hash_algorithm": CASE_HASH_ALGORITHM,
                    "run_id": run_id,
                })
                if archived:
                    try:
                        _record_finished(app.config["DATABASE"], run_id, solved)
                    except Exception:
                        solved["archive_warning"] = "run result could not be written to SQLite"
                        app.logger.warning("flexibility run archive failed", exc_info=True)
                return solved

            return resolve_experiment_variant(
                scenario, options, experiment_id=experiment_id, variant=variant,
                operation="optimize",
                engine_parameters={
                    **native_options, "native_engine_identity": native_identity,
                    "flexibility_contract": "equal-budget-native-reference-v1",
                    "native_search_defaults": {
                        "population_size": 36, "generations": 22,
                        "random_seed": 20260818, "crossover_rate": 0.88,
                        "mutation_rate": 0.055,
                    } if phase == "BASELINE" else {},
                },
                base_case_sha256=base_case_sha256,
                requested_schemes=[f"FLEX_{phase}_{item}" for item in schemes],
                compute=compute,
                on_cache_wait=lambda: advance(
                    "queued_identical_solve",
                    f"{scheme} · 相同{phase_label}正在另一请求中计算，等待其严格结果缓存",
                    scheme,
                ),
            )

        for scheme in schemes:
            try:
                scenario, meta = flexibility_challenge_scenario(base, scheme, scale)
            except ExperimentError as exc:
                raise ScenarioLibraryError(exc.code, exc.message, details=exc.details) from exc
            variants[scheme] = (scenario, meta)
            baseline, cache_metadata = dispatch_reference(
                scenario, scheme, "BASELINE", {"mode": "quick", "beam_width": 360}
            )
            cache_records.append(cache_metadata)
            summary = compact_result(baseline)
            if summary.get("ac_passed") is not True:
                error = {"code": "E_FLEX_BASELINE", "message": f"{scheme} 运行基准未通过 AC 校核", "scheme": scheme, "status": summary.get("status")}
                fail_progress(progress_id, error, stage="failed", stage_label=error["message"])
                return _error(error["code"], error["message"], 422, details=error)
            baselines[scheme] = {"summary": summary, "result": baseline}
            completed_units += 1
            advance("baseline_complete", f"{scheme} · 运行基准已完成且通过 AC 校核", scheme)
        baseline_costs = [float(item["summary"]["objective_yuan"]) for item in baselines.values() if isinstance(item["summary"].get("objective_yuan"), (int, float))]
        if len(baseline_costs) != 3:
            fail_progress(progress_id, {"code": "E_FLEX_COST"}, stage="failed", stage_label="无法建立统一成本基准")
            return _error("E_FLEX_COST", "无法建立统一成本基准", 422)
        common_budget = max(baseline_costs) * 1.03
        rows: list[dict[str, Any]] = []
        for scheme in schemes:
            scenario, meta = variants[scheme]
            optimized, cache_metadata = dispatch_reference(scenario, scheme, "BUDGET", {
                "mode": "quick", "beam_width": 520,
                "minimize_curtailment": True,
                "cost_budget_yuan": common_budget,
            })
            cache_records.append(cache_metadata)
            optimized_summary = compact_result(optimized)
            if optimized_summary.get("ac_passed") is not True:
                error = {"code": "E_FLEX_BUDGET", "message": f"{scheme} 等预算调度未通过 AC 校核", "scheme": scheme, "status": optimized_summary.get("status")}
                fail_progress(progress_id, error, stage="failed", stage_label=error["message"])
                return _error(error["code"], error["message"], 422, details=error)
            completed_units += 1
            advance("budget_complete", f"{scheme} · 等预算调度已完成且通过 AC 校核", scheme)
            advance("queued_response_reference", f"{scheme} · 正在计算统一扰动的调度参考响应", scheme)
            try:
                response = native_engine.response_benchmark(scenario, {
                    "initial_load_fraction": 0.50,
                    "disturbance_ratio": 0.15,
                })
            except Exception as exc:
                error = {"code": "E_FLEX_RESPONSE", "message": str(exc), "scheme": scheme}
                fail_progress(progress_id, error, stage="failed", stage_label=f"{scheme} 参考响应计算失败")
                return _error(error["code"], "统一扰动参考响应计算失败", 422, details=error)
            if response.get("status") != "OK":
                error = {"code": "E_FLEX_RESPONSE", "scheme": scheme, "status": response.get("status")}
                fail_progress(progress_id, error, stage="failed", stage_label=f"{scheme} 参考响应不可用")
                return _error(error["code"], "统一扰动参考响应不可用", 422, details=error)
            completed_units += 1
            advance("response_complete", f"{scheme} · 统一扰动参考响应已完成", scheme)
            rows.append({
                "scheme": scheme,
                "meta": meta,
                "economic_baseline": baselines[scheme]["summary"],
                "equal_budget": optimized_summary,
                "visual": visual_result(optimized),
                "response": response,
            })
        hit_count = sum(item.get("hit") is True for item in cache_records)
        all_cached = hit_count == 6
        source_ids = sorted({str(item["source_experiment_id"]) for item in cache_records if item.get("source_experiment_id")})
        result = {
            "experiment_id": experiment_id,
            "type": "EQUAL_BUDGET_FLEXIBILITY",
            "renewable_scale": scale,
            "common_cost_budget_yuan": common_budget,
            "budget_rule": "max of three economic-baseline operating costs + 3% feasibility margin",
            "response_rule": "+15% total rated-power renewable-surplus step from 50% electrolyzer loading",
            "response_semantics": "PEM-priority dispatch-reference response; ALK ramp-limited; not electrochemical transient simulation",
            "baseline_semantics": "default feasible reference selected by quick NSGA-II; not a certified minimum operating cost",
            "dispatch_contract": {
                "native_engine_identity": native_identity,
                "baseline_options": {"mode": "quick", "beam_width": 360},
                "budget_options": {"mode": "quick", "beam_width": 520, "minimize_curtailment": True},
                "legacy_milp_options_consumed_by_native_search": False,
                "native_wall_time_limit_supported": False,
                "global_optimum_certificate": False,
            },
            "cache": {
                "status": "hit_all" if all_cached else "partial_hit" if hit_count else "miss_all",
                "hit_count": hit_count, "miss_count": 6 - hit_count,
                "native_solve_count": 6 - hit_count, "response_evaluation_count": 3,
                "variants": cache_records,
                "elapsed_ms": round((time.perf_counter() - request_started) * 1000.0, 3),
            },
            "schemes": rows,
        }
        if all_cached:
            result["experiment_id"] = source_ids[0] if len(source_ids) == 1 else None
            result["archive"] = {"status": "not_written_cache_hit", "source_experiment_ids": source_ids}
            complete_progress(progress_id, stage="completed", stage_label="等成本柔性对比完成；六项调度严格缓存复用，三项参考响应重新计算", completed_units=9, total_units=9, cache={"hit_count": hit_count, "miss_count": 0}, experiment_id=result["experiment_id"])
            return jsonify(result)
        advance("archive", "全部计算单元完成，正在归档实验", schemes[-1])
        result["archive"] = {"status": "written"}
        try:
            save_experiment(experiment_id, "EQUAL_BUDGET_FLEXIBILITY", "等成本新能源消纳与响应对比", base, {"renewable_scale": scale, "common_cost_budget_yuan": common_budget, "options": options}, result)
        except Exception:
            result["archive_warning"] = "实验结果已计算，但 SQLite 实验归档失败"
            result["archive"] = {"status": "write_failed"}
            app.logger.warning("flexibility benchmark archive failed", exc_info=True)
        complete_progress(progress_id, stage="completed", stage_label="等成本柔性对比完成" if "archive_warning" not in result else "计算完成，但实验归档失败", completed_units=9, total_units=9, cache={"hit_count": hit_count, "miss_count": 6 - hit_count}, experiment_id=experiment_id)
        return jsonify(result)

    @app.post("/api/experiments/dispatch-effect")
    def dispatch_effect_experiment():
        """Compare the same study configuration before/after coordinated multi-objective dispatch.

        BEFORE is a conventional economic-only dispatch with the same hard network
        and equipment constraints. AFTER is the selected NSGA-II Pareto chromosome
        schedule, replayed through the native physical/AC validation path.
        """
        payload = strict_json_body()
        if not isinstance(payload, dict):
            raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
        base = payload.get("scenario", default_scenario())
        report, failure = scenario_report(base)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        scheme = str(payload.get("scheme", "HYBRID")).upper()
        if scheme not in SCHEMES or scheme == "NO_ELECTROLYZER":
            raise ScenarioLibraryError(
                "E_SCHEME",
                "dispatch-effect scheme must contain an electrolyzer configuration",
                details={"allowed": ["HYBRID", "ALK_ONLY", "PEM_ONLY"]},
            )
        try:
            scenario, meta = scheme_scenario(base, scheme)
        except ExperimentError as exc:
            raise ScenarioLibraryError(exc.code, exc.message, details=exc.details) from exc
        options = experiment_options(payload.get("options"))
        experiment_id = str(uuid.uuid4())

        before = solve_experiment_variant(
            scenario, options, experiment_id=experiment_id, variant=f"{scheme}:BEFORE",
            objective_mode="application_cost", verification_level="standard",
        )
        before_status = str(before.get("status") or "")
        if before_status in {"INPUT_INVALID", "SOLVER_UNAVAILABLE", "SOLVER_ERROR", "INFEASIBLE", "UNBOUNDED", "INTERNAL_ERROR"}:
            result = {
                "experiment_id": experiment_id,
                "type": "DISPATCH_EFFECT",
                "scheme": scheme,
                "meta": meta,
                "before": experiment_result(before),
                "after": None,
                "delta": {},
                "error": "baseline economic dispatch did not produce a feasible study point",
            }
            save_experiment(experiment_id, "DISPATCH_EFFECT", f'{meta["name"]} 调度效果', base, {"scheme": scheme, "options": options}, result)
            return jsonify(result)

        try:
            pareto_native = native_engine.optimize(
                scenario,
                {"mode": "complete", "pareto_points": options["pareto_points"], "beam_width": int(options.get("beam_width") or 300)},
            )
            pareto = pareto_native.get("pareto") or {}
        except Exception as exc:
            result = {
                "experiment_id": experiment_id,
                "type": "DISPATCH_EFFECT",
                "scheme": scheme,
                "meta": meta,
                "before": experiment_result(before),
                "after": None,
                "delta": {},
                "error": f"Native C++ Pareto optimization failed: {exc}",
            }
            save_experiment(experiment_id, "DISPATCH_EFFECT", f'{meta["name"]} 调度效果', base, {"scheme": scheme, "options": options}, result)
            return jsonify(result)

        selected = pareto.get("selected") or {}
        selected_schedule = selected.get("schedule_kw") if isinstance(selected, dict) else None
        if not isinstance(selected_schedule, dict):
            return _error("E_NSGA_SCHEDULE", "NSGA-II selected point did not return a replayable schedule", 422)
        after = solve_experiment_variant(
            scenario, options, experiment_id=experiment_id, variant=f"{scheme}:AFTER",
            objective_mode="nsga2_multiobjective", fixed_electrolyzer_power_kw=selected_schedule,
            verification_level="full",
        )
        before_payload = experiment_result(before)
        after_payload = experiment_result(after)
        result = {
            "experiment_id": experiment_id,
            "type": "DISPATCH_EFFECT",
            "scheme": scheme,
            "meta": meta,
            "method": {
                "before": "经济性单目标基准调度",
                "after": "C++ NSGA-II Pareto 折中方案 + 固定染色体计划 AC 复核",
            },
            "options": options,
            "pareto": {
                "algorithm": pareto.get("algorithm"),
                "points": pareto.get("pareto") or [],
                "selected": selected,
                "search_audit": pareto.get("search_audit"),
            },
            "before": before_payload,
            "after": after_payload,
            "delta": delta_summary(before_payload["summary"], after_payload["summary"]),
        }
        save_experiment(experiment_id, "DISPATCH_EFFECT", f'{meta["name"]} 调度效果', base, {"scheme": scheme, "options": options}, result)
        return jsonify(result)

    @app.post("/api/experiments/stress")
    def stress_experiment():
        payload = strict_json_body()
        if not isinstance(payload, dict):
            raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
        base = payload.get("scenario", default_scenario())
        report, failure = scenario_report(base)
        if failure is not None:
            return failure
        if report["errors"]:
            return _error("E_SCENARIO_INVALID", "scenario validation failed", 422, details=report)
        definition = payload.get("definition")
        try:
            stressed, meta = stress_scenario(base, definition)
        except ExperimentError as exc:
            raise ScenarioLibraryError(exc.code, exc.message, details=exc.details) from exc
        options = experiment_options(payload.get("options"))
        # Stress cases are deliberately harder than the normal case. Keep the native
        # operational engine, but use a wider deterministic beam so a physically
        # feasible disturbance is not rejected simply because the interactive search
        # was too narrow. This is still the same C++ model and AC validation path.
        stress_options = {**options, "beam_width": max(int(options.get("beam_width") or 300), 600)}
        experiment_id = str(uuid.uuid4())

        # 1) Normal-day optimized plan.  Its actual electrolyzer schedule becomes
        #    the plan that would have been dispatched before the disturbance was known.
        base_result = solve_experiment_variant(
            base, stress_options, experiment_id=experiment_id, variant="BASE_PLAN",
            objective_mode="application_cost", verification_level="standard",
        )
        replay_schedule = electrolyzer_schedule_from_result(base_result)

        # 2) Apply the disturbance but keep the original electrolyzer plan fixed.
        #    This is the real pre-reoptimization response, not a fabricated chart.
        if replay_schedule:
            unadjusted_result = solve_experiment_variant(
                stressed, stress_options, experiment_id=experiment_id, variant="DISTURBED_UNADJUSTED",
                objective_mode="application_cost", fixed_electrolyzer_power_kw=replay_schedule,
                verification_level="standard",
            )
        else:
            unadjusted_result = {
                "status": "NO_REPLAYABLE_PLAN",
                "run_id": None,
                "experiment_id": experiment_id,
                "experiment_variant": "DISTURBED_UNADJUSTED",
            }

        # 3) Re-optimize the identical disturbed scenario with all dispatch degrees
        #    of freedom restored.
        optimized_result = solve_experiment_variant(
            stressed, stress_options, experiment_id=experiment_id, variant=meta["definition"]["type"] + ":REOPTIMIZED",
            objective_mode="application_cost", verification_level="standard",
        )

        base_payload = experiment_result(base_result)
        unadjusted_payload = experiment_result(unadjusted_result)
        optimized_payload = experiment_result(optimized_result)
        result = {
            "experiment_id": experiment_id,
            "type": "STRESS_TEST",
            "stress": meta,
            "options": stress_options,
            "method": {
                "base": "正常场景调度计划",
                "unadjusted": "施加扰动后沿用原电解槽计划",
                "optimized": "同一扰动场景重新优化调度",
            },
            "base": base_payload,
            "unadjusted": unadjusted_payload,
            "optimized": optimized_payload,
            # Backward-compatible scalar aliases used by earlier clients.
            "stressed": optimized_payload["summary"],
            "delta": delta_summary(base_payload["summary"], optimized_payload["summary"]),
            "delta_unadjusted_vs_base": delta_summary(base_payload["summary"], unadjusted_payload["summary"]),
            "delta_optimized_vs_unadjusted": delta_summary(unadjusted_payload["summary"], optimized_payload["summary"]),
        }
        save_experiment(experiment_id, "STRESS_TEST", meta["name"], base, {"stress": meta["definition"], "options": stress_options}, result)
        return jsonify(result)

    @app.get("/api/experiments")
    def list_experiments():
        """Return compact experiment metadata for the archive index.

        Detailed definitions and results stay in SQLite and are intentionally
        omitted here so refreshing the archive remains fast even when an
        experiment contains several full network trajectories.
        """

        limit = min(max(request.args.get("limit", default=20, type=int), 1), 100)
        with _connect(app.config["DATABASE"]) as connection:
            rows = connection.execute(
                """SELECT id, created_at, experiment_type, name, base_case_sha256
                   FROM experiments ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return jsonify({"experiments": [dict(row) for row in rows]})

    @app.get("/api/runs")
    def list_runs():
        limit = min(max(request.args.get("limit", default=20, type=int), 1), 100)
        with _connect(app.config["DATABASE"]) as connection:
            rows = connection.execute(
                """SELECT id, created_at, finished_at, status, case_sha256, model_version
                   FROM runs ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return jsonify({"runs": [dict(row) for row in rows]})

    @app.get("/api/runs/<run_id>")
    def get_run(run_id: str):
        record = load_run(run_id)
        if record is None:
            return _error("E_RUN_NOT_FOUND", "run id does not exist", 404)
        return jsonify(record)

    @app.get("/api/runs/<run_id>/topology")
    def get_run_topology(run_id: str):
        """Return a period-specific AC node/branch map with full provenance."""

        record = load_run(run_id)
        if record is None:
            return _error("E_RUN_NOT_FOUND", "run id does not exist", 404)
        raw_period = request.args.get("period", "0")
        try:
            if not raw_period or any(character not in "0123456789" for character in raw_period):
                raise ValueError
            period = int(raw_period)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TopologyContractError(
                "E_TOPOLOGY_PERIOD", "period must be a nonnegative integer"
            ) from exc
        stored_request = record.get("request")
        scenario = stored_request.get("scenario") if isinstance(stored_request, dict) else None
        snapshot = topology_result_snapshot(
            scenario,
            record.get("result"),
            period=period,
            run_id=run_id,
            source_timestamp=record.get("finished_at"),
            archive_status=record.get("status"),
        )
        return jsonify(snapshot)

    @app.get("/api/runs/<run_id>/export")
    def export_run(run_id: str):
        record = load_run(run_id)
        if record is None:
            return _error("E_RUN_NOT_FOUND", "run id does not exist", 404)
        export_format = request.args.get("format", "json").strip().lower()
        if export_format not in {"json", "csv"}:
            return _error("E_EXPORT_FORMAT", "format must be json or csv", 422)

        if export_format == "json":
            stored_request = record.get("request") or {}
            result = record.get("result")
            hash_audit = _case_hash_audit(record)
            package = {
                "schema_version": "dispatch-run-package-v1",
                "run_id": record["id"],
                "created_at": record["created_at"],
                "finished_at": record["finished_at"],
                "status": record["status"],
                "model_version": record["model_version"],
                "case_sha256": record.get("case_sha256"),
                "case_hash_algorithm": hash_audit["algorithm"],
                "case_hash_verified_against_scenario": hash_audit["verified_against_scenario"],
                "request_sha256": _canonical_sha256(stored_request),
                "request_hash_algorithm": CASE_HASH_ALGORITHM,
                "request_hash_scope": "effective_normalized_request",
                "scenario": stored_request.get("scenario"),
                "options": stored_request.get("options", {}),
                "result": result,
            }
            body = json.dumps(package, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            return Response(
                body,
                content_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="run-{run_id}.json"'},
            )

        body = "\ufeff" + _csv_export(record)
        return Response(
            body,
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="run-{run_id}.csv"'},
        )

    @app.errorhandler(ScenarioLibraryError)
    def scenario_library_error(exc: ScenarioLibraryError):
        return _error(
            exc.code,
            exc.message,
            exc.status_code,
            details=exc.details,
        )

    @app.errorhandler(TopologyContractError)
    def topology_contract_error(exc: TopologyContractError):
        return _error(
            exc.code,
            exc.message,
            exc.status_code,
            details=exc.details,
        )

    @app.errorhandler(413)
    def payload_too_large(_error_value):
        return _error("E_PAYLOAD_TOO_LARGE", "request body exceeds 8 MiB", 413)

    @app.errorhandler(Exception)
    def unhandled_exception(exc):
        if isinstance(exc, HTTPException):
            return _error(
                f"E_HTTP_{exc.code}",
                exc.description or "request failed",
                int(exc.code or 500),
            )
        return _internal_error(app, exc, context="unhandled API exception")

    return app


app = create_app()


if __name__ == "__main__":
    # Bind the web service immediately. Heavy C++/LSTM installation and compilation
    # are deliberately kept outside the normal startup path.
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    if os.environ.get("HGP_WARM_ENGINE", "0") == "1":
        threading.Thread(target=native_engine.health, name="cpp-engine-warmup", daemon=True).start()
    app.run(host=host, port=port, debug=False, use_reloader=False)
