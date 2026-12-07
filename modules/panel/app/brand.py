"""Palo Alto Networks logo for the panel header and the PDF reports.

The logo is NOT part of the repository: the operator downloads the official SVG from the Brand
Center (paloaltonetworks.com/company/brand) and points the root variable panel_logo_file at it;
it reaches the hosts as brand/logo.svg next to app.py. Without it everything shows the plain text
"Palo Alto Networks" (TEXT).

Only plain shapes are read from the file (path, polygon, polyline, rect, circle, ellipse; fills from
attributes, inline style or <style> class rules; transforms). load() turns them into absolute
outlines; svg() writes a fresh SVG from those outlines alone (so nothing else from the file, e.g. a
script, is ever served), in a light or a dark-background variant; draw() paints them with reportlab
as vectors (no image library needed on the hosts). Anything it does not understand makes load()
return None, so a half-drawn logo is never shown.
"""
import math
import os
import re
import xml.etree.ElementTree as ET

TEXT = "Palo Alto Networks"
MAX_BYTES = 32768
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_PATH_OK = re.compile(r"[MmLlHhVvCcSsQqTtZz0-9eE.,+\-\s]*")
_CMDS = re.compile(r"([MmLlHhVvCcSsQqTtZz])([^MmLlHhVvCcSsQqTtZz]*)")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2}
_NAMED = {"black": "#000000", "white": "#ffffff"}
_IGNORED = {"title", "desc", "metadata", "style"}
_K = 0.5522847498  # cubic Bezier approximation of a quarter circle


class BrandError(ValueError):
    pass


def _tag(el):
    return el.tag.rsplit("}", 1)[-1]


def _nums(text, want=None):
    vals = [float(x) for x in _NUM.findall(text or "")]
    if want is not None and len(vals) != want:
        raise BrandError("bad number list")
    return vals


def _color(value):
    v = (value or "").strip().lower()
    v = _NAMED.get(v, v)
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        v = "#" + "".join(c * 2 for c in v[1:])
    if not re.fullmatch(r"#[0-9a-f]{6}", v):
        raise BrandError(f"unsupported fill {value!r}")
    return v


def _css(text):
    """{class name: {property: value}} from the simple rules a design tool writes (.cls-1 {fill: #x})."""
    rules = {}
    for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", text or ""):
        props = dict((k.strip().lower(), v.strip()) for k, v in
                     (p.split(":", 1) for p in body.split(";") if ":" in p))
        for one in sel.split(","):
            one = one.strip()
            if re.fullmatch(r"\.[A-Za-z0-9_-]+", one):
                rules.setdefault(one[1:], {}).update(props)
    return rules


def _style(el, rules):
    props = {}
    for cls in (el.get("class") or "").split():
        props.update(rules.get(cls, {}))
    for attr in ("fill", "opacity", "fill-opacity", "display"):  # presentation attributes
        if el.get(attr) is not None:
            props[attr] = el.get(attr)
    for p in (el.get("style") or "").split(";"):
        if ":" in p:
            k, v = p.split(":", 1)
            props[k.strip().lower()] = v.strip()
    return props


def _mul(a, b):
    """a * b for affine matrices (a, b, c, d, e, f) as in SVG."""
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def _transform(text):
    m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    rest = re.sub(r"[A-Za-z]+\s*\([^)]*\)", "", text or "")
    if rest.strip(" ,"):
        raise BrandError("bad transform")
    for name, args in re.findall(r"([A-Za-z]+)\s*\(([^)]*)\)", text or ""):
        a = _nums(args)
        if name == "matrix" and len(a) == 6:
            t = tuple(a)
        elif name == "translate" and len(a) in (1, 2):
            t = (1, 0, 0, 1, a[0], a[1] if len(a) == 2 else 0)
        elif name == "scale" and len(a) in (1, 2):
            t = (a[0], 0, 0, a[1] if len(a) == 2 else a[0], 0, 0)
        elif name == "rotate" and len(a) in (1, 3):
            r = math.radians(a[0])
            t = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
            if len(a) == 3:
                t = _mul(_mul((1, 0, 0, 1, a[1], a[2]), t), (1, 0, 0, 1, -a[1], -a[2]))
        elif name == "skewX" and len(a) == 1:
            t = (1, 0, math.tan(math.radians(a[0])), 1, 0, 0)
        elif name == "skewY" and len(a) == 1:
            t = (1, math.tan(math.radians(a[0])), 0, 1, 0, 0)
        else:
            raise BrandError(f"unsupported transform {name}")
        m = _mul(m, t)
    return m


def parse_path(d):
    """SVG path data -> [(closed, [("M", x, y) | ("L", x, y) | ("C", x1, y1, x2, y2, x, y), ...]), ...].
    Arcs (A) are not supported: they raise BrandError, like anything else unexpected."""
    if not _PATH_OK.fullmatch(d or ""):
        raise BrandError("unsupported path data")
    subs, sp = [], None
    cx = cy = sx = sy = 0.0
    ctrl = quad = None  # last cubic / quadratic control point, for S and T

    def begin(x, y):
        nonlocal sp
        sp = [False, [("M", x, y)]]
        subs.append(sp)

    for cmd, args in _CMDS.findall(d):
        up, rel = cmd.upper(), cmd.islower()
        if up == "Z":
            if sp is None:
                raise BrandError("Z without a path")
            sp[0] = True
            sp = None
            cx, cy = sx, sy
            ctrl = quad = None
            continue
        a = _nums(args)
        n = _ARGS[up]
        if not a or len(a) % n:
            raise BrandError(f"bad arguments for {cmd}")
        for i in range(0, len(a), n):
            v = a[i:i + n]
            ox, oy = (cx, cy) if rel else (0.0, 0.0)
            if up == "M" and i == 0:
                cx, cy = ox + v[0], oy + v[1]
                sx, sy = cx, cy
                begin(cx, cy)
                ctrl = quad = None
                continue
            if sp is None:
                if not subs:
                    raise BrandError("path does not start with M")
                begin(cx, cy)
            seg = sp[1]
            if up in ("M", "L"):
                cx, cy = ox + v[0], oy + v[1]
                seg.append(("L", cx, cy))
                ctrl = quad = None
            elif up == "H":
                cx = ox + v[0]
                seg.append(("L", cx, cy))
                ctrl = quad = None
            elif up == "V":
                cy = oy + v[0]
                seg.append(("L", cx, cy))
                ctrl = quad = None
            elif up in ("C", "S"):
                if up == "C":
                    x1, y1, x2, y2, x, y = ox + v[0], oy + v[1], ox + v[2], oy + v[3], ox + v[4], oy + v[5]
                else:
                    x1, y1 = (2 * cx - ctrl[0], 2 * cy - ctrl[1]) if ctrl else (cx, cy)
                    x2, y2, x, y = ox + v[0], oy + v[1], ox + v[2], oy + v[3]
                seg.append(("C", x1, y1, x2, y2, x, y))
                ctrl, quad = (x2, y2), None
                cx, cy = x, y
            else:  # Q / T, written as cubics
                if up == "Q":
                    qx, qy, x, y = ox + v[0], oy + v[1], ox + v[2], oy + v[3]
                else:
                    qx, qy = (2 * cx - quad[0], 2 * cy - quad[1]) if quad else (cx, cy)
                    x, y = ox + v[0], oy + v[1]
                seg.append(("C", cx + 2 / 3 * (qx - cx), cy + 2 / 3 * (qy - cy),
                            x + 2 / 3 * (qx - x), y + 2 / 3 * (qy - y), x, y))
                ctrl, quad = None, (qx, qy)
                cx, cy = x, y
    return [(closed, segs) for closed, segs in subs]


def _ellipse(cx, cy, rx, ry):
    kx, ky = rx * _K, ry * _K
    return [(True, [("M", cx + rx, cy),
                    ("C", cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry),
                    ("C", cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
                    ("C", cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry),
                    ("C", cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy)])]


def _shape(el, tag):
    g = lambda k: float(el.get(k) or 0)  # noqa: E731
    if tag == "path":
        return parse_path(el.get("d") or "")
    if tag in ("polygon", "polyline"):
        p = _nums(el.get("points"))
        if len(p) < 4 or len(p) % 2:
            raise BrandError("bad points")
        segs = [("M", p[0], p[1])] + [("L", p[i], p[i + 1]) for i in range(2, len(p), 2)]
        return [(True, segs)]  # a filled polyline closes implicitly too
    if tag == "rect":
        if g("rx") or g("ry"):
            raise BrandError("rounded rect")
        x, y, w, h = g("x"), g("y"), g("width"), g("height")
        return [(True, [("M", x, y), ("L", x + w, y), ("L", x + w, y + h), ("L", x, y + h)])]
    if tag == "circle":
        return _ellipse(g("cx"), g("cy"), g("r"), g("r"))
    if tag == "ellipse":
        return _ellipse(g("cx"), g("cy"), g("rx"), g("ry"))
    raise BrandError(f"unsupported element <{tag}>")


def _apply(m, subs, ox, oy):
    def pt(x, y):
        return m[0] * x + m[2] * y + m[4] - ox, m[1] * x + m[3] * y + m[5] - oy
    out = []
    for closed, segs in subs:
        new = []
        for s in segs:
            xy = [c for i in range(1, len(s), 2) for c in pt(s[i], s[i + 1])]
            new.append((s[0], *xy))
        out.append((closed, new))
    return out


class Logo:
    def __init__(self, width, height, shapes):
        self.width, self.height, self.shapes = width, height, shapes  # shapes: [(fill "#rrggbb", subpaths)]

    def width_for(self, height):
        return self.width * height / self.height

    @staticmethod
    def _dark_fill(fill):
        """On a dark background the near-black lettering turns white; the brand colours stay."""
        r, g, b = (int(fill[i:i + 2], 16) / 255 for i in (1, 3, 5))
        return "#ffffff" if 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.35 else fill

    def svg(self, dark=False):
        parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.width:.2f} {self.height:.2f}" '
                 f'role="img" aria-label="{TEXT}"><title>{TEXT}</title>']
        for fill, subs in self.shapes:
            d = []
            for closed, segs in subs:
                for s in segs:
                    d.append(s[0] + " ".join(f"{v:.2f}" for v in s[1:]))
                if closed:
                    d.append("Z")
            parts.append(f'<path fill="{self._dark_fill(fill) if dark else fill}" d="{"".join(d)}"/>')
        parts.append("</svg>")
        return "".join(parts)

    def draw(self, canvas, x, y, height, dark=False):
        """Paint the logo with its bottom-left corner at (x, y), `height` points tall; returns the width."""
        from reportlab.lib.colors import HexColor
        k = height / self.height
        canvas.saveState()
        canvas.translate(x, y + height)
        canvas.scale(k, -k)
        for fill, subs in self.shapes:
            p = canvas.beginPath()
            for closed, segs in subs:
                for s in segs:
                    if s[0] == "M":
                        p.moveTo(s[1], s[2])
                    elif s[0] == "L":
                        p.lineTo(s[1], s[2])
                    else:
                        p.curveTo(*s[1:])
                if closed:
                    p.close()
            canvas.setFillColor(HexColor(self._dark_fill(fill) if dark else fill))
            canvas.drawPath(p, stroke=0, fill=1, fillMode=1)  # 1 = non-zero winding, the SVG default
        canvas.restoreState()
        return self.width * k


def load(text):
    """Logo from SVG text; raises BrandError for anything outside the plain-shape subset."""
    if not text or len(text) > MAX_BYTES:
        raise BrandError("empty or too large")
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.I):
        raise BrandError("DTDs are not accepted")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise BrandError(f"not XML: {exc}") from None
    if _tag(root) != "svg":
        raise BrandError("not an SVG document")
    vb = _nums(root.get("viewBox")) if root.get("viewBox") else [0, 0] + _nums(
        f"{root.get('width', '')} {root.get('height', '')}")
    if len(vb) != 4 or vb[2] <= 0 or vb[3] <= 0:
        raise BrandError("no usable viewBox")
    rules = {}
    for st in root.iter():
        if _tag(st) == "style":
            rules.update(_css(st.text))
    shapes = []

    def walk(el, m, inherited):
        for ch in el:
            tag = _tag(ch)
            if tag in _IGNORED or tag == "defs":
                continue  # <style> was read above; nothing in <defs> is drawn by itself
            if ch.get("clip-path") or ch.get("mask") or ch.get("filter"):
                raise BrandError("clip paths, masks and filters are not supported")
            props = {**inherited, **_style(ch, rules)}
            mm = _mul(m, _transform(ch.get("transform")))
            if tag in ("g", "svg"):
                walk(ch, mm, {k: v for k, v in props.items() if k in ("fill", "opacity", "fill-opacity", "display")})
                continue
            if props.get("display") == "none":
                continue
            for k in ("opacity", "fill-opacity"):
                if k in props and float(_nums(props[k], 1)[0]) < 1:
                    raise BrandError("transparency is not supported")
            fill = props.get("fill", "#000000")
            if fill.strip().lower() == "none":
                continue
            shapes.append((_color(fill), _apply(mm, _shape(ch, tag), vb[0], vb[1])))

    walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), {})
    if not shapes:
        raise BrandError("no shapes")
    return Logo(vb[2], vb[3], shapes)


def load_file(path):
    """Logo or None (missing, unreadable or unsupported file: callers show TEXT instead)."""
    try:
        if not path or not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
            return None
        with open(path, encoding="utf-8") as f:
            return load(f.read())
    except (OSError, UnicodeDecodeError, BrandError, ValueError) as exc:
        print('{"event": "brand_logo_unusable", "error": %r}' % str(exc)[:120], flush=True)
        return None
