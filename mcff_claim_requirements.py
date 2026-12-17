"""Structural evidence requirements, not independent truth verification.

Apply to fresh research contracts only. Peer evidence may include another
issuer's filing exclusively for the comparative moat criterion.
"""
from datetime import date
import re
from mcff_policy import day, number

METRICS = {"roic", "roe", "roa", "operating_margin", "gross_margin", "fcf_margin"}


def peer_comparison(raw, issuer, found, own_urls):
    c = raw.get("peer_comparison")
    if not isinstance(c, dict):
        return None
    ticker = str(c.get("peer_ticker") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,14}", ticker) or not issuer or ticker == str(issuer).upper():
        return None
    metric = c.get("metric")
    end, peer_end = day(c.get("issuer_period_end")), day(c.get("peer_period_end"))
    start, peer_start = day(c.get("issuer_period_start")), day(c.get("peer_period_start"))
    a, b = number(c.get("issuer_value_pct")), number(c.get("peer_value_pct"))
    own, other = c.get("issuer_url"), c.get("peer_url")
    if (not isinstance(metric, str) or metric not in METRICS or a is None or b is None or not all((start, peer_start, end, peer_end))
            or end > date.today() or peer_end > date.today()
            or (end - start).days < 1000 or (peer_end - peer_start).days < 1000
            or abs((start - peer_start).days) > 100 or abs((end - peer_end).days) > 100
            or not isinstance(own, str) or not isinstance(other, str) or own == other
            or own not in own_urls or other not in found):
        return None
    # Percentages are AI-reported even when supplied with matching source URLs.
    return {"peer_ticker": ticker, "metric": metric, "issuer_value_pct": a,
            "peer_value_pct": b, "issuer_period_start": start.isoformat(),
            "issuer_period_end": end.isoformat(), "peer_period_start": peer_start.isoformat(),
            "peer_period_end": peer_end.isoformat(), "issuer_url": own, "peer_url": other}


def ceo_identity(raw, claim):
    name = raw.get("ceo_name")
    since = raw.get("ceo_since")
    if not isinstance(name, str) or not isinstance(since, str):
        return False
    name, since = name.strip(), since.strip()
    # Require a named person plus a dated tenure, both visible in the claim.
    yr = since[:4]
    return (2 <= len(name.split()) <= 8 and yr.isdigit() and 1900 <= int(yr) <= date.today().year
            and name.casefold() in claim.casefold() and yr in claim)
