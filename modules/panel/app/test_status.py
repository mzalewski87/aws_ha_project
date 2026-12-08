"""Tests for the asynchronous pages (status, FVP readiness, sign-in): a page never waits for a
firewall; its data comes from a JSON endpoint. No network: fw_op is replaced. Values are made up."""
import base64
import json
import os
import time
import unittest
from unittest import mock

try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False

INFO = "<response status='success'><result><system><serial>0000000000001</serial><sw-version>12.2.4</sw-version></system></result></response>"
HA = ("<response status='success'><result><enabled>yes</enabled><group><local-info><state>active</state></local-info>"
      "<peer-info><state>passive</state></peer-info><running-sync>synchronized</running-sync></group></result></response>")


@unittest.skipUnless(HAVE_FLASK, "flask not installed")
class AsyncPages(unittest.TestCase):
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
        for _ in range(500):                  # a build another test started (real addresses) must end first
            if not self.A.STATUS.refreshing:
                break
            time.sleep(0.02)
        self.A.STATUS.clear()
        self.calls = []
        self.A.CFG["fw_ips"] = ["10.10.0.11", "10.10.0.12"]

    def fake_op(self, delay=0.0, down=()):
        def op(ip, cmd, vsys=None, timeout=25):
            self.calls.append(ip)
            time.sleep(delay)
            if ip in down:
                raise self.A.requests.ConnectionError("x")
            return INFO if "system" in cmd else HA
        return op

    def client(self, **sess):
        c = self.A.app.test_client()
        with c.session_transaction(base_url="https://panel.local") as s:
            s.update({"user": "tester", "role": "viewer", "login_at": time.time(), "csrf": "t", **sess})
        return c

    def get(self, c, path):
        return c.get(path, base_url="https://panel.local")

    def test_status_page_renders_without_waiting_for_the_firewalls(self):
        with mock.patch.object(self.A, "fw_op", self.fake_op(delay=1.0)):
            t0 = time.time()
            r = self.get(self.client(), "/")
            self.assertLess(time.time() - t0, 0.5)               # the page did not wait for the 1 s answers
            self.assertEqual(r.status_code, 200)
            self.assertIn(b"Asking the firewalls", r.data)        # loader until the data arrives
            self.assertIn(b'id=fw-status-data>null<', r.data)
            self.assertIn(b"/static/panel.js", r.data)
            t0 = time.time()
            d = json.loads(self.get(self.client(), "/status.json").data)   # joins the build the page started
            self.assertLess(time.time() - t0, 3.0)                # units asked at once (2 x 1 s each), not 4 s in a row
        self.assertEqual([(x["unit"], x["pair"], x["state"], x["config_sync"]) for x in d["rows"]],
                         [("fw1", "Region A", "active", "synchronized"), ("fw2", "Region A", "active", "synchronized")])
        self.assertEqual(sorted(self.calls), ["10.10.0.11"] * 2 + ["10.10.0.12"] * 2)
        with mock.patch.object(self.A, "fw_op", self.fake_op()):
            r = self.get(self.client(), "/")                      # second visit: data embedded, shown at once
        self.assertIn(b'"serial": "0000000000001"', r.data)

    def test_unreachable_unit_is_a_row_error_not_a_failed_page(self):
        with mock.patch.object(self.A, "fw_op", self.fake_op(down=("10.10.0.12",))):
            d = json.loads(self.get(self.client(), "/status.json").data)
        self.assertNotIn("error", d["rows"][0])
        self.assertIn("unreachable", d["rows"][1]["error"])
        self.assertFalse(d["refreshing"])

    def test_json_endpoints_need_a_session(self):
        c = self.A.app.test_client()
        self.assertEqual(self.get(c, "/status.json").status_code, 401)
        self.assertEqual(self.get(c, "/fvp/readiness").status_code, 401)
        self.assertEqual(self.get(self.client(), "/fvp/readiness").status_code, 404)   # FVP demo off

    def test_sign_in_warms_the_status_up(self):
        c = self.A.app.test_client()
        with c.session_transaction(base_url="https://panel.local") as s:
            s["csrf"] = "t"
        with mock.patch.object(self.A, "ad_authenticate", return_value=("viewer", False)), \
                mock.patch.object(self.A, "fw_op", self.fake_op(delay=0.2)):
            r = c.post("/login", data={"csrf": "t", "username": "tester", "password": "pw"}, base_url="https://panel.local")
            self.assertEqual(r.status_code, 302)
            self.assertTrue(self.A.STATUS.refreshing)             # already reading before the redirect lands
            self.assertEqual(len(json.loads(self.get(c, "/status.json").data)["rows"]), 2)

    def test_sign_in_page_script_is_neutral(self):
        c = self.A.app.test_client()
        r = self.get(c, "/login")
        self.assertIn(b'<script src="/s.js">', r.data)
        js = self.get(c, "/s.js")
        self.assertEqual(js.status_code, 200)                     # served before the sign-in (static/ is not)
        for word in (b"panel", b"Panel", b"firewall"):
            self.assertNotIn(word, js.data)


if __name__ == "__main__":
    unittest.main()
