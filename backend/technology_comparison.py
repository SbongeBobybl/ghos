"""Transparent role comparison for battery storage and product-coupled hydrogen.

This module deliberately does not manufacture an overall winner.  The native
dispatch results answer the 24-hour operating question.  This calculation adds
the technology-role boundary that a single-day dispatch cannot show: battery
storage is a short-duration electricity service, while the platform's hydrogen
chain is a flexible electrical load coupled to a storable saleable product.
"""
from __future__ import annotations

import math
from typing import Any


MODEL_VERSION = "storage-role-boundary-v1.1-laboratory-index"
H2_LHV_KWH_PER_KG = 33.33


SOURCE_CATALOG = {
    "nrel_2019_component_costs": {
        "organization": "National Renewable Energy Laboratory (NREL)",
        "title": "Energy Storage: Days of Service",
        "publication_year": 2019,
        "url": "https://www.nrel.gov/docs/fy19osti/73520.pdf",
        "used_for": [
            "battery charging/storage/discharging component costs",
            "hydrogen-product charging component cost",
        ],
        "scope": "source-year component capital-cost inputs; not technology performance",
    },
    "nrel_atb_2024_battery_technology": {
        "organization": "National Renewable Energy Laboratory (NREL)",
        "title": "2024 Annual Technology Baseline: Utility-Scale Battery Storage",
        "publication_year": 2024,
        "url": "https://atb.nrel.gov/electricity/2024/2023/utility-scale_battery_storage",
        "used_for": [
            "battery round-trip efficiency",
            "battery calendar life",
            "battery fixed O&M convention",
        ],
        "scope": "battery technology assumptions; not the 2019 component-cost vector",
    },
    "pimm_2020_self_discharge_model": {
        "organization": "University of Sheffield / peer-reviewed case study",
        "title": "Community energy storage: A case study in the UK using a linear programming method",
        "publication_year": 2020,
        "url": "https://eprints.whiterose.ac.uk/id/eprint/155261/1/PimmAJ%20et%20al%20-%20Community%20energy%20storage%20preprint.pdf",
        "used_for": ["battery self-discharge modelling assumption"],
        "scope": "published case-study parameter; not a universal cell specification",
    },
    "laboratory_index_35_usd_per_kg_h2": {
        "organization": "platform laboratory-study boundary",
        "title": "Hydrogen inventory coefficient for the component-cost index",
        "publication_year": None,
        "url": None,
        "used_for": ["35 USD/kg_H2 hydrogen inventory coefficient"],
        "scope": (
            "study coefficient supplied for this comparison; not a verbatim "
            "NREL tank quotation and not a current procurement price"
        ),
    },
}

# Source-year planning inputs.  They are returned to the client verbatim and
# must never be silently interpreted as current procurement prices.  The
# hydrogen storage coefficient is an explicit laboratory-study coefficient,
# not a verbatim conversion of the NREL table and not an LCOS input set.
PLANNING_ASSUMPTIONS = {
    "battery": {
        "charging_power_cost_usd_per_kw": 196.0,
        "storage_cost_usd_per_kwh": 218.0,
        "discharging_power_cost_usd_per_kw": 60.0,
        "roundtrip_efficiency": 0.85,
        "self_discharge_pct_per_day": 0.30,
        "calendar_life_years": 15.0,
        "fixed_om_pct_capex_per_year": 2.5,
        "cost_source_id": "nrel_2019_component_costs",
        "technology_source_id": "nrel_atb_2024_battery_technology",
        "self_discharge_source_id": "pimm_2020_self_discharge_model",
    },
    "hydrogen_product": {
        "charging_power_cost_usd_per_kw": 942.0,
        "storage_cost_usd_per_kg_h2": 35.0,
        "discharging_power_cost_usd_per_kw": None,
        "cost_source_id": "nrel_2019_component_costs",
        "storage_coefficient_source_id": "laboratory_index_35_usd_per_kg_h2",
        "storage_coefficient_scope": (
            "laboratory component-index coefficient in USD/kg_H2; it is not a "
            "verbatim NREL tank quotation and is not an LCOS parameter"
        ),
        "boundary": (
            "electrolyzer plus product inventory; discharge/fuel-cell block is "
            "excluded because the platform supplies hydrogen product"
        ),
    },
}


def _finite(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    number = float(value)
    return number if math.isfinite(number) else default


def _rated_power(asset: dict[str, Any]) -> float:
    points = asset.get("breakpoints") if isinstance(asset.get("breakpoints"), list) else []
    values = [_finite(point.get("p_kw")) for point in points if isinstance(point, dict)]
    return max(values, default=0.0)


def _rated_hydrogen(asset: dict[str, Any]) -> float:
    points = asset.get("breakpoints") if isinstance(asset.get("breakpoints"), list) else []
    values = [_finite(point.get("h2_kgph")) for point in points if isinstance(point, dict)]
    return max(values, default=0.0)


def build_storage_role_comparison(scenario: dict[str, Any]) -> dict[str, Any]:
    """Return auditable duration-cost-index and service-boundary metrics.

    The cost curves are deliberately *not* LCOS.  They are source-year component
    cost indices normalized to one source-side electrical kW.  They are not
    mixed into the native optimizer's CNY operating objective and are never used
    to rank unlike services as a single scalar score.
    """
    if not isinstance(scenario, dict):
        raise TypeError("scenario must be an object")

    electrolyzers = [item for item in scenario.get("electrolyzers", []) if isinstance(item, dict)]
    rated_power_kw = sum(_rated_power(item) for item in electrolyzers)
    rated_h2_kgph = sum(_rated_hydrogen(item) for item in electrolyzers)
    if rated_power_kw <= 0 or rated_h2_kgph <= 0:
        electrolysis_efficiency_lhv = None
        electrolysis_efficiency_kg_per_kwh_e = None
    else:
        electrolysis_efficiency_kg_per_kwh_e = rated_h2_kgph / rated_power_kw
        electrolysis_efficiency_lhv = (
            electrolysis_efficiency_kg_per_kwh_e * H2_LHV_KWH_PER_KG
        )

    hydrogen = scenario.get("hydrogen") if isinstance(scenario.get("hydrogen"), dict) else {}
    storage_min_kg = _finite(hydrogen.get("storage_min_kg"))
    storage_max_kg = _finite(hydrogen.get("storage_max_kg"))
    usable_storage_kg = max(0.0, storage_max_kg - storage_min_kg)
    chemical_storage_kwh = usable_storage_kg * H2_LHV_KWH_PER_KG
    electrical_fill_kwh = (
        usable_storage_kg / electrolysis_efficiency_kg_per_kwh_e
        if electrolysis_efficiency_kg_per_kwh_e is not None
        and electrolysis_efficiency_kg_per_kwh_e > 0
        else None
    )
    installed_absorption_hours = (
        electrical_fill_kwh / rated_power_kw
        if electrical_fill_kwh is not None and rated_power_kw > 0
        else None
    )
    demand = [_finite(value) for value in hydrogen.get("demand_kgph", [])]
    mean_demand_kgph = sum(demand) / len(demand) if demand else 0.0
    product_autonomy_hours = usable_storage_kg / mean_demand_kgph if mean_demand_kgph > 0 else None
    hourly_loss = min(0.999999, max(0.0, _finite(hydrogen.get("hourly_loss_fraction"))))
    hydrogen_loss_pct_per_day = 100.0 * (1.0 - (1.0 - hourly_loss) ** 24)

    battery = PLANNING_ASSUMPTIONS["battery"]
    h2 = PLANNING_ASSUMPTIONS["hydrogen_product"]
    durations = list(range(1, 169))
    duration_curve = []
    for hours in durations:
        battery_cost_index = (
            battery["charging_power_cost_usd_per_kw"]
            + battery["discharging_power_cost_usd_per_kw"]
            + battery["storage_cost_usd_per_kwh"] * hours
        )
        hydrogen_storage_index = (
            h2["storage_cost_usd_per_kg_h2"]
            * electrolysis_efficiency_kg_per_kwh_e
            * hours
            if electrolysis_efficiency_kg_per_kwh_e is not None
            else None
        )
        hydrogen_cost_index = (
            h2["charging_power_cost_usd_per_kw"] + hydrogen_storage_index
            if hydrogen_storage_index is not None
            else None
        )
        duration_curve.append({
            "duration_hours": hours,
            # Compatibility names are retained; the normalization object below
            # defines these values as component indices, never LCOS.
            "battery_capex_usd_per_kw": battery_cost_index,
            "hydrogen_product_capex_usd_per_kw": hydrogen_cost_index,
            "battery_component_cost_index_usd_per_kw_e": battery_cost_index,
            "hydrogen_product_component_cost_index_usd_per_kw_e": hydrogen_cost_index,
            "hydrogen_storage_component_usd_per_kw_e": hydrogen_storage_index,
            "normalization_basis": "source_side_kw_e",
        })

    battery_fixed = battery["charging_power_cost_usd_per_kw"] + battery["discharging_power_cost_usd_per_kw"]
    hydrogen_duration_slope = (
        h2["storage_cost_usd_per_kg_h2"] * electrolysis_efficiency_kg_per_kwh_e
        if electrolysis_efficiency_kg_per_kwh_e is not None
        else None
    )
    crossover_denominator = (
        battery["storage_cost_usd_per_kwh"] - hydrogen_duration_slope
        if hydrogen_duration_slope is not None
        else None
    )
    crossover = (
        (h2["charging_power_cost_usd_per_kw"] - battery_fixed) / crossover_denominator
        if crossover_denominator is not None and crossover_denominator > 0
        else None
    )

    raw_storage_units = int(_finite(hydrogen.get("storage_units"), 1.0))
    parallel_storage_units = max(1, raw_storage_units)

    return {
        "model_version": MODEL_VERSION,
        "scope": "planning role boundary; separate from the native 24-hour dispatch objective",
        "ranking_policy": "no overall winner across unlike services",
        "service_boundary": {
            "battery": "short-duration electricity shifting and fast grid response; does not satisfy hydrogen-product demand",
            "hydrogen_product": "renewable absorption, hydrogen production and long-duration product inventory; not an electricity round-trip model",
        },
        "assumptions": PLANNING_ASSUMPTIONS,
        "source_catalog": SOURCE_CATALOG,
        "source_metadata": {
            "catalog": SOURCE_CATALOG,
            "is_lcos_source_set": False,
            "currency_year_harmonized": False,
            "cost_use": "component-cost index only",
            "warning": (
                "cost and technology parameters retain their reported source "
                "years; cross-source USD values are not a procurement quote, "
                "bankable estimate, or LCOS comparison"
            ),
        },
        "normalization": {
            "metric_name": "overnight_component_cost_index",
            "is_lcos": False,
            "power_basis": "one source-side kW_e of electrical input capacity",
            "hydrogen_mass_basis": (
                "electrolysis_efficiency_kg_h2_per_kwh_e multiplied by duration_hours"
            ),
            "currency_basis": (
                "reported source-year USD; values from different sources or years "
                "are not inflation-adjusted or currency-year harmonized"
            ),
            "permitted_interpretation": (
                "laboratory component-cost index for duration sensitivity only"
            ),
            "excluded_from_index": [
                "financing and discount rate",
                "utilization and cycle count",
                "electricity purchase cost",
                "replacement schedule",
                "degradation and salvage value",
                "harmonized fixed and variable O&M",
                "delivered-energy denominator",
            ],
        },
        "installed_hydrogen_system": {
            "electrolyzer_power_kw": rated_power_kw,
            "rated_hydrogen_kgph": rated_h2_kgph,
            "electrolysis_efficiency_lhv": electrolysis_efficiency_lhv,
            "electrolysis_efficiency_kg_h2_per_kwh_e": electrolysis_efficiency_kg_per_kwh_e,
            "usable_storage_kg": usable_storage_kg,
            "chemical_storage_kwh_h2": chemical_storage_kwh,
            "equivalent_absorption_duration_hours": installed_absorption_hours,
            "product_autonomy_hours": product_autonomy_hours,
            "inventory_loss_pct_per_day": hydrogen_loss_pct_per_day,
            "parallel_storage_units": parallel_storage_units,
            "solver_inventory_aggregation": "single_aggregated_inventory",
        },
        "storage_scope": {
            "storage_units_semantics": "parallel-vessel display metadata only",
            "optimization_inventory": "single_aggregated_inventory",
            "solver_capacity_multiplier": 1.0,
            "aggregate_fields": [
                "storage_min_kg",
                "storage_max_kg",
                "storage_initial_kg",
                "storage_terminal_min_kg",
                "storage_charge_limit_kgph",
                "storage_discharge_limit_kgph",
            ],
            "note": (
                "storage_units=3 depicts three parallel vessels; the optimizer "
                "uses the scenario inventory and flow limits once and does not "
                "multiply them by the vessel count"
            ),
        },
        "battery_reference": {
            "duration_hours": 4.0,
            "roundtrip_efficiency": battery["roundtrip_efficiency"],
            "self_discharge_pct_per_day": battery["self_discharge_pct_per_day"],
            "calendar_life_years": battery["calendar_life_years"],
            "fixed_om_pct_capex_per_year": battery["fixed_om_pct_capex_per_year"],
            "hydrogen_product_service": False,
        },
        "duration_cost_curve": duration_curve,
        "cost_crossover_hours": crossover,
        "formulae": {
            "battery_component_cost_index": (
                "196 USD/kW_e + 60 USD/kW_e + "
                "218 USD/kWh_e × duration_h"
            ),
            "hydrogen_product_component_cost_index": (
                "942 USD/kW_e + 35 USD/kg_H2 × "
                "electrolysis_efficiency_kg_H2_per_kWh_e × duration_h"
            ),
            "electrolysis_efficiency_kg_h2_per_kwh_e": (
                "rated_hydrogen_kgph / rated_electrolyzer_power_kw"
            ),
            "electrolysis_efficiency_lhv": (
                "electrolysis_efficiency_kg_H2_per_kWh_e × 33.33 kWh_LHV/kg_H2"
            ),
            "not_lcos": (
                "no annualization or delivered-energy denominator is applied; "
                "mixed source-year USD are retained only as a component-cost index"
            ),
            "hydrogen_loss_per_day": "100 × [1 - (1 - hourly_loss_fraction)^24]",
            "product_autonomy": "usable_storage_kg / mean_hydrogen_demand_kgph",
        },
    }
