"""PyTorch LSTM forecaster for wind/PV/load next-day prediction.

The model is intentionally separate from the C++ dispatch engine:
- Forecasting: PyTorch LSTM (learned sequence model).
- Day-ahead optimization: native C++ NSGA-II.
- Intraday control: native C++ rolling MPC using the confirmed day-ahead boundary.

A minimum of 30 complete historical days is enforced because a 2-layer LSTM on four
or ten days would be numerically possible but scientifically weak.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
from pathlib import Path
from typing import Any

from .forecast_capacity import (
    ForecastCapacityError, capacity_basis, forecast_capacity_error, prepare_power_history,
)

ROOT = Path(__file__).resolve().parent.parent
from .runtime_paths import runtime_data_dir
CACHE = Path(os.environ.get("HGP_LSTM_CACHE", runtime_data_dir() / "cache" / "lstm"))
MIN_HISTORY_DAYS = 30
RECOMMENDED_HISTORY_DAYS = 60
SEQ_LEN = 48
SEED = 20260818
HOURS_PER_DAY = 24
MAX_POWER_KW = 1.0e9


class ForecastEnvironmentMissing(RuntimeError):
    pass


class ForecastDataError(RuntimeError):
    pass


def _torch():
    try:
        import torch
        from torch import nn
    except Exception as exc:  # pragma: no cover - environment dependent
        raise ForecastEnvironmentMissing(
            "PyTorch LSTM environment is not installed. Run tools/setup/install_forecast.bat once."
        ) from exc
    return torch, nn


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON constant {token}")


def _matrix(history: dict[str, Any], key: str) -> list[list[float]]:
    rows = history.get(key)
    if not isinstance(rows, list):
        raise ForecastDataError(f"history missing {key}")
    out: list[list[float]] = []
    for index, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != HOURS_PER_DAY:
            raise ForecastDataError(
                f"history {key}[{index}] must contain exactly {HOURS_PER_DAY} hourly values"
            )
        if any(
            not isinstance(value, (int, float)) or isinstance(value, bool)
            for value in row
        ):
            raise ForecastDataError(f"history {key}[{index}] contains a missing or invalid value")
        try:
            vals = [float(v) for v in row]
        except (TypeError, ValueError) as exc:
            raise ForecastDataError(f"history {key}[{index}] contains a non-numeric value") from exc
        if any((not math.isfinite(v) or v < 0 or v > MAX_POWER_KW) for v in vals):
            raise ForecastDataError(
                f"history {key}[{index}] contains a negative, non-finite or implausibly large kW value"
            )
        out.append(vals)
    if len(out) < MIN_HISTORY_DAYS:
        raise ForecastDataError(
            f"LSTM forecasting requires at least {MIN_HISTORY_DAYS} complete historical days for {key}; got {len(out)}"
        )
    return out


def _caps(scenario: dict[str, Any]) -> tuple[float, float]:
    wind = 0.0
    pv = 0.0
    for item in scenario.get("renewables") or []:
        if not isinstance(item, dict):
            raise ForecastDataError("scenario renewables must contain objects")
        kind = str(item.get("kind") or "").lower()
        raw_rated = item.get("rated_kw", 0.0)
        if isinstance(raw_rated, bool):
            raise ForecastDataError("renewable rated_kw must be a finite nonnegative number")
        try:
            rated = float(raw_rated)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ForecastDataError("renewable rated_kw must be a finite nonnegative number") from exc
        if not math.isfinite(rated) or rated < 0.0 or rated > MAX_POWER_KW:
            raise ForecastDataError("renewable rated_kw must be a finite nonnegative number in kW")
        if kind == "wind":
            wind += rated
        elif kind == "pv":
            pv += rated
    if not math.isfinite(wind) or not math.isfinite(pv) or wind > MAX_POWER_KW or pv > MAX_POWER_KW:
        raise ForecastDataError("total renewable capacity must be finite and expressed in kW")
    return wind, pv


def _validate_hourly_contract(scenario: dict[str, Any]) -> None:
    time_spec = scenario.get("time") if isinstance(scenario, dict) else None
    if not isinstance(time_spec, dict):
        return
    periods = time_spec.get("periods", HOURS_PER_DAY)
    step_hours = time_spec.get("step_hours", 1.0)
    if (
        isinstance(periods, bool)
        or not isinstance(periods, int)
        or periods != HOURS_PER_DAY
        or isinstance(step_hours, bool)
    ):
        raise ForecastDataError("LSTM day-ahead forecasting requires a 24 x 1-hour scenario grid")
    try:
        step = float(step_hours)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ForecastDataError("LSTM day-ahead forecasting requires a 24 x 1-hour scenario grid") from exc
    if not math.isfinite(step) or not math.isclose(step, 1.0, rel_tol=0.0, abs_tol=1e-12):
        raise ForecastDataError("LSTM day-ahead forecasting requires a 24 x 1-hour scenario grid")


def _finite_power_series(value: Any, length: int = HOURS_PER_DAY) -> bool:
    if not isinstance(value, list) or len(value) != length:
        return False
    for item in value:
        if not isinstance(item, (int, float)) or isinstance(item, bool):
            return False
        try:
            number = float(item)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(number) or not 0.0 <= number <= MAX_POWER_KW:
            return False
    return True


def _valid_cached_pack(
    pack: Any,
    cache_key: str,
    renewable_caps: tuple[float, float] | None = None,
) -> bool:
    if not isinstance(pack, dict) or pack.get("status") != "OK":
        return False
    model = pack.get("model")
    cache = pack.get("cache")
    if not isinstance(model, dict) or model.get("cache_key") != cache_key or not isinstance(cache, dict):
        return False
    if renewable_caps is not None and forecast_capacity_error(pack, {"renewables": [
        {"kind": "wind", "rated_kw": renewable_caps[0]},
        {"kind": "pv", "rated_kw": renewable_caps[1]},
    ]}):
        return False
    for name in ("wind", "pv", "load"):
        item = pack.get(name)
        if not isinstance(item, dict):
            return False
        required = ("forecast", "lower95", "upper95", "backtest_forecast", "backtest_actual")
        if not all(_finite_power_series(item.get(key)) for key in required):
            return False
        if any(low > high for low, high in zip(item["lower95"], item["upper95"])):
            return False
        if renewable_caps is not None and name in {"wind", "pv"}:
            cap = renewable_caps[0 if name == "wind" else 1]
            for key in ("forecast", "lower95", "upper95", "backtest_forecast"):
                if any(float(value) > cap + 1e-6 for value in item[key]):
                    return False
    return True


def _bounded_prediction(
    values: list[float], wind_cap: float, pv_cap: float
) -> list[float]:
    if len(values) != 3 or any(not math.isfinite(value) for value in values):
        raise ForecastDataError("LSTM inference produced a non-finite power value")
    return [
        min(max(0.0, values[0]), wind_cap),
        min(max(0.0, values[1]), pv_cap),
        max(0.0, values[2]),
    ]


def _hash_payload(scenario: dict[str, Any], history: dict[str, Any]) -> str:
    meta = history.get("_meta") if isinstance(history.get("_meta"), dict) else {}
    payload = {
        "history": {k: history.get(k) for k in ("wind_kw", "pv_kw", "load_kw")},
        "history_provenance": {
            key: meta.get(key)
            for key in (
                "source", "status", "retrieval_status", "fetched_at", "timezone",
                "request_status", "cache_status", "start_date", "end_date",
                "response_sha256", "load_quality", "model",
            )
        },
        "caps": _caps(scenario),
        "capacity_basis": meta.get("renewable_capacity_basis"),
        "capacity_transform": meta.get("capacity_transform"),
        "power_conversion": meta.get("power_conversion"),
        "arch": "LSTM-2x48-seq48-v5-capacity-bound-history",
    }
    try:
        raw = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ForecastDataError("forecast history provenance must be finite JSON") from exc
    return hashlib.sha256(raw).hexdigest()


def _metrics(actual: list[float], pred: list[float]) -> dict[str, Any]:
    n = max(1, len(actual))
    errors = [p - a for p, a in zip(pred, actual)]
    mae = sum(abs(e) for e in errors) / n
    rmse = math.sqrt(sum(e * e for e in errors) / n)
    ape = [abs(e / a) for e, a in zip(errors, actual) if abs(a) > 1e-6]
    bias = sum(errors) / n
    actual_mean = sum(actual) / n
    residual_sum = sum(e * e for e in errors)
    total_sum = sum((value - actual_mean) ** 2 for value in actual)
    r2 = 1.0 - residual_sum / total_sum if total_sum > 1e-12 else None
    return {
        "mae": mae,
        "rmse": rmse,
        "mape_pct": (sum(ape) / len(ape) * 100.0 if ape else 0.0),
        "mape_nonzero_samples": len(ape),
        "bias": bias,
        "r2": r2,
        "n": len(actual),
    }


def _attach_forecast_diagnostics(
    pack: dict[str, Any], history: dict[str, Any],
    renewable_caps: tuple[float, float],
) -> dict[str, Any]:
    """Audit both new and cached forecasts without changing any predictions.

    One held-out day does not establish reliable operational accuracy. Compare
    it to an explicit previous-day persistence baseline and expose poor skill,
    rather than silently presenting every numerical LSTM output as trustworthy.
    """
    meta = history.get("_meta") if isinstance(history.get("_meta"), dict) else {}
    provenance = pack.get("history_provenance")
    if not isinstance(provenance, dict):
        provenance = {}
        pack["history_provenance"] = provenance
    for key in (
        "latitude", "longitude", "resolved_location", "grid_lat", "grid_lon",
        "wind_speed_height_m_used_for_power", "wind_resource",
        "renewable_capacity_basis", "capacity_transform", "prepared_power_sha256",
        "power_conversion",
    ):
        if key in meta:
            provenance[key] = meta[key]
    # Older validated history carries hourly wind speeds but predates the
    # resource summary. Recover observable statistics, not undocumented curve
    # thresholds: users may have configured a different turbine curve.
    if "wind_resource" not in provenance:
        weather = history.get("weather") if isinstance(history.get("weather"), dict) else {}
        speed_rows = weather.get("wind_speed_ms")
        power_rows = history.get("wind_kw")
        if isinstance(speed_rows, list) and isinstance(power_rows, list):
            try:
                speeds = [float(value) for row in speed_rows[-len(power_rows):] if isinstance(row, list) for value in row]
            except (TypeError, ValueError, OverflowError):
                speeds = []
            powers = [float(value) for row in power_rows if isinstance(row, list) for value in row]
            if speeds and powers and len(speeds) == len(powers) and all(math.isfinite(value) and 0 <= value <= 150 for value in speeds):
                cap = renewable_caps[0]
                mean_power = sum(powers) / len(powers)
                provenance["wind_resource"] = {
                    "wind_speed_height_m": meta.get("wind_speed_height_m_used_for_power"),
                    "wind_speed_unit": "m/s", "rated_capacity_kw": cap,
                    "sample_hours": len(speeds),
                    "wind_speed_mean_ms": sum(speeds) / len(speeds),
                    "wind_speed_min_ms": min(speeds), "wind_speed_max_ms": max(speeds),
                    "mean_derived_power_kw": mean_power,
                    "derived_capacity_factor_pct": 100 * mean_power / cap if cap > 0 else None,
                    "power_curve": None,
                    "curve_provenance_note": "Legacy history did not retain curve thresholds; resync to record them, never assume a default curve.",
                }
    warning_channels: list[str] = []
    for index, name in enumerate(("wind", "pv", "load")):
        item = pack.get(name)
        rows = history.get(f"{name}_kw")
        if not isinstance(item, dict) or not isinstance(rows, list) or len(rows) < 2:
            continue
        actual = item.get("backtest_actual")
        prediction = item.get("backtest_forecast")
        if not _finite_power_series(actual) or not _finite_power_series(prediction):
            continue
        persistence = list(rows[-2])
        baseline = _metrics(actual, persistence)
        model_metrics = _metrics(actual, prediction)
        baseline_rmse = float(baseline["rmse"])
        model_rmse = float(model_metrics["rmse"])
        flags = []
        if model_rmse > baseline_rmse + 1e-6:
            flags.append("worse_than_previous_day_persistence")
        if model_metrics["r2"] is not None and model_metrics["r2"] < 0:
            flags.append("negative_holdout_r2")
        if flags:
            warning_channels.append(name)
        cap = renewable_caps[index] if index < 2 else None
        all_power = [float(value) for row in rows for value in row]
        recent_power = [float(value) for row in rows[-7:] for value in row]
        forecast = list(item.get("forecast") or [])
        item["diagnostics"] = {
            "status": "low_backtest_skill" if flags else "limited_single_day_validation",
            "flags": flags,
            "rated_capacity_kw": cap,
            "history_mean_kw": sum(all_power) / len(all_power),
            "recent_7_day_mean_kw": sum(recent_power) / len(recent_power),
            "latest_history_day_mean_kw": sum(rows[-1]) / len(rows[-1]),
            "forecast_mean_kw": sum(forecast) / len(forecast) if forecast else None,
            "forecast_capacity_factor_pct": 100 * sum(forecast) / len(forecast) / cap if forecast and cap is not None and cap > 0 else None,
            "holdout_metrics": model_metrics,
            "persistence_baseline": {
                "method": "previous_day_same_hour",
                "forecast": persistence,
                "metrics": baseline,
                "rmse_skill_score": 1.0 - model_rmse / baseline_rmse if baseline_rmse > 1e-12 else None,
            },
            "validation_note": "One 24-hour held-out day; not a multi-day rolling evaluation or on-site power validation.",
        }
    pack["quality_diagnostics"] = {
        "status": "review_required" if warning_channels else "limited_validation",
        "warning_channels": warning_channels,
        "uses_future_weather_forecast": False,
        "weather_input_note": "LSTM uses historical wind/PV/load power and hour-of-day only; no future numerical-weather forecast is supplied.",
        "interval_note": "Displayed 95% interval uses 24 held-out residuals; actual future coverage has not been established.",
    }
    return pack


def _quantile(values: list[float], probability: float) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    position = max(0.0, min(1.0, probability)) * (len(ordered) - 1)
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _seed_all(torch) -> None:
    random.seed(SEED)
    os.environ.setdefault("PYTHONHASHSEED", str(SEED))
    torch.manual_seed(SEED)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(SEED)
    try:
        torch.use_deterministic_algorithms(True, warn_only=True)
    except Exception:
        pass


def forecast_day_ahead(scenario: dict[str, Any], history: dict[str, Any]) -> dict[str, Any]:
    """Train/load a real multivariate PyTorch LSTM and forecast the next 24 hours."""
    _validate_hourly_contract(scenario)
    wind_cap, pv_cap = _caps(scenario)
    wh = _matrix(history, "wind_kw")
    ph = _matrix(history, "pv_kw")
    lh = _matrix(history, "load_kw")
    if not (len(wh) == len(ph) == len(lh)):
        raise ForecastDataError(
            f"wind/PV/load history day counts must match; got {len(wh)}/{len(ph)}/{len(lh)}"
        )
    available_days = min(len(wh), len(ph), len(lh))
    meta = history.get("_meta") if isinstance(history.get("_meta"), dict) else {}
    source = str(meta.get("source") or "user_imported_history")
    if source.startswith("open_meteo_"):
        validation = meta.get("validation") if isinstance(meta.get("validation"), dict) else {}
        required_meta = ("fetched_at", "timezone", "start_date", "end_date", "response_sha256")
        missing_meta = [key for key in required_meta if not meta.get(key)]
        if missing_meta or meta.get("status") not in {"ok", "degraded"} or validation.get("status") != "validated":
            detail = f"; missing {', '.join(missing_meta)}" if missing_meta else ""
            raise ForecastDataError(
                "Open-Meteo history lacks validated retrieval provenance; run /api/data/history/sync again"
                + detail
            )
        raw_complete_days = meta.get("complete_natural_days")
        if not isinstance(raw_complete_days, int) or isinstance(raw_complete_days, bool):
            raise ForecastDataError("Open-Meteo provenance day count is invalid")
        if raw_complete_days != available_days:
            raise ForecastDataError("Open-Meteo provenance day count does not match the supplied matrices")
        if meta.get("actual_days") != available_days:
            raise ForecastDataError("Open-Meteo actual_days does not match the supplied matrices")
        if meta.get("hourly_points") != available_days * 24 or meta.get("missing_points") != 0:
            raise ForecastDataError("Open-Meteo history is not a complete gap-free hourly window")
        dates = history.get("dates")
        if not isinstance(dates, list) or len(dates) != available_days or len(set(map(str, dates))) != available_days:
            raise ForecastDataError("Open-Meteo history dates are missing, duplicated or misaligned")
    try:
        history = prepare_power_history(scenario, history)
    except ForecastCapacityError as exc:
        raise ForecastDataError(str(exc)) from exc
    wh, ph = _matrix(history, "wind_kw"), _matrix(history, "pv_kw")
    meta = history["_meta"]
    torch, nn = _torch()
    _seed_all(torch)
    try:
        requested_window = int(meta.get("history_window_days", RECOMMENDED_HISTORY_DAYS))
    except (TypeError, ValueError):
        requested_window = RECOMMENDED_HISTORY_DAYS
    requested_window = requested_window if requested_window in {30, 60, 90, 180} else RECOMMENDED_HISTORY_DAYS
    days = min(available_days, requested_window)
    if days < MIN_HISTORY_DAYS:
        raise ForecastDataError(f"LSTM forecasting requires at least {MIN_HISTORY_DAYS} complete historical days; got {days}")
    wh, ph, lh = wh[-days:], ph[-days:], lh[-days:]
    cache_key = _hash_payload(
        scenario, {"wind_kw": wh, "pv_kw": ph, "load_kw": lh, "_meta": meta}
    )
    CACHE.mkdir(parents=True, exist_ok=True)
    cached_json = CACHE / f"{cache_key}.json"
    if cached_json.is_file():
        try:
            cached = json.loads(
                cached_json.read_text(encoding="utf-8"),
                parse_constant=_reject_json_constant,
            )
            if _valid_cached_pack(cached, cache_key, (wind_cap, pv_cap)):
                cached["cache"]["hit"] = True
                return _attach_forecast_diagnostics(
                    cached, {"wind_kw": wh, "pv_kw": ph, "load_kw": lh, "_meta": meta, "weather": history.get("weather")},
                    (wind_cap, pv_cap),
                )
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            pass

    flat = []
    for d in range(days):
        for h in range(24):
            flat.append([wh[d][h], ph[d][h], lh[d][h]])

    # Backtest: last historical day is held out completely.
    train_rows = flat[:-24]
    holdout = flat[-24:]
    means = [sum(row[j] for row in train_rows) / len(train_rows) for j in range(3)]
    stds = []
    for j in range(3):
        var = sum((row[j] - means[j]) ** 2 for row in train_rows) / max(1, len(train_rows) - 1)
        stds.append(max(math.sqrt(var), 1e-6))

    def features(rows: list[list[float]], offset: int = 0):
        out = []
        for i, row in enumerate(rows):
            hour = (i + offset) % 24
            out.append([
                (row[0] - means[0]) / stds[0],
                (row[1] - means[1]) / stds[1],
                (row[2] - means[2]) / stds[2],
                math.sin(2 * math.pi * hour / 24.0),
                math.cos(2 * math.pi * hour / 24.0),
            ])
        return out

    class Model(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.lstm = nn.LSTM(5, 48, num_layers=2, dropout=0.12, batch_first=True)
            self.head = nn.Sequential(nn.Linear(48, 32), nn.SiLU(), nn.Linear(32, 3))

        def forward(self, x):
            y, _ = self.lstm(x)
            return self.head(y[:, -1, :])

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    if device.type == "cpu":
        try:
            torch.set_num_threads(max(1, min(4, os.cpu_count() or 2)))
        except Exception:
            pass

    def build_windows(rows: list[list[float]]):
        f = features(rows)
        xs, ys = [], []
        for i in range(SEQ_LEN, len(rows)):
            xs.append(f[i - SEQ_LEN : i])
            ys.append([(rows[i][j] - means[j]) / stds[j] for j in range(3)])
        return xs, ys

    xs, ys = build_windows(train_rows)
    if len(xs) < 200:
        raise ForecastDataError("not enough sequence windows for LSTM training; import a longer history")
    split = max(1, int(len(xs) * 0.82))
    x_train = torch.tensor(xs[:split], dtype=torch.float32)
    y_train = torch.tensor(ys[:split], dtype=torch.float32)
    x_val = torch.tensor(xs[split:], dtype=torch.float32)
    y_val = torch.tensor(ys[split:], dtype=torch.float32)

    model = Model().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.003, weight_decay=1e-4)
    loss_fn = nn.SmoothL1Loss(beta=0.5)
    batch = 64
    best_loss = float("inf")
    best_state = None
    patience = 10
    stale = 0
    epochs_run = 0
    generator = torch.Generator().manual_seed(SEED)

    for epoch in range(105):
        epochs_run = epoch + 1
        model.train()
        order = torch.randperm(x_train.size(0), generator=generator)
        for start in range(0, len(order), batch):
            idx = order[start : start + batch]
            xb = x_train[idx].to(device)
            yb = y_train[idx].to(device)
            optimizer.zero_grad(set_to_none=True)
            pred = model(xb)
            loss = loss_fn(pred, yb)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
        model.eval()
        with torch.no_grad():
            val_loss = float(loss_fn(model(x_val.to(device)), y_val.to(device)).item()) if len(x_val) else 0.0
        if val_loss + 1e-6 < best_loss:
            best_loss = val_loss
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
            stale = 0
        else:
            stale += 1
            if epoch >= 38 and stale >= patience:
                break
    if best_state is not None:
        model.load_state_dict(best_state)

    def recursive(seed_rows: list[list[float]], steps: int) -> list[list[float]]:
        rows = [list(r) for r in seed_rows]
        model.eval()
        for _ in range(steps):
            seq_rows = rows[-SEQ_LEN:]
            offset = len(rows) - len(seq_rows)
            ff = features(seq_rows, offset=offset)
            x = torch.tensor([ff], dtype=torch.float32, device=device)
            with torch.no_grad():
                z = model(x)[0].detach().cpu().tolist()
            pred = [z[j] * stds[j] + means[j] for j in range(3)]
            pred = _bounded_prediction(pred, wind_cap, pv_cap)
            rows.append(pred)
        return rows[-steps:]

    backtest_rows = recursive(train_rows, 24)
    backtest = [[r[j] for r in backtest_rows] for j in range(3)]
    actual = [[r[j] for r in holdout] for j in range(3)]
    back_metrics = [_metrics(actual[j], backtest[j]) for j in range(3)]

    # Fine-tune on the complete history, retaining the held-out backtest as an honest metric.
    full_xs, full_ys = build_windows(flat)
    xf = torch.tensor(full_xs, dtype=torch.float32)
    yf = torch.tensor(full_ys, dtype=torch.float32)
    optimizer = torch.optim.AdamW(model.parameters(), lr=0.001, weight_decay=1e-4)
    model.train()
    for _ in range(14):
        order = torch.randperm(xf.size(0), generator=generator)
        for start in range(0, len(order), batch):
            idx = order[start : start + batch]
            xb = xf[idx].to(device)
            yb = yf[idx].to(device)
            optimizer.zero_grad(set_to_none=True)
            loss = loss_fn(model(xb), yb)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()

    target_rows = recursive(flat, 24)
    target = [[r[j] for r in target_rows] for j in range(3)]
    labels = [f"{h:02d}:00" for h in range(24)]
    names = ["wind", "pv", "load"]
    pack: dict[str, Any] = {
        "status": "OK",
        "engine": "PyTorch",
        "method": "multivariate 2-layer LSTM with 48-step lookback, AdamW training, recursive 24 h inference",
        "method_short": "PyTorch LSTM",
        "history_source": source,
        "renewable_capacity_contract": capacity_basis(scenario, meta["renewable_capacity_basis"]["mode"]),
        "history_provenance": {
            "status": meta.get("status", "user_supplied_unverified"),
            "request_status": meta.get("request_status"),
            "retrieval_status": meta.get("retrieval_status"),
            "cache_status": meta.get("cache_status"),
            "provider": meta.get("provider"),
            "provider_url": meta.get("provider_url"),
            "provider_urls": meta.get("provider_urls"),
            "source_type": meta.get("source_type"),
            "source_types": meta.get("source_types"),
            "datasets_used": meta.get("datasets_used"),
            "model": meta.get("model"),
            "fetched_at": meta.get("fetched_at"),
            "timezone": meta.get("timezone"),
            "start_date": meta.get("start_date"),
            "end_date": meta.get("end_date"),
            "response_sha256": meta.get("response_sha256"),
            "validation": meta.get("validation"),
            "wind_pv_quality": meta.get("wind_pv_quality"),
            "load_quality": meta.get("load_quality"),
        },
        "history_days": days,
        "history_window_days": requested_window,
        "history_available_days": available_days,
        "history_load_quality": meta.get("load_quality"),
        "history_warning": meta.get("warning"),
        "labels": labels,
        "target_semantics": "next-day wind/PV/load forecast used as the hard day-ahead dispatch boundary",
        "backtest_semantics": "the last imported historical day is completely held out during backtest training",
        "model": {
            "type": "LSTM",
            "framework": "PyTorch",
            "input_features": ["wind_kw", "pv_kw", "load_kw", "hour_sin", "hour_cos"],
            "lookback_steps": SEQ_LEN,
            "hidden_size": 48,
            "layers": 2,
            "dropout": 0.12,
            "optimizer": "AdamW",
            "training_epochs": epochs_run + 14,
            "early_stopping_best_validation_loss": best_loss,
            "device": str(device),
            "random_seed": SEED,
            "cache_key": cache_key,
        },
        "cache": {"hit": False, "key": cache_key},
    }
    for j, name in enumerate(names):
        cap = wind_cap if j == 0 else pv_cap if j == 1 else float("inf")
        residuals = [observed - predicted for observed, predicted in zip(actual[j], backtest[j])]
        residual_low = _quantile(residuals, 0.025)
        residual_high = _quantile(residuals, 0.975)
        low = [max(0.0, value + residual_low) for value in target[j]]
        high = [max(0.0, value + residual_high) for value in target[j]]
        if math.isfinite(cap):
            low = [min(cap, v) for v in low]
            high = [min(cap, v) for v in high]
        pack[name] = {
            "forecast": target[j],
            "lower95": low,
            "upper95": high,
            "backtest_forecast": backtest[j],
            "backtest_actual": actual[j],
            "training_days": days - 1,
            "metrics": back_metrics[j],
            "interval": {
                "level": 0.95,
                "method": "empirical holdout residual quantiles",
                "residual_sample_size": len(residuals),
                "lower_residual_quantile": residual_low,
                "upper_residual_quantile": residual_high,
            },
        }
    if not _valid_cached_pack(pack, cache_key, (wind_cap, pv_cap)):
        raise ForecastDataError("LSTM produced an invalid or non-finite forecast package")
    _attach_forecast_diagnostics(
        pack, {"wind_kw": wh, "pv_kw": ph, "load_kw": lh, "_meta": meta, "weather": history.get("weather")},
        (wind_cap, pv_cap),
    )
    cached_json.write_text(
        json.dumps(pack, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return pack
