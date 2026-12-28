import {
  $, beijing, blank, chartFrame, choice, esc, icon, options, period,
  position, properties, range, read, switcher, table, write,
} from './board.js';
import { ensureWeather, loadForecast, weatherLegend, weatherBars, deviceWeather, showTask } from './weather.js';
import { loadWindows } from './windows.js';
import { initHistory, openHistory } from './history.js';

const bands = { KA: 'Ka', S: 'S', KAS: 'Ka + S' };
const kinds = { planned_maintenance: '计划维护', fault: '设备故障', calibration: '校准', station_outage: '站级故障' };
const resultColumns = {
  assigned: ['任务', '卫星', '站点 / 接收信号', '天线', '数据量', '开始时间', '结束时间'],
  pending: ['任务', '卫星', '优先级', '任务时段', '未排原因'],
  errors: ['任务', '卫星', '优先级', '任务时段', '异常原因'],
  conflict: ['冲突类型', '涉及资源', '涉及任务', '时段'],
  outages: ['站点', '影响范围', '类型', '开始时间', '结束时间', '原因'],
  affected: ['任务', '卫星', '原定时段', '受影响资源'],
  changes: ['任务', '调整方式', '原时段', '新时段', '资源变化'],
};
let resources;
let selectedId;
let outages = [];
let eventAntennas = [];
let schedulePlan = null;
let scheduleStale = false;
let scheduleGenerating = false;
let scheduleFrontier = [];
let scheduleFrontierIndex = 0;
let scheduleReadOnly = false;
let scheduleHistory = null;
let scheduleView = 'satellite';
let scheduleColorMode = 'station';
let selectedCoverageSegment = null;
let replanParent = null;
let replanOriginalParent = null;
let replanOriginalParentId = null;
let replanResult = null;
let replanBusy = false;
let actualTimeMs = null;
let eventQueue = [];
let editingQueueId = null;
let dismissedWeatherEvents = [];
let lastReplanEvent = null;
let lastReplanQueueId = null;
const requests = new Map();
const eventKindLabels = {
  rain: '强降雨',
  gust: '强阵风',
  antenna: '天线故障',
  station: '站点停用',
  task: '临时任务',
  demand: '提高每日需求',
};
const STRONG_RAIN_MMH = 5;
const methodLabels = {
  lexicographic: '词典序优化',
  replan_stable: '稳定性词典序',
  weighted_sum: '加权求和',
  epsilon: 'ε 约束',
  pareto_scan: 'ε约束前沿',
  nsga2: 'NSGA-II',
  nsga3: 'NSGA-III',
};

function methodLabel(value) {
  return methodLabels[value] || value;
}

function readWeights() {
  return {
    priority: Number($('weight-priority').value) || 0,
    completion: Number($('weight-completion').value) || 0,
    data: Number($('weight-data').value) || 0,
    station_penalty: Number($('weight-station').value) || 0,
    switch_penalty: Number($('weight-switch').value) || 0,
  };
}

function readCoverageWeights() {
  return {
    demand: Number($('coverage-weight-demand').value) || 0,
    coverage: Number($('coverage-weight-coverage').value) || 0,
    fairness: Number($('coverage-weight-fairness').value) || 0,
    quality: Number($('coverage-weight-quality').value) || 0,
    stability: Number($('coverage-weight-stability').value) || 0,
    data: Number($('coverage-weight-data').value) || 0,
  };
}

function setWeights(weights) {
  if (!weights) return;
  const percent = (value) => Math.round(Number(value) * 100);
  $('weight-priority').value = percent(weights.priority);
  $('weight-completion').value = percent(weights.completion);
  $('weight-data').value = percent(weights.data);
  $('weight-station').value = percent(weights.station_penalty);
  if (weights.switch_penalty !== undefined) {
    $('weight-switch').value = percent(weights.switch_penalty);
  }
}

function setCoverageWeights(weights) {
  if (!weights) return;
  const raw = (value) => Math.round(Number(value) || 0);
  const mappings = {
    demand: 'coverage-weight-demand',
    coverage: 'coverage-weight-coverage',
    fairness: 'coverage-weight-fairness',
    quality: 'coverage-weight-quality',
    stability: 'coverage-weight-stability',
    data: 'coverage-weight-data',
  };
  for (const [key, id] of Object.entries(mappings)) {
    if (weights[key] !== undefined && weights[key] !== null) {
      $(id).value = raw(weights[key]);
    }
  }
}


function renderMethodParams() {
  const method = $('schedule-method').value;
  const genetic = ['nsga2', 'nsga3'].includes(method);
  syncRelaySettings();
  $('schedule-method-params').hidden = method === 'lexicographic';
  $('weighted-params').hidden = true;
  $('coverage-weight-params').hidden = method !== 'weighted_sum';
  $('epsilon-params').hidden = method !== 'epsilon';
  $('epsilon-hint').textContent = !$('coverage-quality-enabled').checked
    ? '链路质量优化已关闭，保留最大建链时长。'
    : '可设 0–10%。在总时长下限内优选平均质量，不增加已确定的每日缺口。';
  $('nsga-settings').hidden = !genetic;
  const isMulti = ['pareto_scan', 'nsga2', 'nsga3'].includes(method);
  $('multi-params').hidden = !isMulti;
  if (isMulti) {
    $('multi-title').textContent = method === 'pareto_scan' ? 'ε约束前沿方案' : 'NSGA 前沿';
    $('multi-hint').textContent = method === 'pareto_scan'
      ? '按 0%、0.5%、1%、2%、5% 扫描允许的总时长损失，在各档调整平均质量和公平性门槛，最大化数传量。'
      : `独立排程 · 每个个体是一份完整日程，预计评估 ${Number($('nsga-population').value) * Number($('nsga-generations').value)} 个个体。动态重排仍使用原有算法。`;
  }
  renderFrontierOptions();
}

function renderFrontierOptions() {
  const field = $('frontier-field');
  const select = $('schedule-frontier');
  const planMethod = schedulePlan?.optimization_method || null;
  const selectedMethod = $('schedule-method').value;
  const visible = scheduleFrontier.length > 1 && planMethod === selectedMethod;
  field.hidden = !visible;
  if (!visible) {
    select.innerHTML = '';
    return;
  }
  select.innerHTML = scheduleFrontier.map((plan, index) => {
    const metrics = plan.metrics || {};
    if (plan.model === 'link_coverage') {
      if (metrics.coverage_weighted_quality != null) {
        const loss = plan.solver?.epsilon_loss_s ?? 0;
        const prefix = index === 0 ? '推荐 · ' : '';
        const delta = loss ? `少 ${coverageDuration(loss)}` : '最长';
        const label = `${prefix}方案 ${index + 1} · ${coverageDuration(metrics.total_coverage_s)}（${delta}）`
          + ` · 质量 ${metrics.coverage_weighted_quality.toFixed(4)} · 公平性 ${(100 * metrics.fairness).toFixed(2)}%`
          + ` · ${metrics.data_volume_gb.toFixed(1)} GB`;
        return `<option value="${index}">${esc(label)}</option>`;
      }
      const label = `方案 ${index + 1}：达标 ${metrics.satisfied_satellite_days ?? 0}/${metrics.governed_satellite_days ?? 0} 卫星日 · `
        + `建链 ${coverageDuration(metrics.total_coverage_s)} · 缺口 ${coverageDuration(metrics.total_gap_s)} · `
        + `质量 ${Number(metrics.average_quality || 0).toFixed(3)} · `
        + `最长连续 ${coverageDuration(metrics.longest_chain_s || 0)} · `
        + `数传 ${Number(metrics.data_volume_gb || 0).toFixed(1)} GB`;
      return `<option value="${index}">${esc(label)}</option>`;
    }
    const validTasks = metrics.valid_tasks ?? metrics.total_enabled_tasks ?? 0;
    const label = `方案 ${index + 1}：已排 ${metrics.scheduled_tasks ?? 0}/${validTasks} 项有效任务，`
      + `P1 ${metrics.p1_scheduled ?? 0}/${metrics.p1_total ?? 0}，`
      + `数据 ${metrics.total_data_gb ?? 0} GB，多站 ${metrics.multi_station_tasks ?? 0}，`
      + `换站 ${metrics.switch_count ?? 0} 次`
      + (metrics.error_tasks ? `，异常 ${metrics.error_tasks}` : '');
    return `<option value="${index}">${esc(label)}</option>`;
  }).join('');
  select.value = String(Math.min(scheduleFrontierIndex, scheduleFrontier.length - 1));
}

function applyPlanOptimizer(plan) {
  const method = plan?.optimization_method || 'lexicographic';
  $('schedule-method').value = method;
  if (plan?.model === 'link_coverage') {
    const params = plan.optimizer_parameters || {};
    const defaults = { population: 66, generations: 40, epsilon: 0 };
    $('nsga-population').value = Math.max(6, params.population || defaults.population);
    $('nsga-generations').value = Math.max(2, params.generations || defaults.generations);
    $('optimizer-seed').value = params.random_seed ?? 13;
    $('schedule-epsilon').value = method === 'epsilon'
      ? Number((100 * (params.epsilon ?? plan.epsilon ?? 0)).toFixed(1)) : defaults.epsilon;
    if (method === 'weighted_sum') setCoverageWeights(plan.optimization_weights || params.weights);
    $('max-solver-seconds').value = Number(plan.max_solver_seconds || plan.optimizer_parameters?.max_solver_seconds || 60);
    $('coverage-quality-enabled').checked = plan.quality_enabled !== false;
    $('coverage-fairness-enabled').checked = plan.fairness_enabled !== false;
    $('coverage-high-elevation').checked = plan.high_elevation_enabled !== false;
    $('coverage-continuity-enabled').checked = plan.continuity_enabled !== false;
    $('link-strategy').value = plan.link_strategy || (plan.relay ? 'relay' : 'fixed');
    $('relay-gain').value = plan.link_strategy === 'auto' ? (plan.relay_gain_s ?? 900) / 60 : 15;
    $(replanPolicyOf(plan) === 'fixed' ? 'min-station-dwell' : 'relay-dwell').value = (plan.min_station_dwell_s ?? 300) / 60;
    if (plan.relay) {
      $('relay-limit').value = plan.relay.max_per_link;
      $('relay-overlap').value = plan.relay.overlap_s;
    }
    syncRelaySettings();
    $('coverage-cross-station').checked = plan.allow_cross_station !== false;
    const stationCap = 'max_station_switches_per_satellite_day' in plan
      ? plan.max_station_switches_per_satellite_day : 4;
    $('max-station-switches').value = stationCap === null ? '' : stationCap;
  } else if (method === 'weighted_sum') {
    setWeights(plan.optimization_weights);
  } else if (method === 'epsilon' || (plan?.weather_applied && method !== 'weighted_sum')) {
    $('schedule-epsilon').value = Math.round(Number(plan.epsilon || 0) * 100);
  }
  renderMethodParams();
}

function setScheduleReadOnly(readOnly, detail = null) {
  scheduleReadOnly = readOnly;
  scheduleHistory = readOnly ? detail : null;
  const banner = $('schedule-history-banner');
  if (banner) banner.hidden = !readOnly;
  if (readOnly && detail) {
    const label = $('schedule-history-label');
    if (label) {
      label.textContent = `${detail.family_name || '历史计划'} · V${detail.version} ${detail.name}`;
    }
  }
  const controls = [
    'generate-schedule', 'schedule-weather', 'schedule-method', 'schedule-date',
    'schedule-hours', 'weight-priority', 'weight-completion', 'weight-data',
    'weight-station', 'weight-switch', 'schedule-epsilon', 'weather-view',
    'link-strategy', 'relay-dwell', 'relay-limit', 'relay-overlap', 'relay-gain',
    'weather-update', 'min-station-dwell', 'max-station-switches',
    'nsga-population', 'nsga-generations', 'optimizer-seed', 'max-solver-seconds',
  ];
  controls.forEach((id) => {
    const node = $(id);
    if (node) node.disabled = readOnly;
  });
  const weather = $('weather-panel');
  if (weather) weather.hidden = readOnly || !$('schedule-weather').checked;
}

function showHistoryPlan(detail) {
  if (!detail) return;
  const snapshot = detail.resource_snapshot || {};
  resources = {
    stations: snapshot.stations || [],
    antennas: snapshot.antennas || [],
  };
  schedulePlan = detail.plan;
  scheduleStale = false;
  scheduleFrontier = [detail.plan];
  scheduleFrontierIndex = 0;
  options('schedule-station', '全部站点', resources.stations);
  syncScheduleRange(schedulePlan);
  $('schedule-weather').checked = Boolean(
    schedulePlan.weather_requested ?? schedulePlan.weather_enabled
  );
  applyPlanOptimizer(schedulePlan);
  setScheduleReadOnly(true, detail);
  renderMode();
  renderSchedule();
  window.SatOps.setStatus('schedule', 'saved', '历史计划 · 只读');
}

async function exitHistoryView() {
  setScheduleReadOnly(false);
  await loadResources('schedule');
}

function syncRelaySettings() {
  const enabled = $('link-strategy').value !== 'fixed';
  const auto = $('link-strategy').value === 'auto';
  $('relay-gain-field').hidden = !auto;
  $('relay-hint').textContent = (auto ? '补足每日需求优先，额外时长按每次接力的期望增益折算。' : '允许各路独立交接，不扣减接力收益。')
    + '新站先建链，稳定后旧站拆链，重叠只计一次。需支持并行接收。';
  $('relay-settings').hidden = !enabled;
  $('fixed-dwell-field').hidden = enabled;
  $('fixed-contact-hint').hidden = enabled;
}

$('link-strategy').addEventListener('change', syncRelaySettings);

function renderMode() {
  const weather = $('schedule-weather').checked;
  if (!schedulePlan || schedulePlan.schema_version === 2) {
    const method = schedulePlan?.optimization_method || schedulePlan?.method || $('schedule-method').value;
    const metrics = schedulePlan?.metrics || {};
    let text = weather
      ? '气象调度 · 阵风限制整副天线，降雨影响 Ka，按每日最低建链时长分配资源。'
      : '几何调度 · 按 60 秒时间片、2Ka+1S 信号需求和每日最低建链时长分配资源。';
    text += ` 当前方法：${methodLabel(method)}。`;
    text += ` 当前计划：达标 ${metrics.satisfied_satellite_days ?? 0}/${metrics.governed_satellite_days ?? 0} 个卫星日，`
      + `有效建链 ${coverageDuration(metrics.total_coverage_s)}，平均质量 ${Number(metrics.coverage_weighted_quality ?? metrics.average_quality ?? 0).toFixed(4)}，`
      + `最长连续 ${coverageDuration(metrics.longest_chain_s || 0)}。`;
    if (Number(metrics.total_gap_s || 0) > 0) {
      text += ` 仍有 ${coverageDuration(metrics.total_gap_s)} 建链缺口。`;
    }
    const duration = schedulePlan?.solver?.phases?.find(item => item.objective === 'coverage');
    if (schedulePlan?.single_daily_contact) {
      text += ' 每星每日最多一段，始终保持 2Ka + 1S。';
      if (schedulePlan.partial) text += ' 部分需求未达标，已保留可用时段。';
      if (schedulePlan.relay) {
        const label = replanPolicyOf(schedulePlan) === 'fixed' ? '固定天线（保留已锁定交接）' : replanPolicyNames[replanPolicyOf(schedulePlan)];
        text += ` ${label}，共 ${metrics.relay_count || 0} 路次。`;
        if (schedulePlan.solver?.relay_fallback) text += ' 接力搜索未改善基线，保留固定方案。';
      }
      if (duration?.status === 'OPTIMAL' && !schedulePlan.partial && !schedulePlan.relay && !schedulePlan.replan && !schedulePlan.solver.epsilon_loss_s) text += ' 总时长已达到模型上限。';
    } else if (schedulePlan) {
      const split = schedulePlan.hours === 24
        ? (schedulePlan.satellites || []).filter(sat => sat.chain_count > 1).map(sat => sat.satellite_code)
        : [];
      text = (split.length
        ? `旧计划中 ${split.join('、')} 存在分段，未满足全程连续要求。`
        : '此计划未强制每日单段。') + text;
    }
    if (schedulePlan?.solver?.timeout_witness) {
      text += ' 区间求解达到时限，已保留通过校验的路径排程，未完成后续优化。';
    } else if (schedulePlan?.solver?.phases?.some(item => item.objective === 'interval_seed')) {
      text += ' 后续优化超时，已保留通过完整约束校验的可行计划。';
    } else if (schedulePlan?.solver?.status === 'FEASIBLE') {
      text += ' 方案可行，部分优化目标尚未证明最优。';
    }
    const evolution = schedulePlan?.solver?.evolution;
    if (evolution) {
      text += ` 已完成 ${evolution.completed_generations}/${evolution.generations} 代，实际评估 ${evolution.evaluations} 个个体。`;
      if (!evolution.completed) text += ' 进化提前结束，已保留可行结果。';
    }
    const scan = schedulePlan?.solver?.pareto_summary;
    if (method === 'pareto_scan' && scan?.layers) {
      text += ` 时长基准 ${coverageDuration(scan.coverage_reference_s)}，本方案少 ${coverageDuration(schedulePlan.solver.epsilon_loss_s || 0)}。`;
      text += ` 找到 ${scan.frontier} 份非支配方案，展示 ${scan.displayed} 份。`;
    }
    if (method === 'epsilon' && duration?.epsilon_target != null) {
      text += ` 总时长下限 ${coverageDuration(duration.epsilon_target)}，比时长基准少 ${coverageDuration(schedulePlan.solver.epsilon_loss_s || 0)}。`;
    }
    if (scheduleStale) text += ' 资源或需求已变化，请重新生成计划。';
    if (schedulePlan && schedulePlan.weather_applied !== weather) {
      text += ` 当前计划为${schedulePlan.weather_applied ? '气象' : '纯几何'}计划。`;
    }
    $('mode-description').classList.toggle('stale', Boolean(
      scheduleStale || (schedulePlan && (!schedulePlan.single_daily_contact || schedulePlan.weather_applied !== weather))
    ));
    $('mode-description').innerHTML = icon('info') + esc(text);
    return;
  }
  let text = weather
    ? '气象调度 · 阵风限制整副天线，降雨影响 Ka，允许连续多次换站。'
    : '几何调度：按可见窗口、任务需求和资源约束编排。';
  const selectedMethod = $('schedule-method').value;
  const weights = readWeights();
  const epsilonPercent = Number($('schedule-epsilon').value) || 0;
  if (selectedMethod === 'weighted_sum') {
    text += ` 当前方法：加权求和（高优 ${weights.priority} / 总任务 ${weights.completion} / 数据 ${weights.data} / 少站点 ${weights.station_penalty} / 换站惩罚 ${weights.switch_penalty}）。`;
  } else if (selectedMethod === 'epsilon') {
    text += ` 当前方法：ε 约束（允许数据损失 ${epsilonPercent}%）。`;
  } else if (selectedMethod === 'pareto_scan') {
    text += ' 当前方法：ε约束前沿（分档调整时长、平均质量和公平性下限，最大化数传量）。';
  } else if (selectedMethod === 'nsga2') {
    text += ' 当前方法：NSGA-II（24h固定接收为排程基因直排；接力/多日回退偏好权重）。';
  } else if (selectedMethod === 'nsga3') {
    text += ' 当前方法：NSGA-III（24h固定接收为排程基因直排；接力/多日回退偏好权重）。';
  } else {
    text += weather ? ' 词典序优先保证 P1、总任务数和有效数据量。'
      : ' 当前方法：词典序（高优 → 总任务 → 换站最少 → 数据 → 少站点）。';
  }
  if (schedulePlan) {
    const metrics = schedulePlan.metrics || {};
    const validTasks = metrics.valid_tasks ?? metrics.total_enabled_tasks ?? 0;
    text += ` 当前计划：已排 ${metrics.scheduled_tasks ?? 0}/${validTasks} 项有效任务，`
      + `P1 ${metrics.p1_scheduled ?? 0}/${metrics.p1_total ?? 0}，`
      + `多站任务 ${metrics.multi_station_tasks ?? 0} 项，`
      + `${metrics.switched_tasks ?? 0} 项共换站 ${metrics.switch_count ?? 0} 次，`
      + `有效数据 ${metrics.total_data_gb ?? 0} GB（按最短服务时长计算）。`;
    if ((metrics.error_tasks ?? 0) > 0) {
      text += ` 异常任务 ${metrics.error_tasks} 项（不参与本次调度）。`;
    }
    const planMethod = schedulePlan.optimization_method || 'lexicographic';
    if (planMethod !== selectedMethod) {
      text += ` 当前计划由${methodLabel(planMethod)}生成。`;
    }
    if (
      scheduleFrontier.length > 1
      && planMethod === selectedMethod
    ) {
      text += ` 当前前沿共 ${scheduleFrontier.length} 个非支配方案，正在显示第 ${scheduleFrontierIndex + 1} 个。`;
    }
    if (schedulePlan.weather_applied !== weather) {
      text += ` 下方仍为${schedulePlan.weather_applied ? '气象' : '几何'}计划，请重新生成。`;
    } else if (weather) {
      text += ' ' + schedulePlan.weather_note;
    }
    if (scheduleStale) text += ' 资源、任务或预报已变化，请重新生成计划。';
  }
  $('mode-description').classList.toggle('stale', Boolean(schedulePlan &&
    (scheduleStale || schedulePlan.weather_applied !== weather)));
  $('mode-description').innerHTML = icon('info') + esc(text);
}

function stationSignals(assignments) {
  const groups = new Map();
  for (const assignment of assignments) {
    const station = assignment.station_name || assignment.station_code || assignment.station_id;
    if (!groups.has(station)) groups.set(station, new Set());
    for (const band of assignment.bands ?? []) groups.get(station).add(band);
  }
  return [...groups.entries()]
    .sort(([left], [right]) => left.localeCompare(right, 'zh-Hans-CN'))
    .map(([station, bands]) => {
      const ordered = ['Ka', 'S'].filter((band) => bands.has(band));
      for (const band of bands) {
        if (!ordered.includes(band)) ordered.push(band);
      }
      return `${esc(station)}：${esc(ordered.join('+'))}`;
    })
    .join('；');
}

function stationCell(item) {
  const tags = [];
  if (item.switched) tags.push(`<span class="switch-tag">换站 ${item.switch_count} 次</span>`);
  else if ((item.station_count ?? 0) > 1) tags.push('<span class="multisite-tag">跨站</span>');
  const content = item.segments?.length
    ? item.segments
      .map((segment) => stationSignals(segment.assignments))
      .join(' <span class="station-arrow">→</span> ')
    : stationSignals(item.assignments ?? []);
  return `${tags.join('')}${content}`;
}

function renderScheduleTable() {
  if (!schedulePlan || schedulePlan.schema_version === 2) {
    renderCoverageTable();
    return;
  }
  const key = choice('schedule-tabs');
  let rows = [];
  let message = '暂无调度计划';
  if (key === 'outages') {
    rows = outages.map((row) => [
      esc(row.station.name), esc(row.device?.code ?? '全站'), esc(kinds[row.kind] ?? row.kind),
      beijing(row.start), beijing(row.end), esc(row.reason || '—'),
    ]);
    message = '所选时段内暂无不可用区间';
  } else if (key === 'assigned') {
    rows = (schedulePlan?.assigned ?? []).map((item) => [
      `<button type="button" class="text-btn wx-task" data-task="${esc(item.task_id)}">${esc(item.task_code)}</button><br><small>${esc(item.task_name)}</small>`,
      esc(item.satellite_code),
      stationCell(item),
      esc((item.segments?.length
        ? item.segments.map((segment) => segment.assignments.map((assignment) =>
          `${assignment.antenna_code}(${assignment.bands.join('+')})`).join('+')).join(' → ')
        : item.assignments.map((assignment) =>
          `${assignment.antenna_code}(${assignment.bands.join('+')})`).join(' / '))),
      `${Number(item.data_gb).toFixed(2)} / ${item.requested_data_gb} GB`,
      beijing(Date.parse(item.start_utc)),
      beijing(Date.parse(item.end_utc)),
    ]);
    message = schedulePlan ? '本次没有已排任务' : '暂无调度计划';
  } else if (key === 'errors') {
    rows = (schedulePlan?.errors ?? []).map((item) => [
      `${esc(item.task_code)}<br><small>${esc(item.task_name)}</small>`,
      esc(item.satellite_code),
      esc(item.priority),
      `${beijing(Date.parse(item.window_start_utc))} – ${beijing(Date.parse(item.window_end_utc)).slice(5)}`,
      esc(item.reason),
    ]);
    message = schedulePlan ? '本次没有异常任务' : '暂无调度计划';
  } else if (key === 'pending') {
    rows = (schedulePlan?.pending ?? []).map((item) => [
      `${esc(item.task_code)}<br><small>${esc(item.task_name)}</small>`,
      esc(item.satellite_code),
      esc(item.priority),
      `${beijing(Date.parse(item.window_start_utc))} – ${beijing(Date.parse(item.window_end_utc)).slice(5)}`,
      esc(item.reason),
    ]);
    message = schedulePlan ? '本次没有未排任务' : '暂无调度计划';
  } else if (key === 'conflict') {
    rows = (schedulePlan?.conflicts ?? []).map((item) => [
      esc(item.kind ?? '冲突'), esc(item.resource ?? '—'),
      esc(item.tasks ?? '—'), esc(item.period ?? '—'),
    ]);
    message = schedulePlan ? '没有冲突提示' : '暂无调度计划';
  }
  $('schedule-sheet').innerHTML = table(resultColumns[key], rows, message);
}

function coverageFailureReason(row, plan = schedulePlan) {
  if (row.reason) return row.reason;
  if (row.no_opportunity) return '无几何机会';
  if (row.geometry_opportunity_s < row.required_s) return '几何窗口不足';
  if (plan?.weather_enabled && row.geometry_opportunity_s > row.opportunity_s) {
    return '气象影响 / 资源竞争';
  }
  return '资源竞争或其他约束';
}

function coverageSegmentDescription(segment) {
  const sample = segment.samples?.[0] || {};
  const links = (sample.links || []).map((link) =>
    `${link.station_code} ${link.antenna_code}(${link.band})`);
  return links.join(' / ') || '—';
}

function renderCoverageTable() {
  const key = choice('schedule-tabs');
  if (key === 'outages') {
    const span = planSpan() || range('schedule');
    const rows = [];
    if (span && resources) {
      for (const station of resources.stations) {
        const shared = collectOutages(station, null, span);
        const siteOutages = shared.map((row) => [
          esc(station.name), '全站', kinds[row.kind] ?? row.kind,
          beijing(row.start), beijing(row.end), esc(row.reason || '—'),
        ]);
        rows.push(...siteOutages);
        for (const device of resources.antennas.filter((item) => item.station_id === station.id)) {
          rows.push(...collectOutages(station, device, span).map((row) => [
            esc(station.name), esc(device.code), kinds[row.kind] ?? row.kind,
            beijing(row.start), beijing(row.end), esc(row.reason || '—'),
          ]));
        }
      }
    }
    $('schedule-sheet').innerHTML = table(resultColumns.outages, rows, '所选时段内暂无维护区间');
    return;
  }
  if (key === 'conflict') {
    const rows = [];
    if (schedulePlan?.error) {
      rows.push(['求解异常', esc(schedulePlan.error), '—', '—']);
    }
    for (const phase of schedulePlan?.solver?.phases || []) {
      if (!['OPTIMAL', 'FEASIBLE'].includes(phase.status) || phase.fallback_to_previous_solution) {
        rows.push([
          '求解阶段未完成', esc(phase.objective || '—'), '—',
          esc(`${phase.status || 'UNKNOWN'}${phase.fallback_to_previous_solution ? ' · 使用上一阶段可行解' : ''}`),
        ]);
      }
    }
    $('schedule-sheet').innerHTML = table(resultColumns.conflict, rows, '当前没有资源冲突或求解告警');
    return;
  }
  if (key === 'assigned') {
    const rows = (schedulePlan?.satellites || []).map((satellite) => [
      `${esc(satellite.satellite_code)}<br><small>${esc(satellite.satellite_name)}</small>`,
      coverageDuration(satellite.daily_min_link_s),
      coverageDuration(satellite.coverage_s),
      satellite.chain_count,
      satellite.longest_chain_s ? coverageDuration(satellite.longest_chain_s) : '—',
      satellite.avg_elevation_deg === null ? '—' : `${Number(satellite.avg_elevation_deg).toFixed(1)}°`,
      satellite.switch_count,
      Number(satellite.high_elevation_required_days) > 0
        ? `${satellite.high_elevation_satisfied_days}/${satellite.high_elevation_required_days} 日`
        : '未启用',
      `${Number(satellite.data_volume_gb || 0).toFixed(2)} GB`,
      `<span class="badge ${satellite.status === '达标' ? 'badge-success' : 'badge-danger'}">${esc(satellite.status)}</span>`,
    ]);
    $('schedule-sheet').innerHTML = table(
      ['卫星', '每日最低', '预计建链', '建链次数', '最长连续', '平均仰角', '换站', '高仰角达标', '预计数传', '状态'],
      rows,
      '暂无卫星建链结果',
    );
  } else if (key === 'pending') {
    const rows = (schedulePlan?.coverage_segments || []).map((segment) => [
      esc(segment.satellite_code),
      beijing(Date.parse(segment.start_utc)),
      beijing(Date.parse(segment.end_utc)),
      coverageDuration(segment.duration_s),
      esc(coverageSegmentDescription(segment)),
      segment.avg_elevation_deg === null ? '—' : `${Number(segment.avg_elevation_deg).toFixed(1)}°`,
      segment.avg_quality === null ? '—' : Number(segment.avg_quality).toFixed(3),
      `${Number(segment.data_volume_gb || 0).toFixed(2)} GB`,
    ]);
    $('schedule-sheet').innerHTML = table(
      ['卫星', '开始时间', '结束时间', '时长', '站点 / 天线', '平均仰角', '平均质量', '数传'],
      rows,
      '本次没有建链时段',
    );
  } else if (key === 'handoffs') {
    const stamp = value => new Date(Date.parse(value)+28800000).toISOString().slice(5,19).replace('T',' ');
    const rows = (schedulePlan?.relay_events || []).map(e => [
      esc(e.satellite_code), esc(e.band), esc(e.from_code)+' → '+esc(e.to_code),
      stamp(e.setup_utc), stamp(e.ready_utc), stamp(e.switch_utc), stamp(e.release_utc), e.overlap_s+' 秒',
    ]);
    $('schedule-sheet').innerHTML = table(
      ['卫星','频段','原天线 → 新天线','开始建链（北京）','双站接收','主链切换','拆链完成','稳定重叠'],
      rows, '当前方案未发生接力');
  } else if (key === 'errors') {
    const rows = (schedulePlan?.unmet || []).map((row) => [
      esc(row.satellite_code),
      row.date,
      coverageDuration(row.required_s),
      coverageDuration(row.coverage_s),
      coverageDuration(row.gap_s),
      coverageDuration(row.high_elevation_gap_s),
      row.continuous_upper_s == null ? '—' : coverageDuration(row.continuous_upper_s),
      '<span class="gap-reason">'+esc(coverageFailureReason(row))+'</span>',
    ]);
    $('schedule-sheet').innerHTML = table(
      ['卫星', '日期', '每日需求', '连续建链', '时长缺口', '高仰角缺口', '连续窗口上界', '主要限制'],
      rows,
      '全部卫星每日最低建链需求均已达标',
    );
  }
}

function renderScheduleAnomaly() {
  const node = $('schedule-anomaly');
  if (!node) return;
  const unmet = schedulePlan?.unmet || [];
  node.classList.toggle('partial-service', !!unmet.length);
  if (unmet.length) {
    const metrics = schedulePlan.metrics || {};
    const note = metrics.total_high_elevation_gap_s ? ' · 高仰角缺口 '+coverageDuration(metrics.total_high_elevation_gap_s) : '';
    node.hidden = false;
    node.innerHTML = `<strong>${unmet.length} 个卫星日未达标</strong><span>建链缺口 ${coverageDuration(metrics.total_gap_s)}${note}</span>
      <button type="button">查看缺口与原因 →</button>`;
    node.querySelector('button').onclick = () => {
      $('schedule-tabs').querySelector('[data-value="errors"]').click();
      $('schedule-tabs').scrollIntoView({block:'start'});
    };
    return;
  }
  const errors = schedulePlan?.errors ?? [];
  node.hidden = errors.length === 0;
  node.textContent = errors.length
    ? `任务异常（不参与本次调度）：${errors.map((item) =>
      `${item.task_code} ${item.reason}`).join('；')}`
    : '';
}

function collectOutages(station, device, span) {
  const intervals = device ? device.unavailable_intervals : station.outage_intervals;
  return intervals.map((item) => ({
    ...item, station, device, start: Date.parse(item.start_utc), end: Date.parse(item.end_utc),
  })).filter((item) => item.start < span.end && item.end > span.start);
}

function renderDetail() {
  const device = resources?.antennas.find((item) => item.id === selectedId);
  if (!device) {
    $('schedule-detail').innerHTML = blank('dish', '选择天线查看详情');
    return;
  }
  const station = resources.stations.find((item) => item.id === device.station_id);
  const limits = ['ka', 's'].filter((key) => device[key])
    .map((key) => bands[key.toUpperCase()] + ' ' + device[key].min_elevation_deg + '°');
  $('schedule-detail').innerHTML = `
    <div class="antenna-heading"><strong>${esc(device.code)}</strong><span>${esc(device.name)}</span></div>
    ${properties([
      ['地面站', station.name], ['状态', !station.enabled ? '站点停用' : device.enabled ? '启用' : '停用'],
      ['工作频段', bands[device.band_mode]], ['最低仰角', limits.join(' / ')],
      ['最高仰角', device.max_elevation_deg + '°'], ['换星准备', device.prep_time_s + ' 秒'],
      ['稳定时间', device.settle_time_s + ' 秒'], ['阵风收拢', device.gust_stow_ms + ' m/s'],
      ...(schedulePlan?.weather_applied || $('schedule-weather').checked ? [
        ['阵风恢复', device.gust_restore_ms + ' m/s'], ['提前收拢', device.stow_lead_s + ' 秒'],
        ['连续安全', device.safe_wind_window_s + ' 秒'], ['恢复延迟', device.restore_delay_s + ' 秒'],
      ] : []),
    ])}${deviceWeather(schedulePlan, device.id)}`;
}

function planSpan() {
  if (!schedulePlan) return null;
  const start = Date.parse(schedulePlan.start_utc);
  const end = Date.parse(schedulePlan.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
  return { start, end, hours: (end - start) / 3600000 };
}

function syncScheduleRange(plan) {
  if (!plan) return;
  const start = Date.parse(plan.start_utc);
  const end = Date.parse(plan.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return;
  $('schedule-date').value = beijing(start).slice(0, 10);
  const hours = String(Math.round((end - start) / 3600000));
  if ([...$('schedule-hours').options].some((option) => option.value === hours)) {
    $('schedule-hours').value = hours;
  }
}

function taskBarsFor(span, deviceId) {
  const items = [];
  for (const item of schedulePlan?.assigned ?? []) {
    const segments = item.segments?.length
      ? item.segments
      : [{ start_utc: item.start_utc, end_utc: item.end_utc, assignments: item.assignments }];
    for (const segment of segments) {
      for (const assignment of segment.assignments) {
        if (assignment.antenna_id !== deviceId) continue;
        const start = Date.parse(segment.start_utc);
        const end = Date.parse(segment.end_utc);
        if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
        const bands = assignment.bands.join('+');
        const title = `${item.task_code} · ${item.satellite_code} · ${item.priority} · `
          + `${period({ start, end })} · ${bands}${item.switched ? ' · 换站' : ''}`;
        items.push(
          `<button type="button" data-task="${esc(item.task_id)}" aria-label="${esc(title)}" class="bar task-bar ${item.priority.toLowerCase()}" `
          + `style="${position(span, { start, end })}" title="${esc(title)}"></button>`,
        );
      }
    }
  }
  return items.join('');
}

function coverageDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours && minutes) return `${hours}h ${minutes}m`;
  if (hours) return `${hours}h`;
  return `${minutes}m`;
}

function satelliteDemandLabel(satellite) {
  const values = [...new Set(
    (satellite.days || [])
      .map((day) => Number(day.required_s))
      .filter((value) => Number.isFinite(value)),
  )];
  if (values.length > 1) {
    return `按日 ${coverageDuration(Math.min(...values))}–${coverageDuration(Math.max(...values))}`;
  }
  if (values.length === 1 && values[0] !== Number(satellite.daily_min_link_s || 0)) {
    return `${coverageDuration(values[0])}（按日）`;
  }
  return coverageDuration(satellite.daily_min_link_s);
}

function setScheduleTabLabels(coverageModel) {
  const labels = coverageModel
    ? {
      assigned: '卫星建链汇总', pending: '建链时段明细', errors: '未达标卫星',
      outages: '维护区间', conflict: '冲突提示',
    }
    : {
      assigned: '已排任务', pending: '未排任务', errors: '异常任务',
      outages: '维护区间', conflict: '冲突提示',
    };
  $('handoff-legend').hidden = !schedulePlan?.relay_events?.length;
  for (const button of $('schedule-tabs').querySelectorAll('button[data-value]')) {
    if (button.dataset.value === 'handoffs') {
      button.hidden = !coverageModel;
      button.textContent = '接力明细 · ' + (schedulePlan?.relay_events?.length || 0);
    }
    if (coverageModel && button.dataset.value === 'errors') {
      button.textContent = '未达标卫星 · ' + (schedulePlan?.unmet?.length || 0);
      continue;
    }
    if (labels[button.dataset.value]) button.textContent = labels[button.dataset.value];
  }
}

function coverageStations(segment) {
  const names = new Set();
  if (segment.station_name) names.add(segment.station_name);
  for (const sample of segment.samples || []) {
    for (const link of sample.links || []) names.add(link.station_name);
  }
  return [...names];
}

function coverageStationColor(code) {
  const palette = ['#2f6fed', '#0f9d8a', '#c16b18', '#8a5ad6', '#b6485e', '#3d8b40', '#207fa8'];
  let total = 0;
  for (const character of String(code || '')) total += character.charCodeAt(0);
  return palette[total % palette.length];
}

function mixColor(left, right, amount) {
  const parse = (value) => value.match(/\w\w/g).map((part) => parseInt(part, 16));
  const a = parse(left);
  const b = parse(right);
  const ratio = Math.max(0, Math.min(1, Number(amount) || 0));
  const result = a.map((value, index) => Math.round(value + (b[index] - value) * ratio));
  return `#${result.map((value) => value.toString(16).padStart(2, '0')).join('')}`;
}

function coverageBarColor(segment, mode) {
  if (mode === 'quality') {
    const value = Number(segment.avg_quality);
    if (Number.isFinite(value)) return mixColor('#d9534f', '#22a06b', value);
  } else if (mode === 'elevation') {
    const value = Number(segment.avg_elevation_deg);
    if (Number.isFinite(value)) return mixColor('#4b7bec', '#f2b84b', value / 90);
  } else if (mode === 'rate') {
    const value = Number(segment.avg_rate_mbps);
    if (Number.isFinite(value)) return mixColor('#8a5ad6', '#16a3a3', value / 100);
  }
  const stations = coverageStations(segment);
  return coverageStationColor(stations[0] || 'ALL');
}

function coverageBarTitle(segment, label) {
  const stations = coverageStations(segment).join(' / ') || '无站点';
  const quality = segment.avg_quality === null || segment.avg_quality === undefined
    ? '—' : Number(segment.avg_quality).toFixed(2);
  const elevation = segment.avg_elevation_deg === null || segment.avg_elevation_deg === undefined
    ? '—' : `${Number(segment.avg_elevation_deg).toFixed(1)}°`;
  const start = Date.parse(segment.start_utc);
  const end = Date.parse(segment.end_utc);
  return `${label} · ${period({ start, end })} · ${stations} · ${coverageDuration(segment.duration_s)} · `
    + `仰角 ${elevation} · 质量 ${quality}`;
}

function coverageSparkline(values, maxValue, color) {
  if (!values.length) return '';
  const width = 280;
  const height = 58;
  const top = Math.max(1e-6, maxValue || 1);
  const points = values.map((value, index) => {
    const x = values.length === 1 ? 0 : (index / (values.length - 1)) * width;
    const y = height - Math.max(0, Math.min(1, Number(value) / top)) * (height - 6) - 3;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  }).join(' ');
  return `<svg class="coverage-sparkline" viewBox="0 0 ${width} ${height}" role="img" aria-label="变化曲线">`
    + `<polyline fill="none" stroke="${color}" stroke-width="2" points="${points}"/></svg>`;
}

function stationTimeline(segment) {
  // Follow the actual dish. A change on one Ka leg does not split S
  // or the other Ka leg, even when both sites remain in use.
  const latest = new Map();
  const rows = [];
  for (const sample of segment.samples || []) {
    const start = Date.parse(sample.at_utc);
    for (const link of sample.links || []) {
      const key = JSON.stringify([link.antenna_id, link.band]);
      const previous = latest.get(key);
      if (previous && previous.end === start) {
        previous.end += 60000;
      } else {
        const row = { link, start, end: start + 60000 };
        rows.push(row);
        latest.set(key, row);
      }
    }
  }
  if (!rows.length) return '';
  const stamp = ms => new Date(ms + 8 * 3600000).toISOString().slice(11, 16);
  rows.sort((a, b) => a.link.band.localeCompare(b.link.band) || a.start - b.start);
  return '<div class="coverage-stays"><strong>单天线连续建链 · 北京时间</strong>'
    + rows.map(({ link, start, end }) =>
      `<div>${esc(link.band)} · ${esc(link.station_code || link.station_name)} / ${esc(link.antenna_code)}`
      + `<br><b>${stamp(start)}–${stamp(end)}</b> · ${coverageDuration((end - start) / 1000)}</div>`
    ).join('') + '</div>';
}

function relayDetails(segment) {
  const events = (schedulePlan?.relay_events || []).filter(e =>
    e.satellite_id === segment.satellite_id && Date.parse(e.switch_utc) >= Date.parse(segment.start_utc)
    && Date.parse(e.switch_utc) < Date.parse(segment.end_utc));
  if (!events.length) return '';
  const time = value => new Date(Date.parse(value) + 28800000).toISOString().slice(11, 19);
  return '<div class="coverage-stays relay-times"><strong>先建后拆 · 北京时间</strong>'
    + events.map(e => `<div>${esc(e.band)} · ${esc(e.from_code)} → ${esc(e.to_code)}
      <br>新站建链 <b>${time(e.setup_utc)}</b> · 双站接收 <b>${time(e.ready_utc)}</b>
      <br>切换主链 <b>${time(e.switch_utc)}</b> · 拆链完成 <b>${time(e.release_utc)}</b></div>`).join('') + '</div>';
}

function renderCoverageDetail() {
  const node = $('schedule-detail');
  if (!node) return;
  const segments = schedulePlan?.coverage_segments || [];
  const segment = selectedCoverageSegment === null ? null : segments[selectedCoverageSegment];
  if (!segment) {
    const metrics = schedulePlan?.metrics || {};
    node.innerHTML = `
      <div class="antenna-heading"><strong>${esc(metrics.satellite_count ?? 0)} 颗卫星</strong><span>覆盖模型 v2</span></div>
      <p class="muted">点击建链段查看各天线的服务时长、仰角和质量。${schedulePlan?.relay ? '金色竖线标记接力时刻，天线视图的斜纹标记建链、重叠和拆链占用。' : ''}</p>
      ${properties([
        ['信号需求', schedulePlan?.signal_requirement || '2 Ka + 1 S'],
        ['总有效建链', coverageDuration(metrics.total_coverage_s)],
        ['达标卫星日', `${metrics.satisfied_satellite_days ?? 0}/${metrics.governed_satellite_days ?? 0}`],
        ['有效数传', `${Number(metrics.data_volume_gb || 0).toFixed(1)} GB`],
      ])}`;
    return;
  }
  const firstSample = segment.samples?.[0] ?? { links: [] };
  const sat = schedulePlan.satellites?.find(item => item.satellite_id === segment.satellite_id);
  const links = firstSample.links || [];
  const elevations = (segment.samples || []).map((sample) => sample.elevation_avg_deg).filter((value) => value !== null);
  const qualities = (segment.samples || []).map((sample) => sample.quality).filter((value) => value !== null);
  node.innerHTML = `
    <div class="antenna-heading">
      <strong>${esc(segment.satellite_code)} 建链详情</strong>
      <span>${esc(segment.satellite_name)}</span>
    </div>
    ${properties([
      ['开始', new Date(Date.parse(segment.start_utc) + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ')],
      ['结束', new Date(Date.parse(segment.end_utc) + 8 * 3600000).toISOString().slice(0, 16).replace('T', ' ')],
      ['有效通信', coverageDuration(segment.duration_s)],
      ['建链 / 拆链耗时', `${sat?.link_setup_s ?? 0} s / ${sat?.link_teardown_s ?? 0} s`],
      ['平均仰角', segment.avg_elevation_deg === null ? '—' : `${Number(segment.avg_elevation_deg).toFixed(1)}°`],
      ['平均质量', segment.avg_quality === null ? '—' : Number(segment.avg_quality).toFixed(3)],
      ['最差链路质量', segment.min_quality === null ? '—' : Number(segment.min_quality).toFixed(3)],
      ['换站（含接入时）', `${segment.switch_count ?? 0} 次`],
      ['有效数传', `${Number(segment.data_volume_gb || 0).toFixed(2)} GB`],
    ])}
    ${relayDetails(segment)}
    ${stationTimeline(segment)}
    <div class="coverage-detail-links" title="有效通信开始时的链路">
      ${links.map((link) => `<span class="chip">${esc(link.station_name)} · ${esc(link.antenna_code)} · ${esc(link.band)} · 优先级 ${Number(link.priority || 0)} · ${Number(link.elevation_deg).toFixed(1)}°</span>`).join('')}
    </div>
    <div class="coverage-curve"><span>仰角</span>${coverageSparkline(elevations, 90, '#f2b84b')}</div>
    <div class="coverage-curve"><span>链路质量</span>${coverageSparkline(qualities, 1, '#22a06b')}</div>
  `;
}

function coverageSummary(plan) {
  const node = $('coverage-summary');
  if (!node) return;
  node.hidden = false;
  const metrics = plan.metrics || {};
  const averageQuality = Number(metrics.coverage_weighted_quality ?? metrics.average_quality);
  node.innerHTML = [
    ['达标卫星日', `${metrics.satisfied_satellite_days ?? 0}/${metrics.governed_satellite_days ?? 0}`, '按北京时间自然日'],
    ['累计有效建链', coverageDuration(metrics.total_coverage_s), '卫星维度并集计时'],
    ['连续最低需求达标', metrics.continuity_required_days ? `${metrics.continuity_satisfied_days ?? 0}/${metrics.continuity_required_days}` : '未启用', '每星每天至少一段满足最低时长'],
    ['最长连续建链', coverageDuration(metrics.longest_chain_s || 0), '取各卫星最长连续段'],
    ['平均连续建链', coverageDuration(metrics.average_chain_s || 0), '按建链次数平均'],
    ['平均链路质量', Number.isFinite(averageQuality) ? averageQuality.toFixed(4) : '—',
      metrics.coverage_weighted_quality != null ? '按有效建链分钟加权' : 'Ka 余量 / 仰角 / 速率'],
    ['预计数传总量', `${Number(metrics.data_volume_gb || 0).toFixed(1)} GB`, '仅有效 Ka 链路累计'],
  ].map(([label, value, note]) => `
    <article class="summary-card accent-blue">
      <div class="summary-head"><span class="summary-label">${esc(label)}</span></div>
      <div class="summary-value">${esc(value)}</div>
      <div class="summary-note">${esc(note)}</div>
    </article>`).join('');
}

function handoffMarks(plan, satelliteId, start, end) {
  const marks = (plan.relay_events || []).filter(e =>
    e.satellite_id === satelliteId && Date.parse(e.switch_utc) >= start && Date.parse(e.switch_utc) < end);
  const title = marks.map(e => `\n${beijing(Date.parse(e.switch_utc))} · ${e.band} · ${e.from_code} → ${e.to_code}`).join('');
  const ticks = marks.map(e => `<i class="relay-tick" style="left:${100*(Date.parse(e.switch_utc)-start)/(end-start)}%"></i>`).join('');
  return { title, ticks };
}

function coverageBarsForSatellite(span, satelliteId) {
  const items = [];
  (schedulePlan?.coverage_segments || []).forEach((segment, index) => {
    if (segment.satellite_id !== satelliteId) return;
    const start = Date.parse(segment.start_utc);
    const end = Date.parse(segment.end_utc);
    if (!Number.isFinite(start) || !Number.isFinite(end)) return;
    const { title: extra, ticks } = handoffMarks(schedulePlan, satelliteId, start, end);
    const title = coverageBarTitle(segment, segment.satellite_code) + extra;
    items.push(
      `<button type="button" data-coverage="${index}" aria-label="${esc(title)}" class="bar coverage-bar"`
      + ` style="${position(span, { start, end })};background:${coverageBarColor(segment, scheduleColorMode)}" title="${esc(title)}">${ticks}</button>`,
    );
  });
  return items.join('');
}

function coverageBarsForAntenna(span, deviceId, sourcePlan = schedulePlan, colorMode = scheduleColorMode) {
  const bySatellite = new Map();
  (sourcePlan?.antenna_segments || []).forEach((segment) => {
    if (segment.antenna_id !== deviceId) return;
    const start = Date.parse(segment.start_utc);
    const end = Date.parse(segment.end_utc);
    if (!Number.isFinite(start) || !Number.isFinite(end)) return;
    const key = JSON.stringify([segment.satellite_id, segment.band]);
    if (!bySatellite.has(key)) bySatellite.set(key, []);
    bySatellite.get(key).push({ ...segment, start, end });
  });
  const merged = [];
  for (const rows of bySatellite.values()) {
    rows.sort((left, right) => left.start - right.start);
    let current = null;
    for (const row of rows) {
      if (!current || row.start > current.end) {
        if (current) merged.push(current);
        current = {
          ...row,
          qualityWeight: Number(row.avg_quality || 0) * (row.end - row.start),
          rateWeight: Number(row.avg_rate_mbps || 0) * (row.end - row.start),
          duration: row.end - row.start,
        };
      } else {
        current.end = Math.max(current.end, row.end);
        const extra = row.end - row.start;
        current.qualityWeight += Number(row.avg_quality || 0) * extra;
        current.rateWeight += Number(row.avg_rate_mbps || 0) * extra;
        current.duration += extra;
      }
    }
    if (current) merged.push(current);
  }
  const items = [];
  for (const segment of merged) {
    const bandLabel = segment.band || '—';
    const owner = (sourcePlan?.coverage_segments || []).findIndex(part =>
      part.satellite_id === segment.satellite_id
      && Date.parse(part.start_utc) <= segment.start && Date.parse(part.end_utc) > segment.start);
    const lane = bandLabel === 'S' ? 's-key' : 'ka-key';
    const avgQuality = segment.duration ? segment.qualityWeight / segment.duration : 0;
    const avgRate = segment.duration ? segment.rateWeight / segment.duration : 0;
    const title = `${segment.satellite_code} · ${bandLabel} · ${period({ start: segment.start, end: segment.end })}`
      + ` · ${coverageDuration((segment.end - segment.start) / 1000)} · 质量 ${avgQuality.toFixed(2)}`;
    const colorSegment = {
      ...segment,
      band: bandLabel,
      avg_quality: avgQuality,
      avg_rate_mbps: avgRate,
    };
    items.push(
      `<button type="button" aria-label="${esc(title)}" class="bar coverage-bar ${lane}" data-coverage="${owner}"`
      + ` style="${position(span, { start: segment.start, end: segment.end })};background:${coverageBarColor(colorSegment, colorMode)}" title="${esc(title)}"></button>`,
    );
  }
  for (const e of sourcePlan?.relay_events || []) {
    const incoming = e.to_antenna_id === deviceId;
    if (!incoming && e.from_antenna_id !== deviceId) continue;
    const slices = incoming
      ? [['建链', e.setup_utc, e.ready_utc], ['双站接收', e.ready_utc, e.switch_utc]]
      : [['拆链', e.switch_utc, e.release_utc]];
    for (const [phase, a, b] of slices) {
      const start = Date.parse(a), end = Date.parse(b);
      if (end <= start) continue;
      const title = `${e.satellite_code} · ${e.band} · ${phase} · ${replanClock(start)}–${replanClock(end)}`;
      items.push(`<span class="bar relay-reserve ${e.band === 'S' ? 's-key' : 'ka-key'}" style="${position(span, {start,end})}" title="${esc(title)}"></span>`);
    }
  }
  return items.join('');
}

function renderCoverageSchedule() {
  const plan = schedulePlan;
  if (!plan) {
    $('coverage-summary').hidden = true;
    $('schedule-chart').innerHTML = blank('satellite', '请选择起始日期并生成建链计划');
    renderCoverageDetail();
    renderScheduleTable();
    renderScheduleAnomaly();
    return;
  }
  coverageSummary(plan);
  weatherLegend(plan);
  const span = planSpan() || range('schedule');
  const site = $('schedule-station').value;
  if (!span) {
    $('schedule-chart').innerHTML = blank('satellite', '请选择起始日期');
    return;
  }
  $('schedule-time').textContent = period(span);
  let rows = [];
  if (scheduleView === 'satellite') {
    for (const satellite of plan.satellites || []) {
      const requiredLabel = satelliteDemandLabel(satellite);
      const label = `<span>${esc(satellite.satellite_code)}</span><b>${esc(satellite.satellite_name)}</b>`
        + `<small>需求 ${requiredLabel} · `
        + `已排 ${coverageDuration(satellite.coverage_s)}</small>`;
      rows.push(`<div class="track-row">
        <button type="button" class="track-label coverage-row-label" data-satellite-row="${esc(satellite.satellite_id)}"
          title="${esc(satellite.satellite_name)}">${label}</button>
        <div class="track">${coverageBarsForSatellite(span, satellite.satellite_id)}</div>
      </div>`);
    }
    $('schedule-chart').innerHTML = rows.length
      ? chartFrame(span, '卫星', rows.join(''))
      : blank('satellite', '没有卫星数据');
  } else {
    const stations = (resources?.stations ?? []).filter((station) => !site || station.id === site);
    const ids = [];
    outages = [];
    for (const station of stations) {
      const devices = resources.antennas.filter((item) => item.station_id === station.id);
      const shared = collectOutages(station, null, span);
      outages.push(...shared);
      devices.forEach((device, index) => {
        ids.push(device.id);
        const local = collectOutages(station, device, span);
        outages.push(...local);
        const intervals = [...shared, ...local].map((item) => {
          const title = (kinds[item.kind] || item.kind) + ' · ' + period(item);
          return `<span class="outage-key" style="${position(span, item)}" title="${esc(title)}"></span>`;
        }).join('');
        const enabled = station.enabled && device.enabled;
        rows.push(`<div class="track-row device-row ${index ? '' : 'station-start'}">
          <button type="button" class="track-label" data-device="${esc(device.id)}"
            aria-label="${esc(station.name + ' ' + device.code)}" title="${esc(device.name)}">
            <span>${index ? '' : esc(station.name)}</span>
            <b>${esc(device.code)}</b>
            <small class="band-${device.band_mode.toLowerCase()}">${bands[device.band_mode]}</small>
          </button>
          <div class="track ${enabled ? '' : 'inactive'}">${enabled ? '' : '<small>停用</small>'}${intervals}${coverageBarsForAntenna(span, device.id)}${actualTimeMarker(span)}</div>
        </div>`);
      });
    }
    if (!ids.includes(selectedId)) selectedId = ids[0];
    $('schedule-chart').innerHTML = rows.length
      ? chartFrame(span, '天线 · 上 Ka / 下 S', rows.join(''))
      : blank('dish', '暂无天线资源');
    showDevice();
  }
  renderScheduleTable();
  renderScheduleAnomaly();
  if (scheduleView === 'satellite') renderCoverageDetail();
  else if (selectedCoverageSegment === null) showDevice();
}

function renderSchedule() {
  if (!schedulePlan || schedulePlan.schema_version === 2) {
    setScheduleTabLabels(true);
    renderCoverageSchedule();
    return;
  }
  setScheduleTabLabels(false);
  weatherLegend(schedulePlan);
  const span = planSpan() || range('schedule');
  const site = $('schedule-station').value;
  const stations = (resources?.stations ?? []).filter((station) => !site || station.id === site);
  const ids = [];
  const rows = [];
  outages = [];
  $('schedule-time').textContent = span ? period(span) : '';
  if (span) {
    for (const station of stations) {
      const devices = resources.antennas.filter((item) => item.station_id === station.id);
      const shared = collectOutages(station, null, span);
      outages.push(...shared);
      devices.forEach((device, index) => {
        ids.push(device.id);
        const local = collectOutages(station, device, span);
        outages.push(...local);
        const intervals = [...shared, ...local].map((item) => {
          const title = (kinds[item.kind] || item.kind) + ' · ' + period(item);
          return `<span class="outage-key" style="${position(span, item)}" title="${esc(title)}"></span>`;
        }).join('');
        const enabled = station.enabled && device.enabled;
        const bars = schedulePlan ? taskBarsFor(span, device.id) : '';
        rows.push(`<div class="track-row device-row ${index ? '' : 'station-start'}">
          <button type="button" class="track-label" data-device="${esc(device.id)}"
            aria-label="${esc(station.name + ' ' + device.code)}" title="${esc(device.name)}">
            <span>${index ? '' : esc(station.name)}</span>
            <b>${esc(device.code)}</b>
            <small class="band-${device.band_mode.toLowerCase()}">${bands[device.band_mode]}</small>
          </button>
          <div class="track ${enabled ? '' : 'inactive'}">${enabled ? '' : '<small>停用</small>'}${intervals}${weatherBars(schedulePlan, span, device.id)}${bars}</div>
        </div>`);
      });
    }
  }
  if (!ids.includes(selectedId)) selectedId = ids[0];
  $('schedule-chart').innerHTML = rows.length
    ? chartFrame(span, '站点 / 物理天线', rows.join(''))
    : blank('dish', span ? '暂无天线资源' : '请选择起始日期');
  showDevice();
  outages.sort((a, b) => a.start - b.start);
  renderScheduleTable();
  renderScheduleAnomaly();
}

function showDevice() {
  for (const button of $('schedule-chart').querySelectorAll('[data-device]')) {
    button.setAttribute('aria-pressed', String(button.dataset.device === selectedId));
  }
  renderDetail();
}

function localInputFromMs(ms) {
  return new Date(ms + 8 * 3600000).toISOString().slice(0, 16);
}

function utcFromLocalInput(value) {
  if (!value) return null;
  const normalized = value.length === 16 ? `${value}:00` : value;
  const parsed = new Date(`${normalized}+08:00`);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : null;
}

function taskSegments(item) {
  return Array.isArray(item.segments) && item.segments.length
    ? item.segments
    : [item];
}

function taskExecutionSnapshot(item, atMs) {
  const requested = Number(item.requested_data_gb ?? item.data_gb ?? 0);
  let executedDurationS = 0;
  let executedDataGb = 0;
  let active = false;
  for (const segment of taskSegments(item)) {
    const start = Date.parse(segment.start_utc);
    const end = Date.parse(segment.end_utc);
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    if (atMs > start && atMs < end) active = true;
    const overlapMs = Math.max(0, Math.min(atMs, end) - start);
    if (overlapMs <= 0) continue;
    const durationS = Number(segment.duration_s) || (end - start) / 1000;
    const fraction = Math.min(1, overlapMs / (end - start));
    executedDurationS += (durationS * overlapMs) / (end - start);
    let segmentData = Number(segment.data_gb);
    if (!Number.isFinite(segmentData)) {
      const rate = Number(segment.rate_mbps);
      segmentData = Number.isFinite(rate) ? (rate * durationS) / 8000 : 0;
    }
    executedDataGb += segmentData * fraction;
  }
  const totalDurationS = Number(item.duration_s) || 0;
  const durationProgress = totalDurationS > 0 ? Math.min(1, executedDurationS / totalDurationS) : 0;
  const dataProgress = requested > 0 ? Math.min(1, executedDataGb / requested) : durationProgress;
  return {
    active,
    executedDurationS,
    executedDataGb: Math.min(requested || executedDataGb, executedDataGb),
    requestedGb: requested,
    durationProgress,
    dataProgress,
    durationProgressPct: Math.round(durationProgress * 100),
    dataProgressPct: Math.round(dataProgress * 100),
  };
}

function replanRange() {
  const plan = (replanOriginalParent || replanParent)?.plan;
  if (!plan) return null;
  const start = Date.parse(plan.start_utc);
  const end = Date.parse(plan.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
  return { start, end };
}

function replanClock(ms) {
  return new Date(ms + 8 * 3600000).toISOString().slice(0, 19).replace('T', ' ');
}

function actualTimeMarker(span) {
  if (Number.isFinite(actualTimeMs) && actualTimeMs >= span.start && actualTimeMs <= span.end) {
    const left = ((actualTimeMs - span.start) / (span.end - span.start)) * 100;
    return `<span class="actual-time-cursor" style="left:${left}%" title="实际时间（冻结边界） ${esc(replanClock(actualTimeMs))}"></span>`;
  }
  return '';
}

function previewPlan() {
  const original = choice('preview-mode') === 'original';
  return original
    ? (replanOriginalParent?.plan || replanParent?.plan)
    : (replanResult?.plan || replanParent?.plan);
}

function coveragePlanPreview(plan) {
  const start = Date.parse(plan.start_utc);
  const end = Date.parse(plan.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    return blank('timeline', '计划时间范围无效');
  }
  const span = { start, end, hours: (end - start) / 3600000 };
  const rows = (plan.satellites || []).map((satellite) => {
    const bars = (plan.coverage_segments || [])
      .filter((segment) => segment.satellite_id === satellite.satellite_id)
      .map((segment) => {
        const itemStart = Date.parse(segment.start_utc);
        const itemEnd = Date.parse(segment.end_utc);
        if (!Number.isFinite(itemStart) || !Number.isFinite(itemEnd)) return '';
        const { title: extra, ticks } = handoffMarks(plan, satellite.satellite_id, itemStart, itemEnd);
        const title = coverageBarTitle(segment, satellite.satellite_code) + extra;
        return `<span class="bar coverage-bar" style="${position(span, { start: itemStart, end: itemEnd })};background:${coverageBarColor(segment, scheduleColorMode)}" title="${esc(title)}">${ticks}</span>`;
      }).join('');
    return `<div class="track-row">
      <div class="track-label"><b>${esc(satellite.satellite_code)}</b><small>${esc(satellite.status || '')}</small></div>
      <div class="track">${bars}${actualTimeMarker(span)}</div>
    </div>`;
  }).join('');
  return rows ? chartFrame(span, '卫星建链', rows) : blank('timeline', '该计划没有建链段');
}

function coverageAntennaPreview(plan, resourceSnapshot) {
  const start = Date.parse(plan.start_utc);
  const end = Date.parse(plan.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    return blank('timeline', '计划时间范围无效');
  }
  const span = { start, end, hours: (end - start) / 3600000 };
  const source = resourceSnapshot || resources || {};
  const stations = source.stations || [];
  const antennas = source.antennas || [];
  const rows = [];
  for (const station of stations) {
    const devices = antennas.filter((item) => item.station_id === station.id);
    devices.forEach((device, index) => {
      const bars = coverageBarsForAntenna(span, device.id, plan, scheduleColorMode);
      const bandMode = String(device.band_mode || '');
      rows.push(`<div class="track-row device-row ${index ? '' : 'station-start'}">
        <button type="button" class="track-label" aria-label="${esc((station.name || station.code || '') + ' ' + (device.code || ''))}" title="${esc(device.name || device.code || '')}">
          <span>${index ? '' : esc(station.name || station.code || station.id)}</span>
          <b>${esc(device.code || device.id)}</b>
          <small class="band-${esc(bandMode.toLowerCase())}">${esc(bands[bandMode] || bandMode)}</small>
        </button>
        <div class="track">${bars}${actualTimeMarker(span)}</div>
      </div>`);
    });
  }
  return rows.length
    ? chartFrame(span, '天线 · 上 Ka / 下 S', rows.join(''))
    : blank('dish', '该计划没有天线资源或建链数据');
}

function planPreview(plan, previewView = 'satellite', resourceSnapshot = null) {
  if (!plan) return '';
  if (plan.model === 'link_coverage') {
    if (previewView === 'antenna') {
      return coverageAntennaPreview(plan, resourceSnapshot || replanParent?.resource_snapshot);
    }
    return coveragePlanPreview(plan);
  }
  const start = Date.parse(plan.start_utc);
  const end = Date.parse(plan.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
    return blank('timeline', '计划时间范围无效');
  }
  const span = { start, end, hours: (end - start) / 3600000 };
  const rows = (plan.assigned || []).map((item) => {
    const itemStart = Date.parse(item.start_utc);
    const itemEnd = Date.parse(item.end_utc);
    if (!Number.isFinite(itemStart) || !Number.isFinite(itemEnd)) return '';
    const title = `${item.task_code} · ${item.priority} · ${beijing(itemStart)} – ${beijing(itemEnd)}`;
    const snapshot = Number.isFinite(actualTimeMs)
      ? taskExecutionSnapshot(item, actualTimeMs)
      : null;
    const progress = snapshot
      ? `<i class="task-progress" style="width:${snapshot.dataProgressPct}%"></i>`
      : '';
    return `<div class="track-row">
      <div class="track-label"><b>${esc(item.task_code)}</b><small>${esc(item.priority)}</small></div>
      <div class="track">
        <span class="bar task-bar ${item.priority.toLowerCase()}" style="${position(span, { start: itemStart, end: itemEnd })}" title="${esc(title)}">${progress}</span>
        ${actualTimeMarker(span)}
      </div>
    </div>`;
  }).join('');
  return rows ? chartFrame(span, '任务 / 时段', rows) : blank('timeline', '该计划没有已排任务');
}

function renderPreview() {
  const original = choice('preview-mode') === 'original';
  const plan = original
    ? (replanOriginalParent?.plan || replanParent?.plan)
    : (replanResult?.plan || replanParent?.plan);
  const resourceSnapshot = original
    ? replanOriginalParent?.resource_snapshot
    : replanParent?.resource_snapshot;
  const node = $('event-preview');
  if (!plan) {
    node.classList.add('blank');
    node.innerHTML = icon(original ? 'calendar' : 'replan')
      + `<strong>${original ? '请选择历史计划作为原计划' : '尚未执行重排'}</strong>`;
    return;
  }
  node.classList.remove('blank');
  node.innerHTML = planPreview(plan, choice('preview-view') || 'satellite', resourceSnapshot);
}

function setReplanTabLabels(coverageModel) {
  const labels = coverageModel
    ? { affected: '受影响卫星日', changes: '调整明细', conflict: '未达标', tasks: '卫星状态' }
    : { affected: '受影响任务', changes: '调整明细', conflict: '冲突提示', tasks: '任务状态' };
  for (const button of $('replan-tabs').querySelectorAll('button[data-value]')) {
    if (labels[button.dataset.value]) button.textContent = labels[button.dataset.value];
  }
}

function deriveCoverageAdjustments(originalPlan, plan) {
  if (!originalPlan || !plan || plan.model !== 'link_coverage') return [];
  const adjustments = [];
  const parentSatellites = new Map(
    (originalPlan.satellites || []).map((satellite) => [satellite.satellite_id, satellite]),
  );
  for (const satellite of plan.satellites || []) {
    const old = parentSatellites.get(satellite.satellite_id);
    if (!old) continue;
    const beforeQuality = old.avg_quality;
    const afterQuality = satellite.avg_quality;
    const beforeData = Number(old.data_volume_gb || 0);
    const afterData = Number(satellite.data_volume_gb || 0);
    const beforeSwitches = Number(old.switch_count || 0);
    const afterSwitches = Number(satellite.switch_count || 0);
    const beforeChains = Number(old.chain_count || 0);
    const afterChains = Number(satellite.chain_count || 0);
    if (
      beforeQuality !== afterQuality
      || Math.round(beforeData * 1000) !== Math.round(afterData * 1000)
      || beforeSwitches !== afterSwitches
      || beforeChains !== afterChains
    ) {
      adjustments.push({
        kind: 'summary',
        satellite_id: satellite.satellite_id,
        satellite_code: satellite.satellite_code,
        date: '汇总',
        before_coverage_s: old.coverage_s,
        after_coverage_s: satellite.coverage_s,
        before_quality: beforeQuality,
        after_quality: afterQuality,
        before_data_gb: beforeData,
        after_data_gb: afterData,
        before_switch_count: beforeSwitches,
        after_switch_count: afterSwitches,
        before_chain_count: beforeChains,
        after_chain_count: afterChains,
      });
    }
  }
  const parentDays = new Map();
  for (const satellite of originalPlan.satellites || []) {
    for (const day of satellite.days || []) {
      parentDays.set(`${satellite.satellite_id}|${day.date}`, day);
    }
  }
  for (const satellite of plan.satellites || []) {
    for (const day of satellite.days || []) {
      const old = parentDays.get(`${satellite.satellite_id}|${day.date}`);
      if (!old) continue;
      const fields = [
        'coverage_s', 'gap_s', 'longest_chain_s',
        'high_elevation_s', 'high_elevation_gap_s',
      ];
      if (!fields.some((field) => Number(old[field] || 0) !== Number(day[field] || 0))) {
        continue;
      }
      adjustments.push({
        kind: 'day',
        satellite_id: satellite.satellite_id,
        satellite_code: satellite.satellite_code,
        date: day.date,
        before_coverage_s: Number(old.coverage_s || 0),
        after_coverage_s: Number(day.coverage_s || 0),
        before_gap_s: Number(old.gap_s || 0),
        after_gap_s: Number(day.gap_s || 0),
        before_longest_chain_s: Number(old.longest_chain_s || 0),
        after_longest_chain_s: Number(day.longest_chain_s || 0),
        before_high_elevation_s: Number(old.high_elevation_s || 0),
        after_high_elevation_s: Number(day.high_elevation_s || 0),
      });
    }
  }
  return adjustments;
}

function renderCoverageReplanTable() {
  const key = choice('replan-tabs');
  const result = replanResult;
  const plan = result?.plan || replanParent?.plan;
  if (key === 'tasks') {
    const rows = (plan?.satellites || []).map((satellite) => [
      esc(satellite.satellite_code),
      satelliteDemandLabel(satellite),
      coverageDuration(satellite.coverage_s),
      satellite.avg_elevation_deg === null || satellite.avg_elevation_deg === undefined
        ? '—' : `${Number(satellite.avg_elevation_deg).toFixed(1)}°`,
      satellite.switch_count,
      `${Number(satellite.data_volume_gb || 0).toFixed(2)} GB`,
      `<span class="badge ${satellite.status === '达标' ? 'badge-success' : 'badge-danger'}">${esc(satellite.status)}</span>`,
    ]);
    $('replan-sheet').innerHTML = table(
      ['卫星', '每日最低', '预计建链', '平均仰角', '换站', '数传', '状态'],
      rows,
      '请选择覆盖计划',
    );
    return;
  }
  if (!result && !plan) {
    $('replan-sheet').innerHTML = table(
      ['卫星', '日期', '最低需求', '预计建链', '缺口'],
      [],
      '请先选择原计划并执行重排',
    );
    return;
  }
  if (key === 'affected') {
    const rows = (plan?.affected || []).map((row) => [
      esc(row.satellite_code),
      row.date,
      coverageDuration(row.required_s),
      coverageDuration(row.coverage_s),
      coverageDuration(row.gap_s),
    ]);
    $('replan-sheet').innerHTML = table(
      ['卫星', '日期', '最低需求', '预计建链', '缺口'],
      rows,
      '没有受影响的卫星日',
    );
    return;
  }
  if (key === 'changes') {
    const adjustments = result?.adjustments?.length
      ? result.adjustments
      : (plan?.adjustments?.length
        ? plan.adjustments
        : deriveCoverageAdjustments(replanOriginalParent?.plan, plan));
    const rows = adjustments.map((item) => {
      const kind = item.kind || (item.before_required_s !== undefined ? 'demand' : 'summary');
      const satellite = esc(item.satellite_code || item.satellite_id);
      if (kind === 'demand') {
        return [
          satellite,
          `${item.date} · 需求`,
          coverageDuration(item.before_required_s),
          coverageDuration(item.after_required_s),
        ];
      }
      if (kind === 'day') {
        const side = (prefix) => [
          `建链 ${coverageDuration(item[`${prefix}_coverage_s`])}`,
          `缺口 ${coverageDuration(item[`${prefix}_gap_s`])}`,
          `最长 ${coverageDuration(item[`${prefix}_longest_chain_s`])}`,
          `高仰角 ${coverageDuration(item[`${prefix}_high_elevation_s`])}`,
        ].join(' · ');
        return [
          satellite,
          `${item.date} · 建链`,
          esc(side('before')),
          esc(side('after')),
        ];
      }
      const side = (prefix) => [
        item[`${prefix}_quality`] === null || item[`${prefix}_quality`] === undefined
          ? null
          : `质量 ${Number(item[`${prefix}_quality`]).toFixed(4)}`,
        item[`${prefix}_data_gb`] === undefined
          ? null
          : `数传 ${Number(item[`${prefix}_data_gb`]).toFixed(2)} GB`,
        item[`${prefix}_switch_count`] === undefined
          ? null
          : `换站 ${item[`${prefix}_switch_count`]}`,
        item[`${prefix}_chain_count`] === undefined
          ? null
          : `连续链 ${item[`${prefix}_chain_count`]}`,
        item[`${prefix}_coverage_s`] === undefined
          ? null
          : `建链 ${coverageDuration(item[`${prefix}_coverage_s`])}`,
      ].filter(Boolean).join(' · ');
      return [
        satellite,
        '汇总',
        esc(side('before')),
        esc(side('after')),
      ];
    });
    for (const segment of (result?.frozen || plan?.frozen)?.segments || []) {
      rows.push([
        esc(segment.satellite_id),
        '已冻结',
        coverageDuration(segment.duration_s),
        beijing(Date.parse(segment.start_utc)),
      ]);
    }
    $('replan-sheet').innerHTML = table(
      ['卫星', '日期 / 类型', '原值', '新值 / 冻结截止'],
      rows,
      '没有调整记录',
    );
    return;
  }
  if (key === 'conflict') {
    const rows = (plan?.unmet || []).map((row) => [
      esc(row.satellite_code),
      row.date,
      coverageDuration(row.required_s),
      coverageDuration(row.coverage_s),
      coverageDuration(row.gap_s),
      coverageDuration(row.high_elevation_gap_s),
      esc(coverageFailureReason(row,plan)),
    ]);
    $('replan-sheet').innerHTML = table(
      ['卫星', '日期', '最低需求', '已排时长', '缺口', '高仰角缺口', '主要限制'],
      rows,
      '没有未达标卫星日',
    );
  }
}

function renderReplanTable() {
  const coverageModel = (replanResult?.plan || replanParent?.plan)?.model === 'link_coverage';
  if (coverageModel) {
    renderCoverageReplanTable();
    return;
  }
  const key = choice('replan-tabs');
  if (key === 'tasks') {
    $('replan-sheet').innerHTML = renderTaskStatusTable();
    return;
  }
  if (!replanResult) {
    $('replan-sheet').innerHTML = table(resultColumns[key] || [], [], '请先选择原计划并执行重排');
    return;
  }
  const result = replanResult;
  let rows = [];
  let message = '暂无重排记录';
  if (key === 'affected') {
    rows = (result.affected_tasks || []).map((item) => [
      `${esc(item.task_code)}<br><small>${esc(item.task_name)}</small>`,
      esc(item.satellite_code || '—'),
      `${beijing(Date.parse(item.start_utc))} – ${beijing(Date.parse(item.end_utc)).slice(5)}`,
      esc([...(item.station_names || item.station_ids || []), ...(item.antenna_names || item.antenna_ids || [])].join('、') || '—'),
    ]);
    message = '事件影响的任务已列出';
  } else if (key === 'changes') {
    rows = (result.adjustments || []).map((item) => [
      `${esc(item.task_code)}<br><small>${esc(item.task_name)}</small>`,
      esc(item.kind),
      item.before
        ? `${beijing(Date.parse(item.before.start_utc))} – ${beijing(Date.parse(item.before.end_utc)).slice(5)}`
        : '—',
      item.after
        ? `${beijing(Date.parse(item.after.start_utc))} – ${beijing(Date.parse(item.after.end_utc)).slice(5)}`
        : '—',
      esc([...(item.before?.station_names || []), ...(item.after?.station_names || [])].join(' → ') || '—'),
    ]);
    message = '没有调整记录';
  }
  if (key === 'conflict') {
    const conflicts = [
      ...(result.next_scope === 'conflict' ? result.conflict_tasks || [] : []).map((item) => [
        '冲突任务',
        item.task_code,
        `${item.reason}（${item.start_utc ? beijing(Date.parse(item.start_utc)) : '—'}）`,
      ]),
      ...(result.plan?.pending || []).map((item) => ['未排', item.task_code, item.reason]),
      ...(result.plan?.errors || []).map((item) => ['异常', item.task_code, item.reason]),
    ];
    $('replan-sheet').innerHTML = table(
      ['类型', '任务', '原因'],
      conflicts.map((row) => row.map(esc)),
      result.requires_expansion ? '存在未排任务，建议扩大重排范围' : '没有冲突提示',
    );
    return;
  }
  $('replan-sheet').innerHTML = table(resultColumns[key], rows, message);
}

function renderEvent() {
  const kind = $('event-kind').value;
  const site = $('event-station').value;
  const labels = {
    rain: '降雨强度（mm/h）',
    gust: '阵风速度（m/s）',
    task: '任务最短时长（分钟）',
    demand: '每日最低建链（分钟）',
  };
  $('event-parameter-label').textContent = labels[kind] ?? '';
  $('event-parameter').closest('label').hidden = !labels[kind];
  if ((kind === 'task' || kind === 'demand') && !$('event-parameter').value) {
    $('event-parameter').value = 240;
  }
  $('event-station').closest('label').hidden = kind === 'task' || kind === 'demand';
  $('event-satellite').closest('label').hidden = !['task', 'demand'].includes(kind);
  $('event-antenna').closest('label').hidden = kind !== 'antenna';
  const devices = eventAntennas.filter((item) => item.station_id === site);
  options('event-antenna', !site ? '请先选择站点' : devices.length ? '请选择天线' : '该站暂无天线',
    devices, (item) => item.code + ' · ' + item.name);
  $('event-antenna').disabled = !devices.length;
  if (!['rain', 'gust'].includes(kind)) {
    $('event-auto-hint').hidden = true;
  }
}

function isAutoEventMode() {
  return ($('event-input-mode')?.value || 'manual') === 'auto';
}

function applyEventInputMode() {
  const auto = isAutoEventMode();
  $('event-form').hidden = auto;
  $('event-auto-fill-btn').hidden = !auto;
  $('event-reset-btn').hidden = auto;
  $('event-auto-mode-note').hidden = !auto;
  if (auto) {
    resetEventEdit();
  } else {
    $('event-auto-hint').hidden = true;
  }
  renderEventQueue();
}

function weatherSnapshotHours() {
  const snapshot = replanParent?.weather_snapshot;
  if (!snapshot) return null;
  if (snapshot.hours && Object.keys(snapshot.hours).length) return snapshot.hours;
  const stations = snapshot.summary?.stations || [];
  if (!stations.length) return null;
  return Object.fromEntries(stations.map((station) => [station.id, station.records || []]));
}

function isManualWeatherRow(row, field) {
  return ((row?.sources || {})[field] === 'replan-event');
}

function gustThresholdForStation(stationId) {
  const antennas = (replanParent?.resource_snapshot?.antennas || []).filter(
    (antenna) => antenna.station_id === stationId && antenna.enabled !== false,
  );
  const thresholds = antennas.map((antenna) => Number(antenna.gust_stow_ms)).filter(Number.isFinite);
  return thresholds.length ? Math.min(...thresholds) : 17.2;
}

function detectWeatherEvent(kind) {
  const hours = weatherSnapshotHours();
  if (!hours) {
    return { candidate: null, reason: '该历史计划没有气象快照，无法自动识别强天气；请选择气象感知计划。' };
  }
  const planStart = Date.parse(replanParent?.plan?.start_utc);
  const planEnd = Date.parse(replanParent?.plan?.end_utc);
  if (!Number.isFinite(planStart) || !Number.isFinite(planEnd)) {
    return { candidate: null, reason: '原计划时间范围无效，无法自动识别。' };
  }
  const stations = new Map(
    (replanParent?.resource_snapshot?.stations || []).map((station) => [station.id, station]),
  );
  const field = kind === 'rain' ? 'rain' : 'gust';
  const rainThreshold = STRONG_RAIN_MMH;
  let best = null;
  for (const [stationId, rows] of Object.entries(hours)) {
    const station = stations.get(stationId);
    if (station && station.enabled === false) continue;
    const threshold = kind === 'gust' ? gustThresholdForStation(stationId) : rainThreshold;
    for (const row of rows || []) {
      if (isManualWeatherRow(row, field)) continue;
      const value = Number(row[field]);
      if (!Number.isFinite(value) || value <= 0) continue;
      const rawStart = Date.parse(row.start_utc);
      const rawEnd = Date.parse(row.end_utc);
      if (!Number.isFinite(rawStart) || !Number.isFinite(rawEnd) || rawEnd <= rawStart) continue;
      const start = Math.max(rawStart, planStart);
      const end = Math.min(rawEnd, planEnd);
      if (end <= start) continue;
      const candidate = {
        stationId,
        stationName: station?.name || stationId,
        start,
        end,
        value,
        threshold,
        strong: value >= threshold,
        kind,
      };
      if (!best || value > best.value) best = candidate;
    }
  }
  if (!best) {
    return {
      candidate: null,
      reason: `气象快照中没有可用的${kind === 'rain' ? '降雨' : '阵风'}数据。`,
    };
  }
  return { candidate: best, reason: null };
}

function detectStrongWeatherEvents() {
  const hours = weatherSnapshotHours();
  if (!hours) {
    return { events: [], reason: '该历史计划没有气象快照，无法自动识别强天气；请选择气象感知计划。' };
  }
  const planStart = Date.parse(replanParent?.plan?.start_utc);
  const planEnd = Date.parse(replanParent?.plan?.end_utc);
  if (!Number.isFinite(planStart) || !Number.isFinite(planEnd)) {
    return { events: [], reason: '原计划时间范围无效，无法自动识别。' };
  }
  const stations = new Map(
    (replanParent?.resource_snapshot?.stations || []).map((station) => [station.id, station]),
  );
  const events = [];
  for (const kind of ['rain', 'gust']) {
    const field = kind === 'rain' ? 'rain' : 'gust';
    for (const [stationId, rows] of Object.entries(hours)) {
      const station = stations.get(stationId);
      if (station && station.enabled === false) continue;
      const threshold = kind === 'gust' ? gustThresholdForStation(stationId) : STRONG_RAIN_MMH;
      let active = null;
      const sorted = [...(rows || [])].sort((left, right) =>
        Date.parse(left.start_utc) - Date.parse(right.start_utc));
      for (const row of sorted) {
        if (isManualWeatherRow(row, field)) {
          if (active) events.push(active);
          active = null;
          continue;
        }
        const value = Number(row[field]);
        const rawStart = Date.parse(row.start_utc);
        const rawEnd = Date.parse(row.end_utc);
        if (!Number.isFinite(value) || value < threshold
          || !Number.isFinite(rawStart) || !Number.isFinite(rawEnd) || rawEnd <= rawStart) {
          if (active) events.push(active);
          active = null;
          continue;
        }
        const start = Math.max(rawStart, planStart);
        const end = Math.min(rawEnd, planEnd);
        if (end <= start) {
          if (active) events.push(active);
          active = null;
          continue;
        }
        if (active && start <= active.end) {
          active.end = Math.max(active.end, end);
          active.value = Math.max(active.value, value);
        } else {
          if (active) events.push(active);
          active = {
            kind,
            stationId,
            stationName: station?.name || stationId,
            start,
            end,
            value,
            threshold,
            strong: true,
          };
        }
      }
      if (active) events.push(active);
    }
  }
  events.sort((left, right) => {
    const ratio = (right.value / right.threshold) - (left.value / left.threshold);
    return Math.abs(ratio) > 1e-9 ? ratio : left.start - right.start;
  });
  return { events, reason: events.length ? null : '气象快照中没有达到阈值的强天气事件。' };
}

function fillWeatherCandidate(candidate, { prefix = '已自动填入' } = {}) {
  const kind = candidate.kind;
  $('event-kind').value = kind;
  $('event-station').value = candidate.stationId;
  $('event-parameter').value = String(candidate.value);
  $('event-start').value = localInputFromMs(candidate.start);
  $('event-end').value = localInputFromMs(candidate.end);
  $('event-end').min = $('event-start').value;
  const unit = kind === 'rain' ? 'mm/h' : 'm/s';
  const label = eventKindLabels[kind];
  const currentNote = $('event-note').value.trim();
  if (!currentNote || currentNote.startsWith('自动识别')) {
    $('event-note').value = `自动识别·${label}`;
  }
  renderEvent();
  const thresholdText = kind === 'rain'
    ? `强降雨阈值 ${candidate.threshold} mm/h`
    : `本站收拢阈值 ${candidate.threshold} m/s`;
  const hint = $('event-auto-hint');
  hint.hidden = false;
  hint.textContent = `${prefix}：${candidate.stationName} ${replanClock(candidate.start)} 至 ${replanClock(candidate.end)}，`
    + `${candidate.value} ${unit}（快照最大值；${candidate.strong ? '达到' : '未达到'}${thresholdText}）。`;
  return candidate;
}

function autoFillWeatherEvent(kind) {
  const hint = $('event-auto-hint');
  if (!['rain', 'gust'].includes(kind)) {
    hint.hidden = true;
    return null;
  }
  const { candidate, reason } = detectWeatherEvent(kind);
  if (!candidate) {
    hint.hidden = false;
    hint.textContent = reason;
    return null;
  }
  return fillWeatherCandidate({ ...candidate, kind }, { prefix: '已自动填入' });
}

function addWeatherEventToQueue(candidate) {
  const startUtc = new Date(candidate.start).toISOString();
  const endUtc = new Date(candidate.end).toISOString();
  const duplicate = eventQueue.some((item) =>
    item.event.kind === candidate.kind
    && item.event.station_id === candidate.stationId
    && Date.parse(item.event.start_utc) === candidate.start
    && Date.parse(item.event.end_utc) === candidate.end);
  if (duplicate) return false;
  const label = eventKindLabels[candidate.kind];
  const unit = candidate.kind === 'rain' ? 'mm/h' : 'm/s';
  eventQueue.push({
    id: `queue-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`,
    event: {
      kind: candidate.kind,
      station_id: candidate.stationId,
      parameter: candidate.value,
      start_utc: startUtc,
      end_utc: endUtc,
      note: `自动识别·${label}`,
    },
    source: {
      kind: candidate.kind,
      station_id: candidate.stationId,
      start_utc: startUtc,
      end_utc: endUtc,
    },
    label: `自动识别·${label} · ${candidate.stationName} · ${candidate.value} ${unit}`,
  });
  return true;
}

function autoDetectStrongWeather() {
  if (!replanParent) return;
  const { events: detectedEvents, reason } = detectStrongWeatherEvents();
  const events = detectedEvents.filter((candidate) => !autoWeatherEntryMatches(candidate));
  const hint = $('event-auto-hint');
  if (!detectedEvents.length) {
    hint.hidden = false;
    hint.textContent = reason || '该历史计划没有可识别的强天气事件。';
    return;
  }
  if (detectedEvents.length && !events.length) {
    hint.hidden = false;
    hint.textContent = '检测到的强天气事件都已在队列中，或此前已被手动移除；没有新增事件。';
    return;
  }
  let added = 0;
  for (const candidate of events) {
    if (addWeatherEventToQueue(candidate)) added += 1;
  }
  saveEventQueue();
  renderEventQueue();
  hint.hidden = false;
  hint.textContent = `共识别到 ${detectedEvents.length} 个强天气事件，`
    + `新增入队 ${added} 个，当前事件队列共 ${eventQueue.length} 个；`
    + '点击“执行队列”可依次重排。';
  window.SatOps.setStatus('replan', 'saved', `识别到 ${detectedEvents.length} 个强天气事件`);
}

function initializeFreeze() {
  const field = $('freeze-time');
  const bounds = replanRange();
  field.disabled = !bounds;
  if (!bounds) {
    actualTimeMs = null;
    field.value = '';
    return;
  }
  const eventStart = Date.parse(utcFromLocalInput($('event-start').value));
  const earliest = Math.max(bounds.start, Date.parse(replanParent?.plan?.frozen?.cutoff_utc) || bounds.start);
  field.min = localInputFromMs(earliest);
  field.max = localInputFromMs(bounds.end - 60000);
  actualTimeMs = Number.isFinite(eventStart)
    ? Math.max(earliest, Math.min(eventStart, bounds.end - 60000))
    : earliest;
  field.value = localInputFromMs(actualTimeMs);
}

function renderTaskStatusTable() {
  const plan = previewPlan();
  if (!plan) {
    return table(['任务', '状态', '进度', '数据', '计划时段', '站点'], [], '请先选择原计划');
  }
  const atMs = Number.isFinite(actualTimeMs) ? actualTimeMs : Date.parse(plan.start_utc);
  const result = replanResult;
  const affected = new Set((result?.affected_tasks || []).map((item) => item.task_id));
  const failed = new Set(result?.plan?.replan?.failed_task_ids || []);
  const rows = (plan.assigned || []).map((item) => {
    const start = Date.parse(item.start_utc);
    const end = Date.parse(item.end_utc);
    const snapshot = taskExecutionSnapshot(item, atMs);
    let status = '执行中';
    if (Number.isFinite(start) && atMs < start) status = '未开始';
    else if (Number.isFinite(end) && atMs >= end) status = '已完成';
    else if (!snapshot.active) status = '已中断';
    if (failed.has(item.task_id)) status = '重排失败';
    else if (result?.history && affected.has(item.task_id)) status = '已重排';
    else if (result && affected.has(item.task_id) && !result.history) status = '已中断';
    const statusClass = {
      已完成: 'done',
      执行中: 'running',
      未开始: 'waiting',
      已中断: 'interrupted',
      已重排: 'replanned',
      重排失败: 'failed',
    }[status] || 'waiting';
    const requested = snapshot.requestedGb;
    const dataText = requested > 0
      ? `已传 ${snapshot.executedDataGb.toFixed(1)} GB / 待传 ${Math.max(0, requested - snapshot.executedDataGb).toFixed(1)} GB`
      : '—';
    return [
      `${esc(item.task_code)}<br><small>${esc(item.task_name)}</small>`,
      `<span class="sim-status ${statusClass}">${esc(status)}</span>`,
      `${snapshot.durationProgressPct}%${requested > 0 ? ` / 数据 ${snapshot.dataProgressPct}%` : ''}`,
      esc(dataText),
      `${beijing(start)} – ${beijing(end).slice(5)}`,
      esc((item.station_names || []).join('、') || '—'),
    ];
  });
  return table(['任务', '状态', '进度', '数据', '计划时段', '站点'], rows, '当前没有已排任务');
}

function setReplanTimes(reset = true) {
  if (!replanParent?.plan || !reset) return;
  const planStart = Date.parse(replanParent.plan.start_utc);
  const planEnd = Date.parse(replanParent.plan.end_utc);
  if (!Number.isFinite(planStart) || !Number.isFinite(planEnd) || planEnd <= planStart) return;
  const duration = planEnd - planStart;
  const eventStart = planStart + Math.min(4 * 3600000, duration * 0.25);
  const eventEnd = Math.min(planEnd, eventStart + 2 * 3600000);
  $('event-start').value = localInputFromMs(eventStart);
  $('event-end').value = localInputFromMs(eventEnd);
  $('event-end').min = $('event-start').value;
}

const replanPolicyNames = {fixed:'固定天线',auto:'必要时接力',relay:'自由接力'};
function replanPolicyOf(plan) {
  return plan?.link_strategy || plan?.relay?.strategy || (plan?.relay ? 'relay' : 'fixed');
}

function updateReplanPolicy(reset = false) {
  const p = replanParent?.plan;
  const select = $('replan-link-strategy');
  const prior = replanPolicyOf(p);
  const daily = p?.model === 'link_coverage' && [24,48,72].includes(p.hours)
    && beijing(Date.parse(p.start_utc)).endsWith('00:00');
  select.disabled = !daily || replanBusy;
  select.options[0].textContent = daily ? '继承原计划 · '+replanPolicyNames[prior] : '继承原计划';
  if (reset || !daily) {
    select.value = '';
    $('replan-dwell').value = Math.ceil((p?.min_station_dwell_s ?? 1800)/60);
    $('replan-limit').value = prior==='fixed' ? 2 : (p?.relay?.max_per_link ?? 2);
    $('replan-overlap').value = Math.ceil((p?.relay?.overlap_s ?? 60)/60)*60;
    $('replan-gain').value = prior==='auto' ? Math.ceil((p?.relay_gain_s ?? 900)/60) : 15;
    $('replan-switches').value = p?.max_station_switches_per_satellite_day===null ? '' :
      (p?.max_station_switches_per_satellite_day ?? 4);
  }
  const strategy = select.value || prior;
  const fixed = strategy==='fixed';
  const details = $('replan-policy-details');
  details.hidden = !daily || !select.value;
  details.querySelector('summary').textContent = fixed ? '驻留参数' : '接力与驻留参数';
  for (const key of ['limit','overlap','switches','gain']) {
    $('replan-'+key).closest('label').hidden = fixed || (key==='gain' && strategy!=='auto');
  }
  $('replan-policy-note').textContent = !daily
    ? (p ? '仅北京时间零点起的 24、48、72 小时建链计划可切换策略。' : '选择原计划后可单独调整本次重排策略。')
    : ({fixed:'可调整时段禁止新增接力。',auto:'优先补足建链缺口，额外时长按每次接力的期望增益折算。',
        relay:'允许 Ka、S 独立先建后拆，受接力次数和驻留时间限制。'})[strategy]
      + (p.allow_cross_station===false && !fixed ? '原计划未允许跨站联合接收。' : '');
  const lead = $('replan-lead-note');
  const weather = ['rain','gust'].includes($('event-kind').value);
  const start = $('event-start').value, cut = $('freeze-time').value;
  lead.hidden = !daily || !weather || fixed || !start || !cut;
  if (!lead.hidden) {
    const seconds = (Date.parse(utcFromLocalInput(start))-Date.parse(utcFromLocalInput(cut)))/1000;
    const overlap = select.value ? Number($('replan-overlap').value) : p.relay?.overlap_s || 60;
    const need = Math.ceil(overlap/60) + Math.max(0,...(p.satellites||[]).map(s=>
      Math.ceil((s.link_setup_s||0)/60)+Math.ceil((s.link_teardown_s||0)/60)));
    lead.hidden = seconds >= need*60;
    lead.textContent = '冻结截止距离天气事件不足 '+need+' 分钟，部分链路可能来不及先建后拆。若已有预报，可将冻结截止提前到尚未执行的时刻。';
  }
}

function replanPolicyPayload() {
  const strategy = $('replan-link-strategy').value;
  if (!strategy) return {};
  for (const field of $('replan-policy-details').querySelectorAll('input')) {
    if (!field.closest('label').hidden && !field.checkValidity()) {
      $('replan-policy-details').open = true;
      field.reportValidity();
      throw new Error('请检查重排接力与驻留参数。');
    }
  }
  const policy = {link_strategy:strategy,min_station_dwell_s:Number($('replan-dwell').value)*60};
  if (strategy!=='fixed') {
    policy.relay = {max_per_link:Number($('replan-limit').value),overlap_s:Number($('replan-overlap').value)};
    policy.max_station_switches_per_satellite_day = $('replan-switches').value==='' ? null : Number($('replan-switches').value);
    if (strategy==='auto') policy.relay_gain_s = Number($('replan-gain').value)*60;
  }
  return policy;
}

$('replan-link-strategy').addEventListener('change',()=>updateReplanPolicy());
for (const id of ['event-kind','event-start','freeze-time','replan-overlap']) {
  $(id).addEventListener('input',()=>updateReplanPolicy());
}

function applyReplanParent(detail, resetTimes = true, preserveOriginal = false) {
  replanParent = detail;
  if (!detail) {
    replanOriginalParent = null;
    replanOriginalParentId = null;
    sessionStorage.removeItem('satops:replan-original-parent');
  } else if (!preserveOriginal) {
    replanOriginalParent = detail;
    replanOriginalParentId = detail.id;
    sessionStorage.setItem('satops:replan-original-parent', detail.id);
  }
  replanResult = null;
  eventQueue = detail ? loadPersistedEventQueue() : [];
  dismissedWeatherEvents = detail ? loadDismissedWeatherEvents() : [];
  resetEventEdit();
  lastReplanEvent = null;
  lastReplanQueueId = null;
  const snapshot = detail?.resource_snapshot || {};
  eventAntennas = snapshot.antennas || [];
  options('event-station', '请选择站点', snapshot.stations || []);
  options(
    'event-satellite',
    '请选择卫星',
    (detail?.tle_snapshot || []).filter((item) => item.enabled),
    (item) => item.code,
  );
  const coverageParent = detail?.plan?.model === 'link_coverage';
  const taskOption = $('event-kind').querySelector('option[value="task"]');
  const demandOption = $('event-kind').querySelector('option[value="demand"]');
  if (taskOption) taskOption.hidden = coverageParent;
  if (demandOption) demandOption.hidden = !coverageParent;
  if (coverageParent && $('event-kind').value === 'task') {
    $('event-kind').value = 'station';
  }
  if (!coverageParent && $('event-kind').value === 'demand') {
    $('event-kind').value = 'station';
  }
  setReplanTabLabels(coverageParent);
  const banner = $('replan-parent-banner');
  if (banner) banner.hidden = !detail;
  if (detail) {
    sessionStorage.setItem('satops:replan-parent', detail.id);
    $('replan-parent-label').textContent = detail.plan
      ? `${detail.family_name || '历史计划'} · V${detail.version} ${detail.name} · ${period({
        start: Date.parse(detail.plan.start_utc),
        end: Date.parse(detail.plan.end_utc),
      })}`
      : '';
    $('event-station').value = '';
    $('event-antenna').value = '';
    $('event-satellite').value = '';
    $('event-parameter').value = '';
    $('event-note').value = '';
    if (!detail.plan?.weather_applied && ['rain', 'gust'].includes($('event-kind').value)) {
      $('event-kind').value = 'station';
    }
    setReplanTimes(resetTimes);
    initializeFreeze();
    appendReplanSettings(detail);
  } else {
    sessionStorage.removeItem('satops:replan-parent');
    $('replan-parent-label').textContent = '';
    initializeFreeze();
  }
  updateReplanPolicy(true);
  $('execute-replan-btn').disabled = !detail || !detail.plan;
  $('replan-result').hidden = true;
  $('replan-result').innerHTML = '';
  renderEvent();
  renderPreview();
  renderReplanTable();
  renderEventQueue();
}

async function loadReplanParent(planId, resetTimes = true, preserveOriginal = false) {
  try {
    const detail = await read(`/schedule/history/${encodeURIComponent(planId)}`);
    applyReplanParent(detail, resetTimes, preserveOriginal);
    if (preserveOriginal) {
      const originalId = sessionStorage.getItem('satops:replan-original-parent');
      const immediateId = detail?.plan_type === 'replan'
        ? detail?.parent_plan_id
        : detail?.id;
      const targetOriginalId = immediateId || originalId;
      if (targetOriginalId && targetOriginalId !== planId) {
        const original = await read(`/schedule/history/${encodeURIComponent(targetOriginalId)}`).catch(() => null);
        if (original) {
          replanOriginalParent = original;
          replanOriginalParentId = original.id;
          sessionStorage.setItem('satops:replan-original-parent', original.id);
          renderPreview();
        }
      } else if (targetOriginalId === planId) {
        replanOriginalParent = detail;
        replanOriginalParentId = detail.id;
        sessionStorage.setItem('satops:replan-original-parent', detail.id);
      }
    }
  } catch (error) {
    $('replan-error').hidden = false;
    $('replan-error').textContent = error.message;
  }
}

function appendReplanSettings(detail) {
  const params = detail.plan?.optimizer_parameters;
  if (!params || detail.plan.model !== 'link_coverage') return;
  $('replan-parent-label').textContent += ' · '+replanPolicyNames[replanPolicyOf(detail.plan)];
  const settings = params.population ? ` · ${params.population} 个体 × ${params.generations} 代`
    : params.method === 'epsilon' ? ` · ε ${Number((100 * (params.epsilon || 0)).toFixed(1))}%` : '';
  $('replan-parent-label').textContent += ` · ${methodLabel(params.method || detail.plan.method)}${settings}`;
}

function updateReplanParentIdentity(detail) {
  replanParent = detail;
  if (!detail) {
    sessionStorage.removeItem('satops:replan-parent');
    $('replan-parent-label').textContent = '';
    $('execute-replan-btn').disabled = true;
    return;
  }
  sessionStorage.setItem('satops:replan-parent', detail.id);
  $('replan-parent-label').textContent = detail.plan
    ? `${detail.family_name || '历史计划'} · V${detail.version} ${detail.name} · ${period({
      start: Date.parse(detail.plan.start_utc),
      end: Date.parse(detail.plan.end_utc),
    })}`
    : '';
  appendReplanSettings(detail);
  const cutoff = Date.parse(detail.plan?.frozen?.cutoff_utc);
  if (Number.isFinite(cutoff)) {
    const field = $('freeze-time');
    field.min = localInputFromMs(cutoff);
    if (!field.value || field.value < field.min) field.value = field.min;
  }
  $('execute-replan-btn').disabled = !detail.plan;
}

function renderReplanOutcome() {
  const node = $('replan-result');
  if (!node) return;
  if (!replanResult) {
    node.hidden = true;
    node.innerHTML = '';
    return;
  }
  node.hidden = false;
  const result = replanResult;
  const history = result.history;
  const plan = result.plan;
  const metrics = plan?.metrics || {};
  if (plan?.model === 'link_coverage') {
    const parts = [];
    if (plan.link_strategy || plan.relay) {
      const kept = plan.retained_relay_events?.length || 0;
      parts.push(`${replanPolicyNames[replanPolicyOf(plan)]} · 锁定接力 ${kept} 路次 · 重排接力 ${Math.max(0,(metrics.relay_count||0)-kept)} 路次`);
    }
    if (plan.partial) parts.push('已保留可执行时段，详情见“未达标”。');
    if (history) {
      parts.push(`<strong>已生成 V${history.version} ${esc(history.name)}</strong>`);
    }
    parts.push(
      `达标 ${metrics.satisfied_satellite_days ?? 0}/${metrics.governed_satellite_days ?? 0} 个卫星日，`
      + `总有效建链 ${coverageDuration(metrics.total_coverage_s)}，`
      + `剩余缺口 ${coverageDuration(metrics.total_gap_s)}。`,
    );
    if (result.frozen?.segments?.length) {
      parts.push(`冻结 ${result.frozen.segments.length} 段已执行建链。`);
    }
    if (result.frozen?.cutoff_utc) {
      parts.push(`执行截止：${beijing(Date.parse(result.frozen.cutoff_utc))}。`);
    }
    if (result.scope) {
      const scopeLabel = { local: '局部重排', conflict: '冲突关联重排', all: '全局重排' }[result.scope];
      parts.push(`范围：${scopeLabel || result.scope}。`);
    }
    if (result.affected_satellites?.length) {
      parts.push(`直接受影响卫星 ${result.affected_satellites.length} 颗。`);
    }
    if (result.adjusted_satellites?.length) {
      parts.push(`实际调整卫星 ${result.adjusted_satellites.length} 颗。`);
    }
    if (result.locked_satellites?.length) {
      parts.push(`未来锁定卫星 ${result.locked_satellites.length} 颗。`);
    }
    if (result.requires_expansion) {
      parts.push(`局部结果仍有需求缺口，建议扩大范围。`);
    }
    const actions = [];
    if (result.requires_expansion && result.next_scope) {
      const label = result.next_scope === 'conflict'
        ? '扩大至冲突卫星'
        : '全局重排（保持冻结）';
      actions.push(`<button class="btn btn-primary btn-sm" type="button" data-expand-replan="${esc(result.next_scope)}">${label}</button>`);
    }
    if (history) {
      actions.push('<button class="btn btn-ghost btn-sm" type="button" data-open-replan-schedule>查看重排后计划</button>');
    }
    node.innerHTML = parts.join(' ') + (actions ? `<div class="history-result-actions">${actions}</div>` : '');
    return;
  }
  const parts = [];
  if (result.requires_expansion) {
    parts.push('<strong>局部重排未完成</strong>');
    parts.push(esc(result.suggestion || '建议扩大重排范围，取消冻结后重新求解全部任务。'));
  } else if (history) {
    parts.push(`<strong>已生成 V${history.version} ${esc(history.name)}</strong>`);
    parts.push(`已保存到历史计划，已排 ${metrics.scheduled_tasks ?? 0}/${metrics.valid_tasks ?? 0} 项有效任务，异常 ${metrics.error_tasks ?? 0} 项。`);
  } else if (result.error) {
    parts.push('<strong>重排未完成</strong>');
    parts.push(esc(result.error));
  }
  if (replanResult.frozen?.tasks?.length) {
    parts.push(`冻结 ${replanResult.frozen.tasks.length} 个已完成/已执行部分。`);
  }
  const cutoff = result.plan?.replan?.freeze_before_utc;
  if (cutoff) {
    parts.push(`冻结截止 ${beijing(Date.parse(cutoff))}。`);
  }
  if (result.affected_tasks?.length) {
    parts.push(`识别到 ${result.affected_tasks.length} 个受影响任务。`);
  }
  if (result.scope) {
    const scopeLabel = { local: '局部重排', conflict: '冲突任务重排', all: '全局重排' }[result.scope];
    parts.push(`范围：${scopeLabel || result.scope}。`);
    if (result.next_scope === 'conflict' && result.conflict_tasks?.length) {
      parts.push(`建议加入：${result.conflict_tasks.map((item) => item.task_code).join('、')}。`);
    }
  }
  const stability = plan?.stability;
  if (stability) {
    parts.push(
      `计划稳定性：改动 ${stability.modified_tasks ?? 0} 项任务，累计时间偏移 ${stability.time_shift_s ?? 0} 秒，站点变化 ${stability.station_changes ?? 0} 项。`,
    );
  }
  const actions = [];
  if (result.requires_expansion) {
    if (result.next_scope) {
      const label = result.next_scope === 'conflict'
        ? '加入冲突任务继续重排'
        : '全局重排未执行任务';
      actions.push(`<button class="btn btn-primary btn-sm" type="button" data-expand-replan="${esc(result.next_scope)}">${label}</button>`);
    }
  }
  if (plan && history) {
    actions.push('<button class="btn btn-ghost btn-sm" type="button" data-open-replan-schedule>查看重排后计划</button>');
  }
  node.innerHTML = parts.join(' ') + (actions.length
    ? `<div class="history-result-actions">${actions.join('')}</div>`
    : '');
}

function readReplanEvent() {
  const kind = $('event-kind').value;
  const start = utcFromLocalInput($('event-start').value);
  const end = utcFromLocalInput($('event-end').value);
  if (!start || !end) throw new Error('请填写完整的事件开始和结束时间');
  if (Date.parse(end) <= Date.parse(start)) throw new Error('事件结束时间必须晚于开始时间');
  const event = {
    kind,
    start_utc: start,
    end_utc: end,
    note: $('event-note').value.trim(),
  };
  if (kind === 'rain' || kind === 'gust') {
    const station = $('event-station').value;
    const value = Number($('event-parameter').value);
    if (!station) throw new Error('请选择影响站点');
    if (!Number.isFinite(value) || value < 0) throw new Error('请输入有效的事件强度');
    event.station_id = station;
    event.parameter = value;
  } else if (kind === 'station') {
    const station = $('event-station').value;
    if (!station) throw new Error('请选择影响站点');
    event.station_id = station;
  } else if (kind === 'antenna') {
    const station = $('event-station').value;
    const antenna = $('event-antenna').value;
    if (!station || !antenna) throw new Error('请选择站点和故障天线');
    event.station_id = station;
    event.antenna_id = antenna;
  } else if (kind === 'task') {
    const satellite = $('event-satellite').value;
    const minutes = Number($('event-parameter').value);
    if (!satellite) throw new Error('请选择临时任务的卫星');
    if (!Number.isFinite(minutes) || minutes <= 0) throw new Error('请输入有效的临时任务最短时长');
    event.satellite_id = satellite;
    event.min_service_duration_s = Math.round(minutes * 60);
  } else if (kind === 'demand') {
    const satellite = $('event-satellite').value;
    const minutes = Number($('event-parameter').value);
    if (!satellite) throw new Error('请选择需要提高每日建链需求的卫星');
    if (!Number.isFinite(minutes) || minutes <= 0) throw new Error('请输入有效的每日最低建链时长');
    event.satellite_id = satellite;
    event.min_service_duration_s = Math.round(minutes * 60);
  }
  return event;
}

function eventQueueLabel(event) {
  if (event.note?.trim()) {
    const note = event.note.trim();
    if (note.startsWith('自动识别') && event.station_id) {
      const station = (replanParent?.resource_snapshot?.stations || [])
        .find((item) => item.id === event.station_id);
      if (station) return `${note} · ${station.name || station.code || event.station_id}`;
    }
    return note;
  }
  const kind = eventKindLabels[event.kind] || event.kind;
  if (event.kind === 'task' || event.kind === 'demand') {
    const satellite = $('event-satellite').selectedOptions[0]?.textContent || event.satellite_id || '';
    return `${kind} · ${satellite}`;
  }
  const station = $('event-station').selectedOptions[0]?.textContent || event.station_id || '';
  return station ? `${kind} · ${station}` : kind;
}

function eventQueueStorageKey() {
  const scope = replanParent?.family_id || replanParent?.id;
  return scope ? `satops:replan-events:${scope}` : null;
}

function loadPersistedEventQueue() {
  const key = eventQueueStorageKey();
  if (!key) return [];
  try {
    const items = JSON.parse(localStorage.getItem(key) || '[]');
    if (!Array.isArray(items)) return [];
    return items.filter((item) => item && item.id && item.label && item.event);
  } catch (error) {
    return [];
  }
}

function saveEventQueue() {
  const key = eventQueueStorageKey();
  if (!key) return;
  try {
    localStorage.setItem(key, JSON.stringify(eventQueue));
  } catch (error) {
    // Browser storage can be unavailable in private mode; keep the in-memory queue.
  }
}

function weatherEventEntry(item) {
  if (!item || !['rain', 'gust'].includes(item.kind) || !item.station_id) return null;
  const start = Date.parse(item.start_utc);
  const end = Date.parse(item.end_utc);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
  return {
    kind: item.kind,
    station_id: item.station_id,
    start_utc: new Date(start).toISOString(),
    end_utc: new Date(end).toISOString(),
  };
}

function candidateWeatherEntry(candidate) {
  return {
    kind: candidate.kind,
    station_id: candidate.stationId,
    start_utc: new Date(candidate.start).toISOString(),
    end_utc: new Date(candidate.end).toISOString(),
  };
}

function weatherEventsOverlap(left, right) {
  return left.kind === right.kind
    && left.station_id === right.station_id
    && Date.parse(left.start_utc) < Date.parse(right.end_utc)
    && Date.parse(left.end_utc) > Date.parse(right.start_utc);
}

function loadDismissedWeatherEvents() {
  const key = eventQueueStorageKey()
    ? `satops:replan-dismissed-weather:${replanParent.family_id || replanParent.id}`
    : null;
  if (!key) return [];
  try {
    const rows = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(rows) ? rows.map(weatherEventEntry).filter(Boolean) : [];
  } catch (error) {
    return [];
  }
}

function saveDismissedWeatherEvents() {
  const scope = replanParent?.family_id || replanParent?.id;
  if (!scope) return;
  try {
    localStorage.setItem(
      `satops:replan-dismissed-weather:${scope}`,
      JSON.stringify(dismissedWeatherEvents),
    );
  } catch (error) {
    // Keep the in-memory suppression if browser storage is unavailable.
  }
}

function autoWeatherEntryMatches(candidate) {
  const candidateEntry = candidateWeatherEntry(candidate);
  const covered = eventQueue.some((item) =>
    [item.event, item.source].map(weatherEventEntry).some((entry) =>
      entry && weatherEventsOverlap(entry, candidateEntry)));
  const dismissed = dismissedWeatherEvents.some((entry) =>
    weatherEventsOverlap(entry, candidateEntry));
  return covered || dismissed;
}

function resetEventEdit() {
  editingQueueId = null;
  $('add-event-btn').textContent = '＋ 添加事件';
  $('cancel-edit-btn').hidden = true;
}

function fillEventForm(event) {
  $('event-kind').value = event.kind;
  renderEvent();
  if (['rain', 'gust', 'station', 'antenna'].includes(event.kind)) {
    $('event-station').value = event.station_id || '';
  }
  renderEvent();
  if (event.kind === 'antenna') {
    $('event-antenna').value = event.antenna_id || '';
  }
  if (['task', 'demand'].includes(event.kind)) {
    $('event-satellite').value = event.satellite_id || '';
  }
  const parameter = ['task', 'demand'].includes(event.kind)
    ? (event.min_service_duration_s ?? 0) / 60
    : event.parameter;
  if (parameter !== undefined && parameter !== null && Number.isFinite(Number(parameter))) {
    $('event-parameter').value = String(parameter);
  }
  const start = Date.parse(event.start_utc);
  const end = Date.parse(event.end_utc);
  if (Number.isFinite(start)) $('event-start').value = localInputFromMs(start);
  if (Number.isFinite(end)) $('event-end').value = localInputFromMs(end);
  $('event-end').min = $('event-start').value;
  $('event-note').value = event.note || '';
  renderEvent();
}

function renderEventQueue() {
  const list = $('event-queue-list');
  const count = $('event-queue-count');
  const execute = $('execute-queue-btn');
  if (!list || !count || !execute) return;
  const auto = isAutoEventMode();
  eventQueue.sort((a, b) => Date.parse(a.event.start_utc) - Date.parse(b.event.start_utc));
  count.textContent = `已添加事件 ${eventQueue.length}`;
  $('add-event-btn').textContent = editingQueueId ? '保存修改' : '＋ 添加事件';
  $('add-event-btn').hidden = auto;
  $('cancel-edit-btn').hidden = auto || !editingQueueId;
  list.innerHTML = eventQueue.length
    ? eventQueue.map((item) => `<div class="event-queue-item">
        <strong>${esc(item.label)}</strong>
        <small>${beijing(Date.parse(item.event.start_utc))} – ${beijing(Date.parse(item.event.end_utc)).slice(5)}</small>
        ${auto ? '' : `<button class="text-btn" type="button" data-queue-edit="${esc(item.id)}">编辑</button>`}
        <button class="text-btn danger" type="button" data-queue-remove="${esc(item.id)}">移除</button>
      </div>`).join('')
    : '<span class="event-queue-empty">尚未添加事件</span>';
  execute.disabled = !eventQueue.length || !replanParent || replanBusy;
}

function addCurrentEventToQueue() {
  const errorNode = $('replan-error');
  errorNode.hidden = true;
  errorNode.textContent = '';
  let event;
  try {
    event = readReplanEvent();
  } catch (error) {
    errorNode.hidden = false;
    errorNode.textContent = error.message;
    return;
  }
  const label = eventQueueLabel(event);
  const wasEditing = Boolean(editingQueueId);
  if (editingQueueId) {
    const item = eventQueue.find((row) => row.id === editingQueueId);
    if (item) {
      item.event = event;
      item.label = label;
    }
    resetEventEdit();
  } else {
    eventQueue.push({
      id: `queue-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`,
      event,
      label,
    });
  }
  saveEventQueue();
  renderEventQueue();
  window.SatOps.setStatus('replan', 'saved', wasEditing ? `已保存事件 ${eventQueue.length}` : `已添加事件 ${eventQueue.length}`);
}

async function executeQueue() {
  if (!replanParent || replanBusy || !eventQueue.length) return;
  const queue = [...eventQueue];
  for (const item of queue) {
    if (!eventQueue.some((queued) => queued.id === item.id)) continue;
    lastReplanQueueId = item.id;
    await executeReplan('local', item.event);
    if (!replanResult || !replanResult.history) break;
  }
  renderEventQueue();
  if (!eventQueue.length && replanResult?.history) {
    window.SatOps.setStatus('replan', 'saved', `队列完成 V${replanResult.history.version}`);
  }
}

async function executeReplan(scope = 'local', eventOverride = null) {
  if (!replanParent || replanBusy) return;
  if (!eventOverride) lastReplanQueueId = null;
  const errorNode = $('replan-error');
  errorNode.hidden = true;
  errorNode.textContent = '';
  let event;
  try {
    event = eventOverride || readReplanEvent();
  } catch (error) {
    errorNode.hidden = false;
    errorNode.textContent = error.message;
    return;
  }
  lastReplanEvent = event;
  // "原计划" must be the immediate parent of this replan, not the first
  // version of an entire event queue.  Otherwise earlier events' legitimate
  // changes look like a breach of the current freeze boundary.
  if (replanParent?.id) {
    replanOriginalParent = replanParent;
    replanOriginalParentId = replanParent.id;
    sessionStorage.setItem('satops:replan-original-parent', replanParent.id);
  }
  const retainedFreeze = scope !== 'local'
    ? replanResult?.frozen?.cutoff_utc
    : null;
  if (!$('freeze-time').reportValidity()) return;
  const requestedFreeze = Date.parse(utcFromLocalInput($('freeze-time').value));
  const freezeCandidates = [
    retainedFreeze ? Date.parse(retainedFreeze) : NaN,
    requestedFreeze ?? NaN,
  ].filter(Number.isFinite);
  const freezeBefore = freezeCandidates.length
    ? new Date(Math.max(...freezeCandidates)).toISOString()
    : null;
  replanBusy = true;
  const button = $('execute-replan-btn');
  const original = button.innerHTML;
  button.disabled = true;
  window.SatOps.setStatus('replan', 'saving', '重排中');
  try {
    const policy = replanPolicyPayload();
    if (replanParent?.plan?.relay || policy.link_strategy) {
      const rules = await read('/schedule/coverage-rules');
      if (!rules.replan_link_strategy) {
        errorNode.hidden = false;
        errorNode.innerHTML = '当前后台未加载重排策略。请在 <a href="http://127.0.0.1:8132/#/replan">新版动态重排</a> 中选择原计划。';
        window.SatOps.setStatus('replan','error','后台版本较旧');
        return;
      }
    }
    $('replan-link-strategy').disabled = true;
    const result = await write('/replan/execute', {
      ...policy,
      parent_plan_id: replanParent.id,
      compact_response: true,
      event,
      scope,
      ...($('replan-method').value ? { method: $('replan-method').value } : {}),
      ...(freezeBefore ? { freeze_before_utc: freezeBefore } : {}),
    });
    replanResult = result;
    const updated = document.querySelector('#preview-mode button[data-value="updated"]');
    if (updated) {
      for (const item of $('preview-mode').querySelectorAll('button')) {
        item.setAttribute('aria-pressed', String(item === updated));
      }
    }
    renderReplanOutcome();
    renderPreview();
    renderReplanTable();
    if (result.history && lastReplanQueueId) {
      eventQueue = eventQueue.filter((item) => item.id !== lastReplanQueueId);
      lastReplanQueueId = null;
      saveEventQueue();
      renderEventQueue();
    }
    window.SatOps.setStatus('replan', 'saved', result.history ? `已生成 V${result.history.version}` : '需扩大范围');
    if (result.history) {
      const nextParent = result.next_parent
        ? { ...result.next_parent, plan: result.plan, weather_snapshot: result.plan.weather }
        : await read(`/schedule/history/${encodeURIComponent(result.history.plan_id)}`).catch(() => null);
      if (nextParent) updateReplanParentIdentity(nextParent);
    }
  } catch (error) {
    errorNode.hidden = false;
    errorNode.textContent = error.message;
    window.SatOps.setStatus('replan', 'error', '重排失败');
  } finally {
    replanBusy = false;
    updateReplanPolicy();
    button.disabled = !replanParent;
    button.innerHTML = original;
  }
}

// Resource previews use read-only configuration data. No fabricated plan, weather or event results.
async function loadResources(page) {
  requests.get(page)?.abort();
  const controller = new AbortController();
  requests.set(page, controller);
  const { signal } = controller;
  const errorNode = $(page + '-error');
  errorNode.hidden = true;
  window.SatOps.setStatus(page, 'saving', '加载资源');
  try {
    const [state, planning, current] = await Promise.all([
      read('/state', signal),
      page === 'replan' ? read('/planning/state', signal) : null,
      page === 'schedule' ? read('/schedule/current', signal) : null,
    ]);
    if (signal.aborted) return;
    if (page === 'schedule') {
      resources = state;
      options('schedule-station', '全部站点', state.stations);
      schedulePlan = current?.plan ?? null;
      scheduleStale = Boolean(current?.stale);
      scheduleFrontier = current?.frontier ?? [];
      scheduleFrontierIndex = 0;
      if (schedulePlan) {
        applyPlanOptimizer(schedulePlan);
        syncScheduleRange(schedulePlan);
      } else {
        renderMethodParams();
      }
    $('schedule-weather').checked = Boolean(
      schedulePlan?.weather_requested ?? schedulePlan?.weather_enabled
    );
      renderMethodParams();
      refreshForecast();
      renderMode();
      renderSchedule();
    } else {
      eventAntennas = state.antennas;
      options('event-station', '请选择站点', state.stations);
      options('event-satellite', '请选择卫星', planning.satellites.filter((item) => item.enabled), (item) => item.code);
      renderEvent();
      if (replanParent) {
        applyReplanParent(replanParent, false);
      } else {
        const storedParent = sessionStorage.getItem('satops:replan-parent');
        updateReplanPolicy(true);
        if (storedParent) loadReplanParent(storedParent, true, true);
      }
    }
    window.SatOps.setStatus(page, 'saved', '资源已加载');
  } catch (error) {
    if (signal.aborted) return;
    errorNode.hidden = false;
    errorNode.textContent = '资源加载失败，请刷新重试。' + error.message;
    window.SatOps.setStatus(page, 'error', '加载失败');
    if (page === 'schedule') {
      resources = null;
      schedulePlan = null;
      scheduleStale = false;
      scheduleFrontier = [];
      scheduleFrontierIndex = 0;
      options('schedule-station', '全部站点', []);
      renderMode();
      renderSchedule();
    } else {
      eventAntennas = [];
      options('event-station', '暂无站点', []);
      options('event-satellite', '暂无卫星', []);
      renderEvent();
    }
  }
}

async function generateSchedule() {
  if (scheduleGenerating) return;
  const span = range('schedule');
  if (!span) {
    $('schedule-date').reportValidity();
    return;
  }
  const errorNode = $('schedule-error');
  errorNode.hidden = true;
  errorNode.textContent = '';
  if (!$('epsilon-params').hidden && !$('schedule-epsilon').reportValidity()) return;
  if (!$('nsga-settings').hidden) {
    for (const id of ['nsga-population', 'nsga-generations', 'optimizer-seed']) {
      if (!$(id).reportValidity()) return;
    }
  }
  const strategy = $('link-strategy').value;
  const relay = strategy !== 'fixed';
  const fields = relay ? ['relay-limit', 'relay-dwell', 'relay-overlap'] : ['min-station-dwell'];
  if (strategy === 'auto') fields.push('relay-gain');
  for (const id of [...fields, 'max-station-switches', 'max-solver-seconds']) {
    if (!$(id).checkValidity()) {
      $('schedule-advanced').open = true;
      $(id).reportValidity();
      return;
    }
  }
  const button = $('generate-schedule');
  const original = button.innerHTML;
  const generationStarted = performance.now();
  scheduleGenerating = true;
  const controls = document.querySelectorAll('#view-schedule .filters :is(select, input), #weather-update');
  controls.forEach((el) => { el.disabled = true; });
  button.disabled = true;
  button.textContent = $('schedule-weather').checked ? '校验预报并求解…' : '求解中…';
  window.SatOps.setStatus('schedule', 'saving', '求解中');
  try {
    const method = $('schedule-method').value;
    const weights = readWeights();
    const coverageWeights = readCoverageWeights();
    if (method === 'weighted_sum' && Object.values(weights).reduce((sum, value) => sum + value, 0) <= 0) {
      throw new Error('加权求和的权重之和必须大于 0');
    }
    if (method === 'weighted_sum' && Object.values(coverageWeights).reduce((sum, value) => sum + value, 0) <= 0) {
      throw new Error('覆盖模型加权求和的权重之和必须大于 0');
    }
    // Static files can be newer than the still-running Python process.
    // Never send a day solve to a server that only guarantees a four-hour core.
    const rules = await fetch('/api/v1/schedule/coverage-rules', { cache: 'no-store' });
    if (rules.status === 404) {
      throw new Error('当前调度服务仍为旧版本，可能把超过 4 小时的部分拆开。请使用新版服务或重启后端，再生成计划。');
    }
    const features = rules.ok ? await rules.json() : {};
    if (method === 'pareto_scan' && !features.pareto_duration_layers && location.port === '8129'
        && ['localhost', '127.0.0.1'].includes(location.hostname)) {
      errorNode.hidden = false;
      errorNode.innerHTML = '当前服务只生成固定时长结果。需要五档前沿时，请使用 <a href="http://127.0.0.1:8130/#/schedule">新版智能调度</a>。';
    }
    if (!features.relay_paths && (strategy === 'auto' || (relay && ['nsga2','nsga3'].includes(method)))) {
      errorNode.hidden = false;
      errorNode.innerHTML = '当前后台尚未加载接力路径和缺口优化。请使用 <a href="http://127.0.0.1:8131/#/schedule">新版智能调度</a>。';
      window.SatOps.setStatus('schedule','error','服务版本较旧');
      return;
    }
    if (relay && !features.relay_interval) throw new Error('当前后端尚未启用接力调度，请打开已更新的服务。');
    if (!features.single_daily_contact) {
      throw new Error('未能确认每日单段约束，已暂停生成。请检查调度服务。');
    }
    if ($('schedule-weather').checked) await ensureWeather(span);
    const result = await write('/schedule/solve', {
      start_utc: new Date(span.start).toISOString(),
      hours: span.hours,
      schedule_model: 'link_coverage',
      weather_enabled: $('schedule-weather').checked,
      method,
      weights,
      coverage_weights: coverageWeights,
      coverage_epsilon: method === 'epsilon' ? Number($('schedule-epsilon').value) / 100 : 0,
      ...(['nsga2', 'nsga3'].includes(method) ? {
        nsga_population: Number($('nsga-population').value),
        nsga_generations: Number($('nsga-generations').value),
        random_seed: Number($('optimizer-seed').value),
      } : {}),
      max_solver_seconds: Number($('max-solver-seconds').value) || 60,
      quality_enabled: $('coverage-quality-enabled').checked,
      fairness_enabled: $('coverage-fairness-enabled').checked,
      high_elevation_enabled: $('coverage-high-elevation').checked,
      continuity_enabled: $('coverage-continuity-enabled').checked,
      continuous_daily_requirement: true,
      link_strategy: strategy,
      relay_gain_s: strategy === 'auto' ? Number($('relay-gain').value)*60 : 0,
      relay: relay ? { max_per_link: Number($('relay-limit').value), overlap_s: Number($('relay-overlap').value) } : null,
      min_station_dwell_s: Math.round(Number($(relay ? 'relay-dwell' : 'min-station-dwell').value) * 60),
      allow_cross_station: $('coverage-cross-station').checked,
      max_station_switches_per_satellite_day: $('max-station-switches').value.trim() === ''
        ? null
        : Number($('max-station-switches').value),
    });
    schedulePlan = result.plan;
    selectedCoverageSegment = null;
    scheduleStale = Boolean(result.stale);
    scheduleFrontier = result.frontier ?? [];
    scheduleFrontierIndex = 0;
    if (schedulePlan) syncScheduleRange(schedulePlan);
    applyPlanOptimizer(schedulePlan);
    renderMode();
    renderSchedule();
    const elapsed = ((performance.now() - generationStarted) / 1000).toFixed(1);
    window.SatOps.setStatus('schedule', 'saved', `${schedulePlan?.partial ? '已生成 · 部分满足' : '已生成'} · ${elapsed} 秒`);
  } catch (error) {
    errorNode.hidden = false;
    errorNode.textContent = error.message;
    window.SatOps.setStatus('schedule', 'error', '生成失败');
  } finally {
    scheduleGenerating = false;
    controls.forEach((el) => { el.disabled = false; });
    refreshForecast();
    button.disabled = false;
    button.innerHTML = original;
  }
}

$('window-date').value = $('schedule-date').value = beijing(Date.now()).slice(0, 10);
function refreshForecast(force = false) {
  return loadForecast(force, (version) => {
    if (schedulePlan?.weather_applied && version !== schedulePlan.weather.version) {
      scheduleStale = true;
      renderMode();
    }
  });
}
$('weather-update').addEventListener('click', () => refreshForecast(true));
$('weather-target').addEventListener('change', renderSchedule);
$('view-schedule').addEventListener('click', (event) => {
  const target = event.target.closest('[data-task]');
  if (target) showTask(schedulePlan, target.dataset.task);
});
$('schedule-weather').addEventListener('change', () => {
  renderMethodParams();
  renderMode();
  renderDetail();
  refreshForecast();
});
for (const id of ['nsga-population', 'nsga-generations', 'coverage-quality-enabled']) {
  $(id).addEventListener('input', renderMethodParams);
}
$('schedule-method').addEventListener('change', () => {
  renderMethodParams();
  renderMode();
});
$('schedule-frontier').addEventListener('change', (event) => {
  const index = Number(event.target.value);
  if (!Number.isInteger(index) || !scheduleFrontier[index]) return;
  scheduleFrontierIndex = index;
  schedulePlan = scheduleFrontier[index];
  applyPlanOptimizer(schedulePlan);
  renderMode();
  renderSchedule();
});
for (const id of ['weight-priority', 'weight-completion', 'weight-data', 'weight-station', 'weight-switch', 'schedule-epsilon']) {
  $(id).addEventListener('input', renderMode);
}
$('generate-schedule').addEventListener('click', generateSchedule);
switcher('schedule-tabs', renderScheduleTable);
switcher('schedule-view-switch', () => {
  scheduleView = choice('schedule-view-switch');
  renderSchedule();
});
$('schedule-color-mode').addEventListener('change', (event) => {
  scheduleColorMode = event.target.value;
  renderSchedule();
});
switcher('preview-mode', renderPreview);
switcher('preview-view', renderPreview);
switcher('replan-tabs', renderReplanTable);
for (const id of ['schedule-date', 'schedule-hours']) {
  $(id).addEventListener('change', () => {
    schedulePlan = null;
    scheduleStale = false;
    scheduleFrontier = [];
    scheduleFrontierIndex = 0;
    refreshForecast();
    renderMethodParams();
    renderMode();
    renderSchedule();
  });
}
$('schedule-station').addEventListener('change', renderSchedule);
$('schedule-chart').addEventListener('click', (event) => {
  const coverage = event.target.closest('[data-coverage]');
  if (coverage && schedulePlan?.schema_version === 2) {
    selectedCoverageSegment = Number(coverage.dataset.coverage);
    if (scheduleView === 'satellite') renderSchedule();
    else renderCoverageDetail();
    return;
  }
  const button = event.target.closest('[data-device]');
  if (!button) return;
  selectedId = button.dataset.device;
  showDevice();
});
$('event-kind').addEventListener('change', () => {
  $('event-parameter').value = '';
  renderEvent();
});
$('event-station').addEventListener('change', renderEvent);
$('event-start').addEventListener('input', () => {
  $('event-end').min = $('event-start').value;
});
$('event-form').addEventListener('submit', (event) => event.preventDefault());
$('event-form').addEventListener('reset', () => {
  $('event-end').removeAttribute('min');
  queueMicrotask(() => {
    renderEvent();
  });
});
$('event-input-mode').addEventListener('change', applyEventInputMode);
$('event-auto-fill-btn').addEventListener('click', autoDetectStrongWeather);
$('freeze-time').addEventListener('change', () => {
  if (!$('freeze-time').checkValidity()) return;
  actualTimeMs = Date.parse(utcFromLocalInput($('freeze-time').value));
  renderPreview();
  if (choice('replan-tabs') === 'tasks') renderReplanTable();
});
$('choose-parent-btn').addEventListener('click', () => openHistory('select'));
$('execute-replan-btn').addEventListener('click', () => executeReplan('local'));
$('add-event-btn').addEventListener('click', addCurrentEventToQueue);
$('execute-queue-btn').addEventListener('click', executeQueue);
$('event-queue-list').addEventListener('click', (event) => {
  const editButton = event.target.closest('[data-queue-edit]');
  if (editButton) {
    const item = eventQueue.find((row) => row.id === editButton.dataset.queueEdit);
    if (!item) return;
    fillEventForm(item.event);
    editingQueueId = item.id;
    renderEventQueue();
    window.SatOps.setStatus('replan', 'saved', '正在编辑事件');
    return;
  }
  const button = event.target.closest('[data-queue-remove]');
  if (!button) return;
  const removed = eventQueue.find((item) => item.id === button.dataset.queueRemove);
  if (removed) {
    for (const source of [removed.event, removed.source]) {
      const entry = weatherEventEntry(source);
      if (entry && !dismissedWeatherEvents.some((item) => weatherEventsOverlap(item, entry))) {
        dismissedWeatherEvents.push(entry);
      }
    }
    saveDismissedWeatherEvents();
  }
  eventQueue = eventQueue.filter((item) => item.id !== button.dataset.queueRemove);
  if (editingQueueId === button.dataset.queueRemove) resetEventEdit();
  saveEventQueue();
  renderEventQueue();
});
$('cancel-edit-btn').addEventListener('click', () => {
  resetEventEdit();
  renderEventQueue();
  window.SatOps.setStatus('replan', 'saved', '已取消修改');
});
$('replan-parent-clear').addEventListener('click', () => applyReplanParent(null));
$('replan-result').addEventListener('click', (event) => {
  if (event.target.closest('[data-expand-replan]')) {
    executeReplan(
      event.target.closest('[data-expand-replan]').dataset.expandReplan || 'all',
      lastReplanEvent,
    );
    return;
  }
  if (event.target.closest('[data-open-replan-schedule]')) {
    location.hash = '#/schedule';
  }
});
window.addEventListener('satops:history-replan', async (event) => {
  const planId = event.detail?.planId;
  if (!planId) return;
  await loadReplanParent(planId, true);
  if (location.hash.split('?')[0] !== '#/replan') {
    location.hash = '#/replan';
  }
});
renderMode();
renderMethodParams();
renderPreview();
renderReplanTable();
applyEventInputMode();
renderEventQueue();

function openPage({ detail, type }) {
  if (detail === 'windows') {
    const params = new URLSearchParams(location.hash.split('?')[1]);
    loadWindows(type === 'satops:open' ? params.get('satellite') : null);
  }
  if (detail === 'schedule') {
    setScheduleReadOnly(false);
    loadResources(detail);
  } else if (detail === 'replan') {
    loadResources(detail);
  }
}
document.addEventListener('satops:open', openPage);
document.addEventListener('satops:refresh', openPage);

window.addEventListener('satops:history-view', (event) => {
  showHistoryPlan(event.detail?.detail);
});
$('schedule-history-exit')?.addEventListener('click', exitHistoryView);
initHistory();
