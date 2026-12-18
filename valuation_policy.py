"""Versioned, fail-closed valuation/entry contract for every decision surface.

Prices are research estimates until a current filed model, a fresh quote, all
four approved quality gates and the investor's own price limits agree.
"""
from __future__ import annotations
import math
from datetime import datetime, timezone

import intrinsic_value as iv

VERSION = "4.2.0"  # Earlier approvals could override low scenario confidence.
FILING_AGE = 135
QUOTE_AGE = 3


def number(x):
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def positive(x):
    n = number(x)
    return n if n is not None and n > 0 else None


def model_contract(point, full, decision, *, today=None):
    """Separate the model's research prices from permission to deploy capital."""
    p, f, d = point or {}, full or {}, decision or {}
    inp = f.get("inputs") or {}
    today = today or datetime.now(timezone.utc).date()
    from mcff_policy import fetched_day
    price = positive(p.get("price"))
    fair, discount, hurdle_price = (positive(d.get(k)) for k in ("fair_value", "discounted_buy", "buy_below"))
    goal_price = positive(d.get("entry_20"))
    expected = number(d.get("expected"))
    h = number(d.get("effective_hurdle", d.get("hurdle")))
    candidates = [x for x in (discount, hurdle_price) if x is not None]
    # Keep the configured value-zone ceiling as an additional restriction,
    # never as a substitute for discounted value and the return hurdle.
    configured = positive(p.get("configured_accumulation_high"))
    if fair and isinstance(p.get("zone_settings"), dict):
        try:
            configured = fair * (1 - iv.zones(p["zone_settings"])["gradual"])
        except ValueError:
            configured = None
    if configured is not None:
        candidates.append(configured)
    ceiling = min(candidates) if discount and hurdle_price else None
    gaps = []
    if p.get("hypothetical"):
        gaps.append("EDITED_SCENARIO_RESEARCH_ONLY")
    if not (p.get("model_version") == iv.VERSION and p.get("model_id") is not None
            and p.get("model_id") == f.get("id")):
        gaps.append("MODEL_REVISION_UNVERIFIED")
    if not (inp.get("filed_basis") is True and inp.get("share_basis_verified") is True
            and inp.get("currency") == "USD" and inp.get("method") == p.get("method")
            and not inp.get("missing") and p.get("financial_current") is True
            and iv.recent(fetched_day(p.get("as_of")), today, FILING_AGE)):
        gaps.append("FILING_OR_SHARE_BASIS_UNVERIFIED")
    if (inp.get("financial_consistency") or {}).get("blocking"):
        gaps.append("FINANCIAL_RECONCILIATION_REQUIRED")
    if (d.get("confidence") or {}).get("level") not in ("medium", "high"):
        gaps.append("VALUATION_CONFIDENCE_LOW")
    spread = number(d.get("spread"))
    if spread is None or spread > .35:
        gaps.append("VALUATION_CROSSCHECK_INSUFFICIENT")
    if not any(m.get("key") in ("owner", "ptbv") for m in d.get("methods") or []):
        gaps.append("NO_DISTINCT_VALUATION_CROSSCHECK")
    if not ((d.get("projection") or {}).get("available") is True
            and d.get("return_basis") == "projection" and expected is not None
            and h is not None and 0 < h < 1 and fair and ceiling):
        gaps.append("PROJECTED_RETURN_UNAVAILABLE")
    model_ready = not gaps
    if not (price and p.get("decision_current") is True and iv.recent(fetched_day(p.get("price_as_of")), today, QUOTE_AGE)):
        gaps.append("QUOTE_NOT_CURRENT")
    quote_ready = "QUOTE_NOT_CURRENT" not in gaps
    if model_ready and quote_ready:
        if price > ceiling + 1e-8:
            gaps.append("ABOVE_MODEL_CEILING")
        if expected < h - 1e-8:
            gaps.append("RETURN_BELOW_HURDLE")
    return {"version": VERSION, "model_ready": model_ready, "quote_ready": quote_ready,
            "price_eligible": model_ready and quote_ready and not gaps,
            "reason_codes": gaps, "model_reason_codes": gaps, "model_ceiling": ceiling if model_ready else None,
            "fair_value": fair, "discounted_buy": discount, "entry_20": goal_price,
            "hurdle_price": hurdle_price, "hurdle": h, "expected_return": expected,
            "expected_10y": number(d.get("expected_10y")), "scenario_returns": d.get("scenario_returns") or {},
            "price": price, "price_as_of": p.get("price_as_of"), "financial_as_of": p.get("as_of"),
            "model_version": p.get("model_version"), "model_id": p.get("model_id"),
            "financial_revision": p.get("financial_revision"), "return_basis": d.get("return_basis")}


def authorize(contract, quality, *, low=None, high=None, today=None):
    """Apply current quality and personal buy range without altering fair value."""
    c = dict(contract or {})
    reasons = list(c.get("model_reason_codes") or [])
    if c.get("version") != VERSION:
        reasons.append("CANONICAL_VALUATION_MISSING")
    from mcff_policy import fetched_day
    today = today or datetime.now(timezone.utc).date()
    if not iv.recent(fetched_day(c.get("price_as_of")), today, QUOTE_AGE):
        reasons.append("QUOTE_NOT_CURRENT")
        c["quote_ready"] = False
    if not iv.recent(fetched_day(c.get("financial_as_of")), today, FILING_AGE):
        reasons.append("FILING_OR_SHARE_BASIS_UNVERIFIED")
        c["model_ready"] = False
    lo, hi, price, model = positive(low), positive(high), positive(c.get("price")), positive(c.get("model_ceiling"))
    valid_zone = hi is not None and (low is None or lo is not None and lo <= hi)
    ceiling = min(hi, model) if valid_zone and model else None
    if quality != "Qualifies":
        reasons.append("MCFF_NOT_QUALIFIED")
    if not valid_zone:
        reasons.append("PERSONAL_ZONE_MISSING_OR_INVALID")
    elif ceiling is not None:
        if lo is not None and lo > ceiling:
            reasons.append("ZONES_DO_NOT_OVERLAP")
        elif price is not None and lo is not None and price < lo:
            reasons.append("BELOW_PERSONAL_FLOOR")
        elif price is not None and price > ceiling + 1e-8:
            reasons.append("ABOVE_PERSONAL_OR_MODEL_CEILING")
    ready = c.get("version") == VERSION and c.get("model_ready") is True and c.get("quote_ready") is True
    allowed = bool(ready and c.get("price_eligible") is True and ceiling and price and not reasons)
    return {**c, "quality": quality, "investor_low": lo, "investor_high": hi,
            "entry_ceiling": ceiling, "buy_allowed": allowed,
            "reason_codes": list(dict.fromkeys(reasons))}

def verified_entry(contract, price, *, today=None):
    """Validate an existing permission again at consumption; never promote a withheld one."""
    c = contract or {}
    if c.get("buy_allowed") is not True or positive(price) is None or positive(price) != c.get("price"):
        return False
    auth = authorize(c, c.get("quality"), low=c.get("investor_low"),
                     high=c.get("investor_high"), today=today)
    return auth["buy_allowed"] and auth["entry_ceiling"] == c.get("entry_ceiling")


def alert_target(contract, desired=None):
    """A price alert may follow a verified personal ceiling, never exceed it."""
    c = contract or {}
    cap = positive(c.get("entry_ceiling"))
    floor = positive(c.get("investor_low"))
    from mcff_policy import fetched_day
    today = datetime.now(timezone.utc).date()
    if not (iv.recent(fetched_day(c.get("price_as_of")), today, QUOTE_AGE)
            and iv.recent(fetched_day(c.get("financial_as_of")), today, FILING_AGE)
            and c.get("version") == VERSION and c.get("model_ready") is True and c.get("quote_ready") is True
            and c.get("quality") == "Qualifies" and cap):
        return None
    if desired is not None:
        target = positive(desired)
        if target is None:
            return None
        cap = min(cap, target)
    cap = math.floor(cap * 100) / 100
    return cap if cap > 0 and (floor is None or floor <= cap) else None
