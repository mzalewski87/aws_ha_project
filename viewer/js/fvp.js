/**
 * Frontier Virtual Patching view (header mode "FVP").
 *
 * A separate, uncluttered SVG that shows only what FVP needs, in two stacked panels:
 *   A  attack flow: internet ➔ entry (CloudFront/WAF/NLB or the web EIP) ➔ active
 *      VM-Series (Threat Prevention + FVP pre-filter) ➔ server, with both outcomes;
 *   B  cloud communication: data plane ➔ Advanced Forwarding (PAE) ➔ FVP cloud,
 *      pre-filter download, research pipeline, Threat Vault report, content update.
 *
 * Geometry lives here; every text (node titles, lines, edge labels, steps) comes from
 * the active data set's `fvpView` (js/data_en.js, js/data.js), so PL and EN stay in sync.
 * Steps highlight nodes + edges; clicking a node opens its drawer entry (`comp`).
 */

const FVP_LAYOUT = {
  viewBox: [1400, 1040],
  panels: {
    a: { x: 10, y: 10, w: 1380, h: 520, color: "#EF4444" },
    b: { x: 10, y: 550, w: 1380, h: 480, color: "#F59E0B" }
  },
  // Plain containers (no click, no highlight).
  groups: [
    { id: "g-ha", panel: "a", x: 606, y: 72, w: 340, h: 318 },
    { id: "g-cloud", panel: "b", x: 704, y: 606, w: 670, h: 414 }
  ],
  nodes: {
    // Panel A — attack flow
    "atk":        { panel: "a", x: 34,   y: 175, w: 210, h: 130, tone: "threat" },
    "entry-cf":   { panel: "a", x: 284,  y: 80,  w: 280, h: 130 },
    "entry-web":  { panel: "a", x: 284,  y: 250, w: 280, h: 130 },
    "fw-active":  { panel: "a", x: 622,  y: 100, w: 308, h: 190, tone: "active" },
    "fw-passive": { panel: "a", x: 622,  y: 302, w: 308, h: 76,  tone: "passive" },
    "tgt-apache": { panel: "a", x: 1000, y: 80,  w: 366, h: 110 },
    "tgt-web":    { panel: "a", x: 1000, y: 250, w: 366, h: 130 },
    "out-fvp":    { panel: "a", x: 620,  y: 420, w: 320, h: 98,  tone: "good" },
    "out-nofvp":  { panel: "a", x: 960,  y: 420, w: 406, h: 98,  tone: "bad" },
    "a-pill":     { panel: "a", x: 700,  y: 38,  w: 300, h: 26,  tone: "pill" },
    // Panel B — cloud communication
    "b-fw":       { panel: "b", x: 34,   y: 640, w: 270, h: 130, tone: "active" },
    "b-pae":      { panel: "b", x: 350,  y: 640, w: 310, h: 130 },
    "b-cloud":    { panel: "b", x: 724,  y: 640, w: 300, h: 130, tone: "cloud" },
    "b-research": { panel: "b", x: 1054, y: 640, w: 300, h: 130, tone: "cloud" },
    "b-panel":    { panel: "b", x: 34,   y: 810, w: 270, h: 100 },
    "b-prereq":   { panel: "b", x: 350,  y: 810, w: 310, h: 100 },
    "b-storage":  { panel: "b", x: 724,  y: 810, w: 300, h: 100, tone: "cloud" },
    "b-content":  { panel: "b", x: 1054, y: 810, w: 300, h: 100, tone: "cloud" },
    "b-tv":       { panel: "b", x: 724,  y: 930, w: 300, h: 80,  tone: "cloud" }
  },
  // d = SVG path; lx/ly = label position; both = arrow heads on both ends.
  edges: {
    "a-atk-cf":   { panel: "a", d: "M 244 220 C 264 220, 264 145, 284 145" },
    "a-atk-web":  { panel: "a", d: "M 244 260 C 264 260, 264 315, 284 315" },
    "a-cf-fw":    { panel: "a", d: "M 564 145 C 594 145, 592 160, 622 160", lx: 572, ly: 136 },
    "a-web-fw":   { panel: "a", d: "M 564 315 C 594 315, 592 235, 622 235", lx: 572, ly: 300 },
    "a-pill-fw":  { panel: "a", d: "M 850 64 V 100", both: true, dashed: true },
    "a-fw-apache":{ panel: "a", d: "M 930 150 C 965 150, 965 135, 1000 135" },
    "a-fw-web":   { panel: "a", d: "M 930 210 C 965 210, 965 315, 1000 315" },
    "a-fw-fvp":   { panel: "a", d: "M 780 390 V 420", lx: 790, ly: 410 },
    "a-web-nofvp":{ panel: "a", d: "M 1183 380 V 420", lx: 1193, ly: 410 },
    "b-fw-pae":   { panel: "b", d: "M 304 700 H 350", both: true },
    "b-pae-cloud":{ panel: "b", d: "M 660 700 H 724", both: true, lx: 668, ly: 690 },
    "b-research-cloud": { panel: "b", d: "M 1054 700 H 1024", lx: 1028, ly: 690 },
    "b-storage-fw": { panel: "b", d: "M 874 810 V 790 H 327 V 745 H 304", lx: 470, ly: 784 },
    "b-research-content": { panel: "b", d: "M 1204 770 V 810", lx: 1212, ly: 795 },
    "b-panel-fw": { panel: "b", d: "M 169 810 V 770", lx: 177, ly: 795 },
    "b-panel-tv": { panel: "b", d: "M 169 910 V 970 H 724", lx: 330, ly: 962 }
  },
  // Where each step's number badge sits (panel ➔ list in step order).
  markers: {
    a: [[264, 182], [593, 228], [930, 100], [700, 51], [960, 420], [620, 420]],
    b: [[350, 810], [327, 690], [600, 790], [692, 720], [1039, 720], [34, 810], [1354, 810]]
  }
};

class FvpView {
  constructor(svg) {
    this.svg = svg;
    this.data = null;
    this.active = null; // { panel: "a" | "b", idx }
  }

  setData(fvpData) {
    this.data = fvpData;
  }

  static esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // Greedy word wrap by an estimated glyph width (no DOM measuring needed).
  static wrap(text, widthPx, fontSize) {
    const maxChars = Math.max(8, Math.floor(widthPx / (fontSize * 0.5)));
    const out = [];
    String(text).split(/\n/).forEach(par => {
      let line = "";
      par.split(/\s+/).forEach(word => {
        if (!word) return;
        if (!line) { line = word; return; }
        if ((line + " " + word).length > maxChars) { out.push(line); line = word; }
        else line += " " + word;
      });
      if (line) out.push(line);
    });
    return out;
  }

  render() {
    if (!this.svg || !this.data) return;
    const L = FVP_LAYOUT, D = this.data, esc = FvpView.esc;
    this.svg.setAttribute("viewBox", `0 0 ${L.viewBox[0]} ${L.viewBox[1]}`);

    let html = `
      <defs>
        ${["a", "b"].map(p => `
        <marker id="fvp-arrow-${p}" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 1 L 9 5 L 0 9 z" fill="${L.panels[p].color}" />
        </marker>`).join("")}
        <marker id="fvp-arrow-dim" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 1 L 9 5 L 0 9 z" fill="#64748B" />
        </marker>
      </defs>`;

    // Panels
    for (const [pid, p] of Object.entries(L.panels)) {
      const pd = (D.panels || []).find(x => x.id === pid) || {};
      html += `
        <g class="fvp-panel" id="fvp-panel-${pid}">
          <rect x="${p.x}" y="${p.y}" width="${p.w}" height="${p.h}" rx="14" class="fvp-panel-box" style="stroke:${p.color}55" />
          <text x="${p.x + 24}" y="${p.y + 30}" class="fvp-panel-title" style="fill:${p.color}">${esc(pd.title)}</text>
          <text x="${p.x + 24}" y="${p.y + 50}" class="fvp-panel-sub">${esc(pd.subtitle)}</text>
        </g>`;
    }

    // Groups
    L.groups.forEach(g => {
      html += `
        <g class="fvp-group">
          <rect x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="10" />
          <text x="${g.x + 14}" y="${g.y + 18}">${esc((D.groups || {})[g.id])}</text>
        </g>`;
    });

    // Edges
    html += `<g class="fvp-edges">`;
    for (const [eid, e] of Object.entries(L.edges)) {
      const label = (D.edgeLabels || {})[eid];
      html += `
        <g class="fvp-edge" id="fvp-edge-${eid}" data-panel="${e.panel}" style="--fvp-color:${L.panels[e.panel].color}">
          <path d="${e.d}" fill="none" class="fvp-edge-line ${e.dashed ? "dashed" : ""}"
            marker-end="url(#fvp-arrow-dim)" ${e.both ? `marker-start="url(#fvp-arrow-dim)"` : ""}
            data-marker="fvp-arrow-${e.panel}" />
          ${label && e.lx != null ? `<text x="${e.lx}" y="${e.ly}" class="fvp-edge-label">${esc(label)}</text>` : ""}
        </g>`;
    }
    html += `</g>`;

    // Nodes
    html += `<g class="fvp-nodes">`;
    for (const [nid, n] of Object.entries(L.nodes)) {
      const nd = (D.nodes || {})[nid];
      if (!nd) continue;
      const tone = n.tone || "plain";
      const clickable = nd.comp ? `onclick="window.app.selectComponent('${nd.comp}')"` : "";
      if (tone === "pill") {
        html += `
          <g class="fvp-node tone-pill" id="fvp-node-${nid}" ${clickable}>
            <rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="13" />
            <text x="${n.x + n.w / 2}" y="${n.y + 17}" text-anchor="middle" class="fvp-pill-text">${esc(nd.title)}</text>
          </g>`;
        continue;
      }
      const lines = [];
      (nd.lines || []).forEach(l => FvpView.wrap(l, n.w - 28, 11.5).forEach(w => lines.push(w)));
      const titleLines = FvpView.wrap(nd.title, n.w - 28, 13.5);
      let ty = n.y + 22;
      let inner = "";
      titleLines.forEach(t => { inner += `<text x="${n.x + 14}" y="${ty}" class="fvp-node-title">${esc(t)}</text>`; ty += 17; });
      ty += 2;
      const maxY = n.y + n.h - (nd.inner ? 64 : 8);
      lines.forEach(l => {
        if (ty > maxY) return;
        inner += `<text x="${n.x + 14}" y="${ty}" class="fvp-node-line">${esc(l)}</text>`;
        ty += 15;
      });
      if (nd.inner) {
        inner += `
          <rect x="${n.x + 14}" y="${n.y + n.h - 60}" width="${n.w - 28}" height="48" rx="7" class="fvp-inner" />
          <text x="${n.x + 26}" y="${n.y + n.h - 40}" class="fvp-inner-title">${esc(nd.inner[0])}</text>
          <text x="${n.x + 26}" y="${n.y + n.h - 23}" class="fvp-node-line">${esc(nd.inner[1] || "")}</text>`;
      }
      html += `
        <g class="fvp-node tone-${tone}" id="fvp-node-${nid}" data-panel="${n.panel}" style="--fvp-color:${L.panels[n.panel].color}" ${clickable}>
          <title>${esc(nd.title)}</title>
          <rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="10" class="fvp-node-box" />
          ${inner}
        </g>`;
    }
    html += `</g>`;

    // Step number badges
    html += `<g class="fvp-markers">`;
    for (const [pid, list] of Object.entries(L.markers)) {
      const pd = (D.panels || []).find(x => x.id === pid);
      if (!pd) continue;
      list.forEach(([x, y], i) => {
        if (!pd.steps[i]) return;
        html += `
          <g class="fvp-marker" id="fvp-marker-${pid}-${i}" style="--fvp-color:${L.panels[pid].color}"
             onclick="window.app.selectFvpStep('${pid}', ${i})">
            <title>${esc(pd.steps[i].title)}</title>
            <circle cx="${x}" cy="${y}" r="11" />
            <text x="${x}" y="${y + 4}" text-anchor="middle">${pid.toUpperCase()}${i + 1}</text>
          </g>`;
      });
    }
    html += `</g>`;

    this.svg.innerHTML = html;
    if (this.active) this.highlight(this.active.panel, this.active.idx);
  }

  highlight(panelId, idx) {
    const pd = (this.data.panels || []).find(x => x.id === panelId);
    const step = pd && pd.steps[idx];
    this.clearHighlight();
    if (!step) return;
    this.active = { panel: panelId, idx };
    this.svg.classList.add("fvp-has-active");
    (step.nodes || []).forEach(n => this.svg.querySelector(`#fvp-node-${n}`)?.classList.add("active"));
    (step.edges || []).forEach(e => {
      const g = this.svg.querySelector(`#fvp-edge-${e}`);
      if (!g) return;
      g.classList.add("active");
      const path = g.querySelector("path");
      const m = `url(#${path.dataset.marker})`;
      path.setAttribute("marker-end", m);
      if (path.hasAttribute("marker-start")) path.setAttribute("marker-start", m);
    });
    this.svg.querySelector(`#fvp-marker-${panelId}-${idx}`)?.classList.add("active");
    this.svg.querySelector(`#fvp-panel-${panelId}`)?.classList.add("active");
  }

  clearHighlight() {
    this.active = null;
    if (!this.svg) return;
    this.svg.classList.remove("fvp-has-active");
    this.svg.querySelectorAll(".active").forEach(el => el.classList.remove("active"));
    this.svg.querySelectorAll(".fvp-edge path").forEach(p => {
      p.setAttribute("marker-end", "url(#fvp-arrow-dim)");
      if (p.hasAttribute("marker-start")) p.setAttribute("marker-start", "url(#fvp-arrow-dim)");
    });
  }
}
