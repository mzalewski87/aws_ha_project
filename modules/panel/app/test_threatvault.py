"""Tests for threatvault.py (Threat Vault ATP reports). Values are made up: never a real report,
report id, serial or API key."""
import unittest

import threatvault as tv

RID = "ab" * 32

# Shape of the published example (transaction_data is a list, results under reports/ds_report).
EXAMPLE = {
    "report_id": RID, "err_msg": "",
    "panos_info": {"fw_hostname": "fw-test", "fw_model": "PA-VM", "fw_sw_version": "12.2.4",
                   "fw_app_version": "9999-10000", "fw_addr_v4": "10.0.0.11", "fw_serial": "000000000000001"},
    "session_info": {"session_id": "1070", "session_timestamp": "2026-12-05T01:20:41-08:00",
                     "flow_info": {"saddr": "10.11.30.55", "sport": "40312", "daddr": "10.12.0.10",
                                   "dport": "80", "data_type": "http"}},
    "transaction_data": [
        {"transaction_id": 1, "payload_sha256": "cd" * 32,
         "reports": [{"ds_name": "example-http", "status": "ok",
                      "ds_report": [{"payload_info": {"Method": "POST", "URI": "/demo", "Host": "example.test"},
                                     "malware_families": [{"malware_family_type": "low", "confidence": 0.2},
                                                          {"malware_family_type": "high", "confidence": 0.91}],
                                     "mitre_attack": [{"technique_id": "T1190", "technique_name": "Exploit Public-Facing Application"}]}]}]}],
    "cve_mapping": [{"CVE ID": "CVE-2026-0001", "Name": "Example", "Severity": "Critical", "Score": "9.8",
                     "Confidence Level": "4"}],
}

# Shape of the published schema (transaction_data is an object, results under detection_results).
SCHEMA = {
    "report_id": RID,
    "transaction_data": {"transaction_id": "0", "payload_sha256": "ef" * 32,
                         "detection_results": {"detection_service": "Example C2", "details": {
                             "attack_analysis": {"Attack Description": "desc", "Attack Details": "details",
                                                 "Attack Evidences": "evidence"},
                             "payload_info": {"Host": "192.0.2.4:1813", "Method": "GET"}}}},
    "techniques": ["T1071.001 Web Protocols", "T1071.001 Web Protocols"],
}

# Shape the API really returned for an FVP detection (2026-12-07); every value here is made up.
LIVE_BODY = {"success": True, "message": "Successful", "data": {"reports": {"reports": [{
    "report_id": RID, "region": "example-region",
    "panos_info": {"csp_id": "x", "fw_hostname": "fw-test", "fw_model": "PA-VM", "fw_serial": "000000000000001",
                   "fw_sw_version": "12.2.4", "fw_app_version": "9999-10000", "fw_addr_v4": "10.0.0.11", "fw_addr_v6": ""},
    "session_info": {"session_id": "1070", "session_timestamp": "2026-12-05T01:20:41-08:00",
                     "flow_info": {"saddr": "10.11.30.55", "sport": "40312", "daddr": "10.12.0.10", "dport": "80"}},
    "transaction_data": [{"transaction_id": 0, "payload_sha256": "12" * 32, "detection_results": [{
        "detection_service": "Frontier Virtual Patching Service", "detection_ts": 1796466353000,
        "details": {"verdict": 1, "payload_info": {}, "detection_results": [{
            "data_type": 8, "payload_info": {"body": "example body"},
            "results": [{"threat_name": "Pre-Disclosure Vulnerability Exploit", "signature_id": 999999,
                         "severity": "critical", "category": "code-execution", "verdict": "malicious",
                         "default_action": "reset", "description": "Example description.",
                         "released_at": "2026-11-01T00:00:00Z", "updated_at": "2026-11-02T00:00:00Z"}]}]}}]}]}]}}}


class Resp:
    def __init__(self, status=200, body=None, headers=None, content=b"", ctype="application/octet-stream"):
        self.status_code, self._body, self._content = status, body, content
        self.headers = {"Content-Type": ctype, **(headers or {})}

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def iter_content(self, size):
        for i in range(0, len(self._content), size):
            yield self._content[i:i + size]


class Http:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def post(self, url, **kw):
        self.calls.append(("post", url, kw))
        if self.exc:
            raise self.exc
        return self.resp

    def get(self, url, **kw):
        self.calls.append(("get", url, kw))
        if self.exc:
            raise self.exc
        return self.resp


class Ids(unittest.TestCase):
    def test_valid_report_id(self):
        self.assertEqual(tv.valid_report_id(" " + RID.upper() + " "), RID)
        for bad in ("", "xyz", "ab" * 100, "../etc", RID + "&x=1"):
            with self.assertRaises(ValueError):
                tv.valid_report_id(bad)

    def test_cloud_report_id_prefers_the_cloud_field(self):
        self.assertEqual(tv.cloud_report_id({"reports": {"reportid": "11" * 10, "cloud_reportid": RID}}), RID)
        self.assertEqual(tv.cloud_report_id({"reports": {"reportid": "not-hex", "x_cloud_id": RID}}), RID)
        self.assertEqual(tv.cloud_report_id({"reports": {}}), "")
        self.assertEqual(tv.cloud_report_id({}), "")


class Fetch(unittest.TestCase):
    def test_report_found_and_quota(self):
        http = Http(Resp(200, {"success": True, "data": [EXAMPLE]},
                         {"X-Day-RateLimit-Remaining": "1999", "X-Day-RateLimit-Limit": "2000"}))
        rep, quota = tv.fetch_report("k", RID, http)
        self.assertEqual(rep["report_id"], RID)
        self.assertEqual(quota, {"day_left": 1999, "day_limit": 2000})
        method, url, kw = http.calls[0]
        self.assertEqual(url, tv.API + "/atp/reports")
        self.assertEqual(kw["json"], {"id": [RID]})
        self.assertEqual(kw["headers"]["X-API-KEY"], "k")

    def test_live_shape_is_unwrapped(self):
        rep, _ = tv.fetch_report("k", RID, Http(Resp(200, LIVE_BODY)))
        self.assertEqual(rep["report_id"], RID)
        s = tv.summarize(rep)
        self.assertEqual(s["region"], "example-region")
        svc = s["transactions"][0]["services"][0]
        self.assertEqual(svc["name"], "Frontier Virtual Patching Service")
        self.assertEqual(svc["verdict"], "malicious")
        self.assertEqual(svc["time"], "2026-12-05 10:25:53 UTC")          # milliseconds understood
        self.assertEqual(svc["results"][0]["signature_id"], "999999")
        self.assertEqual(svc["results"][0]["default_action"], "reset")
        self.assertEqual(svc["payload"], {"body": "example body"})
        self.assertEqual(tv.summarize(LIVE_BODY["data"])["report_id"], RID)  # a still-wrapped report too

    def test_detection_time_units(self):
        for ts in (1796466353, 1796466353000, 1796466353000000, 1796466353000000000):
            self.assertEqual(tv._when(ts), "2026-12-05 10:25:53 UTC")
        self.assertEqual(tv._when("n/a"), "n/a")

    def test_500_failed_to_query_means_not_there_yet(self):
        # what Threat Vault answers for an id it has no report for (yet), seen live 2026-12-07
        nope = {"success": False, "message": "Failed to query Threat Vault API"}
        self.assertEqual(tv.fetch_report("k", RID, Http(Resp(500, nope, ctype="application/json"))), (None, {}))
        self.assertIsNone(tv.fetch_pcap("k", RID, Http(Resp(500, nope, content=b"{}", ctype="application/json")))[0])
        for other in ({"success": False, "message": "database down"}, None):     # any other 500 stays an error
            with self.assertRaises(tv.TVError):
                tv.fetch_report("k", RID, Http(Resp(500, other)))

    def test_no_report_yet(self):
        self.assertEqual(tv.fetch_report("k", RID, Http(Resp(200, {"success": True, "data": []})))[0], None)
        self.assertEqual(tv.fetch_report("k", RID, Http(Resp(404)))[0], None)

    def test_errors_never_carry_the_key(self):
        cases = [(Http(Resp(401)), "rejected"), (Http(Resp(429)), "rate limit"), (Http(Resp(500)), "HTTP 500"),
                 (Http(Resp(200, None)), "not JSON"), (Http(Resp(200, {"success": False, "message": "nope"})), "nope"),
                 (Http(exc=OSError("secret-key-in-url")), "not reachable")]
        for http, text in cases:
            with self.assertRaises(tv.TVError) as cm:
                tv.fetch_report("secret-key", RID, http)
            self.assertIn(text, str(cm.exception))
            self.assertNotIn("secret-key", str(cm.exception))
        with self.assertRaises(tv.TVError):
            tv.fetch_report("", RID, Http(Resp(200, {})))

    def test_pcap(self):
        data, _ = tv.fetch_pcap("k", RID, Http(Resp(200, content=b"\xd4\xc3\xb2\xa1" + b"x" * 100)))
        self.assertTrue(data.startswith(b"\xd4\xc3\xb2\xa1"))
        self.assertIsNone(tv.fetch_pcap("k", RID, Http(Resp(404)))[0])
        self.assertIsNone(tv.fetch_pcap("k", RID, Http(Resp(200, content=b"{}", ctype="application/json")))[0])
        with self.assertRaises(tv.TVError):
            tv.fetch_pcap("k", RID, Http(Resp(200, content=b"x" * (tv.MAX_PCAP + 1))))


class Summary(unittest.TestCase):
    def test_example_shape(self):
        s = tv.summarize(EXAMPLE)
        self.assertEqual(s["firewall"]["model"], "PA-VM")
        self.assertEqual(s["session"]["source"], "10.11.30.55:40312")
        self.assertEqual(s["session"]["payload_type"], "http")
        svc = s["transactions"][0]["services"][0]
        self.assertEqual(svc["name"], "example-http")
        self.assertEqual([f["name"] for f in svc["families"]], ["high", "low"])   # highest confidence first
        self.assertEqual(svc["payload"]["URI"], "/demo")
        self.assertEqual(s["mitre"], ["T1190 Exploit Public-Facing Application"])
        self.assertEqual(s["cves"][0]["id"], "CVE-2026-0001")
        self.assertEqual(s["cves"][0]["confidence"], "4")

    def test_schema_shape(self):
        s = tv.summarize(SCHEMA)
        svc = s["transactions"][0]["services"][0]
        self.assertEqual(svc["name"], "Example C2")
        self.assertEqual(svc["attack"]["Attack Description"], "desc")
        self.assertEqual(svc["payload"]["Host"], "192.0.2.4:1813")
        self.assertEqual(s["mitre"], ["T1071.001 Web Protocols"])   # de-duplicated

    def test_garbage_does_not_raise(self):
        for junk in (None, [], "x", {"transaction_data": "x"}, {"transaction_data": [None, {"reports": "x"}]},
                     {"session_info": None, "panos_info": None}):
            s = tv.summarize(junk)
            self.assertIn("transactions", s)


if __name__ == "__main__":
    unittest.main()
