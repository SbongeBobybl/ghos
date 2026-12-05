import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const read=path=>readFileSync(new URL(`../static/${path}`,import.meta.url),'utf8');

test('the shared layout layer preserves existing styles and keeps navigation last',()=>{
  const html=read('index.html');
  assert.ok(html.indexOf('/static/css/stress-layout.css')<html.indexOf('/static/css/workspace-layout.css'));
  assert.ok(html.indexOf('/static/css/workspace-layout.css')<html.indexOf('/static/css/header-navigation.css'));
  assert.match(html, /development-attribution/);
});

test('workspace spacing and type use existing local fonts and semantic colours',()=>{
  const css=read('css/workspace-layout.css');
  assert.match(css,/--workspace-content-max:1320px/);
  assert.match(css,/font-size:34px!important/);
  assert.match(css,/font-size:15px!important/);
  assert.match(css,/font-size:14px!important/);
  assert.doesNotMatch(css,/@import|url\(/);
  assert.match(css,/var\(--text-secondary\)/);
});

test('layout refactoring does not replace photos, introduce effects or hide data',()=>{
  for(const path of ['css/workspace-layout.css','css/workspace-detail-layout.css','css/workspace-lab-layout.css']){
    const css=read(path);
    assert.doesNotMatch(css,/\b(?:animation|transform|filter|opacity)\s*:/);
    assert.doesNotMatch(css,/\bdisplay\s*:\s*none|\bvisibility\s*:\s*hidden/);
    assert.doesNotMatch(css,/\boverflow(?:-x|-y)?\s*:\s*hidden/);
  }
});

test('main landing focus stays visible without erasing interactive focus rings',()=>{
  const css=read('css/workspace-layout.css');
  assert.match(css,/#page-content:focus-visible\s*\{\s*box-shadow:inset 0 2px var\(--accent\)/);
  assert.match(css,/:is\(\.tab-button,\.scenario-tab\):focus-visible\s*\{\s*outline:2px solid/);
  assert.doesNotMatch(css,/\*:focus|button:focus\s*\{\s*outline:none/);
  assert.match(css,/html\s*\{\s*scroll-padding-top:84px/);
  assert.match(css,/scroll-margin-top:84px/);
});

test('detail layouts keep table scrolling and provenance wrapping',()=>{
  const css=read('css/workspace-detail-layout.css');
  assert.match(css,/overflow-wrap:anywhere/);
  assert.match(css,/\.dc-log-table\s*\{[^}]*overflow:auto/s);
  assert.match(css,/\.certificate-item strong\s*\{[^}]*font-size:14px/s);
  assert.match(css,/grid-template-columns:minmax\(0,1\.1fr\) minmax\(420px,1fr\)/);
});
