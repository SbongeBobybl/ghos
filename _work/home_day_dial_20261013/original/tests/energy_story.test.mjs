import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,existsSync} from 'node:fs';
import {energyStory} from '../static/js/energy-story.js';
const scenario={time:{periods:2,step_hours:.5},buses:[{p_load_kw:30}],branches:[],load_multiplier:[1,1],renewables:[{available_kw:[10,20]}],electrolyzers:[{breakpoints:[{p_kw:10},{p_kw:100}]}],hydrogen:{storage_initial_kg:180,compressor_charge_kwh_per_kg:1,compressor_discharge_kwh_per_kg:2}};
const result={series:{renewable_used_kw:[10,20],load_kw:[30,30],ac_grid_net_kw:[50,-10],electrolyzer_power_kw:[40,40],ac_losses_kw:[1,1]},hydrogen:{direct_kgph:[2,2],charge_kgph:[1,1],discharge_kgph:[3,3],production_kgph:[3,3],served_kgph:[5,5],inventory_kg:[180,179]},metrics:{curtailment_kwh:0}};

test('three stable chapters replace the tangled full-width line illustration',()=>{
  const html=energyStory(null,scenario);
  assert.equal((html.match(/class="energy-chapter /g)||[]).length,3);
  assert.equal((html.match(/class="energy-bridge /g)||[]).length,2);
  for (const text of ['电力输入','配电与制氢','储氢与供给','用电负荷']) assert.ok(html.includes(text));
  assert.doesNotMatch(html,/<svg|engineering-symbol|energy-flow-lines/);
});
test('scenario input does not masquerade as computed grid or hydrogen flow',()=>{
  const html=energyStory(null,scenario);
  assert.match(html,/风光可用/);assert.match(html,/15<small>kWh/);
  assert.match(html,/初始储氢库存/);assert.match(html,/180\.0<small>kg/);
  assert.match(html,/电解槽额定功率/);assert.match(html,/100<small>kW/);
  assert.match(html,/场景输入 · 尚未计算/);
  assert.match(html,/入储<\/dt><dd><strong class="energy-pending">待计算/);assert.match(html,/供氢量<\/dt><dd><strong class="energy-pending">待计算/);
});
test('AC imports and exports integrate separately; stock is never summed',()=>{
  const html=energyStory(result,scenario);
  assert.match(html,/电网购电 · AC/);assert.match(html,/25<small>kWh/);
  assert.match(html,/电网外送<\/dt><dd><strong>5<small>kWh/);
  assert.match(html,/期末储氢库存/);assert.match(html,/179\.0<small>kg/);
  assert.match(html,/5\.0<small>kg/);
  assert.match(html,/直供<\/dt><dd><strong>2\.0<small>kg/);assert.match(html,/入储<\/dt><dd><strong>1\.0<small>kg/);assert.match(html,/出储<\/dt><dd><strong>3\.0<small>kg/);
  assert.match(html,/制氢＋压缩用电/);assert.match(html,/47<small>kWh/);
});
test('complete zero values remain real zeros and empty archives remain missing',()=>{
  const zero=energyStory({...result,metrics:{terminal_inventory_kg:0,curtailment_kwh:0}},scenario);
  assert.match(zero,/0\.0<small>kg/);assert.match(zero,/弃风弃光<\/dt><dd><strong>0\.0<small>kWh/);
  const missing=energyStory({},scenario);
  assert.match(missing,/电网购电<\/dt><dd><strong class="energy-pending">待计算/);
  assert.doesNotMatch(missing,/电网购电 · AC/);
  assert.match(missing,/不是现场实测或 AC 校核值/);
});
test('local media has reserved dimensions and is not presented as field data',()=>{
  const html=energyStory(result,scenario);
  for (const match of html.matchAll(/<img src="([^"]+)"[^>]*>/g)) {
    assert.ok(existsSync(new URL('..'+match[1],import.meta.url)),match[1]);
    assert.match(match[0],/width="480" height="260"/);
    assert.match(match[0],/loading="lazy"/);
    assert.match(match[0],/示意配图/);
  }
  assert.match(html,/动画仅表示传输方向，不表示实时功率/);
  assert.match(html,/<details class="energy-accounting">/);
});
test('motion respects static/reduced/offscreen policy without animating layout',()=>{
  const css=readFileSync(new URL('../static/css/energy-story.css',import.meta.url),'utf8');
  assert.match(css,/data-motion-active="false"/);assert.match(css,/prefers-reduced-motion:reduce/);
  assert.match(css,/data-motion-effective="static"/);assert.match(css,/data-motion-mode="static"/);
  assert.match(css,/energy-accounting:not\(\[open\]\)/);
  assert.doesNotMatch(css,/animation:[^;]*(?:width|height)/);
  const source=readFileSync(new URL('../static/js/overview.js',import.meta.url),'utf8');
  assert.match(source,/energyStory\(result, scenario\)/);assert.doesNotMatch(source,/systemFlowGraphic/);
  assert.match(source,/editorial-hero/);assert.match(source,/capabilityGallery\(\)/);assert.match(source,/platformIntro\(\)/);
});
test('images stay unobstructed and supporting accounting is disclosed only on request',()=>{
  const html=energyStory(result,scenario);
  assert.doesNotMatch(html,/energy-story-intro|energy-hydrogen-paths/);
  const visible=html.split('<details class="energy-accounting">')[0];
  assert.doesNotMatch(visible,/直供|入储|出储|AC 网损|压缩机用电/);
  for(const block of html.matchAll(/<div class="energy-product-media">(.*?)<\/div>/g))assert.match(block[1],/^<img[^>]+>$/);
  const css=readFileSync(new URL('../static/css/energy-story.css',import.meta.url),'utf8');
  assert.match(css,/--energy-media-height:clamp\(240px,21vw,330px\)/);
  assert.match(css,/energy-product-media \{ height:var\(--energy-media-height\)/);
  assert.match(css,/energy-story-grid \{[^}]*80px minmax\(0,1\.08fr\) 80px/);
  assert.match(css,/energy-bridge \{[^}]*font-size:18px; font-weight:650/);
  assert.match(css,/energy-bridge i:after \{[^}]*border-top:3px/);
});
