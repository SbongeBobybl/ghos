import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {finiteNumber} from '../static/js/state.js';
const read=name=>readFileSync(new URL('../static/'+name,import.meta.url),'utf8');
const source=read('js/multiscale.js'),css=read('css/rolling-controls.css');

test('live net power leaves missing slots blank and separates forecast load from observations', () => {
  const context = vm.createContext({finiteNumber});
  vm.runInContext(source.replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')
    +'\nthis.net = result => JSON.stringify(rollingObservedNet(result));', context);
  const actual = {wind_kw:[40, 0, 15], pv_kw:[5, 0, 0], load_kw:[70, 10, 20]};
  const slot_observed = {wind_kw:[false, true, true], pv_kw:[false, true, true], load_kw:[false, false, true]};
  const result = {labels:["00:00","00:15","00:30"], actual, live:{provenance:{slot_observed}}};
  assert.deepEqual(JSON.parse(context.net(result)), {full:[null, null, -5], partial:[null, -10, null]});
  assert.deepEqual(JSON.parse(context.net({...result, live:{}})), {full:[null, null, null], partial:[null, null, null]});
});

test('both rolling requests poll real backend progress and carry thread choice',()=>{
  const api=read('js/api.js');
  assert.match(api,/multiscale:.*progressiveRequest/);
  assert.match(api,/multiscaleLiveStep:.*progressiveRequest/);
  assert.equal((source.match(/onProgress: receiveRollingProgress/g)||[]).length,2);
  assert.equal((source.match(/parallel_threads: threads/g)||[]).length,2);
  assert.match(source,/beginMtsProgress\("multiscale", "读取当前数据/);
  assert.match(source,/multiscaleProgress\.operation = "multiscale_live"/);
});

test('live plot retains the whole day and excludes forecasts before their publication', () => {
  const context = vm.createContext({finiteNumber});
  vm.runInContext(source.replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')
    +'\nthis.outlook = (result,index) => JSON.stringify(publishedRollingNet(result,index));', context);
  const day_ahead_forecast = {wind_kw:Array(24).fill(15), pv_kw:Array(24).fill(0), load_kw:Array(24).fill(50)};
  const issue = {start_index: 1, wind_kw:Array.from({length:16},(_,i)=>12+2*i), pv_kw:Array(16).fill(0),
    load_kw:Array(16).fill(50), channel_sources:{wind_kw:"weather"}};
  const futureIssue = {...issue, start_index: 8, wind_kw:Array(16).fill(400)};
  const plot = JSON.parse(context.outlook({labels:["00:00","00:15"], day_ahead_forecast,
    intraday_forecast_issues:[issue,futureIssue]},1));
  assert.equal(plot.labels.at(-1), "23:45");
  assert.deepEqual(plot.issued.slice(0,4),[null,-38,-36,-34]);
  assert.equal(plot.issued[8],-24);
  assert.equal(plot.issued[17],null);
  assert.equal(plot.forecast.wind_kw.at(-1),15);
  const midnight = JSON.parse(context.outlook({labels:[], day_ahead_forecast,
    intraday_forecast_issues:[{...issue,start_index:88}]},95));
  assert.equal(midnight.labels.at(-1),"次日 01:45");
  assert.equal(midnight.forecast.wind_kw[96],null);
  assert.equal(midnight.issued[96],-22);
});
test('measured snapshots update in place without percent fabrication',()=>{
  let seen;
  const context=vm.createContext({finiteNumber,document:{},Date,syncOperationProgress:(root,id,s)=>{seen=s;}});
  vm.runInContext(source.replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')
    +'\nthis.receive=receiveRollingProgress;',context);
  context.receive({state:'running',percent:37.2,completed_units:31,total_units:96,stage_label:'actual stage'});
  assert.equal(seen.percent,37.2);
  assert.equal(seen.completed_units,31);
  assert.equal(seen.client_pending,undefined);
});
test('expanded controls have a dedicated compact grid and one percent input shell',()=>{
  assert.match(source,/rolling-control-bar/);
  assert.match(source,/rolling-options-grid/);
  assert.match(source,/id="mtsThreads"/);
  assert.match(source,/class="rolling-actions"/);
  assert.match(css,/grid-template-columns:repeat\(3,minmax\(140px,1fr\)\) minmax\(260px,1\.5fr\)/);
  assert.match(css,/rolling-number input[^}]*border:0!important/);
  assert.match(css,/rolling-options:not\(\[open\]\).*display:none!important/);
  assert.doesNotMatch(css,/#000\b|background:black|border-left:/);
});
