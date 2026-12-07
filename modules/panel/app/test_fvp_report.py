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

    def text(self, run, entry, atp=None):
        pdf = self.r.build_pdf(run, entry, "tester (operator)", now=STARTED + 61, compress=False, atp=atp)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        # The page stream splits strings into several Tj operands and escapes non-ASCII as octal.
        t = re.sub(r"\)\s*Tj\s*\(", "", pdf.decode("latin-1"))
        t = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), t)
        return t.replace("\\(", "(").replace("\\)", ")")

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

    def test_cloud_section_with_threat_vault_report(self):
        import threatvault
        from test_threatvault import EXAMPLE
        t = self.text(RUN, ENTRY, atp={"status": "ok", "summary": threatvault.summarize(EXAMPLE)})
        for s in ("Cloud analysis (Threat Vault)", "example-http", "Malware families", "91 %",
                  "T1190 Exploit Public-Facing Application", "CVE-2026-0001", "PA-VM", "10.11.30.55:40312"):
            self.assertIn(s, t)
        self.assertNotIn("000000000000001", t)   # the serial stays out of the PDF

    def test_cloud_section_live_fvp_report(self):
        import threatvault
        from test_threatvault import LIVE_BODY
        t = self.text(RUN, ENTRY, atp={"status": "ok", "summary": threatvault.summarize(LIVE_BODY["data"])})
        for s in ("Frontier Virtual Patching Service", "verdict: malicious", "signature 999999", "default action reset",
                  "Example description.", "signature released 2026-11-01", "Payload seen by the cloud: body (12 chars)"):
            self.assertIn(s, t)
        self.assertNotIn("example body", t)      # payload bytes stay in the JSON download

    def test_cloud_section_without_report_says_why(self):
        t = self.text(RUN, ENTRY)
        self.assertIn("only available from the Threat Vault API", t)
        pdf = self.r.build_pdf(RUN, ENTRY, now=STARTED, compress=False, atp={"status": "pending", "message": "not yet"})
        self.assertIn(b"not yet", pdf)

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

    def setUp(self):
        # every test starts without a stored Threat Vault report
        for k in [k for k in self.A.FVP_STORE._mem if k.startswith(self.A.FVP_STORE.ATP)]:
            del self.A.FVP_STORE._mem[k]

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

    def test_atp_without_key(self):
        r = self.get(f"/fvp/atp/{RUN['id']}/0")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "no-key")
        self.assertEqual(self.get(f"/fvp/atp/{RUN['id']}/0.json").status_code, 404)
        self.assertEqual(self.get(f"/fvp/atp/{RUN['id']}/0", login=False).status_code, 401)

    def test_atp_fetched_once_then_cached(self):
        from unittest import mock
        from test_threatvault import EXAMPLE
        A = self.A
        calls = []

        def fake(key, rid, http):
            calls.append(rid)
            return EXAMPLE, {"day_left": 10}
        with mock.patch.object(A, "threat_vault_key", return_value=("k", "set")), \
                mock.patch.object(A.tv, "fetch_report", side_effect=fake):
            first = self.get(f"/fvp/atp/{RUN['id']}/0").get_json()
            second = self.get(f"/fvp/atp/{RUN['id']}/0").get_json()
            raw = self.get(f"/fvp/atp/{RUN['id']}/0.json")
            pdf = self.get(f"/fvp/report/{RUN['id']}/0.pdf")
        self.assertEqual((first["status"], first["cached"]), ("ok", False))
        self.assertEqual((second["status"], second["cached"]), ("ok", True))
        self.assertEqual(calls, ["ab" * 32])
        self.assertEqual(first["summary"]["transactions"][0]["services"][0]["name"], "example-http")
        self.assertNotIn("report", first)                       # the UI gets the summary, the file the raw JSON
        self.assertEqual(raw.status_code, 200)
        self.assertIn('filename="fvp-atp-report-1764930039-fvp-1070.json"', raw.headers["Content-Disposition"])
        self.assertEqual(json.loads(raw.data)["report_id"], "ab" * 32)
        self.assertEqual(pdf.status_code, 200)

    def test_atp_pending_is_reused_briefly_and_carries_age(self):
        from unittest import mock
        A = self.A
        A._atp_pending.clear()
        calls = []

        def fake(key, rid, http):
            calls.append(rid)
            return None, {}
        with mock.patch.object(A, "threat_vault_key", return_value=("k", "set")), \
                mock.patch.object(A.tv, "fetch_report", side_effect=fake):
            a = self.get(f"/fvp/atp/{RUN['id']}/0").get_json()
            b = self.get(f"/fvp/atp/{RUN['id']}/0").get_json()       # within 2 s: no second Threat Vault call
            with mock.patch.object(A.time, "time", return_value=time.time() + 3):
                self.get(f"/fvp/atp/{RUN['id']}/0")                    # later: asks again
        self.assertEqual((a["status"], b["status"]), ("pending", "pending"))
        self.assertIn("generating", a["message"])
        self.assertIsInstance(a["age"], int)
        self.assertEqual(len(calls), 2)
        A._atp_pending.clear()

    def test_atp_pcap_operators_only(self):
        c = self.A.app.test_client()
        with c.session_transaction(base_url="https://panel.local") as s:
            s.update(user="v", role="viewer", login_at=time.time(), started=time.time(), csrf="t")
        self.assertEqual(c.get(f"/fvp/atp/{RUN['id']}/0.pcap", base_url="https://panel.local").status_code, 403)
        self.assertEqual(self.get(f"/fvp/atp/{RUN['id']}/0.pcap").status_code, 404)   # operator, but no key

    def test_needs_login_and_valid_entry(self):
        self.assertEqual(self.get(f"/fvp/report/{RUN['id']}/0.pdf", login=False).status_code, 401)
        self.assertEqual(self.get(f"/fvp/report/{RUN['id']}/5.pdf").status_code, 404)
        self.assertEqual(self.get("/fvp/report/nope/0.pdf").status_code, 404)


if __name__ == "__main__":
    unittest.main()
