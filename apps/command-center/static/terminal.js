'use strict';
(() => {
  let terminal,
    fit,
    active = null,
    generation = 0,
    ctrl = false,
    resizeTimer;
  let writeQueue = Promise.resolve(),
    deviceSignature = '';
  const screen = $('#terminalScreen'),
    workspace = $('#terminalWorkspace');
  const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const status = (text) => ($('#terminalStatus').textContent = text);
  const controls = () => {
    $('#terminalDisconnect').disabled = !active?.connected;
    $('#terminalConnect').disabled = !!active?.connecting;
    $('#terminalConnect').textContent = active?.connecting ? 'Connecting…' : 'Connect';
  };
  function setCtrl(value) {
    ctrl = value;
    $('#terminalCtrl').setAttribute('aria-pressed', String(value));
  }
  function encode(text) {
    return btoa(String.fromCharCode(...new TextEncoder().encode(text)));
  }
  function sendInput(text) {
    if (!active?.connected) return;
    const current = active,
      id = current.id;
    // Preserve keystroke order and split large pastes at Unicode boundaries.
    let chunks = [],
      part = '',
      bytes = 0;
    for (const character of text) {
      const n = new TextEncoder().encode(character).length;
      if (bytes + n > 8192) {
        chunks.push(part);
        part = '';
        bytes = 0;
      }
      part += character;
      bytes += n;
    }
    if (part) chunks.push(part);
    for (const chunk of chunks) {
      writeQueue = writeQueue
        .then(async () => {
          const deadline = Date.now() + 15000;
          while (!current.ready && current.connected && Date.now() < deadline) await pause(60);
          if (!current.connected || !current.ready) throw Error('Wait for the shell to connect.');
          return api('/api/terminal/input', { id, data: encode(chunk) });
        })
        .catch((error) => {
          if (active?.id === id) status(error.message);
        });
    }
  }
  function ensureTerminal() {
    if (terminal) return;
    terminal = new Terminal({
      cursorBlink: true,
      fontSize: 14,
      fontFamily: 'Menlo, Monaco, Consolas, monospace',
      scrollback: 5000,
      allowProposedApi: false,
      theme: {
        background: '#080c14',
        foreground: '#e2e8f0',
        cursor: '#63e1ea',
        selectionBackground: '#315868',
      },
    });
    fit = new FitAddon.FitAddon();
    terminal.loadAddon(fit);
    terminal.open(screen);
    terminal.onData((data) => {
      if (ctrl) {
        if (data.length === 1)
          data = data === '?' ? '\x7f' : String.fromCharCode(data.toUpperCase().charCodeAt(0) & 31);
        setCtrl(false);
      }
      sendInput(data);
    });
    new ResizeObserver(() => scheduleLayout()).observe(workspace);
    window.addEventListener('resize', scheduleLayout);
    window.visualViewport?.addEventListener('resize', scheduleLayout);
  }
  function scheduleLayout() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(layout, 80);
  }
  function layout() {
    if (!terminal || tab !== 'terminal' || $('#app').hidden) return;
    const viewport = window.visualViewport?.height || window.innerHeight;
    const height = Math.max(
      150,
      Math.min(650, viewport - workspace.getBoundingClientRect().top - 180),
    );
    workspace.style.height = height + 'px';
    fit.fit();
    if (active?.connected) {
      const cols = Math.max(20, Math.min(500, terminal.cols)),
        rows = Math.max(5, Math.min(200, terminal.rows));
      if (active.cols !== cols || active.rows !== rows) {
        active.cols = cols;
        active.rows = rows;
        api('/api/terminal/resize', { id: active.id, cols, rows }).catch((error) => {
          if (active?.connected) status(error.message);
        });
      }
    }
  }
  async function readOutput(token) {
    let retry = 1000;
    while (token === generation && active?.connected) {
      if (document.hidden || tab !== 'terminal') {
        await pause(700);
        continue;
      }
      const current = active;
      try {
        const result = await api(
          '/api/terminal/read?' + new URLSearchParams({ id: current.id, cursor: current.cursor }),
        );
        if (token !== generation) return;
        if (result.reset) {
          terminal.reset();
          terminal.writeln('[Earlier output is no longer available.]');
        }
        if (result.data) {
          current.ready = true;
          const bytes = Uint8Array.from(atob(result.data), (c) => c.charCodeAt(0));
          await new Promise((resolve) => terminal.write(bytes, resolve));
        }
        if (token !== generation) return;
        current.cursor = result.cursor;
        retry = 1000;
        if (result.closed) {
          current.connected = false;
          controls();
          status('Disconnected · choose Connect to open another shell.');
          break;
        }
        status('Connected · ' + current.name);
      } catch (error) {
        if (token !== generation) return;
        if (error.status === 400 || error.status === 401) {
          current.connected = false;
          controls();
          status(error.message);
          break;
        }
        status('Connection interrupted · reconnecting to your shell…');
        await pause(retry);
        retry = Math.min(10000, retry * 2);
      }
    }
  }
  async function open(ident) {
    if (!ident) return status('Choose a device first.');
    if ($('#deviceDialog').open) $('#deviceDialog').close();
    setTab('terminal');
    ensureTerminal();
    terminal.focus();
    const token = ++generation;
    const name = state?.devices.find((d) => d.id === ident)?.name || ident;
    active = { device: ident, name, connecting: true, connected: false };
    controls();
    $('#terminalDevice').value = ident;
    $('#terminalPlaceholder').hidden = true;
    terminal.reset();
    layout();
    status('Connecting to ' + name + '…');
    try {
      const cols = Math.max(20, terminal.cols),
        rows = Math.max(5, terminal.rows);
      const result = await api('/api/terminal/open', { device: ident, cols, rows });
      if (token !== generation) return;
      active = {
        id: result.id,
        resumed: result.resumed,
        device: ident,
        name,
        cursor: 0,
        connecting: false,
        connected: true,
        ready: false,
        cols,
        rows,
      };
      controls();
      status((result.resumed ? 'Resuming' : 'Connecting') + ' · ' + name);
      layout();
      readOutput(token);
    } catch (error) {
      if (token === generation) {
        active = null;
        controls();
        status(error.message);
      }
    }
  }
  // Accept one draft only from the i3mation window that opened this tab.
  // It stays in memory and requires a user submission in this terminal.
  function requestDraft(available) {
    const source = window.opener;
    if (location.hash !== '#i3mation' || !source) return;
    history.replaceState(null, '', location.pathname);
    async function receive(event) {
      if (event.source !== source || event.origin !== location.origin ||
          event.data?.type !== 'i3mation-draft') return;
      window.removeEventListener('message', receive);
      if (!['/i3mation/', '/command/i3mation/'].includes(source.location.pathname)) return;
      const { device, text } = event.data;
      if (typeof text !== 'string' || !text.trim() || text.length > 2048 || /[\x00-\x1f\x7f]/.test(text)) {
        toast('Enter one line of plain text.');
        return;
      }
      if (!available.some(d => d.id === device)) {
        toast('Terminal unavailable for this device.');
        return;
      }
      await open(device);
      if (!active?.connected || active.device !== device) return;
      const dialog = $('#terminalPasteDialog');
      const title = dialog.querySelector('h2');
      const submit = dialog.querySelector('[type=submit]');
      draftSession = active;
      const privilege = device === 'proxmox' || device.startsWith('ct-') ? ' · root' : '';
      title.textContent = 'Send to ' + active.name + ' (' + device + ')' + privilege;
      if (active.resumed) title.textContent += ' · existing session';
      submit.textContent = 'Send command';
      $('#terminalPasteText').value = text;
      dialog.showModal();
    }
    window.addEventListener('message', receive);
    source.postMessage('i3mation-ready', location.origin);
  }

  function updateDevices(devices) {
    const available = devices.filter((d) => d.terminal_available);
    const signature = JSON.stringify(available.map((d) => [d.id, d.name, d.online]));
    if (signature === deviceSignature) return;
    deviceSignature = signature;
    const select = $('#terminalDevice'),
      selected = select.value;
    select.replaceChildren(new Option('Choose a device', ''));
    for (const device of available)
      select.append(new Option(device.name + (device.online ? '' : ' · offline'), device.id));
    select.value = selected;
    requestDraft(available);
  }
  $('#terminalForm').onsubmit = (event) => {
    event.preventDefault();
    open($('#terminalDevice').value);
  };
  $('#terminalDisconnect').onclick = async () => {
    if (!active?.id) return;
    const current = active;
    try {
      await api('/api/terminal/close', { id: current.id });
      if (active === current) {
        generation++;
        current.connected = false;
        controls();
        status('Disconnected.');
      }
    } catch (error) {
      status(error.message);
    }
  };
  $('#terminalFocus').onclick = () => terminal?.focus();
  $('#terminalCtrl').onclick = () => {
    setCtrl(!ctrl);
    terminal?.focus();
  };
  const keys = {
    tab: '\t',
    esc: '\x1b',
    up: '\x1b[A',
    down: '\x1b[B',
    left: '\x1b[D',
    right: '\x1b[C',
  };
  $('#terminalKeys').addEventListener('click', (event) => {
    const button = event.target.closest('[data-key]');
    if (button) {
      sendInput(keys[button.dataset.key]);
      terminal?.focus();
    }
  });
  let draftSession = null;
  $('#terminalPasteDialog').addEventListener('close', () => {
    draftSession = null;
    $('#terminalPasteText').setCustomValidity('');
    $('#terminalPasteText').value = '';
    $('#terminalPasteDialog h2').textContent = 'Paste into terminal';
    $('#terminalPasteDialog [type=submit]').textContent = 'Paste';
  });
  $('#terminalPaste').onclick = () => {
    if (!active?.connected) return;
    $('#terminalPasteText').value = '';
    $('#terminalPasteDialog').showModal();
  };
  $('#terminalPasteText').oninput = e => e.target.setCustomValidity('');
  $('#terminalPasteForm').onsubmit = (event) => {
    event.preventDefault();
    const text = $('#terminalPasteText').value;
    if (draftSession) {
      if (active !== draftSession || !active.connected) return toast('Terminal disconnected.');
      if (!text.trim() || text.length > 2048 || /[\x00-\x1f\x7f]/.test(text)) {
        $('#terminalPasteText').setCustomValidity('Enter a single command.');
        $('#terminalPasteText').reportValidity();
        return;
      }
      $('#terminalPasteDialog').close();
      setCtrl(false);
      sendInput(text + '\r');
      terminal.focus();
      return;
    }
    $('#terminalPasteDialog').close();
    setCtrl(false);
    terminal?.paste(text);
    terminal?.focus();
  };
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-terminal]');
    if (button) open(button.dataset.terminal);
  });
  window.commandTerminal = {
    updateDevices,
    tabChanged: (name) => {
      if (name === 'terminal') scheduleLayout();
    },
    locked: () => {
      generation++;
      active = null;
      setCtrl(false);
      terminal?.reset();
      controls();
      status('Choose a device to open a shell.');
      $('#terminalPlaceholder').hidden = false;
      if ($('#terminalPasteDialog').open) $('#terminalPasteDialog').close();
    },
  };
  if (state) updateDevices(state.devices);
})();
