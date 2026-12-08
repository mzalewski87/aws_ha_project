"""Lab admin panel — AD login, firewall pair status, policy simulation, failover tests.

Viewers (AD group PANEL_ADMIN_GROUP) only read:
  * login against Active Directory (NTLM bind, so the password is never sent in clear) and
    membership of PANEL_ADMIN_GROUP or PANEL_OPERATOR_GROUP;
  * status of each firewall (HA state, version) through the PAN-OS XML API with a restricted admin (role panel-ro: XML-API operational commands only, no configuration access);
  * `test security-policy-match`: ask the firewall which rule a session WOULD hit. This checks
    Advanced IP Defense / policy without sending a single packet to a real malicious address;
  * a sample from one of PANW's predefined IP lists, so a test can use an address that really is
    on the list.
Operators (PANEL_OPERATOR_GROUP; no need to be in PANEL_ADMIN_GROUP too) see the same and may
run failover tests: HA suspend/restore and EC2 stop/start of the two firewall instances only
(that is all the hosts' IAM role allows).
Optional Frontier Virtual Patching demo (topology parameter "fvp", root panel_fvp_demo): operators
upload a demo capture; the panel sends what its client sent over a real TCP session to a fixed lab
server through the firewalls and reads the threat log back (fvp_core.py).
Runs are stored in DynamoDB so both panel hosts show the same progress and history. Every action
is written to the audit log (one JSON line per event on stdout).
"""
import base64
import hashlib
import json
import os
import secrets
import socket
import sys
import threading
import time

import requests
from flask import Flask, Response, abort, jsonify, redirect, render_template_string, request, session, url_for
from werkzeug.exceptions import HTTPException
from ldap3 import NTLM, Connection, Server
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars

import auditlog
import brand
import failover_core as fo
import fvp_core as fv
import panel_core as core
import shell_core as sh
import swr
import threatvault as tv

CFG = {
    # {"units": {"fw1": {"ip", "id", "untrust_eni", "trust_eni"}, ...}, "eip_allocation_id", "public_ip"}
    "topo": json.loads(base64.b64decode(os.environ.get("PANEL_TOPO_B64", "") or "e30=").decode()),
    "failover_enabled": os.environ.get("PANEL_FAILOVER_ENABLED", "0") == "1",
    "runs_table": os.environ.get("PANEL_RUNS_TABLE", ""),
    # SSM parameter with {pairs, ga_arn, fw_ips}; re-read every minute (see load_topology)
    "topo_param": os.environ.get("PANEL_TOPO_PARAM", ""),
    "ga_arn": os.environ.get("PANEL_GA_ARN", ""),   # Global Accelerator in front of the portal
    "operator_group": os.environ.get("PANEL_OPERATOR_GROUP", "panel-operators"),
    "gp_fqdn": os.environ.get("PANEL_GP_FQDN", ""),
    "region": os.environ.get("AWS_DEFAULT_REGION", ""),
    "ldap_host": os.environ["PANEL_LDAP_HOST"],
    "domain": os.environ["PANEL_DOMAIN"],  # e.g. panw.labs
    "netbios": os.environ.get("PANEL_NETBIOS", os.environ["PANEL_DOMAIN"].split(".")[0].upper()),
    "base_dn": os.environ["PANEL_BASE_DN"],
    "group": os.environ.get("PANEL_ADMIN_GROUP", "panel-admins"),
    # Web shell (optional): members of this group may open a terminal with sudo on the hosts
    # tagged PanelShell=<prefix>; the tag comes from the topology parameter ("shell": {"tag"}).
    "shell_group": os.environ.get("PANEL_SHELL_GROUP", "panel-shell"),
    # Membership is checked by full DN, not by CN alone: a same-named group in another OU must
    # not grant access. scripts/panel-setup.sh creates both groups in CN=Users.
    "fw_ips": [x for x in os.environ.get("PANEL_FW_IPS", "").split(",") if x],
    "fw_user": os.environ.get("PANEL_FW_USER", ""),
    "fw_password": os.environ.get("PANEL_FW_PASSWORD", ""),
    "spoke_host": os.environ.get("PANEL_SPOKE_HOST", "10.12.0.10"),
    # FVP demo: {"enabled": true, "target": "<lab server ip>", "port": 80} from the topology
    # parameter, so switching it on or off never replaces the hosts. Empty = page hidden.
    "fvp": {},
    "shell": {},
    "web": {},       # web targets: {"web1": {"url", "what", "login"}} (topology "web")
}

# Pairs: {"a": {"label", "region", "eip_allocation_id", "public_ip", "units": {name: {ip, id,
# untrust_eni, trust_eni}}}, "b": {...}}. Unit names are unique across pairs (e.g. b-fw1).
def _normalise(topo):
    if "pairs" not in topo and topo.get("units"):
        topo = {"pairs": {"a": {"label": "Region A", "region": CFG["region"],
                                **{k: v for k, v in topo.items() if k != "pairs"}}}}
    for p in topo.get("pairs", {}).values():
        p.setdefault("region", CFG["region"])
        for u in p.get("units", {}).values():
            u["region"] = p["region"]
    return topo


CFG["topo"] = _normalise(CFG["topo"])
_topo_state = {"ts": 0.0}
_topo_lock = threading.Lock()


def load_topology():
    """Refresh the topology from the SSM parameter (at most once a minute). The parameter is
    written by Terraform whenever a firewall changes, so the hosts never need replacing for it.
    On any error the last known topology stays in use."""
    if not CFG["topo_param"] or time.time() - _topo_state["ts"] < 60:
        return
    first = _topo_state["ts"] == 0
    # Only the first read waits; later refreshes run in the background (the old topology serves meanwhile).
    if not _topo_lock.acquire(blocking=first):
        return
    if time.time() - _topo_state["ts"] < 60:
        _topo_lock.release()
        return
    _topo_state["ts"] = time.time()
    if first:
        _fetch_topology()
    else:
        threading.Thread(target=_fetch_topology, name="topology", daemon=True).start()


def _fetch_topology():
    try:
        import boto3
        raw = boto3.client("ssm", region_name=CFG["region"] or None).get_parameter(
            Name=CFG["topo_param"])["Parameter"]["Value"]
        data = json.loads(raw)
        CFG["topo"] = _normalise({"pairs": data.get("pairs", {})})
        CFG["ga_arn"] = data.get("ga_arn", "") or CFG["ga_arn"]
        CFG["fw_ips"] = list(data.get("fw_ips") or CFG["fw_ips"])
        CFG["fvp"] = data.get("fvp") or {}
        CFG["shell"] = data.get("shell") or {}
        CFG["web"] = data.get("web") or {}
        CFG["audit_log_group"] = data.get("audit_log_group", "")
    except Exception as exc:
        print(json.dumps({"event": "topology_param_error", "error": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
    finally:
        _topo_lock.release()


for _k, _cn in (("group_dn", "group"), ("operator_group_dn", "operator_group"), ("shell_group_dn", "shell_group")):
    CFG[_k] = os.environ.get("PANEL_" + _k.upper(), f"CN={CFG[_cn]},CN=Users,{CFG['base_dn']}").lower()

SESSION_MAX_AGE = 8 * 3600      # absolute lifetime: polling must not keep a session alive forever
OPERATOR_FRESH_LOGIN = 3600     # disruptive actions need a sign-in within the last hour
SHELL_FRESH_LOGIN = 1800        # a web shell (sudo) needs a sign-in within the last 30 minutes
TIMEOUT_CONNECT = 3             # fail fast on an unreachable firewall (a stopped unit during a test)

app = Flask(__name__)
app.secret_key = os.environ["PANEL_SESSION_SECRET"]
# Nothing before the sign-in may tell a scanner what this is: no framework cookie name, no
# "Server: gunicorn" (gunicorn reads this module global per response), generic error pages.
try:
    import gunicorn.http.wsgi as _gunicorn_wsgi
    _gunicorn_wsgi.SERVER = "web"
except ImportError:  # unit tests / flask run
    pass
app.config.update(SESSION_COOKIE_NAME="sid", SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=1800,
                  MAX_CONTENT_LENGTH=fv.MAX_PCAP + 64 * 1024)  # the only upload: the FVP demo capture
limiter = core.RateLimiter(limit=5, window=600)
_keys = {}  # firewall ip -> (api key, time obtained)


def client_ip():
    """The address the ALB saw. It APPENDS the peer to X-Forwarded-For, so the last entry is the
    trustworthy one; the first entries are whatever the client sent."""
    xff = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
    return xff[-1] if xff else (request.remote_addr or "?")


_audit_sink = {"sink": None}
_audit_lock = threading.Lock()


def audit_sink():
    """The CloudWatch sink once the topology names the audit log group (None until then)."""
    load_topology()
    group = CFG.get("audit_log_group", "")
    if group and _audit_sink["sink"] is None:
        with _audit_lock:
            if _audit_sink["sink"] is None:
                import boto3
                _audit_sink["sink"] = auditlog.CloudWatchSink(boto3.client("logs", region_name=CFG["region"] or None), group)
    return _audit_sink["sink"]


def audit(event, **fields):
    """One JSON line to stdout (journald) and to CloudWatch Logs (survives the host)."""
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event,
           "user": session.get("user"), "ip": client_ip()}
    rec.update(fields)
    line = json.dumps(rec)
    print(line, file=sys.stdout, flush=True)
    try:
        sink = audit_sink()
        if sink:
            sink.emit(line)
    except Exception as exc:  # noqa: BLE001 - auditing must never break the request
        print(json.dumps({"event": "auditlog_error", "error": f"{type(exc).__name__}: {exc}"[:200]}), file=sys.stderr, flush=True)


@app.after_request
def headers(resp):
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; form-action 'self'"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.before_request
def gate_static():
    """Static files (scripts, styles) only for a signed-in session: their names and contents
    describe the panel. The sign-in page carries its own neutral inline style."""
    if request.endpoint == "static" and not logged_in():
        abort(404)


@app.errorhandler(HTTPException)
def http_error(e):
    """Bare status pages: Flask's default ones name the framework. A signed-in user still gets
    the reason (e.g. which run was not found)."""
    text = f"{e.code} {e.name}" + (f": {e.description}" if logged_in() and e.description
                                   and not e.description.startswith("The ") else "")
    return Response(text + "\n", status=e.code, mimetype="text/plain")


@app.get("/robots.txt")
def robots():
    return Response("User-agent: *\nDisallow: /\n", mimetype="text/plain")


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


def logged_in():
    """A valid session: signed in, and inside the absolute lifetime."""
    if not session.get("user"):
        return False
    if time.time() - session.get("login_at", 0) > SESSION_MAX_AGE:
        session.clear()
        return False
    return True


def need_login():
    if not logged_in():
        return redirect(url_for("login"))
    return None


def check_csrf():
    if not secrets.compare_digest(request.form.get("csrf", ""), session.get("csrf", "x")):
        abort(400, "bad CSRF token")


def ad_authenticate(username, password):
    """(role, shell): role None unless a valid AD account in the admin or operator group, then
    "operator" (may also run the failover tests) or "viewer" (read-only); shell True when the
    account is also in the web-shell group (which alone grants no sign-in).
    """
    if not password:  # an empty password would be an unauthenticated bind on some servers
        return None, False
    server = Server(CFG["ldap_host"], port=389, connect_timeout=5)
    conn = Connection(server, user=f'{CFG["netbios"]}\\{username}', password=password,
                      authentication=NTLM, receive_timeout=8)
    try:
        if not conn.bind():
            return None, False
        conn.search(CFG["base_dn"], f"(sAMAccountName={escape_filter_chars(username)})", attributes=["memberOf"])
        if not conn.entries:
            return None, False
        groups = [str(g).lower() for g in conn.entries[0].memberOf.values]
        role = core.role_for_groups(groups, CFG["group_dn"], CFG["operator_group_dn"])
        return role, bool(role) and CFG["shell_group_dn"] in groups
    except LDAPException:
        return None, False
    except Exception as exc:  # fail closed: any other bind problem is a failed sign-in, not a 500
        print(json.dumps({"event": "ldap_error", "error": f"{type(exc).__name__}: {exc}"[:200]}), flush=True)
        return None, False
    finally:
        conn.unbind()


def fw_call(ip, params, timeout=25):
    """One XML-API request to a firewall with a cached key; returns the answer text."""
    key = _keys.get(ip)
    if not key or time.time() - key[1] > 3000:
        # POST, never GET: a query string ends up in exception texts and in the firewall's access log.
        r = requests.post(f"https://{ip}/api/", timeout=(TIMEOUT_CONNECT, 10), verify=False,  # self-signed mgmt cert, private network
                          data={"type": "keygen", "user": CFG["fw_user"], "password": CFG["fw_password"]})
        key = (core.parse_key(r.text), time.time())
        _keys[ip] = key
    r = requests.post(f"https://{ip}/api/", timeout=(TIMEOUT_CONNECT, timeout), verify=False,
                      data={**params, "key": key[0]})
    return r.text


def safe_error(exc):
    """Text for the page. Network errors are summarised (their text can carry URLs and hosts);
    the details go to the journal only."""
    if isinstance(exc, requests.RequestException):
        print(json.dumps({"event": "firewall_error", "error": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
        return "firewall unreachable (timeout or connection refused)"
    return str(exc)[:200]


def fw_op(ip, cmd, vsys=None, timeout=25):
    params = {"type": "op", "cmd": cmd}
    if vsys:
        params["vsys"] = vsys
    text = fw_call(ip, params, timeout=timeout)
    err = core.api_error(text)
    if err:
        raise core.ValidationError(err)
    return text


# Before the sign-in the page is deliberately anonymous: title "Sign in", no product name, no
# vendor, no footer, no link to the panel's stylesheet (gated), neutral colours.
SIGNIN_CSS = """*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;
color:#1b1f24;background:#f4f5f7}main{max-width:380px;margin:12vh auto;padding:0 16px}
.card{background:#fff;border:1px solid #d9dde3;border-radius:10px;padding:28px}h2{margin:0 0 18px;font-size:20px}
label{display:block;margin:0 0 14px;color:#4b5563}input{display:block;width:100%;margin-top:4px;padding:9px 10px;
font:inherit;border:1px solid #c9ced6;border-radius:6px}input:focus{outline:2px solid #6b7280;outline-offset:1px}
button{width:100%;padding:10px;font:inherit;font-weight:600;color:#fff;background:#374151;border:0;border-radius:6px;
cursor:pointer}button:hover{background:#1f2937}.err{color:#b91c1c}button.busy{cursor:progress;opacity:.85}
button.busy::before{content:"";display:inline-block;width:.9em;height:.9em;margin-right:.5em;vertical-align:-.1em;
border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:r .8s linear infinite}
@keyframes r{to{transform:rotate(360deg)}}"""
# The sign-in page may not load the (gated) static files: this tiny script only shows that the
# sign-in is in progress. Neutral on purpose, like everything before the sign-in.
SIGNIN_JS = """document.addEventListener("submit",function(e){var b=e.target.querySelector("button");
if(b.classList.contains("busy")){e.preventDefault();return}b.classList.add("busy");b.textContent="Signing in\u2026"});
window.addEventListener("pageshow",function(){var b=document.querySelector("button.busy");
if(b){b.classList.remove("busy");b.textContent="Sign in"}});"""

PAGE = """<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta name=robots content="noindex,nofollow">
{% if session.user %}<title>{{ title ~ ' · ' if title }}Lab admin panel</title>
<link rel=stylesheet href="{{ url_for('static', filename='panel.css') }}">
<script src="{{ url_for('static', filename='panel.js') }}"></script>
<header class=top><div class=wrap>
<a class=brand href="{{ url_for('home') }}">{% if logo %}<img src="{{ url_for('brand_logo', variant='dark') }}" alt="Palo Alto Networks">{% else %}<span class=wordmark>Palo Alto Networks</span>{% endif %}<span class=app>Lab admin panel</span></a>
<nav>{% for ep, label in tabs %}<a href="{{ url_for(ep) }}"{% if ep == active %} class=active aria-current=page{% endif %}>{{ label }}</a>{% endfor %}</nav>
<div class=who><span class=avatar aria-hidden=true>{{ session.user[:1]|upper }}</span><span class=name>{{ session.user }}<small>{{ session.role }}</small></span><a href="{{ url_for('logout') }}">Log out</a></div>
</div></header>
<main class=wrap>{{ body|safe }}</main>
<footer class=wrap>Lab admin panel · read-only PAN-OS XML API, AWS APIs and the Threat Vault API · every action is audited</footer>
{% else %}<title>Sign in</title><style>{{ signin_css|safe }}</style><script src="{{ url_for('signin_js') }}"></script>
<main>{{ body|safe }}</main>{% endif %}"""

# First paint of anything read from the firewalls; static/panel.js takes it over (elapsed time,
# then the data). Same look as the Threat Vault wait on the FVP page.
LOADER = """<div class=loading role=status aria-live=polite><p>{}</p><div class="bar indet"><div></div></div></div>"""

TABS = [("home", "Status"), ("simulate", "Policy simulation"), ("failover", "Failover tests")]
TITLES = {"home": "Status", "simulate": "Policy simulation", "failover": "Failover tests", "fvp": "FVP demo", "shell": "Shell",
          "login": "Sign in"}

# Official logo, supplied at deploy time from outside the repo (root panel_logo_file); None = text.
BRAND = brand.load_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), "brand", "logo.svg"))


def page(body_template, **ctx):
    from flask import render_template_string as rts
    body = rts(body_template, csrf=csrf_token(), logo=BRAND is not None, **ctx)
    tabs = TABS + ([("fvp", "FVP demo")] if fvp_enabled() else []) + ([("shell", "Shell")] if shell_visible() else [])
    return rts(PAGE, body=body, tabs=tabs, active=request.endpoint, title=TITLES.get(request.endpoint, ""),
               logo=BRAND is not None, signin_css=SIGNIN_CSS)


@app.get("/brand/logo-<variant>.svg")
def brand_logo(variant):
    """The logo re-drawn from its plain shapes (brand.py). Signed-in users only: nothing before the
    sign-in names the vendor (the sign-in page carries no logo)."""
    if BRAND is None or variant not in ("light", "dark") or not logged_in():
        abort(404)
    return Response(BRAND.svg(dark=variant == "dark"), mimetype="image/svg+xml")


@app.get("/s.js")
def signin_js():
    return Response(SIGNIN_JS, mimetype="text/javascript")


@app.get("/health")
def health():
    return "ok", 200


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        check_csrf()
        ip = client_ip()
        try:
            user = core.valid_username(request.form.get("username", ""))
        except core.ValidationError:
            user = ""
        key = f"{ip}|{user}"
        if limiter.blocked(key) or limiter.blocked(f"{ip}|*") or limiter.blocked(f"*|{user}"):
            audit("login_blocked", target=user)
            return page("<p class=err>Too many failed attempts. Try again in a few minutes.</p>"), 429
        role, shell = ad_authenticate(user, request.form.get("password", "")) if user else (None, False)
        if role:
            limiter.reset(key)
            session.clear()
            session.permanent = True
            session["user"] = user
            session["role"] = role
            session["shell"] = shell
            session["login_at"] = time.time()
            audit("login_ok", role=role)
            warm_up()
            return redirect(url_for("home"))
        limiter.fail(key)
        limiter.fail(f"{ip}|*")
        if user:
            limiter.fail(f"*|{user}")
        audit("login_failed", target=user)
        error = "Sign-in failed."
    return page("""<form method=post class="card login"><input type=hidden name=csrf value="{{ csrf }}">
<h2>Sign in</h2>
<label>User<input name=username autocomplete=username required autofocus></label>
<label>Password<input name=password type=password autocomplete=current-password required></label>
{% if error %}<p class=err>{{ error }}</p>{% endif %}<button class=primary>Sign in</button></form>""", error=error)


@app.get("/logout")
def logout():
    audit("logout")
    session.clear()
    return redirect(url_for("login"))


def _status_row(ip, names):
    unit, pair = names.get(ip, ("", ""))
    row = {"ip": ip, "unit": unit, "pair": pair}
    try:
        row.update(core.parse_info(fw_op(ip, core.INFO_CMD, timeout=8)))
        row.update(core.parse_ha(fw_op(ip, core.HA_CMD, timeout=8)))
    except (core.ValidationError, requests.RequestException) as exc:
        row["error"] = safe_error(exc)
    return row


def _build_status():
    """HA state and version of every firewall, all asked at once (one slow unit costs its own
    timeout, not the sum of all)."""
    names = {u["ip"]: (n, pairs().get(u["pair"], {}).get("label", "")) for n, u in units().items()}
    ips = CFG["fw_ips"] or sorted(names)
    rows = swr.parallel(lambda ip: _status_row(ip, names), ips, timeout=30)
    return {"rows": [r or {"ip": ip, "unit": names.get(ip, ("", ""))[0], "error": "no answer in time"}
                     for r, ip in zip(rows, ips)]}


STATUS = swr.Snapshot(_build_status, max_age=15, name="status")


def warm_up():
    """Right after a sign-in: start reading what the first pages will show, in the background."""
    STATUS.refresh_async()
    if fvp_enabled():
        FVP_READY.refresh_async()
    if shell_enabled():
        threading.Thread(target=shell_targets, daemon=True).start()


def snapshot_json(snap):
    """A snapshot for the page to show at once (no waiting for a build), or None."""
    data, ts = snap.peek()
    return {**data, "ts": ts, "age": round(time.time() - ts, 1), "refreshing": snap.refreshing} if data else None


@app.get("/status.json")
def status_json():
    if not logged_in():
        abort(401)
    return jsonify(STATUS.doc())


@app.get("/")
def home():
    gate = need_login()
    if gate:
        return gate
    load_topology()
    STATUS.refresh_async()
    audit("view_status")
    return page("""<div class=card id=fw-card><div class=row><h2>Firewalls</h2><span class="muted updated" id=fw-updated></span></div>
<div id=fw-status data-src="{{ url_for('status_json') }}" data-every=15>{{ loader|safe }}</div></div>
<script type=application/json id=fw-status-data>{{ snap|tojson }}</script>""",
                snap=snapshot_json(STATUS), loader=LOADER.format("Asking the firewalls…"))


# ---- policy simulation ------------------------------------------------------------------
_rulebase_cache = {}  # firewall ip -> (time, rules)


def rulebase(ip):
    """Ordered rules of the firewall (cached for a minute; the panel never changes them)."""
    hit = _rulebase_cache.get(ip)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    rules = core.parse_rulebase(fw_op(ip, core.RULEBASE_CMD, timeout=40))
    _rulebase_cache[ip] = (time.time(), rules)
    return rules


def active_ip():
    """Mgmt IP of the active unit (it is the one that really decides); first unit as a fallback.
    The home region's pair is asked first, so a down region elsewhere costs nothing."""
    home = sorted(units().values(), key=lambda u: (u.get("region") != CFG["region"], u["ip"]))
    for u in home:
        try:
            if (core.parse_ha(fw_op(u["ip"], core.HA_CMD, timeout=5)).get("state") or "").startswith("active"):
                return u["ip"]
        except (core.ValidationError, requests.RequestException):
            continue
    return CFG["fw_ips"][0] if CFG["fw_ips"] else None


# The simulation's verdict is the same on either unit (synced config), so which one is active may
# be a little old; it is forgotten as soon as that unit stops answering.
ACTIVE = swr.Snapshot(lambda: {"ip": active_ip()}, max_age=30, name="active")


def build_simulation(ip, args):
    src, dst, port, proto, zfrom, zto = args
    text = fw_op(ip, core.policy_match_cmd(*args))
    matched = core.parse_policy_match_detail(text)
    names = core.parse_policy_match(text)
    if not matched and names:
        matched = {"name": names[0], "index": 0, "from": [], "to": [], "source": {}, "destination": {},
                   "application": "", "action": ""}
    rules, rules_error = [], None
    try:
        allrules = rulebase(ip)
        m = next((r for r in allrules if matched and r["name"] == matched["name"]), None)
        upto = m["index"] if m else float("inf")
        before = [r for r in allrules if r["index"] < upto]
        for r in before[-30:]:
            rules.append({**r, "verdict": "skip", "reason": core.skip_reason(r, zfrom, zto)})
        hidden = max(0, len(before) - 30)
        if matched:
            rules.append({**(m or matched), "verdict": "match", "reason": "first rule whose criteria all match"})
            if not matched["action"] and m:
                matched["action"] = m["action"]
        after = [r for r in allrules if r["index"] > upto][:2]
        rules += [{**r, "verdict": "unused", "reason": "not evaluated (a rule above already matched)"} for r in after]
    except (core.ValidationError, requests.RequestException) as exc:
        hidden, rules_error = 0, safe_error(exc)
    proto_name = {v: k for k, v in core.PROTOCOLS.items()}.get(proto, proto)
    return {"src": src, "dst": dst, "port": port, "proto": proto_name, "zfrom": zfrom, "zto": zto,
            "firewall": ip, "matched": matched, "rules": rules, "hidden_before": hidden,
            "rules_error": rules_error}


@app.route("/simulate", methods=["GET", "POST"])
def simulate():
    gate = need_login()
    if gate:
        return gate
    ctx = {"sim": None, "error": None, "edl": None, "lists": core.EDL_LISTS, "zones": core.ZONES,
           "form": {"src": CFG["spoke_host"], "dst": "93.184.216.34", "port": "443", "proto": "tcp",
                    "zfrom": "trust", "zto": "untrust"}}
    if request.method == "POST":
        check_csrf()
        action = request.form.get("action", "match")
        ctx["form"].update({k: request.form.get(k, v) for k, v in ctx["form"].items()})
        try:
            ip = (ACTIVE.get() or {}).get("ip")
            if not ip:
                raise core.ValidationError("no firewall configured")
            if action == "sample":
                name = core.valid_edl(request.form.get("edl", ""))
                ctx["edl"] = {"name": name, **core.parse_edl_sample(fw_op(ip, core.edl_show_cmd(name), vsys="vsys1"))}
                if ctx["edl"]["sample"]:
                    # Outbound lists are matched on the destination, inbound ones (scanners, Tor exits,
                    # vulnerable services) on the source of a session arriving from the internet.
                    use = request.form.get("use", "dst")
                    if use == "src":
                        ctx["form"].update({"src": ctx["edl"]["sample"][0], "dst": CFG["spoke_host"],
                                            "zfrom": "untrust", "zto": "trust"})
                    else:
                        ctx["form"].update({"dst": ctx["edl"]["sample"][0], "src": CFG["spoke_host"],
                                            "zfrom": "trust", "zto": "untrust"})
                audit("edl_sample", list=name)
            else:
                f = ctx["form"]
                args = (core.valid_ipv4(f["src"]), core.valid_ipv4(f["dst"]), core.valid_port(f["port"]),
                        core.valid_protocol(f["proto"]), core.valid_zone(f["zfrom"]), core.valid_zone(f["zto"]))
                ctx["sim"] = build_simulation(ip, args)
                m = ctx["sim"]["matched"] or {}
                audit("policy_match", src=args[0], dst=args[1], port=args[2], rule=m.get("name"), action=m.get("action"))
        except (core.ValidationError, requests.RequestException) as exc:
            if isinstance(exc, requests.RequestException):
                ACTIVE.clear()
            ctx["error"] = safe_error(exc)
    return page("""<div class=card><h2>Which rule would this session hit?</h2>
<p>Asks the active firewall to <em>simulate</em> a session. <b>No traffic is sent</b>, so it is safe to use a known-bad address.</p>
<form method=post data-busy="Asking the firewall…"><input type=hidden name=csrf value="{{ csrf }}">
<label>Source <input name=src value="{{ form.src }}"></label>
<label>Destination <input name=dst value="{{ form.dst }}"></label><br>
<label>Port <input name=port value="{{ form.port }}" size=6></label>
<label>Protocol <select name=proto>{% for p in ('tcp','udp','icmp') %}<option {{ 'selected' if p==form.proto }}>{{ p }}</option>{% endfor %}</select></label>
<label>From <select name=zfrom>{% for z in zones %}<option {{ 'selected' if z==form.zfrom }}>{{ z }}</option>{% endfor %}</select></label>
<label>To <select name=zto>{% for z in zones %}<option {{ 'selected' if z==form.zto }}>{{ z }}</option>{% endfor %}</select></label><br>
<button name=action value=match>Simulate</button></form>
{% if error %}<p class=err>{{ error }}</p>{% endif %}</div>
{% if sim %}<div class=card><div class=row><h2>How the firewall decides</h2><button type=button id=replay>Replay</button></div>
<svg id=flow class=diagram role=img aria-label="Packet path through the firewall"></svg>
<div id=verdict class=verdict></div>
<div class=cols><div><h3>Rules, top to bottom</h3><ol id=rules class=rules></ol></div>
<div><h3>Why</h3><ul id=why class=why></ul></div></div>
<script type=application/json id=sim-data>{{ sim|tojson }}</script>
<script src="{{ url_for('static', filename='simulate.js') }}"></script></div>{% endif %}
<div class=card><h2>Take an address from an IP Defense list</h2>
<form method=post data-busy="Reading the list…"><input type=hidden name=csrf value="{{ csrf }}">
<select name=edl>{% for l in lists %}<option>{{ l }}</option>{% endfor %}</select>
<select name=use><option value=dst>use as destination (outbound, trust to untrust)</option><option value=src>use as source (inbound, untrust to trust)</option></select>
<input type=hidden name=src value="{{ form.src }}"><input type=hidden name=port value="{{ form.port }}">
<input type=hidden name=proto value="{{ form.proto }}"><input type=hidden name=zfrom value="{{ form.zfrom }}"><input type=hidden name=zto value="{{ form.zto }}">
<button name=action value=sample>Load sample</button></form>
{% if edl %}<p><code>{{ edl.name }}</code>: {{ edl.total }} entries. Sample: {{ edl.sample|join(', ') }}.<br>
The first one is now in the form above (zones set to match); press Simulate.</p>{% endif %}</div>""", **ctx)


# ---- failover tests ------------------------------------------------------------------------
_boto = {}
_boto_lock = threading.Lock()  # creating boto3 clients from several threads at once is not safe


def aws_client(service, region=None):
    region = region or CFG["region"] or None
    with _boto_lock:
        if (service, region) not in _boto:
            import boto3
            _boto[(service, region)] = boto3.client(service, region_name=region)
        return _boto[(service, region)]


def ec2_client(region=None):
    return aws_client("ec2", region)


def pairs():
    load_topology()
    return CFG["topo"].get("pairs", {})


def units():
    """All firewall units of all pairs, by name."""
    return {n: {**u, "pair": k} for k, p in pairs().items() for n, u in p.get("units", {}).items()}


class HttpApi:
    """Firewall HA operations over the XML API, addressed by unit name (fw1/fw2)."""

    def ha(self, unit):
        return core.parse_ha(fw_op(units()[unit]["ip"], core.HA_CMD, timeout=8))

    def suspend(self, unit):
        fw_op(units()[unit]["ip"], core.HA_SUSPEND_CMD)

    def functional(self, unit):
        fw_op(units()[unit]["ip"], core.HA_FUNCTIONAL_CMD)

    def sync(self, unit):
        fw_op(units()[unit]["ip"], core.HA_SYNC_CMD)


class Ec2Api:
    """Start/stop of the two firewall instances only (the IAM role allows nothing else)."""

    def state(self, unit):
        u = units()[unit]
        r = ec2_client(u["region"]).describe_instances(InstanceIds=[u["id"]])
        return r["Reservations"][0]["Instances"][0]["State"]["Name"]

    def stop(self, unit):
        u = units()[unit]
        ec2_client(u["region"]).stop_instances(InstanceIds=[u["id"]])

    def start(self, unit):
        u = units()[unit]
        ec2_client(u["region"]).start_instances(InstanceIds=[u["id"]])


class StoreError(Exception):
    """The run store could not be read or written; disruptive tests must not start."""


class RunStore:
    """Runs in DynamoDB, so both hosts show the same progress and the history survives host swaps.

    One item per run, plus a LEASE item ("lease") taken with a conditional write: it is what
    really enforces "one test at a time" across both hosts. The running host renews it (and the
    run's `updated` time) every HEARTBEAT seconds; a lease or run not renewed for STALE seconds
    belongs to a host that went away.
    """

    HEARTBEAT = 15
    STALE = 90
    LEASE = "lease"

    def __init__(self, table):
        self.table = table
        self._last = {}

    def client(self):
        return aws_client("dynamodb")

    def put(self, doc, force=False):
        if not self.table:
            return
        now = time.time()
        if not force and doc["status"] == "running" and now - self._last.get(doc["id"], 0) < 2:
            return
        self._last[doc["id"]] = now
        try:
            self.client().put_item(TableName=self.table, Item={
                "id": {"S": doc["id"]}, "started": {"N": str(doc["started"])},
                "updated": {"N": str(now)}, "doc": {"S": json.dumps(doc)}})
        except Exception as exc:  # never break a running test because of the history
            print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)

    def take_lease(self, run_id, user):
        """True if this run got the lease; False if another fresh run holds it. Raises StoreError."""
        if not self.table:
            return True
        now = time.time()
        try:
            self.client().put_item(
                TableName=self.table,
                Item={"id": {"S": self.LEASE}, "run": {"S": run_id}, "user": {"S": user},
                      "expires": {"N": str(now + self.STALE)}},
                ConditionExpression="attribute_not_exists(id) OR expires < :now",
                ExpressionAttributeValues={":now": {"N": str(now)}})
            return True
        except Exception as exc:
            if type(exc).__name__ == "ConditionalCheckFailedException":
                return False
            raise StoreError(str(exc)[:200])

    def renew_lease(self, run_id):
        if not self.table:
            return
        try:
            self.client().update_item(
                TableName=self.table, Key={"id": {"S": self.LEASE}},
                UpdateExpression="SET expires = :e", ConditionExpression="run = :r",
                ExpressionAttributeValues={":e": {"N": str(time.time() + self.STALE)}, ":r": {"S": run_id}})
        except Exception as exc:
            print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)

    def release_lease(self, run_id):
        if not self.table:
            return
        try:
            self.client().delete_item(
                TableName=self.table, Key={"id": {"S": self.LEASE}}, ConditionExpression="run = :r",
                ExpressionAttributeValues={":r": {"S": run_id}})
        except Exception as exc:
            print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)

    def lease_holder(self):
        if not self.table:
            return None
        try:
            it = self.client().get_item(TableName=self.table, Key={"id": {"S": self.LEASE}}).get("Item")
        except Exception as exc:
            raise StoreError(str(exc)[:200])
        if it and float(it["expires"]["N"]) > time.time():
            return it["user"]["S"]
        return None

    def recent(self, limit=20):
        if not self.table:
            return []
        try:
            items, kwargs = [], {"TableName": self.table}
            while True:
                r = self.client().scan(**kwargs)
                items += r.get("Items", [])
                if "LastEvaluatedKey" not in r:
                    break
                kwargs["ExclusiveStartKey"] = r["LastEvaluatedKey"]
        except Exception as exc:
            print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)
            return []
        docs = []
        for it in items:
            if it["id"]["S"] == self.LEASE or "doc" not in it:
                continue
            doc = json.loads(it["doc"]["S"])
            if doc["status"] == "running" and time.time() - float(it["updated"]["N"]) > self.STALE:
                doc["status"] = "interrupted"
            docs.append(doc)
        return sorted(docs, key=lambda d: d["started"], reverse=True)[:limit]


STORE = RunStore(CFG["runs_table"])
RUN = {"job": None, "probe": None}
RUN_LOCK = threading.Lock()


def gp_check():
    try:
        r = requests.get(f"https://{CFG['gp_fqdn']}/global-protect/prelogin.esp", timeout=(3, 3))
        return r.status_code == 200 and "Success" in r.text
    except requests.RequestException:
        return False


def job_doc(job, probe):
    doc = job.to_dict()
    if probe is not None:
        doc["probe"] = probe.summary()
    return doc


def start_job(scenario, user, ip, restore, run_id=None, pair=None):
    """Start a run in background threads. The caller must already hold the store lease for run_id."""
    pair = pair or next(iter(pairs()), "a")
    job = fo.Job(scenario, user, phases=fo.phases_for(scenario, restore),
                 options={"restore": restore, "pair": pair, "pair_label": pairs().get(pair, {}).get("label", pair)},
                 run_id=run_id)
    probe = fo.ProbeStats(base=job.started)
    stop = threading.Event()
    mine = sorted(pairs()[pair]["units"])
    others = sorted(n for k, p in pairs().items() if k != pair for n in p.get("units", {}))
    other_regions = sorted({p["region"] for k, p in pairs().items() if k != pair})

    def others_ready():
        """Global Accelerator must rate another region HEALTHY before we take this one down."""
        ga = ga_state()
        if not ga or not ga["groups"]:
            return True, "no Global Accelerator data: relying on the firewalls' HA state only"
        good = [r for r in other_regions if ga["groups"].get(r, {}).get("health") == "HEALTHY"]
        return (bool(good), "Global Accelerator: " + ", ".join(
            f"{r} {ga['groups'].get(r, {}).get('health', 'n/a')}" for r in other_regions))
    ctx = fo.Ctx(HttpApi(), Ec2Api(), job, mine, others=others, others_ready=others_ready)
    job.listeners.append(lambda j: STORE.put(job_doc(j, probe)))

    def prober():
        while not stop.is_set():
            probe.record(gp_check())
            stop.wait(1)

    def heartbeat():
        # Long waits (a firewall booting: up to 20 min) log nothing; without this the run would
        # look stale to the other host and a second test could start in the middle of it.
        while not stop.wait(STORE.HEARTBEAT):
            STORE.renew_lease(job.id)
            STORE.put(job_doc(job, probe), force=True)

    def runner():
        try:
            fo.run_job(ctx, fo.SCENARIOS[scenario][1])
            # The HA roles can settle before the portal answers again (seen live: a failback
            # finished while the portal was still down). Keep probing until it is back, at most
            # 120 s, so the measured outage is the real one.
            if CFG["gp_fqdn"]:
                deadline = time.time() + 120
                while probe.summary()["down_now"] and time.time() < deadline:
                    time.sleep(1)
                if not probe.summary()["down_now"] and probe.outages:
                    job.mark("portal reachable again")
        finally:
            job.finished = job.clock()  # after the probe wait, so the timeline covers it
            stop.set()
            job.result["probe"] = {k: v for k, v in probe.summary().items() if k != "outages"}
            STORE.put(job_doc(job, probe), force=True)
            STORE.release_lease(job.id)
            print(json.dumps({"event": "failover_finished", "user": user, "ip": ip, "scenario": scenario,
                              "status": job.status, "result": job.result}), flush=True)

    RUN["job"], RUN["probe"] = job, probe
    STORE.put(job_doc(job, probe), force=True)
    if CFG["gp_fqdn"]:
        threading.Thread(target=prober, daemon=True).start()
    threading.Thread(target=heartbeat, daemon=True).start()
    threading.Thread(target=runner, daemon=True).start()
    return job


_ga_cache = {"ts": 0.0, "data": None}


def ga_state():
    """Endpoint health per region of the portal's TCP 443 listener (cached 15 s; the GA API
    lives in us-west-2 and needs no polling every 2 s)."""
    if not CFG["ga_arn"]:
        return None
    if time.time() - _ga_cache["ts"] < 15 and _ga_cache["data"] is not None:
        return _ga_cache["data"]
    data = {"home": CFG["region"], "groups": {}, "error": None}
    try:
        ga = aws_client("globalaccelerator", "us-west-2")
        listeners = ga.list_listeners(AcceleratorArn=CFG["ga_arn"])["Listeners"]
        for lst in listeners:
            if not any(r["FromPort"] <= 443 <= r["ToPort"] for r in lst["PortRanges"]):
                continue
            for g in ga.list_endpoint_groups(ListenerArn=lst["ListenerArn"])["EndpointGroups"]:
                health = [e.get("HealthState", "UNKNOWN") for e in g.get("EndpointDescriptions", [])]
                # GA routes to any healthy endpoint of a group; a 0 % dial gets no traffic at all.
                dial = g.get("TrafficDialPercentage", 100)
                data["groups"][g["EndpointGroupRegion"]] = {
                    "health": ("HEALTHY" if any(h == "HEALTHY" for h in health) else (health[0] if health else "UNKNOWN"))
                              if dial > 0 else "DIAL 0 %",
                    "dial": dial}
    except Exception as exc:
        print(json.dumps({"event": "ga_error", "error": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
        data["error"] = f"Global Accelerator lookup failed ({type(exc).__name__})."
    _ga_cache.update(ts=time.time(), data=data)
    return data


class Topology:
    """Live picture of the pair: HA roles, EC2 state, who holds the public EIP, who gets the routes.

    Single-flight: one build at a time, everyone else gets the cached picture. Without it every
    poll from every open tab started its own build, and during a hard failover (a unit timing
    out) the 8 worker threads all hung on firewall calls.
    """

    def __init__(self):
        self._build_lock = threading.Lock()
        self._cache = (0.0, None)

    def get(self):
        ts, data = self._cache
        if data is not None and time.time() - ts < 2:
            return data
        if not self._build_lock.acquire(blocking=data is None):
            return data  # another thread is refreshing: serve the previous picture
        try:
            ts, data = self._cache
            if data is None or time.time() - ts >= 2:
                data = self._build()
                self._cache = (time.time(), data)
            return data
        finally:
            self._build_lock.release()

    def _build(self):
        errors, out = [], {"pairs": {}, "gp_fqdn": CFG["gp_fqdn"], "gp_up": None, "ts": time.time()}
        for key, p in pairs().items():
            pic = {"label": p.get("label", key), "region": p["region"], "public_ip": p.get("public_ip", ""),
                   "eip_holder": None, "eip_private_ip": None, "routes": [], "units": {}}
            for name, u in sorted(p.get("units", {}).items()):
                d = {"name": name, "ip": u["ip"]}
                try:
                    d.update(HttpApi().ha(name))
                except Exception:
                    d["state"] = "unreachable"
                pic["units"][name] = d
            try:
                ec2 = ec2_client(p["region"])
                ids = {u["id"]: n for n, u in p["units"].items()}
                r = ec2.describe_instances(InstanceIds=list(ids))
                for res in r["Reservations"]:
                    for inst in res["Instances"]:
                        pic["units"][ids[inst["InstanceId"]]]["ec2"] = inst["State"]["Name"]
                if p.get("eip_allocation_id"):
                    a_ = ec2.describe_addresses(AllocationIds=[p["eip_allocation_id"]])["Addresses"][0]
                    eni = a_.get("NetworkInterfaceId")
                    pic["eip_holder"] = next((n for n, u in p["units"].items() if u.get("untrust_eni") == eni), None)
                    pic["eip_private_ip"] = a_.get("PrivateIpAddress")
                trust = {u["trust_eni"]: n for n, u in p["units"].items() if u.get("trust_eni")}
                if trust:
                    rts = ec2.describe_route_tables(
                        Filters=[{"Name": "route.network-interface-id", "Values": list(trust)}])["RouteTables"]
                    for rt in rts:
                        rname = next((t["Value"] for t in rt.get("Tags", []) if t["Key"] == "Name"), rt["RouteTableId"])
                        for route in rt["Routes"]:
                            if route.get("NetworkInterfaceId") in trust:
                                pic["routes"].append({"table": rname, "dest": route.get("DestinationCidrBlock", ""),
                                                      "unit": trust[route["NetworkInterfaceId"]]})
            except Exception as exc:
                # Details (account id, role ARN in an AccessDenied) go to the journal, not to viewers.
                print(json.dumps({"event": "topology_error", "pair": key,
                                  "error": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
                errors.append(f"{pic['label']}: AWS lookup failed ({type(exc).__name__}).")
            out["pairs"][key] = pic
        job = RUN["job"]
        if job is not None and job.status == "running" and RUN["probe"] is not None:
            out["gp_up"] = not RUN["probe"].summary()["down_now"]
        elif CFG["gp_fqdn"]:
            out["gp_up"] = gp_check()
        out["ga"] = ga_state()
        if out["ga"] and out["ga"].get("error"):
            errors.append(out["ga"]["error"])
        out["errors"] = errors
        return out


TOPOLOGY = Topology()


@app.get("/failover/topology")
def failover_topology():
    if not logged_in():
        abort(401)
    return jsonify(TOPOLOGY.get())


@app.get("/failover/status")
def failover_status():
    if not logged_in():
        abort(401)
    job = RUN["job"]
    if job is not None and (job.status == "running" or not CFG["runs_table"]):
        return jsonify({"job": job_doc(job, RUN["probe"]), "source": "this host"})
    latest = STORE.recent(1)
    if latest:
        return jsonify({"job": latest[0], "source": "store"})
    return jsonify({"job": job_doc(job, RUN["probe"]) if job else None, "source": "this host"})


@app.get("/failover/history")
def failover_history():
    if not logged_in():
        abort(401)
    rows = []
    for d in STORE.recent(25):
        r, p = d.get("result", {}), d.get("probe") or d.get("result", {}).get("probe") or {}
        rows.append({"id": d["id"], "started": d["started"], "scenario": d["scenario"], "user": d["user"],
                     "status": d["status"], "elapsed": d["elapsed"], "takeover_s": r.get("takeover_s"),
                     "failback_s": r.get("failback_s"), "outage_total_s": p.get("total_outage_s"),
                     "outage_longest_s": p.get("longest_outage_s"), "restore": d.get("options", {}).get("restore"),
                     "pair": d.get("options", {}).get("pair_label", "")})
    return jsonify({"runs": rows})


@app.route("/failover", methods=["GET", "POST"])
def failover():
    gate = need_login()
    if gate:
        return gate
    enabled = bool(units()) and CFG["failover_enabled"]
    operator = session.get("role") == "operator"
    message = None
    if request.method == "POST":
        check_csrf()
        scenario = request.form.get("scenario", "")
        pair = request.form.get("pair", "")
        if not (enabled and operator):
            audit("failover_denied", scenario=scenario)
            abort(403)
        restore = request.form.get("restore") == "1"
        if scenario not in fo.SCENARIOS:
            message = "Unknown test."
        elif pair not in pairs():
            message = "Unknown region / pair."
        elif scenario == "region" and len(pairs()) < 2:
            message = "A region outage test needs a second region."
        elif request.form.get("confirm", "") != "FAILOVER":
            message = "Type FAILOVER in the confirmation box to start."
        elif scenario not in ("recover", "rebalance") and time.time() - session.get("login_at", 0) > OPERATOR_FRESH_LOGIN:
            # Group membership is read at sign-in; a fresh sign-in picks up AD changes.
            message = "For disruptive tests please sign out and sign in again (last sign-in is over an hour old)."
        else:
            with RUN_LOCK:
                try:
                    local = RUN["job"] is not None and RUN["job"].status == "running"
                    run_id = f"{int(time.time())}-{scenario}"
                    if local or not STORE.take_lease(run_id, session["user"]):
                        holder = None if local else STORE.lease_holder()
                        message = "A test is already running" + (f" (started by {holder})" if holder else "") + "."
                    else:
                        audit("failover_start", scenario=scenario, restore=restore, pair=pair)
                        start_job(scenario, session["user"], client_ip(), restore, run_id, pair)
                        message = "Started. Progress appears below."
                except StoreError as exc:
                    print(json.dumps({"event": "store_error", "error": str(exc)}), flush=True)
                    message = "The run store is unavailable, so a test cannot be started safely. Try again later."
    meta = {"enabled": enabled, "operator": operator,
            "pairs": [{"key": k, "label": p.get("label", k), "region": p["region"]} for k, p in pairs().items()],
            "scenarios": {k: {"label": v[0], "typical": v[3], "restore": v[4], "phases": v[2]}
                          for k, v in fo.SCENARIOS.items()}}
    return page("""<div class=card><h2>Live topology</h2>
<p class=muted>Refreshed every few seconds from the firewalls' HA state and from AWS (where the public EIP
and the inspection routes point). Green = carries traffic.</p>
<svg id=topo class=diagram role=img aria-label="Firewall pair topology"></svg>{{ loader|safe }}<p id=topo-note class=muted></p></div>
<div class=card><h2>Run a test</h2>
{% if not meta.enabled %}<p class=err>Failover tests are not enabled in this deployment.</p>
{% elif not meta.operator %}<p class=err>Your account is not an operator, so these tests are disabled for you.</p>
{% else %}<form method=post id=run-form data-busy="Starting…"><input type=hidden name=csrf value="{{ csrf }}">
<p><b>Region / pair:</b> {% for p in meta.pairs %}<label class=scen-inline><input type=radio name=pair value="{{ p.key }}" {{ 'checked' if loop.first }}>
{{ p.label }} <span class=muted>({{ p.region }})</span></label> {% endfor %}</p>
<p>{% for key, item in meta.scenarios.items() %}{% if key != 'region' or meta.pairs|length > 1 %}<label class=scen><input type=radio name=scenario value="{{ key }}" {{ 'checked' if loop.first }}>
{{ item.label }} <span class=muted>(about {{ [item.typical // 60, 1]|max|int }} min)</span></label>{% endif %}{% endfor %}</p>
<p><label><input type=checkbox name=restore value=1 checked id=restore> After the test, fail back so the preferred
primary is active again (one more short switchover, measured too)</label></p>
<p><label>Type <code>FAILOVER</code> to confirm <input name=confirm autocomplete=off size=12></label>
<button>Start</button></p>
<p class=muted>Tests refuse to start unless one firewall is active and the other passive; configuration sync is
checked and repaired first. The region outage test stops both firewalls of the chosen region; the portal
should then be answered by the other region through Global Accelerator. While Region A is down the panel
login itself is unavailable (it binds to the DC through Region A's firewalls) — stay signed in; Recover and
Align do not ask for a fresh sign-in.</p></form>{% endif %}
{% if message %}<p><b>{{ message }}</b></p>{% endif %}</div>
<div class=card><h2>Current / last run</h2><div id=run>{{ wait|safe }}</div></div>
<div class=card><h2>History</h2><div id=history>{{ wait|safe }}</div></div>
<script type=application/json id=fo-data>{{ meta|tojson }}</script>
<script src="{{ url_for('static', filename='failover.js') }}"></script>""", meta=meta, message=message,
                loader=LOADER.format("Reading the HA state and AWS…"), wait=LOADER.format("Loading…"))


# ---- Frontier Virtual Patching demo (optional) ------------------------------------------------
FVP_LOG_WAIT = 300   # seconds to wait for the threat log entry (cloud verdict + log write)


def fvp_enabled():
    load_topology()
    f = CFG.get("fvp") or {}
    return bool(f.get("enabled") and f.get("target"))


def fvp_target():
    f = CFG["fvp"]
    return core.valid_ipv4(f["target"]), int(f.get("port", 80))


class FvpStore:
    """The uploaded capture and the demo runs, in the runs table under their own keys and in an
    "fvp" attribute (never "doc"), so the failover history (RunStore.recent) does not see them."""

    PCAP = "fvp-pcap"
    PREFIX = "fvp-run#"
    ATP = "fvp-atp#"

    def __init__(self, table):
        self.table = table
        self._mem = {}

    def _put(self, key, doc):
        if not self.table:
            self._mem[key] = doc
            return
        aws_client("dynamodb").put_item(TableName=self.table, Item={
            "id": {"S": key}, "started": {"N": str(doc.get("started", time.time()))},
            "updated": {"N": str(time.time())}, "fvp": {"S": json.dumps(doc)}})

    def put_pcap(self, doc):
        self._put(self.PCAP, doc)

    def get_pcap(self):
        if not self.table:
            return self._mem.get(self.PCAP)
        it = aws_client("dynamodb").get_item(TableName=self.table, Key={"id": {"S": self.PCAP}}).get("Item")
        return json.loads(it["fvp"]["S"]) if it and "fvp" in it else None

    def get_atp(self, rid):
        """A Threat Vault report fetched before (cached: the API has a daily quota)."""
        key = self.ATP + rid
        if not self.table:
            return self._mem.get(key)
        it = aws_client("dynamodb").get_item(TableName=self.table, Key={"id": {"S": key}}).get("Item")
        return json.loads(it["fvp"]["S"]) if it and "fvp" in it else None

    def put_atp(self, rid, doc):
        try:
            self._put(self.ATP + rid, doc)
        except Exception as exc:  # DynamoDB items stop at 400 KB; the report is still shown once
            print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)

    def put_run(self, doc):
        try:
            self._put(self.PREFIX + doc["id"], doc)
        except Exception as exc:  # never break a run because of the history
            print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)

    def runs(self, limit=10):
        if not self.table:
            docs = [v for k, v in self._mem.items() if k.startswith(self.PREFIX)]
        else:
            docs, kwargs = [], {"TableName": self.table, "FilterExpression": "begins_with(#i, :p)",
                                "ExpressionAttributeNames": {"#i": "id"},
                                "ExpressionAttributeValues": {":p": {"S": self.PREFIX}}}
            try:
                while True:
                    r = aws_client("dynamodb").scan(**kwargs)
                    for it in r.get("Items", []):
                        d = json.loads(it["fvp"]["S"])
                        if d.get("status") == "running" and time.time() - float(it["updated"]["N"]) > STORE.STALE:
                            d["status"] = "interrupted"
                        docs.append(d)
                    if "LastEvaluatedKey" not in r:
                        break
                    kwargs["ExclusiveStartKey"] = r["LastEvaluatedKey"]
            except Exception as exc:
                print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)
        return sorted(docs, key=lambda d: d["started"], reverse=True)[:limit]


FVP_STORE = FvpStore(CFG["runs_table"])
_tv_key = {"ts": 0.0, "key": "", "state": "not set"}


def threat_vault_key():
    """(key, state) for the Threat Vault API. The key lives only in the Secrets Manager secret
    named in the topology parameter (fvp.tv_secret, created empty by Terraform and filled with
    scripts/panel-threatvault-key.sh), re-read at most every 5 minutes."""
    sid = (CFG.get("fvp") or {}).get("tv_secret", "")
    if not sid:
        return "", "not configured"
    if time.time() - _tv_key["ts"] < 300:
        return _tv_key["key"], _tv_key["state"]
    key, state = "", "not set"
    try:
        key = (aws_client("secretsmanager").get_secret_value(SecretId=sid).get("SecretString") or "").strip()
        state = "set" if key else "not set"
    except Exception as exc:  # ResourceNotFound = created but no value yet
        state = "not set" if "ResourceNotFound" in type(exc).__name__ + str(exc) else "unreadable"
        if state == "unreadable":
            print(json.dumps({"event": "tv_key_error", "error": type(exc).__name__}), flush=True)
    _tv_key.update(ts=time.time(), key=key, state=state)
    return key, state


def fvp_entry(run_id, idx):
    """(run, log entry) of a stored demo run, or abort 404."""
    run = next((r for r in FVP_STORE.runs(50) if r.get("id") == run_id), None)
    logs = (run or {}).get("logs") or []
    if not 0 <= idx < len(logs):
        abort(404)
    return run, logs[idx]


_atp_pending = {}  # report id -> (time asked, answer): pending answers are reused for 2 s


def atp_report(entry, refresh=False, started=None):
    """{status, message, report, summary, quota, fetched, cached} for the entry's Cloud Report ID.
    status: ok | pending (Threat Vault has nothing yet: a fresh detection takes 1-2 minutes) |
    no-id | no-key | error. `started` (the run's start) adds "age" so the page can show it."""
    rid = tv.cloud_report_id(entry)
    age = int(time.time() - started) if started else None
    if not rid:
        return {"status": "no-id", "message": "This log entry has no Cloud Report ID."}
    if not refresh:
        try:
            hit = FVP_STORE.get_atp(rid)
        except Exception:
            hit = None
        if hit and hit.get("report"):
            return {**hit, "status": "ok", "cached": True, "summary": tv.summarize(hit["report"])}
    seen = _atp_pending.get(rid)
    if not refresh and seen and time.time() - seen[0] < 2:   # several tabs polling the same report
        return {**seen[1], "age": age}
    key, state = threat_vault_key()
    if not key:
        return {"status": "no-key", "report_id": rid,
                "message": f"Threat Vault API key {state}: scripts/panel-threatvault-key.sh puts it in the panel's secret."}
    try:
        report, quota = tv.fetch_report(key, rid, requests)
    except tv.TVError as exc:
        return {"status": "error", "report_id": rid, "message": str(exc)}
    if not report:
        out = {"status": "pending", "report_id": rid, "quota": quota,
               "message": "Threat Vault is still generating the report (usually 1-2 minutes after the detection)."}
        _atp_pending[rid] = (time.time(), out)
        return {**out, "age": age}
    _atp_pending.pop(rid, None)
    doc = {"report_id": rid, "report": report, "fetched": time.time(), "quota": quota, "started": time.time()}
    FVP_STORE.put_atp(rid, doc)
    return {**doc, "status": "ok", "cached": False, "summary": tv.summarize(report)}
FVP = {"job": None}


def home_units():
    """Units of this region's pair (the demo traffic crosses this region's firewalls)."""
    us = {n: u for n, u in units().items() if u.get("region") == CFG["region"]}
    return us or units()


# What FVP needs, how each requirement is deployed, and how to judge a unit's answer. Read live
# from every unit of this region's pair; nothing here is assumed.
FVP_REQS = [
    ("PAN-OS", f"{fv.MIN_SW} or later", "scripts/scm-upgrade.sh",
     lambda u: (u["sw"], fv.at_least(u["sw"], fv.MIN_SW))),
    ("Content (apps + threats)", f"{fv.MIN_CONTENT} or later", "SCM dynamic updates; scm-gp-local.sh content",
     lambda u: (u["content"], fv.at_least(u["content"], fv.MIN_CONTENT))),
    ("Licence", "Advanced Threat Prevention Plus", "CSP: deployment profile (VM Flex credits), then request license fetch",
     lambda u: (u["lic"], u["atp_plus"])),
    ("Device certificate", "Valid", "registration PIN at bootstrap",
     lambda u: (u["devcert"], u["devcert"].lower() == "valid" if u["devcert"] != "unknown" else None)),
    ("Advanced Forwarding", "enabled, active data-plane connections",
     "per unit: scm-gp-local.sh forwarding (clears the local override, PANW known issue PAN-331498)",
     lambda u: _af(u)),
    ("PAE discovery", "Completed (HTTP 200)", "follows Advanced Forwarding; rule pae-advanced-forwarding",
     lambda u: (u["disc"], None if u["disc"] == "unknown" else u["disc"].startswith("Completed (HTTP 200"))),
    ("Legacy cloud client (WifUpload)", "disabled (Advanced Forwarding mode)", "follows Advanced Forwarding",
     lambda u: (u["legacy"], None if u["legacy"] == "unknown" else u["legacy"].startswith("disabled"))),
    (f"Rule {fv.PAE_RULE}", "pushed", "code: fvp_enabled (phase2-scm-config/fvp.tf)",
     lambda u: _pol(u, lambda p: ("pushed" if p["pae_rule"] else "missing", p["pae_rule"]))),
    (f"Rule {fv.DEMO_RULE}", "pushed, with a profile group", "code: fvp_enabled + threat_prevention",
     lambda u: _pol(u, lambda p: (p["group"] or ("no group" if p["demo_rule"] else "missing"), bool(p["group"])))),
    ("Vulnerability Protection profile", "a clone of best-practice", "code: threat_vulnerability_profile",
     lambda u: _pol(u, lambda p: (p["profile"] or "-", bool(p["profile"]) and p["profile"] != "best-practice"))),
    ("FVP in that profile", "enabled (reset-both recommended)",
     "SCM UI: profile > Frontier Virtual Patching tab (the tab needs ATP Plus on the units)",
     lambda u: _pol(u, lambda p: (p["fvp"] or "-", p["fvp"].startswith("enabled")))),
]


def _af(u):
    """Enabled with ACTIVE connections is green. A passive unit has 0: the connections follow the
    active role (forced failover, 2026-12-05), so it is a note, neither green nor counted as missing."""
    if u["af"] != "enabled":
        return u["af"], None if u["af"] == "unknown" else False
    text = f"enabled, {u['af_conns']} active"
    if u["af_conns"] > 0:
        return text, True
    if (u.get("state") or "").startswith("passive"):
        return text + " (passive unit)", "note"
    return text, False


def _pol(u, fn):
    return fn(u["policy"]) if u.get("policy") else ("unknown", None)


def _probe(ip, cmd, parse, default="unknown", timeout=15):
    """One read-only check; a command the panel-ro role may not run shows as unknown."""
    try:
        return parse(fw_op(ip, cmd, timeout=timeout))
    except Exception:
        return default


def _unit_readiness(name, u):
    ip = u["ip"]
    row = {"unit": name, "ip": ip}
    try:
        v = fv.parse_versions(fw_op(ip, core.INFO_CMD, timeout=8))
        row.update(sw=v["sw-version"], content=v["app-version"],
                   state=core.parse_ha(fw_op(ip, core.HA_CMD, timeout=8)).get("state"))
    except Exception as exc:
        return {**row, "error": safe_error(exc)}
    row["atp_plus"], row["lic"] = _probe(ip, fv.LICENSE_CMD, fv.license_summary, (None, "unknown"))
    row["devcert"] = _probe(ip, fv.DEVCERT_CMD, fv.devcert_status)
    row["af"], row["af_conns"] = _probe(ip, fv.FORWARDING_CMD, fv.forwarding_info, ("unknown", 0))
    row["disc"] = _probe(ip, fv.DISCOVERY_CMD, fv.discovery_status)
    row["legacy"] = _probe(ip, fv.SECCLIENT_CMD, fv.legacy_client)
    row["policy"] = _probe(ip, fv.PUSHED_CMD, fv.policy_info, None, timeout=30)
    return row


def _build_readiness():
    """{units, reqs}: every requirement x every unit of this region's pair (FVP_READY keeps it a minute)."""
    us = sorted(home_units().items())
    out = swr.parallel(lambda nu: _unit_readiness(*nu), us, timeout=90)
    units = [r or {"unit": n, "ip": u["ip"], "error": "no answer in time"} for r, (n, u) in zip(out, us)]
    reqs = []
    for label, need, how, judge in FVP_REQS:
        cells = []
        for r in units:
            text, ok = ("-", None) if r.get("error") else judge(r)
            cls = "muted" if ok == "note" else "ok" if ok else ("" if ok is None else "err")
            cells.append({"text": text, "cls": cls})
        reqs.append({"label": label, "need": need, "how": how, "cells": cells})
    missing = sum(c["cls"] not in ("ok", "muted") for q in reqs for c in q["cells"])
    # The page needs only these unit fields (the raw answers stay on the server).
    return {"units": [{k: r[k] for k in ("unit", "ip", "state", "error") if r.get(k)} for r in units],
            "reqs": reqs, "missing": missing, "ready": missing == 0 and bool(units)}


FVP_READY = swr.Snapshot(_build_readiness, max_age=60, name="fvp")


@app.get("/fvp/readiness")
def fvp_readiness_json():
    if not logged_in():
        abort(401)
    if not fvp_enabled():
        abort(404)
    return jsonify(FVP_READY.doc())


def fvp_send(host, port, payload):
    """Send the capture's client bytes over a real TCP session (fvp_core.send_payload)."""
    return fv.send_payload(host, port, payload)


def fvp_logs(ip, query):
    """Run one threat-log query on a firewall and wait for it; returns the entries."""
    text = fw_call(ip, {"type": "log", "log-type": "threat", "nlogs": "50", "dir": "backward", "query": query}, timeout=20)
    err = core.api_error(text)
    if err:
        raise core.ValidationError(err)
    job = fv.parse_log_job(text)
    for _ in range(20):
        done, rows = fv.parse_log_entries(fw_call(ip, {"type": "log", "action": "get", "job-id": job}, timeout=20))
        if done:
            return rows
        time.sleep(2)
    raise core.ValidationError("the threat-log query did not finish")


def fvp_run(run_id, user, pcap):
    host, port = fvp_target()
    doc = {"id": run_id, "started": time.time(), "user": user, "status": "running", "steps": [],
           "target": f"{host}:{port}", "threat_id": pcap.get("threat_id", ""), "pcap": pcap.get("name", ""),
           "send": None, "logs": [], "firewall": None}
    FVP["job"] = doc

    def step(msg, ok=None):
        doc["steps"].append({"t": round(time.time() - doc["started"], 1), "msg": msg, "ok": ok})
        FVP_STORE.put_run(doc)

    try:
        ip = active_ip()
        if not ip:
            raise core.ValidationError("no firewall configured")
        doc["firewall"] = ip
        step(f"active firewall of this region: {ip}")
        # Log times are in the firewall's own zone; start the window a minute before "now" there.
        since = fv.shift_clock(fv.parse_clock(fw_op(ip, fv.CLOCK_CMD, timeout=8)), -60)
        step(f"threat log window starts at {since} (firewall time)")
        payload = base64.b64decode(pcap["payload_b64"])
        doc["send"] = fvp_send(host, port, payload)
        step(f"sent {len(payload)} bytes to {host}:{port}: {fv.classify_send(doc['send'])}",
             ok=doc["send"]["kind"] != "connect_failed")
        if doc["send"]["kind"] == "connect_failed":
            raise core.ValidationError("the demo session never reached the server: check the route "
                                       "(panel_fvp_demo), the firewall rule (fvp_enabled) and the server")
        query = fv.threat_log_query(host, since, doc["threat_id"])
        deadline, waited = time.time() + FVP_LOG_WAIT, 0
        while True:
            STORE.renew_lease(run_id)
            rows = fvp_logs(ip, query)
            if rows:
                doc["logs"] = rows[:20]
                step(f"{len(rows)} threat log entr{'y' if len(rows) == 1 else 'ies'} for this session", ok=True)
                break
            if time.time() >= deadline:
                step(f"no threat log entry after {FVP_LOG_WAIT} s (FVP not enabled on the profile, "
                     "Advanced Forwarding off, or no ATP Plus licence)", ok=False)
                break
            waited += 15
            if waited % 60 == 0:
                step(f"no entry yet ({waited} s)")
            time.sleep(15)
        doc["status"] = "done"
    except Exception as exc:
        doc["status"] = "failed"
        step("error: " + safe_error(exc), ok=False)
    finally:
        doc["finished"] = time.time()
        FVP_STORE.put_run(doc)
        STORE.release_lease(run_id)
        print(json.dumps({"event": "fvp_finished", "user": user, "status": doc["status"],
                          "send": (doc["send"] or {}).get("kind"), "logs": len(doc["logs"])}), flush=True)


@app.get("/fvp/status")
def fvp_status():
    if not logged_in():
        abort(401)
    job = FVP["job"]
    runs = FVP_STORE.runs(10)
    if job is not None and job["status"] == "running":
        runs = [job] + [r for r in runs if r["id"] != job["id"]]
    return jsonify({"runs": runs})


@app.get("/fvp/report/<run_id>/<int:idx>.pdf")
def fvp_report_pdf(run_id, idx):
    """PDF of one threat-log entry of one stored demo run (fvp_report, reportlab)."""
    if not logged_in():
        abort(401)
    run, entry = fvp_entry(run_id, idx)
    atp = atp_report(entry)
    import fvp_report  # reportlab is only needed here
    pdf = fvp_report.build_pdf(run, entry, f"{session['user']} ({session.get('role', '')})", atp=atp, logo=BRAND)
    audit("fvp_report", run=run_id, entry=idx, atp=atp["status"])
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{_fname(run_id, entry, idx, "pdf")}"', "Cache-Control": "no-store"})


def _fname(run_id, entry, idx, ext, kind="event"):
    safe = "".join(c for c in f"{run_id}-{entry.get('sessionid') or idx}" if c.isalnum() or c == "-")[:60]
    return f"fvp-{kind}-{safe}.{ext}"


@app.get("/fvp/atp/<run_id>/<int:idx>")
def fvp_atp(run_id, idx):
    """The Threat Vault cloud report of one entry, normalised (cached after the first success).
    ?refresh=1 asks Threat Vault again (operators only: it spends the organisation's quota)."""
    if not logged_in():
        abort(401)
    run, entry = fvp_entry(run_id, idx)
    refresh = request.args.get("refresh") == "1" and session.get("role") == "operator"
    out = atp_report(entry, refresh=refresh, started=run.get("started"))
    if out["status"] == "ok" and not out.get("cached"):
        audit("fvp_atp_fetch", run=run_id, entry=idx)
    return jsonify({k: out.get(k) for k in ("status", "message", "report_id", "summary", "quota", "fetched", "cached", "age")})


@app.get("/fvp/atp/<run_id>/<int:idx>.json")
def fvp_atp_json(run_id, idx):
    """The raw Threat Vault report as a file (only once it was fetched)."""
    if not logged_in():
        abort(401)
    _, entry = fvp_entry(run_id, idx)
    out = atp_report(entry)
    if out["status"] != "ok":
        abort(404)
    body = json.dumps(out["report"], indent=2, sort_keys=True)
    return Response(body, mimetype="application/json", headers={
        "Content-Disposition": f'attachment; filename="{_fname(run_id, entry, idx, "json", "atp-report")}"',
        "Cache-Control": "no-store"})


@app.get("/fvp/atp/<run_id>/<int:idx>.pdf")
def fvp_atp_pdf(run_id, idx):
    """The Threat Vault cloud analysis report as a PDF of its own (only once it was fetched)."""
    if not logged_in():
        abort(401)
    run, entry = fvp_entry(run_id, idx)
    out = atp_report(entry)
    if out["status"] != "ok":
        return Response(out.get("message") or "The cloud report has not been fetched yet.", status=404, mimetype="text/plain")
    import fvp_report  # reportlab is only needed here
    pdf = fvp_report.build_atp_pdf(run, entry, out, f"{session['user']} ({session.get('role', '')})", logo=BRAND)
    audit("fvp_atp_report", run=run_id, entry=idx)
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{_fname(run_id, entry, idx, "pdf", "atp-report")}"',
        "Cache-Control": "no-store"})


@app.get("/fvp/atp/<run_id>/<int:idx>.pcap")
def fvp_atp_pcap(run_id, idx):
    """The packet capture Threat Vault keeps for the report. Operators only: it carries the
    exploit traffic itself."""
    if not logged_in():
        abort(401)
    if session.get("role") != "operator":
        audit("fvp_denied", action="atp_pcap")
        abort(403)
    _, entry = fvp_entry(run_id, idx)
    rid = tv.cloud_report_id(entry)
    key, _ = threat_vault_key()
    if not rid or not key:
        return Response("No Cloud Report ID or no Threat Vault API key.", status=404, mimetype="text/plain")
    try:
        data, _ = tv.fetch_pcap(key, rid, requests)
    except tv.TVError as exc:
        return Response(str(exc), status=502, mimetype="text/plain")
    if not data:
        return Response("Threat Vault keeps no sample capture for this report.", status=404, mimetype="text/plain")
    audit("fvp_atp_pcap", run=run_id, entry=idx, size=len(data))
    return Response(data, mimetype="application/vnd.tcpdump.pcap", headers={
        "Content-Disposition": f'attachment; filename="{_fname(run_id, entry, idx, "pcap", "atp-sample")}"',
        "Cache-Control": "no-store"})


@app.route("/fvp", methods=["GET", "POST"])
def fvp():
    gate = need_login()
    if gate:
        return gate
    if not fvp_enabled():
        abort(404)
    operator = session.get("role") == "operator"
    message = None
    if request.method == "POST":
        check_csrf()
        action = request.form.get("action", "")
        if not operator:
            audit("fvp_denied", action=action)
            abort(403)
        if action == "upload":
            f = request.files.get("pcap")
            try:
                data = f.read(fv.MAX_PCAP + 1) if f else b""
                parsed = fv.client_payload(data)
                tid = fv.valid_threat_id(request.form.get("threat_id", ""))
                pdoc = {"name": fv.safe_filename(f.filename),
                        "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                        "payload_b64": base64.b64encode(parsed["payload"]).decode(),
                        "payload_len": len(parsed["payload"]), "server_port": parsed["server_port"],
                        "orig_client": parsed["client"], "orig_server": parsed["server"],
                        "packets": parsed["packets"], "threat_id": tid, "by": session["user"],
                        "started": time.time()}
                FVP_STORE.put_pcap(pdoc)
                audit("fvp_pcap_upload", sha256=pdoc["sha256"], size=pdoc["size"], payload=pdoc["payload_len"])
                message = f"Capture stored: {pdoc['payload_len']} bytes of client data will be sent."
            except (fv.PcapError, ValueError, core.ValidationError) as exc:
                message = f"Capture not usable: {exc}"
            except Exception as exc:
                print(json.dumps({"event": "store_error", "error": str(exc)[:200]}), flush=True)
                message = "The capture could not be stored."
        elif action == "run":
            try:
                pcap = FVP_STORE.get_pcap()
            except Exception:
                pcap = None
            if not pcap:
                message = "Upload a demo capture first."
            else:
                with RUN_LOCK:
                    try:
                        busy = (RUN["job"] is not None and RUN["job"].status == "running") or \
                               (FVP["job"] is not None and FVP["job"]["status"] == "running")
                        run_id = f"{int(time.time())}-fvp"
                        if busy or not STORE.take_lease(run_id, session["user"]):
                            message = "A test is already running."
                        else:
                            audit("fvp_start", sha256=pcap.get("sha256"), threat_id=pcap.get("threat_id"))
                            threading.Thread(target=fvp_run, args=(run_id, session["user"], pcap), daemon=True).start()
                            message = "Started. Progress appears below."
                    except StoreError:
                        message = "The run store is unavailable, so a test cannot be started safely."
    try:
        pcap = FVP_STORE.get_pcap()
    except Exception:
        pcap = None
    host, port = fvp_target()
    meta = {"operator": operator, "target": f"{host}:{port}", "tv": threat_vault_key()[1]}
    FVP_READY.refresh_async()
    return page("""<div class=card id=fvp-ready-card><div class=row><h2>Frontier Virtual Patching: what is required, loaded and deployed</h2>
<span class="muted updated" id=fvp-updated></span></div>
<div id=fvp-ready data-src="{{ url_for('fvp_readiness_json') }}" data-every=60>{{ loader|safe }}</div>
<p class=muted>Columns per unit = what the firewall reports right now (read-only commands, refreshed every minute).
The FVP row reads the Vulnerability Protection profile as SCM pushed it to the unit. Outbound HTTPS to
cds.fvp.tpcloud.paloaltonetworks.com and storage.googleapis.com is needed once FVP is on.</p></div>
<div class=card><h2>Demo capture</h2>
{% if pcap %}<p>Stored: <code>{{ pcap.name }}</code>, {{ pcap.size }} bytes, sha256 <code>{{ pcap.sha256[:16] }}</code>…,
{{ pcap.packets }} packets; client data {{ pcap.payload_len }} bytes (originally {{ pcap.orig_client }} → {{ pcap.orig_server }});
expected threat id: {{ pcap.threat_id or 'any' }}; uploaded by {{ pcap.by }}.</p>{% else %}<p class=muted>No capture uploaded yet.</p>{% endif %}
{% if meta.operator %}<form method=post enctype=multipart/form-data data-busy="Uploading…"><input type=hidden name=csrf value="{{ csrf }}">
<label>Capture (.pcap / .pcapng, from your Palo Alto Networks contact) <input type=file name=pcap accept=".pcap,.pcapng,.cap" required></label><br>
<label>Expected threat id (optional) <input name=threat_id size=10 inputmode=numeric></label>
<button name=action value=upload>Upload</button></form>{% endif %}</div>
<div class=card><h2>Run the demo</h2>
<p>The panel sends the capture's client data over a <b>real TCP session</b> to <code>{{ meta.target }}</code>.
The session crosses this region's firewalls (rule <code>panel-fvp-demo</code>), then the panel reads the active unit's
threat log for that destination.</p>
{% if meta.operator %}<form method=post data-busy="Starting…"><input type=hidden name=csrf value="{{ csrf }}"><button name=action value=run>Send the demo session</button></form>
{% else %}<p class=err>Your account is not an operator, so the demo cannot be started.</p>{% endif %}
{% if message %}<p><b>{{ message }}</b></p>{% endif %}</div>
<div class=card><h2>Runs</h2>
<p class=muted>Cloud analysis reports come from the Threat Vault API (the firewall only logs the Cloud Report ID):
API key {{ meta.tv }}.{% if meta.tv != 'set' %} Put the organisation's Threat Vault key in the panel's secret with
<code>scripts/panel-threatvault-key.sh</code>.{% endif %}</p>
<div id=fvp-runs>{{ wait|safe }}</div></div>
<script type=application/json id=fvp-ready-data>{{ ready|tojson }}</script>
<script type=application/json id=fvp-data>{{ meta|tojson }}</script>
<script src="{{ url_for('static', filename='fvp.js') }}"></script>""", ready=snapshot_json(FVP_READY), pcap=pcap, meta=meta, message=message,
                loader=LOADER.format("Reading the requirements from the firewalls…"), wait=LOADER.format("Loading…"))


# ---- Web shell (optional) -------------------------------------------------------------------
try:
    from flask_sock import Sock
    SOCK = Sock(app)
except ImportError:  # the unit tests may run without it
    SOCK = None
SHELL_SLOTS = sh.Slots()
_shell_targets = {"ts": 0.0, "list": []}
VENDOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "vendor")


def shell_enabled():
    load_topology()
    return bool((CFG["shell"] or {}).get("tag"))


def shell_visible():
    # Shown to every signed-in user once the feature is on: the page itself says what is missing
    # (group membership is read at sign-in, so a session older than the membership lacks it).
    return shell_enabled() and logged_in()


def shell_fresh():
    return time.time() - session.get("login_at", 0) <= SHELL_FRESH_LOGIN


_shell_lock = threading.Lock()


def shell_targets(force=False):
    """Hosts a shell may be opened on (tag PanelShell=<prefix>, running), cached 30 s; an older
    list is served at once while a background read refreshes it (force: always read now)."""
    if not force and time.time() - _shell_targets["ts"] < 30:
        return _shell_targets["list"]
    if not force and _shell_targets["ts"]:
        if _shell_lock.acquire(blocking=False):
            threading.Thread(target=_read_shell_targets, args=(True,), daemon=True).start()
        return _shell_targets["list"]
    with _shell_lock:
        return _read_shell_targets()


def _read_shell_targets(release=False):
    tag = (CFG["shell"] or {}).get("tag", "")
    try:
        pages = ec2_client().get_paginator("describe_instances").paginate(Filters=[
            {"Name": "tag:PanelShell", "Values": [tag]}, {"Name": "instance-state-name", "Values": ["running"]}])
        found = sh.targets_from([r for p in pages for r in p.get("Reservations", [])], "PanelShell", tag)
        _shell_targets.update(ts=time.time(), list=found)
    except Exception as exc:
        print(json.dumps({"event": "shell_targets_error", "error": f"{type(exc).__name__}: {exc}"[:200]}), flush=True)
    finally:
        if release:
            _shell_lock.release()
    return _shell_targets["list"]


def _shell_gate():
    """None when the user may use the shell page, else the response to return."""
    gate = need_login()
    if gate:
        return gate
    if not shell_enabled():
        abort(404)
    if not session.get("shell"):
        audit("shell_denied", reason="not in shell group")
        return page("""<div class=card><h2>Shell</h2>
<p class=err><b>Your sign-in does not carry the web shell permission.</b></p>
<p>The terminal is for members of the AD group <code>{{ group }}</code>. Membership is read when you sign in,
so if you were added after your last sign-in, <a href="{{ url_for('logout') }}">sign out</a> and sign in again.
To add an account: <code>PANEL_SHELL_USERS=&lt;account&gt; bash scripts/panel-setup.sh ad</code>.</p></div>""",
                    group=CFG["shell_group"]), 403
    return None


def _shell_meta(target=""):
    return {"fresh": shell_fresh(), "assets": os.path.isfile(os.path.join(VENDOR, "xterm.js")) and SOCK is not None,
            "targets": shell_targets(), "fresh_minutes": SHELL_FRESH_LOGIN // 60, "target": target,
            "idle_minutes": sh.IDLE_LIMIT // 60, "max_hours": sh.MAX_SESSION // 3600}


# Terminal card + its toolbar (shared by the Shell page and the stand-alone terminal tab).
SHELL_TERM = """<div class="card shell-card" id=shell-card {{ 'hidden' if not meta.target }}>
<div class=term-bar><b id=shell-title>Terminal</b><span id=shell-state class=pill>idle</span>
<span class=term-tools>
<label class=mini-l>Theme <select id=term-theme></select></label>
<label class=mini-l>Font <select id=term-font></select></label>
<button type=button class="ghost mini" id=term-max title="Fill the browser window">Maximize</button>
<button type=button class="ghost mini" id=term-tab title="Open this host in a new browser tab">New tab</button>
<button type=button class="primary mini" id=shell-conn>Connect</button></span></div>
<div id=term></div></div>
<link rel=stylesheet href="{{ url_for('static', filename='vendor/xterm.css') }}">
<script src="{{ url_for('static', filename='vendor/xterm.js') }}"></script>
<script src="{{ url_for('static', filename='vendor/addon-fit.js') }}"></script>
<script type=application/json id=shell-data>{{ meta|tojson }}</script>
<script src="{{ url_for('static', filename='shell.js') }}"></script>"""


@app.get("/shell")
def shell():
    gate = _shell_gate()
    if gate:
        return gate
    web = [dict(site=k, **v) for k, v in sorted((CFG["web"] or {}).items()) if isinstance(v, dict)]
    meta = _shell_meta()
    audit("view_shell")
    return page("""<div class=card><h2>Shell</h2>
<p>Click a host in the diagram for an interactive terminal through AWS Systems Manager Session Manager: no SSH,
a <code>bash</code> login shell as <code>ssm-user</code>, which may use <code>sudo</code> (<code>sudo -i</code>,
<code>sudo apt install</code> / <code>sudo dnf install</code>, <code>sudo journalctl -f</code>). Every session and every
line you type is written to the audit log. A session ends after {{ meta.idle_minutes }} minutes without input or after
{{ meta.max_hours }} hours.</p>
{% if not meta.fresh %}<p class=err><b>Sign out and sign in again to open a shell</b> (needs a sign-in within the last
{{ meta.fresh_minutes }} minutes).</p>{% endif %}
{% if not meta.assets %}<p class=err>The terminal components are not installed on this panel host (see the bootstrap log).</p>{% endif %}
<div id=shell-map class=shell-map role=group aria-label="Hosts reachable through the web shell"></div>
<details class=host-list><summary>All hosts as a list</summary><div class=shell-targets id=shell-targets>{% for t in meta.targets %}
<button type=button class="ghost target" data-id="{{ t.id }}" {{ 'disabled' if not (meta.fresh and meta.assets) }}>
<b>{{ t.name }}</b><span class=muted>{{ t.role or 'host' }} · {{ t.ip }} · {{ t.az }}</span></button>
{% else %}<p class=muted>No host carries the PanelShell tag of this deployment.</p>{% endfor %}</div></details></div>
""" + SHELL_TERM + """
{% if web %}<div class=card><h2>Web targets</h2>
<p class=muted>Published through the firewalls (HTTPS decrypted there, real client addresses in every log).
Generated passwords: open the host and run <code>sudo cat /root/web-credentials</code>.</p>
<table><tr><th>Site</th><th>Stack</th><th>Sign-in</th></tr>{% for w in web %}
<tr><td><a href="{{ w.url }}" target=_blank rel=noopener>{{ w.url }}</a></td><td>{{ w.what }}</td><td>{{ w.login }}</td></tr>
{% endfor %}</table></div>{% endif %}""", meta=meta, web=web)


@app.get("/shell/t/<target>")
def shell_tab(target):
    """One host's terminal alone in a browser tab (the Shell page's "New tab")."""
    gate = _shell_gate()
    if gate:
        return gate
    try:
        target = sh.valid_instance_id(target)
    except ValueError:
        abort(404)
    meta = _shell_meta(target)
    host = next((t for t in meta["targets"] if t["id"] == target), None)
    if host is None:
        abort(404)
    audit("view_shell_tab", target=target)
    from flask import render_template_string as rts
    return rts("""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>{{ host.name }} · Shell</title><link rel=stylesheet href="{{ url_for('static', filename='panel.css') }}">
<body class=term-only>
{% if not meta.fresh %}<p class=err>Sign out and sign in again to open a shell (needs a sign-in within the last {{ meta.fresh_minutes }} minutes).</p>{% endif %}
""" + SHELL_TERM, meta=meta, host=host)


def shell_ws(ws):
    """WebSocket: bridge a Session Manager session on one tagged host to the browser."""
    def bye(text):
        try:
            ws.send(f"\r\n\x1b[33m[{text}]\x1b[0m\r\n")
        except Exception:
            pass
    if not logged_in() or not shell_enabled() or not session.get("shell"):
        audit("shell_denied", reason="not allowed")
        return bye("not allowed")
    if not sh.origin_ok(request.headers.get("Origin", ""), request.host):
        audit("shell_denied", reason="origin")
        return bye("not allowed")
    if not shell_fresh():
        return bye(f"sign in again: a shell needs a sign-in within the last {SHELL_FRESH_LOGIN // 60} minutes")
    try:
        target = sh.valid_instance_id(request.args.get("target", ""))
    except ValueError:
        return bye("unknown host")
    host = next((t for t in shell_targets(force=True) if t["id"] == target), None)
    if host is None:
        audit("shell_denied", reason="target not tagged", target=target)
        return bye("unknown host")
    user = session["user"]
    if not SHELL_SLOTS.take(user):
        return bye(f"too many shells open (at most {sh.PER_USER} per user, {sh.TOTAL} per panel host)")
    audit("shell_start", target=target, name=host["name"])
    env = {**os.environ, "TERM": "xterm-256color", "HOME": os.environ.get("PANEL_HOME", "/var/lib/panel"),
           "AWS_DEFAULT_REGION": CFG["region"]}
    for k in [k for k in env if k.startswith("PANEL_")]:
        env.pop(k)   # the panel's own secrets (firewall password, session key) stay out of the child
    started = time.time()
    try:
        why = sh.bridge(ws, sh.ssm_command(target, CFG["region"], (CFG["shell"] or {}).get("document", "")), env,
                        lambda text, edited: audit("shell_input", target=target, line=text, edited=edited))
    finally:
        SHELL_SLOTS.give(user)
    audit("shell_end", target=target, reason=why, seconds=int(time.time() - started))
    bye(f"session ended: {why}")


if SOCK is not None:
    SOCK.route("/shell/ws")(shell_ws)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8080)
