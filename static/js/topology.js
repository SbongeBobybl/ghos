"use strict";

import { assetSvg } from "./asset-visuals.js";

import { escapeHtml, finiteNumber, formatNumber, scenarioLabels } from "./state.js";

const VIEWBOX = { width: 1120, height: 560 };
const IEEE33_POSITIONS = {
  1:[70,245],2:[130,245],3:[190,245],4:[250,245],5:[310,245],6:[370,245],7:[430,245],8:[490,245],9:[550,245],10:[610,245],11:[670,245],12:[730,245],13:[790,245],14:[850,245],15:[910,245],16:[970,245],17:[1030,245],18:[1090,245],
  19:[130,370],20:[190,370],21:[250,370],22:[310,370],23:[190,120],24:[250,120],25:[310,120],
  26:[370,490],27:[430,490],28:[490,490],29:[550,490],30:[610,490],31:[670,490],32:[730,490],33:[790,490],
};
const IEEE33_EDGES = new Set([
  ...Array.from({ length:17 }, (_, index) => `${index + 1}-${index + 2}`),
  "2-19","19-20","20-21","21-22","3-23","23-24","24-25","6-26","26-27","27-28","28-29","29-30","30-31","31-32","32-33",
]);

function genericLayout(scenario, ids) {
  const root = Number(scenario?.base?.slack_bus ?? ids[0] ?? 1);
  const adjacency = new Map(ids.map((id) => [id, []]));
  for (const branch of scenario?.branches || []) {
    const from = Number(branch.from_bus), to = Number(branch.to_bus);
    if (!adjacency.has(from) || !adjacency.has(to)) continue;
    adjacency.get(from).push(to); adjacency.get(to).push(from);
  }
  adjacency.forEach((neighbors) => neighbors.sort((a, b) => a - b));
  const parent = new Map([[root, null]]), depth = new Map([[root, 0]]), order = [], queue = [root];
  while (queue.length) {
    const id = queue.shift(); order.push(id);
    for (const next of adjacency.get(id) || []) {
      if (parent.has(next)) continue;
      parent.set(next, id); depth.set(next, (depth.get(id) || 0) + 1); queue.push(next);
    }
  }
  ids.filter((id) => !parent.has(id)).sort((a, b) => a - b).forEach((id) => { parent.set(id, null); depth.set(id, 0); order.push(id); });
  const children = new Map(ids.map((id) => [id, []]));
  parent.forEach((p, id) => { if (p !== null && children.has(p)) children.get(p).push(id); });
  const leafY = new Map(); let leafIndex = 0;
  function assignY(id, visiting = new Set()) {
    if (leafY.has(id)) return leafY.get(id);
    if (visiting.has(id)) return leafIndex++;
    visiting.add(id);
    const next = children.get(id) || [];
    const y = next.length ? next.map((child) => assignY(child, new Set(visiting))).reduce((sum, value) => sum + value, 0) / next.length : leafIndex++;
    leafY.set(id, y); return y;
  }
  order.forEach((id) => assignY(id));
  const maxDepth = Math.max(1, ...depth.values()), rawMaxLeaf = Math.max(0, ...leafY.values());
  return Object.fromEntries(order.map((id) => [id, [
    70 + (depth.get(id) || 0) * 980 / maxDepth,
    rawMaxLeaf === 0 ? VIEWBOX.height / 2 : 70 + (leafY.get(id) || 0) * 410 / rawMaxLeaf,
  ]]));
}

export function layoutPositions(scenario) {
  const ids = (scenario?.buses || []).map((bus) => Number(bus.id)).filter(Number.isFinite);
  const idSet = new Set(ids);
  const standardEdges = new Set((scenario?.branches || []).filter((branch) => Number(branch.from_bus) >= 1 && Number(branch.from_bus) <= 33 && Number(branch.to_bus) >= 1 && Number(branch.to_bus) <= 33).map((branch) => [Number(branch.from_bus), Number(branch.to_bus)].sort((a, b) => a - b).join("-")));
  const isIEEE33 = Array.from({ length:33 }, (_, index) => index + 1).every((id) => idSet.has(id)) && standardEdges.size === IEEE33_EDGES.size && [...IEEE33_EDGES].every((edge) => standardEdges.has(edge));
  if (isIEEE33) {
    const positions = Object.fromEntries(ids.filter((id) => IEEE33_POSITIONS[id]).map((id) => [id, IEEE33_POSITIONS[id]]));
    ids.filter((id) => !positions[id]).sort((a, b) => a - b).forEach((id, index) => {
      const branch = (scenario?.branches || []).find((item) => Number(item.to_bus) === id || Number(item.from_bus) === id);
      const neighbor = Number(branch?.to_bus) === id ? Number(branch?.from_bus) : Number(branch?.to_bus);
      const anchor = positions[neighbor] || [70, 245], direction = anchor[1] >= 400 ? -1 : 1;
      positions[id] = [Math.min(1090, anchor[0] + 60 + (index % 3) * 55), Math.max(55, Math.min(505, anchor[1] + direction * (65 + Math.floor(index / 3) * 55)))];
    });
    return positions;
  }
  return genericLayout(scenario, ids);
}

function valueAt(value, hour) {
  if (Array.isArray(value)) return value[hour];
  if (value && typeof value === "object" && Object.prototype.hasOwnProperty.call(value, hour)) return value[hour];
  return value;
}
function entryById(map, id) {
  if (!map || typeof map !== "object") return undefined;
  if (Object.prototype.hasOwnProperty.call(map, id)) return map[id];
  const wanted = String(id).toLowerCase(), key = Object.keys(map).find((candidate) => String(candidate).toLowerCase() === wanted);
  return key === undefined ? undefined : map[key];
}
function valuesAt(result, hour) {
  const busStates = result?.network?.ac_bus_state_by_bus || result?.ac_validation?.bus_state_by_bus || {};
  const lineStates = result?.network?.ac_line_state_by_line || result?.ac_validation?.line_state_by_line || {};
  const voltageSeries = result?.network?.ac_voltage_by_bus_pu || result?.ac_validation?.voltage_by_bus_pu || {};
  const loadingSeries = result?.network?.ac_line_loading_by_line_ratio || result?.ac_validation?.line_loading_by_line_ratio || {};
  const busState = {}, lineState = {}, voltage = {}, loading = {};
  new Set([...Object.keys(busStates), ...Object.keys(voltageSeries)]).forEach((id) => {
    const state = valueAt(entryById(busStates, id), hour);
    busState[String(id)] = state && typeof state === "object" ? state : null;
    voltage[String(id)] = finiteNumber(state?.voltage_pu ?? state?.v_pu ?? valueAt(entryById(voltageSeries, id), hour));
  });
  new Set([...Object.keys(lineStates), ...Object.keys(loadingSeries)]).forEach((id) => {
    const state = valueAt(entryById(lineStates, id), hour);
    lineState[String(id)] = state && typeof state === "object" ? state : null;
    loading[String(id)] = finiteNumber(state?.loading_ratio ?? state?.line_loading_ratio ?? valueAt(entryById(loadingSeries, id), hour));
  });
  return { voltage, loading, busState, lineState };
}

function effectiveVoltageLimits(scenario, bus) {
  const busMin = finiteNumber(bus?.v_min_pu) ?? -Infinity, busMax = finiteNumber(bus?.v_max_pu) ?? Infinity;
  const modelMin = finiteNumber(scenario?.model?.validation_v_min_pu) ?? -Infinity;
  const modelMax = finiteNumber(scenario?.model?.validation_v_max_pu) ?? Infinity;
  const min = Math.max(busMin, modelMin), max = Math.min(busMax, modelMax);
  return { min: Number.isFinite(min) ? min : 0.95, max: Number.isFinite(max) ? max : 1.05 };
}
function voltageClass(value, min, max, authoritative = null) {
  if (value === null) return "unknown";
  if (authoritative === false) return "danger";
  if (authoritative === null && (value < min || value > max)) return "danger";
  if (Math.min(value - min, max - value) <= 0.006) return "warning";
  return "normal";
}
function lineColor(value, authoritative = null) {
  if (value === null) return "var(--topology-line-na, #9baca6)";
  if (authoritative === false || authoritative === null && value > 1.000001) return "var(--red-500)";
  if (value > 0.8) return "var(--amber-500)";
  return "var(--topology-line-ok, #668c82)";
}

function deviceEntries(scenario, result = null, hour = 0) {
  const entries = [];
  for (const item of scenario?.renewables || []) {
    const kind = String(item.kind || "").toLowerCase() === "wind" ? "wind" : "pv";
    const used = finiteNumber(result?.renewables?.[item.id]?.used_kw?.[hour]);
    entries.push({ bus:Number(item.bus), kind, label:kind === "wind" ? "风电" : "光伏", id:String(item.id), ref:`renewable:${item.id}`, color:kind === "wind" ? "var(--green-500)" : "var(--amber-500)", status:used === null ? "运行数据 N/A" : `${formatNumber(used, 1)} kW`, active:used === null ? null : used > 1e-6 });
  }
  for (const item of scenario?.electrolyzers || []) {
    const kind = String(item.kind || "").toLowerCase() === "pem" ? "pem" : "alk", asset = result?.electrolyzers?.[item.id];
    const on = finiteNumber(asset?.on?.[hour]), power = finiteNumber(asset?.power_kw?.[hour]);
    entries.push({ bus:Number(item.bus), kind, label:kind === "pem" ? "PEM 电解槽" : "ALK 电解槽", id:String(item.id), ref:`electrolyzer:${item.id}`, color:kind === "pem" ? "var(--violet-500)" : "var(--cyan-600)", status:on === null ? "运行数据 N/A" : `${on > .5 ? "ON" : "OFF"} · ${formatNumber(power, 1)} kW`, active:on === null ? null : on > .5 });
  }
  const storageBus = finiteNumber(scenario?.hydrogen?.storage_bus);
  if (storageBus !== null) {
    const inventory = finiteNumber(result?.hydrogen?.inventory_kg?.[hour]), units = Math.max(1, Number(scenario?.hydrogen?.storage_units) || 1);
    entries.push({ bus:Number(storageBus), kind:"storage", label:"储氢系统", id:"H2-STORAGE", ref:"storage:hydrogen", color:"var(--violet-500)", status:inventory === null ? `${units} 单元聚合 · 运行数据 N/A` : `${units} 单元聚合 · ${formatNumber(inventory, 1)} kg`, active:true });
  }
  return entries;
}

function deviceGlyph(item, x, y) {
  const opacity = item.active === false ? .34 : 1;
  const name = { wind:"wind_single_teal", pv:"solar_array_blue", storage:"h2_tank_horizontal_navy", pem:"electrolyzer_pem_blue", alk:"electrolyzer_alkaline_teal" }[item.kind] || "electrolyzer_alkaline_teal";
  // Asset coordinates are independent of bus layout and electrical attachment.
  const glyph = assetSvg(name).replace("<svg ", '<svg x="-17" y="-21" width="34" height="34" ');
  return `<g transform="translate(${x} ${y})" opacity="${opacity}">${glyph}</g>`;
}

function laneFor(position) {
  if (position[1] <= 145) return { id:"north", y:58 };
  if (position[1] >= 340) return { id:"south", y:425 };
  return { id:"center", y:185 };
}
function devicePlacements(positions, devices) {
  const lanes = new Map(), placements = new Map();
  devices.forEach((device, order) => {
    const bus = positions[Number(device.bus)]; if (!bus) return;
    const lane = laneFor(bus); if (!lanes.has(lane.id)) lanes.set(lane.id, { y:lane.y, items:[] });
    lanes.get(lane.id).items.push({ device, bus, desiredX:bus[0], order });
  });
  lanes.forEach(({ y, items }) => {
    items.sort((a, b) => a.desiredX - b.desiredX || a.order - b.order);
    const minGap = 58, xs = [];
    items.forEach((item, index) => { xs[index] = Math.max(38, item.desiredX, index ? xs[index - 1] + minGap : 38); });
    if (xs.at(-1) > VIEWBOX.width - 38) {
      xs[xs.length - 1] = VIEWBOX.width - 38;
      for (let index = xs.length - 2; index >= 0; index -= 1) xs[index] = Math.min(xs[index], xs[index + 1] - minGap);
    }
    items.forEach((item, index) => {
      const x = Math.max(38, xs[index]), towardBus = item.bus[1] > y ? 13 : -13, linkEndY = y + towardBus, middleY = (item.bus[1] + linkEndY) / 2;
      placements.set(item.device.ref, { x, y, labelY:y + 24, connector:`M${item.bus[0]} ${item.bus[1]}V${middleY}H${x}V${linkEndY}` });
    });
  });
  return placements;
}
function orthogonalPath(from, to) {
  if (Math.abs(from[0] - to[0]) < .1 || Math.abs(from[1] - to[1]) < .1) return `M${from[0]} ${from[1]}L${to[0]} ${to[1]}`;
  const middleX = (from[0] + to[0]) / 2;
  return `M${from[0]} ${from[1]}H${middleX}V${to[1]}H${to[0]}`;
}
function topologyDefinitions() {
  return '<defs><marker id="topology-flow-arrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto" markerUnits="userSpaceOnUse"><path d="M0 0L7 3.5L0 7Z" fill="context-stroke"/></marker></defs>';
}

export function topologyMarkup(scenario, result = null, hour = 0, { mini = false, selectedBus = null, selectedLine = null, selectedDevice = null, editor = false, showMeasurements = false } = {}) {
  if (!scenario?.buses?.length) return '<div class="empty-panel"><p>当前场景没有可绘制的网络数据。</p></div>';
  const { voltage, loading, busState, lineState } = valuesAt(result, hour), positions = layoutPositions(scenario), slack = Number(scenario?.base?.slack_bus ?? 1);
  const devices = deviceEntries(scenario, result, hour), placements = devicePlacements(positions, devices), measurements = Boolean(result) || showMeasurements;
  const branches = (scenario.branches || []).map((branch) => {
    const from = positions[Number(branch.from_bus)], to = positions[Number(branch.to_bus)]; if (!from || !to) return "";
    const state = entryById(lineState, branch.id) || null, ratio = finiteNumber(entryById(loading, branch.id)), flow = finiteNumber(state?.from_p_kw);
    const withinRating = typeof state?.within_rating === "boolean" ? state.within_rating : null;
    const path = flow !== null && flow < 0 ? orthogonalPath(to, from) : orthogonalPath(from, to), width = ratio === null ? 1.5 : Math.min(7, 1.5 + Math.max(0, ratio) * 4.5);
    const labelX = (from[0] + to[0]) / 2, labelY = (from[1] + to[1]) / 2 - 6;
    const selected = String(selectedLine) === String(branch.id) ? " selected" : "", editable = editor ? " editor-branch" : "", arrow = flow !== null && Math.abs(flow) > 1e-6 ? ' marker-end="url(#topology-flow-arrow)"' : "";
    const valueLabel = result && !mini ? `<text class="branch-value ${withinRating === false || withinRating === null && ratio !== null && ratio > 1.000001 ? "danger" : ""}" x="${labelX}" y="${labelY}" text-anchor="middle">${ratio === null ? "N/A" : `${formatNumber(ratio * 100, 1)}%`}</text>` : "";
    return `<path class="branch${selected}${editable}" data-line="${escapeHtml(branch.id)}" tabindex="${mini ? -1 : 0}" role="${editor ? "button" : "img"}" aria-label="支路 ${escapeHtml(branch.id)}，Bus ${branch.from_bus} 至 Bus ${branch.to_bus}${ratio === null ? "，负载率 N/A" : `，负载率 ${formatNumber(ratio * 100, 1)}%`}" d="${path}" style="stroke:${lineColor(ratio, withinRating)};stroke-width:${width};pointer-events:stroke"${arrow}/>${valueLabel}`;
  }).join("");
  const buses = (scenario.buses || []).map((bus) => {
    const id = Number(bus.id), position = positions[id]; if (!position) return "";
    const { min, max } = effectiveVoltageLimits(scenario, bus), value = finiteNumber(entryById(voltage, id)), state = entryById(busState, id) || null;
    const withinLimits = typeof state?.voltage_within_limits === "boolean" ? state.voltage_within_limits : typeof state?.within_limits === "boolean" ? state.within_limits : null;
    const status = voltageClass(value, min, max, withinLimits);
    const classes = ["bus-node", id === slack ? "slack" : "", Number(selectedBus) === id ? "selected" : "", editor ? "editor-node" : "", status].filter(Boolean).join(" ");
    const valueText = measurements && !mini ? `<text class="node-value ${status}" x="${position[0]}" y="${position[1] + 20}" text-anchor="middle">${value === null ? "N/A" : formatNumber(value, 3)}</text>` : "";
    return `<g class="bus-group" tabindex="${mini ? -1 : 0}" role="${editor ? "button" : "img"}" data-bus="${id}" aria-label="Bus ${id}${value === null ? "，电压 N/A" : `，电压 ${formatNumber(value, 4)} p.u.`}，有效限值 ${formatNumber(min, 3)} 至 ${formatNumber(max, 3)}"><circle class="bus-hit-target" cx="${position[0]}" cy="${position[1]}" r="15"/><circle class="${classes}" cx="${position[0]}" cy="${position[1]}" r="${id === slack ? 7 : 5.3}"/><text class="node-label" x="${position[0]}" y="${position[1] - 12}" text-anchor="middle">${id}</text>${valueText}</g>`;
  }).join("");
  const links = devices.map((item) => { const placement = placements.get(item.ref); return placement ? `<path class="device-link" d="${placement.connector}"/>` : ""; }).join("");
  const markers = devices.map((item) => {
    const placement = placements.get(item.ref); if (!placement) return "";
    const selected = String(selectedDevice) === item.ref ? " selected" : "", draggable = editor ? " draggable" : "";
    const label = mini ? "" : `<text class="device-label refined-device-label" x="${placement.x}" y="${placement.labelY}" text-anchor="middle" style="opacity:${item.active === false ? .52 : 1}">${escapeHtml(item.id)}</text>`;
    return `<g class="topology-device-icon ${escapeHtml(item.kind)}${selected}${draggable}" data-device="${escapeHtml(item.ref)}" data-device-bus="${item.bus}" tabindex="${mini ? -1 : 0}" role="${editor ? "button" : "img"}" aria-grabbed="false" aria-label="${escapeHtml(item.label)} ${escapeHtml(item.id)}，接入 Bus ${item.bus}，${escapeHtml(item.status)}">${deviceGlyph(item, placement.x, placement.y)}${label}</g>`;
  }).join("");
  return `<svg class="topology-svg${editor ? " topology-svg-editor" : ""}" viewBox="0 0 ${VIEWBOX.width} ${VIEWBOX.height}" preserveAspectRatio="xMidYMid meet" role="${mini ? "img" : "group"}" aria-label="当前配电网拓扑">${topologyDefinitions()}${branches}${links}${buses}${markers}</svg>`;
}

function tooltipElement() {
  let tooltip = document.querySelector("#topologyTooltip");
  if (!tooltip) { tooltip = document.createElement("div"); tooltip.id = "topologyTooltip"; tooltip.className = "topology-tooltip"; tooltip.hidden = true; document.body.append(tooltip); }
  return tooltip;
}
function positionTooltip(tooltip, x, y) {
  tooltip.hidden = false;
  tooltip.style.left = `${Math.min(window.innerWidth - 246, Math.max(8, x + 12))}px`;
  tooltip.style.top = `${Math.min(window.innerHeight - 210, Math.max(8, y + 12))}px`;
}
function parseDeviceRef(value) {
  const separator = String(value || "").indexOf(":");
  return separator < 0 ? { type:"", id:String(value || "") } : { type:value.slice(0, separator), id:value.slice(separator + 1) };
}

export function mountTopology(container, scenario, result = null, hour = 0, options = {}) {
  if (!container) return;
  container.innerHTML = topologyMarkup(scenario, result, hour, options);
  if (options.mini) return;
  const tooltip = tooltipElement(), labels = scenarioLabels(scenario), { voltage, busState, lineState, loading } = valuesAt(result, hour), devices = deviceEntries(scenario, result, hour);
  const currentLabel = escapeHtml(labels[hour] || `${hour}:00`);
  const showBus = (group, x, y) => {
    const id = Number(group.dataset.bus), bus = (scenario.buses || []).find((item) => Number(item.id) === id), attached = devices.filter((item) => Number(item.bus) === id), physical = entryById(busState, id) || null;
    const value = finiteNumber(entryById(voltage, id)), { min, max } = effectiveVoltageLimits(scenario, bus);
    const voltageCheck = typeof physical?.voltage_within_limits === "boolean" ? physical.voltage_within_limits : typeof physical?.within_limits === "boolean" ? physical.within_limits : null;
    const loadP = finiteNumber(physical?.load_kw) ?? (finiteNumber(bus?.p_load_kw) ?? 0) * (finiteNumber(scenario?.load_multiplier?.[hour]) ?? 1);
    const loadQ = finiteNumber(physical?.load_kvar) ?? (finiteNumber(bus?.q_load_kvar) ?? 0) * (finiteNumber(scenario?.load_multiplier?.[hour]) ?? 1);
    const injectionP = finiteNumber(physical?.net_injection_kw), injectionQ = finiteNumber(physical?.net_injection_kvar);
    tooltip.innerHTML = `<strong>Bus ${id} · ${currentLabel}</strong><div>节点负荷：${formatNumber(loadP, 1)} kW / ${formatNumber(loadQ, 1)} kvar</div><div>AC 电压：${value === null ? "N/A（无该时刻潮流结果）" : `${formatNumber(value, 4)} p.u.`}</div><div>有效限值：${formatNumber(min, 3)}–${formatNumber(max, 3)} p.u.</div><div>AC 校核：${voltageCheck === null ? "N/A" : voltageCheck ? "PASS" : "FAIL"}</div><div>接入设备：${attached.length ? attached.map((item) => `${escapeHtml(item.id)}（${escapeHtml(item.status)}）`).join("、") : "无"}</div><div>净注入 P/Q：${injectionP === null || injectionQ === null ? "N/A（无节点 AC 状态）" : `${formatNumber(injectionP, 1)} kW / ${formatNumber(injectionQ, 1)} kvar`}</div>`;
    positionTooltip(tooltip, x, y);
  };
  container.querySelectorAll("[data-bus]").forEach((group) => {
    group.addEventListener("pointerenter", () => { const rect = group.getBoundingClientRect(); showBus(group, rect.right, rect.top + rect.height / 2); });
    group.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    group.addEventListener("focus", () => { const rect = group.getBoundingClientRect(); showBus(group, rect.right, rect.top); }); group.addEventListener("blur", () => { tooltip.hidden = true; });
    group.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key) && typeof options.onBusClick === "function") { event.preventDefault(); options.onBusClick(Number(group.dataset.bus), event); } });
    if (typeof options.onBusClick === "function") group.addEventListener("click", (event) => { event.preventDefault(); options.onBusClick(Number(group.dataset.bus), event); });
  });
  container.querySelectorAll("[data-line]").forEach((line) => {
    const showLine = (x, y) => {
      const id = line.dataset.line, state = entryById(lineState, id) || null, ratio = finiteNumber(entryById(loading, id));
      tooltip.innerHTML = `<strong>支路 ${escapeHtml(id)} · ${currentLabel}</strong>${state ? `<div>方向：Bus ${escapeHtml(state.from_bus)} → Bus ${escapeHtml(state.to_bus)}</div><div>首端：${formatNumber(state.from_p_kw, 1)} kW / ${formatNumber(state.from_q_kvar, 1)} kvar</div><div>末端：${formatNumber(state.to_p_kw, 1)} kW / ${formatNumber(state.to_q_kvar, 1)} kvar</div><div>负载率：${ratio === null ? "N/A" : `${formatNumber(ratio * 100, 2)}%`}</div><div>AC 校核：${typeof state.within_rating === "boolean" ? state.within_rating ? "PASS" : "FAIL" : "N/A"}</div><div>有功/无功损耗：${formatNumber(state.active_loss_kw, 3)} kW / ${formatNumber(state.reactive_loss_kvar, 3)} kvar</div>` : `<div>潮流方向：N/A</div><div>负载率：${ratio === null ? "N/A（无该时刻支路状态）" : `${formatNumber(ratio * 100, 2)}%`}</div>`}`;
      positionTooltip(tooltip, x, y);
    };
    line.addEventListener("pointerenter", () => { const rect = line.getBoundingClientRect(); showLine(rect.left + rect.width / 2, rect.top + rect.height / 2); }); line.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    line.addEventListener("focus", () => { const rect = line.getBoundingClientRect(); showLine(rect.left + rect.width / 2, rect.top + rect.height / 2); }); line.addEventListener("blur", () => { tooltip.hidden = true; });
    line.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key) && typeof options.onLineClick === "function") { event.preventDefault(); options.onLineClick(line.dataset.line, event); } });
    if (typeof options.onLineClick === "function") line.addEventListener("click", (event) => { event.preventDefault(); options.onLineClick(line.dataset.line, event); });
  });
  const sortedBusIds = (scenario.buses || []).map((bus) => Number(bus.id)).filter(Number.isFinite).sort((a, b) => a - b);
  container.querySelectorAll("[data-device]").forEach((group) => {
    const ref = parseDeviceRef(group.dataset.device), device = devices.find((item) => item.ref === group.dataset.device);
    const showDevice = () => { const rect = group.getBoundingClientRect(); tooltip.innerHTML = `<strong>${escapeHtml(device?.id || ref.id)}</strong><div>类型：${escapeHtml(device?.label || ref.type)}</div><div>接入节点：Bus ${escapeHtml(device?.bus ?? group.dataset.deviceBus)}</div><div>状态：${escapeHtml(device?.status || "N/A")}</div>${options.editor ? "<div>拖放到其他节点可更换接入点；Delete 删除。</div>" : ""}`; positionTooltip(tooltip, rect.right, rect.top + rect.height / 2); };
    group.addEventListener("pointerenter", showDevice); group.addEventListener("pointerleave", () => { tooltip.hidden = true; }); group.addEventListener("focus", showDevice); group.addEventListener("blur", () => { tooltip.hidden = true; });
    let drag = null, suppressClick = false;
    group.addEventListener("pointerdown", (event) => { if (!options.editor || typeof options.onDeviceMove !== "function" || event.button !== 0) return; drag = { pointerId:event.pointerId, x:event.clientX, y:event.clientY, moved:false }; group.setPointerCapture?.(event.pointerId); });
    group.addEventListener("pointermove", (event) => { if (!drag || drag.pointerId !== event.pointerId) return; if (!drag.moved && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) return; drag.moved = true; group.classList.add("dragging"); group.setAttribute("aria-grabbed", "true"); container.classList.add("is-device-dragging"); tooltip.hidden = true; });
    const finishDrag = (event) => {
      if (!drag || drag.pointerId !== event.pointerId) return;
      const moved = drag.moved; drag = null; group.classList.remove("dragging"); group.setAttribute("aria-grabbed", "false"); container.classList.remove("is-device-dragging");
      if (!moved) return; suppressClick = true;
      const target = document.elementsFromPoint(event.clientX, event.clientY).map((element) => element.closest?.("[data-bus]")).find(Boolean);
      if (target) options.onDeviceMove(ref, Number(target.dataset.bus), event);
      queueMicrotask(() => { suppressClick = false; });
    };
    group.addEventListener("pointerup", finishDrag); group.addEventListener("pointercancel", finishDrag);
    group.addEventListener("keydown", (event) => {
      if (["Delete", "Backspace"].includes(event.key) && typeof options.onDeviceDelete === "function") { event.preventDefault(); options.onDeviceDelete(ref, event); return; }
      if (event.shiftKey && ["ArrowLeft", "ArrowRight"].includes(event.key) && typeof options.onDeviceMove === "function") { event.preventDefault(); const current = sortedBusIds.indexOf(Number(group.dataset.deviceBus)), step = event.key === "ArrowRight" ? 1 : -1, target = sortedBusIds[(current + step + sortedBusIds.length) % sortedBusIds.length]; options.onDeviceMove(ref, target, event); return; }
      if (["Enter", " "].includes(event.key) && typeof options.onDeviceClick === "function") { event.preventDefault(); options.onDeviceClick(ref, event); }
    });
    if (typeof options.onDeviceClick === "function") group.addEventListener("click", (event) => { if (!suppressClick) options.onDeviceClick(ref, event); });
  });
}
