"""Causal quarter-hour forecasts issued in two-hour local-day blocks."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .data_hub import quarter_hour_baseline

ISSUE_STEPS = 8
FORECAST_STEPS = 16
MPC_STEPS = 8
DAY_STEPS = 96
CHANNELS = ("wind_kw", "pv_kw", "load_kw")


def build_intraday_issue(
    scenario: dict[str, Any],
    baseline: dict[str, list[float]],
    actual: dict[str, list[float]],
    observed: dict[str, list[bool]],
    start: int,
    *,
    weather: dict[str, dict[int, float]] | None = None,
    weather_metadata: dict[str, Any] | None = None,
    issued_at: datetime | None = None,
) -> dict[str, Any]:
    """Add decaying recent residuals to short-term weather or the approved baseline.

    A residual can contribute only if its interval was observed before this
    issue. The current interval's actuals are reserved for execution feedback.
    """
    end = start + FORECAST_STEPS
    caps = {
        f"{kind}_kw": sum(asset["rated_kw"] for asset in scenario["renewables"] if asset["kind"] == kind)
        for kind in ("wind", "pv")
    }
    issue: dict[str, Any] = {
        "start_index": start,
        "block_index": start // ISSUE_STEPS,
        "issued_at": issued_at.isoformat() if issued_at else None,
        "channel_sources": {},
        "observed_through": {},
    }
    if weather_metadata is not None:
        issue["weather"] = weather_metadata
    for channel in CHANNELS:
        weather_values = (weather or {}).get(channel, {})
        history = []
        available = observed.get(channel, ())
        for slot in range(max(0, start - ISSUE_STEPS), start):
            if slot >= len(available) or not available[slot]:
                continue
            reference = weather_values.get(slot)
            if reference is None:
                if weather_values:
                    continue  # Keep weather residuals on the same model basis.
                reference = baseline[channel][slot]
            history.append((slot, actual[channel][slot] - reference))

        # Recent errors estimate a local level and drift. Both corrections fade
        # towards the forecast baseline at longer lead times.
        weights = [0.75 ** (start - 1 - slot) for slot, _ in history]
        level = sum(weight * residual for weight, (_, residual) in zip(weights, history)) / sum(weights) if weights else 0.0
        drift = ((history[-1][1] - history[0][1]) / (history[-1][0] - history[0][0])) if len(history) > 1 else 0.0
        forecast_values = []
        for slot in range(start, end):
            lead = slot - start
            reference = weather_values.get(slot, baseline[channel][slot % DAY_STEPS])
            correction = 0.85 ** lead * (level + min(lead, 3) * drift * 0.5)
            value = 0.0 if channel == "pv_kw" and reference == 0 else max(0.0, reference + correction)
            forecast_values.append(min(value, caps.get(channel, float("inf"))))
        issue[channel] = forecast_values
        issue["channel_sources"][channel] = (
            "weather_bias_corrected" if weather_values and history else
            "weather" if weather_values else
            "observation_nowcast" if history else "day_ahead_fallback"
        )
        issue["observed_through"][channel] = history[-1][0] if history else None
    return issue


def replay_intraday_issues(scenario: dict[str, Any], forecast: dict[str, Any]) -> list[dict[str, Any]]:
    """Use only the already revealed portion of the existing replay trajectory."""
    native_load = sum(bus["p_load_kw"] for bus in scenario["buses"])
    hourly = {
        kind: {"forecast": [
            sum(asset["available_kw"][hour] for asset in scenario["renewables"] if asset["kind"] == kind)
            for hour in range(24)
        ]}
        for kind in ("wind", "pv")
    }
    hourly["load"] = {"forecast": [native_load * factor for factor in scenario["load_multiplier"]]}
    actual = quarter_hour_baseline(hourly)
    baseline = quarter_hour_baseline(forecast)
    observed = {channel: [True] * DAY_STEPS for channel in CHANNELS}
    return [
        build_intraday_issue(scenario, baseline, actual, observed, start)
        for start in range(0, DAY_STEPS, ISSUE_STEPS)
    ]
