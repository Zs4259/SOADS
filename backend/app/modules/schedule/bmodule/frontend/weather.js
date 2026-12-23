import { $, beijing, esc, period, position, range, read, table, write } from './board.js';

let snapshot;
let requestId = 0;
const upgradeMessage = '当前后端尚未载入气象调度，请重启 SatOps 服务后刷新页面。';

// The desktop server can keep an older Python process after a frontend update.
// Check capability before posting, so it cannot silently generate a geometry plan.
export async function ensureWeather(span) {
  if (snapshot && Date.parse(snapshot.start_utc) === span.start && Date.parse(snapshot.end_utc) === span.end) return;
  const params = {start_utc: new Date(span.start).toISOString(), hours: span.hours};
  try {
    await read('/schedule/weather?' + new URLSearchParams(params));
  } catch (error) {
    throw new Error(error.message === 'Not Found' ? upgradeMessage : error.message);
  }
}
const number = (n) => n == null ? '<span class="wx-warn">缺测</span>' : Number(n.toFixed(3));
const local = (iso) => beijing(Date.parse(iso));
const clock = (iso) => new Date(Date.parse(iso) + 28800000).toISOString().slice(5, 19).replace('T', ' ');
const interval = (item) => {
  const a = clock(item.start_utc);
  const b = clock(item.end_utc);
  return a + ' – ' + (a.slice(0, 5) === b.slice(0, 5) ? b.slice(6) : b);
};

function renderForecast() {
  const site = snapshot?.stations.find((s) => s.id === $('weather-site').value);
  if (!site) return;
  $('weather-site-note').textContent = `北京时间 · 阵风和降雨齐全 ${site.complete_hours}/${site.records.length} 小时`;
  const source = (r, k) => ({ 'open-meteo': 'Open-Meteo', 'met-norway': 'MET Norway' }[r.sources[k]] || '—');
  $('weather-hours').innerHTML = table(
    ['预报时段', '风速 m/s', '阵风 m/s', '降雨 mm/h', '阵风来源', '降雨来源'],
    site.records.map((r) => [
      interval(r), number(r.wind), number(r.gust), number(r.rain), source(r, 'gust'),
      source(r, 'rain') + (r.rain_period_h === 6 ? ' · 6 h 均值' : ''),
    ]), '所选时段缺少预报');
}

$('weather-site').addEventListener('change', renderForecast);
$('weather-view').addEventListener('click', () => {
  renderForecast();
  $('weather-dialog').showModal();
});

export async function loadForecast(force, onVersion) {
  const id = ++requestId;
  const span = range('schedule');
  const visible = $('schedule-weather').checked;
  $('weather-panel').hidden = !visible;
  snapshot = null;
  $('weather-view').disabled = true;
  $('weather-update').disabled = !span || force;
  if (!visible) return;
  $('weather-coverage').textContent = !span ? '请选择起始日期' : force ? '正在更新预报…' : '正在读取缓存…';
  $('weather-status').textContent = '';
  if (!span) return;
  try {
    const params = { start_utc: new Date(span.start).toISOString(), hours: span.hours };
    const data = force
      ? await write('/schedule/weather/refresh', params)
      : await read('/schedule/weather?' + new URLSearchParams(params));
    if (id !== requestId) return;
    snapshot = data;
    const total = data.stations.length;
    const complete = data.stations.filter((s) => s.complete_hours === s.records.length).length;
    const usable = data.stations.reduce((sum, s) => sum + s.complete_hours, 0);
    const totalHours = data.stations.reduce((sum, s) => sum + s.records.length, 0);
    const stamp = data.generated_at_utc ? '缓存更新于 ' + local(data.generated_at_utc) : '暂无缓存';
    $('weather-panel').classList.toggle('incomplete', Boolean(data.warning) || complete !== total);
    $('weather-coverage').textContent = `${stamp} · ${complete}/${total} 站完整覆盖 · ${usable}/${totalHours} 个站点小时有阵风和降雨数据`;
    const msg = complete < total ? '缺测时段限制使用，生成计划时尝试补齐。' : '';
    $('weather-status').textContent = [period(span), msg, data.warning].filter(Boolean).join(' · ');
    const last = $('weather-site').value;
    $('weather-site').replaceChildren(...data.stations.map((s) => new Option(s.name, s.id)));
    if (data.stations.some((s) => s.id === last)) $('weather-site').value = last;
    $('weather-view').disabled = total === 0;
    if ($('weather-dialog').open) renderForecast();
    onVersion(data.version);
  } catch (error) {
    if (id !== requestId) return;
    $('weather-coverage').textContent = '预报读取失败';
    $('weather-status').textContent = error.message === 'Not Found' ? upgradeMessage : error.message;
    $('weather-panel').classList.add('incomplete');
  } finally {
    if (id === requestId) $('weather-update').disabled = false;
  }
}

export function weatherLegend(plan) {
  $('weather-legend').hidden = !plan?.weather_applied;
  const selector = $('weather-target');
  if (!plan?.weather_applied) return;
  const previous = selector.value;
  const targets = new Map([...(plan.assigned || []), ...(plan.pending || []), ...(plan.errors || [])]
    .map((t) => [t.satellite_id, t.satellite_code]));
  const limited = new Set((plan.weather?.blocks || []).map((b) => b.satellite_id).filter(Boolean));
  selector.replaceChildren(...Array.from(targets, ([id, code]) => new Option(code, id)));
  if (targets.has(previous)) selector.value = previous;
  else if (limited.size) selector.value = [...limited][0];
  selector.disabled = targets.size === 0;
}

function restrictions(plan, key) {
  const sat = $('weather-target').value;
  return (plan?.weather?.blocks || []).filter((b) =>
    b.antenna_id === key && (!b.satellite_id || b.satellite_id === sat));
}

function label(block) {
  const sat = block.satellite_id ? $('weather-target').selectedOptions[0]?.textContent + ' · ' : '';
  return sat + block.label + (block.rate_mbps > 0 ? ` · ${block.rate_mbps} Mbps` : '');
}

export function weatherBars(plan, span, key) {
  return restrictions(plan, key).map((b) => {
    const style = position(span, { start: Date.parse(b.start_utc), end: Date.parse(b.end_utc) });
    return `<span class="wx-limit wx-${esc(b.kind)} ${b.satellite_id ? 'wx-link' : ''}"
      style="${style}" title="${esc(label(b))} · ${interval(b)}"></span>`;
  }).join('');
}

export function deviceWeather(plan, id) {
  const blocks = restrictions(plan, id).sort((a, b) => a.start_utc.localeCompare(b.start_utc));
  if (!blocks.length) return '';
  const rows = blocks.map((b) => `<li>${esc(label(b))}<br>${interval(b)}</li>`).join('');
  return `<details class="wx-device"><summary>气象限制 · ${blocks.length} 段</summary><ul>${rows}</ul></details>`;
}

export function showTask(plan, id) {
  const item = plan?.assigned.find((t) => t.task_id === id);
  if (!item) return;
  $('link-title').textContent = [item.task_code, item.task_name, item.satellite_code].join(' · ');
  const title = `<div class="wx-summary"><b>预计 ${item.data_gb} / ${item.requested_data_gb} GB</b>
    <span>平均链路速率 ${item.rate_mbps} Mbps</span><span>换站 ${item.switch_count} 次</span>
    <span>${interval(item)} 北京时间</span></div>`;
  const legs = item.segments?.length ? item.segments : [item];
  const parts = legs.map((leg, i) => {
    const heading = `<h4>${i+1}　${esc(leg.station_names.join(' + '))} · ${interval(leg)} · ${leg.data_gb} GB</h4>`;
    if (!plan.weather_applied) {
      return heading + esc(leg.assignments.map((a) => a.antenna_code + ' ' + a.bands.join('+')).join(' / '));
    }
    const rows = leg.assignments.flatMap((a) => a.conditions.map((r) => [
      esc(a.station_name + ' · ' + a.antenna_code), esc(r.band), interval(r),
      number(r.gust), r.band === 'Ka' ? number(r.rain) : '—',
      r.elevation_deg ?? '—', r.loss_db ?? '—', r.margin_db ?? '—', r.rate_mbps,
    ]));
    return heading + tableView(rows);
  }).join('');
  const note = plan.weather_applied
    ? `<p class="wx-note">按小时和速率档位分段。每段给出最低仰角、最大雨衰和最小剩余余量。S 测控链路可为 0 Mbps。雨层顶高 ${plan.weather.rain_height_km} km。</p>` : '';
  $('link-detail').innerHTML = title + note + parts;
  $('link-dialog').showModal();
}

function tableView(rows) {
  const head = ['站点 / 天线', '频段', '时段', '阵风 m/s', '雨强 mm/h', '仰角 °', '雨衰 dB', '余量 dB', 'Mbps'];
  return `<div class="sheet">${table(head, rows, '无链路记录')}</div>`;
}
