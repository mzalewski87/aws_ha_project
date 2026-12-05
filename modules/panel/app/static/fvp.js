// FVP demo page: list of runs (steps, what the session got back, matching threat-log entries) and an
// event view per log entry (animated attack chain, every field, report download).
// Builds every element with DOM APIs (no innerHTML), so values from the server are never parsed as HTML.
(function () {
  'use strict';
  var NS = 'http://www.w3.org/2000/svg';
  function $(id) { return document.getElementById(id); }
  function h(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function s(tag, attrs, text) {
    var e = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text) e.textContent = text;
    return e;
  }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  function when(ts) { return new Date(ts * 1000).toLocaleString(); }
  function short(v) { return v.length > 16 ? v.slice(0, 12) + '…' : v; }
  function copyBtn(v) {
    var b = h('button', {type: 'button', 'class': 'mini', title: v}, 'Copy');
    b.addEventListener('click', function (ev) {
      ev.stopPropagation();
      if (navigator.clipboard) navigator.clipboard.writeText(v).then(function () { b.textContent = 'Copied'; });
    });
    return b;
  }
  function reportIds(l) { return Object.keys(l.reports || {}).map(function (k) { return [k, l.reports[k]]; }); }

  var COLS = [['receive_time', 'Time (firewall)'], ['rule', 'Rule'], ['action', 'Action'],
              ['threatid', 'Threat'], ['tid', 'ID'], ['severity', 'Severity'], ['app', 'App'], ['src', 'Source']];
  var FIELDS = [['time_generated', 'Generated (firewall time)'], ['threatid', 'Threat'], ['tid', 'Threat ID'],
                ['severity', 'Severity'], ['thr_category', 'Threat category'], ['subtype', 'Subtype'],
                ['action', 'Action'], ['rule', 'Rule'], ['app', 'Application'], ['direction', 'Direction'],
                ['misc', 'URL / file'], ['from', 'From zone'], ['to', 'To zone'], ['proto', 'Protocol'],
                ['sessionid', 'Session ID'], ['device_name', 'Firewall']];
  var open = {};  // run id -> index of the log entry shown in the event view

  // Attack chain: the panel host sends the exploit, the firewall's pre-filter matches, the session
  // goes to the FVP cloud over Advanced Forwarding, the verdict comes back and the action is applied.
  function chain(r, l) {
    var blocked = /reset|drop|deny|block/.test(l.action || '');
    var nodes = [['Source', l.src || ''], ['Firewall', 'rule ' + (l.rule || '?')],
                 ['FVP cloud', 'Advanced Forwarding'], ['Server', l.dst + ':' + (l.dport || '')]];
    var svg = s('svg', {viewBox: '0 0 760 170', 'class': 'diagram fvp-chain', role: 'img',
                        'aria-label': 'Attack chain of this event'});
    var xs = [70, 290, 510, 690];
    nodes.forEach(function (n, i) {
      var y = i === 2 ? 30 : 110;
      var g = s('g', {'class': i === 3 && blocked ? 'dim' : ''});
      g.appendChild(s('rect', {x: xs[i] - 62, y: y - 20, width: 124, height: 40, rx: 6,
                               'class': 'node' + (i === 1 ? ' live' : i === 2 ? ' standby' : '')}));
      g.appendChild(s('text', {x: xs[i], y: y - 3, 'text-anchor': 'middle', 'class': 'b'}, n[0]));
      g.appendChild(s('text', {x: xs[i], y: y + 13, 'text-anchor': 'middle', 'class': 'small'}, n[1].slice(0, 22)));
      svg.appendChild(g);
    });
    var legs = [['M132 110 H228', 'exploit', 180, 100, ''],
                ['M300 90 L460 50', 'pre-filter match: session held', 300, 58, ''],
                ['M560 50 L340 90', 'verdict: malicious (' + (l.tid || '') + ')', 560, 84, 'bad'],
                ['M352 110 H628', blocked ? l.action + ': never reaches the server' : (l.action || ''), 490, 130, blocked ? 'bad' : '']];
    legs.forEach(function (g, i) {
      var p = s('path', {d: g[0], 'class': 'edge leg ' + g[4], style: 'animation-delay:' + (i * 0.9) + 's'});
      svg.appendChild(p);
      svg.appendChild(s('text', {x: g[2], y: g[3], 'text-anchor': 'middle', 'class': 'small leg ' + g[4],
                                 style: 'animation-delay:' + (i * 0.9) + 's'}, g[1]));
    });
    if (blocked) svg.appendChild(s('text', {x: 628, y: 116, 'class': 'x leg', style: 'animation-delay:2.7s'}, '✕'));
    return svg;
  }

  function eventView(r, l) {
    var box = h('div', {'class': 'event'});
    box.appendChild(h('h3', {}, 'Event: ' + (l.threatid || 'threat') + (l.tid ? ' (' + l.tid + ')' : '')));
    box.appendChild(chain(r, l));
    var dl = h('dl', {'class': 'kv'});
    FIELDS.forEach(function (f) {
      if (!l[f[0]]) return;
      dl.appendChild(h('dt', {}, f[1]));
      dl.appendChild(h('dd', {}, l[f[0]]));
    });
    dl.appendChild(h('dt', {}, 'Source → destination'));
    dl.appendChild(h('dd', {}, l.src + ':' + (l.sport || '?') + ' → ' + l.dst + ':' + (l.dport || '?')));
    reportIds(l).forEach(function (p) {
      dl.appendChild(h('dt', {}, 'Cloud report id'));
      var dd = h('dd', {'class': 'mono'}, p[1] + ' ');
      dd.appendChild(copyBtn(p[1]));
      dl.appendChild(dd);
    });
    box.appendChild(dl);
    var dlb = h('button', {type: 'button'}, 'Download event report (JSON)');
    dlb.addEventListener('click', function () {
      var doc = {run: {started: when(r.started), user: r.user, target: r.target, firewall: r.firewall,
                       steps: r.steps, send: r.send}, event: l};
      var a = h('a', {download: 'fvp-event-' + (l.sessionid || r.id) + '.json',
                      href: URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], {type: 'application/json'}))});
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
    });
    box.appendChild(dlb);
    box.appendChild(h('a', {'class': 'button', href: '/fvp/report/' + encodeURIComponent(r.id) + '/' +
                            r.logs.indexOf(l) + '.pdf'}, 'Download PDF report'));
    box.appendChild(h('p', {'class': 'muted'}, 'The cloud report itself is in Strata Cloud Manager → Incidents & ' +
      'Alerts → Log Viewer → Network/Threat: open this entry (destination ' + l.dst + ', threat ID ' + (l.tid || '?') +
      ', session ' + (l.sessionid || '?') + ').'));
    return box;
  }

  function drawRun(r) {
    var box = h('div', {'class': 'card'});
    var cls = r.status === 'done' ? (r.logs && r.logs.length ? 'ok' : 'err') : (r.status === 'running' ? '' : 'err');
    box.appendChild(h('p', {'class': cls}, when(r.started) + ' · ' + r.user + ' · ' + r.status +
      ' · target ' + r.target + (r.threat_id ? ' · expected threat id ' + r.threat_id : '') +
      (r.firewall ? ' · firewall ' + r.firewall : '')));
    var ol = h('ol');
    (r.steps || []).forEach(function (st) {
      ol.appendChild(h('li', {'class': st.ok === true ? 'ok' : (st.ok === false ? 'err' : '')}, '+' + st.t + ' s  ' + st.msg));
    });
    box.appendChild(ol);
    if (r.logs && r.logs.length) {
      var wrap = h('div', {'class': 'scroll'});
      var t = h('table', {'class': 'hist'});
      var tr = h('tr');
      COLS.forEach(function (c) { tr.appendChild(h('th', {}, c[1])); });
      tr.appendChild(h('th', {}, 'Cloud report'));
      t.appendChild(tr);
      r.logs.forEach(function (l, i) {
        var row = h('tr', {'class': 'pick' + (open[r.id] === i ? ' sel' : ''), title: 'Show this event'});
        COLS.forEach(function (c) { row.appendChild(h('td', {}, l[c[0]] || '')); });
        var td = h('td', {'class': 'mono'});
        var ids = reportIds(l);
        if (!ids.length) td.textContent = '–';
        ids.forEach(function (p) { td.appendChild(document.createTextNode(short(p[1]) + ' ')); td.appendChild(copyBtn(p[1])); });
        row.appendChild(td);
        row.addEventListener('click', function () { open[r.id] = open[r.id] === i ? undefined : i; render(); });
        t.appendChild(row);
      });
      wrap.appendChild(t);
      box.appendChild(wrap);
      if (open[r.id] !== undefined && r.logs[open[r.id]]) box.appendChild(eventView(r, r.logs[open[r.id]]));
      else box.appendChild(h('p', {'class': 'muted'}, 'Click an entry for the attack chain, every field and a report.'));
    }
    return box;
  }

  var last = [];
  function render() {
    var el = $('fvp-runs');
    clear(el);
    if (!last.length) el.appendChild(h('p', {'class': 'muted'}, 'No runs yet.'));
    last.forEach(function (r) { el.appendChild(drawRun(r)); });
  }

  function poll() {
    fetch('/fvp/status', {credentials: 'same-origin'}).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (data) {
      var running = data.runs.some(function (r) { return r.status === 'running'; });
      // Redraw only on a change, so an open event view (and its animation) is not reset every poll.
      var sig = JSON.stringify(data.runs);
      if (sig !== JSON.stringify(last)) {
        last = data.runs;
        if (!data.runs.some(function (r) { return open[r.id] !== undefined; }) && data.runs[0] &&
            data.runs[0].logs && data.runs[0].logs.length && open[data.runs[0].id] === undefined && !poll.seen) {
          open[data.runs[0].id] = 0;  // first load: show the newest event
          poll.seen = true;
        }
        render();
      }
      setTimeout(poll, running ? 3000 : 15000);
    }).catch(function () { setTimeout(poll, 15000); });
  }
  poll();
})();
