import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { engineeringSymbol } from '../static/js/engineering-symbols.js';
import { voltageObjectiveSpec, voltageObjectiveValue } from '../static/js/objective-semantics.js';
import { finiteNumber, formatNumber, escapeHtml, sum, mean, stepHours, scenarioLabels, scientific } from '../static/js/state.js';

const read = name => readFileSync(new URL(`../static/${name}`,import.meta.url),'utf8');
const css = read('css/interface-polish.css');
const results = read('js/results.js');
const code = results.replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'');
const context = vm.createContext({ finiteNumber, formatNumber, escapeHtml, sum, mean, stepHours, scenarioLabels, scientific,
  countRampEvents:()=>0,maxAbsoluteRamp:()=>0,standardDeviation:()=>0,isExecutableResult:()=>true,booleanLabel:v=>v?'PASSED':'N/A',
  legendHtml:rows=>rows.map(r=>r.label).join(' '), voltageObjectiveSpec, voltageObjectiveValue,
});
vm.runInContext(`${code}\nthis.sections=REPORT_SECTIONS;this.supplement=reportSupplement;`,context);
const scenario = {name:'Fixture',time:{periods:2,step_hours:.5},buses:[{id:1}],branches:[],base:{slack_bus:1},model:{},electrolyzers:[],renewables:[]};
const result = {status:'AC_FEASIBLE_NATIVE',series:{load_kw:[10,20]},metrics:{},electrolyzers:{},hydrogen:{},network:{}};

test('engineering symbols use one stroke system and no illustrated fills',()=>{
  for(const key of ['renewable','grid','network','load','electrolysis','storage','demand']) {
    const svg=engineeringSymbol(key);
    assert.match(svg,/fill="none"/);assert.match(svg,/stroke="currentColor"/);assert.match(svg,/aria-hidden="true"/);
    assert.doesNotMatch(svg,/#|gradient|filter|asset-svg/);
  }
  const rotor=engineeringSymbol('renewable').match(/<g class="engineering-rotor">([\s\S]*?)<\/g>/)[1];
  const blades=[...rotor.matchAll(/<path d="([^"]+)"/g)].map(match=>match[1]);
  assert.equal(blades.length,3);
  assert.equal(new Set(blades).size,1,'all three blades must have exactly identical geometry');
  assert.match(engineeringSymbol('renewable'),/rotate\(120 32 23\)/);
  assert.match(engineeringSymbol('renewable'),/rotate\(240 32 23\)/);
});
test('complete report includes every analysis theme regardless of active tab',()=>{
  assert.deepEqual(Array.from(context.sections, s=>s[0]),['summary','renewables','electrolyzers','hydrogen','grid']);
  for(const [key,title,render] of context.sections) {
    const html=render(result,scenario);assert.equal(typeof html,'string');assert.ok(html.length>0,`${title} is included`);
  }
  assert.match(results,/drawPanel\(scoped,result,scenario,key\)/);
  assert.match(results,/certificatePanel\(result\)/);
  assert.match(results,/image\.decode\(\)/);
});
test('report supplemental costs retain negative revenue and missing values',()=>{
  const html=context.supplement({...result,cost_breakdown:{grid_yuan:-123.45,missing_yuan:null}},scenario);
  assert.match(html,/-123\.45/);assert.match(html,/missing_yuan<\/th><td>—/);
  assert.doesNotMatch(html,/Math\.abs/);
});
test('missing analysis data renders without fabricating a usable grid',()=>{
  const grid=context.sections.find(s=>s[0]==='grid')[2](result,scenario);
  assert.match(grid,/0 个节点 × 2 个时段/);
  assert.match(grid,/API 未提供可用统计/);
});
test('closed backtest and native details have explicit display guards',()=>{
  assert.match(css,/details\.forecast-trace-disclosure:not\(\[open\]\)>\.forecast-backtest-body \{ display:none!important/);
  assert.match(css,/details\.forecast-trace-disclosure \{ display:block!important; height:auto!important; min-height:0!important/);
});
test('independent dispatch stacks stretch their cards and retain mobile task order',()=>{
  assert.match(css,/\(\.dispatch-main-column,\.dispatch-side-column\)>\* \{ align-self:stretch!important; width:100%!important/);
  assert.match(css,/grid-template-areas:"forecast" "solver" "topology" "resource"/);
});
test('comparison track has a zero min-size and explanation wraps below its header on narrow screens',()=>{
  assert.match(css,/\.comparison-page \{ grid-template-columns:minmax\(0,1fr\)/);
  assert.match(css,/\.comparison-page>\* \{ min-width:0/);
  assert.match(css,/\.comparison-role-note summary>span \{ grid-column:1\/-1; grid-row:2; white-space:normal!important/);
});
test('home row hidden only on home and the day-dial stage is the page heading',()=>{
  assert.match(read('js/router.js'),/\.hidden = state\.route === "overview"/);
  // 2026-10-13 homepage upgrade: the photo hero was replaced by the data dial stage.
  assert.match(read('js/overview.js'),/homeOrbit\(\{/);
  assert.match(read('js/overview.js'),/titleLines: \["风光与电网协同", "驱动绿色制氢"\]/);
  assert.match(read('js/home-orbit.js'),/<h2 class="gx-title">/);
  assert.match(read('js/home-orbit.js'),/class="gx-wind" data-decorative="true" aria-hidden="true"/);
});
test('notification style is centered and has no coloured side stripe',()=>{
  assert.match(css,/\.toast-region \{[^}]*left:50%[^}]*top:50%/);
  assert.match(css,/\.toast \{[^}]*border:1px solid var\(--border-strong\)!important/);
  const state=read('js/state.js');
  assert.match(state,/close\.setAttribute\("aria-label", "关闭提示"\)/);
  assert.match(state,/copy\.textContent = message/);
  assert.match(state,/focusin/);
  assert.doesNotMatch(state,/item\.innerHTML = message/);
});
test('comparison preserves five schemes with five restrained categorical hues and readable plots',()=>{
  const comparison=read('js/comparison.js');
  assert.match(comparison,/"BATTERY_STORAGE", "锂电对照"/);
  assert.match(comparison,/"NO_ELECTROLYZER", "无电解槽"/);
  assert.doesNotMatch(comparison,/#cc79a7|#e69f00|#009e73/);
  for (const color of ['#447da7','#529b86','#a77c35','#8d80b8','#c27463']) assert.ok(comparison.includes(color));
  assert.doesNotMatch(comparison,/保留原始量纲|不作综合排名|不作总排名|未加权排名/);
  assert.match(comparison,/canvas\._chartRedraw/);
  assert.match(css,/engineering-metric-grid \{ grid-template-columns:repeat\(2/);
  assert.match(css,/engineering-metric-figure canvas \{ height:300px/);
});

function scatterFixture(points) {
  const labels=[],circles=[],fills=[];
  const drawing={setTransform(){},clearRect(){},beginPath(){},moveTo(){},lineTo(){},stroke(){},fillRect(){},save(){},restore(){},translate(){},rotate(){},fillText(t){labels.push(String(t));},arc(x,y,r){circles.push({x,y,r});},fill(){fills.push(this.fillStyle);}};
  const canvas={width:0,height:0,dataset:{},getBoundingClientRect:()=>({width:600,height:360}),getContext:()=>drawing};
  const charts=read('js/charts.js').replace(/^import [\s\S]*?;\r?\n/gm,'').replace(/^export /gm,'');
  const scope=vm.createContext({finiteNumber,formatNumber,escapeHtml,window:{addEventListener(){},devicePixelRatio:1},document:{documentElement:{},fonts:undefined},getComputedStyle:()=>({getPropertyValue:()=>''})});
  vm.runInContext(`${charts}\nbindChartInteraction=()=>{};this.draw=drawScatterChart;`,scope);
  scope.draw(canvas,points,{includeZeroX:false,restrained:true,pointLabels:true,fontSize:13,xLabel:'成本',yLabel:'弃电',xDigits:0,yDigits:1});
  return {labels,circles,fills};
}
test('restrained Pareto autoscale spreads candidates rather than anchoring cost at zero',()=>{
  const {circles,fills}=scatterFixture([{label:'G1',x:36000,y:0},{label:'G2',x:44000,y:0,selected:true}]);
  assert.ok(circles[0].x<150);assert.ok(circles[1].x>500);
  assert.ok(Math.abs(circles[0].y-circles[1].y)<1e-8);
  assert.deepEqual(fills,['#818a92','#356481']);
});
test('all-zero Pareto explicitly states equal curtailment and does not invent differences',()=>{
  const {labels}=scatterFixture([{label:'G1',x:36000,y:0},{label:'G2',x:44000,y:0}]);
  assert.ok(labels.includes('候选方案弃电均为 0 kWh'));
  assert.ok(labels.includes('G1'));assert.ok(labels.includes('G2'));
  assert.ok(labels.includes('0.0'));assert.ok(!labels.includes('-1.2'));
});
