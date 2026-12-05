"""Tests for the FVP event PDF (fvp_report) and its route. Need reportlab + flask; skipped otherwise.
Values are made up: never a real demo capture, threat id or serial."""
import base64
import calendar
import json
import os
import re
import time
import unittest

try:
    import reportlab  # noqa: F401
    import flask  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

STARTED = calendar.timegm((2026, 12, 5, 10, 20, 39, 0, 0, 0))
RUN = {"id": "1764930039-fvp", "started": STARTED, "user": "tester", "status": "done",
       "target": "10.12.0.10:80", "firewall": "10.10.0.11",
       "steps": [{"t": 0.7, "msg": "active firewall of this region: 10.10.0.11"},
                 {"t": 1.5, "msg": "sent 387 bytes: connection reset", "ok": True},
                 {"t": 18.9, "msg": "1 threat log entry for this session", "ok": True}]}
ENTRY = {"receive_time": "2026/12/05 01:20:41", "time_generated": "2026/12/05 01:20:41", "src": "10.11.30.55",
         "dst": "10.12.0.10", "sport": "40312", "dport": "80", "app": "web-browsing", "rule": "panel-fvp-demo",
         "action": "reset-both", "threatid": "Example Pre-Disclosure Exploit", "tid": "999999",
         "severity": "critical", "thr_category": "code-execution", "misc": "example.test/demo",
         "sessionid": "1070", "device_name": "fw-test", "reports": {"cloud_reportid": "ab" * 32}}


@unittest.skipUnless(HAVE, "reportlab/flask not installed")
class Report(unittest.TestCase):
    def setUp(self):
        import fvp_report
        self.r = fvp_report

    def text(self, run, entry):
        pdf = self.r.build_pdf(run, entry, "tester (operator)", now=STARTED + 61, compress=False)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        # The page stream splits strings into several Tj operands and escapes non-ASCII as octal.
        t = re.sub(r"\)\s*Tj\s*\(", "", pdf.decode("latin-1"))
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), t)

    def test_blocked_event(self):
        t = self.text(RUN, ENTRY)
        for s in ("BLOCKED - reset-both", "Example Pre-Disclosure Exploit", "999999", "panel-fvp-demo",
                  "10.11.30.55:40312 -> 10.12.0.10:80", "ab" * 32, "Attack chain", "Demo run",
                  "never reaches the server", "2026-12-05 10:21 UTC", "Run started 2026-12-05 10:20:39 UTC"):
            self.assertIn(s, t)

    def test_alert_event_is_detected_not_blocked(self):
        t = self.text(RUN, {**ENTRY, "action": "alert"})
        self.assertIn("DETECTED - alert", t)
        self.assertNotIn("never reaches the server", t)

    def test_sparse_entry_and_non_latin1(self):
        t = self.text({"id": "x"}, {"threatid": "naïve → exploit", "reports": {}})
        self.assertIn("na\xefve ? exploit", t)   # Latin-1 kept, the arrow is replaced
        self.assertIn("No cloud report id", t)
        self.assertIn("Run started ? by", t)

    def test_latin1_and_blocked_helpers(self):
        self.assertEqual(self.r.latin1(None), "")
        self.assertEqual(self.r.latin1("a✕b"), "a?b")
        self.assertTrue(self.r.blocked({"action": "drop"}))
        self.assertFalse(self.r.blocked({"action": "alert"}))


@unittest.skipUnless(HAVE, "reportlab/flask not installed")
class Route(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        topo = {"pairs": {"a": {"label": "Region A", "region": "eu-central-1",
                                "units": {"fw1": {"ip": "10.10.0.11"}, "fw2": {"ip": "10.10.0.12"}}}}}
        os.environ.update(PANEL_TOPO_B64=base64.b64encode(json.dumps(topo).encode()).decode(),
                          AWS_DEFAULT_REGION="eu-central-1", PANEL_LDAP_HOST="x", PANEL_DOMAIN="example.test",
                          PANEL_BASE_DN="DC=example,DC=test", PANEL_SESSION_SECRET="s", PANEL_RUNS_TABLE="")
        import app as A
        cls.A = A
        A.FVP_STORE.put_run(dict(RUN, logs=[ENTRY]))

    def client(self, login=True):
        c = self.A.app.test_client()
        if login:
            with c.session_transaction(base_url="https://panel.local") as s:
                s.update(user="tester", role="operator", login_at=time.time(), started=time.time(), csrf="t")
        return c

    def get(self, path, login=True):
        return self.client(login).get(path, base_url="https://panel.local")

    def test_pdf_download(self):
        r = self.get(f"/fvp/report/{RUN['id']}/0.pdf")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "application/pdf")
        self.assertTrue(r.data.startswith(b"%PDF-"))
        self.assertIn('filename="fvp-event-1764930039-fvp-1070.pdf"', r.headers["Content-Disposition"])

    def test_needs_login_and_valid_entry(self):
        self.assertEqual(self.get(f"/fvp/report/{RUN['id']}/0.pdf", login=False).status_code, 401)
        self.assertEqual(self.get(f"/fvp/report/{RUN['id']}/5.pdf").status_code, 404)
        self.assertEqual(self.get("/fvp/report/nope/0.pdf").status_code, 404)


if __name__ == "__main__":
    unittest.main()
