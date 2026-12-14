'use strict';
const $ = (s) => document.querySelector(s),
  video = $('#video');
let guide = null,
  selected = null,
  viewer = null,
  hls = null,
  streamURL = null,
  guideTimer = null,
  heartbeat = null,
  tuningSerial = 0,
  clockDelta = 0,
  attaching = null;
const now = () => Date.now() / 1000 + clockDelta;
const time = (t) =>
  new Date(t * 1000).toLocaleTimeString(undefined, {
    timeZone: '@@site.timezone@@',
    hour: 'numeric',
    minute: '2-digit',
  });
const element = (tag, text, cls) => {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
};
async function api(path, data) {
  const r = await fetch('./api/' + path, {
    credentials: 'same-origin',
    method: data ? 'POST' : 'GET',
    headers: data ? { 'Content-Type': 'application/json' } : {},
    body: data ? JSON.stringify(data) : undefined,
  });
  const x = await r.json();
  if (!r.ok) {
    if (r.status === 401 && path !== 'login') showLogin();
    throw new Error(x.error || 'Unable to connect');
  }
  return x;
}
function current(c) {
  return c?.programs.find((p) => p.start <= now() && p.end > now());
}
function label(p) {
  return p.show || p.title;
}
function subtitle(p) {
  const detail = p.show
    ? [
        (p.season ? 'S' + String(p.season).padStart(2, '0') : '') +
          (p.episode ? ' E' + String(p.episode).padStart(2, '0') : ''),
        p.title,
      ]
        .filter(Boolean)
        .join(' · ')
    : p.year || '';
  return (
    (p.event ? p.event + ' · ' : '') +
    detail +
    (p.rating
      ? ' · ' +
        (p.rating_source?.startsWith('series ') ? 'SERIES ' : '') +
        Number(p.rating).toFixed(1) +
        '/10'
      : '')
  );
}
function selectedChannel() {
  return guide?.channels.find((c) => c.id === selected);
}
function updateInfo() {
  if (!guide) return;
  $('#clock').textContent = time(now());
  const c = selectedChannel();
  if (!c) return;
  const p = current(c);
  $('#channel-number').textContent = String(c.number).padStart(2, '0');
  $('#channel-name').textContent = c.name;
  $('#channel-bug').textContent = String(c.number).padStart(2, '0') + ' ' + c.name + '\ni3 TV';
  $('#watch').disabled = !p;
  if (!p) {
    $('#now-title').textContent = 'Nothing scheduled';
    $('#now-subtitle').textContent = 'This library has no playable titles.';
    return;
  }
  $('#now-title').textContent = label(p);
  $('#now-subtitle').textContent = subtitle(p);
  $('#now-time').textContent = time(p.start) + ' – ' + time(p.end);
  $('#now-progress').style.width =
    Math.max(0, Math.min(1, (now() - p.start) / (p.end - p.start))) * 100 + '%';
  const next = c.programs.find((x) => x.start >= p.end);
  $('#next-title').textContent = next ? label(next) : 'Tomorrow’s lineup';
  $('#next-time').textContent = next
    ? time(next.start) + (next.show ? ' · ' + next.title : '')
    : 'A new day of television.';
}
function renderGuide() {
  const scroll = $('#guide-scroll'),
    old = scroll.scrollLeft,
    grid = $('#guide-grid');
  grid.replaceChildren();
  const origin = Math.floor(now() / 1800) * 1800,
    total = Math.max(1800, guide.end - origin),
    width = (total / 60) * 3;
  const header = element('div', undefined, 'time-row');
  header.append(element('div', 'CHANNEL', 'time-corner'));
  for (let t = origin; t < guide.end; t += 1800)
    header.append(element('div', time(t), 'time-cell'));
  grid.append(header);
  for (const c of guide.channels) {
    const row = element('div', undefined, 'guide-row'),
      button = element(
        'button',
        undefined,
        'channel-cell' + (c.id === selected ? ' selected' : ''),
      );
    button.append(element('b', String(c.number).padStart(2, '0')), element('span', c.name));
    button.onclick = () => select(c.id, true);
    const programs = element('div', undefined, 'programmes');
    programs.style.width = width + 'px';
    for (const p of c.programs) {
      if (p.end <= origin || p.start >= guide.end) continue;
      const tile = element(
        'button',
        undefined,
        'program' + (p.start <= now() && p.end > now() ? ' now' : '') + (p.event ? ' event' : ''),
      );
      tile.style.left = ((Math.max(origin, p.start) - origin) / 60) * 3 + 'px';
      tile.style.width = ((Math.min(p.end, guide.end) - Math.max(origin, p.start)) / 60) * 3 + 'px';
      tile.append(
        element('span', label(p), 'show'),
        element(
          'small',
          time(p.start) + (p.event ? ' · ' + p.event : '') + (p.show ? ' · ' + p.title : ''),
        ),
      );
      tile.title = label(p) + ' · ' + subtitle(p) + ' · ' + time(p.start) + ' – ' + time(p.end);
      tile.onclick = () => {
        if (p.start <= now() && p.end > now()) select(c.id, true);
        else {
          $('#program-title').textContent = label(p);
          $('#program-subtitle').textContent = subtitle(p);
          $('#program-time').textContent = c.name + ' · ' + time(p.start) + ' – ' + time(p.end);
          $('#program-dialog').showModal();
        }
      };
      programs.append(tile);
    }
    if (!c.programs.length)
      programs.append(element('div', 'No playable titles in this library.', 'empty-channel'));
    row.append(button, programs);
    grid.append(row);
  }
  scroll.scrollLeft = old;
  $('#guide-date').textContent = new Date(guide.start * 1000).toLocaleDateString(undefined, {
    timeZone: '@@site.timezone@@',
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  });
  $('#channel-count').textContent = guide.channels.length + ' CHANNELS · YOUR LIBRARY, ON THE AIR';
}
function setGuide(data) {
  guide = data;
  clockDelta = guide.now - Date.now() / 1000;
  if (!guide.channels.some((c) => c.id === selected))
    selected = selected
      ? (guide.channels.find((c) => c.id === 'misc') || guide.channels[0])?.id
      : guide.channels[0]?.id;
  renderGuide();
  updateInfo();
  const d = guide.discovery;
  $('#catalog-status').textContent = d?.updated
    ? 'PLEX SYNCED ' +
      time(d.updated) +
      (d.new_items ? ' · ' + d.new_items + ' NEW · REGENERATE TO ADD' : ' · TIMES MOUNTAIN')
    : 'AUTO-DISCOVERY ON · TIMES MOUNTAIN';
}
async function loadGuide() {
  setGuide(await api('guide'));
}
function select(id, watch = false) {
  selected = id;
  renderGuide();
  updateInfo();
  if (watch) {
    if (current(selectedChannel())) tune();
    else {
      powerOff();
      $('#play-status').textContent = 'No playable titles on this channel.';
    }
  }
}
function destroyPlayer() {
  if (hls) {
    hls.destroy();
    hls = null;
  }
  video.pause();
  video.removeAttribute('src');
  video.load();
  streamURL = null;
}
async function attach(url, serial) {
  if (url === streamURL || url === attaching) return;
  attaching = url;
  try {
    await attachStream(url, serial);
  } finally {
    if (attaching === url) attaching = null;
  }
}
async function attachStream(url, serial) {
  if (url === streamURL) return;
  destroyPlayer();
  $('#tuning').hidden = false;
  for (let attempt = 0; attempt < 45; attempt++) {
    if (serial !== tuningSerial) return;
    const r = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (r.ok) break;
    if (r.status === 401) {
      showLogin();
      return;
    }
    if (r.status !== 425 && r.status !== 409) throw new Error('Unable to start this channel');
    if (attempt === 44) throw new Error('Channel is taking too long to tune. Try again.');
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  if (serial !== tuningSerial) return;
  streamURL = url;
  $('#screen-idle').hidden = true;
  $('#channel-bug').hidden = false;
  $('#off').hidden = false;
  $('#signal').textContent = 'ON AIR';
  if (video.canPlayType('application/vnd.apple.mpegurl')) {
    video.src = url;
  } else if (window.Hls && Hls.isSupported()) {
    hls = new Hls({ liveSyncDurationCount: 1, maxBufferLength: 8, backBufferLength: 0 });
    hls.loadSource(url);
    hls.attachMedia(video);
    hls.on(Hls.Events.ERROR, (_, e) => {
      if (e.fatal && viewer) {
        streamURL = null;
        $('#play-status').textContent = 'Signal interrupted. Retuning…';
      }
    });
  } else throw new Error('This browser cannot play the TV stream');
  video.play().catch(() => {
    $('#play-status').textContent = 'Ready—press play on the TV.';
    $('#tuning').hidden = true;
  });
}
async function heartbeatTick() {
  if (!viewer) return;
  try {
    const ticket = await api('tune', { channel: selected, viewer });
    viewer = ticket.viewer;
    await attach(ticket.stream, tuningSerial);
  } catch (e) {
    $('#play-status').textContent = e.message;
  }
}
async function tune() {
  const serial = ++tuningSerial;
  $('#play-status').textContent = 'Joining the live broadcast…';
  $('#tuning').hidden = false;
  try {
    const ticket = await api('tune', { channel: selected, viewer });
    if (serial !== tuningSerial) return;
    viewer = ticket.viewer;
    clearInterval(heartbeat);
    heartbeat = setInterval(heartbeatTick, 8000);
    await attach(ticket.stream, serial);
    if (serial === tuningSerial && streamURL) {
      const edge = hls?.liveSyncPosition;
      if (Number.isFinite(edge)) video.currentTime = edge;
      else if (video.seekable.length)
        video.currentTime = Math.max(
          video.seekable.start(video.seekable.length - 1),
          video.seekable.end(video.seekable.length - 1) - 2,
        );
      video.play().catch(() => ($('#play-status').textContent = 'Ready—press play on the TV.'));
    }
  } catch (e) {
    if (serial === tuningSerial) {
      $('#play-status').textContent = e.message;
      $('#tuning').hidden = true;
    }
  }
}
function powerOff() {
  ++tuningSerial;
  clearInterval(heartbeat);
  heartbeat = null;
  const old = viewer;
  viewer = null;
  destroyPlayer();
  $('#screen-idle').hidden = false;
  $('#channel-bug').hidden = true;
  $('#tuning').hidden = true;
  $('#off').hidden = true;
  $('#signal').textContent = 'STANDBY';
  $('#play-status').textContent = '';
  if (old)
    fetch('./api/leave', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ viewer: old }),
      keepalive: true,
    }).catch(() => {});
}
function showLogin() {
  powerOff();
  clearInterval(guideTimer);
  $('#login').hidden = false;
  $('#app').hidden = true;
}
async function openApp() {
  $('#login').hidden = true;
  $('#app').hidden = false;
  await loadGuide().catch((e) => ($('#play-status').textContent = e.message));
  clearInterval(guideTimer);
  guideTimer = setInterval(
    () => loadGuide().catch((e) => ($('#play-status').textContent = e.message)),
    30000,
  );
}
$('#login-form').onsubmit = async (e) => {
  e.preventDefault();
  const b = e.target.querySelector('button');
  b.disabled = true;
  $('#login-error').textContent = '';
  try {
    await api('login', { code: $('#code').value });
    $('#code').value = '';
    await openApp();
  } catch (err) {
    $('#login-error').textContent = err.message;
  } finally {
    b.disabled = false;
  }
};
$('#lock').onclick = async () => {
  powerOff();
  try {
    await api('logout', {});
  } finally {
    showLogin();
  }
};
$('#regenerate').onclick = async () => {
  const button = $('#regenerate'),
    watching = !!viewer;
  button.disabled = true;
  button.textContent = 'BUILDING…';
  try {
    setGuide(await api('regenerate', {}));
    $('#play-status').textContent = 'Fresh lineup ready.';
    if (watching) await tune();
  } catch (e) {
    $('#play-status').textContent = e.message;
  } finally {
    button.disabled = false;
    button.textContent = 'REGENERATE';
  }
};
$('#watch').onclick = tune;
$('#off').onclick = powerOff;
for (const [button, direction] of [
  ['#previous', -1],
  ['#next', 1],
])
  $(button).onclick = () => {
    if (!guide?.channels.length) return;
    const i = guide.channels.findIndex((c) => c.id === selected);
    select(
      guide.channels[(i + direction + guide.channels.length) % guide.channels.length].id,
      true,
    );
  };
$('#jump-now').onclick = () => $('#guide-scroll').scrollTo({ left: 0, behavior: 'smooth' });
$('#close-dialog').onclick = () => $('#program-dialog').close();
video.onerror = () => {
  if (viewer) {
    streamURL = null;
    $('#play-status').textContent = 'Signal interrupted. Retuning…';
  }
};
video.onplaying = () => {
  $('#tuning').hidden = true;
  $('#play-status').textContent = 'LIVE · ' + selectedChannel()?.name;
};
video.onwaiting = () => {
  if (viewer) $('#tuning').hidden = false;
};
window.addEventListener('pagehide', powerOff);
window.addEventListener('pageshow', (e) => {
  if (e.persisted)
    api('session')
      .then((x) => (x.authenticated ? openApp() : showLogin()))
      .catch(showLogin);
});
setInterval(updateInfo, 1000);
(async () => {
  try {
    const s = await api('session');
    if (s.authenticated) await openApp();
    else showLogin();
  } catch (e) {
    showLogin();
    $('#login-error').textContent = e.message;
  }
})();
