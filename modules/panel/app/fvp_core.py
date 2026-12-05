"""fvp_core — Frontier Virtual Patching demo: the parts that must be right, stdlib only.

The PANW demo for FVP replays a synthetic PCAP with tcpreplay through a virtual wire. This lab's
firewalls are layer 3 behind a Transit Gateway, so the panel does the equivalent with a REAL TCP
session instead: it extracts what the client sent in the capture and sends exactly those bytes to
a fixed lab server through the firewalls. The firewall then sees a genuine session carrying the
demo exploit payload, and the threat log shows whether Frontier Virtual Patching caught it.

Nothing from the demo (capture, signature id) is part of the code: the operator uploads the
capture and, optionally, the expected threat id at run time.

  * read_pcap(data)            classic libpcap and pcapng, Ethernet / raw IP / Linux SLL / null
  * client_payload(data)       client -> server TCP payload of the first flow that carries one
  * threat_log_query(...)      PAN-OS log query string built from validated values only
  * parse_clock / parse_log_job / parse_log_entries / parse_license / forwarding_state
  * readiness: at_least, license_summary, devcert_status, forwarding_info, discovery_status,
    legacy_client, policy_info (what FVP needs, as each unit reports it)
"""
import ipaddress
import re
import socket
import struct
import time
import xml.etree.ElementTree as ET

MAX_PCAP = 1024 * 1024        # upload limit
MAX_PAYLOAD = 64 * 1024       # bytes sent to the server
_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


class PcapError(ValueError):
    """The capture cannot be used. The message is safe to show to the user."""


# ---- capture parsing ----------------------------------------------------------------------
def _frames_pcap(data):
    magic = data[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end = ">"
    else:
        raise PcapError("not a pcap file")
    if len(data) < 24:
        raise PcapError("truncated pcap header")
    linktype = struct.unpack(end + "I", data[20:24])[0] & 0x0FFFFFFF
    off = 24
    while off + 16 <= len(data):
        incl = struct.unpack(end + "I", data[off + 8:off + 12])[0]
        off += 16
        if incl > len(data) - off:
            raise PcapError("truncated packet record")
        yield linktype, data[off:off + incl]
        off += incl


def _frames_pcapng(data):
    off, links, end = 0, [], "<"
    while off + 12 <= len(data):
        btype = struct.unpack(end + "I", data[off:off + 4])[0]
        if btype == 0x0A0D0D0A:  # section header: byte order from its magic
            bom = data[off + 8:off + 12]
            end = "<" if bom == b"\x4d\x3c\x2b\x1a" else ">"
            links = []
        blen = struct.unpack(end + "I", data[off + 4:off + 8])[0]
        if blen < 12 or off + blen > len(data):
            raise PcapError("truncated pcapng block")
        body = data[off + 8:off + blen - 4]
        if btype == 0x00000001:            # interface description
            links.append(struct.unpack(end + "H", body[:2])[0])
        elif btype == 0x00000006:          # enhanced packet
            iface, _, _, caplen = struct.unpack(end + "IIII", body[:16])
            if iface >= len(links):
                raise PcapError("packet for an undeclared interface")
            yield links[iface], body[20:20 + caplen]
        elif btype == 0x00000003 and links:  # simple packet
            yield links[0], body[4:]
        off += blen


def read_pcap(data):
    """[(linktype, frame bytes)] from a classic pcap or pcapng file."""
    if not data:
        raise PcapError("empty file")
    if len(data) > MAX_PCAP:
        raise PcapError(f"capture larger than {MAX_PCAP // 1024} KB")
    if data[:4] == b"\x0a\x0d\x0d\x0a":
        return list(_frames_pcapng(data))
    return list(_frames_pcap(data))


def _ip_packet(linktype, frame):
    """The IPv4 packet inside a frame, or None."""
    if linktype == 1:                       # Ethernet (+ VLAN tags)
        off, etype = 12, None
        while off + 2 <= len(frame):
            etype = struct.unpack(">H", frame[off:off + 2])[0]
            off += 2
            if etype in (0x8100, 0x88A8):
                off += 2
                continue
            break
        return frame[off:] if etype == 0x0800 else None
    if linktype in (101, 228, 12, 14):      # raw IP / raw IPv4
        return frame
    if linktype == 113:                     # Linux cooked v1
        return frame[16:] if frame[14:16] == b"\x08\x00" else None
    if linktype == 276:                     # Linux cooked v2
        return frame[20:] if frame[0:2] == b"\x08\x00" else None
    if linktype == 0:                       # BSD loopback / null
        return frame[4:] if frame[:4] in (b"\x02\x00\x00\x00", b"\x00\x00\x00\x02") else None
    return None


def _tcp_segments(frames):
    """[(src, sport, dst, dport, flags, seq, payload)] for every IPv4 TCP segment."""
    out = []
    for lt, frame in frames:
        ip = _ip_packet(lt, frame)
        if not ip or len(ip) < 20 or ip[0] >> 4 != 4 or ip[9] != 6:
            continue
        ihl = (ip[0] & 0x0F) * 4
        total = struct.unpack(">H", ip[2:4])[0] or len(ip)
        ip = ip[:total]
        tcp = ip[ihl:]
        if len(tcp) < 20:
            continue
        sport, dport, seq = struct.unpack(">HHI", tcp[:8])
        doff = (tcp[12] >> 4) * 4
        flags = tcp[13]
        out.append((str(ipaddress.IPv4Address(ip[12:16])), sport,
                    str(ipaddress.IPv4Address(ip[16:20])), dport, flags, seq, bytes(tcp[doff:])))
    return out


def client_payload(data):
    """What the client sent in the first TCP flow that carries client data.

    The client is the sender of the SYN (no ACK); without a handshake in the capture, the side
    talking to the lower port. Segments are ordered by sequence number; retransmitted or
    overlapping bytes are taken once. Returns {payload, server_port, client, server, packets}.
    """
    segs = _tcp_segments(read_pcap(data))
    if not segs:
        raise PcapError("no IPv4 TCP packets in the capture")
    flows = {}
    for s in segs:
        key = frozenset(((s[0], s[1]), (s[2], s[3])))
        flows.setdefault(key, []).append(s)
    for fl in flows.values():
        syn = next((s for s in fl if s[4] & 0x02 and not s[4] & 0x10), None)
        if syn:
            client = (syn[0], syn[1])
        else:
            a = fl[0]
            client = (a[0], a[1]) if a[1] > a[3] else (a[2], a[3])
        data_segs = sorted((s for s in fl if (s[0], s[1]) == client and s[6]), key=lambda s: s[5])
        if not data_segs:
            continue
        buf, nxt = bytearray(), None
        for s in data_segs:
            seq, pl = s[5], s[6]
            if nxt is not None:
                skip = (nxt - seq) & 0xFFFFFFFF
                if skip >= 0x80000000:      # a gap: keep going, the bytes are what they are
                    skip = 0
                if skip >= len(pl):
                    continue
                pl = pl[skip:]
                seq = nxt
            buf += pl
            nxt = (seq + len(pl)) & 0xFFFFFFFF
        if len(buf) > MAX_PAYLOAD:
            raise PcapError(f"client payload larger than {MAX_PAYLOAD // 1024} KB")
        server = next((s[2], s[3]) for s in fl if (s[0], s[1]) == client)
        return {"payload": bytes(buf), "server_port": server[1], "client": f"{client[0]}:{client[1]}",
                "server": f"{server[0]}:{server[1]}", "packets": len(fl)}
    raise PcapError("no TCP flow in the capture carries client data")


# ---- firewall commands and answers -------------------------------------------------------
CLOCK_CMD = "<show><clock/></show>"
LICENSE_CMD = "<request><license><info/></license></request>"
# `list active` takes a VALUE: <list><active/></list> is rejected ("... -> list is invalid", seen live).
FORWARDING_CMD = "<debug><dataplane><pae><show><connections><list>active</list></connections></show></pae></dataplane></debug>"
_CLOCK_RE = re.compile(r"(\w{3})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(?:\S+\s+)?(\d{4})")


def _text(xml_text):
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return xml_text or ""
    return "".join(root.itertext())


def parse_clock(xml_text):
    """'YYYY/MM/DD HH:MM:SS' in the FIREWALL's own time zone (the zone its logs use)."""
    m = _CLOCK_RE.search(_text(xml_text))
    if not m or m.group(1) not in _MONTHS:
        raise ValueError("cannot read the firewall clock")
    return f"{m.group(6)}/{_MONTHS[m.group(1)]:02d}/{int(m.group(2)):02d} {m.group(3)}:{m.group(4)}:{m.group(5)}"


def shift_clock(stamp, seconds):
    """A firewall-local 'YYYY/MM/DD HH:MM:SS' moved by `seconds` (no time zone involved)."""
    import datetime
    t = datetime.datetime.strptime(stamp, "%Y/%m/%d %H:%M:%S") + datetime.timedelta(seconds=seconds)
    return t.strftime("%Y/%m/%d %H:%M:%S")


def parse_versions(xml_text):
    """PAN-OS, Apps+Threats and threat content versions from `show system info`."""
    root = ET.fromstring(xml_text)
    return {k: (root.findtext(f".//{k}") or "") for k in ("sw-version", "app-version", "threat-version")}


def safe_filename(name):
    """A display name for an uploaded file: letters, digits, . _ - only, at most 64 characters."""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", (name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    return name[-64:] or "capture"


def valid_threat_id(value):
    value = (value or "").strip()
    if not value:
        return ""
    if not re.fullmatch(r"\d{1,9}", value):
        raise ValueError("threat id must be a number")
    return value


def threat_log_query(dst_ip, since, threat_id=""):
    """PAN-OS log filter from validated parts only (dst address, firewall-local time, id)."""
    dst = str(ipaddress.IPv4Address(dst_ip))
    if not re.fullmatch(r"\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}", since or ""):
        raise ValueError("bad time")
    q = f"( addr.dst in {dst} ) and ( receive_time geq '{since}' )"
    tid = valid_threat_id(threat_id)
    if tid:
        q += f" and ( threatid eq {tid} )"
    return q


def parse_log_job(xml_text):
    m = re.search(r"<job>(\d+)</job>", xml_text or "")
    if not m:
        raise ValueError("the firewall did not start a log query")
    return m.group(1)


_SHOW = ("receive_time", "time_generated", "src", "dst", "sport", "dport", "app", "rule", "action",
         "threatid", "tid", "severity", "subtype", "direction", "category", "thr_category", "misc",
         "sessionid", "device_name", "from", "to", "proto")


def parse_log_entries(xml_text):
    """(finished, [entry dict]) from a log job answer."""
    root = ET.fromstring(xml_text)
    status = (root.findtext(".//job/status") or "").strip()
    entries = []
    for e in root.iter("entry"):
        d = {c.tag: (c.text or "").strip() for c in e if len(c) == 0}
        if "receive_time" not in d:
            continue
        row = {k: d.get(k, "") for k in _SHOW}
        # The cloud report id field has changed names between releases; keep any *report* field.
        row["reports"] = {k: v for k, v in d.items() if "report" in k and v and v != "0"}
        entries.append(row)
    return status == "FIN", entries


def parse_license(xml_text):
    """{'features': [...], 'atp_plus': bool} from `request license info`."""
    root = ET.fromstring(xml_text)
    feats = []
    for e in root.iter("entry"):
        f, desc = (e.findtext("feature") or "").strip(), (e.findtext("description") or "").strip()
        if f:
            feats.append({"feature": f, "description": desc, "expires": (e.findtext("expires") or "").strip(),
                          "expired": (e.findtext("expired") or "").strip()})
    plus = any(re.search(r"threat prevention plus|atp ?plus", f"{x['feature']} {x['description']}", re.I)
               and x["expired"].lower() != "yes" for x in feats)
    return {"features": feats, "atp_plus": plus}


def forwarding_state(xml_text):
    """'enabled' / 'disabled' / 'unknown' from `debug dataplane pae show connections list active`."""
    t = _text(xml_text).lower()
    if "not enabled" in t:
        return "disabled"
    if "active" in t:
        return "enabled"
    return "unknown"


# ---- readiness: what FVP needs, read from each unit (all read-only op commands) ------------
# Minimums from PANW's FVP documentation; ATP Plus on VM-Series needs Flex (credits) licensing.
MIN_SW, MIN_CONTENT = "12.2.4", "9157-10279"
# `show device-certificate status` needs a superuser; the PAE cloud status carries the same field.
DEVCERT_CMD = "<show><paed><cloud-status/></paed></show>"
DISCOVERY_CMD = "<show><paed><discovery-status/></paed></show>"
SECCLIENT_CMD = "<show><ctd-agent><status><security-client/></status></ctd-agent></show>"
PUSHED_CMD = "<show><config><pushed-shared-policy/></config></show>"
PAE_RULE, DEMO_RULE = "pae-advanced-forwarding", "panel-fvp-demo"


def at_least(value, minimum):
    """'12.2.4-h1' >= '12.2.4', '9174-10361' >= '9157-10279': numeric parts compared in order."""
    nums = lambda v: [int(x) for x in re.findall(r"\d+", v or "")]
    return bool(value) and nums(value) >= nums(minimum)


def license_summary(xml_text):
    """(atp_plus, 'what the unit has for threat prevention') from `request license info`."""
    lic = parse_license(xml_text)
    names = [f["feature"] for f in lic["features"] if re.search(r"threat", f["feature"], re.I)
             and f["expired"].lower() != "yes"]
    return lic["atp_plus"], ", ".join(names) or "no threat licence"


def _xml(xml_text):
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError:
        return None


def devcert_status(xml_text):
    """The API answers `show paed cloud-status` as XML (<device-certificate><status>); the CLI as text."""
    root = _xml(xml_text)
    v = root.findtext(".//device-certificate/status") if root is not None else None
    if v:
        return v.strip()
    m = re.search(r"certificate status:\s*(?:status:\s*)?(\w+)", _text(xml_text), re.I)
    return m.group(1) if m else "unknown"


def forwarding_info(xml_text):
    """('enabled'|'disabled'|'unknown', number of ACTIVE data-plane connections)."""
    return forwarding_state(xml_text), len(re.findall(r"State:\s*ACTIVE", _text(xml_text)))


def discovery_status(xml_text):
    """Most recent PAE discovery job: 'Completed (HTTP 200)', or 'never ran'. The API answers with
    <job-status><recent-jobs> (empty until discovery runs; job field names are matched loosely);
    the CLI with text."""
    root = _xml(xml_text)
    jobs = root.find(".//recent-jobs") if root is not None else None
    if jobs is not None:
        if len(jobs) == 0:
            return "never ran"
        vals = {e.tag.lower(): (e.text or "").strip() for e in jobs[0].iter() if (e.text or "").strip()}
        st = vals.get("status") or next((v for k, v in vals.items() if k.endswith("status") and "svc" not in k), "")
        code = next((v for k, v in vals.items() if "http" in k), "")
        return (st or "unknown") + (f" (HTTP {code})" if code else "")
    t = _text(xml_text)
    st = re.findall(r"^\s*Status:[ \t]*(\S+)", t, re.M)
    if not st:
        return "never ran"
    code = re.findall(r"HTTP Code:\s*(\d+)", t)
    return st[0] + (f" (HTTP {code[0]})" if code else "")


def legacy_client(xml_text):
    """State of the legacy WifUpload client: with Advanced Forwarding on it is disabled on purpose."""
    t = _text(xml_text)
    block = t.split("WifUpload", 1)[1].split("Security Client", 1)[0] if "WifUpload" in t else ""
    if "Advanced Forwarding" in block:
        return "disabled (Advanced Forwarding mode)"
    m = re.search(r"Cloud connection:\s*(\w+)", block)
    return f"{m.group(1)} (legacy transport)" if m else "unknown"


def _entry(root, section, name):
    for sec in root.iter(section):
        for e in sec.iter("entry"):
            if e.get("name") == name:
                return e
    return None


def _members(e, tag):
    return [m.text or "" for t in e.iter(tag) for m in t.iter("member")] if e is not None else []


def policy_info(xml_text):
    """From the SCM-pushed policy: the demo rule, its profile group, the Vulnerability Protection
    profile in it and whether that profile carries an FVP block; and the Advanced Forwarding rule."""
    root = ET.fromstring(xml_text)
    rules = {e.get("name"): e for sec in root.iter("security") for e in sec.iter("entry") if e.get("name")}
    out = {"demo_rule": DEMO_RULE in rules, "pae_rule": PAE_RULE in rules, "group": "", "profile": "", "fvp": ""}
    groups = _members(rules.get(DEMO_RULE), "group")
    if groups:
        out["group"] = groups[0]
        vp = _members(_entry(root, "profile-group", groups[0]), "vulnerability")
        out["profile"] = vp[0] if vp else ""
    prof = _entry(root, "vulnerability", out["profile"]) if out["profile"] else None
    if prof is not None:
        out["fvp"] = fvp_state(prof)
    return out


def fvp_state(prof):
    """FVP as SCM pushes it into a Vulnerability Protection profile (read on the units 2026-12-05,
    after ticking FVP in the SCM UI): <cloud-inline-avp>yes</cloud-inline-avp> plus
    <mica-engine-avp-enabled> with one entry per severity ("Critical Zero-Day Exploits", ...) and
    its <inline-policy-action>. Returns 'enabled (Critical reset-both, ...)', 'present, not
    enabled' or 'not in the profile'."""
    flag = prof.find("cloud-inline-avp")
    acts = [((e.get("name") or "").split()[0].split("-")[0], (e.findtext("inline-policy-action") or "?").strip())
            for e in prof.findall("mica-engine-avp-enabled/entry")]
    if flag is None and not acts:
        return "not in the profile"
    if flag is None or (flag.text or "").strip().lower() != "yes":
        return "present, not enabled"
    return "enabled" + (" (" + ", ".join(f"{n} {a}" for n, a in acts) + ")" if acts else "")


# MSS of the demo session. The panel hosts (like every EC2 instance) use jumbo frames and would
# announce an MSS near 9000; the firewall interfaces have MTU 1500 and do not clamp the MSS, so the
# server's large answer segments were dropped (seen live: timeout with the default MSS, HTTP 200
# with 1360). 1360 leaves room for IP/TCP options and any encapsulation.
DEMO_MSS = 1360


def send_payload(host, port, payload, mss=DEMO_MSS, connect_timeout=5, read_timeout=10):
    """Send the client bytes over a fresh TCP session and classify what came back."""
    t0 = time.time()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if mss:
            try:  # Linux (the panel hosts) honours it before connect; macOS refuses it there
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_MAXSEG, mss)
            except OSError:
                pass
        sock.settimeout(connect_timeout)
        try:
            sock.connect((host, port))
        except OSError as exc:
            return {"kind": "connect_failed", "error": type(exc).__name__}
        sock.settimeout(read_timeout)
        try:
            sock.sendall(payload)
            data = sock.recv(4096)
        except (ConnectionResetError, BrokenPipeError):
            return {"kind": "reset", "ms": int((time.time() - t0) * 1000)}
        except socket.timeout:
            return {"kind": "timeout"}
        if not data:
            return {"kind": "closed"}
        return {"kind": "response", "first_line": data.split(b"\r\n", 1)[0][:120].decode("latin-1")}
    finally:
        sock.close()


def classify_send(outcome):
    """Human text for the TCP send result produced by the app."""
    kind = outcome.get("kind")
    return {"reset": "connection reset (a firewall reset-both action looks like this)",
            "response": "server answered: " + outcome.get("first_line", ""),
            "closed": "server closed the connection without an answer",
            "timeout": "no answer within the timeout (dropped?)",
            "connect_failed": "could not connect to the target (route / rule / server)"}.get(kind, kind or "?")
