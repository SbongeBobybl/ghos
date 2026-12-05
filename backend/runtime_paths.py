"""Keep immutable bundle assets separate from persistent user data."""
from __future__ import annotations
import os
from pathlib import Path
import sys

RESOURCE_ROOT = Path(__file__).resolve().parent.parent

def runtime_data_dir() -> Path:
    explicit = os.environ.get("HGP_DATA_DIR")
    if explicit:
        return Path(explicit).expanduser().resolve()
    if getattr(sys, "frozen", False):
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            raise RuntimeError("LOCALAPPDATA is unavailable; set HGP_DATA_DIR explicitly")
        return Path(local) / "GHOS" / "var"
    return RESOURCE_ROOT / "var"
