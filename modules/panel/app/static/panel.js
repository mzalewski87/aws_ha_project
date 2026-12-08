// Shared by every signed-in page: DOM helpers, loading indicator, navigation progress, busy forms and
// "live cards" (server snapshot embedded in the page, refreshed as JSON). Loaded in <head> without
// defer, so window.Panel exists before any page script; DOM work waits for DOMContentLoaded.
// Builds every element with DOM APIs (no innerHTML), so values from the server are never parsed as HTML.
(function () {
  'use strict';
  function h(tag, attrs, text) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  function inDoc(e) { return document.documentElement.contains(e); }
  function ago(ts) {
    var s = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (s < 5) return 'just now';
    if (s < 60) return s + ' s ago';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    return Math.floor(s / 3600) + ' h ago';
  }

  // ---- loading indicator: text + indeterminate bar (same look as the Threat Vault "pending" box) ----
  // The counter sits in an aria-hidden span so screen readers do not announce it every second.
  function tick(ld, start) {
    if (ld._panelTick) return;
    var p = ld.querySelector('p') || ld.insertBefore(h('p'), ld.firstChild);
    var sp = p.appendChild(h('span', {'class': 'elapsed', 'aria-hidden': 'true'}));
    function upd() {
      if (!inDoc(ld)) { clearInterval(ld._panelTick); return; }
      var s = Math.floor((Date.now() - start) / 1000);
      sp.textContent = s >= 1 ? ' · ' + s + ' s' : '';
    }
    ld._panelTick = setInterval(upd, 1000);
    upd();
  }
  function loader(el, text) {
    clear(el);
    var ld = h('div', {'class': 'loading', role: 'status', 'aria-live': 'polite'});
    ld.appendChild(h('p', {}, text || 'Loading…'));
    var bar = ld.appendChild(h('div', {'class': 'bar indet'}));
    bar.appendChild(h('div'));
    el.appendChild(ld);
    tick(ld, Date.now());
    return ld;
  }

  function getJSON(url) {
    return fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}}).then(function (r) {
      // 401, or a redirect to the sign-in page, means the session has expired
      if (r.status === 401 || (r.redirected && /\/login(\?|$)/.test(r.url))) {
        location.href = '/login';
        throw new Error('HTTP 401');
      }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }

  // ---- live card: render the embedded snapshot at once, then poll the JSON source ----
  // o = {card, box, updated, dataEl, render(snapshot) -> Node, loaderText, failText, src, every}
  // src / every (seconds) default to the box's data-src / data-every.
  function cellMap(root) {
    var m = {};
    Array.prototype.forEach.call(root.querySelectorAll('tr'), function (tr) {
      var cells = tr.querySelectorAll('td');
      if (!cells.length) return;
      var key = cells[0].textContent;
      Array.prototype.forEach.call(cells, function (td, i) { m[key + '|' + i] = td.textContent; });
    });
    return m;
  }
  function markChanged(root, prev) {
    Array.prototype.forEach.call(root.querySelectorAll('tr'), function (tr) {
      var cells = tr.querySelectorAll('td');
      if (!cells.length) return;
      var key = cells[0].textContent;
      Array.prototype.forEach.call(cells, function (td, i) {
        var old = prev[key + '|' + i];
        if (old !== undefined && old !== td.textContent) td.classList.add('changed');
      });
    });
  }
  function sig(d) {
    var c = {};
    Object.keys(d).forEach(function (k) { if (k !== 'ts' && k !== 'age' && k !== 'refreshing') c[k] = d[k]; });
    return JSON.stringify(c);
  }

  function liveCard(o) {
    var box = o.box, card = o.card || box, upd = o.updated;
    var src = o.src || box.getAttribute('data-src');
    var every = (Number(o.every || box.getAttribute('data-every')) || 15) * 1000;
    var loaderText = o.loaderText;
    var shown = false, busy = false, due = false, timer = null, failed = null, born = 0, last = null;

    function label() {
      if (!upd) return;
      upd.className = 'muted updated' + (failed ? ' err' : '');
      upd.textContent = failed ? 'refresh failed (' + failed + '), retrying' + (born ? ' · data ' + ago(born) : '')
        : (born ? 'updated ' + ago(born) : '');
    }
    function show(d) {
      // the server's age is skew-free; ts is only a fallback
      born = typeof d.age === 'number' ? Date.now() / 1000 - d.age : (d.ts || Date.now() / 1000);
      failed = null;
      var s = sig(d);
      if (!shown || s !== last) {
        var prev = shown ? cellMap(box) : null;
        var node = o.render(d);
        clear(box);
        box.appendChild(node);
        if (prev) markChanged(box, prev);
      }
      last = s;
      shown = true;
      card.classList.toggle('refreshing', !!d.refreshing);
      label();
    }
    function failView(e) {
      clear(box);
      box.appendChild(h('p', {'class': 'err'}, (o.failText || 'Could not load the data') + ' (' + e.message + ').'));
      var b = box.appendChild(h('button', {type: 'button', 'class': 'ghost'}, 'Try again'));
      b.addEventListener('click', function () { loader(box, loaderText); load(); });
    }
    function schedule(ms) { clearTimeout(timer); timer = setTimeout(run, ms); }
    function run() {
      if (document.visibilityState === 'visible') load(); else due = true;
    }
    function load() {
      if (busy) return;
      busy = true; due = false;
      clearTimeout(timer);
      if (shown) card.classList.add('refreshing');
      getJSON(src).then(function (d) {
        busy = false;
        show(d);
        schedule(d.refreshing ? 2000 : every);
      }, function (e) {
        busy = false;
        card.classList.remove('refreshing');
        if (shown) { failed = e.message; label(); } else failView(e);
        schedule(every);
      });
    }

    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState !== 'visible' || busy || !inDoc(box)) return;
      if (due || failed || !born || (Date.now() / 1000 - born) * 1000 >= every) load();
    });
    var clock = setInterval(function () { if (inDoc(card)) label(); else clearInterval(clock); }, 1000);

    var snap = null;
    try { snap = o.dataEl ? JSON.parse(o.dataEl.textContent) : null; } catch (e) { snap = null; }
    if (snap && typeof snap === 'object') show(snap);
    else {
      var ld = box.querySelector('.loading');
      var lp = ld && ld.querySelector('p');
      if (!ld) loader(box, loaderText);
      else if (!loaderText && lp && lp.firstChild) loaderText = lp.firstChild.textContent;
    }
    load();
    return {refresh: load};
  }

  // ---- Status page: the firewall table ----
  function pill(v, cls) {
    var t = v ? String(v) : 'unknown';
    return h('span', {'class': 'pill ' + cls}, t);
  }
  function haPill(v) {
    var c = v ? String(v).toLowerCase() : 'unknown';
    return pill(v, 'ha-' + (/^[a-z0-9-]+$/.test(c) ? c : 'unknown'));
  }
  function statusTable(d) {
    var wrap = h('div', {'class': 'scroll'}), t = wrap.appendChild(h('table', {'class': 'grid'})), tr = h('tr');
    ['Unit', 'Mgmt IP', 'Serial', 'PAN-OS', 'HA state', 'Peer', 'Config sync'].forEach(function (c) { tr.appendChild(h('th', {}, c)); });
    t.appendChild(tr);
    (d.rows || []).forEach(function (r) {
      var row = t.appendChild(h('tr')), u = row.appendChild(h('td', {}, r.unit || ''));
      if (r.pair) u.appendChild(h('div', {'class': 'muted'}, r.pair));
      row.appendChild(h('td', {'class': 'mono'}, r.ip || ''));
      if (r.error) { row.appendChild(h('td', {colspan: 5, 'class': 'err'}, r.error)); return; }
      row.appendChild(h('td', {'class': 'mono'}, r.serial || ''));
      row.appendChild(h('td', {}, r['sw-version'] || ''));
      row.appendChild(h('td')).appendChild(haPill(r.state));
      row.appendChild(h('td')).appendChild(haPill(r.peer_state));
      row.appendChild(h('td')).appendChild(pill(r.config_sync, r.config_sync === 'synchronized' ? 'ok' : 'warn'));
    });
    if (!(d.rows || []).length) t.appendChild(h('tr')).appendChild(h('td', {colspan: 7, 'class': 'muted'}, 'No firewalls in the topology.'));
    return wrap;
  }

  // ---- navigation progress + busy forms ----
  var root = document.documentElement, navTimer = null;
  function navigating(tab) {
    root.classList.add('navigating');
    if (tab) tab.classList.add('pending');
    clearTimeout(navTimer);   // a download does not leave the page: give up after 30 s
    navTimer = setTimeout(endNav, 30000);
  }
  function endNav() {
    root.classList.remove('navigating');
    Array.prototype.forEach.call(document.querySelectorAll('header.top nav a.pending'), function (a) { a.classList.remove('pending'); });
  }
  function unbusy() {
    Array.prototype.forEach.call(document.querySelectorAll('form[data-busy]'), function (f) {
      var b = f._panelBtn;
      f._panelBusy = false; f._panelBtn = null;
      if (!b) return;
      b.classList.remove('busy');
      b.removeAttribute('aria-busy');
      if (b._panelOrig) { clear(b); b.appendChild(b._panelOrig); b._panelOrig = null; }
    });
  }

  document.addEventListener('click', function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var a = ev.target.closest && ev.target.closest('a[href]');
    if (!a || !(a instanceof HTMLAnchorElement) || a.hasAttribute('download') || a.getAttribute('role') === 'button') return;
    var raw = a.getAttribute('href');
    if (!raw || raw.charAt(0) === '#' || (a.target && a.target !== '_self') || a.origin !== location.origin) return;
    if (a.hash && a.pathname === location.pathname && a.search === location.search) return;
    if (/\.(pdf|json|pcap|csv|txt|zip)$/i.test(a.pathname)) return;   // downloads
    var tab = a.closest('header.top nav') ? a : null;
    setTimeout(function () { if (!ev.defaultPrevented) navigating(tab); }, 0);
  });

  document.addEventListener('submit', function (ev) {
    var f = ev.target, busyText = f.getAttribute('data-busy');
    if (busyText !== null && f._panelBusy) { ev.preventDefault(); return; }   // double submit
    if (ev.defaultPrevented) return;
    var b = null;
    if (busyText !== null) {
      f._panelBusy = true;   // set now so a quick second submit is blocked
      b = ev.submitter || f.querySelector('button:not([type=button])');
    }
    setTimeout(function () {
      if (ev.defaultPrevented) { f._panelBusy = false; return; }   // a later handler cancelled it
      if (f.target && f.target !== '_self') { f._panelBusy = false; return; }
      navigating(null);
      if (!b || b.tagName !== 'BUTTON') return;
      // never disable the submitter: its name=action value=... must reach the server
      f._panelBtn = b;
      b.classList.add('busy');
      b.setAttribute('aria-busy', 'true');
      var frag = document.createDocumentFragment();
      while (b.firstChild) frag.appendChild(b.firstChild);
      b._panelOrig = frag;
      b.textContent = busyText;
    }, 0);
  });

  window.addEventListener('pageshow', function () { clearTimeout(navTimer); endNav(); unbusy(); });

  document.addEventListener('DOMContentLoaded', function () {
    document.body.appendChild(h('div', {'class': 'navprogress', 'aria-hidden': 'true'})).appendChild(h('div'));
    var box = document.getElementById('fw-status');
    if (box) {
      liveCard({card: document.getElementById('fw-card'), box: box, updated: document.getElementById('fw-updated'),
                dataEl: document.getElementById('fw-status-data'), render: statusTable,
                failText: 'The panel could not read the firewalls'});
    }
    // server-rendered loaders: the counter starts at navigation start, when the user clicked
    var t0 = Date.now() - (window.performance && performance.now ? performance.now() : 0);
    Array.prototype.forEach.call(document.querySelectorAll('.loading'), function (ld) { tick(ld, t0); });
  });

  window.Panel = {h: h, clear: clear, loader: loader, ago: ago, getJSON: getJSON, liveCard: liveCard};
})();
