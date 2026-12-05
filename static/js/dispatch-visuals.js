// Pure view-models. Missing samples remain missing; stocks are not flow totals.
const number = value => value === null || value === undefined || typeof value === "string" && value.trim() === "" || typeof value === "boolean" ? null : Number.isFinite(Number(value)) ? Number(value) : null;
export function integrateSeries(values, periods, dt) {
  if (!Number.isInteger(periods) || periods <= 0 || !(dt > 0) || !Array.isArray(values) || values.length !== periods) return null;
  const samples = values.map(number);
  return samples.some(value => value === null) ? null : samples.reduce((a, b) => a + b, 0) * dt;
}
export function energyFlowSummary(result, scenario) {
  const periods = Number(scenario?.time?.periods), dt = number(scenario?.time?.step_hours);
  const m = result?.metrics || {}, s = result?.series || {}, h = result?.hydrogen || {};
  const total = values => integrateSeries(values, periods, dt);
  const metric = (key, values) => number(m[key]) ?? total(values);
  const acGrid = Array.isArray(s.ac_grid_net_kw) && total(s.ac_grid_net_kw) !== null ? s.ac_grid_net_kw.map(number) : null;
  const electrolysis = result ? metric("electrolyzer_energy_kwh", s.electrolyzer_power_kw) : null;
  const charge = result ? total(h.charge_kgph) : null;
  const discharged = result ? total(h.discharge_kgph) : null;
  const chargeEnergy = number(scenario?.hydrogen?.compressor_charge_kwh_per_kg);
  const dischargeEnergy = number(scenario?.hydrogen?.compressor_discharge_kwh_per_kg);
  // Native archives may omit the explicit series. Reconstruct with the same
  // charge/discharge expression used by the AC replay, never a guessed factor.
  const compressor = result ? number(m.compressor_energy_kwh) ?? total(h.compressor_power_kw ?? s.compressor_power_kw)
    ?? (charge !== null && discharged !== null && chargeEnergy !== null && dischargeEnergy !== null
      ? charge * chargeEnergy + discharged * dischargeEnergy : null) : null;
  const assets = scenario?.renewables || [];
  const availableParts = assets.map(asset => total(asset.available_kw));
  const available = assets.length && availableParts.every(value => value !== null) ? availableParts.reduce((a, b) => a + b, 0) : null;
  const baseLoads = (scenario?.buses || []).map(bus => number(bus.p_load_kw));
  const multipliers = scenario?.load_multiplier;
  const inputLoad = baseLoads.length && baseLoads.every(value => value !== null) && Array.isArray(multipliers)
    ? total(multipliers.map(value => number(value) === null ? null : baseLoads.reduce((a,b)=>a+b,0) * Number(value))) : null;
  const direct = total(h.direct_kgph);
  return {
    computed: Boolean(result), gridBasis: acGrid ? "ac" : "planned", hours: dt > 0 && periods > 0 ? dt * periods : null,
    renewable: result ? metric("renewable_used_kwh", s.renewable_used_kw) : available,
    gridImport: result ? acGrid ? total(acGrid.map(value=>Math.max(0,value))) : metric("grid_import_kwh", s.grid_import_kw) : null,
    gridExport: result ? acGrid ? total(acGrid.map(value=>Math.max(0,-value))) : metric("grid_export_kwh", s.grid_export_kw) : null,
    load: result ? metric("total_load_kwh", s.load_kw) : inputLoad,
    electrolysis, compressor,
    hydrogenEnergy: electrolysis !== null && compressor !== null ? electrolysis + compressor : null,
    production: result ? metric("hydrogen_production_kg", h.production_kgph) : null,
    charge,
    discharge: result ? discharged : null,
    direct: result ? direct : null,
    supplied: result ? total(h.served_kgph) ?? (direct !== null && discharged !== null ? direct + discharged : null) : null,
    inventory: result ? number(m.terminal_inventory_kg) ?? (Array.isArray(h.inventory_kg) && h.inventory_kg.length === periods ? number(h.inventory_kg.at(-1)) : null) : number(scenario?.hydrogen?.storage_initial_kg),
    curtailment: result ? metric("curtailment_kwh", s.renewable_curtailed_kw ?? s.curtailment_kw) : null,
    losses: result ? number(m.ac_total_loss_kwh) ?? metric("ac_losses_kwh", s.ac_losses_kw) : null,
  };
}
export function electrolyzerDispatch(result, scenario) {
  const periods = Number(scenario?.time?.periods), dt = number(scenario?.time?.step_hours);
  const byId = result?.electrolyzers || {};
  return ["ALK", "PEM"].map(kind => {
    const assets = (scenario?.electrolyzers || []).filter(asset => String(asset.kind).toUpperCase() === kind);
    const completePower = assets.every(asset => Array.isArray(byId[asset.id]?.power_kw) && byId[asset.id].power_kw.length === periods);
    const power = Array.from({length: Number.isInteger(periods) && periods > 0 ? periods : 0}, (_, t) => {
      if (!assets.length) return 0;
      if (!completePower) return null;
      const values = assets.map(asset => number(byId[asset.id]?.power_kw?.[t]));
      return values.some(value => value === null) ? null : values.reduce((a,b)=>a+b,0);
    });
    const production = assets.length ? assets.map(asset => integrateSeries(byId[asset.id]?.h2_kgph, periods, dt)) : [0];
    return { kind, count: assets.length, power, energy: integrateSeries(power, periods, dt),
      hydrogen: production.some(value => value === null) ? null : production.reduce((a,b)=>a+b,0) };
  });
}
