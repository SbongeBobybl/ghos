"""Mechanical upgrade of the bundled synthetic sample, never operational data."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.forecast_capacity import capacity_basis, power_history_sha256
from backend.scenario import default_scenario


def main():
    path = ROOT / "static/data/simulation_history_sample.json"
    history = json.loads(path.read_text(encoding="utf-8"))
    meta = history["_meta"]
    if meta.get("source") != "simulation_sample_not_measured":
        raise RuntimeError("This upgrade only accepts the bundled synthetic sample")
    if meta.get("renewable_capacity_basis"):
        print("Synthetic sample already has a capacity basis")
        return
    # This asset identifies S01 1.30 as its original research calibration.
    basis = capacity_basis(default_scenario(), "simulation_capacity_factor")
    original_sha = power_history_sha256(history)
    clipped = {}
    for key in ("wind_kw", "pv_kw"):
        clipped[key] = sum(value > basis[key] for row in history[key] for value in row)
        history[key] = [[min(value, basis[key]) for value in row] for row in history[key]]
    meta.update({
        "source_type": "simulation", "renewable_capacity_basis": basis,
        "sample_model": "bounded_same_kind_unit_capacity_profiles",
        "legacy_sample_adjustment": {
            "method": "bound_existing_synthetic_power_to_S01_nameplate",
            "original_power_sha256": original_sha, "bounded_hour_counts": clipped,
        },
    })
    path.write_text(json.dumps(history, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(json.dumps({"basis": basis, "bounded_hour_counts": clipped, "source": meta["source"]}))


if __name__ == "__main__":
    main()
