"""Scenario-library persistence, deterministic transforms, and strict imports.

This module deliberately does not repair scientific input.  Every scenario
produced or persisted here is passed to :func:`scenario.validate_scenario` and
invalid data is rejected with a structured client error.
"""

from __future__ import annotations

import csv
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import io
import json
import math
import re
import sqlite3
import uuid
from typing import Any

from .science_contract import CASE_HASH_ALGORITHM, canonical_sha256
from .scenario import default_scenario, validate_scenario


CSV_FIELDS = (
    "time",
    "load_multiplier",
    "wind_kw",
    "pv_kw",
    "buy_price",
    "sell_price",
    "h2_demand",
)
CSV_UNITS = {
    "time": "HH:MM",
    "load_multiplier": "p.u.",
    "wind_kw": "kW",
    "pv_kw": "kW",
    "buy_price": "yuan/kWh",
    "sell_price": "yuan/kWh",
    "h2_demand": "kg/h",
}
NUMERIC_CSV_FIELDS = CSV_FIELDS[1:]
NONNEGATIVE_CSV_FIELDS = {
    "load_multiplier",
    "wind_kw",
    "pv_kw",
    "h2_demand",
}
TRANSFORM_FIELDS = {
    "wind_scale",
    "pv_scale",
    "load_scale",
    "storage_initial_kg",
}
_NUMBER_TEXT = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_TIME_LABEL = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_ID_TEXT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


class ScenarioLibraryError(ValueError):
    """A safe, structured error that may cross the HTTP client boundary."""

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


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _reject_constant(value: str) -> None:
    raise ScenarioLibraryError(
        "E_JSON_NONFINITE",
        "JSON must not contain NaN or Infinity",
        details={"value": value},
    )


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ScenarioLibraryError(
                "E_JSON_DUPLICATE_KEY",
                "JSON object contains a duplicate key",
                details={"key": key},
            )
        result[key] = value
    return result


def decode_json_strict(raw: bytes | str) -> Any:
    """Decode UTF-8 JSON while rejecting duplicate keys and non-finite values."""

    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ScenarioLibraryError("E_JSON_ENCODING", "JSON must be UTF-8 encoded") from exc
    elif isinstance(raw, str):
        text = raw.lstrip("\ufeff")
    else:
        raise ScenarioLibraryError("E_JSON", "JSON input must be text")
    if not text.strip():
        raise ScenarioLibraryError("E_JSON", "JSON input is empty")
    try:
        return json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_object_without_duplicates,
        )
    except ScenarioLibraryError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ScenarioLibraryError("E_JSON", "input must be valid JSON") from exc


def ensure_finite_json(value: Any, path: str = "$") -> None:
    """Reject non-JSON containers, non-string keys, and non-finite numbers."""

    if value is None or isinstance(value, bool):
        return
    if isinstance(value, str):
        if any("\ud800" <= char <= "\udfff" for char in value):
            raise ScenarioLibraryError(
                "E_JSON_STRING",
                "JSON strings must not contain unpaired surrogate code points",
                details={"path": path},
            )
        return
    if isinstance(value, int):
        try:
            finite = math.isfinite(float(value))
        except OverflowError:
            finite = False
        if not finite:
            raise ScenarioLibraryError(
                "E_JSON_NUMBER_RANGE",
                "JSON numbers must be representable as finite model inputs",
                details={"path": path},
            )
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ScenarioLibraryError(
                "E_JSON_NONFINITE",
                "JSON numbers must be finite",
                details={"path": path},
            )
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            ensure_finite_json(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ScenarioLibraryError(
                    "E_JSON_KEY",
                    "JSON object keys must be strings",
                    details={"path": path},
                )
            ensure_finite_json(item, f"{path}.{key}")
        return
    raise ScenarioLibraryError(
        "E_JSON_TYPE",
        "value is not representable in JSON",
        details={"path": path},
    )


def _validation_or_raise(scenario: Any) -> dict[str, Any]:
    ensure_finite_json(scenario)
    report = validate_scenario(scenario)
    # The core validator intentionally treats labels as display metadata.  V2
    # imports/edits additionally require scalar, unique labels so malformed
    # containers cannot cross the persistence boundary.
    time = scenario.get("time") if isinstance(scenario, dict) else None
    if isinstance(time, dict):
        start = time.get("start")
        if start is not None and not isinstance(start, str):
            report["errors"].append(
                {
                    "code": "E_TIME_LABEL",
                    "path": "time.start",
                    "message": "time.start must be a string when present",
                }
            )
        labels = time.get("labels")
        if isinstance(labels, list):
            label_formats: list[str] = []
            for index, label in enumerate(labels):
                if not isinstance(label, str) or not label.strip():
                    report["errors"].append(
                        {
                            "code": "E_TIME_LABEL",
                            "path": f"time.labels[{index}]",
                            "message": "time labels must be nonempty strings",
                        }
                    )
                    label_formats.append("invalid")
                elif _TIME_LABEL.fullmatch(label):
                    label_formats.append("clock")
                else:
                    try:
                        datetime.fromisoformat(label)
                    except ValueError:
                        report["errors"].append(
                            {
                                "code": "E_TIME_LABEL_FORMAT",
                                "path": f"time.labels[{index}]",
                                "message": "time labels must use HH:MM or ISO-8601 format",
                            }
                        )
                        label_formats.append("invalid")
                    else:
                        label_formats.append("iso")
            if all(isinstance(label, str) for label in labels) and len(set(labels)) != len(labels):
                report["errors"].append(
                    {
                        "code": "E_TIME_LABEL_DUPLICATE",
                        "path": "time.labels",
                        "message": "time labels must be unique",
                    }
                )
            valid_formats = set(label_formats) - {"invalid"}
            if len(valid_formats) > 1:
                report["errors"].append(
                    {
                        "code": "E_TIME_LABEL_FORMAT",
                        "path": "time.labels",
                        "message": "time labels must not mix HH:MM and ISO-8601 formats",
                    }
                )
            step = time.get("step_hours")
            if (
                labels
                and len(valid_formats) == 1
                and "invalid" not in label_formats
                and isinstance(step, (int, float))
                and not isinstance(step, bool)
                and math.isfinite(float(step))
            ):
                expected_seconds = float(step) * 3600.0
                if "clock" in valid_formats:
                    clock_minutes = [
                        int(label[:2]) * 60 + int(label[3:]) for label in labels
                    ]
                    expected_minutes = float(step) * 60.0
                    for index in range(1, len(clock_minutes)):
                        actual = (clock_minutes[index] - clock_minutes[index - 1]) % 1440
                        if not math.isclose(actual, expected_minutes, abs_tol=1e-9):
                            report["errors"].append(
                                {
                                    "code": "E_TIME_LABEL_SEQUENCE",
                                    "path": f"time.labels[{index}]",
                                    "message": "time labels do not follow time.step_hours",
                                }
                            )
                            break
                else:
                    parsed_labels = [datetime.fromisoformat(label) for label in labels]
                    try:
                        deltas = [
                            (parsed_labels[index] - parsed_labels[index - 1]).total_seconds()
                            for index in range(1, len(parsed_labels))
                        ]
                    except TypeError:
                        deltas = []
                        report["errors"].append(
                            {
                                "code": "E_TIME_LABEL_TIMEZONE",
                                "path": "time.labels",
                                "message": "ISO-8601 labels must use a consistent timezone convention",
                            }
                        )
                    if deltas and any(
                        not math.isclose(delta, expected_seconds, abs_tol=1e-6)
                        for delta in deltas
                    ):
                        report["errors"].append(
                            {
                                "code": "E_TIME_LABEL_SEQUENCE",
                                "path": "time.labels",
                                "message": "time labels do not follow time.step_hours",
                            }
                        )
    if report["errors"]:
        raise ScenarioLibraryError(
            "E_SCENARIO_INVALID",
            "scenario validation failed",
            details=report,
        )
    return report


def _json_text(value: Any) -> str:
    ensure_finite_json(value)
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _clean_text(value: Any, field: str, *, maximum: int, required: bool) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ScenarioLibraryError(
            "E_SCENARIO_METADATA",
            f"{field} must be a string",
            details={"field": field},
        )
    cleaned = value.strip()
    if required and not cleaned:
        raise ScenarioLibraryError(
            "E_SCENARIO_METADATA",
            f"{field} must not be empty",
            details={"field": field},
        )
    if len(cleaned) > maximum or any(ord(char) < 32 and char not in "\t" for char in cleaned):
        raise ScenarioLibraryError(
            "E_SCENARIO_METADATA",
            f"{field} is too long or contains control characters",
            details={"field": field, "maximum_length": maximum},
        )
    return cleaned


def apply_transform(scenario: Any, transform: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply an explicit, deterministic scenario transform and validate it.

    Wind/PV scale represents installed-capacity scaling: rated power and its
    available-power profile are multiplied together, preserving capacity factor.
    Load scale multiplies the time-series load multiplier, leaving IEEE base bus
    data unchanged.  Storage initial state is assigned exactly and never clipped.
    """

    if not isinstance(scenario, dict):
        raise ScenarioLibraryError("E_SCENARIO_TYPE", "scenario must be a JSON object")
    _validation_or_raise(scenario)
    if not isinstance(transform, dict):
        raise ScenarioLibraryError("E_TRANSFORM_TYPE", "transform must be a JSON object")
    ensure_finite_json(transform, "$.transform")
    unknown = sorted(set(transform) - TRANSFORM_FIELDS)
    if unknown:
        raise ScenarioLibraryError(
            "E_TRANSFORM_FIELD",
            "transform contains unsupported fields",
            details={"unsupported": unknown, "allowed": sorted(TRANSFORM_FIELDS)},
        )
    if not transform:
        raise ScenarioLibraryError("E_TRANSFORM_EMPTY", "transform must contain at least one field")

    normalized: dict[str, float] = {}
    for field in ("wind_scale", "pv_scale", "load_scale"):
        if field not in transform:
            continue
        value = transform[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ScenarioLibraryError(
                "E_TRANSFORM_NUMBER",
                f"{field} must be a finite number",
                details={"field": field},
            )
        numeric = float(value)
        lower_ok = numeric >= 0.0 if field == "load_scale" else numeric > 0.0
        if not math.isfinite(numeric) or not lower_ok or numeric > 10.0:
            interval = "[0, 10]" if field == "load_scale" else "(0, 10]"
            raise ScenarioLibraryError(
                "E_TRANSFORM_RANGE",
                f"{field} must be in {interval}",
                details={"field": field},
            )
        normalized[field] = numeric

    if "storage_initial_kg" in transform:
        value = transform["storage_initial_kg"]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ScenarioLibraryError(
                "E_TRANSFORM_NUMBER",
                "storage_initial_kg must be a finite number",
                details={"field": "storage_initial_kg"},
            )
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ScenarioLibraryError(
                "E_TRANSFORM_NUMBER",
                "storage_initial_kg must be a finite number",
                details={"field": "storage_initial_kg"},
            )
        normalized["storage_initial_kg"] = numeric

    transformed = deepcopy(scenario)
    if "load_scale" in normalized:
        transformed["load_multiplier"] = [
            value * normalized["load_scale"] for value in transformed["load_multiplier"]
        ]
    for kind, field in (("wind", "wind_scale"), ("pv", "pv_scale")):
        if field not in normalized:
            continue
        matching = [asset for asset in transformed["renewables"] if asset.get("kind") == kind]
        if not matching:
            raise ScenarioLibraryError(
                "E_TRANSFORM_ASSET",
                f"scenario has no {kind} renewable asset",
                details={"field": field},
            )
        factor = normalized[field]
        for asset in matching:
            asset["rated_kw"] *= factor
            asset["available_kw"] = [value * factor for value in asset["available_kw"]]
    if "storage_initial_kg" in normalized:
        transformed["hydrogen"]["storage_initial_kg"] = normalized["storage_initial_kg"]

    provenance = transformed.setdefault("provenance", {})
    prior = provenance.get("applied_transforms", [])
    if not isinstance(prior, list):
        raise ScenarioLibraryError(
            "E_PROVENANCE_TYPE",
            "provenance.applied_transforms must be an array when present",
        )
    provenance["applied_transforms"] = [*deepcopy(prior), deepcopy(normalized)]
    report = _validation_or_raise(transformed)
    return transformed, {
        "transform": normalized,
        "validation": report,
        "base_scenario_sha256": canonical_sha256(scenario),
        "scenario_sha256": canonical_sha256(transformed),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "semantics": {
            "wind_scale": "rated_kw and available_kw scale together",
            "pv_scale": "rated_kw and available_kw scale together",
            "load_scale": "load_multiplier scales; IEEE base bus loads remain unchanged",
            "storage_initial_kg": "exact assignment without clipping",
        },
    }


def _profile_volatility_scenario(base: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    wind_factors = [
        1.00, 0.72, 1.08, 0.68, 1.12, 0.70, 1.10, 0.74,
        1.08, 0.76, 1.06, 0.78, 1.04, 0.80, 1.02, 0.82,
        1.00, 0.84, 0.98, 0.86, 0.96, 0.88, 0.94, 0.90,
    ]
    pv_factors = [
        1.0, 1.0, 1.0, 1.0, 1.0, 0.60, 1.05, 0.68,
        1.08, 0.72, 1.02, 0.76, 0.96, 0.80, 1.00, 0.70,
        1.06, 0.65, 1.00, 1.0, 1.0, 1.0, 1.0, 1.0,
    ]
    result = deepcopy(base)
    for asset in result["renewables"]:
        factors = wind_factors if asset.get("kind") == "wind" else pv_factors
        asset["available_kw"] = [
            available * factor for available, factor in zip(asset["available_kw"], factors)
        ]
    transform = {
        "wind_profile_factors": wind_factors,
        "pv_profile_factors": pv_factors,
        "semantics": "deterministic alternating multipliers applied to available_kw only",
    }
    result.setdefault("provenance", {})["applied_transforms"] = [deepcopy(transform)]
    _validation_or_raise(result)
    return result, transform


def built_in_scenarios() -> list[dict[str, Any]]:
    """Generate S01--S06 from a fresh default scenario via explicit transforms."""

    base = default_scenario()
    _validation_or_raise(base)
    storage = base["hydrogen"]
    span = storage["storage_max_kg"] - storage["storage_min_kg"]
    specs: list[tuple[str, str, str, dict[str, Any] | None]] = [
        ("S01", "S01 标准场景", "standard", None),
        ("S02", "S02 高新能源渗透", "renewable", {"wind_scale": 1.30, "pv_scale": 1.30}),
        ("S03", "S03 高负荷", "load", {"load_scale": 1.20}),
        ("S05", "S05 储氢低边界", "storage", {"storage_initial_kg": storage["storage_min_kg"] + 0.05 * span}),
        ("S06", "S06 储氢高边界", "storage", {"storage_initial_kg": storage["storage_max_kg"] - 0.05 * span}),
    ]
    descriptions = {
        "S01": "IEEE 33 节点高比例新能源研究基准；风光研究装机与可用出力采用透明的 1.30 校准系数，用于形成真实弃电与反向潮流压力。",
        "S02": "风电与光伏额定容量及可用功率曲线同步放大 30%，容量因子保持不变。",
        "S03": "24 h 负荷倍率统一放大 20%，IEEE 33 节点基础负荷数据保持不变。",
        "S04": "对风电和光伏可用功率施加确定性的逐时交替波动因子。",
        "S05": "初始储氢量设为容量区间下界上方 5%，不改变终端约束。",
        "S06": "初始储氢量设为容量区间上界下方 5%，不改变终端约束。",
    }
    records: list[dict[str, Any]] = []
    for scenario_id, name, category, transform in specs:
        if transform is None:
            scenario = deepcopy(base)
            transform_metadata: dict[str, Any] = {}
        else:
            scenario, metadata = apply_transform(base, transform)
            transform_metadata = metadata["transform"]
        scenario["name"] = name
        _validation_or_raise(scenario)
        records.append(
            {
                "id": scenario_id,
                "name": name,
                "category": category,
                "description": descriptions[scenario_id],
                "scenario": scenario,
                "base_scenario_id": None if scenario_id == "S01" else "S01",
                "transform": transform_metadata,
                "source_label": "builtin:default_scenario",
            }
        )

    volatile, volatile_transform = _profile_volatility_scenario(base)
    volatile["name"] = "S04 风光波动"
    _validation_or_raise(volatile)
    records.insert(
        3,
        {
            "id": "S04",
            "name": "S04 风光波动",
            "category": "renewable-profile",
            "description": descriptions["S04"],
            "scenario": volatile,
            "base_scenario_id": "S01",
            "transform": volatile_transform,
            "source_label": "builtin:default_scenario",
        },
    )
    return records


def _move_reserved_legacy_row(connection: sqlite3.Connection, reserved_id: str) -> str | None:
    """Preserve a pre-V2 row that occupies an immutable built-in identifier.

    SQLite cannot add a foreign-key constraint with ``ALTER TABLE``.  Moving
    the row by copy/update/delete works for both legacy tables without the
    constraint and newly-created tables with it, while keeping any child
    provenance references attached to the preserved row.
    """

    row = connection.execute(
        "SELECT source_label FROM scenario_library WHERE id=?", (reserved_id,)
    ).fetchone()
    if row is None:
        return None
    source_label = row[0]
    if source_label == "builtin:default_scenario":
        return None

    candidate = f"legacy-{reserved_id}"
    suffix = 2
    while connection.execute(
        "SELECT 1 FROM scenario_library WHERE id=?", (candidate,)
    ).fetchone() is not None:
        candidate = f"legacy-{reserved_id}-{suffix}"
        suffix += 1

    connection.execute(
        """
        INSERT INTO scenario_library
            (id, name, category, description, scenario_json, base_scenario_id,
             transform_json, source_label, created_at, updated_at)
        SELECT ?, name, category, description, scenario_json, base_scenario_id,
               transform_json, source_label, created_at, updated_at
          FROM scenario_library
         WHERE id=?
        """,
        (candidate, reserved_id),
    )
    connection.execute(
        "UPDATE scenario_library SET base_scenario_id=? WHERE base_scenario_id=?",
        (candidate, reserved_id),
    )
    connection.execute("DELETE FROM scenario_library WHERE id=?", (reserved_id,))
    return candidate


def migrate_scenario_library(connection: sqlite3.Connection) -> None:
    """Idempotently add the V2 scenario table and seed immutable built-ins."""

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS scenario_library (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT NOT NULL,
            scenario_json TEXT NOT NULL,
            base_scenario_id TEXT,
            transform_json TEXT NOT NULL,
            source_label TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(base_scenario_id) REFERENCES scenario_library(id) ON DELETE SET NULL
        )
        """
    )
    columns = {
        row["name"] if isinstance(row, sqlite3.Row) else row[1]
        for row in connection.execute("PRAGMA table_info(scenario_library)").fetchall()
    }
    if "id" not in columns:
        raise RuntimeError("scenario_library migration cannot preserve a table without id")
    additions = {
        "name": "TEXT NOT NULL DEFAULT ''",
        "category": "TEXT NOT NULL DEFAULT 'custom'",
        "description": "TEXT NOT NULL DEFAULT ''",
        "scenario_json": "TEXT NOT NULL DEFAULT '{}'",
        "base_scenario_id": "TEXT",
        "transform_json": "TEXT NOT NULL DEFAULT '{}'",
        "source_label": "TEXT NOT NULL DEFAULT 'legacy:migrated'",
        "created_at": "TEXT NOT NULL DEFAULT ''",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    }
    for name, declaration in additions.items():
        if name not in columns:
            connection.execute(f'ALTER TABLE scenario_library ADD COLUMN "{name}" {declaration}')
    now = utc_now()
    connection.execute("UPDATE scenario_library SET name=id WHERE name='' OR name IS NULL")
    connection.execute(
        "UPDATE scenario_library SET created_at=? WHERE created_at='' OR created_at IS NULL",
        (now,),
    )
    connection.execute(
        "UPDATE scenario_library SET updated_at=created_at WHERE updated_at='' OR updated_at IS NULL"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_scenario_library_updated_at ON scenario_library(updated_at DESC)"
    )
    builtins = built_in_scenarios()
    for record in builtins:
        _move_reserved_legacy_row(connection, record["id"])
    for record in builtins:
        connection.execute(
            """
            INSERT INTO scenario_library
                (id, name, category, description, scenario_json, base_scenario_id,
                 transform_json, source_label, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name,
                category=excluded.category,
                description=excluded.description,
                scenario_json=excluded.scenario_json,
                base_scenario_id=excluded.base_scenario_id,
                transform_json=excluded.transform_json,
                source_label=excluded.source_label,
                updated_at=excluded.updated_at
            WHERE scenario_library.source_label='builtin:default_scenario'
            """,
            (
                record["id"],
                record["name"],
                record["category"],
                record["description"],
                _json_text(record["scenario"]),
                record["base_scenario_id"],
                _json_text(record["transform"]),
                record["source_label"],
                now,
                now,
            ),
        )


def _decode_record(row: sqlite3.Row, *, include_scenario: bool) -> dict[str, Any]:
    try:
        scenario = decode_json_strict(row["scenario_json"])
        transform = decode_json_strict(row["transform_json"])
    except ScenarioLibraryError as exc:
        raise RuntimeError(f"corrupt scenario_library JSON for id={row['id']}") from exc
    report = validate_scenario(scenario)
    record = {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "description": row["description"],
        "base_scenario_id": row["base_scenario_id"],
        "transform": transform,
        "source_label": row["source_label"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "scenario_sha256": canonical_sha256(scenario),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "valid": not report["errors"],
        "validation": report,
        "is_builtin": str(row["source_label"]).startswith("builtin:"),
    }
    if include_scenario:
        record["scenario"] = scenario
    return record


def list_scenarios(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM scenario_library ORDER BY CASE WHEN id GLOB 'S0[1-6]' THEN 0 ELSE 1 END, id"
    ).fetchall()
    return [_decode_record(row, include_scenario=False) for row in rows]


def get_scenario(connection: sqlite3.Connection, scenario_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM scenario_library WHERE id=?", (scenario_id,)).fetchone()
    if row is None:
        raise ScenarioLibraryError("E_SCENARIO_NOT_FOUND", "scenario id does not exist", 404)
    return _decode_record(row, include_scenario=True)


def _base_exists(connection: sqlite3.Connection, base_scenario_id: str | None) -> None:
    if base_scenario_id is None:
        return
    found = connection.execute(
        "SELECT 1 FROM scenario_library WHERE id=?", (base_scenario_id,)
    ).fetchone()
    if found is None:
        raise ScenarioLibraryError(
            "E_BASE_SCENARIO_NOT_FOUND",
            "base_scenario_id does not exist",
            details={"base_scenario_id": base_scenario_id},
        )


def _assert_base_acyclic(
    connection: sqlite3.Connection, scenario_id: str, base_scenario_id: str | None
) -> None:
    """Reject direct and indirect provenance cycles before persistence."""

    seen = {scenario_id}
    current = base_scenario_id
    chain: list[str] = []
    while current is not None:
        if current in seen:
            raise ScenarioLibraryError(
                "E_BASE_SCENARIO_CYCLE",
                "base_scenario_id would create a provenance cycle",
                details={"scenario_id": scenario_id, "cycle_at": current, "chain": chain},
            )
        seen.add(current)
        chain.append(current)
        row = connection.execute(
            "SELECT base_scenario_id FROM scenario_library WHERE id=?", (current,)
        ).fetchone()
        if row is None:
            raise ScenarioLibraryError(
                "E_BASE_SCENARIO_NOT_FOUND",
                "base_scenario_id chain contains a missing scenario",
                details={"base_scenario_id": current, "chain": chain},
            )
        current = row[0]


def create_scenario(connection: sqlite3.Connection, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
    allowed = {
        "id", "name", "category", "description", "scenario",
        "base_scenario_id", "transform", "source_label",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ScenarioLibraryError(
            "E_SCENARIO_FIELD", "request contains unsupported fields", details={"unsupported": unknown}
        )
    if "scenario" not in payload:
        raise ScenarioLibraryError("E_SCENARIO_REQUIRED", "scenario is required")
    report = _validation_or_raise(payload["scenario"])
    scenario_id = payload.get("id") or f"scn-{uuid.uuid4()}"
    if not isinstance(scenario_id, str) or not _ID_TEXT.fullmatch(scenario_id):
        raise ScenarioLibraryError(
            "E_SCENARIO_ID", "id must be 1-64 safe ASCII identifier characters"
        )
    if connection.execute(
        "SELECT 1 FROM scenario_library WHERE id=?", (scenario_id,)
    ).fetchone() is not None:
        raise ScenarioLibraryError("E_SCENARIO_EXISTS", "scenario id already exists", 409)
    name = _clean_text(payload.get("name"), "name", maximum=200, required=True)
    category = _clean_text(payload.get("category", "custom"), "category", maximum=80, required=True)
    description = _clean_text(payload.get("description", ""), "description", maximum=4000, required=False)
    source_label = _clean_text(
        payload.get("source_label", "user:api"), "source_label", maximum=200, required=True
    )
    if source_label.startswith("builtin:"):
        raise ScenarioLibraryError("E_SOURCE_LABEL", "custom scenarios cannot use builtin source labels")
    base_id = payload.get("base_scenario_id")
    if base_id is not None and (not isinstance(base_id, str) or not _ID_TEXT.fullmatch(base_id)):
        raise ScenarioLibraryError("E_BASE_SCENARIO_ID", "base_scenario_id is invalid")
    _base_exists(connection, base_id)
    _assert_base_acyclic(connection, scenario_id, base_id)
    transform = payload.get("transform", {})
    if not isinstance(transform, dict):
        raise ScenarioLibraryError("E_TRANSFORM_TYPE", "transform must be a JSON object")
    ensure_finite_json(transform, "$.transform")
    now = utc_now()
    try:
        connection.execute(
            """
            INSERT INTO scenario_library
                (id, name, category, description, scenario_json, base_scenario_id,
                 transform_json, source_label, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scenario_id, name, category, description, _json_text(payload["scenario"]),
                base_id, _json_text(transform), source_label, now, now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise ScenarioLibraryError("E_SCENARIO_EXISTS", "scenario id already exists", 409) from exc
    record = get_scenario(connection, scenario_id)
    record["validation"] = report
    return record


def update_scenario(
    connection: sqlite3.Connection, scenario_id: str, payload: Any
) -> dict[str, Any]:
    existing = get_scenario(connection, scenario_id)
    if existing["is_builtin"]:
        raise ScenarioLibraryError(
            "E_SCENARIO_BUILTIN_IMMUTABLE",
            "built-in scenarios are immutable; create a derived scenario instead",
            409,
        )
    if not isinstance(payload, dict):
        raise ScenarioLibraryError("E_BODY", "request body must be a JSON object")
    allowed = {
        "name", "category", "description", "scenario",
        "base_scenario_id", "transform", "source_label",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise ScenarioLibraryError(
            "E_SCENARIO_FIELD", "request contains unsupported fields", details={"unsupported": unknown}
        )
    scenario = payload.get("scenario", existing["scenario"])
    report = _validation_or_raise(scenario)
    name = _clean_text(payload.get("name", existing["name"]), "name", maximum=200, required=True)
    category = _clean_text(
        payload.get("category", existing["category"]), "category", maximum=80, required=True
    )
    description = _clean_text(
        payload.get("description", existing["description"]),
        "description", maximum=4000, required=False,
    )
    source_label = _clean_text(
        payload.get("source_label", existing["source_label"]),
        "source_label", maximum=200, required=True,
    )
    if source_label.startswith("builtin:"):
        raise ScenarioLibraryError("E_SOURCE_LABEL", "custom scenarios cannot use builtin source labels")
    base_id = payload.get("base_scenario_id", existing["base_scenario_id"])
    if base_id == scenario_id:
        raise ScenarioLibraryError("E_BASE_SCENARIO_ID", "scenario cannot reference itself as base")
    if base_id is not None and (not isinstance(base_id, str) or not _ID_TEXT.fullmatch(base_id)):
        raise ScenarioLibraryError("E_BASE_SCENARIO_ID", "base_scenario_id is invalid")
    _base_exists(connection, base_id)
    _assert_base_acyclic(connection, scenario_id, base_id)
    transform = payload.get("transform", existing["transform"])
    if not isinstance(transform, dict):
        raise ScenarioLibraryError("E_TRANSFORM_TYPE", "transform must be a JSON object")
    ensure_finite_json(transform, "$.transform")
    connection.execute(
        """
        UPDATE scenario_library
           SET name=?, category=?, description=?, scenario_json=?, base_scenario_id=?,
               transform_json=?, source_label=?, updated_at=?
         WHERE id=?
        """,
        (
            name, category, description, _json_text(scenario), base_id,
            _json_text(transform), source_label, utc_now(), scenario_id,
        ),
    )
    record = get_scenario(connection, scenario_id)
    record["validation"] = report
    return record


def delete_scenario(connection: sqlite3.Connection, scenario_id: str) -> None:
    existing = get_scenario(connection, scenario_id)
    if existing["is_builtin"]:
        raise ScenarioLibraryError(
            "E_SCENARIO_BUILTIN_IMMUTABLE",
            "built-in scenarios are immutable",
            409,
        )
    # Tables upgraded additively from a pre-V2 schema cannot gain the declared
    # foreign key through ALTER TABLE.  Maintain the documented ON DELETE SET
    # NULL semantics explicitly so both old and fresh databases behave alike.
    connection.execute(
        "UPDATE scenario_library SET base_scenario_id=NULL WHERE base_scenario_id=?",
        (scenario_id,),
    )
    cursor = connection.execute("DELETE FROM scenario_library WHERE id=?", (scenario_id,))
    if cursor.rowcount != 1:
        raise ScenarioLibraryError("E_SCENARIO_NOT_FOUND", "scenario id does not exist", 404)


def _parse_decimal(text: Any, row_number: int, field: str) -> float:
    if not isinstance(text, str):
        raise ScenarioLibraryError(
            "E_CSV_VALUE", "CSV value is missing", details={"row": row_number, "field": field}
        )
    cleaned = text.strip()
    if not cleaned:
        raise ScenarioLibraryError(
            "E_CSV_MISSING", "CSV contains a missing value", details={"row": row_number, "field": field}
        )
    if not _NUMBER_TEXT.fullmatch(cleaned):
        raise ScenarioLibraryError(
            "E_CSV_NUMBER", "CSV value must be a finite decimal number",
            details={"row": row_number, "field": field},
        )
    try:
        decimal = Decimal(cleaned)
        number = float(decimal)
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ScenarioLibraryError(
            "E_CSV_NUMBER", "CSV value must be a finite decimal number",
            details={"row": row_number, "field": field},
        ) from exc
    if not math.isfinite(number):
        raise ScenarioLibraryError(
            "E_CSV_NONFINITE", "CSV values must be finite",
            details={"row": row_number, "field": field},
        )
    if field in NONNEGATIVE_CSV_FIELDS and number < 0:
        raise ScenarioLibraryError(
            "E_CSV_NEGATIVE", "CSV value must be nonnegative",
            details={"row": row_number, "field": field},
        )
    return number


def validate_units(units: Any) -> None:
    if units is None:
        return
    if not isinstance(units, dict):
        raise ScenarioLibraryError("E_UNITS_TYPE", "units must be a JSON object")
    if set(units) != set(CSV_FIELDS):
        raise ScenarioLibraryError(
            "E_UNITS_FIELDS", "units must declare exactly the supported CSV columns",
            details={"expected": CSV_UNITS},
        )
    mismatches = {
        field: {"expected": CSV_UNITS[field], "received": units[field]}
        for field in CSV_FIELDS
        if units[field] != CSV_UNITS[field]
    }
    if mismatches:
        raise ScenarioLibraryError(
            "E_UNITS", "declared units do not match the import contract", details=mismatches
        )


def import_csv_scenario(raw: bytes | str, *, units: Any = None) -> dict[str, Any]:
    validate_units(units)
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ScenarioLibraryError("E_CSV_ENCODING", "CSV must be UTF-8 encoded") from exc
    elif isinstance(raw, str):
        text = raw.lstrip("\ufeff")
    else:
        raise ScenarioLibraryError("E_CSV", "CSV input must be text")
    if not text.strip():
        raise ScenarioLibraryError("E_CSV_EMPTY", "CSV input is empty")
    if "\x00" in text:
        raise ScenarioLibraryError("E_CSV_ENCODING", "CSV contains a NUL character")
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    if reader.fieldnames is None:
        raise ScenarioLibraryError("E_CSV_HEADER", "CSV header is missing")
    fieldnames = [field.strip().lstrip("\ufeff") for field in reader.fieldnames]
    if tuple(fieldnames) != CSV_FIELDS or len(set(fieldnames)) != len(fieldnames):
        raise ScenarioLibraryError(
            "E_CSV_HEADER",
            "CSV header must exactly match the documented column order",
            details={"expected": list(CSV_FIELDS), "received": fieldnames},
        )
    reader.fieldnames = fieldnames
    rows: list[dict[str, Any]] = []
    try:
        for row_index, row in enumerate(reader, start=2):
            if None in row:
                raise ScenarioLibraryError(
                    "E_CSV_COLUMNS", "CSV row contains extra columns", details={"row": row_index}
                )
            time_label = row.get("time")
            if not isinstance(time_label, str) or not _TIME_LABEL.fullmatch(time_label.strip()):
                raise ScenarioLibraryError(
                    "E_CSV_TIME", "time must use strict HH:MM format",
                    details={"row": row_index, "value": time_label},
                )
            parsed: dict[str, Any] = {"time": time_label.strip()}
            for field in NUMERIC_CSV_FIELDS:
                parsed[field] = _parse_decimal(row.get(field), row_index, field)
            rows.append(parsed)
    except csv.Error as exc:
        raise ScenarioLibraryError("E_CSV_SYNTAX", "CSV syntax is invalid") from exc

    base = default_scenario()
    expected_labels = base["time"]["labels"]
    if len(rows) != len(expected_labels):
        raise ScenarioLibraryError(
            "E_CSV_LENGTH", "CSV must contain exactly 24 hourly records",
            details={"expected": len(expected_labels), "received": len(rows)},
        )
    labels = [row["time"] for row in rows]
    if labels != expected_labels:
        raise ScenarioLibraryError(
            "E_CSV_TIME_SEQUENCE",
            "CSV time labels must be the ordered hourly sequence 00:00 through 23:00",
            details={"expected": expected_labels, "received": labels},
        )

    base["name"] = "Imported 24-hour CSV scenario"
    base["description"] = "IEEE 33-bus default assets with time-series fields imported from strict CSV."
    base["time"]["labels"] = labels
    base["load_multiplier"] = [row["load_multiplier"] for row in rows]
    wind_assets = [asset for asset in base["renewables"] if asset.get("kind") == "wind"]
    pv_assets = [asset for asset in base["renewables"] if asset.get("kind") == "pv"]

    def distribute_aggregate_profile(
        assets: list[dict[str, Any]], values: list[float], kind: str
    ) -> dict[str, float]:
        """Split an aggregate CSV series over sites by declared rated power.

        The CSV contract intentionally describes system-level wind/PV power.
        A multi-site scenario therefore needs a deterministic allocation rule;
        assigning the complete series to every asset would multiply generation
        and assigning it to the first site would silently erase the others.
        """

        if not assets:
            raise ScenarioLibraryError(
                "E_CSV_ASSET",
                f"default scenario contains no {kind} asset for CSV allocation",
            )
        ratings = [float(asset.get("rated_kw", 0.0)) for asset in assets]
        total_rating = math.fsum(ratings)
        if not math.isfinite(total_rating) or total_rating <= 0.0:
            raise ScenarioLibraryError(
                "E_CSV_ASSET_RATING",
                f"{kind} CSV allocation requires positive finite aggregate rated power",
            )
        weights = [rating / total_rating for rating in ratings]
        for asset, weight in zip(assets, weights):
            asset["available_kw"] = [float(value) * weight for value in values]
        return {str(asset["id"]): weight for asset, weight in zip(assets, weights)}

    csv_distribution = {
        "wind": distribute_aggregate_profile(
            wind_assets, [row["wind_kw"] for row in rows], "wind"
        ),
        "pv": distribute_aggregate_profile(
            pv_assets, [row["pv_kw"] for row in rows], "pv"
        ),
    }
    base["grid"]["buy_price_yuan_per_kwh"] = [row["buy_price"] for row in rows]
    base["grid"]["sell_price_yuan_per_kwh"] = [row["sell_price"] for row in rows]
    base["hydrogen"]["demand_kgph"] = [row["h2_demand"] for row in rows]
    base.setdefault("provenance", {})["time_series_source"] = {
        "format": "strict-csv-v1",
        "columns": list(CSV_FIELDS),
        "units": deepcopy(CSV_UNITS),
        "renewable_site_allocation": {
            "method": "rated_kw_proportional",
            "weights_by_asset": csv_distribution,
            "conservation": "sum(site available_kw) equals each aggregate CSV value",
        },
    }
    report = _validation_or_raise(base)
    return import_result(base, source_format="csv", validation=report)


def _series_statistics(values: list[float], unit: str) -> dict[str, Any]:
    return {
        "count": len(values),
        "missing_count": 0,
        "min": min(values),
        "max": max(values),
        "mean": sum(values) / len(values),
        "unit": unit,
    }


def scenario_preview(scenario: dict[str, Any]) -> dict[str, Any]:
    periods = scenario["time"]["periods"]
    wind = [0.0] * periods
    pv = [0.0] * periods
    for asset in scenario["renewables"]:
        target = wind if asset.get("kind") == "wind" else pv if asset.get("kind") == "pv" else None
        if target is not None:
            for index, value in enumerate(asset["available_kw"]):
                target[index] += float(value)
    columns = {
        "load_multiplier": _series_statistics(
            [float(value) for value in scenario["load_multiplier"]], CSV_UNITS["load_multiplier"]
        ),
        "wind_kw": _series_statistics(wind, CSV_UNITS["wind_kw"]),
        "pv_kw": _series_statistics(pv, CSV_UNITS["pv_kw"]),
        "buy_price": _series_statistics(
            [float(value) for value in scenario["grid"]["buy_price_yuan_per_kwh"]],
            CSV_UNITS["buy_price"],
        ),
        "sell_price": _series_statistics(
            [float(value) for value in scenario["grid"]["sell_price_yuan_per_kwh"]],
            CSV_UNITS["sell_price"],
        ),
        "h2_demand": _series_statistics(
            [float(value) for value in scenario["hydrogen"]["demand_kgph"]],
            CSV_UNITS["h2_demand"],
        ),
    }
    labels = scenario["time"].get("labels") or []
    return {
        "row_count": periods,
        "time_resolution_hours": float(scenario["time"]["step_hours"]),
        "time_start": labels[0] if labels else scenario["time"].get("start"),
        "time_end": labels[-1] if labels else None,
        "missing_value_count": sum(item["missing_count"] for item in columns.values()),
        "units": deepcopy(CSV_UNITS),
        "columns": columns,
    }


def import_result(
    scenario: Any, *, source_format: str, validation: dict[str, Any] | None = None
) -> dict[str, Any]:
    report = validation if validation is not None else _validation_or_raise(scenario)
    return {
        "source_format": source_format,
        "scenario": scenario,
        "preview": scenario_preview(scenario),
        "validation": report,
        "scenario_sha256": canonical_sha256(scenario),
        "case_hash_algorithm": CASE_HASH_ALGORITHM,
        "saved": False,
    }


def import_json_scenario(document: Any, *, units: Any = None) -> dict[str, Any]:
    ensure_finite_json(document)
    if not isinstance(document, dict):
        raise ScenarioLibraryError("E_BODY", "JSON import must be a JSON object")
    # A complete scenario is accepted directly.  Otherwise use an explicit wrapper.
    if {"base", "time", "buses", "branches"}.issubset(document):
        scenario = document
        declared_units = units
    else:
        allowed = {"format", "scenario", "units"}
        unknown = sorted(set(document) - allowed)
        if unknown:
            raise ScenarioLibraryError(
                "E_IMPORT_FIELD", "JSON import wrapper contains unsupported fields",
                details={"unsupported": unknown},
            )
        if document.get("format", "json") != "json":
            raise ScenarioLibraryError("E_IMPORT_FORMAT", "JSON wrapper format must be json")
        if "scenario" not in document:
            raise ScenarioLibraryError("E_SCENARIO_REQUIRED", "scenario is required")
        scenario = document["scenario"]
        declared_units = document.get("units", units)
    validate_units(declared_units)
    report = _validation_or_raise(scenario)
    return import_result(scenario, source_format="json", validation=report)
