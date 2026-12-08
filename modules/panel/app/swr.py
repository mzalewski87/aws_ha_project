"""Stale-while-revalidate snapshots of slow reads (firewall XML API, AWS APIs).

A page must never wait for a firewall: it renders at once and its data arrives as JSON. A snapshot
serves the last answer instantly and, once it is older than max_age, rebuilds it in the background
(one build at a time). Only the very first read, with nothing to show yet, waits for a build, and
concurrent first readers share that one build instead of each starting their own.
"""
import json
import threading
import time


class Snapshot:
    def __init__(self, build, max_age, name="snapshot"):
        self.build, self.max_age, self.name = build, max_age, name
        self._lock = threading.Lock()   # held while a build runs
        self._snap = (None, 0.0)   # (answer, time built), swapped as one tuple

    @property
    def refreshing(self):
        return self._lock.locked()

    def peek(self):
        """(data, ts) without ever triggering a build; (None, 0.0) before the first one."""
        return self._snap

    def fresh(self):
        data, ts = self._snap
        return data is not None and time.time() - ts < self.max_age

    def clear(self):
        """Forget the answer (e.g. it proved wrong); the next read builds again."""
        self._snap = (None, 0.0)

    def _run(self):
        try:
            self._snap = (self.build(), time.time())
        except Exception as exc:  # noqa: BLE001 - keep serving the previous answer
            print(json.dumps({"event": "snapshot_error", "name": self.name,
                              "error": f"{type(exc).__name__}: {exc}"[:300]}), flush=True)
        finally:
            self._lock.release()

    def refresh_async(self):
        """Start a background build unless one is running or the answer is fresh. True if started."""
        if self.fresh() or not self._lock.acquire(blocking=False):
            return False
        threading.Thread(target=self._run, name=f"swr-{self.name}", daemon=True).start()
        return True

    def get(self, wait=True, timeout=60):
        """The current answer. Stale: returned as is while a background build refreshes it.
        Nothing yet: wait=True waits (up to timeout s) for a build, wait=False returns None."""
        return self._get(wait, timeout)[0]

    def _get(self, wait, timeout):
        snap = self._snap
        if snap[0] is not None:
            if not self.fresh():
                self.refresh_async()
            return snap
        if not wait:
            self.refresh_async()
            return snap
        if self._lock.acquire(timeout=timeout):   # a build by another reader ends -> we get the lock
            if self._snap[0] is not None:
                self._lock.release()
            else:
                self._run()                         # releases the lock
        return self._snap

    def doc(self, wait=True):
        """The answer with its age, for a JSON endpoint: {..., ts, age, refreshing}."""
        data, ts = self._get(wait, 60)
        out = dict(data) if isinstance(data, dict) else {"data": data}
        out.update(ts=ts or None, age=round(time.time() - ts, 1) if ts else None, refreshing=self.refreshing)
        return out


def parallel(fn, items, timeout=30):
    """fn(item) for every item at once; results in order, None where fn failed or ran too long."""
    out = [None] * len(items)

    def work(i, item):
        try:
            out[i] = fn(item)
        except Exception:  # noqa: BLE001 - the caller decides what a missing answer means
            out[i] = None
    ts = [threading.Thread(target=work, args=(i, it), daemon=True) for i, it in enumerate(items)]
    for t in ts:
        t.start()
    end = time.time() + timeout
    for t in ts:
        t.join(max(0.0, end - time.time()))
    return list(out)
