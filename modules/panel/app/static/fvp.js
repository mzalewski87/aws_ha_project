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
  var META = {};
  try { META = JSON.parse($('fvp-data').textContent) || {}; } catch (e) { META = {}; }
  var atp = {};   // "run id|index" -> answer of /fvp/atp (kept for the page's lifetime)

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
    var acts = h('p', {'class': 'actions'});
    acts.appendChild(h('a', {'class': 'button', href: '/fvp/report/' + encodeURIComponent(r.id) + '/' +
                             r.logs.indexOf(l) + '.pdf'}, 'Download event report (PDF)'));
    var dlb = h('button', {type: 'button', 'class': 'ghost'}, 'Event data (JSON)');
    dlb.addEventListener('click', function () {
      var doc = {run: {started: when(r.started), user: r.user, target: r.target, firewall: r.firewall,
                       steps: r.steps, send: r.send}, event: l};
      var a = h('a', {download: 'fvp-event-' + (l.sessionid || r.id) + '.json',
                      href: URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2)], {type: 'application/json'}))});
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
    });
    acts.appendChild(dlb);
    box.appendChild(acts);
    box.appendChild(cloudBox(r, r.logs.indexOf(l), l));
    return box;
  }

  // ---- Cloud analysis report (Threat Vault API) ----
  function base(r, i) { return '/fvp/atp/' + encodeURIComponent(r.id) + '/' + i; }
  function boxId(r, i) { return 'atp-' + (r.id + '-' + i).replace(/[^A-Za-z0-9-]/g, ''); }

  function cloudBox(r, i, l) {
    var el = h('div', {'class': 'atp', id: boxId(r, i)});
    var k = r.id + '|' + i;
    if (!reportIds(l).length) {
      fill(el, r, i, {status: 'no-id', message: 'This log entry has no Cloud Report ID.'});
    } else if (atp[k]) {
      fill(el, r, i, atp[k]);
    } else {
      load(r, i, false, el);
    }
    return el;
  }

  // A fresh detection's report appears in Threat Vault 1-2 minutes later; until then the panel
  // answers "pending" and the page checks again by itself: every 3 s for 2 minutes, then every
  // 10 s, and stops after 10 minutes (the key has a daily quota). Polling stops as soon as the
  // event view is closed.
  var polls = {};   // "run id|index" -> {first: ms, checks: n, timer}
  var FAST = 3000, FAST_FOR = 120000, SLOW = 10000, GIVE_UP = 600000;

  function load(r, i, refresh, el, quiet) {
    var k = r.id + '|' + i;
    if (!quiet) {
      if (polls[k] && polls[k].timer) clearTimeout(polls[k].timer);
      polls[k] = {first: Date.now(), checks: 0};
      atp[k] = {status: 'loading'};
      fill(el, r, i, atp[k]);
    }
    fetch(base(r, i) + (refresh ? '?refresh=1' : ''), {credentials: 'same-origin'}).then(function (x) {
      if (!x.ok) throw new Error('HTTP ' + x.status);
      return x.json();
    }).then(function (d) { atp[k] = d; }).catch(function (e) {
      atp[k] = {status: 'error', message: 'The panel could not ask for the report (' + e.message + ').'};
    }).then(function () {
      var p = polls[k] || (polls[k] = {first: Date.now(), checks: 0});
      p.checks += 1;
      var cur = document.getElementById(boxId(r, i));  // the view may have been redrawn meanwhile
      var d = atp[k];
      if (d.status === 'pending') {
        d.waited = Date.now() - p.first;
        d.checks = p.checks;
        if (!cur) { delete polls[k]; delete atp[k]; return; }   // view closed: stop, ask again on reopen
        if (d.waited < GIVE_UP) {
          d.next = d.waited < FAST_FOR ? FAST : SLOW;
          p.timer = setTimeout(function () {
            var c = document.getElementById(boxId(r, i));
            if (c) load(r, i, false, c, true); else { delete polls[k]; delete atp[k]; }
          }, d.next);
        } else {
          d.gaveUp = true;
          delete polls[k];
        }
      } else {
        if (quiet && d.status === 'ok') d.fresh = true;   // it just arrived: highlight it once
        delete polls[k];
      }
      if (cur) fill(cur, r, i, d);
    });
  }

  function kvList(obj, labels) {
    var dl = h('dl', {'class': 'kv'});
    labels.forEach(function (p) {
      if (!obj || !obj[p[0]]) return;
      dl.appendChild(h('dt', {}, p[1]));
      dl.appendChild(h('dd', {'class': p[2] ? 'mono' : ''}, obj[p[0]]));
    });
    return dl;
  }

  function famBars(fams) {
    var wrap = h('div', {'class': 'fams'});
    fams.forEach(function (f) {
      var pct = f.confidence === null || f.confidence === undefined ? null :
        Math.round((f.confidence <= 1 ? f.confidence * 100 : f.confidence));
      var row = h('div', {'class': 'fam'});
      row.appendChild(h('span', {}, f.name));
      var bar = h('div', {'class': 'bar' + (pct !== null && pct >= 70 ? ' failed' : '')});
      var fillEl = h('div', {style: 'width:0%'});
      bar.appendChild(fillEl);
      row.appendChild(bar);
      row.appendChild(h('b', {}, pct === null ? '?' : pct + ' %'));
      wrap.appendChild(row);
      setTimeout(function () { fillEl.style.width = (pct || 0) + '%'; }, 60);  // animate in
    });
    return wrap;
  }

  function mitreChip(t) {
    var m = /\b(T\d{4})(?:\.(\d{3}))?\b/.exec(t);
    if (!m) return h('span', {'class': 'chip'}, t);
    var url = 'https://attack.mitre.org/techniques/' + m[1] + (m[2] ? '/' + m[2] : '') + '/';
    return h('a', {'class': 'chip mitre', href: url, target: '_blank', rel: 'noopener noreferrer'}, t);
  }

  function fill(el, r, i, d) {
    clear(el);
    el.appendChild(h('h4', {}, 'Cloud analysis report (Threat Vault)'));
    el.className = 'atp' + (d.fresh ? ' fresh' : '');
    d.fresh = false;
    if (d.status === 'loading') { el.appendChild(h('p', {'class': 'muted'}, 'Asking Threat Vault…')); return; }
    if (d.status === 'pending') {
      el.appendChild(h('p', {}, d.message || 'Threat Vault is still generating the report.'));
      var bar = h('div', {'class': 'bar indet' + (d.gaveUp ? ' failed' : '')});
      bar.appendChild(h('div'));
      el.appendChild(bar);
      var secs = Math.round((d.waited || 0) / 1000);
      el.appendChild(h('p', {'class': 'muted'}, (d.gaveUp ? 'Stopped checking after ' + Math.round(GIVE_UP / 60000) + ' minutes' :
        'Checking again automatically every ' + Math.round((d.next || FAST) / 1000) + ' s') +
        ' · ' + (d.checks || 1) + (d.checks === 1 ? ' check' : ' checks') + ' · waiting ' + secs + ' s' +
        (d.age !== null && d.age !== undefined ? ' · the demo run started ' + d.age + ' s ago' : '')));
      if (d.gaveUp) {
        var retry = h('button', {type: 'button', 'class': 'ghost'}, 'Check again');
        retry.addEventListener('click', function () { load(r, i, false, el); });
        el.appendChild(retry);
      }
      return;
    }
    if (d.status !== 'ok') {
      el.appendChild(h('p', {'class': d.status === 'error' ? 'err' : 'muted'}, d.message || d.status));
      if (d.status === 'error') {
        var again = h('button', {type: 'button', 'class': 'ghost'}, 'Check again');
        again.addEventListener('click', function () { load(r, i, false, el); });
        el.appendChild(again);
      }
      return;
    }
    var sm = d.summary || {};
    var services = [];
    (sm.transactions || []).forEach(function (t) { services = services.concat(t.services || []); });
    var met = h('div', {'class': 'metrics'});
    [[services.length, 'detection service results'], [(sm.transactions || []).length, 'transactions'],
     [(sm.mitre || []).length, 'MITRE ATT&CK techniques'], [(sm.cves || []).length, 'CVE matches']].forEach(function (m) {
      var x = h('div', {'class': 'metric'});
      x.appendChild(h('b', {}, String(m[0])));
      x.appendChild(h('span', {}, m[1]));
      met.appendChild(x);
    });
    el.appendChild(met);
    var meta = h('p', {'class': 'muted'}, 'Report ' + short(d.report_id || sm.report_id || '') + ' ');
    meta.appendChild(copyBtn(d.report_id || sm.report_id || ''));
    meta.appendChild(document.createTextNode(' · ' + (d.cached ? 'stored ' : 'fetched ') + when(d.fetched || 0) +
      (d.quota && d.quota.day_left !== undefined ? ' · Threat Vault quota left today: ' + d.quota.day_left +
       (d.quota.day_limit ? ' / ' + d.quota.day_limit : '') : '')));
    el.appendChild(meta);
    if (sm.error) el.appendChild(h('p', {'class': 'err'}, 'Report error: ' + sm.error));

    var cols = h('div', {'class': 'cols'});
    var c1 = h('div'); c1.appendChild(h('h5', {}, 'Firewall'));
    c1.appendChild(kvList(sm.firewall, [['hostname', 'Hostname'], ['model', 'Model'], ['panos', 'PAN-OS'],
                                        ['content', 'Content'], ['mgmt_ip', 'Address seen by the cloud'], ['serial', 'Serial', 1]]));
    var c2 = h('div'); c2.appendChild(h('h5', {}, 'Session'));
    c2.appendChild(kvList(sm.session, [['id', 'Session ID'], ['time', 'Timestamp'], ['source', 'Source'],
                                       ['destination', 'Destination'], ['payload_type', 'Payload type']]));
    cols.appendChild(c1); cols.appendChild(c2);
    el.appendChild(cols);

    (sm.transactions || []).forEach(function (t) {
      var tx = h('div', {'class': 'tx'});
      var head = h('p', {}, 'Transaction ' + (t.id || '?') + (t.sha256 ? ' · payload SHA256 ' + short(t.sha256) + ' ' : ''));
      if (t.sha256) head.appendChild(copyBtn(t.sha256));
      tx.appendChild(head);
      (t.services || []).forEach(function (sv) {
        var card = h('div', {'class': 'svc'});
        var top = h('p');
        top.appendChild(h('span', {'class': 'chip svc-name'}, sv.name));
        if (sv.verdict) top.appendChild(h('span', {'class': 'badge ' + (/malicious|1/.test(sv.verdict) ? 'failed' : 'done')},
                                              'verdict: ' + sv.verdict));
        if (sv.status) top.appendChild(h('span', {'class': 'badge ' + (sv.status === 'ok' ? 'done' : 'running')}, sv.status));
        if (sv.time) top.appendChild(h('span', {'class': 'muted'}, ' detected ' + sv.time));
        card.appendChild(top);
        (sv.results || []).forEach(function (res) {
          var rt = h('div', {'class': 'sig'});
          var head = h('p');
          head.appendChild(h('b', {}, res.threat_name || 'signature'));
          if (res.signature_id) head.appendChild(document.createTextNode(' · signature ' + res.signature_id));
          rt.appendChild(head);
          var chips = h('div', {'class': 'chips'});
          [['severity', 'severity'], ['category', 'category'], ['verdict', 'verdict'], ['default_action', 'default action']].forEach(function (f) {
            if (res[f[0]]) chips.appendChild(h('span', {'class': 'chip' + (f[0] === 'severity' && /critical|high/.test(res[f[0]]) ? ' sev' : '')},
                                                 f[1] + ': ' + res[f[0]]));
          });
          rt.appendChild(chips);
          if (res.description) rt.appendChild(h('p', {}, res.description));
          var dates = [['released_at', 'signature released'], ['updated_at', 'updated']].filter(function (f) { return res[f[0]]; })
            .map(function (f) { return f[1] + ' ' + res[f[0]]; }).join(' · ');
          if (dates) rt.appendChild(h('p', {'class': 'muted'}, dates));
          card.appendChild(rt);
        });
        Object.keys(sv.attack || {}).forEach(function (k) {
          var para = h('p');
          para.appendChild(h('b', {}, k + ': '));
          para.appendChild(document.createTextNode(sv.attack[k]));
          card.appendChild(para);
        });
        if ((sv.families || []).length) {
          card.appendChild(h('p', {'class': 'muted'}, 'Malware families (confidence)'));
          card.appendChild(famBars(sv.families));
        }
        var pk = Object.keys(sv.payload || {});
        if (pk.length) {
          var det = h('details');
          det.appendChild(h('summary', {}, 'Payload seen by the cloud (' + pk.length + (pk.length === 1 ? ' field)' : ' fields)')));
          var dl = h('dl', {'class': 'kv'});
          pk.forEach(function (k) { dl.appendChild(h('dt', {}, k)); dl.appendChild(h('dd', {'class': 'mono'}, sv.payload[k])); });
          det.appendChild(dl);
          card.appendChild(det);
        }
        tx.appendChild(card);
      });
      el.appendChild(tx);
    });

    if ((sm.mitre || []).length) {
      el.appendChild(h('h5', {}, 'MITRE ATT&CK techniques'));
      var chips = h('div', {'class': 'chips'});
      sm.mitre.forEach(function (t) { chips.appendChild(mitreChip(t)); });
      el.appendChild(chips);
    }
    if ((sm.cves || []).length) {
      el.appendChild(h('h5', {}, 'CVE mapping'));
      var t = h('table', {'class': 'hist'});
      var tr = h('tr');
      ['CVE', 'Name', 'Severity', 'Score', 'Confidence', 'Published'].forEach(function (c) { tr.appendChild(h('th', {}, c)); });
      t.appendChild(tr);
      sm.cves.forEach(function (c) {
        var row = h('tr');
        [c.id, c.name, c.severity, c.score, c.confidence, c.published].forEach(function (v) { row.appendChild(h('td', {}, v || '')); });
        t.appendChild(row);
      });
      el.appendChild(t);
    }
    var acts = h('p', {'class': 'actions'});
    acts.appendChild(h('a', {'class': 'button', href: base(r, i) + '.pdf'}, 'Download cloud report (PDF)'));
    acts.appendChild(h('a', {'class': 'button ghost', href: base(r, i) + '.json'}, 'Raw report (JSON)'));
    if (META.operator) {
      acts.appendChild(h('a', {'class': 'button ghost', href: base(r, i) + '.pcap'}, 'Sample (PCAP)'));
      var rf = h('button', {type: 'button', 'class': 'ghost'}, 'Ask Threat Vault again');
      rf.addEventListener('click', function () { load(r, i, true, el); });
      acts.appendChild(rf);
    }
    el.appendChild(acts);
  }

  // Runs: the newest (and any running one) is unfolded, older ones fold into a one-line summary that
  // opens on click. A choice the user made is kept across redraws.
  var expanded = {};  // run id -> true / false
  function isOpen(r, idx) { return expanded[r.id] !== undefined ? expanded[r.id] : (idx === 0 || r.status === 'running'); }
  function blockedAction(a) { return /reset|drop|deny|block/.test(a || ''); }
  function runState(r) {
    if (r.status === 'running') return ['running', 'running'];
    if (r.status === 'done') return r.logs && r.logs.length ? ['detected', 'done'] : ['no log entry', 'failed'];
    return [r.status || 'unknown', 'failed'];
  }

  function runHead(r, opened) {
    var head = h('button', {type: 'button', 'class': 'run-head', 'aria-expanded': String(opened),
                            title: opened ? 'Fold this run' : 'Show this run'});
    head.appendChild(h('span', {'class': 'chev', 'aria-hidden': 'true'}, opened ? '▾' : '▸'));
    head.appendChild(h('span', {'class': 'run-when'}, when(r.started)));
    var stt = runState(r);
    head.appendChild(h('span', {'class': 'badge ' + stt[1]}, stt[0]));
    var l = (r.logs || [])[0];
    head.appendChild(h('span', {'class': 'run-threat'}, l ? (l.threatid || 'threat') + (l.tid ? ' (' + l.tid + ')' : '') :
      (r.status === 'running' ? 'sending the demo session…' : '–')));
    if (l && l.action) head.appendChild(h('span', {'class': 'pill ' + (blockedAction(l.action) ? 'bad' : 'warn')}, l.action));
    if (r.logs && r.logs.length > 1) head.appendChild(h('span', {'class': 'muted'}, '+' + (r.logs.length - 1) + ' more'));
    head.appendChild(h('span', {'class': 'muted run-who'}, r.user + (r.firewall ? ' · ' + r.firewall : '')));
    head.addEventListener('click', function () { expanded[r.id] = !opened; render(); });
    return head;
  }

  function drawRun(r, idx) {
    var opened = isOpen(r, idx);
    var box = h('div', {'class': 'card run ' + (opened ? 'open' : 'folded')});
    box.appendChild(runHead(r, opened));
    if (!opened) return box;
    box.appendChild(h('p', {'class': 'muted'}, 'Target ' + r.target + (r.threat_id ? ' · expected threat id ' + r.threat_id : '') +
      (r.firewall ? ' · firewall ' + r.firewall : '')));
    var ol = h('ol', {'class': 'timeline'});
    (r.steps || []).forEach(function (st) {
      var li = h('li', {'class': st.ok === true ? 'ok' : (st.ok === false ? 'err' : '')});
      li.appendChild(h('span', {'class': 't'}, '+' + st.t + ' s'));
      li.appendChild(document.createTextNode(st.msg));
      ol.appendChild(li);
    });
    box.appendChild(ol);
    if (r.logs && r.logs.length) {
      var wrap = h('div', {'class': 'scroll'});
      var t = h('table', {'class': 'hist grid'});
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
      else box.appendChild(h('p', {'class': 'muted'}, 'Click an entry for the attack chain, every field and the reports.'));
    }
    return box;
  }

  var last = [];
  function render() {
    var el = $('fvp-runs');
    clear(el);
    if (!last.length) el.appendChild(h('p', {'class': 'muted'}, 'No runs yet.'));
    last.forEach(function (r, idx) {
      if (idx === 1) el.appendChild(h('p', {'class': 'older'}, 'Earlier runs (' + (last.length - 1) + ')'));
      el.appendChild(drawRun(r, idx));
    });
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

  // ---- readiness table (requirements per unit), refreshed by Panel.liveCard ----
  function readiness(d) {
    var frag = document.createDocumentFragment(), units = d.units || [];
    var p = frag.appendChild(h('p', {'class': d.ready ? 'ok' : 'err'}));
    p.appendChild(h('b', {}, d.ready ? 'Ready: every requirement is met on every unit.' :
      'Not ready: ' + (d.missing || 0) + ' requirement(s) not met (red) or not readable (no colour).'));
    var t = frag.appendChild(h('table')), tr = t.appendChild(h('tr'));
    tr.appendChild(h('th', {}, 'Requirement'));
    tr.appendChild(h('th', {}, 'Required'));
    units.forEach(function (u) {
      tr.appendChild(h('th', {}, (u.unit || '') + ' ')).appendChild(h('span', {'class': 'muted'}, u.state || ''));
    });
    tr.appendChild(h('th', {}, 'Deployed by'));
    (d.reqs || []).forEach(function (q) {
      var row = t.appendChild(h('tr'));
      row.appendChild(h('td', {}, q.label));
      row.appendChild(h('td', {'class': 'muted'}, q.need));
      (q.cells || []).forEach(function (c) { row.appendChild(h('td', {'class': c.cls || ''}, c.text)); });
      row.appendChild(h('td', {'class': 'muted'}, q.how));
    });
    units.forEach(function (u) {
      if (u.error) t.appendChild(h('tr')).appendChild(h('td', {colspan: 3 + units.length, 'class': 'err'},
        u.unit + ' (' + u.ip + '): ' + u.error));
    });
    return frag;
  }
  if ($('fvp-ready') && window.Panel) {
    Panel.liveCard({card: $('fvp-ready-card'), box: $('fvp-ready'), updated: $('fvp-updated'),
                    dataEl: $('fvp-ready-data'), render: readiness,
                    failText: 'The panel could not read the requirements from the firewalls'});
  }
})();
