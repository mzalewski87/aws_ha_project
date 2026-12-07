"""Web shell: an interactive terminal in the browser to the lab's own hosts (panel hosts, web1-web4).

Every session is an AWS Systems Manager Session Manager session (`aws ssm start-session`) run in
a pseudo-terminal on the panel host and bridged to the browser over a WebSocket (xterm.js). So the
panel host that happens to serve the WebSocket can open a shell on ANY tagged host, itself
included, and nothing listens on SSH. Session Manager runs the shell as `ssm-user`, which may use
sudo. The host role may start sessions only on instances tagged PanelShell=<prefix> (IAM), and
the panel itself lists only those instances.

Access is the panel's business (app.py): members of the AD group PANEL_SHELL_GROUP, with a recent
sign-in. Every session start/end and every line typed is written to the audit log.
"""
import codecs
import json
import os
import re
import signal
import struct
import threading
import time

MAX_SESSION = 2 * 3600     # hard limit of one session
IDLE_LIMIT = 15 * 60       # no keystroke for this long ends the session
PER_USER = 2               # concurrent sessions per user
TOTAL = 4                  # concurrent sessions per panel host (each holds a gunicorn thread)
INSTANCE_ID = re.compile(r"i-[0-9a-f]{8,17}")


def valid_instance_id(value):
    v = (value or "").strip()
    if not INSTANCE_ID.fullmatch(v):
        raise ValueError("not an instance id")
    return v


def targets_from(reservations, tag_key, tag_value):
    """Running instances carrying tag_key=tag_value, from an ec2 describe_instances answer, as
    [{id, name, ip, az}] sorted by name. The tag is checked again here, not only in the filter."""
    out = []
    for res in reservations or []:
        for inst in res.get("Instances") or []:
            tags = {t.get("Key"): t.get("Value") for t in inst.get("Tags") or []}
            if tags.get(tag_key) != tag_value or (inst.get("State") or {}).get("Name") != "running":
                continue
            out.append({"id": inst.get("InstanceId", ""), "name": tags.get("Name") or inst.get("InstanceId", ""),
                        "ip": inst.get("PrivateIpAddress", ""),
                        "az": (inst.get("Placement") or {}).get("AvailabilityZone", ""),
                        "role": tags.get("PanelShellRole", "")})
    return sorted(out, key=lambda t: (t["name"], t["id"]))


def origin_ok(origin, host):
    """WebSocket requests carry Origin; only the panel's own https origin may open a shell (the
    browser sends the session cookie with any cross-site WebSocket, SameSite aside)."""
    return bool(origin) and bool(host) and origin == f"https://{host}"


def parse_message(raw):
    """Browser -> server message: {"t": "i", "d": text} input, {"t": "r", "c": cols, "r": rows}
    resize, {"t": "p"} keep-alive. Anything else -> None."""
    try:
        m = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(m, dict):
        return None
    if m.get("t") == "i" and isinstance(m.get("d"), str) and len(m["d"]) <= 65536:
        return ("input", m["d"])
    if m.get("t") == "r":
        try:
            c, r = int(m.get("c")), int(m.get("r"))
        except (TypeError, ValueError):
            return None
        if 10 <= c <= 500 and 3 <= r <= 300:
            return ("resize", (c, r))
        return None
    if m.get("t") == "p":
        return ("ping", None)
    return None


class LineAudit:
    """Turns keystrokes into the lines a user typed, for the audit log: printable characters are
    collected, Backspace removes one, Enter ends a line. Escape sequences (arrows, history, tab
    completion) cannot be replayed faithfully, so a line where they were used is marked."""

    def __init__(self, limit=500):
        self.buf, self.edited, self.limit, self._esc = [], False, limit, 0

    def feed(self, text):
        lines = []
        for ch in text:
            if self._esc:
                # ESC [ ... final byte (0x40-0x7e), or ESC + one character
                if self._esc == 1:
                    self._esc = 2 if ch in "[O" else 0
                elif "@" <= ch <= "~":
                    self._esc = 0
                continue
            if ch == "\x1b":
                self._esc, self.edited = 1, True
            elif ch in "\r\n":
                if self.buf or self.edited:
                    lines.append(("".join(self.buf)[:self.limit], self.edited))
                self.buf, self.edited = [], False
            elif ch in "\x7f\x08":
                if self.buf:
                    self.buf.pop()
            elif ch == "\t":
                self.edited = True
            elif ch == "\x03":
                self.buf, self.edited = [], False       # Ctrl-C drops the line
            elif ch >= " ":
                if len(self.buf) < self.limit:
                    self.buf.append(ch)
        return lines


class Slots:
    """Concurrent sessions per user and per host."""

    def __init__(self, per_user=PER_USER, total=TOTAL):
        self.per_user, self.total, self.lock, self.by_user = per_user, total, threading.Lock(), {}

    def take(self, user):
        with self.lock:
            if sum(self.by_user.values()) >= self.total or self.by_user.get(user, 0) >= self.per_user:
                return False
            self.by_user[user] = self.by_user.get(user, 0) + 1
            return True

    def give(self, user):
        with self.lock:
            n = self.by_user.get(user, 0) - 1
            if n > 0:
                self.by_user[user] = n
            else:
                self.by_user.pop(user, None)


def _stop(pid):
    """SIGHUP (what a closed terminal sends; the plugin ends the remote session), then SIGKILL."""
    for sig in (signal.SIGHUP, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except OSError:
            pass
        for _ in range(20):
            try:
                if os.waitpid(pid, os.WNOHANG)[0]:
                    return
            except ChildProcessError:
                return
            time.sleep(0.1)


def ssm_command(instance_id, region, document=""):
    """The session document (topology shell.document) starts bash; without one, AWS's default (sh)."""
    cmd = ["aws", "ssm", "start-session", "--target", instance_id, "--region", region]
    return cmd + (["--document-name", document] if document else [])


def bridge(ws, argv, env, on_line, clock=time.monotonic, max_session=MAX_SESSION, idle_limit=IDLE_LIMIT):
    """Run argv in a pseudo-terminal and relay it to the WebSocket until either side ends.
    on_line(text, edited) is called for every line typed. Returns the reason the session ended."""
    import fcntl
    import pty
    import termios

    pid, fd = pty.fork()
    if pid == 0:  # child
        try:
            os.execvpe(argv[0], argv, env)
        finally:
            os._exit(127)
    done = threading.Event()
    reason = {"why": "closed"}

    def reader():
        dec = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while not done.is_set():
                try:
                    data = os.read(fd, 8192)
                except OSError:
                    break
                if not data:
                    break
                text = dec.decode(data)
                if text:
                    ws.send(text)
        except Exception:
            pass
        finally:
            if not done.is_set():
                reason["why"] = "ended"
            done.set()

    threading.Thread(target=reader, daemon=True).start()
    audit = LineAudit()
    start = last = clock()
    try:
        while not done.is_set():
            now = clock()
            if now - start > max_session:
                reason["why"] = "time limit"
                break
            if now - last > idle_limit:
                reason["why"] = "idle"
                break
            raw = ws.receive(timeout=1)
            if raw is None:
                continue
            msg = parse_message(raw)
            if msg is None:
                continue
            kind, val = msg
            if kind == "input":
                last = clock()
                for text, edited in audit.feed(val):
                    on_line(text, edited)
                os.write(fd, val.encode())
            elif kind == "resize":
                fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", val[1], val[0], 0, 0))
    except Exception as exc:
        if not done.is_set():
            reason["why"] = f"connection lost ({type(exc).__name__})"
    finally:
        done.set()
        _stop(pid)
        try:
            os.close(fd)
        except OSError:
            pass
    return reason["why"]
