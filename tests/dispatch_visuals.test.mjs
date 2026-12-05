import test from 'node:test';
import assert from 'node:assert/strict';
import { energyFlowSummary, electrolyzerDispatch, integrateSeries } from '../static/js/dispatch-visuals.js';
import { operationProgressMarkup } from '../static/js/state.js';

const scenario = {time:{periods:2,step_hours:.25},renewables:[{available_kw:[100,200]}],buses:[{p_load_kw:40}],load_multiplier:[1,2],hydrogen:{storage_initial_kg:180},electrolyzers:[{id:'a',kind:'ALK'},{id:'p',kind:'PEM'}]};
test('energy totals integrate the real time step, not an assumed hour',()=> {
  assert.equal(integrateSeries([100,200],2,.25),75);
  const view = energyFlowSummary(null,scenario);
  assert.equal(view.renewable,75); assert.equal(view.load,30);
  assert.equal(view.inventory,180); assert.equal(view.gridImport,null);
  assert.equal(view.electrolysis,null); assert.equal(view.supplied,null);
});
test('missing or short time series do not become zero or partial totals',()=> {
  for (const samples of [[100,null],[100],[100,''],[100,'  '],[100,true],[]]) assert.equal(integrateSeries(samples,2,.25),null);
  assert.equal(integrateSeries([0,0],2,.25),0);
  assert.equal(energyFlowSummary({series:{grid_import_kw:[100,null]}},scenario).gridImport,null);
});
test('inventory is a stock; direct plus discharge supplies demand',()=> {
  const view = energyFlowSummary({hydrogen:{direct_kgph:[4,8],discharge_kgph:[2,2],charge_kgph:[10,0],inventory_kg:[182,179]},metrics:{hydrogen_production_kg:5}},scenario);
  assert.equal(view.direct,3); assert.equal(view.discharge,1); assert.equal(view.supplied,4);
  assert.equal(view.charge,2.5); assert.equal(view.inventory,179); assert.equal(view.production,5);
});
test('reported zero metrics remain zero rather than falling through',()=> {
  assert.equal(energyFlowSummary({metrics:{grid_import_kwh:0},series:{grid_import_kw:[100,200]}},scenario).gridImport,0);
});
test('AC imports and exports are integrated separately, not netted over time',()=> {
  const view = energyFlowSummary({metrics:{grid_import_kwh:999},series:{ac_grid_net_kw:[100,-40],electrolyzer_power_kw:[100,100]},hydrogen:{compressor_power_kw:[2,6]}},scenario);
  assert.equal(view.gridBasis,'ac'); assert.equal(view.gridImport,25); assert.equal(view.gridExport,10);
  assert.equal(view.electrolysis,50); assert.equal(view.compressor,2); assert.equal(view.hydrogenEnergy,52);
});
test('native archives reconstruct compression from actual schedules and configured factors',()=> {
  const nativeScenario = {...scenario,hydrogen:{compressor_charge_kwh_per_kg:2.2,compressor_discharge_kwh_per_kg:.1}};
  const result = {hydrogen:{charge_kgph:[10,2],discharge_kgph:[0,4]},series:{electrolyzer_power_kw:[100,100]}};
  const view = energyFlowSummary(result,nativeScenario);
  assert.ok(Math.abs(view.compressor-6.7)<1e-9); assert.ok(Math.abs(view.hydrogenEnergy-56.7)<1e-9);
  assert.equal(energyFlowSummary(result,scenario).compressor,null);
  assert.equal(energyFlowSummary({...result,hydrogen:{...result.hydrogen,charge_kgph:[10,null]}},nativeScenario).compressor,null);
});
test('ALK / PEM data sums each actual asset; incomplete groups stay missing',()=> {
  const result = {electrolyzers:{a:{power_kw:[100,200],h2_kgph:[2,4]},p:{power_kw:[80,120],h2_kgph:[1,2]}}};
  const groups = electrolyzerDispatch(result,scenario);
  assert.deepEqual(groups.map(g=>g.energy),[75,50]);
  assert.deepEqual(groups.map(g=>g.hydrogen),[1.5,.75]);
  const missing = electrolyzerDispatch({electrolyzers:{a:result.electrolyzers.a}},scenario);
  assert.deepEqual(missing[1].power,[null,null]); assert.equal(missing[1].energy,null);
  const extra = electrolyzerDispatch({electrolyzers:{...result.electrolyzers,a:{power_kw:[100,200,300]}}},scenario);
  assert.deepEqual(extra[0].power,[null,null]); assert.equal(extra[0].energy,null);
});
test('absent device type is an explicit zero, not a fabricated active device',()=> {
  const groups = electrolyzerDispatch({}, {...scenario,electrolyzers:[]});
  assert.deepEqual(groups.map(g=>g.count),[0,0]);
  assert.deepEqual(groups.map(g=>g.power),[[0,0],[0,0]]);
});
test('a failed computation reports stopped, not still computing',()=> {
  const markup = operationProgressMarkup({state:'failed',stage_label:'连接失败',client_pending:true,percent:null});
  assert.match(markup,/data-progress-percent>已中止/);
  assert.doesNotMatch(markup,/data-progress-percent>计算中/);
  assert.doesNotMatch(markup,/aria-valuenow=/);
});
