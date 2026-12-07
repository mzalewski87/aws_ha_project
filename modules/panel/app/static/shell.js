// Web shell page: pick a host, open an xterm.js terminal bridged over a WebSocket to an AWS
// Session Manager session on it (shell_core.py). Messages to the server are JSON:
// {t:"i", d:text} keystrokes, {t:"r", c:cols, r:rows} resize, {t:"p"} keep-alive.
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  var META = {};
  try { META = JSON.parse($('shell-data').textContent) || {}; } catch (e) { META = {}; }
  var term = null, fit = null, ws = null, ping = null;

  function state(text, cls) {
    var el = $('shell-state');
    el.textContent = text;
    el.className = 'pill ' + (cls || '');
  }

  function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }

  function close() {
    if (ping) { clearInterval(ping); ping = null; }
    if (ws) { try { ws.close(); } catch (e) { /* already closed */ } ws = null; }
  }

  function open(id, name) {
    close();
    $('shell-card').hidden = false;
    $('shell-title').textContent = name;
    if (!term) {
      term = new window.Terminal({cursorBlink: true, fontSize: 14, scrollback: 5000, convertEol: false,
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
        theme: {background: '#141414', foreground: '#e6e9ee', cursor: '#fa582d', selectionBackground: '#fa582d55'}});
      fit = new window.FitAddon.FitAddon();
      term.loadAddon(fit);
      term.open($('term'));
      term.onData(function (d) { send({t: 'i', d: d}); });
      term.onResize(function (s) { send({t: 'r', c: s.cols, r: s.rows}); });
      window.addEventListener('resize', function () { if (fit) fit.fit(); });
    }
    term.reset();
    fit.fit();
    term.focus();
    state('connecting', 'warn');
    term.write('\x1b[90mStarting a Session Manager session on ' + name + ' (' + id + ')...\x1b[0m\r\n');
    var url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/shell/ws?target=' + encodeURIComponent(id);
    ws = new WebSocket(url);
    ws.onopen = function () {
      state('connected', 'ok');
      send({t: 'r', c: term.cols, r: term.rows});
      ping = setInterval(function () { send({t: 'p'}); }, 25000);   // ALB idle timeout
    };
    ws.onmessage = function (ev) { term.write(typeof ev.data === 'string' ? ev.data : ''); };
    ws.onclose = function () { state('disconnected', 'bad'); if (ping) { clearInterval(ping); ping = null; } };
    ws.onerror = function () { state('error', 'bad'); };
    $('shell-card').scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  Array.prototype.forEach.call(document.querySelectorAll('#shell-targets button.target'), function (b) {
    b.addEventListener('click', function () {
      if (!window.Terminal) { alert('The terminal components are not loaded.'); return; }
      open(b.getAttribute('data-id'), b.querySelector('b').textContent);
    });
  });
  // /shell#<instance id> opens that host's terminal straight away (bookmarkable).
  var want = (location.hash || '').slice(1);
  if (want) {
    var btn = document.querySelector('#shell-targets button.target[data-id="' + want.replace(/[^a-z0-9-]/g, '') + '"]');
    if (btn && !btn.disabled) btn.click();
  }
  $('shell-close').addEventListener('click', function () { close(); state('disconnected', 'bad'); });
  window.addEventListener('beforeunload', close);
})();
