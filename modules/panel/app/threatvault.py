"""Advanced Threat Prevention cloud reports from the Threat Vault API (FVP demo, optional).

A firewall only logs the Cloud Report ID; the report itself (PAN-OS and session info, payload
hashes, detection service results with MITRE ATT&CK techniques, CVE mapping) is only available
through the Threat Vault API ("NGFWs do not have direct access to reports through PAN-OS",
PANW "View Advanced Threat Prevention Report"; API: pan.dev/threat-vault, operations
postatpreportsbatchmode and getatppcaps). The key is the organisation's Threat Vault API key
(Customer Support Portal > Assets > API Key Management) and lives in Secrets Manager only.

The published schema and the published example differ (transaction_data as an object or a list;
results under "reports"/"ds_report" or "detection_results"), so summarize() accepts both and the
raw JSON is always kept. No AWS or Flask here, so it is unit-tested offline.
"""
import re

API = "https://api.threatvault.paloaltonetworks.com/service/v1"
TIMEOUT = 15
MAX_PCAP = 8 * 1024 * 1024
_ID = re.compile(r"^[0-9a-f]{16,128}$")


class TVError(Exception):
    """A Threat Vault call failed; the message is safe to show (never contains the key)."""


def valid_report_id(value):
    rid = (value or "").strip().lower()
    if not _ID.match(rid):
        raise ValueError("not a cloud report id")
    return rid


def cloud_report_id(entry):
    """The Cloud Report ID of a threat-log entry ("" if none). fvp_core keeps every *report*
    field of the log in entry["reports"]; the cloud one is preferred over e.g. a WildFire id."""
    reps = entry.get("reports") or {}
    for key in sorted(reps, key=lambda k: (0 if k == "cloud_reportid" else 1 if "cloud" in k else 2, k)):
        try:
            return valid_report_id(str(reps[key]))
        except ValueError:
            continue
    return ""


def limits(headers):
    """Remaining daily/minute quota from the rate-limit headers (missing ones are left out)."""
    out = {}
    for name, key in (("X-Day-RateLimit-Remaining", "day_left"), ("X-Day-RateLimit-Limit", "day_limit"),
                      ("X-Minute-RateLimit-Remaining", "minute_left")):
        v = (headers or {}).get(name)
        if v is not None and str(v).isdigit():
            out[key] = int(v)
    return out


def _raise_for(resp):
    if resp.status_code in (401, 403):
        raise TVError(f"Threat Vault rejected the API key (HTTP {resp.status_code}): check the key in the "
                      "panel's Threat Vault secret and that the ATP subscription is active")
    if resp.status_code == 429:
        raise TVError("Threat Vault rate limit reached (HTTP 429): try again later")
    if resp.status_code == 404:
        return
    if resp.status_code >= 400:
        raise TVError(f"Threat Vault answered HTTP {resp.status_code}")


def fetch_report(key, rid, http):
    """(report dict or None if Threat Vault has none for this id yet, quota dict). `http` is a
    requests-like module/session (injected for the tests)."""
    if not key:
        raise TVError("no Threat Vault API key")
    rid = valid_report_id(rid)
    try:
        resp = http.post(f"{API}/atp/reports", json={"id": [rid]}, timeout=TIMEOUT,
                         headers={"X-API-KEY": key, "Content-Type": "application/json"})
    except Exception as exc:  # network: never echo the request (it carries the key)
        raise TVError(f"Threat Vault not reachable: {type(exc).__name__}")
    _raise_for(resp)
    quota = limits(resp.headers)
    if resp.status_code == 404:
        return None, quota
    try:
        body = resp.json()
    except ValueError:
        raise TVError("Threat Vault answered with something that is not JSON")
    if not body.get("success", True):
        raise TVError(f"Threat Vault: {str(body.get('message') or 'request failed')[:200]}")
    data = body.get("data") or []
    data = data if isinstance(data, list) else [data]
    match = [d for d in data if isinstance(d, dict) and str(d.get("report_id", "")).lower() == rid]
    return (match or [d for d in data if isinstance(d, dict)] or [None])[0], quota


def fetch_pcap(key, rid, http):
    """(pcap bytes or None, quota dict) for the sample behind a report."""
    if not key:
        raise TVError("no Threat Vault API key")
    rid = valid_report_id(rid)
    try:
        resp = http.get(f"{API}/atp/reports/pcaps", params={"id": rid}, timeout=TIMEOUT * 2,
                        headers={"X-API-KEY": key}, stream=True)
    except Exception as exc:
        raise TVError(f"Threat Vault not reachable: {type(exc).__name__}")
    _raise_for(resp)
    quota = limits(resp.headers)
    if resp.status_code == 404:
        return None, quota
    data = b""
    for chunk in resp.iter_content(65536):
        data += chunk
        if len(data) > MAX_PCAP:
            raise TVError("the capture is larger than the panel accepts")
    if not data or "json" in (resp.headers.get("Content-Type") or ""):
        return None, quota
    return data, quota


# ---- normalising the report ---------------------------------------------------------------

def _s(v):
    return "" if v is None else (v if isinstance(v, str) else str(v))


def _as_list(v):
    return v if isinstance(v, list) else ([v] if v not in (None, "", {}) else [])


def _flat(d, keep=40):
    """{key: short string} of a payload/attack dict (nested values joined), at most `keep` keys."""
    out = {}
    for k, v in list((d or {}).items())[:keep] if isinstance(d, dict) else []:
        if isinstance(v, (dict, list)):
            v = ", ".join(_s(x) for x in (v.values() if isinstance(v, dict) else v))
        out[_s(k)] = _s(v)[:500]
    return out


def _families(items):
    fam = []
    for f in _as_list(items):
        if isinstance(f, dict):
            name = _s(f.get("malware_family_type") or f.get("family") or f.get("name"))
            try:
                conf = float(f.get("confidence"))
            except (TypeError, ValueError):
                conf = None
            if name:
                fam.append({"name": name, "confidence": conf})
    return sorted(fam, key=lambda x: -(x["confidence"] or 0))


def _service(name, status, details):
    """One detection-service result: name, status, attack analysis, families, payload."""
    d = details if isinstance(details, dict) else {}
    attack = d.get("attack_analysis") or {k: d[k] for k in d if k.lower().startswith("attack ")}
    return {"name": _s(name) or "detection service", "status": _s(status),
            "attack": _flat(attack), "families": _families(d.get("malware_families")),
            "payload": _flat(d.get("payload_info"))}


def _services(tx):
    out = []
    for rep in _as_list(tx.get("reports")):              # published example
        if not isinstance(rep, dict):
            continue
        dsr = _as_list(rep.get("ds_report")) or [{}]
        for one in dsr:
            out.append(_service(rep.get("ds_name"), rep.get("status"), one))
    for res in _as_list(tx.get("detection_results")):    # published schema
        if isinstance(res, dict):
            out.append(_service(res.get("detection_service"), res.get("status"), res.get("details")))
    return out


_MITRE_KEY = re.compile(r"mitre|technique|tactic", re.I)
_TECH = re.compile(r"\bT\d{4}(?:\.\d{3})?\b")


def _walk(node, fn, depth=0):
    if depth > 12:
        return
    if isinstance(node, dict):
        for k, v in node.items():
            fn(_s(k), v)
            _walk(v, fn, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _walk(v, fn, depth + 1)


def mitre(report):
    """MITRE ATT&CK techniques found anywhere in the report (the published docs name them but do
    not fix the field), as unique display strings, technique ids first."""
    found = []

    def add(item):
        if isinstance(item, dict):
            tid = _s(item.get("technique_id") or item.get("id") or item.get("ID"))
            name = _s(item.get("technique_name") or item.get("name") or item.get("Name") or item.get("technique"))
            text = " ".join(x for x in (tid, name) if x)
        else:
            text = _s(item)
        if text and text not in found:
            found.append(text[:160])

    def walk(node, depth=0):
        # a matching key is taken whole: its sub-fields (technique_id, ...) are not entries of their own
        if depth > 12:
            return
        if isinstance(node, dict):
            if any(_MITRE_KEY.search(_s(k)) for k in node) and \
                    {_s(k).lower() for k in node} <= {"technique_id", "technique_name", "tactic", "tactic_id", "technique"}:
                add(node)
                return
            for k, v in node.items():
                if _MITRE_KEY.search(_s(k)):
                    for item in _as_list(v):
                        add(item)
                else:
                    walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node:
                walk(v, depth + 1)
    walk(report)
    return sorted(found, key=lambda t: (0 if _TECH.search(t) else 1, t))[:40]


def cves(report):
    """CVE mapping entries (CVE ID, name, severity, score, confidence) found anywhere."""
    rows, seen = [], set()

    def pick(d, *names):
        low = {str(k).lower().replace(" ", "_"): v for k, v in d.items()}
        for n in names:
            if low.get(n) not in (None, ""):
                return _s(low[n])
        return ""

    def fn(k, v):
        for item in _as_list(v) if "cve" in k.lower() else []:
            if not isinstance(item, dict):
                continue
            cid = pick(item, "cve_id", "cve", "id")
            if cid and cid not in seen:
                seen.add(cid)
                rows.append({"id": cid, "name": pick(item, "name", "cve_name"), "severity": pick(item, "severity"),
                             "score": pick(item, "score", "cvss_score"), "category": pick(item, "category"),
                             "confidence": pick(item, "confidence_level", "confidence"),
                             "published": pick(item, "first_published_date", "published")})
    _walk(report, fn)
    return rows[:20]


def summarize(report):
    """What the panel and the PDF show: firewall, session, transactions with their detection
    services, MITRE techniques, CVE mapping. Every value is a string or a list of them."""
    r = report if isinstance(report, dict) else {}
    pan = r.get("panos_info") or {}
    ses = r.get("session_info") or {}
    flow = ses.get("flow_info") or {}
    txs = []
    for tx in _as_list(r.get("transaction_data")):
        if isinstance(tx, dict):
            txs.append({"id": _s(tx.get("transaction_id")), "sha256": _s(tx.get("payload_sha256")),
                        "services": _services(tx)})
    return {
        "report_id": _s(r.get("report_id")),
        "error": _s(r.get("err_msg")),
        "firewall": {k: _s(pan.get(f)) for k, f in (("hostname", "fw_hostname"), ("model", "fw_model"),
                                                    ("panos", "fw_sw_version"), ("content", "fw_app_version"),
                                                    ("mgmt_ip", "fw_addr_v4"), ("serial", "fw_serial"))
                     if pan.get(f)},
        "session": {k: v for k, v in (("id", _s(ses.get("session_id"))), ("time", _s(ses.get("session_timestamp"))),
                                      ("source", ":".join(x for x in (_s(flow.get("saddr")), _s(flow.get("sport"))) if x)),
                                      ("destination", ":".join(x for x in (_s(flow.get("daddr")), _s(flow.get("dport"))) if x)),
                                      ("payload_type", _s(flow.get("data_type")))) if v},
        "transactions": txs,
        "mitre": mitre(r),
        "cves": cves(r),
    }
