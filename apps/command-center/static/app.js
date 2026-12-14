'use strict';
const APP_BASE = location.pathname.startsWith('/command/') ? '/command' : '';
const $ = (s) => document.querySelector(s),
  esc = (v) =>
    String(v ?? '').replace(
      /[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
    );
let state = null,
  csrf = '',
  tab = 'overview',
  needsAttention = false,
  deviceOpen = null,
  confirmation = null,
  pollTimer = null;
const bytes = (n) =>
  n == null
    ? 'Unavailable'
    : n >= 1e12
      ? (n / 1e12).toFixed(2) + ' TB'
      : n >= 1e9
        ? (n / 1e9).toFixed(1) + ' GB'
        : n >= 1e6
          ? (n / 1e6).toFixed(0) + ' MB'
          : Math.round(n / 1024) + ' KB';
const ago = (t) =>
  !t
    ? 'Never'
    : Math.max(0, Date.now() / 1000 - t) < 60
      ? 'Just now'
      : Math.max(0, Date.now() / 1000 - t) < 3600
        ? Math.floor((Date.now() / 1000 - t) / 60) + 'm ago'
        : Math.floor((Date.now() / 1000 - t) / 3600) + 'h ago';
const uptime = (n) =>
  n == null
    ? 'Unavailable'
    : n >= 86400
      ? Math.floor(n / 86400) + 'd ' + Math.floor((n % 86400) / 3600) + 'h'
      : n >= 3600
        ? Math.floor(n / 3600) + 'h ' + Math.floor((n % 3600) / 60) + 'm'
        : Math.floor(n / 60) + 'm';
const pct = (used, total) =>
  total ? Math.min(100, Math.max(0, Math.round((used / total) * 100))) : 0;
const labels = { healthy: 'Healthy', attention: 'Attention', offline: 'Offline', unknown: 'Stale' };
const badge = (s, label) => `<span class="badge ${esc(s)}">${esc(label || labels[s] || s)}</span>`;
const icon = (d) =>
  d.kind === 'container'
    ? '▧'
    : d.kind === 'network'
      ? '⌁'
      : d.id === 'mac'
        ? '▰'
        : d.id === 'pi'
          ? '▥'
          : '▤';
async function api(path, data) {
  const opt =
    data === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
          body: JSON.stringify(data),
        };
  const r = await fetch(APP_BASE + path, opt);
  const j = await r.json();
  if (r.status === 401 && path != '/api/login') showLogin();
  if (!r.ok) {
    const error = Error(j.error || 'Request failed.');
    error.status = r.status;
    throw error;
  }
  return j;
}
function toast(text) {
  $('#toast').textContent = text;
  $('#toast').hidden = false;
  setTimeout(() => ($('#toast').hidden = true), 5500);
}
function showLogin() {
  window.LabFrog?.reset();
  if (serviceView.open) serviceView.close();
  setServicesOpen(false);
  window.commandTerminal?.locked();
  clearTimeout(pollTimer);
  $('#app').hidden = true;
  $('#login').hidden = false;
  if ($('#deviceDialog').open) $('#deviceDialog').close();
}
function showApp() {
  $('#login').hidden = true;
  $('#app').hidden = false;
  refresh();
}
function metric(label, number, sub = '') {
  return `<div class="metric"><div class="label">${esc(label)}</div><div class="number">${number}</div><div class="sub">${esc(sub)}</div></div>`;
}
function botStatus(d) {
  if (Number(d.ctid) !== @@container.media@@) return '';
  const service = d.services?.find(s => s.id === 'i3mation');
  if (d.online && !service) return badge('unknown', 'Telegram · Unknown');
  const online = d.online && service?.telegram_online && Date.now()/1000 - d.checked_at < 120;
  return badge(online ? 'healthy' : 'attention', online ? 'Telegram · Online' : 'Telegram · Offline');
}
function card(d) {
  const ram = pct(d.memory_used, d.memory_total),
    cpu = d.cpu == null ? '—' : Math.round(d.cpu) + '%';
  return `<button class="device-card" data-device="${esc(d.id)}"><div class="card-top"><span class="device-icon">${icon(d)}</span>${badge(d.health)}</div><div class="name">${esc(d.name)}</div><div class="meta">${esc(d.role)} · ${esc(d.ip)}</div>${botStatus(d)}<div class="card-stats"><div><div class="stat-name">CPU <strong>${esc(cpu)}</strong></div><div class="meter"><span data-width="${Number(d.cpu) || 0}"></span></div></div><div><div class="stat-name">RAM <strong>${d.memory_total ? ram + '%' : '—'}</strong></div><div class="meter"><span data-width="${ram}"></span></div></div></div><div class="card-footer"><span>${d.online ? 'Up ' + uptime(d.uptime) : 'Last seen ' + ago(d.last_seen)}</span><span>${d.temperature == null ? 'Details' : Math.round(d.temperature) + '°C'}</span></div></button>`;
}
function activity(rows) {
  return rows.length
    ? rows
        .map(
          (r) =>
            `<div class="activity-row"><div><div class="title">${esc(r.device_name)} · ${esc(r.action.startsWith('restart:') ? 'Restart ' + r.action.slice(8) : r.action === 'reboot' ? 'Restart requested' : r.action === 'start' ? 'Start requested' : r.action)}</div><div class="detail">${esc(r.detail)}</div></div><div class="activity-side">${badge(r.status)}<time>${esc(ago(r.time))}</time></div></div>`,
        )
        .join('')
    : '<div class="empty">No control requests yet. Actions you take will appear here.</div>';
}
function driveCard(d) {
  const usable = d.volumes?.reduce((n, v) => n + (v.total || 0), 0),
    total = usable || d.size,
    percent = d.free == null ? 0 : pct(total - d.free, total),
    present = d.present !== false;
  return `<article class="panel drive-card ${present ? '' : 'disconnected'}"><div class="drive-title"><div><h3>${esc(d.label || d.name)}</h3><div class="meta">${esc(d.name)} · ${esc(d.device_name)} · ${esc(d.path)}</div></div>${d.offsite ? badge('accepted', present ? 'Off-site copy' : 'Off-site / detached') : badge(present ? 'accepted' : 'offline', present ? (d.external ? 'External' : 'Internal') : 'Disconnected')}</div><div class="drive-capacity"><strong>${d.free == null ? 'Not mounted' : bytes(d.free) + ' free'}</strong><span>${bytes(total)} ${usable ? 'usable' : 'physical'}</span></div><div class="meter"><span data-width="${percent}"></span></div><div class="drive-mounts">${present ? d.volumes?.map((v) => esc(v.mount) + (v.filesystem ? ' · ' + esc(v.filesystem) : '')).join('<br>') || 'No mounted filesystem. Free space is unavailable.' : d.offsite ? 'Normally disconnected; outside lab totals.' : 'Last detected ' + esc(ago(d.last_seen))}${!d.device_online ? '<br>Device is unreachable; showing last known storage.' : ''}</div><button class="device-link" data-device="${esc(d.device_id)}">View ${esc(d.device_name)}</button></article>`;
}
function allocationCard(st) {
  if (!st.total)
    return '<section class="panel allocation"><h2>Lab storage allocation</h2><p class="meta">No mounted lab storage is currently reported.</p></section>';
  const rows = (st.allocation || []).filter((r) => r.total > 0),
    segments = [...rows, { id: 'free', label: 'Free', used: st.free }];
  return `<section class="panel allocation"><div class="allocation-heading"><h2>Lab storage allocation</h2><strong>${bytes(st.used)} used <span class="meta">/ ${bytes(st.total)} usable</span></strong></div><div class="allocation-track" role="img" aria-label="Lab storage use by drive purpose, with free space"><span class="sr-only">${segments.map((r) => esc(r.label) + ': ' + bytes(r.used)).join('; ')}</span>${segments
    .filter((r) => r.used > 0)
    .map(
      (r) =>
        `<span class="allocation-${esc(r.id)}" data-width="${(100 * r.used) / st.total}" title="${esc(r.label)}: ${bytes(r.used)}"></span>`,
    )
    .join(
      '',
    )}</div><div class="allocation-legend">${segments.map((r) => `<div><i class="allocation-${esc(r.id)}"></i><span>${esc(r.label)}</span><strong>${bytes(r.used)}</strong></div>`).join('')}</div><p class="meta">Grouped by each drive’s purpose, including filesystem overhead and reserved space. Mounted filesystems and pools count once; the off-site copy drive is excluded.</p></section>`;
}
function meters() {
  document
    .querySelectorAll('.meter span[data-width],.allocation-track span[data-width]')
    .forEach(
      (el) => (el.style.width = Math.min(100, Math.max(0, Number(el.dataset.width) || 0)) + '%'),
    );
}
function render() {
  if (!state) return;
  window.LabFrog?.update(state);
  const s = state.summary;
  $('#metrics').innerHTML =
    metric('DEVICES ONLINE', `${s.online}<small> / ${s.total}</small>`, 'Physical + virtual') +
    metric(
      'LAB STORAGE',
      esc(bytes(state.storage.used)) + '<small> / ' + esc(bytes(state.storage.total)) + '</small>',
      'Used · ' + state.storage.connected_drives + ' lab drives',
    ) +
    metric(
      'NEED ATTENTION',
      String(s.attention),
      s.attention ? 'Open a device for details' : 'No reported issues',
    );
  const problems = state.devices.filter((d) => d.health !== 'healthy');
  $('#attention').innerHTML = problems.length
    ? `<div class="attention-box"><strong>${problems.length} ${problems.length === 1 ? 'device needs' : 'devices need'} a look</strong><ul>${problems
        .slice(0, 4)
        .map((d) => `<li>${esc(d.name)}: ${esc(d.warnings[0] || d.error || labels[d.health])}</li>`)
        .join('')}</ul></div>`
    : '';
  $('#overviewDevices').innerHTML =
    state.devices
      .filter((d) => d.kind !== 'container')
      .map(card)
      .join('') || '<div class="empty">Discovering your devices…</div>';
  $('#overviewAllocation').innerHTML = allocationCard(state.storage);
  renderDevices();
  renderDrives();
  $('#overviewActivity').innerHTML = activity(state.activity.slice(0, 4));
  $('#allActivity').innerHTML = activity(state.activity);
  const newest = Math.max(0, ...state.devices.map((d) => d.checked_at || 0));
  $('#updated').textContent = newest
    ? 'Checked ' + ago(newest) + ' · every ' + state.refresh_interval + 's'
    : 'Discovering devices';
  if (deviceOpen && $('#deviceDialog').open) renderDevice(deviceOpen);
  window.commandTerminal?.updateDevices(state.devices);
  meters();
}
function renderDevices() {
  if (!state) return;
  const q = $('#deviceSearch').value.toLowerCase();
  const ds = state.devices.filter(
    (d) =>
      (!needsAttention || d.health !== 'healthy') &&
      (d.name + ' ' + d.ip + ' ' + d.role).toLowerCase().includes(q),
  );
  $('#allDevices').innerHTML =
    ds.map(card).join('') || '<div class="empty">No matching devices.</div>';
}
function renderDrives() {
  if (!state) return;
  const st = state.storage;
  $('#storageSummary').innerHTML =
    metric('USED', esc(bytes(st.used)), 'of ' + bytes(st.total) + ' usable') +
    metric('FREE', esc(bytes(st.free)), 'Off-site copy excluded') +
    metric(
      'LAB CAPACITY',
      esc(bytes(st.physical_total)),
      st.connected_drives +
        ' physical drives' +
        (st.missing_drives ? ' · ' + st.missing_drives + ' disconnected' : ''),
    );
  $('#storageAllocation').innerHTML = allocationCard(st);
  const q = $('#driveSearch').value.toLowerCase();
  const shown = state.drives.filter((d) =>
    ((d.label || '') + ' ' + d.name + ' ' + d.device_name + ' ' + d.path).toLowerCase().includes(q),
  );
  $('#allDrives').innerHTML =
    shown
      .filter((d) => !d.offsite)
      .map(driveCard)
      .join('') || '<div class="empty">No matching lab drives. Discovery runs automatically.</div>';
  const offsite = shown.filter((d) => d.offsite);
  $('#offsiteSection').hidden = !offsite.length;
  $('#offsiteDrives').innerHTML = offsite.map(driveCard).join('');
}
function setTab(name) {
  tab = name;
  document.querySelectorAll('.page').forEach((p) => (p.hidden = p.id !== name));
  document
    .querySelectorAll('.bottom-nav button')
    .forEach((b) => {
      b.classList.toggle('active', b.dataset.tab === name);
      b.setAttribute('aria-current', b.dataset.tab === name ? 'page' : 'false');
    });
  window.scrollTo(0, 0);
  window.commandTerminal?.tabChanged(name);
}
function firewallRow(f = {}) {
  const status = f.status || 'unknown',
    names = {
      active: 'Active',
      inactive: 'Inactive',
      unknown: 'Not reported',
      unconfigured: 'Not locally configured',
    };
  return `<h3>Firewall</h3><div class="detail-row"><div>${esc(f.manager || 'Not reported')}<div class="meta">${esc(f.detail || 'Firewall telemetry is unavailable.')}</div></div><div>${badge(status === 'active' ? 'healthy' : status === 'inactive' ? 'attention' : 'unreported', names[status] || 'Not reported')}</div></div>`;
}
function renderDevice(id) {
  const d = state.devices.find((d) => d.id === id);
  if (!d) return;
  const ram = d.memory_total ? pct(d.memory_used, d.memory_total) + '%' : '—';
  $('#deviceContent').innerHTML =
    `<div class="modal-head"><div><span class="eyebrow">${esc(d.role)}</span><h2>${esc(d.name)}</h2><div class="meta">${esc(d.ip)} · ${esc(d.os || 'Network device')}</div></div><button class="icon-button" data-close="deviceDialog" aria-label="Close device details">×</button></div><div class="modal-body"><div class="metrics">${metric('CPU', d.cpu == null ? '—' : Math.round(d.cpu) + '%')}${metric('RAM', ram)}${metric('UPTIME', esc(uptime(d.uptime)))}</div>${badge(d.health)} ${botStatus(d)}${d.warnings.map((w) => `<p class="meta">${esc(w)}</p>`).join('')}${d.error ? `<p class="meta">${esc(d.error)}</p>` : ''}${firewallRow(d.firewall)}${d.drives?.length ? '<h3>Connected drives</h3>' + d.drives.map((x) => `<div class="detail-row"><div>${esc(x.label || x.name)}<div class="meta">${x.offsite ? 'Off-site copy · ' : ''}${esc(x.path)} · ${x.external ? 'External' : 'Internal'}</div></div><div>${x.present === false ? 'Disconnected' : x.free == null ? 'Not mounted' : bytes(x.free) + ' free'}</div></div>`).join('') : ''}${d.filesystems?.length ? '<h3>Mounted storage</h3>' + d.filesystems.map((v) => `<div class="detail-row"><div>${esc(v.mount)}<div class="meta">${d.kind === 'container' ? 'Shared or allocated storage; excluded from physical totals' : ''}</div></div><div>${bytes(v.free)} free</div></div>`).join('') : ''}${d.services?.length ? '<h3>Services</h3>' + d.services.map((v) => `<div class="detail-row"><div>${esc(v.id)}<div class="meta">${esc(v.detail)}</div></div><div class="service-control">${badge(v.status === 'active' ? 'healthy' : 'attention', v.status)}${v.restartable ? `<button class="small-button" data-control="restart:${esc(v.id)}" data-target="${esc(d.id)}">Restart</button>` : ''}</div></div>`).join('') : ''}${d.terminal_available ? `<button class="primary full open-terminal" data-terminal="${esc(d.id)}">Open terminal</button>` : ''}<h3>Device controls</h3>${d.actions.length ? d.actions.map((a) => `<button class="danger full" data-control="${esc(a.id)}" data-target="${esc(d.id)}">${esc(a.label)}</button>`).join('') : '<p class="meta">Monitoring is available. Remote restart is not configured for this device.</p>'}<p class="meta">Last checked ${esc(ago(d.checked_at))}. ${d.online ? 'Last seen ' + esc(ago(d.last_seen)) + '.' : ''}</p></div>`;
  meters();
}
async function prepare(ident, action) {
  try {
    confirmation = await api('/api/actions/prepare', { device: ident, action });
    $('#confirmTitle').textContent = confirmation.title;
    $('#confirmWarning').textContent = confirmation.warning;
    $('#confirmError').textContent = '';
    $('#confirmAction').disabled = false;
    $('#confirmAction').textContent = action === 'start' ? 'Confirm start' : 'Confirm restart';
    $('#confirmDialog').showModal();
  } catch (e) {
    toast(e.message);
  }
}
async function refresh() {
  clearTimeout(pollTimer);
  if ($('#app').hidden) return;
  try {
    state = await api('/api/status');
    $('#connection').textContent = state.devices.length ? 'Live' : 'Discovering';
    $('#connection').classList.remove('stale');
    $('#offline').hidden = true;
    render();
  } catch (e) {
    window.LabFrog?.stale();
    $('#connection').textContent = 'Reconnecting';
    $('#connection').classList.add('stale');
    $('#offline').hidden = false;
  }
  if (!$('#app').hidden) pollTimer = setTimeout(refresh, 10000);
}
$('#loginForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const b = e.target.querySelector('button');
  b.disabled = true;
  $('#loginError').textContent = '';
  try {
    const r = await api('/api/login', { code: $('#code').value });
    csrf = r.csrf;
    $('#code').value = '';
    showApp();
  } catch (e) {
    $('#loginError').textContent = e.message;
  } finally {
    b.disabled = false;
  }
});
document.addEventListener('click', (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  if (b.dataset.tab) setTab(b.dataset.tab);
  if (b.dataset.device) {
    deviceOpen = b.dataset.device;
    renderDevice(deviceOpen);
    if (!$('#deviceDialog').open) $('#deviceDialog').showModal();
  }
  if (b.dataset.close) $('#' + b.dataset.close).close();
  if (b.dataset.control) prepare(b.dataset.target, b.dataset.control);
});
$('#attentionFilter').onclick = () => {
  needsAttention = !needsAttention;
  $('#attentionFilter').setAttribute('aria-pressed', String(needsAttention));
  renderDevices();
};
$('#deviceSearch').oninput = renderDevices;
$('#driveSearch').oninput = renderDrives;
$('#cancelAction').onclick = () => {
  $('#confirmDialog').close();
  confirmation = null;
};
$('#confirmAction').onclick = async () => {
  if (!confirmation) return;
  $('#confirmAction').disabled = true;
  try {
    const r = await api('/api/actions/execute', { token: confirmation.token });
    $('#confirmDialog').close();
    toast(r.message);
    confirmation = null;
    setTimeout(refresh, 1500);
  } catch (e) {
    $('#confirmError').textContent = e.message;
    $('#confirmAction').disabled = false;
  }
};
$('#logout').onclick = async () => {
  try {
    await api('/api/logout', {});
    showLogin();
  } catch (e) {
    if (serviceView.open) viewerNote('Lock failed. Check the connection and try again.');
    else toast(e.message);
  }
};
$('#theme').onclick = () => {
  const dark = document.documentElement.classList.toggle('theme-dark');
  localStorage.setItem('homelab-theme', dark ? 'dark' : 'light');
  document.querySelector('meta[name=theme-color]').content = dark ? '#090b12' : '#f6f7ff';
};
if (localStorage.getItem('homelab-theme') === 'light')
  document.documentElement.classList.remove('theme-dark');
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !$('#app').hidden) refresh();
});
const servicesButton = $('#services-toggle'),
  servicesMenu = $('#services-menu');
function setServicesOpen(open, restoreFocus = false) {
  servicesMenu.hidden = !open;
  servicesButton.setAttribute('aria-expanded', String(open));
  if (!open && restoreFocus) servicesButton.focus();
}
servicesButton.onclick = () => setServicesOpen(servicesMenu.hidden);
servicesButton.onkeydown = (e) => {
  if (e.key === 'ArrowDown') {
    e.preventDefault();
    setServicesOpen(true);
    servicesMenu.querySelector('a').focus();
  }
};
const serviceView = $('#service-view'),
  serviceFrame = serviceView.querySelector('iframe');
servicesMenu.addEventListener('click', (event) => {
  const link = event.target.closest('a');
  if (!link) return;
  setServicesOpen(false);
  const inApp = link.origin === location.origin || link.href === 'https://@@address.media@@/lapi/embedded';
  if (
    !link.matches('.service-custom') ||
    !inApp ||
    event.metaKey ||
    event.ctrlKey ||
    event.shiftKey ||
    event.altKey
  )
    return;
  event.preventDefault();
  serviceFrame.title = link.lastElementChild.textContent;
  const glyph = link.querySelector('svg');
  $('#viewer-name').replaceChildren(...(glyph ? [glyph.cloneNode(true)] : []), serviceFrame.title);
  serviceView.dataset.app = link.pathname;
  viewerNote('Opening ' + serviceFrame.title + '…');
  serviceView.showModal();
  const shared = ['/backup/', '/sentinal/', '/magnet/', '/tv/', '/i3mation/'].includes(link.pathname);
  serviceFrame.contentWindow.location.replace(shared ? '/command' + link.pathname : link.href);
});
function viewerNote(message) {
  $('#viewer-note').textContent = message;
  $('#viewer-note').hidden = !message;
}
let lockTimer;
function lockDashboard() {
  clearTimeout(lockTimer);
  lockTimer = null;
  $('#logout').click();
}
$('#viewer-lock').onclick = () => {
  if (serviceView.dataset.app === '/lapi/embedded') {
    // Give the HTTPS console time to revoke both sessions before unloading it.
    viewerNote('Locking…');
    serviceFrame.contentWindow.postMessage('lock-lapi', 'https://@@address.media@@');
    clearTimeout(lockTimer);
    lockTimer = setTimeout(lockDashboard, 3500);
  } else {
    lockDashboard();
  }
};
serviceFrame.addEventListener('load', () => {
  if (!serviceView.open) return;
  const doc = serviceFrame.contentDocument;
  if (doc?.location.href === 'about:blank') return;
  viewerNote('');
  if (doc && /^\/command\/(backup|sentinal|tv|magnet|i3mation)\//.test(doc.location.pathname)) {
    doc.documentElement.classList.add('in-viewer');
  }
});
// LAPI is on HTTPS. Only answer the current viewer, never a sibling frame.
window.addEventListener('message', async (event) => {
  if (
    event.origin !== 'https://@@address.media@@' ||
    event.source !== serviceFrame.contentWindow ||
    !serviceView.open
  )
    return;
  if (serviceView.dataset.app !== '/lapi/embedded') return;
  if (event.data === 'lapi-locked') return lockDashboard();
  if (event.data !== 'lapi-ready') return;
  let ticket = null;
  try {
    ({ ticket } = await api('/api/lapi-ticket', {}));
  } catch {}
  if (serviceView.open) event.source.postMessage({ type: 'lapi-login', ticket }, event.origin);
});
$('#service-back').onclick = () => serviceView.close();
serviceView.onclose = () => {
  if (lockTimer) lockDashboard();
  // Unload the app, including any active TV player, without losing dashboard state.
  serviceFrame.contentWindow.location.replace('about:blank');
  if (!$('#app').hidden) servicesButton.focus();
};
document.addEventListener('click', (e) => {
  if (!e.target.closest('.service-launcher')) setServicesOpen(false);
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && !servicesMenu.hidden) {
    e.preventDefault();
    setServicesOpen(false, true);
  }
});
(async () => {
  try {
    const s = await api('/api/session');
    csrf = s.csrf || '';
    s.authenticated ? showApp() : showLogin();
  } catch {
    showLogin();
    $('#loginError').textContent =
      'Cannot reach your command center. Check Tailscale and try again.';
  }
})();
