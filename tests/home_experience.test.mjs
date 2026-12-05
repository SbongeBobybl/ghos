import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';
globalThis.window={addEventListener(){}};
globalThis.document={fonts:{},documentElement:{dataset:{}},hidden:false};
const {capabilityGallery,platformIntro,carouselIndex,carouselStops,smoothHomeMotion,proofFromCurrent,validHomeProof,mountHomeExperience,disposeHomeExperience}=await import('../static/js/home-experience.js');
const evidence=JSON.parse(readFileSync(new URL('../static/data/home-evidence.json',import.meta.url),'utf8'));

test('image gallery has five real assets, centered controls and keyboard affordances',()=>{
  const html=capabilityGallery();
  assert.equal((html.match(/<article /g)||[]).length,5);
  assert.match(html,/tabindex="0".*aria-label="平台功能图片，左右方向键切换"/);
  assert.match(html,/gallery-previous.*aria-label="上一张功能卡片"/);
  assert.match(html,/gallery-next.*aria-label="下一张功能卡片"/);
  assert.doesNotMatch(html,/setInterval|自动轮播/);
  for(const match of html.matchAll(/<img src="([^"]+)"/g))assert.ok(existsSync(new URL('..'+match[1],import.meta.url)));
  const css=readFileSync(new URL('../static/css/home-experience.css',import.meta.url),'utf8');
  assert.match(css,/gallery-controls \{[^}]*justify-content:center/);
  assert.match(css,/focus-visible/);assert.match(css,/prefers-reduced-motion:reduce/);
});
test('carousel deduplicates clamped end stops instead of getting stuck on last card',()=>{
  assert.deepEqual(carouselStops([0,414,828,1242,1656],1046),[0,414,828,1046]);
  assert.deepEqual(carouselStops([0,414],0),[0]);
  assert.equal(carouselIndex(0,-1,4),0);assert.equal(carouselIndex(3,1,4),3);
});
test('photo headings override global dark heading colors and use punctuation-free copy',()=>{
  const html=capabilityGallery();
  for(const match of html.matchAll(/<(?:h2|h3)[^>]*>(.*?)<\/(?:h2|h3)>/g))assert.doesNotMatch(match[1],/[，。！？；：]/);
  assert.match(html,/M7 17 17 7M7 7h10v10/);
  assert.doesNotMatch(html,/M12 5v14M5 12h14/);
  const css=readFileSync(new URL('../static/css/home-experience.css',import.meta.url),'utf8');
  assert.match(css,/\.capability-card \.capability-copy h3 \{ color:#fff;[^}]*font-weight:700/);
  assert.match(css,/\.capability-card \.capability-copy p \{ color:#fff;[^}]*font-size:17px/);
});
test('intro disclosures have one initial selection and real chart output region',()=>{
  const html=platformIntro();
  assert.equal((html.match(/data-intro-topic=/g)||[]).length,3);
  assert.equal((html.match(/aria-expanded="true"/g)||[]).length,1);
  assert.equal((html.match(/ hidden/g)||[]).length,2);
  assert.match(html,/platform-intro-output/);assert.match(html,/正在读取运行样例/);
});
test('published preview requires genuine complete AC-validated traces',()=>{
  assert.equal(validHomeProof(evidence),true);
  for(const corrupt of [null,{...evidence,provenance:{ac_passed:'true'}},
    {...evidence,series:{...evidence.series,load_kw:[1]}},
    {...evidence,electrolyzer_groups:{ALK:[],PEM:[]}},
    {...evidence,series:{...evidence.series,load_kw:Array(24).fill(null)}}])assert.equal(validHomeProof(corrupt),false);
  assert.equal(evidence.provenance.kind,'platform_simulation_archive');
  assert.match(evidence.provenance.run_id,/^[\da-f-]{36}$/);
  assert.equal(evidence.labels.length,24);
});
test('current proof never fabricates an asset split or uses an unknown scenario',()=>{
  const scenario={electrolyzers:[{id:'A',kind:'ALK'},{id:'P',kind:'PEM'}]};
  const result={labels:['00:00','01:00'],ac_validation:{passed:true},electrolyzers:{A:{power_kw:[1,2]},P:{power_kw:[3,4]}}};
  assert.deepEqual(proofFromCurrent(result,scenario).electrolyzer_groups,{ALK:[1,2],PEM:[3,4]});
  assert.equal(proofFromCurrent(result,null),null);
  assert.equal(proofFromCurrent({...result,electrolyzers:{A:{power_kw:[1,2]}}},scenario),null);
  assert.equal(proofFromCurrent({...result,ac_validation:{passed:'true'}},scenario),null);
});
test('smooth transitions stop for reduced motion, static mode and hidden page',()=>{
  for(const doc of [{hidden:true,documentElement:{dataset:{}}},{hidden:false,documentElement:{dataset:{motionMode:'static'}}},{hidden:false,documentElement:{dataset:{motionEffective:'static'}}}])assert.equal(smoothHomeMotion(doc),false);
  globalThis.matchMedia=()=>({matches:true});assert.equal(smoothHomeMotion(document),false);
  globalThis.matchMedia=()=>({matches:false});assert.equal(smoothHomeMotion(document),true);
});
function fakeNode(){return {listeners:new Map(),attrs:{},addEventListener(k,f){this.listeners.set(k,f);},removeEventListener(k){this.listeners.delete(k);},setAttribute(k,v){this.attrs[k]=v;}};}
function fixture(){
  const viewport=Object.assign(fakeNode(),{scrollWidth:2046,clientWidth:1000,scrollLeft:0,scrolls:[],scrollTo(o){this.scrolls.push(o);}});
  const previous=fakeNode(),next=fakeNode(),position=fakeNode();
  const cards=[0,414,828,1242,1656].map(offsetLeft=>({offsetLeft}));
  const nodes={'.capability-viewport':viewport,'.gallery-previous':previous,'.gallery-next':next,'.gallery-position':position};
  return {viewport,previous,next,position,root:{querySelector:q=>nodes[q]||null,querySelectorAll:q=>q==='.capability-card'?cards:[]}};
}
test('rapid gallery inputs stay bounded; remount/dispose abort requests and listeners',()=>{
  const fetches=[];globalThis.fetch=(_url,options)=>{fetches.push(options.signal);return new Promise(()=>{});};
  let disconnected=0;globalThis.ResizeObserver=class{observe(){}disconnect(){disconnected++;}};
  const f=fixture();mountHomeExperience(f.root);
  const click=f.next.listeners.get('click');for(let i=0;i<8;i++)click();
  assert.equal(f.viewport.scrolls.at(-1).left,1046);assert.equal(f.next.disabled,true);
  assert.equal(f.position.textContent,'4 / 4');
  assert.equal(f.viewport.scrolls[0].behavior,'smooth');
  mountHomeExperience(f.root);assert.equal(fetches[0].aborted,true);assert.equal(disconnected,1);
  document.documentElement.dataset.motionMode='static';f.next.listeners.get('click')();
  assert.equal(f.viewport.scrolls.at(-1).behavior,'instant');
  disposeHomeExperience(f.root);assert.equal(fetches[1].aborted,true);assert.equal(disconnected,2);
  assert.equal(f.viewport.listeners.size,0);assert.equal(f.previous.listeners.size,0);
  document.documentElement.dataset.motionMode='motion';
});
test('route departure disposes gallery resources; chart has data-table alternative and honest provenance',()=>{
  const router=readFileSync(new URL('../static/js/router.js',import.meta.url),'utf8');
  assert.match(router,/disposeHomeExperience\(root\)/);
  const source=readFileSync(new URL('../static/js/home-experience.js',import.meta.url),'utf8');
  assert.match(source,/平台仿真输出，非现场实测/);
  assert.match(source,/insertAdjacentHTML.*intro-data-table/);
  assert.match(source,/resultOrigin==='history'&&!state.resultScenario/);
  assert.match(source,/viewAnimation\?\.cancel/);assert.match(source,/controller.abort/);
});
