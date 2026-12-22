// Shared controls and Beijing-time axes for the planning workspace.
export const $ = (id) => document.getElementById(id);
export const icon = (id) => `<svg class="ico" aria-hidden="true"><use href="#i-${id}"/></svg>`;
export function esc(value) {
  const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value ?? '').replace(/[&<>"']/g, (ch) => entities[ch]);
}

export async function read(path, signal) {
  const response = await fetch('/api/v1' + path, { cache: 'no-store', signal });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === 'string' ? error.detail : '加载失败，请刷新重试');
  }
  return response.json();
}

export async function write(path, payload, signal) {
  const response = await fetch('/api/v1' + path, {
    method: 'POST',
    cache: 'no-store',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new Error(typeof error?.detail === 'string' ? error.detail : '提交失败，请刷新重试');
  }
  return response.json();
}

export function options(id, placeholder, rows, label = (row) => row.name) {
  const select = $(id);
  const previous = select.value;
  select.replaceChildren(new Option(placeholder, ''), ...rows.map((row) => new Option(label(row), row.id)));
  if (rows.some((row) => row.id === previous)) select.value = previous;
}

export const choice = (id) => $(id).querySelector('[aria-pressed="true"]').dataset.value;

export function switcher(id, change) {
  $(id).addEventListener('click', (event) => {
    const button = event.target.closest('button[data-value]');
    if (!button || button.getAttribute('aria-pressed') === 'true') return;
    for (const item of $(id).querySelectorAll('button')) {
      item.setAttribute('aria-pressed', String(item === button));
    }
    change();
  });
}

const HOUR = 3600000;
export function beijing(ms) {
  return new Date(ms + 8 * HOUR).toISOString().slice(0, 16).replace('T', ' ');
}

export function range(prefix) {
  const date = $(prefix + '-date');
  if (!date.validity.valid) return null;
  const start = Date.parse(date.value + 'T00:00:00+08:00');
  const hours = Number($(prefix + '-hours').value);
  return { start, hours, end: start + hours * HOUR };
}

export function period({ start, end }) {
  return beijing(start) + ' – ' + beijing(end).slice(5) + '  北京时间';
}

export function axis({ start, hours }, label) {
  const step = hours === 24 ? 3 : 6;
  const ticks = [];
  for (let h = 0; h <= hours; h += step) {
    const text = beijing(start + h * HOUR);
    const tick = h === hours ? '24:00' : h && h % 24 === 0 ? text.slice(5, 10) : text.slice(11);
    ticks.push(`<span style="left:${100 * h / hours}%" title="${text}">${tick}</span>`);
  }
  return `<div class="axis"><div class="track-label">${label}</div><div class="ticks">${ticks.join('')}</div></div>`;
}

export function chartFrame(span, label, rows) {
  const divisions = span.hours === 24 ? 8 : span.hours / 6;
  return `<div class="chart" style="--divisions:${divisions};--track-width:${divisions * 57}px">
    ${axis(span, label)}${rows}
  </div>`;
}

export function position(span, interval) {
  const start = Math.max(span.start, interval.start);
  const end = Math.min(span.end, interval.end);
  const scale = 100 / (span.end - span.start);
  return `left:${(start - span.start) * scale}%;width:${(end - start) * scale}%`;
}

export function table(columns, rows, message) {
  const head = columns.map((name) => `<th scope="col">${esc(name)}</th>`).join('');
  const body = rows.map((cells) => '<tr>' + cells.map((cell) => `<td>${cell}</td>`).join('') + '</tr>').join('');
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>` +
    (rows.length ? '' : `<div class="no-rows">${esc(message)}</div>`);
}

export function properties(pairs) {
  return `<dl class="properties">${pairs.map(([key, val]) =>
    `<div><dt>${esc(key)}</dt><dd>${esc(val)}</dd></div>`).join('')}</dl>`;
}

export function blank(symbol, message) {
  return `<div class="blank">${icon(symbol)}<span>${esc(message)}</span></div>`;
}
