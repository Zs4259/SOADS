import {
  $, beijing, blank, chartFrame, choice, esc, icon, options, period,
  position, properties, range, read, switcher, table,
} from './board.js';

const columns = ['卫星', '地面站', '天线', '频段', '开始时间', '结束时间', '时长', '平均/最低仰角', '最大仰角', ''];
const pageSize = 10;
const labels = { satellite: '卫星', station: '地面站', antenna: '天线' };
const icons = { satellite: 'sat', station: 'dish', antenna: 'layers' };
let request;
let data;
let segments = [];
let filtered = [];
let selected = null;
let page = 0;

function unpack(scene, planning) {
  const enabled = new Set(planning.satellites.filter((item) => item.enabled).map((item) => item.id));
  const satellites = new Map(scene.satellites.filter((item) => enabled.has(item.id)).map((item) => [item.id, item]));
  const stations = new Map(scene.stations.filter((item) => item.enabled).map((item) => [item.id, item]));
  const start = Date.parse(scene.start_utc);
  const end = Date.parse(scene.end_utc);
  const sample = (index) => start + index * scene.step_s * 1000;
  const windows = [];
  for (const link of scene.visibility) {
    const satellite = satellites.get(link.satellite_id);
    const station = stations.get(link.station_id);
    if (!satellite || !station) continue;
    for (const device of link.antennas) {
      const antenna = { id: device.antenna_id, code: device.antenna_code, name: device.antenna_name };
      for (const band of device.bands) {
        for (const interval of band.intervals) {
          // Both endpoints are visible samples. Never extend the last sample into a new minute.
          windows.push({
            satellite, station, antenna, band: band.band, minimum: band.min_elevation_deg,
            start: sample(interval.start_index), end: sample(interval.end_index),
            peak: interval.max_elevation_deg,
            average: interval.avg_elevation_deg ?? null,
            minimumObserved: interval.min_elevation_deg ?? null,
            samples: interval.elevation_samples ?? [],
          });
        }
      }
    }
  }
  windows.sort((a, b) => a.start - b.start || a.end - b.end);
  return {
    satellites: [...satellites.values()], stations: [...stations.values()], windows,
    span: { start, end, hours: (end - start) / 3600000 },
    source: scene.orbit_source === 'orekit' ? 'Orekit' : scene.orbit_source.toUpperCase(),
    step: scene.step_s,
  };
}

function duration(row) {
  return row.start === row.end ? '单采样点' : (row.end - row.start) / 60000 + ' 分钟';
}

function renderSheet() {
  const rows = selected ? selected.rows : filtered;
  const pages = Math.ceil(rows.length / pageSize);
  const offset = page * pageSize;
  const cells = rows.slice(offset, offset + pageSize).map((row, i) => [
    esc(row.satellite.code), esc(row.station.name), esc(row.antenna.code),
    `<span class="band-pill band-${row.band === 'Ka' ? 'ka' : 's'}">${esc(row.band)}</span>`,
    beijing(row.start).slice(5), beijing(row.end).slice(5),
    duration(row),
    row.average === null ? '—' : `${esc(row.average)}° / ${esc(row.minimumObserved)}°`,
    esc(row.peak) + '°',
    `<button type="button" class="text-btn" data-window="${offset + i}">详情</button>`,
  ]);
  $('window-count').textContent = rows.length + ' 条';
  $('window-sheet').innerHTML = table(columns, cells, '当前条件下无过境窗口');
  $('window-clear').hidden = !selected;
  $('window-selection').hidden = !selected;
  $('window-selection').textContent = selected?.label ?? '';
  $('window-pager').hidden = pages <= 1;
  $('window-page').textContent = (page + 1) + ' / ' + pages;
  $('window-prev').disabled = !page;
  $('window-next').disabled = page + 1 >= pages;
}

function elevationCurve(samples) {
  if (!samples.length) return '';
  const width = 520;
  const height = 170;
  const left = 34;
  const right = 14;
  const top = 12;
  const bottom = 28;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const x = (index) => left + (samples.length === 1 ? 0 : (index / (samples.length - 1)) * plotWidth);
  const y = (value) => top + plotHeight - Math.max(0, Math.min(90, Number(value))) / 90 * plotHeight;
  const points = samples.map((value, index) => `${x(index).toFixed(1)},${y(value).toFixed(1)}`).join(' ');
  const grid = [0, 15, 30, 45, 60, 75, 90].map((value) => {
    const gy = y(value);
    return `<line x1="${left}" y1="${gy.toFixed(1)}" x2="${width - right}" y2="${gy.toFixed(1)}" class="el-grid"/>`
      + `<text x="${left - 6}" y="${(gy + 3).toFixed(1)}" text-anchor="end" class="el-axis">${value}°</text>`;
  }).join('');
  const labelCount = Math.min(5, samples.length);
  const labels = Array.from({ length: labelCount }, (_, index) => {
    const sampleIndex = labelCount === 1 ? 0 : Math.round(index * (samples.length - 1) / (labelCount - 1));
    const value = samples[sampleIndex];
    return `<text x="${x(sampleIndex).toFixed(1)}" y="${height - 7}" text-anchor="middle" class="el-axis">${Number(value).toFixed(1)}°</text>`;
  }).join('');
  return `<svg class="window-elevation-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="过境窗口仰角变化曲线">
    ${grid}
    <polyline fill="none" stroke="#2f6fed" stroke-width="2.5" points="${points}"/>
    ${labels}
  </svg>`;
}

function select(segment) {
  selected = segment;
  page = 0;
  $('window-chart').classList.toggle('has-selection', !!selected);
  for (const bar of $('window-chart').querySelectorAll('[data-segment]')) {
    bar.setAttribute('aria-pressed', String(segments[bar.dataset.segment] === selected));
  }
  renderSheet();
}

function bars(items, band, name) {
  // Merge overlaps only for drawing. A selected bar keeps every contributing antenna window.
  const merged = [];
  for (const item of items) {
    if (item.band !== band) continue;
    const previous = merged.at(-1);
    if (previous && item.start <= previous.end) {
      previous.end = Math.max(previous.end, item.end);
      previous.rows.push(item);
    } else {
      merged.push({ start: item.start, end: item.end, rows: [item] });
    }
  }
  return merged.map((segment) => {
    const index = segments.push(segment) - 1;
    segment.label = name + ' · ' + band + ' · ' + period(segment);
    const label = esc(segment.label + ' · ' + segment.rows.length + ' 条窗口');
    return `<button type="button" class="bar ${band === 'Ka' ? 'ka-key' : 's-key'}" data-segment="${index}"
      style="${position(data.span, segment)}" aria-label="${label}" title="${label}"></button>`;
  }).join('');
}

function renderChart() {
  if (!data) return;
  const sat = $('window-satellite').value;
  const station = $('window-station').value;
  const band = $('window-band').value;
  filtered = data.windows.filter((item) => (!sat || item.satellite.id === sat)
    && (!station || item.station.id === station) && (!band || item.band === band));
  segments = [];
  const key = choice('window-view');
  const groups = new Map();
  for (const row of filtered) {
    const { id } = row[key];
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(row);
  }
  const sorted = [...groups.values()].sort((a, b) => a[0][key].code.localeCompare(b[0][key].code));
  const rows = sorted.map((items) => {
    const meta = items[0][key];
    const name = key === 'station' ? meta.name : meta.code;
    return `<div class="track-row">
      <div class="track-label" title="${esc(meta.name)}">${icon(icons[key])}<b>${esc(name)}</b></div>
      <div class="track ${band ? 'one-band' : ''}">${bars(items, 'Ka', name)}${bars(items, 'S', name)}</div>
    </div>`;
  }).join('');
  $('window-chart').innerHTML = rows
    ? chartFrame(data.span, labels[key], rows)
    : blank('pass', '当前条件下无过境窗口');
  select(null);
}

function resetChart(message) {
  data = null;
  filtered = [];
  segments = [];
  selected = null;
  $('window-time').textContent = '';
  $('window-source').textContent = '';
  $('window-chart').innerHTML = blank('pass', message);
  $('window-count').textContent = '';
  $('window-clear').hidden = true;
  $('window-selection').hidden = true;
  $('window-pager').hidden = true;
  $('window-sheet').innerHTML = table(columns, [], '暂无窗口明细');
}

function invalidate() {
  request?.abort();
  $('load-windows').disabled = false;
  resetChart('选择日期和时长后，点击「计算窗口」');
  window.SatOps.setStatus('windows', '', '待计算');
}

export async function loadWindows(satelliteId = null) {
  const span = range('window');
  if (!span) {
    invalidate();
    $('window-date').reportValidity();
    return;
  }
  request?.abort();
  request = new AbortController();
  const { signal } = request;
  resetChart('正在计算几何可见窗口…');
  $('load-windows').disabled = true;
  window.SatOps.setStatus('windows', 'saving', '计算窗口');
  const query = new URLSearchParams({ start: new Date(span.start).toISOString(), hours: span.hours, step_s: 60 });
  try {
    const [scene, planning] = await Promise.all([
      read('/orbit/scene?' + query, signal), read('/planning/state', signal),
    ]);
    if (signal.aborted) return;
    data = unpack(scene, planning);
    options('window-satellite', '全部卫星', data.satellites, (sat) => sat.code);
    options('window-station', '全部站点', data.stations, (station) => station.name);
    if (satelliteId !== null) {
      $('window-satellite').value = data.satellites.some((sat) => sat.id === satelliteId) ? satelliteId : '';
      $('window-station').value = '';
      $('window-band').value = '';
    }
    $('window-time').textContent = period(data.span);
    $('window-source').textContent = data.source + ' · 采样间隔 ' + data.step + ' 秒';
    renderChart();
    window.SatOps.setStatus('windows', 'saved', '已加载');
  } catch (error) {
    if (signal.aborted) return;
    resetChart(error.message);
    window.SatOps.setStatus('windows', 'error', '计算失败');
  } finally {
    if (!signal.aborted) $('load-windows').disabled = false;
  }
}

$('window-filters').addEventListener('submit', (event) => {
  event.preventDefault();
  loadWindows();
});
for (const id of ['window-date', 'window-hours']) $(id).addEventListener('change', invalidate);
for (const id of ['window-satellite', 'window-station', 'window-band']) $(id).addEventListener('change', renderChart);
switcher('window-view', renderChart);
$('window-chart').addEventListener('click', (event) => {
  const bar = event.target.closest('[data-segment]');
  if (!bar) return;
  const segment = segments[bar.dataset.segment];
  select(selected === segment ? null : segment);
});
$('window-clear').addEventListener('click', () => select(null));
$('window-prev').addEventListener('click', () => { page--; renderSheet(); });
$('window-next').addEventListener('click', () => { page++; renderSheet(); });
$('window-sheet').addEventListener('click', (event) => {
  const button = event.target.closest('[data-window]');
  if (!button) return;
  const row = (selected?.rows ?? filtered)[button.dataset.window];
  $('window-detail').innerHTML = properties([
    ['卫星', row.satellite.code + ' · ' + row.satellite.name], ['地面站', row.station.name],
    ['物理天线', row.antenna.code + ' · ' + row.antenna.name], ['频段', row.band],
    ['开始时间', beijing(row.start)], ['结束时间', beijing(row.end)], ['采样跨度', duration(row)],
    ['最低仰角门限', row.minimum + '°'],
    ['窗口最低/平均/最大仰角', `${row.minimumObserved ?? '—'}° / ${row.average ?? '—'}° / ${row.peak}°`],
    ['高仰角持续（≥45°）', `${(row.samples.filter((value) => value >= 45).length * data.step)} 秒`],
  ]) + `<p class="lede">按北京时间显示首末可见采样点，采样间隔 ${esc(data.step)} 秒。</p>`
    + elevationCurve(row.samples);
  $('window-dialog').showModal();
});
