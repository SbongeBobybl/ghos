import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { buildRealtimeState } from '../static/js/realtime-state.js';

const scenario = {
  electrolyzers: [
    {id:'ALK-22',kind:'ALK',breakpoints:[{p_kw:81},{p_kw:405}]},
    {id:'ALK-30',kind:'ALK',breakpoints:[{p_kw:99},{p_kw:495}]},
    {id:'PEM-24',kind:'PEM',breakpoints:[{p_kw:24},{p_kw:240}]},
    {id:'PEM-33',kind:'PEM',breakpoints:[{p_kw:36},{p_kw:360}]},
  ],
};
const fixture = () => ({
  labels:['10:30'],scenario_snapshot:structuredClone(scenario),case_sha256:'fixture-case',run_id:'rolling-run',
  schedules:{intraday_alk_kw:[448],intraday_pem_kw:[377],intraday_electrolyzer_power_kw:{'ALK-22':[201.6],'ALK-30':[246.4],'PEM-24':[150.8],'PEM-33':[226.2]}},
});

test('448 kW ALK total initializes both physical assets, not first asset',()=>{
  const state=buildRealtimeState(scenario,fixture(),0);
  assert.deepEqual(state.electrolyzer_power_kw,{'ALK-22':201.6,'ALK-30':246.4,'PEM-24':150.8,'PEM-33':226.2});
  assert.equal(state.source_case_sha256,'fixture-case');assert.equal(state.time_label,'10:30');
});
test('object ordering has no bearing on snapshot equality',()=>{
  const copy={electrolyzers:scenario.electrolyzers.map(a=>({breakpoints:a.breakpoints,kind:a.kind,id:a.id}))};
  assert.doesNotThrow(()=>buildRealtimeState(copy,fixture(),0));
});
test('edited capacity cannot borrow a stale replay state',()=>{
  const edited=structuredClone(scenario);edited.electrolyzers[0].breakpoints[1].p_kw=400;
  assert.throws(()=>buildRealtimeState(edited,fixture(),0),/场景快照不一致/);
});
test('legacy aggregate-only output fails clearly without capacity-proportional guessing',()=>{
  const result=fixture();delete result.schedules.intraday_electrolyzer_power_kw;
  assert.throws(()=>buildRealtimeState(scenario,result,0),/缺少逐设备执行记录/);
});
test('out-of-range, invalid and missing actuator values are rejected, never clipped or zero-filled',()=>{
  for(const value of [448,NaN,null,'201.6',-1]) {
    const result=fixture();result.schedules.intraday_electrolyzer_power_kw['ALK-22'][0]=value;
    assert.throws(()=>buildRealtimeState(scenario,result,0));
  }
  const result=fixture();delete result.schedules.intraday_electrolyzer_power_kw['ALK-30'];
  assert.throws(()=>buildRealtimeState(scenario,result,0),/设备清单不一致/);
});
test('aggregate and per-asset traces must agree at the selected instant',()=>{
  const result=fixture();result.schedules.intraday_alk_kw[0]=450;
  assert.throws(()=>buildRealtimeState(scenario,result,0),/逐设备功率与总功率不一致/);
});
test('replay index and trace length are validated',()=>{
  assert.throws(()=>buildRealtimeState(scenario,fixture(),1),/回放时刻无效/);
  const result=fixture();result.schedules.intraday_electrolyzer_power_kw['PEM-33'].push(1);
  assert.throws(()=>buildRealtimeState(scenario,result,0),/序列不完整/);
});
test('call site uses immutable result snapshot and bounded duplicate-error feedback',()=>{
  const code=readFileSync(new URL('../static/js/multiscale.js',import.meta.url),'utf8');
  assert.match(code,/buildRealtimeState\(state\.scenario, result, idx\)/);
  assert.match(code,/api\.realtime\(result\.scenario_snapshot, engineState/);
  assert.doesNotMatch(code,/alkAssigned|pemAssigned/);
  assert.match(code,/Date\.now\(\) - lastRealtimeError\.at > 3000/);
});
