(function () {
  'use strict';

  const API_BASE = '/api/v1';

  const state = {
    data: null,
    selectedStationId: null,
    editingStationId: null,
    editingAntennaId: null,
    saving: false,
  };

  const OUTAGE_KIND_LABELS = {
    planned_maintenance: '计划维护',
    fault: '设备故障',
    calibration: '校准',
    station_outage: '站级故障',
  };

  const ROLE_LABELS = {
    data: '数传',
    ttc: '测控',
    both: '数传 + 测控',
  };

  const BAND_META = {
    KA: { label: 'Ka', badge: 'badge-ka' },
    S: { label: 'S', badge: 'badge-s' },
    KAS: { label: 'Ka + S', badge: 'badge-dual' },
  };

  const ICONS = {
    station:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 21h16"/><path d="M6 21V8l6-4 6 4v13"/><path d="M9 21v-5h6v5"/></svg>',
    antenna:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21V9"/><path d="M5 5l7 3 7-3"/><path d="M7 18a5 5 0 0 1 10 0"/></svg>',
    ka:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="7"/><path d="M5 12h14"/><path d="M12 5c3 3 3 11 0 14"/><path d="M12 5c-3 3-3 11 0 14"/></svg>',
    s:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19a10 10 0 0 1 16 0"/><path d="M7 19a6 6 0 0 1 10 0"/><circle cx="12" cy="19" r="1"/></svg>',
    dual:
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="5" width="7" height="14" rx="1.5"/><rect x="13" y="5" width="7" height="14" rx="1.5"/><path d="M8 9h1M16 9h1"/></svg>',
  };

  const byId = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (character) => {
      switch (character) {
        case '&':
          return '&amp;';
        case '<':
          return '&lt;';
        case '>':
          return '&gt;';
        case '"':
          return '&quot;';
        case "'":
          return '&#039;';
        default:
          return character;
      }
    });
  }

  function splitList(value) {
    return String(value || '')
      .split(/[,，]/)
      .map((item) => item.trim())
      .filter(Boolean);
  }

  function formatNumber(value, digits = 1) {
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return '—';
    }
    return number.toFixed(digits);
  }

  function formatCompact(value, digits = 1) {
    if (value === null || value === undefined || value === '') {
      return '—';
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return '—';
    }
    return Number.isInteger(number) ? String(number) : number.toFixed(digits);
  }

  const BEIJING_OFFSET_MS = 8 * 60 * 60 * 1000;

  function formatBeijingDisplay(value) {
    if (!value) {
      return '—';
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
      return value;
    }
    const beijing = new Date(date.getTime() + BEIJING_OFFSET_MS);
    return `${beijing.toISOString().slice(0, 16).replace('T', ' ')} 北京时间`;
  }

  function toBeijingInput(value) {
    if (!value) {
      return '';
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
      return '';
    }
    return new Date(date.getTime() + BEIJING_OFFSET_MS).toISOString().slice(0, 16);
  }

  function fromBeijingInput(value) {
    if (!value) {
      throw new Error('请填写完整的北京时间');
    }
    const date = new Date(`${value}:00+08:00`);
    if (Number.isNaN(date.getTime())) {
      throw new Error(`时间格式不正确：${value}`);
    }
    return date.toISOString().replace('.000Z', 'Z');
  }

  function setSync(mode, text) {
    window.SatOps.setStatus('resources', mode, text);
  }

  function showToast(message, tone = 'success') {
    const container = byId('toast-container');
    if (!container) {
      return;
    }
    const toast = document.createElement('div');
    toast.className = `toast ${tone}`;
    toast.textContent = message;
    container.appendChild(toast);
    window.setTimeout(() => {
      toast.remove();
    }, 4200);
  }

  function showFormError(id, message) {
    const node = byId(id);
    if (!node) {
      return;
    }
    node.textContent = message;
    node.hidden = !message;
  }

  function hideFormError(id) {
    showFormError(id, '');
  }

  async function api(path, options = {}) {
    const requestOptions = {
      method: options.method || 'GET',
      headers: {
        Accept: 'application/json',
        ...(options.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      },
    };
    if (options.body !== undefined) {
      requestOptions.body = JSON.stringify(options.body);
    }

    let response;
    try {
      response = await fetch(`${API_BASE}${path}`, requestOptions);
    } catch (error) {
      throw new Error('无法连接后端服务。请确认 uvicorn 已启动。');
    }

    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = null;
    }

    if (!response.ok) {
      let message = `请求失败（HTTP ${response.status}）`;
      const detail = payload && payload.detail;
      if (typeof detail === 'string') {
        message = detail;
      } else if (Array.isArray(detail)) {
        message = detail
          .map((item) => {
            const parts = Array.isArray(item.loc) ? item.loc : [];
            const location = parts
              .filter((part) => part !== 'body')
              .join('.');
            return `${location ? `${location}：` : ''}${item.msg || '参数不合法'}`;
          })
          .join('\n');
      }
      throw new Error(message);
    }
    if (requestOptions.method !== 'GET') document.dispatchEvent(new Event('satops:changed'));
    return payload;
  }

  function setSelectedStation(id) {
    if (id && state.data && state.data.stations.some((station) => station.id === id)) {
      state.selectedStationId = id;
    }
  }

  function applyState(data, preferredStationId = null) {
    state.data = data;
    const stationIds = new Set(data.stations.map((station) => station.id));
    if (preferredStationId && stationIds.has(preferredStationId)) {
      state.selectedStationId = preferredStationId;
    } else if (!state.selectedStationId || !stationIds.has(state.selectedStationId)) {
      state.selectedStationId = data.stations[0] ? data.stations[0].id : null;
    }
    renderAll();
    const lastUpdated = byId('last-updated');
    if (lastUpdated) {
      lastUpdated.textContent = `最近保存：${formatBeijingDisplay(data.updated_at)}`;
    }
  }

  function renderAll() {
    renderSummary();
    renderStationList();
    renderDetail();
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

  function renderSummary() {
    const grid = byId('summary-grid');
    if (!grid) {
      return;
    }
    if (!state.data) {
      grid.innerHTML = '';
      return;
    }
    const summary = state.data.summary;
    const kaOnly = state.data.antennas.filter((antenna) => antenna.band_mode === 'KA').length;
    const sOnly = state.data.antennas.filter((antenna) => antenna.band_mode === 'S').length;
    grid.innerHTML = [
      summaryCard(
        '站点',
        summary.station_count,
        `启用 ${summary.enabled_station_count}`,
        ICONS.station,
        'blue',
      ),
      summaryCard(
        '物理天线',
        summary.antenna_count,
        `启用 ${summary.enabled_antenna_count}`,
        ICONS.antenna,
        'amber',
      ),
      summaryCard(
        'Ka 频段能力',
        summary.ka_capable_count,
        `纯 Ka ${kaOnly} · 含 Ka+S`,
        ICONS.ka,
        'cyan',
      ),
      summaryCard(
        'S 频段能力',
        summary.s_capable_count,
        `纯 S ${sOnly} · 含 Ka+S`,
        ICONS.s,
        'green',
      ),
      summaryCard(
        'Ka+S 双频天线',
        summary.dual_band_count,
        '同一指向同时收 Ka / S',
        ICONS.dual,
        'violet',
      ),
    ].join('');
  }

  function renderStationList() {
    const list = byId('station-list');
    if (!list || !state.data) {
      return;
    }
    if (state.data.stations.length === 0) {
      list.innerHTML = `
        <div class="empty-state">
          <div class="empty-mark">+</div>
          <strong>还没有站点</strong>
          <span>点击右上角“新增站点”开始配置。</span>
        </div>
      `;
      return;
    }

    const antennasByStation = new Map();
    for (const antenna of state.data.antennas) {
      if (!antennasByStation.has(antenna.station_id)) {
        antennasByStation.set(antenna.station_id, []);
      }
      antennasByStation.get(antenna.station_id).push(antenna);
    }

    list.innerHTML = state.data.stations
      .map((station) => {
        const antennas = antennasByStation.get(station.id) || [];
        const kaCount = antennas.filter(
          (antenna) => antenna.band_mode === 'KA' || antenna.band_mode === 'KAS',
        ).length;
        const sCount = antennas.filter(
          (antenna) => antenna.band_mode === 'S' || antenna.band_mode === 'KAS',
        ).length;
        const selected = station.id === state.selectedStationId;
        return `
          <article
            class="station-card ${selected ? 'selected' : ''}"
            data-station-id="${escapeHtml(station.id)}"
            role="listitem"
            tabindex="0"
            aria-selected="${selected ? 'true' : 'false'}"
          >
            <div class="station-card-head">
              <div>
                <span class="station-code">${escapeHtml(station.code)}</span>
                <h3>${escapeHtml(station.name)}</h3>
              </div>
              <span class="badge ${station.enabled ? 'badge-success' : 'badge-muted'}">
                ${station.enabled ? '启用' : '停用'}
              </span>
            </div>
            <div class="station-card-meta">
              ${formatNumber(station.lat_deg, 4)}° · ${formatNumber(station.lon_deg, 4)}° · ${formatNumber(
                station.altitude_m,
                0,
              )} m
            </div>
            <div class="station-card-stats">
              <span><b>${antennas.length}</b> 物理</span>
              <span><b>${kaCount}</b> Ka</span>
              <span><b>${sCount}</b> S</span>
            </div>
            <div class="station-card-actions">
              <button class="text-btn" type="button" data-action="report-maintenance"
                data-target-type="station" data-target-id="${escapeHtml(station.id)}">报维护</button>
              <button class="text-btn" type="button" data-action="edit-station">编辑</button>
              <button class="text-btn danger" type="button" data-action="delete-station">删除</button>
            </div>
          </article>
        `;
      })
      .join('');
  }

  function modeBadge(antenna) {
    const meta = BAND_META[antenna.band_mode] || { label: antenna.band_mode, badge: 'badge-muted' };
    return `<span class="badge ${meta.badge}" title="${
      antenna.band_mode === 'KAS' ? '同一指向可同时接收 Ka 和 S' : ''
    }">${escapeHtml(meta.label)}</span>`;
  }

  function roleLines(antenna) {
    const lines = [];
    if (antenna.ka) {
      lines.push(`Ka ${ROLE_LABELS[antenna.ka.role] || antenna.ka.role}`);
    }
    if (antenna.s) {
      lines.push(`S ${ROLE_LABELS[antenna.s.role] || antenna.s.role}`);
    }
    return lines.length
      ? lines.map((line) => `<span class="role-line">${escapeHtml(line)}</span>`).join('')
      : '<span class="muted">—</span>';
  }

  function rateLines(antenna) {
    const lines = [];
    if (antenna.ka) {
      lines.push(`Ka ${formatCompact(antenna.ka.max_data_rate_mbps)} Mbps`);
    }
    if (antenna.s && Number(antenna.s.max_data_rate_mbps) > 0) {
      lines.push(`S ${formatCompact(antenna.s.max_data_rate_mbps)} Mbps`);
    }
    return lines.length ? lines.join('<br />') : '—';
  }

  function elevationLines(antenna) {
    const lines = [];
    if (antenna.ka) {
      lines.push(`Ka ${formatCompact(antenna.ka.min_elevation_deg)}°`);
    }
    if (antenna.s) {
      lines.push(`S ${formatCompact(antenna.s.min_elevation_deg)}°`);
    }
    return lines.length ? lines.join('<br />') : '—';
  }

  function rainLimitCell(antenna) {
    if (!antenna.ka) {
      return '<span class="muted">—</span>';
    }
    const limit = Number(antenna.ka.clear_sky_margin_db) - Number(antenna.ka.min_remaining_margin_db);
    return `
      <span class="capability-lines">
        余量 ${formatNumber(antenna.ka.clear_sky_margin_db, 1)} dB
        <small>雨衰上限 ${formatNumber(limit, 1)} dB</small>
      </span>
    `;
  }

  function protectionCell(antenna) {
    return `
      <span class="capability-lines">
        换星 ${formatCompact(antenna.prep_time_s)} s
        <small>阵风 ${formatNumber(antenna.gust_stow_ms, 1)} m/s</small>
      </span>
    `;
  }

  function antennaStatusCell(antenna, station) {
    const badges = [];
    badges.push(
      antenna.enabled
        ? '<span class="badge badge-success">启用</span>'
        : '<span class="badge badge-muted">停用</span>',
    );
    if (!station.enabled) {
      badges.push('<span class="badge badge-warning">站点停用</span>');
    }
    if (antenna.unavailable_intervals.length > 0) {
      badges.push(
        `<span class="row-outages">不可用 ${antenna.unavailable_intervals.length} 段</span>`,
      );
    }
    return badges.join('<div style="height:4px"></div>');
  }

  function tagsMarkup(tags) {
    if (!tags || tags.length === 0) {
      return '<span class="muted">—</span>';
    }
    return `<span class="tag-list">${tags
      .map((tag) => `<span class="tag">${escapeHtml(tag)}</span>`)
      .join('')}</span>`;
  }

  function renderAntennaTable(antennas, station) {
    if (antennas.length === 0) {
      return '<div class="empty-inline">该站点还没有天线。使用右上角“新增天线”添加。</div>';
    }
    const rows = antennas
      .map(
        (antenna) => `
          <tr>
            <td>
              <span class="antenna-ident">
                <span class="antenna-code">${escapeHtml(antenna.code)}</span>
                <span class="antenna-name">${escapeHtml(antenna.name)}</span>
              </span>
            </td>
            <td>
              ${modeBadge(antenna)}
              ${roleLines(antenna)}
            </td>
            <td>${rateLines(antenna)}</td>
            <td>${elevationLines(antenna)}</td>
            <td>${rainLimitCell(antenna)}</td>
            <td>${protectionCell(antenna)}</td>
            <td>${antennaStatusCell(antenna, station)}</td>
            <td>
              <div class="row-actions">
                <button class="icon-text-btn" type="button" data-action="report-maintenance"
                  data-target-type="antenna" data-target-id="${escapeHtml(antenna.id)}">报维护</button>
                <button class="icon-text-btn" type="button" data-action="edit-antenna" data-antenna-id="${escapeHtml(
                  antenna.id,
                )}">编辑</button>
                <button class="icon-text-btn danger" type="button" data-action="delete-antenna" data-antenna-id="${escapeHtml(
                  antenna.id,
                )}">删除</button>
              </div>
            </td>
          </tr>
        `,
      )
      .join('');
    return `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>天线</th>
              <th>频段 / 角色</th>
              <th>数传速率</th>
              <th>最低仰角</th>
              <th>链路余量</th>
              <th>跟踪 / 风保护</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  function renderDetail() {
    const panel = byId('detail-panel');
    if (!panel || !state.data) {
      return;
    }
    if (!state.selectedStationId) {
      panel.innerHTML = `
        <div class="empty-state">
          <div class="empty-mark">⌖</div>
          <strong>请选择一个站点</strong>
          <span>从左侧站网列表选择站点，查看并配置其天线。</span>
        </div>
      `;
      return;
    }

    const station = state.data.stations.find((item) => item.id === state.selectedStationId);
    if (!station) {
      panel.innerHTML = '<div class="empty-state">站点不存在，请刷新数据。</div>';
      return;
    }
    const antennas = state.data.antennas
      .filter((antenna) => antenna.station_id === station.id)
      .sort((left, right) => {
        const order = { KA: 0, S: 1, KAS: 2 };
        const modeOrder = (order[left.band_mode] ?? 9) - (order[right.band_mode] ?? 9);
        return modeOrder || left.code.localeCompare(right.code);
      });
    const kaCount = antennas.filter(
      (antenna) => antenna.band_mode === 'KA' || antenna.band_mode === 'KAS',
    ).length;
    const sCount = antennas.filter(
      (antenna) => antenna.band_mode === 'S' || antenna.band_mode === 'KAS',
    ).length;
    const dualCount = antennas.filter((antenna) => antenna.band_mode === 'KAS').length;
    const enabledCount = antennas.filter((antenna) => antenna.enabled).length;

    const chips = [
      ['物理天线', antennas.length],
      ['Ka 能力', kaCount],
      ['S 能力', sCount],
      ['Ka+S 双频', dualCount],
      ['启用', `${enabledCount}/${antennas.length}`],
    ]
      .map(
        ([label, value]) =>
          `<span class="chip">${escapeHtml(label)} <b>${escapeHtml(value)}</b></span>`,
      )
      .join('');

    const infoItems = [
      [
        '站址坐标',
        `${formatNumber(station.lat_deg, 6)}, ${formatNumber(station.lon_deg, 6)}`,
        true,
      ],
      ['海拔', `${formatNumber(station.altitude_m, 1)} m`, false],
      ['时区（仅展示）', station.timezone || '—', false],
      ['方位遮蔽', `${station.horizon_mask.length} 个点`, false],
      ['站级不可用区间', `${station.outage_intervals.length} 段`, false],
      ['标签', tagsMarkup(station.tags), false],
    ]
      .map(
        ([label, value, mono]) => `
          <div class="info-item">
            <span class="info-label">${escapeHtml(label)}</span>
            <span class="info-value${mono ? ' mono' : ''}">${
              label === '标签' ? value : escapeHtml(value)
            }</span>
          </div>
        `,
      )
      .join('');

    panel.innerHTML = `
      <div class="detail-inner">
        <div class="detail-header">
          <div>
            <div class="detail-title">
              <span class="eyebrow">当前站点</span>
              <h2>${escapeHtml(station.name)}</h2>
              <span class="detail-code">${escapeHtml(station.code)}</span>
              <span class="badge ${station.enabled ? 'badge-success' : 'badge-muted'}">
                ${station.enabled ? '启用' : '停用'}
              </span>
            </div>
            <p class="detail-meta">
              ${escapeHtml(station.notes || '暂无备注。')}
            </p>
          </div>
          <div class="detail-actions">
            <button class="btn btn-ghost btn-sm" type="button" data-action="report-maintenance"
              data-target-type="station" data-target-id="${escapeHtml(station.id)}">
              报维护
            </button>
            <button class="btn btn-ghost btn-sm" type="button" data-action="edit-station">
              编辑站点
            </button>
            <button class="btn btn-primary btn-sm" type="button" data-action="add-antenna">
              <span class="btn-plus">+</span>
              新增天线
            </button>
          </div>
        </div>

        <div class="station-chip-row">${chips}</div>
        <div class="info-grid">${infoItems}</div>

        <div class="detail-section-head">
          <div>
            <h3>天线资源</h3>
            <p>同一站点的天线能力可以不同；调度以天线为单位。</p>
          </div>
        </div>
        ${renderAntennaTable(antennas, station)}
      </div>
    `;
  }

  // ---------------------------------------------------------------------------
  // Dialogs and dynamic rows
  // ---------------------------------------------------------------------------

  function clearDynamicRowFocus() {
    // Kept as a hook for future keyboard navigation. The native dialog handles focus.
  }

  function addHorizonRow(point = {}) {
    const container = byId('station-horizon-list');
    if (!container) {
      return;
    }
    const row = document.createElement('div');
    row.className = 'dynamic-row horizon-row';
    row.innerHTML = `
      <input type="number" data-field="azimuth" min="0" max="360" step="0.1"
        placeholder="方位角 deg" aria-label="方位角" value="${escapeHtml(
          point.azimuth_deg ?? '',
        )}" />
      <input type="number" data-field="minElevation" min="0" max="90" step="0.1"
        placeholder="最低仰角 deg" aria-label="最低仰角" value="${escapeHtml(
          point.min_elevation_deg ?? '',
        )}" />
      <button class="row-remove" type="button" aria-label="删除遮蔽点">×</button>
    `;
    container.appendChild(row);
    clearDynamicRowFocus();
  }

  function addRateRow(point = {}) {
    const container = byId('ka-rate-profile-list');
    if (!container) {
      return;
    }
    const row = document.createElement('div');
    row.className = 'dynamic-row rate-row';
    row.innerHTML = `
      <input type="number" data-field="margin" step="0.1"
        placeholder="剩余余量 ≥ dB" aria-label="剩余余量阈值" value="${escapeHtml(
          point.margin_db ?? '',
        )}" />
      <input type="number" data-field="rate" step="1" min="0"
        placeholder="速率 Mbps" aria-label="速率" value="${escapeHtml(
          point.rate_mbps ?? '',
        )}" />
      <button class="row-remove" type="button" aria-label="删除速率档">×</button>
    `;
    container.appendChild(row);
  }

  function outageKindOptions(selected, includeStationOutage) {
    return Object.entries(OUTAGE_KIND_LABELS)
      .filter(([key]) => includeStationOutage || key !== 'station_outage')
      .map(
        ([key, label]) =>
          `<option value="${key}" ${key === selected ? 'selected' : ''}>${label}</option>`,
      )
      .join('');
  }

  function addOutageRow(containerId, interval = {}, includeStationOutage = true) {
    const container = byId(containerId);
    if (!container) {
      return;
    }
    const row = document.createElement('div');
    row.className = 'dynamic-row outage-row';
    row.innerHTML = `
      <select data-field="kind" aria-label="不可用类型">
        ${outageKindOptions(interval.kind || 'planned_maintenance', includeStationOutage)}
      </select>
      <input type="datetime-local" data-field="start" step="60"
        aria-label="开始时间（北京时间）" value="${escapeHtml(toBeijingInput(interval.start_utc))}" />
      <input type="datetime-local" data-field="end" step="60"
        aria-label="结束时间（北京时间）" value="${escapeHtml(toBeijingInput(interval.end_utc))}" />
      <input type="text" data-field="reason" maxlength="300"
        placeholder="原因 / 备注" aria-label="原因或备注" value="${escapeHtml(
          interval.reason ?? '',
        )}" />
      <button class="row-remove" type="button" aria-label="删除不可用区间">×</button>
    `;
    container.appendChild(row);
  }

  function renderHorizonRows(points) {
    const container = byId('station-horizon-list');
    if (!container) {
      return;
    }
    container.innerHTML = '';
    (points || []).forEach((point) => addHorizonRow(point));
  }

  function renderOutageRows(containerId, intervals, includeStationOutage) {
    const container = byId(containerId);
    if (!container) {
      return;
    }
    container.innerHTML = '';
    (intervals || []).forEach((interval) =>
      addOutageRow(containerId, interval, includeStationOutage),
    );
  }

  function openMaintenanceDialog(targetType, targetId) {
    const station = state.data?.stations.find((item) => item.id === targetId);
    const antenna = state.data?.antennas.find((item) => item.id === targetId);
    const target = targetType === 'station' ? station : antenna;
    if (!target) {
      showToast('找不到要维护的对象，请刷新后重试。', 'error');
      return;
    }
    const stationForAntenna = targetType === 'antenna'
      ? state.data.stations.find((item) => item.id === target.station_id)
      : null;
    byId('maintenance-target-type').value = targetType;
    byId('maintenance-target-id').value = targetId;
    byId('maintenance-dialog-target').textContent = targetType === 'station'
      ? `站点：${target.name}（${target.code}）`
      : `天线：${target.code} · ${target.name} · ${stationForAntenna?.name ?? target.station_id}`;
    byId('maintenance-kind').innerHTML = outageKindOptions(
      'planned_maintenance',
      targetType === 'station',
    );
    const start = new Date(Math.ceil(Date.now() / 300000) * 300000);
    const end = new Date(start.getTime() + 2 * 60 * 60 * 1000);
    byId('maintenance-start').value = toBeijingInput(start.toISOString());
    byId('maintenance-end').value = toBeijingInput(end.toISOString());
    byId('maintenance-reason').value = '';
    hideFormError('maintenance-form-error');
    const dialog = byId('maintenance-dialog');
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
    window.setTimeout(() => byId('maintenance-start')?.focus(), 0);
  }

  async function saveMaintenance(event) {
    event.preventDefault();
    if (state.saving) {
      return;
    }
    hideFormError('maintenance-form-error');
    let payload;
    try {
      const startUtc = fromBeijingInput(byId('maintenance-start').value);
      const endUtc = fromBeijingInput(byId('maintenance-end').value);
      if (new Date(endUtc) <= new Date(startUtc)) {
        throw new Error('结束时间必须晚于开始时间');
      }
      payload = {
        target_type: byId('maintenance-target-type').value,
        target_id: byId('maintenance-target-id').value,
        kind: byId('maintenance-kind').value,
        start_utc: startUtc,
        end_utc: endUtc,
        reason: byId('maintenance-reason').value.trim(),
      };
    } catch (error) {
      showFormError('maintenance-form-error', error.message);
      return;
    }
    state.saving = true;
    setSync('saving', '提交维护');
    try {
      const response = await api('/maintenance', { method: 'POST', body: payload });
      byId('maintenance-dialog').close();
      applyState(response, state.selectedStationId);
      setSync('saved', '维护已上报');
      showToast('维护已上报，调度会避开该时段');
    } catch (error) {
      setSync('error', '提交失败');
      showFormError('maintenance-form-error', error.message);
    } finally {
      state.saving = false;
    }
  }

  function renderMaintenanceManager() {
    const records = [];
    for (const station of state.data?.stations ?? []) {
      for (const interval of station.outage_intervals ?? []) {
        records.push({
          targetType: 'station',
          targetId: station.id,
          target: `${station.name}（${station.code}）`,
          scope: '站点',
          interval,
        });
      }
    }
    for (const antenna of state.data?.antennas ?? []) {
      const station = state.data.stations.find((item) => item.id === antenna.station_id);
      for (const interval of antenna.unavailable_intervals ?? []) {
        records.push({
          targetType: 'antenna',
          targetId: antenna.id,
          target: `${antenna.code} · ${antenna.name}${station ? ` · ${station.name}` : ''}`,
          scope: '天线',
          interval,
        });
      }
    }
    records.sort((left, right) => Date.parse(right.interval.start_utc) - Date.parse(left.interval.start_utc));
    const body = byId('maintenance-manage-body');
    if (!body) {
      return;
    }
    if (records.length === 0) {
      body.innerHTML = '<div class="empty-inline">当前没有站点或天线维护记录。</div>';
      return;
    }
    const rows = records.map((record) => `
      <tr>
        <td>${escapeHtml(record.target)}</td>
        <td><span class="badge badge-muted">${escapeHtml(record.scope)}</span></td>
        <td>${escapeHtml(OUTAGE_KIND_LABELS[record.interval.kind] ?? record.interval.kind)}</td>
        <td>${escapeHtml(formatBeijingDisplay(record.interval.start_utc))}</td>
        <td>${escapeHtml(formatBeijingDisplay(record.interval.end_utc))}</td>
        <td>${escapeHtml(record.interval.reason || '—')}</td>
        <td>
          <button class="icon-text-btn danger" type="button"
            data-action="cancel-maintenance"
            data-target-type="${escapeHtml(record.targetType)}"
            data-target-id="${escapeHtml(record.targetId)}"
            data-interval-id="${escapeHtml(record.interval.id)}">取消</button>
        </td>
      </tr>
    `).join('');
    body.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>对象</th><th>范围</th><th>类型</th><th>开始（北京）</th><th>结束（北京）</th><th>原因</th><th>操作</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  function openMaintenanceManager() {
    renderMaintenanceManager();
    const dialog = byId('maintenance-manage-dialog');
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
  }

  async function cancelMaintenance(button) {
    const targetType = button.dataset.targetType;
    const targetId = button.dataset.targetId;
    const intervalId = button.dataset.intervalId;
    if (!targetType || !targetId || !intervalId) {
      return;
    }
    if (!window.confirm('确认取消这条维护记录？取消后该时段重新参与调度。')) {
      return;
    }
    state.saving = true;
    setSync('saving', '取消维护');
    try {
      const response = await api(
        `/maintenance/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}/${encodeURIComponent(intervalId)}`,
        { method: 'DELETE' },
      );
      applyState(response, state.selectedStationId);
      renderMaintenanceManager();
      setSync('saved', '维护已取消');
      showToast('维护记录已取消，调度将重新使用该时段');
    } catch (error) {
      setSync('error', '取消失败');
      showToast(error.message, 'error');
    } finally {
      state.saving = false;
    }
  }

  function renderRateProfile(profile) {
    const container = byId('ka-rate-profile-list');
    if (!container) {
      return;
    }
    container.innerHTML = '';
    (profile || []).forEach((point) => addRateRow(point));
  }

  function setChecked(id, value) {
    const node = byId(id);
    if (node) {
      node.checked = Boolean(value);
    }
  }

  function setValue(id, value) {
    const node = byId(id);
    if (node) {
      node.value = value === null || value === undefined ? '' : String(value);
    }
  }

  function fillStationForm(station) {
    setValue('station-code', station ? station.code : '');
    setValue('station-name', station ? station.name : '');
    setChecked('station-enabled', station ? station.enabled : true);
    setChecked('station-seed-default', !station);
    setValue('station-timezone', station ? station.timezone : 'Asia/Shanghai');
    setValue('station-tags', station ? (station.tags || []).join(', ') : '');
    setValue('station-lat', station ? station.lat_deg : '');
    setValue('station-lon', station ? station.lon_deg : '');
    setValue('station-alt', station ? station.altitude_m : '');
    setValue('station-notes', station ? station.notes || '' : '');
    renderHorizonRows(station ? station.horizon_mask : []);
    renderOutageRows(
      'station-outage-list',
      station ? station.outage_intervals : [],
      true,
    );
    const seedWrapper = byId('station-seed-wrapper');
    if (seedWrapper) {
      seedWrapper.hidden = Boolean(station);
    }
  }

  function defaultStationPayload() {
    return {
      code: '',
      name: '',
      lat_deg: null,
      lon_deg: null,
      altitude_m: null,
      enabled: true,
      timezone: 'Asia/Shanghai',
      tags: [],
      notes: '',
      horizon_mask: [],
      outage_intervals: [],
      seed_default_antennas: true,
    };
  }

  function defaultKaConfig() {
    return {
      min_elevation_deg: 10,
      max_data_rate_mbps: 100,
      frequency_ghz: 20,
      polarization: 'H',
      clear_sky_margin_db: 8,
      min_remaining_margin_db: 0,
      rate_profile: [
        { margin_db: 5, rate_mbps: 100 },
        { margin_db: 2, rate_mbps: 70 },
        { margin_db: 0, rate_mbps: 40 },
      ],
    };
  }

  function defaultSConfig() {
    return {
      min_elevation_deg: 5,
      max_data_rate_mbps: 0,
    };
  }

  function defaultAntennaFields() {
    return {
      code: '',
      name: '',
      enabled: true,
      band_mode: 'KAS',
      prep_time_s: 120,
      settle_time_s: 5,
      az_slew_deg_s: 0.8,
      el_slew_deg_s: 0.5,
      azimuth_min_deg: 0,
      azimuth_max_deg: 360,
      max_elevation_deg: 90,
      gust_stow_ms: 17.2,
      gust_restore_ms: 14,
      stow_lead_s: 60,
      restore_delay_s: 300,
      safe_wind_window_s: 300,
      allowed_satellite_ids: [],
      unavailable_intervals: [],
    };
  }

  function fillKaConfig(ka) {
    const config = ka || defaultKaConfig();
    setValue('ka-min-el', config.min_elevation_deg);
    setValue('ka-max-rate', config.max_data_rate_mbps);
    setValue('ka-freq', config.frequency_ghz);
    setValue('ka-pol', config.polarization);
    setValue('ka-clear-margin', config.clear_sky_margin_db);
    setValue('ka-min-remaining', config.min_remaining_margin_db);
    renderRateProfile(config.rate_profile);
    updateRainLimitPreview();
  }

  function fillSConfig(s) {
    const config = s || defaultSConfig();
    setValue('s-min-el', config.min_elevation_deg);
    setValue('s-max-rate', config.max_data_rate_mbps);
  }

  function syncBandMode() {
    const checked = document.querySelector('input[name="band_mode"]:checked');
    const mode = checked ? checked.value : 'KAS';
    const kaSection = byId('antenna-ka-section');
    const sSection = byId('antenna-s-section');
    const dualNote = byId('antenna-dual-note');
    if (kaSection) {
      kaSection.classList.toggle('hidden', mode === 'S');
    }
    if (sSection) {
      sSection.classList.toggle('hidden', mode === 'KA');
    }
    if (dualNote) {
      dualNote.hidden = mode !== 'KAS';
    }
    updateRainLimitPreview();
  }

  function updateRainLimitPreview() {
    const clear = byId('ka-clear-margin');
    const min = byId('ka-min-remaining');
    const output = byId('ka-rain-limit');
    if (!clear || !min || !output) {
      return;
    }
    const clearValue = clear.value === '' ? NaN : Number(clear.value);
    const minValue = min.value === '' ? NaN : Number(min.value);
    if (Number.isFinite(clearValue) && Number.isFinite(minValue)) {
      output.value = (clearValue - minValue).toFixed(1);
    } else {
      output.value = '';
    }
  }

  function pickCheckedBandMode() {
    const checked = document.querySelector('input[name="band_mode"]:checked');
    return checked ? checked.value : null;
  }

  function nextAntennaCode(station, mode) {
    const suffix = { KA: 'KA', S: 'S', KAS: 'KAS' }[mode];
    const existing = state.data.antennas.filter((antenna) => antenna.station_id === station.id);
    const count = existing.filter((antenna) => antenna.band_mode === mode).length + 1;
    let index = count;
    let code = `${station.code}-${suffix}${index}`;
    const allCodes = new Set(state.data.antennas.map((antenna) => antenna.code));
    while (allCodes.has(code)) {
      index += 1;
      code = `${station.code}-${suffix}${index}`;
    }
    return { code, index };
  }

  function openStationDialog(stationId = null) {
    const station = stationId
      ? state.data.stations.find((item) => item.id === stationId)
      : null;
    if (stationId && !station) {
      showToast('站点不存在', 'error');
      return;
    }
    state.editingStationId = stationId;
    const form = byId('station-form');
    if (!form) {
      return;
    }
    form.reset();
    hideFormError('station-form-error');
    byId('station-dialog-title').textContent = station ? '编辑站点' : '新增站点';
    fillStationForm(station);
    const dialog = byId('station-dialog');
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
    window.setTimeout(() => {
      const input = byId('station-code');
      if (input) {
        input.focus();
      }
    }, 30);
  }

  function openAntennaDialog(antennaId = null, stationId = null) {
    const antenna = antennaId
      ? state.data.antennas.find((item) => item.id === antennaId)
      : null;
    if (antennaId && !antenna) {
      showToast('天线不存在', 'error');
      return;
    }
    const station = state.data.stations.find(
      (item) => item.id === (antenna ? antenna.station_id : stationId || state.selectedStationId),
    );
    if (!station) {
      showToast('请先选择站点', 'error');
      return;
    }
    state.editingAntennaId = antennaId;

    const form = byId('antenna-form');
    if (!form) {
      return;
    }
    form.reset();
    hideFormError('antenna-form-error');
    byId('antenna-dialog-title').textContent = antenna ? '编辑天线' : '新增天线';
    byId('antenna-dialog-subtitle').textContent = `${station.code} · ${station.name}`;

    const defaults = defaultAntennaFields();
    const fields = antenna || defaults;
    const mode = antenna ? antenna.band_mode : 'KAS';
    const radio = document.querySelector(`input[name="band_mode"][value="${mode}"]`);
    if (radio) {
      radio.checked = true;
    }

    if (antenna) {
      setValue('antenna-code', fields.code);
      setValue('antenna-name', fields.name);
    } else {
      const suggestion = nextAntennaCode(station, mode);
      const names = { KA: 'Ka 数传天线', S: 'S 测控天线', KAS: 'Ka+S 复合天线' };
      setValue('antenna-code', suggestion.code);
      setValue('antenna-name', `${names[mode]} ${suggestion.index}`);
    }
    setChecked('antenna-enabled', fields.enabled);

    fillKaConfig(antenna ? antenna.ka : defaultKaConfig());
    fillSConfig(antenna ? antenna.s : defaultSConfig());

    setValue('antenna-prep', fields.prep_time_s);
    setValue('antenna-settle', fields.settle_time_s);
    setValue('antenna-az-slew', fields.az_slew_deg_s ?? 0.8);
    setValue('antenna-el-slew', fields.el_slew_deg_s ?? 0.5);
    setValue('antenna-az-min', fields.azimuth_min_deg);
    setValue('antenna-az-max', fields.azimuth_max_deg);
    setValue('antenna-max-el', fields.max_elevation_deg);
    setValue('antenna-gust-stow', fields.gust_stow_ms);
    setValue('antenna-gust-restore', fields.gust_restore_ms);
    setValue('antenna-stow-lead', fields.stow_lead_s);
    setValue('antenna-restore-delay', fields.restore_delay_s);
    setValue('antenna-safe-window', fields.safe_wind_window_s);
    setValue('antenna-allowed-sats', (fields.allowed_satellite_ids || []).join(', '));
    renderOutageRows(
      'antenna-outage-list',
      fields.unavailable_intervals || [],
      false,
    );
    syncBandMode();

    const dialog = byId('antenna-dialog');
    if (dialog && !dialog.open) {
      dialog.showModal();
    }
    window.setTimeout(() => {
      const input = byId('antenna-code');
      if (input) {
        input.focus();
      }
    }, 30);
  }

  function requiredNumber(id, label) {
    const value = byId(id).value.trim();
    if (value === '') {
      throw new Error(`${label}不能为空`);
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      throw new Error(`${label}必须是数字`);
    }
    return number;
  }

  function requiredText(id, label) {
    const value = byId(id).value.trim();
    if (!value) {
      throw new Error(`${label}不能为空`);
    }
    return value;
  }

  function collectHorizonRows() {
    const rows = Array.from(document.querySelectorAll('#station-horizon-list .horizon-row'));
    return rows
      .map((row) => {
        const azimuth = row.querySelector('[data-field="azimuth"]').value.trim();
        const minElevation = row.querySelector('[data-field="minElevation"]').value.trim();
        if (!azimuth && !minElevation) {
          return null;
        }
        if (!azimuth || !minElevation) {
          throw new Error('请补全方位遮蔽点的方位角和最低仰角');
        }
        return {
          azimuth_deg: Number(azimuth),
          min_elevation_deg: Number(minElevation),
        };
      })
      .filter(Boolean);
  }

  function collectOutages(containerId) {
    const rows = Array.from(document.querySelectorAll(`#${containerId} .outage-row`));
    return rows
      .map((row) => {
        const kind = row.querySelector('[data-field="kind"]').value;
        const startRaw = row.querySelector('[data-field="start"]').value;
        const endRaw = row.querySelector('[data-field="end"]').value;
        const reason = row.querySelector('[data-field="reason"]').value.trim();
        if (!startRaw && !endRaw) {
          return null;
        }
        if (!startRaw || !endRaw) {
          throw new Error('不可用区间必须同时填写开始和结束时间');
        }
        const startUtc = fromBeijingInput(startRaw);
        const endUtc = fromBeijingInput(endRaw);
        if (new Date(endUtc) <= new Date(startUtc)) {
          throw new Error('不可用区间的结束时间必须晚于开始时间');
        }
        return {
          kind,
          start_utc: startUtc,
          end_utc: endUtc,
          reason,
        };
      })
      .filter(Boolean);
  }

  function collectRateProfile() {
    const rows = Array.from(document.querySelectorAll('#ka-rate-profile-list .rate-row'));
    return rows
      .map((row) => {
        const margin = row.querySelector('[data-field="margin"]').value.trim();
        const rate = row.querySelector('[data-field="rate"]').value.trim();
        if (!margin && !rate) {
          return null;
        }
        if (!margin || !rate) {
          throw new Error('请补全速率档的余量阈值和速率');
        }
        return {
          margin_db: Number(margin),
          rate_mbps: Number(rate),
        };
      })
      .filter(Boolean);
  }

  function readStationPayload() {
    return {
      code: requiredText('station-code', '站点编号').toUpperCase(),
      name: requiredText('station-name', '站点名称'),
      lat_deg: requiredNumber('station-lat', '纬度'),
      lon_deg: requiredNumber('station-lon', '经度'),
      altitude_m: requiredNumber('station-alt', '海拔'),
      enabled: byId('station-enabled').checked,
      timezone: byId('station-timezone').value.trim() || 'Asia/Shanghai',
      tags: splitList(byId('station-tags').value),
      notes: byId('station-notes').value.trim(),
      horizon_mask: collectHorizonRows(),
      outage_intervals: collectOutages('station-outage-list'),
    };
  }

  function readKaConfig() {
    return {
      min_elevation_deg: requiredNumber('ka-min-el', 'Ka 最低仰角'),
      max_data_rate_mbps: requiredNumber('ka-max-rate', 'Ka 晴空数传速率'),
      frequency_ghz: requiredNumber('ka-freq', 'Ka 雨衰计算频率'),
      polarization: byId('ka-pol').value,
      clear_sky_margin_db: requiredNumber('ka-clear-margin', 'Ka 晴空链路余量'),
      min_remaining_margin_db: requiredNumber('ka-min-remaining', 'Ka 最低剩余余量'),
      rate_profile: collectRateProfile(),
    };
  }

  function readSConfig() {
    return {
      min_elevation_deg: requiredNumber('s-min-el', 'S 最低仰角'),
      max_data_rate_mbps: requiredNumber('s-max-rate', 'S 业务速率'),
    };
  }

  function readAntennaPayload() {
    const mode = pickCheckedBandMode();
    if (!mode) {
      throw new Error('请选择频段类型');
    }
    return {
      station_id: state.selectedStationId,
      code: requiredText('antenna-code', '天线编号').toUpperCase(),
      name: requiredText('antenna-name', '天线名称'),
      enabled: byId('antenna-enabled').checked,
      band_mode: mode,
      ka: mode === 'KA' || mode === 'KAS' ? readKaConfig() : null,
      s: mode === 'S' || mode === 'KAS' ? readSConfig() : null,
      prep_time_s: requiredNumber('antenna-prep', '换星准备时间'),
      settle_time_s: requiredNumber('antenna-settle', '稳定时间'),
      az_slew_deg_s: requiredNumber('antenna-az-slew', '方位转动速率'),
      el_slew_deg_s: requiredNumber('antenna-el-slew', '俯仰转动速率'),
      azimuth_min_deg: requiredNumber('antenna-az-min', '方位角下限'),
      azimuth_max_deg: requiredNumber('antenna-az-max', '方位角上限'),
      max_elevation_deg: requiredNumber('antenna-max-el', '最高仰角'),
      gust_stow_ms: requiredNumber('antenna-gust-stow', '阵风收藏门限'),
      gust_restore_ms: requiredNumber('antenna-gust-restore', '阵风恢复门限'),
      stow_lead_s: requiredNumber('antenna-stow-lead', '提前收藏时间'),
      restore_delay_s: requiredNumber('antenna-restore-delay', '恢复延迟'),
      safe_wind_window_s: requiredNumber('antenna-safe-window', '连续安全风速窗口'),
      allowed_satellite_ids: splitList(byId('antenna-allowed-sats').value),
      unavailable_intervals: collectOutages('antenna-outage-list'),
    };
  }

  async function saveStation(event) {
    event.preventDefault();
    if (state.saving) {
      return;
    }
    hideFormError('station-form-error');
    let payload;
    try {
      payload = readStationPayload();
    } catch (error) {
      showFormError('station-form-error', error.message);
      return;
    }
    const isCreate = !state.editingStationId;
    if (isCreate) {
      payload.seed_default_antennas = byId('station-seed-default').checked;
    }
    const oldStationIds = new Set(state.data.stations.map((station) => station.id));
    state.saving = true;
    setSync('saving', '保存中');
    try {
      const response = isCreate
        ? await api('/stations', { method: 'POST', body: payload })
        : await api(`/stations/${encodeURIComponent(state.editingStationId)}`, {
            method: 'PUT',
            body: payload,
          });
      let targetId = state.editingStationId;
      if (isCreate) {
        const created = response.stations.find((station) => !oldStationIds.has(station.id));
        targetId = created ? created.id : null;
      }
      byId('station-dialog').close();
      applyState(response, targetId);
      setSync('saved', '已保存');
      showToast('站点已保存');
    } catch (error) {
      setSync('error', '保存失败');
      showFormError('station-form-error', error.message);
    } finally {
      state.saving = false;
    }
  }

  async function saveAntenna(event) {
    event.preventDefault();
    if (state.saving) {
      return;
    }
    hideFormError('antenna-form-error');
    let payload;
    try {
      payload = readAntennaPayload();
    } catch (error) {
      showFormError('antenna-form-error', error.message);
      return;
    }
    const isCreate = !state.editingAntennaId;
    const oldAntennaIds = new Set(state.data.antennas.map((antenna) => antenna.id));
    let targetStationId = payload.station_id;
    state.saving = true;
    setSync('saving', '保存中');
    try {
      let response;
      if (isCreate) {
        response = await api('/antennas', { method: 'POST', body: payload });
        const created = response.antennas.find((antenna) => !oldAntennaIds.has(antenna.id));
        if (created) {
          targetStationId = created.station_id;
        }
      } else {
        const current = state.data.antennas.find(
          (antenna) => antenna.id === state.editingAntennaId,
        );
        targetStationId = current ? current.station_id : targetStationId;
        const updatePayload = { ...payload };
        delete updatePayload.station_id;
        response = await api(`/antennas/${encodeURIComponent(state.editingAntennaId)}`, {
          method: 'PUT',
          body: updatePayload,
        });
      }
      byId('antenna-dialog').close();
      applyState(response, targetStationId);
      setSync('saved', '已保存');
      showToast('天线已保存');
    } catch (error) {
      setSync('error', '保存失败');
      showFormError('antenna-form-error', error.message);
    } finally {
      state.saving = false;
    }
  }

  async function deleteStation(stationId) {
    const station = state.data.stations.find((item) => item.id === stationId);
    if (!station) {
      return;
    }
    const count = state.data.antennas.filter(
      (antenna) => antenna.station_id === stationId,
    ).length;
    const ok = window.confirm(
      `删除站点「${station.name}」${count ? `，并同时删除其下 ${count} 面天线` : ''}？\n此操作会立即写入数据文件。`,
    );
    if (!ok) {
      return;
    }
    setSync('saving', '删除中');
    try {
      const response = await api(`/stations/${encodeURIComponent(stationId)}`, {
        method: 'DELETE',
      });
      applyState(response);
      setSync('saved', '已保存');
      showToast('站点已删除');
    } catch (error) {
      setSync('error', '删除失败');
      showToast(error.message, 'error');
    }
  }

  async function deleteAntenna(antennaId) {
    const antenna = state.data.antennas.find((item) => item.id === antennaId);
    if (!antenna) {
      return;
    }
    const ok = window.confirm(`删除天线「${antenna.code}」？\n此操作会立即写入数据文件。`);
    if (!ok) {
      return;
    }
    setSync('saving', '删除中');
    try {
      const response = await api(`/antennas/${encodeURIComponent(antennaId)}`, {
        method: 'DELETE',
      });
      applyState(response);
      setSync('saved', '已保存');
      showToast('天线已删除');
    } catch (error) {
      setSync('error', '删除失败');
      showToast(error.message, 'error');
    }
  }

  async function loadState(preferredStationId = null) {
    setSync('saving', '正在加载');
    try {
      const data = await api('/state');
      applyState(data, preferredStationId);
      setSync('saved', '已加载');
    } catch (error) {
      setSync('error', '加载失败');
      if (!state.data) {
        const panel = byId('detail-panel');
        if (panel) {
          panel.innerHTML = `
            <div class="empty-state">
              <div class="empty-mark">!</div>
              <strong>无法加载资源数据</strong>
              <span>${escapeHtml(error.message)}</span>
            </div>
          `;
        }
      }
      showToast(error.message, 'error');
    }
  }

  // ---------------------------------------------------------------------------
  // Event wiring
  // ---------------------------------------------------------------------------

  function handleStationListClick(event) {
    const card = event.target.closest('[data-station-id]');
    if (!card) {
      return;
    }
    const actionButton = event.target.closest('[data-action]');
    if (actionButton) {
      const action = actionButton.dataset.action;
      const stationId = card.dataset.stationId;
      if (action === 'report-maintenance') {
        openMaintenanceDialog(
          actionButton.dataset.targetType,
          actionButton.dataset.targetId,
        );
      } else if (action === 'edit-station') {
        openStationDialog(stationId);
      } else if (action === 'delete-station') {
        deleteStation(stationId);
      }
      return;
    }
    state.selectedStationId = card.dataset.stationId;
    renderAll();
  }

  function handleStationListKeydown(event) {
    if (event.key !== 'Enter' && event.key !== ' ') {
      return;
    }
    if (event.target.closest('button')) {
      return;
    }
    const card = event.target.closest('[data-station-id]');
    if (!card) {
      return;
    }
    event.preventDefault();
    state.selectedStationId = card.dataset.stationId;
    renderAll();
  }

  function handleDetailClick(event) {
    const actionButton = event.target.closest('[data-action]');
    if (!actionButton) {
      return;
    }
    const action = actionButton.dataset.action;
    if (action === 'edit-station' && state.selectedStationId) {
      openStationDialog(state.selectedStationId);
    } else if (action === 'report-maintenance') {
      openMaintenanceDialog(
        actionButton.dataset.targetType,
        actionButton.dataset.targetId,
      );
    } else if (action === 'add-antenna' && state.selectedStationId) {
      openAntennaDialog(null, state.selectedStationId);
    } else if (action === 'edit-antenna') {
      openAntennaDialog(actionButton.dataset.antennaId, state.selectedStationId);
    } else if (action === 'delete-antenna') {
      deleteAntenna(actionButton.dataset.antennaId);
    }
  }

  function closeDialogFromButton(event) {
    const dialog = event.target.closest('dialog');
    if (dialog) {
      dialog.close();
    }
  }

  function wireDialogs() {
    document.querySelectorAll('[data-close-dialog]').forEach((button) => {
      button.addEventListener('click', closeDialogFromButton);
    });
    document.querySelectorAll('dialog').forEach((dialog) => {
      dialog.addEventListener('click', (event) => {
        if (event.target === dialog) {
          dialog.close();
        }
      });
    });
  }

  function wireEvents() {
    byId('add-station-btn').addEventListener('click', () => openStationDialog());
    byId('add-station-mini').addEventListener('click', () => openStationDialog());
    const loadResources = (event) => {
      if (event.detail === 'resources') loadState(state.selectedStationId);
    };
    document.addEventListener('satops:open', loadResources);
    document.addEventListener('satops:refresh', loadResources);
    byId('station-list').addEventListener('click', handleStationListClick);
    byId('station-list').addEventListener('keydown', handleStationListKeydown);
    byId('detail-panel').addEventListener('click', handleDetailClick);
    byId('station-form').addEventListener('submit', saveStation);
    byId('antenna-form').addEventListener('submit', saveAntenna);
    byId('maintenance-form').addEventListener('submit', saveMaintenance);
    byId('manage-maintenance-btn').addEventListener('click', openMaintenanceManager);
    byId('maintenance-manage-dialog').addEventListener('click', (event) => {
      const button = event.target.closest('[data-action="cancel-maintenance"]');
      if (button) {
        cancelMaintenance(button);
      }
    });

    byId('add-station-horizon').addEventListener('click', () => addHorizonRow());
    byId('add-station-outage').addEventListener('click', () =>
      addOutageRow('station-outage-list', {}, true),
    );
    byId('add-antenna-outage').addEventListener('click', () =>
      addOutageRow('antenna-outage-list', {}, false),
    );
    byId('add-ka-rate-row').addEventListener('click', () => addRateRow());

    document.addEventListener('click', (event) => {
      const remove = event.target.closest('.row-remove');
      if (remove) {
        const row = remove.closest('.dynamic-row');
        if (row) {
          row.remove();
        }
      }
    });

    document.querySelectorAll('input[name="band_mode"]').forEach((input) => {
      input.addEventListener('change', syncBandMode);
    });
    ['ka-clear-margin', 'ka-min-remaining'].forEach((id) => {
      const node = byId(id);
      if (node) {
        node.addEventListener('input', updateRainLimitPreview);
      }
    });

    wireDialogs();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', wireEvents);
  } else {
    wireEvents();
  }
})();
