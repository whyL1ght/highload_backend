"""Three small resilience helpers: retry with pause, circuit breaker.
(Timeouts are set on the clients themselves: Redis, Postgres, Kafka.)"""
import threading
import time


def retry(fn, attempts=3, pause=0.05):
    """Call fn(). On error wait `pause` seconds (doubles each time) and try again."""
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(pause * (2 ** i))


class CircuitOpen(Exception):
    pass


class CircuitBreaker:
    """CLOSED -> (N failures in a row) -> OPEN -> (after reset_after s) -> HALF-OPEN
    HALF-OPEN lets one call through: success -> CLOSED, failure -> OPEN again."""

    def __init__(self, max_failures=5, reset_after=10.0):
        self.max_failures = max_failures
        self.reset_after = reset_after
        self.failures = 0
        self.opened_at = 0.0
        self.lock = threading.Lock()

    @property
    def state(self):
        if self.failures < self.max_failures:
            return "closed"
        if time.time() - self.opened_at >= self.reset_after:
            return "half-open"
        return "open"

    def record_success(self):
        with self.lock:
            self.failures = 0

    def record_failure(self):
        with self.lock:
            self.failures += 1
            if self.failures >= self.max_failures:
                self.opened_at = time.time()

    def call(self, fn):
        with self.lock:
            if self.state == "open":
                raise CircuitOpen()
            if self.state == "half-open":
                self.opened_at = time.time()  # only one probe per period
        try:
            result = fn()
        except Exception:
            with self.lock:
                self.failures += 1
                if self.failures >= self.max_failures:
                    self.opened_at = time.time()
            raise
        with self.lock:
            self.failures = 0
        return result
