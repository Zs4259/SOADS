import { $, beijing, esc, read } from './board.js';

const modeLabels = {
  geometry: '几何调度',
  weather: '气象感知',
};
const optimizerLabels = {
  lexicographic: '词典序',
  replan_stable: '稳定性词典序',
  weighted_sum: '加权求和',
  epsilon: 'ε 约束',
  pareto_scan: '帕累托扫描',
  nsga2: 'NSGA-II',
  nsga3: 'NSGA-III',
};
const typeLabels = { initial: '初始计划', replan: '动态重排' };

function duration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours && minutes) return `${hours}h ${minutes}m`;
  if (hours) return `${hours}h`;
  return `${minutes}m`;
}

function planSummary(plan) {
  if (plan.model === 'link_coverage') {
    const m = plan.metrics || {};
    return `达标 ${m.satisfied_days ?? 0}/${m.governed_days ?? 0} 卫星日 · `
      + `建链 ${duration(m.coverage_s)} · 缺口 ${duration(m.gap_s)}`;
  }
  return `已排 ${plan.metrics?.scheduled_tasks ?? 0}/${plan.metrics?.valid_tasks ?? 0} · `
    + `异常 ${plan.metrics?.error_tasks ?? 0} · 换站 ${plan.metrics?.switch_count ?? 0}`;
}


let historyMode = 'schedule';
let families = [];
let selectedPlanId = null;
let collapsed = new Set();

async function request(path, options = {}) {
  const response = await fetch('/api/v1' + path, {
    method: options.method || 'GET',
    cache: 'no-store',
    headers: {
      Accept: 'application/json',
      ...(options.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    },
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(typeof data?.detail === 'string' ? data.detail : '历史计划请求失败');
  }
  return data;
}

function selectedPlan() {
  for (const family of families) {
    const found = family.plans.find((plan) => plan.id === selectedPlanId);
    if (found) return { ...found, familyName: family.name };
  }
  return null;
}

function filters() {
  const params = new URLSearchParams();
  const values = {
    q: $('history-query').value.trim(),
    date_from: $('history-date-from').value,
    date_to: $('history-date-to').value,
    mode: $('history-mode-filter').value,
    optimizer: $('history-optimizer-filter').value,
    plan_type: $('history-type-filter').value,
  };
  for (const [key, value] of Object.entries(values)) {
    if (value) params.set(key, value);
  }
  const encoded = params.toString();
  return encoded ? `?${encoded}` : '';
}

function updateFooter() {
  const plan = selectedPlan();
  const text = $('history-selected-text');
  const load = $('history-load-btn');
  const replan = $('history-replan-btn');
  if (!text || !load || !replan) return;
  text.textContent = plan
    ? `已选择：${plan.familyName} · V${plan.version} ${plan.name}`
    : '未选择计划';
  load.disabled = !plan;
  load.textContent = historyMode === 'select' ? '选择为原计划' : '载入计划';
  replan.hidden = historyMode === 'select';
  replan.disabled = !plan;
}

function renderList() {
  const list = $('history-list');
  const summary = $('history-summary');
  if (!list) return;
  const total = families.reduce((sum, family) => sum + family.plans.length, 0);
  if (summary) {
    summary.textContent = families.length
      ? `共 ${families.length} 个计划组，${total} 个历史版本`
      : '暂无历史计划';
  }
  if (!families.length) {
    list.innerHTML = '<div class="history-empty">还没有历史计划。生成一次调度计划后会自动保存。</div>';
    updateFooter();
    return;
  }
  list.innerHTML = `<div class="history-columns">
    <span></span><span>计划名称</span><span>调度模式</span><span>优化算法</span><span>调度结果</span><span>操作</span>
  </div>` + families.map((family) => {
    const open = !collapsed.has(family.id);
    const latest = family.plans[family.plans.length - 1];
    const familyActions = historyMode === 'select'
      ? `<button class="text-btn" type="button" data-family-choose="${esc(latest.id)}">选择</button>`
      : `<button class="text-btn" type="button" data-family-view="${esc(latest.id)}">查看</button>
         <button class="text-btn" type="button" data-family-replan="${esc(latest.id)}">重排</button>`;
    const plans = open ? family.plans.map((plan) => {
      const selected = plan.id === selectedPlanId;
      const actions = historyMode === 'select'
        ? `<button class="text-btn" type="button" data-plan-choose="${esc(plan.id)}">选择</button>`
        : `<button class="text-btn" type="button" data-plan-view="${esc(plan.id)}">查看</button>
           <button class="text-btn" type="button" data-plan-replan="${esc(plan.id)}">重排</button>`;
      return `
        <div class="history-plan-row ${selected ? 'selected' : ''}" data-plan-row="${esc(plan.id)}">
          <span class="history-version">V${plan.version}</span>
          <span>
            <span class="history-plan-name">${esc(plan.name)}</span>
            <span class="history-plan-meta">${plan.created_at_utc ? beijing(Date.parse(plan.created_at_utc)) : '—'} · ${esc(typeLabels[plan.plan_type] || plan.plan_type)}</span>
          </span>
          <span><span class="history-badge ${plan.mode === 'weather' ? 'weather' : ''}">${esc(modeLabels[plan.mode] || plan.mode)}</span></span>
          <span>${esc(optimizerLabels[plan.optimizer] || plan.optimizer)}</span>
          <span class="history-plan-meta">${esc(planSummary(plan))}</span>
          <span class="row-actions">${actions}
            <button class="text-btn" type="button" data-plan-rename="${esc(plan.id)}">重命名</button>
            <button class="text-btn danger" type="button" data-plan-delete="${esc(plan.id)}">删除</button>
          </span>
        </div>`;
    }).join('') : '';
    return `
      <section class="history-family">
        <header class="history-family-head">
          <button class="history-family-toggle" type="button" data-family-toggle="${esc(family.id)}"
            aria-label="${open ? '收起' : '展开'}">${open ? '▾' : '▸'}</button>
          <strong>${esc(family.name)}</strong>
          <span class="history-family-meta">${family.plans.length} 个版本 · 最新 V${family.latest_version} · ${latest.mode === 'weather' ? '气象感知' : '几何调度'} · ${optimizerLabels[latest.optimizer] || latest.optimizer} · ${esc(planSummary(latest))}</span>
          <span class="row-actions">
            ${familyActions}
            <button class="text-btn" type="button" data-family-rename="${esc(family.id)}">重命名</button>
            <button class="text-btn danger" type="button" data-family-delete="${esc(family.id)}">删除组</button>
          </span>
        </header>
        ${open ? `<div class="history-plans">${plans}</div>` : ''}
      </section>`;
  }).join('');
  updateFooter();
}

async function loadHistory() {
  try {
    const data = await read('/schedule/history' + filters());
    families = data.families || [];
    if (selectedPlanId && !families.some((family) =>
      family.plans.some((plan) => plan.id === selectedPlanId))) {
      selectedPlanId = null;
    }
    renderList();
  } catch (error) {
    $('history-list').innerHTML = `<div class="history-empty">${esc(error.message)}</div>`;
    updateFooter();
  }
}

function closeHistory() {
  $('history-dialog')?.close();
}

async function viewPlan(planId, load = false) {
  const detail = await request(`/schedule/history/${encodeURIComponent(planId)}`);
  let loaded = false;
  if (load) {
    await request(`/schedule/history/${encodeURIComponent(planId)}/load`, {
      method: 'POST',
      body: {},
    });
    loaded = true;
  }
  window.dispatchEvent(new CustomEvent('satops:history-view', {
    detail: { planId, detail, loaded },
  }));
  closeHistory();
}

async function choosePlan(planId) {
  if (historyMode === 'select') {
    window.dispatchEvent(new CustomEvent('satops:history-replan', {
      detail: { planId },
    }));
  } else {
    await viewPlan(planId, false);
  }
  closeHistory();
}

async function replanPlan(planId) {
  window.dispatchEvent(new CustomEvent('satops:history-replan', {
    detail: { planId },
  }));
  closeHistory();
}

async function renamePlan(planId) {
  const existing = selectedPlan()?.id === planId ? selectedPlan() : null;
  const current = existing?.name
    || families.flatMap((family) => family.plans).find((plan) => plan.id === planId)?.name
    || '';
  const name = window.prompt('输入新的计划版本名称', current);
  if (!name || name.trim() === current.trim()) return;
  try {
    await request(`/schedule/history/${encodeURIComponent(planId)}`, {
      method: 'PATCH',
      body: { name: name.trim() },
    });
    await loadHistory();
  } catch (error) {
    window.alert(error.message);
  }
}

async function renameFamily(familyId) {
  const family = families.find((item) => item.id === familyId);
  if (!family) return;
  const name = window.prompt('输入新的计划组名称', family.name);
  if (!name || name.trim() === family.name) return;
  try {
    await request(`/schedule/history/families/${encodeURIComponent(familyId)}`, {
      method: 'PATCH',
      body: { name: name.trim() },
    });
    await loadHistory();
  } catch (error) {
    window.alert(error.message);
  }
}

async function deletePlan(planId) {
  const plan = families.flatMap((family) => family.plans).find((item) => item.id === planId);
  if (!plan) return;
  if (!window.confirm(`确认删除「V${plan.version} ${plan.name}」？\n如果它还有后续版本，将一并删除后续版本。`)) return;
  try {
    await request(`/schedule/history/${encodeURIComponent(planId)}?cascade=true`, {
      method: 'DELETE',
    });
    await loadHistory();
  } catch (error) {
    window.alert(error.message);
  }
}

async function deleteFamily(familyId) {
  const family = families.find((item) => item.id === familyId);
  if (!family) return;
  if (!window.confirm(`确认删除整个计划组「${family.name}」及其全部版本？`)) return;
  try {
    await request(`/schedule/history/families/${encodeURIComponent(familyId)}`, {
      method: 'DELETE',
    });
    await loadHistory();
  } catch (error) {
    window.alert(error.message);
  }
}

export function openHistory(mode = 'schedule') {
  historyMode = mode;
  selectedPlanId = null;
  updateFooter();
  renderList();
  $('history-dialog')?.showModal();
  loadHistory();
}

let initialized = false;

export function initHistory() {
  if (initialized) return;
  initialized = true;
  $('history-btn')?.addEventListener('click', () => openHistory('schedule'));
  $('history-search-btn')?.addEventListener('click', loadHistory);
  $('history-reset-btn')?.addEventListener('click', () => {
    for (const id of ['history-query', 'history-date-from', 'history-date-to', 'history-mode-filter', 'history-optimizer-filter', 'history-type-filter']) {
      const node = $(id);
      if (node) node.value = '';
    }
    loadHistory();
  });
  $('history-query')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') loadHistory();
  });
  $('history-load-btn')?.addEventListener('click', () => {
    if (!selectedPlanId) return;
    if (historyMode === 'select') choosePlan(selectedPlanId);
    else viewPlan(selectedPlanId, true);
  });
  $('history-replan-btn')?.addEventListener('click', () => {
    if (selectedPlanId) replanPlan(selectedPlanId);
  });
  $('history-list')?.addEventListener('click', (event) => {
    const target = event.target;
    const button = target.closest('button[data-plan-view], button[data-plan-replan], button[data-plan-choose], button[data-plan-rename], button[data-plan-delete], button[data-family-toggle], button[data-family-view], button[data-family-replan], button[data-family-choose], button[data-family-rename], button[data-family-delete]');
    if (button) {
      event.stopPropagation();
      if (button.dataset.planView) return void viewPlan(button.dataset.planView);
      if (button.dataset.planReplan) return void replanPlan(button.dataset.planReplan);
      if (button.dataset.planChoose) return void choosePlan(button.dataset.planChoose);
      if (button.dataset.planRename) return void renamePlan(button.dataset.planRename);
      if (button.dataset.planDelete) return void deletePlan(button.dataset.planDelete);
      if (button.dataset.familyView) return void viewPlan(button.dataset.familyView);
      if (button.dataset.familyReplan) return void replanPlan(button.dataset.familyReplan);
      if (button.dataset.familyChoose) return void choosePlan(button.dataset.familyChoose);
      if (button.dataset.familyToggle) {
        const id = button.dataset.familyToggle;
        if (collapsed.has(id)) collapsed.delete(id);
        else collapsed.add(id);
        renderList();
        return;
      }
      if (button.dataset.familyRename) return void renameFamily(button.dataset.familyRename);
      if (button.dataset.familyDelete) return void deleteFamily(button.dataset.familyDelete);
    }
    const row = target.closest('[data-plan-row]');
    if (row) {
      selectedPlanId = row.dataset.planRow;
      renderList();
    }
  });
}
