import { energyFlowSummary } from './dispatch-visuals.js';
import { finiteNumber, formatNumber } from './state.js';

// Presentation only. Never synthesize telemetry or combine electrical and H2 units.
export function energyStory(result, scenario) {
  const f = energyFlowSummary(result, scenario);
  const value = (n, unit, digits = 0) => n === null || n === undefined ? '<strong class="energy-pending">待计算</strong>'
    : `<strong>${formatNumber(n, digits)}<small>${unit}</small></strong>`;
  const metric = (label, n, unit, digits = 0) => `<div class="energy-reading"><dt>${label}</dt><dd>${value(n,unit,digits)}</dd></div>`;
  const capacity = (scenario?.electrolyzers || []).reduce((total, asset) => total +
    (asset.breakpoints || []).reduce((max, point) => Math.max(max, finiteNumber(point.p_kw) ?? 0), 0), 0);
  const link = (kind, active) => `<div class="energy-bridge ${kind} ${!result ? 'schematic' : active ? 'active' : ''}" aria-hidden="true"><span>${kind === 'electric' ? '电能' : '氢能'}</span><i><b></b></i></div>`;
  const photo = (name, alt) => `<div class="energy-product-media"><img src="${name}" alt="${alt}" width="480" height="260" loading="lazy" decoding="async"></div>`;
  return `<figure class="energy-story" data-motion-scene>
    <p class="energy-story-status">${result ? `${formatNumber(f.hours,0)} h 调度累计` : '场景输入 · 尚未计算'}</p>
    <div class="energy-story-grid">
      <section class="energy-chapter energy-source" aria-label="电力输入">
        ${photo('/static/assets/hydrogen-v3/01_WEB_PHOTOS/web_wind_solar_01.png','风机与光伏阵列示意配图')}
        <div class="energy-chapter-copy"><header><span>01</span><h4>电力输入</h4></header>
          <dl>${metric(result ? '风光利用（含外送）' : '风光可用',f.renewable,'kWh')}
          ${metric(f.gridBasis === 'ac' ? '电网购电 · AC' : '电网购电',f.gridImport,'kWh')}</dl>
        </div>
      </section>
      ${link('electric',f.renewable > 0 || f.gridImport > 0)}
      <section class="energy-chapter energy-conversion" aria-label="配电与制氢">
        ${photo('/static/assets/electrolyzer.webp','工业电解槽示意配图')}
        <div class="energy-chapter-copy"><header><span>02</span><h4>配电与制氢</h4></header>
          <dl>${metric('用电负荷',f.load,'kWh')}
          ${metric(result ? f.hydrogenEnergy !== null ? '制氢＋压缩用电' : '电解制氢用电' : '电解槽额定功率',result ? f.hydrogenEnergy ?? f.electrolysis : capacity,result ? 'kWh' : 'kW')}</dl>
        </div>
      </section>
      ${link('hydrogen',f.production > 0)}
      <section class="energy-chapter energy-hydrogen" aria-label="储氢与供氢">
        ${photo('/static/assets/hydrogen.webp','储氢与制氢设施示意配图')}
        <div class="energy-chapter-copy"><header><span>03</span><h4>储氢与供给</h4></header>
          <dl class="energy-hydrogen-readings">${metric(result ? '期末储氢库存' : '初始储氢库存',f.inventory,'kg',1)}${metric('供氢量',f.supplied,'kg',1)}</dl>
        </div>
      </section>
    </div>
    <details class="energy-accounting"><summary>查看能量明细<span aria-hidden="true">＋</span></summary><dl>
      ${metric('电网外送',f.gridExport,'kWh')}${metric('产氢量',f.production,'kg',1)}${metric('直供',f.direct,'kg',1)}${metric('入储',f.charge,'kg',1)}${metric('出储',f.discharge,'kg',1)}${metric('弃风弃光',f.curtailment,'kWh',1)}${metric('AC 网损',f.losses,'kWh',1)}${metric('压缩机用电',f.compressor,'kWh',1)}
    </dl><p>${scenario?.buses?.length || 0} 节点 · ${scenario?.branches?.length || 0} 支路 · ALK / PEM。${result ? f.gridBasis === 'ac' ? '购电和外送由 AC 校核净交换功率分别积分。' : '购电为调度计划值，不是现场实测或 AC 校核值。' : '优化完成后显示累计结果。'}库存与累计流量分别核算。</p><p>动画仅表示传输方向，不表示实时功率。</p></details>
    <figcaption>${result ? '当前调度结果' : '当前场景输入'} · 设备配图为示意</figcaption>
  </figure>`;
}
