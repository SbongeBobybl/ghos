import test from 'node:test';
import assert from 'node:assert/strict';
import { csvCapacityBasis, forecastMatchesCapacity } from '../static/js/forecast-capacity.js';
import { store, workflowScenarioSignature, restoreWorkflowSnapshot } from '../static/js/state.js';

const scenario = () => ({ name: 'fixture', time: { periods: 24, step_hours: 1 },
  buses: [{id:1,p_load_kw:100}], branches: [], renewables: [{id:'WT',kind:'wind',bus:1,rated_kw:100}],
  electrolyzers: [], hydrogen: {storage_max_kg:1} });
const forecast = () => ({ renewable_capacity_contract: {version:'renewable-capacity-v1',mode:'absolute_power',wind_kw:100,pv_kw:0},
  wind:{forecast:Array(24).fill(50)}, pv:{forecast:Array(24).fill(0)}, load:{forecast:Array(24).fill(100)} });

test('legacy and pre-expansion forecasts are not considered ready', () => {
  const s = scenario();
  assert.equal(forecastMatchesCapacity(s, forecast()), true);
  s.renewables[0].rated_kw = 200;
  assert.equal(forecastMatchesCapacity(s, forecast()), false);
  assert.equal(forecastMatchesCapacity(s, {wind:{forecast:[50]}}), false);
});
test('workflow signature covers ratings, branch limits and hydrogen capacity', () => {
  const s = scenario(), original = workflowScenarioSignature(s);
  const changed = structuredClone(s); changed.renewables[0].rated_kw = 200;
  assert.notEqual(workflowScenarioSignature(changed), original);
  changed.renewables[0].rated_kw = 100; changed.hydrogen.storage_max_kg = 2;
  assert.notEqual(workflowScenarioSignature(changed), original);
  assert.equal(workflowScenarioSignature({...s,time:{step_hours:1,periods:24}}), original);
});
test('CSV capacity basis is explicit and constant over the entire window', () => {
  const header=['wind_kw','wind_capacity_kw','pv_capacity_kw'];
  assert.equal(csvCapacityBasis(header,['50,100,0','40,100,0']).wind_kw,100);
  assert.throws(()=>csvCapacityBasis(['wind_kw'],['50']));
  assert.throws(()=>csvCapacityBasis(header,['50,,0']));
  assert.throws(()=>csvCapacityBasis(header,['50,100,0','40,200,0']));
});
test('capacity-only edits invalidate forecasts and all executed plans', () => {
  const s=scenario(); store.set({scenario:s,forecastResult:forecast(),dayAheadPlan:{run_id:'old'},multiscaleResult:{status:'OK'}});
  const changed=structuredClone(s); changed.renewables[0].rated_kw=200;
  store.set({scenario:changed});
  assert.equal(store.get().forecastResult,null); assert.equal(store.get().dayAheadPlan,null);
  assert.equal(store.get().multiscaleResult,null);
});
test('a dispatch finishing after topology edits cannot attach its old result to the new scene', () => {
  const old=scenario(), changed=structuredClone(old); changed.renewables[0].rated_kw=200;
  store.set({scenario:changed});
  store.set({result:{status:'AC_FEASIBLE_NATIVE'},resultOrigin:'new',resultScenario:old,dayAheadPlan:{run_id:'old'}});
  assert.equal(store.get().result,null); assert.equal(store.get().dayAheadPlan,null);
});
test('snapshot with matching IDs but changed capacity cannot restore a stale plan', () => {
  const s=scenario(), changed=structuredClone(s); changed.renewables[0].rated_kw=200;
  globalThis.sessionStorage={getItem:()=>JSON.stringify({signature:workflowScenarioSignature(s),forecastResult:forecast(),dayAheadPlan:{run_id:'old'}})};
  assert.deepEqual(restoreWorkflowSnapshot(changed),{});
  delete globalThis.sessionStorage;
});
