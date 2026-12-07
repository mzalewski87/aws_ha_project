"""PDF report of one FVP demo event (one threat-log entry of one run), built with reportlab.

Pure function of the stored run document and, when the panel has fetched it, the normalised
Threat Vault cloud report (threatvault.summarize): no firewall or AWS calls here, so it is
unit-tested offline. Only the built-in PDF fonts are used (no font files on the hosts), so every value is
reduced to Latin-1 first.
"""
import io
import time

from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

INK, MUTED, LINE = colors.HexColor("#1f2937"), colors.HexColor("#6b7280"), colors.HexColor("#d1d5db")
NAVY, BAD, BAD_SOFT = colors.HexColor("#0f2a44"), colors.HexColor("#b42318"), colors.HexColor("#fdecea")
OK, OK_SOFT, INFO, INFO_SOFT = (colors.HexColor("#1a7f37"), colors.HexColor("#e6f4ea"),
                                colors.HexColor("#1d64d8"), colors.HexColor("#e8f0fe"))
SOFT = colors.HexColor("#f3f4f6")

FIELDS = [("time_generated", "Generated (firewall time)"), ("receive_time", "Received (firewall time)"),
          ("threatid", "Threat"), ("tid", "Threat ID"), ("severity", "Severity"),
          ("thr_category", "Threat category"), ("subtype", "Subtype"), ("action", "Action"),
          ("rule", "Rule"), ("app", "Application"), ("direction", "Direction"), ("misc", "URL / file"),
          ("from", "From zone"), ("to", "To zone"), ("proto", "Protocol"), ("sessionid", "Session ID"),
          ("device_name", "Firewall")]
BLOCKING = ("reset", "drop", "deny", "block")


def latin1(value):
    """Built-in fonts are Latin-1 only; anything else becomes '?'."""
    return str(value if value is not None else "").encode("latin-1", "replace").decode("latin-1")


def blocked(entry):
    return any(b in (entry.get("action") or "") for b in BLOCKING)


def _p(text, style):
    return Paragraph(escape(latin1(text)), style)


def _styles():
    base = dict(fontName="Helvetica", fontSize=9.5, leading=12.5, textColor=INK, alignment=TA_LEFT)
    return {
        "body": ParagraphStyle("body", **base),
        "muted": ParagraphStyle("muted", **{**base, "textColor": MUTED, "fontSize": 8.5, "leading": 11}),
        "h2": ParagraphStyle("h2", **{**base, "fontName": "Helvetica-Bold", "fontSize": 12.5, "leading": 16,
                                      "spaceBefore": 10, "spaceAfter": 5}),
        "key": ParagraphStyle("key", **{**base, "textColor": MUTED}),
        "mono": ParagraphStyle("mono", **{**base, "fontName": "Courier", "fontSize": 8.5, "leading": 11}),
        "tile_k": ParagraphStyle("tile_k", **{**base, "textColor": MUTED, "fontSize": 8}),
        "tile_v": ParagraphStyle("tile_v", **{**base, "fontName": "Helvetica-Bold", "fontSize": 11, "leading": 14}),
        "banner": ParagraphStyle("banner", **{**base, "fontName": "Helvetica-Bold", "fontSize": 13, "leading": 17,
                                              "textColor": colors.white}),
    }


def _arrow(d, x1, y1, x2, y2, color, width=1.6, dash=None):
    d.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=width, strokeDashArray=dash))
    # small arrow head at (x2, y2), pointing along the segment
    dx, dy = x2 - x1, y2 - y1
    n = max((dx * dx + dy * dy) ** 0.5, 1)
    ux, uy = dx / n, dy / n
    d.add(Polygon([x2, y2, x2 - 7 * ux - 3.5 * uy, y2 - 7 * uy + 3.5 * ux,
                   x2 - 7 * ux + 3.5 * uy, y2 - 7 * uy - 3.5 * ux],
                  fillColor=color, strokeColor=color, strokeWidth=0.5))


def _node(d, cx, cy, title, sub, fill, stroke, dim=False):
    w, h = 100, 38
    d.add(Rect(cx - w / 2, cy - h / 2, w, h, rx=5, ry=5, fillColor=fill, strokeColor=stroke,
               strokeWidth=1.4, fillOpacity=0.45 if dim else 1, strokeOpacity=0.45 if dim else 1))
    col = MUTED if dim else INK
    d.add(String(cx, cy + 3, latin1(title), fontName="Helvetica-Bold", fontSize=9.5, fillColor=col, textAnchor="middle"))
    d.add(String(cx, cy - 10, latin1(sub)[:24], fontName="Helvetica", fontSize=7.5, fillColor=MUTED, textAnchor="middle"))


def chain_drawing(run, entry, width=170 * mm):
    """Source -> firewall rule -> FVP cloud (Advanced Forwarding) -> verdict -> action -> server."""
    d = Drawing(width, 120)
    k = width / 500.0
    xs = [52 * k, 190 * k, 335 * k, 445 * k]
    low, high = 34, 94
    blk = blocked(entry)
    _node(d, xs[0], low, "Source", entry.get("src", ""), SOFT, LINE)
    _node(d, xs[1], low, "Firewall", "rule " + (entry.get("rule") or "?"), OK_SOFT, OK)
    _node(d, xs[2], high, "FVP cloud", "Advanced Forwarding", INFO_SOFT, INFO)
    _node(d, xs[3], low, "Server", f"{entry.get('dst', '')}:{entry.get('dport', '')}", SOFT, LINE, dim=blk)
    _arrow(d, xs[0] + 50, low, xs[1] - 50, low, MUTED)
    d.add(String((xs[0] + xs[1]) / 2, low + 6, "exploit", fontName="Helvetica", fontSize=7.5, fillColor=MUTED, textAnchor="middle"))
    _arrow(d, xs[1] + 10, low + 19, xs[2] - 40, high - 19, INFO)
    d.add(String(xs[2] - 54, high + 2, "pre-filter match: session held", fontName="Helvetica", fontSize=7.5,
                 fillColor=INFO, textAnchor="end"))
    _arrow(d, xs[2] + 20, high - 19, xs[1] + 45, low + 19, BAD, dash=[2, 2])
    d.add(String(xs[2] + 30, high - 34, latin1(f"verdict: malicious ({entry.get('tid', '')})"), fontName="Helvetica-Bold",
                 fontSize=7.5, fillColor=BAD, textAnchor="start"))
    end = xs[3] - 50
    _arrow(d, xs[1] + 50, low, end - (12 if blk else 0), low, BAD if blk else OK)
    d.add(String((xs[1] + xs[3]) / 2, low - 14, latin1((entry.get("action") or "") +
                 (": never reaches the server" if blk else "")), fontName="Helvetica-Bold", fontSize=7.5,
                 fillColor=BAD if blk else OK, textAnchor="middle"))
    if blk:
        x0 = end - 6
        d.add(Line(x0 - 5, low - 5, x0 + 5, low + 5, strokeColor=BAD, strokeWidth=2.4))
        d.add(Line(x0 - 5, low + 5, x0 + 5, low - 5, strokeColor=BAD, strokeWidth=2.4))
    return d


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
        d.add(Rect(label_w, y, bar_w, 8, rx=3, ry=3, fillColor=SOFT, strokeColor=None))
        if pct:
            d.add(Rect(label_w, y, bar_w * pct / 100, 8, rx=3, ry=3, fillColor=BAD if pct >= 70 else INFO, strokeColor=None))
        d.add(String(width, y + 1, "?" if pct is None else f"{pct:.0f} %", fontName="Helvetica-Bold", fontSize=8,
                     fillColor=INK, textAnchor="end"))
    return d


def _kv_table(pairs, st, width):
    rows = [[_p(k, st["key"]), _p(v, st["mono"] if mono else st["body"])] for k, v, mono in pairs if v]
    if not rows:
        return Spacer(1, 1)
    t = Table(rows, colWidths=[width * 0.38, width * 0.62])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    return t


def cloud_section(entry, atp, st, full):
    """Flowables of the 'Cloud analysis' part: the Threat Vault report when the panel has it,
    otherwise the report id and why the report is not in this PDF."""
    out = [_p("Cloud analysis (Threat Vault)", st["h2"])]
    atp = atp or {}
    sm = atp.get("summary") if atp.get("status") == "ok" else None
    if not sm:
        for k, v in (entry.get("reports") or {}).items():
            out += [_p(k.replace("_", " "), st["key"]), _p(v, st["mono"]), Spacer(1, 3)]
        if not entry.get("reports"):
            out.append(_p("No cloud report id in this log entry.", st["body"]))
        out.append(_p(atp.get("message") or "The full cloud report is only available from the Threat Vault API "
                      "(the firewall logs just its id); the panel adds it here once its Threat Vault key is set.",
                      st["muted"]))
        return [KeepTogether(out)]
    svcs = [sv for t in sm.get("transactions") or [] for sv in t.get("services") or []]
    out.append(_p(f"Report {sm.get('report_id') or atp.get('report_id') or '?'} - {len(svcs)} detection service "
                  f"result(s), {len(sm.get('mitre') or [])} MITRE ATT&CK technique(s), "
                  f"{len(sm.get('cves') or [])} CVE match(es).", st["muted"]))
    if sm.get("error"):
        out.append(_p("Report error: " + sm["error"], st["body"]))
    fw, ses = sm.get("firewall") or {}, sm.get("session") or {}
    half = full / 2 - 4
    two = Table([[[_p("Firewall", st["key"]), _kv_table([("Hostname", fw.get("hostname"), 0), ("Model", fw.get("model"), 0),
                                                          ("PAN-OS", fw.get("panos"), 0), ("Content", fw.get("content"), 0),
                                                          ("Address seen by the cloud", fw.get("mgmt_ip"), 0)], st, half)],
                  [_p("Session", st["key"]), _kv_table([("Session ID", ses.get("id"), 0), ("Timestamp", ses.get("time"), 0),
                                                         ("Source", ses.get("source"), 0), ("Destination", ses.get("destination"), 0),
                                                         ("Payload type", ses.get("payload_type"), 0)], st, half)]]],
                colWidths=[full / 2, full / 2])
    two.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    out.append(two)
    flow = [KeepTogether(out)]
    for t in sm.get("transactions") or []:
        part = [_p(f"Transaction {t.get('id') or '?'}", st["key"])]
        if t.get("sha256"):
            part.append(_p("payload SHA256 " + t["sha256"], st["mono"]))
        for sv in t.get("services") or []:
            title = sv.get("name") or "detection service"
            title += "".join(f"  - {x}" for x in (("verdict: " + sv["verdict"]) if sv.get("verdict") else "",
                                                   sv.get("status") or "") if x)
            inner = [_p(title, st["tile_v"])]
            if sv.get("time"):
                inner.append(_p("Detected " + sv["time"], st["muted"]))
            for res in sv.get("results") or []:
                line = " · ".join(x for x in (res.get("threat_name"), res.get("signature_id") and "signature " + res["signature_id"],
                                              res.get("severity"), res.get("category"), res.get("verdict"),
                                              res.get("default_action") and "default action " + res["default_action"]) if x)
                inner.append(_p(line, st["body"]))
                if res.get("description"):
                    inner.append(_p(res["description"], st["muted"]))
                dates = " · ".join(f"{lbl} {res[k]}" for k, lbl in (("released_at", "signature released"), ("updated_at", "updated")) if res.get(k))
                if dates:
                    inner.append(_p(dates, st["muted"]))
            for k, v in (sv.get("attack") or {}).items():
                inner.append(_p(f"{k}: {v}", st["body"]))
            if sv.get("families"):
                inner += [_p("Malware families (confidence)", st["key"]), family_bars(sv["families"], full - 20)]
            # Payload values are only named here (the bytes themselves stay in the JSON download).
            pay = sv.get("payload") or {}
            if pay:
                inner.append(_p("Payload seen by the cloud: " + ", ".join(f"{k} ({len(v)} chars)" for k, v in list(pay.items())[:8]),
                                st["muted"]))
            box = Table([[inner]], colWidths=[full])
            box.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), BAD_SOFT), ("LINEBEFORE", (0, 0), (0, -1), 3, BAD),
                                     ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 4),
                                     ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
            part += [Spacer(1, 3), box]
        flow.append(KeepTogether(part))
    if sm.get("mitre"):
        flow.append(KeepTogether([Spacer(1, 6), _p("MITRE ATT&CK techniques", st["key"]), _p(" · ".join(sm["mitre"]), st["body"])]))
    if sm.get("cves"):
        rows = [[_p(h, st["key"]) for h in ("CVE", "Name", "Severity", "Score", "Confidence")]]
        rows += [[_p(c.get(k, ""), st["body"]) for k in ("id", "name", "severity", "score", "confidence")] for c in sm["cves"]]
        ct = Table(rows, colWidths=[full * 0.2, full * 0.4, full * 0.14, full * 0.1, full * 0.16])
        ct.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        flow.append(KeepTogether([Spacer(1, 6), _p("CVE mapping", st["key"]), ct]))
    return flow


def _header(title, subtitle, stamp):
    def draw(canvas, doc):
        w, h = A4
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, h - 26 * mm, w, 26 * mm, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawString(18 * mm, h - 13 * mm, latin1(title))
        canvas.setFont("Helvetica", 9)
        canvas.drawString(18 * mm, h - 19.5 * mm, latin1(subtitle))
        canvas.drawRightString(w - 18 * mm, h - 13 * mm, latin1(stamp))
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 7.5)
        canvas.drawString(18 * mm, 10 * mm, "Sources: the firewall threat log (read-only XML API) and the Threat Vault "
                                            "API cloud report. Lab admin panel, FVP demo.")
        canvas.drawRightString(w - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()
    return draw


def build_pdf(run, entry, generated_by="", now=None, compress=True, atp=None):
    """bytes of an A4 PDF for one threat-log entry of one FVP demo run; `atp` = the panel's
    answer for the entry's Threat Vault report ({status, summary, message, ...}) or None."""
    st = _styles()
    now = now if now is not None else time.time()
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=33 * mm,
                            bottomMargin=17 * mm, title="FVP threat event report", author="Lab admin panel",
                            pageCompression=1 if compress else 0)
    full = doc.width
    story = []

    blk = blocked(entry)
    verdict = ("BLOCKED" if blk else "DETECTED") + f" - {entry.get('action') or 'no action'}"
    banner = Table([[_p(verdict, st["banner"]),
                     _p(f"{entry.get('threatid') or 'Threat'} · threat ID {entry.get('tid') or '?'}", st["banner"])]],
                   colWidths=[full * 0.42, full * 0.58])
    banner.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), BAD if blk else colors.HexColor("#b54708")),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 7),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 7), ("LEFTPADDING", (0, 0), (-1, -1), 9)]))
    story += [banner, Spacer(1, 6)]

    tiles = [("Severity", entry.get("severity")), ("Category", entry.get("thr_category") or entry.get("subtype")),
             ("Application", entry.get("app")), ("Rule", entry.get("rule"))]
    t = Table([[[_p(k, st["tile_k"]), _p(v or "-", st["tile_v"])] for k, v in tiles]], colWidths=[full / 4] * 4)
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.6, LINE),
                           ("BACKGROUND", (0, 0), (-1, -1), SOFT), ("TOPPADDING", (0, 0), (-1, -1), 5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story += [t, _p("Attack chain", st["h2"]), chain_drawing(run, entry, full)]

    rows = [[_p(label, st["key"]), _p(entry[key], st["body"])] for key, label in FIELDS if entry.get(key)]
    rows.insert(0, [_p("Source -> destination", st["key"]),
                    _p(f"{entry.get('src', '?')}:{entry.get('sport') or '?'} -> {entry.get('dst', '?')}:"
                       f"{entry.get('dport') or '?'}", st["body"])])
    det = Table(rows, colWidths=[full * 0.3, full * 0.7])
    det.setStyle(TableStyle([("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, SOFT]),
                             ("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [_p("Event details", st["h2"]), det]

    story += cloud_section(entry, atp, st, full)

    steps = [[_p(f"+{s.get('t', '')} s", st["key"]), _p(s.get("msg", ""), st["body"]),
              _p({True: "ok", False: "failed"}.get(s.get("ok"), ""), st["key"])] for s in run.get("steps") or []]
    started = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(run["started"])) if run.get("started") else "?"
    meta = (f"Run started {started} by "
            f"{run.get('user') or '?'} · target {run.get('target') or '?'} · firewall {run.get('firewall') or '?'}")
    block = [_p("Demo run", st["h2"]), _p(meta, st["muted"]), Spacer(1, 3)]
    if steps:
        tl = Table(steps, colWidths=[full * 0.12, full * 0.76, full * 0.12])
        tl.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        block.append(tl)
    story.append(KeepTogether(block))

    sub = f"Generated by {generated_by or 'the admin panel'} · firewall {run.get('firewall') or '?'}"
    page = _header("Frontier Virtual Patching - threat event report", sub, stamp)
    doc.build(story, onFirstPage=page, onLaterPages=page)
    return buf.getvalue()
