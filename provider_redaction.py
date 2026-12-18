"""Keep provider credentials out of diagnostics, without altering HTTP requests."""
import logging
import os
import re
from urllib.parse import quote, quote_plus

# Also covers URLs embedded in reprs, exceptions and tracebacks.
_PARAM = re.compile(r"(?i)(\b(?:api[_-]?key|token|access[_-]?token|refresh[_-]?token|client[_-]?secret|authorization|apca-api-secret-key|apca-api-key-id)\b[\"']?\s*[:=]\s*[\"']?)(?:Bearer\s+)?([^\s&\#\"',;<>}\]]+)")
_BEARER = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")
_ENV = re.compile(r"(?:API_KEY|API_SECRET|ACCESS_TOKEN|REFRESH_TOKEN|CLIENT_SECRET|SECRET_KEY|API_KEY_ID|API_SECRET_KEY|AUTH_TOKEN)$")


def redact(value):
    text = str(value)
    text = _PARAM.sub(r"\1[REDACTED]", text)
    text = _BEARER.sub(r"\1[REDACTED]", text)
    for name, secret in os.environ.items():
        if _ENV.search(name) and len(secret) >= 8:
            for encoded in {secret, quote(secret, safe=""), quote_plus(secret)}:
                text = text.replace(encoded, "[REDACTED]")
    return text


def install():
    """Sanitize formatted records before any handler (incl. Gunicorn) sees them."""
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_provider_redaction", False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        try:
            original = record.getMessage()
            cleaned = redact(original)
            if cleaned != original:
                record.msg, record.args = cleaned, ()
            if record.exc_info:
                trace = logging.Formatter().formatException(record.exc_info)
                clean_trace = redact(trace)
                if clean_trace != trace:
                    record.exc_text, record.exc_info = clean_trace, None
            if record.stack_info:
                record.stack_info = redact(record.stack_info)
        except Exception:
            # Logging must never become an application failure.
            pass
        return record

    factory._provider_redaction = True
    logging.setLogRecordFactory(factory)
