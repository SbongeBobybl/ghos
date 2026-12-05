import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import {escapeHtml,finiteNumber,formatNumber} from '../static/js/state.js';
import {STRESS_METRICS,STRESS_STAGES,metricValues,metricFigure,stressComparisonMarkup,stressDataTable,stageSummary} from '../static/js/stress-comparison.js';
const read=name=>readFileSync(new URL('../static/'+name,import.meta.url),'utf8');
const source=read('js/stress.js'),css=read('css/stress-layout.css');
const mock=(values,key='curtailment_kwh')=>Object.fromEntries(STRESS_STAGES.map((s,i)=>[s.key,{summary:{[key]:values[i]}}]));
function scope(extra={}) {
  const context=vm.createContext({escapeHtml,finiteNumber,formatNumber,STRESS_STAGES,stageSummary,
    stressComparisonMarkup,stressDataTable,legendHtml:()=>'',...extra});
  vm.runInContext(source.replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')+
    '\nthis.view=resultView;this.draw=drawResults;',context);
  return context;
}
test('eight metrics compare stages in fixed temporal order with original units',()=>{
  assert.equal(STRESS_METRICS.length,8);
  assert.deepEqual(STRESS_STAGES.map(s=>s.key),['base','unadjusted','optimized']);
  const payload=mock([0,121,121]);
  assert.deepEqual(metricValues(payload,STRESS_METRICS[1]),[0,121,121]);
  const markup=stressComparisonMarkup(payload);
  assert.equal((markup.match(/<figure /g)||[]).length,8);
  assert.match(markup,/121\.0 kWh/);
  assert.doesNotMatch(markup,/越高越好|越低越好|×1000|归一化|AC PASS/);
});
test('real zeros are zero markers and missing or nonfinite data are not invented zeros',()=>{
  const zero=metricFigure(mock([0,0,0]),STRESS_METRICS[1]);
  assert.equal((zero.match(/<circle /g)||[]).length,3);
  assert.equal((zero.match(/<rect /g)||[]).length,0);
  const absent=mock([null,'',Infinity]);
  assert.deepEqual(metricValues(absent,STRESS_METRICS[1]),[null,null,null]);
  assert.match(metricFigure(absent,STRESS_METRICS[1]),/暂无数值/);
  const partial=metricFigure(mock([null,0,5]),STRESS_METRICS[1]);
  assert.equal((partial.match(/<rect /g)||[]).length,1);
  assert.equal((partial.match(/<circle /g)||[]).length,1);
  assert.match(partial,/正常计划 —/);
});
test('equal numbers retain equal bar heights and signed values remain signed',()=>{
  const same=metricFigure(mock([121,121,121]),STRESS_METRICS[1]);
  const heights=[...same.matchAll(/<rect [^>]*height="([^"]+)"/g)].map(m=>Number(m[1]));
  assert.equal(new Set(heights).size,1);
  const negative=mock([-7,0,10]);
  assert.deepEqual(metricValues(negative,STRESS_METRICS[1]),[-7,0,10]);
  assert.match(metricFigure(negative,STRESS_METRICS[1]),/-7\.0/);
});
test('all stress types have one aligned Chinese heading and no status/flow boxes',()=>{
  const types=[['RENEWABLE_DROP','新能源骤降'],['RENEWABLE_SURGE','新能源激增'],['LOAD_SURGE','负荷跃升'],['STORAGE_LOW','储氢低库存'],['STORAGE_HIGH','储氢高库存']];
  const context=scope();
  for(const [type,name] of types) {
    const html=context.view({stress:{definition:{type}},optimized:{summary:{ac_passed:true}}});
    assert.match(html,new RegExp('<h2>'+name+'</h2>'));
    assert.doesNotMatch(html,/AC PASS|status-chip|stress-stage-flow|stress-kpi-rich|stress-title|RENEWABLE_|LOAD_SURGE|STORAGE_/);
    assert.equal((html.match(/<figure /g)||[]).length,8);
  }
  assert.match(context.view({stress:{name:'<script>'},optimized:{}}),/&lt;script&gt;/);
});
test('the closed detail table preserves data and uses strict check booleans',()=>{
  const payload={base:{summary:{ac_passed:'true'}},unadjusted:{summary:{ac_passed:false}},optimized:{summary:{ac_passed:true}}};
  const html=stressDataTable(payload);
  assert.match(html,/<details class="stress-data-details">/);
  assert.doesNotMatch(html,/<details[^>]*\bopen\b|AC PASS/);
  assert.match(html,/<td>未提供<\/td><td>未通过<\/td><td>通过<\/td>/);
  assert.match(scope().view(payload),/stress-result-header/);
  assert.match(scope().view({...payload,optimized:{summary:{ac_passed:false}}}),/重新优化未通过潮流校核/);
  assert.match(scope().view({optimized:{summary:{status:'TIME_LIMIT_NO_COMPLETED_PLAN'}}}),/重新优化未生成可用计划/);
});
test('time plots keep actual arrays, units and the same stage colors',()=>{
  const calls=[],heat=[];
  const context=scope({drawLineChart:(...args)=>calls.push(args),drawHeatmap:(...args)=>heat.push(args)});
  const payload=Object.fromEntries(STRESS_STAGES.map((s,i)=>[s.key,{
    visual:{labels:['00:00','01:00'],series:{renewable_used_kw:[i,3],electrolyzer_power_kw:[7,i],ac_voltage_min_pu:[.9+i*.01,1]},
      hydrogen:{inventory_kg:[180,190+i]},voltage_by_bus_pu:{1:[1,1]},line_loading_ratio:{'1-2':[null,.3]}},summary:{}}]));
  const saved=JSON.stringify(payload);
  context.draw({querySelector:id=>id},payload);
  assert.equal(calls.length,4);
  assert.equal(heat.length,2);
  for(const call of calls)assert.deepEqual(Array.from(call[2],d=>d.color),STRESS_STAGES.map(s=>s.color));
  assert.deepEqual(Array.from(calls[0][2][0].values),[0,3]);
  assert.equal(calls[2][3].unit,'p.u.');
  assert.equal(calls[2][3].min,undefined); // Actual low-voltage points cannot be clipped by a fixed 0.94 axis.
  assert.equal(heat[1][3][0][0],null);
  assert.equal(JSON.stringify(payload),saved);
});
test('desktop typography and layout overrides are scoped and loaded after legacy styles',()=>{
  assert.match(css,/stress-result-header h2[^}]*font-size:30px!important/);
  assert.match(css,/stress-bar-value[^}]*font-size:16px/);
  assert.match(css,/grid-template-columns:300px minmax\(0,1fr\)/);
  assert.match(css,/stress-comparison-grid[^}]*repeat\(2,minmax\(0,1fr\)\)/);
  for(const stage of STRESS_STAGES)assert.ok(css.includes('--stress-'+stage.key+':'+stage.color));
  const index=read('index.html');
  assert.ok(index.indexOf('css/stress-layout.css')>index.indexOf('css/rolling-controls.css'));
  assert.doesNotMatch(css,/#000\b|background:black|border-left:/);
  assert.doesNotMatch(source,/stress-method-mini|drawRadarChart|drawHorizontalBars|resilienceVector/);
});
