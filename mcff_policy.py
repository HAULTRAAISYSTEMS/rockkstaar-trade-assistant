"""Eligibility of investor-reviewed M.C.F.F. evidence. No provider or database calls."""
from datetime import date, datetime
import hashlib
import json
import math
import re
from urllib.parse import urlsplit

JUDGED = ("moat", "ceo", "future")
REVIEW_DAYS = 92
REVIEW_FIELDS = ("score", "evidence", "risks", "sources", "confidence", "verified_on",
                 "drafted_by_ai", "drafted_by_data")


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def day(value):
    try:
        parsed = date.fromisoformat(value)
        return parsed if parsed.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def fetched_day(value):
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except (TypeError, ValueError):
        return None


def current(value, today=None):
    d = day(value)
    return d is not None and 0 <= ((today or date.today()) - d).days <= REVIEW_DAYS


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     default=str).encode()).hexdigest()


def revision(gate, entry, basis):
    """Bind a decision to the exact text, references, grade and financial context."""
    return digest([gate, {k: entry.get(k) for k in REVIEW_FIELDS}, basis])


def draft_id(user, ticker, gate, entry, basis):
    return digest([user, ticker, revision(gate, entry, basis), entry.get("approval")])


def source_url(value):
    if not isinstance(value, str) or re.search(r"[\s\\]", value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (parts.scheme in ("https", "http") and parts.username is None and
                re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host) and
                parts.path.strip("/") and len(value) <= 400):
            return value
    except ValueError:
        pass
    return None


def evidence_issue(entry, *, latest=None, today=None):
    score = number(entry.get("score"))
    if score is None or not 0 <= score <= 10:
        return "Choose a score from 0 to 10."
    claim = entry.get("evidence")
    if (not isinstance(claim, str) or len(claim.split()) < 3 or
            re.search(r"\b(placeholder|not researched|no evidence provided)\b", claim, re.I)):
        return "Write a specific reason for this score."
    sources = entry.get("sources")
    if not isinstance(sources, list) or not any(
            isinstance(s, dict) and source_url(s.get("url")) for s in sources):
        return "Cite a supporting document with a full web address."
    verified = entry.get("verified_on")
    if not current(verified, today):
        return "Enter the date you checked the evidence within the last 92 days."
    if latest and verified < latest:
        return "Review the newer filing or earnings release and update the verification date."
    return None


def review_issue(gate, entry, basis, latest=None, today=None):
    if entry.get("origin") != "investor":
        return "Awaiting your confirmation."
    issue = evidence_issue(entry, latest=latest, today=today)
    if issue:
        return issue
    if not basis or entry.get("approval") != revision(gate, entry, basis):
        return "Review and confirm this score against the current evidence."
    return None


def confirm(gate, entry, basis, latest=None):
    issue = evidence_issue(entry, latest=latest)
    if issue or not basis:
        raise ValueError(issue or "Current financial evidence is unavailable.")
    return {**entry, "origin": "investor", "approval": revision(gate, entry, basis)}
