"""FMP earnings-calendar transport: stable first, legacy only if warranted."""

STABLE = "https://financialmodelingprep.com/stable/earnings-calendar"
LEGACY = "https://financialmodelingprep.com/api/v3/earning_calendar"


def fetch(get, key, start, end):
    """Return (rows or None, reason). A valid empty list is not an error."""
    if not key:
        return None, "no FMP_API_KEY"
    for url in (STABLE, LEGACY):
        params = {"from": start, "to": end, "apikey": key}
        try:
            resp = get(url, params=params, timeout=10)
            code = resp.status_code
        except Exception as exc:
            code = getattr(exc, "provider_status", None)
            if code not in (402, 403, 404, 410):
                return None, f"FMP HTTP {code}" if code else f"FMP network error ({type(exc).__name__})"
        if code in (402, 403, 404, 410) and url == STABLE:
            continue
        if code != 200:
            return None, f"FMP HTTP {code}"
        try:
            payload = resp.json()
        except (ValueError, TypeError):
            return None, "FMP unreadable response"
        if isinstance(payload, list):
            if any(not isinstance(row, dict) for row in payload):
                return None, "FMP invalid calendar rows"
            return payload, ""
        # Never render/log a provider's arbitrary error body, including keys.
        if url == STABLE and isinstance(payload, dict):
            message = str(payload.get("Error Message") or payload.get("message") or "").lower()
            if any(term in message for term in ("premium", "subscription", "exclusive", "not available", "not found")):
                continue
        return None, "FMP refused calendar response"
    return None, "FMP calendar unavailable"
