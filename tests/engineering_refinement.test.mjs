import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { voltageObjectiveSpec, voltageObjectiveValue } from '../static/js/objective-semantics.js';
import { forecastQualityReview, windResourceDiagnostics } from '../static/js/forecast-diagnostics.js';
import { finiteNumber, formatNumber, escapeHtml } from '../static/js/state.js';

const read = name => readFileSync(new URL(`../static/${name}`,import.meta.url),'utf8');
const css = read('css/interface-polish.css');
const optimizer = read('js/optimizer.js');
const context = vm.createContext({ finiteNumber, formatNumber, escapeHtml, voltageObjectiveSpec, voltageObjectiveValue });
vm.runInContext(optimizer.replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')+'\nthis.panel=paretoPanel;this.restorePareto=restoreParetoDisclosure;this.rememberPareto=(result,open)=>paretoDisclosureState.set(result,open);',context);

test('declared native voltage objective units supersede the historical misleading key',()=>{
  const result={objective_definitions:{voltage_deviation_pu_h:{unit:'p.u.·h',definition:'Σ|V−1|Δt',basis:'linearized_network_search'}}};
  assert.equal(voltageObjectiveSpec(result).unit,'p.u.·h');
  assert.equal(voltageObjectiveValue({voltage_deviation_pu_h:0,voltage_deviation_pu2h:9}),0);
});
test('legacy native archives retain correct units; unknown engines are not guessed',()=>{
  assert.equal(voltageObjectiveSpec({status:'AC_FEASIBLE_NATIVE'}).unit,'p.u.·h');
  assert.equal(voltageObjectiveSpec({}).unit,'未标注单位');
});
test('truthy string AC markers do not claim candidate validation',()=>{
  const point={id:'G1',objectives:{dispatch_cost_yuan:100,curtailment_kwh:0,voltage_deviation_pu2h:12.3},ac_snapshot:{passed:'validated_on_selection'}};
  const html=context.panel({status:'AC_FEASIBLE_NATIVE',pareto:{pareto:[point],selected:point}});
  assert.match(html,/采用后 AC 校核/);assert.doesNotMatch(html,/kWh · AC 通过/);
  assert.match(html,/默认候选/);assert.doesNotMatch(html,/自动折中解/);
  assert.match(html,/弃电项不影响默认选择/);assert.match(html,/不代表全局最优/);
  assert.match(html,/12\.30/);assert.match(html,/p.u.·h/);
});
test('actual boolean AC success may be shown as passed',()=>{
  const point={id:'G1',objectives:{curtailment_kwh:1},ac_snapshot:{passed:true}};
  assert.match(context.panel({pareto:{pareto:[point],selected:point}}),/kWh · AC 通过/);
});
test('manually adopted candidate is not relabelled as automatic/default',()=>{
  const point={id:'G5',selection:'user_selected_nsga2_pareto_schedule',objectives:{curtailment_kwh:0}};
  const html=context.panel({pareto:{pareto:[point],selected:point,default_selected_id:'G3'}});
  assert.match(html,/当前选择 G5 · 已手动采用/);
});
test('forecast diagnostics remain closed until user action and use router-safe controls',()=>{
  const source=read('js/multiscale.js');
  assert.match(source,/<details id="forecastTraceDetails" class=/);
  assert.doesNotMatch(source,/<details id="forecastTraceDetails"[^>]*\bopen\b/);
  const html=forecastQualityReview({wind:{metrics:{r2:-1.95}}});
  assert.match(html,/风电预测需谨慎使用/);assert.match(html,/button id="showForecastDiagnostics"/);
  assert.doesNotMatch(html,/href="#forecastTraceDetails"/);
});
test('quality display reports actual baseline performance without claiming all sites worse',()=>{
  const html=windResourceDiagnostics({wind:{diagnostics:{holdout_metrics:{r2:-1.959,rmse:27.77},persistence_baseline:{metrics:{rmse:41.52},rmse_skill_score:.3311}}}},{});
  assert.match(html,/33\.1%/);assert.doesNotMatch(html,/负值表示不如基线/);
  assert.match(html,/-1\.959/);assert.match(html,/不能保证未来有 95% 覆盖率/);
});
test('missing diagnostic values remain missing and external text is escaped',()=>{
  const html=windResourceDiagnostics({},{});
  assert.match(html,/—/);assert.doesNotMatch(html,/历史平均风速<\/span><strong>0/);
  assert.match(forecastQualityReview({wind:{metrics:{r2:1}}}),/单个留出日不足以证明/);
});
test('resource panel occupies input stack and network has a full-width row',()=>{
  assert.match(optimizer,/\.v249-forecast-card,\.v249-resource-card/);
  assert.match(optimizer,/if \(networkCard\) bento.append\(networkCard\)/);
  assert.match(css,/\.v249-topology-card \{ grid-area:auto!important; grid-column:1\/-1!important/);
});
test('numeric cards use complete borders on white surfaces and teal primary actions',()=>{
  for(const selector of ['.pareto-objectives>div','.summary-metric-strip>div','.renewable-ledger-values>div','.datahub-live-kpis>div']) {
    assert.ok(css.includes(selector));
  }
  assert.match(css,/--action-primary:#197a70/);
  assert.match(css,/#runDispatch\.ux25-primary-action \{ background:var\(--action-primary\)!important; color:#fff/);
});

const forecastContext = vm.createContext({finiteNumber,formatNumber,escapeHtml});
vm.runInContext(read('js/multiscale.js').replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')+
  '\nthis.metrics=forecastMetrics;this.restore=restoreForecastDisclosure;this.remember=(pack,open)=>forecastDisclosureState.set(pack,open);',forecastContext);
test('forecast details retain user choice during redraw but a new forecast starts closed',()=>{
  const pack={},details={open:false},root={querySelector:()=>details};
  forecastContext.restore(root,pack);assert.equal(details.open,false);
  forecastContext.remember(pack,true);forecastContext.restore(root,pack);assert.equal(details.open,true);
  forecastContext.remember(pack,false);forecastContext.restore(root,pack);assert.equal(details.open,false);
  forecastContext.remember(pack,true);forecastContext.restore(root,{});assert.equal(details.open,false);
});
test('holdout diagnostics override stale metrics and expose MAPE nonzero sample count',()=>{
  const html=forecastContext.metrics({wind:{metrics:{rmse:999,bias:1},diagnostics:{holdout_metrics:{rmse:27.77,n:24,mape_nonzero_samples:9}}}});
  assert.match(html,/27\.77 kW/);assert.doesNotMatch(html,/999/);
  assert.match(html,/MAPE 有效 n/);assert.match(html,/<td>9<\/td>/);assert.match(html,/实际出力非零/);
});
test('manual replay uses the actual new AC check and descriptions do not hardcode a Slack voltage',()=>{
  assert.match(optimizer,/actualAcSnapshot = deepClone\(replay.ac_validation/);
  assert.match(optimizer,/candidate.id === point.id.*ac_snapshot: actualAcSnapshot/);
  assert.doesNotMatch(optimizer,/仅 1\.040 p.u./);
  assert.doesNotMatch(read('js/multiscale.js'),/1\.040 p.u./);
  assert.match(read('js/multiscale.js'),/滚动电压为线性潮流近似计算值，非现场测量/);
});
test('summary terminal inventory falls back to the actual final stock, including zero',()=>{
  const scope=vm.createContext({finiteNumber,formatNumber,escapeHtml,legendHtml:()=>''});
  vm.runInContext(read('js/results.js').replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'')+'\nthis.summary=summaryPanel;',scope);
  const stock=scope.summary({metrics:{},hydrogen:{inventory_kg:[180,181.942]}} ,{});
  assert.match(stock,/末端储氢<\/span><strong>181\.9 kg/);
  const zero=scope.summary({metrics:{terminal_inventory_kg:0},hydrogen:{inventory_kg:[99]}} ,{});
  assert.match(zero,/末端储氢<\/span><strong>0\.0 kg/);
});
test('store subscription forwards reason rather than the state object to avoid background page rebuilds',()=>{
  assert.match(read('js/router.js'),/store.subscribe\(\(_state, reason\) => render\(reason\)\)/);
  assert.doesNotMatch(read('js/router.js'),/store.subscribe\(render\)/);
});
test('candidate explanation stays open for a selection redraw of the same result',()=>{
  const result={},details={open:false},root={querySelector:()=>details};
  context.restorePareto(root,result);assert.equal(details.open,false);
  context.rememberPareto(result,true);context.restorePareto(root,result);assert.equal(details.open,true);
  context.restorePareto(root,{});assert.equal(details.open,false);
});
