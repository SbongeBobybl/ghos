"use strict";

import { api } from "./api.js";
import {
  announceError, booleanLabel, downloadBlob, escapeHtml, finiteNumber, formatNumber, scientific, statusClass, store,
  toast, unwrapRun,
} from "./state.js";

export async function refreshHistory(limit = 80) {
  try {
    const [runsPayload, experimentPayload] = await Promise.all([api.listRuns(limit), api.listExperiments(20)]);
    const runs = runsPayload.runs || [];
    const experiments = experimentPayload.experiments || [];
    store.set({ history: runs, experiments }, "history-refreshed");
    return runs;
  } catch (error) {
    announceError(`运行档案读取失败：${error.message}`);
    return [];
  }
}

async function loadRun(runId) {
  try {
    const payload = await api.getRun(runId);
    const { result, scenario, archiveMeta } = unwrapRun(payload);
    store.set({ result, resultScenario: scenario || null, resultOrigin: "history", runArchiveMeta: archiveMeta }, "history-run-loaded");
    toast(`已载入历史运行 ${runId.slice(0, 8)}；未重新计算`, "success");
  } catch (error) { announceError(`运行详情读取失败：${error.message}`); }
}

async function downloadRun(result, format) {
  if (!result?.run_id) return;
  try {
    const file = await api.downloadRun(result.run_id, format);
    downloadBlob(file.blob, file.filename, file.blob.type);
  } catch (error) { announceError(`档案导出失败：${error.message}`); }
}

function statusBadge(status) {
  const kind = statusClass(status);
  return `<span class="run-status-mark ${kind === "success" ? "success" : kind === "failed" ? "failed" : ""}">${escapeHtml(status || "—")}</span>`;
}

function runsTable(history) {
  if (!history.length) return '<div class="empty-panel"><div><h3>暂无运行档案</h3><p>运行优化后可在这里查看历史记录。</p></div></div>';
  return `<div class="table-wrap"><table><caption>SQLite runs 表最近 ${history.length} 条记录</caption><thead><tr><th>创建时间</th><th>状态</th><th>模型版本</th><th>场景哈希</th><th>运行 ID</th></tr></thead><tbody>${history.map((run) => `<tr class="clickable-row" tabindex="0" role="button" data-run-id="${escapeHtml(run.id)}" aria-label="载入运行 ${escapeHtml(run.id)}"><td>${escapeHtml(new Date(run.created_at).toLocaleString("zh-CN"))}</td><td>${statusBadge(run.status)}</td><td>${escapeHtml(run.model_version || "—")}</td><td class="mono" title="${escapeHtml(run.case_sha256 || "")}">${escapeHtml(run.case_sha256 ? `${run.case_sha256.slice(0, 12)}…` : "—")}</td><td class="mono">${escapeHtml(run.id.slice(0, 8))}</td></tr>`).join("")}</tbody></table></div>`;
}


function experimentStrip(experiments = []) {
  if (!experiments.length) return "";
  return `<section class="experiment-archive"><div class="section-inline-head"><div><p class="eyebrow">EXPERIMENT ARCHIVE</p><h2>最近实验</h2></div><p>方案对比与极限工况会独立留档。</p></div><div class="experiment-strip">${experiments.slice(0, 6).map((item) => `<article><span>${escapeHtml(item.experiment_type === "STRESS_TEST" ? "极限工况" : "方案实验")}</span><strong>${escapeHtml(item.name || "实验")}</strong><small>${escapeHtml(new Date(item.created_at).toLocaleString("zh-CN"))}</small><code>${escapeHtml((item.id || "").slice(0, 8))}</code></article>`).join("")}</div></section>`;
}
function detail(result, origin, archiveMeta, scenario) {
  if (!result) return '<div class="empty-panel"><div><h3>选择一条运行记录</h3><p>点击左侧档案行可查看完整求解、物理校核和闭环信息。</p></div></div>';
  const solver = result.solver || {}, model = solver.model_size || {}, ac = result.ac_validation || {}, loss = result.loss_closure || {}, metrics = result.metrics || {};
  const periods = scenario?.time?.periods ?? scenario?.load_multiplier?.length ?? null;
  const step = scenario?.time?.step_hours ?? null;
  const source = scenario?.provenance?.network || scenario?.description || "—";
  const maxLoading = finiteNumber(ac.max_line_loading_ratio);
  return `<div class="notice ${origin === "history" ? "warning" : "success"}" style="margin-bottom:12px">${origin === "history" ? "当前展示历史归档记录，没有重新调用优化器；是否可执行以状态与 AC 证书为准。" : "当前展示本次新计算结果。"}</div>
    ${scenario ? "" : '<div class="notice danger" style="margin-bottom:12px">该旧档案缺少本次运行的场景快照。为避免把结果错误套到当前拓扑，节点、支路与时序叠加已禁用。</div>'}
    <div class="certificate-grid" style="margin-bottom:12px"><div class="certificate-item"><span>运行 ID</span><strong class="mono">${escapeHtml(result.run_id || "—")}</strong></div><div class="certificate-item"><span>状态</span><strong>${escapeHtml(result.status || "—")}</strong></div><div class="certificate-item"><span>模型版本</span><strong>${escapeHtml(result.model_version || "—")}</strong></div><div class="certificate-item"><span>场景哈希</span><strong class="mono">${escapeHtml(result.case_sha256 || "—")}</strong></div><div class="certificate-item"><span>目标值</span><strong>${formatNumber(metrics.objective_yuan,4)} 元</strong></div><div class="certificate-item"><span>AC 校核</span><strong>${booleanLabel(ac.passed)}</strong></div></div>
    <details class="disclosure" open><summary>基本信息与场景快照</summary><div class="table-wrap"><table><tbody><tr><th>创建时间</th><td>${archiveMeta?.created_at ? escapeHtml(new Date(archiveMeta.created_at).toLocaleString("zh-CN")) : "—"}</td></tr><tr><th>完成时间</th><td>${archiveMeta?.finished_at ? escapeHtml(new Date(archiveMeta.finished_at).toLocaleString("zh-CN")) : "—"}</td></tr><tr><th>场景名称</th><td>${escapeHtml(scenario?.name || "—")}</td></tr><tr><th>场景来源</th><td>${escapeHtml(source)}</td></tr><tr><th>调度时域</th><td>${periods === null ? "—" : `${escapeHtml(periods)} 时段 × ${escapeHtml(step ?? "—")} h`}</td></tr></tbody></table></div></details>
    <details class="disclosure" style="margin-top:8px" open><summary>求解信息</summary><div class="table-wrap"><table><tbody><tr><th>solver</th><td>${escapeHtml(solver.name || "—")} ${escapeHtml(solver.version || "")}</td></tr><tr><th>termination</th><td>${escapeHtml(solver.termination_condition || "—")}</td></tr><tr><th>incumbent / best bound</th><td>${formatNumber(solver.incumbent_objective,6)} / ${formatNumber(solver.best_bound,6)}</td></tr><tr><th>MIP gap</th><td>${scientific(solver.mip_gap,3)}</td></tr><tr><th>variables / constraints</th><td>${formatNumber(model.variables,0)} / ${formatNumber(model.constraints,0)}</td></tr><tr><th>solve / total time</th><td>${formatNumber(solver.solve_seconds,3)} / ${formatNumber(solver.total_seconds,3)} s</td></tr></tbody></table></div></details>
    <details class="disclosure" style="margin-top:8px"><summary>物理验证</summary><div class="table-wrap"><table><tbody><tr><th>AC passed</th><td>${booleanLabel(ac.passed, "true", "false")}</td></tr><tr><th>电压范围</th><td>${formatNumber(ac.min_voltage_pu,4)}–${formatNumber(ac.max_voltage_pu,4)} p.u.</td></tr><tr><th>最大线路负载率</th><td>${maxLoading === null ? "N/A" : `${formatNumber(maxLoading * 100,2)}%`}</td></tr><tr><th>电网交换约束</th><td>${booleanLabel(ac.grid_exchange_ok)}</td></tr><tr><th>AC 网损</th><td>${formatNumber(metrics.ac_total_loss_kwh,3)} kWh</td></tr></tbody></table></div></details>
    <details class="disclosure" style="margin-top:8px"><summary>网损闭环</summary><div class="table-wrap"><table><tbody><tr><th>迭代 / 求解次数</th><td>${formatNumber(loss.correction_iterations,0)} / ${formatNumber(loss.total_solves,0)}</td></tr><tr><th>电流平方残差</th><td>${scientific(loss.final_current_sq_residual_pu,4)} p.u.</td></tr><tr><th>P mismatch</th><td>${formatNumber(loss.final_active_grid_mismatch_kw,4)} kW</td></tr><tr><th>Q mismatch</th><td>${formatNumber(loss.final_reactive_grid_mismatch_kvar,4)} kvar</td></tr></tbody></table></div></details>
    <div class="form-footer"><button class="button" id="historyPrint" type="button">打印当前详情</button><button class="button" id="historyCsv" type="button">CSV</button><button class="button" id="historyJson" type="button">JSON 复现包</button>${scenario ? '<a class="button primary" href="#/results">打开结果分析</a>' : '<button class="button primary" type="button" disabled title="档案缺少场景快照">结果分析不可用</button>'}</div>`;
}

function bindRows(root) {
  const activate = (row) => row && loadRun(row.dataset.runId);
  root.querySelectorAll("[data-run-id]").forEach((row) => {
    row.addEventListener("click", () => activate(row));
    row.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); activate(row); } });
  });
}

export function renderHistory(root, state) {
  root.innerHTML = `<header class="page-header"><div class="page-header-copy"><p class="eyebrow">RUN ARCHIVE · SQLITE</p><h2>运行档案</h2><p>检索运行记录、场景快照与物理校核。</p></div><div class="page-actions"><button id="refreshHistory" class="button" type="button">刷新档案</button></div></header>
    ${experimentStrip(state.experiments || [])}
    <div class="grid split-main"><article class="card"><div class="card-head"><div><p class="eyebrow">ARCHIVED RUNS</p><h2>运行列表</h2><p>选择记录查看技术详情</p></div><span class="badge">${state.history.length} 条</span></div><div class="card-body compact">${runsTable(state.history)}</div></article>
    <article class="card"><div class="card-head"><div><p class="eyebrow">RUN CERTIFICATE</p><h2>技术详情</h2></div>${state.result ? statusBadge(state.result.status) : ""}</div><div class="card-body">${detail(state.result, state.resultOrigin, state.runArchiveMeta, state.resultOrigin === "history" ? state.resultScenario : (state.resultScenario || state.scenario))}</div></article></div>`;
  bindRows(root);
  root.querySelector("#refreshHistory")?.addEventListener("click", () => refreshHistory());
  root.querySelector("#historyPrint")?.addEventListener("click", () => window.print());
  root.querySelector("#historyJson")?.addEventListener("click", () => downloadRun(state.result, "json"));
  root.querySelector("#historyCsv")?.addEventListener("click", () => downloadRun(state.result, "csv"));
}
