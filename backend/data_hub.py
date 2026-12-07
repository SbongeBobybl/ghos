"""Unified data ingress for historical training, online weather and field measurements.

The module deliberately separates *where data came from* from *how it is used*.
Every stored point carries ``source`` and ``quality`` provenance so online model
weather is never presented as a field measurement.

No third-party HTTP dependency is required; Open-Meteo is accessed with urllib.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import socket
import sqlite3
import ssl
import urllib.parse
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

from .forecast_capacity import CONVERSION_FIELDS, capacity_basis, load_profile_signature

ROOT = Path(__file__).resolve().parent.parent
from .runtime_paths import runtime_data_dir
DEFAULT_DB = runtime_data_dir() / "datahub.sqlite3"
OPEN_METEO_FORECAST = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
OPEN_METEO_HISTORICAL_FORECAST = "https://historical-forecast-api.open-meteo.com/v1/forecast"
HISTORY_SCHEMA_VERSION = "open-meteo-hourly-v3-stitched"
HISTORY_VARIABLES = (
    "temperature_2m",
    "wind_speed_10m",
    "wind_speed_100m",
    "shortwave_radiation",
    "direct_radiation",
)
MEASUREMENT_UNITS = {
    "wind_speed_ms": "m/s",
    "irradiance_wm2": "W/m²",
    "temperature_c": "°C",
    "wind_kw": "kW",
    "pv_kw": "kW",
    "load_kw": "kW",
    "battery_soc": "p.u.",
    "electrolyzer_power_kw": "kW",
    "hydrogen_storage_kg": "kg",
}
# ASCII escapes avoid source-code corruption in legacy Windows code pages.
MEASUREMENT_UNITS["irradiance_wm2"] = "W/m\u00b2"
MEASUREMENT_UNITS["temperature_c"] = "\u00b0C"
MEASUREMENT_FIELDS = tuple(MEASUREMENT_UNITS)
_SOURCE_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")

# Hard limits reject values that cannot be represented by this platform. Softer
# research-quality bounds only add a quality flag, preserving genuine extremes.
_HARD_RANGES: dict[str, tuple[float | None, float | None]] = {
    "wind_speed_ms": (0.0, 150.0),
    "irradiance_wm2": (0.0, 2000.0),
    "temperature_c": (-100.0, 100.0),
    "wind_kw": (0.0, 1.0e9),
    "pv_kw": (0.0, 1.0e9),
    "load_kw": (0.0, 1.0e9),
    "battery_soc": (0.0, 1.0),
    "electrolyzer_power_kw": (0.0, 1.0e9),
    "hydrogen_storage_kg": (0.0, 1.0e9),
}
_PLAUSIBLE_RANGES: dict[str, tuple[float, float]] = {
    "wind_speed_ms": (0.0, 75.0),
    "irradiance_wm2": (0.0, 1400.0),
    "temperature_c": (-60.0, 65.0),
}


class DataHubError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        failure_code: str | None = None,
        retryable: bool = False,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_code = failure_code
        self.retryable = bool(retryable)
        self.diagnostics = dict(diagnostics or {})

    def api_details(self) -> dict[str, Any] | None:
        if not self.failure_code and not self.diagnostics:
            return None
        return {
            **self.diagnostics,
            "failure_code": self.failure_code or "data_hub_error",
            "retryable": self.retryable,
        }


def _utc_now() -> datetime:
    """Single clock seam used by cache/freshness tests."""
    return datetime.now(timezone.utc)


def resolve_timezone(name: Any = "Asia/Shanghai") -> tzinfo:
    """Resolve IANA timezones on Windows without breaking the fixed China zone."""
    zone_name = str(name or "Asia/Shanghai").strip()
    try:
        return ZoneInfo(zone_name)
    except Exception as exc:
        # Asia/Shanghai has remained UTC+08:00 without DST since 1991. This is
        # exact for the platform's complete-day windows, not an approximation.
        if zone_name == "Asia/Shanghai":
            return timezone(timedelta(hours=8), name="Asia/Shanghai")
        raise DataHubError(
            f"IANA timezone {zone_name!r} is unavailable in this Windows runtime",
            failure_code="timezone_database_missing",
            diagnostics={
                "timezone": zone_name,
                "action": "Run scripts\\windows\\setup_runtime.bat to install tzdata, then restart the platform.",
            },
        ) from exc


DEFAULT_CONFIG: dict[str, Any] = {
    "latitude": None,
    "longitude": None,
    "timezone": "Asia/Shanghai",
    "history_window_days": 60,
    "online_provider": "open_meteo",
    "wind_speed_height_m": 100,
    "wind_cut_in_ms": 3.0,
    "wind_rated_ms": 12.0,
    "wind_cut_out_ms": 25.0,
    "pv_temp_coeff_per_c": -0.004,
    "history_cache_ttl_hours": 24.0,
    "measurement_freshness_seconds": 1800.0,
    "max_future_skew_seconds": 300.0,
}


@contextmanager
def _connect(path: str | Path = DEFAULT_DB) -> Iterator[sqlite3.Connection]:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_data_hub(path: str | Path = DEFAULT_DB) -> None:
    with _connect(path) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS measurements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                wind_speed_ms REAL,
                irradiance_wm2 REAL,
                temperature_c REAL,
                wind_kw REAL,
                pv_kw REAL,
                load_kw REAL,
                battery_soc REAL,
                electrolyzer_power_kw REAL,
                hydrogen_storage_kg REAL,
                source TEXT NOT NULL,
                quality TEXT NOT NULL,
                meta_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                UNIQUE(timestamp, source)
            )
            """
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_measurements_ts ON measurements(timestamp)")
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS weather_history_cache (
                cache_key TEXT PRIMARY KEY,
                schema_version TEXT NOT NULL,
                provider TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                timezone TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                payload_json TEXT,
                response_sha256 TEXT,
                fetched_at TEXT,
                last_attempt_at TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_weather_cache_attempt ON weather_history_cache(last_attempt_at)"
        )
        con.execute("""
            CREATE TABLE IF NOT EXISTS intraday_forecast_issues (
                scope TEXT NOT NULL,
                block_index INTEGER NOT NULL,
                issue_json TEXT NOT NULL,
                PRIMARY KEY (scope, block_index)
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS intraday_live_state (
                scope TEXT PRIMARY KEY,
                snapshot_json TEXT NOT NULL
            )
        """)
        existing = {row["key"] for row in con.execute("SELECT key FROM config")}
        now = datetime.now(timezone.utc).isoformat()
        for key, value in DEFAULT_CONFIG.items():
            if key not in existing:
                con.execute(
                    "INSERT INTO config(key,value_json,updated_at) VALUES(?,?,?)",
                    (key, json.dumps(value, ensure_ascii=False), now),
                )


def get_config(path: str | Path = DEFAULT_DB) -> dict[str, Any]:
    init_data_hub(path)
    result = dict(DEFAULT_CONFIG)
    with _connect(path) as con:
        for row in con.execute("SELECT key,value_json FROM config"):
            try:
                result[row["key"]] = json.loads(row["value_json"])
            except Exception:
                pass
    return result


def update_config(patch: dict[str, Any], path: str | Path = DEFAULT_DB) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise DataHubError("config must be an object")
    allowed = set(DEFAULT_CONFIG)
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise DataHubError(f"unsupported data config fields: {', '.join(unknown)}")
    cfg = get_config(path)
    merged = {**cfg, **patch}
    lat, lon = merged.get("latitude"), merged.get("longitude")
    if lat is not None:
        lat = float(lat)
        if not math.isfinite(lat) or not -90 <= lat <= 90:
            raise DataHubError("latitude must be in [-90, 90]")
        merged["latitude"] = lat
    if lon is not None:
        lon = float(lon)
        if not math.isfinite(lon) or not -180 <= lon <= 180:
            raise DataHubError("longitude must be in [-180, 180]")
        merged["longitude"] = lon
    days = int(merged.get("history_window_days", 60))
    if days not in {30, 60, 90, 180}:
        raise DataHubError("history_window_days must be one of 30, 60, 90, 180")
    merged["history_window_days"] = days
    height = int(merged.get("wind_speed_height_m", 100))
    if height not in {10, 100}:
        raise DataHubError("wind_speed_height_m must be 10 or 100 for Open-Meteo archive data")
    merged["wind_speed_height_m"] = height
    if str(merged.get("online_provider") or "").lower() != "open_meteo":
        raise DataHubError("online_provider currently supports only open_meteo")
    merged["online_provider"] = "open_meteo"
    # Keep the actionable Windows/tzdata diagnostic from ``resolve_timezone``.
    resolve_timezone(merged.get("timezone") or "Asia/Shanghai")
    for key in (
        "wind_cut_in_ms", "wind_rated_ms", "wind_cut_out_ms", "pv_temp_coeff_per_c",
        "history_cache_ttl_hours", "measurement_freshness_seconds", "max_future_skew_seconds",
    ):
        merged[key] = float(merged[key])
    if not (0 <= merged["wind_cut_in_ms"] < merged["wind_rated_ms"] < merged["wind_cut_out_ms"]):
        raise DataHubError("wind cut-in/rated/cut-out speeds must be increasing")
    if not 0 <= merged["history_cache_ttl_hours"] <= 24 * 30:
        raise DataHubError("history_cache_ttl_hours must be in [0, 720]")
    if not 30 <= merged["measurement_freshness_seconds"] <= 24 * 3600:
        raise DataHubError("measurement_freshness_seconds must be in [30, 86400]")
    if not 0 <= merged["max_future_skew_seconds"] <= 3600:
        raise DataHubError("max_future_skew_seconds must be in [0, 3600]")
    now = datetime.now(timezone.utc).isoformat()
    with _connect(path) as con:
        for key in allowed:
            con.execute(
                "INSERT INTO config(key,value_json,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (key, json.dumps(merged[key], ensure_ascii=False), now),
            )
    return merged


def _network_diagnostics(url: str) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(url)
    try:
        proxies = {
            key: value
            for key, value in urllib.request.getproxies().items()
            if value and str(key).lower() in {"http", "https", "all"}
        }
    except Exception:
        proxies = {}
    try:
        verify_paths = ssl.get_default_verify_paths()
        default_cafile = verify_paths.cafile
    except Exception:
        default_cafile = None
    return {
        "endpoint_host": parsed.hostname,
        "proxy_configured": bool(proxies),
        # Never return proxy URLs: they can contain usernames or passwords.
        "proxy_schemes": sorted(str(key) for key in proxies),
        "ssl_default_cafile": default_cafile,
        "ssl_default_cafile_exists": bool(default_cafile and Path(default_cafile).exists()),
    }


def _ssl_context(*, tls12_only: bool = False) -> ssl.SSLContext:
    """Combine platform trust roots with certifi, when available."""
    context = ssl.create_default_context()
    if tls12_only:
        context.maximum_version = ssl.TLSVersion.TLSv1_2
    try:
        import certifi  # type: ignore[import-not-found]

        # Add, rather than replace, the OS/Python trust roots. This keeps a
        # legitimately installed corporate interception CA usable on Windows.
        context.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass
    return context


def _network_error(url: str, exc: BaseException) -> DataHubError:
    reason: BaseException | Any = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    message = re.sub(r"(https?://)[^/@\s]+@", r"\1***@", str(reason or exc), flags=re.IGNORECASE)
    lower = message.lower()
    diagnostics = _network_diagnostics(url)
    failure_code = "network_unreachable"
    action = "Check that this computer can reach open-meteo.com over HTTPS, then retry."

    if isinstance(reason, ssl.SSLCertVerificationError) or "certificate verify failed" in lower:
        failure_code = "tls_certificate_error"
        action = (
            "Run scripts\\windows\\setup_runtime.bat to refresh certifi. If a company proxy intercepts "
            "HTTPS, install its trusted CA for Python or ask the network administrator to allow Open-Meteo."
        )
    elif isinstance(reason, ssl.SSLError) or "ssl" in lower or "tls" in lower:
        failure_code = "tls_handshake_failed"
        action = "Check the system clock, HTTPS inspection/proxy policy and TLS access to Open-Meteo."
    elif isinstance(reason, socket.gaierror) or "name or service not known" in lower or "getaddrinfo" in lower:
        failure_code = "dns_resolution_failed"
        action = "Check DNS resolution for open-meteo.com (and VPN/network DNS settings), then retry."
    elif isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in lower:
        failure_code = "network_timeout"
        action = "Check the proxy/firewall and network latency, then retry the weather synchronization."
    elif (
        isinstance(reason, PermissionError)
        or getattr(reason, "winerror", None) == 10013
        or "10013" in lower
        or "forbidden by its access permissions" in lower
    ):
        failure_code = "windows_socket_blocked"
        action = (
            "Allow the platform Python executable outbound HTTPS (TCP 443) in Windows Firewall/endpoint "
            "security, or ask the administrator to allow Open-Meteo."
        )
    elif "proxy" in lower or "tunnel connection failed" in lower:
        failure_code = "proxy_connection_failed"
        action = "Verify HTTP_PROXY/HTTPS_PROXY credentials and that the proxy allows Open-Meteo HTTPS."

    diagnostics["action"] = action
    return DataHubError(
        f"Open-Meteo HTTPS request failed ({failure_code}): {message}",
        failure_code=failure_code,
        retryable=True,
        diagnostics=diagnostics,
    )


def _json_get(url: str, params: dict[str, Any], timeout: float = 18.0) -> dict[str, Any]:
    clean = {k: v for k, v in params.items() if v is not None}
    target = f"{url}?{urllib.parse.urlencode(clean, doseq=True)}"
    req = urllib.request.Request(target, headers={"User-Agent": "HydrogenGridPlatform/25.6"})
    try:
        try:
            response = urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
        except (urllib.error.URLError, ssl.SSLError) as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            # Some HTTPS proxies end a TLS 1.3 handshake before sending a
            # certificate. Retry once on the same route with verified TLS 1.2.
            if not isinstance(reason, ssl.SSLEOFError):
                raise
            response = urllib.request.urlopen(req, timeout=timeout, context=_ssl_context(tls12_only=True))
        with response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            response_text = exc.read(2048).decode("utf-8", errors="replace")
            response_payload = json.loads(response_text)
            reason = response_payload.get("reason") if isinstance(response_payload, dict) else None
        except Exception:
            reason = None
        raise DataHubError(
            f"Open-Meteo returned HTTP {exc.code}: {reason or exc.reason}",
            failure_code="provider_http_error",
            retryable=int(exc.code) in {408, 425, 429, 500, 502, 503, 504},
            diagnostics={
                **_network_diagnostics(url),
                "http_status": int(exc.code),
                "action": "Check the coordinates/date range; for 429 or 5xx wait briefly and retry.",
            },
        ) from exc
    except (urllib.error.URLError, ssl.SSLError, socket.timeout, TimeoutError, OSError) as exc:
        raise _network_error(url, exc) from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataHubError(
            "Open-Meteo returned a non-JSON response",
            failure_code="invalid_provider_response",
            retryable=True,
            diagnostics={**_network_diagnostics(url), "action": "Retry; if this persists, check any HTTPS proxy."},
        ) from exc
    if not isinstance(payload, dict) or payload.get("error"):
        raise DataHubError(
            str(payload.get("reason") if isinstance(payload, dict) else "invalid weather response"),
            failure_code="provider_rejected_request",
            retryable=False,
            diagnostics={**_network_diagnostics(url), "action": "Verify coordinates, timezone and requested dates."},
        )
    return payload


def _renewable_caps(scenario: dict[str, Any]) -> tuple[float, float]:
    wind = pv = 0.0
    for item in scenario.get("renewables") or []:
        rated = float(item.get("rated_kw") or 0.0)
        kind = str(item.get("kind") or "").lower()
        if kind == "wind":
            wind += rated
        elif kind == "pv":
            pv += rated
    return max(0.0, wind), max(0.0, pv)


def _base_load_kw(scenario: dict[str, Any]) -> float:
    return sum(max(0.0, float(bus.get("p_load_kw") or bus.get("p_load") or 0.0)) for bus in (scenario.get("buses") or []))


def wind_power_from_speed(speed_ms: float | None, rated_kw: float, cfg: dict[str, Any]) -> float | None:
    if speed_ms is None:
        return None
    v = max(0.0, float(speed_ms))
    ci = float(cfg.get("wind_cut_in_ms", 3.0))
    vr = float(cfg.get("wind_rated_ms", 12.0))
    co = float(cfg.get("wind_cut_out_ms", 25.0))
    cap = max(0.0, float(rated_kw))
    if v < ci or v >= co or cap <= 0:
        return 0.0
    if v >= vr:
        return cap
    denom = max(1e-9, vr**3 - ci**3)
    return cap * max(0.0, min(1.0, (v**3 - ci**3) / denom))


def wind_resource_diagnostics(
    speeds_ms: list[float], powers_kw: list[float], rated_kw: float,
    cfg: dict[str, Any], height_m: int,
) -> dict[str, Any]:
    """Describe the actual input and generic curve, never rescale its power.

    The cubic model is a planning assumption, not a manufacturer-certified
    turbine curve. A low capacity factor is not evidence of a conversion bug.
    """
    cap = max(0.0, float(rated_kw))
    ci = float(cfg.get("wind_cut_in_ms", 3.0))
    vr = float(cfg.get("wind_rated_ms", 12.0))
    co = float(cfg.get("wind_cut_out_ms", 25.0))
    n = len(speeds_ms)
    power_n = len(powers_kw)
    mean_power = sum(powers_kw) / power_n if power_n else None
    return {
        "wind_speed_height_m": int(height_m),
        "wind_speed_unit": "m/s",
        "rated_capacity_kw": cap,
        "sample_hours": n,
        "wind_speed_mean_ms": sum(speeds_ms) / n if n else None,
        "wind_speed_min_ms": min(speeds_ms) if n else None,
        "wind_speed_max_ms": max(speeds_ms) if n else None,
        "below_cut_in_hours": sum(value < ci for value in speeds_ms),
        "below_cut_in_pct": 100.0 * sum(value < ci for value in speeds_ms) / n if n else None,
        "at_or_above_cut_out_hours": sum(value >= co for value in speeds_ms),
        "mean_derived_power_kw": mean_power,
        "derived_capacity_factor_pct": 100.0 * mean_power / cap if cap > 0 and mean_power is not None else None,
        "power_curve": {
            "kind": "generic_piecewise_cubic",
            "cut_in_ms": ci, "rated_ms": vr, "cut_out_ms": co,
            "formula_between_cut_in_and_rated": "P = rated_kw * (v^3 - cut_in^3) / (rated^3 - cut_in^3)",
            "manufacturer_curve_verified": False,
            "density_wake_availability_losses_modelled": False,
        },
        "semantics": "Gridded weather converted through a generic planning curve; not measured turbine generation.",
    }


def pv_power_from_weather(irradiance_wm2: float | None, temperature_c: float | None, rated_kw: float, cfg: dict[str, Any]) -> float | None:
    if irradiance_wm2 is None:
        return None
    g = max(0.0, float(irradiance_wm2))
    cap = max(0.0, float(rated_kw))
    if cap <= 0:
        return 0.0
    air = 25.0 if temperature_c is None else float(temperature_c)
    # Coarse NOCT-style cell-temperature estimate. This is explicitly marked as
    # weather-derived rather than a field DC-side measurement.
    cell = air + 0.03 * g
    gamma = float(cfg.get("pv_temp_coeff_per_c", -0.004))
    factor = max(0.0, min(1.0, (g / 1000.0) * (1.0 + gamma * (cell - 25.0))))
    return cap * factor


def _scenario_load_profile(scenario: dict[str, Any]) -> list[float]:
    periods = int((scenario.get("time") or {}).get("periods") or 24)
    mult = list((scenario.get("time") or {}).get("load_multiplier") or scenario.get("load_multiplier") or [])
    if len(mult) != periods:
        mult = [1.0] * periods
    base = _base_load_kw(scenario)
    return [max(0.0, base * float(x)) for x in mult]


def _clean_optional_number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise DataHubError("boolean is not a numeric measurement")
    number = float(value)
    if not math.isfinite(number):
        raise DataHubError("measurement contains a non-finite value")
    return number


def _parse_measurement_timestamp(raw: Any) -> datetime:
    if raw in (None, ""):
        return _utc_now()
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except Exception as exc:
        raise DataHubError("timestamp must be an ISO-8601 datetime") from exc
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise DataHubError("timestamp must include an explicit UTC offset or Z suffix")
    return ts.astimezone(timezone.utc)


def _freshness(ts: datetime, *, now: datetime, stale_after_seconds: float) -> dict[str, Any]:
    age = (now - ts).total_seconds()
    if age < -1.0:
        status = "clock_skew"
    elif age <= stale_after_seconds:
        status = "fresh"
    else:
        status = "stale"
    return {
        "status": status,
        "age_seconds": round(age, 3),
        "stale_after_seconds": float(stale_after_seconds),
        "evaluated_at": now.isoformat(),
    }


def _canonical_measurement_quality(source: str, flags: list[str], reported: str | None) -> str:
    lowered = source.lower()
    if "simulat" in lowered or (reported and "simulat" in reported.lower()):
        return "simulated_for_io_test"
    if lowered.startswith("open_meteo"):
        return reported or "weather_model_derived"
    if lowered.startswith("live_fused"):
        return reported or "mixed_modeled_and_measured"
    if lowered.startswith("field") or lowered.startswith("device"):
        if "stale_at_ingest" in flags:
            return "measured_stale"
        if flags:
            return "measured_suspect"
        return "measured_valid"
    return reported or "unverified_source"


def _measurement_source_type(source: str, quality: str = "") -> str:
    lowered = f"{source} {quality}".lower()
    if "simulat" in lowered:
        return "simulation"
    if source.lower().startswith("open_meteo_archive"):
        return "reanalysis"
    if source.lower().startswith("open_meteo") or source.lower().startswith("live_fused_online"):
        return "model_forecast"
    if source.lower().startswith("field") or source.lower().startswith("device") or "measured" in quality.lower():
        return "sensor"
    return "sensor" if source.lower().startswith("live_fused_device") else "model_forecast"


def ingest_measurement(record: dict[str, Any], path: str | Path = DEFAULT_DB) -> dict[str, Any]:
    init_data_hub(path)
    if not isinstance(record, dict):
        raise DataHubError("measurement must be an object")
    cfg = get_config(path)
    now = _utc_now()
    ts = _parse_measurement_timestamp(record.get("timestamp"))
    future_skew = (ts - now).total_seconds()
    if future_skew > float(cfg["max_future_skew_seconds"]):
        raise DataHubError(
            f"timestamp is {future_skew:.1f} s in the future; maximum allowed clock skew is "
            f"{float(cfg['max_future_skew_seconds']):.1f} s"
        )
    source = str(record.get("source") or "field_device").strip() or "field_device"
    if not _SOURCE_PATTERN.fullmatch(source):
        raise DataHubError("source must contain only letters, digits, dot, underscore, colon or hyphen (max 96 chars)")
    reported_quality = str(record.get("quality") or "").strip() or None
    fields = {
        key: _clean_optional_number(record.get(key))
        for key in MEASUREMENT_FIELDS
    }
    if all(value is None for value in fields.values()):
        raise DataHubError("measurement contains no numeric data")
    quality_flags: list[str] = []
    for key, value in fields.items():
        if value is None:
            continue
        minimum, maximum = _HARD_RANGES[key]
        if minimum is not None and value < minimum or maximum is not None and value > maximum:
            raise DataHubError(f"{key}={value:g} is outside the accepted range [{minimum}, {maximum}] {MEASUREMENT_UNITS[key]}")
        plausible = _PLAUSIBLE_RANGES.get(key)
        if plausible and not plausible[0] <= value <= plausible[1]:
            quality_flags.append(f"{key}:outside_plausible_range")
    freshness = _freshness(
        ts, now=now, stale_after_seconds=float(cfg["measurement_freshness_seconds"])
    )
    if freshness["status"] == "stale":
        quality_flags.append("stale_at_ingest")
    elif freshness["status"] == "clock_skew":
        quality_flags.append("clock_skew_within_tolerance")
    incoming_meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    try:
        if len(json.dumps(incoming_meta, ensure_ascii=False)) > 65536:
            raise DataHubError("measurement meta must not exceed 64 KiB")
    except (TypeError, ValueError) as exc:
        raise DataHubError("measurement meta must be JSON serializable") from exc
    diagnostics = incoming_meta.get("diagnostics")
    if isinstance(diagnostics, list) and any(isinstance(item, dict) and not item.get("ok") for item in diagnostics):
        quality_flags.append("partial_sensor_read")
    quality_flags = sorted(set(quality_flags))
    quality = _canonical_measurement_quality(source, quality_flags, reported_quality)
    source_type = _measurement_source_type(source, quality)
    meta = {
        **incoming_meta,
        "reported_quality": reported_quality,
        "quality_flags": quality_flags,
        "units": {key: MEASUREMENT_UNITS[key] for key, value in fields.items() if value is not None},
        "freshness_policy_seconds": float(cfg["measurement_freshness_seconds"]),
    }
    stored = {
        "timestamp": ts.isoformat(),
        **fields,
        "source": source,
        "source_type": source_type,
        "quality": quality,
        "quality_flags": quality_flags,
        "freshness": freshness,
        "received_at": now.isoformat(),
        "units": meta["units"],
        "meta": meta,
    }
    with _connect(path) as con:
        con.execute(
            """
            INSERT INTO measurements(timestamp,wind_speed_ms,irradiance_wm2,temperature_c,wind_kw,pv_kw,load_kw,battery_soc,electrolyzer_power_kw,hydrogen_storage_kg,source,quality,meta_json,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(timestamp,source) DO UPDATE SET
              wind_speed_ms=excluded.wind_speed_ms, irradiance_wm2=excluded.irradiance_wm2,
              temperature_c=excluded.temperature_c, wind_kw=excluded.wind_kw, pv_kw=excluded.pv_kw,
              load_kw=excluded.load_kw, battery_soc=excluded.battery_soc,
              electrolyzer_power_kw=excluded.electrolyzer_power_kw,
              hydrogen_storage_kg=excluded.hydrogen_storage_kg, quality=excluded.quality,
              meta_json=excluded.meta_json, created_at=excluded.created_at
            """,
            (
                stored["timestamp"], fields["wind_speed_ms"], fields["irradiance_wm2"], fields["temperature_c"],
                fields["wind_kw"], fields["pv_kw"], fields["load_kw"], fields["battery_soc"],
                fields["electrolyzer_power_kw"], fields["hydrogen_storage_kg"], source, quality,
                json.dumps(meta, ensure_ascii=False), now.isoformat(),
            ),
        )
    return stored


def ingest_gateway_measurement(
    record: dict[str, Any],
    path: str | Path = DEFAULT_DB,
    *,
    transport: str = "http_json",
    source_prefix: str = "field_http",
) -> dict[str, Any]:
    """Validate an untrusted gateway record and attach server provenance.

    A client cannot promote modeled or simulated values to ``measured`` merely by
    setting a quality string. HTTP-origin data is always namespaced as
    a server-controlled namespace and its claimed source/quality remain audit metadata.
    """
    if not isinstance(record, dict):
        raise DataHubError("measurement must be an object")
    allowed = set(MEASUREMENT_FIELDS) | {
        "timestamp", "device_id", "source", "quality", "meta",
        "wind_height_m", "radiation_interval",
    }
    unknown = sorted(set(record) - allowed)
    if unknown:
        raise DataHubError(f"unsupported measurement fields: {', '.join(unknown)}")
    device_id = str(record.get("device_id") or "").strip()
    if device_id and not _SOURCE_PATTERN.fullmatch(device_id):
        raise DataHubError("device_id must contain only letters, digits, dot, underscore, colon or hyphen")
    if not _SOURCE_PATTERN.fullmatch(source_prefix):
        raise DataHubError("invalid server-controlled source prefix")
    source = f"{source_prefix}:{device_id}" if device_id else source_prefix
    client_meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    raw_height = record.get("wind_height_m", client_meta.get("wind_height_m"))
    wind_height_m = None
    if raw_height not in (None, ""):
        wind_height_m = _clean_optional_number(raw_height)
        if wind_height_m is None or not 0.5 <= wind_height_m <= 300.0:
            raise DataHubError("wind_height_m must be in [0.5, 300] m")
    radiation_interval = str(
        record.get("radiation_interval", client_meta.get("radiation_interval") or "unspecified")
    ).strip().lower()
    if radiation_interval not in {"instantaneous", "interval_mean", "unspecified"}:
        raise DataHubError("radiation_interval must be instantaneous or interval_mean")
    environmental_only = any(record.get(key) not in (None, "") for key in ("wind_speed_ms", "irradiance_wm2", "temperature_c")) and not any(
        record.get(key) not in (None, "") for key in ("wind_kw", "pv_kw", "load_kw")
    )
    trusted = {
        key: value for key, value in record.items()
        if key in MEASUREMENT_FIELDS or key == "timestamp"
    }
    trusted.update({
        "source": source,
        "quality": "measured_environment" if environmental_only else "measured_direct_or_environment",
        "meta": {
            **client_meta,
            "transport": transport,
            "device_id": device_id or None,
            "wind_height_m": wind_height_m,
            "radiation_interval": radiation_interval,
            "claimed_source": record.get("source"),
            "claimed_quality": record.get("quality"),
        },
    })
    return ingest_measurement(trusted, path)


def ingest_http_measurement(record: dict[str, Any], path: str | Path = DEFAULT_DB) -> dict[str, Any]:
    return ingest_gateway_measurement(record, path, transport="http_json", source_prefix="field_http")


def latest_measurement(path: str | Path = DEFAULT_DB, *, source_prefix: str | None = None) -> dict[str, Any] | None:
    init_data_hub(path)
    query = "SELECT * FROM measurements"
    args: list[Any] = []
    if source_prefix:
        query += " WHERE source LIKE ?"
        args.append(f"{source_prefix}%")
    query += " ORDER BY timestamp DESC LIMIT 1"
    with _connect(path) as con:
        row = con.execute(query, args).fetchone()
    return _row_to_measurement(row) if row else None


def latest_device_measurement(path: str | Path = DEFAULT_DB) -> dict[str, Any] | None:
    init_data_hub(path)
    with _connect(path) as con:
        row = con.execute(
            """SELECT * FROM measurements
               WHERE (source LIKE 'field%' OR source LIKE 'device%')
                 AND LOWER(source) NOT LIKE '%simulat%'
                 AND LOWER(quality) NOT LIKE '%simulat%'
               ORDER BY timestamp DESC LIMIT 1"""
        ).fetchone()
    return _row_to_measurement(row) if row else None


def latest_simulation_measurement(path: str | Path = DEFAULT_DB) -> dict[str, Any] | None:
    init_data_hub(path)
    with _connect(path) as con:
        row = con.execute(
            """SELECT * FROM measurements
               WHERE LOWER(source) LIKE '%simulat%' OR LOWER(quality) LIKE '%simulat%'
               ORDER BY timestamp DESC LIMIT 1"""
        ).fetchone()
    return _row_to_measurement(row) if row else None


def list_measurements(path: str | Path = DEFAULT_DB, *, start: datetime | None = None, end: datetime | None = None, limit: int = 500) -> list[dict[str, Any]]:
    init_data_hub(path)
    clauses, args = [], []
    if start:
        clauses.append("timestamp>=?")
        args.append(start.astimezone(timezone.utc).isoformat())
    if end:
        clauses.append("timestamp<?")
        args.append(end.astimezone(timezone.utc).isoformat())
    sql = "SELECT * FROM measurements"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY timestamp ASC LIMIT ?"
    args.append(max(1, min(int(limit), 10000)))
    with _connect(path) as con:
        return [_row_to_measurement(row) for row in con.execute(sql, args)]


def _row_to_measurement(row: sqlite3.Row) -> dict[str, Any]:
    result = {key: row[key] for key in row.keys() if key not in {"id", "meta_json", "created_at"}}
    try:
        result["meta"] = json.loads(row["meta_json"] or "{}")
    except Exception:
        result["meta"] = {}
    meta = result["meta"]
    result["quality_flags"] = list(meta.get("quality_flags") or [])
    result["units"] = dict(meta.get("units") or {})
    result["received_at"] = row["created_at"]
    result["source_type"] = _measurement_source_type(str(result.get("source") or ""), str(result.get("quality") or ""))
    try:
        parsed = datetime.fromisoformat(str(result["timestamp"]).replace("Z", "+00:00")).astimezone(timezone.utc)
        result["freshness"] = _freshness(
            parsed,
            now=_utc_now(),
            stale_after_seconds=float(meta.get("freshness_policy_seconds") or DEFAULT_CONFIG["measurement_freshness_seconds"]),
        )
    except Exception:
        result["freshness"] = {"status": "invalid_timestamp"}
    return result


def _forecast_weather_fields(cfg: dict[str, Any], radiation: str) -> str:
    winds = "wind_speed_80m,wind_speed_120m" if cfg.get("wind_speed_height_m") == 100 else "wind_speed_10m"
    return f"temperature_2m,{winds},{radiation}"


def _forecast_weather_values(
    values: dict[str, Any], units: dict[str, Any], cfg: dict[str, Any], radiation: str,
) -> tuple[float, float, float]:
    def checked(name: str, reference: str) -> float:
        if _unit_key(units.get(name)) not in _EXPECTED_HISTORY_UNITS[reference]:
            raise DataHubError(f"Open-Meteo unit mismatch for {name}: {units.get(name)!r}")
        value = values.get(name)
        minimum, maximum = _HISTORY_RANGES[reference]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not minimum <= value <= maximum:
            raise DataHubError(f"Open-Meteo missing or invalid value for {name}")
        return float(value)

    if cfg.get("wind_speed_height_m") == 100:
        wind = (checked("wind_speed_80m", "wind_speed_100m") + checked("wind_speed_120m", "wind_speed_100m")) / 2.0
    else:
        wind = checked("wind_speed_10m", "wind_speed_10m")
    return wind, checked(radiation, "shortwave_radiation"), checked("temperature_2m", "temperature_2m")


def fetch_online_current(scenario: dict[str, Any], *, latitude: float, longitude: float, cfg: dict[str, Any] | None = None, path: str | Path = DEFAULT_DB) -> dict[str, Any]:
    """Fetch a verified, timestamped current-condition model point from Open-Meteo."""
    cfg = {**get_config(path), **(cfg or {})}
    radiation = "shortwave_radiation_instant"
    payload = _json_get(
        OPEN_METEO_FORECAST,
        {
            "latitude": float(latitude),
            "longitude": float(longitude),
            "current": _forecast_weather_fields(cfg, radiation),
            "wind_speed_unit": "ms",
            "timezone": cfg["timezone"],
            "timeformat": "unixtime",
        },
        timeout=10.0,
    )
    current, units = payload.get("current"), payload.get("current_units")
    if not isinstance(current, dict) or not isinstance(units, dict) or current.get("interval") != 900:
        raise DataHubError("Open-Meteo did not supply current 15-minute model data")
    stamp = current.get("time")
    now = _utc_now()
    if type(stamp) is not int or not 0 <= now.timestamp() - stamp <= 1800:
        raise DataHubError("Open-Meteo current model timestamp is missing, future, or stale", failure_code="weather_time_unusable")
    parsed = datetime.fromtimestamp(stamp, timezone.utc)
    wind_speed, irradiance, temperature = _forecast_weather_values(current, units, cfg, radiation)
    wind_cap, pv_cap = _renewable_caps(scenario)
    record = {
        "timestamp": parsed.isoformat(),
        "wind_speed_ms": wind_speed,
        "irradiance_wm2": irradiance,
        "temperature_c": temperature,
        "wind_kw": wind_power_from_speed(wind_speed, wind_cap, cfg),
        "pv_kw": pv_power_from_weather(irradiance, temperature, pv_cap, cfg),
        "load_kw": None,
        "source": "open_meteo_live_15min",
        "quality": "weather_model_15min_derived",
        "meta": {
            "status": "ok",
            "source": "open_meteo_forecast_api",
            "source_type": "model_forecast",
            "provider": "Open-Meteo",
            "endpoint": OPEN_METEO_FORECAST,
            "provider_url": OPEN_METEO_FORECAST,
            "dataset": "forecast_best_match",
            "model": "best_match",
            "fetched_at": now.isoformat(),
            "timezone": cfg["timezone"],
            "provider_units": units,
            "requested_latitude": latitude,
            "requested_longitude": longitude,
            "latitude": payload.get("latitude", latitude),
            "longitude": payload.get("longitude", longitude),
            "wind_height": "100m interpolated from 80m/120m" if cfg["wind_speed_height_m"] == 100 else "10m",
            "irradiance_basis": "instantaneous GHI",
            "temporal_resolution": "15min",
            "resolution_note": "15-minute weather may be interpolated from hourly data outside native high-resolution regions",
            "power_semantics": "wind/PV are estimated from weather variables, not field power measurements",
        },
    }
    return ingest_measurement(record, path)


def fetch_online_day_ahead_weather(
    scenario: dict[str, Any], *, latitude: float, longitude: float, day: date, cfg: dict[str, Any],
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Apply the forecast provider's radiation to the hour it actually covers."""
    tz_name = cfg["timezone"]
    tz = resolve_timezone(tz_name)
    radiation = "shortwave_radiation"
    fields = _forecast_weather_fields(cfg, radiation).split(",")
    # For a dispatch hour starting at 12:00 the GHI sample ending at 13:00
    # represents the correct energy interval. The last hour needs next midnight.
    payload = _json_get(OPEN_METEO_FORECAST, {
        "latitude": latitude, "longitude": longitude, "timezone": tz_name,
        "start_date": day.isoformat(), "end_date": (day + timedelta(days=1)).isoformat(),
        "hourly": ",".join(fields), "wind_speed_unit": "ms", "timeformat": "unixtime",
    }, timeout=10.0)
    hourly, units = payload.get("hourly"), payload.get("hourly_units")
    if not isinstance(hourly, dict) or not isinstance(units, dict):
        raise DataHubError("Open-Meteo response is missing hourly model data or units")
    times = hourly.get("time")
    if (
        not isinstance(times, list) or any(type(value) is not int for value in times)
        or len(set(times)) != len(times)
        or any(not isinstance(hourly.get(field), list) or len(hourly[field]) != len(times) for field in fields)
    ):
        raise DataHubError("Open-Meteo hourly time and power inputs are misaligned")
    indices = {stamp: index for index, stamp in enumerate(times)}
    start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    if end.timestamp() - start.timestamp() != 24 * 3600:
        raise DataHubError("The selected local day does not have 24 dispatch hours")
    wind_cap, pv_cap = _renewable_caps(scenario)
    power: dict[str, list[float]] = {"wind": [], "pv": []}
    for hour in range(24):
        stamp = int(start.timestamp()) + hour * 3600
        left, right = indices.get(stamp), indices.get(stamp + 3600)
        if left is None or right is None:
            raise DataHubError(f"Open-Meteo is missing local dispatch hour {hour:02d}:00 or its radiation interval end")
        values = {field: hourly[field][right if field == radiation else left] for field in fields}
        wind, ghi, temp = _forecast_weather_values(values, units, cfg, radiation)
        power["wind"].append(wind_power_from_speed(wind, wind_cap, cfg))
        power["pv"].append(pv_power_from_weather(ghi, temp, pv_cap, cfg))
    return power, {
        "status": "ok", "source_type": "model_forecast", "provider": "Open-Meteo",
        "provider_url": OPEN_METEO_FORECAST, "target_date": day.isoformat(), "timezone": tz_name,
        "fetched_at": _utc_now().isoformat(), "response_sha256": _canonical_payload_hash(payload),
        "latitude": latitude, "longitude": longitude,
        "grid_latitude": payload.get("latitude"), "grid_longitude": payload.get("longitude"),
        "irradiance_basis": "GHI interval [hour, hour+1), provided at interval end",
        "wind_height": "100m interpolated from 80m/120m" if cfg["wind_speed_height_m"] == 100 else "10m",
    }


def fetch_online_intraday_weather(
    scenario: dict[str, Any], *, cfg: dict[str, Any], start: datetime, count: int,
) -> tuple[dict[str, dict[int, float]], dict[str, Any]]:
    """Read an as-of-now model forecast without creating observation records."""
    radiation = "shortwave_radiation"
    fields = _forecast_weather_fields(cfg, radiation).split(",")
    start_utc = start.astimezone(timezone.utc)
    from_utc = start_utc - timedelta(hours=2)
    through_utc = start_utc + timedelta(minutes=15 * count)
    payload = _json_get(OPEN_METEO_FORECAST, {
        "latitude": cfg["latitude"], "longitude": cfg["longitude"], "timezone": "UTC",
        "start_minutely_15": from_utc.strftime("%Y-%m-%dT%H:%M"),
        "end_minutely_15": through_utc.strftime("%Y-%m-%dT%H:%M"),
        "minutely_15": ",".join(fields),
        "wind_speed_unit": "ms", "timeformat": "unixtime",
    }, timeout=10.0)
    rows, units = payload.get("minutely_15"), payload.get("minutely_15_units")
    if not isinstance(rows, dict) or not isinstance(units, dict):
        raise DataHubError("Open-Meteo did not return quarter-hour forecast fields and units")
    times = rows.get("time")
    if not isinstance(times, list) or any(type(stamp) is not int for stamp in times) \
            or len(set(times)) != len(times) or any(
                not isinstance(rows.get(field), list) or len(rows[field]) != len(times) for field in fields
            ):
        raise DataHubError("Open-Meteo quarter-hour forecasts have inconsistent timestamps or values")
    by_time = {stamp: index for index, stamp in enumerate(times)}
    wind_cap, pv_cap = _renewable_caps(scenario)
    power: dict[str, dict[int, float]] = {"wind_kw": {}, "pv_kw": {}}
    start_index = start.hour * 4 + start.minute // 15
    epoch = int(start_utc.timestamp())
    for offset in range(-min(start_index, 8), count):
        stamp = epoch + offset * 900
        left, right = by_time.get(stamp), by_time.get(stamp + 900)
        if left is None or right is None:
            if offset < 0:
                continue
            raise DataHubError("Open-Meteo quarter-hour forecast does not cover the requested horizon")
        values = {field: rows[field][right if field == radiation else left] for field in fields}
        try:
            wind, ghi, temp = _forecast_weather_values(values, units, cfg, radiation)
        except DataHubError:
            if offset < 0:
                continue
            raise
        power["wind_kw"][start_index + offset] = wind_power_from_speed(wind, wind_cap, cfg)
        power["pv_kw"][start_index + offset] = pv_power_from_weather(ghi, temp, pv_cap, cfg)
    return power, {
        "provider": "Open-Meteo", "source_type": "model_forecast",
        "fetched_at": _utc_now().isoformat(), "response_sha256": _canonical_payload_hash(payload),
        "irradiance_basis": "mean over each following dispatch quarter, reported at interval end",
        "resolution_note": "15-minute model values may be interpolated by the provider",
    }


def intraday_forecast_issues(path: str | Path, scope: str, through_block: int) -> list[dict[str, Any]]:
    with _connect(path) as con:
        rows = con.execute(
            "SELECT issue_json FROM intraday_forecast_issues WHERE scope=? AND block_index<=? ORDER BY block_index",
            (scope, through_block),
        ).fetchall()
    return [json.loads(row["issue_json"]) for row in rows]


def save_intraday_forecast_issue(path: str | Path, scope: str, block: int, issue: dict[str, Any]) -> None:
    with _connect(path) as con:
        con.execute(
            "INSERT INTO intraday_forecast_issues VALUES (?,?,?) ON CONFLICT(scope,block_index) DO NOTHING",
            (scope, block, json.dumps(issue, allow_nan=False)),
        )


def live_dispatch_snapshot(path: str | Path, scope: str) -> dict[str, Any] | None:
    with _connect(path) as con:
        row = con.execute("SELECT snapshot_json FROM intraday_live_state WHERE scope=?", (scope,)).fetchone()
    return json.loads(row["snapshot_json"]) if row else None


def save_live_dispatch_snapshot(path: str | Path, scope: str, snapshot: dict[str, Any]) -> None:
    with _connect(path) as con:
        con.execute(
            """INSERT INTO intraday_live_state VALUES (?,?)
               ON CONFLICT(scope) DO UPDATE SET snapshot_json=excluded.snapshot_json""",
            (scope, json.dumps(snapshot, allow_nan=False)),
        )


def _load_history_rows(load_history: Any) -> list[list[float]]:
    if not isinstance(load_history, list):
        return []
    good = []
    for row in load_history:
        if isinstance(row, list) and len(row) == 24:
            try:
                values = [float(x) for x in row]
            except Exception:
                continue
            if all(math.isfinite(x) and x >= 0 for x in values):
                good.append(values)
    return good


def _history_cache_key(latitude: float, longitude: float, tz_name: str, start_date: date, end_date: date) -> str:
    descriptor = {
        "schema": HISTORY_SCHEMA_VERSION,
        "provider": "open_meteo_archive_with_official_recent_fallbacks",
        "latitude": float(latitude),
        "longitude": float(longitude),
        "timezone": tz_name,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "variables": HISTORY_VARIABLES,
        "wind_speed_unit": "ms",
    }
    raw = json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _expected_hour_labels(start_date: date, end_date: date) -> list[str]:
    day_count = (end_date - start_date).days + 1
    if day_count <= 0:
        raise DataHubError("history start_date must not be after end_date")
    return [
        f"{(start_date + timedelta(days=day_offset)).isoformat()}T{hour:02d}:00"
        for day_offset in range(day_count)
        for hour in range(24)
    ]


def _unit_key(value: Any) -> str:
    return (
        str(value or "").strip().lower().replace(" ", "")
        .replace("²", "2").replace("−", "-").replace("^", "")
    )


_EXPECTED_HISTORY_UNITS = {
    "temperature_2m": {"°c", "c", "degc"},
    "wind_speed_10m": {"m/s", "ms-1", "m/s-1"},
    "wind_speed_100m": {"m/s", "ms-1", "m/s-1"},
    "wind_speed_80m": {"m/s", "ms-1", "m/s-1"},
    "wind_speed_120m": {"m/s", "ms-1", "m/s-1"},
    "shortwave_radiation": {"w/m2", "wm-2"},
    "direct_radiation": {"w/m2", "wm-2"},
}
_HISTORY_RANGES = {
    "temperature_2m": (-100.0, 100.0),
    "wind_speed_10m": (0.0, 150.0),
    "wind_speed_100m": (0.0, 150.0),
    "wind_speed_80m": (0.0, 150.0),
    "wind_speed_120m": (0.0, 150.0),
    "shortwave_radiation": (0.0, 2000.0),
    "direct_radiation": (0.0, 2000.0),
}


def _canonical_payload_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _extract_provider_points(
    payload: dict[str, Any],
    *,
    requested_times: list[str],
    tz_name: str,
) -> dict[str, Any]:
    """Return only complete, finite, SI-unit physical hours from a response."""
    if not isinstance(payload, dict) or payload.get("error"):
        raise DataHubError("Open-Meteo response is not a successful JSON object")
    response_timezone = str(payload.get("timezone") or "")
    if response_timezone != tz_name:
        raise DataHubError(
            f"Open-Meteo returned timezone {response_timezone or '<missing>'}; expected {tz_name}",
            failure_code="provider_timezone_mismatch",
        )
    hourly = payload.get("hourly")
    units = payload.get("hourly_units")
    if not isinstance(hourly, dict) or not isinstance(units, dict):
        raise DataHubError("Open-Meteo response is missing hourly data or hourly_units")
    raw_times = hourly.get("time")
    if not isinstance(raw_times, list):
        raise DataHubError("Open-Meteo response has no hourly time array")
    response_times = [str(value) for value in raw_times]
    if len(set(response_times)) != len(response_times):
        raise DataHubError("Open-Meteo response contains duplicate hourly timestamps")

    interpolate_wind = "wind_speed_100m" not in hourly and {"wind_speed_80m", "wind_speed_120m"} <= hourly.keys()
    variables = list(HISTORY_VARIABLES)
    if interpolate_wind:
        variables.remove("wind_speed_100m")
        variables.extend(("wind_speed_80m", "wind_speed_120m"))
    columns: dict[str, list[Any]] = {}
    for variable in variables:
        unit = _unit_key(units.get(variable))
        if unit not in _EXPECTED_HISTORY_UNITS[variable]:
            raise DataHubError(f"Open-Meteo unit mismatch for {variable}: {units.get(variable)!r}")
        values = hourly.get(variable)
        if not isinstance(values, list) or len(values) != len(response_times):
            got = len(values) if isinstance(values, list) else 0
            raise DataHubError(
                f"Open-Meteo {variable} contains {got} values for {len(response_times)} timestamps"
            )
        columns[variable] = values

    requested = set(requested_times)
    complete: dict[str, dict[str, float]] = {}
    invalid: dict[str, str] = {}
    for index, timestamp in enumerate(response_times):
        if timestamp not in requested:
            continue
        point: dict[str, float] = {}
        for variable in variables:
            value = columns[variable][index]
            if value is None or isinstance(value, bool):
                invalid[timestamp] = f"{variable}:missing_or_non_numeric"
                break
            try:
                number = float(value)
            except (TypeError, ValueError):
                invalid[timestamp] = f"{variable}:missing_or_non_numeric"
                break
            minimum, maximum = _HISTORY_RANGES[variable]
            if not math.isfinite(number) or not minimum <= number <= maximum:
                invalid[timestamp] = f"{variable}:outside_physical_bounds"
                break
            point[variable] = number
        if len(point) == len(variables):
            if interpolate_wind:
                point["wind_speed_100m"] = (point.pop("wind_speed_80m") + point.pop("wind_speed_120m")) / 2.0
            complete[timestamp] = point

    return {
        "points": complete,
        "invalid": invalid,
        "units": {variable: str(units["wind_speed_80m" if interpolate_wind and variable == "wind_speed_100m" else variable])
                  for variable in HISTORY_VARIABLES},
        "wind_100m_basis": "interpolated_80m_120m" if interpolate_wind else "provider_100m",
        "response_timezone": response_timezone,
        "utc_offset_seconds": payload.get("utc_offset_seconds"),
        "resolved_location": {
            "latitude": payload.get("latitude"),
            "longitude": payload.get("longitude"),
            "elevation_m": payload.get("elevation"),
        },
        "response_sha256": _canonical_payload_hash(payload),
    }


def _validate_archive_payload(
    payload: dict[str, Any], *, start_date: date, end_date: date, tz_name: str
) -> dict[str, Any]:
    """Reject partial/misaligned responses instead of silently turning gaps into zero."""
    if not isinstance(payload, dict) or payload.get("error"):
        raise DataHubError("Open-Meteo archive response is not a successful JSON object")
    response_timezone = str(payload.get("timezone") or "")
    if response_timezone != tz_name:
        raise DataHubError(
            f"Open-Meteo returned timezone {response_timezone or '<missing>'}; expected {tz_name}"
        )
    hourly = payload.get("hourly")
    units = payload.get("hourly_units")
    if not isinstance(hourly, dict) or not isinstance(units, dict):
        raise DataHubError("Open-Meteo archive response is missing hourly data or hourly_units")
    expected_times = _expected_hour_labels(start_date, end_date)
    times = hourly.get("time")
    if not isinstance(times, list) or [str(value) for value in times] != expected_times:
        got = len(times) if isinstance(times, list) else 0
        raise DataHubError(
            f"Open-Meteo archive timestamps are incomplete or misaligned: got {got}, expected {len(expected_times)} exact local-hour labels"
        )
    columns: dict[str, list[float]] = {}
    for variable in HISTORY_VARIABLES:
        unit = _unit_key(units.get(variable))
        if unit not in _EXPECTED_HISTORY_UNITS[variable]:
            raise DataHubError(
                f"Open-Meteo unit mismatch for {variable}: {units.get(variable)!r}"
            )
        values = hourly.get(variable)
        if not isinstance(values, list) or len(values) != len(expected_times):
            got = len(values) if isinstance(values, list) else 0
            raise DataHubError(
                f"Open-Meteo {variable} contains {got} values; expected {len(expected_times)}"
            )
        cleaned: list[float] = []
        minimum, maximum = _HISTORY_RANGES[variable]
        for index, value in enumerate(values):
            if value is None or isinstance(value, bool):
                raise DataHubError(f"Open-Meteo {variable} has a missing/non-numeric value at {expected_times[index]}")
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise DataHubError(f"Open-Meteo {variable} has a non-numeric value at {expected_times[index]}") from exc
            if not math.isfinite(number) or not minimum <= number <= maximum:
                raise DataHubError(
                    f"Open-Meteo {variable}={number!r} is outside [{minimum}, {maximum}] at {expected_times[index]}"
                )
            cleaned.append(number)
        columns[variable] = cleaned
    raw_provenance = payload.get("_point_provenance")
    if raw_provenance is None:
        raw_provenance = [
            {
                "provider": "Open-Meteo Historical Weather API",
                "provider_url": OPEN_METEO_ARCHIVE,
                "dataset": "archive_best_match",
                "source_type": "reanalysis",
                "model": "best_match",
            }
            for _ in expected_times
        ]
    if not isinstance(raw_provenance, list) or len(raw_provenance) != len(expected_times):
        raise DataHubError("Open-Meteo cached provenance is missing or misaligned")
    point_provenance: list[dict[str, Any]] = []
    for index, item in enumerate(raw_provenance):
        if not isinstance(item, dict):
            raise DataHubError(f"Open-Meteo provenance is invalid at {expected_times[index]}")
        source_type = str(item.get("source_type") or "")
        if source_type not in {"reanalysis", "model_forecast"}:
            raise DataHubError(f"Open-Meteo provenance source_type is invalid at {expected_times[index]}")
        if not item.get("provider") or not item.get("provider_url") or not item.get("dataset"):
            raise DataHubError(f"Open-Meteo provenance is incomplete at {expected_times[index]}")
        point_provenance.append(dict(item))
    datasets_used = list(dict.fromkeys(str(item["dataset"]) for item in point_provenance))
    source_types = list(dict.fromkeys(str(item["source_type"]) for item in point_provenance))
    return {
        "times": expected_times,
        "columns": columns,
        "units": {variable: str(units[variable]) for variable in HISTORY_VARIABLES},
        "requested_timezone": tz_name,
        "response_timezone": response_timezone,
        "utc_offset_seconds": payload.get("utc_offset_seconds"),
        "requested_date_range": {"start": start_date.isoformat(), "end": end_date.isoformat()},
        "resolved_location": {
            "latitude": payload.get("latitude"),
            "longitude": payload.get("longitude"),
            "elevation_m": payload.get("elevation"),
        },
        "model": str(payload.get("_model") or "best_match"),
        "point_provenance": point_provenance,
        "provider_responses": payload.get("_provider_responses") if isinstance(payload.get("_provider_responses"), list) else [],
        "datasets_used": datasets_used,
        "source_types": source_types,
        "is_stitched": len(datasets_used) > 1,
    }


def _load_cached_archive(
    row: sqlite3.Row | None, *, start_date: date, end_date: date, tz_name: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if (
        row is None
        or row["schema_version"] != HISTORY_SCHEMA_VERSION
        or not row["payload_json"]
        or not row["fetched_at"]
    ):
        return None
    try:
        payload = json.loads(row["payload_json"])
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        actual_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if not row["response_sha256"] or actual_hash != row["response_sha256"]:
            return None
        normalized = _validate_archive_payload(
            payload, start_date=start_date, end_date=end_date, tz_name=tz_name
        )
        fetched_at = datetime.fromisoformat(str(row["fetched_at"]).replace("Z", "+00:00")).astimezone(timezone.utc)
    except Exception:
        return None
    return normalized, {
        "fetched_at": fetched_at.isoformat(),
        "response_sha256": row["response_sha256"],
    }


def _history_source_name(datasets: list[str], *, cached: bool = False) -> str:
    if datasets == ["archive_best_match"]:
        base = "open_meteo_archive"
    elif datasets == ["historical_forecast_best_match"]:
        base = "open_meteo_historical_forecast"
    elif datasets == ["forecast_past_days_best_match"]:
        base = "open_meteo_forecast_history"
    elif datasets:
        base = "open_meteo_stitched"
    else:
        base = "open_meteo_official_api_attempt"
    return f"{base}_cache" if cached and datasets else base


_OPEN_METEO_HISTORY_SOURCES = (
    {
        "provider": "Open-Meteo Historical Weather API",
        "endpoint": OPEN_METEO_ARCHIVE,
        "dataset": "archive_best_match",
        "source_type": "reanalysis",
    },
    {
        "provider": "Open-Meteo Historical Forecast API",
        "endpoint": OPEN_METEO_HISTORICAL_FORECAST,
        "dataset": "historical_forecast_best_match",
        "source_type": "model_forecast",
    },
    {
        "provider": "Open-Meteo Forecast API",
        "endpoint": OPEN_METEO_FORECAST,
        "dataset": "forecast_past_days_best_match",
        "source_type": "model_forecast",
    },
)


def _fetch_stitched_history_payload(
    *,
    latitude: float,
    longitude: float,
    start_date: date,
    end_date: date,
    tz_name: str,
) -> dict[str, Any]:
    """Fetch Archive first, then fill only genuine missing hours via official APIs."""
    expected_times = _expected_hour_labels(start_date, end_date)
    values: dict[str, dict[str, float]] = {}
    provenance: dict[str, dict[str, Any]] = {}
    attempts: list[dict[str, Any]] = []
    final_units: dict[str, str] | None = None
    resolved_location: dict[str, Any] | None = None
    utc_offset_seconds: Any = None

    for source in _OPEN_METEO_HISTORY_SOURCES:
        missing = [timestamp for timestamp in expected_times if timestamp not in values]
        if not missing:
            break
        request_start = missing[0][:10]
        request_end = missing[-1][:10]
        variables = HISTORY_VARIABLES if source["source_type"] == "reanalysis" else (
            tuple(name for name in HISTORY_VARIABLES if name != "wind_speed_100m")
            + ("wind_speed_80m", "wind_speed_120m")
        )
        params = {
            "latitude": float(latitude),
            "longitude": float(longitude),
            "start_date": request_start,
            "end_date": request_end,
            "hourly": ",".join(variables),
            "wind_speed_unit": "ms",
            "temperature_unit": "celsius",
            "models": "best_match",
            "timezone": tz_name,
        }
        attempt: dict[str, Any] = {
            "provider": source["provider"],
            "provider_url": source["endpoint"],
            "dataset": source["dataset"],
            "source_type": source["source_type"],
            "model": "best_match",
            "requested_start_date": request_start,
            "requested_end_date": request_end,
            "requested_missing_points": len(missing),
        }
        try:
            payload = _json_get(str(source["endpoint"]), params, timeout=24.0)
            extracted = _extract_provider_points(
                payload, requested_times=missing, tz_name=tz_name
            )
        except DataHubError as exc:
            attempt.update({
                "status": "error",
                "filled_points": 0,
                "error": str(exc),
                "error_details": exc.api_details(),
                "attempted_at": _utc_now().isoformat(),
            })
            attempts.append(attempt)
            continue

        fetched_at = _utc_now().isoformat()
        filled = 0
        for timestamp in missing:
            point = extracted["points"].get(timestamp)
            if point is None:
                continue
            values[timestamp] = point
            provenance[timestamp] = {
                "provider": source["provider"],
                "provider_url": source["endpoint"],
                "dataset": source["dataset"],
                "source_type": source["source_type"],
                "model": "best_match",
                "fetched_at": fetched_at,
                "wind_100m_basis": extracted["wind_100m_basis"],
            }
            filled += 1
        if final_units is None and filled:
            final_units = extracted["units"]
        if resolved_location is None and filled:
            resolved_location = extracted["resolved_location"]
            utc_offset_seconds = extracted["utc_offset_seconds"]
        remaining = len(missing) - filled
        attempt.update({
            "status": "complete" if remaining == 0 else "partial",
            "filled_points": filled,
            "invalid_points": len(extracted["invalid"]),
            "invalid_examples": [
                {"timestamp": key, "reason": value}
                for key, value in list(extracted["invalid"].items())[:5]
            ],
            "remaining_points": remaining,
            "response_sha256": extracted["response_sha256"],
            "grid_lat": extracted["resolved_location"].get("latitude"),
            "grid_lon": extracted["resolved_location"].get("longitude"),
            "attempted_at": fetched_at,
        })
        attempts.append(attempt)

    missing = [timestamp for timestamp in expected_times if timestamp not in values]
    if missing:
        error_attempts = [attempt for attempt in attempts if attempt.get("status") == "error"]
        action = (
            "Check Windows Firewall/DNS/proxy/CA settings and retry. Open-Meteo returned no "
            "complete physical value for every required hour."
        )
        if error_attempts:
            details = error_attempts[-1].get("error_details")
            if isinstance(details, dict) and details.get("action"):
                action = str(details["action"])
        raise DataHubError(
            f"Open-Meteo official endpoints supplied {len(values)} of {len(expected_times)} required hours; "
            f"{len(missing)} remain missing (first: {missing[0]})",
            failure_code="history_window_incomplete",
            retryable=True,
            diagnostics={
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "expected_points": len(expected_times),
                "received_points": len(values),
                "missing_points": len(missing),
                "missing_examples": missing[:8],
                "provider_attempts": attempts,
                "action": action,
            },
        )

    assert final_units is not None and resolved_location is not None
    point_provenance = [provenance[timestamp] for timestamp in expected_times]
    return {
        "latitude": resolved_location.get("latitude"),
        "longitude": resolved_location.get("longitude"),
        "elevation": resolved_location.get("elevation_m"),
        "timezone": tz_name,
        "utc_offset_seconds": utc_offset_seconds,
        "hourly_units": final_units,
        "hourly": {
            "time": expected_times,
            **{
                variable: [values[timestamp][variable] for timestamp in expected_times]
                for variable in HISTORY_VARIABLES
            },
        },
        "_model": "best_match",
        "_point_provenance": point_provenance,
        "_provider_responses": attempts,
        "_datasets_used": list(dict.fromkeys(item["dataset"] for item in point_provenance)),
        "_source_types": list(dict.fromkeys(item["source_type"] for item in point_provenance)),
    }


def _fetch_archive_weather(
    *,
    latitude: float,
    longitude: float,
    start_date: date,
    end_date: date,
    tz_name: str,
    path: str | Path,
    cache_ttl_hours: float,
    force_refresh: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    init_data_hub(path)
    cache_key = _history_cache_key(latitude, longitude, tz_name, start_date, end_date)
    with _connect(path) as con:
        row = con.execute(
            "SELECT * FROM weather_history_cache WHERE cache_key=?", (cache_key,)
        ).fetchone()
    cached = _load_cached_archive(row, start_date=start_date, end_date=end_date, tz_name=tz_name)
    now = _utc_now()
    if cached is not None:
        normalized, cache_info = cached
        fetched_at = datetime.fromisoformat(cache_info["fetched_at"]).astimezone(timezone.utc)
        age_seconds = max(0.0, (now - fetched_at).total_seconds())
        if not force_refresh and age_seconds <= cache_ttl_hours * 3600.0:
            prior_failure = row is not None and row["status"] == "degraded_cached"
            return normalized, {
                "status": "degraded_cached" if prior_failure else "ok_cached",
                "source": _history_source_name(normalized.get("datasets_used", []), cached=True),
                "provider": "Open-Meteo official APIs",
                "endpoint": OPEN_METEO_ARCHIVE,
                "fetched_at": cache_info["fetched_at"],
                "last_attempt_at": row["last_attempt_at"] if row is not None else cache_info["fetched_at"],
                "response_sha256": cache_info["response_sha256"],
                "error": row["error"] if prior_failure else None,
                "provider_attempts": normalized.get("provider_responses", []),
                "cache": {"hit": True, "stale": prior_failure, "key": cache_key, "age_seconds": age_seconds},
            }

    attempt_at = now.isoformat()
    try:
        payload = _fetch_stitched_history_payload(
            latitude=latitude,
            longitude=longitude,
            start_date=start_date,
            end_date=end_date,
            tz_name=tz_name,
        )
        normalized = _validate_archive_payload(
            payload, start_date=start_date, end_date=end_date, tz_name=tz_name
        )
    except DataHubError as exc:
        error = str(exc)
        with _connect(path) as con:
            if row is not None:
                if cached is not None:
                    con.execute(
                        "UPDATE weather_history_cache SET last_attempt_at=?, status=?, error=? WHERE cache_key=?",
                        (attempt_at, "degraded_cached", error, cache_key),
                    )
                else:
                    con.execute(
                        """UPDATE weather_history_cache SET payload_json=NULL, response_sha256=NULL,
                           fetched_at=NULL, last_attempt_at=?, status='error', error=? WHERE cache_key=?""",
                        (attempt_at, error, cache_key),
                    )
            else:
                con.execute(
                    """INSERT INTO weather_history_cache
                       (cache_key,schema_version,provider,endpoint,latitude,longitude,timezone,start_date,end_date,
                        payload_json,response_sha256,fetched_at,last_attempt_at,status,error)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        cache_key, HISTORY_SCHEMA_VERSION, "Open-Meteo official APIs", OPEN_METEO_ARCHIVE,
                        float(latitude), float(longitude), tz_name, start_date.isoformat(), end_date.isoformat(),
                        None, None, None, attempt_at, "error", error,
                    ),
                )
        if cached is None:
            raise DataHubError(
                f"historical weather sync failed and no validated cache is available: {error}",
                failure_code="history_sync_unavailable",
                retryable=exc.retryable,
                diagnostics={
                    "cause_code": exc.failure_code,
                    **exc.diagnostics,
                    "cache": {
                        "database_path": str(Path(path).resolve()),
                        "key": cache_key,
                        "validated_payload_available": False,
                    },
                },
            ) from exc
        normalized, cache_info = cached
        fetched_at = datetime.fromisoformat(cache_info["fetched_at"]).astimezone(timezone.utc)
        return normalized, {
            "status": "degraded_cached",
            "source": _history_source_name(normalized.get("datasets_used", []), cached=True),
            "provider": "Open-Meteo official APIs",
            "endpoint": OPEN_METEO_ARCHIVE,
            "fetched_at": cache_info["fetched_at"],
            "last_attempt_at": attempt_at,
            "response_sha256": cache_info["response_sha256"],
            "error": error,
            "error_details": exc.api_details(),
            "provider_attempts": normalized.get("provider_responses", []),
            "cache": {
                "hit": True,
                "stale": True,
                "key": cache_key,
                "age_seconds": max(0.0, (now - fetched_at).total_seconds()),
            },
        }

    raw_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    response_sha256 = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()
    fetched_at = _utc_now().isoformat()
    with _connect(path) as con:
        con.execute(
            """INSERT INTO weather_history_cache
               (cache_key,schema_version,provider,endpoint,latitude,longitude,timezone,start_date,end_date,
                payload_json,response_sha256,fetched_at,last_attempt_at,status,error)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET
                 schema_version=excluded.schema_version, provider=excluded.provider, endpoint=excluded.endpoint,
                 latitude=excluded.latitude, longitude=excluded.longitude, timezone=excluded.timezone,
                 start_date=excluded.start_date, end_date=excluded.end_date, payload_json=excluded.payload_json,
                 response_sha256=excluded.response_sha256, fetched_at=excluded.fetched_at,
                 last_attempt_at=excluded.last_attempt_at, status=excluded.status, error=NULL""",
            (
                cache_key, HISTORY_SCHEMA_VERSION, "Open-Meteo official APIs", OPEN_METEO_ARCHIVE,
                float(latitude), float(longitude), tz_name, start_date.isoformat(), end_date.isoformat(),
                raw_json, response_sha256, fetched_at, attempt_at, "ok", None,
            ),
        )
    return normalized, {
        "status": "ok_live",
        "source": _history_source_name(normalized.get("datasets_used", [])),
        "provider": "Open-Meteo official APIs",
        "endpoint": OPEN_METEO_ARCHIVE,
        "fetched_at": fetched_at,
        "last_attempt_at": attempt_at,
        "response_sha256": response_sha256,
        "provider_attempts": normalized.get("provider_responses", []),
        "cache": {"hit": False, "stale": False, "key": cache_key, "age_seconds": 0.0},
    }


def build_online_history(
    scenario: dict[str, Any],
    *,
    latitude: float,
    longitude: float,
    days: int = 60,
    load_history: Any = None,
    cfg: dict[str, Any] | None = None,
    path: str | Path = DEFAULT_DB,
    force_refresh: bool = False,
) -> dict[str, Any]:
    cfg = {**get_config(path), **(cfg or {})}
    days = int(days)
    if days not in {30, 60, 90, 180}:
        raise DataHubError("training window must be 30, 60, 90 or 180 days")
    tz = resolve_timezone(cfg.get("timezone") or "Asia/Shanghai")
    local_today = _utc_now().astimezone(tz).date()
    end_date = local_today - timedelta(days=1)
    start_date = end_date - timedelta(days=days - 1)
    normalized, retrieval = _fetch_archive_weather(
        latitude=float(latitude),
        longitude=float(longitude),
        start_date=start_date,
        end_date=end_date,
        tz_name=str(cfg.get("timezone") or "Asia/Shanghai"),
        path=path,
        cache_ttl_hours=float(cfg.get("history_cache_ttl_hours", 24.0)),
        force_refresh=bool(force_refresh),
    )
    times = normalized["times"]
    columns = normalized["columns"]
    wind100 = columns["wind_speed_100m"]
    wind10 = columns["wind_speed_10m"]
    radiation = columns["shortwave_radiation"]
    direct_radiation = columns["direct_radiation"]
    temp = columns["temperature_2m"]
    n = len(times)
    if n != days * 24:
        raise DataHubError(f"validated archive contains {n} hours; expected exactly {days * 24}")
    wind_cap, pv_cap = _renewable_caps(scenario)
    load_rows = _load_history_rows(load_history)
    scenario_profile = _scenario_load_profile(scenario)
    groups: dict[str, dict[str, list[float]]] = {}
    weather_groups: dict[str, dict[str, list[float]]] = {}
    provenance_groups: dict[str, list[dict[str, Any]]] = {}
    selected_height = 100 if int(cfg.get("wind_speed_height_m", 100)) == 100 else 10
    for i in range(n):
        key = str(times[i])[:10]
        speed = wind100[i] if selected_height == 100 else wind10[i]
        g = radiation[i]
        t = temp[i]
        groups.setdefault(key, {"wind": [], "pv": []})
        weather_groups.setdefault(key, {
            "wind_speed_ms": [], "wind_speed_10m_ms": [], "wind_speed_100m_ms": [],
            "irradiance_wm2": [], "shortwave_radiation_wm2": [],
            "direct_radiation_wm2": [], "temperature_c": [],
        })
        provenance_groups.setdefault(key, []).append(dict(normalized["point_provenance"][i]))
        wind_power = wind_power_from_speed(speed, wind_cap, cfg)
        pv_power = pv_power_from_weather(g, t, pv_cap, cfg)
        if pv_power is not None:
            pv_power = min(pv_cap, pv_power)
        if wind_power is None or pv_power is None:
            raise DataHubError(f"cannot derive wind/PV power for validated weather hour {times[i]}")
        groups[key]["wind"].append(float(wind_power))
        groups[key]["pv"].append(float(pv_power))
        weather_groups[key]["wind_speed_ms"].append(float(speed))
        weather_groups[key]["wind_speed_10m_ms"].append(float(wind10[i]))
        weather_groups[key]["wind_speed_100m_ms"].append(float(wind100[i]))
        weather_groups[key]["irradiance_wm2"].append(float(g))
        weather_groups[key]["shortwave_radiation_wm2"].append(float(g))
        weather_groups[key]["direct_radiation_wm2"].append(float(direct_radiation[i]))
        weather_groups[key]["temperature_c"].append(float(t))
    valid_dates = [key for key in sorted(groups) if len(groups[key]["wind"]) == 24 and len(groups[key]["pv"]) == 24][-days:]
    if len(valid_dates) < days:
        raise DataHubError(f"only {len(valid_dates)} complete online historical days were returned")

    if len(load_rows) >= days:
        chosen_load = load_rows[-days:]
        load_source = "imported_or_measured_load"
        load_quality = "measured_or_imported"
    else:
        # Load cannot be observed from a weather API. Fall back to the scenario
        # profile only for demonstration and label it explicitly as estimated.
        chosen_load = []
        for idx, key in enumerate(valid_dates):
            d = date.fromisoformat(key)
            weekend = d.weekday() >= 5
            temps = weather_groups[key]["temperature_c"]
            mean_temp = sum(temps) / max(1, len(temps))
            weather_factor = 1.0 + max(0.0, mean_temp - 28.0) * 0.003 + max(0.0, 8.0 - mean_temp) * 0.002
            weekday_factor = 0.93 if weekend else 1.0
            chosen_load.append([max(0.0, x * weekday_factor * weather_factor) for x in scenario_profile[:24]])
        load_source = "scenario_profile_estimate"
        load_quality = "estimated_not_measured"

    source_types = list(normalized.get("source_types") or ["reanalysis"])
    datasets_used = list(normalized.get("datasets_used") or ["archive_best_match"])
    # A stitched window containing any forecast-model point must not be labelled
    # as pure reanalysis. Exact semantics remain available per hour below.
    overall_source_type = "reanalysis" if source_types == ["reanalysis"] else "model_forecast"
    source_type_counts: dict[str, int] = {}
    for item in normalized["point_provenance"]:
        key = str(item["source_type"])
        source_type_counts[key] = source_type_counts.get(key, 0) + 1
    provider_urls = list(dict.fromkeys(
        str(item["provider_url"]) for item in normalized["point_provenance"]
    ))
    history_source = _history_source_name(datasets_used)
    primary_provenance = normalized["point_provenance"][0]
    history_provider = (
        str(primary_provenance["provider"])
        if not normalized.get("is_stitched")
        else "Open-Meteo official APIs"
    )
    primary_provider_url = str(primary_provenance["provider_url"])
    history = {
        "_meta": {
            "status": "degraded" if retrieval["status"] == "degraded_cached" else "ok",
            "request_status": "network_failed_using_validated_cache" if retrieval["status"] == "degraded_cached" else "success",
            "retrieval_status": retrieval["status"],
            "cache_status": (
                "hit_stale" if retrieval["status"] == "degraded_cached"
                else "hit_fresh" if retrieval["cache"]["hit"]
                else "miss_refreshed"
            ),
            "source": history_source,
            "retrieval_source": retrieval.get("source"),
            "source_type": overall_source_type,
            "source_types": source_types,
            "source_type_counts": source_type_counts,
            "dataset": datasets_used[0] if len(datasets_used) == 1 else "stitched_official_open_meteo",
            "datasets_used": datasets_used,
            "is_stitched": bool(normalized.get("is_stitched")),
            "provider": history_provider,
            "endpoint": primary_provider_url,
            "provider_url": primary_provider_url,
            "provider_urls": provider_urls,
            "provider_attempts": retrieval.get("provider_attempts") or normalized.get("provider_responses", []),
            "license": "CC BY 4.0",
            "attribution_url": "https://open-meteo.com/",
            "fetched_at": retrieval["fetched_at"],
            "last_attempt_at": retrieval["last_attempt_at"],
            "timezone": normalized["response_timezone"],
            "units": normalized["units"],
            "temporal_resolution": "PT1H",
            "model": normalized["model"],
            "history_window_days": days,
            "complete_natural_days": len(valid_dates),
            "actual_days": len(valid_dates),
            "complete_hour_count": n,
            "hourly_points": n,
            "missing_points": 0,
            "start_date": valid_dates[0],
            "end_date": valid_dates[-1],
            "latitude": float(latitude),
            "longitude": float(longitude),
            "resolved_location": normalized["resolved_location"],
            "grid_lat": normalized["resolved_location"].get("latitude"),
            "grid_lon": normalized["resolved_location"].get("longitude"),
            "response_sha256": retrieval["response_sha256"],
            "cache": retrieval["cache"],
            "network_error": retrieval.get("error"),
            "network_diagnostics": retrieval.get("error_details"),
            "validation": {
                "status": "validated",
                "expected_hours": days * 24,
                "actual_hours": n,
                "missing_values": 0,
                "hourly_alignment": "exact_local_clock_hours",
            },
            "wind_pv_quality": "weather_model_derived",
            "renewable_capacity_basis": capacity_basis(scenario, "weather_derived"),
            "power_conversion": {key: cfg[key] for key in CONVERSION_FIELDS},
            "pv_power_clipped_to_nameplate": True,
            "load_profile_sha256": load_profile_signature(scenario),
            "wind_speed_height_m_used_for_power": selected_height,
            "wind_resource": wind_resource_diagnostics(
                list(wind100 if selected_height == 100 else wind10),
                [value for key in valid_dates for value in groups[key]["wind"]],
                wind_cap, cfg, selected_height,
            ),
            "load_source": load_source,
            "load_quality": load_quality,
            "warning": "Open-Meteo values are gridded reanalysis/model weather, not on-site sensor measurements. Each hour includes source provenance; load is estimated unless measured/imported load was supplied.",
        },
        "dates": valid_dates,
        "wind_kw": [groups[key]["wind"] for key in valid_dates],
        "pv_kw": [groups[key]["pv"] for key in valid_dates],
        "load_kw": chosen_load,
        "weather": {
            "wind_speed_ms": [weather_groups[key]["wind_speed_ms"] for key in valid_dates],
            "wind_speed_10m_ms": [weather_groups[key]["wind_speed_10m_ms"] for key in valid_dates],
            "wind_speed_100m_ms": [weather_groups[key]["wind_speed_100m_ms"] for key in valid_dates],
            "irradiance_wm2": [weather_groups[key]["irradiance_wm2"] for key in valid_dates],
            "shortwave_radiation_wm2": [weather_groups[key]["shortwave_radiation_wm2"] for key in valid_dates],
            "direct_radiation_wm2": [weather_groups[key]["direct_radiation_wm2"] for key in valid_dates],
            "temperature_c": [weather_groups[key]["temperature_c"] for key in valid_dates],
            "point_provenance": [provenance_groups[key] for key in valid_dates],
        },
    }
    return history


def data_status(path: str | Path = DEFAULT_DB) -> dict[str, Any]:
    cfg = get_config(path)
    latest = latest_measurement(path)
    latest_device = latest_device_measurement(path)
    latest_simulation = latest_simulation_measurement(path)
    with _connect(path) as con:
        count = int(con.execute("SELECT COUNT(*) AS n FROM measurements").fetchone()["n"])
        recent_rows = con.execute("SELECT * FROM measurements ORDER BY timestamp DESC LIMIT 8").fetchall()
        cache_row = con.execute(
            "SELECT * FROM weather_history_cache ORDER BY last_attempt_at DESC LIMIT 1"
        ).fetchone()
    recent = [_row_to_measurement(row) for row in reversed(recent_rows)]
    weather_history = None
    if cache_row is not None:
        cache_source_types: list[str] = []
        cache_datasets: list[str] = []
        try:
            cache_payload = json.loads(cache_row["payload_json"] or "{}")
            if isinstance(cache_payload.get("_source_types"), list):
                cache_source_types = [str(value) for value in cache_payload["_source_types"]]
            if isinstance(cache_payload.get("_datasets_used"), list):
                cache_datasets = [str(value) for value in cache_payload["_datasets_used"]]
        except Exception:
            pass
        cache_source_type = (
            "reanalysis" if cache_source_types == ["reanalysis"]
            else "model_forecast" if cache_source_types
            else None
        )
        weather_history = {
            "status": cache_row["status"],
            "schema_version": cache_row["schema_version"],
            "cache_compatible": cache_row["schema_version"] == HISTORY_SCHEMA_VERSION,
            "source": _history_source_name(cache_datasets),
            "source_type": cache_source_type,
            "source_types": cache_source_types,
            "datasets_used": cache_datasets,
            "provider": cache_row["provider"],
            "endpoint": cache_row["endpoint"],
            "fetched_at": cache_row["fetched_at"],
            "last_attempt_at": cache_row["last_attempt_at"],
            "timezone": cache_row["timezone"],
            "start_date": cache_row["start_date"],
            "end_date": cache_row["end_date"],
            "response_sha256": cache_row["response_sha256"],
            "error": cache_row["error"],
            "has_validated_payload": bool(cache_row["payload_json"] and cache_row["response_sha256"]),
        }
    return {
        "config": cfg,
        "measurement_count": count,
        "latest": latest,
        "latest_device": latest_device,
        "latest_simulation": latest_simulation,
        "latest_device_age_seconds": (
            latest_device.get("freshness", {}).get("age_seconds") if latest_device else None
        ),
        "freshness": latest_device.get("freshness") if latest_device else {"status": "no_data"},
        "quality_state": latest_device.get("quality") if latest_device else "no_data",
        "source_type": latest_device.get("source_type") if latest_device else None,
        "simulation_freshness": latest_simulation.get("freshness") if latest_simulation else {"status": "no_data"},
        "device_freshness": latest_device.get("freshness") if latest_device else {"status": "no_data"},
        "weather_history": weather_history,
        "storage": {
            "database_path": str(Path(path).resolve()),
            "database_exists": Path(path).exists(),
            "database_parent_writable": os.access(str(Path(path).resolve().parent), os.W_OK),
            "weather_cache_table": "weather_history_cache",
            "cache_schema_version": HISTORY_SCHEMA_VERSION,
        },
        "recent": recent,
        "provenance": {
            "online": "Open-Meteo gridded model/reanalysis data; weather-derived power is estimated, never field-measured",
            "device": "on-site RS485 devices or external gateways POST measurements to /api/data/ingest",
        },
    }


def quarter_hour_baseline(forecast: dict[str, Any]) -> dict[str, list[float]]:
    """Convert 24 hourly forecast points to 96 quarter-hour values.

    The native engine currently uses the same step-held semantics for the
    confirmed day-ahead boundary, so repeating each hourly value four times keeps
    the live replay and native controller aligned.
    """
    out: dict[str, list[float]] = {}
    for src, dst in (("wind", "wind_kw"), ("pv", "pv_kw"), ("load", "load_kw")):
        item = forecast.get(src) if isinstance(forecast, dict) else None
        values = item.get("forecast") if isinstance(item, dict) else None
        if not isinstance(values, list) or len(values) != 24:
            raise DataHubError("day-ahead forecast must contain 24 wind/PV/load values")
        seq: list[float] = []
        for value in values:
            seq.extend([float(value)] * 4)
        out[dst] = seq
    return out


def _iter_day_measurements(path: str | Path, start: datetime, end: datetime) -> Iterator[dict[str, Any]]:
    """Stream the full replay day without the paged measurement view's limit."""
    start_utc = start.astimezone(timezone.utc).isoformat()
    end_utc = end.astimezone(timezone.utc).isoformat()
    with _connect(path) as con:
        rows = con.execute(
            "SELECT * FROM measurements WHERE timestamp>=? AND timestamp<? ORDER BY timestamp",
            (start_utc, end_utc),
        )
        for row in rows:
            yield _row_to_measurement(row)


def actual_series_for_day(
    forecast: dict[str, Any],
    *,
    local_day: date,
    scenario: dict[str, Any] | None = None,
    cfg: dict[str, Any] | None = None,
    path: str | Path = DEFAULT_DB,
    allow_simulation: bool = False,
    source_mode: str | None = None,
    latest_slot: int | None = None,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Build 96 quarter-hour actual series from raw measurements.

    Field sensors may sample every few seconds, while the rolling optimizer acts
    every 15 minutes. For each quarter-hour slot this function averages all
    highest-priority samples instead of letting the final sample overwrite the
    whole slot. Environmental measurements are converted to wind/PV power using
    the current scenario capacities before aggregation.
    """
    cfg = {**get_config(path), **(cfg or {})}
    tz = resolve_timezone(cfg.get("timezone") or "Asia/Shanghai")
    start_local = datetime.combine(local_day, datetime.min.time(), tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    records = _iter_day_measurements(path, start_local, end_local)
    actual = quarter_hour_baseline(forecast)
    qualities = ["forecast_baseline"] * 96
    sources = ["day_ahead_forecast"] * 96
    sample_counts = [0] * 96
    last_sample_at: list[str | None] = [None] * 96
    field_priority = {key: [0] * 96 for key in ("wind_kw", "pv_kw", "load_kw")}
    buckets = {key: [[] for _ in range(96)] for key in ("wind_kw", "pv_kw", "load_kw")}
    source_marks: list[list[tuple[int, str, str]]] = [[] for _ in range(96)]
    observed = {key: [False] * 96 for key in buckets}
    excluded_simulation_samples = 0

    wind_cap = pv_cap = 0.0
    now = _utc_now()
    if isinstance(scenario, dict):
        wind_cap, pv_cap = _renewable_caps(scenario)

    def priority(rec: dict[str, Any]) -> int:
        source = str(rec.get("source") or "").lower()
        quality = str(rec.get("quality") or "").lower()
        if "simulated" in quality or "simulator" in source:
            return 3
        if source.startswith("field") or source.startswith("device"):
            return 4
        if "measured" in quality:
            return 4
        if "mixed" in quality or source.startswith("live_fused"):
            return 3
        if "weather" in quality or source.startswith("open_meteo"):
            return 2
        return 1

    for rec in records:
        source_lower = str(rec.get("source") or "").lower()
        quality_lower = str(rec.get("quality") or "").lower()
        if not allow_simulation and ("simulat" in source_lower or "simulat" in quality_lower):
            excluded_simulation_samples += 1
            continue
        is_weather = source_lower.startswith("open_meteo")
        if source_mode is not None and source_lower.startswith("live_fused"):
            # Legacy fused copies reused the weather timestamp and could
            # relabel a load value that actually came from an earlier interval.
            continue
        weather_meta = rec.get("meta") or {}
        if source_mode == "device" and is_weather:
            continue
        if source_mode == "online" and is_weather and any(
            weather_meta.get(f"requested_{key}") != cfg.get(key) for key in ("latitude", "longitude")
        ):
            continue
        try:
            t = datetime.fromisoformat(str(rec["timestamp"]).replace("Z", "+00:00")).astimezone(tz)
        except Exception:
            continue
        if t.date() != local_day:
            continue
        if source_mode is not None and t > now:
            continue
        idx = t.hour * 4 + min(3, t.minute // 15)
        pr = priority(rec)
        values = {
            "wind_kw": rec.get("wind_kw"),
            "pv_kw": rec.get("pv_kw"),
            "load_kw": rec.get("load_kw"),
        }
        if (values["wind_kw"] is None or is_weather) and rec.get("wind_speed_ms") is not None and wind_cap > 0:
            values["wind_kw"] = wind_power_from_speed(rec.get("wind_speed_ms"), wind_cap, cfg)
        if (values["pv_kw"] is None or is_weather) and rec.get("irradiance_wm2") is not None and pv_cap > 0:
            values["pv_kw"] = pv_power_from_weather(rec.get("irradiance_wm2"), rec.get("temperature_c"), pv_cap, cfg)

        touched = False
        for key, value in values.items():
            if source_mode == "online" and ((key != "load_kw" and not is_weather) or (key == "load_kw" and is_weather)):
                continue
            if value is None:
                continue
            value = float(value)
            if pr > field_priority[key][idx]:
                field_priority[key][idx] = pr
                buckets[key][idx] = [value]
            elif pr == field_priority[key][idx]:
                buckets[key][idx].append(value)
            touched = True
        if touched:
            sample_counts[idx] += 1
            last_sample_at[idx] = rec["timestamp"]
            source_marks[idx].append((pr, str(rec.get("source") or "unknown"), str(rec.get("quality") or "unknown")))

    touched_slots = set()
    for idx in range(96):
        for key in ("wind_kw", "pv_kw", "load_kw"):
            values = buckets[key][idx]
            if values:
                actual[key][idx] = values[-1] if idx == latest_slot else sum(values) / len(values)
                observed[key][idx] = True
                touched_slots.add(idx)
        if source_marks[idx]:
            best = max(x[0] for x in source_marks[idx])
            selected = [x for x in source_marks[idx] if x[0] == best]
            sources[idx] = selected[-1][1]
            qualities[idx] = selected[-1][2]

    used = len(touched_slots)
    return actual, {
        "measurement_slots": used,
        "sample_count": sum(sample_counts),
        "excluded_simulation_samples": excluded_simulation_samples,
        "simulation_allowed": bool(allow_simulation),
        "samples_per_slot": sample_counts,
        "last_sample_at": last_sample_at,
        "slot_quality": qualities,
        "slot_source": sources,
        "slot_observed": observed,
        "aggregation": "15-minute arithmetic mean of highest-priority samples; wind/PV may be derived from measured environment",
        "semantics": "missing channels start with the day-ahead forecast; the controller may use a published intraday forecast, and neither is an observation",
    }
