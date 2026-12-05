import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';
import {planEntrance,outermost,inkGeometry,scaleDivisions,createWorkspaceInstrument,
  RISE_SELECTOR,TAB_LIST_SELECTOR,SCALE_SELECTOR} from '../static/js/workspace-instrument.js';

// Source and pure-logic checks. Painted output, transitions and focus need a browser.
const read=path=>readFileSync(new URL(`../static/${path}`,import.meta.url),'utf8');
const css=read('css/workspace-instrument.css');
const source=read('js/workspace-instrument.js');

test('the layer loads after the home tokens and before navigation, from the static shell',()=>{
  const html=read('index.html');
  const at=name=>html.indexOf(`/static/css/${name}.css`);
  assert.ok(at('home-orbit')>0&&at('home-orbit')<at('workspace-instrument'));
  assert.ok(at('workspace-instrument')<at('header-navigation'));
  const router=read('js/router.js');
  assert.match(router,/import \{ createWorkspaceInstrument \} from "\.\/workspace-instrument\.js"/);
  assert.match(router,/createWorkspaceInstrument\(\{ root: document\.querySelector\("#pageRoot"\), motionEnabled: isResearchMotionEnabled \}\)/);
});

test('rules sit in one screen-only cascade layer and never restyle the overview route',()=>{
  assert.match(css,/@media screen \{\s*@layer gxw \{/);
  // Outside the layer only the two font faces may exist.
  const head=css.split('@media screen {')[0].replace(/\/\*[\s\S]*?\*\//g,'').trim();
  assert.deepEqual(head.split('\n').map(line=>line.slice(0,10)),['@font-face','@font-face']);
  const selectors=[...css.matchAll(/^(?:  )?([^\s@/}][^{}]*?)\s*\{/gm)].map(m=>m[1].trim())
    .filter(sel=>/#pageRoot|^body|^html/.test(sel));
  assert.ok(selectors.length>12);
  for(const sel of selectors){
    if(sel.startsWith('html[data-theme="dark"]')&&!sel.includes('#pageRoot'))continue; // token block
    assert.match(sel,/:not\(\[data-route-page="overview"\]\)|\[data-route-page="(?!overview)[a-z]+"\]/,sel);
  }
  assert.doesNotMatch(css,/\[data-route-page="overview"\](?!\))/);
});

test('page colours come from the home tokens and older token names are handed over',()=>{
  for(const token of ['--gx-bg','--gx-fg','--gx-line','--gx-gold','--gx-hb','--gx-ease'])assert.ok(css.includes(`var(${token})`),token);
  for(const legacy of ['--bg-canvas','--bg-elevated','--border','--text-primary','--accent','--focus'])
    assert.match(css,new RegExp(`${legacy}:var\\(--gx[w]?-[a-z0-9-]+\\)!important`),legacy);
  // No hard-coded colours inside rules: only the token blocks may hold literals.
  const rules=css.split('/* ---------- Shell')[1];
  assert.doesNotMatch(rules.replace(/#pageRoot|#page-content|#[a-z][A-Za-z]+(?=[,)\s{:>.])/g,'').replace(/#000|#f4f5f1/g,''),/#[0-9a-fA-F]{3,8}\b/);
});

test('fonts are self-hosted, licensed and cover the workspace headings',()=>{
  const urls=[...css.matchAll(/url\("(\/static\/[^"]+)"\)/g)].map(m=>m[1]);
  assert.equal(urls.filter(url=>url.endsWith('.woff')).length,2);
  for(const url of urls)assert.ok(existsSync(new URL('..'+url,import.meta.url)),url);
  assert.doesNotMatch(css,/@import|url\("?https?:/);
  assert.match(css,/--gxw-serif:"Hydrogen Display SC","Hydrogen Display SC Plus"/);
  assert.match(read('fonts/FONT-PROVENANCE.md'),/Hydrogen Display SC Plus/);
  assert.ok(existsSync(new URL('../static/fonts/NotoCJK-OFL.txt',import.meta.url)));
  assert.ok(existsSync(new URL('../tools/fonts/build_workspace_fonts.py',import.meta.url)));
});

test('motion is gated by the platform switch, reduced motion and print',()=>{
  const entrance=css.split('/* ---------- Entrance')[1].split('/* ---------- Narrow')[0];
  assert.match(entrance,/@media \(prefers-reduced-motion:no-preference\)/);
  assert.match(entrance,/html:not\(\[data-motion-mode="static"\]\):not\(\[data-motion-effective="static"\]\)/);
  // Hidden states exist only inside that gate, so content can never stay invisible without motion.
  const outside=css.replace(entrance,'');
  for(const line of outside.split(/\r?\n/).filter(l=>l.includes('opacity:0!important')))
    assert.match(line,/html:not\(\[data-motion-mode="static"\]\):not\(\[data-motion-effective="static"\]\)/,'hidden state outside the entrance block carries the motion gate itself');
  assert.doesNotMatch(css,/@keyframes|animation\s*:/);
  assert.match(source,/motionEnabled\(\)/);
  assert.doesNotMatch(css,/@media print/);
});

test('entrance plan staggers what is on screen and defers the rest',()=>{
  const plan=planEntrance([120,300,500,845,847,2000],900);
  assert.deepEqual(plan.map(p=>p.state),['in','in','in','in','wait','wait']);
  assert.deepEqual(plan.slice(0,4).map(p=>p.index),[0,1,2,3]);
  const many=planEntrance(Array.from({length:14},(_,i)=>i*10),900);
  assert.equal(Math.max(...many.map(p=>p.index)),7,'late blocks share the last delay');
  assert.deepEqual(planEntrance([],900),[]);
  assert.deepEqual(planEntrance([10],0).map(p=>p.state),['wait'],'unknown viewport defers instead of guessing');
});

test('only outermost blocks animate',()=>{
  const node=parent=>({parentElement:parent});
  const page=node(null),card=node(page),inner=node(card),deep=node(node(inner)),sibling=node(page);
  assert.deepEqual(outermost([card,inner,deep,sibling]),[card,sibling]);
  assert.deepEqual(outermost([inner,deep]),[inner]);
});

test('tab line geometry and hour marks are derived from the live controls',()=>{
  assert.deepEqual(inkGeometry({offsetLeft:222.4,offsetWidth:52.6}),{x:222,w:53});
  assert.equal(inkGeometry(null),null);
  assert.equal(scaleDivisions(0,23),23,'24 hourly steps: 23 gaps');
  assert.equal(scaleDivisions(0,95),23.75,'96 quarter-hours: one mark per hour, the last gap is 45 min');
  assert.equal(scaleDivisions('0','95'),23.75);
  assert.equal(scaleDivisions(0,0),null);
  assert.equal(scaleDivisions(0,undefined),null);
  assert.match(css,/var\(--gxw-scale-n, 1\)/);
});

test('selectors reuse existing page markup and add no copy',()=>{
  const pages=['scenarios','devices','topology-page','optimizer','multiscale','results','comparison','stress','stress-comparison','history'].map(name=>read(`js/${name}.js`)).join('\n');
  for(const sel of TAB_LIST_SELECTOR.split(',').map(s=>s.trim().slice(1)))assert.ok(pages.includes(sel),sel);
  for(const sel of SCALE_SELECTOR.split(',').map(s=>s.trim().slice(1)))assert.ok(pages.includes(`id="${sel}"`),sel);
  const known=RISE_SELECTOR.split(',').map(s=>s.trim().split(/[ >]/)[0].slice(1));
  for(const name of known)assert.ok(pages.includes(name),`${name} exists in a page module`);
  assert.doesNotMatch(source,/innerHTML|textContent|insertAdjacent|createElement/,'decoration only: no markup or copy is injected');
  assert.doesNotMatch(source,/fetch\(|api\.|store\./,'reads no simulation data');
});

function fakeRoot(){
  const attrs={},listeners=[];
  const root={dataset:{routePage:'overview'},ownerDocument:{fonts:undefined},firstElementChild:{classList:{contains:()=>false}},
    querySelectorAll:()=>[],querySelector:()=>null,style:{}};
  let observed=0,disconnected=0;const timers=new Map();let seq=0;
  const win={innerHeight:900,performance:{now:()=>0},
    MutationObserver:class{constructor(fn){this.fn=fn;}observe(){observed++;}disconnect(){disconnected++;}},
    IntersectionObserver:class{observe(){}unobserve(){}disconnect(){}},
    addEventListener:(type,fn)=>listeners.push([type,fn]),removeEventListener:(type,fn)=>{const i=listeners.findIndex(l=>l[0]===type&&l[1]===fn);if(i>=0)listeners.splice(i,1);},
    setTimeout:(fn)=>{timers.set(++seq,fn);return seq;},clearTimeout:id=>timers.delete(id),
    requestAnimationFrame:()=>1,cancelAnimationFrame(){}};
  return {root,win,attrs,listeners,timers,counts:()=>({observed,disconnected})};
}

test('lifecycle: one controller per root, idle on the overview, clean disposal',()=>{
  const {root,win,listeners,timers,counts}=fakeRoot();
  assert.throws(()=>createWorkspaceInstrument({}),/root is required/);
  const controller=createWorkspaceInstrument({root,win});
  assert.equal(createWorkspaceInstrument({root,win}),controller);
  assert.equal(counts().observed,1);
  assert.deepEqual(controller.getState(),{disposed:false,route:'overview',entrance:null});
  assert.equal(root.dataset.gxwEnter,undefined,'the overview route is left alone');
  assert.equal(listeners.length,1);
  controller.dispose();controller.dispose();
  assert.equal(counts().disconnected,1);assert.equal(listeners.length,0);assert.equal(timers.size,0);
  assert.equal(root._workspaceInstrument,undefined);
});

test('entrance is skipped entirely when motion is off',()=>{
  const {root,win}=fakeRoot();
  root.dataset.routePage='results';
  const controller=createWorkspaceInstrument({root,win,motionEnabled:()=>false});
  assert.equal(root.dataset.gxwEnter,undefined);
  assert.equal(controller.getState().route,'results');
  controller.dispose();
});

test('homepage files are not edited by this layer',()=>{
  // The layer extends the home language through its own files; the home stage keeps its contract.
  const home=read('css/home-orbit.css');
  assert.doesNotMatch(home,/gxw-|Hydrogen Display SC Plus/);
  assert.doesNotMatch(read('js/home-orbit.js'),/gxw|workspace-instrument/);
  assert.doesNotMatch(read('js/overview.js'),/gxw|workspace-instrument/);
});

test('quiet copy removes repeats but never a value, a source mark or an accuracy caveat',()=>{
  const quiet=css.split('/* ---------- Quiet copy')[1].split('/* ---------- Dark theme')[0];
  const hidden=[...quiet.matchAll(/([^{}]+)\{[^{}]*display:none!important[^{}]*\}/g)].map(m=>m[1]).join('\n');
  assert.ok(hidden.length>200);
  // Data-source marks, model-scope statements and accuracy caveats stay on screen.
  for(const keep of ['history-readiness','history-proof','panel-status-note','optimizer-accounting-line','forecast-quality-review',
    'engineering-table-note','topology-model-scope','source-badge','validation-dot','result-verdict','forecast-context-row',
    'kpi-value','kpi-label','dc-warning','notice','chart-legend'])assert.ok(!hidden.includes(keep),`${keep} must stay visible`);
  assert.doesNotMatch(hidden,/\.chart-card>header small|canvas|table|\.badge/);
  // The page <h1> and the table caption leave the layout but stay available to assistive tech.
  assert.match(quiet,/\.topbar h1 \{[^}]*clip-path:inset\(50%\)/);
  assert.match(quiet,/caption \{[^}]*clip-path:inset\(50%\)/);
  assert.doesNotMatch(quiet,/\.topbar h1 \{[^}]*display:none/);
  // Copy contracts that other suites assert on are still in the page modules.
  assert.match(read('js/optimizer.js'),/采用后 AC 校核/);
  assert.match(read('js/topology-page.js'),/id="topologyHourOutput"/);
});

test('device status line states each fact once',()=>{
  const devices=read('js/devices.js');
  assert.match(devices,/function metaTail\(latest, freshnessLabel, qualityLabel\)/);
  assert.match(devices,/if \(!latest\) return "";/);
  assert.match(devices,/new Set\(\[freshnessLabel, qualityLabel\]\)/);
  assert.equal((devices.match(/\$\{metaTail\(latest, freshnessLabel, qualityLabel\)\}/g)||[]).length,2);
});

test('photographs are local, credited and decorative',()=>{
  const sources=readFileSync(new URL('../static/assets/photo/PHOTO-SOURCES.md',import.meta.url),'utf8');
  const used=[...new Set([...(css+read('css/home-orbit.css')).matchAll(/url\("\/static\/assets\/photo\/([a-z-]+\.webp)"\)/g)].map(m=>m[1]))];
  assert.ok(used.length>=7);
  for(const file of used){
    assert.ok(existsSync(new URL(`../static/assets/photo/${file}`,import.meta.url)),file);
    const row=sources.split(/\r?\n/).find(line=>line.startsWith('| `'+file+'` |'));
    assert.ok(row&&row.includes('unsplash.com/photos/'),`${file} has a recorded source`);
  }
  assert.match(sources,/Unsplash License/);assert.match(sources,/None is an Unsplash\+ photo/);
  // Decoration sits behind the content, takes no pointer input and never appears in print.
  const band=css.split('/* ---------- Atmosphere')[1].split('/* ---------- Quiet copy')[0];
  assert.match(band,/\.app-stage::before \{[^}]*z-index:-1!important[^}]*pointer-events:none!important/);
  assert.match(band,/var\(--gxw-photo, none\)/);
  assert.doesNotMatch(css+read('css/home-orbit.css'),/url\("?https?:/);
  // Home stage: the photograph is a separate decorative layer blended over the wind canvas; the stage keeps its own
  // background, so a missing file or no WebGL still leaves the stage readable.
  const home=read('css/home-orbit.css');
  assert.match(home,/\.gx-photo \{[^}]*pointer-events:none[^}]*mix-blend-mode:var\(--gx-photo-blend\)/);
  assert.match(home,/--gx-photo:url\("\/static\/assets\/photo\/hero-fog-turbines\.webp"\); --gx-photo-blend:multiply/);
  assert.match(home,/--gx-photo:url\("\/static\/assets\/photo\/ridges-mist\.webp"\); --gx-photo-blend:screen/);
  assert.doesNotMatch(home.match(/--gx-stage-bg:[^;]+;/g).join(''),/url\(/);
  assert.match(read('js/home-orbit.js'),/<div class="gx-photo" data-decorative="true" aria-hidden="true"><\/div>/);
});
