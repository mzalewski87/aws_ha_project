// Web shell: a diagram of the hosts (internet -> firewall pair -> Transit Gateway -> VPCs) whose host
// nodes open an xterm.js terminal bridged over a WebSocket to an AWS Session Manager session
// (shell_core.py). Messages to the server are JSON: {t:"i", d:text} keystrokes, {t:"r", c, r}
// resize, {t:"p"} keep-alive. The same script drives the stand-alone terminal tab (/shell/t/<id>).
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  var META = {};
  try { META = JSON.parse($('shell-data').textContent) || {}; } catch (e) { META = {}; }
  var TARGETS = META.targets || [];
  var usable = !!(META.fresh && META.assets);
  var term = null, fit = null, ws = null, ping = null, current = null, wanted = false;

  // ---- preferences (this browser only) -------------------------------------------------------
  var THEMES = {
    panw: {label: 'Dark (default)', t: {background: '#141414', foreground: '#e6e9ee', cursor: '#fa582d', selectionBackground: '#fa582d55'}},
    light: {label: 'Light', t: {background: '#fbfbfa', foreground: '#1f2328', cursor: '#c2410c', selectionBackground: '#c2410c33',
      black: '#24292f', red: '#cf222e', green: '#116329', yellow: '#7d4e00', blue: '#0969da', magenta: '#8250df', cyan: '#1b7c83', white: '#6e7781',
      brightBlack: '#57606a', brightRed: '#a40e26', brightGreen: '#1a7f37', brightYellow: '#633c01', brightBlue: '#218bff', brightMagenta: '#a475f9', brightCyan: '#3192aa', brightWhite: '#8c959f'}},
    solarized: {label: 'Solarized dark', t: {background: '#002b36', foreground: '#93a1a1', cursor: '#b58900', selectionBackground: '#073642'}},
    dracula: {label: 'Dracula', t: {background: '#282a36', foreground: '#f8f8f2', cursor: '#ff79c6', selectionBackground: '#44475a',
      red: '#ff5555', green: '#50fa7b', yellow: '#f1fa8c', blue: '#bd93f9', magenta: '#ff79c6', cyan: '#8be9fd'}},
    matrix: {label: 'Green on black', t: {background: '#000000', foreground: '#33ff66', cursor: '#33ff66', selectionBackground: '#33ff6633'}}
  };
  var SIZES = [11, 12, 13, 14, 15, 16, 18, 20, 22, 24];
  var KEY = 'panel.shell.prefs';
  var prefs = {theme: 'panw', size: 14};
  try { var saved = JSON.parse(localStorage.getItem(KEY) || '{}'); if (THEMES[saved.theme]) prefs.theme = saved.theme;
        if (SIZES.indexOf(saved.size) >= 0) prefs.size = saved.size; } catch (e) { /* defaults */ }
  function savePrefs() { try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch (e) { /* private mode */ } }

  function fill(sel, items, value) {
    items.forEach(function (it) { var o = document.createElement('option'); o.value = it[0]; o.textContent = it[1];
      if (String(it[0]) === String(value)) o.selected = true; sel.appendChild(o); });
  }
  fill($('term-theme'), Object.keys(THEMES).map(function (k) { return [k, THEMES[k].label]; }), prefs.theme);
  fill($('term-font'), SIZES.map(function (n) { return [n, n + ' px']; }), prefs.size);
  function applyPrefs() {
    var bg = THEMES[prefs.theme].t.background;
    $('term').style.background = bg;
    if (term) { term.options.theme = THEMES[prefs.theme].t; term.options.fontSize = prefs.size; refit(); }
  }
  $('term-theme').addEventListener('change', function (e) { prefs.theme = e.target.value; savePrefs(); applyPrefs(); });
  $('term-font').addEventListener('change', function (e) { prefs.size = parseInt(e.target.value, 10); savePrefs(); applyPrefs(); });

  // ---- terminal + connection -----------------------------------------------------------------
  function state(text, cls) { var el = $('shell-state'); el.textContent = text; el.className = 'pill ' + (cls || ''); }
  function connButton() {
    var b = $('shell-conn'), live = ws && ws.readyState <= 1;
    b.textContent = live ? 'Disconnect' : (current ? 'Reconnect' : 'Connect');
    b.className = live ? 'ghost mini' : 'primary mini';
    b.disabled = !current || !usable;
    $('term-tab').disabled = !current || !usable;
  }
  function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }
  function refit() { if (fit) { try { fit.fit(); } catch (e) { /* hidden */ } } }

  function ensureTerm() {
    if (term) return;
    term = new window.Terminal({cursorBlink: true, fontSize: prefs.size, scrollback: 10000, convertEol: false,
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, "DejaVu Sans Mono", monospace', theme: THEMES[prefs.theme].t});
    fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open($('term'));
    term.onData(function (d) { send({t: 'i', d: d}); });
    term.onResize(function (s) { send({t: 'r', c: s.cols, r: s.rows}); });
    window.addEventListener('resize', refit);
  }

  function close() {
    wanted = false;
    if (ping) { clearInterval(ping); ping = null; }
    if (ws) { try { ws.close(); } catch (e) { /* closed */ } }
  }

  function connect() {
    if (!current || !usable) return;
    if (!window.Terminal) { state('components missing', 'bad'); return; }
    close();
    ensureTerm();
    $('shell-card').hidden = false;
    $('shell-title').textContent = current.name;
    applyPrefs();
    term.reset();
    refit();
    term.focus();
    state('connecting', 'warn');
    term.write('\x1b[90mStarting a Session Manager session on ' + current.name + ' (' + current.id + ')...\x1b[0m\r\n');
    var url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/shell/ws?target=' + encodeURIComponent(current.id);
    var sock = new WebSocket(url);
    ws = sock; wanted = true;
    sock.onopen = function () {
      state('connected', 'ok'); connButton();
      send({t: 'r', c: term.cols, r: term.rows});
      ping = setInterval(function () { send({t: 'p'}); }, 25000);   // ALB idle timeout
    };
    sock.onmessage = function (ev) { if (sock === ws) term.write(typeof ev.data === 'string' ? ev.data : ''); };
    sock.onclose = function () {
      if (sock !== ws) return;
      if (ping) { clearInterval(ping); ping = null; }
      state('disconnected', 'bad'); connButton(); markActive();
    };
    sock.onerror = function () { if (sock === ws) state('error', 'bad'); };
    connButton(); markActive();
  }

  function pick(id) {
    var t = TARGETS.filter(function (x) { return x.id === id; })[0];
    if (!t) return;
    current = t;
    connect();
    var card = $('shell-card');
    if (!document.body.classList.contains('term-only')) card.scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  $('shell-conn').addEventListener('click', function () {
    if (ws && ws.readyState <= 1) { close(); state('disconnected', 'bad'); setTimeout(connButton, 50); }
    else connect();
  });
  $('term-tab').addEventListener('click', function () {
    if (current) window.open('/shell/t/' + encodeURIComponent(current.id), '_blank', 'noopener');
  });
  $('term-max').addEventListener('click', function () {
    var on = !$('shell-card').classList.contains('max');
    $('shell-card').classList.toggle('max', on);
    document.body.classList.toggle('term-maxed', on);
    $('term-max').textContent = on ? 'Restore' : 'Maximize';
    setTimeout(function () { refit(); if (term) term.focus(); }, 30);
  });
  window.addEventListener('beforeunload', close);

  // ---- host diagram ----------------------------------------------------------------------------
  var NS = 'http://www.w3.org/2000/svg';
  function el(name, attrs, parent, text) {
    var e = document.createElementNS(NS, name);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text !== undefined) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }
  function group(t) {
    var r = (t.role || '').toLowerCase(), n = (t.name || '').toLowerCase();
    if (r.indexOf('panel') === 0 || /panel-\d+$/.test(n)) return 'mgmt';
    if (r.indexOf('tools') === 0 || /-tools$/.test(n)) return 'mgmt';
    if (r.indexOf('edge') === 0 || /-edge$/.test(n)) return 'edge';
    if (/^web\d/.test(r) || /-web\d+$/.test(n)) return 'web';
    return 'other';
  }
  var nodes = {};
  function markActive() {
    Object.keys(nodes).forEach(function (id) {
      var live = current && current.id === id && ws && ws.readyState <= 1;
      nodes[id].classList.toggle('active', !!live);
    });
  }

  function hostNode(svg, t, x, y, w, h) {
    var g = el('g', {'class': 'hnode' + (usable ? ' on' : ''), tabindex: usable ? '0' : '-1', role: 'button',
      'aria-label': 'Open a shell on ' + t.name, transform: 'translate(' + x + ',' + y + ')'}, svg);
    el('title', {}, g, t.name + ' · ' + (t.role || 'host') + ' · ' + t.ip + ' · ' + t.az + (usable ? '\nClick: terminal' : ''));
    el('rect', {width: w, height: h, rx: 9, 'class': 'hbox'}, g);
    el('rect', {x: 0, y: 0, width: 5, height: h, rx: 2, 'class': 'hbar'}, g);
    el('text', {x: 14, y: 20, 'class': 'hname'}, g, t.name.replace(/^.*?-(?=(web\d+|edge|panel-\d+|tools)$)/, ''));
    el('text', {x: 14, y: 36, 'class': 'hrole'}, g, (t.role || 'host').replace(/^(web\d+|edge):\s*/, ''));
    el('text', {x: 14, y: 52, 'class': 'hip'}, g, t.ip);
    el('text', {x: w - 12, y: 20, 'class': 'hgo', 'text-anchor': 'end'}, g, '>_');
    if (usable) {
      g.addEventListener('click', function () { pick(t.id); });
      g.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(t.id); } });
    }
    nodes[t.id] = g;
    return g;
  }
  function fixed(svg, x, y, w, h, title, sub, cls) {
    var g = el('g', {'class': 'fnode ' + (cls || ''), transform: 'translate(' + x + ',' + y + ')'}, svg);
    el('rect', {width: w, height: h, rx: 10, 'class': 'fbox'}, g);
    el('text', {x: w / 2, y: h / 2 - (sub ? 3 : -4), 'text-anchor': 'middle', 'class': 'ftitle'}, g, title);
    if (sub) el('text', {x: w / 2, y: h / 2 + 14, 'text-anchor': 'middle', 'class': 'fsub'}, g, sub);
    return g;
  }
  function line(svg, x1, y1, x2, y2, label, cls) {
    el('path', {d: 'M' + x1 + ',' + y1 + ' C' + x1 + ',' + (y1 + y2) / 2 + ' ' + x2 + ',' + (y1 + y2) / 2 + ' ' + x2 + ',' + y2,
      'class': 'link ' + (cls || '')}, svg);
    if (label) el('text', y1 === y2 ? {x: (x1 + x2) / 2, y: y1 - 7, 'text-anchor': 'middle', 'class': 'llabel'}
      : {x: (x1 + x2) / 2 + 6, y: (y1 + y2) / 2 - 4, 'class': 'llabel'}, svg, label);
  }

  function drawMap() {
    var host = $('shell-map');
    if (!host) return;
    var mg = TARGETS.filter(function (t) { return group(t) === 'mgmt'; });
    var edge = TARGETS.filter(function (t) { return group(t) === 'edge'; });
    var web = TARGETS.filter(function (t) { return group(t) === 'web'; });
    var other = TARGETS.filter(function (t) { return group(t) === 'other'; });
    if (!TARGETS.length) { host.innerHTML = '<p class=muted>No host carries the PanelShell tag of this deployment.</p>'; return; }
    var W = 1000, HW = 168, HH = 62, webN = Math.max(web.length, 1), H = 470 + (other.length ? 110 : 0);
    var svg = el('svg', {viewBox: '0 0 ' + W + ' ' + H, 'class': 'map-svg', preserveAspectRatio: 'xMidYMin meet'}, host);
    // top row: internet, firewall pair, transit gateway
    fixed(svg, 40, 24, 170, 56, 'Internet', 'clients · attackers', 'inet');
    var fw = fixed(svg, 380, 16, 240, 72, 'VM-Series HA pair', 'Threat Prevention · SSL decryption', 'fw');
    el('circle', {cx: 22, cy: 22, r: 5, 'class': 'dot-live'}, fw);
    fixed(svg, 430, 140, 140, 46, 'Transit Gateway', '', 'tgw');
    line(svg, 210, 46, 380, 46, 'web EIP (.101)', 'hot');
    line(svg, 500, 88, 500, 140, '', 'hot');
    // management VPC (panel hosts; reached from the internet through the panel ALB, not the firewall)
    var mx = 20, my = 230, mw = 300, mh = 216;
    el('rect', {x: mx, y: my, width: mw, height: mh, rx: 14, 'class': 'vpc mgmt'}, svg);
    el('text', {x: mx + 14, y: my + 22, 'class': 'vtitle'}, svg, 'Management VPC · panel');
    line(svg, 125, 80, 125, my, 'panel ALB', 'cold');
    line(svg, 470, 186, mx + mw - 40, my, '', '');
    mg.forEach(function (t, i) { hostNode(svg, t, mx + 16 + (i % 2) * 140, my + 40 + Math.floor(i / 2) * (HH + 12), 128, HH); });
    // panel hosts are rebuilt on every panel change; the tools host is the persistent one
    if (mg.some(function (t) { return /panel/.test((t.role || '') + t.name); })) {
      el('text', {x: mx + 16, y: my + mh - 26, 'class': 'fsub warn'}, svg, 'panel-N: rebuilt on every panel change,');
      el('text', {x: mx + 16, y: my + mh - 12, 'class': 'fsub warn'}, svg, 'anything installed there is lost');
    }
    // web spoke
    var wx = 340, wy = 230, ww = W - wx - 20, wh = 216;
    el('rect', {x: wx, y: wy, width: ww, height: wh, rx: 14, 'class': 'vpc web'}, svg);
    el('text', {x: wx + 14, y: wy + 22, 'class': 'vtitle'}, svg, 'Web spoke · published through the firewalls');
    line(svg, 530, 186, wx + ww / 2, wy, 'DNAT, no SNAT', 'hot');
    var ex = wx + ww / 2 - HW / 2, ey = wy + 36;
    edge.forEach(function (t, i) { hostNode(svg, t, ex + i * (HW + 10), ey, HW, HH); });
    // web row: shrink the boxes so any number of sites fits the spoke without overlapping
    var BW = Math.min(HW, Math.floor((ww - 32 - (webN - 1) * 12) / webN)), by = wy + 136;
    var rowW = webN * BW + (webN - 1) * 12, rx0 = wx + (ww - rowW) / 2;
    web.forEach(function (t, i) {
      var x = rx0 + i * (BW + 12);
      if (edge.length) line(svg, ex + HW / 2, ey + HH, x + BW / 2, by, '', 'inner');
      hostNode(svg, t, x, by, BW, HH);
    });
    if (!edge.length && !web.length) el('text', {x: wx + 16, y: wy + 60, 'class': 'fsub'}, svg, 'web targets not deployed (enable_web_targets)');
    if (other.length) {
      el('rect', {x: 20, y: 462, width: W - 40, height: 96, rx: 14, 'class': 'vpc other'}, svg);
      el('text', {x: 34, y: 484, 'class': 'vtitle'}, svg, 'Other tagged hosts');
      other.forEach(function (t, i) { hostNode(svg, t, 36 + i * (HW + 10), 492, HW, HH); });
    }
  }
  drawMap();

  Array.prototype.forEach.call(document.querySelectorAll('#shell-targets button.target'), function (b) {
    b.addEventListener('click', function () { pick(b.getAttribute('data-id')); });
  });

  // Stand-alone tab (/shell/t/<id>) or /shell#<instance id>: open that host straight away.
  var want = META.target || (location.hash || '').slice(1).replace(/[^a-z0-9-]/g, '');
  if (want && usable) pick(want);
  connButton();
  applyPrefs();
})();
