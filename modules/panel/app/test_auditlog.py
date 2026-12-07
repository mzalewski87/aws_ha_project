import time
import unittest

import auditlog


class _Exc:
    class ResourceAlreadyExistsException(Exception):
        pass


class ResourceNotFoundException(Exception):
    pass


class FakeLogs:
    exceptions = _Exc

    def __init__(self, fail=0):
        self.streams, self.events, self.fail = set(), [], fail

    def create_log_stream(self, logGroupName, logStreamName):
        if (logGroupName, logStreamName) in self.streams:
            raise _Exc.ResourceAlreadyExistsException()
        self.streams.add((logGroupName, logStreamName))

    def put_log_events(self, logGroupName, logStreamName, logEvents):
        if self.fail:
            self.fail -= 1
            raise ResourceNotFoundException()
        assert (logGroupName, logStreamName) in self.streams
        self.events += [e["message"] for e in logEvents]


class SinkTest(unittest.TestCase):
    def test_records_reach_cloudwatch(self):
        c = FakeLogs()
        s = auditlog.CloudWatchSink(c, "/panel/lab/audit", stream="h1")
        for i in range(3):
            s.emit(f'{{"event": "e{i}"}}')
        deadline = time.time() + 10
        while len(c.events) < 3 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(c.events, ['{"event": "e0"}', '{"event": "e1"}', '{"event": "e2"}'])
        self.assertIn(("/panel/lab/audit", "h1"), c.streams)

    def test_failure_keeps_records_and_recreates_the_stream(self):
        c = FakeLogs(fail=1)
        s = auditlog.CloudWatchSink.__new__(auditlog.CloudWatchSink)  # no background thread
        s.client, s.group, s.stream, s.pending, s.dropped, s.stream_ready = c, "g", "h", [(1, "a"), (2, "b")], 0, False
        self.assertEqual(s.flush(), 0)
        self.assertEqual(len(s.pending), 2)
        self.assertFalse(s.stream_ready)
        self.assertEqual(s.flush(), 2)
        self.assertEqual(c.events, ["a", "b"])
        self.assertEqual(s.pending, [])

    def test_pending_is_bounded(self):
        s = auditlog.CloudWatchSink.__new__(auditlog.CloudWatchSink)
        import queue
        s.q, s.pending, s.dropped = queue.Queue(), [(i, "x") for i in range(auditlog.MAX_PENDING + 5)], 0
        s._drain(0.01)
        self.assertEqual(len(s.pending), auditlog.MAX_PENDING)
        self.assertEqual(s.dropped, 5)


if __name__ == "__main__":
    unittest.main()
