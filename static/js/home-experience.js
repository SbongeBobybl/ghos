import {drawLineChart,legendHtml} from './charts.js';
import {escapeHtml,finiteNumber,formatNumber} from './state.js';

const capabilities=[
  ['风光预测','看清下一天的出力','solar-field.webp','#/multiscale'],
  ['协同制氢','ALK 与 PEM 协同调度','electrolyzer.webp','#/optimizer'],
  ['配网校核','安全边界逐点可见','grid.webp','#/results'],
  ['滚动执行','随观测变化更新计划','wind-hero.webp','#/multiscale'],
  ['方案实验','在同一场景下比较','hydrogen.webp','#/comparison'],
];
const arrow=direction=>`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${direction==='left'?'m14 6-6 6 6 6':'m10 6 6 6-6 6'}"/></svg>`;
export function capabilityGallery(){
  return `<section class="capability-gallery" aria-labelledby="capability-title"><h2 id="capability-title">了解平台的每一步</h2>
    <div class="capability-viewport" tabindex="0" aria-label="平台功能图片，左右方向键切换" aria-roledescription="carousel">
      <div class="capability-track">${capabilities.map(([name,copy,image,route],i)=>`<article class="capability-card" aria-label="${i+1} / ${capabilities.length} · ${name}"><img src="/static/assets/${image}" alt="" width="480" height="600" loading="lazy" decoding="async"><div class="capability-copy"><p>${name}</p><h3>${copy}</h3></div><a href="${route}" class="capability-open" aria-label="进入${name}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 17 17 7M7 7h10v10"/></svg></a></article>`).join('')}</div>
    </div><div class="gallery-controls"><button type="button" class="gallery-previous" aria-label="上一张功能卡片" disabled>${arrow('left')}</button><span class="gallery-position" role="status" aria-live="polite">1 / ${capabilities.length}</span><button type="button" class="gallery-next" aria-label="下一张功能卡片">${arrow('right')}</button></div>
  </section>`;
}
const topics=[
  ['forecast','风光与负荷','查看日前风光荷边界，为调度提供输入。','#/multiscale'],
  ['dispatch','制氢调度','查看 ALK、PEM 的逐时分配与产氢结果。','#/optimizer'],
  ['network','配电网校核','查看各时段电压范围与线路负载。','#/results'],
];
export function platformIntro(){
  return `<section class="platform-intro" aria-labelledby="platform-intro-title"><header><h2 id="platform-intro-title">从预测到调度</h2><a class="text-link" href="#/history">浏览运行档案 ↗</a></header>
    <div class="platform-intro-stage"><div class="platform-intro-options">${topics.map(([key,title,copy,route],i)=>`<div class="intro-option"><button id="intro-${key}" type="button" data-intro-topic="${key}" aria-expanded="${i===0}" aria-controls="intro-copy-${key}"><span>${title}</span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button><div id="intro-copy-${key}" ${i?'hidden':''}><p>${copy}</p><a href="${route}" class="text-link">进入${title} ↗</a></div></div>`).join('')}</div>
    <div class="platform-intro-output" aria-label="平台实际计算输出"><div class="intro-result-body"><p class="intro-loading" role="status">正在读取运行样例…</p></div></div></div></section>`;
}
export function carouselIndex(index,delta,length){return Math.max(0,Math.min(Math.max(0,length-1),index+delta));}
export function carouselStops(offsets,maxScroll){return [...new Set(offsets.map(x=>Math.min(Math.max(0,maxScroll),x)))];}
export function smoothHomeMotion(doc=document){return doc.documentElement.dataset.motionMode!=='static' && doc.documentElement.dataset.motionEffective!=='static' && !doc.hidden && !globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;}
export function proofFromCurrent(result,scenario){
  if(!scenario?.electrolyzers||result?.ac_validation?.passed!==true||!Array.isArray(result.labels)||!result.labels.length)return null;
  const groups={};
  for(const kind of ['ALK','PEM']){
    const assets=(scenario?.electrolyzers||[]).filter(a=>a.kind===kind);
    if(!assets.every(a=>result.electrolyzers?.[a.id]?.power_kw?.length===result.labels.length))return null;
    groups[kind]=result.labels.map((_,t)=>assets.reduce((sum,a)=>sum+Number(result.electrolyzers[a.id].power_kw[t]),0));
  }
  return {provenance:{run_id:result.run_id,case_sha256:result.case_sha256,model_version:result.model_version,ac_passed:true,kind:'current_result'},labels:result.labels,metrics:result.metrics,series:result.series,electrolyzer_groups:groups,model_limits:{v_min_pu:scenario?.model?.validation_v_min_pu,v_max_pu:scenario?.model?.validation_v_max_pu}};
}
export function validHomeProof(proof){
  const n=proof?.labels?.length;
  return !!n && proof.provenance?.ac_passed===true && ['load_kw','renewable_available_kw','ac_voltage_min_non_slack_pu','ac_voltage_max_non_slack_pu'].every(k=>Array.isArray(proof.series?.[k])&&proof.series[k].length===n&&proof.series[k].every(v=>finiteNumber(v)!==null))
    && ['ALK','PEM'].every(k=>proof.electrolyzer_groups?.[k]?.length===n&&proof.electrolyzer_groups[k].every(v=>finiteNumber(v)!==null));
}
const mounted=new WeakMap();
export function disposeHomeExperience(root){mounted.get(root)?.destroy();mounted.delete(root);}
export function mountHomeExperience(root,state={}){
  disposeHomeExperience(root);
  const viewport=root.querySelector('.capability-viewport'),cards=[...root.querySelectorAll('.capability-card')],previous=root.querySelector('.gallery-previous'),next=root.querySelector('.gallery-next'),position=root.querySelector('.gallery-position');
  let index=0,stops=[0],scrollTimer=0,disposed=false,topic='forecast',proof=null,viewAnimation=null;
  const controller=new AbortController(),listeners=[];
  const listen=(el,event,fn)=>{el?.addEventListener(event,fn);listeners.push(()=>el?.removeEventListener(event,fn));};
  const measure=()=>{if(!viewport||!cards.length)return;stops=carouselStops(cards.map(card=>card.offsetLeft-cards[0].offsetLeft),viewport.scrollWidth-viewport.clientWidth);index=carouselIndex(index,0,stops.length);};
  const sync=()=>{if(!previous)return;previous.disabled=index===0;next.disabled=index===stops.length-1;position.textContent=`${index+1} / ${stops.length}`;position.setAttribute('aria-label',`功能图集第 ${index+1} 屏，共 ${stops.length} 屏`);};
  const go=delta=>{index=carouselIndex(index,delta,stops.length);viewport?.scrollTo({left:stops[index],behavior:smoothHomeMotion()?'smooth':'instant'});sync();};
  const settle=()=>{if(!viewport)return;let distance=Infinity;stops.forEach((left,i)=>{const d=Math.abs(left-viewport.scrollLeft);if(d<distance){distance=d;index=i;}});sync();};
  listen(previous,'click',()=>go(-1));listen(next,'click',()=>go(1));
  listen(viewport,'keydown',event=>{if(event.target!==viewport)return;if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();go(event.key==='ArrowLeft'?-1:1);}});
  listen(viewport,'scroll',()=>{clearTimeout(scrollTimer);scrollTimer=setTimeout(settle,160);});
  const resize=typeof ResizeObserver==='function'?new ResizeObserver(()=>{if(!disposed){measure();viewport?.scrollTo({left:stops[index],behavior:'instant'});sync();}}):null;
  if(viewport)resize?.observe(viewport);
  const output=root.querySelector('.intro-result-body');
  const renderProof=()=>{
    if(disposed||!output||!proof)return;
    const m=proof.metrics||{},rows=[];let title,unit,datasets;
    if(topic==='forecast'){title='24 h 风光荷边界';unit='kW';datasets=[{label:'负荷',values:proof.series.load_kw,color:'#356481',marker:'circle'},{label:'可用风光',values:proof.series.renewable_available_kw,color:'#529b86',marker:'triangle'}];rows.push(['负荷峰值',Math.max(...proof.series.load_kw),'kW',0],['风光峰值',Math.max(...proof.series.renewable_available_kw),'kW',0]);}
    else if(topic==='dispatch'){title='ALK / PEM 逐时调度';unit='kW';datasets=[{label:'ALK',values:proof.electrolyzer_groups.ALK,color:'#356481',marker:'circle'},{label:'PEM',values:proof.electrolyzer_groups.PEM,color:'#529b86',marker:'triangle'}];rows.push(['产氢',m.hydrogen_production_kg,'kg',1],['运行成本',m.dispatch_cost_yuan,'元',0]);}
    else{title='AC 节点电压范围';unit='p.u.';datasets=[{label:'最低节点',values:proof.series.ac_voltage_min_non_slack_pu,color:'#356481',marker:'circle'},{label:'最高非平衡节点',values:proof.series.ac_voltage_max_non_slack_pu,color:'#529b86',marker:'triangle'}];rows.push(['最低电压',m.ac_voltage_min_pu,'p.u.',4],['最大线路负载',m.ac_max_line_loading_pct,'%',1]);}
    viewAnimation?.cancel();
    output.innerHTML=`<header class="intro-chart-head"><h3>${title}</h3><span>${proof.provenance.kind==='current_result'?'当前运行结果':'已归档仿真结果'}</span></header><div class="intro-chart-legend">${legendHtml(datasets)}</div><canvas class="intro-proof-chart" aria-label="${title}，平台计算记录"></canvas><dl class="intro-proof-metrics">${rows.map(([label,value,unit,digits])=>`<div><dt>${label}</dt><dd>${formatNumber(value,digits)} <small>${unit}</small></dd></div>`).join('')}</dl><details class="intro-provenance"><summary>数据来源</summary><p>平台仿真输出，非现场实测。记录 ${escapeHtml(proof.provenance.run_id||'未提供')} · ${escapeHtml(proof.provenance.model_version||'未注明版本')}。</p><p>当前展示${topic==='network'?'独立 AC 校核结果':topic==='forecast'?'本次日前求解采用的预测边界':'本次求解输出'}，不代表当前场景的实时运行。${topic==='network'?'电压范围不含给定平衡节点。':''}</p></details>`;
    const provenance=output.querySelector('.intro-provenance');
    provenance.insertAdjacentHTML('beforeend',`<div class="intro-data-table"><table><caption>${title} · ${unit}</caption><thead><tr><th scope="col">时刻</th>${datasets.map(d=>`<th scope="col">${escapeHtml(d.label)}</th>`).join('')}</tr></thead><tbody>${proof.labels.map((label,t)=>`<tr><th scope="row">${escapeHtml(label)}</th>${datasets.map(d=>`<td>${formatNumber(d.values[t],topic==='network'?4:1)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
    drawLineChart(output.querySelector('canvas'),proof.labels,datasets,{includeZero:topic!=='network',xLabel:'时间',yLabel:unit,axisDigits:topic==='network'?3:0});
    if(smoothHomeMotion()&&output.animate)viewAnimation=output.animate([{opacity:.3,transform:'translateY(6px)'},{opacity:1,transform:'none'}],{duration:300,easing:'cubic-bezier(.16,1,.3,1)'});
  };
  for(const button of root.querySelectorAll('[data-intro-topic]'))listen(button,'click',()=>{
    topic=button.dataset.introTopic;
    for(const item of root.querySelectorAll('[data-intro-topic]')){const active=item===button;item.setAttribute('aria-expanded',String(active));root.querySelector(`#intro-copy-${item.dataset.introTopic}`).hidden=!active;}
    renderProof();
  });
  mounted.set(root,{destroy(){disposed=true;clearTimeout(scrollTimer);controller.abort();viewAnimation?.cancel();resize?.disconnect();listeners.forEach(fn=>fn());}});
  measure();sync();
  const current=state.resultOrigin==='history'&&!state.resultScenario?null:proofFromCurrent(state.result,state.resultScenario||state.scenario);
  if(validHomeProof(current)){proof=current;renderProof();}
  else fetch('/static/data/home-evidence.json',{signal:controller.signal}).then(r=>{if(!r.ok)throw new Error('sample unavailable');return r.json();}).then(value=>{if(disposed)return;if(!validHomeProof(value))throw new Error('sample incomplete');proof=value;renderProof();}).catch(error=>{if(!disposed&&error.name!=='AbortError'&&output)output.innerHTML='<p class="intro-loading">运行样例暂不可用，可在运行档案中查看结果。</p>';});
}
