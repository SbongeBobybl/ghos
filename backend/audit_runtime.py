"""Lazy loader for the optional Pyomo + HiGHS mathematical-audit stack.

Normal platform startup and native C++ rolling control never import Pyomo,
highspy or NumPy through this module.  They are loaded only when a user
explicitly requests certified MILP/Pareto audit functionality.
"""
from __future__ import annotations

import importlib.util
from typing import Any


class CertifiedAuditError(RuntimeError):
    pass


class AuditEnvironmentMissing(CertifiedAuditError):
    pass


def audit_status() -> dict[str, Any]:
    required = ("pyomo", "highspy")
    missing = [name for name in required if importlib.util.find_spec(name) is None]
    return {
        "installed": not missing,
        "missing": missing,
        "install_command": "tools/setup/install_audit.bat",
        "lazy_loaded": True,
    }


def _require_optimizer():
    status = audit_status()
    if not status["installed"]:
        raise AuditEnvironmentMissing(
            "精确 MILP 复核环境尚未安装；请运行 tools/setup/install_audit.bat。在线 C++ 调度不受影响。"
        )
    try:
        from . import optimizer
    except Exception as exc:
        raise CertifiedAuditError(f"无法加载精确 MILP 复核模块: {exc}") from exc
    return optimizer


def optimize_certified(*args: Any, **kwargs: Any) -> dict[str, Any]:
    optimizer = _require_optimizer()
    try:
        return optimizer.optimize(*args, **kwargs)
    except optimizer.OptimizationError as exc:
        raise CertifiedAuditError(str(exc)) from exc


def run_pareto_certified(*args: Any, **kwargs: Any) -> dict[str, Any]:
    _require_optimizer()
    try:
        from .epsilon_optimizer import run_epsilon_pareto
        return run_epsilon_pareto(*args, **kwargs)
    except CertifiedAuditError:
        raise
    except Exception as exc:
        # Preserve controlled optimizer failures without importing the class at startup.
        raise CertifiedAuditError(str(exc)) from exc
