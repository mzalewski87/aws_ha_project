"""PDF reports of the FVP demo, built with reportlab:

* build_pdf      - one threat event (one threat-log entry of one run), with the cloud analysis
                   summarised when the panel has the Threat Vault report;
* build_atp_pdf  - the Threat Vault cloud analysis report of one entry on its own.

Both are pure functions of the stored run document and the normalised Threat Vault report
(threatvault.summarize): no firewall or AWS calls here, so they are unit-tested offline. They share
one look: a header with the Palo Alto Networks logo (brand.Logo, drawn as vectors; supplied at
deploy time from outside the repo, otherwise the plain text), an orange accent, a verdict card,
key-figure tiles and titled sections. Only the built-in PDF fonts are used (no font files on the
hosts), so every value is reduced to Latin-1 first.
"""
import calendar
import io
import time
from datetime import datetime, timezone

from reportlab.graphics.shapes import Circle, Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Flowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

INK, MUTED, LINE = colors.HexColor("#141414"), colors.HexColor("#5f6b7a"), colors.HexColor("#e2e6eb")
BRAND, BRAND_DARK, BRAND_SOFT = colors.HexColor("#fa582d"), colors.HexColor("#c2410c"), colors.HexColor("#fff0eb")
BAD, BAD_SOFT = colors.HexColor("#c0392b"), colors.HexColor("#fdecea")
WARN, WARN_SOFT = colors.HexColor("#b54708"), colors.HexColor("#fff4e5")
OK, OK_SOFT = colors.HexColor("#1a7f37"), colors.HexColor("#e6f4ea")
INFO, INFO_SOFT = colors.HexColor("#1d64d8"), colors.HexColor("#e8f0fe")
SOFT, PAPER = colors.HexColor("#f5f6f8"), colors.white
SEVERITY = {"critical": BAD, "high": colors.HexColor("#d9480f"), "medium": WARN, "low": INFO, "informational": MUTED}

FIELDS = [("time_generated", "Generated (firewall time)"), ("receive_time", "Received (firewall time)"),
          ("threatid", "Threat"), ("tid", "Threat ID"), ("severity", "Severity"),
          ("thr_category", "Threat category"), ("subtype", "Subtype"), ("action", "Action"),
          ("rule", "Rule"), ("app", "Application"), ("direction", "Direction"), ("misc", "URL / file"),
          ("from", "From zone"), ("to", "To zone"), ("proto", "Protocol"), ("sessionid", "Session ID"),
          ("device_name", "Firewall")]
BLOCKING = ("reset", "drop", "deny", "block")
MARGIN = 16 * mm


def latin1(value):
    """Built-in fonts are Latin-1 only; anything else becomes '?'."""
    return str(value if value is not None else "").encode("latin-1", "replace").decode("latin-1")


def blocked(entry):
    return any(b in (entry.get("action") or "") for b in BLOCKING)


def fit(text, font, size, width):
    """`text` shortened with '...' so it fits `width` points."""
    t = latin1(text)
    if stringWidth(t, font, size) <= width:
        return t
    while t and stringWidth(t + "...", font, size) > width:
        t = t[:-1]
    return t + "..."


def _p(text, style):
    return Paragraph(escape(latin1(text)), style)


def _hex(c):
    return "#" + c.hexval()[2:]


def _styles():
    base = dict(fontName="Helvetica", fontSize=9.2, leading=12.4, textColor=INK, alignment=TA_LEFT)
    return {
        "body": ParagraphStyle("body", **base),
        "muted": ParagraphStyle("muted", **{**base, "textColor": MUTED, "fontSize": 8.3, "leading": 11}),
        "key": ParagraphStyle("key", **{**base, "textColor": MUTED, "fontSize": 8.3, "leading": 11.5}),
        "mono": ParagraphStyle("mono", **{**base, "fontName": "Courier", "fontSize": 8.2, "leading": 10.8}),
        "h3": ParagraphStyle("h3", **{**base, "fontName": "Helvetica-Bold", "fontSize": 10.5, "leading": 13.5}),
        "sub": ParagraphStyle("sub", **{**base, "fontName": "Helvetica-Bold", "fontSize": 8.3, "leading": 11,
                                        "textColor": MUTED, "spaceBefore": 4}),
    }


# ---- building blocks ------------------------------------------------------------------------
class Section(Flowable):
    """Section title: orange marker, bold title, hairline to the right margin."""

    def __init__(self, title, space=10):
        super().__init__()
        self.title, self.spaceBefore, self.keepWithNext = latin1(title), space, 1

    def wrap(self, aw, ah):
        self.width, self.height = aw, 20
        return aw, self.height

    def draw(self):
        c = self.canv
        c.setFillColor(BRAND)
        c.roundRect(0, 4, 3.4, 12, 1.4, stroke=0, fill=1)
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 11.5)
        c.drawString(10, 6, self.title)
        x = 10 + stringWidth(self.title, "Helvetica-Bold", 11.5) + 8
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(x, 10, self.width, 10)


class Hero(Flowable):
    """Verdict card: a coloured block with the verdict word, then the headline and detail lines."""

    def __init__(self, word, sub, color, soft, title, lines, height=31 * mm):
        super().__init__()
        self.word, self.sub, self.color, self.soft = word, sub, color, soft
        self.title, self.lines, self.height = title, lines, height

    def wrap(self, aw, ah):
        self.width = aw
        return aw, self.height

    def draw(self):
        c, w, h = self.canv, self.width, self.height
        bw = 47 * mm
        c.setFillColor(self.soft)
        c.roundRect(0, 0, w, h, 7, stroke=0, fill=1)
        c.setFillColor(self.color)
        c.roundRect(0, 0, bw, h, 7, stroke=0, fill=1)
        c.rect(bw - 8, 0, 8, h, stroke=0, fill=1)
        c.setFillColor(PAPER)
        size = 19 if stringWidth(self.word, "Helvetica-Bold", 19) < bw - 12 else 14
        c.setFont("Helvetica-Bold", size)
        c.drawCentredString(bw / 2, h / 2 + 1, latin1(self.word))
        c.setFont("Helvetica", 8.3)
        c.drawCentredString(bw / 2, h / 2 - 12, fit(self.sub, "Helvetica", 8.3, bw - 10))
        x, room = bw + 13, w - bw - 22
        c.setFillColor(INK)
        c.setFont("Helvetica-Bold", 14)
        c.drawString(x, h - 25, fit(self.title, "Helvetica-Bold", 14, room))
        y = h - 41
        for i, line in enumerate(self.lines[:3]):
            c.setFillColor(MUTED if i == 0 else INK)
            c.setFont("Helvetica", 9)
            c.drawString(x, y, fit(line, "Helvetica", 9, room))
            y -= 14


class Tiles(Flowable):
    """A row of key-figure tiles: (label, value, accent colour)."""

    def __init__(self, items, height=16 * mm):
        super().__init__()
        self.items, self.height, self.spaceBefore = items, height, 6

    def wrap(self, aw, ah):
        self.width = aw
        return aw, self.height

    def draw(self):
        c, h, gap = self.canv, self.height, 6
        tw = (self.width - gap * (len(self.items) - 1)) / len(self.items)
        for i, (label, value, accent) in enumerate(self.items):
            x = i * (tw + gap)
            c.setFillColor(SOFT)
            c.roundRect(x, 0, tw, h, 5, stroke=0, fill=1)
            c.setFillColor(accent or BRAND)
            c.roundRect(x + 5, 7, 3, h - 14, 1.5, stroke=0, fill=1)
            c.setFillColor(MUTED)
            c.setFont("Helvetica-Bold", 6.8)
            c.drawString(x + 14, h - 15, fit(str(label).upper(), "Helvetica-Bold", 6.8, tw - 20))
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 11.5)
            c.drawString(x + 14, 11, fit(value if value not in (None, "") else "-", "Helvetica-Bold", 11.5, tw - 20))


def _panel(content, width, bg=SOFT, pad=8, accent=None):
    """Content in a rounded, tinted box (optionally with a coloured left edge)."""
    t = Table([[content]], colWidths=[width])
    style = [("BACKGROUND", (0, 0), (-1, -1), bg), ("ROUNDEDCORNERS", [6, 6, 6, 6]),
             ("LEFTPADDING", (0, 0), (-1, -1), pad + (3 if accent else 0)), ("RIGHTPADDING", (0, 0), (-1, -1), pad),
             ("TOPPADDING", (0, 0), (-1, -1), pad - 2), ("BOTTOMPADDING", (0, 0), (-1, -1), pad)]
    if accent:
        style.append(("LINEBEFORE", (0, 0), (0, -1), 3, accent))
    t.setStyle(TableStyle(style))
    return t


def _chips(items, st):
    """Inline labels with a tinted background, e.g. severity: critical."""
    parts = []
    for text, color in items:
        if text:
            soft = BAD_SOFT if color in (BAD, SEVERITY["high"]) else SOFT
            parts.append(f'<font backColor="{_hex(soft)}" color="{_hex(color or INK)}">&nbsp;{escape(latin1(text))}&nbsp;</font>')
    return Paragraph("&nbsp;&nbsp;".join(parts), st["body"]) if parts else Spacer(1, 1)


def _kv_table(pairs, st, width, zebra=False):
    rows = [[_p(k, st["key"]), _p(v, st["mono"] if mono else st["body"])] for k, v, mono in pairs if v]
    if not rows:
        return Spacer(1, 1)
    t = Table(rows, colWidths=[width * 0.38, width * 0.62])
    style = [("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
             ("LEFTPADDING", (0, 0), (-1, -1), 4)]
    if zebra:
        style.append(("ROWBACKGROUNDS", (0, 0), (-1, -1), [PAPER, SOFT]))
    t.setStyle(TableStyle(style))
    return t


def _grid(pairs, st, width):
    """key/value pairs in two side-by-side columns (key, value, key, value), zebra rows."""
    pairs = [(k, v) for k, v in pairs if v]
    half = (len(pairs) + 1) // 2
    rows = []
    for i in range(half):
        row = [_p(pairs[i][0], st["key"]), _p(pairs[i][1], st["body"])]
        j = i + half
        row += [_p(pairs[j][0], st["key"]), _p(pairs[j][1], st["body"])] if j < len(pairs) else ["", ""]
        rows.append(row)
    if not rows:
        return Spacer(1, 1)
    t = Table(rows, colWidths=[width * 0.19, width * 0.31, width * 0.19, width * 0.31])
    t.setStyle(TableStyle([("ROWBACKGROUNDS", (0, 0), (-1, -1), [PAPER, SOFT]), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("TOPPADDING", (0, 0), (-1, -1), 3),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 5)]))
    return t


def _arrow(d, x1, y1, x2, y2, color, width=1.6, dash=None):
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=width, strokeDashArray=dash))
    dx, dy = x2 - x1, y2 - y1
    n = max((dx * dx + dy * dy) ** 0.5, 1)
    ux, uy = dx / n, dy / n
    d.add(Polygon([x2, y2, x2 - 7 * ux - 3.5 * uy, y2 - 7 * uy + 3.5 * ux,
                   x2 - 7 * ux + 3.5 * uy, y2 - 7 * uy - 3.5 * ux],
                  fillColor=color, strokeColor=color, strokeWidth=0.5))


def _num(d, x, y, n, color):
    d.add(Circle(x, y, 7, fillColor=color, strokeColor=PAPER, strokeWidth=1.5))
    d.add(String(x, y - 3, str(n), fontName="Helvetica-Bold", fontSize=8, fillColor=PAPER, textAnchor="middle"))


def _node(d, cx, cy, title, sub, stroke, fill=PAPER, dim=False):
    w, h = 104, 40
    d.add(Rect(cx - w / 2, cy - h / 2, w, h, rx=7, ry=7, fillColor=fill, strokeColor=stroke,
               strokeWidth=1.4, fillOpacity=0.5 if dim else 1, strokeOpacity=0.45 if dim else 1))
    d.add(String(cx, cy + 3, latin1(title), fontName="Helvetica-Bold", fontSize=9.5,
                 fillColor=MUTED if dim else INK, textAnchor="middle"))
    d.add(String(cx, cy - 10, latin1(sub)[:24], fontName="Helvetica", fontSize=7.5, fillColor=MUTED, textAnchor="middle"))


def chain_drawing(run, entry, width=170 * mm):
    """Source -> firewall rule -> FVP cloud (Advanced Forwarding) -> verdict -> action -> server,
    with numbered steps (explained in chain_legend)."""
    d = Drawing(width, 118)
    k = width / 500.0
    xs = [55 * k, 190 * k, 330 * k, 440 * k]
    low, high = 32, 90
    blk = blocked(entry)
    _node(d, xs[0], low, "Source", entry.get("src", ""), LINE)
    _node(d, xs[1], low, "Firewall", "rule " + (entry.get("rule") or "?"), BRAND, BRAND_SOFT)
    _node(d, xs[2], high, "FVP cloud", "Advanced Forwarding", INFO, INFO_SOFT)
    _node(d, xs[3], low, "Server", f"{entry.get('dst', '')}:{entry.get('dport', '')}", LINE, dim=blk)
    _arrow(d, xs[0] + 52, low, xs[1] - 53, low, MUTED)
    _num(d, (xs[0] + xs[1]) / 2, low + 12, 1, MUTED)
    _arrow(d, xs[1] + 8, low + 21, xs[2] - 44, high - 20, INFO)
    _num(d, (xs[1] + xs[2]) / 2 - 22, (low + high) / 2 + 9, 2, INFO)
    _arrow(d, xs[2] + 16, high - 21, xs[1] + 46, low + 21, BAD, dash=[3, 2])
    _num(d, (xs[1] + xs[2]) / 2 + 40, (low + high) / 2 - 6, 3, BAD)
    end = xs[3] - 52
    _arrow(d, xs[1] + 52, low, end - (12 if blk else 0), low, BAD if blk else OK)
    _num(d, (xs[1] + xs[3]) / 2 + 10, low - 13, 4, BAD if blk else OK)
    if blk:
        x0 = end - 6
        d.add(Line(x0 - 5, low - 5, x0 + 5, low + 5, strokeColor=BAD, strokeWidth=2.4))
        d.add(Line(x0 - 5, low + 5, x0 + 5, low - 5, strokeColor=BAD, strokeWidth=2.4))
    return d


def chain_legend(entry, st, width):
    blk = blocked(entry)
    steps = [(MUTED, "Exploit sent", "the demo session's client data, over a real TCP session"),
             (INFO, "Pre-filter match", "the firewall holds the session and forwards it to the FVP cloud"),
             (BAD, f"Verdict: malicious ({entry.get('tid') or '?'})", "the cloud answers within the session"),
             (BAD if blk else OK, f"Action: {entry.get('action') or '?'}",
              "never reaches the server" if blk else "logged, the session continued")]
    cells = [Paragraph(f'<font color="{_hex(c)}"><b>{n}</b></font>&nbsp; <b>{escape(latin1(t))}</b><br/>'
                       f'<font color="{_hex(MUTED)}" size="7.6">{escape(latin1(s))}</font>', st["body"])
             for n, (c, t, s) in enumerate(steps, 1)]
    t = Table([cells], colWidths=[width / 4] * 4)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 3),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 5)]))
    return t


def family_bars(fams, width):
    """Horizontal confidence bars of the malware families a detection service named."""
    rows = fams[:8]
    d = Drawing(width, 14 * len(rows) + 2)
    label_w, val_w = width * 0.36, 34
    bar_w = width - label_w - val_w - 8
    for n, f in enumerate(rows):
        y = d.height - 12 - 14 * n
        conf = f.get("confidence")
        pct = None if conf is None else max(0.0, min(100.0, conf * 100 if conf <= 1 else conf))
        d.add(String(0, y + 1, latin1(f.get("name", ""))[:40], fontName="Helvetica", fontSize=8, fillColor=INK))
        d.add(Rect(label_w, y, bar_w, 8, rx=4, ry=4, fillColor=LINE, strokeColor=None))
        if pct:
            d.add(Rect(label_w, y, bar_w * pct / 100, 8, rx=4, ry=4, fillColor=BAD if pct >= 70 else INFO, strokeColor=None))
        d.add(String(width, y + 1, "?" if pct is None else f"{pct:.0f} %", fontName="Helvetica-Bold", fontSize=8,
                     fillColor=INK, textAnchor="end"))
    return d


# ---- Threat Vault report parts (shared by both PDFs) ------------------------------------------
def _services(sm):
    return [sv for t in sm.get("transactions") or [] for sv in t.get("services") or []]


def _first_result(sm):
    for sv in _services(sm):
        for res in sv.get("results") or []:
            return sv, res
    svcs = _services(sm)
    return (svcs[0] if svcs else {}), {}


def _verdict_style(verdict):
    v = (verdict or "").lower()
    if "malicious" in v or v == "1":
        return "MALICIOUS", BAD, BAD_SOFT
    if "benign" in v or v == "0":
        return "BENIGN", OK, OK_SOFT
    return (latin1(verdict).upper() or "NO VERDICT"), MUTED, SOFT


def service_card(sv, st, width):
    """One detection service's result: name + verdict, signature results, families, payload names."""
    inner = []
    head = [sv.get("name") or "detection service"]
    inner.append(Paragraph(f"<b>{escape(latin1(head[0]))}</b>", st["h3"]))
    chips = []
    if sv.get("verdict"):
        chips.append(("verdict: " + sv["verdict"], BAD if _verdict_style(sv["verdict"])[1] is BAD else OK))
    if sv.get("status"):
        chips.append((sv["status"], MUTED))
    if sv.get("time"):
        chips.append(("detected " + sv["time"], MUTED))
    inner.append(_chips(chips, st))
    for res in sv.get("results") or []:
        inner.append(Spacer(1, 4))
        line = " · ".join(x for x in (res.get("threat_name"), res.get("signature_id") and "signature " + res["signature_id"]) if x)
        inner.append(Paragraph(f"<b>{escape(latin1(line))}</b>", st["body"]))
        sev = (res.get("severity") or "").lower()
        inner.append(_chips([(res.get("severity") and "severity: " + res["severity"], SEVERITY.get(sev, INK)),
                             (res.get("category") and "category: " + res["category"], INK),
                             (res.get("verdict") and "verdict: " + res["verdict"], INK),
                             (res.get("default_action") and "default action " + res["default_action"], INK)], st))
        if res.get("description"):
            inner.append(_p(res["description"], st["body"]))
        dates = " · ".join(f"{lbl} {res[k]}" for k, lbl in (("released_at", "signature released"), ("updated_at", "updated")) if res.get(k))
        if dates:
            inner.append(_p(dates, st["muted"]))
    for k, v in (sv.get("attack") or {}).items():
        inner.append(Paragraph(f"<b>{escape(latin1(k))}:</b> {escape(latin1(v))}", st["body"]))
    if sv.get("families"):
        inner += [_p("Malware families (confidence)", st["sub"]), family_bars(sv["families"], width - 26)]
    # Payload values are only named here (the bytes themselves stay in the JSON download).
    pay = sv.get("payload") or {}
    if pay:
        inner.append(_p("Payload seen by the cloud: " + ", ".join(f"{k} ({len(v)} chars)" for k, v in list(pay.items())[:8]),
                        st["muted"]))
    accent = BAD if _verdict_style(sv.get("verdict"))[1] is BAD else BRAND
    return _panel(inner, width, bg=BAD_SOFT if accent is BAD else SOFT, accent=accent)


def _fw_session(sm, st, full):
    fw, ses = sm.get("firewall") or {}, sm.get("session") or {}
    half = full / 2 - 6
    two = Table([[[_p("Firewall", st["sub"]), _kv_table([("Hostname", fw.get("hostname"), 0), ("Model", fw.get("model"), 0),
                                                          ("PAN-OS", fw.get("panos"), 0), ("Content", fw.get("content"), 0),
                                                          ("Address seen by the cloud", fw.get("mgmt_ip"), 0)], st, half)],
                  [_p("Session", st["sub"]), _kv_table([("Session ID", ses.get("id"), 0), ("Timestamp", ses.get("time"), 0),
                                                         ("Source", ses.get("source"), 0), ("Destination", ses.get("destination"), 0),
                                                         ("Payload type", ses.get("payload_type"), 0)], st, half)]]],
                colWidths=[full / 2, full / 2])
    two.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                             ("RIGHTPADDING", (0, 0), (0, -1), 12)]))
    return two


def _mitre_cves(sm, st, full):
    flow = []
    if sm.get("mitre"):
        flow += [Section("MITRE ATT&CK techniques"), _chips([(t, INFO) for t in sm["mitre"]], st)]
    if sm.get("cves"):
        rows = [[_p(h, st["key"]) for h in ("CVE", "Name", "Severity", "Score", "Confidence")]]
        rows += [[_p(c.get(k, ""), st["body"]) for k in ("id", "name", "severity", "score", "confidence")] for c in sm["cves"]]
        ct = Table(rows, colWidths=[full * 0.2, full * 0.4, full * 0.14, full * 0.1, full * 0.16], repeatRows=1)
        ct.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [PAPER, SOFT])]))
        flow += [Section("CVE mapping"), ct]
    return flow


def cloud_section(entry, atp, st, full):
    """Flowables of the event report's 'Cloud analysis' part: the Threat Vault report when the
    panel has it, otherwise the report id and why the report is not in this PDF."""
    out = [Section("Cloud analysis (Threat Vault)")]
    atp = atp or {}
    sm = atp.get("summary") if atp.get("status") == "ok" else None
    if not sm:
        inner = []
        for k, v in (entry.get("reports") or {}).items():
            inner += [_p(k.replace("_", " "), st["key"]), _p(v, st["mono"]), Spacer(1, 3)]
        if not entry.get("reports"):
            inner.append(_p("No cloud report id in this log entry.", st["body"]))
        inner.append(_p(atp.get("message") or "The full cloud report is only available from the Threat Vault API "
                        "(the firewall logs just its id); the panel adds it here once its Threat Vault key is set.",
                        st["muted"]))
        return out + [_panel(inner, full)]
    svcs = _services(sm)
    out.append(_p(f"Report {sm.get('report_id') or atp.get('report_id') or '?'} - {len(svcs)} detection service "
                  f"result(s), {len(sm.get('mitre') or [])} MITRE ATT&CK technique(s), "
                  f"{len(sm.get('cves') or [])} CVE match(es). The panel offers this report as its own PDF too.", st["muted"]))
    if sm.get("error"):
        out.append(_p("Report error: " + sm["error"], st["body"]))
    out += [Spacer(1, 4), _fw_session(sm, st, full)]
    flow = [KeepTogether(out)]
    for t in sm.get("transactions") or []:
        part = [Spacer(1, 6), _p(f"Transaction {t.get('id') or '?'}", st["sub"])]
        if t.get("sha256"):
            part.append(_p("payload SHA256 " + t["sha256"], st["mono"]))
        for sv in t.get("services") or []:
            part += [Spacer(1, 4), service_card(sv, st, full)]
        flow.append(KeepTogether(part))
    return flow + _mitre_cves(sm, st, full)


# ---- page frame -----------------------------------------------------------------------------
def _frame(kind, stamp, footer, logo):
    """Header (logo or text, report kind, time) and footer on every page."""
    def draw(canvas, doc):
        w, h = A4
        canvas.saveState()
        canvas.setFillColor(BRAND)
        canvas.rect(0, h - 2.2 * mm, w, 2.2 * mm, stroke=0, fill=1)
        top = h - 17 * mm
        if logo is not None:
            logo.draw(canvas, MARGIN, top, 8.5 * mm)
        else:
            canvas.setFillColor(INK)
            canvas.setFont("Helvetica-Bold", 14)
            canvas.drawString(MARGIN, top + 2.5 * mm, "Palo Alto Networks")
        canvas.setFillColor(BRAND_DARK)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawRightString(w - MARGIN, top + 5 * mm, latin1(kind).upper())
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(w - MARGIN, top + 0.8 * mm, latin1(stamp))
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.6)
        canvas.line(MARGIN, h - 21.5 * mm, w - MARGIN, h - 21.5 * mm)
        canvas.line(MARGIN, 13.5 * mm, w - MARGIN, 13.5 * mm)
        canvas.setFont("Helvetica", 7.2)
        canvas.drawString(MARGIN, 9.5 * mm, fit(footer, "Helvetica", 7.2, w - 2 * MARGIN - 40))
        canvas.drawRightString(w - MARGIN, 9.5 * mm, f"Page {doc.page}")
        canvas.restoreState()
    return draw


def _doc(buf, title, compress):
    return SimpleDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=27 * mm,
                             bottomMargin=19 * mm, title=title, author="Lab admin panel",
                             pageCompression=1 if compress else 0)


def _run_block(run, st, full):
    started = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(run["started"])) if run.get("started") else "?"
    meta = (f"Run started {started} by "
            f"{run.get('user') or '?'} · target {run.get('target') or '?'} · firewall {run.get('firewall') or '?'}")
    block = [Section("Demo run"), _p(meta, st["muted"]), Spacer(1, 3)]
    rows = []
    for s in run.get("steps") or []:
        color = {True: OK, False: BAD}.get(s.get("ok"), LINE)
        rows.append([Paragraph(f'<font name="ZapfDingbats" color="{_hex(color)}">l</font>', st["body"]),
                     _p(f"+{s.get('t', '')} s", st["key"]), _p(s.get("msg", ""), st["body"]),
                     _p({True: "ok", False: "failed"}.get(s.get("ok"), ""), st["key"])])
    if rows:
        tl = Table(rows, colWidths=[full * 0.04, full * 0.1, full * 0.74, full * 0.12])
        tl.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        block.append(tl)
    return KeepTogether(block)


# ---- the two reports ------------------------------------------------------------------------
def build_pdf(run, entry, generated_by="", now=None, compress=True, atp=None, logo=None):
    """bytes of an A4 PDF for one threat-log entry of one FVP demo run; `atp` = the panel's
    answer for the entry's Threat Vault report ({status, summary, message, ...}) or None;
    `logo` = brand.Logo or None (text)."""
    st = _styles()
    now = now if now is not None else time.time()
    stamp = "Generated " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))
    buf = io.BytesIO()
    doc = _doc(buf, "FVP threat event report", compress)
    full = doc.width
    blk = blocked(entry)
    sev = (entry.get("severity") or "").lower()
    hero = Hero("BLOCKED" if blk else "DETECTED", f"action: {entry.get('action') or 'none'}",
                BAD if blk else WARN, BAD_SOFT if blk else WARN_SOFT,
                entry.get("threatid") or "Threat",
                [f"Threat ID {entry.get('tid') or '?'} · {entry.get('severity') or 'severity ?'} · "
                 f"{entry.get('thr_category') or entry.get('subtype') or ''}",
                 f"{entry.get('src', '?')}:{entry.get('sport') or '?'} -> {entry.get('dst', '?')}:{entry.get('dport') or '?'}"
                 f" · session {entry.get('sessionid') or '?'}",
                 f"Firewall {entry.get('device_name') or run.get('firewall') or '?'} · logged {entry.get('receive_time') or '?'}"])
    story = [Spacer(1, 2), hero,
             Tiles([("Severity", entry.get("severity"), SEVERITY.get(sev, BRAND)),
                    ("Category", entry.get("thr_category") or entry.get("subtype"), BRAND),
                    ("Application", entry.get("app"), INFO), ("Rule", entry.get("rule"), OK)])]
    story += [Section("Attack chain"),
              _panel([chain_drawing(run, entry, full - 16), chain_legend(entry, st, full - 16)], full)]
    pairs = [("Source -> destination", f"{entry.get('src', '?')}:{entry.get('sport') or '?'} -> "
                                       f"{entry.get('dst', '?')}:{entry.get('dport') or '?'}")]
    pairs += [(label, entry.get(key)) for key, label in FIELDS if entry.get(key)]
    story += [Section("Event details"), _grid(pairs, st, full)]
    story += cloud_section(entry, atp, st, full)
    story.append(_run_block(run, st, full))
    footer = (f"Generated by {generated_by or 'the admin panel'} · Lab admin panel, FVP demo · sources: the firewall "
              f"threat log (read-only XML API) and the Threat Vault API")
    page = _frame("Threat event report", stamp, footer, logo)
    doc.build(story, onFirstPage=page, onLaterPages=page)
    return buf.getvalue()


def _epoch(text):
    """Seconds since the epoch from the timestamps Threat Vault uses, or None."""
    t = (text or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S UTC",):
        try:
            return calendar.timegm(time.strptime(t, fmt))
        except ValueError:
            pass
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    except ValueError:
        return None


def _delta(a, b):
    if a is None or b is None or b < a:
        return ""
    s = int(round(b - a))
    if s < 60:
        return f"+{s} s"
    if s < 3600:
        return f"+{s // 60} min {s % 60} s"
    return f"+{s // 3600} h {s % 3600 // 60} min"


def timeline_drawing(points, width):
    """Dots on a line: [(label, time text, epoch or None, colour)], with the time between them."""
    d = Drawing(width, 62)
    n = len(points)
    x0, x1, y = 40, width - 40, 34
    d.add(Line(x0, y, x1, y, strokeColor=LINE, strokeWidth=3))
    xs = [x0 + (x1 - x0) * i / max(n - 1, 1) for i in range(n)]
    for i, (label, when, ep, color) in enumerate(points):
        if i:
            gap = _delta(points[i - 1][2], ep)
            if gap:
                d.add(String((xs[i - 1] + xs[i]) / 2, y + 6, gap, fontName="Helvetica-Bold", fontSize=8,
                             fillColor=MUTED, textAnchor="middle"))
        d.add(Circle(xs[i], y, 6.5, fillColor=color, strokeColor=PAPER, strokeWidth=2))
        d.add(String(xs[i], y - 17, latin1(label), fontName="Helvetica-Bold", fontSize=8.5, fillColor=INK, textAnchor="middle"))
        d.add(String(xs[i], y - 28, latin1(when or "-")[:30], fontName="Helvetica", fontSize=7.5, fillColor=MUTED,
                     textAnchor="middle"))
    return d


def build_atp_pdf(run, entry, atp, generated_by="", now=None, compress=True, logo=None):
    """bytes of an A4 PDF of the Threat Vault cloud analysis report of one threat-log entry;
    `atp` must carry a normalised summary (status ok)."""
    st = _styles()
    sm = (atp or {}).get("summary") or {}
    now = now if now is not None else time.time()
    stamp = "Generated " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))
    buf = io.BytesIO()
    doc = _doc(buf, "Threat Vault cloud analysis report", compress)
    full = doc.width
    svcs = _services(sm)
    sv, res = _first_result(sm)
    word, color, soft = _verdict_style(sv.get("verdict") or res.get("verdict"))
    rid = sm.get("report_id") or (atp or {}).get("report_id") or "?"
    headline = res.get("threat_name") or entry.get("threatid") or "Cloud analysis"
    lines = [f"{sv.get('name') or 'detection service'}" + (f" · signature {res['signature_id']}" if res.get("signature_id") else ""),
             f"Report {rid[:16] + '...' + rid[-8:] if len(rid) > 30 else rid}",
             f"Firewall log: {entry.get('threatid') or '?'} ({entry.get('tid') or '?'}) · action {entry.get('action') or '?'}"]
    sev = (res.get("severity") or entry.get("severity") or "").lower()
    story = [Spacer(1, 2), Hero(word, "cloud verdict", color, soft, headline, lines),
             Tiles([("Severity", res.get("severity") or entry.get("severity"), SEVERITY.get(sev, BRAND)),
                    ("Category", res.get("category") or entry.get("thr_category"), BRAND),
                    ("Default action", res.get("default_action"), INFO),
                    ("Detection services", str(len(svcs)), OK)])]
    if sm.get("error"):
        story += [Spacer(1, 4), _p("Report error: " + sm["error"], st["body"])]
    ses = sm.get("session") or {}
    fetched = (atp or {}).get("fetched")
    utc = lambda ep: time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ep)) if ep else None  # noqa: E731
    points = [("Session", ses.get("time"), _epoch(ses.get("time"))),
              ("Cloud detection", sv.get("time"), _epoch(sv.get("time"))),
              ("Report fetched", None, fetched)]
    # one time zone on the line (UTC); a point without a usable time is left out
    points = [(label, utc(ep) or raw, ep, c) for (label, raw, ep), c in zip(points, (MUTED, color, INFO)) if ep or raw]
    if len(points) >= 2:
        story += [Section("Timeline"), _panel(timeline_drawing(points, full - 16), full)]
    story += [Section("Firewall and session"), _fw_session(sm, st, full)]
    story.append(Section("Detection results"))
    for t in sm.get("transactions") or []:
        part = [_p(f"Transaction {t.get('id') or '?'}" + (f" · payload SHA256 {t['sha256']}" if t.get("sha256") else ""),
                   st["sub"])]
        for one in t.get("services") or []:
            part += [Spacer(1, 4), service_card(one, st, full)]
        story.append(KeepTogether(part + [Spacer(1, 4)]))
    if not svcs:
        story.append(_p("The report lists no detection service results.", st["muted"]))
    story += _mitre_cves(sm, st, full)
    started = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(run["started"])) if run.get("started") else "?"
    about = [_p(f"Source: the Threat Vault API (Advanced Threat Prevention reports), looked up by the Cloud Report ID "
                f"the firewall logged. Fetched {utc(fetched) or '?'}"
                f"{' (stored copy)' if (atp or {}).get('cached') else ''}.", st["muted"]),
             _p(f"Report ID {rid}", st["mono"]),
             _p(f"Demo run started {started} by {run.get('user') or '?'} · target {run.get('target') or '?'} · firewall "
                f"{run.get('firewall') or '?'} · session {entry.get('sessionid') or '?'}. The payload bytes and the "
                f"sample capture are not printed here; they stay in the panel's JSON / PCAP downloads.", st["muted"])]
    story += [Section("About this report"), _panel(about, full)]
    footer = (f"Generated by {generated_by or 'the admin panel'} · Lab admin panel, FVP demo · source: the Threat "
              f"Vault API cloud analysis report")
    page = _frame("Cloud analysis report", stamp, footer, logo)
    doc.build(story, onFirstPage=page, onLaterPages=page)
    return buf.getvalue()
