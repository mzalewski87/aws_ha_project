"""Tests for the web shell (shell_core.py and its routes in app.py). No AWS: the PTY bridge runs a
local command instead of `aws ssm start-session`. Values are made up."""
import base64
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

import shell_core as sh


class Messages(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(sh.parse_message('{"t":"i","d":"ls\\r"}'), ("input", "ls\r"))
        self.assertEqual(sh.parse_message('{"t":"r","c":120,"r":40}'), ("resize", (120, 40)))
        self.assertEqual(sh.parse_message('{"t":"p"}'), ("ping", None))
        for bad in ("x", "[]", '{"t":"r","c":2,"r":40}', '{"t":"r","c":"a"}', '{"t":"i","d":5}', '{"t":"z"}', None):
            self.assertIsNone(sh.parse_message(bad))

    def test_origin(self):
        self.assertTrue(sh.origin_ok("https://panel.example.test", "panel.example.test"))
        for o, h in (("http://panel.example.test", "panel.example.test"), ("https://evil.test", "panel.example.test"),
                     ("", "panel.example.test"), ("https://panel.example.test", "")):
            self.assertFalse(sh.origin_ok(o, h))

    def test_instance_id(self):
        self.assertEqual(sh.valid_instance_id(" i-0123456789abcdef0 "), "i-0123456789abcdef0")
        for bad in ("", "i-xyz", "i-0123; rm -rf /", "--target"):
            with self.assertRaises(ValueError):
                sh.valid_instance_id(bad)


class Audit(unittest.TestCase):
    def test_lines(self):
        a = sh.LineAudit()
        self.assertEqual(a.feed("sudo dnf install -y tcpdumx\x7fp\r"), [("sudo dnf install -y tcpdump", False)])
        self.assertEqual(a.feed("ls\x1b[A\r"), [("ls", True)])            # arrow key: marked as edited
        self.assertEqual(a.feed("abc\x03"), [])                            # Ctrl-C drops the line
        self.assertEqual(a.feed("pwd\rwhoami\n"), [("pwd", False), ("whoami", False)])
        self.assertEqual(a.feed("\r"), [])                                  # empty Enter is not logged
        self.assertEqual(sh.LineAudit(limit=5).feed("1234567890\r"), [("12345", False)])


class Targets(unittest.TestCase):
    def test_filter_and_sort(self):
        def inst(i, name, tag, state="running", role=""):
            tags = [{"Key": "Name", "Value": name}, {"Key": "PanelShell", "Value": tag}]
            if role:
                tags.append({"Key": "PanelShellRole", "Value": role})
            return {"InstanceId": i, "PrivateIpAddress": "10.0.0.1", "State": {"Name": state},
                    "Placement": {"AvailabilityZone": "az-1"}, "Tags": tags}
        res = [{"Instances": [inst("i-2", "web2", "lab", role="Drupal"), inst("i-1", "panel-a", "lab"),
                              inst("i-3", "other", "else"), inst("i-4", "web9", "lab", state="stopped")]}]
        out = sh.targets_from(res, "PanelShell", "lab")
        self.assertEqual([t["id"] for t in out], ["i-1", "i-2"])
        self.assertEqual(out[1]["role"], "Drupal")

    def test_slots(self):
        s = sh.Slots(per_user=1, total=2)
        self.assertTrue(s.take("a"))
        self.assertFalse(s.take("a"))
        self.assertTrue(s.take("b"))
        self.assertFalse(s.take("c"))
        s.give("a")
        self.assertTrue(s.take("c"))


class FakeWS:
    def __init__(self, inputs):
        self.inputs, self.sent, self.lock = list(inputs), [], threading.Lock()

    def receive(self, timeout=None):
        if self.inputs:
            item = self.inputs.pop(0)
            if isinstance(item, (int, float)):
                time.sleep(item)
                return None
            return item
        time.sleep(0.05)
        return None

    def send(self, text):
        with self.lock:
            self.sent.append(text)

    def output(self):
        with self.lock:
            return "".join(self.sent)


@unittest.skipIf(sys.platform.startswith("win"), "needs a pty")
class Bridge(unittest.TestCase):
    def test_round_trip_resize_and_audit(self):
        ws = FakeWS([json.dumps({"t": "r", "c": 100, "r": 30}), json.dumps({"t": "i", "d": "echo hello-$((40+2))\r"}),
                     0.5, json.dumps({"t": "i", "d": "stty size\r"}), 0.5, json.dumps({"t": "i", "d": "exit\r"})])
        lines = []
        why = sh.bridge(ws, ["/bin/sh"], {"PATH": os.environ.get("PATH", ""), "PS1": "$ "},
                        lambda t, e: lines.append(t))
        out = ws.output()
        self.assertIn("hello-42", out)
        self.assertIn("30 100", out)                       # the resize reached the terminal
        self.assertEqual(lines, ["echo hello-$((40+2))", "stty size", "exit"])
        self.assertEqual(why, "ended")

    def test_idle_limit_kills_the_child(self):
        clock = iter([0, 0, 1000, 1000, 1000])
        ws = FakeWS([])
        why = sh.bridge(ws, ["/bin/sh", "-c", "sleep 30"], {"PATH": os.environ.get("PATH", "")},
                        lambda t, e: None, clock=lambda: next(clock, 1000), idle_limit=10)
        self.assertEqual(why, "idle")


try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


@unittest.skipUnless(HAVE_FLASK, "flask not installed")
class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        topo = {"pairs": {"a": {"label": "Region A", "region": "eu-central-1",
                                "units": {"fw1": {"ip": "10.10.0.11"}, "fw2": {"ip": "10.10.0.12"}}}}}
        os.environ.update(PANEL_TOPO_B64=base64.b64encode(json.dumps(topo).encode()).decode(),
                          AWS_DEFAULT_REGION="eu-central-1", PANEL_LDAP_HOST="x", PANEL_DOMAIN="example.test",
                          PANEL_BASE_DN="DC=example,DC=test", PANEL_SESSION_SECRET="s", PANEL_RUNS_TABLE="")
        import app as A
        cls.A = A

    def setUp(self):
        self.A.CFG["shell"] = {"tag": "lab", "document": "PanelShell-lab"}
        self.A._shell_targets.update(ts=time.time(), list=[{"id": "i-0123456789abcdef0", "name": "web1", "ip": "10.15.0.11",
                                                             "az": "az-1", "role": "WordPress"}])

    def tearDown(self):
        self.A.CFG["shell"] = {}

    def client(self, **sess):
        c = self.A.app.test_client()
        with c.session_transaction(base_url="https://panel.local") as s:
            s.update({"user": "tester", "role": "operator", "login_at": time.time(), "csrf": "t", **sess})
        return c

    def get(self, c, path):
        return c.get(path, base_url="https://panel.local")

    def test_page_needs_the_group_and_the_feature(self):
        r = self.get(self.client(shell=False), "/shell")
        self.assertEqual(r.status_code, 403)
        self.assertIn(b"sign in again", r.data)               # says why, not a bare 403
        self.assertNotIn(b"web1", r.data)                     # and lists no host
        r = self.get(self.client(shell=True), "/shell")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"web1", r.data)
        self.assertIn(b'href="/shell"', r.data)            # the tab is shown
        self.assertIn(b'href="/shell"', self.get(self.client(shell=False), "/").data)   # tab for every signed-in user
        self.assertNotIn(b'href="/shell"', self.A.app.test_client().get("/login", base_url="https://panel.local").data)
        self.A.CFG["shell"] = {}
        self.assertEqual(self.get(self.client(shell=True), "/shell").status_code, 404)

    def test_sign_in_page_carries_no_vendor_branding(self):
        r = self.A.app.test_client().get("/login", base_url="https://panel.local")
        self.assertNotIn(b"Palo Alto Networks", r.data)
        self.assertNotIn(b"/brand/logo", r.data)
        self.assertEqual(self.A.app.test_client().get("/brand/logo-dark.svg", base_url="https://panel.local").status_code, 404)

    def test_nothing_before_sign_in_names_the_panel(self):
        c = self.A.app.test_client()
        r = c.get("/login", base_url="https://panel.local")
        for word in (b"panel", b"Panel", b"Active Directory", b"PAN-OS", b"Threat Vault", b"audited", b"/static/"):
            self.assertNotIn(word, r.data)
        self.assertIn(b"<title>Sign in</title>", r.data)
        self.assertIn("sid=", r.headers.get("Set-Cookie", ""))
        self.assertIn("noindex", r.headers.get("X-Robots-Tag", ""))
        for path in ("/static/shell.js", "/static/panel.css", "/nope"):
            r = c.get(path, base_url="https://panel.local")
            self.assertEqual(r.status_code, 404, path)
            self.assertEqual(r.data, b"404 Not Found\n", path)
        self.assertEqual(c.get("/robots.txt", base_url="https://panel.local").data, b"User-agent: *\nDisallow: /\n")

    def test_static_files_after_sign_in(self):
        self.assertEqual(self.client(shell=True).get("/static/shell.js", base_url="https://panel.local").status_code, 200)

    def test_web_targets_card(self):
        self.A.CFG["web"] = {"web1": {"url": "https://web1.example.test/", "what": "WordPress", "login": "/wp-admin/"}}
        try:
            r = self.get(self.client(shell=True), "/shell")
            self.assertIn(b"https://web1.example.test/", r.data)
            self.assertIn(b"/wp-admin/", r.data)
        finally:
            self.A.CFG["web"] = {}

    def test_stale_sign_in_is_flagged(self):
        r = self.get(self.client(shell=True, login_at=time.time() - 7200), "/shell")
        self.assertIn(b"Sign out and sign in again", r.data)

    def ws_call(self, args="target=i-0123456789abcdef0", origin="https://panel.local", **sess):
        A = self.A
        ws = FakeWS([])
        with A.app.test_request_context(f"/shell/ws?{args}", base_url="https://panel.local",
                                        headers={"Origin": origin}):
            from flask import session
            session.update({"user": "tester", "role": "operator", "login_at": time.time(), "shell": True, **sess})
            with mock.patch.object(A.sh, "bridge", return_value="ended") as br, \
                    mock.patch.object(A, "shell_targets", return_value=A._shell_targets["list"]):
                A.shell_ws(ws)
        return ws.output(), br

    def test_ws_checks(self):
        out, br = self.ws_call()
        br.assert_called_once()
        argv, env = br.call_args[0][1], br.call_args[0][2]
        self.assertEqual(argv, ["aws", "ssm", "start-session", "--target", "i-0123456789abcdef0", "--region", "eu-central-1",
                                "--document-name", "PanelShell-lab"])     # bash, not the default sh
        self.assertFalse([k for k in env if k.startswith("PANEL_")])          # panel secrets stay out
        self.assertIn("session ended", out)
        for kw, text in (({"origin": "https://evil.test"}, "not allowed"), ({"shell": False}, "not allowed"),
                         ({"login_at": time.time() - 7200}, "sign in again"),
                         ({"args": "target=i-1111111111111111f"}, "unknown host"),
                         ({"args": "target=bad"}, "unknown host")):
            out, br = self.ws_call(**kw)
            br.assert_not_called()
            self.assertIn(text, out)


if __name__ == "__main__":
    unittest.main()
