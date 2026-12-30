import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    """In-memory sliding-window rate limiter keyed by (bucket, client key)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._hits = defaultdict(deque)
        self._limits = {}

    def configure(self, bucket, limit, window_seconds):
        self._limits[bucket] = (limit, window_seconds)

    def allow(self, bucket, key):
        limit_and_window = self._limits.get(bucket)
        if limit_and_window is None:
            return True
        limit, window_seconds = limit_and_window
        now = self._clock()
        with self._lock:
            hits = self._hits[(bucket, key)]
            cutoff = now - window_seconds
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True

    def reset(self):
        with self._lock:
            self._hits.clear()
