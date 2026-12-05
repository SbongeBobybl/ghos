import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { engineeringSymbol } from '../static/js/engineering-symbols.js';

const kinds=['renewable','grid','network','load','electrolysis','storage','demand'];
test('all equipment pictograms share grid, stroke and rounded junctions',()=>{
  for (const kind of kinds) {
    const svg=engineeringSymbol(kind);
    assert.match(svg,/viewBox="0 0 64 64"/);
    assert.match(svg,/stroke-width="2"/);
    assert.match(svg,/stroke-linecap="round" stroke-linejoin="round"/);
    assert.match(svg,/fill="none"/);
    assert.doesNotMatch(svg,/<text|<image|filter|marker/);
  }
});
test('only the three identical turbine blades and their common hub rotate',()=>{
  const svg=engineeringSymbol('renewable');
  const [rotor,tower]=svg.split('</g>');
  const blades=[...rotor.matchAll(/<path d="([^"]+)"/g)].map(m=>m[1]);
  assert.equal(blades.length,3);
  assert.equal(new Set(blades).size,1);
  assert.match(rotor,/<circle cx="32" cy="23" r="2.5"/);
  assert.match(rotor,/rotate\(120 32 23\)/);
  assert.match(rotor,/rotate\(240 32 23\)/);
  assert.doesNotMatch(tower,/transform/);
  assert.match(tower,/M30 26 28 56h8l-2-30/);
});
test('pictogram furniture is inset from the viewBox and supports are paired',()=>{
  for (const kind of kinds) {
    for (const rectangle of engineeringSymbol(kind).matchAll(/<rect ([^>]+)\/>/g)) {
      const attrs=Object.fromEntries([...rectangle[1].matchAll(/(\w+)="([\d.]+)"/g)].map(m=>[m[1],Number(m[2])]));
      assert.ok(attrs.x>=8 && attrs.y>=8,`${kind}: left/top safe inset`);
      assert.ok(attrs.x+attrs.width<=56 && attrs.y+attrs.height<=56,`${kind}: right/bottom safe inset`);
    }
  }
  assert.match(engineeringSymbol('storage'),/M20 48v8M44 48v8/);
  assert.match(engineeringSymbol('electrolysis'),/M20 50v6M44 50v6/);
  assert.match(engineeringSymbol('network'),/M24 20v34M40 20v34/);
});
test('unknown equipment retains the same family rather than a missing asset',()=>{
  assert.equal(engineeringSymbol('unknown'),engineeringSymbol('network'));
});
test('tiles preserve padding, anchored center and clipped viewport',()=>{
  const css=readFileSync(new URL('../static/css/interface-polish.css',import.meta.url),'utf8');
  assert.match(css,/\.energy-flow-node \{[^}]*translate\(-50%,-36px\)/);
  assert.match(css,/\.flow-symbol \{[^}]*width:72px; height:72px;[^}]*box-sizing:border-box/);
  assert.match(css,/\.engineering-symbol \{ width:48px!important; height:48px!important;[^}]*overflow:hidden/);
});
