"""Ships the panel's audit records to CloudWatch Logs, so the audit trail outlives the host.

The panel hosts are rebuilt on every panel change and journald goes with them. Records are queued
and sent by one background thread in batches (never blocking a request or a shell); if CloudWatch
is unreachable they wait in memory (bounded) and the stdout copy in journald remains.
"""
import queue
import socket
import sys
import threading
import time

BATCH = 500           # PutLogEvents accepts up to 10,000 events / 1 MB; stay far below
FLUSH_SECONDS = 3
MAX_PENDING = 20000   # beyond this the oldest records are dropped (and counted)


class CloudWatchSink:
    def __init__(self, client, group, stream=None):
        self.client, self.group = client, group
        self.stream = stream or f"{socket.gethostname()}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
        self.q = queue.Queue()
        self.pending = []
        self.dropped = 0
        self.stream_ready = False
        threading.Thread(target=self._run, name="auditlog", daemon=True).start()

    def emit(self, line):
        self.q.put((int(time.time() * 1000), line))

    def _ensure_stream(self):
        if self.stream_ready:
            return
        try:
            self.client.create_log_stream(logGroupName=self.group, logStreamName=self.stream)
        except self.client.exceptions.ResourceAlreadyExistsException:
            pass
        self.stream_ready = True

    def flush(self):
        """Send what is pending; keep it for the next try on failure. Returns events sent."""
        sent = 0
        while self.pending:
            batch = self.pending[:BATCH]
            try:
                self._ensure_stream()
                self.client.put_log_events(logGroupName=self.group, logStreamName=self.stream,
                                           logEvents=[{"timestamp": t, "message": m} for t, m in batch])
            except Exception as e:  # noqa: BLE001 - any failure: keep the records, retry later
                if type(e).__name__ == "ResourceNotFoundException":
                    self.stream_ready = False
                print(f"auditlog: CloudWatch send failed ({type(e).__name__}), {len(self.pending)} pending",
                      file=sys.stderr, flush=True)
                return sent
            del self.pending[:len(batch)]
            sent += len(batch)
        return sent

    def _drain(self, timeout):
        try:
            self.pending.append(self.q.get(timeout=timeout))
            while len(self.pending) < BATCH:
                self.pending.append(self.q.get_nowait())
        except queue.Empty:
            pass
        if len(self.pending) > MAX_PENDING:
            over = len(self.pending) - MAX_PENDING
            del self.pending[:over]
            self.dropped += over

    def _run(self):
        while True:
            self._drain(FLUSH_SECONDS)
            if self.pending:
                self.flush()
                if self.pending:  # CloudWatch unreachable: back off before the next try
                    time.sleep(FLUSH_SECONDS * 5)
