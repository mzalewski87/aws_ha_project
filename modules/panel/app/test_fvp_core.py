"""Unit tests for fvp_core (stdlib only): python3 -I -m unittest -v test_fvp_core (from app/)."""
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fvp_core as f  # noqa: E402

CLI, SRV = (bytes([192, 168, 1, 10]), 40000), (bytes([10, 1, 2, 3]), 80)


def ip_tcp(src, dst, flags, seq, payload=b""):
    tcp = struct.pack(">HHIIBBHHH", src[1], dst[1], seq, 0, 5 << 4, flags, 65535, 0, 0) + payload
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), 1, 0, 64, 6, 0, src[0], dst[0])
    return ip + tcp


def eth(pkt, vlan=False):
    hdr = b"\x00" * 12 + (b"\x81\x00\x00\x07" if vlan else b"") + b"\x08\x00"
    return hdr + pkt


def pcap(frames, linktype=1, big=False):
    e = ">" if big else "<"
    out = struct.pack(e + "IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype)
    for fr in frames:
        out += struct.pack(e + "IIII", 0, 0, len(fr), len(fr)) + fr
    return out


def pcapng(frames, linktype=1):
    def block(btype, body):
        body += b"\x00" * (-len(body) % 4)
        n = 12 + len(body)
        return struct.pack("<II", btype, n) + body + struct.pack("<I", n)
    out = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
    out += block(1, struct.pack("<HHI", linktype, 0, 65535))
    for fr in frames:
        out += block(6, struct.pack("<IIIII", 0, 0, 0, len(fr), len(fr)) + fr)
    return out


REQ1, REQ2 = b"POST /demo HTTP/1.1\r\nHost: x\r\n", b"Content-Length: 4\r\n\r\nbody"


def session(wrap=eth):
    return [wrap(ip_tcp(CLI, SRV, 0x02, 1000)),                 # SYN
            wrap(ip_tcp(SRV, CLI, 0x12, 5000)),                 # SYN-ACK
            wrap(ip_tcp(CLI, SRV, 0x10, 1001)),                 # ACK
            wrap(ip_tcp(CLI, SRV, 0x18, 1001, REQ1)),
            wrap(ip_tcp(CLI, SRV, 0x18, 1001, REQ1)),           # retransmission
            wrap(ip_tcp(CLI, SRV, 0x18, 1001 + len(REQ1), REQ2)),
            wrap(ip_tcp(SRV, CLI, 0x18, 5001, b"HTTP/1.1 200 OK\r\n\r\n"))]


class Capture(unittest.TestCase):
    def check(self, data):
        r = f.client_payload(data)
        self.assertEqual(r["payload"], REQ1 + REQ2)
        self.assertEqual(r["server_port"], 80)
        self.assertEqual(r["client"], "192.168.1.10:40000")
        self.assertEqual(r["server"], "10.1.2.3:80")

    def test_pcap_ethernet(self):
        self.check(pcap(session()))

    def test_pcap_big_endian(self):
        self.check(pcap(session(), big=True))

    def test_pcap_vlan(self):
        self.check(pcap(session(lambda p: eth(p, vlan=True))))

    def test_pcap_raw_ip(self):
        self.check(pcap(session(lambda p: p), linktype=101))

    def test_pcapng(self):
        self.check(pcapng(session()))

    def test_out_of_order(self):
        s = session()
        s[3], s[5] = s[5], s[3]
        self.check(pcap(s))

    def test_no_handshake_uses_lower_port_as_server(self):
        self.check(pcap(session()[3:]))

    def test_overlapping_segment(self):
        s = session()
        s.insert(5, eth(ip_tcp(CLI, SRV, 0x18, 1001 + 5, REQ1[5:] + REQ2[:3])))
        self.check(pcap(s))

    def test_errors(self):
        with self.assertRaises(f.PcapError):
            f.client_payload(b"")
        with self.assertRaises(f.PcapError):
            f.client_payload(b"not a capture at all")
        with self.assertRaises(f.PcapError):
            f.client_payload(pcap([eth(ip_tcp(CLI, SRV, 0x02, 1))]))   # no client data
        with self.assertRaises(f.PcapError):
            f.client_payload(pcap(session())[:-5])                     # truncated record
        with self.assertRaises(f.PcapError):
            f.client_payload(b"\xd4\xc3\xb2\xa1" + b"\x00" * (f.MAX_PCAP + 1))


class Firewall(unittest.TestCase):
    def test_clock(self):
        x = "<response status='success'><result>Tue Dec  1 21:40:12 UTC 2026\n</result></response>"
        self.assertEqual(f.parse_clock(x), "2026/12/01 21:40:12")
        self.assertEqual(f.parse_clock("<response><result>Wed Mar 15 07:05:09 2027</result></response>"),
                         "2027/03/15 07:05:09")
        with self.assertRaises(ValueError):
            f.parse_clock("<response><result>nope</result></response>")

    def test_shift_and_versions(self):
        self.assertEqual(f.shift_clock("2026/12/01 00:00:30", -60), "2026/11/30 23:59:30")
        x = "<response><result><system><sw-version>12.2.4</sw-version><app-version>9174-10361</app-version></system></result></response>"
        self.assertEqual(f.parse_versions(x), {"sw-version": "12.2.4", "app-version": "9174-10361", "threat-version": ""})

    def test_safe_filename(self):
        self.assertEqual(f.safe_filename("C:\\x\\demo file<1>.pcap"), "demo_file_1_.pcap")
        self.assertEqual(f.safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(f.safe_filename(""), "capture")
        self.assertEqual(len(f.safe_filename("a" * 200 + ".pcap")), 64)

    def test_query(self):
        q = f.threat_log_query("10.12.0.10", "2026/12/01 21:39:12", "123")
        self.assertEqual(q, "( addr.dst in 10.12.0.10 ) and ( receive_time geq '2026/12/01 21:39:12' ) "
                            "and ( threatid eq 123 )")
        self.assertNotIn("threatid", f.threat_log_query("10.12.0.10", "2026/12/01 21:39:12"))
        for bad in (("10.12.0.10 ) or ( 1", "2026/12/01 21:39:12", ""),
                    ("10.12.0.10", "2026/12/01 21:39:12' ) or ( '", ""),
                    ("10.12.0.10", "2026/12/01 21:39:12", "1 or 1")):
            with self.assertRaises(ValueError):
                f.threat_log_query(*bad)

    def test_logs(self):
        self.assertEqual(f.parse_log_job("<response status='success'><result><job>77</job></result></response>"), "77")
        x = """<response status="success"><result><job><status>FIN</status></job><log><logs count="1">
        <entry logid="1"><receive_time>2026/12/01 21:40:20</receive_time><src>10.11.30.5</src>
        <dst>10.12.0.10</dst><dport>80</dport><app>web-browsing</app><rule>panel-fvp-demo</rule>
        <action>reset-both</action><threatid>Pre-Disclosure Vulnerability Exploit</threatid><tid>1</tid>
        <severity>critical</severity><cloud-reportid>abc</cloud-reportid><reportid>0</reportid></entry>
        </logs></log></result></response>"""
        done, rows = f.parse_log_entries(x)
        self.assertTrue(done)
        self.assertEqual(rows[0]["action"], "reset-both")
        self.assertEqual(rows[0]["reports"], {"cloud-reportid": "abc"})
        done, rows = f.parse_log_entries("<response><result><job><status>ACT</status></job></result></response>")
        self.assertFalse(done)
        self.assertEqual(rows, [])

    def test_license(self):
        x = """<response><result><licenses>
        <entry><feature>Advanced Threat Prevention Plus</feature><description>ATPPlus</description>
        <expires>February 26, 2027</expires><expired>no</expired></entry>
        <entry><feature>Threat Prevention</feature><description>Threat Prevention</description><expired>no</expired></entry>
        </licenses></result></response>"""
        self.assertTrue(f.parse_license(x)["atp_plus"])
        y = x.replace("Advanced Threat Prevention Plus", "Adv Threat Prevention").replace("ATPPlus", "Adv Threat Prevention Sub")
        self.assertFalse(f.parse_license(y)["atp_plus"])
        z = x.replace("<expired>no</expired></entry>\n        <entry><feature>Threat", "<expired>yes</expired></entry>\n        <entry><feature>Threat", 1)
        self.assertFalse(f.parse_license(z)["atp_plus"])

    def test_forwarding(self):
        self.assertEqual(f.forwarding_state("<response><result>Advanced Forwarding is not enabled</result></response>"), "disabled")
        self.assertEqual(f.forwarding_state("<response><result>conn 1 ACTIVE\nconn 2 ACTIVE</result></response>"), "enabled")
        self.assertEqual(f.forwarding_state("<response><result></result></response>"), "unknown")
        # the live answer of a 12.2.4 unit with Advanced Forwarding off
        self.assertEqual(f.forwarding_state('<response status="success"><result>  <member>Advanced Forwarding is not enabled</member></result></response>'), "disabled")
        self.assertIn("<list>active</list>", f.FORWARDING_CMD)



class Send(unittest.TestCase):
    """send_payload against real local sockets."""

    def server(self, mode):
        ls = socket.socket()
        ls.bind(("127.0.0.1", 0))
        ls.listen(1)

        def run():
            c, _ = ls.accept()
            c.recv(65536)
            if mode == "reset":
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            elif mode == "ok":
                c.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            c.close()
            ls.close()
        threading.Thread(target=run, daemon=True).start()
        return ls.getsockname()[1]

    def test_outcomes(self):
        req = b"POST / HTTP/1.1\r\nHost: x\r\n\r\n"
        self.assertEqual(f.send_payload("127.0.0.1", self.server("ok"), req),
                         {"kind": "response", "first_line": "HTTP/1.1 404 Not Found"})
        self.assertEqual(f.send_payload("127.0.0.1", self.server("reset"), req)["kind"], "reset")
        self.assertEqual(f.send_payload("127.0.0.1", self.server("close"), req)["kind"], "closed")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.assertEqual(f.send_payload("127.0.0.1", port, req)["kind"], "connect_failed")


if __name__ == "__main__":
    unittest.main()
