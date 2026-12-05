import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';

// Minimal browser globals: the modules only touch these inside functions or guarded calls.
globalThis.window={addEventListener(){},matchMedia:()=>({matches:false})};
globalThis.document={fonts:{},documentElement:{dataset:{}},hidden:false,querySelector:()=>null};

const orbit=await import('../static/js/home-orbit.js');
const wind=await import('../static/js/wind-field.js');
const {dialData,dialSvg,hourReading,chapterFigures,stageState,homeOrbit,CHAPTERS,SEGMENTS,RING}=orbit;
const read=path=>readFileSync(new URL(`../static/${path}`,import.meta.url),'utf8');
const evidence=JSON.parse(read('data/home-evidence.json'));

test('dial accepts only the complete, AC-validated archive and never fills gaps',()=>{
  const data=dialData(evidence);
  assert.ok(data);
  assert.equal(data.labels.length,24);
  assert.deepEqual(data.load,evidence.series.load_kw);
  assert.deepEqual(data.alk,evidence.electrolyzer_groups.ALK);
  assert.equal(data.current,false);
  for(const corrupt of [null,{...evidence,provenance:{...evidence.provenance,ac_passed:false}},
    {...evidence,series:{...evidence.series,ac_voltage_min_non_slack_pu:evidence.series.ac_voltage_min_non_slack_pu.slice(0,23)}},
    {...evidence,electrolyzer_groups:{ALK:evidence.electrolyzer_groups.ALK,PEM:[]}}])assert.equal(dialData(corrupt),null);
});

test('every dial mark is data: 96 quarter-hour ticks, 24 h of each series and both voltage limits',()=>{
  const svg=dialSvg(dialData(evidence));
  assert.equal((svg.match(/class="gx-tick/g)||[]).length,96);
  assert.equal((svg.match(/class="gx-tick is-hour"/g)||[]).length,24);
  const group=name=>svg.split(`class="${name}">`)[1].split('</g>')[0];
  assert.equal((group('gx-renew').match(/<path /g)||[]).length,24);
  assert.equal((group('gx-alk').match(/<path /g)||[]).length,24);
  assert.equal((group('gx-pem').match(/<path /g)||[]).length,24);
  assert.equal((svg.match(/class="gx-limit"/g)||[]).length,2);
  assert.match(svg,/aria-hidden="true"/);
  for(const ring of ['forecast','dispatch','grid','rolling'])assert.match(svg,new RegExp(`gx-ring-${ring}`));
});

test('without a run the dial shows only the time scale, never invented rings',()=>{
  const svg=dialSvg(null);
  assert.doesNotMatch(svg,/gx-ring-forecast|gx-ring-dispatch|gx-ring-grid|gx-renew|gx-band/);
  assert.equal((svg.match(/class="gx-tick/g)||[]).length,96);
});

test('mini dials use unique gradient ids',()=>{
  const data=dialData(evidence);
  const html=[0,1,2,3].map(i=>dialSvg(data,{compact:true,idPrefix:`gx-mini-${i}`})).join('')+dialSvg(data);
  const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
  assert.equal(ids.length,new Set(ids).size);
});

test('hour readout reports the archived values for that hour',()=>{
  const data=dialData(evidence), h=13;
  const all=hourReading(data,h+0.7,'all');
  assert.equal(all.time,'13:00');
  const row=label=>all.rows.find(r=>r[0]===label);
  assert.equal(row('负荷')[1],Math.round(evidence.series.load_kw[h]).toLocaleString('zh-CN'));
  assert.equal(row('制氢功率')[1],Math.round(evidence.electrolyzer_groups.ALK[h]+evidence.electrolyzer_groups.PEM[h]).toLocaleString('zh-CN'));
  assert.match(row('节点电压')[1],/^\d\.\d{3}–\d\.\d{3}$/);
  assert.deepEqual(hourReading(data,23.9,'rolling').rows[0],['预测窗','23:00–01:00','']);
  assert.deepEqual(hourReading(null,3),{time:'—',rows:[]});
});

test('chapter figures come from the run, not constants (except the documented 15 min / 2 h cadence)',()=>{
  const f=chapterFigures(dialData(evidence));
  assert.equal(f.forecast[0][1],Math.max(...evidence.series.load_kw));
  assert.equal(f.dispatch[0][1],evidence.metrics.hydrogen_production_kg);
  assert.equal(f.grid[0][1],evidence.metrics.ac_voltage_min_pu);
  assert.deepEqual(f.rolling.map(r=>r[1]),[15,2]);
});

test('scroll maps the hero, four chapters and a full day without gaps',()=>{
  assert.deepEqual(stageState(0),{index:0,hour:null});
  assert.equal(stageState(SEGMENTS[1]).index,1);assert.equal(stageState(SEGMENTS[1]).hour,0);
  assert.equal(stageState(1).index,4);assert.ok(stageState(1).hour<24);
  let last=-1;for(let p=SEGMENTS[1];p<=1;p+=0.01){const {hour}=stageState(p);assert.ok(hour>=last);last=hour;}
  assert.equal(stageState(-3).index,0);assert.equal(stageState(9).index,4);
});

test('chapters are the real sequence and link to existing workspaces',()=>{
  assert.deepEqual(CHAPTERS.map(c=>c.key),['forecast','dispatch','rolling','grid']);
  const router=read('js/router.js');
  for(const c of CHAPTERS)assert.match(router,new RegExp(`\\b${c.route.slice(2)}: \\{`));
  const rolling=CHAPTERS.find(c=>c.key==='rolling').copy;
  assert.match(rolling,/15 min/);assert.match(rolling,/2 h/);
  // Rolling execution uses a linear network check; only the day-ahead chapter claims AC validation.
  assert.doesNotMatch(rolling,/AC/);
  assert.match(CHAPTERS.find(c=>c.key==='grid').copy,/独立 AC/);
});

test('stage markup keeps the home copy, labels decoration and offers an accessible slider',()=>{
  const html=homeOrbit({titleLines:['风光与电网协同','驱动绿色制氢'],lede:'x',primary:{href:'#/multiscale',label:'开始日前预测'},secondary:{href:'#/scenarios',label:'配置场景'},specs:[['网络规模',33,'节点',0]]});
  assert.match(html,/<h2 class="gx-title">.*风光与电网协同.*驱动绿色制氢/s);
  assert.match(html,/class="gx-wind" data-decorative="true" aria-hidden="true"/);
  assert.match(html,/role="slider" tabindex="0"[^>]*aria-valuemin="0" aria-valuemax="23"/);
  assert.match(html,/平台归档仿真 · 非现场实测/);
  assert.match(html,/<details class="gx-provenance-table">/);
  assert.match(html,/data-ready/);assert.match(html,/gx-hero-copy is-active/);
  assert.doesNotMatch(html,/<a [^>]*href="#[^/]/); // in-page anchors would be read as routes by the hash router
});

test('wind field is divergence-free, never enters the dial and has no data inputs',()=>{
  const field={U:1.15,cx:400,cy:300,R:200,eddies:[{a:26,kx:.0042,ky:.0061,w:.002,phase:.4},{a:9,kx:.0123,ky:-.0089,w:.003,phase:4}],vortex:{x:520,y:120,strength:1,core:5200}};
  const e=1e-3;
  for(const [x,y] of [[50,50],[650,420],[700,90],[120,560]]){
    const du=(wind.flowAt(x+e,y,10,field)[0]-wind.flowAt(x-e,y,10,field)[0])/(2*e);
    const dv=(wind.flowAt(x,y+e,10,field)[1]-wind.flowAt(x,y-e,10,field)[1])/(2*e);
    assert.ok(Math.abs(du+dv)<1e-6,`divergence at ${x},${y}`);
  }
  const still={...field,eddies:[],vortex:null};
  for(let k=0;k<12;k++){const a=k/12*Math.PI*2,x=400+200*Math.cos(a),y=300+200*Math.sin(a);const [u,v]=wind.flowAt(x,y,0,still);
    assert.ok(Math.abs(u*Math.cos(a)+v*Math.sin(a))<1e-9,'no flow through the dial edge');}
  const src=read('js/wind-field.js');
  assert.match(src,/Nothing here is weather data/);
  assert.doesNotMatch(src,/fetch\(|home-evidence|series/);
});

test('sky follows the replay hour within bounds',()=>{
  assert.equal(wind.skyForHour(0).sun,0);assert.ok(wind.skyForHour(12).sun>0.99);
  assert.ok(wind.skyForHour(6.4).dawn>0.9);assert.ok(wind.skyForHour(18.2).dawn>0.9);
  for(let h=-24;h<48;h+=0.5){const s=wind.skyForHour(h);assert.ok(s.sun>=0&&s.sun<=1&&s.dawn>=0&&s.dawn<=1);}
});

test('no WebGL means no wind field, and the stage falls back to CSS',()=>{
  assert.equal(wind.mountWindField({getContext:()=>null}),null);
  assert.equal(wind.mountWindField({getContext(){throw new Error('blocked');}}),null);
  const css=read('css/home-orbit.css');
  assert.match(css,/\[data-wind="fallback"\] \.gx-wind \{ display:none; \}/);
  assert.match(css,/\.gx-wind \{[^}]*background:transparent!important/);
});

test('motion policy, lifecycle and light scheme are wired',()=>{
  const src=read('js/home-orbit.js'), css=read('css/home-orbit.css'), router=read('js/router.js');
  assert.match(router,/disposeHomeOrbit\(root\)/);
  assert.match(src,/isResearchMotionEnabled/);
  assert.match(src,/controller\.abort\(\)/);assert.match(src,/wind\?\.destroy\(\)/);
  assert.match(src,/policy\.disconnect\(\)/);assert.match(src,/visibility\?\.disconnect\(\)/);
  assert.match(read('js/wind-field.js'),/WEBGL_lose_context/);
  assert.match(css,/prefers-reduced-motion:reduce/);
  assert.match(css,/data-motion-mode="static"/);
  assert.match(css,/focus-visible/);
  // Light scheme is the default; the night stage only applies under the platform's dark theme.
  const root=css.split(':root {')[1].split('}')[0];
  assert.match(root,/--gx-bg:#f3f4f0/);
  assert.match(css,/html\[data-theme="dark"\] \{[^}]*--gx-bg:#081226/);
  assert.doesNotMatch(css,/@import|https?:\/\//);
});

test('stylesheet order keeps navigation last and fonts are self-hosted with licences',()=>{
  const html=read('index.html');
  assert.ok(html.indexOf('/static/css/workspace-lab-layout.css')<html.indexOf('/static/css/home-orbit.css'));
  assert.ok(html.indexOf('/static/css/home-orbit.css')<html.indexOf('/static/css/header-navigation.css'));
  for(const m of read('css/home-orbit.css').matchAll(/url\("(\/static\/[^"]+)"\)/g))assert.ok(existsSync(new URL('..'+m[1],import.meta.url)),m[1]);
  assert.ok(existsSync(new URL('../static/fonts/NotoCJK-OFL.txt',import.meta.url)));
  assert.match(read('fonts/FONT-PROVENANCE.md'),/Hydrogen Display SC/);
});
