import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {finiteNumber} from '../static/js/state.js';
const read=name=>readFileSync(new URL('../static/'+name,import.meta.url),'utf8');
const source=read('js/multiscale.js'),css=read('css/rolling-controls.css');

test('both rolling requests poll real backend progress and carry thread choice',()=>{
  const api=read('js/api.js');
  assert.match(api,/multiscale:.*progressiveRequest/);
  assert.match(api,/multiscaleLiveStep:.*progressiveRequest/);
  assert.equal((source.match(/onProgress: receiveRollingProgress/g)||[]).length,2);
  assert.equal((source.match(/parallel_threads: threads/g)||[]).length,2);
  assert.match(source,/beginMtsProgress\("multiscale", "读取当前数据/);
  assert.match(source,/multiscaleProgress\.operation = "multiscale_live"/);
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
