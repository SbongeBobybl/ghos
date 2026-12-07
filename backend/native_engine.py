"""Persistent bridge to the native C++ operational dispatch engine.

The operational engine is intentionally separate from the Pyomo/HiGHS audit path:
- PyTorch: learned LSTM day-ahead wind/PV/load forecasting.
- C++ engine: NSGA-II day-ahead dispatch, fixed 15-min MPC and local response.
- Python/HiGHS audit: optional exact MILP certificate and independent AC/loss verification.

Requests use newline-delimited JSON so the native process stays warm between rolling solves.
"""
from __future__ import annotations

from copy import deepcopy
import json
import hashlib
import math
import os
import platform
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

from .realtime_state import validate_multiscale_actuator_trace
from .science_contract import CASE_HASH_ALGORITHM, canonical_sha256

ROOT = Path(__file__).resolve().parent.parent


class NativeEngineError(RuntimeError):
    pass


def _ensure_finite_json(value: Any, path: str = "$") -> None:
    """Reject non-finite numbers before they cross the scientific API boundary."""

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite number at {path}")
        return
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _ensure_finite_json(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"non-string JSON object key at {path}: {key!r}")
            _ensure_finite_json(item, f"{path}.{key}")
        return
    raise ValueError(f"unsupported JSON value at {path}: {type(value).__name__}")


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON constant {token}")


def _candidate_paths() -> list[Path]:
    env = os.environ.get("HYDROGEN_GRID_CPP_ENGINE")
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env))
    if os.name == "nt":
        candidates += [
            ROOT / "cpp_engine" / "bin" / "hydrogen_grid_engine.exe",
            ROOT / "cpp_engine" / "build-windows" / "hydrogen_grid_engine.exe",
        ]
    else:
        candidates += [
            ROOT / "cpp_engine" / "bin" / "hydrogen_grid_engine",
            ROOT / "cpp_engine" / "build-linux" / "hydrogen_grid_engine",
        ]
    return candidates


def engine_path() -> Path | None:
    for path in _candidate_paths():
        if path.is_file():
            return path
    return None


class NativeEngine:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._path: Path | None = None
        self._reported_engine_version: str | None = None
        self._binary_fingerprint: tuple[str, int, int, str] | None = None

    def available(self) -> bool:
        return engine_path() is not None

    def _start(self) -> None:
        path = engine_path()
        if path is None:
            raise NativeEngineError(
                "native C++ engine executable is missing; run cpp_engine/build_cpp_engine.bat on Windows"
            )
        if self._process is not None and self._process.poll() is None and self._path == path:
            return
        self.close()
        self._path = path
        self._process = subprocess.Popen(
            [str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            cwd=str(ROOT),
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )

    def call(
        self,
        command: str,
        *,
        scenario: dict[str, Any] | None = None,
        progress_id: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        **payload: Any,
    ) -> dict[str, Any]:
        request: dict[str, Any] = {"command": command, **payload}
        if scenario is not None:
            request["scenario"] = scenario
        if progress_id is not None:
            request["progress_id"] = progress_id
        try:
            _ensure_finite_json(request)
            line = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, OverflowError) as exc:
            raise NativeEngineError(f"native engine request is not finite JSON: {exc}") from exc
        with self._lock:
            for attempt in range(2):
                self._start()
                assert self._process is not None and self._process.stdin and self._process.stdout
                try:
                    self._process.stdin.write(line + "\n")
                    self._process.stdin.flush()
                    if progress_callback is not None:
                        try:
                            progress_callback({
                                "event": "progress",
                                "progress_id": progress_id,
                                "stage": (
                                    "native_process_start"
                                    if attempt == 0
                                    else "native_process_retry"
                                ),
                                "stage_label": (
                                    "原生求解器已取得执行权"
                                    if attempt == 0
                                    else "原生进程恢复后重新提交请求"
                                ),
                                "completed_units": 0,
                                "total_units": 1,
                            })
                        except Exception:
                            pass
                    while True:
                        response_line = self._process.stdout.readline()
                        if not response_line:
                            stderr = ""
                            if self._process.stderr:
                                try:
                                    stderr = self._process.stderr.read(4096)
                                except Exception:
                                    pass
                            raise NativeEngineError(f"native engine exited without a response: {stderr.strip()}")
                        try:
                            response = json.loads(response_line, parse_constant=_reject_json_constant)
                        except (json.JSONDecodeError, ValueError) as exc:
                            raise NativeEngineError(f"native engine returned invalid JSON: {exc}") from exc
                        if isinstance(response, dict) and response.get("event") == "progress":
                            if progress_callback is not None:
                                try:
                                    progress_callback(response)
                                except Exception:
                                    # UI telemetry must never invalidate a scientific solve.
                                    pass
                            continue
                        break
                    if not isinstance(response, dict):
                        raise NativeEngineError("native engine returned a non-object response")
                    try:
                        _ensure_finite_json(response)
                    except ValueError as exc:
                        raise NativeEngineError(f"native engine returned invalid numeric output: {exc}") from exc
                    if response.get("status") == "ERROR":
                        raise NativeEngineError(str(response.get("error") or "native engine error"))
                    reported_version = response.get("engine") or response.get("model_version")
                    if isinstance(reported_version, str) and reported_version.strip():
                        self._reported_engine_version = reported_version.strip()
                    return response
                except (BrokenPipeError, OSError, json.JSONDecodeError, NativeEngineError):
                    self.close()
                    if attempt:
                        raise
            raise NativeEngineError("native engine request failed")

    def health(self) -> dict[str, Any]:
        path = engine_path()
        if path is None:
            return {
                "ok": False,
                "available": False,
                "platform": platform.platform(),
                "error": "native executable not built",
            }
        try:
            result = self.call("health")
            return {**result, "available": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "available": True, "path": str(path), "error": str(exc)}

    def cache_identity(self) -> dict[str, Any]:
        """Return an auditable identity that invalidates numerical-result caches.

        The reported C++ version captures the engine's semantic contract.  The
        executable SHA-256 additionally prevents reuse after an in-place binary
        replacement whose author forgot to bump that version.
        """

        path = engine_path()
        if path is None:
            return {
                "available": False,
                "reported_engine_version": None,
                "binary_sha256": None,
            }
        stat = path.stat()
        resolved = str(path.resolve())
        fingerprint = self._binary_fingerprint
        if (
            fingerprint is None
            or fingerprint[0] != resolved
            or fingerprint[1] != stat.st_size
            or fingerprint[2] != stat.st_mtime_ns
        ):
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            fingerprint = (resolved, stat.st_size, stat.st_mtime_ns, digest.hexdigest())
            self._binary_fingerprint = fingerprint
        if self._reported_engine_version is None:
            health = self.health()
            reported = health.get("engine")
            if isinstance(reported, str) and reported.strip():
                self._reported_engine_version = reported.strip()
        return {
            "available": True,
            "reported_engine_version": self._reported_engine_version,
            "binary_sha256": fingerprint[3],
            "binary_size_bytes": fingerprint[1],
            "binary_mtime_ns": fingerprint[2],
        }

    def forecast(self, scenario: dict[str, Any], history: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("forecast", scenario=scenario, history=history or {})

    def optimize(
        self,
        scenario: dict[str, Any],
        options: dict[str, Any] | None = None,
        forecast: dict[str, Any] | None = None,
        *,
        progress_id: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        return self.call(
            "optimize",
            scenario=scenario,
            options=options or {},
            forecast=forecast or {},
            progress_id=progress_id,
            progress_callback=progress_callback,
        )

    def multiscale(
        self,
        scenario: dict[str, Any],
        options: dict[str, Any] | None = None,
        history: dict[str, Any] | None = None,
        forecast: dict[str, Any] | None = None,
        day_ahead_schedule: dict[str, list[float]] | None = None,
        *,
        actual: dict[str, list[float]] | None = None,
        actual_source: dict[str, Any] | str | None = None,
        intraday_forecast_issues: list[dict[str, Any]] | None = None,
        prior_live_controls: list[dict[str, Any]] | None = None,
        progress_id: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "options": options or {}, "history": history or {}, "forecast": forecast or {},
            "day_ahead_schedule": day_ahead_schedule or {},
        }
        if actual is not None:
            payload["actual"] = actual
        if actual_source is not None:
            payload["actual_source"] = actual_source
        if intraday_forecast_issues is not None:
            payload["intraday_forecast_issues"] = intraday_forecast_issues
        if prior_live_controls is not None:
            payload["prior_live_controls"] = prior_live_controls
        result = self.call("multiscale", scenario=scenario, progress_id=progress_id,
                           progress_callback=progress_callback, **payload)
        if result.get("status") == "OK":
            if intraday_forecast_issues is not None and "intraday_forecast_issues" not in result:
                raise NativeEngineError("原生引擎不支持当前日内预测协议，请重新构建并重启平台。")
            try:
                validate_multiscale_actuator_trace(result, scenario)
            except ValueError as exc:
                raise NativeEngineError(f"invalid native replay state: {exc}") from exc
            result["scenario_snapshot"] = deepcopy(scenario)
            result["case_sha256"] = canonical_sha256(scenario)
            result["case_hash_algorithm"] = CASE_HASH_ALGORITHM
        return result

    def evaluate_fixed(self, scenario: dict[str, Any], fixed_electrolyzer_power_kw: dict[str, list[float]], forecast: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("evaluate_fixed", scenario=scenario, fixed_electrolyzer_power_kw=fixed_electrolyzer_power_kw, forecast=forecast or {})

    def battery_benchmark(self, scenario: dict[str, Any], options: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("battery_benchmark", scenario=scenario, options=options or {})

    def response_benchmark(self, scenario: dict[str, Any], options: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("response_benchmark", scenario=scenario, options=options or {})

    def realtime(self, scenario: dict[str, Any], state: dict[str, Any], disturbance_kw: float, response_interval_seconds: float = 1.0) -> dict[str, Any]:
        return self.call(
            "realtime",
            scenario=scenario,
            state=state,
            disturbance_kw=float(disturbance_kw),
            response_interval_seconds=float(response_interval_seconds),
        )

    def close(self) -> None:
        proc = self._process
        self._process = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass


native_engine = NativeEngine()
