// FVP demo page: list of runs (steps, what the session got back, matching threat-log entries).
// Builds every element with DOM APIs (no innerHTML), so values from the server are never parsed as HTML.
(function () {
  'use strict';
  function $(id) { return document.getElementById(id); }
  function h(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  function when(ts) { return new Date(ts * 1000).toLocaleString(); }

  var COLS = [['receive_time', 'Time (firewall)'], ['rule', 'Rule'], ['action', 'Action'],
              ['threatid', 'Threat'], ['tid', 'ID'], ['severity', 'Severity'], ['app', 'App'], ['src', 'Source']];

  function drawRun(r) {
    var box = h('div', {'class': 'card'});
    var cls = r.status === 'done' ? (r.logs && r.logs.length ? 'ok' : 'err') : (r.status === 'running' ? '' : 'err');
    box.appendChild(h('p', {'class': cls}, when(r.started) + ' · ' + r.user + ' · ' + r.status +
      ' · target ' + r.target + (r.threat_id ? ' · expected threat id ' + r.threat_id : '') +
      (r.firewall ? ' · firewall ' + r.firewall : '')));
    var ol = h('ol');
    (r.steps || []).forEach(function (s) {
      ol.appendChild(h('li', {'class': s.ok === true ? 'ok' : (s.ok === false ? 'err' : '')}, '+' + s.t + ' s  ' + s.msg));
    });
    box.appendChild(ol);
    if (r.logs && r.logs.length) {
      var t = h('table');
      var tr = h('tr');
      COLS.forEach(function (c) { tr.appendChild(h('th', {}, c[1])); });
      tr.appendChild(h('th', {}, 'Cloud report'));
      t.appendChild(tr);
      r.logs.forEach(function (l) {
        var row = h('tr');
        COLS.forEach(function (c) { row.appendChild(h('td', {}, l[c[0]] || '')); });
        var rep = Object.keys(l.reports || {}).map(function (k) { return k + ': ' + l.reports[k]; }).join(', ');
        row.appendChild(h('td', {}, rep || '–'));
        t.appendChild(row);
      });
      box.appendChild(t);
      box.appendChild(h('p', {'class': 'muted'}, 'Full details and the cloud report: Strata Cloud Manager → ' +
        'Incidents & Alerts → Log Viewer → Network/Threat, filter on the destination or the threat id.'));
    }
    return box;
  }

  function poll() {
    fetch('/fvp/status', {credentials: 'same-origin'}).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (data) {
      var el = $('fvp-runs');
      clear(el);
      if (!data.runs.length) el.appendChild(h('p', {'class': 'muted'}, 'No runs yet.'));
      data.runs.forEach(function (r) { el.appendChild(drawRun(r)); });
      var running = data.runs.some(function (r) { return r.status === 'running'; });
      setTimeout(poll, running ? 3000 : 15000);
    }).catch(function () { setTimeout(poll, 15000); });
  }
  poll();
})();
