"""Lightweight scientific-contract constants and deterministic hashing.

This module intentionally has no Pyomo/HiGHS/NumPy dependency.  Runtime API,
scenario management and the native C++ operational path can import it without
loading the optional mathematical-audit stack.
"""
from __future__ import annotations

import hashlib
import math
from decimal import Decimal
from typing import Any

MODEL_VERSION = "da-epsilon-milp-lindistflow-pwl-v3.0"
MULTIOBJECTIVE_VERSION = "epsilon-constraint-pareto-v1"
CASE_HASH_ALGORITHM = "typed-numeric-normalized-sha256-v1"
RESULT_DATA_CONTRACT_VERSION = "2.0-science-v1"


def _canonical_bytes(value: Any) -> bytes:
    if value is None:
        return b"n"
    if isinstance(value, bool):
        return b"b1" if value else b"b0"
    if isinstance(value, int):
        encoded = str(value).encode("ascii")
        return b"d" + str(len(encoded)).encode("ascii") + b":" + encoded
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("canonical hashing requires finite numbers")
        decimal_value = Decimal(str(value))
        number_text = "0" if decimal_value == 0 else format(decimal_value.normalize(), "f")
        encoded = number_text.encode("ascii")
        return b"d" + str(len(encoded)).encode("ascii") + b":" + encoded
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        return b"s" + str(len(encoded)).encode("ascii") + b":" + encoded
    if isinstance(value, (list, tuple)):
        return b"a" + str(len(value)).encode("ascii") + b":" + b"".join(_canonical_bytes(item) for item in value)
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("canonical hashing requires string object keys")
        return b"o" + str(len(value)).encode("ascii") + b":" + b"".join(
            _canonical_bytes(key) + _canonical_bytes(value[key]) for key in sorted(value)
        )
    raise TypeError(f"unsupported value in canonical hashing: {type(value).__name__}")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()
