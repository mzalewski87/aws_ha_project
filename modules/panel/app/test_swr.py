"""Tests for swr.py (stale-while-revalidate snapshots). No network: the builds are local functions."""
import threading
import time
import unittest

import swr


class Counter:
    def __init__(self, delay=0.0, fail=False):
        self.n, self.delay, self.fail = 0, delay, fail
        self.gate = threading.Event()
        self.gate.set()

    def __call__(self):
        self.gate.wait(5)
        time.sleep(self.delay)
        self.n += 1
        if self.fail:
            raise RuntimeError("firewall unreachable")
        return {"n": self.n}


class SnapshotTests(unittest.TestCase):
    def test_first_read_waits_then_serves_from_cache(self):
        b = Counter()
        s = swr.Snapshot(b, max_age=60)
        self.assertEqual(s.get(), {"n": 1})
        self.assertEqual(s.get(), {"n": 1})
        self.assertEqual(b.n, 1)

    def test_no_wait_starts_a_build_and_returns_none(self):
        b = Counter(delay=0.05)
        s = swr.Snapshot(b, max_age=60)
        self.assertIsNone(s.get(wait=False))
        self.assertTrue(s.refreshing)
        self.assertEqual(s.get(), {"n": 1})        # joins the running build, no second one
        self.assertEqual(b.n, 1)

    def test_stale_answer_is_served_instantly_while_refreshing(self):
        b = Counter()
        s = swr.Snapshot(b, max_age=0.05)
        s.get()
        time.sleep(0.06)
        b.gate.clear()                              # the next build hangs (a firewall timing out)
        t0 = time.time()
        self.assertEqual(s.get(), {"n": 1})         # stale, but at once
        self.assertLess(time.time() - t0, 0.5)
        self.assertTrue(s.refreshing)
        self.assertEqual(s.get(), {"n": 1})         # no second build started meanwhile
        b.gate.set()
        for _ in range(100):
            if not s.refreshing:
                break
            time.sleep(0.01)
        self.assertEqual(s.get(), {"n": 2})
        self.assertEqual(b.n, 2)

    def test_concurrent_first_readers_share_one_build(self):
        b = Counter(delay=0.1)
        s = swr.Snapshot(b, max_age=60)
        got = []
        ts = [threading.Thread(target=lambda: got.append(s.get())) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertEqual(b.n, 1)
        self.assertEqual(got, [{"n": 1}] * 8)

    def test_failed_build_keeps_the_previous_answer(self):
        b = Counter()
        s = swr.Snapshot(b, max_age=0.01, name="t")
        s.get()
        b.fail = True
        time.sleep(0.02)
        s.get()
        for _ in range(100):
            if not s.refreshing:
                break
            time.sleep(0.01)
        self.assertEqual(s.get()["n"], 1)
        self.assertIsNone(swr.Snapshot(Counter(fail=True), 60).get())   # nothing ever built

    def test_fresh_answer_is_not_rebuilt_and_clear_forgets(self):
        b = Counter()
        s = swr.Snapshot(b, max_age=60)
        s.get()
        self.assertFalse(s.refresh_async())
        s.clear()
        self.assertEqual(s.peek(), (None, 0.0))
        self.assertEqual(s.get(), {"n": 2})

    def test_doc_carries_age_and_state(self):
        s = swr.Snapshot(lambda: {"rows": [1]}, max_age=60)
        d = s.doc(wait=False)
        self.assertIsNone(d.get("rows"))
        self.assertIsNone(d["age"])
        time.sleep(0.05)
        d = s.doc()
        self.assertEqual(d["rows"], [1])
        self.assertFalse(d["refreshing"])
        self.assertGreaterEqual(d["age"], 0)
        self.assertIsNotNone(d["ts"])


class ParallelTests(unittest.TestCase):
    def test_runs_at_once_keeps_order_and_isolates_failures(self):
        def fn(x):
            if x == 2:
                raise ValueError("boom")
            time.sleep(0.1)
            return x * 10
        t0 = time.time()
        self.assertEqual(swr.parallel(fn, [1, 2, 3, 4]), [10, None, 30, 40])
        self.assertLess(time.time() - t0, 0.35)     # not 4 x 0.1 s in a row

    def test_timeout_gives_none(self):
        self.assertEqual(swr.parallel(lambda x: time.sleep(x) or x, [0, 1], timeout=0.2), [0, None])


if __name__ == "__main__":
    unittest.main()
