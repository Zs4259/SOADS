(function () {
  'use strict';

  const API_BASE = '/api/v1';
  const BEIJING_OFFSET_MS = 8 * 60 * 60 * 1000;

  const state = {
    loaded: false,
    satellites: [],
    summary: null,
    plannedTasks: 0,
    updatedAt: null,
    selectedSatelliteId: null,
    editingSatelliteId: null,
    satelliteDailyPlans: [],
    search: '',
    saving: false,
  };

  const byId = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (character) => {
      switch (character) {
        case '&': return '&amp;';
        case '<': return '&lt;';
        case '>': return '&gt;';
        case '"': return '&quot;';
        case "'": return '&#039;';
        default: return character;
      }
    });
  }

  function setSync(mode, text) {
    window.SatOps.setStatus('task-plan', mode, text);
  }

  function showToast(message, tone = 'success') {
    const container = byId('toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast ${tone}`;
    toast.textContent = message;
    container.appendChild(toast);
    window.setTimeout(() => toast.remove(), 4200);
  }

  function showFormError(id, message) {
    const node = byId(id);
    if (!node) return;
    node.textContent = message;
    node.hidden = !message;
  }

  function hideFormError(id) {
    showFormError(id, '');
  }

  async function api(path, options = {}) {
    const response = await fetch(`${API_BASE}${path}`, {
      method: options.method || 'GET',
      cache: 'no-store',
      headers: {
        Accept: 'application/json',
        ...(options.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok) {
      let message = `请求失败（HTTP ${response.status}）`;
      const detail = payload && payload.detail;
      if (typeof detail === 'string') message = detail;
      else if (Array.isArray(detail)) {
        message = detail.map((item) => item.msg || '参数不合法').join('；');
      }
      throw new Error(message);
    }
    if ((options.method || 'GET') !== 'GET') {
      document.dispatchEvent(new Event('satops:changed'));
    }
    return payload;
  }

  function formatNumber(value, digits = 1) {
    const number = Number(value);
    return Number.isFinite(number) ? number.toFixed(digits) : '—';
  }

  function formatBeijingShort(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return value;
    return new Date(date.getTime() + BEIJING_OFFSET_MS)
      .toISOString()
      .slice(0, 16)
      .replace('T', ' ');
  }

  function formatDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    if (hours && minutes) return `${hours} 小时 ${minutes} 分钟`;
    if (hours) return `${hours} 小时`;
    return `${minutes} 分钟`;
  }

  function summaryCard(label, value, note, icon, accent) {
    return `
      <article class="summary-card accent-${accent}">
        <div class="summary-head">
          <span class="summary-label">${escapeHtml(label)}</span>
          <span class="summary-icon">${icon}</span>
        </div>
        <div class="summary-value">${escapeHtml(value)}</div>
        <div class="summary-note">${escapeHtml(note)}</div>
      </article>
    `;
  }

  const ICONS = {
    satellite:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M4.2 9.2a8 8 0 0 1 15.6 0"/><path d="M1.8 7a11 11 0 0 1 20.4 0"/><path d="M12 15v6"/><path d="M8 21h8"/></svg>',
    link:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 14.5 14.5 9.5"/><path d="M7.5 16.5 5.6 18.4a3.2 3.2 0 0 1-4.5-4.5l2.5-2.5"/><path d="m16.5 7.5 1.9-1.9a3.2 3.2 0 0 1 4.5 4.5l-2.5 2.5"/></svg>',
    signal:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M4 19a16 16 0 0 1 16 0"/><path d="M7.5 15a11 11 0 0 1 9 0"/><path d="M11 11a5 5 0 0 1 2 0"/><circle cx="12" cy="20" r="1"/></svg>',
    clock:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  };

  function renderSummary() {
    const grid = byId('planning-summary-grid');
    if (!grid) return;
    const summary = state.summary;
    if (!summary) {
      grid.innerHTML = '';
      return;
    }
    const enabledDemand = summary.enabled_daily_min_link_s;
    const totalDemand = summary.total_daily_min_link_s;
    grid.innerHTML = [
      summaryCard(
        '卫星总数',
        summary.satellite_count,
        `启用 ${summary.enabled_satellite_count}`,
        ICONS.satellite,
        'blue',
      ),
      summaryCard(
        '每日最低需求',
        formatDuration(totalDemand),
        `启用卫星合计 ${formatDuration(enabledDemand)}`,
        ICONS.clock,
        'cyan',
      ),
      summaryCard(
        '信号需求',
        summary.signal_requirement || '2 Ka + 1 S',
        '2 路 Ka + 1 路 S 同时有效才计入',
        ICONS.signal,
        'violet',
      ),
      summaryCard(
        '建链方式',
        '每日单段',
        '连续至少 4 小时，三路同时有效',
        ICONS.link,
        'green',
      ),
    ].join('');
  }

  function satelliteCard(satellite) {
    const selected = state.selectedSatelliteId === satellite.id;
    return `
      <article
        class="station-card satellite-card ${selected ? 'selected' : ''}"
        data-satellite-id="${escapeHtml(satellite.id)}"
        role="listitem"
        tabindex="0"
        aria-selected="${selected ? 'true' : 'false'}"
      >
        <div class="station-card-head">
          <div>
            <span class="station-code">${escapeHtml(satellite.code)}</span>
            <h3>${escapeHtml(satellite.name)}</h3>
          </div>
          <span class="badge ${satellite.enabled ? 'badge-success' : 'badge-muted'}">
            ${satellite.enabled ? '启用' : '停用'}
          </span>
        </div>
        <div class="station-card-meta">
          NORAD ${escapeHtml(satellite.norad_id)} · 周期 ${formatNumber(satellite.period_min, 2)} min
        </div>
        <div class="station-card-meta">
          TLE epoch ${formatBeijingShort(satellite.epoch_utc)} 北京时间
        </div>
        <div class="station-card-foot">
          <span class="badge badge-muted">每日最低 ${formatDuration(satellite.daily_min_link_s)}</span>
          ${satellite.daily_plans?.length
            ? `<span class="badge badge-ka">按日计划 ${satellite.daily_plans.length} 天</span>`
            : ''}
          <span class="badge badge-muted">建链 ${Number(satellite.link_setup_s || 0)} s · 拆链 ${Number(satellite.link_teardown_s || 0)} s</span>
          ${Number(satellite.high_elevation_min_duration_s) > 0
            ? `<span class="badge badge-ka">高仰角 ≥${formatNumber(satellite.high_elevation_min_deg, 1)}° 至少 ${formatDuration(satellite.high_elevation_min_duration_s)}</span>`
            : ''}
          <span class="badge badge-muted">Ka1 ${Number(satellite.link_priority?.ka1 || 2)} · Ka2 ${Number(satellite.link_priority?.ka2 || 2)} · S ${Number(satellite.link_priority?.s || 1)}</span>
          <button class="text-btn" type="button" data-action="edit-satellite">编辑卫星</button>
        </div>
      </article>
    `;
  }

  function renderSatelliteList() {
    const list = byId('satellite-list');
    if (!list) return;
    if (!state.satellites.length) {
      list.innerHTML = '<div class="empty-state">还没有卫星数据。</div>';
      return;
    }
    const card = `
      <article
        class="station-card satellite-card all-satellite-card ${state.selectedSatelliteId === null ? 'selected' : ''}"
        data-satellite-id="all"
        role="listitem"
        tabindex="0"
        aria-selected="${state.selectedSatelliteId === null ? 'true' : 'false'}"
      >
        <div class="station-card-head">
          <div>
            <span class="station-code">ALL</span>
            <h3>全部卫星</h3>
          </div>
          <span class="badge badge-ka">${state.satellites.length} 颗</span>
        </div>
        <div class="station-card-meta">显示所有卫星的每日建链需求</div>
        <div class="satellite-card-foot">
          <span class="badge badge-muted">${state.satellites.filter((item) => item.enabled).length} 颗启用</span>
        </div>
      </article>
    `;
    list.innerHTML = card + state.satellites.map(satelliteCard).join('');
  }

  function filteredSatellites() {
    const query = state.search.trim().toLowerCase();
    return state.satellites.filter((satellite) => {
      if (state.selectedSatelliteId && satellite.id !== state.selectedSatelliteId) return false;
      if (!query) return true;
      return [satellite.code, satellite.name, satellite.norad_id]
        .join(' ')
        .toLowerCase()
        .includes(query);
    });
  }

  function renderDemandTable() {
    const container = byId('satellite-demand-table');
    if (!container) return;
    const rows = filteredSatellites();
    if (!rows.length) {
      container.innerHTML = '<div class="empty-state">没有符合条件的卫星。</div>';
      return;
    }
    const body = rows.map((satellite) => `
      <tr data-satellite-id="${escapeHtml(satellite.id)}">
        <td><strong>${escapeHtml(satellite.code)}</strong><br><small>${escapeHtml(satellite.name)}</small></td>
        <td>${escapeHtml(satellite.norad_id)}</td>
        <td>${formatNumber(satellite.period_min, 2)} min</td>
        <td>${formatDuration(satellite.daily_min_link_s)}</td>
        <td>${Number(satellite.high_elevation_min_duration_s) > 0
          ? `≥${formatNumber(satellite.high_elevation_min_deg, 1)}°，${formatDuration(satellite.high_elevation_min_duration_s)}/日`
          : '未设置'}</td>
        <td><span class="badge ${satellite.enabled ? 'badge-success' : 'badge-muted'}">${satellite.enabled ? '启用' : '停用'}</span></td>
        <td><button class="text-btn" type="button" data-action="edit-satellite">编辑</button></td>
      </tr>
    `).join('');
    container.innerHTML = `
      <table class="satellite-demand-table">
        <thead>
          <tr><th>卫星</th><th>NORAD</th><th>周期</th><th>每日最低建链</th><th>高仰角时长</th><th>状态</th><th></th></tr>
        </thead>
        <tbody>${body}</tbody>
      </table>
    `;
  }

  function renderTaskPanelShell() {
    const panel = byId('task-panel-content');
    if (!panel) return;
    panel.innerHTML = `
      <div class="panel-heading">
        <div>
          <span class="eyebrow">每日建链需求</span>
          <h3>卫星建链配置</h3>
        </div>
        <span class="badge badge-muted">每日单段 · 至少 4 小时</span>
      </div>
      <div class="planning-toolbar">
        <label class="control">搜索卫星
          <input id="satellite-search" type="search" placeholder="编号 / 名称 / NORAD" value="${escapeHtml(state.search)}" />
        </label>
        <div class="batch-demand">
          <span>批量设置启用卫星每日最低建链</span>
          <input id="batch-demand-hours" type="number" min="4" max="24" step="1" value="4" aria-label="批量小时" />
          <span>小时</span>
          <input id="batch-demand-minutes" type="number" min="0" max="59" step="1" value="0" aria-label="批量分钟" />
          <span>分钟</span>
          <button id="apply-batch-demand" class="btn btn-primary" type="button">应用到全部启用卫星</button>
        </div>
      </div>
      <div class="planning-note">
        按北京时间自然日安排，每颗星每天一段。调度先满足每颗星的连续时长要求，再尽量延长总有效建链时长。
      </div>
      <div id="satellite-demand-table"></div>
    `;
    renderDemandTable();
  }

  function renderPlanningAll() {
    renderSummary();
    renderSatelliteList();
    renderTaskPanelShell();
  }

  function applyPlanningState(data) {
    state.satellites = data.satellites || [];
    state.summary = data.summary || null;
    state.plannedTasks = (data.tasks || []).length;
    state.updatedAt = data.updated_at || null;
    state.loaded = true;
    const timestamp = byId('planning-last-updated');
    if (timestamp) {
      timestamp.textContent = state.updatedAt
        ? `更新时间 ${formatBeijingShort(state.updatedAt)} 北京时间`
        : '—';
    }
    renderPlanningAll();
  }

  async function loadPlanningState() {
    setSync('saving', '加载卫星配置');
    try {
      const data = await api('/planning/state');
      applyPlanningState(data);
      setSync('saved', '已加载');
    } catch (error) {
      setSync('error', '加载失败');
      const list = byId('satellite-list');
      if (list) list.innerHTML = `<div class="empty-state">${escapeHtml(error.message)}</div>`;
    }
  }

  function setValue(id, value) {
    const node = byId(id);
    if (node) node.value = value;
  }

  function setChecked(id, value) {
    const node = byId(id);
    if (node) node.checked = Boolean(value);
  }

  function satelliteSummary(satellite) {
    const chips = [
      ['NORAD', satellite.norad_id],
      ['TLE epoch', `${formatBeijingShort(satellite.epoch_utc)} 北京时间`],
      ['倾角', `${formatNumber(satellite.inclination_deg, 3)}°`],
      ['周期', `${formatNumber(satellite.period_min, 2)} min`],
    ];
    if (satellite.daily_plans?.length) {
      chips.push(['每日计划', `${satellite.daily_plans.length} 天`]);
    }
    return chips.map(([label, value]) =>
      `<span class="chip">${label} <b>${escapeHtml(value)}</b></span>`).join('');
  }

  function splitDuration(seconds) {
    const total = Math.max(0, Number(seconds) || 0);
    return {
      hours: Math.floor(total / 3600),
      minutes: Math.floor((total % 3600) / 60),
    };
  }

  function dailyPlanFromApi(plan) {
    const daily = splitDuration(plan.daily_min_link_s);
    const high = splitDuration(plan.high_elevation_min_duration_s);
    return {
      date: plan.date || '',
      daily_hours: daily.hours,
      daily_minutes: daily.minutes,
      high_deg: Number(plan.high_elevation_min_deg || 30),
      high_hours: high.hours,
      high_minutes: high.minutes,
    };
  }

  function renderSatelliteDailyPlans() {
    const list = byId('satellite-daily-plan-list');
    if (!list) return;
    if (!state.satelliteDailyPlans.length) {
      list.innerHTML = '<span class="empty-state">暂无按日计划，全部日期使用上方默认值。</span>';
      return;
    }
    list.innerHTML = state.satelliteDailyPlans.map((plan, index) => `
      <div class="daily-plan-row" data-plan-index="${index}">
        <div class="field">
          <label>日期（北京）</label>
          <input type="date" data-plan-field="date" value="${escapeHtml(plan.date)}" required />
        </div>
        <div class="field">
          <label>最低建链（时）</label>
          <input type="number" min="4" max="24" step="1" data-plan-field="daily_hours" value="${Number(plan.daily_hours) || 0}" />
        </div>
        <div class="field">
          <label>分钟</label>
          <input type="number" min="0" max="59" step="1" data-plan-field="daily_minutes" value="${Number(plan.daily_minutes) || 0}" />
        </div>
        <div class="field">
          <label>高仰角门槛（°）</label>
          <input type="number" min="1" max="90" step="1" data-plan-field="high_deg" value="${Number(plan.high_deg) || 30}" />
        </div>
        <div class="field">
          <label>高仰角（时）</label>
          <input type="number" min="0" max="24" step="1" data-plan-field="high_hours" value="${Number(plan.high_hours) || 0}" />
        </div>
        <div class="field">
          <label>分钟</label>
          <input type="number" min="0" max="59" step="1" data-plan-field="high_minutes" value="${Number(plan.high_minutes) || 0}" />
        </div>
        <button class="text-btn daily-plan-remove" type="button" data-remove-daily-plan>移除</button>
      </div>
    `).join('');
  }

  function dailyPlanDefaults() {
    let daily = 14400;
    let high = 0;
    try {
      daily = readDailySeconds('satellite-daily-hours', 'satellite-daily-minutes');
    } catch (error) {
      // The main form may be temporarily invalid while the user is editing.
    }
    try {
      high = readDailySeconds(
        'satellite-high-el-hours',
        'satellite-high-el-minutes',
        '每日高仰角最低时长',
      );
    } catch (error) {
      // Use zero while the main form is invalid.
    }
    const dailyParts = splitDuration(daily);
    const highParts = splitDuration(Math.min(high, daily));
    return {
      date: '',
      daily_hours: Math.max(4, dailyParts.hours),
      daily_minutes: dailyParts.minutes,
      high_deg: Number(byId('satellite-high-el-deg')?.value) || 30,
      high_hours: highParts.hours,
      high_minutes: highParts.minutes,
    };
  }

  function handleDailyPlanInput(event) {
    const field = event.target.dataset.planField;
    if (!field) return;
    const row = event.target.closest('[data-plan-index]');
    if (!row) return;
    const plan = state.satelliteDailyPlans[Number(row.dataset.planIndex)];
    if (plan) plan[field] = event.target.value;
  }

  function readSatelliteDailyPlans() {
    const output = [];
    const seen = new Set();
    for (const plan of state.satelliteDailyPlans) {
      const date = String(plan.date || '').trim();
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) {
        throw new Error('每日计划必须填写完整日期（年-月-日）');
      }
      if (seen.has(date)) throw new Error(`每日计划日期重复：${date}`);
      seen.add(date);
      const readPart = (value, label, minimum, maximum) => {
        const number = Number(value);
        if (!Number.isInteger(number) || number < minimum || number > maximum) {
          throw new Error(`${date} 的${label}不合法`);
        }
        return number;
      };
      const dailyHours = readPart(plan.daily_hours, '最低建链小时', 4, 24);
      const dailyMinutes = readPart(plan.daily_minutes, '最低建链分钟', 0, 59);
      const highHours = readPart(plan.high_hours, '高仰角小时', 0, 24);
      const highMinutes = readPart(plan.high_minutes, '高仰角分钟', 0, 59);
      const highDeg = Number(plan.high_deg);
      if (!Number.isFinite(highDeg) || highDeg < 1 || highDeg > 90) {
        throw new Error(`${date} 的高仰角门槛不合法`);
      }
      const dailySeconds = dailyHours * 3600 + dailyMinutes * 60;
      const highSeconds = highHours * 3600 + highMinutes * 60;
      if (highSeconds > dailySeconds) {
        throw new Error(`${date} 的高仰角最低时长不能超过当日最低建链时长`);
      }
      output.push({
        date,
        daily_min_link_s: dailySeconds,
        high_elevation_min_deg: highDeg,
        high_elevation_min_duration_s: highSeconds,
      });
    }
    return output;
  }

  function openSatelliteDialog(satelliteId) {
    const satellite = state.satellites.find((item) => item.id === satelliteId);
    if (!satellite) {
      showToast('卫星不存在', 'error');
      return;
    }
    state.editingSatelliteId = satelliteId;
    const form = byId('satellite-form');
    if (!form) return;
    form.reset();
    hideFormError('satellite-form-error');
    byId('satellite-dialog-title').textContent = `编辑卫星 · ${satellite.code}`;
    byId('satellite-dialog-subtitle').textContent = satellite.name;
    setValue('satellite-code', satellite.code);
    setValue('satellite-name', satellite.name);
    setChecked('satellite-enabled', satellite.enabled);
    setValue('satellite-tle-name', satellite.tle_name);
    setValue('satellite-tle-line1', satellite.tle_line1);
    setValue('satellite-tle-line2', satellite.tle_line2);
    setValue('satellite-notes', satellite.notes || '');
    const total = Math.max(14400, Number(satellite.daily_min_link_s) || 0);
    setValue('satellite-daily-hours', Math.floor(total / 3600));
    setValue('satellite-daily-minutes', Math.floor((total % 3600) / 60));
    setValue('satellite-link-setup', satellite.link_setup_s ?? 0);
    setValue('satellite-link-teardown', satellite.link_teardown_s ?? 0);
    setValue('satellite-high-el-deg', Number(satellite.high_elevation_min_deg || 30));
    const highTotal = Math.max(0, Number(satellite.high_elevation_min_duration_s) || 0);
    setValue('satellite-high-el-hours', Math.floor(highTotal / 3600));
    setValue('satellite-high-el-minutes', Math.floor((highTotal % 3600) / 60));
    setValue('satellite-priority-ka1', Number(satellite.link_priority?.ka1 || 2));
    setValue('satellite-priority-ka2', Number(satellite.link_priority?.ka2 || 2));
    setValue('satellite-priority-s', Number(satellite.link_priority?.s || 1));
    state.satelliteDailyPlans = (satellite.daily_plans || []).map(dailyPlanFromApi);
    renderSatelliteDailyPlans();
    byId('satellite-tle-summary').innerHTML = satelliteSummary(satellite);
    const dialog = byId('satellite-dialog');
    if (dialog && !dialog.open) dialog.showModal();
  }

  function readDailySeconds(hoursId, minutesId, label = '每日最低建链时间') {
    const hours = Number(byId(hoursId)?.value);
    const minutes = Number(byId(minutesId)?.value);
    if (!Number.isFinite(hours) || !Number.isFinite(minutes)) {
      throw new Error(`${label}必须是数字`);
    }
    if (hours < 0 || minutes < 0 || minutes > 59) {
      throw new Error(`${label}：小时不小于 0，分钟应在 0–59`);
    }
    const seconds = Math.round(hours * 3600 + minutes * 60);
    if (['satellite-daily-hours', 'batch-demand-hours'].includes(hoursId) && seconds < 14400) {
      throw new Error('每日连续建链时间至少为 4 小时');
    }
    if (seconds > 86400) throw new Error(`${label}不能超过 24 小时`);
    return seconds;
  }

  async function saveSatellite(event) {
    event.preventDefault();
    if (state.saving) return;
    hideFormError('satellite-form-error');
    let payload;
    try {
      const dailySeconds = readDailySeconds('satellite-daily-hours', 'satellite-daily-minutes');
      const highElevationSeconds = readDailySeconds(
        'satellite-high-el-hours',
        'satellite-high-el-minutes',
        '每日高仰角最低时长',
      );
      if (highElevationSeconds > dailySeconds) {
        throw new Error('高仰角每日最低时长不能超过每日最低建链时长');
      }
      payload = {
        code: byId('satellite-code').value.trim().toUpperCase(),
        name: byId('satellite-name').value.trim(),
        tle_name: byId('satellite-tle-name').value.trim(),
        tle_line1: byId('satellite-tle-line1').value.trim(),
        tle_line2: byId('satellite-tle-line2').value.trim(),
        enabled: byId('satellite-enabled').checked,
        daily_min_link_s: dailySeconds,
        link_setup_s: Number(byId('satellite-link-setup').value),
        link_teardown_s: Number(byId('satellite-link-teardown').value),
        high_elevation_min_deg: Number(byId('satellite-high-el-deg').value),
        high_elevation_min_duration_s: highElevationSeconds,
        link_priority: {
          ka1: Number(byId('satellite-priority-ka1').value) || 2,
          ka2: Number(byId('satellite-priority-ka2').value) || 2,
          s: Number(byId('satellite-priority-s').value) || 1,
        },
        daily_plans: readSatelliteDailyPlans(),
        notes: byId('satellite-notes').value.trim(),
      };
    } catch (error) {
      showFormError('satellite-form-error', error.message);
      return;
    }
    state.saving = true;
    setSync('saving', '保存中');
    try {
      const response = await api(`/planning/satellites/${encodeURIComponent(state.editingSatelliteId)}`, {
        method: 'PUT',
        body: payload,
      });
      byId('satellite-dialog').close();
      applyPlanningState(response);
      setSync('saved', '已保存');
      showToast('卫星配置已保存');
    } catch (error) {
      setSync('error', '保存失败');
      showFormError('satellite-form-error', error.message);
    } finally {
      state.saving = false;
    }
  }

  async function applyBatchDemand() {
    if (state.saving) return;
    let seconds;
    try {
      seconds = readDailySeconds('batch-demand-hours', 'batch-demand-minutes');
    } catch (error) {
      showToast(error.message, 'error');
      return;
    }
    const enabled = state.satellites.filter((satellite) => satellite.enabled);
    if (!enabled.length) {
      showToast('没有启用的卫星', 'error');
      return;
    }
    state.saving = true;
    setSync('saving', '批量保存中');
    try {
      const response = await api('/planning/satellites/daily-link-demand', {
        method: 'PUT',
        body: {
          satellites: enabled.map((satellite) => ({
            satellite_id: satellite.id,
            daily_min_link_s: seconds,
          })),
        },
      });
      applyPlanningState(response);
      setSync('saved', '已保存');
      showToast(`已设置 ${enabled.length} 颗启用卫星`);
    } catch (error) {
      setSync('error', '保存失败');
      showToast(error.message, 'error');
    } finally {
      state.saving = false;
    }
  }

  function handleSatelliteClick(event) {
    const edit = event.target.closest('[data-action="edit-satellite"]');
    if (edit) {
      const row = edit.closest('[data-satellite-id]');
      if (row && row.dataset.satelliteId !== 'all') {
        openSatelliteDialog(row.dataset.satelliteId);
      }
      return;
    }
    const card = event.target.closest('[data-satellite-id]');
    if (!card) return;
    state.selectedSatelliteId = card.dataset.satelliteId === 'all' ? null : card.dataset.satelliteId;
    renderSatelliteList();
    renderDemandTable();
  }

  function handleSatelliteKeydown(event) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    if (event.target.closest('button')) return;
    const card = event.target.closest('[data-satellite-id]');
    if (!card) return;
    event.preventDefault();
    state.selectedSatelliteId = card.dataset.satelliteId === 'all' ? null : card.dataset.satelliteId;
    renderSatelliteList();
    renderDemandTable();
  }

  function wireDialogs() {
    for (const button of document.querySelectorAll('[data-close-dialog]')) {
      button.addEventListener('click', () => {
        const dialog = button.closest('dialog');
        if (dialog) dialog.close();
      });
    }
    for (const dialog of document.querySelectorAll('dialog')) {
      dialog.addEventListener('click', (event) => {
        if (event.target === dialog) dialog.close();
      });
    }
  }

  function initPlanning() {
    const list = byId('satellite-list');
    if (list) {
      list.addEventListener('click', handleSatelliteClick);
      list.addEventListener('keydown', handleSatelliteKeydown);
    }
    byId('satellite-add-day-plan')?.addEventListener('click', () => {
      state.satelliteDailyPlans.push(dailyPlanDefaults());
      renderSatelliteDailyPlans();
    });
    const dailyPlanList = byId('satellite-daily-plan-list');
    if (dailyPlanList) {
      dailyPlanList.addEventListener('input', handleDailyPlanInput);
      dailyPlanList.addEventListener('change', handleDailyPlanInput);
      dailyPlanList.addEventListener('click', (event) => {
        if (!event.target.closest('[data-remove-daily-plan]')) return;
        const row = event.target.closest('[data-plan-index]');
        if (!row) return;
        state.satelliteDailyPlans.splice(Number(row.dataset.planIndex), 1);
        renderSatelliteDailyPlans();
      });
    }
    byId('satellite-form')?.addEventListener('submit', saveSatellite);
    const panel = byId('task-panel-content');
    if (panel) {
      panel.addEventListener('click', (event) => {
        const edit = event.target.closest('[data-action="edit-satellite"]');
        if (edit) {
          const row = edit.closest('[data-satellite-id]');
          if (row) openSatelliteDialog(row.dataset.satelliteId);
        }
        if (event.target.closest('#apply-batch-demand')) applyBatchDemand();
      });
      panel.addEventListener('input', (event) => {
        if (event.target.id === 'satellite-search') {
          state.search = event.target.value;
          renderDemandTable();
        }
      });
    }
    wireDialogs();
    document.addEventListener('satops:open', (event) => {
      if (event.detail === 'task-plan' || !state.loaded) loadPlanningState();
    });
    document.addEventListener('satops:refresh', (event) => {
      if (event.detail === 'task-plan') loadPlanningState();
    });
    if (location.hash.split('?')[0] === '#/task-plan') {
      loadPlanningState();
    }
  }

  document.addEventListener('DOMContentLoaded', initPlanning);
})();
