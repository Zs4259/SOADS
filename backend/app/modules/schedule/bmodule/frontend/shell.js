(() => {
  'use strict';

  const byId = (id) => document.getElementById(id);
  const links = [...document.querySelectorAll('.nav a')];
  const toggle = byId('nav-toggle');
  const compact = window.matchMedia('(max-width: 900px)');
  const statuses = new Map();
  let activePage;

  // Keep background loads (especially orbit propagation) from changing another page's status.
  function setStatus(page, mode, text) {
    statuses.set(page, [mode, text]);
    if (page !== activePage) return;
    const node = byId('sync-status');
    node.className = 'sync-status ' + mode;
    node.querySelector('.sync-text').textContent = text;
    byId('refresh-btn').disabled = mode === 'saving';
  }

  window.SatOps = { setStatus };

  function setNav(expanded) {
    document.body.classList.toggle('nav-compact', !expanded);
    toggle.setAttribute('aria-expanded', String(expanded));
    toggle.setAttribute('aria-label', expanded ? '收起导航' : '展开导航');
    toggle.title = toggle.getAttribute('aria-label');
  }

  function applyView() {
    const hash = location.hash.split('?')[0];
    const selected = links.find((link) => link.hash === hash) || links[0];
    activePage = selected.hash.slice(2);
    for (const link of links) {
      const active = link === selected;
      byId(link.getAttribute('aria-controls')).classList.toggle('hidden', !active);
      link.classList.toggle('active', active);
      if (active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    const title = selected.getAttribute('aria-label');
    byId('topbar-page-title').textContent = title;
    byId('topbar-eyebrow').textContent = '卫星资源调度中心';
    document.title = title + ' · SatOps';
    document.body.classList.toggle('situation-mode', activePage === 'situation');
    if (compact.matches) setNav(false);
    window.scrollTo(0, 0);
    setStatus(activePage, ...(statuses.get(activePage) || ['saving', '正在加载']));
    document.dispatchEvent(new CustomEvent('satops:open', { detail: activePage }));
  }

  function tickClock() {
    byId('utc-clock').textContent = new Date(Date.now() + 8 * 3600000).toISOString().slice(11, 19);
  }

  toggle.addEventListener('click', () => setNav(toggle.getAttribute('aria-expanded') !== 'true'));
  compact.addEventListener('change', () => setNav(!compact.matches));
  byId('sidebar').addEventListener('click', (event) => {
    if (compact.matches && event.target.closest('a')) setNav(false);
  });
  byId('refresh-btn').addEventListener('click', () => {
    document.dispatchEvent(new CustomEvent('satops:refresh', { detail: activePage }));
  });
  window.addEventListener('hashchange', applyView);
  document.addEventListener('DOMContentLoaded', applyView, { once: true });
  setNav(!compact.matches);
  tickClock();
  window.setInterval(tickClock, 1000);
})();
