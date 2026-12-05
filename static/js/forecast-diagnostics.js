"use strict";
import { escapeHtml, finiteNumber, formatNumber } from "./state.js";

export function forecastQualityReview(pack) {
  if (!pack) return "";
  const channels = ["wind", "pv", "load"];
  const names = { wind: "风电", pv: "光伏", load: "负荷" };
  const warnings = channels.filter((key) => pack[key]?.diagnostics?.status === "low_backtest_skill"
    || (finiteNumber(pack[key]?.metrics?.r2) !== null && pack[key].metrics.r2 < 0));
  const title = warnings.length ? `${warnings.map((key)=>names[key]).join(" / ")}预测需谨慎使用` : "预测质量需结合回测判断";
  return `<div class="forecast-quality-review"><div><strong>${escapeHtml(title)}</strong><p>${warnings.length ? "留出日回测未显示稳定预测能力。" : "单个留出日不足以证明长期预测性能。"} 当前模型未接入未来气象预报，不能当作现场实测。</p></div><button id="showForecastDiagnostics" class="text-button" type="button">查看资源与回测 ↓</button></div>`;
}

export function windResourceDiagnostics(pack, history) {
  const resource = pack?.history_provenance?.wind_resource || history?._meta?.wind_resource;
  const diag = pack?.wind?.diagnostics;
  const metrics = diag?.holdout_metrics || pack?.wind?.metrics || {};
  const baseline = diag?.persistence_baseline;
  const cells = [
    ["历史平均风速", resource?.wind_speed_mean_ms, "m/s", 2],
    ["低于切入风速的小时", resource?.below_cut_in_pct, "%", 1],
    ["历史风电容量因子", resource?.derived_capacity_factor_pct, "%", 2],
    ["风电回测 R²", metrics.r2, "", 3],
    ["模型回测 RMSE", metrics.rmse, "kW", 2],
    ["前一日同期基线 RMSE", baseline?.metrics?.rmse, "kW", 2],
  ];
  const curve = resource?.power_curve;
  const curveCopy = curve ? `使用 ${formatNumber(resource.wind_speed_height_m,0)} m 高度风速；切入 / 额定 / 切出风速 ${formatNumber(curve.cut_in_ms,1)} / ${formatNumber(curve.rated_ms,1)} / ${formatNumber(curve.cut_out_ms,1)} m/s。装机 ${formatNumber(resource.rated_capacity_kw,0)} kW。功率采用通用分段立方曲线，不是设备厂商认证曲线；未计入空气密度、尾流与设备可用率损失。` : "该旧记录未保存风资源诊断；重新预测后可查看风速高度、切入风速与容量因子。不会人为放大风电曲线。";
  const skill = finiteNumber(baseline?.rmse_skill_score);
  const skillCopy = skill === null ? "" : `该留出日模型相对前一日同期基线的 RMSE 改善率为 ${formatNumber(skill*100,1)}%${skill < 0 ? "（负值表示不如基线）" : ""}。`;
  return `<h4>风资源与预测质量</h4><div class="forecast-resource-facts">${cells.map(([label,value,unit,digits])=>`<div><span>${escapeHtml(label)}</span><strong>${finiteNumber(value) === null ? "—" : `${formatNumber(value,digits)}${unit ? ` ${unit}` : ""}`}</strong></div>`).join("")}</div><p class="forecast-diagnostic-copy">${escapeHtml(curveCopy)}</p><p class="forecast-diagnostic-copy">${escapeHtml(skillCopy)} R² 为负说明该留出日的预测误差平方和大于用该日平均值解释数据的误差平方和；这里只验证了一个历史日，不能据此推断全年效果。低风速下出力低不等于单位转换错误，装机容量也不等于全天可用功率。</p><p class="forecast-diagnostic-copy">阴影区间由历史回测残差估计，未经过多日覆盖率校准，不能保证未来有 95% 覆盖率。</p>`;
}
