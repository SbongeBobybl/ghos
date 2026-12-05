"""Standalone LSTM forecast worker for the optional PyTorch environment.

The Flask API can run from a lightweight Flask-only interpreter. This worker is
executed by the short-path LocalAppData forecast environment so importing PyTorch never becomes a web-startup dependency.
"""
from __future__ import annotations

import json
import sys

from .lstm_forecast import ForecastDataError, ForecastEnvironmentMissing, forecast_day_ahead


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        result = forecast_day_ahead(payload["scenario"], payload["history"])
        json.dump({"ok": True, "result": result}, sys.stdout, ensure_ascii=False, allow_nan=False)
        sys.stdout.write("\n")
        return 0
    except ForecastDataError as exc:
        json.dump({"ok": False, "kind": "data", "error": str(exc)}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 2
    except ForecastEnvironmentMissing as exc:
        json.dump({"ok": False, "kind": "environment", "error": str(exc)}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 3
    except Exception as exc:
        json.dump({"ok": False, "kind": "internal", "error": str(exc)}, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
