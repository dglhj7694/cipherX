"""Handle transient SQLite cache contention during concurrent market downloads."""
from functools import wraps
import time


def retry_cache_lock(fetch):
    @wraps(fetch)
    def wrapped(*args, **kwargs):
        for delay in (0.25, 1.0, None):
            try:
                return fetch(*args, **kwargs)
            except Exception as exc:
                if delay is None or "database is locked" not in str(exc).lower():
                    raise
                time.sleep(delay)

    return wrapped
