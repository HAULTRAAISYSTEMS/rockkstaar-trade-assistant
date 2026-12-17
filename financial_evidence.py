"""M.C.F.F. evidence v2. Compare observed inputs without requesting extra feeds.

The hosted scorecard remains the source of points. This module never backfills a
missing date, infers a share ratio, converts FX, or assigns points.
"""
from collections import defaultdict
from datetime import date, datetime, timezone

from mcff_policy import day, fetched_day, number
from wealth_financial_contract import BALANCE_METRICS, METRIC_LABELS, valid_unit
from wealth_sec_periods import kind, select_rows

PRIORITY = {"SEC": 0, "Finnhub": 1, "FMP": 2, "Yahoo": 3}
TOLERANCE = 0.02
FIELD = {"assets": "total_assets", "liabilities": "total_liabilities",
         "stockholders_equity": "total_equity", "capital_expenditures": "capex"}
JOIN = ("security", "statement_symbol", "cik", "metric", "unit", "period_kind",
        "period_start", "period_end", "accounting_basis", "adjustment")


def now():
    return datetime.now(timezone.utc).isoformat()


# A company that moved its legal home became a new SEC registrant but is the same business: older years sit
# under the predecessor's filer number. Only reorganizations confirmed from the SEC's own successor-issuer
# filings belong here, so older figures are not rejected as "a different issuer".
SUCCESSOR_CIKS = {
    # Marvell Technology Group Ltd (Bermuda) -> Marvell Technology, Inc. (Delaware); 8-K12B filed 2021-04-20.
    "0001058057": "0001835632",
}


def cik_id(value):
    code = str(value or "")
    cik = code.zfill(10) if code.isdigit() and len(code) <= 10 and int(code) else None
    return SUCCESSOR_CIKS.get(cik, cik)


def fact(context, key, item, source):
    security = context.get("ticker")
    unit = item.get("unit")
    multiplier = number(item.get("multiplier", 1))
    value = number(item.get("value"))
    if value is not None:
        value = number(value * multiplier) if multiplier and multiplier > 0 else None
    cik = cik_id(item.get("cik") or context.get("cik"))
    accession = str(item.get("accession") or "").replace("-", "")
    filing_url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession}/"
                  if source == "SEC" and cik and len(accession) == 18 and accession.isascii() and accession.isdigit() else None)
    return {
        "filing_url": filing_url,
        "security": security, "security_type": context.get("security_type"),
        "cik": cik_id(item.get("cik") or context.get("cik")),
        "statement_symbol": context.get("statement_symbol") or security,
        "listing_currency": context.get("listing_currency"),
        "reporting_currency": unit.split("/")[0] if valid_unit(key, unit) else None,
        "metric": key, "unit": unit, "multiplier": multiplier, "value": value,
        "period_start": item.get("start"), "period_end": item.get("period_end"),
        "period_kind": kind(key, item), "filed_at": item.get("filed"),
        "retrieved_at": item.get("retrieved_at") or context.get("retrieved_at"),
        "accounting_basis": item.get("accounting_basis"),
        "adjustment": item.get("adjustment", "reported" if source in ("SEC", "Finnhub") else None),
        "share_basis": item.get("share_basis"), "split_basis": item.get("split_basis"),
        "adr_ratio": item.get("adr_ratio"), "form": item.get("form"), "source": source,
        "accession": item.get("accession"), "tag": item.get("tag"),
        "transformation": item.get("transformation"), "inputs": item.get("inputs"),
    }


def issue(obs, today):
    end = day(obs.get("period_end"))
    if not obs.get("security") or obs.get("security_type") in ("ETF", "fund", "unsupported"):
        return "unsupported security"
    if not end or end > today or obs["period_kind"] == "unknown":
        return "unknown or invalid fiscal period"
    if not valid_unit(obs["metric"], obs["unit"]):
        return "unknown unit"
    if not obs["cik"] or obs["accounting_basis"] not in ("US-GAAP", "IFRS") or obs["adjustment"] != "reported":
        return "unverified issuer or accounting basis"
    if obs["metric"] == "diluted_eps":
        if not obs["share_basis"] or not obs["split_basis"]:
            return "unverified share or split basis"
        if (obs["security_type"] in ("ADR", "ADS") or obs["security"] != obs["statement_symbol"]) and (
                number(obs["adr_ratio"]) or 0) <= 0:
            return "unverified depositary ratio"
    filed = day(obs["filed_at"])
    retrieved = day(fetched_day(obs["retrieved_at"]))
    if not filed or not retrieved or not end <= filed <= retrieved <= today:
        return "missing or inconsistent filing/retrieval dates"
    if obs["source"] not in PRIORITY or not obs["accession"] or not obs["tag"]:
        return "untraceable filing"
    return None


def mismatch(a, b):
    keys = JOIN
    if a["metric"] == "diluted_eps":
        keys += ("share_basis", "split_basis", "adr_ratio")
    return next((k for k in keys if a[k] != b[k]), None)


def reconcile(observations, *, today=None, tolerance=TOLERANCE, applicable=True, annual_period=False):
    """Evaluate one requested metric and period. Incompatible rows cannot vote."""
    today = today or date.today()
    result = {"status": "MISSING" if applicable else "N/A", "selected": None,
              "comparisons": [], "tolerance": tolerance, "eligible": False}
    rows = [r for r in observations if number(r.get("value")) is not None]
    if not rows or not applicable:
        return result
    rows.sort(key=lambda r: (r.get("filed_at") or "", r.get("accession") or ""), reverse=True)
    rows.sort(key=lambda r: (bool(issue(r, today)), PRIORITY.get(r["source"], 99)))
    best = result["selected"] = rows[0]
    reason = issue(best, today)
    age = (today - day(best["period_end"])).days if day(best["period_end"]) else None
    # A fiscal year-end balance sheet may be repeated in a later 10-Q/6-K.
    # Its measurement period, not the newer filing cover, determines freshness.
    period_kind = best["period_kind"]
    interim = period_kind in ("quarter", "YTD") or (
        period_kind != "FY" and not annual_period
        and str(best.get("form")).split("/")[0] in ("10-Q", "6-K"))
    limit = 200 if interim else 465
    if reason:
        result.update(status="ESTIMATED", reason=reason)
    elif age > limit or (today - day(best["filed_at"])).days > 400:
        result.update(status="STALE", reason="past freshness window")
    else:
        result.update(status="DERIVED" if best["transformation"] else "VERIFIED", eligible=True)
    for other in rows[1:]:
        why = mismatch(best, other) or reason or issue(other, today)
        check = {"observation": other, "excluded": why}
        if not why:
            a, b = best["value"], other["value"]
            scale = max(abs(a), abs(b))
            drift = abs(a - b) / scale if scale else 0
            check.update(drift=drift, agrees=drift <= tolerance)
            if drift > tolerance:
                result.update(status="CONFLICTING", eligible=False, reason="material discrepancy")
        result["comparisons"].append(check)
    return result


def sec_observations(raw, payload):
    from wealth_sec_evidence import normalize_facts
    ends = set(raw.get("fiscal_period_ends") or [])
    facts = normalize_facts(payload, currency=raw.get("currency"), annual_ends=ends)
    rows = []
    for key, entries in facts.items():
        seen = set()
        for entry in select_rows(key, entries):
            end = entry["period_end"]
            if end in seen or entry["period_kind"] not in ("instant", "FY"):
                continue
            seen.add(end)
            rows.append(fact(raw, key, entry, "SEC"))
    return rows


def vendor_observations(raw, source, statements):
    rows = []
    for key in METRIC_LABELS:
        values = raw.get(FIELD.get(key, key)) or []
        group = ("balance" if key in BALANCE_METRICS else "cash" if key in
                 ("capital_expenditures", "operating_cash_flow", "financing_cash_flow") else "income")
        for end, value, record in zip(raw.get("fiscal_period_ends") or [], values, statements.get(group, [])):
            if value is None:
                continue
            unit = raw.get("currency")
            if key == "diluted_eps" and unit:
                unit += "/shares"
            rows.append(fact(raw, key, {
                "period_end": end, "start": record.get("startDate"), "unit": unit,
                "value": value, "cik": record.get("cik"), "tag": key,
                "filed": record.get("filingDate") or record.get("fillingDate"),
                "accounting_basis": record.get("accountingBasis"), "adjustment": record.get("adjustment"),
                "accession": record.get("accessionNumber"), "form": record.get("form"),
            }, source))
    return rows


def statement_index(rows, symbol, currency=None):
    """One annual record per date. Withhold ambiguous duplicate revisions."""
    groups = defaultdict(list)
    for r in rows or []:
        if not isinstance(r, dict) or r.get("symbol", symbol) != symbol:
            continue
        end = r.get("date")
        if not day(end) or r.get("period", "FY") not in ("FY", "annual"):
            continue
        if currency and str(r.get("reportedCurrency") or "").upper() != currency:
            continue
        if r.get("startDate") and kind("revenue", {"start": r["startDate"], "period_end": end}) != "FY":
            continue
        filed = r.get("filingDate") or r.get("fillingDate")
        if filed and (not day(filed) or not day(end) <= day(filed) <= date.today()):
            continue
        groups[end].append((filed or "", r))
    result = {}
    for end in sorted(groups, reverse=True):
        items = groups[end]
        latest = max(d for d, _ in items)
        winners = [r for d, r in items if d == latest]
        result[end] = winners[0] if all(r == winners[0] for r in winners) else {}
    return result


def align_frame(frame, ends=None):
    """Reindex Yahoo statement columns by exact fiscal close, preserving gaps."""
    if frame is None or frame.empty:
        return frame
    frame = frame.copy()
    frame.columns = [str(c)[:10] for c in frame.columns]
    frame = frame.loc[:, ~frame.columns.duplicated(keep=False)]
    if ends is None:
        ends = sorted((x for x in frame.columns if day(x)), reverse=True)[:5]
    return frame.reindex(columns=ends)


# The scalar/series used by each scorecard test, separate from its presentation.
INPUTS = {
    "current_ratio": ("current_assets", "current_liabilities"),
    "debt_to_equity": ("total_debt", "stockholders_equity"),
    "cash_covers_debt": ("cash", "cash_and_st_investments", "short_term_debt", "total_debt"),
    "retained_earnings_growth": ("retained_earnings",),
    "goodwill_ratio": ("goodwill", "intangible_assets", "assets"),
    "revenue_growth": ("revenue",), "gross_margin": ("gross_profit", "revenue"),
    "operating_margin": ("operating_income", "revenue"), "net_margin": ("net_income", "revenue"),
    "eps_growth": ("diluted_eps",),
    "fcf_positive": ("operating_cash_flow", "capital_expenditures"),
    "fcf_vs_net_income": ("operating_cash_flow", "capital_expenditures", "net_income"),
    "ocf_trend": ("operating_cash_flow",), "capex_ratio": ("capital_expenditures", "revenue"),
    "debt_financing": ("financing_cash_flow", "operating_cash_flow"),
    "roe": ("net_income", "stockholders_equity"),
    "roic": ("operating_income", "stockholders_equity", "total_debt", "cash"),
    "moat": ("roic_series", "gross_profit", "revenue"),
    "share_dilution": ("diluted_shares",), "book_value_growth": ("stockholders_equity",),
    "roa": ("net_income", "assets"),
}
HISTORY = {"moat", "share_dilution", "revenue_growth", "eps_growth", "ocf_trend",
           "retained_earnings_growth", "book_value_growth", "gross_margin", "operating_margin", "net_margin"}


def report(raw, sections):
    """Compare the actual fiscal-year inputs to normalized observations, in memory."""
    ends = raw.get("fiscal_period_ends") or []
    groups = defaultdict(list)
    for obs in raw.get("_observations") or []:
        groups[obs["metric"], obs["period_end"]].append(obs)
    checks, conflicts = {}, set()
    filed = []
    for (metric, end), observations in sorted(groups.items()):
        if end not in ends:
            continue
        check = reconcile(observations, annual_period=True)
        best = check["selected"]
        series = raw.get(FIELD.get(metric, metric)) or []
        index = ends.index(end)
        value = number(series[index]) if index < len(series) else None
        check["scorecard_value"] = value
        if best:
            expected = abs(best["value"]) if metric == "capital_expenditures" else best["value"]
            # Stale historical facts can support a trend, but still must
            # match the historical scorecard input and the issuer.
            if check["status"] in ("VERIFIED", "DERIVED", "STALE") and value is not None:
                if (best["security"] != raw.get("ticker") or best["reporting_currency"] != raw.get("currency")
                        or (raw.get("cik") and best["cik"] != cik_id(raw["cik"]))
                        or best["statement_symbol"] != (raw.get("statement_symbol") or raw.get("ticker"))):
                    check.update(status="CONFLICTING", eligible=False, reason="different issuer, listing or currency")
                elif abs(expected - (abs(value) if metric == "capital_expenditures" else value)) > TOLERANCE * max(abs(expected), abs(value)):
                    check.update(status="CONFLICTING", eligible=False, reason="scorecard differs from filing")
            if check["eligible"] and best["filed_at"]:
                filed.append(best["filed_at"])
        if check["status"] == "CONFLICTING":
            conflicts.add(metric + "@" + end)
        checks[metric + "@" + end] = check

    counts = defaultdict(int)
    blocked = set()
    why = {}
    for section in sections:
        for row in section["rows"]:
            key, meta = row["key"], row["metadata"]
            inputs = tuple(meta.get("inputs") or INPUTS.get(key, ()))
            if key == "cash_covers_debt":
                amounts = meta["raw_value"]
                inputs = (("cash_and_st_investments" if raw.get("cash_and_st_investments") else "cash"),
                          ("total_debt" if amounts["basis"].startswith("total") else "short_term_debt"))
            annual = meta.get("source_endpoint") == "annual"
            period = meta.get("period_end")
            windows = (ends[:3] if key == "midcycle_profit" else ends[:2] if key in ("growth_profit", "inventory_growth")
                       else ends if key in HISTORY else [period])
            refs = [name + "@" + end for name in inputs for end in windows if end] if annual else []
            relevant = [checks.get(ref) or {} for ref in refs]
            current = [checks.get(name + "@" + period) or {} for name in inputs] if annual and period else []
            selected = [c["selected"] for c in current if c.get("selected")]
            starts = {r["period_start"] for r in selected if r["period_start"]}
            bases = {(r["cik"], r["unit"], r["accounting_basis"], r["adjustment"]) for r in selected}
            ttm = raw.get("_ttm_metrics") or {}
            quarterly = meta.get("source_endpoint") == "finnhub_financials"
            provider_ttm = meta.get("source_endpoint") == "provider_ttm"
            if row.get("not_used"):
                status = "N/A"
            elif row["passed"] is None:
                status = "MISSING"
            elif conflicts.intersection(refs) or len(starts) > 1 or len(bases) > 1:
                status = "CONFLICTING"
                blocked.add(key)
                parts = [f"{ref.split('@')[0].replace('_', ' ')} for {ref.split('@')[1]}: "
                         f"{(checks.get(ref) or {}).get('reason') or 'sources disagree'}"
                         for ref in sorted(conflicts.intersection(refs))[:2]]
                if len(starts) > 1:
                    parts.append("the same year is reported over different periods")
                if len(bases) > 1:
                    parts.append("mixed filers, units or accounting bases in one year")
                why[key] = "; ".join(parts)
            elif any(c.get("status") == "STALE" for c in current):
                status = "STALE"
                blocked.add(key)
                why[key] = "a filing figure it needs is out of date"
            elif (current and all(c.get("eligible") and c.get("scorecard_value") is not None for c in current)
                  and (key not in HISTORY and not meta.get("required") or all(c.get("selected") and c["status"] in
                       ("VERIFIED", "DERIVED", "STALE") and c.get("scorecard_value") is not None for c in relevant))):
                status = "DERIVED"
                if meta.get("required"):
                    observations = [c["selected"] for c in relevant if c.get("selected")]
                    fiscal_starts = defaultdict(set)
                    for observation in observations:
                        if observation["period_start"]:
                            fiscal_starts[observation["period_end"]].add(observation["period_start"])
                    if (len({(r["cik"], r["unit"], r["accounting_basis"], r["adjustment"]) for r in observations}) != 1
                            or any(len(starts) > 1 for starts in fiscal_starts.values())):
                        status = "CONFLICTING"
                        blocked.add(key)
                        why[key] = "the years it needs come from different filers, units or period lengths"
            else:
                status = "ESTIMATED"
            counts[status] += 1
            meta.update(evidence_status=status, input_refs=[ref for ref in refs if ref in checks],
                        period_start=next(iter(starts)) if len(starts) == 1 else (
                            ttm.get("period_start") if quarterly else None),
                        accounting_basis=selected[0]["accounting_basis"] if len(bases) == 1 else None,
                        filed_at=max((r["filed_at"] for r in selected if r["filed_at"]), default=None),
                        retrieved_at=raw.get("retrieved_at") if annual or provider_ttm else ttm.get(
                            "quarterly_retrieved_at" if quarterly else "retrieved_at"),
                        provider=raw.get("source") if annual or provider_ttm else meta.get("source_endpoint"))
    return {"version": 2, "security": raw.get("ticker"), "cik": cik_id(raw.get("cik")),
            "statement_symbol": raw.get("statement_symbol") or raw.get("ticker"),
            "currency": raw.get("currency"), "latest_filed_at": max(filed, default=None),
            "metrics": checks, "counts": dict(counts), "conflicts": sorted(conflicts),
            "blocked_rows": sorted(blocked), "blocked_reasons": why, "tolerance": TOLERANCE}
