"""Start the schema without letting one slow lock crash the deploy.

During a deploy the old instance, the new instance's two workers and the
cron job can all touch the database at once, and a schema statement can wait
longer than the 30 s lock timeout. Production used to re-raise that error, so
the new instance exited and Render restarted it into the same wait.

A lock wait is a timing problem, not a broken schema. So: retry a few times,
and if it still cannot get the lock but the core tables are already there,
serve with a loud error and keep retrying in the background. Any other kind of
error, or a database with no tables yet, still stops the start.
"""
from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

# 55P03 lock not available, 57014 statement cancelled (timeout),
# 40P01 deadlock, 40001 serialization failure.
TRANSIENT_CODES = {"55P03", "57014", "40P01", "40001"}


def is_transient(exc: BaseException) -> bool:
    code = getattr(exc, "pgcode", None)
    return code in TRANSIENT_CODES or type(exc).__name__ in {"LockNotAvailable", "QueryCanceled", "DeadlockDetected"}


def run(init, *, schema_present, production, attempts=4, wait=6.0, sleep=time.sleep, log=logger) -> str:
    """Returns "ok" or "degraded"; raises when the start must stop."""
    last = None
    for i in range(attempts):
        try:
            init()
            return "ok"
        except Exception as exc:
            last = exc
            if not is_transient(exc):
                raise
            log.warning("schema start attempt %d/%d waited on a database lock: %s", i + 1, attempts, exc)
            if i + 1 < attempts:
                sleep(wait * (i + 1))
    if production and not schema_present():
        raise last
    log.error("schema start could not get its locks after %d tries (%s); serving with the existing "
              "tables and retrying in the background", attempts, last)
    return "degraded"


def retry_in_background(init, *, every=60.0, tries=30, sleep=time.sleep, log=logger):
    """Keep trying the schema until it goes through, so a missed statement is
    applied as soon as the lock frees. Returns the started thread."""
    def loop():
        for _ in range(tries):
            sleep(every)
            try:
                init()
                log.info("schema start finished in the background")
                return
            except Exception as exc:
                log.warning("background schema retry: %s", exc)
        log.error("schema start still incomplete after %d background tries", tries)
    t = threading.Thread(target=loop, name="schema-retry", daemon=True)
    t.start()
    return t
