"""Tradestaar adapters for the intrinsic model and its Intelligence Hub snapshots."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import re
from statistics import median, quantiles

import business_type
import intel_hub as hub
import intrinsic_value as iv
import financial_consistency as consistency
import dollar_value
from valuation_history import split_since_filing

KIND = "intrinsic"
logger = logging.getLogger(__name__)
PRICE_MAX_AGE = 7
ACTION_QUOTE_MAX_AGE = 3
ACTION_FILING_MAX_AGE = 135
FILING_MAX_AGE = 200
METHOD_NAMES = {"fcff": "Enterprise DCF · FCFF", "residual_income": "Residual income · common equity",
                "ddm": "Dividend discount · common distributions", "unsupported": "Specialized valuation required"}
ZONE_SETTING = "intrinsic.value.zone_rules"


def _total(rows, key):
    values = [iv.number(r.get(key)) for r in rows]
    return sum(values) if rows and all(v is not None for v in values) else None


def _currency(row):
    # The original Hub SEC parser also selected USD facts, but its older
    # cache entries did not persist that unit.
    return row.get("currency") or ("USD" if row.get("source") == "SEC XBRL" else None)


def _young_growth(rows):
    """Latest quarter's revenue against the same quarter a year earlier, from filed rows."""
    if not rows:
        return None
    last = rows[-1]
    end, rev = iv.day(last.get("period_end")), iv.positive(last.get("revenue"))
    if not end or not rev:
        return None
    for r in reversed(rows[:-1]):
        d, prior = iv.day(r.get("period_end")), iv.positive(r.get("revenue"))
        if d and prior and 330 <= (end - d).days <= 400:
            return iv.clamp(rev / prior - 1, -.50, .80)
    return None


def _four(rows):
    tail = rows[-4:]
    dates = [iv.day(r.get("period_end")) for r in tail]
    if (len(tail) == 4 and all(dates) and all(70 <= (b - a).days <= 115 for a, b in zip(dates, dates[1:]))
            and len({r.get("source") for r in tail}) == 1
            and len({_currency(r) for r in tail}) == 1):
        return tail
    return []


def _basis_growth(current, previous, basis):
    if basis == "shares" and split_since_filing(previous, current) != 1:
        return None
    return iv.growth(current, previous)


def _guide(release, tail, period_end):
    release_end, filed_end = iv.day(release.get("period_end")), iv.day(period_end)
    if not tail or not release_end or not filed_end:
        return None
    lead = (release_end - filed_end).days
    if lead != 0 and not 70 <= lead <= 115:
        return None
    comparable = tail[0] if lead == 0 else tail[1]
    for item in release.get("guidance") or []:
        text = item.get("text") or ""
        mid = iv.positive(item.get("mid"))
        if item.get("metric") == "revenue" and mid and re.search(r"\bnext (?:fiscal )?quarter\b", text, re.I):
            rate = iv.growth(mid, iv.number(comparable.get("revenue")))
            if rate is not None and -.50 <= rate <= .65:
                return {"growth": rate, "text": text, "url": release.get("url"), "period": "Next fiscal quarter"}
    return None


def _annual(fund):
    out = []
    shares = (fund.get("capital") or {}).get("diluted_shares") or []
    for i, row in enumerate(fund.get("history") or []):
        fcf, rev = iv.number(row.get("fcf_num")), iv.number(row.get("revenue_num"))
        cfo, capex = iv.number(row.get("cfo_num")), iv.number(row.get("capex_num"))
        fcf = cfo - abs(capex) if cfo is not None and capex is not None else fcf
        out.append({"period_end": row.get("period_end"), "revenue": rev, "cfo": cfo,
                    "capex": abs(capex) if capex is not None else None,
                    "fcf": fcf,
                    "fcf_margin": iv.ratio(fcf, rev),
                    "earnings": iv.number(row.get("net_income_num")), "eps": iv.number(row.get("eps_num")),
                    "shares": iv.positive(shares[i]) if i < len(shares) else None})
    for i, row in enumerate(out):
        previous = out[i + 1] if i + 1 < len(out) else {}
        end, earlier = iv.day(row.get("period_end")), iv.day(previous.get("period_end"))
        comparable = end and earlier and 330 <= (end - earlier).days <= 400
        row.update({f"{k}_growth": _basis_growth(row[k], previous.get(k) if comparable else None, k)
                    for k in ("revenue", "fcf", "earnings", "shares")})
    return out


def _visa_total(row):
    evidence = row.get("converted_shares") or {}
    url = row.get("url") or ""
    end = row.get("period_end") or ""
    if (evidence.get("basis") == "v:SharesOutstandingAsConvertedBasis"
            and re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/1403161/\d{18}/", url)
            and evidence.get("url") == url + "v-" + end.replace("-", "") + ".htm"
            and evidence.get("as_of") == end and evidence.get("filed") == row.get("filed")):
        return evidence
    return {}


def _cover_share_basis(ticker, row, bars, today):
    """Reconcile a dated SEC count with the split history of the USD listing."""
    from data_fetcher import _yahoo_sym

    evidence = row.get("cover_shares") or {}
    evidence = {**evidence, "source": "SEC filing cover page"}
    if ticker == "V":
        evidence = {**_visa_total(row), "source": "SEC as-converted Class A shares (all classes)"}
    # These issuers' common classes share the same per-share economic rights.
    # Consolidated share facts aggregate the classes; a single-class count would
    # understate the enterprise's equity denominator.
    if not evidence.get("value") and ticker in {"PLTR", "GOOG", "GOOGL"}:
        evidence = {"value": row.get("common_shares"), "as_of": row.get("period_end"),
                    "filed": row.get("filed"), "source": "SEC consolidated common shares (all classes)"}
    bars = bars or {}
    shares = iv.positive(evidence.get("value"))
    as_of = iv.day(evidence.get("as_of"))
    # A fiscal year-end can fall more than 135 days after the last 10-Q
    # measurement. Retain a split-checked, same-period count for research
    # only. The decision freshness and confidence gates remain stricter.
    limit = FILING_MAX_AGE if as_of and as_of == iv.day(row.get("period_end")) else ACTION_FILING_MAX_AGE
    if (not shares or not iv.recent(as_of, today, limit) or not iv.recent(evidence.get("filed"), today, ACTION_FILING_MAX_AGE)
            or bars.get("symbol") != _yahoo_sym(ticker) or bars.get("currency") != "USD"
            or not isinstance(bars.get("splits"), list)):
        return None

    def session(ts):
        value = iv.positive(ts)
        return datetime.fromtimestamp(value, timezone.utc).date() if value and value < 4_000_000_000 else None

    timestamps = bars.get("timestamps") or []
    if not timestamps or not session(timestamps[0]) or session(timestamps[0]) > as_of or not iv.recent(
            session(timestamps[-1]), today, PRICE_MAX_AGE):
        return None
    split_factor = 1.0
    for event in bars["splits"]:
        day = session(event.get("date"))
        if day is None:
            return None
        if as_of < day <= today:
            factor = iv.ratio(iv.positive(event.get("numerator")), iv.positive(event.get("denominator")))
            if factor is None:
                return None
            shares *= factor
            split_factor *= factor
    return {"value": shares, "as_of": evidence["as_of"],
            "source": evidence["source"] + (" · adjusted for subsequent reported splits" if split_factor != 1 else "")}


def _fiscal_cycle(fund, as_of):
    """Use the newest consecutive, comparable SEC annual cash-flow statements."""
    end = iv.day(as_of)
    sample = []
    for row in fund.get("business_history") or []:
        date = iv.day(row.get("period_end"))
        rev = iv.positive(row.get("revenue"))
        cfo, capex = iv.number(row.get("cfo")), iv.number(row.get("capex"))
        if not date or not end or date > end or not rev or cfo is None or capex is None:
            continue
        if sample and not 330 <= (iv.day(sample[-1]["date"]) - date).days <= 400:
            break
        fcf = cfo - abs(capex)
        sample.append({"date": date.isoformat(), "revenue": rev, "fcf": fcf, "margin": fcf / rev,
                       "operating_margin": iv.ratio(iv.number(row.get("operating_income")), rev),
                       "shares": iv.positive(row.get("diluted_shares"))})
        if len(sample) == 7:
            break
    if len(sample) < 4 or (end - iv.day(sample[0]["date"])).days > 460:
        return None
    growth = [new["revenue"] / old["revenue"] - 1 for new, old in zip(sample, sample[1:])]
    return {"years": sample, "growth": quantiles(growth, n=4, method="inclusive"),
            "cash_margin": quantiles([r["margin"] for r in sample], n=4, method="inclusive")}


def _sales_mix(fund, today):
    mix = fund.get("sales_mix") or {}
    rows = mix.get("history") or []
    if len(rows) < 3 or not iv.recent(rows[0]["period_end"], today, 460):
        return None
    dates = [iv.day(row["period_end"]) for row in rows[:3]]
    if not all(dates) or not all(330 <= (a - b).days <= 400 for a, b in zip(dates, dates[1:])):
        return None
    recent, _, first = rows[:3]
    rates = {key: (recent[key] / first[key])**.5 - 1 for key in ("product", "services")}
    return {"period_end": recent["period_end"], "filed": mix["filed"], "source": mix["source"], "reported": recent,
            "service_share": recent["services"] / (recent["services"] + recent["product"]),
            "historical_growth": rates, "history": rows[:3]}


def cash_flow_cross_check(ticker, data, bars, price, today):
    """Apply the issuer's median fiscal year-end P/FCF to typical annual FCF."""
    from data_fetcher import _yahoo_sym
    from valuation_history import close_on_or_before

    bars = bars or {}
    cycle = data.get("cycle") or {}
    sample = cycle.get("years") or []
    if (data["method"] != "fcff" or data["missing"] or not sample or data["share_source"] is None
            or bars.get("intrinsic_source") != "Yahoo" or bars.get("data_granularity") != "1d"
            or bars.get("symbol") != _yahoo_sym(ticker) or bars.get("currency") != "USD"
            or not isinstance(bars.get("splits"), list)):
        return None
    # All annual diluted counts come from one filing. Skip the comparison
    # if the current quote share basis has moved substantially since then.
    latest_shares = sample[0]["shares"]
    if not latest_shares or not .75 <= data["shares"] / latest_shares <= 1.25:
        return None
    def split_day(event):
        stamp = iv.positive(event.get("date"))
        return datetime.fromtimestamp(stamp, timezone.utc).date() if stamp and stamp < 4_000_000_000 else None

    splits = [split_day(event) for event in bars["splits"]]
    if None in splits or any(iv.day(sample[0]["date"]) < split <= today for split in splits):
        return None
    observations = []
    for row in sample:
        close = iv.positive(close_on_or_before(bars, (iv.day(row["date"]) + timedelta(days=1)).isoformat()))
        if close and row["shares"] and .75 <= row["shares"] / latest_shares <= 1.25 and row["fcf"] > 0:
            observations.append({"date": row["date"], "multiple": close * row["shares"] / row["fcf"]})
    normalized = cycle["cash_margin"][1] * data["revenue"]
    if len(observations) < 3 or normalized <= 0:
        return None
    multiples = [r["multiple"] for r in observations]
    typical = median(multiples)
    return {"value": typical * normalized / data["shares"], "normalized_fcf": normalized,
            "margin": cycle["cash_margin"][1], "multiple": typical, "low": min(multiples), "high": max(multiples),
            "current_multiple": price * data["shares"] / normalized if iv.positive(price) else None,
            "observations": observations}


def inputs(ticker, fund, quarters, release, *, today, bars=None):
    fund, quarters, release = fund or {}, quarters or {}, release or {}
    capital = fund.get("capital") or {}
    rows = sorted((r for r in quarters.get("quarters", []) if not r.get("release_only")),
                  key=lambda r: r.get("period_end") or "")
    tail = _four(rows)
    latest = rows[-1] if rows else {}
    assessment = consistency.audit(fund, tail)
    fund = consistency.masked(fund, assessment)
    historical = _annual(fund)
    industry = str(fund.get("industry") or "").lower()
    sector = str(fund.get("sector") or "").lower()
    business = fund.get("business_type") or business_type.classify(ticker, sector, industry)
    method = business_type.valuation_method(ticker, fund)
    if (not fund or fund.get("error")) and not tail:
        method = "unsupported"

    missing, notes = [], []
    if consistency.note(assessment):
        notes.append(consistency.note(assessment))
    cover = _cover_share_basis(ticker, latest, bars, today)
    filed_basis = bool(tail and all(r.get("source") == "SEC XBRL" and _currency(r) == "USD"
                                   and r.get("url") for r in tail))
    filed_shares = iv.positive(latest.get("common_shares")) if filed_basis else None
    filed_source = "SEC common shares on the reporting basis"
    if ticker == "V":
        # Never substitute one class or a vendor count for the converted total.
        filed_shares = iv.positive(_visa_total(latest).get("value")) if filed_basis else None
        filed_source = "SEC as-converted Class A shares (all classes)"
        if not filed_shares:
            cover = None
        elif not cover and (bars or {}).get("splits"):
            # Known split events with insufficient history cannot be ignored.
            filed_shares = None
    class_evidence = latest.get("class_count") if ticker != "V" and not filed_shares and not cover else None
    if class_evidence and filed_basis:
        # Reconcile two independent dates and EPS. Keep this research-only
        # until equal economic rights have been independently established.
        cover = _cover_share_basis(ticker, dict(latest, cover_shares=class_evidence), bars, today)
        if cover:
            cover["source"] = "SEC common classes combined · equal economics assumed"
            notes.append("The share count sums disclosed common classes. Equal per-share economics require review.")
        else:
            missing.append("Split history to reconcile the reported share classes")
    if filed_basis and ticker != "V" and not cover and not filed_shares and not class_evidence:
        # If split history is temporarily unavailable, allow the period-end
        # count for research only when the EPS denominator corroborates it.
        e = latest.get("cover_shares") or {}
        count, avg = iv.positive(e.get("value")), iv.positive(latest.get("diluted_shares"))
        if (count and avg and .95 <= count / avg <= 1.05 and e.get("as_of") == latest.get("period_end")
                and e.get("filed") == latest.get("filed") and iv.recent(e.get("as_of"), today, FILING_MAX_AGE)
                and iv.recent(e.get("filed"), today, ACTION_FILING_MAX_AGE)
                and not (bars or {}).get("splits") and (bars or {}).get("symbol") in (ticker, None)
                and (bars or {}).get("currency") in ("USD", None)):
            filed_shares = count
            filed_source = "SEC filing cover page (split check pending)"
    shares = cover["value"] if cover else filed_shares
    if shares is None and ticker != "V" and not class_evidence:
        shares = iv.positive(capital.get("current_shares"))
    if shares is None:
        missing.append("Current shares outstanding on the quote share basis")
    currency = _currency(latest)
    if currency != "USD" or fund.get("currency") not in ("USD", None):
        missing.append("USD financials with a verified USD listing/share basis")
    listing = str(fund.get("listing_type") or "").lower()
    if "adr" in listing or "depositary" in listing or str(fund.get("company_name") or "").upper().endswith((" ADR", " ADS")):
        missing.append("Verified ordinary-share to depositary-share ratio")
    if ticker == "V" and not filed_shares:
        missing.append("Visa’s total shares converted to Class A from the latest SEC filing")
    if ticker in {"SKHY", "SPCX", "BRK.B", "BRK-B", "BRK.A", "BRK-A"}:
        missing.append("A verified quoted-share denominator across the issuer’s listed share classes or depositary units")
    if not tail:
        missing.append("Four consecutive comparable reported quarters")
    end = latest.get("period_end")
    if not iv.recent(end, today, FILING_MAX_AGE):
        missing.append("Recent filed financials")
    if method == "unsupported":
        missing.append("An applicable equity valuation model and verified issuer financials")
    if ticker in {"PLTR", "GOOG", "GOOGL"} and not (cover or filed_shares):
        missing.append("Filed consolidated share count for all common classes")
    current_shares = shares
    diluted_shares = iv.positive(latest.get("diluted_shares")) if filed_basis else None
    diluted_aligned = bool(diluted_shares and current_shares and .90 <= diluted_shares / current_shares <= 1.25)
    # Compare outstanding shares to another point-in-time observation. A
    # weighted average for EPS can legitimately exclude unearned awards.
    period_count = filed_shares
    cover_matches_end = bool(ticker != "V" and cover and period_count and abs(current_shares / period_count - 1) <= .01)
    share_as_of = cover["as_of"] if cover else end if filed_shares else None
    aged = bool(share_as_of and not iv.recent(share_as_of, today, ACTION_FILING_MAX_AGE))
    if aged:
        notes.append("The share count is over 135 days old. Research only until a newer filing arrives.")
    if diluted_aligned:
        shares = max(shares, diluted_shares)
    elif cover_matches_end and diluted_shares and diluted_shares < current_shares:
        notes.append("The cover and quarter-end counts agree within 1%. The lower EPS denominator needs separate review.")
    debt, cash, equity = (iv.number(latest.get(k)) for k in ("debt", "cash", "equity"))
    cash_disclosure = None
    combined_cash = latest.get("cash_tag") == hub.COMBINED_CASH
    if combined_cash:
        evidence = latest.get("cash_disclosure") or {}
        restricted = iv.number(evidence.get("restricted"))
        if (filed_basis and cash is not None and evidence.get("period_end") == end
                and evidence.get("combined") == cash and restricted is not None and 0 <= restricted <= cash
                and isinstance(evidence.get("rounded"), bool)
                and (evidence.get("url") or "").startswith(latest["url"])):
            cash_disclosure = evidence
            cash -= restricted
            precision = "approximately " if evidence.get("rounded") else ""
            notes.append(f"Excluded {precision}${restricted / 1e6:,.1f}M of restricted cash from the reported total.")
        else:
            cash = None
    revenue, cfo, capex = (_total(tail, k) for k in ("revenue", "cfo", "capex"))
    software_capex = _total(tail, "software_capex")
    software_partial = software_capex is None and any(r.get("software_capex") is not None for r in tail)
    if capex is not None and software_capex is not None:
        capex += software_capex
    fcf = cfo - capex if cfo is not None and capex is not None and not software_partial else None
    interest = _total(tail, "cash_interest")
    interest_source = "Reported cash interest"
    if interest is None or interest < 0:
        interest = _total(tail, "interest_expense")
        interest_source = "Interest expense proxy"
    if tail and all(iv.number(r.get("debt")) == 0 for r in tail) and interest is None:
        interest, interest_source = 0, "Explicit zero reported debt throughout the trailing period"
    if interest is not None and interest < 0:
        interest = None
    tax = iv.ratio(_total(tail, "tax_expense"), _total(tail, "pretax"))
    tax_source = "Reported trailing effective rate"
    if tax is None or not 0 <= tax <= .40:
        tax, tax_source = .25, "25% model assumption"
    # Stock pay is a real cost to owners: operating cash flow adds it back as
    # "non-cash", so free cash flow overstates what owners keep. The DCF takes
    # it out again, and therefore does not also dilute the share count (that
    # would count the same cost twice).
    investment_interest = _total(tail, "investment_interest")
    reported_investments = iv.positive(latest.get("short_term_investments"))
    # Treasury investments can enter the bridge only if their income is
    # stripped from the operating projection. Retain the reported subtotals.
    ebit = _total(tail, "operating_income")
    sbc = _total(tail, "sbc")
    sbc_ok = sbc is not None and sbc >= 0
    stage_ebit = ebit if filed_basis and sbc_ok else None
    excess_investments = (reported_investments if reported_investments and
                          (stage_ebit is not None or iv.positive(investment_interest)) else None)
    interest_exclusion = investment_interest * (1 - tax) if excess_investments and investment_interest is not None else None
    finance_leases = (iv.number(latest.get("finance_lease_debt"))
                      if not re.search(r"capitallease|financelease", latest.get("debt_basis") or "", re.I) else None)
    minority = iv.number(latest.get("minority_claims"))
    fcff_before_sbc = fcf + interest * (1 - tax) if fcf is not None and interest is not None else None
    adjusted_fcff = fcff_before_sbc
    if adjusted_fcff is not None and interest_exclusion is not None:
        adjusted_fcff -= interest_exclusion
    owner_fcff = adjusted_fcff - sbc if adjusted_fcff is not None and sbc_ok else None
    # An unadjusted estimate remains visible for research when stock pay is missing.
    projection_fcff = owner_fcff if sbc_ok else adjusted_fcff
    # SEC US-GAAP cash-flow classification includes cash interest in CFO.
    # FMP's mixed filing regimes do not establish that classification.
    if method == "fcff":
        if not iv.positive(revenue) or (fcf is None and stage_ebit is None):
            missing.append("Trailing revenue, operating cash flow and capital expenditures")
        if debt is None or debt < 0 or (not combined_cash and (cash is None or cash < 0)):
            missing.append("Reported cash and total debt from the same balance-sheet date")
        if combined_cash and cash is None:
            missing.append("Restricted cash breakdown for the same reporting date")
        if stage_ebit is None and (interest is None or latest.get("source") != "SEC XBRL"):
            missing.append("US-GAAP cash-flow classification and reported interest or explicit zero debt")
        if projection_fcff is not None and projection_fcff < 0:
            notes.append("Negative starting FCFF. Positive terminal margins imply a turnaround; inspect the cash-flow projection.")
        if interest is not None and interest_source == "Interest expense proxy":
            notes.append("Interest expense approximates the cash interest in operating cash flow.")
        if sbc_ok and stage_ebit is not None:
            notes.append(f"Operating profit already includes ${sbc / 1e6:,.1f}M of trailing stock compensation. "
                         "The forecast starts from profit before interest and counts stock pay once.")
        elif sbc_ok:
            notes.append(f"Stock-based pay ({sbc / 1e9:,.2f}B over the last four quarters) is subtracted from free cash flow "
                         "as a real cost; the share count is not diluted again on top.")
        else:
            notes.append("Stock-based pay isn't in the filings read, so free cash flow is not reduced for it — "
                         "the value may be overstated for companies that pay heavily in stock.")
    dividends, earnings = (_total(tail, k) for k in ("dividends", "net_income"))
    payout_basis = "Paid common dividends"
    if method == "residual_income" and filed_basis:
        # Residual income is a common-equity calculation. Use one complete
        # dividend series for retention. DDM still requires cash payments.
        if dividends is None and _total(tail, "declared_common") is not None:
            dividends = _total(tail, "declared_common")
            payout_basis = "Declared common dividends"
            notes.append("Retention uses four quarters of declared common dividends.")
        if dividends is None and shares and all(
                iv.positive(r.get("basic_shares")) and .90 <= r["basic_shares"] / shares <= 1.10
                and iv.number(r.get("declared_dps")) is not None and r["declared_dps"] >= 0 for r in tail):
            dividends = sum(r["declared_dps"] * r["basic_shares"] for r in tail)
            payout_basis = "Estimated from declared dividends per share"
            notes.append("Retention uses declared dividends per share times each quarter’s average basic shares.")
        common = _total(tail, "common_income")
        pref = iv.number(latest.get("preferred"))
        pref_flow = _total(tail, "preferred_dividends")
        if common is not None:
            earnings = common
        elif pref_flow is not None and earnings is not None:
            earnings -= pref_flow
        elif pref or any(r.get("preferred_dividends") for r in tail):
            missing.append("Net income available to common shareholders")
        if pref is not None and pref < 0:
            missing.append("Nonnegative preferred stock balance")
        elif pref is not None and equity is not None:
            equity -= pref
            if pref:
                notes.append("Preferred stock is deducted from shareholders’ equity.")
        elif any(r.get("preferred_dividends") for r in tail):
            missing.append("Preferred stock carrying value to isolate common equity")
    ttm_eps = None
    weighted_shares = [iv.positive(r.get("diluted_shares")) for r in tail]
    if weighted_shares and all(weighted_shares) and min(weighted_shares) >= max(weighted_shares) * .75:
        durations = [(iv.day(r["period_end"]) - iv.day(prev["period_end"])).days
                     for prev, r in zip(rows[-5:-1], tail)] if len(rows) >= 5 else []
        if len(durations) == 4 and all(80 <= days <= 100 for days in durations):
            denominator = sum(shares * days for shares, days in zip(weighted_shares, durations)) / sum(durations)
            ttm_eps = iv.ratio(earnings, denominator)
    filed_eps = _total(tail, "eps")
    if filed_eps is not None and weighted_shares and all(weighted_shares) and min(weighted_shares) >= max(weighted_shares) * .75:
        ttm_eps = filed_eps
    operating_margin = iv.ratio(stage_ebit, revenue)
    margin_samples = [iv.ratio(_total(window, "operating_income"), _total(window, "revenue"))
                      for end_idx in range(max(4, len(rows) - 7), len(rows) + 1)
                      if (window := _four(rows[:end_idx])) and all(r.get("source") == "SEC XBRL" for r in window)]
    normalized_margin = median([m for m in margin_samples if m is not None]) if operating_margin is not None else None
    # Positive investment gains and tax benefits can dominate earnings even
    # when consolidated operating profitability hasn't changed.
    abnormal_earnings = bool(earnings is not None and stage_ebit is not None and revenue and
                             (abs(earnings - stage_ebit * (1 - tax)) > .10 * revenue or
                              (stage_ebit <= 0 < earnings)))
    roe = iv.ratio(earnings, equity)
    roe_ceiling = .60 if business == "captive" else .50
    if business == "captive" and method == "residual_income":
        notes.append("Industrial with a lending arm: most of its debt funds customer loans, so it is valued on "
                     "common equity and the returns it earns, not as an enterprise DCF.")
    if method == "residual_income":
        if not iv.positive(equity):
            missing.append("Positive common book equity")
        if not iv.positive(roe) or roe > roe_ceiling:
            missing.append("Sustainable positive return on common equity")
        if dividends is None or dividends < 0:
            missing.append("Four quarters of common dividends")
    if method == "ddm" and not iv.positive(dividends):
        missing.append("Reported recurring common cash dividends")
    if method == "ddm":
        notes.append("Dividend valuation depends on the sustainability of common distributions. NAV and AFFO are outside this model.")
    if method == "fcff":
        notes.append("The bridge uses reported cash, debt and available noncontrolling interests. Preferred claims and incomplete lease data require separate review.")
        if reported_investments and not excess_investments:
            notes.append("Short-term investments remain outside the bridge until related investment income can be removed from operating cash flow.")
        if excess_investments:
            notes.append("The bridge includes reported short-term investments. The operating forecast excludes investment income."
                         if stage_ebit is not None else
                         "The bridge includes reported short-term investments and removes after-tax investment interest using the reported accrual proxy.")
        if finance_leases is not None:
            notes.append("Separately reported finance-lease liabilities are included with debt when absent from the debt tag. Operating leases remain operating expenses.")
    guide = _guide(release, tail, end)
    past_tail = _four(rows[:-4])
    income_key = "common_income" if method == "residual_income" and filed_basis and _total(tail, "common_income") is not None else "net_income"
    equity_growth = iv.growth(earnings, _total(past_tail, income_key))
    if method == "ddm":
        equity_growth = iv.growth(dividends, _total(past_tail, "dividends"))
    latest_revenue_growth = iv.growth(revenue, _total(past_tail, "revenue"))
    growths = [r["revenue_growth"] for r in historical if r["revenue_growth"] is not None]
    if latest_revenue_growth is not None:
        growths.insert(0, latest_revenue_growth)
    young_growth = None
    if method == "fcff" and not growths:
        # Under two years of filings: no trailing-year comparison exists. Use the
        # latest quarter against the same quarter a year earlier rather than a
        # flat 3% reference, which badly understates a young, fast-growing company.
        young_growth = _young_growth(rows)
        if young_growth is not None:
            growths.append(young_growth)
            notes.append("Under two years of filed quarters: starting growth uses the latest quarter against the "
                         "same quarter a year earlier.")
    if (method == "fcff" and not growths) or (method in ("ddm", "residual_income") and equity_growth is None):
        notes.append("No comparable historical growth observations. Starting forecasts use a 3% reference assumption before scenario adjustments.")
    cycle = _fiscal_cycle(fund, end) if method == "fcff" and currency == "USD" and fund.get("currency") == "USD" else None
    if cycle and operating_margin is not None:
        # Use the same consecutive fiscal years for growth and profitability.
        # Overlapping trailing windows overweight the most recent cycle.
        margins = [y["operating_margin"] for y in cycle["years"]]
        if all(m is not None and -1 <= m <= 1 for m in margins):
            cycle["operating_quartiles"] = quantiles(margins, n=4, method="inclusive")
            notes.append(f"Operating margins use {len(margins)} fiscal years. Each case gives its historical "
                         "quartile 75% weight and the trailing margin 25%.")
    mix = _sales_mix(fund, today) if cycle else None
    return {"method": method, "method_label": METHOD_NAMES[method], "currency": currency,
            "financial_consistency": assessment,
            "cycle": cycle, "sales_mix": mix, "fcff": owner_fcff, "fcff_before_sbc": fcff_before_sbc,
            "filed_basis": filed_basis, "share_basis_verified": bool(cover and not class_evidence),
            "class_evidence": class_evidence, "payout_basis": payout_basis,
            "supplement_url": latest.get("supplement_url"),
            "securities_checked": latest.get("securities_checked"),
            "aged_share_count": aged,
            "cash_disclosure": cash_disclosure,
            "debt_basis": latest.get("debt_basis"), "debt_disclosure": latest.get("debt_disclosure"),
            "quarter_schema": quarters.get("schema"), "operating_income": stage_ebit,
            "operating_margin": operating_margin, "normalized_operating_margin": normalized_margin,
            "abnormal_earnings": abnormal_earnings, "reported_current_shares": current_shares,
            "software_capex": software_capex, "software_capex_incomplete": software_partial,
            "reported_diluted_shares": diluted_shares, "diluted_basis_aligned": diluted_aligned,
            "period_end_shares": period_count, "cover_matches_end": cover_matches_end,
            "financial_periods": [{k: r.get(k) for k in ("period_end", "filed", "url", "operating_income_basis", "fact_sources", "share_facts")}
                                  for r in tail],
            "short_term_investments": reported_investments, "bridge_investments": excess_investments,
            "after_tax_investment_interest": interest_exclusion,
            "finance_lease_debt": finance_leases, "minority_claims": minority,
            "sbc_periods": [{"period_end": r.get("period_end"), "value": r.get("sbc"),
                             "filing": r.get("url"), "fact": (r.get("fact_sources") or {}).get("sbc")}
                            for r in tail],
            "after_tax_interest": interest * (1 - tax) if interest is not None else None,
            "filing_url": (_visa_total(latest).get("url") if ticker == "V" and filed_shares else
                           latest.get("url") if latest.get("source") == "SEC XBRL" else None),
            "period_end": end, "filed": latest.get("filed"), "shares": shares,
            "share_source": (cover["source"] if cover else filed_source if filed_shares
                             else "Finnhub shares outstanding" if shares else None),
            "share_fetched_at": fund.get("valuation_fetched_at") if shares and not share_as_of else None,
            "share_as_of": share_as_of,
            "company": fund.get("company_name"),
            "financial_verdict": fund.get("verdict"), "financial_risks": list(fund.get("red_flags") or [])[:6],
            "cash": cash, "debt": debt, "equity": equity, "historical": historical,
            "revenue": revenue, "cfo": cfo, "capex": capex, "fcf": fcf, "interest": interest,
            "sbc": sbc if sbc_ok else None,
            "interest_source": interest_source if interest is not None else None,
            "fcf_margin": iv.ratio(fcf, revenue),
            "fcf_growth": iv.growth(fcf, _total(past_tail, "fcf")),
            "revenue_growth": latest_revenue_growth,
            "dilution": historical[0]["shares_growth"] if historical else None,
            "initial_margin": iv.ratio(projection_fcff, revenue),
            "dividends": dividends, "earnings": earnings, "ttm_eps": ttm_eps, "roe": roe, "beta": iv.number(capital.get("beta")),
            "tax_rate": tax, "tax_source": tax_source, "revenue_growths": growths[:5], "filed_quarters": len(rows), "history_years": len(historical),
            "equity_growths": [equity_growth] if equity_growth is not None else [],
            "guide_growth": guide["growth"] if guide else None, "guidance": guide,
            "sources": quarters.get("sources") or [], "notes": notes, "missing": missing}


def market(quote, today):
    q = quote or {}
    if not q.get("as_of"):
        epoch = iv.positive(q.get("epoch") or q.get("ts"))
        if epoch and epoch < 4_000_000_000:
            q = {**q, "as_of": datetime.fromtimestamp(epoch, timezone.utc).isoformat()}
    return {"price": iv.positive(q.get("price")), "as_of": q.get("as_of"), "source": q.get("source"),
            "current": bool(iv.positive(q.get("price")) and iv.recent(q.get("as_of"), today, PRICE_MAX_AGE))}


def _quote_time(quote):
    try:
        stamp = datetime.fromisoformat(str(quote["as_of"]))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except ValueError:
        date = iv.day(quote["as_of"])
        return datetime.combine(date, datetime.min.time(), timezone.utc) if date else datetime.min.replace(tzinfo=timezone.utc)


def latest_quote(saved, supplied, today):
    return max((market(supplied, today), market(saved, today)),
               key=lambda q: (q["current"], q["price"] is not None, _quote_time(q)))


def model_confidence(data, values, *, pending=False, version=iv.VERSION, terminal_share=None, failure=None):
    """Decision confidence measures source coverage and model risk."""
    if not iv.positive(values.get("base")):
        return {"level": "insufficient", "reasons": data.get("missing") or [failure or "No positive intrinsic base estimate"]}
    reasons = []
    check = data.get("financial_consistency") or {}
    if check.get("blocking"):
        reasons.append(consistency.note(check))
    if version != iv.VERSION:
        reasons.append("Saved valuation uses an older model version")
    if pending:
        reasons.append("New earnings have not been reconciled with the model")
    schema = data.get("quarter_schema")
    if schema is not None and schema < hub.QUARTERS_SCHEMA:
        reasons.append("Cached filings need a refresh for the current cash and debt breakdown")
    if data.get("payout_basis") == "Estimated from declared dividends per share":
        reasons.append("Common payouts use quarterly average shares. Review the dividend estimate.")
    if data.get("class_evidence"):
        reasons.append("The class totals reconcile. Equal economic rights remain unverified.")
    if not data.get("filed_basis"):
        reasons.append("Four consecutive quarters lack original filing provenance")
    if not data.get("share_basis_verified"):
        reasons.append("Current share count or split basis has not been verified from a filing")
    if data.get("aged_share_count"):
        reasons.append("A more recent filed share count is required for entry prices")
    if data.get("method") == "fcff":
        if (data.get("cash_disclosure") or {}).get("rounded"):
            reasons.append("The filing rounds restricted cash. The estimate uses an approximate cash balance.")
        if data.get("sbc") is None:
            reasons.append("Trailing stock-based compensation is incomplete")
        if not data.get("debt_basis"):
            reasons.append("Debt composition has not been verified")
        if data.get("operating_margin") is None and schema == hub.QUARTERS_SCHEMA:
            reasons.append("Filed operating income or stock pay is incomplete for the multi-stage forecast")
        if schema == hub.QUARTERS_SCHEMA and not data.get("diluted_basis_aligned"):
            reasons.append("Filed diluted and current share counts need reconciliation")
        if data.get("fcff") is not None and not iv.positive(data["fcff"]):
            reasons.append("Positive owner cash flow depends on a forecast recovery")
        if data.get("software_capex_incomplete"):
            reasons.append("Disclosed capitalized software spending is incomplete")
        if data.get("operating_margin") is not None and data["operating_margin"] <= 0:
            reasons.append("Positive terminal operating profit depends on an improvement in margins")
        if data.get("securities_checked") and data.get("short_term_investments") is None:
            reasons.append("The filing’s marketable securities could not be verified against total current assets")
        if iv.positive(data.get("short_term_investments")) and not data.get("bridge_investments"):
            reasons.append("Investment income and marketable securities require a separate equity-bridge reconciliation")
        if data.get("beta") is None or not data.get("risk_free"):
            reasons.append("Discount rate uses a fallback for beta or the Treasury yield")
    else:
        reasons.append("Specialized equity estimate requires corroboration of normalized returns or distributions")
    if terminal_share is not None and terminal_share > .85:
        reasons.append("Over 85% of enterprise value comes from the terminal forecast")
    bear, base, bull = (iv.positive(values.get(k)) for k in iv.SCENARIOS)
    if bear is None or bull is None or not bear <= base <= bull or bear < bull / 3:
        reasons.append("Scenario spread is wide or scenario order needs review")
    return {"level": "low" if reasons else "medium", "reasons": reasons}


def entry_ready(point, *, quality=None):
    from valuation_policy import authorize
    p = point or {}
    zone = p.get("investor_zone") or {}
    return authorize(p.get("entry_policy"), quality or p.get("quality"),
                     low=zone.get("low"), high=zone.get("high"))["buy_allowed"]


def result(data, quote, *, assumptions=None, zones=None, costs=None, baseline=None, release_pending=False):
    comparison_price = quote["price"] if quote["current"] and not release_pending else None
    analysis = iv.calculate(data, comparison_price, assumptions=assumptions,
                            zone_settings=zones, baseline=baseline, costs=costs)
    notes = list(data["notes"])
    if not quote["current"]:
        notes.append("A current timestamped quote is unavailable. Price comparisons and reverse DCF are withheld.")
    if data["method"] == "fcff":
        notes.append("The default discount rate uses an assumed target capital structure. Quote-weighted WACC is shown for comparison.")
        if data.get("operating_margin") is not None:
            notes.append("The operating tax rate defaults to the higher of the filed effective rate and a 15% model assumption.")
        if data.get("abnormal_earnings"):
            notes.append("Reported net income materially differs from recurring operating earnings. Historical earnings multiples are withheld.")
    base = analysis["scenarios"]["base"]
    confidence = model_confidence(data, {k: v["value"] for k, v in analysis["scenarios"].items()},
                                  pending=release_pending, terminal_share=base.get("terminal_share"),
                                  failure=base.get("reason"))
    if confidence["level"] not in ("medium", "high"):
        for estimate in analysis["scenarios"].values():
            estimate["market_comparison"] = iv.classify(None, None, analysis["zones"])
        analysis["discount_zone_changes"] = []
    return {**analysis, "inputs": data, "quote": quote, "notes": notes,
            "confidence": confidence, "version": iv.VERSION}


def _point(row):
    return {**json.loads(row["data"]), "created_at": row["created_at"], "id": row["id"]}


def history(conn, ticker):
    hub.ensure_tables(conn)
    rows = conn.execute("SELECT id, data, created_at FROM intel_snapshots WHERE ticker = ? AND kind = ? "
                        "ORDER BY created_ts DESC, id DESC LIMIT 160", (ticker, KIND)).fetchall()
    return [_point(r) for r in reversed(rows)]


def latest(conn, ticker):
    hub.ensure_tables(conn)
    row = conn.execute("SELECT id, data, created_at FROM intel_snapshots WHERE ticker = ? AND kind = ? "
                       "ORDER BY created_ts DESC, id DESC LIMIT 1", (ticker, KIND)).fetchone()
    return _point(row) if row else None


def _insert(conn, ticker, key, point, now):
    hub.ensure_tables(conn)
    cur = conn.execute(
        "INSERT INTO intel_snapshots (id,ticker,kind,skey,data,sources,as_of,confidence,input_hash,created_at,created_ts) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (id) DO NOTHING",
        (f"{KIND}|{ticker}|{key}", ticker, KIND, key, json.dumps(point, allow_nan=False),
         json.dumps(point["inputs"]["sources"]), point["period_end"], "modeled", key, now.isoformat(), now.timestamp()))
    conn.commit()
    return cur.rowcount > 0


def record(conn, ticker, model, *, release=None, now=None):
    """Immutable, idempotent model observations. Save new evidence, never slider edits."""
    now = now or datetime.now(timezone.utc)
    data, quote = model["inputs"], model["quote"]
    release = release or {}
    if not (model["available"] or release.get("event_id") or data.get("filed_basis")):
        return None
    control = {k: data[k] for k in ("method", "period_end", "filed", "revenue", "fcf", "initial_margin",
                                    "debt", "cash", "shares", "tax_rate", "beta", "earnings", "equity",
                                    "dividends", "guide_growth", "revenue_growths", "equity_growths")}
    evidence_inputs = [iv.VERSION, control, data.get("cycle"), data.get("sales_mix"), data.get("filed_basis"), data.get("share_basis_verified"),
                           {k: data.get(k) for k in ("sbc", "debt_basis", "quarter_schema", "bridge_investments", "short_term_investments",
                                                       "debt_disclosure", "operating_margin", "normalized_operating_margin", "reported_diluted_shares",
                                                       "period_end_shares", "cover_matches_end", "share_as_of",
                                                       "after_tax_investment_interest", "finance_lease_debt", "minority_claims")},
                           data["missing"],
                           release.get("event_id"), release.get("pending")]
    if data.get("cash_disclosure"):
        evidence_inputs.append(data["cash_disclosure"])
    if data.get("aged_share_count"):
        evidence_inputs.append("aged_share_count")
    if release.get("evidence"):
        evidence_inputs.append(release["evidence"])
    evidence_inputs.append([data.get("class_evidence"), data.get("payout_basis"), data.get("supplement_url")])
    if data.get("securities_checked"):
        evidence_inputs.append("current assets reconciliation")
    evidence = hub.digest(evidence_inputs)
    market_evidence = (bool(model["capital_cost"]["market_equity"]), bool(data.get("risk_free")))
    # A changed Treasury rate or normalized owner-cash history changes the
    # estimate even with the same filing. A quote tick alone must not.
    import valuation_blend
    signature = hub.digest([evidence, market_evidence, valuation_blend.VERSION,
                            (data.get("risk_free") or {}).get("rate"), model["defaults"],
                            [h.get("fcf_margin") for h in (data.get("historical") or [])[:4]]])
    point = {"version": iv.VERSION, "period_end": data["period_end"], "method": model["method"],
             "values": {k: v["value"] for k, v in model["scenarios"].items()}, "price": quote["price"] if quote["current"] else None,
             "margin_of_safety": model["scenarios"]["base"]["market_comparison"]["margin_of_safety"],
             "terminal_share": model["scenarios"]["base"].get("terminal_share"),
             "failure": model["scenarios"]["base"].get("reason"),
             "inputs": data, "quote": quote, "assumptions": model["defaults"],
             "capital_cost": model["capital_cost"], "release": release, "evidence": evidence,
             "market_evidence": market_evidence, "signature": signature}
    previous = latest(conn, ticker)
    if previous and previous.get("signature") == signature:
        return previous
    # A → B → A must leave A as the newest record. Concurrent refreshes of
    # the same predecessor still share an idempotency key.
    key = hub.digest([signature, (previous or {}).get("id")])
    sid = f"{KIND}|{ticker}|{key}"
    if previous and previous.get("evidence") == evidence and previous.get("market_evidence"):
        if any(old and not new for old, new in zip(previous["market_evidence"], market_evidence)):
            # An outage does not replace better evidence for the same financial revision.
            return previous
    if model["available"] and not release.get("pending"):
        try:
            point["overview"] = valuation_blend.snapshot(data, point["assumptions"]["base"])
        except (ArithmeticError, KeyError, ValueError, TypeError):
            logger.warning("Could not freeze Overview for %s", ticker, exc_info=True)
    if quote.get("current") and not release.get("pending") and not data.get("missing"):
        import valuation_outcomes
        point["forecast_record"] = valuation_outcomes.freeze(data, model["defaults"], quote, now)
    if _insert(conn, ticker, key, point, now):
        return {**point, "id": sid, "created_at": now.isoformat()}
    row = conn.execute("SELECT id,data,created_at FROM intel_snapshots WHERE id = ?", (sid,)).fetchone()
    return _point(row) if row else None


def observe(conn, ticker, data, quote, *, release=None, now=None):
    model = result(data, quote)
    record(conn, ticker, model, release=release, now=now)
    return model


def change(before, after):
    if not before or not after or not after["period_end"]:
        return None
    a, b = before["values"]["base"], after["values"]["base"]
    if a is None or b is None or before["method"] != after["method"]:
        return None
    if split_since_filing(before["inputs"]["shares"], after["inputs"]["shares"]) != 1:
        return None
    fields = ("revenue", "operating_income", "operating_margin", "normalized_operating_margin",
              "initial_margin", "fcf", "sbc", "cash", "bridge_investments", "debt",
              "finance_lease_debt", "minority_claims", "shares", "earnings", "equity", "dividends")
    inputs_changed = [{"field": k, "before": before["inputs"].get(k), "after": after["inputs"].get(k)}
                      for k in fields if before["inputs"].get(k) != after["inputs"].get(k)]
    old_model, new_model = before["assumptions"]["base"], after["assumptions"]["base"]
    assumptions = [{"field": k, "before": old_model.get(k), "after": new_model.get(k)}
                   for k in sorted(old_model.keys() | new_model.keys()) if old_model.get(k) != new_model.get(k)]
    same_version = before.get("version") == after.get("version") == iv.VERSION
    bridge = iv.project(after["inputs"], old_model)["value"] if same_version else None
    return {"previous": a, "current": b, "difference": b - a,
            "direction": "increased" if b - a >= .005 else "decreased" if a - b >= .005 else "unchanged",
            "input_effect": bridge - a if bridge is not None else None,
            "assumption_effect": b - bridge if bridge is not None else None,
            "inputs_changed": inputs_changed, "assumptions_changed": assumptions,
            "previous_version": before.get("version"), "current_version": after.get("version")}


def earnings_update(points, releases, quarters):
    rel = releases[-1] if releases else {}
    end = iv.day(rel.get("period_end"))
    audited = [r for r in quarters if iv.day(r.get("period_end"))]
    completed = [p for p in points if p["values"]["base"] is not None]
    after = completed[-1] if completed else None
    previous = next((p for p in reversed(completed[:-1])
                     if iv.day(p.get("period_end")) and end and iv.day(p["period_end"]) < end), None) if after else None
    matching = bool(after and end and iv.day(after.get("period_end")) == end)
    covered_end = iv.day(after.get("period_end")) if after else None
    comp = hub.comparisons(hub.with_release(audited, {"data": rel, "url": rel.get("url"), "filed": rel.get("filed")}
                                           if rel else None))
    return {"release": rel, "comparison": comp,
            "financials_pending": bool(end and (not covered_end or covered_end < end)),
            "change": change(previous, after) if matching else None}


def _latest(conn, tickers, *, batch_size=100):
    hub.ensure_tables(conn)
    for i in range(0, len(tickers), batch_size):
        batch = tickers[i:i + batch_size]
        qmarks = ",".join("?" for _ in batch)
        rows = conn.execute(
            f"SELECT ticker, id, data, created_at FROM (SELECT ticker,id,data,created_at,ROW_NUMBER() OVER "
            f"(PARTITION BY ticker ORDER BY created_ts DESC,id DESC) AS n FROM intel_snapshots "
            f"WHERE kind = ? AND ticker IN ({qmarks})) AS valued WHERE n=1", (KIND, *batch)).fetchall()
        for row in rows:
            yield row["ticker"], _point(row)


def cached(conn, tickers, quotes=None, *, today=None, zone_settings=None, snapshots=None):
    """Read saved estimates in batches. Holdings/watchlists never fan out to filing providers."""
    today = today or datetime.now(timezone.utc).date()
    out = {}
    if not tickers:
        return out
    rows = snapshots.items() if snapshots is not None else _latest(conn, sorted(set(tickers)))
    for ticker, point in rows:
        q = latest_quote(point["quote"], (quotes or {}).get(ticker), today)
        value = point["values"]["base"]
        data = point["inputs"]
        current = bool(point.get("version") in (1, iv.VERSION) and iv.recent(data["period_end"], today, FILING_MAX_AGE)
                       and not data["missing"] and not point["release"].get("pending"))
        bands = zone_settings or iv.ZONE_DEFAULTS
        z = iv.classify(q["price"] if q["current"] and current else None, value, bands)
        confidence = model_confidence(data, point["values"], pending=point["release"].get("pending"),
                                      version=point.get("version"), terminal_share=point.get("terminal_share"),
                                      failure=point.get("failure"))
        if (ticker == "KLAC" and data.get("filed_basis") and data.get("short_term_investments") is None
                and not data.get("securities_checked")):
            current = False
            confidence = {"level": "low", "reasons": confidence["reasons"] +
                          ["Refresh SEC filings to verify marketable securities before relying on this saved estimate"]}
        if confidence["level"] not in ("medium", "high"):
            z = iv.classify(None, None, bands)
        financial_current = (current and point.get("version") == iv.VERSION
                             and iv.recent(data["period_end"], today, ACTION_FILING_MAX_AGE))
        decision_current = financial_current and iv.recent(q["as_of"], today, ACTION_QUOTE_MAX_AGE)
        out[ticker] = {"value": value, "price": q["price"], "price_as_of": q["as_of"], "as_of": data["period_end"],
                       "price_source": q["source"], "model_as_of": point["created_at"],
                       "bear": point["values"]["bear"], "bull": point["values"]["bull"], "ranges": z["ranges"],
                       "current": current and q["current"], "decision_current": decision_current,
                       "financial_current": financial_current, "quote_current": q["current"],
                       "confidence": confidence, "model_version": point.get("version"), "model_id": point["id"],
                       "filing_url": data.get("filing_url"), "assumptions": point["assumptions"],
                       "evidence": point.get("evidence"),
                       "financial_revision": hub.digest({k: data.get(k) for k in (
                           "method", "period_end", "filed", "revenue", "fcf", "initial_margin", "fcff",
                           "debt", "cash", "shares", "sbc", "tax_rate", "earnings", "equity", "dividends",
                           "guide_growth", "revenue_growths", "equity_growths", "cycle", "bridge_investments",
                           "after_tax_investment_interest", "finance_lease_debt", "minority_claims",
                           "operating_margin", "normalized_operating_margin", "reported_diluted_shares", "financial_consistency")}),
                       "class": z["class"], "margin_of_safety": z["margin_of_safety"],
                       "method": point["method"], "method_label": data["method_label"],
                       "accumulation": iv.zone_class(z["class"]) in iv.ACCUMULATION_CLASSES,
                       "fcf": data["fcf"], "fcf_margin": data["fcf_margin"], "growth": point["assumptions"]["base"]["growth"]}
    return out


def exposure(positions, valuations):
    values = {t: iv.positive(v) for t, v in positions.items()}
    total = sum(v for v in values.values() if v is not None)
    covered = overpriced = 0
    for t, value in values.items():
        zone = (valuations.get(t) or {}).get("class")
        if value is not None and zone:
            covered += value
            if iv.zone_class(zone) in iv.OVERVALUED_CLASSES:
                overpriced += value
    return {"invested": total, "covered": covered, "overvalued": overpriced,
            "covered_pct": iv.ratio(covered, total), "overvalued_pct": iv.ratio(overpriced, total)}


def qualification(gates):
    four = [gates.get(key) for key in ("moat", "ceo", "financials", "future")]
    if any(value is False for value in four):
        return "Does not qualify"
    return "Qualifies" if all(value is True for value in four) else "Insufficient evidence"


def saved_quality(conn, user, tickers, *, include_scores=False):
    if not tickers:
        return {}
    import mcff_policy
    import wealth_mcff
    from wealth_store import MCFF_HISTORY_KEY, mcff_events

    # Read current evidence in batches. A historical pass on its own is never authority.
    wanted = sorted(set(tickers))
    rows = []
    for i in range(0, len(wanted), 100):
        batch = wanted[i:i + 100]
        marks = ",".join("?" for _ in batch)
        rows.extend(conn.execute(
            "SELECT r.ticker,r.data_json,h.value,f.data_json AS fund,f.fetched_at "
            "FROM wa_research r JOIN user_settings h ON h.user_id = r.user_id AND h.key = ? || r.ticker "
            "LEFT JOIN fundamentals_cache f ON f.ticker = r.ticker "
            f"WHERE r.user_id = ? AND r.ticker IN ({marks})", (MCFF_HISTORY_KEY, user, *batch)).fetchall())
    events = mcff_events([r["ticker"] for r in rows], conn=conn) if rows else {}
    out = {}
    for row in rows:
        t = row["ticker"]
        try:
            entry = json.loads(row["value"])[-1]
            research = json.loads(row["data_json"])
            fin = wealth_mcff.financials_gate(json.loads(row["fund"] or "{}"), fetched_at=row["fetched_at"])
            wealth_mcff.attach_events(fin, events.get(t))
            ev = wealth_mcff.evaluate(research, fin, price=None, value_zone=None)
            passed = {g: gate["passed"] for g, gate in ev["gates"].items()}
            status = qualification(passed)
            if status == "Qualifies" and (
                    not mcff_policy.current(entry.get("date")) or
                    entry.get("quality_revision") != ev["quality_revision"] or
                    entry.get("status") not in ("HOLD", "BUY ZONE") or
                    qualification(entry.get("passed") or {}) != "Qualifies"):
                status = "Insufficient evidence"
            total = None
            if status == "Qualifies":
                total = sum(gate["score"] for gate in ev["gates"].values())
            out[t] = (status, total) if include_scores else status
        except (ValueError, TypeError, AttributeError, IndexError, KeyError):
            continue
    return out


GATE_NAMES = (("moat", "Moat"), ("ceo", "CEO"), ("financials", "Financials"), ("future", "Future"))


def saved_gates(conn, user, ticker):
    """The latest saved M.C.F.F. for one stock, gate by gate:
    [{key, name, score, passed}], or [] when none is saved."""
    from wealth_store import MCFF_HISTORY_KEY
    row = conn.execute("SELECT value FROM user_settings WHERE user_id = ? AND key = ?",
                       (user, MCFF_HISTORY_KEY + ticker.upper())).fetchone()
    if not row:
        return []
    try:
        history = json.loads(row["value"] if hasattr(row, "keys") else row[0])
        entry = history[-1] if history and isinstance(history[-1], dict) else None
    except (ValueError, TypeError, KeyError, IndexError):
        return []
    if not entry:
        return []
    passed, scores = entry.get("passed") or {}, entry.get("scores") or {}
    return [{"key": k, "name": name, "score": iv.number(scores.get(k)), "passed": passed.get(k)}
            for k, name in GATE_NAMES]


AUTO_QUALITY = "Auto-screened"


def auto_screen(conn, ticker):
    """Provisional M.C.F.F. screen from cached SEC annual history, or None when nothing is cached."""
    try:
        import auto_mcff
        import wealth_mcff
        row = conn.execute("SELECT data_json, fetched_at FROM fundamentals_cache WHERE ticker = ?", (ticker,)).fetchone()
        if not row:
            return None
        fund = json.loads(row["data_json"] if hasattr(row, "keys") else row[0]) or {}
        fetched = row["fetched_at"] if hasattr(row, "keys") else row[1]
        return auto_mcff.screen(fund, wealth_mcff.financials_gate(fund, fetched_at=fetched), ticker=ticker)
    except Exception as exc:
        logger.debug("auto M.C.F.F. screen %s: %s", ticker, exc)
        return None


def apply_quality(conn, user, points, *, snapshots=None):
    quality = saved_quality(conn, user, points, include_scores=True)
    for ticker, point in points.items():
        point["quality"], point["quality_score"] = quality.get(ticker, ("Insufficient evidence", None))
        if point["quality"] == "Insufficient evidence" and conn is not None:
            # No current confirmed M.C.F.F.: run the free, rule-based screen. A full pass is
            # provisional only; it never confirms the investor's own M.C.F.F.
            auto = auto_screen(conn, ticker)
            point["auto_mcff"] = auto
            if auto and auto["status"] == "all_pass":
                point["quality"] = AUTO_QUALITY
        unify(conn, user, ticker, point, full=(snapshots or {}).get(ticker))
        point["actionable"] = entry_ready(point)
        point["accumulation"] = iv.zone_class(point.get("class")) in iv.ACCUMULATION_CLASSES and point["actionable"]
        point["dollar_value"] = dollar_value.describe(point)
    return points


def unify(conn, user, ticker, point, *, full=None):
    """One valuation answer everywhere: overlay the buy decision on the point.

    The buy decision (buy_decision.decide) combines the DCF with the other
    independent methods and sets confidence from their agreement. Every page
    that reads a point — Dollar Value, value zones, M.C.F.F. entry, capital
    ranking, alerts — then shows the same value, the same cents per $1 and the
    same confidence as the Thesis buy signal. The DCF itself stays available
    as model_value / model_confidence for the decision to read.
    """
    if point.get("model_value") is not None or not point.get("value"):
        return point
    try:
        import buy_decision
        from database import get_user_setting
        full = full or latest(conn, ticker)
        if not full or (point.get("model_id") and point["model_id"] != full.get("id")):
            return point
        try:
            h = buy_decision.hurdle(get_user_setting(user, buy_decision.HURDLE_SETTING, None)) if user else \
                buy_decision.HURDLE_DEFAULT
        except ValueError:
            h = buy_decision.HURDLE_DEFAULT
        point["zone_settings"] = zone_settings(user) if user else iv.zones()
        personal = {}
        if conn is not None and user:
            row = conn.execute("SELECT data_json FROM wa_research WHERE user_id = ? AND ticker = ?",
                               (user, ticker)).fetchone()
            if row:
                personal = json.loads(row[0] or "{}")
        point["investor_zone"] = {"low": personal.get("buy_low"), "high": personal.get("buy_high")}
        d = buy_decision.decide(point=point, full=full, hurdle_rate=h)
        point["entry_policy"] = d.get("entry_policy")
    except Exception as exc:
        logger.debug("unified valuation %s: %s", ticker, exc)
        return point
    central = iv.positive(d.get("fair_value")) or iv.positive(d.get("central"))
    if not central:
        return point
    point["model_value"], point["model_confidence"] = point.get("value"), point.get("confidence")
    point["value"] = central
    point["confidence"] = {"level": (d.get("confidence") or {}).get("level", "low"),
                           "reasons": list((d.get("confidence") or {}).get("reasons") or [])}
    price = iv.positive(point.get("price"))
    if price:
        z = zone_settings(user) if user else iv.zones()
        c = iv.classify(price, central, z)
        point.update({"class": c.get("class"), "ranges": c.get("ranges") or [],
                      "margin_of_safety": c.get("margin_of_safety")})
    point["decision"] = {k: d.get(k) for k in (
        "verdict", "verdict_label", "live", "fair_value", "cents_fair", "central", "conservative", "optimistic", "cents_central",
        "expected", "expected_10y", "scenario_returns", "return_basis", "blended", "fair_basis", "spread", "hurdle",
        "buy_allowed", "entry_policy")}
    for key in ("buy_below", "discounted_buy", "entry_20"):
        point["decision"][key] = d.get(key) if d.get("live") else None
    point["decision"]["authorized_ceiling"] = (point.get("entry_policy") or {}).get("entry_ceiling") if d.get("live") else None
    point["decision"]["methods"] = [{"label": m["label"], "value": m["value"], "weight": m.get("weight")} for m in d.get("methods") or []]
    return point


def portfolio_view(tickers, user, *, quotes=None):
    if not tickers:
        return {}
    from database import get_db
    conn = get_db()
    try:
        out = cached(conn, tickers, quotes, zone_settings=zone_settings(user))
        apply_quality(conn, user, out)
        return out
    except Exception as exc:
        logger.warning("Cached intrinsic valuation unavailable: %s", exc)
        return {}
    finally:
        conn.close()


def zone_settings(user):
    from database import get_user_setting
    try:
        return iv.zones(json.loads(get_user_setting(user, ZONE_SETTING, "{}")))
    except (ValueError, TypeError):
        return iv.zones()


def save_zones(user, raw):
    from database import set_user_setting
    settings = iv.zones(raw)
    set_user_setting(user, ZONE_SETTING, json.dumps(settings, allow_nan=False))
    return settings


def recheck_pending(conn, *, now=None):
    """Retry release-only models through the Hub's existing one-company queue."""
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=90)).isoformat()
    rows = conn.execute(
        "SELECT ticker,id,data,created_at FROM (SELECT ticker,id,data,created_at,"
        "ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY created_ts DESC,id DESC) AS n "
        "FROM intel_snapshots WHERE kind = ? AND created_at >= ?) AS recent WHERE n=1 "
        "ORDER BY created_at DESC LIMIT 160", (KIND, since)).fetchall()
    scheduled = 0
    for row in rows:
        point = _point(row)
        if not point["release"].get("pending"):
            continue
        latest = hub.get_snapshot(conn, row["ticker"], "quarters", "latest")
        if latest and now.timestamp() - latest["created_ts"] < 12 * 3600:
            continue
        hub._spawn(row["ticker"])
        scheduled += 1
        if scheduled >= 2:
            break
    return scheduled


def relative_checks(ticker, data, bars, quote, forward, today):
    """Market multiples with independent basis checks. Never feed the DCF."""
    from data_fetcher import _yahoo_sym
    from valuation_history import close_on_or_before

    bars, forward = bars or {}, forward or {}
    price = iv.positive(quote.get("price")) if quote.get("current") else None
    split_history = bars.get("splits")
    history_ready = (bars.get("symbol") == _yahoo_sym(ticker) and bars.get("currency") == "USD"
                     and bars.get("intrinsic_source") == "Yahoo" and isinstance(split_history, list)
                     and data.get("share_basis_verified") and data.get("currency") == "USD")
    historical = []
    if history_ready and not data.get("abnormal_earnings"):
        for row in data.get("historical") or []:
            end = iv.day(row.get("period_end"))
            close = close_on_or_before(bars, (end + timedelta(days=1)).isoformat()) if end else None
            shares = iv.positive(row.get("shares"))
            pe = iv.ratio(iv.positive(close), row.get("eps"))
            if pe and shares and .75 <= shares / data["shares"] <= 1.25 and 2 <= pe <= 100:
                # Annual EPS can have a different share basis from adjusted price history.
                # Exclude observations spanning any recorded split.
                if end and all((stamp := iv.positive(event.get("date"))) and stamp < 4_000_000_000
                               and datetime.fromtimestamp(stamp, timezone.utc).date() <= end
                               for event in split_history):
                    historical.append(pe)
    pe_median = median(historical) if len(historical) >= 3 else None
    if pe_median and max(historical) > 3 * min(historical):
        pe_median = None
    forward_eps = iv.positive(forward.get("eps"))
    forward_pe = iv.ratio(price, forward_eps)
    if (not iv.recent(forward.get("as_of"), today, 7) or forward.get("currency") != "USD"
            or forward.get("symbol") != ticker or not data.get("share_basis_verified")
            or not forward_pe or not 2 <= forward_pe <= 100):
        forward_pe = None
    cash, debt = data.get("cash"), data.get("debt")
    ev = None
    if price and data.get("share_basis_verified") and cash is not None and debt is not None:
        ev = (price * data["reported_current_shares"] + debt + (data.get("finance_lease_debt") or 0)
              + (data.get("minority_claims") or 0) - cash - (data.get("bridge_investments") or 0))
    ev_fcf = iv.ratio(ev, data.get("fcff"))
    if ev_fcf is not None and not 1 <= ev_fcf <= 100:
        ev_fcf = None
    return [
        {"label": "Historical P/E", "multiple": pe_median, "source": "SEC annual diluted EPS and Yahoo fiscal year-end closes",
         "formula": "Median of comparable year-end closes ÷ annual diluted EPS",
         "reason": "Material non-operating earnings, a distorted range, or fewer than three comparable years."},
        {"label": "Forward P/E", "multiple": forward_pe, "source": "Yahoo forward EPS consensus",
         "as_of": forward.get("as_of"), "formula": "Current quote ÷ provider forward EPS estimate",
         "reason": "Comparable recent consensus is unavailable or the implied multiple is outside the screening range."},
        {"label": "EV / owner FCF", "multiple": ev_fcf, "source": "SEC filings and current market quote",
         "as_of": data.get("period_end"), "formula": "Market enterprise value ÷ trailing owner FCFF",
         "reason": "Cash-flow or share basis is incomplete, or the ratio is outside the screening range."},
    ]
